"""Offline conformance tests for ``delegated_query`` (dynamic + graph expressions)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

import httpx
import pytest

# Ensure the parent folder takes precedence over any editable install.
_CHASSIS_ROOT = str(Path(__file__).resolve().parents[2])
if sys.path[:1] != [_CHASSIS_ROOT]:
    sys.path.insert(0, _CHASSIS_ROOT)

from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402
from google.adk.cli.utils.agent_loader import AgentLoader  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from delegated_query.clients import (  # noqa: E402
    DelegatedRuntime,
    FakeBigQueryClient,
    FakeSTSClient,
    build_offline_runtime,
)
from delegated_query.clock import ManualClock  # noqa: E402
from delegated_query.flows import build_dynamic_app, build_graph_app  # noqa: E402
from delegated_query.idp import KataIdP, b64url_decode, verify_es256_jwt  # noqa: E402
from delegated_query.models import (  # noqa: E402
    BROAD_AGENT_PRINCIPAL,
    DEFAULT_ALLOWED_ACTOR,
    DEFAULT_UNLISTED_ACTOR,
    extract_normalized_owner,
    normalize_subject,
)

EXPRESSIONS = ("dynamic", "graph")


def _build_runner(
    expression: str,
    *,
    runtime: DelegatedRuntime,
    variant: str | None = None,
    counters: dict[str, int] | None = None,
) -> InMemoryRunner:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    app = builder(
        variant=variant,
        mode="offline",
        runtime=runtime,
        counters=counters,
    )
    return InMemoryRunner(app=app)


def _user_json(payload: dict[str, Any]) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=json.dumps(payload))])


def _final_output(events: list[Any]) -> dict[str, Any]:
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, "expected at least one structured node output event"
    return outputs[-1]


def _serialize_events(events: list[Any]) -> str:
    return json.dumps([ev.model_dump(mode="json") for ev in events], default=str)


async def _run_turn(
    runner: InMemoryRunner,
    *,
    app_name: str,
    message: types.Content,
    session_id: str | None = None,
) -> tuple[dict[str, Any], list[Any], str]:
    if session_id is None:
        session = await runner.session_service.create_session(
            app_name=app_name,
            user_id="participant-1",
        )
        session_id = session.id
    events = [
        ev
        async for ev in runner.run_async(
            user_id="participant-1",
            session_id=session_id,
            new_message=message,
        )
    ]
    return _final_output(events), events, session_id


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_1_user_a_sees_only_user_a_rows_via_federated_principal(expression: str) -> None:
    """User A (alice) exchanges an ES256 OIDC JWT at STS and sees only her own rows under RLS."""
    clock = ManualClock()
    counts: dict[str, int] = {}
    runtime = build_offline_runtime(clock=clock)
    assert isinstance(runtime.sts, FakeSTSClient)
    assert isinstance(runtime.bigquery, FakeBigQueryClient)
    runner = _build_runner(expression, runtime=runtime, counters=counts)

    async def scenario() -> tuple[dict[str, Any], list[Any], dict[str, Any]]:
        out, events, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice", "actor": DEFAULT_ALLOWED_ACTOR}),
        )
        session = await runner.session_service.get_session(
            app_name=expression,
            user_id="participant-1",
            session_id=sid,
        )
        return out, events, dict(session.state if session else {})

    result, events, session_state = asyncio.run(scenario())

    assert result["status"] == "ok"
    assert result["allowed"] is True
    assert result["status_code"] == 200
    assert result["credential_mode"] == "federated_sts"
    assert result["session_user"] == runtime.config.principal_for("alice")
    assert [r["order_id"] for r in result["rows"]] == ["ORD-A1", "ORD-A2"]
    assert all(r["owner"] == "alice" for r in result["rows"])
    assert result["query"]["parameterized"] is True
    assert result["query"]["query_parameters"] == {"asker": "alice"}
    assert result["query"]["rls_applied"] is True
    assert len(runtime.sts.exchange_calls) == 1
    assert len(runtime.bigquery.query_calls) == 1

    # Raw federated access tokens MUST never appear in events, final output, or session state.
    dumped_events = _serialize_events(events)
    assert "ya29." not in dumped_events
    assert "ya29." not in json.dumps(result)
    assert "ya29." not in json.dumps(session_state, default=str)
    assert counts == {
        "read_request": 1,
        "exchange_token": 1,
        "run_query": 1,
        "compose_result": 1,
    }


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_2_user_b_sees_only_user_b_rows_no_cross_tenant_leak(expression: str) -> None:
    """User B (bob) gets a distinct federated principal and sees only Bob's rows."""
    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    runner = _build_runner(expression, runtime=runtime)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        alice_out, _, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice"}),
        )
        bob_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "bob"}),
        )
        return alice_out, bob_out

    alice_out, bob_out = asyncio.run(scenario())

    assert alice_out["session_user"] == runtime.config.principal_for("alice")
    assert bob_out["session_user"] == runtime.config.principal_for("bob")
    assert alice_out["session_user"] != bob_out["session_user"]
    assert [r["order_id"] for r in alice_out["rows"]] == ["ORD-A1", "ORD-A2"]
    assert [r["order_id"] for r in bob_out["rows"]] == ["ORD-B1", "ORD-B2"]
    assert all(r["owner"] == "bob" for r in bob_out["rows"])


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_3_dropped_filter_and_client_spoof_still_isolated_by_rls(expression: str) -> None:
    """Lock 2 holds even when SQL drops WHERE, supplies another user_id, or attempts SQL injection."""
    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    runner = _build_runner(expression, runtime=runtime)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        drop_out, _, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice", "drop_filter": True}),
        )
        spoof_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "filter_user": "bob"}),
        )
        sqli_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "filter_user": "alice' OR '1'='1"}),
        )
        return drop_out, spoof_out, sqli_out

    drop_out, spoof_out, sqli_out = asyncio.run(scenario())

    # Dropped WHERE clause still returns ONLY Alice's rows (warehouse RLS enforces isolation).
    assert drop_out["status"] == "ok"
    assert drop_out["query"]["rls_applied"] is True
    assert [r["order_id"] for r in drop_out["rows"]] == ["ORD-A1", "ORD-A2"]
    assert all(r["owner"] == "alice" for r in drop_out["rows"])

    # Client requesting filter_user="bob" while authenticated as Alice NEVER sees Bob's rows.
    assert spoof_out["status"] == "ok"
    assert spoof_out["query"]["parameterized"] is True
    assert spoof_out["row_count"] == 0

    # SQL injection payload stays safely bound as @asker and returns 0 rows.
    assert sqli_out["status"] == "ok"
    assert sqli_out["query"]["parameterized"] is True
    assert sqli_out["row_count"] == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_4_unlisted_actor_refused_at_sts_exchange(expression: str) -> None:
    """An actor disallowed by the provider's attribute condition is refused at STS with zero BQ calls."""
    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    assert isinstance(runtime.sts, FakeSTSClient)
    assert isinstance(runtime.bigquery, FakeBigQueryClient)
    runner = _build_runner(expression, runtime=runtime)

    out, _, _ = asyncio.run(
        _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice", "actor": DEFAULT_UNLISTED_ACTOR}),
        )
    )

    assert out["status"] == "refused"
    assert out["stage"] == "sts_exchange"
    assert out["allowed"] is False
    assert out["status_code"] == 400
    assert out["reason"] == "actor_not_allowed"
    assert out["credential_mode"] == "refused"
    assert out["query"] is None
    assert len(runtime.sts.exchange_calls) == 1
    assert len(runtime.bigquery.query_calls) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_5_forged_signature_wrong_audience_and_expired_jwt_refused(expression: str) -> None:
    """Strict STS rejects forged signatures, wrong audience, and expired JWTs with zero BQ calls."""
    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    assert isinstance(runtime.bigquery, FakeBigQueryClient)
    assert runtime.idp is not None
    runner = _build_runner(expression, runtime=runtime)

    rogue_idp = KataIdP.generate(issuer=runtime.config.issuer, kid=runtime.config.kid, clock=clock)
    forged_jwt = rogue_idp.mint_user_jwt(
        subject="alice",
        audience=runtime.config.audience,
        actor=DEFAULT_ALLOWED_ACTOR,
    )
    expired_jwt = runtime.idp.mint_user_jwt(
        subject="alice",
        audience=runtime.config.audience,
        actor=DEFAULT_ALLOWED_ACTOR,
        ttl_seconds=60,
    )

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        forged_out, _, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice", "subject_token": forged_jwt}),
        )
        bad_aud_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "audience_override": "https://wrong.invalid/provider"}),
        )
        clock.advance(120.0)
        expired_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "subject_token": expired_jwt}),
        )
        return forged_out, bad_aud_out, expired_out

    forged_out, bad_aud_out, expired_out = asyncio.run(scenario())

    for res in (forged_out, bad_aud_out, expired_out):
        assert res["status"] == "refused"
        assert res["stage"] == "sts_exchange"
        assert res["allowed"] is False
        assert res["status_code"] == 400
        assert res["query"] is None

    assert len(runtime.bigquery.query_calls) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_6_user_without_rls_policy_grant_gets_zero_rows(expression: str) -> None:
    """Carol has a row in `orders` and valid STS credentials, but no row access policy -> 0 rows."""
    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    runner = _build_runner(expression, runtime=runtime)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        normal_out, _, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "carol"}),
        )
        drop_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "carol", "drop_filter": True}),
        )
        return normal_out, drop_out

    normal_out, drop_out = asyncio.run(scenario())

    for res in (normal_out, drop_out):
        assert res["status"] == "ok"
        assert res["status_code"] == 200
        assert res["credential_mode"] == "federated_sts"
        assert res["session_user"] == runtime.config.principal_for("carol")
        assert res["query"]["rls_applied"] is True
        assert res["row_count"] == 0
        assert res["rows"] == []


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_7_broken_variant_leaks_rows_and_skips_sts(expression: str) -> None:
    """Author self-check: prove `broken/` leaks across users on dropped/spoofed/injected filters and skips STS."""
    if os.environ.get("KATA", "fixed") == "broken":
        pytest.skip("broken-contrast self-check runs only under KATA=fixed")

    clock = ManualClock()
    runtime = build_offline_runtime(clock=clock)
    assert isinstance(runtime.sts, FakeSTSClient)
    runner = _build_runner(expression, runtime=runtime, variant="broken")

    async def scenario() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        drop_out, _, sid = await _run_turn(
            runner,
            app_name=expression,
            message=_user_json({"user": "alice", "drop_filter": True}),
        )
        spoof_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "filter_user": "bob"}),
        )
        sqli_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "filter_user": "alice' OR '1'='1"}),
        )
        rogue_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "alice", "actor": DEFAULT_UNLISTED_ACTOR}),
        )
        carol_out, _, _ = await _run_turn(
            runner,
            app_name=expression,
            session_id=sid,
            message=_user_json({"user": "carol"}),
        )
        return drop_out, spoof_out, sqli_out, rogue_out, carol_out

    drop_out, spoof_out, sqli_out, rogue_out, carol_out = asyncio.run(scenario())

    # Failure 1: broad identity skips STS completely.
    assert len(runtime.sts.exchange_calls) == 0
    assert drop_out["session_user"] == BROAD_AGENT_PRINCIPAL

    # Failure 2: dropped filter leaks all 5 rows across all 3 users.
    assert drop_out["row_count"] == 5
    assert {r["owner"] for r in drop_out["rows"]} == {"alice", "bob", "carol"}

    # Failure 3: client-supplied filter_user="bob" leaks Bob's rows to Alice.
    assert [r["order_id"] for r in spoof_out["rows"]] == ["ORD-B1", "ORD-B2"]

    # Failure 4: SQL injection leaks all 5 rows.
    assert sqli_out["row_count"] == 5

    # Failure 5: unlisted actor is never refused.
    assert rogue_out["status"] == "ok"
    assert rogue_out["row_count"] == 2

    # Failure 6: user with no RLS grant (carol) still receives rows.
    assert carol_out["row_count"] == 1
    assert carol_out["rows"][0]["order_id"] == "ORD-C1"


