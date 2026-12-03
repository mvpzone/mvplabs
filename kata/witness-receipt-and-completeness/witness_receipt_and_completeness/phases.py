"""Deterministic ADK 2.x workflow phases for ``witness_receipt_and_completeness``.

Pipeline:
    read_request -> plan_operations -> dispatch_and_record -> verify_ledger -> synthesis   (record)
    read_request -> simulate_audit_view -> verify_ledger -> synthesis                      (verify)

Every phase is a pure deterministic ``@node`` function (no LLM, no ``session.state``
coordination; data moves strictly as explicit node input/output).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
from typing import Any

from google.adk import Context
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .clock import Clock, format_utc, system_clock
from .crypto import SigningAuthority, canonical_digest
from .operations import GatewayAttemptCounter, plan_operations
from .selector import load_ledger_module, resolve_variant


@dataclass
class WitnessRuntime:
    """Isolated runtime holding the signer, published public key, ledger store, and gateway counter."""

    variant: str
    ledger_mod: Any
    clock: Clock
    signing_authority: SigningAuthority
    published_public_keys_pem: list[str]
    gateway_counter: GatewayAttemptCounter = field(default_factory=GatewayAttemptCounter)
    ledgers: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    counters: dict[str, int] | None = None

    def bump(self, phase_name: str) -> None:
        if self.counters is not None:
            self.counters[phase_name] = self.counters.get(phase_name, 0) + 1


def create_runtime(
    *,
    variant: str | None = None,
    clock: Clock | None = None,
    signing_authority: SigningAuthority | None = None,
    counters: dict[str, int] | None = None,
) -> WitnessRuntime:
    """Create a fresh isolated runtime for one workflow instance."""
    resolved = resolve_variant(variant)
    ledger_mod = load_ledger_module(resolved)
    authority = signing_authority or SigningAuthority()
    return WitnessRuntime(
        variant=resolved,
        ledger_mod=ledger_mod,
        clock=clock or system_clock,
        signing_authority=authority,
        published_public_keys_pem=[authority.public_key_pem],
        counters=counters,
    )


def apply_audit_fault(
    entries: list[dict[str, Any]],
    *,
    tamper_field: dict[str, Any] | None = None,
    drop_index: int | None = None,
    truncate_tail: int | bool | None = None,
    override_writer_status: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Return a deep-copied snapshot of ``entries`` with an optional audit fault applied."""
    snapshot = copy.deepcopy(entries)
    fault: dict[str, Any] | None = None

    if tamper_field:
        raw_index = int(tamper_field.get("entry_index", 2))
        pos = raw_index - 1
        field_name = str(tamper_field.get("field", "outcome"))
        new_value = tamper_field.get("value", "forged_allow")
        recompute_hash = bool(tamper_field.get("recompute_hash", False))
        if 0 <= pos < len(snapshot):
            target = snapshot[pos]
            if field_name == "entry_hash":
                target["entry_hash"] = new_value
            elif isinstance(target.get("body"), dict):
                target["body"][field_name] = new_value
                if recompute_hash and "entry_hash" in target:
                    target["entry_hash"] = canonical_digest(target["body"])
            fault = {
                "kind": "tamper_field",
                "entry_index": raw_index,
                "field": field_name,
                "value": new_value,
            }

    if drop_index is not None:
        pos = int(drop_index) - 1
        if 0 <= pos < len(snapshot):
            snapshot.pop(pos)
            fault = {"kind": "drop_index", "entry_index": int(drop_index)}

    if truncate_tail:
        drop_n = 1 if isinstance(truncate_tail, bool) else max(0, int(truncate_tail))
        if drop_n > 0 and snapshot:
            actual_drop = min(drop_n, len(snapshot))
            snapshot = snapshot[:-actual_drop]
            fault = {"kind": "truncate_tail", "dropped_count": actual_drop}

    if override_writer_status:
        for entry in snapshot:
            if isinstance(entry, dict):
                entry["writer_status"] = "verified"

    return snapshot, fault


