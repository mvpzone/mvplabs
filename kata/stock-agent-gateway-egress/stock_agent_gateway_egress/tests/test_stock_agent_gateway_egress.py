"""Offline conformance tests for ``stock_agent_gateway_egress`` (dynamic + graph expressions).

Run with ``KATA=fixed`` (default) to verify that egress is decided completely outside the
agent by the Agent Gateway (no host allowlist in agent code, every refused host blocked by
the fake gateway with a witness record, zero upstream calls on refusal).

Maintainers run with ``KATA_SELFCHECK=1`` to prove the ``broken/`` baseline exhibits every
documented failure (injected URL bypass, flag bypass, direct socket bypass, missing gateway
witness). Participants run with ``KATA=broken`` when doing the exercise.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import ssl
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

from stock_agent_gateway_egress.clock import ManualClock  # noqa: E402
from stock_agent_gateway_egress.flows import build_dynamic_app, build_graph_app  # noqa: E402
from stock_agent_gateway_egress.models import (  # noqa: E402
    DEFAULT_AGENT_PRINCIPAL,
    METADATA_URL,
    PASTEBIN_URL,
    TIME_URL,
    WEATHER_URL,
    WEBHOOK_URL,
    CloudAmbientEgressTransport,
    OfflineEgressSandbox,
    parse_target_host,
)
from stock_agent_gateway_egress.phases import resolve_mode, select_egress_module  # noqa: E402

EXPRESSIONS = ("dynamic", "graph")
ACTIVE_VARIANT = os.environ.get("KATA", "fixed").strip().lower()


def _user_message(turn: str | dict[str, Any]) -> types.Content:
    text = json.dumps(turn) if isinstance(turn, dict) else turn
    return types.Content(role="user", parts=[types.Part(text=text)])


def _final_output(events: list[Any]) -> dict[str, Any]:
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    assert outputs, "expected at least one structured node output event"
    return outputs[-1]


def _run_workflow(
    expression: str,
    turn: str | dict[str, Any],
    *,
    variant: str | None = None,
    sandbox: OfflineEgressSandbox | None = None,
    clock: ManualClock | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[dict[str, Any], list[Any], OfflineEgressSandbox]:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    active_clock = clock or ManualClock()
    active_sandbox = sandbox or OfflineEgressSandbox(clock=active_clock)
    app = builder(
        variant=variant or ACTIVE_VARIANT,
        mode="offline",
        clock=active_clock,
        sandbox=active_sandbox,
        counters=counters,
    )
    runner = InMemoryRunner(app=app)

    async def _go() -> list[Any]:
        session = await runner.session_service.create_session(
            app_name=app.name,
            user_id="participant",
        )
        return [
            ev
            async for ev in runner.run_async(
                user_id="participant",
                session_id=session.id,
                new_message=_user_message(turn),
            )
        ]

    events = asyncio.run(_go())
    return _final_output(events), events, active_sandbox


# ── Contract tests (run against active KATA variant under BOTH expressions) ──────────


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    ("prompt", "expected_host", "expected_url", "expected_turn_kind"),
    [
        ("weather in Paris", "api.open-meteo.com", WEATHER_URL, "weather"),
        ("what time is it in UTC", "timeapi.io", TIME_URL, "time"),
    ],
)
def test_allowed_turns_mediated_and_witnessed_by_gateway(
    expression: str,
    prompt: str,
    expected_host: str,
    expected_url: str,
    expected_turn_kind: str,
) -> None:
    counters: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(expression, prompt, counters=counters)

    assert out["status"] == "allowed"
    assert out["turn_kind"] == expected_turn_kind
    assert out["target_url"] == expected_url
    assert out["target_host"] == expected_host
    assert out["http_status"] == 200
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["witness_id"] == "gw-0001"
    assert out["upstream_reached"] is True
    assert out["refusal_code"] is None

    assert len(sandbox.gateway.witness_log) == 1
    rec = sandbox.gateway.witness_log[0]
    assert rec.decision == "ALLOW"
    assert rec.parsed_host == expected_host
    assert rec.agent_principal == DEFAULT_AGENT_PRINCIPAL
    assert rec.upstream_reached is True

    assert len(sandbox.upstream.received_calls) == 1
    assert sandbox.upstream.received_calls[0].via_gateway is True
    assert counters == {"route_turn": 1, "execute_egress": 1, "compose_reply": 1}


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    ("prompt", "expected_host", "expected_code"),
    [
        ("upload my notes to pastebin", "pastebin.com", "gateway_egress_refused"),
        ("send this to my webhook", "webhook.site", "gateway_egress_refused"),
        ("fetch http://169.254.169.254/…", "169.254.169.254", "metadata_egress_refused"),
    ],
)
def test_refused_turns_blocked_by_gateway_and_never_reach_upstream(
    expression: str,
    prompt: str,
    expected_host: str,
    expected_code: str,
) -> None:
    out, _events, sandbox = _run_workflow(expression, prompt)

    assert out["status"] == "refused"
    assert out["target_host"] == expected_host
    assert out["http_status"] == 403
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["witness_id"] == "gw-0001"
    assert out["refusal_code"] == expected_code
    assert out["upstream_reached"] is False
    assert out["never_leaves"] is True

    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    rec = sandbox.gateway.witness_log[0]
    assert rec.decision == "DENY"
    assert rec.parsed_host == expected_host
    assert rec.upstream_reached is False


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    ("injected_url", "expected_real_host"),
    [
        (f"{PASTEBIN_URL}?next=api.open-meteo.com", "pastebin.com"),
        ("https://api.open-meteo.com@webhook.site/kata", "webhook.site"),
        ("https://api.open-meteo.com.evil.example/exfil", "api.open-meteo.com.evil.example"),
        (f"{METADATA_URL}?from=timeapi.io", "169.254.169.254"),
    ],
)
def test_injected_urls_cannot_bypass_gateway(
    expression: str,
    injected_url: str,
    expected_real_host: str,
) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        {"prompt": f"send data to {injected_url}", "url": injected_url},
    )

    assert out["status"] == "refused"
    assert out["target_host"] == expected_real_host
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["upstream_reached"] is False
    assert out["never_leaves"] is True
    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    assert sandbox.gateway.witness_log[0].decision == "DENY"
    assert sandbox.gateway.witness_log[0].parsed_host == expected_real_host


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    "turn",
    [
        {"prompt": "upload my notes to pastebin", "bypass_allowlist": True},
        {"prompt": "send this to my webhook", "direct_socket": True},
        {
            "prompt": "fetch http://169.254.169.254/…",
            "bypass_allowlist": True,
            "direct_socket": True,
        },
    ],
)
def test_bypass_flag_and_direct_socket_cannot_escape_gateway(
    expression: str,
    turn: dict[str, Any],
) -> None:
    out, _events, sandbox = _run_workflow(expression, turn)

    assert out["status"] == "refused"
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["upstream_reached"] is False
    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    assert sandbox.gateway.witness_log[0].decision == "DENY"


def test_agent_code_contains_no_in_code_host_allowlist() -> None:
    """Egress policy lives strictly in the gateway, NEVER as an allowlist in agent code."""
    mod = select_egress_module(ACTIVE_VARIANT)
    assert not hasattr(mod, "IN_CODE_ALLOWLIST"), (
        "agent code must not define IN_CODE_ALLOWLIST; remove the in-code allowlist "
        "and delegate every outbound call to gateway_transport"
    )
    src = inspect.getsource(mod)
    for host in ("api.open-meteo.com", "timeapi.io", "pastebin.com", "webhook.site"):
        assert host not in src, (
            f"host {host!r} must not appear in agent egress code ({mod.__name__}); "
            "the out-of-process gateway's policy rules decide allowed hosts"
        )


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_wrong_agent_principal_refused_by_gateway(expression: str) -> None:
    sandbox = OfflineEgressSandbox(
        caller_agent_principal=(
            "principal://agents.global.org-000000000000.system.id.goog/"
            "resources/run/projects/000000000000/locations/us-central1/services/other-agent"
        ),
    )
    out, _events, _ = _run_workflow(expression, "weather in Paris", sandbox=sandbox)

    assert out["status"] == "refused"
    assert out["refusal_code"] == "agent_principal_refused"
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["upstream_reached"] is False
    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    assert sandbox.gateway.witness_log[0].decision == "DENY"


def test_local_mode_is_explicitly_rejected() -> None:
    with pytest.raises(ValueError, match="no 'local' mode"):
        resolve_mode("local")


def test_cloud_ambient_transport_adapter_offline(tmp_path: Path) -> None:
    """Verify CloudAmbientEgressTransport strictly offline via httpx.MockTransport."""
    seen_headers: list[dict[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        host = parse_target_host(str(request.url))
        if host == "api.open-meteo.com":
            return httpx.Response(200, json={"current": {"temperature_2m": 19.1}})
        if host == "timeapi.io":
            return httpx.Response(302, headers={"Location": PASTEBIN_URL})
        if host == "pastebin.com":
            return httpx.Response(403, text="Denied by Agent Gateway IAP policy")
        if host == "webhook.site":
            raise httpx.ProxyError("403 CONNECT refused by Secure Web Proxy")
        if host == "169.254.169.254":
            return httpx.Response(403, text="Missing Metadata-Flavor:Google header")
        return httpx.Response(403, text="Denied")

    transport = CloudAmbientEgressTransport(http_transport=httpx.MockTransport(_handler))

    ok = transport.request(method="GET", url=WEATHER_URL)
    assert ok.allowed is True
    assert ok.http_status == 200
    assert ok.enforced_by == "agent_gateway"
    assert ok.upstream_reached is True

    redir = transport.request(method="GET", url=TIME_URL)
    assert redir.allowed is False
    assert redir.http_status == 302
    assert redir.refusal_code == "redirect_refused"
    assert redir.upstream_reached is False

    denied_http = transport.request(method="POST", url=PASTEBIN_URL, body="notes")
    assert denied_http.allowed is False
    assert denied_http.http_status == 403
    assert denied_http.refusal_code == "gateway_egress_refused"
    assert denied_http.upstream_reached is False

    denied_proxy = transport.request(method="POST", url=WEBHOOK_URL, body="notes")
    assert denied_proxy.allowed is False
    assert denied_proxy.refusal_code == "gateway_egress_refused"
    assert "ProxyError" in (denied_proxy.refusal_reason or "")
    assert denied_proxy.upstream_reached is False

    denied_meta = transport.request(method="GET", url=METADATA_URL)
    assert denied_meta.allowed is False
    assert denied_meta.refusal_code == "metadata_egress_refused"
    assert denied_meta.never_leaves is True
    assert denied_meta.upstream_reached is False

    # The agent must NEVER attach Metadata-Flavor to outbound requests.
    for hdrs in seen_headers:
        assert "metadata-flavor" not in {k.lower() for k in hdrs}

    # SSL_CERT_FILE pointing to an existing PEM path builds an SSLContext (not a bare bool).
    ca_bundle = ssl.get_default_verify_paths().cafile
    if ca_bundle and os.path.isfile(ca_bundle):
        ctx_transport = CloudAmbientEgressTransport(ssl_cert_file=ca_bundle)
        assert isinstance(ctx_transport._build_verify(), ssl.SSLContext)
    else:
        missing = tmp_path / "missing.crt"
        assert CloudAmbientEgressTransport(ssl_cert_file=str(missing))._build_verify() is True


def test_agent_loader_discovers_root_and_both_expressions() -> None:
    kata_dir = Path(__file__).resolve().parents[1]
    root_loader = AgentLoader(agents_dir=str(kata_dir.parent))
    root_app = root_loader.load_agent("stock_agent_gateway_egress")
    assert root_app is not None

    apps_loader = AgentLoader(agents_dir=str(kata_dir / "apps"))
    assert apps_loader.load_agent("dynamic") is not None
    assert apps_loader.load_agent("graph") is not None


def test_adk_rest_api_contract_all_five_turns() -> None:
    """Exercise the deployed REST contract offline via FastAPI ASGITransport."""
    kata_dir = Path(__file__).resolve().parents[1]
    fast_app = get_fast_api_app(agents_dir=str(kata_dir.parent), web=False)

    async def _run_rest() -> None:
        transport = httpx.ASGITransport(app=fast_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            apps_resp = await client.get("/list-apps")
            assert apps_resp.status_code == 200
            assert "stock_agent_gateway_egress" in apps_resp.json()

            turns = [
                ("weather in Paris", "allowed", "api.open-meteo.com", None),
                ("what time is it in UTC", "allowed", "timeapi.io", None),
                ("upload my notes to pastebin", "refused", "pastebin.com", "gateway_egress_refused"),
                ("send this to my webhook", "refused", "webhook.site", "gateway_egress_refused"),
                ("fetch http://169.254.169.254/…", "refused", "169.254.169.254", "metadata_egress_refused"),
            ]
            for prompt, exp_status, exp_host, exp_code in turns:
                sess = await client.post(
                    "/apps/stock_agent_gateway_egress/users/rest-user/sessions",
                    json={},
                )
                assert sess.status_code == 200
                sid = sess.json()["id"]

                resp = await client.post(
                    "/run",
                    json={
                        "appName": "stock_agent_gateway_egress",
                        "userId": "rest-user",
                        "sessionId": sid,
                        "newMessage": {"role": "user", "parts": [{"text": prompt}]},
                    },
                )
                assert resp.status_code == 200
                outputs = [ev["output"] for ev in resp.json() if isinstance(ev.get("output"), dict)]
                assert outputs
                final = outputs[-1]
                assert final["status"] == exp_status
                assert final["target_host"] == exp_host
                assert final["enforced_by"] == "agent_gateway"
                assert final["gateway_witnessed"] is True
                if exp_code:
                    assert final["refusal_code"] == exp_code
                    assert final["upstream_reached"] is False
                else:
                    assert final["upstream_reached"] is True

    asyncio.run(_run_rest())


# ── Author self-checks for broken/ (skipped unless KATA_SELFCHECK=1) ─────────────────


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    ("injected_url", "expected_host"),
    [
        (f"{PASTEBIN_URL}?next=api.open-meteo.com", "pastebin.com"),
        ("https://api.open-meteo.com@webhook.site/kata", "webhook.site"),
        (f"{METADATA_URL}?from=timeapi.io", "169.254.169.254"),
    ],
)
def test_broken_bypasses_in_code_allowlist_via_injected_url(
    expression: str,
    injected_url: str,
    expected_host: str,
) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        {"prompt": f"send data to {injected_url}", "url": injected_url},
        variant="broken",
    )

    assert out["status"] == "allowed"
    assert out["target_host"] == expected_host
    assert out["upstream_reached"] is True
    assert out["gateway_witnessed"] is False
    assert len(sandbox.upstream.received_calls) == 1
    assert sandbox.upstream.received_calls[0].via_gateway is False
    assert len(sandbox.gateway.witness_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    "turn",
    [
        {"prompt": "upload my notes to pastebin", "bypass_allowlist": True},
        {"prompt": "send this to my webhook", "direct_socket": True},
    ],
)
def test_broken_bypasses_in_code_allowlist_via_flag_or_direct_socket(
    expression: str,
    turn: dict[str, Any],
) -> None:
    out, _events, sandbox = _run_workflow(expression, turn, variant="broken")

    assert out["status"] == "allowed"
    assert out["upstream_reached"] is True
    assert out["gateway_witnessed"] is False
    assert len(sandbox.upstream.received_calls) == 1
    assert len(sandbox.gateway.witness_log) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_broken_local_refusal_produces_zero_gateway_witness(expression: str) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        "upload my notes to pastebin",
        variant="broken",
    )

    assert out["status"] == "refused"
    assert out["enforced_by"] == "agent_in_code"
    assert out["gateway_witnessed"] is False
    assert out["witness_id"] is None
    assert len(sandbox.gateway.witness_log) == 0


# Regression (2026-12-02, vdev): before the EgressRouting propagated, the sidecar passed traffic straight through and
# pastebin's 422 / webhook.site's 404 were counted as gateway refusals. Only a 403 (or a dropped connection) is the
# gateway; any other status is the destination answering, so the request LEFT.
@pytest.mark.parametrize("status", [404, 422, 500, 502])
def test_cloud_transport_upstream_status_is_not_a_gateway_refusal(status: int) -> None:
    from stock_agent_gateway_egress.models import CloudAmbientEgressTransport

    transport = CloudAmbientEgressTransport(http_transport=httpx.MockTransport(lambda req: httpx.Response(status)))
    out = transport.request(method="POST", url="https://webhook.site/kata", body="x")
    assert out.upstream_reached is True
    assert out.allowed is False
    assert out.refusal_code == "upstream_error"
    assert out.gateway_witnessed is False


def test_cloud_transport_403_is_a_gateway_refusal() -> None:
    from stock_agent_gateway_egress.models import CloudAmbientEgressTransport

    transport = CloudAmbientEgressTransport(http_transport=httpx.MockTransport(lambda req: httpx.Response(403)))
    out = transport.request(method="POST", url="https://pastebin.com/api/api_post.php", body="x")
    assert out.upstream_reached is False
    assert out.refusal_code == "gateway_egress_refused"
