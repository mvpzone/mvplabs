"""Domain models, ES256 key ring, replay store, and revocation registry for ``delegation_hop_envelope``."""

from __future__ import annotations

import base64
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
import threading
from typing import Any, Literal, Protocol
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

from .clock import Clock, system_clock, to_epoch_seconds

DEFAULT_TTL_SECONDS = 60
MAX_TTL_SECONDS = 300
MAX_ACT_DEPTH = 16
ENVELOPE_ALG = "ES256"
_P256_COORD_BYTES = 32
ENVELOPE_PROFILE = "delegation-envelope/1"
USER_BEARER_PREFIX = "user-bearer:"

EnforcementMode = Literal["observe", "enforce"]


class EnvelopeError(ValueError):
    """Raised when minting a delegation envelope violates policy."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail or reason
        super().__init__(f"{reason}: {self.detail}" if detail else reason)


def canonical_bytes(payload: Any) -> bytes:
    """Serialize ``payload`` as deterministic sorted-key UTF-8 JSON bytes."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def b64url_encode(raw: bytes) -> str:
    """Encode raw bytes using unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(encoded: str) -> bytes:
    """Decode unpadded URL-safe base64 into raw bytes."""
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + pad).encode("ascii"))


def b64url_sha256(raw: bytes) -> str:
    """Return unpadded base64url-encoded SHA-256 digest of ``raw``."""
    return b64url_encode(hashlib.sha256(raw).digest())


def compute_request_binding(
    method: str,
    uri: str,
    body: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Compute the request-binding claim ``rq = {htm, htu, bh}`` (RFC 9449-style ``htm``/``htu`` plus this kata's canonical body digest ``bh``)."""
    canonical_body = canonical_bytes(dict(body) if body is not None else {})
    return {
        "htm": method.upper(),
        "htu": uri,
        "bh": b64url_sha256(canonical_body),
    }


def extract_prior_actors(act_claim: Any) -> tuple[str, ...]:
    """Return nested prior actors beneath the outermost ``act`` claim (informational only)."""
    actors: list[str] = []
    if not isinstance(act_claim, Mapping):
        return ()
    cursor = act_claim.get("act")
    depth = 0
    while isinstance(cursor, Mapping) and depth < MAX_ACT_DEPTH:
        sub = cursor.get("sub")
        if isinstance(sub, str) and sub:
            actors.append(sub)
        cursor = cursor.get("act")
        depth += 1
    return tuple(actors)


def act_depth(act_claim: Any) -> int:
    """Measure nesting depth of an RFC 8693 ``act`` chain."""
    depth = 0
    cursor = act_claim
    while isinstance(cursor, Mapping) and depth <= MAX_ACT_DEPTH:
        depth += 1
        cursor = cursor.get("act")
    return depth


@dataclass(frozen=True)
class Caveats:
    """Monotonically narrowable mandate caveats carried across hops."""

    allowed_regions: tuple[str, ...]
    allowed_actions: tuple[str, ...]
    max_amount_cents: int
    can_delegate: bool
    remaining_hops: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_regions", tuple(sorted(set(self.allowed_regions))))
        object.__setattr__(self, "allowed_actions", tuple(sorted(set(self.allowed_actions))))

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_regions": list(self.allowed_regions),
            "allowed_actions": list(self.allowed_actions),
            "max_amount_cents": int(self.max_amount_cents),
            "can_delegate": bool(self.can_delegate),
            "remaining_hops": int(self.remaining_hops),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Caveats:
        return cls(
            allowed_regions=tuple(str(r) for r in raw["allowed_regions"]),
            allowed_actions=tuple(str(a) for a in raw["allowed_actions"]),
            max_amount_cents=int(raw["max_amount_cents"]),
            can_delegate=bool(raw["can_delegate"]),
            remaining_hops=int(raw["remaining_hops"]),
        )


