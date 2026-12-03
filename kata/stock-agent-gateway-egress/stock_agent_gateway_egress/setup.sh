#!/usr/bin/env bash
# Provision cloud-tier resources for stock_agent_gateway_egress. Idempotent.
#
# Prerequisite (Early Access, BYO gateway):
#   Agent Gateway for Cloud Run is a gated Limited Preview (allowlisted project in
#   us-central1 or europe-west1) with an existing self-managed Agent Gateway backed by
#   Secure Web Proxy, a VPC/subnet for Direct VPC egress, an IAP ExtensionBinding, and
#   a CA Service pool for TLS inspection.
#
# Required inputs:
#   - ../env.sh (written by the root ./setup.sh): PROJECT_ID, REGION, KATA_REPO
#   - Kata env (your existing gateway coordinates):
#       KATA_AGW      — AgentGateway resource name
#       KATA_SWP      — underlying Secure Web Proxy gateway name (auto-derived from KATA_AGW if unset)
#       KATA_NETWORK  — VPC network name
#       KATA_SUBNET   — VPC subnet name for Direct VPC egress
#       KATA_CA_POOL  — CA Service pool name backing SWP TLS inspection
#
# Resources created by this kata (exact operator-approved set):
#   1. Cloud Run agent service `kata-stock-agent-gateway-egress` (ambient networking,
#      agent-identity, Direct VPC egress=all, AGENT_GATEWAY_ROOT_CERT, label adk-kata=stock-agent-gateway-egress)
#   2. EgressRouting `kata-agw-route` routing the service through $KATA_SWP
#   3. IAM Unified Access Policy `kata-agw-allow` + project binding `kata-agw-allow`
#      allowing ONLY destination.unregistered.host == 'api.open-meteo.com' or 'timeapi.io'
#      for this service's derived Agent Identity principal
set -euo pipefail

KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$KATA_DIR/../env.sh"

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — run the shared setup first: PROJECT_ID=<your-project> ./setup.sh in the parent folder" >&2
  exit 2
fi

# shellcheck source=../env.sh
source "$ENV_FILE"

for var in PROJECT_ID REGION KATA_REPO; do
  if [ -z "${!var:-}" ]; then
    echo "missing required variable $var in $ENV_FILE" >&2
    exit 2
  fi
done

missing_byo=()
for var in KATA_AGW KATA_NETWORK KATA_SUBNET KATA_CA_POOL; do
  if [ -z "${!var:-}" ]; then
    missing_byo+=("$var")
  fi
done
if [ "${#missing_byo[@]}" -gt 0 ]; then
  echo "missing BYO Agent Gateway environment variable(s): ${missing_byo[*]}" >&2
  echo "Set your existing Agent Gateway coordinates before running setup.sh, for example:" >&2
  echo "  KATA_AGW=<agent-gateway> KATA_SWP=<swp-gateway> KATA_NETWORK=<vpc> KATA_SUBNET=<subnet> KATA_CA_POOL=<ca-pool> $0" >&2
  exit 2
fi

SERVICE="kata-stock-agent-gateway-egress"
LABEL_KEY="adk-kata"
LABEL_VAL="stock-agent-gateway-egress"
EGRESS_ROUTING="kata-agw-route"
UAP_NAME="kata-agw-allow"
UAP_BINDING="kata-agw-allow"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
IMAGE="$KATA_REPO/$SERVICE:latest"
G="gcloud --project=$PROJECT_ID --quiet"

TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

# Resolve KATA_SWP from KATA_AGW if the caller did not set it explicitly.
if [ -z "${KATA_SWP:-}" ]; then
  swp_uri=$($G beta network-services agent-gateways describe "$KATA_AGW" \
    --location="$REGION" \
    --format="value(selfManaged.resourceUris[0])" 2>/dev/null || true)
  KATA_SWP="${swp_uri##*/}"
  if [ -z "$KATA_SWP" ]; then
    echo "could not resolve KATA_SWP from AgentGateway $KATA_AGW in $REGION — set KATA_SWP explicitly" >&2
    exit 2
  fi
  echo "resolved KATA_SWP=$KATA_SWP from AgentGateway $KATA_AGW"
fi

# Derive project number and organization ID at runtime (never hardcoded).
PROJECT_NUMBER=$($G projects describe "$PROJECT_ID" --format="value(projectNumber)")
if [ -z "$PROJECT_NUMBER" ]; then
  echo "failed to derive projectNumber for $PROJECT_ID" >&2
  exit 1
fi

ORG_ID=$($G projects get-ancestors "$PROJECT_ID" --format="value(id,type)" | awk '$2=="organization"{print $1}')
if [ -n "$ORG_ID" ]; then
  TRUST_DOMAIN="agents.global.org-${ORG_ID}.system.id.goog"
else
  echo "no organization ancestor found for $PROJECT_ID — using project trust domain" >&2
  TRUST_DOMAIN="agents.global.proj-${PROJECT_NUMBER}.system.id.goog"
fi

AGENT_PRINCIPAL="principal://${TRUST_DOMAIN}/resources/run/projects/${PROJECT_NUMBER}/locations/${REGION}/services/${SERVICE}"
echo "derived agent principal: $AGENT_PRINCIPAL"

# 1. Export the SWP TLS inspection CA root cert(s) into gitignored .kata/.
mkdir -p "$KATA_LOCAL_DIR"
chmod 700 "$KATA_LOCAL_DIR"
CA_CERT_FILE="$KATA_LOCAL_DIR/agent-gateway-root.crt"
echo "exporting CA certificates from pool $KATA_CA_POOL ($REGION) to $CA_CERT_FILE"
$G privateca pools get-ca-certs "$KATA_CA_POOL" \
  --location="$REGION" \
  --output-file="$CA_CERT_FILE"
