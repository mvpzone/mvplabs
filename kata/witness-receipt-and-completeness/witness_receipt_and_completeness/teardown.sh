#!/usr/bin/env bash
# Remove all cloud resources labelled adk-kata=witness-receipt-and-completeness and verify none remain. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — nothing to tear down from here" >&2
  exit 2
fi
# shellcheck source=/dev/null
. ../env.sh

SERVICE="kata-witness-receipt-and-completeness"
LABEL_KEY="adk-kata"
LABEL_VAL="witness-receipt-and-completeness"
IMAGE_PATH="${KATA_REPO}/${SERVICE}"
G="gcloud --project=${PROJECT_ID} --quiet"

# Delete every kata-prefixed Cloud Run service carrying this kata's label.
SERVICES="$($G run services list \
  --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL}" \
  --format='value(metadata.name)')"

for svc in ${SERVICES}; do
  case "${svc}" in
    kata-*)
      echo "deleting Cloud Run service ${svc}"
      $G run services delete "${svc}" --region="${REGION}"
      ;;
    *)
      echo "skipping non-kata service ${svc}" >&2
      ;;
  esac
done

# Delete every image version for this kata inside KATA_REPO.
IMAGES="$($G artifacts docker images list "${IMAGE_PATH}" \
  --include-tags \
  --format='value(package,version)' 2>/dev/null || true)"

if [ -n "${IMAGES}" ]; then
  echo "deleting images under ${IMAGE_PATH}"
  while read -r pkg ver; do
    [ -n "${pkg}" ] && [ -n "${ver}" ] || continue
    $G artifacts docker images delete "${pkg}@${ver}" --delete-tags || true
  done <<< "${IMAGES}"
fi

# Verify nothing labelled adk-kata=witness-receipt-and-completeness remains.
REMAINING_SERVICES="$($G run services list \
  --region="${REGION}" \
  --filter="metadata.labels.${LABEL_KEY}=${LABEL_VAL}" \
  --format='value(metadata.name)')"
REMAINING_IMAGES="$($G artifacts docker images list "${IMAGE_PATH}" \
  --format='value(version)' 2>/dev/null || true)"

echo "remaining_services=${REMAINING_SERVICES:-<none>}"
echo "remaining_images=${REMAINING_IMAGES:-<none>}"

if [ -n "${REMAINING_SERVICES}" ] || [ -n "${REMAINING_IMAGES}" ]; then
  echo "teardown incomplete — resources remain" >&2
  exit 1
fi

echo "ok — all ${LABEL_KEY}=${LABEL_VAL} resources removed"
