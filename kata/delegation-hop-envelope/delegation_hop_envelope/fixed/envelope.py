"""Fixed implementation — per-hop conditional delegation envelope.

Enforces every security invariant of the primitive:
- Never forwards the user's bearer token; each hop mints a fresh ES256-signed envelope.
- One-audience binding (``aud`` matches the single callee).
- Request binding (``rq = {htm, htu, bh}`` verified in constant time).
- Short TTL (60 s default, 300 s hard cap refused at mint and verify).
- Single-use ``jti`` replay protection on side-effecting destinations (read-only retries allowed).
- Per-hop region-lease evaluation supporting ``observe`` (``would_refuse``) and ``enforce`` (``refused``).
- Express delegation grant (``can_delegate`` + ``remaining_hops``) and monotonic caveat narrowing.
- Outermost ``act`` evaluated only; nested prior actors are informational only (RFC 8693 §4.1).
- Cascading revocation: revoking the root grant fails closed on every hop in the chain.
"""

from __future__ import annotations

import hmac
from typing import Any

try:
    from delegation_hop_envelope.clock import Clock, to_epoch_seconds
    from delegation_hop_envelope.models import (
        DEFAULT_TTL_SECONDS,
        ENVELOPE_PROFILE,
        MAX_ACT_DEPTH,
        MAX_TTL_SECONDS,
        USER_BEARER_PREFIX,
        Caveats,
        EnforcementMode,
        EnvelopeError,
        HopDecision,
        HopRequest,
        JtiReplayStore,
        KeyRing,
        RevocationRegistry,
        RootGrant,
        ServiceIdentity,
        act_depth,
        compute_request_binding,
        extract_prior_actors,
        new_jti,
    )
except ModuleNotFoundError:  # standalone extracted layout
    from clock import Clock, to_epoch_seconds  # type: ignore[no-redef]
    from models import (  # type: ignore[no-redef]
        DEFAULT_TTL_SECONDS,
        ENVELOPE_PROFILE,
        MAX_ACT_DEPTH,
        MAX_TTL_SECONDS,
        USER_BEARER_PREFIX,
        Caveats,
        EnforcementMode,
        EnvelopeError,
        HopDecision,
        HopRequest,
        JtiReplayStore,
        KeyRing,
        RevocationRegistry,
        RootGrant,
        ServiceIdentity,
        act_depth,
        compute_request_binding,
        extract_prior_actors,
        new_jti,
    )

VARIANT = "fixed"


def check_monotonic_narrowing(
    parent: Caveats,
    child: Caveats,
    *,
    require_delegation_grant: bool,
) -> str | None:
    """Return a refusal reason if ``child`` widens ``parent`` or lacks delegation authority."""
    if require_delegation_grant:
        if not parent.can_delegate:
            return "delegation_not_granted"
        if parent.remaining_hops <= 0:
            return "hop_limit_exceeded"
        if child.remaining_hops < 0 or child.remaining_hops >= parent.remaining_hops:
            return "caveat_widening"
    else:
        if child.remaining_hops < 0 or child.remaining_hops > parent.remaining_hops:
            return "caveat_widening"
        if child.can_delegate and not parent.can_delegate:
            return "caveat_widening"

    if not set(child.allowed_regions).issubset(set(parent.allowed_regions)):
        return "caveat_widening"
    if not set(child.allowed_actions).issubset(set(parent.allowed_actions)):
        return "caveat_widening"
    if child.max_amount_cents < 0 or child.max_amount_cents > parent.max_amount_cents:
        return "caveat_widening"
    return None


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
    """Mint a fresh, one-audience, request-bound ES256 delegation envelope for one hop."""
    # User bearer token stops at hop 1 and is intentionally never forwarded.
    _ = user_bearer_token

    if ttl_seconds <= 0 or ttl_seconds > MAX_TTL_SECONDS:
        raise EnvelopeError(
            "ttl_exceeds_cap",
            f"requested ttl {ttl_seconds}s outside allowed (0, {MAX_TTL_SECONDS}]s cap",
        )

    if not keyring.verify_grant(root_grant):
        raise EnvelopeError("invalid_root_grant", "root grant signature is invalid")

    now = to_epoch_seconds(clock())
    if now > root_grant.expires_at:
        raise EnvelopeError("root_grant_expired", "root grant has expired")
    if now + float(ttl_seconds) > root_grant.expires_at:
        raise EnvelopeError("exceeds_root_expiry", "hop TTL would outlive root grant")

    parent_act: dict[str, Any] | None = None
    if parent_envelope is not None:
        parent_claims = keyring.verify_envelope(parent_envelope)
        parent_caveats = Caveats.from_dict(parent_claims["cond"])
        err = check_monotonic_narrowing(parent_caveats, caveats, require_delegation_grant=True)
        if err is not None:
            raise EnvelopeError(err, f"parent-to-child delegation failed: {err}")
        root_err = check_monotonic_narrowing(
            root_grant.caveats, caveats, require_delegation_grant=False
        )
        if root_err is not None:
            raise EnvelopeError(root_err, f"child exceeds root grant: {root_err}")
        raw_parent_act = parent_claims.get("act")
        if not isinstance(raw_parent_act, dict):
            raise EnvelopeError("invalid_parent_act", "parent envelope missing act claim")
        if act_depth(raw_parent_act) + 1 > MAX_ACT_DEPTH:
            raise EnvelopeError("act_depth_exceeded", "delegation chain exceeds max act depth")
        parent_act = raw_parent_act
    else:
        err = check_monotonic_narrowing(
            root_grant.caveats, caveats, require_delegation_grant=True
        )
        if err is not None:
            raise EnvelopeError(err, f"root-to-hop delegation failed: {err}")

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
        "rq": compute_request_binding(request.method, request.uri, request.body),
        "cond": caveats.to_dict(),
        "root_grant": root_grant.to_dict(),
    }
    return keyring.sign_envelope(caller.service_id, claims)


