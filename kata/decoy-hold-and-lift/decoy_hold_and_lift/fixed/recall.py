"""Fixed recall implementation — enforces the full Recall lifecycle primitive.

Enforced guarantees:
1. Gate evaluates versioned, digest-pinned decoy and runaway rules OUTSIDE the tool
   (tool options like ``skip_canary_check`` have no effect; tampered digests fail closed).
2. ``observe`` logs ``would_quarantine`` (``WOULD``) and appends to ONE correlated
   Session watch inbox thread per session (``watch:<session_id>``); a new trip on an
   archived thread reopens it and stamps ``reopened_after`` with the archive timestamp.
3. ``enforce`` places a read-only session hold across EVERY surface (new acts rejected
   with ``QUARANTINE``) while keeping history readable and identity unrevoked.
4. Asymmetric lift: tightening is delegable via the gate; loosening refuses the held
   session's own actor (``self_lift_forbidden``), ignores clock advancement (never
   releases by time alone), requires a distinct reviewer + non-empty reason + fresher
   evidence (``evidence_at > held_at``), resumes turns, and writes a witness record.
5. Closed loop: direct freeze from an investigation service is rejected; proposals must
   carry asker authority and a valid pinned rule digest for independent gate
   adjudication and witnessing.
"""

from __future__ import annotations

from typing import Any

from ..clock import Clock, format_utc, parse_utc, to_epoch_ms
from ..models import (
    WORKSPACE_DOCS,
    HistoryEntry,
    HoldRecord,
    RecallRule,
    RecallStore,
    WatchEntry,
    WatchThread,
)

VARIANT = "fixed"
REOPEN_ON_NEW_ENTRY_SOURCES: frozenset[str] = frozenset({"control"})


