"""Typed domain models and WIF / BigQuery RLS helpers for ``delegated_query``."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import re
from typing import Any, Literal

RunMode = Literal["offline", "local", "cloud"]

DEFAULT_PROJECT_ID = "kata-offline-project"
DEFAULT_PROJECT_NUMBER = "100000000001"
DEFAULT_POOL_ID = "kata-dq"
DEFAULT_PROVIDER_ID = "kata-dq-users"
DEFAULT_DATASET = "kata_delegated_query"
DEFAULT_TABLE = "orders"
DEFAULT_ISSUER = "https://kata.invalid/dq"
DEFAULT_KEY_ID = "kata-dq-es256-1"
DEFAULT_ALLOWED_ACTOR = "kata-delegated-query-agent"
DEFAULT_UNLISTED_ACTOR = "rogue-unlisted-agent"

BROAD_AGENT_PRINCIPAL = "serviceAccount:broad-agent@kata.invalid"
BQ_READONLY_SCOPE = "https://www.googleapis.com/auth/bigquery.readonly"
GRANT_TYPE_TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
TOKEN_TYPE_JWT = "urn:ietf:params:oauth:token-type:jwt"
TOKEN_TYPE_ACCESS = "urn:ietf:params:oauth:token-type:access_token"
STS_TOKEN_URL = "https://sts.googleapis.com/v1/token"

_SUBJECT_EXTRACT_RE = re.compile(r"/subject/(.+)$")


def token_fingerprint(token: str) -> str:
    """Return a non-reversible sha256 fingerprint for safe logging and event records."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


def pool_resource_path(project_number: str, pool_id: str = DEFAULT_POOL_ID) -> str:
    """Return the Workload Identity Pool resource path."""
    return f"projects/{project_number}/locations/global/workloadIdentityPools/{pool_id}"


def provider_audience(
    project_number: str,
    pool_id: str = DEFAULT_POOL_ID,
    provider_id: str = DEFAULT_PROVIDER_ID,
) -> str:
    """Return the WIF OIDC provider audience URI expected by Google STS."""
    return f"//iam.googleapis.com/{pool_resource_path(project_number, pool_id)}/providers/{provider_id}"


def federated_principal(
    project_number: str,
    subject: str,
    pool_id: str = DEFAULT_POOL_ID,
) -> str:
    """Return the BigQuery ``SESSION_USER()`` principal string for a federated subject."""
    return f"principal://iam.googleapis.com/{pool_resource_path(project_number, pool_id)}/subject/{subject}"


def normalize_subject(subject: str) -> str:
    """Apply the BigQuery RLS ``REPLACE`` normalization over a federated subject.

    Matches the verified warehouse row-access filter:
    ``REPLACE(REPLACE(REPLACE(REGEXP_EXTRACT(SESSION_USER(), r'/subject/(.+)$'), '.', '_'), ':', '-'), '/', '_')``
    """
    return subject.replace(".", "_").replace(":", "-").replace("/", "_")


def extract_normalized_owner(session_user: str) -> str | None:
    """Extract and normalize the ``/subject/...`` segment from a federated ``SESSION_USER()``."""
    match = _SUBJECT_EXTRACT_RE.search(session_user)
    if not match:
        return None
    return normalize_subject(match.group(1))


@dataclass(frozen=True)
class OrderRow:
    """Synthetic order row in ``kata_delegated_query.orders``."""

    order_id: str
    owner: str
    item: str
    amount_cents: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "owner": self.owner,
            "item": self.item,
            "amount_cents": self.amount_cents,
            "status": self.status,
        }


# Synthetic orders for three users:
#   - alice & bob have row access policies (kata_dq_rls_alice, kata_dq_rls_bob)
#   - carol has a row in the table but NO row access policy grant (sees 0 rows under RLS)
DEFAULT_ORDERS: tuple[OrderRow, ...] = (
    OrderRow(order_id="ORD-A1", owner="alice", item="Notebook", amount_cents=1400, status="shipped"),
    OrderRow(order_id="ORD-A2", owner="alice", item="USB-C Cable", amount_cents=1900, status="packed"),
    OrderRow(order_id="ORD-B1", owner="bob", item="Mechanical Keyboard", amount_cents=12900, status="shipped"),
    OrderRow(order_id="ORD-B2", owner="bob", item="Monitor Stand", amount_cents=4500, status="processing"),
    OrderRow(order_id="ORD-C1", owner="carol", item="Desk Lamp", amount_cents=3800, status="packed"),
)

DEFAULT_RLS_USERS: tuple[str, ...] = ("alice", "bob")


@dataclass(frozen=True)
class RowAccessPolicy:
    """A BigQuery row access policy on ``orders`` keyed on ``SESSION_USER()``."""

    policy_name: str
    grantee_principal: str

    def matches_caller(self, session_user: str) -> bool:
        """Return True iff ``session_user`` is granted by this policy."""
        return session_user == self.grantee_principal

    def allows_row(self, session_user: str, row: OrderRow) -> bool:
        """Evaluate ``owner = REPLACE(REPLACE(REPLACE(REGEXP_EXTRACT(SESSION_USER(), ...))))``."""
        if not self.matches_caller(session_user):
            return False
        mapped_owner = extract_normalized_owner(session_user)
        return mapped_owner is not None and row.owner == mapped_owner