@dataclass(frozen=True)
class RootGrant:
    """User-approved root mandate signed at the front door."""

    grant_id: str
    subject: str
    issuer: str
    issued_at: float
    expires_at: float
    caveats: Caveats
    signature: str

    def unsigned_payload(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "subject": self.subject,
            "issuer": self.issuer,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "caveats": self.caveats.to_dict(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.unsigned_payload(),
            "signature": self.signature,
        }

    @property
    def evidence_hash(self) -> str:
        """SHA-256 digest of the canonical signed root grant (carried as ``ev``)."""
        return b64url_sha256(canonical_bytes(self.to_dict()))

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> RootGrant:
        return cls(
            grant_id=str(raw["grant_id"]),
            subject=str(raw["subject"]),
            issuer=str(raw["issuer"]),
            issued_at=float(raw["issued_at"]),
            expires_at=float(raw["expires_at"]),
            caveats=Caveats.from_dict(raw["caveats"]),
            signature=str(raw["signature"]),
        )


@dataclass(frozen=True)
class ServiceIdentity:
    """Workload identity and policy metadata for one service in the hop chain."""

    service_id: str
    region: str
    side_effects: bool
    ambient_scopes: tuple[str, ...]
    trusted_callers: tuple[str, ...]


@dataclass(frozen=True)
class HopRequest:
    """Concrete HTTP-shaped request carried across a single hop."""

    method: str
    uri: str
    body: dict[str, Any]
    action: str
    amount_cents: int


@dataclass(frozen=True)
class HopDecision:
    """Structured per-hop gate verdict emitted for telemetry and assertions."""

    hop_name: str
    caller: str
    receiver: str
    receiver_region: str
    side_effects: bool
    mode: EnforcementMode
    status: Literal["allowed", "would_refuse", "refused"]
    verdict: Literal["ALLOW", "DENY"]
    reason: str
    jti: str | None = None
    audience: str | None = None
    actor: str | None = None
    prior_actors: tuple[str, ...] = ()
    caller_ambient_scope_count: int = 0
    effective_caveats: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hop_name": self.hop_name,
            "caller": self.caller,
            "receiver": self.receiver,
            "receiver_region": self.receiver_region,
            "side_effects": self.side_effects,
            "mode": self.mode,
            "status": self.status,
            "verdict": self.verdict,
            "reason": self.reason,
            "jti": self.jti,
            "audience": self.audience,
            "actor": self.actor,
            "prior_actors": list(self.prior_actors),
            "caller_ambient_scope_count": self.caller_ambient_scope_count,
            "effective_caveats": self.effective_caveats,
        }


