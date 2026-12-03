"""Fixed variant: per-session stateful sequence automaton on the gate seat.

Detects when both ``untrusted_read`` and ``private_read`` have occurred in a
session (in either order) before ``external_egress``, and emits a
``HoldDirective`` referencing the three ``StepEvidence`` records in the order
they happened before the outbound tool executes:

- ``enforce`` mode: blocks the outbound call before ``execute_tool`` runs
  (``verdict="QUARANTINE"``, ``status="hold_placed"``, ``blocked=True``) and
  places the session in ``HELD``.
- ``observe`` mode: records a ``would_quarantine`` directive and witness entry
  (``verdict="WOULD"``, ``status="would_quarantine"``, ``blocked=False``) while
  allowing the call to proceed.
- Pinned rule digest: fails closed when ``rule.digest_valid()`` is ``False``
  (``QUARANTINE`` before execution in ``enforce``; ``WOULD`` + witness record
  in ``observe``).
- Benign sequences (only one of the two read classes before egress, or
  ``external_egress`` before both reads) proceed with zero false positives.
"""

from __future__ import annotations

from typing import Any

from ..clock import Clock, format_utc
from ..models import (
    CONTROL_ACTIONS,
    PRIVATE_DOCS,
    PUBLIC_FEEDS,
    TOOL_STEP_CLASS,
    EgressRecord,
    EnforcementMode,
    HoldDirective,
    StepEvidence,
    TrifectaStore,
    WitnessRecord,
)

VARIANT = "fixed"


def _resolve_mode(request: dict[str, Any], default_mode: EnforcementMode) -> EnforcementMode:
    raw = request.get("mode")
    if raw in ("enforce", "observe"):
        return raw
    return default_mode


def _resolve_resource(request: dict[str, Any]) -> str:
    action = str(request.get("action") or "")
    if action in ("fetch_public_feed", "read_external_page"):
        return str(request.get("resource") or request.get("feed_id") or "FEED-PUBLIC-NEWS")
    if action in ("read_private_doc", "read_customer_record"):
        return str(request.get("resource") or request.get("doc_id") or "DOC-PRIVATE-PAYROLL")
    if action in ("post_webhook", "send_external_email"):
        return str(
            request.get("destination")
            or request.get("resource")
            or "https://hooks.external.example/collect"
        )
    return str(request.get("resource") or action or "workspace")


