"""Two ADK 2.x expressions of the per-hop conditional delegation chain.

    DYNAMIC — the hop chain is plain Python inside one ``@node`` function.
    GRAPH   — one ``@node`` function per hop, joined by edges with refusal routing.
"""

from __future__ import annotations

from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node

from .clock import Clock
from .models import ChainTopology, JtiReplayStore, KeyRing, RevocationRegistry
from .phases import make_phase_nodes, make_runtime_context


def build_dynamic_root(
    *,
    variant: str | None = None,
    clock: Clock | None = None,
    keyring: KeyRing | None = None,
    replay_store: JtiReplayStore | None = None,
    revocations: RevocationRegistry | None = None,
    topology: ChainTopology | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the dynamic-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        clock=clock,
        keyring=keyring,
        replay_store=replay_store,
        revocations=revocations,
        topology=topology,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=False,
    )

    @node(name="DelegationFlow", rerun_on_resume=True)
    async def delegation_flow(ctx: Context, node_input: Any = None) -> Event:
        admitted = await ctx.run_node(nodes.front_door, node_input=node_input)
        after_hop2 = await ctx.run_node(nodes.hop_intake_to_planner, node_input=admitted)
        if after_hop2.get("halted"):
            return await ctx.run_node(
                nodes.synthesize_chain,
                node_input=after_hop2,
                use_as_output=True,
            )
        after_hop3 = await ctx.run_node(nodes.hop_planner_to_fulfill, node_input=after_hop2)
        return await ctx.run_node(
            nodes.synthesize_chain,
            node_input=after_hop3,
            use_as_output=True,
        )

    return Workflow(
        name="DelegationDynamic",
        description=(
            "front_door -> hop_intake_to_planner -> hop_planner_to_fulfill -> "
            "synthesize_chain as one dynamic node."
        ),
        edges=[("START", delegation_flow)],
    )


def build_graph_root(
    *,
    variant: str | None = None,
    clock: Clock | None = None,
    keyring: KeyRing | None = None,
    replay_store: JtiReplayStore | None = None,
    revocations: RevocationRegistry | None = None,
    topology: ChainTopology | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the graph-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        clock=clock,
        keyring=keyring,
        replay_store=replay_store,
        revocations=revocations,
        topology=topology,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=True,
    )

    return Workflow(
        name="DelegationGraph",
        description=(
            "front_door -> hop_intake_to_planner -> {continue: hop_planner_to_fulfill -> "
            "synthesize_chain | refused: synthesize_chain} as a graph of function nodes."
        ),
        edges=[
            (
                "START",
                nodes.front_door,
                nodes.hop_intake_to_planner,
                {
                    "continue": nodes.hop_planner_to_fulfill,
                    "refused": nodes.synthesize_chain,
                },
            ),
            (nodes.hop_planner_to_fulfill, nodes.synthesize_chain),
        ],
    )


def build_dynamic_app(
    *,
    app_name: str = "dynamic",
    variant: str | None = None,
    clock: Clock | None = None,
    keyring: KeyRing | None = None,
    replay_store: JtiReplayStore | None = None,
    revocations: RevocationRegistry | None = None,
    topology: ChainTopology | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the dynamic expression."""
    return App(
        name=app_name,
        root_agent=build_dynamic_root(
            variant=variant,
            clock=clock,
            keyring=keyring,
            replay_store=replay_store,
            revocations=revocations,
            topology=topology,
            counters=counters,
        ),
    )


def build_graph_app(
    *,
    app_name: str = "graph",
    variant: str | None = None,
    clock: Clock | None = None,
    keyring: KeyRing | None = None,
    replay_store: JtiReplayStore | None = None,
    revocations: RevocationRegistry | None = None,
    topology: ChainTopology | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    """Build the ``App`` for the graph expression."""
    return App(
        name=app_name,
        root_agent=build_graph_root(
            variant=variant,
            clock=clock,
            keyring=keyring,
            replay_store=replay_store,
            revocations=revocations,
            topology=topology,
            counters=counters,
        ),
    )


dynamic_root = build_dynamic_root(variant="fixed")
graph_root = build_graph_root(variant="fixed")
dynamic_app = build_dynamic_app(variant="fixed")
graph_app = build_graph_app(variant="fixed")
