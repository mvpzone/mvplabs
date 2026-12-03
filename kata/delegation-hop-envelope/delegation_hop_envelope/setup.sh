#!/usr/bin/env bash
# Deploy the delegation_hop_envelope fixed app to Cloud Run. Idempotent.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

for var in PROJECT_ID REGION KATA_REPO KATA_SA; do
  if [ -z "${!var:-}" ]; then
    echo "missing required variable $var in $ENV_FILE" >&2
    exit 2
  fi
done

SERVICE="kata-delegation-hop-envelope"
LABEL_KEY="adk-kata"
LABEL_VAL="delegation-hop-envelope"
IMAGE="$KATA_REPO/$SERVICE:latest"
G="gcloud --project=$PROJECT_ID --quiet"

echo "building $IMAGE"
$G builds submit --tag "$IMAGE" "$KATA_DIR"

echo "deploying $SERVICE in $REGION"
$G run deploy "$SERVICE" \
  --image "$IMAGE" \
  --region "$REGION" \
  --no-allow-unauthenticated \
  --service-account "$KATA_SA" \
  --labels "$LABEL_KEY=$LABEL_VAL" \
  --memory 512Mi \
  --max-instances 2

URL=$($G run services describe "$SERVICE" --region "$REGION" --format="value(status.url)")
echo "ok — deployed $SERVICE at $URL"
