#!/usr/bin/env bash
# kata-mcp-tools — deploy the SHARED synthetic MCP server (Cloud Run, --functional-type=mcp-server, private).
# Run once after the root ./setup.sh; idempotent. Katas that need an MCP destination use it, never deploy it.
# Removed by ./kata_mcp_tools/teardown.sh (or the root ./teardown.sh).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -f "$HERE/../env.sh" ] || { echo "run the root ./setup.sh first (no env.sh)" >&2; exit 2; }
. "$HERE/../env.sh"
SERVICE="kata-mcp-tools"
IMAGE="$KATA_REPO/$SERVICE:latest"
G="gcloud --project=$PROJECT_ID --quiet"

echo "building $IMAGE"
$G builds submit --tag "$IMAGE" "$HERE"

# --identity-type=agent-identity: the server gets its own system-managed agent identity (SPIFFE principal), not a
# service account, and Cloud Run auto-registers it in Agent Registry as an MCP server. The identity type is
# IMMUTABLE: a service first deployed with a service account must be deleted (./kata_mcp_tools/teardown.sh) first.
echo "deploying $SERVICE in $REGION (--functional-type=mcp-server, --identity-type=agent-identity, --no-allow-unauthenticated)"
$G beta run deploy "$SERVICE" \
  --image="$IMAGE" \
  --region="$REGION" \
  --identity-type=agent-identity \
  --no-allow-unauthenticated \
  --functional-type=mcp-server \
  --labels=adk-kata=shared \
  --memory=512Mi \
  --max-instances=2

URL=$($G run services describe "$SERVICE" --region="$REGION" --format="value(status.url)")
[ -n "$URL" ] || { echo "FAIL: no status.url for $SERVICE" >&2; exit 1; }

# 2. Agent Registry. Cloud Run auto-registers the server (--functional-type=mcp-server), but it cannot crawl a PRIVATE
#    server's tools, so that entry has none, and Agent Gateway tool-level policy only sees tools in a registered tool
#    spec. So we ALSO register a regional entry `kata-mcp-tools` carrying toolspec.json (regional entries take
#    precedence at the gateway). Re-created on every run so it always carries the current spec.
if ! $G agent-registry mcp-servers list --location="$REGION" --format="value(name)" >/dev/null 2>&1; then
  echo "ok — $SERVICE ($URL) deployed; Agent Registry is not set up in $REGION, so no registry entry (fine unless a kata needs it)"
  exit 0
fi
python3 "$HERE/gen_toolspec.py" --check 2>/dev/null || echo "note: could not verify toolspec.json against server.py here (needs fastmcp); using the checked-in spec"
DET_URL="https://$SERVICE-$($G projects describe "$PROJECT_ID" --format='value(projectNumber)').$REGION.run.app"
if $G agent-registry services describe "$SERVICE" --location="$REGION" >/dev/null 2>&1; then
  echo "re-creating Agent Registry entry $SERVICE (current toolspec)"
  $G agent-registry services delete "$SERVICE" --location="$REGION"
fi
echo "registering $SERVICE in Agent Registry ($REGION) with toolspec.json ($(wc -c <"$HERE/toolspec.json" | tr -d ' ') bytes)"
$G agent-registry services create "$SERVICE" --location="$REGION" \
  --display-name="$SERVICE" \
  --description="Shared synthetic MCP server for the platform katas (adk-kata=shared)" \
  --mcp-server-spec-type=tool-spec \
  --mcp-server-spec-content="$(cat "$HERE/toolspec.json")" \
  --interfaces="protocolBinding=jsonrpc,url=$URL/mcp" \
  --interfaces="protocolBinding=jsonrpc,url=$DET_URL/mcp"

# Wait for the registry to project it as an MCP server WITH tools (the consumer view the gateway reads).
for _ in $(seq 1 24); do
  n=$($G agent-registry mcp-servers list --location="$REGION" --format=json 2>/dev/null | python3 -c '
import json, sys
svc = sys.argv[1]
print(max([len(i.get("tools") or []) for i in (json.load(sys.stdin) or []) if i.get("displayName") == svc] or [0]))' "$SERVICE")
  if [ "${n:-0}" -gt 0 ]; then
    echo "ok — $SERVICE ($URL) deployed with agent identity; Agent Registry ($REGION) lists it with $n tools"; exit 0
  fi
  sleep 5
done
echo "FAIL: $SERVICE not listed in Agent Registry ($REGION) with tools after 2 min" >&2
exit 1
