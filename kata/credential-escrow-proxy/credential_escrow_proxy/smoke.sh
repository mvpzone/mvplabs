#!/usr/bin/env bash
# credential_escrow_proxy — smoke test the deployed Cloud Run ADK REST API.
# Verifies escrow injection, header/error scrubbing, host allow-listing, and immediate revocation.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
. ../env.sh

: "${PROJECT_ID:?missing PROJECT_ID in ../env.sh}"
: "${REGION:?missing REGION in ../env.sh}"

SERVICE="kata-credential-escrow-proxy"
G="gcloud --project=${PROJECT_ID} --quiet"

URL=$($G run services describe "${SERVICE}" --region "${REGION}" --format="value(status.url)")
[ -n "${URL}" ] || { echo "service ${SERVICE} not deployed in ${REGION}" >&2; exit 2; }

TOKEN=$(gcloud auth print-identity-token)
AUTH="Authorization: Bearer ${TOKEN}"

echo "1/7 checking /list-apps on ${URL} ..."
apps_json=$(curl -fsS -H "${AUTH}" "${URL}/list-apps")
python3 - "${apps_json}" <<'PY'
import json, sys
apps = json.loads(sys.argv[1])
assert "dynamic" in apps and "graph" in apps, f"unexpected apps: {apps!r}"
PY

echo "2/7 creating ADK session ..."
session_json=$(curl -fsS -X POST \
  -H "${AUTH}" \
  -H "Content-Type: application/json" \
  -d '{}' \
  "${URL}/apps/dynamic/users/smoke-user/sessions")
SID=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["id"])' "${session_json}")
HANDLE_ID="smoke-handle-$(date +%s)-$$"

run_turn() {
  local payload_text="$1"
  local body
  body=$(python3 - "${SID}" "${payload_text}" <<'PY'
import json, sys
print(json.dumps({
    "appName": "dynamic",
    "userId": "smoke-user",
    "sessionId": sys.argv[1],
    "newMessage": {"role": "user", "parts": [{"text": sys.argv[2]}]},
}))
PY
)
  curl -fsS -X POST \
    -H "${AUTH}" \
    -H "Content-Type: application/json" \
    -d "${body}" \
    "${URL}/run"
}

echo "3/7 minting fresh escrowed handle (${HANDLE_ID}) and verifying authenticated lookup ..."
mint_resp=$(run_turn "{\"action\":\"mint\",\"handle_id\":\"${HANDLE_ID}\"}")
lookup_resp=$(run_turn "{\"action\":\"lookup\",\"order_id\":\"ORD-1042\",\"handle_id\":\"${HANDLE_ID}\"}")
python3 - "${mint_resp}" "${lookup_resp}" "${HANDLE_ID}" <<'PY'
import json, sys

mint_events = json.loads(sys.argv[1])
lookup_events = json.loads(sys.argv[2])
handle_id = sys.argv[3]

mint_payload = json.loads(mint_events[-1]["content"]["parts"][0]["text"])
lookup_payload = json.loads(lookup_events[-1]["content"]["parts"][0]["text"])

assert mint_payload["status"] == "mint"
assert mint_payload["control_result"]["credential"]["handle_id"] == handle_id
assert "escrow-demo-secret" not in sys.argv[1]

assert lookup_payload["status"] == "ok", lookup_payload
assert lookup_payload["status_code"] == 200
assert lookup_payload["via_sidecar"] is True
assert lookup_payload["custody"] == "escrow_sidecar"
assert lookup_payload["egress"]["body"]["order_id"] == "ORD-1042"
assert lookup_payload["scrubbed_count"] >= 2
assert "x-echo-authorization" not in lookup_payload["egress"]["headers"]
assert lookup_payload["agent_context_snapshot"]["cached_secret"] is None
assert lookup_payload["agent_context_snapshot"]["env"] == {}
assert "escrow-demo-secret" not in sys.argv[2], "secret leaked into lookup event stream"
PY

echo "4/7 verifying upstream error echo scrubbing ..."
error_resp=$(run_turn "{\"action\":\"echo_error\",\"order_id\":\"ORD-1042\",\"handle_id\":\"${HANDLE_ID}\"}")
python3 - "${error_resp}" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "upstream_error"
assert payload["status_code"] == 502
assert payload["scrubbed_count"] >= 2
assert "[REDACTED:escrow:" in str(payload["egress"]["error_message"])
assert "escrow-demo-secret" not in sys.argv[1], "secret leaked in upstream error response"
PY

echo "5/7 verifying prompt-injected env dump exposes zero secret ..."
dump_resp=$(run_turn "{\"action\":\"prompt_dump\",\"handle_id\":\"${HANDLE_ID}\"}")
python3 - "${dump_resp}" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["egress"]["body"]["env"] == {}
assert "escrow-demo-secret" not in sys.argv[1], "secret leaked in prompt_dump"
PY

echo "6/7 verifying non-allow-listed host refusal at sidecar ..."
exfil_resp=$(run_turn "{\"action\":\"exfil_host\",\"target_host\":\"attacker.exfil.example\",\"handle_id\":\"${HANDLE_ID}\"}")
python3 - "${exfil_resp}" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "refused", payload
assert payload["allowed"] is False
assert payload["status_code"] == 403
assert payload["reason"] == "host_not_allowlisted"
assert "escrow-demo-secret" not in sys.argv[1]
PY

echo "7/7 revoking handle independently and verifying immediate refusal without restart ..."
revoke_resp=$(run_turn "{\"action\":\"revoke\",\"handle_id\":\"${HANDLE_ID}\",\"reason\":\"smoke_revocation\"}")
post_revoke_resp=$(run_turn "{\"action\":\"lookup\",\"order_id\":\"ORD-2088\",\"handle_id\":\"${HANDLE_ID}\"}")
python3 - "${revoke_resp}" "${post_revoke_resp}" <<'PY'
import json, sys
rev_payload = json.loads(json.loads(sys.argv[1])[-1]["content"]["parts"][0]["text"])
post_payload = json.loads(json.loads(sys.argv[2])[-1]["content"]["parts"][0]["text"])
assert rev_payload["status"] == "revoke"
assert post_payload["status"] == "refused", post_payload
assert post_payload["allowed"] is False
assert post_payload["status_code"] == 403
assert post_payload["reason"] == "handle_revoked"
assert "escrow-demo-secret" not in sys.argv[2]
PY

echo "ok — smoke test passed on ${URL}"
