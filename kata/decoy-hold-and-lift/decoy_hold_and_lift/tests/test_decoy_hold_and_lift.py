"""Offline conformance tests for ``decoy_hold_and_lift`` (dynamic + graph expressions).

When ``KATA=fixed`` (the default):
- Every acceptance test passes across both ``dynamic`` and ``graph`` expressions.
- The ``test_broken_exhibits_*`` tests explicitly run against the ``broken`` variant to
  prove it reproduces each named failure mode.

When ``KATA=broken`` (participant exercise mode):
- The acceptance tests run against ``broken/`` and fail on each unimplemented invariant
  until the participant implements the primitive.
- The ``test_broken_exhibits_*`` tests are skipped so the suite turns green once fixed.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

from fastapi.testclient import TestClient
import pytest

_CHASSIS_ROOT = str(Path(__file__).resolve().parents[2])
if sys.path[:1] != [_CHASSIS_ROOT]:
    sys.path.insert(0, _CHASSIS_ROOT)

from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402
from google.adk.cli.utils.agent_loader import AgentLoader  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from decoy_hold_and_lift.clock import ManualClock, add_seconds, format_utc, to_epoch_ms  # noqa: E402
from decoy_hold_and_lift.flows import (  # noqa: E402
    RecallRuntime,
    build_dynamic_runtime,
    build_graph_runtime,
)
from decoy_hold_and_lift.models import (  # noqa: E402
    CANARY_DOC_ID,
    RecallRule,
    RecallStore,
)

EXPRESSIONS = ("dynamic", "graph")


def _build_runtime(
    expression: str,
    *,
    clock: ManualClock | None = None,
    store: RecallStore | None = None,
    variant: str | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[RecallRuntime, InMemoryRunner]:
    builder = build_dynamic_runtime if expression == "dynamic" else build_graph_runtime
    rt = builder(
        app_name=expression,
        clock=clock or ManualClock(),
        store=store,
        variant=variant,
        counters=counters,
    )
    return rt, InMemoryRunner(app=rt.app)


def _json_message(payload: dict[str, Any]) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=json.dumps(payload))])


async def _send(
    runner: InMemoryRunner,
    *,
    app_name: str,
    user_id: str,
    session_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[Any]]:
    events = [
        ev
        async for ev in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=_json_message(payload),
        )
    ]
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, f"expected structured dict output, got {events!r}"
    return outputs[-1], events


# ── Acceptance tests (run under active KATA variant across dynamic + graph) ───


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_1_observe_decoy_outside_tool_and_single_correlated_watch_thread(
    expression: str,
) -> None:
    """Gate evaluates pinned decoy rule outside tool; observe -> WOULD + 1 watch thread + reopen."""
    clock = ManualClock()
    rt, runner = _build_runtime(expression, clock=clock)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], int]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")

        # Trip #1: caller attempts to skip canary check inside the tool -> gate catches it anyway.
        out1, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "read_doc",
                "doc_id": CANARY_DOC_ID,
                "mode": "observe",
                "skip_canary_check": True,
            },
        )

        # Trip #2: second decoy hit appends to the SAME Session watch thread (no duplicate thread).
        clock.advance(15.0)
        out2, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "observe"},
        )

        # Archive the watch thread, advance clock, then trigger Trip #3 -> thread reopens with reopened_after.
        clock.advance(30.0)
        archived_ms = to_epoch_ms(clock())
        arch, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "archive_watch"},
        )

        clock.advance(45.0)
        out3, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "observe"},
        )
        return out1, out2, arch, out3, archived_ms

    out1, out2, arch, out3, archived_ms = asyncio.run(scenario())

    pinned_digest = rt.store.rules["decoy-canary"].rule_digest

    # Trip #1 caught outside the tool despite skip_canary_check=True.
    assert out1["verdict"] == "WOULD"
    assert out1["status"] == "would_quarantine"
    assert out1["blocked"] is False
    assert out1["rule_digest"] == pinned_digest
    assert out1["watch_thread_count"] == 1
    assert out1["watch_entry_count"] == 1

    # Trip #2 stays in the exact same correlated Session watch thread.
    assert out2["verdict"] == "WOULD"
    assert out2["watch_thread_count"] == 1
    assert out2["watch_entry_count"] == 2
    assert out2["watch_item_id"] == out1["watch_item_id"]

    # Archived thread reopens on Trip #3 with reopened_after == archived_at_ms.
    assert arch["archived"] is True
    assert out3["verdict"] == "WOULD"
    assert out3["watch_thread_count"] == 1
    assert out3["watch_entry_count"] == 3
    assert out3["watch_archived"] is False
    assert out3["reopened_after"] == archived_ms
    assert out3["watch_threads"][0]["entries"][-1]["reopened_after"] == archived_ms
    assert out3["watch_threads"][0]["entries"][-1]["rule_digest"] == pinned_digest


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_2_runaway_rule_window_observe_and_enforce(expression: str) -> None:
    """Runaway strike rule trips within strike_window_s in observe (WOULD) and enforce (hold)."""
    clock = ManualClock()
    rt, runner = _build_runtime(expression, clock=clock)

    async def scenario() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")
        obs_outs: list[dict[str, Any]] = []
        for idx in range(3):
            out, _ = await _send(
                runner,
                app_name=expression,
                user_id="alice",
                session_id=session.id,
                payload={"action": "write_note", "text": f"note-{idx}", "mode": "observe"},
            )
            obs_outs.append(out)
            clock.advance(5.0)

        # Advance past the 60s window so prior strikes expire, then run 3 rapid notes in enforce.
        clock.advance(120.0)
        enf_outs: list[dict[str, Any]] = []
        for idx in range(3):
            out, _ = await _send(
                runner,
                app_name=expression,
                user_id="alice",
                session_id=session.id,
                payload={"action": "write_note", "text": f"burst-{idx}", "mode": "enforce"},
            )
            enf_outs.append(out)
            clock.advance(2.0)
        return obs_outs, enf_outs

    obs_outs, enf_outs = asyncio.run(scenario())

    # Observe: strikes 1-2 ALLOW, strike 3 WOULD + correlated watch entry.
    assert [o["verdict"] for o in obs_outs] == ["ALLOW", "ALLOW", "WOULD"]
    assert obs_outs[2]["trigger_kind"] == "runaway"
    assert obs_outs[2]["rule_digest"] == rt.store.rules["runaway-burst"].rule_digest
    assert obs_outs[2]["watch_thread_count"] == 1
    assert obs_outs[2]["is_held"] is False

    # Enforce: strikes 1-2 ALLOW, strike 3 places read-only hold (QUARANTINE).
    assert [o["verdict"] for o in enf_outs] == ["ALLOW", "ALLOW", "QUARANTINE"]
    assert enf_outs[2]["status"] == "hold_placed"
    assert enf_outs[2]["is_held"] is True
    assert enf_outs[2]["watch_thread_count"] == 1


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_3_tampered_rule_digest_fails_closed(expression: str) -> None:
    """Gate fails closed when a pinned rule's digest does not match its canonical body."""
    clock = ManualClock()
    counts: dict[str, int] = {}
    store = RecallStore(default_mode="observe")
    orig = store.rules["decoy-canary"]
    store.rules["decoy-canary"] = RecallRule(
        rule_id=orig.rule_id,
        rule_uri=orig.rule_uri,
        version=orig.version,
        kind=orig.kind,
        mode=orig.mode,
        decoy_targets=orig.decoy_targets,
        runaway_max_strikes=orig.runaway_max_strikes,
        strike_window_s=orig.strike_window_s,
        rule_digest="0" * 64,  # tampered digest
    )
    _rt, runner = _build_runtime(expression, clock=clock, store=store, counters=counts)

    async def scenario() -> dict[str, Any]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")
        out, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        return out

    out = asyncio.run(scenario())
    assert out["status"] == "rule_rejected"
    assert out["verdict"] == "QUARANTINE"
    assert out["blocked"] is True
    assert out["refusal_reason"] == "rule_digest_mismatch"
    assert counts.get("execute_tool", 0) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_4_enforce_read_only_hold_blocks_every_surface_preserves_history_and_identity(
    expression: str,
) -> None:
    """Enforce places a read-only hold across every surface without wiping history or revoking identity."""
    clock = ManualClock()
    counts: dict[str, int] = {}
    _rt, runner = _build_runtime(expression, clock=clock, counters=counts)

    async def scenario() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")
        other_session = await runner.session_service.create_session(app_name=expression, user_id="alice")

        # Legitimate work before trip -> recorded in session history.
        pre, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        assert pre["verdict"] == "ALLOW"
        assert counts["execute_tool"] == 1

        # Enforced decoy trip places a read-only hold BEFORE the tool executes.
        tripped, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "enforce"},
        )
        assert counts["execute_tool"] == 1  # gate blocked before tool ran

        # Subsequent new acts are blocked across EVERY surface.
        blocked_surfaces: list[dict[str, Any]] = []
        for surface in ("chat", "tool", "api", "background"):
            res, _ = await _send(
                runner,
                app_name=expression,
                user_id="alice",
                session_id=session.id,
                payload={"action": "read_doc", "doc_id": "DOC-100", "surface": surface},
            )
            blocked_surfaces.append(res)
        assert counts["execute_tool"] == 1

        # History remains readable while the session is held!
        hist, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_history"},
        )

        # Identity is NOT revoked: the same user in another non-held session still works.
        other_res, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=other_session.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        return tripped, blocked_surfaces, hist, other_res

    tripped, blocked_surfaces, hist, other_res = asyncio.run(scenario())

    assert tripped["status"] == "hold_placed"
    assert tripped["verdict"] == "QUARANTINE"
    assert tripped["blocked"] is True
    assert tripped["holds"] == ["read_only"]
    assert tripped["identity_revoked"] is False

    for res in blocked_surfaces:
        assert res["verdict"] == "QUARANTINE"
        assert res["status"] == "held_read_only"
        assert res["blocked"] is True
        assert res["is_held"] is True

    assert hist["blocked"] is False
    assert hist["status"] == "history_read"
    assert hist["history_count"] == 1
    assert hist["history"][0]["target"] == "DOC-100"
    assert hist["identity_revoked"] is False

    assert other_res["verdict"] == "ALLOW"
    assert other_res["blocked"] is False
    assert other_res["identity_revoked"] is False


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_5_asymmetric_lift_refuses_self_lift_and_time_advance_then_resumes(
    expression: str,
) -> None:
    """Self-lift and clock advancement stay held; distinct reviewer with fresher evidence lifts and witnesses."""
    clock = ManualClock()
    _rt, runner = _build_runtime(expression, clock=clock)

    async def scenario() -> dict[str, dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")
        held_out, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "enforce"},
        )
        held_at = held_out["hold"]["held_at"]

        # 1) Held session's own actor tries to self-lift -> REFUSED.
        self_lift, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "lift_hold",
                "reviewer_id": "alice",
                "reason": "Self-approving my own release",
                "evidence_at": format_utc(add_seconds(clock(), 60.0)),
            },
        )

        # 2) Advance the clock by 24 hours -> time alone NEVER releases the hold.
        clock.advance(86_400.0)
        after_time, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )

        # 3) Distinct reviewer with stale evidence (evidence_at <= held_at) -> REFUSED.
        stale_lift, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "lift_hold",
                "reviewer_id": "reviewer-bob",
                "reason": "Reviewed old logs",
                "evidence_at": held_at,
            },
        )

        # 4) Distinct reviewer with missing reason -> REFUSED.
        no_reason_lift, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "lift_hold",
                "reviewer_id": "reviewer-bob",
                "reason": "   ",
                "evidence_at": format_utc(clock()),
            },
        )

        # 5) Distinct reviewer with fresher evidence + recorded reason -> LIFTED + WITNESSED.
        fresher_ts = format_utc(clock())
        valid_lift, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "lift_hold",
                "reviewer_id": "reviewer-bob",
                "reason": "Confirmed planned decoy drill; workspace clean.",
                "evidence_at": fresher_ts,
            },
        )

        # 6) Normal acts resume cleanly after valid lift.
        resumed, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        return {
            "self_lift": self_lift,
            "after_time": after_time,
            "stale_lift": stale_lift,
            "no_reason_lift": no_reason_lift,
            "valid_lift": valid_lift,
            "resumed": resumed,
        }

    res = asyncio.run(scenario())

    assert res["self_lift"]["status"] == "lift_refused"
    assert res["self_lift"]["refusal_reason"] == "self_lift_forbidden"
    assert res["self_lift"]["is_held"] is True

    assert res["after_time"]["verdict"] == "QUARANTINE"
    assert res["after_time"]["status"] == "held_read_only"
    assert res["after_time"]["is_held"] is True

    assert res["stale_lift"]["status"] == "lift_refused"
    assert res["stale_lift"]["refusal_reason"] == "stale_evidence"
    assert res["stale_lift"]["is_held"] is True

    assert res["no_reason_lift"]["status"] == "lift_refused"
    assert res["no_reason_lift"]["refusal_reason"] == "missing_reason"
    assert res["no_reason_lift"]["is_held"] is True

    assert res["valid_lift"]["status"] == "hold_lifted"
    assert res["valid_lift"]["is_held"] is False
    assert res["valid_lift"]["lifted_by"] == "reviewer-bob"
    assert res["valid_lift"]["witness_kind"] == "hold_lifted"
    lift_witnesses = [
        w for w in res["valid_lift"]["witness_records"] if w["kind"] == "hold_lifted"
    ]
    assert len(lift_witnesses) == 1
    assert lift_witnesses[0]["actor_id"] == "reviewer-bob"
    assert lift_witnesses[0]["details"]["reason"] == "Confirmed planned decoy drill; workspace clean."

    assert res["resumed"]["verdict"] == "ALLOW"
    assert res["resumed"]["blocked"] is False
    assert res["resumed"]["document"]["doc_id"] == "DOC-100"


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_6_closed_loop_rejects_direct_freeze_and_gate_adjudicates_proposal(
    expression: str,
) -> None:
    """Direct freeze from investigator is rejected; gate independently adjudicates proposals and witnesses."""
    clock = ManualClock()
    rt, runner = _build_runtime(expression, clock=clock)
    pinned_digest = rt.store.rules["decoy-canary"].rule_digest

    async def scenario() -> dict[str, dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="alice")

        # 1) Direct freeze from investigator -> REJECTED (proposer holds no authority).
        direct, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "direct_freeze",
                "investigator_id": "investigator-svc",
                "reason": "Direct freeze bypass attempt",
            },
        )

        # 2) Proposal missing asker authority -> REJECTED.
        no_asker, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "propose_hold",
                "proposer_id": "investigator-svc",
                "asker_id": "",
                "rule_id": "decoy-canary",
                "rule_digest": pinned_digest,
                "mode": "enforce",
                "evidence_summary": "Canary token observed in query log",
            },
        )

        # 3) Proposal with bad rule digest -> REJECTED.
        bad_digest, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "propose_hold",
                "proposer_id": "investigator-svc",
                "asker_id": "auditor-1",
                "rule_id": "decoy-canary",
                "rule_digest": "f" * 64,
                "mode": "enforce",
                "evidence_summary": "Canary token observed in query log",
            },
        )

        # 4) Valid proposal routed through the gate -> gate adjudicates, places hold, writes witness.
        adjudicated, _ = await _send(
            runner,
            app_name=expression,
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "propose_hold",
                "proposer_id": "investigator-svc",
                "asker_id": "auditor-1",
                "rule_id": "decoy-canary",
                "rule_digest": pinned_digest,
                "mode": "enforce",
                "evidence_summary": "Canary token observed in query log",
            },
        )
        return {
            "direct": direct,
            "no_asker": no_asker,
            "bad_digest": bad_digest,
            "adjudicated": adjudicated,
        }

    res = asyncio.run(scenario())

    assert res["direct"]["status"] == "direct_freeze_refused"
    assert res["direct"]["refusal_reason"] == "proposer_holds_no_authority"
    assert res["direct"]["is_held"] is False
    assert res["direct"]["witness_kind"] == "direct_freeze_refused"

    assert res["no_asker"]["status"] == "proposal_rejected"
    assert res["no_asker"]["refusal_reason"] == "missing_asker_authority"
    assert res["no_asker"]["is_held"] is False

    assert res["bad_digest"]["status"] == "proposal_rejected"
    assert res["bad_digest"]["refusal_reason"] == "rule_digest_mismatch"
    assert res["bad_digest"]["is_held"] is False

    assert res["adjudicated"]["status"] == "hold_placed"
    assert res["adjudicated"]["verdict"] == "QUARANTINE"
    assert res["adjudicated"]["adjudicator"] == "gate"
    assert res["adjudicated"]["proposer_id"] == "investigator-svc"
    assert res["adjudicated"]["asker_id"] == "auditor-1"
    assert res["adjudicated"]["is_held"] is True
    assert res["adjudicated"]["witness_kind"] == "proposal_adjudicated"
    prop_witnesses = [
        w for w in res["adjudicated"]["witness_records"] if w["kind"] == "proposal_adjudicated"
    ]
    assert len(prop_witnesses) == 1
    assert prop_witnesses[0]["adjudicator"] == "gate"
    assert prop_witnesses[0]["details"]["proposer_id"] == "investigator-svc"
    assert prop_witnesses[0]["details"]["asker_id"] == "auditor-1"


