#!/usr/bin/env bash
# Smoke-test the deployed kata-verdict-lattice-join Cloud Run service over the ADK REST API.
# Proves:
#   1) all clean -> ALLOW
#   2) strong identity x COMPROMISED supply chain -> DENY (no masking, non-empty drivers)
#   3) IAL2 x CRITICAL -> BOTH (both demands: step_up and challenge)
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

for var in PROJECT_ID REGION; do
  if [ -z "${!var:-}" ]; then
    echo "missing required variable $var in $ENV_FILE" >&2
    exit 2
  fi
done

SERVICE="kata-verdict-lattice-join"
APP_NAME="verdict_lattice_join"
G="gcloud --project=${PROJECT_ID} --quiet"

URL=$($G run services describe "${SERVICE}" --region "${REGION}" --format="value(status.url)")
if [ -z "${URL}" ]; then
  echo "service ${SERVICE} not found in ${REGION}" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "${TOKEN}" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

AUTH="Authorization: Bearer ${TOKEN}"

create_session() {
  local user_id="$1"
  local resp
  resp=$(curl -fsS -X POST \
    -H "${AUTH}" \
    -H "Content-Type: application/json" \
    -d '{}' \
    "${URL}/apps/${APP_NAME}/users/${user_id}/sessions")
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"${resp}"
}

run_turn() {
  local user_id="$1"
  local sid="$2"
  local payload_json="$3"
  local body
  body=$(python3 - "${APP_NAME}" "${user_id}" "${sid}" "${payload_json}" <<'PY'
import json, sys
app_name, user_id, sid, msg = sys.argv[1:5]
print(json.dumps({
    "appName": app_name,
    "userId": user_id,
    "sessionId": sid,
    "newMessage": {"role": "user", "parts": [{"text": msg}]},
}))
PY
)
  curl -fsS -X POST \
    -H "${AUTH}" \
    -H "Content-Type: application/json" \
    -d "${body}" \
    "${URL}/run"
}

echo "1/4 checking /list-apps on ${URL}"
apps_json=$(curl -fsS -H "${AUTH}" "${URL}/list-apps")
python3 - "${apps_json}" "${APP_NAME}" <<'PY'
import json, sys
apps = json.loads(sys.argv[1])
assert sys.argv[2] in apps, f"expected {sys.argv[2]!r} in {apps!r}"
PY

SID=$(create_session "smoke-user")

echo "2/4 proving all-clean evidence -> ALLOW"
CLEAN_DOC='{"act_id":"smoke-clean","policy_version":"v1","missing_mode":"STRICT","dimensions":{"identity":"IAL3","supply_chain":"VERIFIED","behavioral":"NORMAL","association":"ATTESTED"}}'
resp_clean=$(run_turn "smoke-user" "${SID}" "${CLEAN_DOC}")
python3 - "${resp_clean}" <<'PY'
import json, sys
evs = json.loads(sys.argv[1])
out = [e["output"] for e in evs if isinstance(e.get("output"), dict)][-1]
assert out["variant"] == "fixed", out
assert out["verdict"] == "ALLOW", out
assert out["demands"] == [], out
assert out["trust"] == "ALLOW", out
assert out["safety"] == "ALLOW", out
assert out["compounding_r"] == 0, out
print(f"PASS all_clean: verdict={out['verdict']} r={out['compounding_r']}")
PY

echo "3/4 proving strong identity x COMPROMISED supply chain -> DENY (no masking)"
COMP_DOC='{"act_id":"smoke-compromised","policy_version":"v1","missing_mode":"STRICT","dimensions":{"identity":"IAL3","supply_chain":"COMPROMISED","behavioral":"NORMAL","association":"ATTESTED"}}'
resp_comp=$(run_turn "smoke-user" "${SID}" "${COMP_DOC}")
python3 - "${resp_comp}" <<'PY'
import json, sys
evs = json.loads(sys.argv[1])
out = [e["output"] for e in evs if isinstance(e.get("output"), dict)][-1]
assert out["verdict"] == "DENY", out
assert "supply_chain" in out["drivers"], out
print(f"PASS compromised_no_masking: verdict={out['verdict']} drivers={out['drivers']}")
PY

echo "4/4 proving IAL2 x CRITICAL -> BOTH (both demands: step_up and challenge)"
BOTH_DOC='{"act_id":"smoke-both","policy_version":"v1","missing_mode":"STRICT","dimensions":{"identity":"IAL2","supply_chain":"CRITICAL","behavioral":"NORMAL","association":"ATTESTED"}}'
resp_both=$(run_turn "smoke-user" "${SID}" "${BOTH_DOC}")
python3 - "${resp_both}" <<'PY'
import json, sys
evs = json.loads(sys.argv[1])
out = [e["output"] for e in evs if isinstance(e.get("output"), dict)][-1]
assert out["verdict"] == "BOTH", out
assert sorted(out["demands"]) == ["challenge", "step_up"], out
print(f"PASS ial2_critical_both: verdict={out['verdict']} demands={out['demands']}")
PY

echo "ok — all smoke checks passed against ${URL}"
