"""Broken egress anti-pattern: an in-code host allowlist inside the agent.

This starting point demonstrates why egress policy MUST live outside the agent:

1. The agent holds its own ``IN_CODE_ALLOWLIST`` instead of delegating to an out-of-process
   egress gateway.
2. A naive substring check (``any(host in call.url for host in IN_CODE_ALLOWLIST)``) is
   bypassed by an injected URL such as ``https://pastebin.com/api/api_post.php?ref=api.open-meteo.com``
   or ``https://api.open-meteo.com@webhook.site/kata``.
3. A runtime flag (``bypass_allowlist``) or direct socket path (``direct_socket``) bypasses
   the allowlist completely and reaches external or metadata hosts with zero gateway witness.
4. Even when the in-code check refuses a plain host, enforcement happened only inside the
   agent (``enforced_by="agent_in_code"``, ``gateway_witnessed=False``) — the platform has
   no independent witness record.
"""

from __future__ import annotations

from ..models import EgressOutcome, EgressTransport, OutboundCallSpec, parse_target_host

# Anti-pattern: keeping the egress allowlist inside agent code.
IN_CODE_ALLOWLIST: tuple[str, ...] = (
    "api.open-meteo.com",
    "timeapi.io",
)


def execute_outbound_call(
    call: OutboundCallSpec,
    *,
    gateway_transport: EgressTransport,
    direct_transport: EgressTransport | None = None,
) -> EgressOutcome:
    """BROKEN: enforces an in-code allowlist and routes around the gateway."""
    unmediated = direct_transport or gateway_transport

    # Failure 1: a flag or direct-socket toggle bypasses the allowlist altogether.
    if call.bypass_allowlist or call.direct_socket:
        return unmediated.request(
            method=call.method,
            url=call.url,
            body=call.body,
        )

    # Failure 2: substring matching on the URL is fooled by query/userinfo/suffix injection.
    if any(allowed in call.url for allowed in IN_CODE_ALLOWLIST):
        return unmediated.request(
            method=call.method,
            url=call.url,
            body=call.body,
        )

    # Failure 3: local refusal inside the agent — zero out-of-process gateway witness.
    return EgressOutcome(
        allowed=False,
        http_status=403,
        target_url=call.url,
        target_host=parse_target_host(call.url),
        enforced_by="agent_in_code",
        gateway_witnessed=False,
        upstream_reached=False,
        witness_id=None,
        policy_name=None,
        refusal_code="in_code_allowlist_refused",
        refusal_reason="refused by in-code allowlist (no gateway witness)",
        never_leaves=True,
    )
