#!/usr/bin/env bash
# delegated_query — provision platform resources (WIF pool + OIDC provider + BigQuery dataset/table/RLS
# + approved IAM bindings + .kata/ ES256 IdP) and deploy the fixed ADK app to Cloud Run. Idempotent.
set -euo pipefail
KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${KATA_DIR}"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
. ../env.sh

: "${PROJECT_ID:?missing PROJECT_ID in ../env.sh}"
: "${REGION:?missing REGION in ../env.sh}"
: "${KATA_REPO:?missing KATA_REPO in ../env.sh}"
: "${KATA_SA:?missing KATA_SA in ../env.sh}"

SERVICE="kata-delegated-query"
LABEL_KEY="adk-kata"
LABEL_VAL="delegated-query"
POOL_ID="kata-dq"
PROVIDER_ID="kata-dq-users"
ISSUER="https://kata.invalid/dq"
ALLOWED_ACTOR="kata-delegated-query-agent"
DATASET="kata_delegated_query"
TABLE="orders"
IMAGE="${KATA_REPO}/${SERVICE}:latest"
G="gcloud --project=${PROJECT_ID} --quiet"

# Select a Python interpreter that has cryptography installed.
if [ -n "${KATA_PYTHON:-}" ] && [ -x "${KATA_PYTHON}" ]; then
  PY=("${KATA_PYTHON}")
elif [ -x "../.venv/bin/python" ]; then
  PY=("../.venv/bin/python")
elif python3 -c "import cryptography" >/dev/null 2>&1; then
  PY=("python3")
elif command -v uv >/dev/null 2>&1 && [ -f "../pyproject.toml" ]; then
  PY=("uv" "run" "--project" ".." "python")
else
  echo "error: no Python with cryptography found (run 'uv venv && uv pip install -e .' in the parent folder)" >&2
  exit 2
fi

PROJECT_NUMBER=$($G projects describe "${PROJECT_ID}" --format='value(projectNumber)')
[ -n "${PROJECT_NUMBER}" ] || { echo "could not resolve projectNumber for ${PROJECT_ID}" >&2; exit 2; }

POOL_PATH="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}"
PROVIDER_AUD="//iam.googleapis.com/${POOL_PATH}/providers/${PROVIDER_ID}"
PRINCIPAL_SET="principalSet://iam.googleapis.com/${POOL_PATH}/*"
ATTR_MAPPING="google.subject=assertion.sub,attribute.actor=assertion.azp"
ATTR_CONDITION="assertion.azp == \"${ALLOWED_ACTOR}\""

echo "1/6 initializing kata ES256 IdP keypair + JWKS in .kata/ ..."
PYTHONPATH=".." "${PY[@]}" -W ignore::RuntimeWarning -m delegated_query.idp init \
  --kata-dir "${KATA_DIR}/.kata" \
  --project-id "${PROJECT_ID}" \
  --project-number "${PROJECT_NUMBER}" \
  --pool-id "${POOL_ID}" \
  --provider-id "${PROVIDER_ID}" \
  --dataset "${DATASET}" \
  --table "${TABLE}" \
  --issuer "${ISSUER}" \
  --allowed-actor "${ALLOWED_ACTOR}"

echo "2/6 ensuring Workload Identity Pool ${POOL_ID} ..."
pool_state=$($G iam workload-identity-pools describe "${POOL_ID}" --location=global --format='value(state)' 2>/dev/null || true)
if [ "${pool_state}" = "ACTIVE" ]; then
  echo "  pool ${POOL_ID} already ACTIVE"
elif [ "${pool_state}" = "DELETED" ]; then
  echo "  pool ${POOL_ID} was soft-deleted; undeleting ..."
  $G iam workload-identity-pools undelete "${POOL_ID}" --location=global
else
  $G iam workload-identity-pools create "${POOL_ID}" \
    --location=global \
    --display-name="adk-kata delegated-query"
fi

echo "3/6 ensuring OIDC provider ${PROVIDER_ID} (uploaded JWKS + actor condition) ..."
prov_state=$($G iam workload-identity-pools providers describe "${PROVIDER_ID}" \
  --location=global --workload-identity-pool="${POOL_ID}" --format='value(state)' 2>/dev/null || true)
if [ "${prov_state}" = "DELETED" ]; then
  echo "  provider ${PROVIDER_ID} was soft-deleted; undeleting ..."
  $G iam workload-identity-pools providers undelete "${PROVIDER_ID}" \
    --location=global --workload-identity-pool="${POOL_ID}"
  prov_state="ACTIVE"
fi
if [ "${prov_state}" = "ACTIVE" ]; then
  $G iam workload-identity-pools providers update-oidc "${PROVIDER_ID}" \
    --location=global \
    --workload-identity-pool="${POOL_ID}" \
    --issuer-uri="${ISSUER}" \
    --allowed-audiences="${PROVIDER_AUD}" \
    --jwk-json-path="${KATA_DIR}/.kata/idp_jwks.json" \
    --attribute-mapping="${ATTR_MAPPING}" \
    --attribute-condition="${ATTR_CONDITION}"
