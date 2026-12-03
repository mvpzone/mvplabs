#!/usr/bin/env bash
# Tear down EVERY resource created by stock_agent_registry (BYO gateway untouched).
# Idempotent. Deletes non-labellable IAM UAP resources, EgressRouting, and the run.invoker
# binding on the shared `kata-mcp-tools` BY NAME, deletes the agent service `kata-stock-agent-registry`,
# its Artifact Registry images + local .kata/, and verifies every resource AND the agent's auto-registered
# Agent Registry entry are gone. The shared MCP server `kata-mcp-tools` is NOT touched
# (kata_mcp_tools/teardown.sh removes it).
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
LABEL_VAL="stock-agent-registry"
LABEL_FILTER="metadata.labels.${LABEL_KEY}=${LABEL_VAL}"
TOOLS_SERVICE="kata-mcp-tools"   # shared; used, never deleted here
AGENT_SERVICE="kata-stock-agent-registry"
AGENT_IMAGE_PATH="$KATA_REPO/$AGENT_SERVICE"
EGRESS_ROUTING="kata-sar-route"
UAP_NAME="kata-sar-allow"
UAP_BINDING="kata-sar-allow"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
G="gcloud --project=$PROJECT_ID --quiet"

# Derive agent principal so we can remove its roles/run.invoker binding on kata-mcp-tools by name.
PROJECT_NUMBER=$($G projects describe "$PROJECT_ID" --format="value(projectNumber)" 2>/dev/null || true)
ORG_ID=$($G projects get-ancestors "$PROJECT_ID" --format="value(id,type)" 2>/dev/null | awk '$2=="organization"{print $1}')
AGENT_PRINCIPAL=""
if [ -n "$PROJECT_NUMBER" ]; then
  if [ -n "$ORG_ID" ]; then
    TRUST_DOMAIN="agents.global.org-${ORG_ID}.system.id.goog"
  else
    TRUST_DOMAIN="agents.global.project-${PROJECT_NUMBER}.system.id.goog"
  fi
  AGENT_PRINCIPAL="principal://${TRUST_DOMAIN}/resources/run/projects/${PROJECT_NUMBER}/locations/${REGION}/services/${AGENT_SERVICE}"
fi

# 1. Delete IAM PolicyBinding `kata-sar-allow` BY NAME first (required before deleting policy).
if $G iam policy-bindings describe "$UAP_BINDING" --location=global >/dev/null 2>&1; then
  echo "deleting IAM PolicyBinding $UAP_BINDING"
  $G iam policy-bindings delete "$UAP_BINDING" --location=global
fi

# 2. Delete IAM Unified Access Policy `kata-sar-allow` BY NAME.
if $G iam access-policies describe "$UAP_NAME" --location=global >/dev/null 2>&1; then
  echo "deleting IAM Unified Access Policy $UAP_NAME"
  $G iam access-policies delete "$UAP_NAME" --location=global
fi

# 3. Delete EgressRouting `kata-sar-route` BY NAME.
if $G alpha network-services egress-routings describe "$EGRESS_ROUTING" --location="$REGION" >/dev/null 2>&1; then
  echo "deleting EgressRouting $EGRESS_ROUTING"
  $G alpha network-services egress-routings delete "$EGRESS_ROUTING" --location="$REGION"
fi

# 4. Remove IAM `roles/run.invoker` binding on `kata-mcp-tools` BY NAME (if service still exists).
if [ -n "$AGENT_PRINCIPAL" ] && $G run services describe "$TOOLS_SERVICE" --region="$REGION" >/dev/null 2>&1; then
  echo "removing roles/run.invoker binding for $AGENT_PRINCIPAL on $TOOLS_SERVICE (if present)"
  $G run services remove-iam-policy-binding "$TOOLS_SERVICE" \
    --region="$REGION" \
    --member="$AGENT_PRINCIPAL" \
    --role="roles/run.invoker" >/dev/null 2>&1 || true
fi

# 5. Delete Cloud Run services labelled adk-kata=stock-agent-registry AND the named agent service.
services_to_delete=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
for named_svc in "$AGENT_SERVICE"; do
  if $G run services describe "$named_svc" --region="$REGION" >/dev/null 2>&1; then
    services_to_delete="${services_to_delete} ${named_svc}"
  fi
