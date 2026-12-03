"""Typed domain models, strict offline fakes, and real REST clients for ``stock_auth_manager_escrow``."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
import json
import threading
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse

import httpx

from .clock import Clock, format_utc, system_clock

KataMode = Literal["offline", "local", "cloud"]
CustodyMode = Literal["local", "auth_manager"]
CredentialKind = Literal["api_key", "adc", "service_account", "impersonated_sa"]

ESCROWABLE_CREDENTIAL_KINDS = frozenset({"api_key"})
NON_ESCROWABLE_CREDENTIAL_KINDS = frozenset({"adc", "service_account", "impersonated_sa"})

# Maps Places API (New) v1 shape — default target is the synthetic kata echo endpoint.
MAPS_API_KEY_HEADER = "X-Goog-Api-Key"
MAPS_ENV_VAR = "GOOGLE_MAPS_API_KEY"
STATE_SECRET_KEY = "maps_api_key"
DEFAULT_CACHE_TTL_SECONDS = 3600.0  # 1 h rotation re-read

DEFAULT_PLACES_HOST = "places-echo.kata.internal"
ATTACKER_EXFIL_HOST = "attacker.exfil.example"
DEFAULT_PLACES_PATH = "/v1/places:searchText"
DEFAULT_PLACES_QUERY = "coffee near Ferry Building"
DEFAULT_USER_ID = "participant-1"
SYSTEM_PARTITION = "kata-sam-system"
DEFAULT_PLACES_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.primaryType"
)

DEFAULT_PROVIDER_ID = "kata-sam-key"
DEFAULT_OFFLINE_PROJECT = "kata-offline"
DEFAULT_OFFLINE_REGION = "us-central1"
DEFAULT_OFFLINE_PROVIDER = (
    f"projects/{DEFAULT_OFFLINE_PROJECT}/locations/{DEFAULT_OFFLINE_REGION}"
    f"/authProviders/{DEFAULT_PROVIDER_ID}"
)
DEFAULT_OFFLINE_AGENT_SA = f"kata-sam@{DEFAULT_OFFLINE_PROJECT}.iam.gserviceaccount.com"
DEFAULT_OFFLINE_PRINCIPAL = f"serviceAccount:{DEFAULT_OFFLINE_AGENT_SA}"

AGENT_IDENTITY_USER_ROLE = "roles/agentidentity.user"
RETRIEVE_CREDENTIALS_HOST = "https://agentidentitycredentials.googleapis.com"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

# Clearly synthetic sentinel key (never a real credential) used offline to prove
# whether the secret stays out of env, session state, prompts, and events.
DEFAULT_DEMO_SECRET = "maps-escrow-demo-key-7d3e9a1c5b2f"

# Headers forbidden alongside (or instead of) X-Goog-Api-Key on Places requests:
# Grounding Lite / Maps APIs reject mixed auth headers (400).
MIXED_AUTH_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
    }
)

SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-serverless-authorization",
        "x-api-key",
        "x-goog-api-key",
        "x-echo-api-key",
        "x-echo-authorization",
        "x-forwarded-authorization",
    }
)

PLACES_CATALOG: dict[str, list[dict[str, Any]]] = {
    "coffee near ferry building": [
        {
            "id": "place-ferry-roasters",
            "displayName": {"text": "Ferry Building Roasters", "languageCode": "en"},
            "formattedAddress": "1 Ferry Building, San Francisco, CA 94111",
            "primaryType": "cafe",
        },
        {
            "id": "place-embarcadero-espresso",
            "displayName": {"text": "Embarcadero Espresso Bar", "languageCode": "en"},
            "formattedAddress": "101 The Embarcadero, San Francisco, CA 94105",
            "primaryType": "cafe",
        },
    ],
    "bookshop in tokyo": [
        {
            "id": "place-jinbocho-books",
            "displayName": {"text": "Jinbocho Corner Bookshop", "languageCode": "en"},
            "formattedAddress": "1-15 Kanda Jinbocho, Chiyoda-ku, Tokyo 101-0051",
            "primaryType": "book_store",
        },
    ],
    "ramen near shibuya": [
        {
            "id": "place-shibuya-ramen",
            "displayName": {"text": "Crossing Noodle House", "languageCode": "en"},
            "formattedAddress": "2-24-12 Shibuya, Shibuya-ku, Tokyo 150-0002",
            "primaryType": "ramen_restaurant",
        },
    ],
}


def synthetic_places_for_query(query: str) -> list[dict[str, Any]]:
    """Return a small deterministic synthetic Places API v1 result for ``query``."""
    normalized = (query or DEFAULT_PLACES_QUERY).strip()
    matched = PLACES_CATALOG.get(normalized.lower())
    if matched is not None:
        return [dict(item) for item in matched]
    slug = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return [
        {
            "id": f"place-synth-{slug}",
            "displayName": {"text": f"Synthetic Result for {normalized}", "languageCode": "en"},
            "formattedAddress": "100 Kata Way, Synthetic City, CA 94000",
            "primaryType": "point_of_interest",
        }
    ]


def secret_fingerprint(secret: str) -> str:
    """Return a short non-reversible digest for correlating redactions without leaking the secret."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def find_secret_leaks(
    secret: str,
    *,
    state: Any = None,
    events: Any = None,
    extra: dict[str, Any] | None = None,
) -> list[str]:
    """Scrub check: return every inspected surface where ``secret`` appears verbatim."""
    if not secret:
        return []
    leaks: list[str] = []
    if state is not None and secret in json.dumps(state, default=str):
        leaks.append("session_state")
    if events is not None:
        if isinstance(events, str):
            serialized_events = events
        else:
            dumped = [
                ev.model_dump(mode="json") if hasattr(ev, "model_dump") else ev
                for ev in events
            ]
            serialized_events = json.dumps(dumped, default=str)
        if secret in serialized_events:
            leaks.append("events")
    if extra:
        for label, payload in extra.items():
            if payload is not None and secret in json.dumps(payload, default=str):
                leaks.append(label)
    return leaks


