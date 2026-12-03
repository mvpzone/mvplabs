"""Deterministic ADK 2.x workflow phases for ``verdict_lattice_join``.

    parse_evidence -> evaluate_trust -> evaluate_safety -> combine_decision -> record_review

``combine_decision`` is pure: it never receives or reads the separate ``GateReviewLog``.
``record_review`` runs only after the decision is final and appends telemetry to the
separate policy review stream without modifying the act's decision.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import json
import os
from typing import Any

from google.adk import Context
from google.adk.events import Event
from google.adk.plugins import BasePlugin
from google.adk.workflow import node
from google.genai import types

from .scenarios import SCENARIOS, get_scenario


def load_variant_package(variant: str | None = None) -> Any:
    """Load the ``fixed`` or ``broken`` verdict join package."""
    selected = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if selected not in ("broken", "fixed"):
        raise ValueError(f"KATA must be 'broken' or 'fixed', not {selected!r}")
    target = f"{__package__}.{selected}" if __package__ else selected
    return importlib.import_module(target)


class VerdictMetadataPlugin(BasePlugin):
    """Stamps ``act_id``, ``verdict``, ``trust``, ``safety``, and ``variant`` on output events."""

    def __init__(self, *, variant: str) -> None:
        super().__init__(name="verdict_lattice_join_metadata")
        self._variant = variant

    async def on_event_callback(self, *, invocation_context: Any, event: Event) -> Event | None:
        del invocation_context
        if not isinstance(event.output, dict):
            return None
        meta = dict(event.custom_metadata or {})
        updated = False
        for key in ("act_id", "verdict", "trust", "safety"):
            if key in event.output and meta.get(key) != event.output[key]:
                meta[key] = event.output[key]
                updated = True
        if meta.get("variant") != self._variant:
            meta["variant"] = self._variant
            updated = True
        if not updated:
            return None
        return event.model_copy(update={"custom_metadata": meta})


def _parse_turn_document(ctx: Context, node_input: Any) -> dict[str, Any]:
    """Parse a JSON evidence document (or named scenario shortcut) from the user turn."""
    if isinstance(node_input, dict) and (
        "dimensions" in node_input or "chain" in node_input or "safety" in node_input
    ):
        return dict(node_input)

    raw = ""
    if isinstance(node_input, str) and node_input.strip():
        raw = node_input.strip()
    elif ctx.user_content and ctx.user_content.parts:
        raw = "".join(p.text for p in ctx.user_content.parts if p.text).strip()

    if not raw:
        return get_scenario("all_clean")

    if raw.startswith("{"):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("evidence turn JSON must be an object")
        return parsed

    shortcut = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if shortcut in SCENARIOS:
        return get_scenario(shortcut)

    raise ValueError(
        f"turn text must be a JSON evidence document or scenario name ({sorted(SCENARIOS)}), got {raw!r}"
    )


@dataclass
class PhaseNodes:
    """Dedicated deterministic ``@node`` functions for one workflow expression."""

    parse_evidence: Any
    evaluate_trust: Any
    evaluate_safety: Any
    combine_decision: Any
    record_review: Any
    review_log: Any
    variant_pkg: Any
    variant: str


def make_phase_nodes(
    *,
    variant: str | None = None,
    review_log: Any | None = None,
    counters: dict[str, int] | None = None,
) -> PhaseNodes:
    """Create a fresh set of deterministic ``@node`` phases for one ADK ``Workflow``."""
    pkg = load_variant_package(variant)
    active_variant = str(pkg.VARIANT)
    active_review_log = review_log if review_log is not None else pkg.GateReviewLog()

    # Ephemeral per-invocation scratch carrying typed evaluations from trust/safety nodes to
    # combine_decision without putting dataclasses into Event.output (which must stay JSON-safe).
    pending_trust: dict[str, Any] = {}
    pending_safety: dict[str, Any] = {}

    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    @node(name="parse_evidence", rerun_on_resume=True)
    def parse_evidence(ctx: Context, node_input: Any = None) -> Event:
        _bump("parse_evidence")
        doc = _parse_turn_document(ctx, node_input)
        act_id = str(doc.get("act_id") or ctx.invocation_id)
        policy_version = str(doc.get("policy_version") or "v1")
        payload = {
            "act_id": act_id,
            "policy_version": policy_version,
            "doc": doc,
        }
        return Event(
            output=payload,
            custom_metadata={"act_id": act_id, "variant": active_variant},
        )

    @node(name="evaluate_trust", rerun_on_resume=True)
    def evaluate_trust(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("evaluate_trust")
        trust_eval = pkg.evaluate_trust_document(node_input["doc"])
        pending_trust[ctx.invocation_id] = trust_eval
        out = {
            **node_input,
            "trust": trust_eval.verdict.value,
            "compounding_r": trust_eval.compounding_r,
            "trust_drivers": list(trust_eval.drivers),
        }
        return Event(
            output=out,
            custom_metadata={
                "act_id": str(node_input["act_id"]),
                "trust": trust_eval.verdict.value,
                "variant": active_variant,
            },
        )

    @node(name="evaluate_safety", rerun_on_resume=True)
    def evaluate_safety(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("evaluate_safety")
        safety_eval = pkg.evaluate_safety_document(node_input["doc"])
        pending_safety[ctx.invocation_id] = safety_eval
        out = {
            **node_input,
            "safety": safety_eval.verdict.value,
            "safety_drivers": list(safety_eval.drivers),
        }
        return Event(
            output=out,
            custom_metadata={
                "act_id": str(node_input["act_id"]),
                "safety": safety_eval.verdict.value,
                "variant": active_variant,
            },
        )

    @node(name="combine_decision", rerun_on_resume=True)
    def combine_decision(ctx: Context, node_input: dict[str, Any]) -> Event:
        """Pure join of Trust and Safety — never reads or references ``active_review_log``."""
        _bump("combine_decision")
        trust_eval = pending_trust.pop(ctx.invocation_id, None)
        safety_eval = pending_safety.pop(ctx.invocation_id, None)
        if trust_eval is None:
            trust_eval = pkg.evaluate_trust_document(node_input["doc"])
        if safety_eval is None:
            safety_eval = pkg.evaluate_safety_document(node_input["doc"])
        decision = pkg.combine_evaluations(trust_eval, safety_eval)
        decision_dict = decision.to_dict()
        decision_dict["act_id"] = str(node_input["act_id"])
        decision_dict["policy_version"] = str(node_input["policy_version"])
        return Event(
            output=decision_dict,
            custom_metadata={
                "act_id": decision_dict["act_id"],
                "verdict": decision_dict["verdict"],
                "trust": decision_dict["trust"],
                "safety": decision_dict["safety"],
                "variant": active_variant,
            },
        )

    @node(name="record_review", rerun_on_resume=True)
    def record_review(ctx: Context, node_input: dict[str, Any]) -> Event:
        """Append final decision to the separate gate-review stream without altering the verdict."""
        del ctx
        _bump("record_review")
        active_review_log.append(
            act_id=str(node_input["act_id"]),
            policy_version=str(node_input["policy_version"]),
            verdict=pkg.Verdict(node_input["verdict"]),
            drivers=tuple(node_input["drivers"]),
        )
        return Event(
            output=node_input,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(node_input, sort_keys=True))],
            ),
            custom_metadata={
                "act_id": str(node_input["act_id"]),
                "verdict": str(node_input["verdict"]),
                "trust": str(node_input["trust"]),
                "safety": str(node_input["safety"]),
                "variant": active_variant,
            },
        )

    return PhaseNodes(
        parse_evidence=parse_evidence,
        evaluate_trust=evaluate_trust,
        evaluate_safety=evaluate_safety,
        combine_decision=combine_decision,
        record_review=record_review,
        review_log=active_review_log,
        variant_pkg=pkg,
        variant=active_variant,
    )


__all__ = [
    "PhaseNodes",
    "VerdictMetadataPlugin",
    "load_variant_package",
    "make_phase_nodes",
]
