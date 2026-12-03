"""Two ADK 2.x expressions of the witness-receipt and completeness workflow.

    DYNAMIC — phase orchestration in plain Python inside one ``@node`` function.
    GRAPH   — one ``@node`` function per phase, joined by conditional edges.
"""

from __future__ import annotations

from typing import Any

from google.adk import Context, Workflow
from google.adk.apps import App
from google.adk.events import Event
from google.adk.workflow import node

from .clock import Clock
from .crypto import SigningAuthority
from .phases import WitnessRuntime, create_runtime, make_phase_nodes


def build_dynamic_root(
    *,
    runtime: WitnessRuntime | None = None,
    variant: str | None = None,
    clock: Clock | None = None,
    signing_authority: SigningAuthority | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[Workflow, WitnessRuntime]:
    """Build the dynamic-expression ``Workflow`` root and its runtime."""
    rt = runtime or create_runtime(
        variant=variant,
        clock=clock,
        signing_authority=signing_authority,
        counters=counters,
    )
    nodes = make_phase_nodes(runtime=rt, route_on_action=False)

    @node(name="WitnessLedgerFlow", rerun_on_resume=True)
    async def witness_ledger_flow(ctx: Context, node_input: Any = None) -> Event:
        req = await ctx.run_node(nodes.read_request, node_input=node_input)
        if req["action"] == "verify":
            view = await ctx.run_node(nodes.simulate_audit_view, node_input=req)
            verified = await ctx.run_node(nodes.verify_ledger, node_input=view)
        else:
            planned = await ctx.run_node(nodes.plan_operations, node_input=req)
            recorded = await ctx.run_node(nodes.dispatch_and_record, node_input=planned)
            verified = await ctx.run_node(nodes.verify_ledger, node_input=recorded)
        result = await ctx.run_node(nodes.synthesis, node_input=verified)
        return Event(output=result)

    workflow = Workflow(
        name="WitnessLedgerDynamic",
        description=(
            "Deterministic ES256-signed hop/egress witness ledger with monotonic sequence "
            "and hash chaining plus out-of-band attempt-count cross-check (dynamic expression)."
        ),
        edges=[("START", witness_ledger_flow)],
    )
    return workflow, rt


def build_graph_root(
    *,
    runtime: WitnessRuntime | None = None,
    variant: str | None = None,
    clock: Clock | None = None,
    signing_authority: SigningAuthority | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[Workflow, WitnessRuntime]:
    """Build the graph-expression ``Workflow`` root and its runtime."""
    rt = runtime or create_runtime(
        variant=variant,
        clock=clock,
        signing_authority=signing_authority,
        counters=counters,
    )
    nodes = make_phase_nodes(runtime=rt, route_on_action=True)

    workflow = Workflow(
        name="WitnessLedgerGraph",
        description=(
            "Deterministic ES256-signed hop/egress witness ledger with monotonic sequence "
            "and hash chaining plus out-of-band attempt-count cross-check (graph expression)."
        ),
        edges=[
            (
                "START",
                nodes.read_request,
                {
                    "record": nodes.plan_operations,
                    "verify": nodes.simulate_audit_view,
                },
            ),
            (
                nodes.plan_operations,
                nodes.dispatch_and_record,
                nodes.verify_ledger,
                nodes.synthesis,
            ),
            (
                nodes.simulate_audit_view,
                nodes.verify_ledger,
            ),
        ],
    )
    return workflow, rt


def build_dynamic_app(
    *,
    app_name: str = "dynamic",
    runtime: WitnessRuntime | None = None,
    variant: str | None = None,
    clock: Clock | None = None,
    signing_authority: SigningAuthority | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[App, WitnessRuntime]:
    """Build the ``App`` and runtime for the dynamic expression."""
    root, rt = build_dynamic_root(
        runtime=runtime,
        variant=variant,
        clock=clock,
        signing_authority=signing_authority,
        counters=counters,
    )
    return App(name=app_name, root_agent=root), rt


def build_graph_app(
    *,
    app_name: str = "graph",
    runtime: WitnessRuntime | None = None,
    variant: str | None = None,
    clock: Clock | None = None,
    signing_authority: SigningAuthority | None = None,
    counters: dict[str, int] | None = None,
) -> tuple[App, WitnessRuntime]:
    """Build the ``App`` and runtime for the graph expression."""
    root, rt = build_graph_root(
        runtime=runtime,
        variant=variant,
        clock=clock,
        signing_authority=signing_authority,
        counters=counters,
    )
    return App(name=app_name, root_agent=root), rt


dynamic_app, dynamic_runtime = build_dynamic_app()
graph_app, graph_runtime = build_graph_app()
dynamic_root = dynamic_app.root_agent
graph_root = graph_app.root_agent