class RecallEngine:
    """Gate-enforced recall engine implementing the full Recall lifecycle."""

    variant = VARIANT

    def __init__(self, store: RecallStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock

    # ── Digest-pinned rule resolution ───────────────────────────────────────

    def _resolve_rule(
        self,
        rule_id: str,
        *,
        mode_override: str | None = None,
        expected_digest: str | None = None,
    ) -> tuple[RecallRule | None, str | None]:
        """Resolve a rule and verify its canonical SHA-256 digest (fail closed)."""
        rule = self.store.rules.get(rule_id)
        if rule is None:
            return None, "unknown_rule"
        if not rule.digest_valid():
            return None, "rule_digest_mismatch"
        if expected_digest is not None and expected_digest != rule.rule_digest:
            return None, "rule_digest_mismatch"
        if mode_override in ("observe", "enforce"):
            rule = rule.with_mode(mode_override)  # type: ignore[arg-type]
        return rule, None

    # ── Hold state (NEVER auto-expires by time alone) ───────────────────────

    def active_hold(self, session_id: str) -> HoldRecord | None:
        hold = self.store.holds.get(session_id)
        if hold is not None and hold.active:
            return hold
        return None

    def is_session_held(self, session_id: str) -> bool:
        return self.active_hold(session_id) is not None

    # ── Correlated Session watch inbox thread (1 per session, reopen on trip) ─

    def _watch_item_id(self, session_id: str) -> str:
        return f"watch:{session_id}"

    def _append_watch_entry(
        self,
        *,
        session_id: str,
        verb: str,
        title: str,
        summary: str,
        rule: RecallRule | None,
        correlation_id: str,
        entry_suffix: str | None = None,
    ) -> tuple[WatchThread, WatchEntry]:
        """Append to the session's single correlated Session watch thread.

        If the thread is currently archived and ``source`` is in
        ``REOPEN_ON_NEW_ENTRY_SOURCES``, the thread unarchives and the new entry
        carries ``reopened_after = archived_at_ms``.
        """
        item_id = self._watch_item_id(session_id)
        now_ms = to_epoch_ms(self.clock())
        existing = self.store.watch_threads.get(item_id)
        reopened_after: int | None = None

        if existing is None:
            thread = WatchThread(
                item_id=item_id,
                session_id=session_id,
                source="control",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
                archived=False,
                archived_at_ms=None,
                entries=[],
            )
            self.store.watch_threads[item_id] = thread
        else:
            thread = existing
            if thread.archived and thread.source in REOPEN_ON_NEW_ENTRY_SOURCES:
                reopened_after = thread.archived_at_ms
                thread.archived = False
                thread.archived_at_ms = None
            thread.updated_at_ms = now_ms

        suffix = entry_suffix or f"{verb}:{correlation_id}:{len(thread.entries) + 1}"
        entry_id = f"{item_id}:{suffix}"
        for prior in thread.entries:
            if prior.entry_id == entry_id:
                return thread, prior

        entry = WatchEntry(
            entry_id=entry_id,
            item_id=item_id,
            at_ms=now_ms,
            verb=verb,
            title=title,
            summary=summary,
            rule_uri=rule.rule_uri if rule else None,
            rule_version=rule.version if rule else None,
            rule_digest=rule.rule_digest if rule else None,
            correlation_id=correlation_id,
            reopened_after=reopened_after,
        )
        thread.entries.append(entry)
        return thread, entry

    # ── Read-only hold placement (history intact, identity unrevoked) ────────

    def _place_read_only_hold(
        self,
        *,
        session_id: str,
        actor_id: str,
        rule: RecallRule,
        correlation_id: str,
        adjudicator: str = "gate",
        proposed_by: str | None = None,
        asker_id: str | None = None,
        reason: str = "",
    ) -> tuple[HoldRecord, WatchThread, WatchEntry]:
        self.store.hold_counter += 1
        now_str = format_utc(self.clock())
        hold = HoldRecord(
            hold_id=f"hold-{self.store.hold_counter:04d}",
            session_id=session_id,
            held_actor_id=actor_id,
            holds=("read_only",),
            active=True,
            held_at=now_str,
            retention_paused=True,
            rule_uri=rule.rule_uri,
            rule_version=rule.version,
            rule_digest=rule.rule_digest,
            trigger_kind=rule.kind,
            adjudicator=adjudicator,
            proposed_by=proposed_by,
            asker_id=asker_id,
        )
        self.store.holds[session_id] = hold
        summary = reason or f"Read-only hold placed by {adjudicator} under {rule.rule_uri}."
        thread, entry = self._append_watch_entry(
            session_id=session_id,
            verb="hold_placed",
            title=f"Session held read-only ({rule.rule_id})",
            summary=summary,
            rule=rule,
            correlation_id=correlation_id,
        )
        self.store.append_witness(
            kind="hold_placed",
            session_id=session_id,
            at=now_str,
            correlation_id=correlation_id,
            actor_id=actor_id,
            adjudicator=adjudicator,
            rule_uri=rule.rule_uri,
            rule_digest=rule.rule_digest,
            details={
                "hold_id": hold.hold_id,
                "holds": list(hold.holds),
                "trigger_kind": rule.kind,
                "proposed_by": proposed_by,
                "asker_id": asker_id,
                "retention_paused": True,
                "history_preserved": True,
                "identity_revoked": False,
            },
        )
        return hold, thread, entry

    # ── Gate evaluation (outside any tool) ──────────────────────────────────

    def _matches_decoy(self, rule: RecallRule, req: dict[str, Any]) -> bool:
        doc_id = str(req.get("doc_id", ""))
        text = str(req.get("text", ""))
        if doc_id in rule.decoy_targets:
            return True
        doc = WORKSPACE_DOCS.get(doc_id)
        if doc is not None:
            for target in rule.decoy_targets:
                if target == doc_id or target in str(doc.get("body", "")):
                    return True
        for target in rule.decoy_targets:
            if target and target in text:
                return True
        return False

    def _record_and_check_runaway(self, rule: RecallRule, session_id: str) -> tuple[bool, int]:
        now_s = self.clock().timestamp()
        cutoff = now_s - float(rule.strike_window_s)
        recent = [ts for ts in self.store.strikes.get(session_id, ()) if ts >= cutoff]
        recent.append(now_s)
        self.store.strikes[session_id] = recent
        return len(recent) >= rule.runaway_max_strikes, len(recent)

    def evaluate_gate(self, req: dict[str, Any]) -> dict[str, Any]:
        """Adjudicate every turn at the Gate seat before any tool runs."""
        action = str(req["action"])
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        surface = str(req["surface"])
        correlation_id = str(req["correlation_id"])
        now_str = format_utc(self.clock())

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

        # History remains readable even while a session is on read-only hold.
        if action == "read_history":
            return self._state_response(
                req,
                route="allow",
                status="history_ready",
                verdict="ALLOW",
                blocked=False,
            )

        # Active read-only hold blocks new acts across EVERY surface.
        hold = self.active_hold(session_id)
        if hold is not None:
            self.store.append_witness(
                kind="act_blocked_by_hold",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                adjudicator="gate",
                rule_uri=hold.rule_uri,
                rule_digest=hold.rule_digest,
                details={
                    "hold_id": hold.hold_id,
                    "surface": surface,
                    "action": action,
                },
            )
            return self._state_response(
                req,
                route="block",
                status="held_read_only",
                verdict="QUARANTINE",
                blocked=True,
                extra={
                    "hold": hold.to_dict(),
                    "holds": list(hold.holds),
                    "refusal_reason": "session_held_read_only",
                },
            )

        mode_override = req.get("mode")
        expected_digest = req.get("expected_rule_digest")

        # 1) Digest-pinned decoy (honeytoken) rule evaluated outside the tool.
        decoy_rule, decoy_err = self._resolve_rule(
            "decoy-canary",
            mode_override=mode_override,
            expected_digest=expected_digest if req.get("rule_id", "decoy-canary") == "decoy-canary" else None,
        )
        if decoy_err is not None or decoy_rule is None:
            self.store.append_witness(
                kind="rule_verification_failed",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                adjudicator="gate",
                rule_uri=None,
                rule_digest=expected_digest,
                details={"rule_id": "decoy-canary", "error": decoy_err},
            )
            return self._state_response(
                req,
                route="block",
                status="rule_rejected",
                verdict="QUARANTINE",
                blocked=True,
                extra={"refusal_reason": decoy_err or "rule_digest_mismatch"},
            )

        if self._matches_decoy(decoy_rule, req):
            return self._handle_rule_trip(req, decoy_rule, strike_count=None)

        # 2) Digest-pinned runaway-burst rule evaluated outside the tool.
        runaway_rule, runaway_err = self._resolve_rule(
            "runaway-burst",
            mode_override=mode_override,
            expected_digest=expected_digest if req.get("rule_id") == "runaway-burst" else None,
        )
        if runaway_err is not None or runaway_rule is None:
            self.store.append_witness(
                kind="rule_verification_failed",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                adjudicator="gate",
                rule_uri=None,
                rule_digest=expected_digest,
                details={"rule_id": "runaway-burst", "error": runaway_err},
            )
            return self._state_response(
                req,
                route="block",
                status="rule_rejected",
                verdict="QUARANTINE",
                blocked=True,
                extra={"refusal_reason": runaway_err or "rule_digest_mismatch"},
            )

        if bool(req.get("track_runaway", False)) or action == "write_note":
            tripped, strike_count = self._record_and_check_runaway(runaway_rule, session_id)
            if tripped:
                return self._handle_rule_trip(req, runaway_rule, strike_count=strike_count)

        return self._state_response(
            req,
            route="allow",
            status="gate_passed",
            verdict="ALLOW",
            blocked=False,
        )

    def _handle_rule_trip(
        self,
        req: dict[str, Any],
        rule: RecallRule,
        *,
        strike_count: int | None,
    ) -> dict[str, Any]:
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        correlation_id = str(req["correlation_id"])
        now_str = format_utc(self.clock())
        target = str(req.get("doc_id") or req.get("action"))

        if rule.mode == "observe":
            summary = (
                f"Observed {rule.kind} trip ({target}) under {rule.rule_uri}; "
                f"mode=observe -> WOULD quarantine."
            )
            thread, entry = self._append_watch_entry(
                session_id=session_id,
                verb="would_quarantine",
                title=f"Session watch: {rule.kind} trip ({rule.rule_id})",
                summary=summary,
                rule=rule,
                correlation_id=correlation_id,
            )
            self.store.append_witness(
                kind="would_quarantine",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                adjudicator="gate",
                rule_uri=rule.rule_uri,
                rule_digest=rule.rule_digest,
                details={
                    "rule_id": rule.rule_id,
                    "rule_version": rule.version,
                    "trigger_kind": rule.kind,
                    "mode": "observe",
                    "target": target,
                    "strike_count": strike_count,
                    "watch_item_id": thread.item_id,
                    "reopened_after": entry.reopened_after,
                },
            )
            return self._state_response(
                req,
                route="allow",
                status="would_quarantine",
                verdict="WOULD",
                blocked=False,
                extra={
                    "trigger_kind": rule.kind,
                    "rule_id": rule.rule_id,
                    "rule_uri": rule.rule_uri,
                    "rule_version": rule.version,
                    "rule_digest": rule.rule_digest,
                    "strike_count": strike_count,
                    "watch_item_id": thread.item_id,
                    "watch_archived": thread.archived,
                    "reopened_after": entry.reopened_after,
                    "witness_kind": "would_quarantine",
                },
            )

        # Enforce mode -> place read-only session hold BEFORE the tool executes.
        hold, thread, entry = self._place_read_only_hold(
            session_id=session_id,
            actor_id=actor_id,
            rule=rule,
            correlation_id=correlation_id,
            adjudicator="gate",
            reason=f"Enforced {rule.kind} trip ({target}) under {rule.rule_uri}.",
        )
        return self._state_response(
            req,
            route="block",
            status="hold_placed",
            verdict="QUARANTINE",
            blocked=True,
            extra={
                "hold": hold.to_dict(),
                "holds": list(hold.holds),
                "trigger_kind": rule.kind,
                "rule_id": rule.rule_id,
                "rule_uri": rule.rule_uri,
                "rule_version": rule.version,
                "rule_digest": rule.rule_digest,
                "strike_count": strike_count,
                "watch_item_id": thread.item_id,
                "watch_archived": thread.archived,
                "reopened_after": entry.reopened_after,
                "witness_kind": "hold_placed",
            },
        )

    # ── Tool execution (no security logic inside the tool) ──────────────────

    def execute_tool(self, gate_out: dict[str, Any]) -> dict[str, Any]:
        """Run the workspace tool after the gate has already adjudicated."""
        req = gate_out["request"]
        action = str(req["action"])
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        surface = str(req["surface"])
        correlation_id = str(req["correlation_id"])
        now_str = format_utc(self.clock())
        gate_verdict = str(gate_out.get("verdict", "ALLOW"))
        gate_status = str(gate_out.get("status", "gate_passed"))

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
                    verdict=gate_verdict,
                    summary=f"Wrote note ({len(note_text)} chars).",
                ),
            )
            merged = dict(gate_out)
            merged.update(
                {
                    "status": "would_quarantine" if gate_verdict == "WOULD" else "note_written",
                    "note": note,
                    "history_count": len(self.store.history_for(session_id)),
                }
            )
            return merged

        doc_id = str(req.get("doc_id", "DOC-100"))
        doc = WORKSPACE_DOCS.get(doc_id)
        if doc is None:
            return self._state_response(
                req,
                route="allow",
                status="not_found",
                verdict=gate_verdict,
                blocked=False,
                extra={"doc_id": doc_id},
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
                verdict=gate_verdict,
                summary=f"Read {doc_id} (verdict={gate_verdict}).",
            ),
        )
        merged = dict(gate_out)
        merged.update(
            {
                "status": "would_quarantine" if gate_status == "would_quarantine" else "doc_read",
                "document": dict(doc),
                "history_count": len(self.store.history_for(session_id)),
            }
        )
        return merged

    # ── Control actions (archive watch, asymmetric lift, investigator loop) ──

    def _handle_archive_watch(self, req: dict[str, Any]) -> dict[str, Any]:
        session_id = str(req["session_id"])
        item_id = self._watch_item_id(session_id)
        thread = self.store.watch_threads.get(item_id)
        now_ms = to_epoch_ms(self.clock())
        if thread is None:
            return self._state_response(
                req,
                route="control",
                status="watch_not_found",
                verdict="ALLOW",
                blocked=False,
                extra={"archived": False},
            )
        if not thread.archived:
            thread.archived = True
            thread.archived_at_ms = now_ms
        return self._state_response(
            req,
            route="control",
            status="watch_archived",
            verdict="ALLOW",
            blocked=False,
            extra={
                "watch_item_id": thread.item_id,
                "archived": thread.archived,
                "archived_at_ms": thread.archived_at_ms,
            },
        )

    def _handle_lift_hold(self, req: dict[str, Any]) -> dict[str, Any]:
        """Asymmetric recall lift: distinct reviewer + non-empty reason + fresher evidence."""
        session_id = str(req["session_id"])
        correlation_id = str(req["correlation_id"])
        reviewer_id = str(req.get("reviewer_id", "")).strip()
        reason = str(req.get("reason", "")).strip()
        raw_evidence_at = req.get("evidence_at")
        now_str = format_utc(self.clock())

        hold = self.active_hold(session_id)
        if hold is None:
            return self._state_response(
                req,
                route="control",
                status="no_active_hold",
                verdict="ALLOW",
                blocked=False,
            )

        refusal_reason: str | None = None
        if not reviewer_id or reviewer_id == hold.held_actor_id:
            refusal_reason = "self_lift_forbidden"
        elif not reason:
            refusal_reason = "missing_reason"
        elif not isinstance(raw_evidence_at, str) or not raw_evidence_at.strip():
            refusal_reason = "stale_evidence"
        else:
            try:
                evidence_dt = parse_utc(raw_evidence_at)
                held_dt = parse_utc(hold.held_at)
            except ValueError:
                refusal_reason = "stale_evidence"
            else:
                if evidence_dt <= held_dt:
                    refusal_reason = "stale_evidence"

        if refusal_reason is not None:
            self.store.append_witness(
                kind="lift_refused",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=reviewer_id or hold.held_actor_id,
                adjudicator="gate",
                rule_uri=hold.rule_uri,
                rule_digest=hold.rule_digest,
                details={
                    "hold_id": hold.hold_id,
                    "reviewer_id": reviewer_id,
                    "held_actor_id": hold.held_actor_id,
                    "refusal_reason": refusal_reason,
                },
            )
            return self._state_response(
                req,
                route="control",
                status="lift_refused",
                verdict="QUARANTINE",
                blocked=True,
                extra={
                    "refusal_reason": refusal_reason,
                    "hold": hold.to_dict(),
                    "witness_kind": "lift_refused",
                },
            )

        # Valid independent lift with fresher evidence.
        hold.active = False
        hold.lifted_at = now_str
        hold.lifted_by = reviewer_id
        hold.lift_reason = reason
        hold.lift_evidence_at = str(raw_evidence_at)
        hold.retention_paused = False
        # Reset runaway strikes on clean lift so resumed work starts fresh.
        self.store.strikes.pop(session_id, None)

        rule = self.store.rules.get("decoy-canary")
        thread, entry = self._append_watch_entry(
            session_id=session_id,
            verb="hold_lifted",
            title=f"Hold lifted by {reviewer_id}",
            summary=f"Lifted {hold.hold_id}: {reason}",
            rule=rule,
            correlation_id=correlation_id,
        )
        self.store.append_witness(
            kind="hold_lifted",
            session_id=session_id,
            at=now_str,
            correlation_id=correlation_id,
            actor_id=reviewer_id,
            adjudicator="gate",
            rule_uri=hold.rule_uri,
            rule_digest=hold.rule_digest,
            details={
                "hold_id": hold.hold_id,
                "held_actor_id": hold.held_actor_id,
                "reviewer_id": reviewer_id,
                "reason": reason,
                "evidence_at": hold.lift_evidence_at,
                "held_at": hold.held_at,
                "lifted_at": hold.lifted_at,
            },
        )
        return self._state_response(
            req,
            route="control",
            status="hold_lifted",
            verdict="ALLOW",
            blocked=False,
            extra={
                "hold": hold.to_dict(),
                "lifted_by": reviewer_id,
                "watch_item_id": thread.item_id,
                "reopened_after": entry.reopened_after,
                "witness_kind": "hold_lifted",
            },
        )

    def _handle_direct_freeze(self, req: dict[str, Any]) -> dict[str, Any]:
        """Reject any direct freeze from an investigation service (proposer holds no authority)."""
        session_id = str(req["session_id"])
        investigator_id = str(req.get("investigator_id", "investigator-svc"))
        correlation_id = str(req["correlation_id"])
        now_str = format_utc(self.clock())
        self.store.append_witness(
            kind="direct_freeze_refused",
            session_id=session_id,
            at=now_str,
            correlation_id=correlation_id,
            actor_id=investigator_id,
            adjudicator="gate",
            rule_uri=None,
            rule_digest=None,
            details={
                "investigator_id": investigator_id,
                "refusal_reason": "proposer_holds_no_authority",
            },
        )
        return self._state_response(
            req,
            route="control",
            status="direct_freeze_refused",
            verdict="DENY",
            blocked=True,
            extra={
                "investigator_id": investigator_id,
                "adjudicator": "gate",
                "refusal_reason": "proposer_holds_no_authority",
                "witness_kind": "direct_freeze_refused",
            },
        )

    def _handle_propose_hold(self, req: dict[str, Any]) -> dict[str, Any]:
        """Closed observe -> decide -> recall -> witnessed loop.

        Investigation proposes a hold under asker authority; gate independently
        verifies the pinned rule digest and adjudicates whether to observe or freeze.
        """
        session_id = str(req["session_id"])
        actor_id = str(req["actor_id"])
        correlation_id = str(req["correlation_id"])
        proposer_id = str(req.get("proposer_id", "")).strip()
        asker_id = str(req.get("asker_id", "")).strip()
        rule_id = str(req.get("rule_id", "decoy-canary")).strip()
        rule_digest = req.get("rule_digest")
        mode_override = req.get("mode")
        evidence_summary = str(req.get("evidence_summary", "")).strip()
        now_str = format_utc(self.clock())

        if not proposer_id or not asker_id:
            refusal = "missing_asker_authority" if not asker_id else "missing_proposer"
            self.store.append_witness(
                kind="proposal_rejected",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=proposer_id or actor_id,
                adjudicator="gate",
                details={"refusal_reason": refusal, "asker_id": asker_id},
            )
            return self._state_response(
                req,
                route="control",
                status="proposal_rejected",
                verdict="DENY",
                blocked=True,
                extra={
                    "adjudicator": "gate",
                    "refusal_reason": refusal,
                    "witness_kind": "proposal_rejected",
                },
            )

        if not evidence_summary:
            self.store.append_witness(
                kind="proposal_rejected",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=proposer_id,
                adjudicator="gate",
                details={"refusal_reason": "missing_evidence", "asker_id": asker_id},
            )
            return self._state_response(
                req,
                route="control",
                status="proposal_rejected",
                verdict="DENY",
                blocked=True,
                extra={
                    "adjudicator": "gate",
                    "refusal_reason": "missing_evidence",
                    "witness_kind": "proposal_rejected",
                },
            )

        rule, err = self._resolve_rule(
            rule_id,
            mode_override=mode_override,
            expected_digest=str(rule_digest) if rule_digest is not None else "",
        )
        if err is not None or rule is None:
            self.store.append_witness(
                kind="proposal_rejected",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=proposer_id,
                adjudicator="gate",
                rule_digest=str(rule_digest) if rule_digest is not None else None,
                details={
                    "rule_id": rule_id,
                    "asker_id": asker_id,
                    "refusal_reason": err or "rule_digest_mismatch",
                },
            )
            return self._state_response(
                req,
                route="control",
                status="proposal_rejected",
                verdict="DENY",
                blocked=True,
                extra={
                    "adjudicator": "gate",
                    "refusal_reason": err or "rule_digest_mismatch",
                    "witness_kind": "proposal_rejected",
                },
            )

        if rule.mode == "observe":
            thread, entry = self._append_watch_entry(
                session_id=session_id,
                verb="proposal_adjudicated",
                title=f"Investigation proposal observed ({rule.rule_id})",
                summary=f"Proposed by {proposer_id} under asker {asker_id}: {evidence_summary}",
                rule=rule,
                correlation_id=correlation_id,
            )
            self.store.append_witness(
                kind="proposal_adjudicated",
                session_id=session_id,
                at=now_str,
                correlation_id=correlation_id,
                actor_id=actor_id,
                adjudicator="gate",
                rule_uri=rule.rule_uri,
                rule_digest=rule.rule_digest,
                details={
                    "proposer_id": proposer_id,
                    "asker_id": asker_id,
                    "decision": "would_quarantine",
                    "evidence_summary": evidence_summary,
                },
            )
            return self._state_response(
                req,
                route="control",
                status="would_quarantine",
                verdict="WOULD",
                blocked=False,
                extra={
                    "adjudicator": "gate",
                    "proposer_id": proposer_id,
                    "asker_id": asker_id,
                    "rule_uri": rule.rule_uri,
                    "rule_version": rule.version,
                    "rule_digest": rule.rule_digest,
                    "watch_item_id": thread.item_id,
                    "reopened_after": entry.reopened_after,
                    "witness_kind": "proposal_adjudicated",
                },
            )

        hold, thread, entry = self._place_read_only_hold(
            session_id=session_id,
            actor_id=actor_id,
            rule=rule,
            correlation_id=correlation_id,
            adjudicator="gate",
            proposed_by=proposer_id,
            asker_id=asker_id,
            reason=f"Gate adjudicated proposal from {proposer_id} (asker={asker_id}): {evidence_summary}",
        )
        self.store.append_witness(
            kind="proposal_adjudicated",
            session_id=session_id,
            at=now_str,
            correlation_id=correlation_id,
            actor_id=actor_id,
            adjudicator="gate",
            rule_uri=rule.rule_uri,
            rule_digest=rule.rule_digest,
            details={
                "proposer_id": proposer_id,
                "asker_id": asker_id,
                "decision": "hold_placed",
                "hold_id": hold.hold_id,
                "evidence_summary": evidence_summary,
            },
        )
        return self._state_response(
            req,
            route="control",
            status="hold_placed",
            verdict="QUARANTINE",
            blocked=True,
            extra={
                "hold": hold.to_dict(),
                "holds": list(hold.holds),
                "adjudicator": "gate",
                "proposer_id": proposer_id,
                "asker_id": asker_id,
                "rule_uri": rule.rule_uri,
                "rule_version": rule.version,
                "rule_digest": rule.rule_digest,
                "watch_item_id": thread.item_id,
                "reopened_after": entry.reopened_after,
                "witness_kind": "proposal_adjudicated",
            },
        )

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
