"""Two ADK 2.x expressions of the ``verdict_lattice_join`` workflow.

    DYNAMIC — phase order is plain Python inside one ``@node`` function.
    GRAPH   — one ``@node`` function per phase, joined by edges.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .phases import PhaseNodes, VerdictMetadataPlugin, make_phase_nodes


@dataclass
class VerdictRuntime:
    """Isolated runtime holding the ADK ``App``, ``Workflow``, separate ``GateReviewLog``, and variant."""

    app: App
    root_agent: Workflow
    review_log: Any
    variant_pkg: Any
    variant: str
    nodes: PhaseNodes


def build_dynamic_runtime(
    *,
    app_name: str = "dynamic",
    variant: str | None = None,
    review_log: Any | None = None,
    counters: dict[str, int] | None = None,
) -> VerdictRuntime:
    """Build the dynamic-expression ``Workflow`` + ``App``."""
    nodes = make_phase_nodes(variant=variant, review_log=review_log, counters=counters)

    @node(name="VerdictJoinFlow", rerun_on_resume=True)
    async def verdict_join_flow(ctx: Context, node_input: Any = None) -> Event:
        parsed = await ctx.run_node(nodes.parse_evidence, node_input=node_input)
        with_trust = await ctx.run_node(nodes.evaluate_trust, node_input=parsed)
        with_safety = await ctx.run_node(nodes.evaluate_safety, node_input=with_trust)
        decision = await ctx.run_node(nodes.combine_decision, node_input=with_safety)
        recorded = await ctx.run_node(nodes.record_review, node_input=decision)
        return Event(
            output=recorded,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(recorded, sort_keys=True))],
            ),
            custom_metadata={
                "act_id": str(recorded["act_id"]),
                "verdict": str(recorded["verdict"]),
                "trust": str(recorded["trust"]),
                "safety": str(recorded["safety"]),
                "variant": nodes.variant,
            },
        )

    workflow = Workflow(
        name="VerdictJoinDynamic",
        description=(
            "parse_evidence -> evaluate_trust -> evaluate_safety -> combine_decision -> "
            "record_review as one dynamic node."
        ),
        edges=[("START", verdict_join_flow)],
    )
    app = App(
        name=app_name,
        root_agent=workflow,
        plugins=[VerdictMetadataPlugin(variant=nodes.variant)],
    )
    return VerdictRuntime(
        app=app,
        root_agent=workflow,
        review_log=nodes.review_log,
        variant_pkg=nodes.variant_pkg,
        variant=nodes.variant,
        nodes=nodes,
    )


def build_graph_runtime(
    *,
    app_name: str = "graph",
    variant: str | None = None,
    review_log: Any | None = None,
    counters: dict[str, int] | None = None,
) -> VerdictRuntime:
    """Build the graph-expression ``Workflow`` + ``App``."""
    nodes = make_phase_nodes(variant=variant, review_log=review_log, counters=counters)

    workflow = Workflow(
        name="VerdictJoinGraph",
        description=(
            "parse_evidence -> evaluate_trust -> evaluate_safety -> combine_decision -> "
            "record_review as a graph of deterministic function nodes."
        ),
        edges=[
            (
                "START",
                nodes.parse_evidence,
                nodes.evaluate_trust,
                nodes.evaluate_safety,
                nodes.combine_decision,
                nodes.record_review,
            ),
        ],
    )
    app = App(
        name=app_name,
        root_agent=workflow,
        plugins=[VerdictMetadataPlugin(variant=nodes.variant)],
    )
    return VerdictRuntime(
        app=app,
        root_agent=workflow,
        review_log=nodes.review_log,
        variant_pkg=nodes.variant_pkg,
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

__all__ = [
    "VerdictRuntime",
    "build_dynamic_app",
    "build_dynamic_root",
    "build_dynamic_runtime",
    "build_graph_app",
    "build_graph_root",
    "build_graph_runtime",
    "dynamic_app",
    "dynamic_root",
    "graph_app",
    "graph_root",
]
