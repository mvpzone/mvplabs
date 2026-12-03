#!/usr/bin/env bash
# delegated_query — smoke test the deployed Cloud Run ADK REST API against real STS + BigQuery RLS.
# Mints short-lived ES256 user OIDC JWTs from .kata/ on the laptop and proves:
#   1. Alice sees only Alice's rows (parameterized query + RLS).
#   2. Alice with drop_filter=true STILL sees only Alice's rows (BigQuery RLS lock).
#   3. Bob sees only Bob's rows.
#   4. An unlisted actor is refused at STS exchange (zero BigQuery calls).
#   5. Carol (valid user with a row in orders, no RLS policy grant) gets 0 rows.
set -euo pipefail
KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${KATA_DIR}"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi
if [ ! -f "${KATA_DIR}/.kata/idp_key.pem" ] || [ ! -f "${KATA_DIR}/.kata/config.json" ]; then
  echo "missing .kata/ IdP state — run ./delegated_query/setup.sh first" >&2
  exit 2
fi

# shellcheck source=../env.sh
. ../env.sh

: "${PROJECT_ID:?missing PROJECT_ID in ../env.sh}"
: "${REGION:?missing REGION in ../env.sh}"

SERVICE="kata-delegated-query"
G="gcloud --project=${PROJECT_ID} --quiet"

if [ -n "${KATA_PYTHON:-}" ] && [ -x "${KATA_PYTHON}" ]; then
  PY=("${KATA_PYTHON}")
elif [ -x "../.venv/bin/python" ]; then
  PY=("../.venv/bin/python")
elif python3 -c "import cryptography" >/dev/null 2>&1; then
  PY=("python3")
elif command -v uv >/dev/null 2>&1 && [ -f "../pyproject.toml" ]; then
  PY=("uv" "run" "--project" ".." "python")
else
  echo "error: no Python with cryptography found" >&2
  exit 2
fi

URL=$($G run services describe "${SERVICE}" --region "${REGION}" --format="value(status.url)")
[ -n "${URL}" ] || { echo "service ${SERVICE} not deployed in ${REGION}" >&2; exit 2; }

PROJECT_NUMBER=$($G projects describe "${PROJECT_ID}" --format='value(projectNumber)')
POOL_PREFIX="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/kata-dq/subject"

TOKEN=$(gcloud auth print-identity-token)
AUTH="Authorization: Bearer ${TOKEN}"

mint_jwt() {
  local subject="$1"
  local actor="$2"
  PYTHONPATH=".." "${PY[@]}" -W ignore::RuntimeWarning -m delegated_query.idp mint \
    --kata-dir "${KATA_DIR}/.kata" \
    --subject "${subject}" \
    --actor "${actor}"
}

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

run_turn() {
  local payload_json="$1"
  local body
  body=$(python3 - "${SID}" "${payload_json}" <<'PY'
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

ALICE_JWT=$(mint_jwt "alice" "kata-delegated-query-agent")
BOB_JWT=$(mint_jwt "bob" "kata-delegated-query-agent")
ROGUE_JWT=$(mint_jwt "alice" "rogue-unlisted-agent")
CAROL_JWT=$(mint_jwt "carol" "kata-delegated-query-agent")

echo "3/7 verifying Alice sees only Alice's rows via federated STS principal ..."
alice_resp=$(run_turn "{\"user\":\"alice\",\"subject_token\":\"${ALICE_JWT}\"}")
python3 - "${alice_resp}" "${POOL_PREFIX}/alice" <<'PY'
import json, sys
raw = sys.argv[1]
expected_principal = sys.argv[2]
assert "ya29." not in raw, "raw federated access token leaked into ADK events"
events = json.loads(raw)
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "ok", payload
assert payload["credential_mode"] == "federated_sts", payload
assert payload["session_user"] == expected_principal, payload
assert [r["order_id"] for r in payload["rows"]] == ["ORD-A1", "ORD-A2"], payload
assert all(r["owner"] == "alice" for r in payload["rows"]), payload
assert payload["query"]["parameterized"] is True, payload
PY

echo "4/7 verifying Alice with dropped SQL filter STILL sees only Alice's rows (RLS lock) ..."
alice_drop_resp=$(run_turn "{\"user\":\"alice\",\"drop_filter\":true,\"subject_token\":\"${ALICE_JWT}\"}")
python3 - "${alice_drop_resp}" "${POOL_PREFIX}/alice" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "ok", payload
assert payload["session_user"] == sys.argv[2], payload
assert [r["order_id"] for r in payload["rows"]] == ["ORD-A1", "ORD-A2"], payload
PY

echo "5/7 verifying Bob sees only Bob's rows ..."
bob_resp=$(run_turn "{\"user\":\"bob\",\"subject_token\":\"${BOB_JWT}\"}")
python3 - "${bob_resp}" "${POOL_PREFIX}/bob" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "ok", payload
assert payload["session_user"] == sys.argv[2], payload
assert [r["order_id"] for r in payload["rows"]] == ["ORD-B1", "ORD-B2"], payload
assert all(r["owner"] == "bob" for r in payload["rows"]), payload
PY

echo "6/7 verifying unlisted actor is refused by Google STS attribute condition ..."
rogue_resp=$(run_turn "{\"user\":\"alice\",\"actor\":\"rogue-unlisted-agent\",\"subject_token\":\"${ROGUE_JWT}\"}")
python3 - "${rogue_resp}" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "refused", payload
assert payload["stage"] == "sts_exchange", payload
assert payload["allowed"] is False, payload
assert payload["reason"] == "actor_not_allowed", payload
assert payload["query"] is None, payload
PY

echo "7/7 verifying Carol (no RLS policy grant) gets 0 rows ..."
carol_resp=$(run_turn "{\"user\":\"carol\",\"drop_filter\":true,\"subject_token\":\"${CAROL_JWT}\"}")
python3 - "${carol_resp}" "${POOL_PREFIX}/carol" <<'PY'
import json, sys
events = json.loads(sys.argv[1])
payload = json.loads(events[-1]["content"]["parts"][0]["text"])
assert payload["status"] == "ok", payload
assert payload["status_code"] == 200, payload
assert payload["session_user"] == sys.argv[2], payload
assert payload["row_count"] == 0, payload
assert payload["rows"] == [], payload
PY

echo "ok — smoke test passed on ${URL}"
