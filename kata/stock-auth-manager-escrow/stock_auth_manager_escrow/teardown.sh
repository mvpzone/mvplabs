#!/usr/bin/env bash
# Tear down EVERY cloud and local resource created for stock_auth_manager_escrow. Idempotent.
# Deletes labelled resources (both Cloud Run services, Artifact Registry images) plus
# non-labellable / soft-deletable resources BY NAME (provider IAM binding, auth provider `kata-sam-key`,
# project serviceUsageConsumer binding, SA tokenCreator binding, SA `kata-sam`) and local `.kata/`,
# then lists every resource by label and by name to prove nothing active remains.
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
LABEL_VAL="stock-auth-manager-escrow"
LABEL_FILTER="metadata.labels.${LABEL_KEY}=${LABEL_VAL}"
SERVICE="kata-stock-auth-manager-escrow"
IMAGE_PATH="$KATA_REPO/$SERVICE"
PROVIDER_ID="kata-sam-key"
AGENT_SA_NAME="kata-sam"
AGENT_SA="${AGENT_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
G="gcloud --project=$PROJECT_ID --quiet"

OPERATOR_MEMBER=""
if [ -f "$KATA_LOCAL_DIR/local.env" ]; then
  # shellcheck source=.kata/local.env
  source "$KATA_LOCAL_DIR/local.env"
fi
if [ -z "$OPERATOR_MEMBER" ]; then
  acct="$(gcloud config get-value account 2>/dev/null || true)"
  if [ -n "$acct" ]; then
    case "$acct" in
      *.gserviceaccount.com) OPERATOR_MEMBER="serviceAccount:$acct" ;;
      *) OPERATOR_MEMBER="user:$acct" ;;
    esac
  fi
fi

# 1. Delete Cloud Run services labelled adk-kata=stock-auth-manager-escrow (agent + echo; removes echo run.invoker binding).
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

# 2. Delete Artifact Registry images for kata-stock-auth-manager-escrow.
existing_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
if [ -n "$existing_images" ]; then
  echo "deleting images at $IMAGE_PATH"
  $G artifacts docker images delete "$IMAGE_PATH" --delete-tags
fi

# 3. Remove provider IAM binding and delete active Auth Manager provider `kata-sam-key` BY NAME.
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
active_provider=""
case "$(provider_state)" in ""|DELETED) ;; *) active_provider="$PROVIDER_ID" ;; esac
if [ -n "$active_provider" ]; then
  echo "removing roles/agentidentity.user binding on $PROVIDER_ID ($REGION) for serviceAccount:$AGENT_SA"
  $G agent-identity auth-providers remove-iam-policy-binding "$PROVIDER_ID" \
    --location="$REGION" \
    --member="serviceAccount:$AGENT_SA" \
    --role="roles/agentidentity.user" >/dev/null 2>&1 || true
  echo "deleting auth provider $PROVIDER_ID in $REGION (soft-delete; active list becomes empty)"
  $G agent-identity auth-providers delete "$PROVIDER_ID" --location="$REGION"
fi

# 4. Remove approved project IAM binding (roles/serviceusage.serviceUsageConsumer for kata-sam).
project_binding=$($G projects get-iam-policy "$PROJECT_ID" \
  --flatten="bindings[].members" \
  --filter="bindings.role=roles/serviceusage.serviceUsageConsumer AND bindings.members=serviceAccount:${AGENT_SA}" \
  --format="value(bindings.members)" 2>/dev/null || true)
if [ -n "$project_binding" ]; then
  echo "removing roles/serviceusage.serviceUsageConsumer on project $PROJECT_ID for serviceAccount:$AGENT_SA"
  $G projects remove-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$AGENT_SA" \
    --role="roles/serviceusage.serviceUsageConsumer" \
    --condition=None >/dev/null
fi

# 5. Remove operator impersonation binding and delete service account `kata-sam` BY NAME.
if $G iam service-accounts describe "$AGENT_SA" >/dev/null 2>&1; then
  if [ -n "$OPERATOR_MEMBER" ]; then
    echo "removing roles/iam.serviceAccountTokenCreator on $AGENT_SA for $OPERATOR_MEMBER"
    $G iam service-accounts remove-iam-policy-binding "$AGENT_SA" \
      --member="$OPERATOR_MEMBER" \
      --role="roles/iam.serviceAccountTokenCreator" >/dev/null 2>&1 || true
  fi
  echo "deleting service account $AGENT_SA"
  $G iam service-accounts delete "$AGENT_SA"
fi

# 6. Delete local .kata/ folder (synthetic key + local.env).
if [ -d "$KATA_LOCAL_DIR" ]; then
  echo "removing local directory $KATA_LOCAL_DIR"
  rm -rf "$KATA_LOCAL_DIR"
fi

# 7. Prove every resource is gone (by label and by name).
remaining_services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
remaining_images=$($G artifacts docker images list "$IMAGE_PATH" --format="value(package)" 2>/dev/null || true)
remaining_providers=""
case "$(provider_state)" in ""|DELETED) ;; *) remaining_providers="$PROVIDER_ID" ;; esac
# IAM listings lag a delete by up to ~60 s; re-check, bounded, before calling the SA a leftover.
for _ in 1 2 3 4 5 6 7; do
  remaining_sa=$($G iam service-accounts list --filter="email=$AGENT_SA" --format="value(email)" 2>/dev/null || true)
  [ -z "$remaining_sa" ] && break
  sleep 10
done
remaining_project_binding=$($G projects get-iam-policy "$PROJECT_ID" \
  --flatten="bindings[].members" \
  --filter="bindings.role=roles/serviceusage.serviceUsageConsumer AND bindings.members=serviceAccount:${AGENT_SA}" \
  --format="value(bindings.members)" 2>/dev/null || true)
remaining_local=""
[ -d "$KATA_LOCAL_DIR" ] && remaining_local="$KATA_LOCAL_DIR"

echo "remaining_services=${remaining_services:-<none>}"
echo "remaining_images=${remaining_images:-<none>}"
echo "remaining_providers=${remaining_providers:-<none>}"
echo "remaining_sa=${remaining_sa:-<none>}"
echo "remaining_project_binding=${remaining_project_binding:-<none>}"
echo "remaining_local=${remaining_local:-<none>}"

if [ -n "$remaining_services" ] || [ -n "$remaining_images" ] || [ -n "$remaining_providers" ] \
   || [ -n "$remaining_sa" ] || [ -n "$remaining_project_binding" ] || [ -n "$remaining_local" ]; then
  echo "teardown incomplete — resources remain for $LABEL_KEY=$LABEL_VAL" >&2
  exit 1
fi

echo "ok — stock_auth_manager_escrow cleanly removed"
