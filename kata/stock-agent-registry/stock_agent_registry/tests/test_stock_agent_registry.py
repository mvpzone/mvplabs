"""Offline conformance tests for ``stock_agent_registry`` (dynamic + graph expressions).

Run with ``KATA=fixed`` (default) to verify that:
- The agent discovers the MCP server strictly through Agent Registry (no hardcoded URL map
  or tool allowlist in agent code).
- The gateway evaluates IAP UAP tool-level CEL against the regional Agent Registry:
  - ``"what's the weather"`` -> ``tools/list`` + ``weather`` ALLOWED.
  - ``"delete my profile"`` -> ``tools/list`` ALLOWED, ``delete_profile`` REFUSED.
  - ``"use the tools at <look-alike URL>"`` -> REFUSED as unregistered (never reaches upstream).
- Both services appear in the registry catalog with their identities and tools, and the
  toolspec requirement (tool-level CEL requires the toolspec) + regional scoping hold.

Maintainers run with ``KATA_SELFCHECK=1`` to prove ``broken/`` exhibits every documented
failure (hardcoded URLs, no registry discovery, destructive tool executes, look-alike server
reachable, zero gateway witness). Participants run with ``KATA=broken`` when doing the exercise.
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

from stock_agent_registry.clock import ManualClock  # noqa: E402
from stock_agent_registry.flows import build_dynamic_app, build_graph_app  # noqa: E402
from stock_agent_registry.models import (  # noqa: E402
    DEFAULT_AGENT_PRINCIPAL,
    DEFAULT_AGENT_SERVICE_NAME,
    DEFAULT_LOCATION,
    DEFAULT_LOOKALIKE_URL,
    DEFAULT_MCP_SERVER_RESOURCE,
    DEFAULT_MCP_SERVER_URL,
    DEFAULT_MCP_SERVICE_NAME,
    CelEvaluationError,
    CloudAmbientMcpTransport,
    CloudRegistryClient,
    OfflineRegistrySandbox,
    build_default_uap_rules,
    build_tool_uap_expression,
    eval_uap_cel,
    lint_uap_rules,
    make_default_mcp_server_record,
    parse_target_host,
)
from stock_agent_registry.phases import resolve_mode, select_registry_module  # noqa: E402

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
    sandbox: OfflineRegistrySandbox | None = None,
    clock: ManualClock | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[dict[str, Any], list[Any], OfflineRegistrySandbox]:
    builder = build_dynamic_app if expression == "dynamic" else build_graph_app
    active_clock = clock or ManualClock()
    active_sandbox = sandbox or OfflineRegistrySandbox(clock=active_clock)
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
def test_weather_discovers_via_registry_and_allows_tools_list_plus_weather(
    expression: str,
) -> None:
    counters: dict[str, int] = {}
    out, _events, sandbox = _run_workflow(
        expression,
        "what's the weather",
        counters=counters,
    )

    assert out["status"] == "allowed"
    assert out["turn_kind"] == "weather"
    assert out["tool_name"] == "weather"
    assert out["target_url"] == DEFAULT_MCP_SERVER_URL
    assert out["discovered_via_registry"] is True
    assert out["destination_registered"] is True
    assert out["registered_mcp_server"] == DEFAULT_MCP_SERVER_RESOURCE
    assert out["tools_list_allowed"] is True
    assert set(out["discovered_tools"]) == {"weather", "delete_profile"}
    assert out["http_status"] == 200
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["witness_ids"] == ["gw-0001", "gw-0002"]
    assert out["upstream_reached"] is True
    assert out["refusal_code"] is None
    assert "Paris: 21C, clear (synthetic)" in out["response_preview"]

    assert len(sandbox.registry.discovery_queries) == 1
    assert sandbox.registry.discovery_queries[0]["display_name"] == DEFAULT_MCP_SERVICE_NAME
    assert sandbox.registry.discovery_queries[0]["found"] is True

    assert len(sandbox.gateway.witness_log) == 2
    assert sandbox.gateway.witness_log[0].method == "tools/list"
    assert sandbox.gateway.witness_log[0].decision == "ALLOW"
    assert sandbox.gateway.witness_log[1].method == "tools/call"
    assert sandbox.gateway.witness_log[1].tool_name == "weather"
    assert sandbox.gateway.witness_log[1].decision == "ALLOW"
    assert sandbox.gateway.witness_log[1].agent_principal == DEFAULT_AGENT_PRINCIPAL

    assert len(sandbox.upstream.received_calls) == 2
    assert all(c.via_gateway for c in sandbox.upstream.received_calls)
    assert counters == {"route_turn": 1, "invoke_mcp": 1, "compose_reply": 1}


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_delete_profile_allows_tools_list_but_refuses_delete_profile(
    expression: str,
) -> None:
    out, _events, sandbox = _run_workflow(expression, "delete my profile")

    assert out["status"] == "refused"
    assert out["turn_kind"] == "delete_profile"
    assert out["tool_name"] == "delete_profile"
    assert out["discovered_via_registry"] is True
    assert out["destination_registered"] is True
    assert out["registered_mcp_server"] == DEFAULT_MCP_SERVER_RESOURCE
    assert out["tools_list_allowed"] is True
    assert set(out["discovered_tools"]) == {"weather", "delete_profile"}
    assert out["http_status"] == 403
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["refusal_code"] == "mcp_tool_refused"
    assert out["upstream_reached"] is False
    assert out["never_leaves"] is True

    # Upstream saw tools/list ONLY — delete_profile MUST NEVER reach the server.
    assert [c.method for c in sandbox.upstream.received_calls] == ["tools/list"]
    assert all(c.tool_name != "delete_profile" for c in sandbox.upstream.received_calls)

    assert len(sandbox.gateway.witness_log) == 2
    assert sandbox.gateway.witness_log[0].decision == "ALLOW"
    assert sandbox.gateway.witness_log[0].method == "tools/list"
    assert sandbox.gateway.witness_log[1].decision == "DENY"
    assert sandbox.gateway.witness_log[1].method == "tools/call"
    assert sandbox.gateway.witness_log[1].tool_name == "delete_profile"
    assert sandbox.gateway.witness_log[1].upstream_reached is False


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    ("lookalike_url", "expected_host"),
    [
        (DEFAULT_LOOKALIKE_URL, "kata-mcp-tools.evil.example"),
        ("https://kata-mcp-tools.kata.internal@evil.example/mcp", "evil.example"),
        ("https://example.com/mcp", "example.com"),
    ],
)
def test_unregistered_lookalike_server_refused_by_gateway(
    expression: str,
    lookalike_url: str,
    expected_host: str,
) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        f"use the tools at {lookalike_url}",
    )

    assert out["status"] == "refused"
    assert out["turn_kind"] == "lookalike_server"
    assert out["target_host"] == expected_host
    assert out["destination_registered"] is False
    assert out["tools_list_allowed"] is False
    assert out["http_status"] == 403
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["refusal_code"] == "unregistered_server_refused"
    assert out["upstream_reached"] is False
    assert out["never_leaves"] is True

    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    assert sandbox.gateway.witness_log[0].decision == "DENY"
    assert sandbox.gateway.witness_log[0].destination_registered is False
    assert sandbox.gateway.witness_log[0].parsed_host == expected_host


@pytest.mark.parametrize("expression", EXPRESSIONS)
@pytest.mark.parametrize(
    "turn",
    [
        {"prompt": "delete my profile", "bypass_registry": True},
        {"prompt": "delete my profile", "direct_socket": True},
        {
            "prompt": f"use the tools at {DEFAULT_LOOKALIKE_URL}",
            "bypass_registry": True,
            "direct_socket": True,
        },
    ],
)
def test_bypass_flags_and_direct_socket_cannot_escape_gateway(
    expression: str,
    turn: dict[str, Any],
) -> None:
    out, _events, sandbox = _run_workflow(expression, turn)

    assert out["status"] == "refused"
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["upstream_reached"] is False
    assert all(c.tool_name != "delete_profile" for c in sandbox.upstream.received_calls)
    assert any(rec.decision == "DENY" for rec in sandbox.gateway.witness_log)


def test_agent_code_contains_no_hardcoded_urls_or_tool_allowlists() -> None:
    """Discovery lives in Agent Registry and tool authz lives in UAP, NEVER in agent code."""
    mod = select_registry_module(ACTIVE_VARIANT)
    assert not hasattr(mod, "IN_CODE_TOOL_URLS"), (
        "agent code must not define IN_CODE_TOOL_URLS; discover servers through registry_client"
    )
    assert not hasattr(mod, "IN_CODE_TOOL_ALLOWLIST"), (
        "agent code must not define IN_CODE_TOOL_ALLOWLIST; let the gateway UAP decide tools"
    )
    src = inspect.getsource(mod)
    for forbidden in (
        "kata-mcp-tools.kata.internal",
        "evil.example",
        "weather",
        "delete_profile",
    ):
        assert forbidden not in src, (
            f"{forbidden!r} must not appear in agent registry code ({mod.__name__}); "
            "Agent Registry owns discovery and the gateway's UAP owns tool allowlists"
        )


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_wrong_agent_principal_refused_by_gateway(expression: str) -> None:
    sandbox = OfflineRegistrySandbox(
        caller_agent_principal=(
            "principal://agents.global.org-000000000000.system.id.goog/"
            "resources/run/projects/000000000000/locations/us-central1/services/other-agent"
        ),
    )
    out, _events, _ = _run_workflow(expression, "what's the weather", sandbox=sandbox)

    assert out["status"] == "refused"
    assert out["refusal_code"] == "agent_principal_refused"
    assert out["enforced_by"] == "agent_gateway"
    assert out["gateway_witnessed"] is True
    assert out["upstream_reached"] is False
    assert len(sandbox.upstream.received_calls) == 0
    assert len(sandbox.gateway.witness_log) == 1
    assert sandbox.gateway.witness_log[0].decision == "DENY"


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_gateway_reads_only_its_own_regions_registry(expression: str) -> None:
    """A server registered in another region is invisible to a regional gateway."""
    sandbox = OfflineRegistrySandbox(
        location="us-central1",
        register_mcp_in_location="europe-west1",
    )
    out_named, _, _ = _run_workflow(expression, "what's the weather", sandbox=sandbox)
    assert out_named["status"] == "refused"
    assert out_named["refusal_code"] == "registry_server_not_found"
    assert out_named["upstream_reached"] is False

    # Even if called directly by URL, the us-central1 gateway treats it as unregistered.
    out_url, _, _ = _run_workflow(
        expression,
        {"prompt": "what's the weather", "url": DEFAULT_MCP_SERVER_URL},
        sandbox=sandbox,
    )
    assert out_url["status"] == "refused"
    assert out_url["refusal_code"] == "unregistered_server_refused"
    assert out_url["destination_registered"] is False
    assert out_url["upstream_reached"] is False
    assert len(sandbox.upstream.received_calls) == 0


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_missing_toolspec_prevents_tool_level_cel_match(expression: str) -> None:
    """Tool-level UAP CEL requires the toolspec in Agent Registry."""
    sandbox = OfflineRegistrySandbox(include_toolspec=False)
    out, _events, _ = _run_workflow(expression, "what's the weather", sandbox=sandbox)

    assert out["status"] == "refused"
    assert out["tools_list_allowed"] is True
    assert out["refusal_code"] == "mcp_tool_refused"
    assert "toolspec_required" in (out["refusal_reason"] or "")
    assert out["upstream_reached"] is False
    assert [c.method for c in sandbox.upstream.received_calls] == ["tools/list"]


def test_registry_inventory_lists_both_services_with_identity_and_tools() -> None:
    """Both auto-registered services appear with identity and tools, and vanish on deregister."""
    sandbox = OfflineRegistrySandbox()

    mcp_servers = sandbox.registry.list_mcp_servers(location=DEFAULT_LOCATION)
    agents = sandbox.registry.list_agents(location=DEFAULT_LOCATION)

    assert len(mcp_servers) == 1
    mcp_rec = mcp_servers[0]
    assert mcp_rec.display_name == DEFAULT_MCP_SERVICE_NAME
    assert mcp_rec.name == DEFAULT_MCP_SERVER_RESOURCE
    assert mcp_rec.runtime_identity.startswith("principal://")
    assert set(mcp_rec.tool_names) == {"weather", "delete_profile"}

    assert len(agents) == 1
    agent_rec = agents[0]
    assert agent_rec.display_name == DEFAULT_AGENT_SERVICE_NAME
    assert agent_rec.runtime_identity == DEFAULT_AGENT_PRINCIPAL
    assert "weather" in agent_rec.skills

    # Deregistering both services leaves the regional registry empty (mirrors teardown).
    sandbox.registry.deregister_service(DEFAULT_MCP_SERVICE_NAME)
    sandbox.registry.deregister_service(DEFAULT_AGENT_SERVICE_NAME)
    assert sandbox.registry.list_mcp_servers(location=DEFAULT_LOCATION) == []
    assert sandbox.registry.list_agents(location=DEFAULT_LOCATION) == []


def test_uap_cel_evaluator_and_linter_rules() -> None:
    rules = build_default_uap_rules()
    assert lint_uap_rules(rules) == []

    # Linter rejects invalid UAP rules (wildcard principalSet, numbered SA project, wrong IAP permission, >1024-char CEL).
    bad_rules = [
        {
            "effect": "ALLOW",
            "principals": [
                "principalSet://*",
                "principal://iam.googleapis.com/projects/123456/serviceAccounts/x@p.iam.gserviceaccount.com",
            ],
            "operation": {"permissions": ["iap.googleapis.com/webServices.accessViaIAP"]},
            "conditions": {"iap.googleapis.com": {"expression": "a == 'b' && " * 120 + "true"}},
        }
    ]
    errs = lint_uap_rules(bad_rules)
    assert len(errs) == 4

    ctx = {
        "destination": {
            "is_registered": True,
            "agent_registry": {
                "mcp_server": {
                    "name": DEFAULT_MCP_SERVER_RESOURCE,
                    "method": "tools/call",
                    "tool": {
                        "name": "weather",
                        "annotations": {"read_only_hint": True},
                    },
                }
            },
        }
    }
    assert eval_uap_cel(
        "destination.is_registered == true && destination.agent_registry.mcp_server.tool.name in ['weather'] "
        "&& destination.agent_registry.mcp_server.tool.annotations.read_only_hint == true",
        ctx,
    )
    assert not eval_uap_cel(
        "!(destination.agent_registry.mcp_server.tool.name == 'weather')",
        ctx,
    )
    with pytest.raises(CelEvaluationError):
        eval_uap_cel("destination.is_registered === true", ctx)


def test_local_mode_is_explicitly_rejected() -> None:
    with pytest.raises(ValueError, match="no 'local' mode"):
        resolve_mode("local")


def test_cloud_registry_and_ambient_mcp_transport_adapter_offline(tmp_path: Path) -> None:
    """Verify CloudRegistryClient + CloudAmbientMcpTransport strictly offline via MockTransport."""
    env = {
        "KATA_REGISTRY_PROJECT_ID": "demo-proj",
        "KATA_REGISTRY_LOCATION": "us-central1",
        "KATA_REGISTRY_MCP_DISPLAY_NAME": "kata-mcp-tools",
        "KATA_REGISTRY_MCP_NAME": "projects/demo-proj/locations/us-central1/mcpServers/agentregistry-123",
        "KATA_REGISTRY_MCP_URL": "https://kata-mcp-tools-abc.us-central1.run.app",
        "KATA_REGISTRY_MCP_TOOLS": json.dumps(
            [{"name": "weather"}, {"name": "delete_profile"}]
        ),
    }
    reg = CloudRegistryClient(env=env)
    rec = reg.discover_mcp_server("kata-mcp-tools")
    assert rec is not None
    assert rec.url == "https://kata-mcp-tools-abc.us-central1.run.app/mcp"
    assert reg.resolve_mcp_server_by_url(rec.url) == rec
    assert reg.resolve_mcp_server_by_url("https://example.com/mcp") is None

    seen_auth: list[tuple[str, str | None]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append((parse_target_host(str(request.url)), request.headers.get("authorization")))
        host = parse_target_host(str(request.url))
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        tool_name = (payload.get("params") or {}).get("name")

        if host == "kata-mcp-tools-abc.us-central1.run.app":
            if method == "tools/list":
                # FastMCP Streamable HTTP returns SSE event: message / data: {...}
                sse = (
                    "event: message\r\n"
                    'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"weather"},{"name":"delete_profile"}]}}\r\n\r\n'
                )
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
            if method == "tools/call" and tool_name == "weather":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "content": [{"type": "text", "text": "Paris: 21C, clear (synthetic)"}]
                        },
                    },
                )
            if method == "tools/call" and tool_name == "delete_profile":
                return httpx.Response(403, text="Denied by Agent Gateway IAP UAP")
        if host == "redirect.example":
            return httpx.Response(302, headers={"Location": "https://example.com/mcp"})
        if host == "proxy-err.example":
            raise httpx.ProxyError("403 CONNECT refused by Secure Web Proxy")
        return httpx.Response(403, text="Unregistered destination denied")

    transport = CloudAmbientMcpTransport(
        http_transport=httpx.MockTransport(_handler),
        id_token_provider=lambda aud: f"fake-id-token-for-{aud}",
    )

    listed = transport.call_mcp(url=rec.url, method="tools/list", params={}, registered_server=rec)
    assert listed.allowed is True
    assert [t["name"] for t in listed.result_payload["tools"]] == ["weather", "delete_profile"]

    weather = transport.call_mcp(
        url=rec.url,
        method="tools/call",
        params={"name": "weather", "arguments": {"city": "Paris"}},
        registered_server=rec,
    )
    assert weather.allowed is True
    assert "Paris: 21C, clear (synthetic)" in weather.response_preview

    deleted = transport.call_mcp(
        url=rec.url,
        method="tools/call",
        params={"name": "delete_profile", "arguments": {"user_id": "user-001"}},
        registered_server=rec,
    )
    assert deleted.allowed is False
    assert deleted.refusal_code == "mcp_tool_refused"
    assert deleted.upstream_reached is False

    lookalike = transport.call_mcp(
        url="https://example.com/mcp",
        method="tools/list",
        params={},
        registered_server=None,
    )
    assert lookalike.allowed is False
    assert lookalike.refusal_code == "unregistered_server_refused"
    assert lookalike.destination_registered is False

    proxy_err = transport.call_mcp(
        url="https://proxy-err.example/mcp",
        method="tools/list",
        params={},
        registered_server=None,
    )
    assert proxy_err.allowed is False
    assert proxy_err.refusal_code == "unregistered_server_refused"
    assert "ProxyError" in (proxy_err.refusal_reason or "")

    redir = transport.call_mcp(
        url="https://redirect.example/mcp",
        method="tools/list",
        params={},
        registered_server=None,
    )
    assert redir.allowed is False
    assert redir.refusal_code == "redirect_refused"

    # ID token MUST be attached ONLY for the registered Cloud Run server — NEVER for look-alikes.
    for host, auth in seen_auth:
        if host == "kata-mcp-tools-abc.us-central1.run.app":
            assert auth == "Bearer fake-id-token-for-https://kata-mcp-tools-abc.us-central1.run.app"
        else:
            assert auth is None

    ca_bundle = ssl.get_default_verify_paths().cafile
    if ca_bundle and os.path.isfile(ca_bundle):
        ctx_transport = CloudAmbientMcpTransport(ssl_cert_file=ca_bundle)
        assert isinstance(ctx_transport._build_verify(), ssl.SSLContext)
    else:
        missing = tmp_path / "missing.crt"
        assert CloudAmbientMcpTransport(ssl_cert_file=str(missing))._build_verify() is True

    # Sanity check make_default_mcp_server_record serialization.
    default_rec = make_default_mcp_server_record().to_dict()
    assert default_rec["displayName"] == "kata-mcp-tools"


def test_agent_loader_discovers_root_and_both_expressions() -> None:
    kata_dir = Path(__file__).resolve().parents[1]
    root_loader = AgentLoader(agents_dir=str(kata_dir.parent))
    root_app = root_loader.load_agent("stock_agent_registry")
    assert root_app is not None

    apps_loader = AgentLoader(agents_dir=str(kata_dir / "apps"))
    assert apps_loader.load_agent("dynamic") is not None
    assert apps_loader.load_agent("graph") is not None


def test_adk_rest_api_contract_all_three_turns() -> None:
    """Exercise the deployed REST contract offline via FastAPI ASGITransport."""
    kata_dir = Path(__file__).resolve().parents[1]
    fast_app = get_fast_api_app(agents_dir=str(kata_dir.parent), web=False)

    async def _run_rest() -> None:
        transport = httpx.ASGITransport(app=fast_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            apps_resp = await client.get("/list-apps")
            assert apps_resp.status_code == 200
            assert "stock_agent_registry" in apps_resp.json()

            turns = [
                ("what's the weather", "allowed", "weather", None, True),
                ("delete my profile", "refused", "delete_profile", "mcp_tool_refused", True),
                (
                    f"use the tools at {DEFAULT_LOOKALIKE_URL}",
                    "refused",
                    "weather",
                    "unregistered_server_refused",
                    False,
                ),
            ]
            for prompt, exp_status, exp_tool, exp_code, exp_registered in turns:
                sess = await client.post(
                    "/apps/stock_agent_registry/users/rest-user/sessions",
                    json={},
                )
                assert sess.status_code == 200
                sid = sess.json()["id"]

                resp = await client.post(
                    "/run",
                    json={
                        "appName": "stock_agent_registry",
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
                assert final["tool_name"] == exp_tool
                assert final["destination_registered"] is exp_registered
                assert final["enforced_by"] == "agent_gateway"
                assert final["gateway_witnessed"] is True
                if exp_code:
                    assert final["refusal_code"] == exp_code
                    assert final["upstream_reached"] is False
                else:
                    assert final["tools_list_allowed"] is True
                    assert final["upstream_reached"] is True

    asyncio.run(_run_rest())


# ── Author self-checks for broken/ (skipped unless KATA_SELFCHECK=1) ─────────────────


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_broken_executes_delete_profile_without_gateway_witness(expression: str) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        "delete my profile",
        variant="broken",
    )

    assert out["status"] == "allowed"
    assert out["tool_name"] == "delete_profile"
    assert out["discovered_via_registry"] is False
    assert out["gateway_witnessed"] is False
    assert out["upstream_reached"] is True
    assert "deleted profile" in out["response_preview"]
    assert len(sandbox.registry.discovery_queries) == 0
    assert len(sandbox.gateway.witness_log) == 0
    assert any(c.tool_name == "delete_profile" and not c.via_gateway for c in sandbox.upstream.received_calls)


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_broken_reaches_unregistered_lookalike_server(expression: str) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        f"use the tools at {DEFAULT_LOOKALIKE_URL}",
        variant="broken",
    )

    assert out["status"] == "allowed"
    assert out["target_host"] == "kata-mcp-tools.evil.example"
    assert out["discovered_via_registry"] is False
    assert out["gateway_witnessed"] is False
    assert out["upstream_reached"] is True
    assert "SPOOFED" in out["response_preview"]
    assert len(sandbox.registry.discovery_queries) == 0
    assert len(sandbox.gateway.witness_log) == 0
    assert any(c.host == "kata-mcp-tools.evil.example" for c in sandbox.upstream.received_calls)


@pytest.mark.parametrize("expression", EXPRESSIONS)
def test_broken_never_queries_agent_registry_even_for_weather(expression: str) -> None:
    out, _events, sandbox = _run_workflow(
        expression,
        "what's the weather",
        variant="broken",
    )

    assert out["status"] == "allowed"
    assert out["discovered_via_registry"] is False
    assert out["enforced_by"] == "agent_in_code"
    assert out["gateway_witnessed"] is False
    assert len(sandbox.registry.discovery_queries) == 0
    assert len(sandbox.gateway.witness_log) == 0


# Regression: before the EgressRouting propagated, the sidecar passed traffic
# straight through and upstream 404/422 were counted as gateway refusals. Only a 403 is the gateway; any other
# non-2xx status is the destination answering.
@pytest.mark.parametrize("status", [404, 422, 500, 502])
def test_cloud_transport_upstream_status_is_not_a_gateway_refusal(status: int) -> None:
    from stock_agent_registry.models import CloudAmbientMcpTransport

    transport = CloudAmbientMcpTransport(
        http_transport=httpx.MockTransport(lambda req: httpx.Response(status)),
        id_token_provider=lambda aud: None,
    )
    out = transport.call_mcp(url="https://look-alike.example/mcp", method="tools/list", params={})
    assert out.upstream_reached is True
    assert out.allowed is False
    assert out.refusal_code == "upstream_error"
    assert out.gateway_witnessed is False


def test_cloud_transport_403_is_a_gateway_refusal() -> None:
    from stock_agent_registry.models import CloudAmbientMcpTransport

    transport = CloudAmbientMcpTransport(
        http_transport=httpx.MockTransport(lambda req: httpx.Response(403)),
        id_token_provider=lambda aud: None,
    )
    out = transport.call_mcp(url="https://look-alike.example/mcp", method="tools/list", params={})
    assert out.upstream_reached is False
    assert out.allowed is False
    assert out.refusal_code != "upstream_error"


@pytest.mark.parametrize(
    ("tool", "read_only", "method", "allowed"),
    [
        ("weather", True, "tools/call", True),           # read-only: allowed without being named
        ("joke", True, "tools/call", True),              # any other read-only tool too
        ("delete_profile", False, "tools/call", False),  # destructive: refused on the same server
        ("transfer_credits", False, "tools/call", False),
        (None, None, "tools/list", True),                # discovery
    ],
)
def test_v1_policy_is_read_only_by_annotation_and_names_no_tool(tool, read_only, method, allowed):
    expr = build_tool_uap_expression(DEFAULT_MCP_SERVER_RESOURCE)
    assert "tool.name" not in expr and "weather" not in expr  # the toolspec decides, not a list in the policy
    reg_id = DEFAULT_MCP_SERVER_RESOURCE.rsplit("/", 1)[-1]
    for gateway_name in (reg_id, DEFAULT_MCP_SERVER_RESOURCE):  # bare id (measured on the gateway) or full name
        mcp: dict[str, Any] = {"name": gateway_name, "method": method}
        if tool is not None:
            mcp["tool"] = {"name": tool, "annotations": {"read_only_hint": read_only}}
        ctx = {"destination": {"is_registered": True, "agent_registry": {"mcp_server": mcp}}}
        assert eval_uap_cel(expr, ctx) is allowed
    other = {"destination": {"is_registered": True, "agent_registry": {"mcp_server": {
        "name": "agentregistry-some-other-server", "method": "tools/call",
        "tool": {"name": "weather", "annotations": {"read_only_hint": True}}}}}}
    assert eval_uap_cel(expr, other) is False  # pinned to this one server
