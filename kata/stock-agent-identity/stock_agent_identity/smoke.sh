#!/usr/bin/env bash
# Smoke-test stock_agent_identity in BOTH cloud mode (deployed Cloud Run service)
# and local mode (laptop X.509 SVID -> real sts.mtls.googleapis.com -> real bucket).
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

SERVICE="kata-stock-agent-identity"
APP_NAME="stock_agent_identity"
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

run_cloud_case() {
  local name="$1"
  local scenario_json="$2"
  local expected_status="$3"
  local expected_reason="${4:-}"
  local expected_principal="${5:-}"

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
name, expected_status, expected_reason, expected_principal = sys.argv[1:5]
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    raise SystemExit(f"{name}: no structured output event returned")
final = outputs[-1]
status = final.get("status")
reasons = final.get("refusal_reasons", [])
principal = final.get("audited_principal")
if status != expected_status:
    raise SystemExit(f"{name}: expected status={expected_status!r}, got {status!r} (reasons={reasons!r})")
if expected_reason and expected_reason not in reasons:
    raise SystemExit(f"{name}: expected reason {expected_reason!r} in {reasons!r}")
if not expected_reason and reasons:
    raise SystemExit(f"{name}: expected no refusal reasons, got {reasons!r}")
if expected_principal and principal != expected_principal:
    raise SystemExit(f"{name}: expected audited_principal={expected_principal!r}, got {principal!r}")
if final.get("user_token_forwarded") is not False:
    raise SystemExit(f"{name}: user_token_forwarded must be False")
outbound_calls = final.get("outbound_calls", 0)
token_kind = final.get("token_kind")
if expected_reason and outbound_calls != 0:
    raise SystemExit(f"{name}: refused scenario made {outbound_calls} outbound calls")
print(f"PASS [cloud] {name}: status={status} principal={principal} token_kind={token_kind} reasons={reasons}")
' "$name" "$expected_status" "$expected_reason" "$expected_principal" <<<"$run_resp"
}

echo "=== Part 1: Cloud Run smoke ($URL) ==="
run_cloud_case "runtime_identity" '{"scenario":"happy"}' "completed" "" "$KATA_SA"
run_cloud_case "user_token_refused" '{"fault":"forwarded_user_token","user_token":"user-bearer:alice-smoke"}' "refused" "user_token_refused" ""
run_cloud_case "sa_key_refused" '{"fault":"downloaded_sa_key"}' "refused" "downloaded_sa_key_refused" ""

echo "=== Part 2: Local laptop X.509 WIF smoke (KATA_MODE=local) ==="
if [ -f "$KATA_DIR/.kata/local.env" ]; then
  if [ -n "${KATA_PYTHON:-}" ]; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local "$KATA_PYTHON" -m stock_agent_identity.run_local
  elif command -v python >/dev/null 2>&1 && python -c "import google.adk, google.auth, cryptography" 2>/dev/null; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local python -m stock_agent_identity.run_local
  elif [ -x "$KATA_DIR/../.venv/bin/python" ]; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local "$KATA_DIR/../.venv/bin/python" -m stock_agent_identity.run_local
  elif command -v uv >/dev/null 2>&1; then
    (cd "$KATA_DIR/.." && KATA_MODE=local uv run python -m stock_agent_identity.run_local)
  else
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local python3 -m stock_agent_identity.run_local
  fi
else
  echo "SKIP [local]: $KATA_DIR/.kata/local.env absent — run ./stock_agent_identity/setup.sh to validate local X.509 WIF" >&2
  exit 1
fi

echo "ok — all cloud + local smoke checks passed for stock_agent_identity"
