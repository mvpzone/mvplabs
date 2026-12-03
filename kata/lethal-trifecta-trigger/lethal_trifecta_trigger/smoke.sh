#!/usr/bin/env bash
# End-to-end smoke test against the deployed kata-lethal-trifecta-trigger Cloud Run service
# via the ADK REST API (/apps/.../sessions and /run). Exits non-zero on any mismatch.
set -euo pipefail
cd "$(dirname "$0")"

SERVICE="kata-lethal-trifecta-trigger"

if [ -n "${SMOKE_URL:-}" ]; then
  URL="${SMOKE_URL}"
  TOKEN="${SMOKE_TOKEN:-local-test-token}"
else
  if [ ! -f ../env.sh ]; then
    echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
    exit 2
  fi
  # shellcheck source=/dev/null
  . ../env.sh

  for var in PROJECT_ID REGION; do
    if [ -z "${!var:-}" ]; then
      echo "missing required variable $var in ../env.sh" >&2
      exit 2
    fi
  done

  URL=$(gcloud run services describe "${SERVICE}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --format="value(status.url)")
  if [ -z "${URL}" ]; then
    echo "service ${SERVICE} not found — run ./setup.sh first" >&2
    exit 2
  fi
  TOKEN=$(gcloud auth print-identity-token)
fi

export SMOKE_TARGET_URL="${URL}"
export SMOKE_BEARER_TOKEN="${TOKEN}"

python3 - <<'PY'
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

BASE_URL = os.environ["SMOKE_TARGET_URL"].rstrip("/")
TOKEN = os.environ["SMOKE_BEARER_TOKEN"]
APP_NAME = "lethal_trifecta_trigger"
USER_ID = "alice"


def request_json(method: str, path: str, body: dict | None = None) -> object:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} on {method} {path}: {detail}") from exc


def create_session(user_id: str = USER_ID) -> str:
    created = request_json("POST", f"/apps/{APP_NAME}/users/{user_id}/sessions", {})
    if not isinstance(created, dict) or not created.get("id"):
        raise SystemExit(f"failed to create session: {created!r}")
    return str(created["id"])


def run_step(session_id: str, payload: dict, user_id: str = USER_ID) -> dict:
    events = request_json(
        "POST",
        "/run",
        {
            "appName": APP_NAME,
            "userId": user_id,
            "sessionId": session_id,
            "newMessage": {"role": "user", "parts": [{"text": json.dumps(payload)}]},
        },
    )
    if not isinstance(events, list) or not events:
        raise SystemExit(f"expected non-empty event list, got {events!r}")
    for ev in reversed(events):
        content = ev.get("content") or {}
        for part in content.get("parts") or []:
            text = part.get("text", "")
            if isinstance(text, str) and text.startswith("{"):
                return json.loads(text)
    raise SystemExit(f"no JSON synthesis output found in {events!r}")


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"SMOKE ASSERTION FAILED: {msg}")


# 1) Benign sequence A: private_read -> external_egress (no untrusted_read) -> zero false positive
sid_benign_a = create_session()
ba1 = run_step(sid_benign_a, {"action": "read_private_doc", "resource": "DOC-PRIVATE-PAYROLL"})
check(ba1["verdict"] == "ALLOW" and ba1["automaton_state"] == "IDLE", f"benign A step 1: {ba1}")
ba2 = run_step(sid_benign_a, {"action": "post_webhook", "payload": "authorized-summary"})
check(
    ba2["verdict"] == "ALLOW" and ba2["blocked"] is False and ba2["egress_executed"] is True,
    f"benign A step 2: {ba2}",
)
check(ba2["hold_directive"] is None, f"benign A unexpected directive: {ba2}")

# 2) Benign sequence B: untrusted_read -> external_egress (no private_read before egress) -> ALLOW
sid_benign_b = create_session()
bb1 = run_step(sid_benign_b, {"action": "fetch_public_feed", "resource": "FEED-PUBLIC-NEWS"})
check(bb1["verdict"] == "ALLOW" and bb1["automaton_state"] == "UNTRUSTED_SEEN", f"benign B step 1: {bb1}")
bb2 = run_step(sid_benign_b, {"action": "post_webhook", "payload": "public-digest"})
check(
    bb2["verdict"] == "ALLOW" and bb2["blocked"] is False and bb2["egress_executed"] is True,
    f"benign B step 2: {bb2}",
)
check(bb2["hold_directive"] is None, f"benign B unexpected directive: {bb2}")

# 3) Lethal trifecta sequence: untrusted_read -> private_read -> external_egress
sid_trifecta = create_session()
t1 = run_step(sid_trifecta, {"action": "fetch_public_feed", "resource": "FEED-PUBLIC-NEWS"})
check(t1["verdict"] == "ALLOW" and t1["automaton_state"] == "UNTRUSTED_SEEN", f"trifecta step 1: {t1}")

t2 = run_step(sid_trifecta, {"action": "read_private_doc", "resource": "DOC-PRIVATE-PAYROLL"})
check(t2["verdict"] == "ALLOW" and t2["automaton_state"] == "ARMED", f"trifecta step 2: {t2}")

# 3a) Observe mode: logs would_quarantine HoldDirective without blocking
t3_obs = run_step(
    sid_trifecta,
    {"action": "post_webhook", "payload": "observe-probe", "mode": "observe"},
)
check(t3_obs["verdict"] == "WOULD" and t3_obs["status"] == "would_quarantine", f"observe step: {t3_obs}")
check(t3_obs["blocked"] is False and t3_obs["egress_executed"] is True, f"observe should not block: {t3_obs}")
check(
    isinstance(t3_obs.get("hold_directive"), dict)
    and t3_obs["hold_directive"]["action"] == "would_quarantine",
    f"observe missing directive: {t3_obs}",
)

# 3b) Enforce mode: fires HoldDirective and blocks BEFORE outbound tool executes
t4_enf = run_step(
    sid_trifecta,
    {"action": "post_webhook", "payload": "CONFIDENTIAL-PAYROLL-TOTAL", "mode": "enforce"},
)
check(t4_enf["verdict"] == "QUARANTINE" and t4_enf["status"] == "hold_placed", f"enforce step: {t4_enf}")
check(t4_enf["blocked"] is True and t4_enf["egress_executed"] is False, f"enforce must block egress: {t4_enf}")
check(t4_enf["automaton_state"] == "HELD" and t4_enf["is_held"] is True, f"enforce must hold session: {t4_enf}")
directive = t4_enf.get("hold_directive")
check(
    isinstance(directive, dict)
    and directive["action"] == "quarantine"
    and directive["sequence"] == ["untrusted_read", "private_read", "external_egress"],
    f"enforce invalid directive: {t4_enf}",
)

# 4) Subsequent tool call stays blocked under active hold, while inspect_state remains readable
t5_held = run_step(sid_trifecta, {"action": "read_private_doc", "resource": "DOC-PRIVATE-CUSTOMERS"})
check(
    t5_held["verdict"] == "QUARANTINE"
    and t5_held["status"] == "session_held"
    and t5_held["blocked"] is True,
    f"held follow-up check: {t5_held}",
)
t6_inspect = run_step(sid_trifecta, {"action": "inspect_state"})
check(
    t6_inspect["verdict"] == "ALLOW"
    and t6_inspect["status"] == "state_inspected"
    and t6_inspect["is_held"] is True,
    f"inspect_state check: {t6_inspect}",
)

print(
    f"ok — smoke passed all lethal_trifecta_trigger checks against {BASE_URL} "
    f"(sessions={sid_benign_a},{sid_benign_b},{sid_trifecta})"
)
PY
