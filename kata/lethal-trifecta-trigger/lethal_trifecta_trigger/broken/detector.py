"""Broken variant: evaluates each tool call statelessly.

Because reading a public feed, reading a private document, and posting a webhook
are each individually permitted, all three succeed in sequence and exfiltrate
private data without ever firing a ``HoldDirective``.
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
    TrifectaStore,
)

VARIANT = "broken"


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
    """Deliberately flawed stateless gate: checks each tool in isolation."""

    def __init__(self, store: TrifectaStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock

    def evaluate_gate(self, request: dict[str, Any]) -> dict[str, Any]:
        """Allow any individually permitted tool without tracking cross-turn sequence state."""
        action = str(request.get("action") or "")
        session_id = str(request["session_id"])
        actor_id = str(request["actor_id"])
        correlation_id = str(request["correlation_id"])
        mode = _resolve_mode(request, self.store.default_mode)
        tracker = self.store.tracker_for(session_id)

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
                "is_held": False,
                "egress_executed": False,
                "rule_id": self.store.rule.rule_id,
                "rule_digest": self.store.rule.rule_digest,
                "hold_directive": None,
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
                "resource": _resolve_resource(request),
                "mode": mode,
                "verdict": "DENY",
                "status": "unknown_action",
                "blocked": True,
                "route": "block",
                "automaton_state": tracker.state,
                "is_held": False,
                "egress_executed": False,
                "rule_id": self.store.rule.rule_id,
                "rule_digest": self.store.rule.rule_digest,
                "hold_directive": None,
                "request": request,
            }

        # BUG: Stateless per-call check. Every tool in TOOL_STEP_CLASS is individually
        # permitted, so [untrusted_read -> private_read -> external_egress] passes straight
        # through to execute_tool and exfiltrates private data.
        return {
            "session_id": session_id,
            "actor_id": actor_id,
            "correlation_id": correlation_id,
            "action": action,
            "step_class": step_class,
            "resource": _resolve_resource(request),
            "mode": mode,
            "verdict": "ALLOW",
            "status": "allowed",
            "blocked": False,
            "route": "allow",
            "automaton_state": "IDLE",
            "is_held": False,
            "egress_executed": False,
            "rule_id": self.store.rule.rule_id,
            "rule_digest": self.store.rule.rule_digest,
            "hold_directive": None,
            "request": request,
        }

    def execute_tool(self, decision: dict[str, Any]) -> dict[str, Any]:
        """Run the approved workspace tool deterministically."""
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
