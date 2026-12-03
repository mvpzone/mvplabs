#!/usr/bin/env bash
# Provision cloud-tier resources for stock_agent_registry. Idempotent.
# Needs the shared MCP server `kata-mcp-tools` (kata_mcp_tools/setup.sh) — used, never created or deleted here.
#
# Prerequisite (Early Access, BYO gateway + regional Agent Registry):
#   Agent Gateway for Cloud Run is a gated Limited Preview (allowlisted project in
#   us-central1 or europe-west1) with an existing self-managed Agent Gateway backed by
#   Secure Web Proxy, a VPC/subnet for Direct VPC egress, an IAP ExtensionBinding, a
#   CA Service pool for TLS inspection, and Agent Registry enabled in the same region
#   (the gateway reads ONLY its own region's registry).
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
#   1. (none — the MCP server is the shared `kata-mcp-tools`, deployed by kata_mcp_tools/setup.sh)
#   2. Cloud Run agent `kata-stock-agent-registry` (--functional-type=agent,
#      --identity-type=agent-identity, --ambient-networking, --vpc-egress=all,
#      AGENT_GATEWAY_ROOT_CERT, registry discovery env, label adk-kata=stock-agent-registry)
#   3. EgressRouting `kata-sar-route` routing the agent through $KATA_SWP
#   4. IAM Unified Access Policy `kata-sar-allow` + project binding `kata-sar-allow` (v1): on the registered
#      `kata-mcp-tools` toolspec entry, tools/list plus every tool the toolspec marks read-only
#      (tool.annotations.read_only_hint); everything else refused. No tool is named in the policy.
#   5. IAM grant: ONLY `roles/run.invoker` on `kata-mcp-tools` for this agent's principal
#   6. Registry entries created automatically by Cloud Run `--functional-type` auto-registration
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

TOOLS_SERVICE="kata-mcp-tools"   # shared (kata_mcp_tools/setup.sh); used, never deployed here
AGENT_SERVICE="kata-stock-agent-registry"
LABEL_KEY="adk-kata"
LABEL_VAL="stock-agent-registry"
EGRESS_ROUTING="kata-sar-route"
UAP_NAME="kata-sar-allow"
UAP_BINDING="kata-sar-allow"
KATA_LOCAL_DIR="$KATA_DIR/.kata"
AGENT_IMAGE="$KATA_REPO/$AGENT_SERVICE:latest"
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

AGENT_PRINCIPAL="principal://${TRUST_DOMAIN}/resources/run/projects/${PROJECT_NUMBER}/locations/${REGION}/services/${AGENT_SERVICE}"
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

# 2. USE the shared MCP server `kata-mcp-tools` (deployed by kata_mcp_tools/setup.sh). Never deploy or delete it here.
if ! $G run services describe "$TOOLS_SERVICE" --region="$REGION" >/dev/null 2>&1; then
  echo "shared MCP server $TOOLS_SERVICE not found in $REGION — deploy the shared kata-mcp-tools server first (its kata_mcp_tools/setup.sh, or ./setup.sh in its own folder)" >&2
  exit 2
fi
TOOLS_URL=$($G run services describe "$TOOLS_SERVICE" --region="$REGION" --format="value(status.url)")
if [ -z "$TOOLS_URL" ]; then
  echo "failed to read status.url for $TOOLS_SERVICE" >&2
  exit 1
fi

# 3. Find the regional Agent Registry entry for `kata-mcp-tools` that carries its toolspec.
echo "discovering auto-registered MCP server $TOOLS_SERVICE in Agent Registry ($REGION)"
MCP_ENTRY_JSON=""
for _attempt in $(seq 1 12); do
  reg_list=$($G agent-registry mcp-servers list --location="$REGION" --format=json 2>/dev/null || echo "[]")
  MCP_ENTRY_JSON=$(python3 /dev/fd/3 "$TOOLS_SERVICE" "$TOOLS_URL" <<<"$reg_list" 3<<'PY'
import json
import sys

svc, svc_url = sys.argv[1], sys.argv[2].rstrip("/")
items = json.load(sys.stdin) or []
# Two entries name the server: Cloud Run's auto-registration (no tools: the registry cannot crawl a private server)
# and the regional entry kata_mcp_tools/setup.sh registers WITH toolspec.json. Tool-level policy needs the latter.
for item in items:
    display = str(item.get("displayName", ""))
    attrs = item.get("attributes") or {}
    ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
    if (display == svc or ref.endswith(f"/services/{svc}")) and item.get("tools"):
        print(json.dumps(item))
        raise SystemExit(0)
PY
  ) || true
  if [ -n "$MCP_ENTRY_JSON" ]; then
    break
  fi
  sleep 5
done

if [ -z "$MCP_ENTRY_JSON" ]; then
  echo "ERROR: no Agent Registry entry for $TOOLS_SERVICE with tools in $REGION within 60s." >&2
  echo "Run the kata-mcp-tools setup (kata_mcp_tools/setup.sh; it registers the toolspec); Agent Registry must be set up in $REGION (the gateway reads ONLY its own region's registry)." >&2
  exit 1
fi

