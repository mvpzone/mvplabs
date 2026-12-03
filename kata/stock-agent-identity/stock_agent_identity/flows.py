"""Two ADK 2.x expressions of the ``stock_agent_identity`` workflow.

    DYNAMIC — plain Python control flow inside one ``@node`` function.
    GRAPH   — four ``@node`` functions joined by explicit refusal-routing edges.
"""

from __future__ import annotations

from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node

from .clock import Clock
from .models import KataMode, OfflineSandbox, StorageClient
from .phases import make_phase_nodes, make_runtime_context


def build_dynamic_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: StorageClient | None = None,
    bucket_name: str | None = None,
    expected_spiffe_id: str | None = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the dynamic-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        sandbox=sandbox,
        sts_client=sts_client,
        storage_client=storage_client,
        bucket_name=bucket_name,
        expected_spiffe_id=expected_spiffe_id,
        local_env=local_env,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=False,
    )

    @node(name="AgentIdentityFlow", rerun_on_resume=True)
    async def agent_identity_flow(ctx: Context, node_input: Any = None) -> Event:
        admitted = await ctx.run_node(nodes.front_door_admit, node_input=node_input)
        if admitted.get("halted"):
            return await ctx.run_node(
                nodes.synthesize_report,
                node_input=admitted,
                use_as_output=True,
            )
        exchanged = await ctx.run_node(nodes.exchange_svid_at_sts, node_input=admitted)
        if exchanged.get("halted"):
            return await ctx.run_node(
                nodes.synthesize_report,
                node_input=exchanged,
                use_as_output=True,
            )
        fetched = await ctx.run_node(nodes.read_catalog_bucket, node_input=exchanged)
        return await ctx.run_node(
            nodes.synthesize_report,
            node_input=fetched,
            use_as_output=True,
        )

    return Workflow(
        name="AgentIdentityDynamic",
        description=(
            "front_door_admit -> exchange_svid_at_sts -> read_catalog_bucket -> "
            "synthesize_report as one dynamic node."
        ),
        edges=[("START", agent_identity_flow)],
    )


def build_graph_root(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: StorageClient | None = None,
    bucket_name: str | None = None,
    expected_spiffe_id: str | None = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> Workflow:
    """Build the graph-expression ``Workflow`` root."""
    runtime = make_runtime_context(
        variant=variant,
        mode=mode,
        clock=clock,
        sandbox=sandbox,
        sts_client=sts_client,
        storage_client=storage_client,
        bucket_name=bucket_name,
        expected_spiffe_id=expected_spiffe_id,
        local_env=local_env,
    )
    nodes = make_phase_nodes(
        runtime=runtime,
        counters=counters,
        route_on_decision=True,
    )

    return Workflow(
        name="AgentIdentityGraph",
        description=(
            "front_door_admit -> {continue: exchange_svid_at_sts -> "
            "{continue: read_catalog_bucket -> synthesize_report | refused: synthesize_report} "
            "| refused: synthesize_report} as a graph of function nodes."
        ),
        edges=[
            (
                "START",
                nodes.front_door_admit,
                {
                    "continue": nodes.exchange_svid_at_sts,
                    "refused": nodes.synthesize_report,
                },
            ),
            (
                nodes.exchange_svid_at_sts,
                {
                    "continue": nodes.read_catalog_bucket,
                    "refused": nodes.synthesize_report,
                },
            ),
            (nodes.read_catalog_bucket, nodes.synthesize_report),
        ],
    )


def build_dynamic_app(
    *,
    app_name: str = "dynamic",
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: StorageClient | None = None,
    bucket_name: str | None = None,
    expected_spiffe_id: str | None = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    return App(
        name=app_name,
        root_agent=build_dynamic_root(
            variant=variant,
            mode=mode,
            clock=clock,
            sandbox=sandbox,
            sts_client=sts_client,
            storage_client=storage_client,
            bucket_name=bucket_name,
            expected_spiffe_id=expected_spiffe_id,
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
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: StorageClient | None = None,
    bucket_name: str | None = None,
    expected_spiffe_id: str | None = None,
    local_env: dict[str, str] | None = None,
    counters: dict[str, int] | None = None,
) -> App:
    return App(
        name=app_name,
        root_agent=build_graph_root(
            variant=variant,
            mode=mode,
            clock=clock,
            sandbox=sandbox,
            sts_client=sts_client,
            storage_client=storage_client,
            bucket_name=bucket_name,
            expected_spiffe_id=expected_spiffe_id,
            local_env=local_env,
            counters=counters,
        ),
    )


dynamic_root = build_dynamic_root(variant="fixed")
graph_root = build_graph_root(variant="fixed")
dynamic_app = build_dynamic_app(variant="fixed")
graph_app = build_graph_app(variant="fixed")
