"""Two ADK 2.x expressions of the ``delegated_query`` workflow.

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

from .clients import DelegatedRuntime
from .clock import Clock
from .models import RunMode
from .phases import make_phase_nodes


def build_dynamic_root(
    *,
    variant: str | None = None,
    mode: RunMode | None = None,
    runtime: DelegatedRuntime | None = None,
    clock: Clock | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the dynamic-expression ``Workflow`` root."""
    nodes = make_phase_nodes(
        variant=variant,
        mode=mode,
        runtime=runtime,
        clock=clock,
        counters=counters,
    )

    @node(name="DelegatedQueryFlow", rerun_on_resume=True)
    async def delegated_query_flow(ctx: Context, node_input: Any = None) -> Event:
        req = await ctx.run_node(nodes.read_request, node_input=node_input)
        exchanged = await ctx.run_node(nodes.exchange_token, node_input=req)
        queried = await ctx.run_node(nodes.run_query, node_input=exchanged)
        summary = await ctx.run_node(nodes.compose_result, node_input=queried)
        return Event(
            output=summary,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(summary))],
            ),
        )

    return Workflow(
        name="DelegatedQueryDynamic",
        description=(
            "read_request -> exchange_token -> run_query -> compose_result "
            "as one dynamic node."
        ),
        edges=[("START", delegated_query_flow)],
    )


def build_graph_root(
    *,
    variant: str | None = None,
    mode: RunMode | None = None,
    runtime: DelegatedRuntime | None = None,
    clock: Clock | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the graph-expression ``Workflow`` root."""
    nodes = make_phase_nodes(
        variant=variant,
        mode=mode,
        runtime=runtime,
        clock=clock,
        counters=counters,
    )

    return Workflow(
        name="DelegatedQueryGraph",
        description=(
            "read_request -> exchange_token -> run_query -> compose_result "
            "as a graph of deterministic function nodes."
        ),
        edges=[
            (
                "START",
                nodes.read_request,
                nodes.exchange_token,
                nodes.run_query,
                nodes.compose_result,
            ),
        ],
    )


def build_dynamic_app(
    *,
    variant: str | None = None,
    mode: RunMode | None = None,
    runtime: DelegatedRuntime | None = None,
    clock: Clock | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the dynamic expression."""
    return App(
        name="dynamic",
        root_agent=build_dynamic_root(
            variant=variant,
            mode=mode,
            runtime=runtime,
            clock=clock,
            counters=counters,
        ),
    )


def build_graph_app(
    *,
    variant: str | None = None,
    mode: RunMode | None = None,
    runtime: DelegatedRuntime | None = None,
    clock: Clock | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the graph expression."""
    return App(
        name="graph",
        root_agent=build_graph_root(
            variant=variant,
            mode=mode,
            runtime=runtime,
            clock=clock,
            counters=counters,
        ),
    )


dynamic_root = build_dynamic_root()
graph_root = build_graph_root()
dynamic_app = build_dynamic_app()
graph_app = build_graph_app()