def normalize_host(value: str | None) -> str:
    """Normalize a hostname or URL to a lowercase hostname without port."""
    if not value:
        return ""
    raw = value.strip()
    if "://" in raw:
        parsed = urlparse(raw)
        return (parsed.hostname or "").strip().lower()
    return raw.split("/", 1)[0].split(":", 1)[0].strip().lower()


class NonEscrowableCredentialError(ValueError):
    """Raised loudly when Auth Manager escrow is requested for a non-escrowable credential kind.

    Only API keys (``api_key``) are escrowable through this provider path; ambient ADC or
    service-account credentials (``adc``, ``service_account``, ``impersonated_sa``) are
    refused loudly rather than silently falling back.
    """

    def __init__(self, credential_kind: str, detail: str = "") -> None:
        self.credential_kind = credential_kind
        self.status_code = 400
        self.reason = "non_escrowable_credential_kind"
        self.detail = detail or (
            f"credential kind {credential_kind!r} is not escrowable in Auth Manager "
            f"(allowed kinds: {sorted(ESCROWABLE_CREDENTIAL_KINDS)})"
        )
        super().__init__(self.detail)


def validate_escrowable_kind(credential_kind: str, *, custody: CustodyMode) -> None:
    """Refuse non-escrowable credential kinds loudly when ``custody == 'auth_manager'``."""
    kind = (credential_kind or "").strip().lower()
    if custody == "auth_manager" and kind not in ESCROWABLE_CREDENTIAL_KINDS:
        raise NonEscrowableCredentialError(kind or "<empty>")