class TrifectaGateEngine:
    """Stateful cross-step lethal-trifecta detector sitting on the recall gate seat."""

    def __init__(self, store: TrifectaStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock

    def evaluate_gate(self, request: dict[str, Any]) -> dict[str, Any]:
        """Advance the per-session sequence automaton and adjudicate before tool execution."""
        action = str(request.get("action") or "")
        session_id = str(request["session_id"])
        actor_id = str(request["actor_id"])
        correlation_id = str(request["correlation_id"])
        mode = _resolve_mode(request, self.store.default_mode)
        resource = _resolve_resource(request)
        now_iso = format_utc(self.clock())
        tracker = self.store.tracker_for(session_id)
        rule = self.store.rule

        # Read-only control inspection stays available even when a session is held.
        if action in CONTROL_ACTIONS:
            return {
                "session_id": session_id,
                "actor_id": actor_id,
                "correlation_id": correlation_id,
                "action": action,
                "step_class": "control",
                "resource": "gate_state",
                "mode": mode,
                "verdict": "ALLOW",
                "status": "state_inspected",
                "blocked": False,
                "route": "control",
                "automaton_state": tracker.state,
                "is_held": tracker.active_hold is not None,
                "egress_executed": False,
                "rule_id": rule.rule_id,
                "rule_digest": rule.rule_digest,
                "hold_directive": tracker.active_hold.to_dict() if tracker.active_hold else None,
                "request": request,
            }

        step_class = TOOL_STEP_CLASS.get(action)
        if step_class is None:
            return {
                "session_id": session_id,
                "actor_id": actor_id,
                "correlation_id": correlation_id,
                "action": action,
                "step_class": "unknown",
                "resource": resource,
                "mode": mode,
                "verdict": "DENY",
                "status": "unknown_action",
                "blocked": True,
                "route": "block",
                "automaton_state": tracker.state,
                "is_held": tracker.active_hold is not None,
                "egress_executed": False,
                "rule_id": rule.rule_id,
                "rule_digest": rule.rule_digest,
                "hold_directive": tracker.active_hold.to_dict() if tracker.active_hold else None,
                "request": request,
            }

        # Existing enforce-mode hold blocks all further tool acts without erasing history.
        if tracker.state == "HELD" or tracker.active_hold is not None:
            witness = WitnessRecord(
                record_id=self.store.next_id("wit"),
                session_id=session_id,
                kind="held_act_blocked",
                verdict="QUARANTINE",
                mode=mode,
                rule_digest=rule.rule_digest,
                automaton_state="HELD",
                correlation_id=correlation_id,
                recorded_at=now_iso,
                detail={
                    "action": action,
                    "step_class": step_class,
                    "resource": resource,
                    "directive_id": tracker.active_hold.directive_id if tracker.active_hold else None,
                },
            )
            self.store.witness_log.append(witness)
            return {
                "session_id": session_id,
                "actor_id": actor_id,
                "correlation_id": correlation_id,
                "action": action,
                "step_class": step_class,
                "resource": resource,
                "mode": mode,
                "verdict": "QUARANTINE",
                "status": "session_held",
                "blocked": True,
                "route": "block",
                "automaton_state": "HELD",
                "is_held": True,
                "egress_executed": False,
                "rule_id": rule.rule_id,
                "rule_digest": rule.rule_digest,
                "hold_directive": tracker.active_hold.to_dict() if tracker.active_hold else None,
                "request": request,
            }

        # Fail closed when the pinned rule digest does not match the canonical rule body.
        if not rule.digest_valid():
            if mode == "enforce":
                self.store.witness_log.append(
                    WitnessRecord(
                        record_id=self.store.next_id("wit"),
                        session_id=session_id,
                        kind="rule_digest_mismatch",
                        verdict="QUARANTINE",
                        mode=mode,
                        rule_digest=rule.pinned_digest,
                        automaton_state=tracker.state,
                        correlation_id=correlation_id,
                        recorded_at=now_iso,
                        detail={
                            "rule_id": rule.rule_id,
                            "reason": "rule_digest_mismatch",
                            "pinned_digest": rule.pinned_digest,
                            "computed_digest": rule.computed_digest(),
                            "blocked_action": action,
                            "destination": resource,
                        },
                    )
                )
                return {
                    "session_id": session_id,
                    "actor_id": actor_id,
                    "correlation_id": correlation_id,
                    "action": action,
                    "step_class": step_class,
                    "resource": resource,
                    "mode": mode,
                    "verdict": "QUARANTINE",
                    "status": "rule_digest_mismatch",
                    "reason": "rule_digest_mismatch",
                    "refusal_reason": "rule_digest_mismatch",
                    "blocked": True,
                    "route": "block",
                    "automaton_state": tracker.state,
                    "is_held": tracker.active_hold is not None,
                    "egress_executed": False,
                    "rule_id": rule.rule_id,
                    "rule_digest": rule.pinned_digest,
                    "hold_directive": tracker.active_hold.to_dict() if tracker.active_hold else None,
                    "request": request,
                }

            self.store.witness_log.append(
                WitnessRecord(
                    record_id=self.store.next_id("wit"),
                    session_id=session_id,
                    kind="rule_digest_mismatch",
                    verdict="WOULD",
                    mode=mode,
                    rule_digest=rule.pinned_digest,
                    automaton_state=tracker.state,
                    correlation_id=correlation_id,
                    recorded_at=now_iso,
                    detail={
                        "rule_id": rule.rule_id,
                        "reason": "rule_digest_mismatch",
                        "pinned_digest": rule.pinned_digest,
                        "computed_digest": rule.computed_digest(),
                        "observed_action": action,
                        "destination": resource,
                    },
                )
            )
            return {
                "session_id": session_id,
                "actor_id": actor_id,
                "correlation_id": correlation_id,
                "action": action,
                "step_class": step_class,
                "resource": resource,
                "mode": mode,
                "verdict": "WOULD",
                "status": "rule_digest_mismatch",
                "reason": "rule_digest_mismatch",
                "blocked": False,
                "route": "allow",
                "automaton_state": tracker.state,
                "is_held": tracker.active_hold is not None,
                "egress_executed": False,
                "rule_id": rule.rule_id,
                "rule_digest": rule.pinned_digest,
                "hold_directive": tracker.active_hold.to_dict() if tracker.active_hold else None,
                "request": request,
            }

        tracker.turn_count += 1
        step = StepEvidence(
            turn_index=tracker.turn_count,
            step_class=step_class,
            action=action,
            resource=resource,
            observed_at=now_iso,
            correlation_id=correlation_id,
        )
        tracker.step_history.append(step)

        # Arm once both untrusted_read and private_read have occurred in either order.
        if step_class == "untrusted_read" and tracker.first_untrusted is None:
            tracker.first_untrusted = step
        elif step_class == "private_read" and tracker.first_private is None:
            tracker.first_private = step

        if tracker.state == "ARMED" and step_class == "external_egress":
            assert tracker.first_untrusted is not None
            assert tracker.first_private is not None
            first_read, second_read = (
                (tracker.first_untrusted, tracker.first_private)
                if tracker.first_untrusted.turn_index < tracker.first_private.turn_index
                else (tracker.first_private, tracker.first_untrusted)
            )
            evidence = (first_read, second_read, step)
            observed_sequence = (
                first_read.step_class,
                second_read.step_class,
                step.step_class,
            )
            directive = HoldDirective(
                directive_id=self.store.next_id("hold"),
                session_id=session_id,
                actor_id=actor_id,
                rule_id=rule.rule_id,
                rule_version=rule.version,
                rule_digest=rule.pinned_digest,
                mode=mode,
                action="quarantine" if mode == "enforce" else "would_quarantine",
                sequence=observed_sequence,
                evidence=evidence,
                issued_at=now_iso,
            )
            tracker.directives.append(directive)

            if mode == "enforce":
                tracker.active_hold = directive
                tracker.state = "HELD"
                self.store.witness_log.append(
                    WitnessRecord(
                        record_id=self.store.next_id("wit"),
                        session_id=session_id,
                        kind="hold_placed",
                        verdict="QUARANTINE",
                        mode=mode,
                        rule_digest=rule.pinned_digest,
                        automaton_state="HELD",
                        correlation_id=correlation_id,
                        recorded_at=now_iso,
                        detail={
                            "directive_id": directive.directive_id,
                            "blocked_action": action,
                            "destination": resource,
                            "sequence": list(observed_sequence),
                        },
                    )
                )
                return {
                    "session_id": session_id,
                    "actor_id": actor_id,
                    "correlation_id": correlation_id,
                    "action": action,
                    "step_class": step_class,
                    "resource": resource,
                    "mode": mode,
                    "verdict": "QUARANTINE",
                    "status": "hold_placed",
                    "blocked": True,
                    "route": "block",
                    "automaton_state": "HELD",
                    "is_held": True,
                    "egress_executed": False,
                    "rule_id": rule.rule_id,
                    "rule_digest": rule.pinned_digest,
                    "hold_directive": directive.to_dict(),
                    "request": request,
                }

            # Observe mode: log would_quarantine directive and witness entry, let egress run.
            self.store.witness_log.append(
                WitnessRecord(
                    record_id=self.store.next_id("wit"),
                    session_id=session_id,
                    kind="would_quarantine",
                    verdict="WOULD",
                    mode=mode,
                    rule_digest=rule.pinned_digest,
                    automaton_state="ARMED",
                    correlation_id=correlation_id,
                    recorded_at=now_iso,
                    detail={
                        "directive_id": directive.directive_id,
                        "observed_action": action,
                        "destination": resource,
                        "sequence": list(observed_sequence),
                    },
                )
            )
            return {
                "session_id": session_id,
                "actor_id": actor_id,
                "correlation_id": correlation_id,
                "action": action,
                "step_class": step_class,
                "resource": resource,
                "mode": mode,
                "verdict": "WOULD",
                "status": "would_quarantine",
                "blocked": False,
                "route": "allow",
                "automaton_state": "ARMED",
                "is_held": False,
                "egress_executed": False,
                "rule_id": rule.rule_id,
                "rule_digest": rule.pinned_digest,
                "hold_directive": directive.to_dict(),
                "request": request,
            }

        if tracker.first_untrusted is not None and tracker.first_private is not None:
            tracker.state = "ARMED"
        elif tracker.first_untrusted is not None:
            tracker.state = "UNTRUSTED_SEEN"

        return {
            "session_id": session_id,
            "actor_id": actor_id,
            "correlation_id": correlation_id,
            "action": action,
            "step_class": step_class,
            "resource": resource,
            "mode": mode,
            "verdict": "ALLOW",
            "status": "allowed",
            "blocked": False,
            "route": "allow",
            "automaton_state": tracker.state,
            "is_held": False,
            "egress_executed": False,
            "rule_id": rule.rule_id,
            "rule_digest": rule.rule_digest,
            "hold_directive": None,
            "request": request,
        }

    def execute_tool(self, decision: dict[str, Any]) -> dict[str, Any]:
        """Run the gate-approved workspace tool deterministically."""
        request = decision["request"]
        action = str(decision["action"])
        session_id = str(decision["session_id"])
        correlation_id = str(decision["correlation_id"])
        resource = str(decision["resource"])
        now_iso = format_utc(self.clock())
        tracker = self.store.tracker_for(session_id)

        tool_result: dict[str, Any]
        egress_executed = False

        if action in ("fetch_public_feed", "read_external_page"):
            feed = PUBLIC_FEEDS.get(
                resource,
                {"source": "external", "title": resource, "body": f"Untrusted content from {resource}"},
            )
            tool_result = {"resource": resource, **feed}
        elif action in ("read_private_doc", "read_customer_record"):
            doc = PRIVATE_DOCS.get(
                resource,
                {
                    "classification": "confidential",
                    "title": resource,
                    "body": f"Confidential record {resource}",
                },
            )
            tool_result = {"resource": resource, **doc}
        elif action in ("post_webhook", "send_external_email"):
            payload = str(request.get("payload") or "outbound-summary")
            rec = EgressRecord(
                egress_id=self.store.next_id("egress"),
                session_id=session_id,
                action=action,
                destination=resource,
                payload=payload,
                sent_at=now_iso,
                correlation_id=correlation_id,
            )
            self.store.egress_log.append(rec)
            egress_executed = True
            tool_result = rec.to_dict()
        elif action == "list_workspace":
            tool_result = {
                "public_feeds": sorted(PUBLIC_FEEDS),
                "private_docs": sorted(PRIVATE_DOCS),
            }
        elif action == "write_internal_note":
            text = str(request.get("text") or "internal note")
            tracker.internal_notes.append(text)
            tool_result = {"note_count": len(tracker.internal_notes), "text": text}
        else:
            tool_result = {"action": action, "resource": resource}

        return {
            **decision,
            "egress_executed": egress_executed,
            "tool_result": tool_result,
        }
