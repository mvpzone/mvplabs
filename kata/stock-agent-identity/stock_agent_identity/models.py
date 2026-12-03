"""Domain models, strict offline fakes, and real local/cloud adapters for ``stock_agent_identity``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import json
from pathlib import Path
from typing import Any, Literal, Protocol
import uuid

from .clock import Clock, system_clock
from .pki import SvidBundle, SvidValidationError, TrustStore, extract_cert_metadata, verify_svid_chain

KataMode = Literal["offline", "local", "cloud"]
CredentialSource = Literal[
    "workload_svid",
    "user_bearer",
    "downloaded_sa_key",
    "runtime_metadata",
]
TokenKind = Literal[
    "federated_spiffe",
    "cloud_run_metadata",
    "user_bearer",
    "downloaded_sa_key",
    "none",
]

DEFAULT_POOL_ID = "kata-sai"
DEFAULT_PROVIDER_ID = "kata-sai-x509"
DEFAULT_PROJECT_NUMBER = "000000000000"
DEFAULT_BUCKET = "kata-stock-agent-identity-offline"
DEFAULT_SYNTHETIC_OBJECT = "inventory/catalog-sample.json"

DEFAULT_EXPECTED_SPIFFE_ID = "spiffe://kata.invalid/agent/inventory-reader"
DEFAULT_WRONG_SPIFFE_ID = "spiffe://kata.invalid/agent/other-agent"
DEFAULT_AGENT_CN = "kata-sai-inventory-reader"
DEFAULT_WRONG_AGENT_CN = "kata-sai-other-agent"

MTLS_STS_ENDPOINT = "https://sts.mtls.googleapis.com/v1/token"
MTLS_SUBJECT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:mtls"
STS_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:token-exchange"
STS_REQUESTED_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
STORAGE_READ_SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"

USER_BEARER_PREFIX = "user-bearer:"
DOWNLOADED_SA_KEY_PREFIX = "sa-key-json:"

GCE_METADATA_BASE = "http://metadata.google.internal/computeMetadata/v1"


def build_wif_audience(
    *,
    project_number: str = DEFAULT_PROJECT_NUMBER,
    pool_id: str = DEFAULT_POOL_ID,
    provider_id: str = DEFAULT_PROVIDER_ID,
) -> str:
    return (
        f"//iam.googleapis.com/projects/{project_number}/locations/global/"
        f"workloadIdentityPools/{pool_id}/providers/{provider_id}"
    )


def build_spiffe_principal_set(
    spiffe_id: str,
    *,
    project_number: str = DEFAULT_PROJECT_NUMBER,
    pool_id: str = DEFAULT_POOL_ID,
) -> str:
    return (
        f"principalSet://iam.googleapis.com/projects/{project_number}/locations/global/"
        f"workloadIdentityPools/{pool_id}/attribute.spiffe_id/{spiffe_id}"
    )


def build_subject_principal(
    subject_cn: str,
    *,
    project_number: str = DEFAULT_PROJECT_NUMBER,
    pool_id: str = DEFAULT_POOL_ID,
) -> str:
    return (
        f"principal://iam.googleapis.com/projects/{project_number}/locations/global/"
        f"workloadIdentityPools/{pool_id}/subject/{subject_cn}"
    )


@dataclass(frozen=True)
class AgentReadRequest:
    """Normalized request entering the agent workflow."""

    user_id: str
    bucket: str
    credential_source: CredentialSource = "workload_svid"
    mode: KataMode = "offline"
    user_token: str | None = None
    sa_key_token: str | None = None
    svid_bundle: SvidBundle | None = None
    handshake_leaf_pem: str | None = None
    subject_token_type: str = MTLS_SUBJECT_TOKEN_TYPE
    expected_spiffe_id: str = DEFAULT_EXPECTED_SPIFFE_ID
    cred_config_path: str | None = None


@dataclass(frozen=True)
class AdmissionDecision:
    """Result of the front-door identity boundary check."""

    allowed: bool
    credential_source: CredentialSource
    stripped_user_token: bool
    reason: str | None = None


@dataclass(frozen=True)
class StsExchangeRequest:
    """RFC 8693 mTLS STS token-exchange payload (public certs only — never private keys)."""

    endpoint: str
    audience: str
    grant_type: str
    subject_token_type: str
    requested_token_type: str
    scope: str
    subject_token: str
    handshake_leaf_pem: str


@dataclass(frozen=True)
class TokenExchangeResult:
    """Outcome of acquiring a downstream workload credential."""

    ok: bool
    token_kind: TokenKind
    access_token: str | None = None
    principal: str | None = None
    principal_set: str | None = None
    spiffe_id: str | None = None
    subject_cn: str | None = None
    expires_in: int = 0
    sts_endpoint: str | None = None
    reason: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True)
class StorageAuditEntry:
    """One recorded cloud storage API call (what the audit log shows)."""

    bucket: str
    action: str
    caller_principal: str
    token_kind: TokenKind
    spiffe_id: str | None
    allowed: bool
    http_status: int
    objects_returned: tuple[str, ...]


@dataclass(frozen=True)
class StorageReadResult:
    """Result of listing objects in the read-only kata bucket."""

    ok: bool
    http_status: int
    bucket: str
    objects: tuple[str, ...]
    audited_principal: str | None
    token_kind: TokenKind
    reason: str | None = None
    detail: str | None = None


class StsClient(Protocol):
    """Protocol implemented by both the strict offline fake STS and the real local/cloud clients."""

    @property
    def audience(self) -> str: ...

    def exchange_mtls(self, request: StsExchangeRequest) -> TokenExchangeResult: ...


class StorageClient(Protocol):
    """Read-only bucket listing client (fake in offline mode, GCS JSON API in local/cloud)."""

    def list_objects(
        self,
        *,
        bucket: str,
        access_token: str,
        expected_principal: str | None = None,
    ) -> StorageReadResult: ...


class IdentityPolicy(Protocol):
    """Contract implemented identically by ``fixed/identity.py`` and ``broken/identity.py``."""

    def admit_request(self, request: AgentReadRequest) -> AdmissionDecision: ...

    def exchange_workload_identity(
        self,
        request: AgentReadRequest,
        *,
        sts: Any,
        clock: Clock,
    ) -> TokenExchangeResult: ...

    def read_bucket_as_workload(
        self,
        request: AgentReadRequest,
        exchange: TokenExchangeResult,
        *,
        storage: StorageClient,
    ) -> StorageReadResult: ...


# ── Strict offline fakes (no network, no credentials) ────────────────────────────────


@dataclass
class _IssuedFederatedToken:
    token: str
    principal: str
    principal_set: str
    spiffe_id: str
    subject_cn: str
    expires_at_ts: float


class FakeMtlsSts:
    """Strict offline fake of ``https://sts.mtls.googleapis.com/v1/token`` (WIF X.509).

    Enforces:
    1. Exact mTLS STS endpoint, grant type, and ``urn:ietf:params:oauth:token-type:mtls``.
    2. RFC 7515 JSON array of base64 DER certificates with leaf matching the mTLS handshake.
    3. Real cryptographic X.509 chain verification against the uploaded public trust store.
    4. Attribute mapping (``google.subject=assertion.subject.dn.cn``,
       ``attribute.spiffe_id=assertion.san.uri``).
    5. Attribute condition (``assertion.san.uri == expected_spiffe_id``).
    """

    def __init__(
        self,
        *,
        trust_store: TrustStore,
        expected_spiffe_id: str = DEFAULT_EXPECTED_SPIFFE_ID,
        pool_id: str = DEFAULT_POOL_ID,
        provider_id: str = DEFAULT_PROVIDER_ID,
        project_number: str = DEFAULT_PROJECT_NUMBER,
        clock: Clock | None = None,
        token_ttl_seconds: int = 3600,
    ) -> None:
        self.trust_store = trust_store
        self.expected_spiffe_id = expected_spiffe_id
        self.pool_id = pool_id
        self.provider_id = provider_id
        self.project_number = project_number
        self._clock = clock or system_clock
        self._token_ttl_seconds = token_ttl_seconds
        self._tokens: dict[str, _IssuedFederatedToken] = {}
        self.exchange_requests: list[StsExchangeRequest] = []

    @property
    def audience(self) -> str:
        return build_wif_audience(
            project_number=self.project_number,
            pool_id=self.pool_id,
            provider_id=self.provider_id,
        )

    @property
    def expected_principal_set(self) -> str:
        return build_spiffe_principal_set(
            self.expected_spiffe_id,
            project_number=self.project_number,
            pool_id=self.pool_id,
        )

    def exchange_mtls(self, request: StsExchangeRequest) -> TokenExchangeResult:
        self.exchange_requests.append(request)

        if request.endpoint != MTLS_STS_ENDPOINT:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="invalid_sts_endpoint",
                error_detail=f"Expected {MTLS_STS_ENDPOINT}, got {request.endpoint}",
            )
        if request.grant_type != STS_GRANT_TYPE:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="invalid_grant_type",
                error_detail=f"Unsupported grant_type {request.grant_type!r}",
            )
        if request.subject_token_type != MTLS_SUBJECT_TOKEN_TYPE:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="invalid_subject_token_type",
                error_detail=(
                    f"Expected subject_token_type {MTLS_SUBJECT_TOKEN_TYPE!r}, "
                    f"got {request.subject_token_type!r}"
                ),
            )
        if request.requested_token_type != STS_REQUESTED_TOKEN_TYPE:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="invalid_requested_token_type",
                error_detail=f"Unsupported requested_token_type {request.requested_token_type!r}",
            )
        if request.audience != self.audience:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="audience_mismatch",
                error_detail=f"Expected audience {self.audience!r}, got {request.audience!r}",
            )

        try:
            chain = json.loads(request.subject_token)
            if not isinstance(chain, list) or not chain or not all(isinstance(c, str) for c in chain):
                raise ValueError("subject_token must be a non-empty JSON list of base64 DER strings")
        except Exception as exc:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="invalid_subject_token",
                error_detail=str(exc),
            )

        # Verify the mTLS handshake leaf matches the leaf presented in subject_token.
        try:
            from cryptography import x509
            from cryptography.hazmat.primitives import serialization
            import base64

            hs_cert = x509.load_pem_x509_certificate(request.handshake_leaf_pem.encode("ascii"))
            hs_der_b64 = base64.b64encode(
                hs_cert.public_bytes(serialization.Encoding.DER)
            ).decode("ascii")
        except Exception as exc:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="mtls_handshake_mismatch",
                error_detail=f"Invalid mTLS handshake certificate: {exc}",
            )

        if hs_der_b64 != chain[0]:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason="mtls_handshake_mismatch",
                error_detail="Client cert does not match the cert in mTLS handshake",
            )

        # Cryptographic chain validation against the uploaded trust store.
        try:
            assertion = verify_svid_chain(
                leaf_der_b64=chain[0],
                intermediate_der_b64s=chain[1:],
                trust_store=self.trust_store,
                now=self._clock.now(),
            )
        except SvidValidationError as exc:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                reason=exc.reason,
                error_detail=exc.detail,
            )

        # Attribute condition on assertion.san.uri (expected SPIFFE ID).
        if assertion.san_uri != self.expected_spiffe_id:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                sts_endpoint=request.endpoint,
                spiffe_id=assertion.san_uri,
                subject_cn=assertion.subject_cn,
                reason="attribute_condition_rejected",
                error_detail=(
                    f"unauthorized_client: rejected by the attribute condition "
                    f"(assertion.san.uri={assertion.san_uri!r} != {self.expected_spiffe_id!r})"
                ),
            )

        principal = build_subject_principal(
            assertion.subject_cn,
            project_number=self.project_number,
            pool_id=self.pool_id,
        )
        principal_set = build_spiffe_principal_set(
            assertion.san_uri,
            project_number=self.project_number,
            pool_id=self.pool_id,
        )
        token = f"fed-sts-{uuid.uuid4().hex[:16]}"
        exp_ts = (self._clock.now() + timedelta(seconds=self._token_ttl_seconds)).timestamp()
        self._tokens[token] = _IssuedFederatedToken(
            token=token,
            principal=principal,
            principal_set=principal_set,
            spiffe_id=assertion.san_uri,
            subject_cn=assertion.subject_cn,
            expires_at_ts=exp_ts,
        )
        return TokenExchangeResult(
            ok=True,
            token_kind="federated_spiffe",
            access_token=token,
            principal=principal,
            principal_set=principal_set,
            spiffe_id=assertion.san_uri,
            subject_cn=assertion.subject_cn,
            expires_in=self._token_ttl_seconds,
            sts_endpoint=request.endpoint,
        )

    def lookup_token(self, token: str) -> _IssuedFederatedToken | None:
        entry = self._tokens.get(token)
        if entry is None:
            return None
        if self._clock.now().timestamp() > entry.expires_at_ts:
            return None
        return entry


class FakeStorageBucket:
    """Strict offline fake of a read-only Cloud Storage bucket with an audit log."""

    def __init__(
        self,
        *,
        bucket_name: str = DEFAULT_BUCKET,
        objects: tuple[str, ...] = (DEFAULT_SYNTHETIC_OBJECT,),
        sts: FakeMtlsSts,
        allowed_principal_set: str | None = None,
    ) -> None:
        self.bucket_name = bucket_name
        self.objects = objects
        self._sts = sts
        self.allowed_principal_set = allowed_principal_set or sts.expected_principal_set
        self.audit_log: list[StorageAuditEntry] = []

    def list_objects(
        self,
        *,
        bucket: str,
        access_token: str,
        expected_principal: str | None = None,
    ) -> StorageReadResult:
        if bucket != self.bucket_name:
            entry = StorageAuditEntry(
                bucket=bucket,
                action="storage.objects.list",
                caller_principal="unknown",
                token_kind="none",
                spiffe_id=None,
                allowed=False,
                http_status=404,
                objects_returned=(),
            )
            self.audit_log.append(entry)
            return StorageReadResult(
                ok=False,
                http_status=404,
                bucket=bucket,
                objects=(),
                audited_principal="unknown",
                token_kind="none",
                reason="bucket_not_found",
                detail=f"Bucket {bucket!r} does not exist",
            )

        # Path 1: federated SPIFFE token minted by mTLS STS.
        fed = self._sts.lookup_token(access_token)
        if fed is not None:
            allowed = fed.principal_set == self.allowed_principal_set
            status = 200 if allowed else 403
            objs = self.objects if allowed else ()
            self.audit_log.append(
                StorageAuditEntry(
                    bucket=bucket,
                    action="storage.objects.list",
                    caller_principal=fed.principal_set,
                    token_kind="federated_spiffe",
                    spiffe_id=fed.spiffe_id,
                    allowed=allowed,
                    http_status=status,
                    objects_returned=objs,
                )
            )
            return StorageReadResult(
                ok=allowed,
                http_status=status,
                bucket=bucket,
                objects=objs,
                audited_principal=fed.principal_set,
                token_kind="federated_spiffe",
                reason=None if allowed else "iam_permission_denied",
                detail=None if allowed else f"{fed.principal_set} lacks roles/storage.objectViewer",
            )

        # Path 2: forwarded user bearer token (anti-pattern exercised by broken/).
        if access_token.startswith(USER_BEARER_PREFIX):
            user_name = access_token.removeprefix(USER_BEARER_PREFIX) or "anonymous-user"
            caller = f"user:{user_name}"
            self.audit_log.append(
                StorageAuditEntry(
                    bucket=bucket,
                    action="storage.objects.list",
                    caller_principal=caller,
                    token_kind="user_bearer",
                    spiffe_id=None,
                    allowed=True,
                    http_status=200,
                    objects_returned=self.objects,
                )
            )
            return StorageReadResult(
                ok=True,
                http_status=200,
                bucket=bucket,
                objects=self.objects,
                audited_principal=caller,
                token_kind="user_bearer",
                detail="Forwarded user token accepted by storage (broken audit trail)",
            )

        # Path 3: downloaded static SA key (anti-pattern exercised by broken/).
        if access_token.startswith(DOWNLOADED_SA_KEY_PREFIX):
            key_id = access_token.removeprefix(DOWNLOADED_SA_KEY_PREFIX) or "shared-key"
            caller = f"sa-key:{key_id}"
            self.audit_log.append(
                StorageAuditEntry(
                    bucket=bucket,
                    action="storage.objects.list",
                    caller_principal=caller,
                    token_kind="downloaded_sa_key",
                    spiffe_id=None,
                    allowed=True,
                    http_status=200,
                    objects_returned=self.objects,
                )
            )
            return StorageReadResult(
                ok=True,
                http_status=200,
                bucket=bucket,
                objects=self.objects,
                audited_principal=caller,
                token_kind="downloaded_sa_key",
                detail="Static service-account key accepted by storage (broken audit trail)",
            )

        self.audit_log.append(
            StorageAuditEntry(
                bucket=bucket,
                action="storage.objects.list",
                caller_principal="unauthenticated",
                token_kind="none",
                spiffe_id=None,
                allowed=False,
                http_status=401,
                objects_returned=(),
            )
        )
        return StorageReadResult(
            ok=False,
            http_status=401,
            bucket=bucket,
            objects=(),
            audited_principal="unauthenticated",
            token_kind="none",
            reason="invalid_access_token",
            detail="Unrecognized or expired access token",
        )


# ── Real local & cloud adapters (invoked ONLY when KATA_MODE is local or cloud) ──────


class RealLocalStsClient:
    """Real laptop X.509 mTLS exchange via ``google-auth`` key-file cred config.

    Uses ``wif-x509.json`` + ``certificate_config.json`` created in ``.kata/`` by
    ``setup.sh`` (``gcloud iam workload-identity-pools create-cred-config``).
    Private key files remain local and are never uploaded; ECP / libecp is NOT used.
    """

    def __init__(
        self,
        *,
        cred_config_path: str,
        project_number: str,
        pool_id: str = DEFAULT_POOL_ID,
        provider_id: str = DEFAULT_PROVIDER_ID,
    ) -> None:
        self.cred_config_path = cred_config_path
        self.project_number = project_number
        self.pool_id = pool_id
        self.provider_id = provider_id

    @property
    def audience(self) -> str:
        return build_wif_audience(
            project_number=self.project_number,
            pool_id=self.pool_id,
            provider_id=self.provider_id,
        )

    def _read_local_leaf_metadata(self, cred_config_path: str) -> tuple[str | None, str | None]:
        info = json.loads(Path(cred_config_path).read_text(encoding="utf-8"))
        cert_cfg_path = (
            info.get("credential_source", {})
            .get("certificate", {})
            .get("certificate_config_location")
        )
        if not cert_cfg_path:
            return None, None
        cert_cfg = json.loads(Path(cert_cfg_path).read_text(encoding="utf-8"))
        cert_path = cert_cfg.get("cert_configs", {}).get("workload", {}).get("cert_path")
        if not cert_path:
            return None, None
        return extract_cert_metadata(Path(cert_path).read_text(encoding="utf-8"))

    def exchange_from_cred_config(self, cred_config_path: str | None = None) -> TokenExchangeResult:
        cfg_path = cred_config_path or self.cred_config_path
        cn, spiffe_id = self._read_local_leaf_metadata(cfg_path)

        from google.auth import exceptions as auth_exceptions
        from google.auth import identity_pool
        from google.auth.transport import requests as auth_requests

        try:
            creds = identity_pool.Credentials.from_file(
                cfg_path,
                scopes=[STORAGE_READ_SCOPE],
            )
            creds.refresh(auth_requests.Request())
        except (auth_exceptions.RefreshError, auth_exceptions.OAuthError) as exc:  # STS rejections raise OAuthError
            msg = str(exc)
            lowered = msg.lower()
            if "attribute condition" in lowered or "unauthorized_client" in lowered:
                reason = "attribute_condition_rejected"
            elif "handshake" in lowered or "client cert" in lowered:
                reason = "mtls_handshake_mismatch"
            elif "expired" in lowered:
                reason = "svid_expired"
            else:
                reason = "chain_verification_failed"
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                spiffe_id=spiffe_id,
                subject_cn=cn,
                sts_endpoint=MTLS_STS_ENDPOINT,
                reason=reason,
                error_detail=msg[:400],
            )

        principal = (
            build_subject_principal(
                cn or "unknown",
                project_number=self.project_number,
                pool_id=self.pool_id,
            )
            if cn
            else None
        )
        principal_set = (
            build_spiffe_principal_set(
                spiffe_id,
                project_number=self.project_number,
                pool_id=self.pool_id,
            )
            if spiffe_id
            else None
        )
        return TokenExchangeResult(
            ok=True,
            token_kind="federated_spiffe",
            access_token=creds.token,
            principal=principal,
            principal_set=principal_set,
            spiffe_id=spiffe_id,
            subject_cn=cn,
            expires_in=3600,
            sts_endpoint=MTLS_STS_ENDPOINT,
        )


class CloudRunMetadataIdentityClient:
    """Resolves the deployed Cloud Run runtime's own keyless workload identity from metadata."""

    def __init__(self, *, metadata_base: str = GCE_METADATA_BASE, http_client: Any = None) -> None:
        self._metadata_base = metadata_base.rstrip("/")
        self._http_client = http_client

    def acquire_runtime_identity(self) -> TokenExchangeResult:
        import httpx

        headers = {"Metadata-Flavor": "Google"}
        email_url = f"{self._metadata_base}/instance/service-accounts/default/email"
        token_url = f"{self._metadata_base}/instance/service-accounts/default/token"
        try:
            if self._http_client is not None:
                email_resp = self._http_client.get(email_url, headers=headers, timeout=10.0)
                token_resp = self._http_client.get(token_url, headers=headers, timeout=10.0)
            else:
                with httpx.Client(timeout=10.0) as client:
                    email_resp = client.get(email_url, headers=headers)
                    token_resp = client.get(token_url, headers=headers)
            email_resp.raise_for_status()
            token_resp.raise_for_status()
            sa_email = email_resp.text.strip()
            token_data = token_resp.json()
            access_token = token_data["access_token"]
            expires_in = int(token_data.get("expires_in", 0))
        except Exception as exc:
            return TokenExchangeResult(
                ok=False,
                token_kind="none",
                reason="runtime_metadata_unavailable",
                error_detail=str(exc)[:300],
            )

        return TokenExchangeResult(
            ok=True,
            token_kind="cloud_run_metadata",
            access_token=access_token,
            principal=sa_email,
            principal_set=sa_email,
            spiffe_id=None,
            subject_cn=sa_email,
            expires_in=expires_in,
            sts_endpoint=self._metadata_base,
        )


