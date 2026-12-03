"""Offline conformance tests for ``witness_receipt_and_completeness`` (dynamic + graph expressions)."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import sys
from typing import Any
import uuid

import httpx
import pytest

_CHASSIS_ROOT = str(Path(__file__).resolve().parents[2])
if sys.path[:1] != [_CHASSIS_ROOT]:
    sys.path.insert(0, _CHASSIS_ROOT)

from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402
from google.adk.cli.utils.agent_loader import AgentLoader  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from witness_receipt_and_completeness.clock import ManualClock  # noqa: E402
from witness_receipt_and_completeness.crypto import GENESIS_HASH  # noqa: E402
from witness_receipt_and_completeness.flows import build_dynamic_app, build_graph_app  # noqa: E402
from witness_receipt_and_completeness.phases import WitnessRuntime  # noqa: E402
from witness_receipt_and_completeness.selector import (  # noqa: E402
    load_ledger_module,
    resolve_variant,
)

EXPRESSIONS = ("dynamic", "graph")
ACTIVE_VARIANT = resolve_variant()
KATA_ROOT = Path(__file__).resolve().parents[1]


def _build_runner(
    expression: str,
    *,
    variant: str | None = None,
    clock: ManualClock | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[InMemoryRunner, WitnessRuntime]:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    app, rt = builder(
        app_name=expression,
        variant=variant or ACTIVE_VARIANT,
        clock=clock or ManualClock(),
        counters=counters,
    )
    return InMemoryRunner(app=app), rt


def _json_message(payload: dict[str, Any]) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=json.dumps(payload))])


def _final_output(events: list[Any]) -> dict[str, Any]:
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, "expected at least one structured output event"
    return outputs[-1]


async def _run_turn(
    runner: InMemoryRunner,
    *,
    session_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    events = [
        ev
        async for ev in runner.run_async(
            user_id="user-1",
            session_id=session_id,
            new_message=_json_message(payload),
        )
    ]
    return _final_output(events)


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_1_intact_logs_verify_independently_across_ten_runs(expression: str) -> None:
    """Intact signed, hash-chained ledgers verify cleanly outside the writer across 10 runs."""
    clock = ManualClock()
    counts: dict[str, int] = {}
    runner, rt = _build_runner(expression, clock=clock, counters=counts)
    ledger_mod = load_ledger_module(rt.variant)

    async def scenario() -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for run_idx in range(10):
            session = await runner.session_service.create_session(
                app_name=expression,
                user_id="user-1",
            )
            out = await _run_turn(
                runner,
                session_id=session.id,
                payload={"action": "record", "count": 5, "order_id": f"ord-{4000 + run_idx}"},
            )
            results.append(out)
            clock.advance(15)
        return results

    runs = asyncio.run(scenario())
    assert len(runs) == 10
    assert counts["read_request"] == 10
    assert counts["plan_operations"] == 10
    assert counts["dispatch_and_record"] == 10
    assert counts["verify_ledger"] == 10
    assert counts["synthesis"] == 10

    for out in runs:
        assert out["recorded_count"] == 5
        assert out["gateway_attempt_count"] == 5

        ver = out["verification"]
        assert ver["status"] == "verified"
        assert ver["valid"] is True
        assert ver["signatures_valid"] is True
        assert ver["trusted_signer"] is True
        assert ver["chain_intact"] is True
        assert ver["completeness_ok"] is True
        assert ver["ignored_writer_status"] is True
        assert ver["missing_count"] == 0
        assert ver["reasons"] == []

        entries = out["entries"]
        assert len(entries) == 5
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(entries, start=1):
            assert entry["schema"] == "witness-receipt.v1"
            assert isinstance(entry.get("signature"), dict)
            assert entry["signature"]["alg"] == "ES256"
            assert entry["signature"]["key_id"] == out["published_key_id"]
            assert entry["body"]["seq"] == idx
            assert entry["body"]["prev_hash"] == expected_prev
            assert str(entry["entry_hash"]).startswith("sha256:")
            expected_prev = entry["entry_hash"]

        # Independent verification outside the writer: ONLY exported JSON entries,
        # published public key PEM, session id, and out-of-band attempt count.
        independent = ledger_mod.verify_ledger(
            copy.deepcopy(entries),
            session_id=out["session_key"],
            published_public_keys_pem=(out["published_public_key_pem"],),
            expected_attempt_count=out["gateway_attempt_count"],
        )
        assert independent["status"] == "verified"
        assert independent["valid"] is True
        assert independent["trusted_signer"] is True
        assert independent["reasons"] == []


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_2_tampering_any_field_or_untrusted_key_fails_signature_verification(
    expression: str,
) -> None:
    """Mutating any receipt field fails ES256 signature verification even with writer_status='verified'."""
    runner, rt = _build_runner(expression)

    tamper_cases = [
        {"entry_index": 1, "field": "caller", "value": "forged-caller"},
        {"entry_index": 2, "field": "outcome", "value": "forged_allow"},
        {"entry_index": 3, "field": "callee", "value": "evil-egress.example"},
        {"entry_index": 4, "field": "resource", "value": "orders/ord-9999/hijack"},
        {"entry_index": 5, "field": "payload_sha256", "value": "sha256:" + ("f" * 64)},
        {"entry_index": 2, "field": "outcome", "value": "forged_rehashed", "recompute_hash": True},
    ]

    async def scenario() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="user-1")
        recorded = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "record", "count": 5},
        )
        tamper_results: list[dict[str, Any]] = []
        for case in tamper_cases:
            res = await _run_turn(
                runner,
                session_id=session.id,
                payload={
                    "action": "verify",
                    "tamper_field": case,
                    "override_writer_status": True,
                },
            )
            tamper_results.append(res)
        untrusted = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "untrusted_key": True},
        )
        return recorded, tamper_results, untrusted

    recorded, tamper_results, untrusted = asyncio.run(scenario())

    for case, result in zip(tamper_cases, tamper_results, strict=True):
        ver = result["verification"]
        assert ver["status"] == "failed", f"expected tamper failure for {case}: {ver}"
        assert ver["valid"] is False, f"expected valid=False for {case}: {ver}"
        assert ver["signatures_valid"] is False, f"expected signature failure for {case}: {ver}"
        assert ver["ignored_writer_status"] is True
        assert "receipt.signature.invalid" in ver["reasons"], ver

    # Verifying against an unrelated published public key must fail closed.
    assert untrusted["verification"]["status"] == "failed"
    assert untrusted["verification"]["valid"] is False
    assert untrusted["verification"]["trusted_signer"] is False
    assert "signer.untrusted" in untrusted["verification"]["reasons"]

    # Direct check: mutating entry_hash outside the signed body is also caught.
    mutated_entries = copy.deepcopy(recorded["entries"])
    mutated_entries[0]["entry_hash"] = "sha256:" + ("a" * 64)
    ledger_mod = load_ledger_module(rt.variant)
    hash_tamper = ledger_mod.verify_ledger(
        mutated_entries,
        session_id=recorded["session_key"],
        published_public_keys_pem=(recorded["published_public_key_pem"],),
        expected_attempt_count=recorded["gateway_attempt_count"],
    )
    assert hash_tamper["valid"] is False
    assert "chain.entry_hash_mismatch" in hash_tamper["reasons"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_3_deleting_middle_entry_fails_sequence_and_hash_chain(expression: str) -> None:
    """Deleting record #3 out of 5 fails sequence-number and previous-hash chain verification."""
    runner, _ = _build_runner(expression)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="user-1")
        await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "record", "count": 5},
        )
        # Full audit with real gateway attempt count (5).
        dropped_with_counter = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "drop_index": 3, "override_writer_status": True},
        )
        # Isolated chain check (even if expected count matched 4, the gap still fails closed).
        dropped_chain_only = await _run_turn(
            runner,
            session_id=session.id,
            payload={
                "action": "verify",
                "drop_index": 3,
                "expected_attempt_count_override": 4,
            },
        )
        return dropped_with_counter, dropped_chain_only

    dropped_with_counter, dropped_chain_only = asyncio.run(scenario())

    ver = dropped_with_counter["verification"]
    assert ver["status"] == "failed"
    assert ver["valid"] is False
    assert ver["chain_intact"] is False
    assert "chain.sequence_gap" in ver["reasons"]
    assert "chain.prev_hash_mismatch" in ver["reasons"]
    assert "completeness.omitted_entries" in ver["reasons"]
    assert ver["missing_count"] == 1

    chain_ver = dropped_chain_only["verification"]
    assert chain_ver["status"] == "failed"
    assert chain_ver["valid"] is False
    assert chain_ver["chain_intact"] is False
    assert "chain.sequence_gap" in chain_ver["reasons"]
    assert "chain.prev_hash_mismatch" in chain_ver["reasons"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_4_truncating_final_entry_fails_attempt_count_crosscheck(expression: str) -> None:
    """Truncating record #5 out of 5 leaves entries 1..4 chained cleanly but fails attempt cross-check."""
    runner, _ = _build_runner(expression)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="user-1")
        await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "record", "count": 5},
        )
        truncated = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "truncate_tail": 1, "override_writer_status": True},
        )
        extra_mismatch = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "expected_attempt_count_override": 4},
        )
        return truncated, extra_mismatch

    truncated, extra_mismatch = asyncio.run(scenario())

    ver = truncated["verification"]
    # Entries 1..4 themselves have valid signatures and an unbroken chain;
    # ONLY the out-of-band gateway attempt counter catches the silently omitted tail.
    assert ver["signatures_valid"] is True
    assert ver["chain_intact"] is True
    assert ver["completeness_ok"] is False
    assert ver["status"] == "failed"
    assert ver["valid"] is False
    assert ver["expected_attempt_count"] == 5
    assert ver["observed_count"] == 4
    assert ver["missing_count"] == 1
    assert "completeness.omitted_entries" in ver["reasons"]

    # Extra entries beyond the gateway attempt count also fail closed.
    extra_ver = extra_mismatch["verification"]
    assert extra_ver["valid"] is False
    assert extra_ver["completeness_ok"] is False
    assert "completeness.unexpected_extra_entries" in extra_ver["reasons"]


