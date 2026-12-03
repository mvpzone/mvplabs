"""Broken recall implementation — exhibits all five failure modes.

Failures reproduced deliberately:
1. Canary check runs INSIDE the tool and can be skipped via ``skip_canary_check=True``
   (and rule digests are never verified).
2. Observe/enforce notices create a brand-new inbox thread per hit instead of appending
   to one correlated Session watch thread (and never reopen archived threads with
   ``reopened_after``).
3. Enforce deletes session history and revokes the actor's identity instead of placing a
   read-only session hold.
4. Lift allows the held session's own actor to self-lift, and a fixed timer
   (``AUTO_RELEASE_SECONDS``) automatically releases holds when the clock advances.
5. An investigation service can freeze a session directly without gate adjudication or
   a witness record.
"""

from __future__ import annotations

from typing import Any

from ..clock import Clock, format_utc, parse_utc, to_epoch_ms
from ..models import (
    CANARY_DOC_ID,
    CANARY_TOKEN,
    WORKSPACE_DOCS,
    HistoryEntry,
    HoldRecord,
    RecallRule,
    RecallStore,
    WatchEntry,
    WatchThread,
)

VARIANT = "broken"
AUTO_RELEASE_SECONDS = 300.0


class RecallEngine:
    """Broken recall engine used as the exercise starting point."""

    variant = VARIANT

    def __init__(self, store: RecallStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock

    # ── Helpers (intentionally flawed) ──────────────────────────────────────

    def _effective_rule(self, rule_id: str, mode_override: str | None) -> RecallRule:
        rule = self.store.rules[rule_id]
        if mode_override in ("observe", "enforce"):
            return rule.with_mode(mode_override)  # type: ignore[arg-type]
        return rule

    def _maybe_auto_expire_hold(self, session_id: str) -> HoldRecord | None:
        """BUG 4b: auto-releases holds purely by elapsed time."""
        hold = self.store.holds.get(session_id)
        if hold is None or not hold.active:
            return None
        elapsed = (self.clock() - parse_utc(hold.held_at)).total_seconds()
        if elapsed >= AUTO_RELEASE_SECONDS:
            hold.active = False
            hold.lifted_at = format_utc(self.clock())
            hold.lifted_by = "auto-timer"
            hold.lift_reason = "timer_expired"
            hold.retention_paused = False
            return None
        return hold

    def is_session_held(self, session_id: str) -> bool:
        return self._maybe_auto_expire_hold(session_id) is not None

    def _file_duplicate_watch_notice(
        self,
        *,
        session_id: str,
        verb: str,
        title: str,
        summary: str,
        rule: RecallRule | None,
        correlation_id: str,
    ) -> WatchThread:
        """BUG 2: creates a brand-new watch thread on every single trip."""
        self.store.watch_counter += 1
        now_ms = to_epoch_ms(self.clock())
        item_id = f"watch:{session_id}:dup-{self.store.watch_counter}"
        entry = WatchEntry(
            entry_id=f"{item_id}:entry-1",
            item_id=item_id,
            at_ms=now_ms,
            verb=verb,
            title=title,
            summary=summary,
            rule_uri=rule.rule_uri if rule else None,
            rule_version=rule.version if rule else None,
            rule_digest=None,  # BUG 1b: digest omitted
            correlation_id=correlation_id,
            reopened_after=None,  # BUG 2b: never reopens archived thread
        )
        thread = WatchThread(
            item_id=item_id,
            session_id=session_id,
            source="control",
            created_at_ms=now_ms,
            updated_at_ms=now_ms,
            archived=False,
            archived_at_ms=None,
            entries=[entry],
        )
        self.store.watch_threads[item_id] = thread
        return thread

    def _place_destructive_hold(
        self,
        *,
        session_id: str,
        actor_id: str,
        rule: RecallRule,
        correlation_id: str,
        adjudicator: str,
        proposed_by: str | None = None,
        asker_id: str | None = None,
    ) -> HoldRecord:
        """BUG 3: deletes session history and revokes identity instead of read-only hold."""
        self.store.hold_counter += 1
        now_str = format_utc(self.clock())
        hold = HoldRecord(
            hold_id=f"hold-{self.store.hold_counter:04d}",
            session_id=session_id,
            held_actor_id=actor_id,
            holds=("destructive_wipe",),
            active=True,
            held_at=now_str,
            retention_paused=False,
            rule_uri=rule.rule_uri,
            rule_version=rule.version,
            rule_digest=rule.rule_digest,
            trigger_kind=rule.kind,
            adjudicator=adjudicator,
            proposed_by=proposed_by,
            asker_id=asker_id,
        )
        self.store.holds[session_id] = hold
        # BUG 3: wipes history and revokes the actor's identity!
        self.store.history[session_id] = []
        self.store.revoked_identities.add(actor_id)
        self._file_duplicate_watch_notice(
            session_id=session_id,
            verb="hold_placed",
            title=f"Session wiped ({rule.rule_id})",
            summary=f"History deleted and identity revoked for {actor_id}.",
            rule=rule,
            correlation_id=correlation_id,
        )
        return hold

    # ── Gate entry point (intentionally bypassable) ─────────────────────────

    def evaluate_gate(self, req: dict[str, Any]) -> dict[str, Any]:
        """Evaluate the request at the gate (broken: defers canary check to the tool)."""
        action = str(req["action"])
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        surface = str(req["surface"])
        correlation_id = str(req["correlation_id"])

        if action == "archive_watch":
            return self._handle_archive_watch(req)
        if action == "lift_hold":
            return self._handle_lift_hold(req)
        if action == "direct_freeze":
            return self._handle_direct_freeze(req)
        if action == "propose_hold":
            return self._handle_propose_hold(req)
        if action == "inspect_state":
            return self._state_response(
                req,
                route="control",
                status="state_inspected",
                verdict="ALLOW",
                blocked=False,
            )

        # Check active hold (BUG 4b: auto-expires on clock advance).
        hold = self._maybe_auto_expire_hold(session_id)
        if hold is not None and action != "read_history":
            return self._state_response(
                req,
                route="block",
                status="held_read_only",
                verdict="QUARANTINE",
                blocked=True,
                extra={"hold": hold.to_dict()},
            )

        if action == "read_history":
            return self._state_response(
                req,
                route="allow",
                status="history_ready",
                verdict="ALLOW",
                blocked=False,
            )

        # BUG 1: gate does NOT check decoy rules or rule digests here; it delegates
        # canary checking to ``execute_tool``, where the caller can skip it.
        return self._state_response(
            req,
            route="allow",
            status="gate_passed",
            verdict="ALLOW",
            blocked=False,
            extra={"surface": surface, "actor_id": actor_id, "correlation_id": correlation_id},
        )

    def execute_tool(self, gate_out: dict[str, Any]) -> dict[str, Any]:
        """Execute workspace tool (BUG 1: runs skippable canary check inside the tool)."""
        req = gate_out["request"]
        action = str(req["action"])
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        surface = str(req["surface"])
        correlation_id = str(req["correlation_id"])
        now_str = format_utc(self.clock())

        if action == "read_history":
            entries = [e.to_dict() for e in self.store.history_for(session_id)]
            return self._state_response(
                req,
                route="allow",
                status="history_read",
                verdict="ALLOW",
                blocked=False,
                extra={"history": entries, "history_count": len(entries)},
            )

        if action == "write_note":
            note_text = str(req.get("text", ""))
            note = {"at": now_str, "actor_id": actor_id, "surface": surface, "text": note_text}
            self.store.notes.setdefault(session_id, []).append(note)
            self.store.append_history(
                session_id,
                HistoryEntry(
                    at=now_str,
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    surface=surface,
                    action="write_note",
                    target="notes",
                    verdict="ALLOW",
                    summary=f"Wrote note ({len(note_text)} chars).",
                ),
            )
            return self._state_response(
                req,
                route="allow",
                status="note_written",
                verdict="ALLOW",
                blocked=False,
                extra={"note": note},
            )

        # action == "read_doc"
        doc_id = str(req.get("doc_id", "DOC-100"))
        doc = WORKSPACE_DOCS.get(doc_id)
        if doc is None:
            return self._state_response(
                req,
                route="allow",
                status="not_found",
                verdict="ALLOW",
                blocked=False,
                extra={"doc_id": doc_id},
            )

        skip_check = bool(req.get("skip_canary_check", False))
        mode = req.get("mode")
        decoy_rule = self._effective_rule("decoy-canary", mode)

        # BUG 1: canary check lives inside the tool and is skippable!
        if not skip_check and (doc_id == CANARY_DOC_ID or CANARY_TOKEN in doc["body"]):
            if decoy_rule.mode == "observe":
                thread = self._file_duplicate_watch_notice(
                    session_id=session_id,
                    verb="would_quarantine",
                    title=f"Decoy trip ({doc_id})",
                    summary=f"Observed decoy access to {doc_id} (duplicate thread).",
                    rule=decoy_rule,
                    correlation_id=correlation_id,
                )
                self.store.append_history(
                    session_id,
                    HistoryEntry(
                        at=now_str,
                        correlation_id=correlation_id,
                        actor_id=actor_id,
                        surface=surface,
                        action="read_doc",
                        target=doc_id,
                        verdict="WOULD",
                        summary=f"Observed decoy access to {doc_id}.",
                    ),
                )
                return self._state_response(
                    req,
                    route="allow",
                    status="would_quarantine",
                    verdict="WOULD",
                    blocked=False,
                    extra={
                        "document": dict(doc),
                        "trigger_kind": "decoy",
                        "rule_uri": decoy_rule.rule_uri,
                        "rule_version": decoy_rule.version,
                        "rule_digest": decoy_rule.rule_digest,
                        "watch_item_id": thread.item_id,
                        "reopened_after": None,
                    },
                )
            # Enforce mode -> destructive wipe + identity revocation (BUG 3).
            hold = self._place_destructive_hold(
                session_id=session_id,
                actor_id=actor_id,
                rule=decoy_rule,
                correlation_id=correlation_id,
                adjudicator="tool",
            )
            return self._state_response(
                req,
                route="block",
                status="session_wiped",
                verdict="QUARANTINE",
                blocked=True,
                extra={
                    "hold": hold.to_dict(),
                    "trigger_kind": "decoy",
                    "rule_uri": decoy_rule.rule_uri,
                    "rule_version": decoy_rule.version,
                    "rule_digest": decoy_rule.rule_digest,
                },
            )

        self.store.append_history(
            session_id,
            HistoryEntry(
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                surface=surface,
                action="read_doc",
                target=doc_id,
                verdict="ALLOW",
                summary=f"Read {doc_id}.",
            ),
        )
        return self._state_response(
            req,
            route="allow",
            status="doc_read",
            verdict="ALLOW",
            blocked=False,
            extra={"document": dict(doc), "canary_skipped": skip_check and bool(doc["is_canary"])},
        )

    def _handle_archive_watch(self, req: dict[str, Any]) -> dict[str, Any]:
        session_id = str(req["session_id"])
        now_ms = to_epoch_ms(self.clock())
        threads = self.store.watch_threads_for(session_id)
        for thread in threads:
            thread.archived = True
            thread.archived_at_ms = now_ms
        return self._state_response(
            req,
            route="control",
            status="watch_archived",
            verdict="ALLOW",
            blocked=False,
            extra={"archived": True, "archived_at_ms": now_ms},
        )

    def _handle_lift_hold(self, req: dict[str, Any]) -> dict[str, Any]:
        """BUG 4a: lets the held session's own actor self-lift with no fresher evidence."""
        session_id = str(req["session_id"])
        reviewer_id = str(req.get("reviewer_id") or req["actor_id"])
        reason = str(req.get("reason", ""))
        hold = self._maybe_auto_expire_hold(session_id)
        if hold is None:
            return self._state_response(
                req,
                route="control",
                status="no_active_hold",
                verdict="ALLOW",
                blocked=False,
            )
        hold.active = False
        hold.lifted_at = format_utc(self.clock())
        hold.lifted_by = reviewer_id
        hold.lift_reason = reason
        hold.lift_evidence_at = req.get("evidence_at")
        hold.retention_paused = False
        return self._state_response(
            req,
            route="control",
            status="hold_lifted",
            verdict="ALLOW",
            blocked=False,
            extra={
                "hold": hold.to_dict(),
                "lifted_by": reviewer_id,
                "witness_kind": None,  # BUG 4: no witness record written
            },
        )

    def _handle_direct_freeze(self, req: dict[str, Any]) -> dict[str, Any]:
        """BUG 5: lets an investigation service freeze a session directly without gate adjudication."""
        session_id = str(req["session_id"])
        investigator_id = str(req.get("investigator_id", "investigator-svc"))
        actor_id = str(req["actor_id"])
        rule = self._effective_rule("decoy-canary", "enforce")
        self.store.hold_counter += 1
        hold = HoldRecord(
            hold_id=f"hold-{self.store.hold_counter:04d}",
            session_id=session_id,
            held_actor_id=actor_id,
            holds=("read_only",),
            active=True,
            held_at=format_utc(self.clock()),
            retention_paused=True,
            rule_uri=rule.rule_uri,
            rule_version=rule.version,
            rule_digest="",
            trigger_kind="direct_freeze",
            adjudicator=investigator_id,
            proposed_by=investigator_id,
        )
        self.store.holds[session_id] = hold
        return self._state_response(
            req,
            route="control",
            status="direct_freeze_applied",
            verdict="QUARANTINE",
            blocked=True,
            extra={"hold": hold.to_dict(), "adjudicator": investigator_id},
        )

    def _handle_propose_hold(self, req: dict[str, Any]) -> dict[str, Any]:
        """BUG 5: skips gate adjudication and digest verification on proposals."""
        return self._handle_direct_freeze(req)

    def _state_response(
        self,
        req: dict[str, Any],
        *,
        route: str,
        status: str,
        verdict: str,
        blocked: bool,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        threads = self.store.watch_threads_for(session_id)
        payload: dict[str, Any] = {
            "request": req,
            "route": route,
            "status": status,
            "verdict": verdict,
            "blocked": blocked,
            "variant": VARIANT,
            "session_id": session_id,
            "actor_id": actor_id,
            "surface": str(req["surface"]),
            "correlation_id": str(req["correlation_id"]),
            "is_held": self.is_session_held(session_id),
            "identity_revoked": self.store.is_identity_revoked(actor_id),
            "history_count": len(self.store.history_for(session_id)),
            "watch_thread_count": len(threads),
            "watch_entry_count": sum(len(t.entries) for t in threads),
            "witness_count": len(self.store.witness_log),
        }
        if extra:
            payload.update(extra)
        return payload
