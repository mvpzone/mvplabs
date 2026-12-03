#!/usr/bin/env bash
# Deploy the fixed witness_receipt_and_completeness app to Cloud Run. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi
# shellcheck source=/dev/null
. ../env.sh

for var in PROJECT_ID REGION KATA_REPO KATA_SA; do
  if [ -z "${!var:-}" ]; then
    echo "missing required variable $var in ../env.sh" >&2
    exit 2
  fi
done

SERVICE="kata-witness-receipt-and-completeness"
LABEL_KEY="adk-kata"
LABEL_VAL="witness-receipt-and-completeness"
IMAGE="${KATA_REPO}/${SERVICE}:latest"
G="gcloud --project=${PROJECT_ID} --quiet"

echo "building ${IMAGE} in project=${PROJECT_ID} region=${REGION}"
$G builds submit --region="${REGION}" --tag "${IMAGE}" .

echo "deploying Cloud Run service ${SERVICE}"
$G run deploy "${SERVICE}" \
  --image="${IMAGE}" \
  --region="${REGION}" \
  --no-allow-unauthenticated \
  --service-account="${KATA_SA}" \
  --labels="${LABEL_KEY}=${LABEL_VAL}" \
  --set-env-vars="KATA=fixed" \
  --max-instances=1

URL="$($G run services describe "${SERVICE}" --region="${REGION}" --format='value(status.url)')"
echo "ok — deployed ${SERVICE} at ${URL}"
