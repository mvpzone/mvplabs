"""Two ADK 2.x expressions of the ``stock_agent_registry`` workflow.

    DYNAMIC — plain Python control flow inside one ``@node`` function.
    GRAPH   — three ``@node`` functions joined by explicit ``allowed``/``refused`` edges.
"""

from __future__ import annotations

from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node

from .clock import Clock
from .models import KataMode, McpTransport, OfflineRegistrySandbox, RegistryClient
from .phases import make_phase_nodes, make_runtime_context


def build_dynamic_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineRegistrySandbox | None = None,
    registry_client: RegistryClient | None = None,
    gateway_transport: McpTransport | None = None,
    direct_transport: McpTransport | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the dynamic-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        sandbox=sandbox,
        registry_client=registry_client,
        gateway_transport=gateway_transport,
        direct_transport=direct_transport,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=False,
    )

    @node(name="AgentRegistryFlow", rerun_on_resume=True)
    async def agent_registry_flow(ctx: Context, node_input: Any = None) -> Event:
        routed = await ctx.run_node(nodes.route_turn, node_input=node_input)
        invoked = await ctx.run_node(nodes.invoke_mcp, node_input=routed)
        return await ctx.run_node(
            nodes.compose_reply,
            node_input=invoked,
            use_as_output=True,
        )

    return Workflow(
        name="AgentRegistryDynamic",
        description="route_turn -> invoke_mcp -> compose_reply as one dynamic node.",
        edges=[("START", agent_registry_flow)],
    )


def build_graph_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineRegistrySandbox | None = None,
    registry_client: RegistryClient | None = None,
    gateway_transport: McpTransport | None = None,
    direct_transport: McpTransport | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the graph-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        sandbox=sandbox,
        registry_client=registry_client,
        gateway_transport=gateway_transport,
        direct_transport=direct_transport,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=True,
    )

    return Workflow(
        name="AgentRegistryGraph",
        description=(
            "route_turn -> invoke_mcp -> {allowed: compose_reply | refused: compose_reply} "
            "as a graph of deterministic function nodes."
        ),
        edges=[
            ("START", nodes.route_turn, nodes.invoke_mcp),
            (
                nodes.invoke_mcp,
                {
                    "allowed": nodes.compose_reply,
                    "refused": nodes.compose_reply,
                },
            ),
        ],
    )


def build_dynamic_app(
    *,
    app_name: str = "dynamic",
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineRegistrySandbox | None = None,
    registry_client: RegistryClient | None = None,
    gateway_transport: McpTransport | None = None,
    direct_transport: McpTransport | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    return App(
        name=app_name,
        root_agent=build_dynamic_root(
            variant=variant,
            mode=mode,
            clock=clock,
            sandbox=sandbox,
            registry_client=registry_client,
            gateway_transport=gateway_transport,
            direct_transport=direct_transport,
            counters=counters,
        ),
    )


def build_graph_app(
    *,
    app_name: str = "graph",
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineRegistrySandbox | None = None,
    registry_client: RegistryClient | None = None,
    gateway_transport: McpTransport | None = None,
    direct_transport: McpTransport | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    return App(
        name=app_name,
        root_agent=build_graph_root(
            variant=variant,
            mode=mode,
            clock=clock,
            sandbox=sandbox,
            registry_client=registry_client,
            gateway_transport=gateway_transport,
            direct_transport=direct_transport,
            counters=counters,
        ),
    )


dynamic_root = build_dynamic_root(variant="fixed")
graph_root = build_graph_root(variant="fixed")
dynamic_app = build_dynamic_app(variant="fixed")
graph_app = build_graph_app(variant="fixed")
