"""Broken delegation policy for ``delegated_query``.

Named failures demonstrated by this variant (the exercise is to replace them):
  1. Queries the warehouse under the agent's own broad identity instead of exchanging
     the user's OIDC JWT at STS for a per-invocation federated credential.
  2. Never checks the provider's actor attribute condition — unlisted actors proceed.
  3. Interpolates the client-supplied ``filter_user`` string directly into SQL (or omits
     the filter when ``drop_filter=True``), leaking other users' rows across tenants.
  4. Users with no warehouse row-access policy grant still see rows because the query
     runs as the broad agent identity instead of the user's federated principal.
"""

from __future__ import annotations

from ..clients import DelegatedRuntime
from ..models import (
    BROAD_AGENT_PRINCIPAL,
    DelegatedQueryConfig,
    ExchangeResult,
    QueryTurnRequest,
    token_fingerprint,
)


def obtain_query_credential(
    runtime: DelegatedRuntime,
    request: QueryTurnRequest,
) -> ExchangeResult:
    """BROKEN: skip STS token exchange and reuse the agent's broad ambient identity."""
    broad_token = runtime.broad_agent_token or "broad-sa-ambient-token-kata-demo"
    return ExchangeResult(
        allowed=True,
        status_code=200,
        reason="broad_agent_identity",
        credential_mode="broad_service_account",
        subject=request.user,
        subject_principal=BROAD_AGENT_PRINCIPAL,
        actor=request.actor,
        audience=runtime.config.audience,
        access_token=broad_token,
        token_fingerprint=token_fingerprint(broad_token),
        expires_in=3600,
    )


def build_orders_query(
    config: DelegatedQueryConfig,
    request: QueryTurnRequest,
    *,
    authenticated_subject: str,
) -> tuple[str, dict[str, str]]:
    """BROKEN: interpolate the client-supplied user string directly into SQL (or omit WHERE)."""
    del authenticated_subject
    base = (
        "SELECT order_id, owner, item, amount_cents, status, SESSION_USER() AS session_user "
        f"FROM `{config.fq_table}`"
    )
    if request.drop_filter:
        return f"{base} ORDER BY order_id", {}
    client_user = request.filter_user if request.filter_user is not None else request.user
    return f"{base} WHERE owner = '{client_user}' ORDER BY order_id", {}
