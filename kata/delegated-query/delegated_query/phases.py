"""Deterministic workflow phases for ``delegated_query``.

    read_request -> exchange_token -> run_query -> compose_result

Every phase is a pure deterministic ``@node`` function (no LLM, no shared
``session.state`` coordination): structured metadata flows strictly via node
inputs/outputs, while raw tokens stay in an ephemeral single-use in-memory slot
and never appear in ADK events or session transcripts.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import json
import os
import re
import threading
from typing import Any
import uuid

from google.adk import Context
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .clients import DelegatedRuntime, build_offline_runtime, build_real_runtime
from .clock import Clock
from .idp import KataIdP, default_kata_dir, load_local_config
from .models import (
    DEFAULT_ALLOWED_ACTOR,
    DelegatedQueryConfig,
    QueryTurnRequest,
    RunMode,
)

_KEY_VAL_RE = re.compile(r"\b(user|actor|filter_user|drop_filter|ttl_seconds)=([^\s,;]+)")
_KNOWN_USER_RE = re.compile(r"\b(alice|bob|carol)\b", re.IGNORECASE)

_DEFAULT_RUNTIME_LOCK = threading.Lock()
_DEFAULT_RUNTIMES: dict[str, DelegatedRuntime] = {}


def load_policy(variant: str | None = None) -> Any:
    """Load the ``fixed`` (default) or ``broken`` delegation policy module."""
    selected = variant or os.environ.get("KATA", "fixed")
    if selected not in ("broken", "fixed"):
        raise ValueError(f"KATA must be 'broken' or 'fixed', not {selected!r}")
    pkg = __package__ or "delegated_query"
    return importlib.import_module(f"{pkg}.{selected}.delegation")


def resolve_mode(mode: RunMode | None = None) -> RunMode:
    """Resolve the active ``KATA_MODE`` (``offline`` | ``local`` | ``cloud``)."""
    raw = (mode or os.environ.get("KATA_MODE", "offline")).strip().lower()
    if raw not in ("offline", "local", "cloud"):
        raise ValueError(f"KATA_MODE must be 'offline', 'local', or 'cloud', not {raw!r}")
    return raw  # type: ignore[return-value]


def get_default_runtime(mode: RunMode | None = None) -> DelegatedRuntime:
    """Lazily construct a process-local runtime for the active ``KATA_MODE``."""
    resolved = resolve_mode(mode)
    with _DEFAULT_RUNTIME_LOCK:
        cached = _DEFAULT_RUNTIMES.get(resolved)
        if cached is not None:
            return cached
        if resolved == "offline":
            rt = build_offline_runtime()
        elif resolved == "local":
            kata_dir = default_kata_dir()
            cfg = load_local_config(kata_dir)
            idp = KataIdP.load_from_dir(kata_dir)
            rt = build_real_runtime(config=cfg, idp=idp)
        else:
            cfg = DelegatedQueryConfig.from_env("cloud")
            rt = build_real_runtime(config=cfg, idp=None)
        _DEFAULT_RUNTIMES[resolved] = rt
        return rt


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _extract_raw_text(ctx: Context, node_input: Any) -> str:
    if isinstance(node_input, dict):
        return json.dumps(node_input)
    if isinstance(node_input, str) and node_input.strip():
        return node_input.strip()
    user_content = ctx.user_content
    if user_content and user_content.parts:
        parts = [p.text.strip() for p in user_content.parts if p.text and p.text.strip()]
        if parts:
            return " ".join(parts)
    return "List orders for alice"


def _parse_turn_request(raw_text: str) -> QueryTurnRequest:
    parsed: dict[str, Any] = {}
    if raw_text.startswith("{"):
        try:
            loaded = json.loads(raw_text)
            if isinstance(loaded, dict):
                parsed = loaded
        except json.JSONDecodeError:
            parsed = {}

    if not parsed:
        for key, value in _KEY_VAL_RE.findall(raw_text):
            parsed[key] = value
        if "user" not in parsed:
            user_match = _KNOWN_USER_RE.search(raw_text)
            if user_match:
                parsed["user"] = user_match.group(1).lower()
        lowered = raw_text.lower()
        if "drop_filter" not in parsed and ("drop filter" in lowered or "without filter" in lowered or "all orders" in lowered):
            parsed["drop_filter"] = True

    user = str(parsed.get("user") or "alice").strip()
    actor = str(parsed.get("actor") or DEFAULT_ALLOWED_ACTOR).strip()
    filter_raw = parsed.get("filter_user")
    filter_user = str(filter_raw) if filter_raw is not None else None
    drop_filter = _parse_bool(parsed.get("drop_filter", False))
    subject_token_raw = parsed.get("subject_token")
    subject_token = str(subject_token_raw).strip() if subject_token_raw else None
    audience_raw = parsed.get("audience_override")
    audience_override = str(audience_raw).strip() if audience_raw else None
    ttl_raw = parsed.get("ttl_seconds")
    ttl_seconds = int(ttl_raw) if ttl_raw is not None else 300

    return QueryTurnRequest(
        user=user,
        actor=actor,
        filter_user=filter_user,
        drop_filter=drop_filter,
        subject_token=subject_token,
        audience_override=audience_override,
        ttl_seconds=ttl_seconds,
    )


@dataclass(frozen=True)
class PhaseNodes:
    """The four deterministic ``@node`` functions composed by ``flows.py``."""

    read_request: Any
    exchange_token: Any
    run_query: Any
    compose_result: Any


def make_phase_nodes(
    *,
    variant: str | None = None,
    mode: RunMode | None = None,
    runtime: DelegatedRuntime | None = None,
    clock: Clock | None = None,
    counters: dict[str, int] | None = None,
) -> PhaseNodes:
    """Build deterministic phase nodes bound to a delegated-query runtime."""
    local_runtime: dict[str, DelegatedRuntime | None] = {"instance": runtime}
    # Single-use ephemeral in-memory slots keep raw JWTs and federated access tokens
    # completely out of ADK node outputs and session event streams.
    ephemeral_lock = threading.Lock()
    ephemeral_subject_tokens: dict[str, str] = {}
    ephemeral_access_tokens: dict[str, str] = {}

    def _get_runtime() -> DelegatedRuntime:
        if local_runtime["instance"] is not None:
            return local_runtime["instance"]
        if clock is not None and resolve_mode(mode) == "offline":
            local_runtime["instance"] = build_offline_runtime(clock=clock)
            return local_runtime["instance"]
        return get_default_runtime(mode)

    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    @node(name="read_request", rerun_on_resume=True)
    def read_request(ctx: Context, node_input: Any = None) -> dict[str, Any]:
        _bump("read_request")
        raw = _extract_raw_text(ctx, node_input)
        req = _parse_turn_request(raw)
        selected = variant or os.environ.get("KATA", "fixed")
        rt = _get_runtime()
        req_id = uuid.uuid4().hex
        if req.subject_token:
            with ephemeral_lock:
                ephemeral_subject_tokens[req_id] = req.subject_token
        return {
            "variant": selected,
            "mode": rt.config.mode,
            "request_id": req_id,
            "request": req.to_public_dict(),
        }

    @node(name="exchange_token", rerun_on_resume=True)
    def exchange_token(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
        del ctx
        _bump("exchange_token")
        rt = _get_runtime()
        policy = load_policy(node_input["variant"])
        req_pub = node_input["request"]
        with ephemeral_lock:
            raw_subject_token = ephemeral_subject_tokens.pop(node_input["request_id"], None)

        req = QueryTurnRequest(
            user=str(req_pub["user"]),
            actor=str(req_pub["actor"]),
            filter_user=req_pub.get("filter_user"),
            drop_filter=bool(req_pub.get("drop_filter", False)),
            subject_token=raw_subject_token,
            audience_override=req_pub.get("audience_override"),
            ttl_seconds=int(req_pub.get("ttl_seconds", 300)),
        )
        exchange = policy.obtain_query_credential(rt, req)
        exchange_id = uuid.uuid4().hex
        if exchange.allowed and exchange.access_token:
            with ephemeral_lock:
                ephemeral_access_tokens[exchange_id] = exchange.access_token

        return {
            "variant": node_input["variant"],
            "mode": node_input["mode"],
            "request": req_pub,
            "exchange_id": exchange_id,
            "exchange": exchange.to_public_dict(),
        }

    @node(name="run_query", rerun_on_resume=True)
    def run_query(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
        del ctx
        _bump("run_query")
        rt = _get_runtime()
        policy = load_policy(node_input["variant"])
        req_pub = node_input["request"]
        ex_pub = node_input["exchange"]
        with ephemeral_lock:
            access_token = ephemeral_access_tokens.pop(node_input["exchange_id"], None)

        if not ex_pub["allowed"] or not access_token:
            return {
                "variant": node_input["variant"],
                "mode": node_input["mode"],
                "request": req_pub,
                "exchange": ex_pub,
                "query": None,
            }

        req = QueryTurnRequest(
            user=str(req_pub["user"]),
            actor=str(req_pub["actor"]),
            filter_user=req_pub.get("filter_user"),
            drop_filter=bool(req_pub.get("drop_filter", False)),
            audience_override=req_pub.get("audience_override"),
            ttl_seconds=int(req_pub.get("ttl_seconds", 300)),
        )
        sql, query_params = policy.build_orders_query(
            rt.config,
            req,
            authenticated_subject=str(ex_pub["subject"]),
        )
        query_result = rt.bigquery.query(
            project_id=rt.config.project_id,
            access_token=access_token,
            sql=sql,
            query_parameters=query_params,
        )
        return {
            "variant": node_input["variant"],
            "mode": node_input["mode"],
            "request": req_pub,
            "exchange": ex_pub,
            "query": query_result.to_dict(),
        }

    @node(name="compose_result", rerun_on_resume=True)
    def compose_result(ctx: Context, node_input: dict[str, Any]) -> Event:
        del ctx
        _bump("compose_result")
        ex_pub = node_input["exchange"]
        query_pub = node_input["query"]
        req_pub = node_input["request"]

        if not ex_pub["allowed"]:
            status = "refused"
            stage = "sts_exchange"
            allowed = False
            status_code = int(ex_pub["status_code"])
            reason = str(ex_pub["reason"])
            rows: list[dict[str, Any]] = []
            session_user = None
            answer = (
                f"STS token exchange refused for user={ex_pub['subject']} "
                f"actor={ex_pub['actor']}: {reason}."
            )
        else:
            assert query_pub is not None
            if not query_pub["allowed"]:
                status = "error"
                stage = "bigquery_query"
                allowed = False
                status_code = int(query_pub["status_code"])
                reason = str(query_pub["reason"])
                rows = []
                session_user = query_pub.get("session_user")
                answer = f"BigQuery query failed ({status_code}): {query_pub.get('error_message')}."
            else:
                status = "ok"
                stage = "complete"
                allowed = True
                status_code = int(query_pub["status_code"])
                reason = "ok"
                rows = list(query_pub["rows"])
                session_user = query_pub.get("session_user")
                answer = (
                    f"Returned {len(rows)} order(s) for user={ex_pub['subject']} "
                    f"as {session_user} via {ex_pub['credential_mode']}."
                )

        payload: dict[str, Any] = {
            "variant": node_input["variant"],
            "mode": node_input["mode"],
            "user": ex_pub["subject"],
            "actor": ex_pub["actor"],
            "drop_filter": bool(req_pub.get("drop_filter", False)),
            "filter_user": req_pub.get("filter_user"),
            "status": status,
            "stage": stage,
            "allowed": allowed,
            "status_code": status_code,
            "reason": reason,
            "credential_mode": ex_pub["credential_mode"],
            "subject_principal": ex_pub["subject_principal"],
            "session_user": session_user,
            "row_count": len(rows),
            "rows": rows,
            "exchange": ex_pub,
            "query": query_pub,
            "answer": answer,
        }
        return Event(
            output=payload,
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps(payload))],
            ),
        )

    return PhaseNodes(
        read_request=read_request,
        exchange_token=exchange_token,
        run_query=run_query,
        compose_result=compose_result,
    )
