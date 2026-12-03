#!/usr/bin/env bash
# Provision platform resources for stock_auth_manager_escrow (local + cloud modes). Idempotent.
#
# Resources created (exact operator-approved set; APIs agentidentity.googleapis.com and
# agentidentitycredentials.googleapis.com must already be enabled in the project):
#   1. Local .kata/ directory (0700, gitignored) holding synthetic_key.txt (0600) and local.env (0600)
#   2. Service account `kata-sam` (no broad project roles)
#   3. Auth Manager provider `kata-sam-key` (random synthetic API key; handles 30-day soft-delete via undelete + update + enable)
#   4. Approved IAM bindings ONLY:
#        - roles/agentidentity.user on provider `kata-sam-key` for `kata-sam`
#        - roles/iam.serviceAccountTokenCreator on `kata-sam` for the operator (local impersonation)
#        - roles/serviceusage.serviceUsageConsumer on project for `kata-sam`
#        - roles/run.invoker on echo service `kata-stock-auth-manager-escrow-echo` ONLY for `kata-sam`
#   5. Echo Cloud Run service `kata-stock-auth-manager-escrow-echo` (--no-allow-unauthenticated, zero-role KATA_SA)
#   6. Agent Cloud Run service `kata-stock-auth-manager-escrow` (--no-allow-unauthenticated, running as `kata-sam`, ZERO API key in env)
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

LABEL_KEY="adk-kata"
LABEL_VAL="stock-auth-manager-escrow"
SERVICE="kata-stock-auth-manager-escrow"
ECHO_SERVICE="kata-stock-auth-manager-escrow-echo"
PROVIDER_ID="kata-sam-key"
AGENT_SA_NAME="kata-sam"
AGENT_SA="${AGENT_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
PROVIDER_RESOURCE="projects/${PROJECT_ID}/locations/${REGION}/authProviders/${PROVIDER_ID}"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
KEY_FILE="$KATA_LOCAL_DIR/synthetic_key.txt"
IMAGE="$KATA_REPO/$SERVICE:latest"
G="gcloud --project=$PROJECT_ID --quiet"

# The local tier impersonates kata-sam FROM your Application Default Credentials, so the TokenCreator grant goes to the
# principal ADC resolves to (an impersonated or service-account ADC differs from the gcloud account); user ADC carries no
# email, so it falls back to the active gcloud account. Override with OPERATOR_ACCOUNT=<email>.
adc_principal() {
  python3 - 2>/dev/null <<'EOF' || true
import google.auth
c, _ = google.auth.default()
print(getattr(c, "_target_principal", None) or getattr(c, "service_account_email", None) or "")
EOF
}
OPERATOR_ACCOUNT="${OPERATOR_ACCOUNT:-$(adc_principal)}"
case "$OPERATOR_ACCOUNT" in default|"") OPERATOR_ACCOUNT="$(gcloud config get-value account 2>/dev/null || true)" ;; esac
if [ -z "$OPERATOR_ACCOUNT" ]; then
  echo "failed to resolve active gcloud account for local impersonation binding" >&2
  exit 2
fi
case "$OPERATOR_ACCOUNT" in
  *.gserviceaccount.com) OPERATOR_MEMBER="serviceAccount:$OPERATOR_ACCOUNT" ;;
  *) OPERATOR_MEMBER="user:$OPERATOR_ACCOUNT" ;;
esac

# 1. Generate (or reuse) a random synthetic API key inside gitignored .kata/ (never committed, never printed).
mkdir -p -m 700 "$KATA_LOCAL_DIR"
chmod 700 "$KATA_LOCAL_DIR"
if [ ! -s "$KEY_FILE" ]; then
  echo "generating random synthetic API key in $KEY_FILE (gitignored)"
  printf 'kata-sam-synth-%s\n' "$(openssl rand -hex 24)" > "$KEY_FILE"
  chmod 600 "$KEY_FILE"
else
  echo "reusing existing synthetic API key in $KEY_FILE"
  chmod 600 "$KEY_FILE"
fi
SYNTHETIC_KEY="$(tr -d '\r\n' < "$KEY_FILE")"

