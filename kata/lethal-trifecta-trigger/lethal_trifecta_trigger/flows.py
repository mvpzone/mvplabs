"""Two ADK 2.x expressions of the ``lethal_trifecta_trigger`` workflow.

    DYNAMIC — phase routing is plain Python inside one ``@node`` function.
    GRAPH   — one ``@node`` function per phase, joined by conditional edges.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node

from .clock import Clock
from .models import EnforcementMode, TrifectaStore
from .phases import PhaseNodes, TrifectaMetadataPlugin, make_phase_nodes


@dataclass
class TrifectaRuntime:
    """Isolated runtime holding the ADK ``App``, ``Workflow``, ``TrifectaStore``, and variant."""

    app: App
    root_agent: Workflow
    store: TrifectaStore
    engine: Any
    variant: str
    nodes: PhaseNodes


def build_dynamic_runtime(
    *,
    app_name: str = "dynamic",
    clock: Clock | None = None,
    store: TrifectaStore | None = None,
    default_mode: EnforcementMode = "enforce",
    variant: str | None = None,
    counters: dict[str, int] | None = None,
) -> TrifectaRuntime:
    """Build the dynamic-expression ``Workflow`` + ``App``."""
    nodes = make_phase_nodes(
        clock=clock,
        store=store,
        default_mode=default_mode,
        variant=variant,
        counters=counters,
        route_on_decision=False,
    )

    @node(name="TrifectaFlow", rerun_on_resume=True)
    async def trifecta_flow(ctx: Context, node_input: Any = None) -> Event:
        parsed = await ctx.run_node(nodes.parse_request, node_input=node_input)
        decision = await ctx.run_node(nodes.gate_adjudicate, node_input=parsed)
        if decision["route"] == "allow":
            outcome = await ctx.run_node(nodes.execute_tool, node_input=decision)
        else:
            outcome = decision
        result = await ctx.run_node(nodes.synthesize, node_input=outcome)
        return Event(
            output=result,
            custom_metadata={
                "correlation_id": str(result["correlation_id"]),
                "verdict": str(result["verdict"]),
                "status": str(result["status"]),
                "automaton_state": str(result["automaton_state"]),
                "variant": nodes.variant,
            },
        )

    workflow = Workflow(
        name="TrifectaDynamic",
        description=(
            "parse_request -> gate_adjudicate -> {allow: execute_tool} -> synthesize "
            "as one dynamic node."
        ),
        edges=[("START", trifecta_flow)],
    )
    app = App(
        name=app_name,
        root_agent=workflow,
        plugins=[TrifectaMetadataPlugin(variant=nodes.variant)],
    )
    return TrifectaRuntime(
        app=app,
        root_agent=workflow,
        store=nodes.store,
        engine=nodes.engine,
        variant=nodes.variant,
        nodes=nodes,
    )


def build_graph_runtime(
    *,
    app_name: str = "graph",
    clock: Clock | None = None,
    store: TrifectaStore | None = None,
    default_mode: EnforcementMode = "enforce",
    variant: str | None = None,
    counters: dict[str, int] | None = None,
) -> TrifectaRuntime:
    """Build the graph-expression ``Workflow`` + ``App``."""
    nodes = make_phase_nodes(
        clock=clock,
        store=store,
        default_mode=default_mode,
        variant=variant,
        counters=counters,
        route_on_decision=True,
    )

    workflow = Workflow(
        name="TrifectaGraph",
        description=(
            "parse_request -> gate_adjudicate -> {allow: execute_tool -> synthesize | "
            "block/control: synthesize} as a graph of deterministic function nodes."
        ),
        edges=[
            (
                "START",
                nodes.parse_request,
                nodes.gate_adjudicate,
                {
                    "allow": nodes.execute_tool,
                    "block": nodes.synthesize,
                    "control": nodes.synthesize,
                },
            ),
            (nodes.execute_tool, nodes.synthesize),
        ],
    )
    app = App(
        name=app_name,
        root_agent=workflow,
        plugins=[TrifectaMetadataPlugin(variant=nodes.variant)],
    )
    return TrifectaRuntime(
        app=app,
        root_agent=workflow,
        store=nodes.store,
        engine=nodes.engine,
        variant=nodes.variant,
        nodes=nodes,
    )


def build_dynamic_app(**kwargs: Any) -> App:
    return build_dynamic_runtime(**kwargs).app


def build_graph_app(**kwargs: Any) -> App:
    return build_graph_runtime(**kwargs).app


def build_dynamic_root(**kwargs: Any) -> Workflow:
    return build_dynamic_runtime(**kwargs).root_agent


def build_graph_root(**kwargs: Any) -> Workflow:
    return build_graph_runtime(**kwargs).root_agent


_default_dynamic = build_dynamic_runtime(app_name="dynamic")
_default_graph = build_graph_runtime(app_name="graph")

dynamic_app = _default_dynamic.app
dynamic_root = _default_dynamic.root_agent
graph_app = _default_graph.app
graph_root = _default_graph.root_agent