# Extract registry coordinates (resource name, endpoint URL, identity, runtime ref, tools).
eval "$(python3 /dev/fd/3 "$TOOLS_URL" <<<"$MCP_ENTRY_JSON" 3<<'PY'
import json
import shlex
import sys
from urllib.parse import urlsplit

svc_url = sys.argv[1].rstrip("/")
entry = json.loads(sys.stdin.read())
res_name = str(entry.get("name", "")).lstrip("/")
interfaces = entry.get("interfaces") or []
raw_url = ""
for iface in interfaces:
    if isinstance(iface, dict) and iface.get("url"):
        raw_url = str(iface["url"]).strip()
        break
if not raw_url:
    raw_url = f"{svc_url}/mcp"
parsed = urlsplit(raw_url)
if parsed.path in ("", "/"):
    raw_url = raw_url.rstrip("/") + "/mcp"

attrs = entry.get("attributes") or {}
rt_id = str((attrs.get("agentregistry.googleapis.com/system/RuntimeIdentity") or {}).get("principal", ""))
rt_ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
tools_json = json.dumps(entry.get("tools") or [], separators=(",", ":"))

print(f"MCP_SERVER_RESOURCE={shlex.quote(res_name)}")
print(f"MCP_SERVER_URL={shlex.quote(raw_url)}")
print(f"MCP_SERVER_IDENTITY={shlex.quote(rt_id)}")
print(f"MCP_SERVER_RUNTIME_REF={shlex.quote(rt_ref)}")
print(f"MCP_SERVER_TOOLS_JSON={shlex.quote(tools_json)}")
PY
)"

echo "discovered Agent Registry MCP server: $MCP_SERVER_RESOURCE -> $MCP_SERVER_URL"
# Every registry entry naming the server (Cloud Run's auto-registration AND the toolspec entry share its URL, and the
# gateway may resolve the destination to either), so the policy names all of them. Dumped for diagnosis.
MCP_ALL_RESOURCES=$($G agent-registry mcp-servers list --location="$REGION" --format=json 2>/dev/null | python3 /dev/fd/3 "$TOOLS_SERVICE" 3<<'PY'
import json, sys
svc = sys.argv[1]
names = []
for item in json.load(sys.stdin) or []:
    attrs = item.get("attributes") or {}
    ref = str((attrs.get("agentregistry.googleapis.com/system/RuntimeReference") or {}).get("uri", ""))
    if item.get("displayName") == svc or ref.endswith(f"/services/{svc}"):
        names.append(str(item.get("name", "")).lstrip("/"))
        urls = [i.get("url") for i in item.get("interfaces") or []]
        print(f"  registry entry {item.get('name')}: ref={ref} tools={len(item.get('tools') or [])} urls={urls}", file=sys.stderr)
print(",".join(n for n in names if n))
PY
)
echo "(for diagnosis) registry entries naming $TOOLS_SERVICE: $MCP_ALL_RESOURCES; the policy names the toolspec entry $MCP_SERVER_RESOURCE"

# 4. Grant ONLY `roles/run.invoker` on `kata-mcp-tools` to the agent's principal (operator-approved).
echo "granting roles/run.invoker on $TOOLS_SERVICE to $AGENT_PRINCIPAL"
$G run services add-iam-policy-binding "$TOOLS_SERVICE" \
  --region="$REGION" \
  --member="$AGENT_PRINCIPAL" \
  --role="roles/run.invoker"

# 4b. EgressRouting FIRST (before the agent deploy): Traffic Director needs time to publish the route to the sidecar;
#     until it does, the sidecar passes traffic straight through. Direct all outbound traffic from $AGENT_SERVICE through $KATA_SWP.
GATEWAY_URI="//networkservices.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/gateways/${KATA_SWP}"
WORKLOAD_URI="//run.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/services/${AGENT_SERVICE}"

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
    --description="adk-kata=stock-agent-registry: route agent egress through SWP"
fi

# 5. Build and deploy the ambient agent `kata-stock-agent-registry` (--functional-type=agent).
echo "building $AGENT_IMAGE"
$G builds submit --tag "$AGENT_IMAGE" "$KATA_DIR"

python3 - \
  "$CA_CERT_FILE" \
  "$TMPD/env.yaml" \
  "$PROJECT_ID" \
  "$REGION" \
  "$TOOLS_SERVICE" \
  "$MCP_SERVER_RESOURCE" \
  "$MCP_SERVER_URL" \
  "$MCP_SERVER_IDENTITY" \
  "$MCP_SERVER_RUNTIME_REF" \
  "$MCP_SERVER_TOOLS_JSON" <<'PY'
import json
import pathlib
import sys

(
    cert_path,
    out_path,
    project_id,
    region,
    display_name,
    mcp_res,
    mcp_url,
    mcp_identity,
    mcp_runtime_ref,
    mcp_tools_json,
) = sys.argv[1:11]