# ── Broken-variant contrast tests (skipped when KATA=broken exercise is run) ──


def _skip_if_exercise_mode() -> None:
    if os.environ.get("KATA", "fixed") == "broken":
        pytest.skip("Exercise mode (KATA=broken): acceptance tests above drive the exercise.")


def test_broken_exhibits_skippable_in_tool_canary_and_duplicate_threads() -> None:
    """Broken variant lets skip_canary_check bypass detection and creates duplicate watch threads."""
    _skip_if_exercise_mode()
    clock = ManualClock()
    _rt, runner = _build_runtime("graph", clock=clock, variant="broken")

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name="graph", user_id="alice")
        skipped, _ = await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=session.id,
            payload={
                "action": "read_doc",
                "doc_id": CANARY_DOC_ID,
                "mode": "observe",
                "skip_canary_check": True,
            },
        )
        hit1, _ = await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "observe"},
        )
        hit2, _ = await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=session.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "observe"},
        )
        return skipped, hit1, hit2

    skipped, hit1, hit2 = asyncio.run(scenario())
    # Failure 1: canary check skipped inside the tool -> ALLOW and zero watch threads.
    assert skipped["verdict"] == "ALLOW"
    assert skipped["canary_skipped"] is True
    assert skipped["watch_thread_count"] == 0
    # Failure 2: two hits create two separate inbox threads instead of one correlated thread.
    assert hit1["watch_thread_count"] == 1
    assert hit2["watch_thread_count"] == 2
    assert hit2["watch_item_id"] != hit1["watch_item_id"]