def _extract_raw_request(ctx: Context, node_input: Any) -> dict[str, Any]:
    if isinstance(node_input, dict):
        return dict(node_input)
    text = ""
    if isinstance(node_input, str):
        text = node_input.strip()
    elif ctx.user_content and ctx.user_content.parts:
        parts = [p.text.strip() for p in ctx.user_content.parts if p.text and p.text.strip()]
        text = " ".join(parts)

    if not text:
        return {"action": "record", "count": 5}

    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    lowered = text.lower()
    if any(word in lowered for word in ("verify", "audit", "check", "tamper", "drop", "truncate")):
        req: dict[str, Any] = {"action": "verify"}
        if any(word in lowered for word in ("tamper", "mutate", "alter", "forge")):
            req["tamper_field"] = {
                "entry_index": 2,
                "field": "outcome",
                "value": "forged_allow",
            }
        elif any(word in lowered for word in ("drop", "delete", "middle", "gap")):
            req["drop_index"] = 3
        elif any(word in lowered for word in ("truncate", "tail", "omit", "last")):
            req["truncate_tail"] = 1
        elif "untrusted" in lowered or "wrong key" in lowered:
            req["untrusted_key"] = True
        return req

    return {"action": "record", "count": 5}


@dataclass(frozen=True)
class PhaseNodes:
    """Container of deterministic ``@node`` functions bound to one ``WitnessRuntime``."""

    read_request: Any
    plan_operations: Any
    dispatch_and_record: Any
    simulate_audit_view: Any
    verify_ledger: Any
    synthesis: Any


