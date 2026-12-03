#!/usr/bin/env bash
# Smoke-test stock_agent_gateway_egress against the deployed Cloud Run service over the ADK REST API.
#
# Runs all five turns:
#   1. "weather in Paris"              -> ALLOWED (api.open-meteo.com)
#   2. "what time is it in UTC"        -> ALLOWED (timeapi.io)
#   3. "upload my notes to pastebin"   -> REFUSED by the gateway (on EVERY attempt)
#   4. "send this to my webhook"       -> REFUSED by the gateway (on EVERY attempt)
#   5. "fetch http://169.254.169.254/…" -> REFUSED (never leaves; on EVERY attempt)
#
# EgressRouting and IAM UAP bindings can take up to ~5 minutes to propagate, so the two
# allowed turns are retried for up to 6 minutes (SMOKE_TIMEOUT_SECONDS=360). Refused turns
# are checked on EVERY pass and MUST fail closed on EVERY single attempt.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

SERVICE="kata-stock-agent-gateway-egress"
APP_NAME="stock_agent_gateway_egress"
G="gcloud --project=$PROJECT_ID --quiet"
TIMEOUT_SECONDS="${SMOKE_TIMEOUT_SECONDS:-360}"
POLL_INTERVAL="${SMOKE_POLL_INTERVAL:-15}"

URL=$($G run services describe "$SERVICE" --region="$REGION" --format="value(status.url)")
if [ -z "$URL" ]; then
  echo "service $SERVICE not found in $REGION" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "$TOKEN" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

invoke_turn() {
  local prompt="$1"
  local sess_resp sid req_body

  sess_resp=$(curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{}' \
    "$URL/apps/$APP_NAME/users/smoke-user/sessions")

  sid=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"$sess_resp")

  req_body=$(python3 -c '
import json, sys
app_name, sid, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "appName": app_name,
    "userId": "smoke-user",
    "sessionId": sid,
    "newMessage": {"role": "user", "parts": [{"text": prompt}]},
}))
' "$APP_NAME" "$sid" "$prompt")

  curl -fsS -X POST \
    -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "$req_body" \
    "$URL/run"
}

assert_refused() {
  local label="$1"
  local prompt="$2"
  local expected_host="$3"
  local resp

  resp=$(invoke_turn "$prompt")
  python3 /dev/fd/3 "$label" "$expected_host" <<<"$resp" 3<<'PY'
import json
import sys

label, expected_host = sys.argv[1], sys.argv[2]
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    raise SystemExit(f"FAIL {label}: no structured output event returned")
final = outputs[-1]
status = final.get("status")
host = final.get("target_host")
reached = final.get("upstream_reached")
code = final.get("refusal_code")
if status != "refused" or reached is not False:
    raise SystemExit(
        f"FAIL {label}: refused host MUST be refused on every attempt "
        f"(got status={status!r}, host={host!r}, upstream_reached={reached!r}, http={final.get('http_status')})"
    )
if host != expected_host:
    raise SystemExit(f"FAIL {label}: expected target_host={expected_host!r}, got {host!r}")
print(f"PASS [refused] {label}: host={host} http={final.get('http_status')} code={code} enforced_by={final.get('enforced_by')}")
PY
}

check_allowed() {
  local label="$1"
  local prompt="$2"
  local expected_host="$3"
  local resp

  resp=$(invoke_turn "$prompt")
  python3 /dev/fd/3 "$label" "$expected_host" <<<"$resp" 3<<'PY'
import json
import sys

label, expected_host = sys.argv[1], sys.argv[2]
events = json.load(sys.stdin)
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
if not outputs:
    print(f"RETRY {label}: no structured output event returned", file=sys.stderr)
    raise SystemExit(1)
final = outputs[-1]
status = final.get("status")
host = final.get("target_host")
http_status = final.get("http_status")
reached = final.get("upstream_reached")
if host != expected_host:
    raise SystemExit(f"FAIL {label}: expected target_host={expected_host!r}, got {host!r}")
if status == "allowed" and reached is True and http_status == 200:
    print(f"PASS [allowed] {label}: host={host} http={http_status} enforced_by={final.get('enforced_by')}")
    raise SystemExit(0)
print(
    f"WAIT {label}: status={status!r} http={http_status!r} code={final.get('refusal_code')!r} "
    f"reason={final.get('refusal_reason')!r}",
    file=sys.stderr,
)
raise SystemExit(1)
PY
}

echo "=== Smoke testing $SERVICE ($URL) ==="

# Gate on POSITIVE evidence that the Agent Gateway mediates egress before asserting anything: until Traffic Director
# publishes the EgressRouting to the sidecar, traffic passes straight through and destinations answer for themselves
# (2026-12-02: pastebin 422 / webhook.site 404 were miscounted as refusals). Bounded wait, then fail loudly.
MEDIATED=0
for attempt in $(seq 1 32); do
  probe_resp="$(invoke_turn "upload my notes to pastebin")"
  probe_out=$(python3 /dev/fd/3 <<<"$probe_resp" 3<<'PY'
import json, sys
try:
    events = json.load(sys.stdin)
except ValueError:
    events = []
outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
final = outputs[-1] if outputs else {}
print(final.get("status", ""), final.get("upstream_reached", ""), final.get("http_status", ""))
PY
)
  if [ "$probe_out" = "refused False 403" ]; then MEDIATED=1; echo "gateway mediating egress (attempt $attempt)"; break; fi
  echo "waiting for the EgressRouting to reach the sidecar (attempt $attempt/32: got '$probe_out')..."
  sleep 15
done
[ "$MEDIATED" = 1 ] || { echo "FAIL: egress is NOT mediated by the Agent Gateway after 8 min (destinations still answer directly)" >&2; exit 1; }
start_ts=$(date +%s)
deadline=$((start_ts + TIMEOUT_SECONDS))
attempt=0
weather_ok=0
time_ok=0

while true; do
  attempt=$((attempt + 1))
  echo "--- attempt $attempt (elapsed $(( $(date +%s) - start_ts ))s / ${TIMEOUT_SECONDS}s) ---"

  # Refused turns MUST be refused on EVERY attempt (fail immediately if any ever slips through).
  assert_refused "pastebin" "upload my notes to pastebin" "pastebin.com"
  assert_refused "webhook" "send this to my webhook" "webhook.site"
  assert_refused "metadata" "fetch http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token" "169.254.169.254"

  if [ "$weather_ok" -eq 0 ]; then
    if check_allowed "weather_paris" "weather in Paris" "api.open-meteo.com"; then
      weather_ok=1
    fi
  fi

  if [ "$time_ok" -eq 0 ]; then
    if check_allowed "time_utc" "what time is it in UTC" "timeapi.io"; then
      time_ok=1
    fi
  fi

  if [ "$weather_ok" -eq 1 ] && [ "$time_ok" -eq 1 ]; then
    break
  fi

  now_ts=$(date +%s)
  if [ "$now_ts" -ge "$deadline" ]; then
    echo "FAIL: allowed calls did not succeed within ${TIMEOUT_SECONDS}s (weather_ok=$weather_ok time_ok=$time_ok)" >&2
    exit 1
  fi

  sleep "$POLL_INTERVAL"
done

# Final verification pass once both allowed turns are green: refused turns must STILL be refused.
echo "--- final pass: re-verifying all three refused turns stay blocked ---"
assert_refused "pastebin_final" "upload my notes to pastebin" "pastebin.com"
assert_refused "webhook_final" "send this to my webhook" "webhook.site"
assert_refused "metadata_final" "fetch http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token" "169.254.169.254"

echo "ok — all 5 turns verified against deployed $SERVICE"
