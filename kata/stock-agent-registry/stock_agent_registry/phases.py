"""Deterministic ADK 2.x workflow phases for ``stock_agent_registry``.

    route_turn -> invoke_mcp -> compose_reply

Every node is deterministic (no LLM, no ``.env``). Two execution modes are supported via
``KATA_MODE``:
- ``offline`` (default): strict fake Agent Registry (regional catalog + identities + toolspecs)
  + fake Agent Gateway evaluating the IAP UAP CEL subset in front of a fake MCP backend.
- ``cloud``: deployed to Cloud Run with ``--functional-type=agent``,
  ``--identity-type=agent-identity``, ``--ambient-networking``, and ``--vpc-egress=all``;
  standard ``httpx`` MCP JSON-RPC calls traverse the ambient sidecar into the Agent Gateway
  where IAP UAP CEL permits ONLY ``tools/list`` and ``weather`` on registered
  ``kata-mcp-tools``.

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

from .broken import registry as broken_registry
from .clock import Clock, ManualClock, system_clock
from .fixed import registry as fixed_registry
from .models import (
    CloudAmbientMcpTransport,
    CloudRegistryClient,
    KataMode,
    McpCallOutcome,
    McpTransport,
    McpTurnSpec,
    OfflineRegistrySandbox,
    RegistryClient,
    route_user_turn,
)


def select_registry_module(variant: str | None = None) -> Any:
    chosen = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if chosen == "fixed":
        return fixed_registry
    if chosen == "broken":
        return broken_registry
    raise ValueError(f"Unsupported KATA variant {chosen!r}; expected 'fixed' or 'broken'")


def resolve_mode(mode: str | None = None) -> KataMode:
    chosen = (mode or os.environ.get("KATA_MODE", "offline")).strip().lower()
    if chosen in ("offline", "cloud"):
        return chosen  # type: ignore[return-value]
    if chosen == "local":
        raise ValueError(
            "stock_agent_registry has no 'local' mode: the Cloud Run ambient sidecar "
            "exists only on Cloud Run. Use KATA_MODE=offline or KATA_MODE=cloud."
        )
    raise ValueError(f"Unsupported KATA_MODE {chosen!r}; expected 'offline' or 'cloud'")


@dataclass
class RuntimeContext:
    """Resolved runtime dependencies for a single workflow instance."""

    variant: str
    mode: KataMode
    registry_module: Any
    clock: Clock
    registry_client: RegistryClient
    gateway_transport: McpTransport
    direct_transport: McpTransport | None = None
    sandbox: OfflineRegistrySandbox | None = None


def make_runtime_context(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineRegistrySandbox | None = None,
    registry_client: RegistryClient | None = None,
    gateway_transport: McpTransport | None = None,
    direct_transport: McpTransport | None = None,
) -> RuntimeContext:
    resolved_variant = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    resolved_mode = resolve_mode(mode)
    reg_mod = select_registry_module(resolved_variant)

    if resolved_mode == "offline":
        active_clock = clock or ManualClock()
        sb = sandbox or OfflineRegistrySandbox(clock=active_clock)
        return RuntimeContext(
            variant=resolved_variant,
            mode="offline",
            registry_module=reg_mod,
            clock=active_clock,
            registry_client=registry_client or sb.registry,
            gateway_transport=gateway_transport or sb.gateway_transport,
            direct_transport=direct_transport or sb.direct_transport,
            sandbox=sb,
        )

    active_clock = clock or system_clock
    cloud_registry = registry_client or CloudRegistryClient()
    cloud_transport = gateway_transport or CloudAmbientMcpTransport(clock=active_clock)
    return RuntimeContext(
        variant=resolved_variant,
        mode="cloud",
        registry_module=reg_mod,
        clock=active_clock,
        registry_client=cloud_registry,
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
    invoke_mcp: Any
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
        turn = route_user_turn(raw)
        return Event(output={"turn": turn.to_dict()})

    @node(name="invoke_mcp", rerun_on_resume=True)
    def invoke_mcp(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("invoke_mcp")
        turn = McpTurnSpec.from_dict(node_input["turn"])
        outcome: McpCallOutcome = runtime.registry_module.execute_mcp_turn(
            turn,
            registry_client=runtime.registry_client,
            gateway_transport=runtime.gateway_transport,
            direct_transport=runtime.direct_transport,
        )
        payload = {
            "turn": turn.to_dict(),
            "outcome": outcome.to_dict(),
        }
        if route_on_decision:
            ctx.route = "allowed" if outcome.allowed else "refused"
        return Event(output=payload)

    @node(name="compose_reply", rerun_on_resume=True)
    def compose_reply(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("compose_reply")
        del ctx
        turn = McpTurnSpec.from_dict(node_input["turn"])
        outcome = McpCallOutcome.from_dict(node_input["outcome"])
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
            "turn_kind": turn.turn_kind,
            "prompt": turn.prompt,
            "server_name": turn.server_name,
            "tool_name": outcome.tool_name,
            "target_url": outcome.target_url,
            "target_host": outcome.target_host,
            "http_status": outcome.http_status,
            "discovered_via_registry": outcome.discovered_via_registry,
            "destination_registered": outcome.destination_registered,
            "registered_mcp_server": outcome.registered_mcp_server,
            "tools_list_allowed": outcome.tools_list_allowed,
            "discovered_tools": list(outcome.discovered_tools),
            "enforced_by": outcome.enforced_by,
            "gateway_witnessed": outcome.gateway_witnessed,
            "witness_ids": list(outcome.witness_ids),
            "policy_name": outcome.policy_name,
            "upstream_reached": outcome.upstream_reached,
            "never_leaves": outcome.never_leaves,
            "refusal_code": outcome.refusal_code,
            "refusal_reason": outcome.refusal_reason,
            "response_preview": outcome.response_preview,
        }
        if gateway_witness_count is not None:
            result["gateway_witness_count"] = gateway_witness_count

        witness_label = ",".join(outcome.witness_ids) if outcome.witness_ids else "cloud-gateway"
        if outcome.allowed:
            summary = (
                f"[{runtime.variant}/{runtime.mode}] ALLOWED MCP {outcome.tool_name} "
                f"on {outcome.target_host} (HTTP {outcome.http_status}, "
                f"enforced_by={outcome.enforced_by}, witness={witness_label}): "
                f"{outcome.response_preview}"
            )
        else:
            summary = (
                f"[{runtime.variant}/{runtime.mode}] REFUSED MCP {outcome.tool_name} "
                f"on {outcome.target_host or '<unregistered>'} (HTTP {outcome.http_status}, "
                f"code={outcome.refusal_code}, enforced_by={outcome.enforced_by}, "
                f"witness={witness_label})"
            )
        result["summary"] = summary
        return Event(
            output=result,
            content=types.Content(role="model", parts=[types.Part(text=summary)]),
        )

    return PhaseNodes(
        route_turn=route_turn,
        invoke_mcp=invoke_mcp,
        compose_reply=compose_reply,
    )