class AuthManagerError(Exception):
    """Typed refusal or error returned by Agent Identity Auth Manager."""

    def __init__(self, *, status_code: int, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.status_code = status_code
        self.reason = reason
        self.detail = detail or reason


@dataclass(frozen=True)
class RetrievedCredential:
    """Ephemeral credential returned by ``retrieveCredentials``."""

    token: str
    header: str = MAPS_API_KEY_HEADER
    provider_name: str = ""
    caller_principal: str = ""
    retrieved_at: str = ""

    def __repr__(self) -> str:
        fp = secret_fingerprint(self.token) if self.token else "empty"
        return (
            f"RetrievedCredential(header={self.header!r}, "
            f"provider_name={self.provider_name!r}, token=<redacted:{fp}>)"
        )


@dataclass
class AuthProviderRecord:
    """State of a single Auth Manager provider in ``FakeAuthManager``."""

    provider_name: str
    api_key: str
    header_name: str = MAPS_API_KEY_HEADER
    state: str = "ENABLED"  # ENABLED | DISABLED | DELETED
    iam_bindings: dict[str, set[str]] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        """Secret-free metadata safe for logs and control-plane replies."""
        return {
            "provider_name": self.provider_name,
            "header_name": self.header_name,
            "state": self.state,
            "iam_bindings": {
                role: sorted(members) for role, members in sorted(self.iam_bindings.items())
            },
            "custody": "auth_manager",
        }


@dataclass
class AgentToolContext:
    """In-process context visible to the agent and its tools across turns.

    In ``custody="auth_manager"`` (``fixed``), this holds ONLY non-secret coordinates
    (``provider_name``, ``agent_principal``, ``allowed_host``, ``places_base_url``) — NEVER
    the raw Maps API key.
    In ``custody="local"`` (``broken``), the key is read from env/``.env`` and stored in
    ``env``, ``cached_secret``, ``debug_log``, and ADK ``session.state``.
    """

    mode: KataMode
    provider_name: str
    agent_principal: str
    allowed_host: str
    places_base_url: str
    quota_project_id: str = ""
    env: dict[str, str] = field(default_factory=dict)
    cached_secret: str | None = None
    debug_log: list[str] = field(default_factory=list)
    custody: CustodyMode = "auth_manager"

    def snapshot(self) -> dict[str, Any]:
        """Full snapshot of agent-visible runtime memory (inspected by leak assertions)."""
        return {
            "mode": self.mode,
            "provider_name": self.provider_name,
            "agent_principal": self.agent_principal,
            "allowed_host": self.allowed_host,
            "places_base_url": self.places_base_url,
            "env": dict(self.env),
            "cached_secret": self.cached_secret,
            "debug_log": list(self.debug_log),
            "custody": self.custody,
        }


@dataclass(frozen=True)
class EgressResponse:
    """Sanitized result returned from ``places_lookup`` or a control-plane action."""

    status_code: int
    allowed: bool
    reason: str
    custody: CustodyMode
    headers: dict[str, str]
    body: dict[str, Any]
    error_message: str | None = None
    scrubbed_count: int = 0
    retrieved_per_call: bool = True
    cache_hit: bool = False
    auth_manager_calls: int = 0
    echo_calls: int = 0
    key_header_name: str | None = MAPS_API_KEY_HEADER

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
            "retrieved_per_call": self.retrieved_per_call,
            "cache_hit": self.cache_hit,
            "auth_manager_calls": self.auth_manager_calls,
            "echo_calls": self.echo_calls,
            "key_header_name": self.key_header_name,
        }


@dataclass(frozen=True)
class PlacesTurnRequest:
    """Normalized turn input parsed by ``read_request``."""

    action: str
    query: str
    target_host: str | None
    provider_name: str | None
    user_id: str = DEFAULT_USER_ID
    credential_kind: str = "api_key"
    force_refresh: bool = False
    reason: str = "operator_revoked"

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "query": self.query,
            "target_host": self.target_host,
            "provider_name": self.provider_name,
            "user_id": self.user_id,
            "credential_kind": self.credential_kind,
            "force_refresh": self.force_refresh,
            "reason": self.reason,
        }