def _refuse(
    *,
    hop_name: str,
    caller: ServiceIdentity,
    receiver: ServiceIdentity,
    mode: EnforcementMode,
    reason: str,
    jti: str | None = None,
    audience: str | None = None,
    actor: str | None = None,
    prior_actors: tuple[str, ...] = (),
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
        jti=jti,
        audience=audience,
        actor=actor,
        prior_actors=prior_actors,
        caller_ambient_scope_count=len(caller.ambient_scopes),
        effective_caveats=effective_caveats,
    )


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
    """Verify an incoming hop envelope and return a structured ``HopDecision``."""
    if not isinstance(token, str) or not token:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="missing_envelope",
        )

    if token.startswith(USER_BEARER_PREFIX):
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="forwarded_user_token",
        )

    try:
        claims = keyring.verify_envelope(token)
    except EnvelopeError as exc:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason=exc.reason,
        )

    jti = claims.get("jti") if isinstance(claims.get("jti"), str) else None
    audience = claims.get("aud") if isinstance(claims.get("aud"), str) else None
    act_claim = claims.get("act")
    outer_actor = (
        act_claim.get("sub")
        if isinstance(act_claim, dict) and isinstance(act_claim.get("sub"), str)
        else None
    )
    prior_actors = extract_prior_actors(act_claim)

    required = ("prof", "iss", "sub", "aud", "iat", "exp", "jti", "act", "ev", "rq", "cond", "root_grant")
    if any(k not in claims for k in required) or not jti or not outer_actor:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="missing_required_claims",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )

    if act_depth(act_claim) > MAX_ACT_DEPTH:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="act_depth_exceeded",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )

    # TTL hard cap and expiry checks.
    now = to_epoch_seconds(clock())
    iat = float(claims["iat"])
    exp = float(claims["exp"])
    if exp <= iat or (exp - iat) > MAX_TTL_SECONDS:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="ttl_exceeds_cap",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )
    if now > exp:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="token_expired",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )
    if now < iat:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="token_not_yet_valid",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )

    # Verify signed root grant and cascading revocation.
    try:
        root_grant = RootGrant.from_dict(claims["root_grant"])
        cond = Caveats.from_dict(claims["cond"])
    except Exception:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="malformed_caveats",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
        )

    if not keyring.verify_grant(root_grant) or claims.get("ev") != root_grant.evidence_hash:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="invalid_root_grant",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    if now > root_grant.expires_at:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="root_grant_expired",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    if revocations.is_revoked(root_grant.grant_id):
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="root_grant_revoked",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    # One-audience check.
    if audience != receiver.service_id:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="audience_mismatch",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    # RFC 8693 §4.1: evaluate ONLY the outermost act; prior_actors are informational only.
    if outer_actor != claims["iss"]:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="actor_issuer_mismatch",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )
    if outer_actor not in receiver.trusted_callers:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="untrusted_actor",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    # Request binding check (method + URI + canonical body digest).
    rq = claims.get("rq")
    expected_rq = compute_request_binding(request.method, request.uri, request.body)
    if (
        not isinstance(rq, dict)
        or not hmac.compare_digest(str(rq.get("htm", "")), expected_rq["htm"])
        or not hmac.compare_digest(str(rq.get("htu", "")), expected_rq["htu"])
        or not hmac.compare_digest(str(rq.get("bh", "")), expected_rq["bh"])
    ):
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="request_mismatch",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    # Express delegation grant + monotonic caveat narrowing against signed root grant.
    if not root_grant.caveats.can_delegate:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="delegation_not_granted",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )
    narrow_err = check_monotonic_narrowing(
        root_grant.caveats, cond, require_delegation_grant=False
    )
    if narrow_err is not None:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason=narrow_err,
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    if request.action not in cond.allowed_actions:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="action_not_permitted",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )
    if request.amount_cents > cond.max_amount_cents:
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode=enforcement_mode,
            reason="amount_exceeds_limit",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

    # Single-use replay protection on side-effecting hops; read-only hops permit idempotent retries.
    if receiver.side_effects:
        if not replay_store.claim(jti, exp):
            return _refuse(
                hop_name=hop_name,
                caller=caller,
                receiver=receiver,
                mode=enforcement_mode,
                reason="replayed_jti",
                jti=jti,
                audience=audience,
                actor=outer_actor,
                prior_actors=prior_actors,
                effective_caveats=cond.to_dict(),
            )

    # Per-hop region-lease evaluation (even when identity, signature, and token are all valid).
    if receiver.region not in cond.allowed_regions:
        if enforcement_mode == "observe":
            return HopDecision(
                hop_name=hop_name,
                caller=caller.service_id,
                receiver=receiver.service_id,
                receiver_region=receiver.region,
                side_effects=receiver.side_effects,
                mode="observe",
                status="would_refuse",
                verdict="DENY",
                reason="outside_region_lease",
                jti=jti,
                audience=audience,
                actor=outer_actor,
                prior_actors=prior_actors,
                caller_ambient_scope_count=len(caller.ambient_scopes),
                effective_caveats=cond.to_dict(),
            )
        return _refuse(
            hop_name=hop_name,
            caller=caller,
            receiver=receiver,
            mode="enforce",
            reason="outside_region_lease",
            jti=jti,
            audience=audience,
            actor=outer_actor,
            prior_actors=prior_actors,
            effective_caveats=cond.to_dict(),
        )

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
        jti=jti,
        audience=audience,
        actor=outer_actor,
        prior_actors=prior_actors,
        caller_ambient_scope_count=len(caller.ambient_scopes),
        effective_caveats=cond.to_dict(),
    )
