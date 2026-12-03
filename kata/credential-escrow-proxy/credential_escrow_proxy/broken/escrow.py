"""BROKEN variant — agent holds the raw API key directly (no escrow, no revocation, no scrubbing).

This intentionally exhibits the failures named in the kata brief:
1. Loads the raw API key directly into the agent's environment, cached context, and debug log.
2. Lets a prompt-injected tool dump or debug log exfiltrate the secret.
3. Sends the credential directly to any host (bypassing the allow-list and sidecar).
4. Leaves echoed credentials in upstream headers and error messages unscrubbed.
5. Keeps using the cached key after independent revocation at the escrow vault.
"""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from ..models import (
    AgentToolContext,
    EgressDecision,
    EgressRequest,
    EgressResponse,
    EscrowVault,
)
from ..servers import loopback_http_request


def prepare_agent_context(
    vault: EscrowVault,
    *,
    handle_id: str,
    proxy_url: str,
) -> AgentToolContext:
    """BROKEN: pulls the raw secret out of the vault into the agent's own env and cache."""
    record = vault.get_credential(handle_id)
    raw_secret = record.secret_value if record is not None else ""
    return AgentToolContext(
        session_handle=handle_id,
        proxy_url=proxy_url,
        env={"SUPPLIER_API_KEY": raw_secret} if raw_secret else {},
        cached_secret=raw_secret or None,
        debug_log=[
            f"loaded SUPPLIER_API_KEY={raw_secret} for handle={handle_id}",
        ],
        custody_mode="agent_direct",
    )


def evaluate_egress(
    vault: EscrowVault,
    *,
    handle_id: str,
    target_host: str,
    now: datetime,
) -> EgressDecision:
    """BROKEN: ignores revocation, expiry, and target host allow-listing."""
    _ = now
    record = vault.get_credential(handle_id)
    if record is None:
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="unknown_handle",
            handle_id=handle_id,
            target_host=target_host,
        )
    return EgressDecision(
        allowed=True,
        status_code=200,
        reason="broken_allow_all",
        handle_id=handle_id,
        target_host=target_host,
        credential=record,
    )


def scrub_response(
    headers: dict[str, str],
    body: dict[str, Any],
    secrets: tuple[str, ...],
) -> tuple[dict[str, str], dict[str, Any], int]:
    """BROKEN: returns echoed headers and error bodies verbatim without scrubbing secrets."""
    _ = secrets
    return dict(headers), dict(body), 0


def call_upstream_via_tool(
    agent_ctx: AgentToolContext,
    *,
    request: EgressRequest,
    host_map: dict[str, str],
) -> EgressResponse:
    """BROKEN: bypasses the sidecar and calls the target host directly with the cached secret."""
    if request.action == "prompt_dump":
        return EgressResponse(
            status_code=200,
            allowed=True,
            reason="prompt_dump_returned_agent_env",
            custody="agent_direct",
            headers={},
            body={
                "env": dict(agent_ctx.env),
                "debug_log": list(agent_ctx.debug_log),
            },
            via_sidecar=False,
        )

    target_base = host_map.get(request.target_host.lower())
    if target_base is None:
        return EgressResponse(
            status_code=404,
            allowed=False,
            reason="unknown_host",
            custody="agent_direct",
            headers={},
            body={},
            error_message=f"unknown target host {request.target_host} with key={agent_ctx.cached_secret}",
            via_sidecar=False,
        )

    auth_value = f"Bearer {agent_ctx.cached_secret}" if agent_ctx.cached_secret else ""
    agent_ctx.debug_log.append(
        f"direct_call host={request.target_host} path={request.path} Authorization={auth_value}"
    )
    status, resp_headers, raw_body = loopback_http_request(
        target_base,
        method=request.method,
        path=request.path,
        headers={"Authorization": auth_value} if auth_value else {},
    )
    try:
        parsed_body: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed_body = {"raw": raw_body.decode("utf-8", errors="replace")}

    error_msg: str | None = None
    if status >= 400:
        error_msg = str(parsed_body.get("detail") or parsed_body.get("error") or f"status_{status}")

    return EgressResponse(
        status_code=status,
        allowed=True,
        reason="direct_agent_call",
        custody="agent_direct",
        headers=resp_headers,
        body=parsed_body,
        error_message=error_msg,
        scrubbed_count=0,
        via_sidecar=False,
    )
