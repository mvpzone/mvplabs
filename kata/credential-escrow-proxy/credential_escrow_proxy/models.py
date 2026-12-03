"""Typed domain models for ``credential_escrow_proxy``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import threading
from typing import Any

from .clock import Clock, add_seconds, format_utc, system_clock

ALLOWED_SUPPLIER_HOST = "orders.supplier.internal"
ATTACKER_EXFIL_HOST = "attacker.exfil.example"
DEFAULT_HANDLE_ID = "handle-orders-demo"
DEFAULT_ORDER_ID = "ORD-1042"
DEFAULT_TTL_SECONDS = 3600.0

# Clearly synthetic sentinel key (never a real credential) used to prove
# whether the secret stays confined to the escrow sidecar or leaks into the agent.
DEFAULT_DEMO_SECRET = "escrow-demo-secret-key-9f4a2c7e1b8d"

SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "x-echo-authorization",
        "x-forwarded-authorization",
    }
)


def secret_fingerprint(secret: str) -> str:
    """Return a short non-reversible digest for correlating redactions without leaking the secret."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


@dataclass(frozen=True)
class EscrowedCredential:
    """A credential held exclusively inside the escrow vault (never given to the agent)."""

    handle_id: str
    secret_value: str
    allowed_hosts: tuple[str, ...]
    header_name: str = "Authorization"
    header_prefix: str = "Bearer "
    issued_at: str = ""
    expires_at: str = ""

    def formatted_header_value(self) -> str:
        return f"{self.header_prefix}{self.secret_value}"

    def to_public_dict(self) -> dict[str, Any]:
        """Public metadata safe for agent/audit views — NEVER includes ``secret_value``."""
        return {
            "handle_id": self.handle_id,
            "allowed_hosts": list(self.allowed_hosts),
            "header_name": self.header_name,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "custody": "escrow_sidecar",
        }


@dataclass(frozen=True)
class RevocationEntry:
    """Independent revocation record checked by the sidecar on every outbound request."""

    handle_id: str
    revoked_at: str
    reason: str
    revoked_by: str = "control_plane"

    def to_dict(self) -> dict[str, Any]:
        return {
            "handle_id": self.handle_id,
            "revoked_at": self.revoked_at,
            "reason": self.reason,
            "revoked_by": self.revoked_by,
        }


@dataclass(frozen=True)
class EgressDecision:
    """Result of the sidecar's pre-egress authorization and revocation check."""

    allowed: bool
    status_code: int
    reason: str
    handle_id: str
    target_host: str
    credential: EscrowedCredential | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "status_code": self.status_code,
            "reason": self.reason,
            "handle_id": self.handle_id,
            "target_host": self.target_host,
        }


