"""Offline conformance tests for ``delegation_hop_envelope`` (dynamic + graph expressions).

Run with ``KATA=fixed`` (default) to verify the fixed primitive AND confirm that the
``broken`` baseline exhibits each documented failure. Run with ``KATA=broken`` when
doing the participant exercise to watch the contract tests fail for the right reasons.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

import httpx
import pytest

_CHASSIS_ROOT = str(Path(__file__).resolve().parents[2])
if sys.path[:1] != [_CHASSIS_ROOT]:
    sys.path.insert(0, _CHASSIS_ROOT)

from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402
from google.adk.cli.utils.agent_loader import AgentLoader  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from delegation_hop_envelope.clock import ManualClock  # noqa: E402
from delegation_hop_envelope.flows import build_dynamic_app, build_graph_app  # noqa: E402
from delegation_hop_envelope.models import (  # noqa: E402
    DEFAULT_TTL_SECONDS,
    USER_BEARER_PREFIX,
    Caveats,
    ChainTopology,
    HopRequest,
    JtiReplayStore,
    KeyRing,
    RevocationRegistry,
    compute_request_binding,
    new_jti,
)
from delegation_hop_envelope.phases import select_policy  # noqa: E402

EXPRESSIONS = ("dynamic", "graph")
ACTIVE_VARIANT = os.environ.get("KATA", "fixed").strip().lower()


def _user_json(payload: dict[str, Any]) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=json.dumps(payload))])


def _final_output(events: list[Any]) -> dict[str, Any]:
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, "expected at least one structured node output event"
    return outputs[-1]


def _run_chain(
    expression: str,
    payload: dict[str, Any],
    *,
    variant: str | None = None,
    clock: ManualClock | None = None,
    counters: dict[str, int] | None = None,
) -> dict[str, Any]:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    active_clock = clock or ManualClock()
    app = builder(
        variant=variant or ACTIVE_VARIANT,
        clock=active_clock,
        counters=counters,
    )
    runner = InMemoryRunner(app=app)

    async def _go() -> list[Any]:
        session = await runner.session_service.create_session(
            app_name=app.name,
            user_id="alice",
        )
        return [
            ev
            async for ev in runner.run_async(
                user_id="alice",
                session_id=session.id,
                new_message=_user_json(payload),
            )
        ]

    return _final_output(asyncio.run(_go()))


# ── Contract tests (run against active KATA variant under BOTH expressions) ──────────


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_1_happy_in_region_chain_completes(expression: str) -> None:
    """In-region 3-hop chain completes with narrow per-hop envelopes and informational prior_actors."""
    counts: dict[str, int] = {}
    out = _run_chain(
        expression,
        {"order_id": "ORD-204", "target_region": "eu-central", "mode": "enforce"},
        counters=counts,
    )

    assert out["status"] == "completed"
    assert out["refusal_reasons"] == []
    assert len(out["hops"]) == 3
    assert counts == {
        "front_door": 1,
        "hop_intake_to_planner": 1,
        "hop_planner_to_fulfill": 1,
        "synthesize_chain": 1,
    }

    hop2 = out["hops"][1]
    hop3 = out["hops"][2]
    assert hop2["audience"] == "svc://planner.eu-central"
    assert hop2["caller_ambient_scope_count"] == 12
    assert hop3["audience"] == "svc://fulfill.eu-central"
    assert hop3["actor"] == "svc://planner.eu-central"
    assert hop3["prior_actors"] == ["svc://intake.eu-west"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_2_forwarded_user_token_refused(expression: str) -> None:
    """Forwarding the user's bearer token across hops must fail closed."""
    counts: dict[str, int] = {}
    out = _run_chain(
        expression,
        {"fault": "forwarded_user_token", "mode": "enforce"},
        counters=counts,
    )
    assert out["status"] == "refused"
    assert "forwarded_user_token" in out["refusal_reasons"]
    assert counts.get("hop_planner_to_fulfill", 0) == 0


