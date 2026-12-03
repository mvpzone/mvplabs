#!/usr/bin/env bash
# Provision platform resources for stock_agent_identity (local X.509 WIF + cloud tier). Idempotent.
#
# Resources created (exact operator-approved set):
#   1. Local kata CA + leaf SVIDs in .kata/ (0700, keys 0400, gitignored, never uploaded)
#   2. WIF pool `kata-sai` + X.509 provider `kata-sai-x509` (public trust store only)
#   3. GCS bucket `kata-stock-agent-identity-<project-id>` (label adk-kata=stock-agent-identity, 1 synthetic object)
#   4. IAM binding: roles/storage.objectViewer on THAT bucket for the expected attribute.spiffe_id principalSet
#   5. Local credential configs in .kata/ (google-auth key-file path; no ECP)
#   6. Cloud Run service `kata-stock-agent-identity` (fixed app, zero-role KATA_SA, label adk-kata=stock-agent-identity)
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

SERVICE="kata-stock-agent-identity"
LABEL_KEY="adk-kata"
LABEL_VAL="stock-agent-identity"
POOL_ID="kata-sai"
PROVIDER_ID="kata-sai-x509"
BUCKET="kata-stock-agent-identity-$PROJECT_ID"
EXPECTED_SPIFFE_ID="spiffe://kata.invalid/agent/inventory-reader"
WRONG_SPIFFE_ID="spiffe://kata.invalid/agent/other-agent"
AGENT_CN="kata-sai-inventory-reader"
WRONG_AGENT_CN="kata-sai-other-agent"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
IMAGE="$KATA_REPO/$SERVICE:latest"
G="gcloud --project=$PROJECT_ID --quiet"

PROJECT_NUMBER=$($G projects describe "$PROJECT_ID" --format="value(projectNumber)")
if [ -z "$PROJECT_NUMBER" ]; then
  echo "failed to resolve projectNumber for $PROJECT_ID" >&2
  exit 1
fi

run_py() {
  if [ -n "${KATA_PYTHON:-}" ]; then
    PYTHONPATH="$KATA_DIR/.." "$KATA_PYTHON" "$@"
  elif command -v python >/dev/null 2>&1 && python -c "import cryptography" 2>/dev/null; then
    PYTHONPATH="$KATA_DIR/.." python "$@"
  elif [ -x "$KATA_DIR/../.venv/bin/python" ]; then
    PYTHONPATH="$KATA_DIR/.." "$KATA_DIR/../.venv/bin/python" "$@"
  elif command -v uv >/dev/null 2>&1; then
    (cd "$KATA_DIR/.." && uv run python "$@")
  else
    PYTHONPATH="$KATA_DIR/.." python3 "$@"
  fi
}

# 1. Local kata CA + leaf SVIDs (private keys remain strictly local in .kata/ at mode 0400).
if [ ! -f "$KATA_LOCAL_DIR/trust_store.yaml" ] || [ ! -f "$KATA_LOCAL_DIR/agent-svid.key" ]; then
  echo "generating local P-256 kata CA and leaf SVIDs in $KATA_LOCAL_DIR"
  run_py -m stock_agent_identity.pki \
    --out "$KATA_LOCAL_DIR" \
    --expected-spiffe-id "$EXPECTED_SPIFFE_ID" \
    --wrong-spiffe-id "$WRONG_SPIFFE_ID" \
    --agent-cn "$AGENT_CN" \
    --wrong-agent-cn "$WRONG_AGENT_CN"
else
  echo "reusing existing local PKI in $KATA_LOCAL_DIR"
  chmod 700 "$KATA_LOCAL_DIR"
fi

# 2. WIF pool `kata-sai` (handles idempotent create or undelete after soft-delete).
POOL_STATE=$($G iam workload-identity-pools describe "$POOL_ID" --location=global --format="value(state)" 2>/dev/null || true)
if [ "$POOL_STATE" = "DELETED" ]; then
  echo "undeleting WIF pool $POOL_ID"
  $G iam workload-identity-pools undelete "$POOL_ID" --location=global
elif [ -z "$POOL_STATE" ]; then
  echo "creating WIF pool $POOL_ID"
  $G iam workload-identity-pools create "$POOL_ID" \
    --location=global \
    --display-name="kata-sai (stock_agent_identity)" \
    --description="adk-kata=stock-agent-identity: X.509 SPIFFE workload identity pool"
else
  echo "WIF pool $POOL_ID already $POOL_STATE"
fi

# 3. WIF X.509 provider `kata-sai-x509` (public trust_store.yaml only; private keys stay local).
MAPPING="google.subject=assertion.subject.dn.cn,attribute.spiffe_id=assertion.san.uri"
CONDITION="assertion.san.uri == '${EXPECTED_SPIFFE_ID}'"

PROV_STATE=$($G iam workload-identity-pools providers describe "$PROVIDER_ID" \
  --workload-identity-pool="$POOL_ID" --location=global --format="value(state)" 2>/dev/null || true)
if [ "$PROV_STATE" = "DELETED" ]; then
  echo "undeleting X.509 provider $POOL_ID/$PROVIDER_ID"
  $G iam workload-identity-pools providers undelete "$PROVIDER_ID" \
    --workload-identity-pool="$POOL_ID" --location=global
  PROV_STATE="ACTIVE"
fi

if [ -z "$PROV_STATE" ]; then
  echo "creating X.509 provider $POOL_ID/$PROVIDER_ID"
  $G iam workload-identity-pools providers create-x509 "$PROVIDER_ID" \
    --location=global \
    --workload-identity-pool="$POOL_ID" \
    --display-name="kata-sai-x509 (SPIFFE X.509)" \
    --description="adk-kata=stock-agent-identity: kata CA trust store and SPIFFE condition" \
    --trust-store-config-path="$KATA_LOCAL_DIR/trust_store.yaml" \
    --attribute-mapping="$MAPPING" \
    --attribute-condition="$CONDITION"
