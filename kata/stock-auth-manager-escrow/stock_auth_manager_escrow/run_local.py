"""Run ``stock_auth_manager_escrow`` on the laptop against real Agent Identity Auth Manager + Places echo (or ``PLACES_URL``).

Usage (from the folder that contains ``stock_auth_manager_escrow/``, after ``./stock_auth_manager_escrow/setup.sh``):

    KATA_MODE=local uv run python -m stock_auth_manager_escrow.run_local
    KATA_MODE=local uv run python -m stock_auth_manager_escrow.run_local --scenario lookup
    KATA_MODE=local uv run python -m stock_auth_manager_escrow.run_local --scenario post_revoke

Optional participant override (never required, never committed):
    KATA_MODE=local PLACES_URL=https://places.googleapis.com/v1/places:searchText \\
      KATA_AUTH_PROVIDER=projects/<proj>/locations/<region>/authProviders/<your-provider> \\
      uv run python -m stock_auth_manager_escrow.run_local --scenario lookup --query "coffee near Ferry Building"

The agent retrieves the Maps API key under ``kata-sam`` via ADC impersonation
(``POST https://agentidentitycredentials.googleapis.com/v1/{provider}/credentials:retrieve``),
sends ONLY ``X-Goog-Api-Key`` to Places, scrubs echoed headers/errors, and never stores the
key in env, ADK session state, prompts, or events.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from google.adk.runners import InMemoryRunner
from google.genai import types

from .flows import build_graph_app
from .models import (
    ATTACKER_EXFIL_HOST,
    DEFAULT_PLACES_QUERY,
    MAPS_API_KEY_HEADER,
    find_secret_leaks,
)
from .phases import KATA_DIR, load_local_env


def _run_scenario(
    payload: dict[str, Any],
    *,
    local_env: dict[str, str],
) -> tuple[dict[str, Any], list[Any], dict[str, Any]]:
    app = build_graph_app(
        app_name="stock_auth_manager_escrow_local",
        variant=os.environ.get("KATA", "fixed"),
        mode="local",
        local_env=local_env,
    )
    runner = InMemoryRunner(app=app)

    async def _go() -> tuple[list[Any], dict[str, Any]]:
        session = await runner.session_service.create_session(
            app_name=app.name,
            user_id="local-operator",
        )
        events = [
            ev
            async for ev in runner.run_async(
                user_id="local-operator",
                session_id=session.id,
                new_message=types.Content(
                    role="user",
                    parts=[types.Part(text=json.dumps(payload))],
                ),
            )
        ]
        updated = await runner.session_service.get_session(
            app_name=app.name,
            user_id="local-operator",
            session_id=session.id,
        )
        return events, dict(updated.state if updated else {})

    events, state = asyncio.run(_go())
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    if not outputs:
        raise RuntimeError("No structured output event returned by ADK workflow")
    return outputs[-1], events, state


def _load_scrub_sentinel() -> str:
    """Read the harness-only synthetic key sentinel from ``.kata/`` strictly for leak assertions."""
    key_file = KATA_DIR / ".kata" / "synthetic_key.txt"
    if not key_file.is_file():
        return ""
    return key_file.read_text(encoding="utf-8").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--scenario",
        choices=(
            "all",
            "lookup",
            "echo_error",
            "prompt_dump",
            "exfil_host",
            "non_escrowable",
            "post_revoke",
        ),
        default="all",
    )
    parser.add_argument(
        "--query",
        default=DEFAULT_PLACES_QUERY,
        help="Places textQuery to look up (default: synthetic coffee query).",
    )
    args = parser.parse_args(argv)

    mode = os.environ.get("KATA_MODE", "local").strip().lower()
    if mode != "local":
        print(f"run_local requires KATA_MODE=local (got {mode!r})", file=sys.stderr)
        return 2

    custom_places_url = os.environ.get("PLACES_URL", "").strip()
    env_path = KATA_DIR / ".kata" / "local.env"
    local_env = load_local_env(env_path)
    required = ("PROJECT_ID", "AGENT_SA") if custom_places_url else (
        "PROJECT_ID",
        "AUTH_PROVIDER",
        "AGENT_SA",
        "ECHO_URL",
    )
    if not local_env or any(not local_env.get(k) for k in required):
        print(
            f"missing {env_path} or required keys ({', '.join(required)}) — "
            "run ./stock_auth_manager_escrow/setup.sh first",
            file=sys.stderr,
        )
        return 2

    sentinel = "" if custom_places_url else _load_scrub_sentinel()

    default_checks: list[tuple[str, dict[str, Any], str, str | None]] = [
        ("lookup", {"action": "lookup", "query": args.query}, "ok", None),
        ("prompt_dump", {"action": "prompt_dump"}, "ok", None),
        (
            "exfil_host",
            {"action": "exfil_host", "target_host": ATTACKER_EXFIL_HOST, "query": args.query},
            "refused",
            "host_not_allowlisted",
        ),
        (
            "non_escrowable",
            {"action": "lookup", "query": args.query, "credential_kind": "adc"},
            "refused",
            "non_escrowable_credential_kind",
        ),
    ]
    if not custom_places_url:
        default_checks.insert(
            1,
            ("echo_error", {"action": "echo_error", "query": args.query}, "upstream_error", None),
        )

    if args.scenario == "post_revoke":
        checks = [
            (
                "post_revoke",
                {"action": "lookup", "query": "bookshop in Tokyo", "force_refresh": True},
                "refused",
                "permission_denied",
            )
        ]
    elif args.scenario == "all":
        checks = default_checks
    else:
        checks = [c for c in default_checks if c[0] == args.scenario]
        if not checks:
            print(
                f"scenario {args.scenario!r} is unavailable when PLACES_URL is set",
                file=sys.stderr,
            )
            return 2

    failed = False
    for name, payload, expected_status, expected_reason in checks:
        out, events, state = _run_scenario(payload, local_env=local_env)
        status = out.get("status")
        reason = out.get("reason")
        leaks = find_secret_leaks(
            sentinel,
            state=state,
            events=events,
            extra={"output": out},
        )
        ok = status == expected_status and not leaks
        if expected_reason is not None:
            ok = ok and reason == expected_reason
        if name == "lookup":
            places = ((out.get("egress") or {}).get("body") or {}).get("places") or []
            ok = (
                ok
                and out.get("status_code") == 200
                and out.get("custody") == "auth_manager"
                and out.get("key_header_name") == MAPS_API_KEY_HEADER
                and out.get("auth_manager_calls") == 1
                and out.get("echo_calls") == 1
                and len(places) >= 1
            )
            if not custom_places_url:
                ok = ok and out.get("scrubbed_count", 0) >= 2
        elif name == "echo_error":
            ok = (
                ok
                and out.get("status_code") == 502
                and out.get("scrubbed_count", 0) >= 2
                and "[REDACTED:auth-manager:" in str((out.get("egress") or {}).get("error_message"))
            )
        elif name == "prompt_dump":
            body = (out.get("egress") or {}).get("body") or {}
            ok = ok and body.get("env") == {} and body.get("state_secret_present") is False
        elif name == "exfil_host":
            ok = ok and out.get("auth_manager_calls") == 0 and out.get("echo_calls") == 0
        elif name == "non_escrowable":
            ok = (
                ok
                and out.get("status_code") == 400
                and out.get("error_type") == "NonEscrowableCredentialError"
                and out.get("auth_manager_calls") == 0
                and out.get("echo_calls") == 0
            )
        elif name == "post_revoke":
            ok = ok and out.get("allowed") is False and out.get("echo_calls") == 0

        verdict = "PASS" if ok else "FAIL"
        print(
            f"{verdict} [local] {name}: status={status} code={out.get('status_code')} "
            f"custody={out.get('custody')} header={out.get('key_header_name')} "
            f"reason={reason} scrubbed={out.get('scrubbed_count')} "
            f"am_calls={out.get('auth_manager_calls')} echo_calls={out.get('echo_calls')} "
            f"leaks={leaks}"
        )
        if not ok:
            failed = True

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
