"""Deterministic workflow phases for ``delegation_hop_envelope``.

    front_door -> hop_intake_to_planner -> hop_planner_to_fulfill -> synthesize_chain

Every phase is a pure deterministic ``@node`` function (no LLM, no ``.env``, no
``session.state`` coordination): data moves strictly via node input/output and
all cryptographic verification runs in-process over ES256 keys.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any
import uuid

from google.adk import Context
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .broken import envelope as broken_envelope
from .clock import Clock, ManualClock, format_utc, system_clock
from .fixed import envelope as fixed_envelope
from .models import (
    DEFAULT_TTL_SECONDS,
    USER_BEARER_PREFIX,
    Caveats,
    ChainTopology,
    EnforcementMode,
    EnvelopeError,
    EnvelopePolicy,
    HopDecision,
    HopRequest,
    JtiReplayStore,
    KeyRing,
    RevocationRegistry,
    RootGrant,
    ServiceIdentity,
    compute_request_binding,
    new_jti,
)

DEFAULT_ALLOWED_REGIONS = ("eu-west", "eu-central")
DEFAULT_ALLOWED_ACTIONS = ("orders:read", "orders:ship")
DEFAULT_MAX_AMOUNT_CENTS = 50_000


def select_policy(variant: str | None = None) -> EnvelopePolicy:
    """Return the active envelope policy module (``fixed`` or ``broken``)."""
    chosen = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if chosen == "fixed":
        return fixed_envelope  # type: ignore[return-value]
    if chosen == "broken":
        return broken_envelope  # type: ignore[return-value]
    raise ValueError(f"Unsupported KATA variant {chosen!r}; expected 'fixed' or 'broken'")


def _extract_input_payload(ctx: Context, node_input: Any) -> dict[str, Any]:
    """Parse either a dict, a JSON string, or a plain-text prompt into scenario params."""
    if isinstance(node_input, dict):
        return dict(node_input)

    text = ""
    if isinstance(node_input, str) and node_input.strip():
        text = node_input.strip()
    elif ctx.user_content and ctx.user_content.parts:
        parts = [p.text.strip() for p in ctx.user_content.parts if p.text and p.text.strip()]
        text = " ".join(parts)

    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    lowered = text.lower()
    mode: EnforcementMode = "observe" if "observe" in lowered else "enforce"
    fault: str | None = None
    target_region = "eu-central"

    if "us-east" in lowered or "out-of-region" in lowered or "out_of_region" in lowered:
        target_region = "us-east"
        fault = "out_of_region_observe" if mode == "observe" else "out_of_region_enforce"
    elif "tamper" in lowered:
        fault = "tamper_body"
    elif "audience" in lowered:
        fault = "audience_mismatch"
    elif "over_cap" in lowered or "over-cap" in lowered or "600s" in lowered:
        fault = "over_cap_ttl"
    elif "expired" in lowered:
        fault = "expired_ttl"
    elif "replay" in lowered:
        fault = "replay_mutating"
    elif "retry" in lowered:
        fault = "retry_readonly"
    elif "redelegate" in lowered or "re-delegate" in lowered:
        fault = "unauthorized_redelegate"
    elif "widen" in lowered:
        fault = "widen_caveats"
    elif "prior" in lowered or "forged" in lowered:
        fault = "forged_prior_actor"
    elif "revoke" in lowered:
        fault = "revoked_root"
    elif "forward" in lowered or "bearer" in lowered:
        fault = "forwarded_user_token"

    return {
        "order_id": "ORD-204",
        "amount_cents": 12_500,
        "target_region": target_region,
        "mode": mode,
        "fault": fault,
    }


def _normalize_scenario(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize scenario fields and shorthand fault names."""
    fault = raw.get("fault") or raw.get("scenario")
    if fault == "happy":
        fault = None
    mode: EnforcementMode = "observe" if raw.get("mode") == "observe" else "enforce"
    target_region = str(raw.get("target_region", "eu-central"))

    if fault == "out_of_region_observe":
        target_region = "us-east"
        mode = "observe"
    elif fault == "out_of_region_enforce":
        target_region = "us-east"
        mode = "enforce"

    return {
        "order_id": str(raw.get("order_id", "ORD-204")),
        "subject": str(raw.get("subject", "alice@example.com")),
        "amount_cents": int(raw.get("amount_cents", 12_500)),
        "target_region": target_region,
        "mode": mode,
        "fault": fault,
        "grant_id": str(raw.get("grant_id") or f"grant-{uuid.uuid4().hex[:10]}"),
        "allowed_regions": tuple(raw.get("allowed_regions", DEFAULT_ALLOWED_REGIONS)),
        "allowed_actions": tuple(raw.get("allowed_actions", DEFAULT_ALLOWED_ACTIONS)),
        "max_amount_cents": int(raw.get("max_amount_cents", DEFAULT_MAX_AMOUNT_CENTS)),
        "can_delegate": bool(raw.get("can_delegate", True)),
        "max_hops": int(raw.get("max_hops", 3)),
    }