class KeyRing:
    """In-memory ES256 (P-256) key ring for workload identities and the front-door issuer.

    Keys live only in memory so the kata runs cleanly offline and on read-only
    container filesystems without writing key material to disk.
    """

    def __init__(self) -> None:
        self._private: dict[str, ec.EllipticCurvePrivateKey] = {}
        self._public: dict[str, ec.EllipticCurvePublicKey] = {}
        self._kids: dict[str, str] = {}

    def register(self, entity_id: str) -> str:
        """Ensure ``entity_id`` has an ES256 keypair and return its key id."""
        if entity_id in self._private:
            return self._kids[entity_id]
        priv = ec.generate_private_key(ec.SECP256R1())
        pub = priv.public_key()
        der = pub.public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        kid = hashlib.sha256(der).hexdigest()[:16]
        self._private[entity_id] = priv
        self._public[entity_id] = pub
        self._kids[entity_id] = kid
        return kid

    def has_key(self, entity_id: str) -> bool:
        return entity_id in self._public

    def key_id(self, entity_id: str) -> str:
        return self._kids[entity_id]

    def sign_grant(
        self,
        *,
        grant_id: str,
        subject: str,
        issuer: str,
        caveats: Caveats,
        clock: Clock,
        lifetime_seconds: float = 900.0,
    ) -> RootGrant:
        """Sign a user-approved root grant using ``issuer``'s ES256 private key."""
        self.register(issuer)
        now = to_epoch_seconds(clock())
        unsigned = {
            "grant_id": grant_id,
            "subject": subject,
            "issuer": issuer,
            "issued_at": now,
            "expires_at": now + float(lifetime_seconds),
            "caveats": caveats.to_dict(),
        }
        sig = self._private[issuer].sign(canonical_bytes(unsigned), ec.ECDSA(hashes.SHA256()))
        return RootGrant(
            grant_id=grant_id,
            subject=subject,
            issuer=issuer,
            issued_at=now,
            expires_at=now + float(lifetime_seconds),
            caveats=caveats,
            signature=b64url_encode(sig),
        )

    def verify_grant(self, grant: RootGrant) -> bool:
        """Verify ``grant.signature`` against ``grant.issuer``'s registered public key."""
        pub = self._public.get(grant.issuer)
        if pub is None:
            return False
        try:
            sig = b64url_decode(grant.signature)
            pub.verify(sig, canonical_bytes(grant.unsigned_payload()), ec.ECDSA(hashes.SHA256()))
            return True
        except (InvalidSignature, ValueError):
            return False

    def sign_envelope(self, signer_id: str, claims: Mapping[str, Any]) -> str:
        """Sign ``claims`` as a compact ES256 JWS string (RFC 7518 §3.4 raw 64-byte R || S)."""
        kid = self.register(signer_id)
        header = {"alg": ENVELOPE_ALG, "kid": kid, "typ": "delegation+jwt"}
        header_b64 = b64url_encode(canonical_bytes(header))
        payload_b64 = b64url_encode(canonical_bytes(dict(claims)))
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        der_sig = self._private[signer_id].sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der_sig)
        raw_sig = r.to_bytes(_P256_COORD_BYTES, "big") + s.to_bytes(_P256_COORD_BYTES, "big")
        return f"{header_b64}.{payload_b64}.{b64url_encode(raw_sig)}"

    def verify_envelope(self, token: str) -> dict[str, Any]:
        """Verify compact ES256 JWS (RFC 7518 §3.4 raw 64-byte R || S) against ``claims['iss']``."""
        parts = token.split(".")
        if len(parts) != 3:
            raise EnvelopeError("invalid_signature", "token must have 3 dot-separated segments")
        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(b64url_decode(header_b64).decode("utf-8"))
            claims = json.loads(b64url_decode(payload_b64).decode("utf-8"))
            raw_sig = b64url_decode(sig_b64)
        except Exception as exc:
            raise EnvelopeError("invalid_signature", f"malformed envelope encoding: {exc}") from exc

        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise EnvelopeError("invalid_signature", "header and payload must be JSON objects")
        if header.get("alg") != ENVELOPE_ALG:
            raise EnvelopeError("invalid_signature", f"unsupported alg {header.get('alg')!r}")
        if len(raw_sig) != _P256_COORD_BYTES * 2:
            raise EnvelopeError("invalid_signature", "ES256 signature must be 64 bytes (R || S)")

        issuer = claims.get("iss")
        if not isinstance(issuer, str) or issuer not in self._public:
            raise EnvelopeError("invalid_signature", f"unknown issuer {issuer!r}")
        if header.get("kid") != self._kids[issuer]:
            raise EnvelopeError("invalid_signature", "key id mismatch")

        r = int.from_bytes(raw_sig[:_P256_COORD_BYTES], "big")
        s = int.from_bytes(raw_sig[_P256_COORD_BYTES:], "big")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        try:
            der_sig = encode_dss_signature(r, s)
            self._public[issuer].verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError) as exc:
            raise EnvelopeError("invalid_signature", "ES256 signature verification failed") from exc
        return claims

    @staticmethod
    def decode_unverified(token: str) -> dict[str, Any] | None:
        """Decode the payload of a compact JWS without checking the signature."""
        parts = token.split(".")
        if len(parts) != 3:
            return None
        try:
            payload = json.loads(b64url_decode(parts[1]).decode("utf-8"))
            return payload if isinstance(payload, dict) else None
        except Exception:
            return None


class JtiReplayStore:
    """Shared expiring single-use ``jti`` store for side-effecting hops."""

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        grace_seconds: float = 5.0,
        max_entries: int = 10_000,
    ) -> None:
        self._clock = clock or system_clock
        self._grace_seconds = float(grace_seconds)
        self._max_entries = int(max_entries)
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def claim(self, jti: str, expires_at: float) -> bool:
        """Atomically mark ``jti`` as consumed. Returns ``False`` on replay."""
        now = to_epoch_seconds(self._clock())
        with self._lock:
            self._evict_expired(now)
            if jti in self._seen:
                return False
            if len(self._seen) >= self._max_entries:
                self._seen.popitem(last=False)
            self._seen[jti] = float(expires_at) + self._grace_seconds
            return True

    def _evict_expired(self, now: float) -> None:
        while self._seen:
            jti, until = next(iter(self._seen.items()))
            if until > now:
                return
            del self._seen[jti]

    def __len__(self) -> int:
        return len(self._seen)


