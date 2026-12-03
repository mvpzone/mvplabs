#!/usr/bin/env bash
# Tear down EVERY resource created by stock_agent_gateway_egress (BYO gateway untouched).
# Idempotent. Deletes non-labellable IAM UAP resources and EgressRouting BY NAME, plus
# labelled Cloud Run service, Artifact Registry images, and local .kata/, then lists every
# resource to prove nothing remains.
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — nothing to tear down" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

LABEL_KEY="adk-kata"
LABEL_VAL="stock-agent-gateway-egress"
LABEL_FILTER="metadata.labels.${LABEL_KEY}=${LABEL_VAL}"
SERVICE="kata-stock-agent-gateway-egress"
IMAGE_PATH="$KATA_REPO/$SERVICE"
EGRESS_ROUTING="kata-agw-route"
UAP_NAME="kata-agw-allow"
UAP_BINDING="kata-agw-allow"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
G="gcloud --project=$PROJECT_ID --quiet"

# 1. Delete IAM PolicyBinding `kata-agw-allow` BY NAME first (required before deleting policy).
if $G iam policy-bindings describe "$UAP_BINDING" --location=global >/dev/null 2>&1; then
  echo "deleting IAM PolicyBinding $UAP_BINDING"
  $G iam policy-bindings delete "$UAP_BINDING" --location=global
fi

# 2. Delete IAM Unified Access Policy `kata-agw-allow` BY NAME.
if $G iam access-policies describe "$UAP_NAME" --location=global >/dev/null 2>&1; then
  echo "deleting IAM Unified Access Policy $UAP_NAME"
  $G iam access-policies delete "$UAP_NAME" --location=global
fi

# 3. Delete EgressRouting `kata-agw-route` BY NAME.
if $G alpha network-services egress-routings describe "$EGRESS_ROUTING" --location="$REGION" >/dev/null 2>&1; then
  echo "deleting EgressRouting $EGRESS_ROUTING"
  $G alpha network-services egress-routings delete "$EGRESS_ROUTING" --location="$REGION"
fi

# 4. Delete Cloud Run service(s) labelled adk-kata=stock-agent-gateway-egress.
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

# 5. Delete Artifact Registry images for kata-stock-agent-gateway-egress.
existing_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
if [ -n "$existing_images" ]; then
  echo "deleting images at $IMAGE_PATH"
  $G artifacts docker images delete "$IMAGE_PATH" --delete-tags
fi

# 6. Remove local exported gateway CA cert directory .kata/.
if [ -d "$KATA_LOCAL_DIR" ]; then
  echo "removing local directory $KATA_LOCAL_DIR"
  rm -rf "$KATA_LOCAL_DIR"
fi

# 7. Prove every resource is gone (by label and by name).
remaining_services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
remaining_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
remaining_routings=$($G alpha network-services egress-routings list \
  --location="$REGION" \
  --filter="name~'/egressRoutings/${EGRESS_ROUTING}$'" \
  --format="value(name)" 2>/dev/null || true)
remaining_bindings=$($G iam policy-bindings list \
  --location=global \
  --filter="name~'/policyBindings/${UAP_BINDING}$'" \
  --format="value(name)" 2>/dev/null || true)
remaining_policies=$($G iam access-policies list \
  --location=global \
  --filter="name~'/accessPolicies/${UAP_NAME}$'" \
  --format="value(name)" 2>/dev/null || true)
remaining_local=""
[ -d "$KATA_LOCAL_DIR" ] && remaining_local="$KATA_LOCAL_DIR"

echo "remaining_services=${remaining_services:-<none>}"
echo "remaining_images=${remaining_images:-<none>}"
echo "remaining_routings=${remaining_routings:-<none>}"
echo "remaining_bindings=${remaining_bindings:-<none>}"
echo "remaining_policies=${remaining_policies:-<none>}"
echo "remaining_local=${remaining_local:-<none>}"

if [ -n "$remaining_services" ] || [ -n "$remaining_images" ] || [ -n "$remaining_routings" ] \
   || [ -n "$remaining_bindings" ] || [ -n "$remaining_policies" ] || [ -n "$remaining_local" ]; then
  echo "teardown incomplete — resources remain for $LABEL_KEY=$LABEL_VAL" >&2
  exit 1
fi

echo "ok — stock_agent_gateway_egress cleanly removed"
