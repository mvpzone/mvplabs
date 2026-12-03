#!/usr/bin/env bash
# Tear down every Cloud Run service and image created for delegation_hop_envelope. Idempotent.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — nothing to tear down" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

LABEL_FILTER="metadata.labels.adk-kata=delegation-hop-envelope"
IMAGE_PATH="$KATA_REPO/kata-delegation-hop-envelope"
G="gcloud --project=$PROJECT_ID --quiet"

services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
for svc in $services; do
  case "$svc" in
    kata-*)
      echo "deleting Cloud Run service $svc"
      $G run services delete "$svc" --region="$REGION"
      ;;
    *)
      echo "refusing to delete service without kata- prefix: $svc" >&2
      exit 1
      ;;
  esac
done

existing_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
if [ -n "$existing_images" ]; then
  echo "deleting images at $IMAGE_PATH"
  $G artifacts docker images delete "$IMAGE_PATH" --delete-tags
fi

remaining_services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
remaining_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)

echo "remaining_services=${remaining_services:-<none>}"
echo "remaining_images=${remaining_images:-<none>}"

if [ -n "$remaining_services" ] || [ -n "$remaining_images" ]; then
  echo "teardown incomplete — resources remain for adk-kata=delegation-hop-envelope" >&2
  exit 1
fi

echo "ok — delegation_hop_envelope cloud tier cleanly removed"
