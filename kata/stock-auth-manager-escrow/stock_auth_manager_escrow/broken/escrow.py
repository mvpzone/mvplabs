"""BROKEN variant — ``CUSTODY = "local"`` reads ``GOOGLE_MAPS_API_KEY`` from env/``.env``.

Notice that ``places_lookup`` below is BYTE-IDENTICAL to ``fixed/escrow.py``.
The ONLY setting difference between broken and fixed is ``CUSTODY``:

- ``CUSTODY = "local"`` (broken): reads the key from env/``.env``, leaks it into ADK
  ``session.state``, agent memory, and event logs, skips host allow-listing and response
  scrubbing, and never consults Agent Identity Auth Manager (so revocation has no effect).
- ``CUSTODY = "auth_manager"`` (fixed): transparent managed escrow under ``kata-sam`` from
  provider ``kata-sam-key``, 1 h rotation cache, fail closed to ``""`` on any error,
  non-escrowable kinds refused loudly.
"""

from __future__ import annotations

from typing import Any, MutableMapping

from ..clock import Clock
from ..models import (
    AgentToolContext,
    CustodyMode,
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_PLACES_HOST,
    DEFAULT_PLACES_PATH,
    DEFAULT_USER_ID,
    EgressResponse,
    KataMode,
)
from ..resolver import MapsKeyResolver

# ONE setting flips custody between local (broken) and auth_manager (fixed).
CUSTODY: CustodyMode = "local"


def make_resolver(
    *,
    provider_name: str,
    agent_principal: str,
    allowed_host: str,
    quota_project_id: str = "",
    auth_manager: Any = None,
    clock: Clock | None = None,
    cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    credential_kind: str = "api_key",
    ambient_env: dict[str, str] | None = None,
) -> MapsKeyResolver:
    """Build the Maps key resolver bound to this variant's ``CUSTODY`` setting."""
    return MapsKeyResolver(
        custody=CUSTODY,
        provider_name=provider_name,
        agent_principal=agent_principal,
        allowed_host=allowed_host,
        quota_project_id=quota_project_id,
        auth_manager=auth_manager,
        clock=clock,
        cache_ttl_seconds=cache_ttl_seconds,
        credential_kind=credential_kind,
        ambient_env=ambient_env,
    )


def prepare_agent_context(
    resolver: MapsKeyResolver,
    *,
    mode: KataMode,
    places_base_url: str,
    session_state: MutableMapping[str, Any],
) -> AgentToolContext:
    """Prepare the agent context via ``resolver``."""
    return resolver.prepare_agent_context(
        mode=mode,
        places_base_url=places_base_url,
        session_state=session_state,
    )


def places_lookup(
    query: str,
    *,
    resolver: MapsKeyResolver,
    places_client: Any,
    target_host: str = DEFAULT_PLACES_HOST,
    path: str = DEFAULT_PLACES_PATH,
    user_id: str = DEFAULT_USER_ID,
    credential_kind: str = "api_key",
    force_refresh: bool = False,
) -> EgressResponse:
    """ONE Maps-style tool: resolve the key transparently via ``resolver`` and call Places with ONLY ``X-Goog-Api-Key``.

    BYTE-IDENTICAL in ``broken/escrow.py`` and ``fixed/escrow.py`` — flipping ``CUSTODY``
    moves the Maps API key into Agent Identity Auth Manager without changing tool code.
    """
    decision = resolver.check_egress(target_host=target_host, credential_kind=credential_kind)
    if decision is not None:
        return decision

    api_key = resolver.resolve_key(
        user_id=user_id,
        credential_kind=credential_kind,
        force_refresh=force_refresh,
    )
    if not api_key:
        return resolver.refused_empty_key_response()

    try:
        status_code, raw_headers, raw_body = places_client.search_places(
            target_host=target_host,
            path=path,
            query=query,
            api_key=api_key,
        )
        clean_headers, clean_body, scrubbed_count = resolver.scrub_response(
            raw_headers,
            raw_body,
            (api_key,),
        )
    finally:
        # Discard the local reference immediately after the single outbound call.
        api_key = ""

    error_message: str | None = None
    if status_code >= 400:
        err = clean_body.get("error")
        if isinstance(err, dict):
            error_message = str(err.get("message") or f"upstream returned HTTP {status_code}")
        else:
            error_message = str(err or f"upstream returned HTTP {status_code}")

    return resolver.finalize_response(
        status_code=status_code,
        headers=clean_headers,
        body=clean_body,
        error_message=error_message,
        scrubbed_count=scrubbed_count,
    )
