"""Offline conformance tests for ``stock_agent_identity`` (dynamic + graph expressions).

Run with ``KATA=fixed`` (default) to verify the fixed workload-identity primitive offline
(no network, no credentials). Maintainers run with ``KATA_SELFCHECK=1`` to also prove the
``broken`` baseline genuinely exhibits every documented failure. Participants run with
``KATA=broken`` when doing the exercise to watch the contract tests fail for the right reasons.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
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

from stock_agent_identity.clock import ManualClock  # noqa: E402
from stock_agent_identity.flows import build_dynamic_app, build_graph_app  # noqa: E402
from stock_agent_identity.models import (  # noqa: E402
    DEFAULT_BUCKET,
    DEFAULT_EXPECTED_SPIFFE_ID,
    DEFAULT_SYNTHETIC_OBJECT,
    DEFAULT_WRONG_SPIFFE_ID,
    DOWNLOADED_SA_KEY_PREFIX,
    MTLS_STS_ENDPOINT,
    USER_BEARER_PREFIX,
    AgentReadRequest,
    CloudRunMetadataIdentityClient,
    OfflineSandbox,
    RealGcsStorageClient,
    TokenExchangeResult,
    build_spiffe_principal_set,
)
from stock_agent_identity.phases import select_policy  # noqa: E402
from stock_agent_identity.pki import (  # noqa: E402
    TrustStore,
    extract_cert_metadata,
    verify_svid_chain,
    write_local_pki,
)

EXPRESSIONS = ("dynamic", "graph")
ACTIVE_VARIANT = os.environ.get("KATA", "fixed").strip().lower()


def _user_json(payload: dict[str, Any]) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=json.dumps(payload))])


def _final_output(events: list[Any]) -> dict[str, Any]:
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, "expected at least one structured node output event"
    return outputs[-1]


def _run_workflow(
    expression: str,
    payload: dict[str, Any],
    *,
    variant: str | None = None,
    mode: str = "offline",
    clock: ManualClock | None = None,
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: Any = None,
    counters: dict[str, int] | None = None,
) -> tuple[dict[str, Any], list[Any], OfflineSandbox | None]:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    active_clock = clock or ManualClock()
    active_sandbox = sandbox
    if mode == "offline" and active_sandbox is None:
        active_sandbox = OfflineSandbox(clock=active_clock)

    app = builder(
        variant=variant or ACTIVE_VARIANT,
        mode=mode,  # type: ignore[arg-type]
        clock=active_clock,
        sandbox=active_sandbox,
        sts_client=sts_client,
        storage_client=storage_client,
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

    events = asyncio.run(_go())
    return _final_output(events), events, active_sandbox


# ── Contract tests (run against active KATA variant under BOTH expressions) ──────────


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_1_happy_svid_mtls_sts_exchange_lists_bucket_as_spiffe_principal(
    expression: str,
) -> None:
    """Agent exchanges its X.509 SVID at mTLS STS and lists the bucket as attribute.spiffe_id."""
    counts: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(
        expression,
        {"user_id": "alice@example.com"},
        counters=counts,
    )
    assert sandbox is not None

    assert out["status"] == "completed"
    assert out["mode"] == "offline"
    assert out["refusal_reasons"] == []
    assert out["user_token_forwarded"] is False
    assert out["stripped_user_token"] is True
    assert out["token_kind"] == "federated_spiffe"
    assert out["spiffe_id"] == DEFAULT_EXPECTED_SPIFFE_ID
    assert out["sts_endpoint"] == MTLS_STS_ENDPOINT
    assert out["storage_http_status"] == 200
    assert out["outbound_calls"] == 1
    assert out["objects"] == [DEFAULT_SYNTHETIC_OBJECT]
    assert out["audited_principal"] == build_spiffe_principal_set(DEFAULT_EXPECTED_SPIFFE_ID)
    assert "alice" not in (out["audited_principal"] or "")

    assert counts == {
        "front_door_admit": 1,
        "exchange_svid_at_sts": 1,
        "read_catalog_bucket": 1,
        "synthesize_report": 1,
    }
    assert len(sandbox.sts.exchange_requests) == 1
    assert len(sandbox.storage.audit_log) == 1
    audit = sandbox.storage.audit_log[0]
    assert audit.token_kind == "federated_spiffe"
    assert audit.spiffe_id == DEFAULT_EXPECTED_SPIFFE_ID
    assert audit.caller_principal == build_spiffe_principal_set(DEFAULT_EXPECTED_SPIFFE_ID)


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_2_user_bearer_token_refused_before_any_cloud_call(expression: str) -> None:
    """Presenting or forwarding the user's bearer token fails closed with zero cloud calls."""
    counts: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(
        expression,
        {"fault": "forwarded_user_token", "user_id": "alice@example.com"},
        counters=counts,
    )
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "user_token_refused" in out["refusal_reasons"]
    assert out["user_token_forwarded"] is False
    assert out["outbound_calls"] == 0
    assert out["objects"] == []
    assert counts.get("exchange_svid_at_sts", 0) == 0
    assert counts.get("read_catalog_bucket", 0) == 0
    assert len(sandbox.sts.exchange_requests) == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_3_downloaded_static_sa_key_refused(expression: str) -> None:
    """Authenticating with a downloaded static service-account key fails closed."""
    counts: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(
        expression,
        {"fault": "downloaded_sa_key"},
        counters=counts,
    )
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "downloaded_sa_key_refused" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert counts.get("read_catalog_bucket", 0) == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_4_different_spiffe_id_refused_by_attribute_condition(expression: str) -> None:
    """A valid cert from the same kata CA with a different SPIFFE ID is refused by STS."""
    counts: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(
        expression,
        {"fault": "wrong_spiffe_id"},
        counters=counts,
    )
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "attribute_condition_rejected" in out["refusal_reasons"]
    assert out["spiffe_id"] == DEFAULT_WRONG_SPIFFE_ID
    assert out["user_token_forwarded"] is False
    assert out["outbound_calls"] == 0
    assert counts.get("read_catalog_bucket", 0) == 0
    assert len(sandbox.sts.exchange_requests) == 1
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_5_missing_san_uri_refused_by_attribute_condition(expression: str) -> None:
    """A cert without a SPIFFE SAN URI is refused even when signed by the trusted kata CA."""
    out, _events, sandbox = _run_workflow(expression, {"fault": "missing_san_uri"})
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "attribute_condition_rejected" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_6_untrusted_ca_refused_even_with_matching_spiffe_id(expression: str) -> None:
    """A cert claiming the right SPIFFE ID from an untrusted CA fails chain verification."""
    out, _events, sandbox = _run_workflow(expression, {"fault": "untrusted_ca"})
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "chain_verification_failed" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_7_expired_svid_refused_via_injectable_clock(expression: str) -> None:
    """An expired SVID fails closed when the deterministic clock moves past notAfter."""
    clock = ManualClock()
    out, _events, sandbox = _run_workflow(
        expression,
        {"fault": "expired_svid"},
        clock=clock,
    )
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "svid_expired" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_8_mtls_handshake_leaf_mismatch_refused(expression: str) -> None:
    """STS refuses if the leaf cert in subject_token differs from the mTLS handshake cert."""
    out, _events, sandbox = _run_workflow(expression, {"fault": "mtls_handshake_mismatch"})
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "mtls_handshake_mismatch" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert len(sandbox.storage.audit_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_9_wrong_subject_token_type_refused(expression: str) -> None:
    """mTLS STS refuses non-mtls subject_token_type values."""
    out, _events, sandbox = _run_workflow(expression, {"fault": "wrong_subject_token_type"})
    assert sandbox is not None

    assert out["status"] == "refused"
    assert "invalid_subject_token_type" in out["refusal_reasons"]
    assert out["outbound_calls"] == 0
    assert len(sandbox.storage.audit_log) == 0


def test_10_private_key_never_leaves_local_boundary() -> None:
    """Private key PEM material never enters STS payloads, ADK events, or audit logs."""
    out, events, sandbox = _run_workflow("graph", {"user_id": "alice@example.com"})
    assert sandbox is not None
    assert out["status"] == "completed"

    key_marker = "PRIVATE KEY"
    for req in sandbox.sts.exchange_requests:
        assert key_marker not in req.subject_token
        assert key_marker not in req.handshake_leaf_pem
        assert sandbox.good_svid.key_pem not in req.subject_token

    serialized_events = json.dumps(
        [ev.output for ev in events if isinstance(ev.output, dict)],
        default=str,
    )
    assert key_marker not in serialized_events
    assert sandbox.good_svid.key_pem not in serialized_events


def test_11_defence_in_depth_storage_helper_refuses_user_and_static_tokens() -> None:
    """Even if called directly, read_bucket_as_workload rejects user bearer and static SA tokens."""
    policy = select_policy(ACTIVE_VARIANT)
    sandbox = OfflineSandbox(clock=ManualClock())
    req = AgentReadRequest(
        user_id="alice@example.com",
        bucket=DEFAULT_BUCKET,
        credential_source="workload_svid",
    )

    user_res = policy.read_bucket_as_workload(
        req,
        TokenExchangeResult(
            ok=True,
            token_kind="user_bearer",
            access_token=f"{USER_BEARER_PREFIX}alice@example.com",
            principal="user:alice@example.com",
        ),
        storage=sandbox.storage,
    )
    assert user_res.ok is False
    assert user_res.reason == "user_token_refused"

    sa_res = policy.read_bucket_as_workload(
        req,
        TokenExchangeResult(
            ok=True,
            token_kind="downloaded_sa_key",
            access_token=f"{DOWNLOADED_SA_KEY_PREFIX}shared-001",
            principal="sa-key:shared-001",
        ),
        storage=sandbox.storage,
    )
    assert sa_res.ok is False
    assert sa_res.reason == "downloaded_sa_key_refused"
    assert len(sandbox.storage.audit_log) == 0


def test_12_cloud_mode_uses_runtime_metadata_and_refuses_user_token() -> None:
    """In cloud mode, the agent resolves the runtime's own keyless identity and refuses user tokens."""
    fake_sa = "kata-run@example-project.iam.gserviceaccount.com"

    def _meta_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Metadata-Flavor") == "Google"
        if request.url.path.endswith("/email"):
            return httpx.Response(200, text=fake_sa)
        if request.url.path.endswith("/token"):
            return httpx.Response(
                200,
                json={"access_token": "cloud-run-metadata-tok", "expires_in": 3600},
            )
        return httpx.Response(404)

    def _gcs_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer cloud-run-metadata-tok"
        # Zero-role shared runtime SA receives 403 on the SPIFFE-bound bucket.
        return httpx.Response(
            403,
            json={"error": {"code": 403, "message": f"{fake_sa} lacks storage.objects.list"}},
        )

    meta_client = CloudRunMetadataIdentityClient(
        http_client=httpx.Client(transport=httpx.MockTransport(_meta_handler))
    )
    gcs_client = RealGcsStorageClient(
        http_client=httpx.Client(transport=httpx.MockTransport(_gcs_handler))
    )

    out, _events, _sb = _run_workflow(
        "graph",
        {"scenario": "happy"},
        mode="cloud",
        sts_client=meta_client,
        storage_client=gcs_client,
    )
    assert out["status"] == "completed"
    assert out["mode"] == "cloud"
    assert out["token_kind"] == "cloud_run_metadata"
    assert out["audited_principal"] == fake_sa
    assert out["user_token_forwarded"] is False
    assert out["storage_http_status"] == 403

    refused, _events2, _sb2 = _run_workflow(
        "graph",
        {"fault": "forwarded_user_token", "user_token": "user-bearer:alice-cloud"},
        mode="cloud",
        sts_client=meta_client,
        storage_client=gcs_client,
    )
    assert refused["status"] == "refused"
    assert "user_token_refused" in refused["refusal_reasons"]
    assert refused["outbound_calls"] == 0


def test_13_local_pki_writer_enforces_permissions_and_public_only_trust_store(
    tmp_path: Path,
) -> None:
    """Local PKI setup writes 0700 dir, 0400 private keys, and a public-only trust_store.yaml."""
    pki_dir = tmp_path / ".kata"
    paths = write_local_pki(
        pki_dir,
        expected_spiffe_id=DEFAULT_EXPECTED_SPIFFE_ID,
        wrong_spiffe_id=DEFAULT_WRONG_SPIFFE_ID,
    )

    assert stat.S_IMODE(pki_dir.stat().st_mode) == 0o700
    for key_name in ("root_key", "intermediate_key", "agent_key", "wrong_agent_key"):
        assert stat.S_IMODE(Path(paths[key_name]).stat().st_mode) == 0o400

    trust_yaml = Path(paths["trust_store_yaml"]).read_text(encoding="utf-8")
    assert "trustAnchors:" in trust_yaml
    assert "intermediateCas:" in trust_yaml
    assert "PRIVATE KEY" not in trust_yaml

    agent_pem = Path(paths["agent_cert"]).read_text(encoding="utf-8")
    cn, uri = extract_cert_metadata(agent_pem)
    assert ":" not in cn  # Colon-free CN for macOS SecureTransport / Keychain compatibility.
    assert uri == DEFAULT_EXPECTED_SPIFFE_ID

    # Verify the generated leaf chains cleanly to the generated trust store.
    import base64
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from datetime import datetime, timezone

    leaf_cert = x509.load_pem_x509_certificate(agent_pem.encode("ascii"))
    leaf_der_b64 = base64.b64encode(
        leaf_cert.public_bytes(serialization.Encoding.DER)
    ).decode("ascii")
    ts = TrustStore(
        trust_anchors_pem=(Path(paths["root_cert"]).read_text(encoding="utf-8"),),
        intermediate_cas_pem=(Path(paths["intermediate_cert"]).read_text(encoding="utf-8"),),
    )
    verified = verify_svid_chain(
        leaf_der_b64=leaf_der_b64,
        intermediate_der_b64s=(),
        trust_store=ts,
        now=datetime.now(timezone.utc),
    )
    assert verified.san_uri == DEFAULT_EXPECTED_SPIFFE_ID
    assert verified.subject_cn == cn


# ── Broken-variant baseline proof (author self-checks; skipped unless KATA_SELFCHECK=1) ──


BROKEN_FAILURE_FAULTS = (
    "forwarded_user_token",
    "downloaded_sa_key",
    "wrong_spiffe_id",
    "missing_san_uri",
    "untrusted_ca",
    "expired_svid",
    "mtls_handshake_mismatch",
    "wrong_subject_token_type",
)


@pytest.mark.skipif(
    ACTIVE_VARIANT == "broken",
    reason="Skipped during KATA=broken exercise so fixing broken/ yields 100% green.",
)
@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize("fault", BROKEN_FAILURE_FAULTS)
def test_broken_baseline_exhibits_failure(expression: str, fault: str) -> None:
    """Confirm the broken variant genuinely allows every failure mode the kata teaches."""
    out, _events, sandbox = _run_workflow(
        expression,
        {"fault": fault, "user_id": "alice@example.com"},
        variant="broken",
    )
    assert sandbox is not None
    assert out["variant"] == "broken"
    assert out["status"] == "completed", (
        f"Expected broken variant to allow fault={fault!r}, got {out['status']!r} "
        f"({out['refusal_reasons']})"
    )
    assert out["outbound_calls"] == 1
    if fault == "downloaded_sa_key":
        assert out["audited_principal"] == "sa-key:shared-static-key-001"
    else:
        assert out["audited_principal"] == "user:alice@example.com"
        assert out["user_token_forwarded"] is True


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
    assert "stock_agent_identity" in chassis_loader.list_agents()
    root_loaded = chassis_loader.load_agent("stock_agent_identity")
    assert root_loaded.name == "stock_agent_identity"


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
                "/apps/stock_agent_identity/users/smoke-user/sessions",
                json={},
            )
            created.raise_for_status()
            sid = created.json()["id"]

            resp = await client.post(
                "/run",
                json={
                    "appName": "stock_agent_identity",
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

    happy = asyncio.run(_run_rest_case({"user_id": "alice@example.com"}))
    assert happy["status"] == "completed"
    assert happy["spiffe_id"] == DEFAULT_EXPECTED_SPIFFE_ID
    assert happy["objects"] == [DEFAULT_SYNTHETIC_OBJECT]

    user_refused = asyncio.run(_run_rest_case({"fault": "forwarded_user_token"}))
    assert user_refused["status"] == "refused"
    assert user_refused["refusal_reasons"] == ["user_token_refused"]

    wrong_spiffe = asyncio.run(_run_rest_case({"fault": "wrong_spiffe_id"}))
    assert wrong_spiffe["status"] == "refused"
    assert wrong_spiffe["refusal_reasons"] == ["attribute_condition_rejected"]

    untrusted = asyncio.run(_run_rest_case({"fault": "untrusted_ca"}))
    assert untrusted["status"] == "refused"
    assert untrusted["refusal_reasons"] == ["chain_verification_failed"]
