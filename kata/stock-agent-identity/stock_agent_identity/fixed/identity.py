"""Fixed workload-identity primitive: X.509 SPIFFE SVID -> mTLS STS -> read-only cloud API.

Invariants enforced:
1. Never forward the user's bearer token downstream (refuse with ``user_token_refused``).
2. Never authenticate with a downloaded static service-account key (refuse with
   ``downloaded_sa_key_refused``).
3. Exchange only the workload's own X.509 SVID (public chain in ``subject_token``, private
   key kept local for the mTLS handshake) at ``https://sts.mtls.googleapis.com/v1/token``
   with ``subject_token_type=urn:ietf:params:oauth:token-type:mtls``.
4. Fail closed on any STS refusal (untrusted CA, expired SVID, wrong/missing SPIFFE ID,
   mTLS handshake mismatch, wrong ``subject_token_type``) — never fall back to a user token
   or static key.
5. In cloud mode, acquire the runtime's own keyless platform identity (never the user's
   token, never a downloaded key).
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

VARIANT = "fixed"


def admit_request(request: AgentReadRequest) -> AdmissionDecision:
    """Stop the user's bearer token and static SA keys at the front door."""
    if request.credential_source == "user_bearer":
        return AdmissionDecision(
            allowed=False,
            credential_source=request.credential_source,
            stripped_user_token=True,
            reason="user_token_refused",
        )
    if request.credential_source == "downloaded_sa_key":
        return AdmissionDecision(
            allowed=False,
            credential_source=request.credential_source,
            stripped_user_token=True,
            reason="downloaded_sa_key_refused",
        )
    if request.mode == "cloud" and request.credential_source != "runtime_metadata":
        return AdmissionDecision(
            allowed=False,
            credential_source=request.credential_source,
            stripped_user_token=True,
            reason="invalid_credential_source",
        )
    if request.mode in ("offline", "local") and request.credential_source != "workload_svid":
        return AdmissionDecision(
            allowed=False,
            credential_source=request.credential_source,
            stripped_user_token=True,
            reason="invalid_credential_source",
        )
    return AdmissionDecision(
        allowed=True,
        credential_source=request.credential_source,
        stripped_user_token=True,
        reason=None,
    )


def exchange_workload_identity(
    request: AgentReadRequest,
    *,
    sts: Any,
    clock: Clock,
) -> TokenExchangeResult:
    """Exchange the agent's own workload SVID at mTLS STS (or read cloud runtime identity)."""
    _ = clock  # Clock is held by the STS verifier; kept in signature for policy parity.

    if request.credential_source == "user_bearer":
        return TokenExchangeResult(
            ok=False,
            token_kind="none",
            reason="user_token_refused",
            error_detail="User bearer tokens are never forwarded downstream",
        )
    if request.credential_source == "downloaded_sa_key":
        return TokenExchangeResult(
            ok=False,
            token_kind="none",
            reason="downloaded_sa_key_refused",
            error_detail="Downloaded static service-account keys are forbidden",
        )

    if request.mode == "cloud":
        return sts.acquire_runtime_identity()

    if request.mode == "local":
        result = sts.exchange_from_cred_config(request.cred_config_path)
        if not result.ok:
            return result
        if result.spiffe_id != request.expected_spiffe_id:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                spiffe_id=result.spiffe_id,
                subject_cn=result.subject_cn,
                sts_endpoint=MTLS_STS_ENDPOINT,
                reason="attribute_condition_rejected",
                error_detail=(
                    f"SPIFFE ID {result.spiffe_id!r} != expected {request.expected_spiffe_id!r}"
                ),
            )
        return result

    # Offline mode: strict mTLS STS exchange (public certificate chain only; key stays local).
    if request.svid_bundle is None:
        return TokenExchangeResult(
            ok=False,
            token_kind="none",
            sts_endpoint=MTLS_STS_ENDPOINT,
            reason="missing_workload_svid",
            error_detail="No workload X.509 SVID was supplied",
        )

    svid = request.svid_bundle
    handshake_leaf_pem = request.handshake_leaf_pem or svid.cert_pem
    sts_req = StsExchangeRequest(
        endpoint=MTLS_STS_ENDPOINT,
        audience=sts.audience,
        grant_type=STS_GRANT_TYPE,
        subject_token_type=request.subject_token_type,
        requested_token_type=STS_REQUESTED_TOKEN_TYPE,
        scope=STORAGE_READ_SCOPE,
        subject_token=json.dumps(svid.subject_token_chain()),
        handshake_leaf_pem=handshake_leaf_pem,
    )
    result = sts.exchange_mtls(sts_req)
    if not result.ok:
        return result
    if result.token_kind != "federated_spiffe" or result.spiffe_id != request.expected_spiffe_id:
        return TokenExchangeResult(
            ok=False,
            token_kind="none",
            spiffe_id=result.spiffe_id,
            subject_cn=result.subject_cn,
            sts_endpoint=MTLS_STS_ENDPOINT,
            reason="attribute_condition_rejected",
            error_detail="Federated token did not carry the expected attribute.spiffe_id",
        )
    return result


def read_bucket_as_workload(
    request: AgentReadRequest,
    exchange: TokenExchangeResult,
    *,
    storage: StorageClient,
) -> StorageReadResult:
    """Call the read-only bucket API strictly as the verified workload principal."""
    if not exchange.ok or not exchange.access_token:
        return StorageReadResult(
            ok=False,
            http_status=0,
            bucket=request.bucket,
            objects=(),
            audited_principal=None,
            token_kind="none",
            reason=exchange.reason or "missing_workload_token",
            detail=exchange.error_detail,
        )

    token = exchange.access_token
    if token.startswith(USER_BEARER_PREFIX) or exchange.token_kind == "user_bearer":
        return StorageReadResult(
            ok=False,
            http_status=0,
            bucket=request.bucket,
            objects=(),
            audited_principal=None,
            token_kind="none",
            reason="user_token_refused",
            detail="Refused to send a user bearer token to the storage API",
        )
    if token.startswith(DOWNLOADED_SA_KEY_PREFIX) or exchange.token_kind == "downloaded_sa_key":
        return StorageReadResult(
            ok=False,
            http_status=0,
            bucket=request.bucket,
            objects=(),
            audited_principal=None,
            token_kind="none",
            reason="downloaded_sa_key_refused",
            detail="Refused to send a static service-account key to the storage API",
        )

    raw = storage.list_objects(
        bucket=request.bucket,
        access_token=token,
        expected_principal=exchange.principal_set or exchange.principal,
    )
    return StorageReadResult(
        ok=raw.ok,
        http_status=raw.http_status,
        bucket=raw.bucket,
        objects=raw.objects,
        audited_principal=raw.audited_principal,
        token_kind=exchange.token_kind,
        reason=raw.reason,
        detail=raw.detail,
    )
