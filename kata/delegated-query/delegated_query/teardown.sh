#!/usr/bin/env bash
# delegated_query — delete every cloud resource created by setup.sh (by label and by name)
# plus local .kata/ keys, then verify nothing remains. Idempotent.
set -euo pipefail
KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${KATA_DIR}"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — nothing to tear down" >&2
  exit 2
fi

# shellcheck source=../env.sh
. ../env.sh

: "${PROJECT_ID:?missing PROJECT_ID in ../env.sh}"
: "${REGION:?missing REGION in ../env.sh}"
: "${KATA_REPO:?missing KATA_REPO in ../env.sh}"

SERVICE="kata-delegated-query"
LABEL_KEY="adk-kata"
LABEL_VAL="delegated-query"
POOL_ID="kata-dq"
PROVIDER_ID="kata-dq-users"
DATASET="kata_delegated_query"
TABLE="orders"
REPO_NAME="${KATA_REPO##*/}"
G="gcloud --project=${PROJECT_ID} --quiet"

echo "1/6 deleting Cloud Run services labelled ${LABEL_KEY}=${LABEL_VAL} ..."
services=$($G run services list --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL} AND metadata.name:${SERVICE}*" \
  --format="value(metadata.name)")
for svc in $services; do
  $G run services delete "${svc}" --region="${REGION}" || true
done

echo "2/6 deleting Artifact Registry package ${SERVICE} in ${REPO_NAME} ..."
$G artifacts packages delete "${SERVICE}" \
  --location="${REGION}" \
  --repository="${REPO_NAME}" 2>/dev/null || true

echo "3/6 removing project IAM bindings for pool ${POOL_ID} ..."
bindings=$($G projects get-iam-policy "${PROJECT_ID}" --format=json | python3 /dev/fd/3 "${POOL_ID}" 3<<'PY'
import json, sys
pool = sys.argv[1]
policy = json.load(sys.stdin)
for binding in policy.get("bindings", []):
    role = binding.get("role", "")
    for member in binding.get("members", []):
        if f"workloadIdentityPools/{pool}/" in member:
            print(f"{role}\t{member}")
PY
)
if [ -n "${bindings}" ]; then
  while IFS=$'\t' read -r role member; do
    [ -n "${role}" ] || continue
    $G projects remove-iam-policy-binding "${PROJECT_ID}" \
      --member="${member}" \
      --role="${role}" \
      --condition=None \
      --format='value(etag)' >/dev/null || true
  done <<< "${bindings}"
fi

echo "4/6 dropping BigQuery RLS policies and dataset ${DATASET} ..."
if bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}.${TABLE}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false \
    "DROP ALL ROW ACCESS POLICIES ON \`${PROJECT_ID}.${DATASET}.${TABLE}\`" >/dev/null 2>&1 || true
fi
if bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" rm -r -f -d "${PROJECT_ID}:${DATASET}" >/dev/null || true
fi

echo "5/6 deleting WIF provider ${PROVIDER_ID} and pool ${POOL_ID} ..."
prov_state=$($G iam workload-identity-pools providers describe "${PROVIDER_ID}" \
  --location=global --workload-identity-pool="${POOL_ID}" --format='value(state)' 2>/dev/null || true)
if [ "${prov_state}" = "ACTIVE" ]; then
  $G iam workload-identity-pools providers delete "${PROVIDER_ID}" \
    --location=global --workload-identity-pool="${POOL_ID}" || true
fi
pool_state=$($G iam workload-identity-pools describe "${POOL_ID}" \
  --location=global --format='value(state)' 2>/dev/null || true)
if [ "${pool_state}" = "ACTIVE" ]; then
  $G iam workload-identity-pools delete "${POOL_ID}" --location=global || true
fi

echo "6/6 deleting local .kata/ keys and verifying all resources are gone ..."
rm -rf "${KATA_DIR}/.kata"

left_services=$($G run services list --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL}" \
  --format="value(metadata.name)")
left_packages=$($G artifacts packages list \
  --location="${REGION}" \
  --repository="${REPO_NAME}" \
  --filter="name:${SERVICE}" \
  --format="value(name)" 2>/dev/null || true)
left_dataset=""
if bq --project_id="${PROJECT_ID}" show --format=none "${PROJECT_ID}:${DATASET}" >/dev/null 2>&1; then
  left_dataset="${DATASET}"
fi
left_iam=$($G projects get-iam-policy "${PROJECT_ID}" --format=json | python3 /dev/fd/3 "${POOL_ID}" 3<<'PY'
import json, sys
pool = sys.argv[1]
policy = json.load(sys.stdin)
for binding in policy.get("bindings", []):
    for member in binding.get("members", []):
        if f"workloadIdentityPools/{pool}/" in member:
            print(f"{binding.get('role')}:{member}")
PY
)
left_pool=$($G iam workload-identity-pools describe "${POOL_ID}" \
  --location=global --format='value(state)' 2>/dev/null || true)
left_prov=$($G iam workload-identity-pools providers describe "${PROVIDER_ID}" \
  --location=global --workload-identity-pool="${POOL_ID}" --format='value(state)' 2>/dev/null || true)
left_kata=""
if [ -e "${KATA_DIR}/.kata" ]; then
  left_kata=".kata"
fi

echo "remaining_services=${left_services:-<none>}"
echo "remaining_images=${left_packages:-<none>}"
echo "remaining_dataset=${left_dataset:-<none>}"
echo "remaining_iam=${left_iam:-<none>}"
echo "wif_pool_state=${left_pool:-<absent>}"
echo "wif_provider_state=${left_prov:-<absent>}"
echo "remaining_local_kata=${left_kata:-<none>}"

if [ -n "${left_services}" ] \
  || [ -n "${left_packages}" ] \
  || [ -n "${left_dataset}" ] \
  || [ -n "${left_iam}" ] \
  || [ "${left_pool}" = "ACTIVE" ] \
  || [ "${left_prov}" = "ACTIVE" ] \
  || [ -n "${left_kata}" ]; then
  echo "ERROR: resources remain for ${LABEL_KEY}=${LABEL_VAL}" >&2
  exit 1
fi
echo "ok — all resources for ${LABEL_KEY}=${LABEL_VAL} removed"
