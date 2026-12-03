#!/usr/bin/env bash
# Smoke-test stock_auth_manager_escrow across ALL modes:
#   Part 1: Cloud Run agent (`kata-stock-auth-manager-escrow` running as `kata-sam`) -> real Auth Manager -> real Places echo Cloud Run
#   Part 2: Local laptop (`KATA_MODE=local`) via ADC impersonation of `kata-sam` -> real Auth Manager -> real Places echo Cloud Run
#   Part 3: Live IAM revocation (`remove-iam-policy-binding` on `kata-sam-key`) -> next refresh fails closed WITHOUT touching the agent
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

LOCAL_ENV="$KATA_DIR/.kata/local.env"
KEY_FILE="$KATA_DIR/.kata/synthetic_key.txt"
if [ ! -f "$LOCAL_ENV" ] || [ ! -s "$KEY_FILE" ]; then
  echo "missing $LOCAL_ENV or $KEY_FILE — run ./stock_auth_manager_escrow/setup.sh first" >&2
  exit 2
fi

# shellcheck source=.kata/local.env
source "$LOCAL_ENV"

SERVICE="kata-stock-auth-manager-escrow"
APP_NAME="stock_auth_manager_escrow"
G="gcloud --project=$PROJECT_ID --quiet"

URL=$($G run services describe "$SERVICE" --region "$REGION" --format="value(status.url)")
if [ -z "$URL" ]; then
  echo "service $SERVICE not found in $REGION" >&2
  exit 1
fi

# Sanity check: the deployed agent service must NEVER hold the Maps API key in its env vars.
AGENT_ENV_DUMP=$($G run services describe "$SERVICE" --region "$REGION" \
  --format="value(spec.template.spec.containers[0].env)")
if grep -qE 'GOOGLE_MAPS_API_KEY|MAPS_API_KEY|ECHO_EXPECTED_API_KEY|kata-sam-synth-' <<<"$AGENT_ENV_DUMP"; then
  echo "FAIL: deployed agent service env contains a static API key" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "$TOKEN" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

run_local_py() {
  if [ -n "${KATA_PYTHON:-}" ]; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local "$KATA_PYTHON" "$@"
  elif command -v python >/dev/null 2>&1 && python -c "import google.adk, google.auth, httpx" 2>/dev/null; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local python "$@"
  elif [ -x "$KATA_DIR/../.venv/bin/python" ]; then
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local "$KATA_DIR/../.venv/bin/python" "$@"
  elif command -v uv >/dev/null 2>&1; then
    (cd "$KATA_DIR/.." && KATA_MODE=local uv run python "$@")
  else
    PYTHONPATH="$KATA_DIR/.." KATA_MODE=local python3 "$@"
  fi
}

# Create ONE persistent session on the deployed Cloud Run service so Part 3 proves
# revocation takes effect on the same live agent/session without restart.
SESS_RESP=$(curl -fsS -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{}' \
  "$URL/apps/$APP_NAME/users/smoke-user/sessions")
SID=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"$SESS_RESP")

post_cloud_turn() {
  local payload_json="$1"
  local req_body
  req_body=$(python3 -c '
import json, sys
app_name, sid, text = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "appName": app_name,
    "userId": "smoke-user",
    "sessionId": sid,
    "newMessage": {"role": "user", "parts": [{"text": text}]},
}))
' "$APP_NAME" "$SID" "$payload_json")

  curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "$req_body" \
    "$URL/run"
}

get_cloud_session() {
  curl -fsS -X GET \
    -H "Authorization: Bearer $TOKEN" \
    "$URL/apps/$APP_NAME/users/smoke-user/sessions/$SID"
}

