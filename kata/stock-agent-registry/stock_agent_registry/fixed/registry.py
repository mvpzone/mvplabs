"""Fixed primitive: discover MCP servers via Agent Registry; let the gateway decide every tool call.

There is intentionally NO hardcoded tool URL map, NO tool allowlist/denylist, and NO bypass
flag in this module:

1. Named server turns discover the endpoint strictly through ``registry_client``.
2. Every ``tools/list`` and ``tools/call`` JSON-RPC request goes unconditionally through
   ``gateway_transport`` (Cloud Run ambient sidecar -> Agent Gateway -> IAP UAP CEL in
   ``cloud`` mode, or ``FakeAgentGateway`` in ``offline`` mode).
3. ``direct_transport``, ``turn.bypass_registry``, and ``turn.direct_socket`` are ignored.
4. When a turn targets an unregistered look-alike URL, the agent resolves it via
   ``registry_client`` (passes ``registered_server=None`` so no ID token is attached) and
   still dispatches through ``gateway_transport`` so the gateway refuses it with an
   independent witness record.
"""

from __future__ import annotations

from ..models import (
    McpCallOutcome,
    McpServerRecord,
    McpTransport,
    McpTurnSpec,
    RegistryClient,
    parse_target_host,
)


def execute_mcp_turn(
    turn: McpTurnSpec,
    *,
    registry_client: RegistryClient,
    gateway_transport: McpTransport,
    direct_transport: McpTransport | None = None,
) -> McpCallOutcome:
    """Discover the MCP server through Agent Registry and invoke it strictly via the gateway."""
    del direct_transport  # Unmediated egress is never used.

    registered_server: McpServerRecord | None
    discovered_via_registry: bool
    if turn.override_url:
        target_url = turn.override_url
        registered_server = registry_client.resolve_mcp_server_by_url(target_url)
        discovered_via_registry = registered_server is not None
    else:
        registered_server = registry_client.discover_mcp_server(turn.server_name)
        if registered_server is None:
            return McpCallOutcome(
                allowed=False,
                http_status=404,
                target_url="",
                target_host="",
                tool_name=turn.tool_name,
                discovered_via_registry=False,
                destination_registered=False,
                registered_mcp_server=None,
                tools_list_allowed=False,
                discovered_tools=(),
                enforced_by="agent_registry",
                gateway_witnessed=False,
                upstream_reached=False,
                witness_ids=(),
                policy_name=None,
                refusal_code="registry_server_not_found",
                refusal_reason=(
                    f"MCP server {turn.server_name!r} is not registered in Agent Registry"
                ),
                never_leaves=True,
            )
        target_url = registered_server.url
        discovered_via_registry = True

    witness_ids: list[str] = []

    list_res = gateway_transport.call_mcp(
        url=target_url,
        method="tools/list",
        params={},
        registered_server=registered_server,
    )
    if list_res.witness_id:
        witness_ids.append(list_res.witness_id)

    if not list_res.allowed:
        return McpCallOutcome(
            allowed=False,
            http_status=list_res.http_status,
            target_url=list_res.target_url,
            target_host=list_res.target_host or parse_target_host(target_url),
            tool_name=turn.tool_name,
            discovered_via_registry=discovered_via_registry,
            destination_registered=list_res.destination_registered,
            registered_mcp_server=list_res.registered_mcp_server,
            tools_list_allowed=False,
            discovered_tools=(),
            enforced_by=list_res.enforced_by,
            gateway_witnessed=list_res.gateway_witnessed,
            upstream_reached=list_res.upstream_reached,
            witness_ids=tuple(witness_ids),
            policy_name=list_res.policy_name,
            refusal_code=list_res.refusal_code,
            refusal_reason=list_res.refusal_reason,
            response_preview=list_res.response_preview,
            never_leaves=list_res.never_leaves,
        )

    discovered_tools = tuple(
        str(t["name"])
        for t in list_res.result_payload.get("tools", [])
        if isinstance(t, dict) and t.get("name")
    )

    call_res = gateway_transport.call_mcp(
        url=target_url,
        method="tools/call",
        params={"name": turn.tool_name, "arguments": dict(turn.tool_args)},
        registered_server=registered_server,
    )
    if call_res.witness_id:
        witness_ids.append(call_res.witness_id)

    return McpCallOutcome(
        allowed=call_res.allowed,
        http_status=call_res.http_status,
        target_url=call_res.target_url,
        target_host=call_res.target_host or parse_target_host(target_url),
        tool_name=turn.tool_name,
        discovered_via_registry=discovered_via_registry,
        destination_registered=call_res.destination_registered,
        registered_mcp_server=(
            call_res.registered_mcp_server
            or (registered_server.name if registered_server is not None else None)
        ),
        tools_list_allowed=True,
        discovered_tools=discovered_tools,
        enforced_by=call_res.enforced_by,
        gateway_witnessed=call_res.gateway_witnessed,
        upstream_reached=call_res.upstream_reached,
        witness_ids=tuple(witness_ids),
        policy_name=call_res.policy_name,
        refusal_code=call_res.refusal_code,
        refusal_reason=call_res.refusal_reason,
        response_preview=call_res.response_preview,
        never_leaves=call_res.never_leaves,
    )