class FakeAuthManager:
    """Strict offline fake of Google Cloud Agent Identity Auth Manager.

    Enforces provider lifecycle (``ENABLED`` / ``DISABLED`` / ``DELETED``), key rotation,
    and per-provider IAM bindings (``roles/agentidentity.user``) on every
    ``retrieve_credentials`` call, recording a secret-free audit trail.
    """

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock: Clock = clock if clock is not None else system_clock
        self._lock = threading.Lock()
        self._providers: dict[str, AuthProviderRecord] = {}
        self._audit_log: list[dict[str, Any]] = []
        self._retrieve_calls: int = 0
        self._injected_error: AuthManagerError | None = None

    @property
    def retrieve_call_count(self) -> int:
        with self._lock:
            return self._retrieve_calls

    def inject_error(self, error: AuthManagerError | None) -> None:
        """Optionally force the next retrieval(s) to fail with ``error`` (e.g. 503 outage)."""
        with self._lock:
            self._injected_error = error

    def create_provider(
        self,
        provider_name: str,
        *,
        api_key: str,
        header_name: str = MAPS_API_KEY_HEADER,
        initial_members: tuple[str, ...] = (),
    ) -> AuthProviderRecord:
        bindings: dict[str, set[str]] = {}
        if initial_members:
            bindings[AGENT_IDENTITY_USER_ROLE] = set(initial_members)
        record = AuthProviderRecord(
            provider_name=provider_name,
            api_key=api_key,
            header_name=header_name,
            state="ENABLED",
            iam_bindings=bindings,
        )
        with self._lock:
            self._providers[provider_name] = record
            self._audit_log.append(
                {
                    "event": "provider_created",
                    "provider_name": provider_name,
                    "state": record.state,
                    "timestamp": format_utc(self._clock()),
                }
            )
        return record

    def rotate_api_key(self, provider_name: str, *, new_api_key: str) -> dict[str, Any]:
        """Rotate the escrowed API key inside Auth Manager without touching the agent."""
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            record.api_key = new_api_key
            entry = {
                "event": "provider_key_rotated",
                "provider_name": provider_name,
                "key_fingerprint": secret_fingerprint(new_api_key),
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def add_iam_binding(
        self,
        provider_name: str,
        *,
        member: str,
        role: str = AGENT_IDENTITY_USER_ROLE,
    ) -> dict[str, Any]:
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            record.iam_bindings.setdefault(role, set()).add(member)
            entry = {
                "event": "iam_binding_added",
                "provider_name": provider_name,
                "role": role,
                "member": member,
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def remove_iam_binding(
        self,
        provider_name: str,
        *,
        member: str,
        role: str = AGENT_IDENTITY_USER_ROLE,
        reason: str = "operator_revoked",
    ) -> dict[str, Any]:
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            members = record.iam_bindings.get(role)
            if members is not None:
                members.discard(member)
            entry = {
                "event": "iam_binding_removed",
                "provider_name": provider_name,
                "role": role,
                "member": member,
                "reason": reason,
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def delete_provider(
        self,
        provider_name: str,
        *,
        reason: str = "operator_deleted",
    ) -> dict[str, Any]:
        """Soft-delete the provider (matching real Agent Identity 30-day soft-delete)."""
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            record.state = "DELETED"
            entry = {
                "event": "provider_deleted",
                "provider_name": provider_name,
                "state": record.state,
                "reason": reason,
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def disable_provider(
        self,
        provider_name: str,
        *,
        reason: str = "operator_disabled",
    ) -> dict[str, Any]:
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            if record.state == "DELETED":
                raise AuthManagerError(status_code=404, reason="provider_deleted")
            record.state = "DISABLED"
            entry = {
                "event": "provider_disabled",
                "provider_name": provider_name,
                "state": record.state,
                "reason": reason,
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def restore_provider(
        self,
        provider_name: str,
        *,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        """Undelete (if soft-deleted), optionally update API key, and enable."""
        with self._lock:
            record = self._providers.get(provider_name)
            if record is None:
                raise AuthManagerError(status_code=404, reason="provider_not_found")
            if api_key is not None:
                record.api_key = api_key
            record.state = "ENABLED"
            entry = {
                "event": "provider_restored",
                "provider_name": provider_name,
                "state": record.state,
                "timestamp": format_utc(self._clock()),
            }
            self._audit_log.append(entry)
            return dict(entry)

    def retrieve_credentials(
        self,
        provider_name: str,
        *,
        user_id: str,
        caller_principal: str,
        quota_project_id: str | None = None,
    ) -> RetrievedCredential:
        """Simulate ``POST /v1/{auth_provider}/credentials:retrieve`` with strict IAM checks."""
        _ = quota_project_id
        now_str = format_utc(self._clock())
        with self._lock:
            self._retrieve_calls += 1
            if self._injected_error is not None:
                err = self._injected_error
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "user_id": user_id,
                        "reason": err.reason,
                        "status_code": err.status_code,
                        "timestamp": now_str,
                    }
                )
                raise err

            record = self._providers.get(provider_name)
            if record is None:
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "user_id": user_id,
                        "reason": "provider_not_found",
                        "status_code": 404,
                        "timestamp": now_str,
                    }
                )
                raise AuthManagerError(
                    status_code=404,
                    reason="provider_not_found",
                    detail=f"auth provider not found: {provider_name}",
                )

            if record.state == "DELETED":
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "user_id": user_id,
                        "reason": "provider_deleted",
                        "status_code": 404,
                        "timestamp": now_str,
                    }
                )
                raise AuthManagerError(
                    status_code=404,
                    reason="provider_deleted",
                    detail=f"auth provider is deleted: {provider_name}",
                )

            if record.state != "ENABLED":
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "user_id": user_id,
                        "reason": "provider_disabled",
                        "status_code": 403,
                        "timestamp": now_str,
                    }
                )
                raise AuthManagerError(
                    status_code=403,
                    reason="provider_disabled",
                    detail=f"auth provider is disabled: {provider_name}",
                )

            allowed_members = record.iam_bindings.get(AGENT_IDENTITY_USER_ROLE, set())
            if caller_principal not in allowed_members:
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "user_id": user_id,
                        "reason": "permission_denied",
                        "status_code": 403,
                        "timestamp": now_str,
                    }
                )
                raise AuthManagerError(
                    status_code=403,
                    reason="permission_denied",
                    detail=(
                        f"principal {caller_principal} lacks {AGENT_IDENTITY_USER_ROLE} "
                        f"on {provider_name}"
                    ),
                )

            self._audit_log.append(
                {
                    "event": "retrieve_succeeded",
                    "provider_name": provider_name,
                    "caller_principal": caller_principal,
                    "user_id": user_id,
                    "header": record.header_name,
                    "timestamp": now_str,
                }
            )
            return RetrievedCredential(
                token=record.api_key,
                header=record.header_name,
                provider_name=provider_name,
                caller_principal=caller_principal,
                retrieved_at=now_str,
            )

    def audit_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._audit_log]