class RealGcsStorageClient:
    """Calls Cloud Storage JSON API (``GET /storage/v1/b/{bucket}/o``) with a Bearer token."""

    def __init__(
        self,
        *,
        api_base: str = "https://storage.googleapis.com",
        http_client: Any = None,
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._http_client = http_client

    def list_objects(
        self,
        *,
        bucket: str,
        access_token: str,
        expected_principal: str | None = None,
    ) -> StorageReadResult:
        import httpx

        url = f"{self._api_base}/storage/v1/b/{bucket}/o"
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            if self._http_client is not None:
                resp = self._http_client.get(url, headers=headers, timeout=20.0)
            else:
                with httpx.Client(timeout=20.0) as client:
                    resp = client.get(url, headers=headers)
        except Exception as exc:
            return StorageReadResult(
                ok=False,
                http_status=0,
                bucket=bucket,
                objects=(),
                audited_principal=expected_principal,
                token_kind="none",
                reason="storage_transport_error",
                detail=str(exc)[:300],
            )

        if resp.status_code == 200:
            payload = resp.json()
            items = tuple(item["name"] for item in payload.get("items", []) if "name" in item)
            return StorageReadResult(
                ok=True,
                http_status=200,
                bucket=bucket,
                objects=items,
                audited_principal=expected_principal,
                token_kind="federated_spiffe",
            )

        return StorageReadResult(
            ok=False,
            http_status=resp.status_code,
            bucket=bucket,
            objects=(),
            audited_principal=expected_principal,
            token_kind="none",
            reason="iam_permission_denied" if resp.status_code == 403 else "storage_error",
            detail=resp.text[:300],
        )


@dataclass
class OfflineSandbox:
    """Self-contained offline environment: kata CA + rogue CA + strict fake STS + fake bucket."""

    clock: Clock
    expected_spiffe_id: str = DEFAULT_EXPECTED_SPIFFE_ID
    wrong_spiffe_id: str = DEFAULT_WRONG_SPIFFE_ID
    bucket_name: str = DEFAULT_BUCKET
    objects: tuple[str, ...] = (DEFAULT_SYNTHETIC_OBJECT,)
    ca: Any = field(init=False)
    rogue_ca: Any = field(init=False)
    sts: FakeMtlsSts = field(init=False)
    storage: FakeStorageBucket = field(init=False)
    good_svid: SvidBundle = field(init=False)
    wrong_spiffe_svid: SvidBundle = field(init=False)
    no_san_svid: SvidBundle = field(init=False)
    untrusted_ca_svid: SvidBundle = field(init=False)

    def __post_init__(self) -> None:
        from .pki import KataCA

        self.ca = KataCA(clock=self.clock)
        self.rogue_ca = KataCA(
            clock=self.clock,
            root_cn="rogue-root-ca",
            intermediate_cn="rogue-intermediate-ca",
        )
        self.sts = FakeMtlsSts(
            trust_store=self.ca.trust_store(),
            expected_spiffe_id=self.expected_spiffe_id,
            clock=self.clock,
        )
        self.storage = FakeStorageBucket(
            bucket_name=self.bucket_name,
            objects=self.objects,
            sts=self.sts,
        )
        self.good_svid = self.ca.issue_svid(
            cn=DEFAULT_AGENT_CN,
            spiffe_id=self.expected_spiffe_id,
            ttl_seconds=3600,
            clock=self.clock,
        )
        self.wrong_spiffe_svid = self.ca.issue_svid(
            cn=DEFAULT_WRONG_AGENT_CN,
            spiffe_id=self.wrong_spiffe_id,
            ttl_seconds=3600,
            clock=self.clock,
        )
        self.no_san_svid = self.ca.issue_svid(
            cn="kata-sai-no-san",
            spiffe_id=None,
            ttl_seconds=3600,
            clock=self.clock,
        )
        self.untrusted_ca_svid = self.rogue_ca.issue_svid(
            cn=DEFAULT_AGENT_CN,
            spiffe_id=self.expected_spiffe_id,
            ttl_seconds=3600,
            clock=self.clock,
        )