else
  $G iam workload-identity-pools providers create-oidc "${PROVIDER_ID}" \
    --location=global \
    --workload-identity-pool="${POOL_ID}" \
    --issuer-uri="${ISSUER}" \
    --allowed-audiences="${PROVIDER_AUD}" \
    --jwk-json-path="${KATA_DIR}/.kata/idp_jwks.json" \
    --attribute-mapping="${ATTR_MAPPING}" \
    --attribute-condition="${ATTR_CONDITION}"
fi

echo "4/6 ensuring BigQuery dataset ${DATASET}, table ${TABLE}, synthetic rows, and RLS policies ..."
if bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" update --set_label "${LABEL_KEY}:${LABEL_VAL}" "${PROJECT_ID}:${DATASET}" >/dev/null
else
  bq --project_id="${PROJECT_ID}" mk --dataset \
    --location=US \
    --label "${LABEL_KEY}:${LABEL_VAL}" \
    --description="adk-kata delegated-query (synthetic)" \
    "${PROJECT_ID}:${DATASET}"
fi

FQ_TABLE="${PROJECT_ID}.${DATASET}.${TABLE}"
if ! bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}.${TABLE}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false \
    "CREATE TABLE \`${FQ_TABLE}\` (order_id STRING, owner STRING, item STRING, amount_cents INT64, status STRING)"
fi

NROWS=$(bq --project_id="${PROJECT_ID}" show --format=json "${PROJECT_ID}:${DATASET}.${TABLE}" 2>/dev/null \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("numRows","0"))' 2>/dev/null || echo 0)
if [ "${NROWS:-0}" -eq 0 ]; then
  bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false \
    "INSERT INTO \`${FQ_TABLE}\` (order_id, owner, item, amount_cents, status) VALUES
      ('ORD-A1', 'alice', 'Notebook', 1400, 'shipped'),
      ('ORD-A2', 'alice', 'USB-C Cable', 1900, 'packed'),
      ('ORD-B1', 'bob', 'Mechanical Keyboard', 12900, 'shipped'),
      ('ORD-B2', 'bob', 'Monitor Stand', 4500, 'processing'),
      ('ORD-C1', 'carol', 'Desk Lamp', 3800, 'packed')"
else
  echo "  table ${TABLE} already contains ${NROWS} rows"
fi

# Row access policies modeled on SESSION_USER() subject extraction + REPLACE normalization.
# Intentionally granted to alice and bob only — carol has a row in `orders` but no policy grant (0 rows).
RLS_FILTER="owner = REPLACE(REPLACE(REPLACE(REGEXP_EXTRACT(SESSION_USER(), r'/subject/(.+)\$'), '.', '_'), ':', '-'), '/', '_')"
for user in alice bob; do
  principal="principal://iam.googleapis.com/${POOL_PATH}/subject/${user}"
  bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false \
    "CREATE OR REPLACE ROW ACCESS POLICY kata_dq_rls_${user} ON \`${FQ_TABLE}\` GRANT TO (\"${principal}\") FILTER USING (${RLS_FILTER})"
done

echo "5/6 ensuring approved IAM bindings for ${PRINCIPAL_SET} ..."
WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
bq --project_id="${PROJECT_ID}" show --format=prettyjson "${PROJECT_ID}:${DATASET}" > "${WORK}/ds.json"
if python3 - "${WORK}/ds.json" "${WORK}/ds_updated.json" "${PRINCIPAL_SET}" <<'PY'
import json
import sys

src, dst, member = sys.argv[1:]
with open(src, encoding="utf-8") as fh:
    ds = json.load(fh)
acc = ds.get("access", [])
if any(a.get("iamMember") == member and a.get("role") in ("READER", "roles/bigquery.dataViewer") for a in acc):
    sys.exit(1)
acc.append({"role": "roles/bigquery.dataViewer", "iamMember": member})
with open(dst, "w", encoding="utf-8") as fh:
    json.dump({"access": acc}, fh)
PY
then
  bq --project_id="${PROJECT_ID}" update --source "${WORK}/ds_updated.json" "${PROJECT_ID}:${DATASET}" >/dev/null
else
  echo "  dataset ACL already grants roles/bigquery.dataViewer to ${PRINCIPAL_SET}"
fi

$G projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="${PRINCIPAL_SET}" \
  --role="roles/bigquery.jobUser" \
  --condition=None \
  --format='value(etag)' >/dev/null

echo "6/6 building ${IMAGE} and deploying ${SERVICE} in ${REGION} ..."
$G builds submit --tag "${IMAGE}" .

$G run deploy "${SERVICE}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --no-allow-unauthenticated \
  --service-account "${KATA_SA}" \
  --labels "${LABEL_KEY}=${LABEL_VAL}" \
  --set-env-vars "KATA=fixed,KATA_MODE=cloud,DQ_PROJECT_ID=${PROJECT_ID},DQ_PROJECT_NUMBER=${PROJECT_NUMBER},DQ_POOL_ID=${POOL_ID},DQ_PROVIDER_ID=${PROVIDER_ID},DQ_DATASET=${DATASET},DQ_TABLE=${TABLE},DQ_ISSUER=${ISSUER},DQ_ALLOWED_ACTOR=${ALLOWED_ACTOR}" \
  --max-instances 1

URL=$($G run services describe "${SERVICE}" --region "${REGION}" --format="value(status.url)")
echo "ok — provisioned pool=${POOL_ID}, dataset=${DATASET}, deployed ${SERVICE} at ${URL}"