# 2. Service account `kata-sam` (dedicated runtime identity for this kata).
if ! $G iam service-accounts describe "$AGENT_SA" >/dev/null 2>&1; then
  echo "creating service account $AGENT_SA"
  $G iam service-accounts create "$AGENT_SA_NAME" \
    --display-name="kata-sam: stock_auth_manager_escrow runtime" \
    --description="${LABEL_KEY}=${LABEL_VAL}"
  for _ in 1 2 3 4 5; do
    $G iam service-accounts describe "$AGENT_SA" >/dev/null 2>&1 && break
    sleep 2
  done
else
  echo "service account $AGENT_SA already exists"
fi

# 3. Approved IAM bindings on project (quota consumer) and on kata-sam (local operator impersonation).
# A just-created service account takes up to ~60 s to become visible to IAM policy writes; retry, bounded.
iam_retry() {
  local i
  for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
    "$@" >/dev/null 2>&1 && return 0
    echo "  IAM not ready yet (attempt $i/12) — retrying in 10s" >&2
    sleep 10
  done
  "$@" >/dev/null
}
echo "granting roles/serviceusage.serviceUsageConsumer on project $PROJECT_ID to serviceAccount:$AGENT_SA"
iam_retry $G projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:$AGENT_SA" \
  --role="roles/serviceusage.serviceUsageConsumer" \
  --condition=None

echo "granting roles/iam.serviceAccountTokenCreator on $AGENT_SA to $OPERATOR_MEMBER"
iam_retry $G iam service-accounts add-iam-policy-binding "$AGENT_SA" \
  --member="$OPERATOR_MEMBER" \
  --role="roles/iam.serviceAccountTokenCreator"

# 4. Agent Identity Auth Manager provider `kata-sam-key` (handles 30-day soft-delete via list --show-deleted).
# `auth-providers list` can omit a provider that `describe` returns (seen 2026-12-02), so existence is ALWAYS by describe.
provider_state() {
  # A soft-deleted provider still describes with state=ENABLED and carries `deleted: true` (list --show-deleted omits it).
  local out
  out=$($G agent-identity auth-providers describe "$PROVIDER_ID" --location="$REGION" --format="value(deleted,state)" 2>/dev/null || true)
  case "$out" in
    "") echo "" ;;
    True*|true*) echo "DELETED" ;;
    *) echo "${out##*[[:space:]]}" ;;
  esac
}
PSTATE="$(provider_state)"
ACTIVE_MATCH=""; DELETED_MATCH=""
case "$PSTATE" in
  "") ;;
  DELETED) DELETED_MATCH="$PROVIDER_ID" ;;
  *) ACTIVE_MATCH="$PROVIDER_ID" ;;
esac

if [ -n "$DELETED_MATCH" ]; then
  echo "restoring soft-deleted auth provider $PROVIDER_ID in $REGION"
  $G agent-identity auth-providers undelete "$PROVIDER_ID" --location="$REGION"
  $G agent-identity auth-providers update "$PROVIDER_ID" \
    --location="$REGION" \
    --api-key="$SYNTHETIC_KEY" \
    --update-labels="${LABEL_KEY}=${LABEL_VAL}" \
    --description="${LABEL_KEY}=${LABEL_VAL}: synthetic API key for managed credential escrow kata"
  $G agent-identity auth-providers enable "$PROVIDER_ID" --location="$REGION"
elif [ -n "$ACTIVE_MATCH" ]; then
  echo "updating existing auth provider $PROVIDER_ID in $REGION"
  $G agent-identity auth-providers update "$PROVIDER_ID" \
    --location="$REGION" \
    --api-key="$SYNTHETIC_KEY" \
    --update-labels="${LABEL_KEY}=${LABEL_VAL}" \
    --description="${LABEL_KEY}=${LABEL_VAL}: synthetic API key for managed credential escrow kata"
  $G agent-identity auth-providers enable "$PROVIDER_ID" --location="$REGION" >/dev/null 2>&1 || true