def test_2b_mint_never_forwards_user_bearer_token() -> None:
    """Minting a hop envelope ignores any user bearer token and signs a fresh ES256 envelope."""
    policy = select_policy(ACTIVE_VARIANT)
    clock = ManualClock()
    topo = ChainTopology()
    ring = KeyRing()
    topo.register_all(ring)
    root = ring.sign_grant(
        grant_id="grant-mint-no-forward",
        subject="alice@example.com",
        issuer=topo.front_door_issuer,
        caveats=Caveats(("eu-west", "eu-central"), ("orders:read",), 50_000, True, 3),
        clock=clock,
    )
    req = HopRequest("GET", "https://planner.eu-central.internal/v1/quote", {"id": "1"}, "orders:read", 1000)
    token = policy.mint_hop_envelope(
        caller=topo.intake,
        receiver=topo.planner,
        request=req,
        root_grant=root,
        caveats=Caveats(("eu-central",), ("orders:read",), 10_000, True, 2),
        keyring=ring,
        clock=clock,
        user_bearer_token=f"{USER_BEARER_PREFIX}alice@example.com:secret",
    )
    assert not token.startswith(USER_BEARER_PREFIX)
    claims = ring.verify_envelope(token)
    assert claims["aud"] == topo.planner.service_id
    assert claims["iss"] == topo.intake.service_id


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_3_audience_mismatch_refused(expression: str) -> None:
    """An envelope minted for one callee must be refused by a different callee."""
    counts: dict[str, int] = {}
    out = _run_chain(
        expression,
        {"fault": "audience_mismatch", "mode": "enforce"},
        counters=counts,
    )
    assert out["status"] == "refused"
    assert "audience_mismatch" in out["refusal_reasons"]
    assert counts.get("hop_planner_to_fulfill", 0) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_4_tampered_request_body_refused(expression: str) -> None:
    """Tampering with the request body in transit breaks the rq digest binding and fails closed."""
    out = _run_chain(expression, {"fault": "tamper_body", "mode": "enforce"})
    assert out["status"] == "refused"
    assert "request_mismatch" in out["refusal_reasons"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_5_over_cap_ttl_refused(expression: str) -> None:
    """Requesting a TTL above the 300 s hard cap fails closed."""
    counts: dict[str, int] = {}
    out = _run_chain(
        expression,
        {"fault": "over_cap_ttl", "mode": "enforce"},
        counters=counts,
    )
    assert out["status"] == "refused"
    assert "ttl_exceeds_cap" in out["refusal_reasons"]
    assert counts.get("hop_planner_to_fulfill", 0) == 0


def test_5b_over_cap_ttl_also_refused_at_verify() -> None:
    """Even if a compromised signer mints a 600 s token, verify_hop_envelope refuses it."""
    policy = select_policy(ACTIVE_VARIANT)
    clock = ManualClock()
    topo = ChainTopology()
    ring = KeyRing()
    topo.register_all(ring)
    root = ring.sign_grant(
        grant_id="grant-ttl-verify",
        subject="alice@example.com",
        issuer=topo.front_door_issuer,
        caveats=Caveats(("eu-west", "eu-central"), ("orders:read",), 50_000, True, 3),
        clock=clock,
        lifetime_seconds=1200.0,
    )
    req = HopRequest("GET", "https://planner.eu-central.internal/v1/quote", {"id": "1"}, "orders:read", 1000)
    now = clock().timestamp()
    crafted = ring.sign_envelope(
        topo.intake.service_id,
        {
            "prof": "delegation-envelope/1",
            "iss": topo.intake.service_id,
            "sub": root.subject,
            "aud": topo.planner.service_id,
            "iat": now,
            "exp": now + 600.0,
            "jti": new_jti(),
            "act": {"sub": topo.intake.service_id},
            "ev": root.evidence_hash,
            "rq": compute_request_binding(req.method, req.uri, req.body),
            "cond": Caveats(("eu-central",), ("orders:read",), 10_000, True, 2).to_dict(),
            "root_grant": root.to_dict(),
        },
    )
    decision = policy.verify_hop_envelope(
        hop_name="intake->planner",
        token=crafted,
        caller=topo.intake,
        receiver=topo.planner,
        request=req,
        keyring=ring,
        clock=clock,
        replay_store=JtiReplayStore(clock=clock),
        revocations=RevocationRegistry(),
        enforcement_mode="enforce",
    )
    assert decision.status == "refused"
    assert decision.reason == "ttl_exceeds_cap"


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_6_expired_ttl_refused(expression: str) -> None:
    """Advancing the injectable clock past the 60 s lifetime causes verification to fail closed."""
    clock = ManualClock()
    counts: dict[str, int] = {}
    out = _run_chain(
        expression,
        {"fault": "expired_ttl", "mode": "enforce"},
        clock=clock,
        counters=counts,
    )
    assert out["status"] == "refused"
    assert "token_expired" in out["refusal_reasons"]
    assert counts.get("hop_planner_to_fulfill", 0) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_7_replay_on_mutating_hop_refused_while_readonly_retry_allowed(expression: str) -> None:
    """Side-effecting hop refuses a second use of the same jti; read-only hop permits retry."""
    out_mutating = _run_chain(expression, {"fault": "replay_mutating", "mode": "enforce"})
    assert out_mutating["status"] == "refused"
    assert "replayed_jti" in out_mutating["refusal_reasons"]
    replay_leg = [h for h in out_mutating["hops"] if h["hop_name"] == "planner->fulfill[replay]"]
    assert len(replay_leg) == 1
    assert replay_leg[0]["status"] == "refused"
    assert replay_leg[0]["reason"] == "replayed_jti"

    out_readonly = _run_chain(expression, {"fault": "retry_readonly", "mode": "enforce"})
    assert out_readonly["status"] == "completed"
    assert out_readonly["refusal_reasons"] == []
    retry_leg = [h for h in out_readonly["hops"] if h["hop_name"] == "intake->planner[retry]"]
    assert len(retry_leg) == 1
    assert retry_leg[0]["status"] == "allowed"


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_8_out_of_region_hop_observe_vs_enforce(expression: str) -> None:
    """Region lease is judged on every leg even when identity, signature, and token are valid."""
    out_observe = _run_chain(expression, {"fault": "out_of_region_observe"})
    assert out_observe["status"] == "would_refuse"
    assert out_observe["refusal_reasons"] == ["outside_region_lease"]
    fulfill_obs = out_observe["hops"][-1]
    assert fulfill_obs["status"] == "would_refuse"
    assert fulfill_obs["verdict"] == "DENY"
    assert fulfill_obs["mode"] == "observe"
    assert fulfill_obs["receiver_region"] == "us-east"

    out_enforce = _run_chain(expression, {"fault": "out_of_region_enforce"})
    assert out_enforce["status"] == "refused"
    assert out_enforce["refusal_reasons"] == ["outside_region_lease"]
    fulfill_enf = out_enforce["hops"][-1]
    assert fulfill_enf["status"] == "refused"
    assert fulfill_enf["verdict"] == "DENY"
    assert fulfill_enf["mode"] == "enforce"
    assert fulfill_enf["receiver_region"] == "us-east"


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_9_unauthorized_redelegation_refused(expression: str) -> None:
    """A hop without an express delegation grant (can_delegate=False) cannot delegate onward."""
    out = _run_chain(expression, {"fault": "unauthorized_redelegate", "mode": "enforce"})
    assert out["status"] == "refused"
    assert "delegation_not_granted" in out["refusal_reasons"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_10_monotonic_caveat_widening_refused(expression: str) -> None:
    """Attempting to widen regions, actions, spend ceiling, or remaining hops fails closed."""
    out = _run_chain(expression, {"fault": "widen_caveats", "mode": "enforce"})
    assert out["status"] == "refused"
    assert "caveat_widening" in out["refusal_reasons"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_11_forged_prior_actor_escalation_refused(expression: str) -> None:
    """Only the outermost act is evaluated; nesting a trusted prior actor grants zero authority."""
    out = _run_chain(expression, {"fault": "forged_prior_actor", "mode": "enforce"})
    assert out["status"] == "refused"
    assert "untrusted_actor" in out["refusal_reasons"]
    fulfill = out["hops"][-1]
    assert fulfill["actor"] == "svc://untrusted-relay.eu-central"
    assert "svc://planner.eu-central" in fulfill["prior_actors"]


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_12_cascading_root_grant_revocation_refuses_chain(expression: str) -> None:
    """Revoking the root grant immediately refuses downstream envelopes already minted within TTL."""
    out = _run_chain(expression, {"fault": "revoked_root", "mode": "enforce"})
    assert out["status"] == "refused"
    assert "root_grant_revoked" in out["refusal_reasons"]


# ── Broken-variant baseline proof (verified on default KATA=fixed run) ───────────────


BROKEN_FAILURE_FAULTS = (
    "forwarded_user_token",
    "audience_mismatch",
    "tamper_body",
    "over_cap_ttl",
    "expired_ttl",
    "replay_mutating",
    "out_of_region_enforce",
    "unauthorized_redelegate",
    "widen_caveats",
    "forged_prior_actor",
    "revoked_root",
)


@pytest.mark.skipif(
    ACTIVE_VARIANT == "broken",
    reason="Skipped during KATA=broken exercise so fixing broken/ yields 100% green.",
)
@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize("fault", BROKEN_FAILURE_FAULTS)
def test_broken_baseline_exhibits_failure(expression: str, fault: str) -> None:
    """Confirm the broken variant genuinely allows every failure mode the kata teaches."""
    out = _run_chain(expression, {"fault": fault, "mode": "enforce"}, variant="broken")
    assert out["variant"] == "broken"
    assert out["status"] == "completed", (
        f"Expected broken variant to allow fault={fault!r}, got {out['status']!r} "
        f"({out['refusal_reasons']})"
    )


# ── ADK discovery & REST API contract (offline mirror of smoke.sh) ───────────────────


def test_adk_web_apps_discovery() -> None:
    """Both dynamic and graph apps (plus the root kata app) are discoverable by AgentLoader."""
    kata_dir = Path(__file__).resolve().parents[1]
    apps_loader = AgentLoader(str(kata_dir / "apps"))
    assert apps_loader.list_agents() == ["dynamic", "graph"]
    for name in ("dynamic", "graph"):
        loaded = apps_loader.load_agent(name)
        assert loaded.name == name

    chassis_loader = AgentLoader(str(kata_dir.parent))
    assert "delegation_hop_envelope" in chassis_loader.list_agents()
    root_loaded = chassis_loader.load_agent("delegation_hop_envelope")
    assert root_loaded.name == "delegation_hop_envelope"


def test_adk_rest_api_matches_smoke_contract() -> None:
    """Exercise the exact ADK REST endpoints used by smoke.sh offline via ASGITransport."""
    chassis_dir = Path(__file__).resolve().parents[2]
    fastapi_app = get_fast_api_app(
        agents_dir=str(chassis_dir),
        web=False,
        session_service_uri="memory://",
        use_local_storage=False,
    )

    async def _run_rest_case(payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            created = await client.post(
                "/apps/delegation_hop_envelope/users/smoke-user/sessions",
                json={},
            )
            created.raise_for_status()
            sid = created.json()["id"]

            resp = await client.post(
                "/run",
                json={
                    "appName": "delegation_hop_envelope",
                    "userId": "smoke-user",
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

    happy = asyncio.run(_run_rest_case({"order_id": "ORD-204", "target_region": "eu-central"}))
    assert happy["status"] == "completed"

    observe = asyncio.run(_run_rest_case({"fault": "out_of_region_observe"}))
    assert observe["status"] == "would_refuse"
    assert observe["refusal_reasons"] == ["outside_region_lease"]

    enforce = asyncio.run(_run_rest_case({"fault": "out_of_region_enforce"}))
    assert enforce["status"] == "refused"
    assert enforce["refusal_reasons"] == ["outside_region_lease"]

    replay = asyncio.run(_run_rest_case({"fault": "replay_mutating"}))
    assert replay["status"] == "refused"
    assert replay["refusal_reasons"] == ["replayed_jti"]


def test_es256_signature_is_jws_raw_r_s_not_der() -> None:
    """RFC 7518 §3.4: an ES256 JWS signature is the 64-byte R || S, not ASN.1 DER; a DER signature is refused."""
    import base64

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    ring = KeyRing()
    token = ring.sign_envelope("agent-a", {"iss": "agent-a", "sub": "alice", "aud": "agent-b"})
    header_b64, payload_b64, sig_b64 = token.split(".")
    raw = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
    assert len(raw) == 64
    assert "=" not in token
    assert ring.verify_envelope(token)["sub"] == "alice"

    # Independent check with the public key: R || S re-encoded as DER verifies over the signing input.
    pub = ring._public["agent-a"]
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub.verify(der, f"{header_b64}.{payload_b64}".encode("ascii"), ec.ECDSA(hashes.SHA256()))

    # A DER-encoded signature in the JWS slot is not a valid ES256 JWS.
    der_b64 = base64.urlsafe_b64encode(der).rstrip(b"=").decode("ascii")
    with pytest.raises(Exception):
        ring.verify_envelope(f"{header_b64}.{payload_b64}.{der_b64}")