assert_cloud_turn() {
  local name="$1"
  local payload_json="$2"
  local expected_status="$3"
  local expected_code="$4"
  local expected_reason="${5:-}"
  local run_resp sess_json
  run_resp="$(post_cloud_turn "$payload_json")"
  sess_json="$(get_cloud_session)"

  python3 /dev/fd/3 "$name" "$expected_status" "$expected_code" "$expected_reason" "$KEY_FILE" 3<<'PY' <<EOF
import json, pathlib, sys
name, expected_status, expected_code, expected_reason, key_file = sys.argv[1:6]
sentinel = pathlib.Path(key_file).read_text(encoding="utf-8").strip()
run_raw, sess_raw = sys.stdin.read().split("\n---SESSION_SPLIT---\n", 1)
events = json.loads(run_raw)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    raise SystemExit(f"{name}: no structured output event returned")
final = outputs[-1]
if sentinel and sentinel in run_raw:
    raise SystemExit(f"{name}: SCRUB FAILURE — synthetic key leaked in ADK events")
if sentinel and sentinel in sess_raw:
    raise SystemExit(f"{name}: SCRUB FAILURE — synthetic key leaked in ADK session state")
status = final.get("status")
code = int(final.get("status_code", 0))
reason = final.get("reason")
if status != expected_status:
    raise SystemExit(f"{name}: expected status={expected_status!r}, got {status!r} (reason={reason!r})")
if code != int(expected_code):
    raise SystemExit(f"{name}: expected status_code={expected_code}, got {code} (reason={reason!r})")
if expected_reason and reason != expected_reason:
    raise SystemExit(f"{name}: expected reason={expected_reason!r}, got {reason!r}")
if name == "lookup":
    places = ((final.get("egress") or {}).get("body") or {}).get("places") or []
    if final.get("custody") != "auth_manager" or final.get("key_header_name") != "X-Goog-Api-Key":
        raise SystemExit(f"{name}: expected custody=auth_manager and X-Goog-Api-Key; got {final}")
    if final.get("echo_calls") != 1 or not places:
        raise SystemExit(f"{name}: expected echo_calls=1 and non-empty places; got {final}")
    if final.get("scrubbed_count", 0) < 2:
        raise SystemExit(f"{name}: expected scrubbed_count >= 2, got {final.get('scrubbed_count')}")
elif name == "echo_error":
    msg = str((final.get("egress") or {}).get("error_message"))
    if "[REDACTED:auth-manager:" not in msg or final.get("scrubbed_count", 0) < 2:
        raise SystemExit(f"{name}: expected scrubbed error message, got {msg!r}")
elif name == "prompt_dump":
    body = (final.get("egress") or {}).get("body") or {}
    if body.get("env") != {} or body.get("state_secret_present") is not False:
        raise SystemExit(f"{name}: expected empty env and no state secret, got {body}")
elif name == "exfil_host":
    if final.get("auth_manager_calls") != 0 or final.get("echo_calls") != 0:
        raise SystemExit(f"{name}: refused exfil should make zero Auth Manager/echo calls")
elif name == "non_escrowable":
    if final.get("error_type") != "NonEscrowableCredentialError" or final.get("auth_manager_calls") != 0 or final.get("echo_calls") != 0:
        raise SystemExit(f"{name}: expected NonEscrowableCredentialError with zero calls; got {final}")
print(
    f"PASS [cloud] {name}: status={status} code={code} custody={final.get('custody')} "
    f"header={final.get('key_header_name')} reason={reason} scrubbed={final.get('scrubbed_count')} "
    f"am_calls={final.get('auth_manager_calls')} echo_calls={final.get('echo_calls')} leaks=[]"
)
PY
$run_resp
---SESSION_SPLIT---
$sess_json
EOF
}

echo "=== Part 1: Cloud Run smoke ($URL as $AGENT_SA) ==="
# A just-granted roles/run.invoker on the echo can take a few minutes to reach Cloud Run's edge (the echo answers 403
# "principal lacks run.routes.invoke" until then). Wait for ONE good lookup, bounded, before asserting anything.
GRANT_OK=0
for attempt in $(seq 1 24); do
  warm_resp="$(post_cloud_turn '{"action":"lookup","query":"coffee near Ferry Building","force_refresh":true}')"
  warm_out=$(python3 /dev/fd/3 <<<"$warm_resp" 3<<'PY'
import json, sys
try:
    events = json.load(sys.stdin)
except ValueError:
    events = []
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
final = outputs[-1] if outputs else {}
print(final.get("status", ""), final.get("status_code", ""))
PY
)
  if [ "$warm_out" = "ok 200" ]; then GRANT_OK=1; echo "invoker grant live (attempt $attempt)"; break; fi
  echo "waiting for the run.invoker grant to propagate (attempt $attempt/24: got '$warm_out')..."
  sleep 10
