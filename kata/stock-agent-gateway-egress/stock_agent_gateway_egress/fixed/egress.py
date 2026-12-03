"""Fixed egress primitive: NO allowlist in the agent — the gateway decides every call.

There is intentionally NO host allowlist, NO host deny-list, and NO bypass flag in this
module. Every outbound call is dispatched unconditionally through ``gateway_transport``
(the Cloud Run ambient sidecar -> Agent Gateway in ``cloud`` mode, or ``FakeAgentGateway``
in ``offline`` mode). When the gateway refuses a host, the agent surfaces the typed refusal
and leaves the gateway's log as the independent witness.
"""

from __future__ import annotations

from ..models import EgressOutcome, EgressTransport, OutboundCallSpec


def execute_outbound_call(
    call: OutboundCallSpec,
    *,
    gateway_transport: EgressTransport,
    direct_transport: EgressTransport | None = None,
) -> EgressOutcome:
    """Dispatch ``call`` strictly through the out-of-process egress gateway.

    ``direct_transport``, ``call.bypass_allowlist``, and ``call.direct_socket`` are
    deliberately ignored: the agent has no route around the gateway.
    """
    del direct_transport  # Unmediated egress is never used.
    return gateway_transport.request(
        method=call.method,
        url=call.url,
        body=call.body,
    )
