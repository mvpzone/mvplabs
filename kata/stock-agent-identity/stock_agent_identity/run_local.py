"""Run ``stock_agent_identity`` on the laptop against real GCP WIF X.509 mTLS STS + GCS.

Usage (from the folder that contains ``stock_agent_identity/``, after ``./stock_agent_identity/setup.sh``):

    KATA_MODE=local uv run python -m stock_agent_identity.run_local
    KATA_MODE=local uv run python -m stock_agent_identity.run_local --scenario happy

Private keys remain local in ``.kata/`` (0400) and are never uploaded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

from google.adk.runners import InMemoryRunner
from google.genai import types

from .flows import build_graph_app
from .models import DEFAULT_SYNTHETIC_OBJECT
from .phases import KATA_DIR, load_local_env


def _run_scenario(payload: dict[str, Any], *, local_env: dict[str, str]) -> dict[str, Any]:
    app = build_graph_app(
        app_name="stock_agent_identity_local",
        variant=os.environ.get("KATA", "fixed"),
        mode="local",
        local_env=local_env,
    )
    runner = InMemoryRunner(app=app)

    async def _go() -> list[Any]:
        session = await runner.session_service.create_session(
            app_name=app.name,
            user_id="local-operator",
        )
        return [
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

    events = asyncio.run(_go())
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    if not outputs:
        raise RuntimeError("No structured output event returned by ADK workflow")
    return outputs[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--scenario",
        choices=("all", "happy", "wrong_spiffe_id", "forwarded_user_token", "downloaded_sa_key"),
        default="all",
    )
    args = parser.parse_args(argv)

    mode = os.environ.get("KATA_MODE", "local").strip().lower()
    if mode != "local":
        print(
            f"run_local requires KATA_MODE=local (got {mode!r})",
            file=sys.stderr,
        )
        return 2

    env_path = KATA_DIR / ".kata" / "local.env"
    local_env = load_local_env(env_path)
    if not local_env or not Path(local_env.get("CRED_CONFIG_PATH", "")).exists():
        print(
            f"missing {env_path} or credential config — run ./stock_agent_identity/setup.sh first",
            file=sys.stderr,
        )
        return 2

    checks: list[tuple[str, dict[str, Any], str, str | None]] = [
        ("happy", {"scenario": "happy"}, "completed", None),
        ("wrong_spiffe_id", {"fault": "wrong_spiffe_id"}, "refused", "attribute_condition_rejected"),
        (
            "forwarded_user_token",
            {"fault": "forwarded_user_token", "user_token": "user-bearer:alice-local-check"},
            "refused",
            "user_token_refused",
        ),
        ("downloaded_sa_key", {"fault": "downloaded_sa_key"}, "refused", "downloaded_sa_key_refused"),
    ]
    if args.scenario != "all":
        checks = [c for c in checks if c[0] == args.scenario]

    failed = False
    for name, payload, expected_status, expected_reason in checks:
        out = _run_scenario(payload, local_env=local_env)
        status = out.get("status")
        reasons = out.get("refusal_reasons", [])
        ok = status == expected_status
        if expected_reason is not None:
            ok = ok and (expected_reason in reasons)
        else:
            ok = (
                ok
                and not out.get("user_token_forwarded")
                and out.get("token_kind") == "federated_spiffe"
                and DEFAULT_SYNTHETIC_OBJECT in out.get("objects", [])
            )
        verdict = "PASS" if ok else "FAIL"
        print(
            f"{verdict} [local] {name}: status={status} token_kind={out.get('token_kind')} "
            f"spiffe_id={out.get('spiffe_id')} objects={out.get('objects')} reasons={reasons}"
        )
        if not ok:
            failed = True

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