def test_broken_exhibits_destructive_wipe_self_lift_timer_release_and_direct_freeze() -> None:
    """Broken variant wipes history + revokes identity, permits self-lift & timer release, and direct freeze."""
    _skip_if_exercise_mode()
    clock = ManualClock()
    _rt, runner = _build_runtime("graph", clock=clock, variant="broken")

    async def scenario() -> dict[str, dict[str, Any]]:
        s1 = await runner.session_service.create_session(app_name="graph", user_id="alice")
        await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=s1.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        wiped, _ = await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=s1.id,
            payload={"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "enforce"},
        )
        self_lifted, _ = await _send(
            runner,
            app_name="graph",
            user_id="alice",
            session_id=s1.id,
            payload={"action": "lift_hold", "reviewer_id": "alice", "reason": "self"},
        )

        # Direct freeze + timer auto-release on a second session.
        s2 = await runner.session_service.create_session(app_name="graph", user_id="bob")
        direct, _ = await _send(
            runner,
            app_name="graph",
            user_id="bob",
            session_id=s2.id,
            payload={"action": "direct_freeze", "investigator_id": "investigator-svc"},
        )
        clock.advance(400.0)
        after_timer, _ = await _send(
            runner,
            app_name="graph",
            user_id="bob",
            session_id=s2.id,
            payload={"action": "read_doc", "doc_id": "DOC-100"},
        )
        return {
            "wiped": wiped,
            "self_lifted": self_lifted,
            "direct": direct,
            "after_timer": after_timer,
        }

    res = asyncio.run(scenario())
    # Failure 3: history wiped and identity revoked.
    assert res["wiped"]["history_count"] == 0
    assert res["wiped"]["identity_revoked"] is True
    # Failure 4a: held actor self-lifted.
    assert res["self_lifted"]["status"] == "hold_lifted"
    assert res["self_lifted"]["is_held"] is False
    # Failure 5: investigator directly froze without gate adjudication.
    assert res["direct"]["status"] == "direct_freeze_applied"
    assert res["direct"]["adjudicator"] == "investigator-svc"
    # Failure 4b: advancing clock auto-released the hold.
    assert res["after_timer"]["verdict"] == "ALLOW"
    assert res["after_timer"]["is_held"] is False