cert_pem = pathlib.Path(cert_path).read_text(encoding="utf-8")
env_map = {
    "KATA_MODE": "cloud",
    "GOOGLE_API_USE_CLIENT_CERTIFICATE": "false",
    "GOOGLE_API_USE_MTLS_ENDPOINT": "never",
    "AGENT_GATEWAY_ROOT_CERT": cert_pem,
    "KATA_REGISTRY_PROJECT_ID": project_id,
    "KATA_REGISTRY_LOCATION": region,
    "KATA_REGISTRY_MCP_DISPLAY_NAME": display_name,
    "KATA_REGISTRY_MCP_NAME": mcp_res,
    "KATA_REGISTRY_MCP_URL": mcp_url,
    "KATA_REGISTRY_MCP_IDENTITY": mcp_identity,
    "KATA_REGISTRY_MCP_RUNTIME_REF": mcp_runtime_ref,
    "KATA_REGISTRY_MCP_TOOLS": mcp_tools_json,
}
lines = [f"{k}: {json.dumps(v)}" for k, v in env_map.items()]
pathlib.Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

echo "deploying agent $AGENT_SERVICE in $REGION (--functional-type=agent, --identity-type=agent-identity, --ambient-networking, --vpc-egress=all)"
$G beta run deploy "$AGENT_SERVICE" \
  --image="$AGENT_IMAGE" \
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

# 7. IAM Unified Access Policy (v1): read-only tools (by toolspec annotation) + tools/list on kata-mcp-tools.
#    Includes uap_lint pre-checks (egressViaIAP only, no principalSet://*, CEL <= 1024 chars).
python3 - "$AGENT_PRINCIPAL" "$MCP_SERVER_RESOURCE" "$TMPD/uap-rules.json" <<'PY'
import json
import pathlib
import re
import sys

principal, mcp_resource, out_path = sys.argv[1:4]
mcp_resource = mcp_resource.lstrip("/")
reg_id = mcp_resource.rsplit("/", 1)[-1]
# The policy (v1): on THIS registered MCP server, tools/list plus every tool the registry's toolspec marks read-only;
# everything else (delete_profile, transfer_credits, ...) is refused by default. No tool is named in the policy.
#
# Server name: measured on a live Agent Gateway for Cloud Run, the value the
# gateway compares is the BARE registry id (agentregistry-...), the same value its audit log reports as
# destination.agent_registry.resource_id; the docs (and a working Agent Engine rule) use the full
# projects/<id>/locations/<loc>/mcpServers/<id>. Name both, so the rule holds on either.
expr = (
    f"destination.agent_registry.mcp_server.name in ['{reg_id}', '{mcp_resource}'] "
    "&& (destination.agent_registry.mcp_server.method == 'tools/list' "
    "|| destination.agent_registry.mcp_server.tool.annotations.read_only_hint == true)"
)

rules = [
    {
        "description": (
            "Allow kata-stock-agent-registry to list tools and call ONLY read-only tools "
            "(toolspec annotation) on registered kata-mcp-tools"
        ),
        "effect": "ALLOW",
        "principals": [principal],
        "operation": {
            "permissions": ["iap.googleapis.com/resources.egressViaIAP"],
        },
        "conditions": {
            "iap.googleapis.com": {
                "expression": expr,
            }
        },
    }
]

# Pre-check IAM UAP invariants: no wildcard principalSet://*, service accounts use projects/-, permission is egressViaIAP, and CEL expression is non-empty and <= 1024 chars.
errs = []
for idx, r in enumerate(rules, 1):
    for p in r.get("principals", []) + r.get("excludedPrincipals", []):
        if p.startswith("principalSet://*"):
            errs.append(f"rule {idx}: principalSet://* is unsupported")
        if re.match(r"principal://iam\.googleapis\.com/projects/\d+/serviceAccounts/", p):
            errs.append(f"rule {idx}: SA principal must use projects/-")
    perms = r.get("operation", {}).get("permissions", [])
    bad = [x for x in perms if x.startswith("iap.googleapis.com/") and x != "iap.googleapis.com/resources.egressViaIAP"]
    if bad:
        errs.append(f"rule {idx}: invalid IAP permission(s) {bad}")
    for svc, c in (r.get("conditions") or {}).items():
        e = c.get("expression", "")
        if not e.strip():
            errs.append(f"rule {idx}: empty condition for {svc}")
        if len(e) > 1024:
            errs.append(f"rule {idx}: condition {len(e)} chars > 1024")
if errs:
    raise SystemExit("uap_lint pre-check failed: " + "; ".join(errs))

pathlib.Path(out_path).write_text(json.dumps(rules, indent=2) + "\n", encoding="utf-8")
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
    --display-name="kata-sar-allow (stock_agent_registry)" \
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
    --display-name="kata-sar-allow binding" \
    --annotations="$LABEL_KEY=$LABEL_VAL"
fi

AGENT_URL=$($G run services describe "$AGENT_SERVICE" --region="$REGION" --format="value(status.url)")
echo "ok — deployed $TOOLS_SERVICE ($TOOLS_URL), $AGENT_SERVICE ($AGENT_URL), EgressRouting $EGRESS_ROUTING, and UAP $UAP_NAME."
echo "Note: EgressRouting and UAP bindings can take up to ~5 minutes to propagate; smoke.sh retries the allowed turn for up to 6 minutes."
