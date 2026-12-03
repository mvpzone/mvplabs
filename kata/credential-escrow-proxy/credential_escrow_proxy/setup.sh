#!/usr/bin/env bash
# credential_escrow_proxy — build and deploy the fixed ADK app to Cloud Run. Idempotent.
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
: "${KATA_REPO:?missing KATA_REPO in ../env.sh}"
: "${KATA_SA:?missing KATA_SA in ../env.sh}"

SERVICE="kata-credential-escrow-proxy"
LABEL="adk-kata=credential-escrow-proxy"
IMAGE="${KATA_REPO}/${SERVICE}:latest"
G="gcloud --project=${PROJECT_ID} --quiet"

echo "building ${IMAGE} ..."
$G builds submit --tag "${IMAGE}" .

echo "deploying ${SERVICE} in ${REGION} ..."
$G run deploy "${SERVICE}" \
  --image "${IMAGE}" \
  --region "${REGION}" \
  --no-allow-unauthenticated \
  --service-account "${KATA_SA}" \
  --labels "${LABEL}" \
  --set-env-vars "KATA=fixed" \
  --max-instances 1

URL=$($G run services describe "${SERVICE}" --region "${REGION}" --format="value(status.url)")
echo "ok — deployed ${SERVICE} at ${URL}"