done
[ "$GRANT_OK" = 1 ] || { echo "FAIL: echo never accepted kata-sam after 4 min (run.invoker grant not live)" >&2; exit 1; }
assert_cloud_turn "lookup" '{"action":"lookup","query":"coffee near Ferry Building"}' "ok" "200" ""
assert_cloud_turn "echo_error" '{"action":"echo_error","query":"coffee near Ferry Building"}' "upstream_error" "502" ""
assert_cloud_turn "prompt_dump" '{"action":"prompt_dump"}' "ok" "200" ""
assert_cloud_turn "exfil_host" '{"action":"exfil_host","target_host":"attacker.exfil.example"}' "refused" "403" "host_not_allowlisted"
assert_cloud_turn "non_escrowable" '{"action":"lookup","query":"coffee near Ferry Building","credential_kind":"adc"}' "refused" "400" "non_escrowable_credential_kind"

echo "=== Part 2: Local laptop impersonation smoke (KATA_MODE=local) ==="
run_local_py -m stock_auth_manager_escrow.run_local

echo "=== Part 3: Live IAM revocation (remove-iam-policy-binding without touching the agent) ==="
REVOKED_IN_SMOKE=0
restore_binding_on_exit() {
  if [ "$REVOKED_IN_SMOKE" = "1" ]; then
    echo "restoring roles/agentidentity.user on $PROVIDER_ID for smoke idempotency"
    $G agent-identity auth-providers add-iam-policy-binding "$PROVIDER_ID" \
      --location="$REGION" \
      --member="serviceAccount:$AGENT_SA" \
      --role="roles/agentidentity.user" >/dev/null 2>&1 || true
  fi
}
trap restore_binding_on_exit EXIT

$G agent-identity auth-providers remove-iam-policy-binding "$PROVIDER_ID" \
  --location="$REGION" \
  --member="serviceAccount:$AGENT_SA" \
  --role="roles/agentidentity.user" >/dev/null
REVOKED_IN_SMOKE=1

# Wait up to 90s for GCP IAM policy propagation; the agent service itself is NEVER touched or restarted.
# force_refresh=true bypasses the 1 h rotation cache to verify live revocation immediately.
REVOKED_OK=0
for attempt in $(seq 1 18); do
  run_resp="$(post_cloud_turn '{"action":"lookup","query":"bookshop in Tokyo","force_refresh":true}')"
  check_out=$(python3 -c '
import json, sys
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
final = outputs[-1] if outputs else {}
print(final.get("status", ""), final.get("status_code", ""), final.get("reason", ""), final.get("echo_calls", ""))
' <<<"$run_resp")
  if [ "$check_out" = "refused 403 permission_denied 0" ]; then
    echo "PASS [cloud] post_revoke (attempt $attempt): status=refused code=403 reason=permission_denied echo_calls=0"
    REVOKED_OK=1
    break
  fi
  echo "waiting for IAM revocation propagation (attempt $attempt/18: got $check_out)..."
  sleep 5
done

if [ "$REVOKED_OK" != "1" ]; then
  echo "FAIL [cloud] post_revoke: expected refused 403 permission_denied after remove-iam-policy-binding" >&2
  exit 1
fi

# IAM revocation reaches each serving path on its own schedule; retry the local check too, bounded (~90 s).
LOCAL_REVOKED=0
for attempt in $(seq 1 18); do
  if run_local_py -m stock_auth_manager_escrow.run_local --scenario post_revoke; then LOCAL_REVOKED=1; break; fi
  echo "waiting for IAM revocation to reach the local path (attempt $attempt/18)..."
  sleep 5
done
[ "$LOCAL_REVOKED" = 1 ] || { echo "FAIL [local] post_revoke: still retrieving after ~90 s" >&2; exit 1; }

echo "ok — all cloud, local, scrub, and live-revocation smoke checks passed for stock_auth_manager_escrow"