else
  echo "updating X.509 provider $POOL_ID/$PROVIDER_ID"
  $G iam workload-identity-pools providers update-x509 "$PROVIDER_ID" \
    --location=global \
    --workload-identity-pool="$POOL_ID" \
    --trust-store-config-path="$KATA_LOCAL_DIR/trust_store.yaml" \
    --attribute-mapping="$MAPPING" \
    --attribute-condition="$CONDITION"
fi

# 4. Read-only kata bucket (labelled adk-kata=stock-agent-identity) + 1 synthetic object.
if ! $G storage buckets describe "gs://$BUCKET" >/dev/null 2>&1; then
  echo "creating bucket gs://$BUCKET in $REGION"
  $G storage buckets create "gs://$BUCKET" \
    --location="$REGION" \
    --uniform-bucket-level-access \
    --public-access-prevention \
    --labels="$LABEL_KEY=$LABEL_VAL"
else
  echo "bucket gs://$BUCKET already exists — ensuring label $LABEL_KEY=$LABEL_VAL"
  $G storage buckets update "gs://$BUCKET" --update-labels="$LABEL_KEY=$LABEL_VAL"
fi

echo "uploading synthetic catalog object to gs://$BUCKET/inventory/catalog-sample.json"
printf '{"catalog":"kata-demo","items":[{"sku":"WIDGET-001","status":"in_stock"}]}\n' \
  | $G storage cp - "gs://$BUCKET/inventory/catalog-sample.json" --content-type="application/json"

# 5. Approved IAM binding: roles/storage.objectViewer on THAT bucket for the expected SPIFFE principalSet ONLY.
SPIFFE_MEMBER="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.spiffe_id/${EXPECTED_SPIFFE_ID}"
echo "granting roles/storage.objectViewer on gs://$BUCKET to $SPIFFE_MEMBER"
$G storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --role="roles/storage.objectViewer" \
  --member="$SPIFFE_MEMBER"

# 6. Local google-auth credential configs (written strictly inside .kata/; private keys never uploaded).
PROVIDER_RESOURCE="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}"
echo "writing local X.509 credential configs into $KATA_LOCAL_DIR"
$G iam workload-identity-pools create-cred-config "$PROVIDER_RESOURCE" \
  --credential-cert-path="$KATA_LOCAL_DIR/agent-svid.pem" \
  --credential-cert-private-key-path="$KATA_LOCAL_DIR/agent-svid.key" \
  --credential-cert-trust-chain-path="$KATA_LOCAL_DIR/trust_chain.pem" \
  --credential-cert-configuration-output-file="$KATA_LOCAL_DIR/certificate_config.json" \
  --output-file="$KATA_LOCAL_DIR/wif-x509.json"

$G iam workload-identity-pools create-cred-config "$PROVIDER_RESOURCE" \
  --credential-cert-path="$KATA_LOCAL_DIR/wrong-agent-svid.pem" \
  --credential-cert-private-key-path="$KATA_LOCAL_DIR/wrong-agent-svid.key" \
  --credential-cert-trust-chain-path="$KATA_LOCAL_DIR/trust_chain.pem" \
  --credential-cert-configuration-output-file="$KATA_LOCAL_DIR/certificate_config_wrong.json" \
  --output-file="$KATA_LOCAL_DIR/wif-x509-wrong.json"

cat > "$KATA_LOCAL_DIR/local.env" <<LOCALENV
export PROJECT_ID=$PROJECT_ID
export PROJECT_NUMBER=$PROJECT_NUMBER
export REGION=$REGION
export BUCKET_NAME=$BUCKET
export POOL_ID=$POOL_ID
export PROVIDER_ID=$PROVIDER_ID
export EXPECTED_SPIFFE_ID=$EXPECTED_SPIFFE_ID
export WRONG_SPIFFE_ID=$WRONG_SPIFFE_ID
export AGENT_CN=$AGENT_CN
export CRED_CONFIG_PATH=$KATA_LOCAL_DIR/wif-x509.json
export CERT_CONFIG_PATH=$KATA_LOCAL_DIR/certificate_config.json
export WRONG_CRED_CONFIG_PATH=$KATA_LOCAL_DIR/wif-x509-wrong.json
export WRONG_CERT_CONFIG_PATH=$KATA_LOCAL_DIR/certificate_config_wrong.json
LOCALENV
chmod 600 "$KATA_LOCAL_DIR/local.env"

# 7. Cloud tier: build container (.dockerignore excludes .kata/) and deploy to Cloud Run.
echo "building $IMAGE"
$G builds submit --tag "$IMAGE" "$KATA_DIR"

echo "deploying $SERVICE in $REGION"
$G run deploy "$SERVICE" \
  --image "$IMAGE" \
  --region "$REGION" \
  --no-allow-unauthenticated \
  --service-account "$KATA_SA" \
  --labels "$LABEL_KEY=$LABEL_VAL" \
  --set-env-vars "KATA_MODE=cloud,KATA_BUCKET=$BUCKET,KATA_EXPECTED_SPIFFE_ID=$EXPECTED_SPIFFE_ID,KATA_PROJECT_ID=$PROJECT_ID" \
  --memory 512Mi \
  --max-instances 2

URL=$($G run services describe "$SERVICE" --region "$REGION" --format="value(status.url)")
echo "ok — provisioned WIF ($POOL_ID/$PROVIDER_ID), bucket (gs://$BUCKET), local configs (.kata/), and Cloud Run ($URL)"