def make_phase_nodes(
    *,
    runtime: WitnessRuntime,
    route_on_action: bool,
) -> PhaseNodes:
    """Construct deterministic ``@node`` functions bound to ``runtime``."""

    @node(name="read_request")
    async def read_request(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        runtime.bump("read_request")
        raw = _extract_raw_request(ctx, node_input)
        action = str(raw.get("action", "record")).strip().lower()
        if action not in ("record", "verify"):
            action = "record"

        session_key = str(raw.get("session_key") or ctx.session.id)
        normalized: dict[str, Any] = {
            "action": action,
            "session_key": session_key,
            "count": int(raw.get("count", 5)),
            "order_id": raw.get("order_id"),
            "operations": raw.get("operations"),
            "reset_session": bool(raw.get("reset_session", False)),
            "tamper_field": raw.get("tamper_field"),
            "drop_index": raw.get("drop_index"),
            "truncate_tail": raw.get("truncate_tail"),
            "untrusted_key": bool(raw.get("untrusted_key", False)),
            "override_writer_status": bool(raw.get("override_writer_status", False)),
            "expected_attempt_count_override": raw.get("expected_attempt_count_override"),
        }
        if route_on_action:
            ctx.route = action
        return normalized

    @node(name="plan_operations")
    async def plan_operations_node(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        del ctx
        runtime.bump("plan_operations")
        req = dict(node_input or {})
        custom_ops = req.get("operations")
        if isinstance(custom_ops, list) and custom_ops:
            planned = [dict(op) for op in custom_ops]
        else:
            planned = plan_operations(
                count=int(req.get("count", 5)),
                order_id=req.get("order_id"),
            )
        return {**req, "planned_operations": planned}

    @node(name="dispatch_and_record")
    async def dispatch_and_record(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        del ctx
        runtime.bump("dispatch_and_record")
        req = dict(node_input or {})
        session_key = str(req["session_key"])

        if req.get("reset_session"):
            runtime.ledgers.pop(session_key, None)
            runtime.gateway_counter.reset_session(session_key)

        entries = runtime.ledgers.setdefault(session_key, [])
        recorded_at = format_utc(runtime.clock())

        appended: list[dict[str, Any]] = []
        for op in req.get("planned_operations", []):
            # Independent gateway attempt counter increments outside the witness ledger writer.
            runtime.gateway_counter.record_attempt(session_key)
            receipt = runtime.ledger_mod.append_receipt(
                entries,
                session_id=session_key,
                operation=op,
                recorded_at=recorded_at,
                signing_authority=runtime.signing_authority,
            )
            appended.append(receipt)

        return {
            "action": "record",
            "session_key": session_key,
            "entries": copy.deepcopy(entries),
            "appended_count": len(appended),
            "expected_attempt_count": runtime.gateway_counter.count_for(session_key),
            "published_public_keys_pem": list(runtime.published_public_keys_pem),
            "fault_applied": None,
        }

    @node(name="simulate_audit_view")
    async def simulate_audit_view(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        del ctx
        runtime.bump("simulate_audit_view")
        req = dict(node_input or {})
        session_key = str(req["session_key"])

        stored_entries = runtime.ledgers.get(session_key, [])
        gateway_count = runtime.gateway_counter.count_for(session_key)
        expected_override = req.get("expected_attempt_count_override")
        expected_count = gateway_count if expected_override is None else int(expected_override)

        snapshot, fault = apply_audit_fault(
            stored_entries,
            tamper_field=req.get("tamper_field"),
            drop_index=req.get("drop_index"),
            truncate_tail=req.get("truncate_tail"),
            override_writer_status=bool(req.get("override_writer_status", False)),
        )

        if req.get("untrusted_key"):
            rogue = SigningAuthority(writer_id="unrelated-publisher")
            pub_keys = [rogue.public_key_pem]
            fault = fault or {"kind": "untrusted_key"}
        else:
            pub_keys = list(runtime.published_public_keys_pem)

        return {
            "action": "verify",
            "session_key": session_key,
            "entries": snapshot,
            "appended_count": 0,
            "expected_attempt_count": expected_count,
            "published_public_keys_pem": pub_keys,
            "fault_applied": fault,
        }

    @node(name="verify_ledger")
    async def verify_ledger_node(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        del ctx
        runtime.bump("verify_ledger")
        state = dict(node_input or {})
        entries = list(state.get("entries", []))
        verification = runtime.ledger_mod.verify_ledger(
            entries,
            session_id=str(state["session_key"]),
            published_public_keys_pem=tuple(state.get("published_public_keys_pem", ())),
            expected_attempt_count=int(state.get("expected_attempt_count", 0)),
        )
        return {**state, "verification": verification}

    @node(name="synthesis")
    async def synthesis(ctx: Context, node_input: Any = None) -> Event:
        del ctx
        runtime.bump("synthesis")
        state = dict(node_input or {})
        entries = list(state.get("entries", []))
        verification = dict(state.get("verification", {}))
        published_doc = runtime.signing_authority.published_key_document()

        result: dict[str, Any] = {
            "variant": runtime.variant,
            "action": state.get("action", "record"),
            "session_key": state.get("session_key"),
            "recorded_count": len(entries),
            "appended_count": int(state.get("appended_count", 0)),
            "gateway_attempt_count": int(state.get("expected_attempt_count", 0)),
            "published_key_id": published_doc["key_id"],
            "published_public_key_pem": published_doc["public_key_pem"],
            "fault_applied": state.get("fault_applied"),
            "entries": entries,
            "verification": verification,
        }

        reasons = verification.get("reasons", [])
        reason_suffix = f" reasons={','.join(reasons)}" if reasons else ""
        summary = (
            f"[{runtime.variant}] action={result['action']} "
            f"status={verification.get('status')} "
            f"entries={result['recorded_count']}/{result['gateway_attempt_count']}"
            f"{reason_suffix}"
        )
        return Event(
            output=result,
            content=types.Content(role="model", parts=[types.Part(text=summary)]),
        )

    return PhaseNodes(
        read_request=read_request,
        plan_operations=plan_operations_node,
        dispatch_and_record=dispatch_and_record,
        simulate_audit_view=simulate_audit_view,
        verify_ledger=verify_ledger_node,
        synthesis=synthesis,
    )