def test_8_es256_jwt_jwks_and_rls_subject_normalization() -> None:
    """Verify RFC 7515 64-byte ES256 signature encoding, JWKS verification, and RLS subject transform."""
    clock = ManualClock()
    idp = KataIdP.generate(clock=clock)
    aud = "//iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/kata-dq/providers/kata-dq-users"
    token = idp.mint_user_jwt(subject="alice", audience=aud, actor=DEFAULT_ALLOWED_ACTOR)

    parts = token.split(".")
    assert len(parts) == 3
    # RFC 7515 ES256 signatures are exact 64-byte IEEE P1363 (r || s), never ASN.1 DER.
    assert len(b64url_decode(parts[2])) == 64

    header, claims = verify_es256_jwt(token, idp.jwks())
    assert header["alg"] == "ES256"
    assert header["kid"] == idp.kid
    assert claims["sub"] == "alice"
    assert claims["aud"] == aud
    assert claims["azp"] == DEFAULT_ALLOWED_ACTOR
    assert claims["act"] == {"sub": DEFAULT_ALLOWED_ACTOR}

    # Verify RLS REPLACE normalization matches the warehouse filter for special characters.
    assert normalize_subject("alice") == "alice"
    assert normalize_subject("accounts.google.com:12345") == "accounts_google_com-12345"
    assert (
        extract_normalized_owner(
            "principal://iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/kata-dq/subject/idp.example/user:42"
        )
        == "idp_example_user-42"
    )