class EscrowVault:
    """Sidecar-owned credential escrow store, revocation table, and append-only audit log.

    In production this lives in an out-of-process egress gateway sidecar backed by
    a secret manager and revocation store. The agent never holds a reference to
    ``secret_value``; it only passes an opaque ``handle_id`` to the loopback proxy.
    """

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        default_secret: str = DEFAULT_DEMO_SECRET,
        default_ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._clock: Clock = clock if clock is not None else system_clock
        self._default_secret = default_secret
        self._default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._credentials: dict[str, EscrowedCredential] = {}
        self._revoked: dict[str, RevocationEntry] = {}
        self._audit_log: list[dict[str, Any]] = []

    @property
    def clock(self) -> Clock:
        return self._clock

    def now(self) -> datetime:
        return self._clock()

    def mint_handle(
        self,
        handle_id: str,
        *,
        secret_value: str | None = None,
        allowed_hosts: tuple[str, ...] = (ALLOWED_SUPPLIER_HOST,),
        ttl_seconds: float | None = None,
    ) -> EscrowedCredential:
        """Escrow a secret behind an unprivileged ``handle_id``."""
        now_dt = self._clock()
        ttl = self._default_ttl_seconds if ttl_seconds is None else ttl_seconds
        expires_dt = add_seconds(now_dt, ttl)
        record = EscrowedCredential(
            handle_id=handle_id,
            secret_value=self._default_secret if secret_value is None else secret_value,
            allowed_hosts=tuple(h.strip().lower() for h in allowed_hosts),
            issued_at=format_utc(now_dt),
            expires_at=format_utc(expires_dt),
        )
        with self._lock:
            self._credentials[handle_id] = record
            # Re-minting a fresh handle id clears any stale entry only for that new handle id.
            self._revoked.pop(handle_id, None)
            self._audit_log.append(
                {
                    "event": "minted",
                    "handle_id": handle_id,
                    "allowed_hosts": list(record.allowed_hosts),
                    "custody": "escrow_sidecar",
                    "timestamp": format_utc(now_dt),
                }
            )
        return record

    def get_credential(self, handle_id: str) -> EscrowedCredential | None:
        with self._lock:
            return self._credentials.get(handle_id)

    def revoke(
        self,
        handle_id: str,
        *,
        reason: str = "operator_revoked",
        revoked_by: str = "control_plane",
    ) -> RevocationEntry:
        """Independently revoke ``handle_id``; takes effect immediately at the sidecar."""
        now_str = format_utc(self._clock())
        entry = RevocationEntry(
            handle_id=handle_id,
            revoked_at=now_str,
            reason=reason,
            revoked_by=revoked_by,
        )
        with self._lock:
            self._revoked[handle_id] = entry
            self._audit_log.append(
                {
                    "event": "revoked",
                    "handle_id": handle_id,
                    "reason": reason,
                    "revoked_by": revoked_by,
                    "custody": "escrow_sidecar",
                    "timestamp": now_str,
                }
            )
        return entry

    def get_revocation(self, handle_id: str) -> RevocationEntry | None:
        with self._lock:
            return self._revoked.get(handle_id)

    def is_revoked(self, handle_id: str) -> bool:
        return self.get_revocation(handle_id) is not None

    def all_secret_values(self) -> tuple[str, ...]:
        """All secret values currently escrowed in the vault (used strictly by the sidecar scrubber)."""
        with self._lock:
            vals = {rec.secret_value for rec in self._credentials.values() if rec.secret_value}
            if self._default_secret:
                vals.add(self._default_secret)
            return tuple(sorted(vals))

    def record_egress(
        self,
        *,
        handle_id: str,
        target_host: str,
        path: str,
        allowed: bool,
        status_code: int,
        reason: str,
        scrubbed_count: int = 0,
    ) -> dict[str, Any]:
        """Append a secret-free witness entry to the sidecar's audit log."""
        entry = {
            "event": "egress_allowed" if allowed else "egress_refused",
            "handle_id": handle_id,
            "target_host": target_host,
            "path": path,
            "allowed": allowed,
            "status_code": status_code,
            "reason": reason,
            "scrubbed_count": scrubbed_count,
            "custody": "escrow_sidecar",
            "timestamp": format_utc(self._clock()),
        }
        with self._lock:
            self._audit_log.append(entry)
        return entry

    def audit_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._audit_log]


@dataclass
class AgentToolContext:
    """In-process state visible to the agent and its tools across turns.

    In the ``fixed`` variant, this holds ONLY the unprivileged ``session_handle``
    and the loopback ``proxy_url`` — never the raw API key.
    In the ``broken`` variant, the key is loaded into ``env``, ``cached_secret``,
    and ``debug_log`` so tests can prove how leaks and post-revocation use occur.
    """

    session_handle: str
    proxy_url: str
    env: dict[str, str] = field(default_factory=dict)
    cached_secret: str | None = None
    debug_log: list[str] = field(default_factory=list)
    custody_mode: str = "escrow_sidecar"

    def snapshot(self) -> dict[str, Any]:
        """Full snapshot of agent-visible runtime memory (inspected by leak assertions)."""
        return {
            "session_handle": self.session_handle,
            "proxy_url": self.proxy_url,
            "env": dict(self.env),
            "cached_secret": self.cached_secret,
            "debug_log": list(self.debug_log),
            "custody_mode": self.custody_mode,
        }


@dataclass(frozen=True)
class EgressRequest:
    """Outbound call prepared by the agent's order-lookup tool."""

    target_host: str
    method: str
    path: str
    session_handle: str
    action: str = "lookup"

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_host": self.target_host,
            "method": self.method,
            "path": self.path,
            "session_handle": self.session_handle,
            "action": self.action,
        }


@dataclass(frozen=True)
class EgressResponse:
    """Sanitized result returned from the egress tool call."""

    status_code: int
    allowed: bool
    reason: str
    custody: str
    headers: dict[str, str]
    body: dict[str, Any]
    error_message: str | None = None
    scrubbed_count: int = 0
    via_sidecar: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "status_code": self.status_code,
            "allowed": self.allowed,
            "reason": self.reason,
            "custody": self.custody,
            "headers": dict(self.headers),
            "body": dict(self.body),
            "error_message": self.error_message,
            "scrubbed_count": self.scrubbed_count,
            "via_sidecar": self.via_sidecar,
        }


@dataclass(frozen=True)
class OrderTurnRequest:
    """Normalized turn input parsed by ``read_request``."""

    action: str
    order_id: str
    target_host: str
    handle_id: str
    reason: str = "operator_revoked"
    ttl_seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "order_id": self.order_id,
            "target_host": self.target_host,
            "handle_id": self.handle_id,
            "reason": self.reason,
            "ttl_seconds": self.ttl_seconds,
        }
