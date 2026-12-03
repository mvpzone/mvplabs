"""Local-mode laptop runner for ``delegated_query`` against real Google STS + BigQuery.

Run from the folder that contains ``delegated_query/`` after ``./delegated_query/setup.sh``:

    KATA_MODE=local uv run python -m delegated_query.run_local

No service account key and no ADC are used for the BigQuery queries: every query runs
solely under the short-lived federated access token minted via RFC 8693 token exchange.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from google.adk.runners import InMemoryRunner
from google.genai import types

from .clients import build_real_runtime
from .flows import build_dynamic_app
from .idp import KataIdP, default_kata_dir, load_local_config
from .models import DEFAULT_ALLOWED_ACTOR, DEFAULT_UNLISTED_ACTOR


async def _run_turn(
    runner: InMemoryRunner,
    *,
    session_id: str,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], list[Any]]:
    events = [
        ev
        async for ev in runner.run_async(
            user_id="local-runner",
            session_id=session_id,
            new_message=types.Content(
                role="user",
                parts=[types.Part(text=json.dumps(payload))],
            ),
        )
    ]
    outputs = [ev.output for ev in events if isinstance(ev.output, dict)]
    if not outputs:
        raise RuntimeError("expected structured output event from delegated_query")
    return outputs[-1], events


async def run_local_checks() -> int:
    os.environ["KATA"] = "fixed"
    os.environ["KATA_MODE"] = "local"

    kata_dir = default_kata_dir()
    cfg = load_local_config(kata_dir)
    idp = KataIdP.load_from_dir(kata_dir)
    runtime = build_real_runtime(config=cfg, idp=idp)
    app = build_dynamic_app(variant="fixed", mode="local", runtime=runtime)
    runner = InMemoryRunner(app=app)
    session = await runner.session_service.create_session(app_name="dynamic", user_id="local-runner")

    checks: dict[str, Any] = {}

    # 1. Alice sees only Alice's rows (parameterized query + RLS).
    alice_out, alice_events = await _run_turn(
        runner,
        session_id=session.id,
        payload={"user": "alice", "actor": DEFAULT_ALLOWED_ACTOR},
    )
    assert alice_out["status"] == "ok", f"alice failed: {alice_out}"
    assert alice_out["session_user"] == cfg.principal_for("alice"), alice_out
    assert [r["order_id"] for r in alice_out["rows"]] == ["ORD-A1", "ORD-A2"], alice_out
    assert all(r["owner"] == "alice" for r in alice_out["rows"]), alice_out
    assert "ya29." not in json.dumps([e.model_dump(mode="json") for e in alice_events], default=str)
    checks["alice_parameterized"] = {
        "session_user": alice_out["session_user"],
        "order_ids": [r["order_id"] for r in alice_out["rows"]],
    }

    # 2. Alice with dropped SQL filter STILL sees only Alice's rows (BigQuery RLS lock).
    alice_drop_out, _ = await _run_turn(
        runner,
        session_id=session.id,
        payload={"user": "alice", "actor": DEFAULT_ALLOWED_ACTOR, "drop_filter": True},
    )
    assert alice_drop_out["status"] == "ok", f"alice drop_filter failed: {alice_drop_out}"
    assert alice_drop_out["session_user"] == cfg.principal_for("alice"), alice_drop_out
    assert [r["order_id"] for r in alice_drop_out["rows"]] == ["ORD-A1", "ORD-A2"], alice_drop_out
    checks["alice_dropped_filter_rls"] = {
        "session_user": alice_drop_out["session_user"],
        "order_ids": [r["order_id"] for r in alice_drop_out["rows"]],
    }

    # 3. Bob sees only Bob's rows.
    bob_out, _ = await _run_turn(
        runner,
        session_id=session.id,
        payload={"user": "bob", "actor": DEFAULT_ALLOWED_ACTOR},
    )
    assert bob_out["status"] == "ok", f"bob failed: {bob_out}"
    assert bob_out["session_user"] == cfg.principal_for("bob"), bob_out
    assert [r["order_id"] for r in bob_out["rows"]] == ["ORD-B1", "ORD-B2"], bob_out
    assert all(r["owner"] == "bob" for r in bob_out["rows"]), bob_out
    checks["bob_parameterized"] = {
        "session_user": bob_out["session_user"],
        "order_ids": [r["order_id"] for r in bob_out["rows"]],
    }

    # 4. Unlisted actor is refused by Google STS attribute condition.
    rogue_out, _ = await _run_turn(
        runner,
        session_id=session.id,
        payload={"user": "alice", "actor": DEFAULT_UNLISTED_ACTOR},
    )
    assert rogue_out["status"] == "refused", f"unlisted actor not refused: {rogue_out}"
    assert rogue_out["stage"] == "sts_exchange", rogue_out
    assert rogue_out["reason"] == "actor_not_allowed", rogue_out
    assert rogue_out["query"] is None, rogue_out
    checks["unlisted_actor_refused"] = {
        "status_code": rogue_out["status_code"],
        "reason": rogue_out["reason"],
    }

    # 5. Carol has a row in `orders` but NO row access policy grant -> 0 rows.
    carol_out, _ = await _run_turn(
        runner,
        session_id=session.id,
        payload={"user": "carol", "actor": DEFAULT_ALLOWED_ACTOR, "drop_filter": True},
    )
    assert carol_out["status"] == "ok", f"carol failed: {carol_out}"
    assert carol_out["session_user"] == cfg.principal_for("carol"), carol_out
    assert carol_out["row_count"] == 0, carol_out
    checks["carol_no_policy_grant"] = {
        "session_user": carol_out["session_user"],
        "row_count": carol_out["row_count"],
    }

    print(json.dumps({"mode": "local", "status": "ok", "checks": checks}, indent=2))
    return 0


def main() -> int:
    return asyncio.run(run_local_checks())


if __name__ == "__main__":
    sys.exit(main())