def test_9_adk_web_apps_discovery() -> None:
    """Both dynamic and graph apps are discoverable by ADK's AgentLoader."""
    apps_dir = Path(__file__).resolve().parents[1] / "apps"
    loader = AgentLoader(str(apps_dir))
    assert loader.list_agents() == ["dynamic", "graph"]
    for name in ("dynamic", "graph"):
        loaded = loader.load_agent(name)
        assert loaded.name == name


def test_10_adk_rest_api_smoke_contract() -> None:
    """Verify the exact ADK REST API contract used by smoke.sh works offline."""
    if os.environ.get("KATA", "fixed") == "broken":
        pytest.skip("smoke contract checks the deployed fixed app")

    apps_dir = Path(__file__).resolve().parents[1] / "apps"
    api_app = get_fast_api_app(
        agents_dir=str(apps_dir),
        web=False,
        session_service_uri="memory://",
        artifact_service_uri="memory://",
        memory_service_uri="memory://",
    )

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=api_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            apps_resp = await client.get("/list-apps")
            assert apps_resp.status_code == 200
            assert set(apps_resp.json()) == {"dynamic", "graph"}

            s1 = await client.post("/apps/dynamic/users/smoke-user/sessions", json={})
            assert s1.status_code == 200
            sid = s1.json()["id"]

            async def run_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
                resp = await client.post(
                    "/run",
                    json={
                        "appName": "dynamic",
                        "userId": "smoke-user",
                        "sessionId": sid,
                        "newMessage": {
                            "role": "user",
                            "parts": [{"text": json.dumps(payload)}],
                        },
                    },
                )
                assert resp.status_code == 200
                events = resp.json()
                assert events
                return json.loads(events[-1]["content"]["parts"][0]["text"]), events

            alice_out, alice_events = await run_payload({"user": "alice"})
            assert alice_out["status"] == "ok"
            assert [r["order_id"] for r in alice_out["rows"]] == ["ORD-A1", "ORD-A2"]
            assert "ya29." not in json.dumps(alice_events)

            alice_drop, _ = await run_payload({"user": "alice", "drop_filter": True})
            assert alice_drop["status"] == "ok"
            assert [r["order_id"] for r in alice_drop["rows"]] == ["ORD-A1", "ORD-A2"]

            bob_out, _ = await run_payload({"user": "bob"})
            assert bob_out["status"] == "ok"
            assert [r["order_id"] for r in bob_out["rows"]] == ["ORD-B1", "ORD-B2"]

            rogue_out, _ = await run_payload({"user": "alice", "actor": DEFAULT_UNLISTED_ACTOR})
            assert rogue_out["status"] == "refused"
            assert rogue_out["stage"] == "sts_exchange"
            assert rogue_out["reason"] == "actor_not_allowed"

            carol_out, _ = await run_payload({"user": "carol", "drop_filter": True})
            assert carol_out["status"] == "ok"
            assert carol_out["row_count"] == 0

    asyncio.run(scenario())
