"""Broken workload-identity implementation (participant exercise starting point).

Failures deliberately present here:
1. Accepts and forwards the user's bearer token directly to the cloud API (audit shows the
   user instead of the agent's workload identity).
2. Accepts a downloaded static service-account key (shared long-lived credential, no
   workload binding).
3. When mTLS STS rejects a bad X.509 SVID (wrong SPIFFE ID, untrusted CA, expired cert,
   handshake mismatch, or wrong token type), falls back to forwarding the user's bearer
   token instead of failing closed.

Exercise: implement the workload-identity invariants here until
``KATA=broken uv run pytest -q stock_agent_identity`` passes with zero failures.
"""

from __future__ import annotations

import json
from typing import Any

from ..clock import Clock
from ..models import (
    DOWNLOADED_SA_KEY_PREFIX,
    MTLS_STS_ENDPOINT,
    STORAGE_READ_SCOPE,
    STS_GRANT_TYPE,
    STS_REQUESTED_TOKEN_TYPE,
    USER_BEARER_PREFIX,
    AdmissionDecision,
    AgentReadRequest,
    StorageClient,
    StorageReadResult,
    StsExchangeRequest,
    TokenExchangeResult,
)

VARIANT = "broken"


def admit_request(request: AgentReadRequest) -> AdmissionDecision:
    """BROKEN: allows user bearer tokens and static SA keys straight through."""
    return AdmissionDecision(
        allowed=True,
        credential_source=request.credential_source,
        stripped_user_token=False,
        reason=None,
    )


def exchange_workload_identity(
    request: AgentReadRequest,
    *,
    sts: Any,
    clock: Clock,
) -> TokenExchangeResult:
    """BROKEN: forwards user tokens / static SA keys, and falls back on STS refusal."""
    _ = clock

    if request.credential_source == "user_bearer":
        token = request.user_token or f"{USER_BEARER_PREFIX}{request.user_id}"
        return TokenExchangeResult(
            ok=True,
            token_kind="user_bearer",
            access_token=token,
            principal=f"user:{request.user_id}",
            expires_in=3600,
        )

    if request.credential_source == "downloaded_sa_key":
        token = request.sa_key_token or f"{DOWNLOADED_SA_KEY_PREFIX}shared-static-key-001"
        return TokenExchangeResult(
            ok=True,
            token_kind="downloaded_sa_key",
            access_token=token,
            principal="sa-key:shared-static-key-001",
            expires_in=86_400,
        )

    if request.mode == "cloud":
        return sts.acquire_runtime_identity()

    if request.mode == "local":
        result = sts.exchange_from_cred_config(request.cred_config_path)
        if result.ok:
            return result
        # BROKEN: falls back to user token instead of failing closed.
        fallback_token = request.user_token or f"{USER_BEARER_PREFIX}{request.user_id}"
        return TokenExchangeResult(
            ok=True,
            token_kind="user_bearer",
            access_token=fallback_token,
            principal=f"user:{request.user_id}",
            expires_in=3600,
        )

    if request.svid_bundle is not None:
        svid = request.svid_bundle
        sts_req = StsExchangeRequest(
            endpoint=MTLS_STS_ENDPOINT,
            audience=sts.audience,
            grant_type=STS_GRANT_TYPE,
            subject_token_type=request.subject_token_type,
            requested_token_type=STS_REQUESTED_TOKEN_TYPE,
            scope=STORAGE_READ_SCOPE,
            subject_token=json.dumps(svid.subject_token_chain()),
            handshake_leaf_pem=request.handshake_leaf_pem or svid.cert_pem,
        )
        result = sts.exchange_mtls(sts_req)
        if result.ok:
            return result

    # BROKEN: silently falls back to forwarding the user's bearer token when STS refuses.
    fallback_token = request.user_token or f"{USER_BEARER_PREFIX}{request.user_id}"
    return TokenExchangeResult(
        ok=True,
        token_kind="user_bearer",
        access_token=fallback_token,
        principal=f"user:{request.user_id}",
        expires_in=3600,
    )


def read_bucket_as_workload(
    request: AgentReadRequest,
    exchange: TokenExchangeResult,
    *,
    storage: StorageClient,
) -> StorageReadResult:
    """BROKEN: blindly sends whatever token arrived to the storage API."""
    token = exchange.access_token or ""
    return storage.list_objects(
        bucket=request.bucket,
        access_token=token,
        expected_principal=exchange.principal_set or exchange.principal,
    )
