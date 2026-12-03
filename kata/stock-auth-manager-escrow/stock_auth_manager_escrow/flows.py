"""Two ADK 2.x expressions of the ``stock_auth_manager_escrow`` workflow.

    DYNAMIC — the phase order is plain Python inside one ``@node`` function.
    GRAPH   — one ``@node`` function per phase, joined by explicit ``Workflow`` edges.
"""

from __future__ import annotations

import json
from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .clock import Clock
from .models import DEFAULT_CACHE_TTL_SECONDS, KataMode, OfflineEscrowSandbox
from .phases import make_phase_nodes, make_runtime_context


def build_dynamic_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    sandbox: OfflineEscrowSandbox | None = None,
    auth_manager: Any = None,
    places_client: Any = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the dynamic-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        cache_ttl_seconds=cache_ttl_seconds,
        sandbox=sandbox,
        auth_manager=auth_manager,
        places_client=places_client,
        local_env=local_env,
    )
    nodes = make_phase_nodes(runtime=runtime, counters=counters)

    @node(name="AuthManagerEscrowFlow", rerun_on_resume=True)
    async def auth_manager_escrow_flow(ctx: Context, node_input: Any = None) -> Event:
        req = await ctx.run_node(nodes.read_request, node_input=node_input)
        prepared = await ctx.run_node(nodes.prepare_context, node_input=req)
        invoked = await ctx.run_node(nodes.invoke_places_tool, node_input=prepared)
        summary = await ctx.run_node(nodes.compose_result, node_input=invoked)
        return Event(
            output=summary,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(summary))],
            ),
        )

    return Workflow(
        name="StockAuthManagerEscrowDynamic",
        description=(
            "read_request -> prepare_context -> invoke_places_tool -> compose_result "
            "as one dynamic node."
        ),
        edges=[("START", auth_manager_escrow_flow)],
    )


def build_graph_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    sandbox: OfflineEscrowSandbox | None = None,
    auth_manager: Any = None,
    places_client: Any = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the graph-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        cache_ttl_seconds=cache_ttl_seconds,
        sandbox=sandbox,
        auth_manager=auth_manager,
        places_client=places_client,
        local_env=local_env,
    )
    nodes = make_phase_nodes(runtime=runtime, counters=counters)

    return Workflow(
        name="StockAuthManagerEscrowGraph",
        description=(
            "read_request -> prepare_context -> invoke_places_tool -> compose_result "
            "as a graph of deterministic function nodes."
        ),
        edges=[
            (
                "START",
                nodes.read_request,
                nodes.prepare_context,
                nodes.invoke_places_tool,
                nodes.compose_result,
            ),
        ],
    )


def build_dynamic_app(
    *,
    app_name: str = "dynamic",
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    sandbox: OfflineEscrowSandbox | None = None,
    auth_manager: Any = None,
    places_client: Any = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the dynamic expression."""
    return App(
        name=app_name,
        root_agent=build_dynamic_root(
            variant=variant,
            mode=mode,
            clock=clock,
            cache_ttl_seconds=cache_ttl_seconds,
            sandbox=sandbox,
            auth_manager=auth_manager,
            places_client=places_client,
            local_env=local_env,
            counters=counters,
        ),
    )


def build_graph_app(
    *,
    app_name: str = "graph",
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    sandbox: OfflineEscrowSandbox | None = None,
    auth_manager: Any = None,
    places_client: Any = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the graph expression."""
    return App(
        name=app_name,
        root_agent=build_graph_root(
            variant=variant,
            mode=mode,
            clock=clock,
            cache_ttl_seconds=cache_ttl_seconds,
            sandbox=sandbox,
            auth_manager=auth_manager,
            places_client=places_client,
            local_env=local_env,
            counters=counters,
        ),
    )


dynamic_root = build_dynamic_root()
graph_root = build_graph_root()
dynamic_app = build_dynamic_app()
graph_app = build_graph_app()
