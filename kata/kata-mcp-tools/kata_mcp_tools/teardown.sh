#!/usr/bin/env bash
# kata-mcp-tools — delete the shared MCP server and its image by name, then verify. Safe to re-run.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -f "$HERE/../env.sh" ] || { echo "no env.sh — nothing to tear down"; exit 0; }
. "$HERE/../env.sh"
SERVICE="kata-mcp-tools"
G="gcloud --project=$PROJECT_ID --quiet"

if $G agent-registry services describe "$SERVICE" --location="$REGION" >/dev/null 2>&1; then
  echo "deleting Agent Registry entry $SERVICE"
  $G agent-registry services delete "$SERVICE" --location="$REGION"
fi
if $G run services describe "$SERVICE" --region="$REGION" >/dev/null 2>&1; then
  echo "deleting Cloud Run service $SERVICE"
  $G run services delete "$SERVICE" --region="$REGION"
fi
if $G artifacts docker images list "$KATA_REPO/$SERVICE" --format="value(package)" 2>/dev/null | grep -q .; then
  echo "deleting images at $KATA_REPO/$SERVICE"
  $G artifacts docker images delete "$KATA_REPO/$SERVICE" --delete-tags 2>/dev/null || true
fi
left=$($G run services list --region="$REGION" --filter="metadata.name=$SERVICE" --format="value(metadata.name)")
[ -z "$left" ] || { echo "FAIL: $SERVICE still deployed" >&2; exit 1; }
if $G agent-registry services describe "$SERVICE" --location="$REGION" >/dev/null 2>&1; then
  echo "FAIL: Agent Registry entry $SERVICE still present" >&2; exit 1
fi
echo "ok — $SERVICE removed"