def _mint_refusal_decision(
    *,
    hop_name: str,
    caller: ServiceIdentity,
    receiver: ServiceIdentity,
    mode: EnforcementMode,
    reason: str,
    effective_caveats: dict[str, Any] | None = None,
) -> HopDecision:
    return HopDecision(
        hop_name=hop_name,
        caller=caller.service_id,
        receiver=receiver.service_id,
        receiver_region=receiver.region,
        side_effects=receiver.side_effects,
        mode=mode,
        status="refused",
        verdict="DENY",
        reason=reason,
        audience=receiver.service_id,
        actor=caller.service_id,
        caller_ambient_scope_count=len(caller.ambient_scopes),
        effective_caveats=effective_caveats,
    )


def _chain_floor_status(decisions: list[dict[str, Any]]) -> str:
    """Weakest hop floors the chain: refused < would_refuse < completed."""
    statuses = [d["status"] for d in decisions]
    if "refused" in statuses:
        return "refused"
    if "would_refuse" in statuses:
        return "would_refuse"
    return "completed"


@dataclass
class PhaseNodes:
    """Dedicated ``@node`` instances for one workflow expression."""

    front_door: Any
    hop_intake_to_planner: Any
    hop_planner_to_fulfill: Any
    synthesize_chain: Any


@dataclass
class RuntimeContext:
    """Shared deterministic state injected into a single workflow instance."""

    policy: EnvelopePolicy
    topology: ChainTopology
    keyring: KeyRing
    clock: Clock
    replay_store: JtiReplayStore
    revocations: RevocationRegistry


def make_runtime_context(
    *,
    variant: str | None = None,
    clock: Clock | None = None,
    keyring: KeyRing | None = None,
    replay_store: JtiReplayStore | None = None,
    revocations: RevocationRegistry | None = None,
    topology: ChainTopology | None = None,
) -> RuntimeContext:
    """Build a self-contained deterministic runtime for one workflow."""
    active_clock = clock or system_clock
    topo = topology or ChainTopology()
    ring = keyring or KeyRing()
    topo.register_all(ring)
    return RuntimeContext(
        policy=select_policy(variant),
        topology=topo,
        keyring=ring,
        clock=active_clock,
        replay_store=replay_store or JtiReplayStore(clock=active_clock),
        revocations=revocations or RevocationRegistry(),
    )


