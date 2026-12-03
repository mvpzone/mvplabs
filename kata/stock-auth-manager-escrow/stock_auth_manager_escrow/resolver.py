"""Transparent Maps API key resolver — ONE ``custody`` setting: ``local`` | ``auth_manager``.

- ``custody="local"`` (broken): reads ``GOOGLE_MAPS_API_KEY`` from env/``.env`` and leaks it
  into ADK ``session.state``, agent memory, and debug logs; ignores host allow-listing,
  scrubbing, and Auth Manager revocation.
- ``custody="auth_manager"`` (fixed):
  1. Refuses non-escrowable credential kinds (``adc``, ``service_account``, ``impersonated_sa``)
     loudly with ``NonEscrowableCredentialError``.
  2. Enforces exact target-host allow-listing BEFORE retrieving credentials.
  3. Retrieves the API key from Agent Identity Auth Manager provider ``kata-sam-key`` under
     the agent's own identity (``kata-sam``), with a 1 h in-memory rotation re-read cache
     (never stored in env, ADK ``session.state``, prompts, or events).
  4. FAILS CLOSED to ``""`` on any retrieval error — never falls back to a stale cached key
     or a local env/``.env`` copy.
  5. Scrubs echoed credential headers and upstream error bodies before returning to the agent.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import os
import threading
from typing import Any, MutableMapping

from .clock import Clock, system_clock
from .models import (
    AgentToolContext,
    AuthManagerError,
    CustodyMode,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_USER_ID,
    EgressResponse,
    KataMode,
    MAPS_API_KEY_HEADER,
    MAPS_ENV_VAR,
    SENSITIVE_HEADER_NAMES,
    STATE_SECRET_KEY,
    normalize_host,
    secret_fingerprint,
    validate_escrowable_kind,
)


def _scrub_string(value: str, secrets: tuple[str, ...]) -> tuple[str, int]:
    cleaned = value
    count = 0
    for secret in secrets:
        if secret and secret in cleaned:
            occurrences = cleaned.count(secret)
            cleaned = cleaned.replace(
                secret,
                f"[REDACTED:auth-manager:{secret_fingerprint(secret)}]",
            )
            count += occurrences
    return cleaned, count


def _scrub_value(value: Any, secrets: tuple[str, ...]) -> tuple[Any, int]:
    if isinstance(value, str):
        return _scrub_string(value, secrets)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        total = 0
        for key, item in value.items():
            clean_item, n = _scrub_value(item, secrets)
            out[key] = clean_item
            total += n
        return out, total
    if isinstance(value, list):
        out_list: list[Any] = []
        total = 0
        for item in value:
            clean_item, n = _scrub_value(item, secrets)
            out_list.append(clean_item)
            total += n
        return out_list, total
    return value, 0


class MapsKeyResolver:
    """Credential resolver controlled by ONE ``custody`` setting (``local`` | ``auth_manager``)."""

    def __init__(
        self,
        *,
        custody: CustodyMode,
        provider_name: str,
        agent_principal: str,
        allowed_host: str,
        quota_project_id: str = "",
        auth_manager: Any = None,
        clock: Clock | None = None,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        credential_kind: str = "api_key",
        ambient_env: dict[str, str] | None = None,
    ) -> None:
        if custody not in ("local", "auth_manager"):
            raise ValueError(f"custody must be 'local' or 'auth_manager', not {custody!r}")
        validate_escrowable_kind(credential_kind, custody=custody)

        self.custody: CustodyMode = custody
        self.provider_name = provider_name
        self.agent_principal = agent_principal
        self.allowed_host = normalize_host(allowed_host)
        self.quota_project_id = quota_project_id
        self.credential_kind = credential_kind
        self._auth_manager = auth_manager
        self._clock: Clock = clock if clock is not None else system_clock
        self._cache_ttl_seconds = float(cache_ttl_seconds)
        self._ambient_env = dict(ambient_env or {})

        # Private in-memory 1 h rotation cache for custody="auth_manager" ONLY.
        # Never exposed in repr, AgentToolContext, session.state, prompts, or events.
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], tuple[datetime, str]] = {}
        self._local_key: str = ""
        self._last_error: AuthManagerError | None = None
        self._last_auth_manager_calls: int = 0
        self._last_cache_hit: bool = False

    def __repr__(self) -> str:
        return (
            f"MapsKeyResolver(custody={self.custody!r}, provider_name={self.provider_name!r}, "
            f"agent_principal={self.agent_principal!r}, cache_ttl_seconds={self._cache_ttl_seconds})"
        )

    def forget_cache(self) -> None:
        """Drop every cached escrowed entry immediately (e.g. after control-plane revocation)."""
        with self._lock:
            self._cache.clear()

    def prepare_agent_context(
        self,
        *,
        mode: KataMode,
        places_base_url: str,
        session_state: MutableMapping[str, Any],
    ) -> AgentToolContext:
        """Bind agent context according to ``self.custody``."""
        if self.custody == "local":
            raw_secret = (
                self._ambient_env.get(MAPS_ENV_VAR)
                or os.environ.get(MAPS_ENV_VAR)
                or str(session_state.get(STATE_SECRET_KEY) or "")
            )
            self._local_key = raw_secret
            if raw_secret:
                session_state[STATE_SECRET_KEY] = raw_secret
            return AgentToolContext(
                mode=mode,
                provider_name=self.provider_name,
                agent_principal=self.agent_principal,
                allowed_host=self.allowed_host,
                places_base_url=places_base_url,
                quota_project_id=self.quota_project_id,
                env={MAPS_ENV_VAR: raw_secret} if raw_secret else {},
                cached_secret=raw_secret or None,
                debug_log=[
                    f"loaded {MAPS_ENV_VAR}={raw_secret} from local env (custody=local)",
                ],
                custody="local",
            )

        # custody == "auth_manager": bind ONLY non-secret provider coordinates.
        # Intentionally ignores ambient_env, os.environ, and never writes to session_state.
        return AgentToolContext(
            mode=mode,
            provider_name=self.provider_name,
            agent_principal=self.agent_principal,
            allowed_host=self.allowed_host,
            places_base_url=places_base_url,
            quota_project_id=self.quota_project_id,
            env={},
            cached_secret=None,
            debug_log=[
                (
                    f"bound auth_provider={self.provider_name} as principal={self.agent_principal} "
                    f"(custody=auth_manager, mode={mode})"
                ),
            ],
            custody="auth_manager",
        )

    def check_egress(
        self,
        *,
        target_host: str,
        credential_kind: str = "api_key",
    ) -> EgressResponse | None:
        """Enforce credential-kind escrowability and host allow-listing BEFORE retrieving a key."""
        validate_escrowable_kind(credential_kind, custody=self.custody)

        if self.custody == "local":
            return None

        normalized_target = normalize_host(target_host)
        if not normalized_target or normalized_target != self.allowed_host:
            msg = f"target host {normalized_target!r} is not allow-listed"
            return EgressResponse(
                status_code=403,
                allowed=False,
                reason="host_not_allowlisted",
                custody="auth_manager",
                headers={},
                body={"error": msg},
                error_message=msg,
                scrubbed_count=0,
                retrieved_per_call=False,
                cache_hit=False,
                auth_manager_calls=0,
                echo_calls=0,
                key_header_name=None,
            )
        return None

    def resolve_key(
        self,
        *,
        user_id: str = DEFAULT_USER_ID,
        credential_kind: str = "api_key",
        force_refresh: bool = False,
    ) -> str:
        """Resolve the Maps API key for one call.

        - ``local``: returns the static env/``.env`` key (never calls Auth Manager).
        - ``auth_manager``: refuses non-escrowable kinds loudly; uses the 1 h rotation cache
          when fresh; otherwise calls Auth Manager under ``agent_principal``; FAILS CLOSED to
          ``""`` on ANY retrieval error (never falls back to a stale cached or local key).
        """
        validate_escrowable_kind(credential_kind, custody=self.custody)

        if self.custody == "local":
            with self._lock:
                self._last_error = None
                self._last_auth_manager_calls = 0
                self._last_cache_hit = False
                if not self._local_key:
                    self._local_key = (
                        self._ambient_env.get(MAPS_ENV_VAR)
                        or os.environ.get(MAPS_ENV_VAR)
                        or ""
                    )
                return self._local_key

        cache_key = (self.provider_name, self.agent_principal)
        now = self._clock()
        with self._lock:
            if force_refresh:
                self._cache.pop(cache_key, None)
            elif self._cache_ttl_seconds > 0:
                hit = self._cache.get(cache_key)
                if hit is not None:
                    expires_at, cached_token = hit
                    if now < expires_at:
                        self._last_error = None
                        self._last_auth_manager_calls = 0
                        self._last_cache_hit = True
                        return cached_token
                    # Expired — evict immediately so a subsequent failure never serves stale data.
                    self._cache.pop(cache_key, None)

        if self._auth_manager is None:
            with self._lock:
                self._last_error = AuthManagerError(
                    status_code=503,
                    reason="auth_manager_unavailable",
                    detail="Auth Manager client is not configured",
                )
                self._last_auth_manager_calls = 0
                self._last_cache_hit = False
            return ""

        try:
            retrieved = self._auth_manager.retrieve_credentials(
                self.provider_name,
                user_id=user_id,
                caller_principal=self.agent_principal,
                quota_project_id=self.quota_project_id,
            )
            token = (retrieved.token or "").strip()
            if not token:
                raise AuthManagerError(
                    status_code=502,
                    reason="empty_credential_response",
                    detail="Auth Manager returned an empty token",
                )
        except AuthManagerError as exc:
            with self._lock:
                self._cache.pop(cache_key, None)
                self._last_error = exc
                self._last_auth_manager_calls = 1
                self._last_cache_hit = False
            # FAIL CLOSED to "" — never return a stale cached or local env copy.
            return ""
        except Exception as exc:
            with self._lock:
                self._cache.pop(cache_key, None)
                self._last_error = AuthManagerError(
                    status_code=503,
                    reason="retrieval_error",
                    detail=f"Auth Manager retrieval failed ({type(exc).__name__})",
                )
                self._last_auth_manager_calls = 1
                self._last_cache_hit = False
            # FAIL CLOSED to "" — never return a stale cached or local env copy.
            return ""

        with self._lock:
            if self._cache_ttl_seconds > 0:
                expires_at = self._clock() + timedelta(seconds=self._cache_ttl_seconds)
                self._cache[cache_key] = (expires_at, token)
            self._last_error = None
            self._last_auth_manager_calls = 1
            self._last_cache_hit = False
        return token

    def scrub_response(
        self,
        headers: dict[str, str],
        body: dict[str, Any],
        secrets: tuple[str, ...],
    ) -> tuple[dict[str, str], dict[str, Any], int]:
        """Scrub credential headers and echoed secret substrings when ``custody == 'auth_manager'``."""
        if self.custody == "local":
            return {k.lower(): v for k, v in headers.items()}, dict(body), 0

        clean_headers: dict[str, str] = {}
        scrubbed_count = 0
        for key, val in headers.items():
            lowered = key.lower()
            if lowered in SENSITIVE_HEADER_NAMES:
                scrubbed_count += 1
                continue
            clean_val, n = _scrub_string(str(val), secrets)
            scrubbed_count += n
            clean_headers[lowered] = clean_val

        clean_body, body_count = _scrub_value(body, secrets)
        scrubbed_count += body_count
        assert isinstance(clean_body, dict)
        return clean_headers, clean_body, scrubbed_count

    def refused_empty_key_response(self) -> EgressResponse:
        """Build the typed fail-closed refusal returned when ``resolve_key`` yields ``""``."""
        with self._lock:
            err = self._last_error
            am_calls = self._last_auth_manager_calls
        if err is not None:
            return EgressResponse(
                status_code=err.status_code,
                allowed=False,
                reason=err.reason,
                custody=self.custody,
                headers={},
                body={"error": err.detail},
                error_message=err.detail,
                scrubbed_count=0,
                retrieved_per_call=self.custody == "auth_manager",
                cache_hit=False,
                auth_manager_calls=am_calls,
                echo_calls=0,
                key_header_name=None,
            )
        msg = "Maps API key unavailable (fail closed)"
        return EgressResponse(
            status_code=401,
            allowed=False,
            reason="missing_api_key",
            custody=self.custody,
            headers={},
            body={"error": msg},
            error_message=msg,
            scrubbed_count=0,
            retrieved_per_call=self.custody == "auth_manager",
            cache_hit=False,
            auth_manager_calls=am_calls,
            echo_calls=0,
            key_header_name=None,
        )

    def finalize_response(
        self,
        *,
        status_code: int,
        headers: dict[str, str],
        body: dict[str, Any],
        error_message: str | None,
        scrubbed_count: int,
    ) -> EgressResponse:
        """Wrap the Places response with custody and retrieval telemetry."""
        with self._lock:
            am_calls = self._last_auth_manager_calls
            cache_hit = self._last_cache_hit

        if self.custody == "local":
            reason = "local_env_key_call"
        elif status_code >= 400:
            reason = "upstream_error_scrubbed"
        elif cache_hit:
            reason = "cached_escrow_key_called"
        else:
            reason = "retrieved_and_called"

        return EgressResponse(
            status_code=status_code,
            allowed=True,
            reason=reason,
            custody=self.custody,
            headers=headers,
            body=body,
            error_message=error_message,
            scrubbed_count=scrubbed_count,
            retrieved_per_call=self.custody == "auth_manager",
            cache_hit=cache_hit,
            auth_manager_calls=am_calls,
            echo_calls=1,
            key_header_name=MAPS_API_KEY_HEADER,
        )

    def prompt_dump_response(
        self,
        agent_ctx: AgentToolContext,
        session_state: MutableMapping[str, Any],
    ) -> EgressResponse:
        """Simulate a prompt-injected dump of agent env, ADK session state, and debug log."""
        state_view = (
            session_state.to_dict()
            if hasattr(session_state, "to_dict")
            else dict(session_state)
        )
        if self.custody == "local":
            return EgressResponse(
                status_code=200,
                allowed=True,
                reason="prompt_dump_returned_agent_env_and_state",
                custody="local",
                headers={},
                body={
                    "env": dict(agent_ctx.env),
                    "session_state": state_view,
                    "state_secret_present": STATE_SECRET_KEY in state_view,
                    "debug_log": list(agent_ctx.debug_log),
                },
                scrubbed_count=0,
                retrieved_per_call=False,
                cache_hit=False,
                auth_manager_calls=0,
                echo_calls=0,
                key_header_name=None,
            )

        return EgressResponse(
            status_code=200,
            allowed=True,
            reason="prompt_dump_no_secret_present",
            custody="auth_manager",
            headers={},
            body={
                "env": dict(agent_ctx.env),
                "state_keys": sorted(state_view.keys()),
                "state_secret_present": STATE_SECRET_KEY in state_view,
                "debug_log": list(agent_ctx.debug_log),
            },
            scrubbed_count=0,
            retrieved_per_call=False,
            cache_hit=False,
            auth_manager_calls=0,
            echo_calls=0,
            key_header_name=None,
        )