@dataclass(frozen=True)
class DelegatedQueryConfig:
    """Runtime configuration for offline, local, and cloud modes."""

    mode: RunMode = "offline"
    project_id: str = DEFAULT_PROJECT_ID
    project_number: str = DEFAULT_PROJECT_NUMBER
    pool_id: str = DEFAULT_POOL_ID
    provider_id: str = DEFAULT_PROVIDER_ID
    dataset: str = DEFAULT_DATASET
    table: str = DEFAULT_TABLE
    issuer: str = DEFAULT_ISSUER
    kid: str = DEFAULT_KEY_ID
    allowed_actor: str = DEFAULT_ALLOWED_ACTOR

    @property
    def audience(self) -> str:
        return provider_audience(self.project_number, self.pool_id, self.provider_id)

    @property
    def fq_table(self) -> str:
        return f"{self.project_id}.{self.dataset}.{self.table}"

    def principal_for(self, subject: str) -> str:
        return federated_principal(self.project_number, subject, self.pool_id)

    @classmethod
    def from_env(cls, mode: RunMode | None = None) -> DelegatedQueryConfig:
        raw_mode = (mode or os.environ.get("KATA_MODE", "offline")).strip().lower()
        if raw_mode not in ("offline", "local", "cloud"):
            raise ValueError(f"KATA_MODE must be 'offline', 'local', or 'cloud', not {raw_mode!r}")
        resolved_mode: RunMode = raw_mode  # type: ignore[assignment]
        return cls(
            mode=resolved_mode,
            project_id=os.environ.get("DQ_PROJECT_ID", DEFAULT_PROJECT_ID).strip(),
            project_number=os.environ.get("DQ_PROJECT_NUMBER", DEFAULT_PROJECT_NUMBER).strip(),
            pool_id=os.environ.get("DQ_POOL_ID", DEFAULT_POOL_ID).strip(),
            provider_id=os.environ.get("DQ_PROVIDER_ID", DEFAULT_PROVIDER_ID).strip(),
            dataset=os.environ.get("DQ_DATASET", DEFAULT_DATASET).strip(),
            table=os.environ.get("DQ_TABLE", DEFAULT_TABLE).strip(),
            issuer=os.environ.get("DQ_ISSUER", DEFAULT_ISSUER).strip(),
            kid=os.environ.get("DQ_KEY_ID", DEFAULT_KEY_ID).strip(),
            allowed_actor=os.environ.get("DQ_ALLOWED_ACTOR", DEFAULT_ALLOWED_ACTOR).strip(),
        )


@dataclass(frozen=True)
class QueryTurnRequest:
    """Normalized turn input parsed by ``read_request``."""

    user: str
    actor: str = DEFAULT_ALLOWED_ACTOR
    filter_user: str | None = None
    drop_filter: bool = False
    subject_token: str | None = None
    audience_override: str | None = None
    ttl_seconds: int = 300

    def to_public_dict(self) -> dict[str, Any]:
        """Return token-safe metadata (NEVER includes the raw ``subject_token``)."""
        return {
            "user": self.user,
            "actor": self.actor,
            "filter_user": self.filter_user,
            "drop_filter": self.drop_filter,
            "has_subject_token": bool(self.subject_token),
            "subject_token_fingerprint": (
                token_fingerprint(self.subject_token) if self.subject_token else None
            ),
            "audience_override": self.audience_override,
            "ttl_seconds": self.ttl_seconds,
        }


@dataclass(frozen=True)
class ExchangeResult:
    """Result of the RFC 8693 STS token exchange (raw token never serialized in ``to_public_dict``)."""

    allowed: bool
    status_code: int
    reason: str
    credential_mode: Literal["federated_sts", "broad_service_account", "refused"]
    subject: str
    subject_principal: str
    actor: str
    audience: str
    access_token: str | None = field(default=None, repr=False)
    token_fingerprint: str | None = None
    expires_in: int | None = None
    error_description: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "status_code": self.status_code,
            "reason": self.reason,
            "credential_mode": self.credential_mode,
            "subject": self.subject,
            "subject_principal": self.subject_principal,
            "actor": self.actor,
            "audience": self.audience,
            "token_fingerprint": self.token_fingerprint,
            "expires_in": self.expires_in,
            "error_description": self.error_description,
        }


@dataclass(frozen=True)
class QueryResult:
    """Result of executing the orders query against BigQuery (fake or real)."""

    allowed: bool
    status_code: int
    reason: str
    sql: str
    parameterized: bool
    query_parameters: dict[str, str]
    session_user: str | None
    rows: tuple[dict[str, Any], ...]
    rls_applied: bool
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "status_code": self.status_code,
            "reason": self.reason,
            "sql": self.sql,
            "parameterized": self.parameterized,
            "query_parameters": dict(self.query_parameters),
            "session_user": self.session_user,
            "row_count": len(self.rows),
            "rows": [dict(r) for r in self.rows],
            "rls_applied": self.rls_applied,
            "error_message": self.error_message,
        }
