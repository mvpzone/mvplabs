#!/usr/bin/env bash
# credential_escrow_proxy — delete every resource labelled adk-kata=credential-escrow-proxy. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — nothing to tear down from here" >&2
  exit 2
fi

# shellcheck source=../env.sh
. ../env.sh

: "${PROJECT_ID:?missing PROJECT_ID in ../env.sh}"
: "${REGION:?missing REGION in ../env.sh}"
: "${KATA_REPO:?missing KATA_REPO in ../env.sh}"

SERVICE="kata-credential-escrow-proxy"
LABEL_KEY="adk-kata"
LABEL_VAL="credential-escrow-proxy"
REPO_NAME="${KATA_REPO##*/}"
G="gcloud --project=${PROJECT_ID} --quiet"

# Delete every Cloud Run service matching BOTH the kata- prefix and the kata label.
services=$($G run services list --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL} AND metadata.name:${SERVICE}*" \
  --format="value(metadata.name)")
for svc in $services; do
  $G run services delete "${svc}" --region="${REGION}" || true
done

# Delete the kata's container image package in $KATA_REPO (if present).
$G artifacts packages delete "${SERVICE}" \
  --location="${REGION}" \
  --repository="${REPO_NAME}" 2>/dev/null || true

# Final label listing — must be empty.
left_services=$($G run services list --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL}" \
  --format="value(metadata.name)")
left_packages=$($G artifacts packages list \
  --location="${REGION}" \
  --repository="${REPO_NAME}" \
  --filter="name:${SERVICE}" \
  --format="value(name)" 2>/dev/null || true)

echo "remaining_services=${left_services:-<none>}"
echo "remaining_images=${left_packages:-<none>}"
if [ -n "${left_services}" ] || [ -n "${left_packages}" ]; then
  echo "ERROR: resources remain for ${LABEL_KEY}=${LABEL_VAL}" >&2
  exit 1
fi
echo "ok — all resources for ${LABEL_KEY}=${LABEL_VAL} removed"