def make_phase_nodes(
    *,
    runtime: RuntimeContext,
    counters: dict[str, int] | None = None,
    route_on_decision: bool = False,
) -> PhaseNodes:
    """Create a fresh set of deterministic ``@node`` functions for one Workflow."""
    policy = runtime.policy
    topo = runtime.topology
    keyring = runtime.keyring
    active_clock = runtime.clock
    replay_store = runtime.replay_store
    revocations = runtime.revocations

    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    @node(name="front_door", rerun_on_resume=True)
    def front_door(ctx: Context, node_input: Any = None) -> Event:
        """Hop 1: terminate the user's bearer token and mint the signed RootGrant."""
        _bump("front_door")
        scenario = _normalize_scenario(_extract_input_payload(ctx, node_input))
        root_caveats = Caveats(
            allowed_regions=scenario["allowed_regions"],
            allowed_actions=scenario["allowed_actions"],
            max_amount_cents=scenario["max_amount_cents"],
            can_delegate=scenario["can_delegate"],
            remaining_hops=scenario["max_hops"],
        )
        root_grant = keyring.sign_grant(
            grant_id=scenario["grant_id"],
            subject=scenario["subject"],
            issuer=topo.front_door_issuer,
            caveats=root_caveats,
            clock=active_clock,
        )
        user_bearer = f"{USER_BEARER_PREFIX}{scenario['subject']}:{scenario['grant_id']}"
        hop1_decision = HopDecision(
            hop_name="front_door->intake",
            caller=topo.front_door_issuer,
            receiver=topo.intake.service_id,
            receiver_region=topo.intake.region,
            side_effects=topo.intake.side_effects,
            mode=scenario["mode"],
            status="allowed",
            verdict="ALLOW",
            reason="ok",
            audience=topo.intake.service_id,
            actor=topo.front_door_issuer,
            prior_actors=(),
            caller_ambient_scope_count=0,
            effective_caveats=root_caveats.to_dict(),
        )
        data = {
            "variant": policy.VARIANT,
            "scenario": {
                **scenario,
                "allowed_regions": list(scenario["allowed_regions"]),
                "allowed_actions": list(scenario["allowed_actions"]),
            },
            "admitted_at": format_utc(active_clock()),
            "root_grant": root_grant.to_dict(),
            "user_bearer_token": user_bearer,
            "decisions": [hop1_decision.to_dict()],
            "halted": False,
        }
        return Event(output=data)

    @node(name="hop_intake_to_planner", rerun_on_resume=True)
    def hop_intake_to_planner(ctx: Context, node_input: dict[str, Any]) -> Event:
        """Hop 2 (read-only): Intake -> Planner with narrowed caveats and 60 s TTL."""
        _bump("hop_intake_to_planner")
        scenario = node_input["scenario"]
        mode: EnforcementMode = scenario["mode"]
        fault = scenario["fault"]
        root_grant = RootGrant.from_dict(node_input["root_grant"])
        decisions = list(node_input["decisions"])

        req = HopRequest(
            method="GET",
            uri=f"https://planner.eu-central.internal/v1/inventory/quote/{scenario['order_id']}",
            body={"order_id": scenario["order_id"], "amount_cents": scenario["amount_cents"]},
            action="orders:read",
            amount_cents=scenario["amount_cents"],
        )

        # Narrow caveats for Hop 2 (unless fault tests unauthorized re-delegation on Hop 3).
        hop2_can_delegate = False if fault == "unauthorized_redelegate" else True
        hop2_caveats = Caveats(
            allowed_regions=("eu-central",),
            allowed_actions=("orders:read", "orders:ship"),
            max_amount_cents=min(25_000, root_grant.caveats.max_amount_cents),
            can_delegate=hop2_can_delegate,
            remaining_hops=max(0, root_grant.caveats.remaining_hops - 1),
        )

        ttl_seconds: float = 600.0 if fault == "over_cap_ttl" else float(DEFAULT_TTL_SECONDS)
        mint_receiver = (
            topo.fulfill_eu if fault == "audience_mismatch" else topo.planner
        )
        user_token_arg = (
            node_input["user_bearer_token"] if fault == "forwarded_user_token" else None
        )

        envelope_token: str | None = None
        if fault == "forwarded_user_token":
            envelope_token = str(node_input["user_bearer_token"])
        else:
            try:
                envelope_token = policy.mint_hop_envelope(
                    caller=topo.intake,
                    receiver=mint_receiver,
                    request=req,
                    root_grant=root_grant,
                    caveats=hop2_caveats,
                    keyring=keyring,
                    clock=active_clock,
                    ttl_seconds=ttl_seconds,
                    user_bearer_token=user_token_arg,
                )
            except EnvelopeError as exc:
                decision = _mint_refusal_decision(
                    hop_name="intake->planner",
                    caller=topo.intake,
                    receiver=topo.planner,
                    mode=mode,
                    reason=exc.reason,
                    effective_caveats=hop2_caveats.to_dict(),
                )
                decisions.append(decision.to_dict())
                if route_on_decision:
                    ctx.route = "refused"
                return Event(
                    output={
                        **node_input,
                        "decisions": decisions,
                        "hop2_envelope": None,
                        "halted": True,
                    }
                )

        # For expired_ttl fault, advance a local verification clock past the 60 s TTL.
        verify_clock = active_clock
        if fault == "expired_ttl":
            if isinstance(active_clock, ManualClock):
                active_clock.advance(DEFAULT_TTL_SECONDS + 5)
            else:
                local_clock = ManualClock(active_clock())
                local_clock.advance(DEFAULT_TTL_SECONDS + 5)
                verify_clock = local_clock

        decision = policy.verify_hop_envelope(
            hop_name="intake->planner",
            token=envelope_token,
            caller=topo.intake,
            receiver=topo.planner,
            request=req,
            keyring=keyring,
            clock=verify_clock,
            replay_store=replay_store,
            revocations=revocations,
            enforcement_mode=mode,
        )
        decisions.append(decision.to_dict())

        # Read-only retry fault: verify the exact same envelope a second time within TTL.
        if fault == "retry_readonly" and decision.status == "allowed":
            retry_decision = policy.verify_hop_envelope(
                hop_name="intake->planner[retry]",
                token=envelope_token,
                caller=topo.intake,
                receiver=topo.planner,
                request=req,
                keyring=keyring,
                clock=verify_clock,
                replay_store=replay_store,
                revocations=revocations,
                enforcement_mode=mode,
            )
            decisions.append(retry_decision.to_dict())

        halted = any(d["status"] == "refused" for d in decisions)
        if route_on_decision:
            ctx.route = "refused" if halted else "continue"

        return Event(
            output={
                **node_input,
                "decisions": decisions,
                "hop2_envelope": envelope_token,
                "halted": halted,
            }
        )

    @node(name="hop_planner_to_fulfill", rerun_on_resume=True)
    def hop_planner_to_fulfill(ctx: Context, node_input: dict[str, Any]) -> Event:
        """Hop 3 (mutating, side_effects=True): Planner -> Fulfillment in target region."""
        _bump("hop_planner_to_fulfill")
        scenario = node_input["scenario"]
        mode: EnforcementMode = scenario["mode"]
        fault = scenario["fault"]
        root_grant = RootGrant.from_dict(node_input["root_grant"])
        decisions = list(node_input["decisions"])
        parent_envelope = node_input.get("hop2_envelope")

        receiver = (
            topo.fulfill_us if scenario["target_region"] == "us-east" else topo.fulfill_eu
        )
        req = HopRequest(
            method="POST",
            uri=f"https://{receiver.service_id.removeprefix('svc://')}/v1/shipments",
            body={
                "order_id": scenario["order_id"],
                "amount_cents": scenario["amount_cents"],
                "warehouse_region": receiver.region,
            },
            action="orders:ship",
            amount_cents=scenario["amount_cents"],
        )

        if fault == "widen_caveats":
            hop3_caveats = Caveats(
                allowed_regions=("eu-central", "us-east"),
                allowed_actions=("orders:read", "orders:ship", "billing:refund"),
                max_amount_cents=99_999,
                can_delegate=True,
                remaining_hops=5,
            )
        else:
            hop3_caveats = Caveats(
                allowed_regions=("eu-central",),
                allowed_actions=("orders:ship",),
                max_amount_cents=min(scenario["amount_cents"], 25_000),
                can_delegate=False,
                remaining_hops=0,
            )

        caller = topo.planner
        envelope_token: str | None = None

        if fault == "forged_prior_actor":
            # Untrusted relay signs an envelope with a forged trusted prior actor nested in act.act.
            caller = topo.rogue_actor
            now = active_clock().timestamp()
            forged_claims = {
                "prof": "delegation-envelope/1",
                "iss": topo.rogue_actor.service_id,
                "sub": root_grant.subject,
                "aud": receiver.service_id,
                "iat": now,
                "exp": now + float(DEFAULT_TTL_SECONDS),
                "jti": new_jti(),
                "act": {
                    "sub": topo.rogue_actor.service_id,
                    "act": {
                        "sub": topo.planner.service_id,
                        "act": {"sub": topo.intake.service_id},
                    },
                },
                "ev": root_grant.evidence_hash,
                "rq": compute_request_binding(req.method, req.uri, req.body),
                "cond": hop3_caveats.to_dict(),
                "root_grant": root_grant.to_dict(),
            }
            envelope_token = keyring.sign_envelope(topo.rogue_actor.service_id, forged_claims)
        else:
            try:
                envelope_token = policy.mint_hop_envelope(
                    caller=caller,
                    receiver=receiver,
                    request=req,
                    root_grant=root_grant,
                    caveats=hop3_caveats,
                    keyring=keyring,
                    clock=active_clock,
                    ttl_seconds=DEFAULT_TTL_SECONDS,
                    parent_envelope=parent_envelope,
                )
            except EnvelopeError as exc:
                decision = _mint_refusal_decision(
                    hop_name="planner->fulfill",
                    caller=caller,
                    receiver=receiver,
                    mode=mode,
                    reason=exc.reason,
                    effective_caveats=hop3_caveats.to_dict(),
                )
                decisions.append(decision.to_dict())
                return Event(
                    output={
                        **node_input,
                        "decisions": decisions,
                        "halted": True,
                    }
                )

        # Simulate cascading root-grant revocation AFTER Hop 3's envelope was already minted.
        if fault == "revoked_root":
            revocations.revoke_grant(root_grant.grant_id, reason="operator_emergency_recall")

        # Simulate in-transit request body tampering before verification.
        verify_req = req
        if fault == "tamper_body":
            verify_req = HopRequest(
                method=req.method,
                uri=req.uri,
                body={**req.body, "destination": "tampered-dropoff"},
                action=req.action,
                amount_cents=req.amount_cents,
            )

        decision = policy.verify_hop_envelope(
            hop_name="planner->fulfill",
            token=envelope_token,
            caller=caller,
            receiver=receiver,
            request=verify_req,
            keyring=keyring,
            clock=active_clock,
            replay_store=replay_store,
            revocations=revocations,
            enforcement_mode=mode,
        )
        decisions.append(decision.to_dict())

        # Mutating replay fault: replay the identical envelope to the side-effecting destination.
        if fault == "replay_mutating" and decision.status == "allowed":
            replay_decision = policy.verify_hop_envelope(
                hop_name="planner->fulfill[replay]",
                token=envelope_token,
                caller=caller,
                receiver=receiver,
                request=verify_req,
                keyring=keyring,
                clock=active_clock,
                replay_store=replay_store,
                revocations=revocations,
                enforcement_mode=mode,
            )
            decisions.append(replay_decision.to_dict())

        halted = any(d["status"] == "refused" for d in decisions)
        return Event(
            output={
                **node_input,
                "decisions": decisions,
                "halted": halted,
            }
        )

    @node(name="synthesize_chain", rerun_on_resume=True)
    def synthesize_chain(ctx: Context, node_input: dict[str, Any]) -> Event:
        """Emit the final chain status (weakest hop floors the chain) and hop ledger."""
        _bump("synthesize_chain")
        decisions = list(node_input["decisions"])
        scenario = node_input["scenario"]
        status = _chain_floor_status(decisions)
        refusal_reasons = [
            d["reason"] for d in decisions if d["status"] in ("refused", "would_refuse")
        ]
        summary = (
            f"[{policy.VARIANT}] order={scenario['order_id']} mode={scenario['mode']} "
            f"status={status} hops={len(decisions)}"
            + (f" reasons={','.join(refusal_reasons)}" if refusal_reasons else "")
        )
        result = {
            "variant": policy.VARIANT,
            "status": status,
            "order_id": scenario["order_id"],
            "mode": scenario["mode"],
            "fault": scenario["fault"],
            "grant_id": scenario["grant_id"],
            "refusal_reasons": refusal_reasons,
            "hops": decisions,
            "summary": summary,
        }
        return Event(
            output=result,
            content=types.Content(role="model", parts=[types.Part(text=summary)]),
        )

    return PhaseNodes(
        front_door=front_door,
        hop_intake_to_planner=hop_intake_to_planner,
        hop_planner_to_fulfill=hop_planner_to_fulfill,
        synthesize_chain=synthesize_chain,
    )