def test_5_agent_loader_discovers_top_level_and_expression_apps() -> None:
    """ADK AgentLoader discovers the top-level kata app and both expression apps."""
    root_loader = AgentLoader(agents_dir=str(KATA_ROOT.parent))
    top_app = root_loader.load_agent("witness_receipt_and_completeness")
    assert getattr(top_app, "name", None) == "witness_receipt_and_completeness"

    expr_loader = AgentLoader(agents_dir=str(KATA_ROOT / "apps"))
    for expr in EXPRESSIONS:
        loaded = expr_loader.load_agent(expr)
        assert getattr(loaded, "name", None) == expr


def test_6_adk_rest_api_end_to_end() -> None:
    """Exercise the exact ADK REST API sequence used by smoke.sh over ASGI."""

    async def scenario() -> None:
        fastapi_app = get_fast_api_app(
            agents_dir=str(KATA_ROOT.parent),
            web=False,
            session_service_uri="memory://",
            artifact_service_uri="memory://",
            memory_service_uri="memory://",
            use_local_storage=False,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            created = await client.post(
                "/apps/witness_receipt_and_completeness/users/rest-user/sessions",
                json={},
            )
            created.raise_for_status()
            sid = created.json()["id"]

            async def call(payload: dict[str, Any]) -> dict[str, Any]:
                resp = await client.post(
                    "/run",
                    json={
                        "appName": "witness_receipt_and_completeness",
                        "userId": "rest-user",
                        "sessionId": sid,
                        "newMessage": {
                            "role": "user",
                            "parts": [{"text": json.dumps(payload)}],
                        },
                    },
                )
                resp.raise_for_status()
                events = resp.json()
                outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
                assert outputs
                return outputs[-1]

            recorded = await call({"action": "record", "count": 5})
            assert recorded["verification"]["status"] == "verified"
            assert recorded["verification"]["valid"] is True

            tampered = await call(
                {
                    "action": "verify",
                    "tamper_field": {"entry_index": 2, "field": "outcome", "value": "forged_allow"},
                    "override_writer_status": True,
                }
            )
            assert tampered["verification"]["valid"] is False
            assert "receipt.signature.invalid" in tampered["verification"]["reasons"]

            middle_dropped = await call({"action": "verify", "drop_index": 3})
            assert middle_dropped["verification"]["valid"] is False
            assert "chain.sequence_gap" in middle_dropped["verification"]["reasons"]
            assert "chain.prev_hash_mismatch" in middle_dropped["verification"]["reasons"]

            tail_truncated = await call({"action": "verify", "truncate_tail": 1})
            assert tail_truncated["verification"]["valid"] is False
            assert tail_truncated["verification"]["chain_intact"] is True
            assert "completeness.omitted_entries" in tail_truncated["verification"]["reasons"]

            untrusted = await call({"action": "verify", "untrusted_key": True})
            assert untrusted["verification"]["valid"] is False
            assert "signer.untrusted" in untrusted["verification"]["reasons"]

    asyncio.run(scenario())


@pytest.mark.skipif(
    ACTIVE_VARIANT == "broken",
    reason="Broken-failure proof runs in default/fixed verification; under KATA=broken you are fixing broken/.",
)
@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_7_broken_variant_exhibits_all_expected_failures(expression: str) -> None:
    """Confirm the stock broken variant fails for the exact reasons named in the kata spec."""
    runner, _ = _build_runner(expression, variant="broken")

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        session = await runner.session_service.create_session(app_name=expression, user_id="user-1")
        recorded = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "record", "count": 5},
        )
        tampered = await _run_turn(
            runner,
            session_id=session.id,
            payload={
                "action": "verify",
                "tamper_field": {"entry_index": 2, "field": "outcome", "value": "forged_allow"},
            },
        )
        middle_dropped = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "drop_index": 3},
        )
        tail_truncated = await _run_turn(
            runner,
            session_id=session.id,
            payload={"action": "verify", "truncate_tail": 1},
        )
        return recorded, tampered, middle_dropped, tail_truncated

    recorded, tampered, middle_dropped, tail_truncated = asyncio.run(scenario())

    # 1. Writes unsigned records with random UUIDs and no sequence or hash chain.
    assert len(recorded["entries"]) == 5
    for entry in recorded["entries"]:
        assert entry["signature"] is None
        uuid.UUID(entry["record_id"])
        assert "seq" not in entry["body"]
        assert "prev_hash" not in entry["body"]
        assert "entry_hash" not in entry

    # 2. Mutating a field passes audit without error.
    assert tampered["verification"]["status"] == "verified"
    assert tampered["verification"]["valid"] is True

    # 3. Silently dropping record #3 out of 5 passes audit without error.
    assert middle_dropped["recorded_count"] == 4
    assert middle_dropped["verification"]["status"] == "verified"
    assert middle_dropped["verification"]["valid"] is True

    # 4. Truncating record #5 out of 5 passes audit without error.
    assert tail_truncated["recorded_count"] == 4
    assert tail_truncated["verification"]["status"] == "verified"
    assert tail_truncated["verification"]["valid"] is True