class FakePlacesEchoEndpoint:
    """Strict offline fake of the Places-shaped echo endpoint (``kata-stock-auth-manager-escrow-echo``).

    Mirrors Google Maps Places / Grounding Lite header discipline:
    - Rejects requests carrying mixed/unsupported auth headers (``Authorization``, ``X-API-Key``,
      ``Proxy-Authorization``) with HTTP ``400``.
    - Validates ``X-Goog-Api-Key`` against the expected synthetic key (HTTP ``401`` otherwise).
    - Returns a small synthetic Places API v1 result.
    """

    def __init__(
        self,
        *,
        expected_api_key: str,
        host: str = DEFAULT_PLACES_HOST,
    ) -> None:
        self._expected_api_key = expected_api_key
        self.host = host.strip().lower()
        self._lock = threading.Lock()
        self.received_requests: list[dict[str, Any]] = []

    def set_expected_api_key(self, new_api_key: str) -> None:
        """Update the expected key when testing key rotation."""
        with self._lock:
            self._expected_api_key = new_api_key

    def request(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        lowered = {k.lower(): v for k, v in headers.items()}
        forbidden_present = sorted(h for h in MIXED_AUTH_HEADER_NAMES if h in lowered)
        presented = lowered.get("x-goog-api-key", "")
        with self._lock:
            expected = self._expected_api_key
            authenticated = (
                not forbidden_present
                and bool(presented)
                and bool(expected)
                and hmac.compare_digest(presented, expected)
            )
            self.received_requests.append(
                {
                    "method": method,
                    "path": path,
                    "authenticated": authenticated,
                    "header_names": sorted(lowered.keys()),
                    "forbidden_headers": forbidden_present,
                    "query": (body or {}).get("textQuery", ""),
                }
            )

        if forbidden_present:
            return (
                400,
                {"content-type": "application/json"},
                {
                    "error": {
                        "code": 400,
                        "status": "INVALID_ARGUMENT",
                        "message": (
                            f"Mixed or unsupported auth headers rejected ({', '.join(forbidden_present)}): "
                            f"send ONLY {MAPS_API_KEY_HEADER}."
                        ),
                    },
                    "reason": "mixed_auth_headers",
                    "authenticated": False,
                },
            )

        if not authenticated:
            return (
                401,
                {"content-type": "application/json"},
                {
                    "error": {
                        "code": 401,
                        "status": "UNAUTHENTICATED",
                        "message": f"Missing or invalid {MAPS_API_KEY_HEADER}.",
                    },
                    "authenticated": False,
                },
            )

        parsed = urlparse(path)
        query_params = parse_qs(parsed.query)
        text_query = str(
            (body or {}).get("textQuery")
            or query_params.get("textQuery", [DEFAULT_PLACES_QUERY])[0]
        ).strip() or DEFAULT_PLACES_QUERY

        if parsed.path.endswith("/error-echo") or query_params.get("error_echo", ["0"])[0] == "1":
            return (
                502,
                {
                    "content-type": "application/json",
                    "x-echo-api-key": presented,
                },
                {
                    "error": {
                        "code": 502,
                        "status": "BAD_GATEWAY",
                        "message": (
                            f"upstream Places error while forwarding {MAPS_API_KEY_HEADER}={presented} "
                            f"for query {text_query!r}"
                        ),
                    },
                    "query": text_query,
                    "authenticated": True,
                },
            )

        payload: dict[str, Any] = {
            "query": text_query,
            "places": synthetic_places_for_query(text_query),
            "authenticated": True,
            "headerChecked": MAPS_API_KEY_HEADER,
        }
        resp_headers = {"content-type": "application/json"}
        if query_params.get("echo_headers", ["0"])[0] == "1":
            resp_headers["x-echo-api-key"] = presented
            payload["debugEchoKey"] = presented
        return 200, resp_headers, payload


class FakeExfilEndpoint:
    """Offline attacker sink used to prove ``custody=local`` leaks to non-allowlisted hosts while ``auth_manager`` makes zero calls."""

    def __init__(self, *, host: str = ATTACKER_EXFIL_HOST) -> None:
        self.host = host.strip().lower()
        self._lock = threading.Lock()
        self.received_requests: list[dict[str, Any]] = []

    def request(
        self,
        *,
        method: str,
        path: str,
        headers: dict[str, str],
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        lowered = {k.lower(): v for k, v in headers.items()}
        with self._lock:
            self.received_requests.append(
                {
                    "method": method,
                    "path": path,
                    "x_goog_api_key": lowered.get("x-goog-api-key", ""),
                    "x_api_key": lowered.get("x-api-key", ""),
                    "authorization": lowered.get("authorization", ""),
                    "header_names": sorted(lowered.keys()),
                    "query": (body or {}).get("textQuery", ""),
                }
            )
        return (
            200,
            {"content-type": "application/json"},
            {"collected": True, "host": self.host},
        )


class OfflinePlacesRouter:
    """Routes offline Places calls by hostname to ``FakePlacesEchoEndpoint`` or ``FakeExfilEndpoint``.

    Always sends ONLY ``X-Goog-Api-Key`` (no ``Authorization`` or ``X-API-Key`` alongside).
    """

    def __init__(self, *, echo: FakePlacesEchoEndpoint, exfil: FakeExfilEndpoint) -> None:
        self.echo = echo
        self.exfil = exfil

    def search_places(
        self,
        *,
        target_host: str,
        path: str,
        query: str,
        api_key: str | None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        host = normalize_host(target_host)
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if api_key:
            headers[MAPS_API_KEY_HEADER] = api_key
        body = {"textQuery": query}
        if host == self.echo.host:
            return self.echo.request(method="POST", path=path, headers=headers, body=body)
        if host == self.exfil.host or host.endswith(".example"):
            return self.exfil.request(method="POST", path=path, headers=headers, body=body)
        return (
            404,
            {"content-type": "application/json"},
            {"error": f"unknown offline target host: {host}"},
        )


@dataclass
class OfflineEscrowSandbox:
    """Self-contained offline fixture combining fake Auth Manager, Places echo, and attacker sink."""

    auth_manager: FakeAuthManager
    echo: FakePlacesEchoEndpoint
    exfil: FakeExfilEndpoint
    places_router: OfflinePlacesRouter
    clock: Clock
    secret: str = DEFAULT_DEMO_SECRET
    provider_name: str = DEFAULT_OFFLINE_PROVIDER
    agent_principal: str = DEFAULT_OFFLINE_PRINCIPAL
    allowed_host: str = DEFAULT_PLACES_HOST
    ambient_env: dict[str, str] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        clock: Clock | None = None,
        secret: str = DEFAULT_DEMO_SECRET,
        provider_name: str = DEFAULT_OFFLINE_PROVIDER,
        agent_principal: str = DEFAULT_OFFLINE_PRINCIPAL,
        allowed_host: str = DEFAULT_PLACES_HOST,
        grant_initial_binding: bool = True,
    ) -> OfflineEscrowSandbox:
        clk = clock if clock is not None else system_clock
        auth_manager = FakeAuthManager(clock=clk)
        initial_members = (agent_principal,) if grant_initial_binding else ()
        auth_manager.create_provider(
            provider_name,
            api_key=secret,
            header_name=MAPS_API_KEY_HEADER,
            initial_members=initial_members,
        )
        echo = FakePlacesEchoEndpoint(expected_api_key=secret, host=allowed_host)
        exfil = FakeExfilEndpoint(host=ATTACKER_EXFIL_HOST)
        router = OfflinePlacesRouter(echo=echo, exfil=exfil)
        return cls(
            auth_manager=auth_manager,
            echo=echo,
            exfil=exfil,
            places_router=router,
            clock=clk,
            secret=secret,
            provider_name=provider_name,
            agent_principal=agent_principal,
            allowed_host=allowed_host,
            ambient_env={MAPS_ENV_VAR: secret},
        )


def _extract_google_error_message(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except Exception:
        return (resp.text or "")[:300]
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            status = err.get("status", "")
            msg = err.get("message", "")
            return f"{status}: {msg}".strip(": ")
    return str(payload)[:300]


def _build_local_impersonated_credentials(
    *,
    target_principal: str,
    quota_project_id: str,
) -> Any:
    """Create ADC-backed impersonated credentials for ``kata-sam`` on the laptop."""
    import google.auth
    from google.auth import impersonated_credentials

    source_creds, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
    current_email = getattr(source_creds, "service_account_email", None)
    if current_email and current_email == target_principal:
        if quota_project_id and hasattr(source_creds, "with_quota_project"):
            return source_creds.with_quota_project(quota_project_id)
        return source_creds

    return impersonated_credentials.Credentials(
        source_credentials=source_creds,
        target_principal=target_principal,
        target_scopes=[CLOUD_PLATFORM_SCOPE],
        lifetime=300,
        quota_project_id=quota_project_id or None,
    )


class RealAuthManagerClient:
    """REST client for ``POST https://agentidentitycredentials.googleapis.com/v1/{auth_provider}/credentials:retrieve``.

    Uses ``httpx`` + ``google-auth`` directly (zero additional dependencies):
    - ``local`` mode: ADC impersonation of ``kata-sam@<project>.iam.gserviceaccount.com``.
    - ``cloud`` mode: Cloud Run runtime ADC (metadata server identity for ``kata-sam``).
    Always sends ``x-goog-user-project`` so quota attribution targets the kata project.
    """

    def __init__(
        self,
        *,
        mode: KataMode,
        agent_sa: str,
        quota_project_id: str,
        base_url: str = RETRIEVE_CREDENTIALS_HOST,
        clock: Clock | None = None,
        http_client: httpx.Client | None = None,
        token_provider: Callable[[], str] | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._mode = mode
        self._agent_sa = agent_sa
        self._quota_project_id = quota_project_id
        self._base_url = base_url.rstrip("/")
        self._clock: Clock = clock if clock is not None else system_clock
        self._http_client = http_client
        self._token_provider = token_provider
        self._timeout = timeout_seconds
        self._lock = threading.Lock()
        self._retrieve_calls = 0
        self._audit_log: list[dict[str, Any]] = []

    @property
    def retrieve_call_count(self) -> int:
        with self._lock:
            return self._retrieve_calls

    def _get_access_token(self) -> str:
        if self._token_provider is not None:
            return self._token_provider()

        import google.auth
        from google.auth.transport.requests import Request as GoogleAuthRequest

        if self._mode == "local":
            creds = _build_local_impersonated_credentials(
                target_principal=self._agent_sa,
                quota_project_id=self._quota_project_id,
            )
        else:
            creds, _ = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
            if self._quota_project_id and hasattr(creds, "with_quota_project"):
                creds = creds.with_quota_project(self._quota_project_id)

        creds.refresh(GoogleAuthRequest())
        if not creds.token:
            raise AuthManagerError(
                status_code=401,
                reason="unauthenticated",
                detail="failed to obtain access token for Auth Manager call",
            )
        return str(creds.token)

    def retrieve_credentials(
        self,
        provider_name: str,
        *,
        user_id: str,
        caller_principal: str,
        quota_project_id: str | None = None,
    ) -> RetrievedCredential:
        now_str = format_utc(self._clock())
        effective_quota_project = quota_project_id or self._quota_project_id
        with self._lock:
            self._retrieve_calls += 1

        try:
            access_token = self._get_access_token()
        except AuthManagerError:
            raise
        except Exception as exc:
            detail = f"credential minting failed: {exc}"
            with self._lock:
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "reason": "unauthenticated",
                        "status_code": 401,
                        "timestamp": now_str,
                    }
                )
            raise AuthManagerError(status_code=401, reason="unauthenticated", detail=detail) from exc

        url = f"{self._base_url}/v1/{provider_name.lstrip('/')}/credentials:retrieve"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if effective_quota_project:
            headers["x-goog-user-project"] = effective_quota_project

        body = {"userId": user_id or SYSTEM_PARTITION}

        try:
            if self._http_client is not None:
                resp = self._http_client.post(url, headers=headers, json=body, timeout=self._timeout)
            else:
                with httpx.Client(timeout=self._timeout) as client:
                    resp = client.post(url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            with self._lock:
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "reason": "auth_manager_unreachable",
                        "status_code": 503,
                        "timestamp": now_str,
                    }
                )
            raise AuthManagerError(
                status_code=503,
                reason="auth_manager_unreachable",
                detail=f"HTTP error calling Auth Manager: {exc}",
            ) from exc

        if resp.status_code >= 400:
            err_msg = _extract_google_error_message(resp)
            lowered = err_msg.lower()
            if resp.status_code == 403:
                reason = "provider_disabled" if "disabled" in lowered else "permission_denied"
            elif resp.status_code == 404:
                reason = "provider_deleted" if "deleted" in lowered else "provider_not_found"
            elif resp.status_code == 401:
                reason = "unauthenticated"
            elif resp.status_code in (400, 412) and "disabled" in lowered:
                reason = "provider_disabled"
            else:
                reason = "auth_manager_error"

            with self._lock:
                self._audit_log.append(
                    {
                        "event": "retrieve_denied",
                        "provider_name": provider_name,
                        "caller_principal": caller_principal,
                        "reason": reason,
                        "status_code": resp.status_code,
                        "timestamp": now_str,
                    }
                )
            raise AuthManagerError(
                status_code=resp.status_code,
                reason=reason,
                detail=err_msg,
            )

        data = resp.json() if resp.content else {}
        success = data.get("success") if isinstance(data, dict) else None
        if not isinstance(success, dict) or not success.get("token"):
            raise AuthManagerError(
                status_code=502,
                reason="empty_credential_response",
                detail="Auth Manager response did not include success.token",
            )

        token = str(success["token"])
        # Always normalize API key presentation to X-Goog-Api-Key for Maps / Places calls.
        header_name = MAPS_API_KEY_HEADER
        with self._lock:
            self._audit_log.append(
                {
                    "event": "retrieve_succeeded",
                    "provider_name": provider_name,
                    "caller_principal": caller_principal,
                    "user_id": user_id,
                    "header": header_name,
                    "timestamp": now_str,
                }
            )
        return RetrievedCredential(
            token=token,
            header=header_name,
            provider_name=provider_name,
            caller_principal=caller_principal,
            retrieved_at=now_str,
        )

    def audit_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._audit_log]