done
# Deduplicate while preserving strict kata-* safety check.
unique_services=$(printf '%s\n' $services_to_delete | awk 'NF && !seen[$0]++')
for svc in $unique_services; do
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

# 6. Delete Artifact Registry images for the agent service.
for img_path in "$AGENT_IMAGE_PATH"; do
  existing_images=$($G artifacts docker images list "$img_path" --format="value(package)" 2>/dev/null || true)
  if [ -n "$existing_images" ]; then
    echo "deleting images at $img_path"
    $G artifacts docker images delete "$img_path" --delete-tags
  fi
done

# 7. Remove local exported gateway CA cert directory .kata/.
if [ -d "$KATA_LOCAL_DIR" ]; then
  echo "removing local directory $KATA_LOCAL_DIR"
  rm -rf "$KATA_LOCAL_DIR"
fi

# 8. Prove EVERY resource is gone — including auto-deregistered Agent Registry entries.
remaining_services=$($G run services list --region="$REGION" --filter="$LABEL_FILTER" --format="value(metadata.name)")
for named_svc in "$AGENT_SERVICE"; do
  if $G run services describe "$named_svc" --region="$REGION" >/dev/null 2>&1; then
    remaining_services="${remaining_services} ${named_svc}"
  fi
done
remaining_services=$(printf '%s\n' $remaining_services | awk 'NF && !seen[$0]++' | tr '\n' ' ' | sed 's/ $//')

remaining_images=""
for img_path in "$AGENT_IMAGE_PATH"; do
  found=$($G artifacts docker images list "$img_path" --format="value(package)" 2>/dev/null || true)
  if [ -n "$found" ]; then
    remaining_images="${remaining_images} ${found}"
  fi
done
remaining_images=$(echo "$remaining_images" | xargs || true)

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

# Poll briefly for Cloud Run auto-deregistration in Agent Registry (async after service delete).
remaining_registry_mcp=""
remaining_registry_agents=""
for _attempt in $(seq 1 12); do
  agent_list=$($G agent-registry agents list --location="$REGION" --format=json 2>/dev/null || echo "[]")

  remaining_registry_agents=$(python3 /dev/fd/3 "$AGENT_SERVICE" <<<"$agent_list" 3<<'PY'
import json
import sys

svc = sys.argv[1]
items = json.load(sys.stdin) or []
found = []
for item in items:
    display = str(item.get("displayName", ""))
    attrs = item.get("attributes") or {}
    ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
    if display == svc or ref.endswith(f"/services/{svc}"):
        found.append(str(item.get("name", display)))
print(" ".join(found))
PY
  )

  if [ -z "$remaining_registry_mcp" ] && [ -z "$remaining_registry_agents" ]; then
    break
  fi
  echo "waiting for Agent Registry auto-deregistration ($REGION)..." >&2
  sleep 5
done

remaining_local=""
[ -d "$KATA_LOCAL_DIR" ] && remaining_local="$KATA_LOCAL_DIR"

echo "remaining_services=${remaining_services:-<none>}"
echo "remaining_images=${remaining_images:-<none>}"
echo "remaining_routings=${remaining_routings:-<none>}"
echo "remaining_bindings=${remaining_bindings:-<none>}"
echo "remaining_policies=${remaining_policies:-<none>}"
echo "remaining_registry_mcp=${remaining_registry_mcp:-<none>}"
echo "remaining_registry_agents=${remaining_registry_agents:-<none>}"
echo "remaining_local=${remaining_local:-<none>}"

if [ -n "$remaining_services" ] || [ -n "$remaining_images" ] || [ -n "$remaining_routings" ] \
   || [ -n "$remaining_bindings" ] || [ -n "$remaining_policies" ] \
   || [ -n "$remaining_registry_mcp" ] || [ -n "$remaining_registry_agents" ] \
   || [ -n "$remaining_local" ]; then
  echo "teardown incomplete — resources remain for $LABEL_KEY=$LABEL_VAL" >&2
  exit 1
fi

echo "ok — stock_agent_registry cleanly removed (including Agent Registry auto-deregistration)"
