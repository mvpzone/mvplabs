"""Broken implementation — the anti-pattern every participant starts from.

Deliberately exhibits every failure mode named in the kata spec:
- Forwards the user's bearer token unchanged across hops when supplied.
- Ignores target audience (``aud``) and request binding (method/URI/body digest).
- Accepts unbounded TTLs (no 300 s hard cap; does not refuse expired tokens).
- Skips single-use replay protection on side-effecting hops.
- Trusts the nested prior-actor list (``act.act``) for access control.
- Skips express delegation-grant and monotonic caveat-narrowing checks.
- Skips cascading root-grant revocation checks.
- Skips the per-hop region-lease check whenever the token or signature is present.
"""

from __future__ import annotations

from typing import Any

try:
    from delegation_hop_envelope.clock import Clock, to_epoch_seconds
    from delegation_hop_envelope.models import (
        DEFAULT_TTL_SECONDS,
        ENVELOPE_PROFILE,
        USER_BEARER_PREFIX,
        Caveats,
        EnforcementMode,
        HopDecision,
        HopRequest,
        JtiReplayStore,
        KeyRing,
        RevocationRegistry,
        RootGrant,
        ServiceIdentity,
        extract_prior_actors,
        new_jti,
    )
except ModuleNotFoundError:  # standalone extracted layout
    from clock import Clock, to_epoch_seconds  # type: ignore[no-redef]
    from models import (  # type: ignore[no-redef]
        DEFAULT_TTL_SECONDS,
        ENVELOPE_PROFILE,
        USER_BEARER_PREFIX,
        Caveats,
        EnforcementMode,
        HopDecision,
        HopRequest,
        JtiReplayStore,
        KeyRing,
        RevocationRegistry,
        RootGrant,
        ServiceIdentity,
        extract_prior_actors,
        new_jti,
    )

VARIANT = "broken"


def mint_hop_envelope(
    *,
    caller: ServiceIdentity,
    receiver: ServiceIdentity,
    request: HopRequest,
    root_grant: RootGrant,
    caveats: Caveats,
    keyring: KeyRing,
    clock: Clock,
    ttl_seconds: float = DEFAULT_TTL_SECONDS,
    parent_envelope: str | None = None,
    user_bearer_token: str | None = None,
    jti: str | None = None,
) -> str:
    """BROKEN: forwards the user's bearer token or mints an unconstrained envelope."""
    # Bug 1: if a user bearer token is on hand, blindly forward it across hops.
    if user_bearer_token is not None:
        return user_bearer_token

    # Bug 2: accepts any TTL without enforcing the 300 s cap, skips can_delegate
    # and monotonic caveat narrowing, and omits request binding verification.
    now = to_epoch_seconds(clock())
    parent_act: dict[str, Any] | None = None
    if parent_envelope is not None:
        decoded = KeyRing.decode_unverified(parent_envelope)
        if decoded and isinstance(decoded.get("act"), dict):
            parent_act = decoded["act"]

    act_claim: dict[str, Any] = {"sub": caller.service_id}
    if parent_act is not None:
        act_claim["act"] = parent_act

    claims: dict[str, Any] = {
        "prof": ENVELOPE_PROFILE,
        "iss": caller.service_id,
        "sub": root_grant.subject,
        "aud": receiver.service_id,
        "iat": now,
        "exp": now + float(ttl_seconds),
        "jti": jti or new_jti(),
        "act": act_claim,
        "ev": root_grant.evidence_hash,
        "cond": caveats.to_dict(),
        "root_grant": root_grant.to_dict(),
    }
    return keyring.sign_envelope(caller.service_id, claims)


def verify_hop_envelope(
    *,
    hop_name: str,
    token: str,
    caller: ServiceIdentity,
    receiver: ServiceIdentity,
    request: HopRequest,
    keyring: KeyRing,
    clock: Clock,
    replay_store: JtiReplayStore,
    revocations: RevocationRegistry,
    enforcement_mode: EnforcementMode = "enforce",
) -> HopDecision:
    """BROKEN: accepts forwarded tokens, ignores aud/rq/TTL/replay/narrowing/revocation/lease."""
    _ = (request, clock, replay_store, revocations)

    # Bug 1: accepts a forwarded user bearer token without requiring a per-hop envelope.
    if isinstance(token, str) and token.startswith(USER_BEARER_PREFIX):
        return HopDecision(
            hop_name=hop_name,
            caller=caller.service_id,
            receiver=receiver.service_id,
            receiver_region=receiver.region,
            side_effects=receiver.side_effects,
            mode=enforcement_mode,
            status="allowed",
            verdict="ALLOW",
            reason="ok",
            actor=caller.service_id,
            caller_ambient_scope_count=len(caller.ambient_scopes),
        )

    # Only checks that the outer signature is syntactically valid — then waves everything through.
    try:
        claims = keyring.verify_envelope(token)
    except Exception:
        return HopDecision(
            hop_name=hop_name,
            caller=caller.service_id,
            receiver=receiver.service_id,
            receiver_region=receiver.region,
            side_effects=receiver.side_effects,
            mode=enforcement_mode,
            status="refused",
            verdict="DENY",
            reason="invalid_signature",
            caller_ambient_scope_count=len(caller.ambient_scopes),
        )

    act_claim = claims.get("act")
    outer_actor = (
        act_claim.get("sub")
        if isinstance(act_claim, dict) and isinstance(act_claim.get("sub"), str)
        else None
    )
    prior_actors = extract_prior_actors(act_claim)

    # Bug 3: trusts nested prior_actors for access control instead of only the outermost actor.
    all_actors = ([outer_actor] if outer_actor else []) + list(prior_actors)
    if not any(actor in receiver.trusted_callers for actor in all_actors):
        return HopDecision(
            hop_name=hop_name,
            caller=caller.service_id,
            receiver=receiver.service_id,
            receiver_region=receiver.region,
            side_effects=receiver.side_effects,
            mode=enforcement_mode,
            status="refused",
            verdict="DENY",
            reason="untrusted_actor",
            jti=claims.get("jti"),
            audience=claims.get("aud"),
            actor=outer_actor,
            prior_actors=prior_actors,
            caller_ambient_scope_count=len(caller.ambient_scopes),
            effective_caveats=claims.get("cond") if isinstance(claims.get("cond"), dict) else None,
        )

    # Bugs 4-8: skips audience, request digest, TTL cap/expiry, replay store,
    # monotonic narrowing, cascading revocation, and per-hop region lease.
    return HopDecision(
        hop_name=hop_name,
        caller=caller.service_id,
        receiver=receiver.service_id,
        receiver_region=receiver.region,
        side_effects=receiver.side_effects,
        mode=enforcement_mode,
        status="allowed",
        verdict="ALLOW",
        reason="ok",
        jti=claims.get("jti"),
        audience=claims.get("aud"),
        actor=outer_actor,
        prior_actors=prior_actors,
        caller_ambient_scope_count=len(caller.ambient_scopes),
        effective_caveats=claims.get("cond") if isinstance(claims.get("cond"), dict) else None,
    )
