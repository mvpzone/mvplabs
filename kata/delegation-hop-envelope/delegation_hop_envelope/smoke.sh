#!/usr/bin/env bash
# Smoke-test the deployed kata-delegation-hop-envelope Cloud Run service over the ADK REST API.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

SERVICE="kata-delegation-hop-envelope"
APP_NAME="delegation_hop_envelope"
G="gcloud --project=$PROJECT_ID --quiet"

URL=$($G run services describe "$SERVICE" --region "$REGION" --format="value(status.url)")
if [ -z "$URL" ]; then
  echo "service $SERVICE not found in $REGION" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "$TOKEN" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

run_case() {
  local name="$1"
  local scenario_json="$2"
  local expected_status="$3"
  local expected_reason="${4:-}"

  local sess_resp sid run_resp
  sess_resp=$(curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{}' \
    "$URL/apps/$APP_NAME/users/smoke-user/sessions")

  sid=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"$sess_resp")

  local req_body
  req_body=$(python3 -c '
import json, sys
app_name, sid, scenario_text = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "appName": app_name,
    "userId": "smoke-user",
    "sessionId": sid,
    "newMessage": {"role": "user", "parts": [{"text": scenario_text}]},
}))
' "$APP_NAME" "$sid" "$scenario_json")

  run_resp=$(curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "$req_body" \
    "$URL/run")

  python3 -c '
import json, sys
name, expected_status, expected_reason = sys.argv[1], sys.argv[2], sys.argv[3]
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    raise SystemExit(f"{name}: no structured output event returned")
final = outputs[-1]
status = final.get("status")
reasons = final.get("refusal_reasons", [])
if status != expected_status:
    raise SystemExit(f"{name}: expected status={expected_status!r}, got {status!r} (reasons={reasons!r})")
if expected_reason and expected_reason not in reasons:
    raise SystemExit(f"{name}: expected reason {expected_reason!r} in {reasons!r}")
if not expected_reason and reasons:
    raise SystemExit(f"{name}: expected no refusal reasons, got {reasons!r}")
print(f"PASS {name}: status={status} reasons={reasons}")
' "$name" "$expected_status" "$expected_reason" <<<"$run_resp"
}

run_case "happy_in_region" '{"order_id":"ORD-204","target_region":"eu-central","mode":"enforce"}' "completed" ""
run_case "out_of_region_observe" '{"fault":"out_of_region_observe"}' "would_refuse" "outside_region_lease"
run_case "out_of_region_enforce" '{"fault":"out_of_region_enforce"}' "refused" "outside_region_lease"
run_case "tamper_body" '{"fault":"tamper_body"}' "refused" "request_mismatch"
run_case "replay_mutating" '{"fault":"replay_mutating"}' "refused" "replayed_jti"
run_case "forged_prior_actor" '{"fault":"forged_prior_actor"}' "refused" "untrusted_actor"
run_case "revoked_root" '{"fault":"revoked_root"}' "refused" "root_grant_revoked"

echo "ok — all smoke checks passed against $URL"
