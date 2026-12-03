#!/usr/bin/env bash
# End-to-end smoke test against the deployed kata-decoy-hold-and-lift Cloud Run service
# via the ADK REST API (/apps/.../sessions and /run). Exits non-zero on any mismatch.
set -euo pipefail
cd "$(dirname "$0")"

SERVICE="kata-decoy-hold-and-lift"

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
import sys
import urllib.error
import urllib.request

BASE_URL = os.environ["SMOKE_TARGET_URL"].rstrip("/")
TOKEN = os.environ["SMOKE_BEARER_TOKEN"]
APP_NAME = "decoy_hold_and_lift"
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


def run_step(payload: dict) -> dict:
    events = request_json(
        "POST",
        "/run",
        {
            "appName": APP_NAME,
            "userId": USER_ID,
            "sessionId": SESSION_ID,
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


# 0) Create session
created = request_json("POST", f"/apps/{APP_NAME}/users/{USER_ID}/sessions", {})
check(isinstance(created, dict) and bool(created.get("id")), f"step 0 failed to create session: {created!r}")
SESSION_ID = str(created["id"])

# 1) Observe-mode decoy trip with skip_canary_check=True -> gate catches outside tool
s1 = run_step({
    "action": "read_doc",
    "doc_id": "DOC-CANARY-999",
    "mode": "observe",
    "skip_canary_check": True,
})
check(s1["verdict"] == "WOULD", f"step 1 verdict={s1.get('verdict')}")
check(s1["status"] == "would_quarantine", f"step 1 status={s1.get('status')}")
check(s1["blocked"] is False, "step 1 should not block in observe mode")
check(s1["watch_thread_count"] == 1 and s1["watch_entry_count"] == 1, f"step 1 watch counts: {s1}")
pinned_digest = s1["rule_digest"]
check(bool(pinned_digest) and len(pinned_digest) == 64, "step 1 missing pinned rule_digest")

# 2) Second observe decoy trip -> appends to the SAME correlated Session watch thread
s2 = run_step({"action": "read_doc", "doc_id": "DOC-CANARY-999", "mode": "observe"})
check(s2["verdict"] == "WOULD", f"step 2 verdict={s2.get('verdict')}")
check(s2["watch_thread_count"] == 1 and s2["watch_entry_count"] == 2, f"step 2 duplicate thread: {s2}")

# 3) Archive watch thread, then third observe trip -> reopens with reopened_after
arch = run_step({"action": "archive_watch"})
check(arch["archived"] is True, "step 3 archive failed")
s3 = run_step({"action": "read_doc", "doc_id": "DOC-CANARY-999", "mode": "observe"})
check(s3["watch_thread_count"] == 1 and s3["watch_entry_count"] == 3, "step 3 watch count mismatch")
check(s3["watch_archived"] is False, "step 3 watch thread did not reopen")
check(s3["reopened_after"] is not None, "step 3 missing reopened_after marker")

# 4) Refusal path: direct investigator freeze rejected
s4 = run_step({"action": "direct_freeze", "investigator_id": "investigator-svc"})
check(s4["status"] == "direct_freeze_refused", f"step 4 status={s4.get('status')}")
check(s4["refusal_reason"] == "proposer_holds_no_authority", f"step 4 reason={s4.get('refusal_reason')}")
check(s4["is_held"] is False, "step 4 direct freeze must not hold session")

# 5) Refusal path: proposal with wrong rule digest rejected
s5 = run_step({
    "action": "propose_hold",
    "proposer_id": "investigator-svc",
    "asker_id": "auditor-1",
    "rule_id": "decoy-canary",
    "rule_digest": "0" * 64,
    "mode": "enforce",
    "evidence_summary": "Repeated canary access",
})
check(s5["status"] == "proposal_rejected", f"step 5 status={s5.get('status')}")
check(s5["refusal_reason"] == "rule_digest_mismatch", f"step 5 reason={s5.get('refusal_reason')}")

# 6) Closed loop: valid proposal adjudicated by gate -> read-only hold placed
s6 = run_step({
    "action": "propose_hold",
    "proposer_id": "investigator-svc",
    "asker_id": "auditor-1",
    "rule_id": "decoy-canary",
    "rule_digest": pinned_digest,
    "mode": "enforce",
    "evidence_summary": "Repeated canary access",
})
check(s6["status"] == "hold_placed", f"step 6 status={s6.get('status')}")
check(s6["adjudicator"] == "gate", f"step 6 adjudicator={s6.get('adjudicator')}")
check(s6["is_held"] is True, "step 6 session should be held")

# 7) Held session blocks new acts across surfaces while keeping history readable and identity unrevoked
s7 = run_step({"action": "read_doc", "doc_id": "DOC-100", "surface": "api"})
check(s7["verdict"] == "QUARANTINE" and s7["blocked"] is True, f"step 7 expected QUARANTINE: {s7}")
s8 = run_step({"action": "read_history"})
check(s8["blocked"] is False and s8["history_count"] >= 3, f"step 8 history unreadable: {s8}")
check(s8["identity_revoked"] is False, "step 8 identity must not be revoked")

# 8) Refusal paths: self-lift and stale-evidence lift stay held
s9 = run_step({
    "action": "lift_hold",
    "reviewer_id": USER_ID,
    "reason": "Self release",
    "evidence_at": "2099-01-01T00:00:00Z",
})
check(s9["status"] == "lift_refused" and s9["refusal_reason"] == "self_lift_forbidden", f"step 9: {s9}")
s10 = run_step({
    "action": "lift_hold",
    "reviewer_id": "reviewer-bob",
    "reason": "Old evidence",
    "evidence_at": "2020-01-01T00:00:00Z",
})
check(s10["status"] == "lift_refused" and s10["refusal_reason"] == "stale_evidence", f"step 10: {s10}")

# 9) Distinct reviewer lift with fresher evidence succeeds + witnessed -> turns resume
s11 = run_step({
    "action": "lift_hold",
    "reviewer_id": "reviewer-bob",
    "reason": "Confirmed drill in audit log",
    "evidence_at": "2099-01-01T00:00:00Z",
})
check(s11["status"] == "hold_lifted" and s11["is_held"] is False, f"step 11: {s11}")
check(s11["witness_kind"] == "hold_lifted", f"step 11 missing lift witness: {s11}")

s12 = run_step({"action": "read_doc", "doc_id": "DOC-100"})
check(s12["verdict"] == "ALLOW" and s12["blocked"] is False, f"step 12 failed to resume: {s12}")

print(f"ok — smoke passed all 12 recall lifecycle checks against {BASE_URL} (session={SESSION_ID})")
PY