else
  echo "creating auth provider $PROVIDER_ID in $REGION"
  $G agent-identity auth-providers create "$PROVIDER_ID" \
    --location="$REGION" \
    --api-key="$SYNTHETIC_KEY" \
    --labels="${LABEL_KEY}=${LABEL_VAL}" \
    --description="${LABEL_KEY}=${LABEL_VAL}: synthetic API key for managed credential escrow kata"
fi

# 5. Approved IAM binding: roles/agentidentity.user on provider `kata-sam-key` for `kata-sam`.
echo "granting roles/agentidentity.user on $PROVIDER_ID ($REGION) to serviceAccount:$AGENT_SA"
$G agent-identity auth-providers add-iam-policy-binding "$PROVIDER_ID" \
  --location="$REGION" \
  --member="serviceAccount:$AGENT_SA" \
  --role="roles/agentidentity.user" >/dev/null

# 6. Build container image (.dockerignore excludes .kata/ so synthetic_key.txt never enters the image).
echo "building $IMAGE"
$G builds submit --tag "$IMAGE" "$KATA_DIR"

# 7. Deploy echo endpoint (Places-shaped echo validating X-Goog-Api-Key only; runs as zero-role KATA_SA).
echo "deploying echo endpoint $ECHO_SERVICE in $REGION"
$G run deploy "$ECHO_SERVICE" \
  --image "$IMAGE" \
  --region "$REGION" \
  --no-allow-unauthenticated \
  --service-account "$KATA_SA" \
  --labels "${LABEL_KEY}=${LABEL_VAL}" \
  --command "python" \
  --args="-m,stock_auth_manager_escrow.echo_server" \
  --set-env-vars "ECHO_EXPECTED_API_KEY=$SYNTHETIC_KEY,ECHO_SERVICE_NAME=$ECHO_SERVICE" \
  --memory 256Mi \
  --max-instances 2

ECHO_URL=$($G run services describe "$ECHO_SERVICE" --region "$REGION" --format="value(status.url)")
if [ -z "$ECHO_URL" ]; then
  echo "failed to resolve URL for $ECHO_SERVICE" >&2
  exit 1
fi

# 8. Approved service-scoped IAM binding: roles/run.invoker on the echo service ONLY for `kata-sam`.
echo "granting roles/run.invoker on $ECHO_SERVICE to serviceAccount:$AGENT_SA"
$G run services add-iam-policy-binding "$ECHO_SERVICE" \
  --region "$REGION" \
  --member="serviceAccount:$AGENT_SA" \
  --role="roles/run.invoker" >/dev/null

# 9. Deploy agent service as `kata-sam` — ZERO API key in env, image, or args.
echo "deploying agent service $SERVICE in $REGION as $AGENT_SA"
$G run deploy "$SERVICE" \
  --image "$IMAGE" \
  --region "$REGION" \
  --no-allow-unauthenticated \
  --service-account "$AGENT_SA" \
  --labels "${LABEL_KEY}=${LABEL_VAL}" \
  --set-env-vars "KATA_MODE=cloud,KATA_PROJECT_ID=$PROJECT_ID,KATA_REGION=$REGION,KATA_AUTH_PROVIDER=$PROVIDER_RESOURCE,KATA_ECHO_URL=$ECHO_URL,KATA_AGENT_SA=$AGENT_SA" \
  --memory 512Mi \
  --max-instances 2

AGENT_URL=$($G run services describe "$SERVICE" --region "$REGION" --format="value(status.url)")

# 10. Write non-secret runtime coordinates to .kata/local.env (never contains the API key).
cat > "$KATA_LOCAL_DIR/local.env" <<LOCALENV
export PROJECT_ID=$PROJECT_ID
export REGION=$REGION
export PROVIDER_ID=$PROVIDER_ID
export AUTH_PROVIDER=$PROVIDER_RESOURCE
export AGENT_SA=$AGENT_SA
export ECHO_URL=$ECHO_URL
export AGENT_URL=$AGENT_URL
export OPERATOR_MEMBER=$OPERATOR_MEMBER
LOCALENV
chmod 600 "$KATA_LOCAL_DIR/local.env"

echo "ok — provisioned provider ($PROVIDER_ID), SA ($AGENT_SA), echo ($ECHO_URL), and agent ($AGENT_URL)"
