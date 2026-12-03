#!/usr/bin/env bash
# Smoke-test the deployed kata-witness-receipt-and-completeness service over the ADK REST API.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi
# shellcheck source=/dev/null
. ../env.sh

SERVICE="kata-witness-receipt-and-completeness"
APP_NAME="witness_receipt_and_completeness"
USER_ID="smoke-user"
G="gcloud --project=${PROJECT_ID} --quiet"

URL="$($G run services describe "${SERVICE}" --region="${REGION}" --format='value(status.url)')"
if [ -z "${URL}" ]; then
  echo "service ${SERVICE} not found in region ${REGION} — run ./setup.sh first" >&2
  exit 1
fi

TOKEN="$(gcloud auth print-identity-token)"
if [ -z "${TOKEN}" ]; then
  echo "failed to mint identity token via gcloud auth print-identity-token" >&2
  exit 1
fi

SESSION_JSON="$(curl -fsS -X POST \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{}' \
  "${URL}/apps/${APP_NAME}/users/${USER_ID}/sessions")"

SESSION_ID="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["id"])' <<< "${SESSION_JSON}")"
echo "session=${SESSION_ID}"

run_turn() {
  local payload="$1"
  local body
  body="$(python3 -c 'import json,sys; print(json.dumps({
    "appName": sys.argv[1],
    "userId": sys.argv[2],
    "sessionId": sys.argv[3],
    "newMessage": {"role": "user", "parts": [{"text": sys.argv[4]}]},
  }))' "${APP_NAME}" "${USER_ID}" "${SESSION_ID}" "${payload}")"

  curl -fsS -X POST \
    -H "Authorization: Bearer ${TOKEN}" \
    -H "Content-Type: application/json" \
    -d "${body}" \
    "${URL}/run"
}

# 1. Record 5 hop/egress operations and verify signed, hash-chained, complete witness ledger.
RECORD_EVENTS="$(run_turn '{"action":"record","count":5}')"
python3 - <<'PY' "${RECORD_EVENTS}"
import json, sys
events = json.loads(sys.argv[1])
outputs = [e["output"] for e in events if isinstance(e.get("output"), dict)]
assert outputs, "no output events returned"
out = outputs[-1]
assert out["variant"] == "fixed", out
assert out["recorded_count"] == 5, out
assert out["gateway_attempt_count"] == 5, out
ver = out["verification"]
assert ver["status"] == "verified" and ver["valid"] is True, ver
assert ver["signatures_valid"] is True and ver["trusted_signer"] is True, ver
assert ver["chain_intact"] is True and ver["completeness_ok"] is True, ver
assert ver["ignored_writer_status"] is True, ver
assert all(e["signature"]["alg"] == "ES256" for e in out["entries"]), out["entries"]
assert [e["body"]["seq"] for e in out["entries"]] == [1, 2, 3, 4, 5], out["entries"]
PY
echo "ok — intact 5-entry signed witness ledger verified"

# 2. Tampering a field must fail ES256 signature verification even with writer_status forced verified.
TAMPER_EVENTS="$(run_turn '{"action":"verify","tamper_field":{"entry_index":2,"field":"outcome","value":"forged_allow"},"override_writer_status":true}')"
python3 - <<'PY' "${TAMPER_EVENTS}"
import json, sys
events = json.loads(sys.argv[1])
out = [e["output"] for e in events if isinstance(e.get("output"), dict)][-1]
ver = out["verification"]
assert ver["status"] == "failed" and ver["valid"] is False, ver
assert ver["signatures_valid"] is False, ver
assert "receipt.signature.invalid" in ver["reasons"], ver
PY
echo "ok — tampered field rejected by ES256 signature verification"

# 3. Deleting middle entry #3 out of 5 must fail sequence and previous-hash chain verification.
DROP_EVENTS="$(run_turn '{"action":"verify","drop_index":3}')"
python3 - <<'PY' "${DROP_EVENTS}"
import json, sys
events = json.loads(sys.argv[1])
out = [e["output"] for e in events if isinstance(e.get("output"), dict)][-1]
ver = out["verification"]
assert ver["status"] == "failed" and ver["valid"] is False, ver
assert ver["chain_intact"] is False, ver
assert "chain.sequence_gap" in ver["reasons"], ver
assert "chain.prev_hash_mismatch" in ver["reasons"], ver
PY
echo "ok — deleted middle entry rejected by sequence and hash chain"

# 4. Truncating final entry #5 out of 5 must fail out-of-band attempt-count cross-check.
TRUNC_EVENTS="$(run_turn '{"action":"verify","truncate_tail":1}')"
python3 - <<'PY' "${TRUNC_EVENTS}"
import json, sys
events = json.loads(sys.argv[1])
out = [e["output"] for e in events if isinstance(e.get("output"), dict)][-1]
ver = out["verification"]
assert ver["status"] == "failed" and ver["valid"] is False, ver
assert ver["chain_intact"] is True, ver
assert ver["completeness_ok"] is False, ver
assert ver["missing_count"] == 1, ver
assert "completeness.omitted_entries" in ver["reasons"], ver
PY
echo "ok — truncated final entry caught by out-of-band attempt-count cross-check"

# 5. Verifying against an unrelated published public key must fail closed.
UNTRUSTED_EVENTS="$(run_turn '{"action":"verify","untrusted_key":true}')"
python3 - <<'PY' "${UNTRUSTED_EVENTS}"
import json, sys
events = json.loads(sys.argv[1])
out = [e["output"] for e in events if isinstance(e.get("output"), dict)][-1]
ver = out["verification"]
assert ver["status"] == "failed" and ver["valid"] is False, ver
assert ver["trusted_signer"] is False, ver
assert "signer.untrusted" in ver["reasons"], ver
PY
echo "ok — untrusted signer rejected"
echo "SMOKE PASS"