chmod 600 "$CA_CERT_FILE"

# 2. Build container image (.dockerignore excludes .kata/, tests/, and setup/smoke/teardown scripts).
echo "building $IMAGE"
$G builds submit --tag "$IMAGE" "$KATA_DIR"

# 3. Deploy Cloud Run service with Agent Identity + ambient networking + Direct VPC egress=all.
python3 - "$CA_CERT_FILE" "$TMPD/env.yaml" <<'PY'
import json
import pathlib
import sys

cert_pem = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
env_map = {
    "KATA_MODE": "cloud",
    "GOOGLE_API_USE_CLIENT_CERTIFICATE": "false",
    "GOOGLE_API_USE_MTLS_ENDPOINT": "never",
    "AGENT_GATEWAY_ROOT_CERT": cert_pem,
}
lines = [f"{k}: {json.dumps(v)}" for k, v in env_map.items()]
pathlib.Path(sys.argv[2]).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

# 3a. EgressRouting FIRST (before the deploy): Traffic Director needs time to publish the route to the sidecar;
#     until it does, the sidecar passes traffic straight through (seen 2026-12-02). Direct all outbound traffic from $SERVICE through $KATA_SWP.
GATEWAY_URI="//networkservices.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/gateways/${KATA_SWP}"
WORKLOAD_URI="//run.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/services/${SERVICE}"

if $G alpha network-services egress-routings describe "$EGRESS_ROUTING" --location="$REGION" >/dev/null 2>&1; then
  echo "updating EgressRouting $EGRESS_ROUTING"
  $G alpha network-services egress-routings update "$EGRESS_ROUTING" \
    --location="$REGION" \
    --gateway="$GATEWAY_URI" \
    --sources="workloadUri=$WORKLOAD_URI" \
    --labels="$LABEL_KEY=$LABEL_VAL"
else
  echo "creating EgressRouting $EGRESS_ROUTING -> $KATA_SWP"
  $G alpha network-services egress-routings create "$EGRESS_ROUTING" \
    --location="$REGION" \
    --gateway="$GATEWAY_URI" \
    --sources="workloadUri=$WORKLOAD_URI" \
    --labels="$LABEL_KEY=$LABEL_VAL" \
    --description="adk-kata=stock-agent-gateway-egress: route agent egress through SWP"
fi

echo "deploying $SERVICE in $REGION (ambient networking + agent-identity + vpc-egress=all)"
$G beta run deploy "$SERVICE" \
  --image="$IMAGE" \
  --region="$REGION" \
  --no-allow-unauthenticated \
  --functional-type=agent \
  --identity-type=agent-identity \
  --ambient-networking \
  --network="$KATA_NETWORK" \
  --subnet="$KATA_SUBNET" \
  --vpc-egress=all \
  --labels="$LABEL_KEY=$LABEL_VAL" \
  --env-vars-file="$TMPD/env.yaml" \
  --memory=512Mi \
  --max-instances=2

# 5. IAM Unified Access Policy allowing ONLY api.open-meteo.com and timeapi.io for $AGENT_PRINCIPAL.
python3 - "$AGENT_PRINCIPAL" "$TMPD/uap-rules.json" <<'PY'
import json
import pathlib
import sys

principal = sys.argv[1]
rules = [
    {
        "description": "Allow stock_agent_gateway_egress only to api.open-meteo.com and timeapi.io",
        "effect": "ALLOW",
        "principals": [principal],
        "operation": {
            "permissions": ["iap.googleapis.com/resources.egressViaIAP"],
        },
        "conditions": {
            "iap.googleapis.com": {
                "expression": (
                    "destination.unregistered.host == 'api.open-meteo.com' "
                    "|| destination.unregistered.host == 'timeapi.io'"
                ),
            }
        },
    }
]
pathlib.Path(sys.argv[2]).write_text(json.dumps(rules, indent=2) + "\n", encoding="utf-8")
PY

if $G iam access-policies describe "$UAP_NAME" --location=global >/dev/null 2>&1; then
  echo "updating IAM Unified Access Policy $UAP_NAME"
  $G iam access-policies update "$UAP_NAME" \
    --location=global \
    --details-rules="$TMPD/uap-rules.json"
else
  echo "creating IAM Unified Access Policy $UAP_NAME"
  $G iam access-policies create "$UAP_NAME" \
    --location=global \
    --display-name="kata-agw-allow (stock_agent_gateway_egress)" \
    --annotations="$LABEL_KEY=$LABEL_VAL" \
    --details-rules="$TMPD/uap-rules.json"
fi

if $G iam policy-bindings describe "$UAP_BINDING" --location=global >/dev/null 2>&1; then
  echo "IAM PolicyBinding $UAP_BINDING already present"
else
  echo "binding IAM Unified Access Policy $UAP_NAME to project $PROJECT_ID"
  $G iam policy-bindings create "$UAP_BINDING" \
    --location=global \
    --policy="projects/${PROJECT_ID}/locations/global/accessPolicies/${UAP_NAME}" \
    --target-resource="//cloudresourcemanager.googleapis.com/projects/${PROJECT_ID}" \
    --policy-kind=access \
    --display-name="kata-agw-allow binding" \
    --annotations="$LABEL_KEY=$LABEL_VAL"
fi

URL=$($G run services describe "$SERVICE" --region="$REGION" --format="value(status.url)")
echo "ok — deployed $SERVICE ($URL), EgressRouting $EGRESS_ROUTING, and UAP $UAP_NAME."
echo "Note: EgressRouting and UAP bindings can take up to ~5 minutes to propagate; smoke.sh retries allowed calls for up to 6 minutes."