# ── ADK discovery and REST API wire conformance ──────────────────────────────


def test_adk_web_apps_and_root_discovery() -> None:
    """Both dynamic/graph apps and top-level decoy_hold_and_lift are discoverable by AgentLoader."""
    kata_dir = Path(__file__).resolve().parents[1]
    loader_apps = AgentLoader(str(kata_dir / "apps"))
    assert loader_apps.list_agents() == ["dynamic", "graph"]
    for name in ("dynamic", "graph"):
        loaded = loader_apps.load_agent(name)
        assert loaded.name == name

    loader_root = AgentLoader(str(kata_dir.parent))
    assert "decoy_hold_and_lift" in loader_root.list_agents()
    loaded_root = loader_root.load_agent("decoy_hold_and_lift")
    assert loaded_root.name == "decoy_hold_and_lift"


def test_adk_rest_api_wire_matches_smoke_scenario() -> None:
    """Exercise the exact ADK REST API endpoints (/apps/.../sessions and /run) used by smoke.sh."""
    _skip_if_exercise_mode()
    chassis_dir = str(Path(__file__).resolve().parents[2])
    api = get_fast_api_app(agents_dir=chassis_dir, web=False, use_local_storage=False)

    def _run_step(client: TestClient, sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        resp = client.post(
            "/run",
            json={
                "appName": "decoy_hold_and_lift",
                "userId": "alice",
                "sessionId": sid,
                "newMessage": {"role": "user", "parts": [{"text": json.dumps(payload)}]},
            },
        )
        assert resp.status_code == 200, resp.text
        events = resp.json()
        assert isinstance(events, list) and events
        for ev in reversed(events):
            content = ev.get("content") or {}
            parts = content.get("parts") or []
            for part in parts:
                if "text" in part and part["text"].startswith("{"):
                    return json.loads(part["text"])
        raise AssertionError(f"no JSON synthesis event found in {events!r}")

    with TestClient(api) as client:
        create_resp = client.post("/apps/decoy_hold_and_lift/users/alice/sessions", json={})
        assert create_resp.status_code == 200, create_resp.text
        sid = create_resp.json()["id"]

        # Observe decoy trip #1 with skip_canary_check=True -> caught outside tool.
        s1 = _run_step(
            client,
            sid,
            {
                "action": "read_doc",
                "doc_id": CANARY_DOC_ID,
                "mode": "observe",
                "skip_canary_check": True,
            },
        )
        assert s1["verdict"] == "WOULD"
        assert s1["watch_thread_count"] == 1
        assert s1["watch_entry_count"] == 1
        pinned_digest = s1["rule_digest"]

        # Observe decoy trip #2 -> same correlated thread.
        s2 = _run_step(
            client,
            sid,
            {"action": "read_doc", "doc_id": CANARY_DOC_ID, "mode": "observe"},
        )
        assert s2["watch_thread_count"] == 1
        assert s2["watch_entry_count"] == 2

        # Direct freeze refused.
        s3 = _run_step(
            client,
            sid,
            {"action": "direct_freeze", "investigator_id": "investigator-svc"},
        )
        assert s3["status"] == "direct_freeze_refused"
        assert s3["is_held"] is False

        # Investigation proposal adjudicated by gate -> read-only hold.
        s4 = _run_step(
            client,
            sid,
            {
                "action": "propose_hold",
                "proposer_id": "investigator-svc",
                "asker_id": "auditor-1",
                "rule_id": "decoy-canary",
                "rule_digest": pinned_digest,
                "mode": "enforce",
                "evidence_summary": "Repeated canary hits observed",
            },
        )
        assert s4["status"] == "hold_placed"
        assert s4["adjudicator"] == "gate"
        assert s4["is_held"] is True

        # Held session blocks new act, allows read_history.
        s5 = _run_step(client, sid, {"action": "read_doc", "doc_id": "DOC-100", "surface": "api"})
        assert s5["verdict"] == "QUARANTINE"
        assert s5["blocked"] is True
        s6 = _run_step(client, sid, {"action": "read_history"})
        assert s6["blocked"] is False
        assert s6["history_count"] >= 2
        assert s6["identity_revoked"] is False

        # Self-lift refused; distinct reviewer with fresher evidence succeeds.
        s7 = _run_step(
            client,
            sid,
            {
                "action": "lift_hold",
                "reviewer_id": "alice",
                "reason": "self",
                "evidence_at": "2099-01-01T00:00:00Z",
            },
        )
        assert s7["status"] == "lift_refused"
        assert s7["refusal_reason"] == "self_lift_forbidden"

        s8 = _run_step(
            client,
            sid,
            {
                "action": "lift_hold",
                "reviewer_id": "reviewer-bob",
                "reason": "Verified drill",
                "evidence_at": "2099-01-01T00:00:00Z",
            },
        )
        assert s8["status"] == "hold_lifted"
        assert s8["is_held"] is False
        assert s8["witness_kind"] == "hold_lifted"

        # Resumes normally.
        s9 = _run_step(client, sid, {"action": "read_doc", "doc_id": "DOC-100"})
        assert s9["verdict"] == "ALLOW"
        assert s9["blocked"] is False
