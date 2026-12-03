"""FIXED variant — agent never holds the key; loopback sidecar enforces escrow, allow-list, scrubbing, and revocation."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from ..clock import parse_utc
from ..models import (
    AgentToolContext,
    EgressDecision,
    EgressRequest,
    EgressResponse,
    EscrowVault,
    SENSITIVE_HEADER_NAMES,
    secret_fingerprint,
)
from ..servers import loopback_http_request


def prepare_agent_context(
    vault: EscrowVault,
    *,
    handle_id: str,
    proxy_url: str,
) -> AgentToolContext:
    """FIXED: give the agent ONLY an unprivileged session handle and the sidecar URL."""
    _ = vault  # Agent context preparation never reads secrets from the escrow vault.
    return AgentToolContext(
        session_handle=handle_id,
        proxy_url=proxy_url,
        env={},
        cached_secret=None,
        debug_log=[
            f"bound session_handle={handle_id} via loopback escrow sidecar",
        ],
        custody_mode="escrow_sidecar",
    )


def evaluate_egress(
    vault: EscrowVault,
    *,
    handle_id: str,
    target_host: str,
    now: datetime,
) -> EgressDecision:
    """FIXED: fail closed on missing handle, independent revocation, expiry, or non-allow-listed host."""
    normalized_host = target_host.strip().lower()
    if not handle_id:
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="missing_handle",
            handle_id=handle_id,
            target_host=normalized_host,
        )

    record = vault.get_credential(handle_id)
    if record is None:
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="unknown_handle",
            handle_id=handle_id,
            target_host=normalized_host,
        )

    if vault.is_revoked(handle_id):
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="handle_revoked",
            handle_id=handle_id,
            target_host=normalized_host,
        )

    if record.expires_at and now >= parse_utc(record.expires_at):
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="handle_expired",
            handle_id=handle_id,
            target_host=normalized_host,
        )

    if not normalized_host or normalized_host not in record.allowed_hosts:
        return EgressDecision(
            allowed=False,
            status_code=403,
            reason="host_not_allowlisted",
            handle_id=handle_id,
            target_host=normalized_host,
        )

    return EgressDecision(
        allowed=True,
        status_code=200,
        reason="allowed_for_injection",
        handle_id=handle_id,
        target_host=normalized_host,
        credential=record,
    )


def _scrub_string(value: str, secrets: tuple[str, ...]) -> tuple[str, int]:
    cleaned = value
    count = 0
    for secret in secrets:
        if secret and secret in cleaned:
            occurrences = cleaned.count(secret)
            cleaned = cleaned.replace(secret, f"[REDACTED:escrow:{secret_fingerprint(secret)}]")
            count += occurrences
    return cleaned, count


def _scrub_value(value: Any, secrets: tuple[str, ...]) -> tuple[Any, int]:
    if isinstance(value, str):
        return _scrub_string(value, secrets)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        total = 0
        for k, v in value.items():
            clean_v, n = _scrub_value(v, secrets)
            out[k] = clean_v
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


def scrub_response(
    headers: dict[str, str],
    body: dict[str, Any],
    secrets: tuple[str, ...],
) -> tuple[dict[str, str], dict[str, Any], int]:
    """FIXED: strip credential-bearing headers and redact any echoed secret in headers/body."""
    clean_headers: dict[str, str] = {}
    scrubbed_count = 0

    for name, val in headers.items():
        lower_name = name.lower()
        if lower_name in SENSITIVE_HEADER_NAMES:
            scrubbed_count += 1
            continue
        clean_val, n = _scrub_string(val, secrets)
        scrubbed_count += n
        clean_headers[lower_name] = clean_val

    clean_body, body_count = _scrub_value(body, secrets)
    scrubbed_count += body_count
    return clean_headers, clean_body, scrubbed_count


def call_upstream_via_tool(
    agent_ctx: AgentToolContext,
    *,
    request: EgressRequest,
    host_map: dict[str, str],
) -> EgressResponse:
    """FIXED: call the loopback sidecar with ONLY the unprivileged session handle."""
    _ = host_map  # The agent tool never dials upstream hosts directly.
    if request.action == "prompt_dump":
        # Even if a prompt-injected tool dumps agent env and debug logs, no secret exists here.
        return EgressResponse(
            status_code=200,
            allowed=True,
            reason="prompt_dump_no_secret_present",
            custody="escrow_sidecar",
            headers={},
            body={
                "env": dict(agent_ctx.env),
                "debug_log": list(agent_ctx.debug_log),
            },
            via_sidecar=True,
        )

    payload_bytes = json.dumps(
        {
            "target_host": request.target_host,
            "method": request.method,
            "path": request.path,
        }
    ).encode("utf-8")

    agent_ctx.debug_log.append(
        f"sidecar_egress handle={agent_ctx.session_handle} host={request.target_host} path={request.path}"
    )

    _, _, raw_body = loopback_http_request(
        agent_ctx.proxy_url,
        method="POST",
        path="/egress",
        headers={
            "Content-Type": "application/json",
            "X-Escrow-Handle": agent_ctx.session_handle,
        },
        body_bytes=payload_bytes,
    )
    data = json.loads(raw_body.decode("utf-8"))
    return EgressResponse(
        status_code=int(data.get("status_code", 500)),
        allowed=bool(data.get("allowed", False)),
        reason=str(data.get("reason", "unknown")),
        custody=str(data.get("custody", "escrow_sidecar")),
        headers=dict(data.get("headers") or {}),
        body=dict(data.get("body") or {}),
        error_message=data.get("error_message"),
        scrubbed_count=int(data.get("scrubbed_count", 0)),
        via_sidecar=True,
    )
