#!/usr/bin/env bash
# Deploy lethal_trifecta_trigger (fixed variant) to Cloud Run as kata-lethal-trifecta-trigger.
# Idempotent: safe to re-run without creating duplicate services or resources.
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

SERVICE="kata-lethal-trifecta-trigger"
LABEL="adk-kata=lethal-trifecta-trigger"
IMAGE="${KATA_REPO}/${SERVICE}:latest"

echo "building ${IMAGE} in project=${PROJECT_ID} region=${REGION}"
gcloud builds submit \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --tag="${IMAGE}" \
  --quiet \
  .

echo "deploying ${SERVICE} (label ${LABEL}, sa=${KATA_SA})"
gcloud run deploy "${SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --image="${IMAGE}" \
  --no-allow-unauthenticated \
  --service-account="${KATA_SA}" \
  --labels="${LABEL}" \
  --set-env-vars="KATA=fixed" \
  --max-instances=1 \
  --quiet

URL=$(gcloud run services describe "${SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format="value(status.url)")
echo "ok — deployed ${SERVICE} at ${URL}"
