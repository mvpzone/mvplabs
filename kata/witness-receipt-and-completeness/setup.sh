#!/usr/bin/env bash
# Cloud tier, step 1: shared bootstrap (idempotent) + this kata's own setup.
#   PROJECT_ID=<your-project> ./setup.sh
# Shared: enables Cloud Run / Artifact Registry / Cloud Build, one image repo `kata`, one runtime service
# account `kata-run` with NO roles (both labelled adk-kata=shared), and writes ./env.sh. Reused by every kata.
set -euo pipefail
cd "$(dirname "$0")"
PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-us-central1}"
[ -n "$PROJECT_ID" ] || { echo "set PROJECT_ID or a gcloud default project" >&2; exit 2; }
REPO=kata; SA=kata-run
G="gcloud --project=$PROJECT_ID --quiet"
echo "project=$PROJECT_ID region=$REGION"
$G services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com
$G artifacts repositories describe $REPO --location="$REGION" >/dev/null 2>&1 || \
  $G artifacts repositories create $REPO --location="$REGION" --repository-format=docker \
     --labels=adk-kata=shared --description="ADK kata images (shared)"
$G iam service-accounts describe "$SA@$PROJECT_ID.iam.gserviceaccount.com" >/dev/null 2>&1 || \
  $G iam service-accounts create $SA --display-name="kata-run: ADK kata runtime (shared, no roles)" --description="adk-kata=shared"
cat > env.sh <<ENV
export PROJECT_ID=$PROJECT_ID
export REGION=$REGION
export KATA_REPO=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO
export KATA_SA=$SA@$PROJECT_ID.iam.gserviceaccount.com
ENV
echo "ok — shared resources ready, wrote env.sh"
exec ./witness_receipt_and_completeness/setup.sh
