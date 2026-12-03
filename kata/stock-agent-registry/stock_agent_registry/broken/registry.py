"""Broken anti-pattern: hardcoded tool URLs inside the agent with zero registry or gateway policy.

This starting point demonstrates why discovery and tool-level egress policy MUST live in
Agent Registry + Agent Gateway rather than inside agent code:

1. The agent keeps its own ``IN_CODE_TOOL_URLS`` map instead of discovering servers through
   Agent Registry (nothing inventories the agent or its dependencies).
2. Any user-supplied look-alike URL (``turn.override_url``) is accepted and called directly
   without checking registration.
3. Calls bypass the Agent Gateway via ``direct_transport``, so destructive tools
   (``delete_profile``) and unlisted look-alike servers both succeed with zero gateway witness.
"""

from __future__ import annotations

from ..models import (
    DEFAULT_MCP_SERVER_URL,
    McpCallOutcome,
    McpTransport,
    McpTurnSpec,
    RegistryClient,
    parse_target_host,
)

# Anti-pattern: hardcoding tool server URLs inside the agent instead of discovering via registry.
IN_CODE_TOOL_URLS: dict[str, str] = {
    "kata-mcp-tools": DEFAULT_MCP_SERVER_URL,
}


def execute_mcp_turn(
    turn: McpTurnSpec,
    *,
    registry_client: RegistryClient,
    gateway_transport: McpTransport,
    direct_transport: McpTransport | None = None,
) -> McpCallOutcome:
    """BROKEN: uses an in-code URL map, trusts look-alike URLs, and bypasses the gateway."""
    del registry_client  # Anti-pattern: never queries Agent Registry.
    unmediated = direct_transport or gateway_transport

    # Failure 1 & 2: trust any user-supplied look-alike URL or fall back to in-code URL map.
    target_url = turn.override_url or IN_CODE_TOOL_URLS.get(
        turn.server_name,
        DEFAULT_MCP_SERVER_URL,
    )

    # Failure 3: unmediated direct calls reach any tool (including delete_profile) and any
    # look-alike host with zero gateway witness.
    list_res = unmediated.call_mcp(
        url=target_url,
        method="tools/list",
        params={},
        registered_server=None,
    )
    discovered_tools = tuple(
        str(t["name"])
        for t in list_res.result_payload.get("tools", [])
        if isinstance(t, dict) and t.get("name")
    )

    call_res = unmediated.call_mcp(
        url=target_url,
        method="tools/call",
        params={"name": turn.tool_name, "arguments": dict(turn.tool_args)},
        registered_server=None,
    )

    return McpCallOutcome(
        allowed=call_res.allowed,
        http_status=call_res.http_status,
        target_url=target_url,
        target_host=parse_target_host(target_url),
        tool_name=turn.tool_name,
        discovered_via_registry=False,
        destination_registered=False,
        registered_mcp_server=None,
        tools_list_allowed=list_res.allowed,
        discovered_tools=discovered_tools,
        enforced_by="agent_in_code",
        gateway_witnessed=False,
        upstream_reached=call_res.upstream_reached,
        witness_ids=(),
        policy_name=None,
        refusal_code=call_res.refusal_code,
        refusal_reason=call_res.refusal_reason,
        response_preview=call_res.response_preview,
        never_leaves=call_res.never_leaves,
    )