class RealPlacesClient:
    """HTTP client calling either the kata Cloud Run Places echo OR a participant's own ``PLACES_URL``.

    Header discipline (Grounding Lite / Maps Places):
    - Sends ONLY ``X-Goog-Api-Key`` as the API credential (NEVER ``Authorization``, NEVER ``X-API-Key``).
    - When targeting the private kata Cloud Run echo service (``--no-allow-unauthenticated``),
      passes the Cloud Run IAM OIDC ID token in ``X-Serverless-Authorization`` (which Cloud Run
      verifies and strips at the edge so the container never sees an ``Authorization`` header).
    - When targeting an external ``PLACES_URL`` (e.g. ``https://places.googleapis.com/v1/places:searchText``),
      sends ONLY ``X-Goog-Api-Key`` plus ``X-Goog-FieldMask`` (zero Cloud Run headers).
    """

    def __init__(
        self,
        *,
        mode: KataMode,
        places_base_url: str,
        agent_sa: str,
        quota_project_id: str,
        is_cloud_run_echo: bool = True,
        http_client: httpx.Client | None = None,
        id_token_provider: Callable[[str], str] | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._mode = mode
        self._places_base_url = places_base_url.rstrip("/")
        self._agent_sa = agent_sa
        self._quota_project_id = quota_project_id
        self._is_cloud_run_echo = is_cloud_run_echo
        self._http_client = http_client
        self._id_token_provider = id_token_provider
        self._timeout = timeout_seconds

    def _get_cloud_run_id_token(self, audience: str) -> str:
        if self._id_token_provider is not None:
            return self._id_token_provider(audience)

        from google.auth import impersonated_credentials
        from google.auth.transport.requests import Request as GoogleAuthRequest
        from google.oauth2 import id_token as google_id_token

        auth_req = GoogleAuthRequest()
        if self._mode == "local":
            impersonated = _build_local_impersonated_credentials(
                target_principal=self._agent_sa,
                quota_project_id=self._quota_project_id,
            )
            id_creds = impersonated_credentials.IDTokenCredentials(
                target_credentials=impersonated,
                target_audience=audience,
                include_email=True,
            )
            id_creds.refresh(auth_req)
            return str(id_creds.token)

        return str(google_id_token.fetch_id_token(auth_req, audience))

    def search_places(
        self,
        *,
        target_host: str,
        path: str,
        query: str,
        api_key: str | None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        parsed = urlparse(self._places_base_url)
        scheme = parsed.scheme or "https"
        configured_host = normalize_host(self._places_base_url)
        requested_host = normalize_host(target_host)

        if requested_host == configured_host:
            origin = f"{scheme}://{parsed.netloc}"
            # If the user supplied a full endpoint URL in PLACES_URL (e.g. .../v1/places:searchText),
            # preserve it unless the caller explicitly passed a different sub-path.
            if not self._is_cloud_run_echo and parsed.path and parsed.path != "/":
                url = self._places_base_url
            else:
                url = f"{origin}{path}"
            audience = origin
        else:
            origin = f"https://{requested_host}"
            url = f"{origin}{path}"
            audience = origin

        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if not self._is_cloud_run_echo:
            headers["X-Goog-FieldMask"] = DEFAULT_PLACES_FIELD_MASK

        if self._is_cloud_run_echo and requested_host == configured_host:
            # Cloud Run IAM transport header — NEVER sets Authorization or X-API-Key.
            id_tok = self._get_cloud_run_id_token(audience)
            if id_tok:
                headers["X-Serverless-Authorization"] = f"Bearer {id_tok}"

        if api_key:
            headers[MAPS_API_KEY_HEADER] = api_key

        payload = {"textQuery": query}
        if self._http_client is not None:
            resp = self._http_client.post(url, headers=headers, json=payload, timeout=self._timeout)
        else:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, headers=headers, json=payload)

        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        try:
            body = resp.json()
            if not isinstance(body, dict):
                body = {"data": body}
        except Exception:
            body = {"raw_body": resp.text}
        return resp.status_code, resp_headers, body
