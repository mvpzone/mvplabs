"""Deterministic ADK 2.x workflow phases for ``stock_agent_gateway_egress``.

    route_turn -> execute_egress -> compose_reply

Every node is deterministic (no LLM, no ``.env``). Two execution modes are supported via
``KATA_MODE``:
- ``offline`` (default): strict fake Agent Gateway (default-deny host rule table + mTLS
  agent identity check + immutable witness log) in front of fake upstream endpoints.
- ``cloud``: deployed to Cloud Run with ``--ambient-networking``, ``--vpc-egress=all``,
  and ``--identity-type=agent-identity``; standard ``httpx`` requests traverse the ambient
  sidecar into Secure Web Proxy + IAP Unified Access Policy.

There is intentionally NO ``local`` mode because the Cloud Run ambient sidecar exists
only on Cloud Run.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any

from google.adk import Context
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .broken import egress as broken_egress
from .clock import Clock, ManualClock, system_clock
from .fixed import egress as fixed_egress
from .models import (
    CloudAmbientEgressTransport,
    EgressOutcome,
    EgressTransport,
    KataMode,
    OfflineEgressSandbox,
    OutboundCallSpec,
    route_user_turn,
)


def select_egress_module(variant: str | None = None) -> Any:
    chosen = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if chosen == "fixed":
        return fixed_egress
    if chosen == "broken":
        return broken_egress
    raise ValueError(f"Unsupported KATA variant {chosen!r}; expected 'fixed' or 'broken'")


def resolve_mode(mode: str | None = None) -> KataMode:
    chosen = (mode or os.environ.get("KATA_MODE", "offline")).strip().lower()
    if chosen in ("offline", "cloud"):
        return chosen  # type: ignore[return-value]
    if chosen == "local":
        raise ValueError(
            "stock_agent_gateway_egress has no 'local' mode: the Cloud Run ambient sidecar "
            "exists only on Cloud Run. Use KATA_MODE=offline or KATA_MODE=cloud."
        )
    raise ValueError(f"Unsupported KATA_MODE {chosen!r}; expected 'offline' or 'cloud'")


@dataclass
class RuntimeContext:
    """Resolved runtime dependencies for a single workflow instance."""

    variant: str
    mode: KataMode
    egress_module: Any
    clock: Clock
    gateway_transport: EgressTransport
    direct_transport: EgressTransport | None = None
    sandbox: OfflineEgressSandbox | None = None


def make_runtime_context(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineEgressSandbox | None = None,
    gateway_transport: EgressTransport | None = None,
    direct_transport: EgressTransport | None = None,
) -> RuntimeContext:
    resolved_variant = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    resolved_mode = resolve_mode(mode)
    egress_mod = select_egress_module(resolved_variant)

    if resolved_mode == "offline":
        active_clock = clock or ManualClock()
        sb = sandbox or OfflineEgressSandbox(clock=active_clock)
        return RuntimeContext(
            variant=resolved_variant,
            mode="offline",
            egress_module=egress_mod,
            clock=active_clock,
            gateway_transport=gateway_transport or sb.gateway_transport,
            direct_transport=direct_transport or sb.direct_transport,
            sandbox=sb,
        )

    active_clock = clock or system_clock
    cloud_transport = gateway_transport or CloudAmbientEgressTransport(clock=active_clock)
    return RuntimeContext(
        variant=resolved_variant,
        mode="cloud",
        egress_module=egress_mod,
        clock=active_clock,
        gateway_transport=cloud_transport,
        direct_transport=direct_transport,
        sandbox=None,
    )


def _extract_raw_input(ctx: Context, node_input: Any) -> Any:
    if isinstance(node_input, dict):
        return node_input
    if isinstance(node_input, str) and node_input.strip():
        return node_input.strip()
    if ctx.user_content and ctx.user_content.parts:
        parts = [p.text.strip() for p in ctx.user_content.parts if p.text and p.text.strip()]
        if parts:
            return " ".join(parts)
    return ""


@dataclass
class PhaseNodes:
    """Deterministic phase nodes shared by dynamic and graph expressions."""

    route_turn: Any
    execute_egress: Any
    compose_reply: Any


def make_phase_nodes(
    *,
    runtime: RuntimeContext,
    counters: dict[str, int] | None = None,
    route_on_decision: bool = False,
) -> PhaseNodes:
    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    @node(name="route_turn", rerun_on_resume=True)
    def route_turn(ctx: Context, node_input: Any = None) -> Event:
        _bump("route_turn")
        raw = _extract_raw_input(ctx, node_input)
        call = route_user_turn(raw)
        return Event(output={"call": call.to_dict()})

    @node(name="execute_egress", rerun_on_resume=True)
    def execute_egress(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("execute_egress")
        call = OutboundCallSpec.from_dict(node_input["call"])
        outcome: EgressOutcome = runtime.egress_module.execute_outbound_call(
            call,
            gateway_transport=runtime.gateway_transport,
            direct_transport=runtime.direct_transport,
        )
        payload = {
            "call": call.to_dict(),
            "outcome": outcome.to_dict(),
        }
        if route_on_decision:
            ctx.route = "allowed" if outcome.allowed else "refused"
        return Event(output=payload)

    @node(name="compose_reply", rerun_on_resume=True)
    def compose_reply(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("compose_reply")
        del ctx
        call = OutboundCallSpec.from_dict(node_input["call"])
        outcome = EgressOutcome.from_dict(node_input["outcome"])
        status = "allowed" if outcome.allowed else "refused"

        gateway_witness_count = (
            len(runtime.sandbox.gateway.witness_log)
            if runtime.sandbox is not None
            else None
        )
        result: dict[str, Any] = {
            "variant": runtime.variant,
            "mode": runtime.mode,
            "status": status,
            "turn_kind": call.turn_kind,
            "prompt": call.prompt,
            "method": call.method,
            "target_url": outcome.target_url,
            "target_host": outcome.target_host,
            "http_status": outcome.http_status,
            "enforced_by": outcome.enforced_by,
            "gateway_witnessed": outcome.gateway_witnessed,
            "witness_id": outcome.witness_id,
            "policy_name": outcome.policy_name,
            "upstream_reached": outcome.upstream_reached,
            "never_leaves": outcome.never_leaves,
            "refusal_code": outcome.refusal_code,
            "refusal_reason": outcome.refusal_reason,
            "response_preview": outcome.response_preview,
        }
        if gateway_witness_count is not None:
            result["gateway_witness_count"] = gateway_witness_count

        if outcome.allowed:
            summary = (
                f"[{runtime.variant}/{runtime.mode}] ALLOWED {call.method} {outcome.target_host} "
                f"(HTTP {outcome.http_status}, enforced_by={outcome.enforced_by}, "
                f"witness={outcome.witness_id or 'cloud-gateway'})"
            )
        else:
            summary = (
                f"[{runtime.variant}/{runtime.mode}] REFUSED {call.method} {outcome.target_host} "
                f"(HTTP {outcome.http_status}, code={outcome.refusal_code}, "
                f"enforced_by={outcome.enforced_by}, witness={outcome.witness_id or 'cloud-gateway'})"
            )
        result["summary"] = summary
        return Event(
            output=result,
            content=types.Content(role="model", parts=[types.Part(text=summary)]),
        )

    return PhaseNodes(
        route_turn=route_turn,
        execute_egress=execute_egress,
        compose_reply=compose_reply,
    )
