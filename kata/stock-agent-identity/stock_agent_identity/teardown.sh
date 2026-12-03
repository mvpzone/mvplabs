#!/usr/bin/env bash
# Tear down EVERY cloud and local resource created for stock_agent_identity. Idempotent.
# Deletes labelled resources (Cloud Run, Artifact Registry images, GCS bucket) plus
# non-labellable resources BY NAME (WIF provider, WIF pool, bucket IAM binding) and local .kata/,
# then lists every resource to prove nothing active remains.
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
LABEL_VAL="stock-agent-identity"
LABEL_FILTER="metadata.labels.${LABEL_KEY}=${LABEL_VAL}"
SERVICE="kata-stock-agent-identity"
IMAGE_PATH="$KATA_REPO/$SERVICE"
POOL_ID="kata-sai"
PROVIDER_ID="kata-sai-x509"
BUCKET="kata-stock-agent-identity-$PROJECT_ID"
EXPECTED_SPIFFE_ID="spiffe://kata.invalid/agent/inventory-reader"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
G="gcloud --project=$PROJECT_ID --quiet"

PROJECT_NUMBER=$($G projects describe "$PROJECT_ID" --format="value(projectNumber)" 2>/dev/null || true)

# 1. Delete Cloud Run services labelled adk-kata=stock-agent-identity.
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

# 2. Delete Artifact Registry images for kata-stock-agent-identity.
existing_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
if [ -n "$existing_images" ]; then
  echo "deleting images at $IMAGE_PATH"
  $G artifacts docker images delete "$IMAGE_PATH" --delete-tags
fi

# 3. Remove approved bucket IAM binding and delete the labelled kata bucket.
if $G storage buckets describe "gs://$BUCKET" >/dev/null 2>&1; then
  bucket_label=$($G storage buckets describe "gs://$BUCKET" --format="value(labels.adk-kata)" 2>/dev/null || true)
  if [ "$bucket_label" != "$LABEL_VAL" ]; then
    echo "refusing to delete gs://$BUCKET: missing label $LABEL_KEY=$LABEL_VAL (got ${bucket_label:-<none>})" >&2
    exit 1
  fi
  if [ -n "$PROJECT_NUMBER" ]; then
    SPIFFE_MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.spiffe_id/${EXPECTED_SPIFFE_ID}"
    echo "removing roles/storage.objectViewer binding for $SPIFFE_MEMBER on gs://$BUCKET"
    $G storage buckets remove-iam-policy-binding "gs://$BUCKET" \
      --role="roles/storage.objectViewer" \
      --member="$SPIFFE_MEMBER" >/dev/null 2>&1 || true
  fi
  echo "removing objects and deleting bucket gs://$BUCKET"
  $G storage rm --recursive "gs://$BUCKET/**" >/dev/null 2>&1 || true
  $G storage buckets delete "gs://$BUCKET"
fi

# 4. Delete WIF X.509 provider BY NAME (WIF providers do not support labels).
prov_state=$($G iam workload-identity-pools providers describe "$PROVIDER_ID" \
  --workload-identity-pool="$POOL_ID" --location=global --format="value(state)" 2>/dev/null || true)
if [ "$prov_state" = "ACTIVE" ]; then
  echo "deleting WIF provider $POOL_ID/$PROVIDER_ID"
  $G iam workload-identity-pools providers delete "$PROVIDER_ID" \
    --workload-identity-pool="$POOL_ID" --location=global
fi

# 5. Delete WIF pool BY NAME (WIF pools do not support labels).
pool_state=$($G iam workload-identity-pools describe "$POOL_ID" \
  --location=global --format="value(state)" 2>/dev/null || true)
if [ "$pool_state" = "ACTIVE" ]; then
  echo "deleting WIF pool $POOL_ID"
  $G iam workload-identity-pools delete "$POOL_ID" --location=global
fi

# 6. Delete local kata CA + leaf keys + credential configs in .kata/.
if [ -d "$KATA_LOCAL_DIR" ]; then
  echo "removing local PKI directory $KATA_LOCAL_DIR"
  rm -rf "$KATA_LOCAL_DIR"
fi

# 7. Prove every resource is gone (by label and by name).
remaining_services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
remaining_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
remaining_buckets=$($G storage buckets list "gs://$BUCKET" --format="value(name)" 2>/dev/null || true)
remaining_providers=$($G iam workload-identity-pools providers list \
  --workload-identity-pool="$POOL_ID" --location=global \
  --filter="name~'/providers/${PROVIDER_ID}$'" --format="value(name)" 2>/dev/null || true)
remaining_pools=$($G iam workload-identity-pools list \
  --location=global \
  --filter="name~'/workloadIdentityPools/${POOL_ID}$'" --format="value(name)" 2>/dev/null || true)
remaining_local=""
[ -d "$KATA_LOCAL_DIR" ] && remaining_local="$KATA_LOCAL_DIR"

echo "remaining_services=${remaining_services:-<none>}"
echo "remaining_images=${remaining_images:-<none>}"
echo "remaining_buckets=${remaining_buckets:-<none>}"
echo "remaining_providers=${remaining_providers:-<none>}"
echo "remaining_pools=${remaining_pools:-<none>}"
echo "remaining_local=${remaining_local:-<none>}"

if [ -n "$remaining_services" ] || [ -n "$remaining_images" ] || [ -n "$remaining_buckets" ] \
   || [ -n "$remaining_providers" ] || [ -n "$remaining_pools" ] || [ -n "$remaining_local" ]; then
  echo "teardown incomplete — resources remain for $LABEL_KEY=$LABEL_VAL" >&2
  exit 1
fi

echo "ok — stock_agent_identity cleanly removed"
