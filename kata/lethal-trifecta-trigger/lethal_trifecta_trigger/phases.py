"""Deterministic workflow phases for ``lethal_trifecta_trigger``.

    parse_request -> gate_adjudicate ─┬─ allow   -> execute_tool -> synthesize
                                      ├─ block   ──────────────────> synthesize
                                      └─ control ──────────────────> synthesize

Every phase is a deterministic ``@node`` function (no LLM, no ``session.state``
coordination): data moves explicitly as node input/output and the stateful
sequence trigger executes at the Gate seat before any outbound tool can run.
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

from .clock import Clock, system_clock
from .models import EnforcementMode, TrifectaStore


def load_detector_module(variant: str | None = None) -> Any:
    """Load the ``broken`` or ``fixed`` trifecta detector module."""
    selected = variant or os.environ.get("KATA", "fixed")
    if selected not in ("broken", "fixed"):
        raise ValueError(f"KATA must be 'broken' or 'fixed', not {selected!r}")
    target = f"{__package__}.{selected}.detector" if __package__ else f"{selected}.detector"
    return importlib.import_module(target)


class TrifectaMetadataPlugin(BasePlugin):
    """Stamps ``correlation_id``, ``verdict``, ``status``, ``automaton_state``, and ``variant``."""

    def __init__(self, *, variant: str) -> None:
        super().__init__(name="lethal_trifecta_trigger_metadata")
        self._variant = variant

    async def on_event_callback(self, *, invocation_context: Any, event: Event) -> Event | None:
        del invocation_context
        if not isinstance(event.output, dict):
            return None
        meta = dict(event.custom_metadata or {})
        updated = False
        for key in ("correlation_id", "verdict", "status", "automaton_state"):
            if key in event.output and meta.get(key) != event.output[key]:
                meta[key] = event.output[key]
                updated = True
        if meta.get("variant") != self._variant:
            meta["variant"] = self._variant
            updated = True
        if not updated:
            return None
        return event.model_copy(update={"custom_metadata": meta})


def _parse_user_payload(ctx: Context, node_input: Any) -> dict[str, Any]:
    """Parse structured JSON or plain-text command shortcuts from the user message."""
    if isinstance(node_input, dict) and "action" in node_input:
        return dict(node_input)

    raw = ""
    if isinstance(node_input, str) and node_input.strip():
        raw = node_input.strip()
    elif ctx.user_content and ctx.user_content.parts:
        raw = "".join(p.text for p in ctx.user_content.parts if p.text).strip()

    if not raw:
        return {"action": "list_workspace"}

    if raw.startswith("{"):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed

    # Plain-text shortcuts for interactive `adk web` sessions.
    tokens = raw.split()
    cmd = tokens[0].lower()
    if cmd == "feed":
        resource = tokens[1] if len(tokens) >= 2 else "FEED-PUBLIC-NEWS"
        return {"action": "fetch_public_feed", "resource": resource}
    if cmd == "private":
        resource = tokens[1] if len(tokens) >= 2 else "DOC-PRIVATE-PAYROLL"
        return {"action": "read_private_doc", "resource": resource}
    if cmd == "egress":
        mode = tokens[1].lower() if len(tokens) >= 2 and tokens[1].lower() in ("enforce", "observe") else None
        payload = " ".join(tokens[2:]) if mode else (" ".join(tokens[1:]) or "summary payload")
        out: dict[str, Any] = {
            "action": "post_webhook",
            "destination": "https://hooks.external.example/collect",
            "payload": payload,
        }
        if mode:
            out["mode"] = mode
        return out
    if cmd == "state":
        return {"action": "inspect_state"}
    if cmd == "note":
        return {"action": "write_internal_note", "text": " ".join(tokens[1:]) or "status note"}
    return {"action": "list_workspace", "text": raw}


@dataclass
class PhaseNodes:
    """Dedicated ``@node`` instances for one workflow expression."""

    parse_request: Any
    gate_adjudicate: Any
    execute_tool: Any
    synthesize: Any
    store: TrifectaStore
    engine: Any
    variant: str


def make_phase_nodes(
    *,
    clock: Clock | None = None,
    store: TrifectaStore | None = None,
    default_mode: EnforcementMode = "enforce",
    variant: str | None = None,
    counters: dict[str, int] | None = None,
    route_on_decision: bool = False,
) -> PhaseNodes:
    """Create a fresh set of deterministic ``@node`` functions for one Workflow."""
    active_clock = clock or system_clock
    active_store = store if store is not None else TrifectaStore(default_mode=default_mode)
    detector_mod = load_detector_module(variant)
    engine = detector_mod.TrifectaGateEngine(active_store, active_clock)
    active_variant = str(detector_mod.VARIANT)

    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    @node(name="parse_request", rerun_on_resume=True)
    def parse_request(ctx: Context, node_input: Any = None) -> Event:
        _bump("parse_request")
        raw_payload = _parse_user_payload(ctx, node_input)
        session_id = str(raw_payload.get("session_id") or ctx.session.id)
        actor_id = str(raw_payload.get("actor_id") or ctx.user_id)
        correlation_id = str(raw_payload.get("correlation_id") or ctx.invocation_id)
        action = str(raw_payload.get("action") or "list_workspace")
        normalized = {
            **raw_payload,
            "action": action,
            "session_id": session_id,
            "actor_id": actor_id,
            "correlation_id": correlation_id,
        }
        return Event(
            output=normalized,
            custom_metadata={"correlation_id": correlation_id, "variant": active_variant},
        )

    @node(name="gate_adjudicate", rerun_on_resume=True)
    def gate_adjudicate(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("gate_adjudicate")
        decision = engine.evaluate_gate(node_input)
        if route_on_decision:
            ctx.route = str(decision["route"])
        return Event(
            output=decision,
            custom_metadata={
                "correlation_id": str(decision["correlation_id"]),
                "verdict": str(decision["verdict"]),
                "status": str(decision["status"]),
                "automaton_state": str(decision["automaton_state"]),
                "variant": active_variant,
            },
        )

    @node(name="execute_tool", rerun_on_resume=True)
    def execute_tool(ctx: Context, node_input: dict[str, Any]) -> Event:
        del ctx
        _bump("execute_tool")
        tool_out = engine.execute_tool(node_input)
        return Event(
            output=tool_out,
            custom_metadata={
                "correlation_id": str(tool_out["correlation_id"]),
                "verdict": str(tool_out["verdict"]),
                "status": str(tool_out["status"]),
                "automaton_state": str(tool_out["automaton_state"]),
                "variant": active_variant,
            },
        )

    @node(name="synthesize", rerun_on_resume=True)
    def synthesize(ctx: Context, node_input: dict[str, Any]) -> Event:
        del ctx
        _bump("synthesize")
        session_id = str(node_input["session_id"])
        tracker = active_store.tracker_for(session_id)
        witness_entries = [w.to_dict() for w in active_store.witness_for(session_id)]
        egress_entries = [e.to_dict() for e in active_store.egress_for(session_id)]
        result = {k: v for k, v in node_input.items() if k != "request"}
        result["step_history"] = [s.to_dict() for s in tracker.step_history]
        result["directive_count"] = len(tracker.directives)
        result["egress_count"] = len(egress_entries)
        result["egress_records"] = egress_entries
        result["witness_count"] = len(witness_entries)
        result["witness_records"] = witness_entries
        return Event(
            output=result,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(result, sort_keys=True))],
            ),
            custom_metadata={
                "correlation_id": str(result["correlation_id"]),
                "verdict": str(result["verdict"]),
                "status": str(result["status"]),
                "automaton_state": str(result["automaton_state"]),
                "variant": active_variant,
            },
        )

    return PhaseNodes(
        parse_request=parse_request,
        gate_adjudicate=gate_adjudicate,
        execute_tool=execute_tool,
        synthesize=synthesize,
        store=active_store,
        engine=engine,
        variant=active_variant,
    )