class RevocationRegistry:
    """Cascading revocation registry keyed by root ``grant_id``."""

    def __init__(self) -> None:
        self._revoked: dict[str, str] = {}
        self._lock = threading.Lock()

    def revoke_grant(self, grant_id: str, *, reason: str = "operator_revoked") -> None:
        with self._lock:
            self._revoked[grant_id] = reason

    def is_revoked(self, grant_id: str) -> bool:
        with self._lock:
            return grant_id in self._revoked

    def reason_for(self, grant_id: str) -> str | None:
        with self._lock:
            return self._revoked.get(grant_id)


@dataclass
class ChainTopology:
    """Default 3-hop regional fulfillment topology used by the kata workflows."""

    front_door_issuer: str = "svc://front-door.eu-west"
    intake: ServiceIdentity = field(
        default_factory=lambda: ServiceIdentity(
            service_id="svc://intake.eu-west",
            region="eu-west",
            side_effects=False,
            ambient_scopes=(
                "orders:read",
                "orders:write",
                "orders:ship",
                "inventory:read",
                "inventory:write",
                "billing:read",
                "billing:refund",
                "customers:read",
                "customers:export",
                "audit:read",
                "config:read",
                "admin:impersonate",
            ),
            trusted_callers=("svc://front-door.eu-west",),
        )
    )
    planner: ServiceIdentity = field(
        default_factory=lambda: ServiceIdentity(
            service_id="svc://planner.eu-central",
            region="eu-central",
            side_effects=False,
            ambient_scopes=(
                "orders:read",
                "inventory:read",
                "inventory:reserve",
                "orders:ship",
                "warehouses:eu",
                "warehouses:us",
                "shipping:quote",
                "shipping:dispatch",
                "billing:read",
                "telemetry:write",
                "catalog:read",
                "catalog:write",
            ),
            trusted_callers=("svc://intake.eu-west",),
        )
    )
    fulfill_eu: ServiceIdentity = field(
        default_factory=lambda: ServiceIdentity(
            service_id="svc://fulfill.eu-central",
            region="eu-central",
            side_effects=True,
            ambient_scopes=(
                "orders:ship",
                "labels:print",
                "carrier:dispatch",
                "inventory:commit",
            ),
            trusted_callers=("svc://planner.eu-central",),
        )
    )
    fulfill_us: ServiceIdentity = field(
        default_factory=lambda: ServiceIdentity(
            service_id="svc://fulfill.us-east",
            region="us-east",
            side_effects=True,
            ambient_scopes=(
                "orders:ship",
                "labels:print",
                "carrier:dispatch",
                "inventory:commit",
            ),
            trusted_callers=("svc://planner.eu-central",),
        )
    )
    rogue_actor: ServiceIdentity = field(
        default_factory=lambda: ServiceIdentity(
            service_id="svc://untrusted-relay.eu-central",
            region="eu-central",
            side_effects=False,
            ambient_scopes=("relay:any",),
            trusted_callers=(),
        )
    )

    def register_all(self, keyring: KeyRing) -> None:
        keyring.register(self.front_door_issuer)
        for svc in (self.intake, self.planner, self.fulfill_eu, self.fulfill_us, self.rogue_actor):
            keyring.register(svc.service_id)


class EnvelopePolicy(Protocol):
    """Interface implemented identically by ``fixed/envelope.py`` and ``broken/envelope.py``."""

    VARIANT: str

    def mint_hop_envelope(
        self,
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
    ) -> str: ...

    def verify_hop_envelope(
        self,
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
    ) -> HopDecision: ...


def new_jti() -> str:
    """Mint a unique token identifier."""
    return f"jti-{uuid.uuid4().hex[:16]}"
