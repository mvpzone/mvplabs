"""Fixed delegation policy for ``delegated_query``.

Enforces both locks of "read as you":
  - Lock 1 (federated user credential): mint or accept a user OIDC JWT (ES256, ``sub``=user,
    ``aud``=provider, ``azp``/``act``=actor), exchange it via RFC 8693 at STS for a short-lived
    federated access token naming ``principal://.../workloadIdentityPools/kata-dq/subject/<sub>``,
    and fail closed on any actor-condition, signature, audience, or expiry rejection.
  - Lock 2 (parameterized query + warehouse RLS): bind the asker identity as a named query
    parameter ``@asker`` (never string-interpolated) and query ONLY with the federated token
    so BigQuery row-level security isolates rows on ``SESSION_USER()`` even when ``WHERE`` is omitted.
"""

from __future__ import annotations

from ..clients import DelegatedRuntime
from ..idp import decode_jwt_unverified
from ..models import (
    DelegatedQueryConfig,
    ExchangeResult,
    QueryTurnRequest,
    token_fingerprint,
)


def obtain_query_credential(
    runtime: DelegatedRuntime,
    request: QueryTurnRequest,
) -> ExchangeResult:
    """Exchange the user's ES256 OIDC JWT at STS for a per-invocation federated token."""
    cfg = runtime.config
    subject_token = request.subject_token
    subject = request.user
    actor = request.actor

    if subject_token:
        try:
            claims = decode_jwt_unverified(subject_token)
            if isinstance(claims.get("sub"), str) and claims["sub"].strip():
                subject = claims["sub"].strip()
            if isinstance(claims.get("azp"), str) and claims["azp"].strip():
                actor = claims["azp"].strip()
        except ValueError:
            pass
    elif runtime.idp is not None:
        subject_token = runtime.idp.mint_user_jwt(
            subject=request.user,
            audience=request.audience_override or cfg.audience,
            actor=request.actor,
            ttl_seconds=request.ttl_seconds,
        )
    else:
        return ExchangeResult(
            allowed=False,
            status_code=401,
            reason="missing_subject_token",
            credential_mode="refused",
            subject=subject,
            subject_principal=cfg.principal_for(subject),
            actor=actor,
            audience=cfg.audience,
            error_description="A signed user OIDC subject_token is required when no local IdP key is loaded.",
        )

    status, body = runtime.sts.exchange(
        audience=cfg.audience,
        subject_token=subject_token,
    )
    access_token = body.get("access_token") if isinstance(body, dict) else None
    if status != 200 or not isinstance(access_token, str) or not access_token:
        err_code = str(body.get("error") or "sts_exchange_refused")
        err_desc = str(body.get("error_description") or body.get("raw_error") or err_code)
        if err_code == "unauthorized_client" or "attribute condition" in err_desc.lower():
            reason = "actor_not_allowed"
        else:
            reason = err_code
        return ExchangeResult(
            allowed=False,
            status_code=status if status else 400,
            reason=reason,
            credential_mode="refused",
            subject=subject,
            subject_principal=cfg.principal_for(subject),
            actor=actor,
            audience=cfg.audience,
            error_description=err_desc,
        )

    expires_raw = body.get("expires_in", 3600)
    try:
        expires_in = int(expires_raw)
    except (TypeError, ValueError):
        expires_in = 3600

    return ExchangeResult(
        allowed=True,
        status_code=200,
        reason="exchanged",
        credential_mode="federated_sts",
        subject=subject,
        subject_principal=cfg.principal_for(subject),
        actor=actor,
        audience=cfg.audience,
        access_token=access_token,
        token_fingerprint=token_fingerprint(access_token),
        expires_in=expires_in,
    )


def build_orders_query(
    config: DelegatedQueryConfig,
    request: QueryTurnRequest,
    *,
    authenticated_subject: str,
) -> tuple[str, dict[str, str]]:
    """Build a parameterized BigQuery SQL query (never interpolating client strings)."""
    base = (
        "SELECT order_id, owner, item, amount_cents, status, SESSION_USER() AS session_user "
        f"FROM `{config.fq_table}`"
    )
    if request.drop_filter:
        # Even without a WHERE clause, BigQuery RLS filters rows on SESSION_USER().
        return f"{base} ORDER BY order_id", {}
    asker = request.filter_user if request.filter_user is not None else authenticated_subject
    return f"{base} WHERE owner = @asker ORDER BY order_id", {"asker": asker}
