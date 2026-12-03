#!/usr/bin/env bash
# Cloud tier, step 3: remove everything this kata created (always run it, even after a failed smoke).
#   ./teardown.sh            this kata's resources only
#   ./teardown.sh --shared   also the shared image repo `kata` and service account `kata-run` (when you are done with every kata)
set -uo pipefail
cd "$(dirname "$0")"
./witness_receipt_and_completeness/teardown.sh; rc=$?
if [ "${1:-}" = "--shared" ] && [ -f env.sh ]; then
  . ./env.sh
  G="gcloud --project=$PROJECT_ID --quiet"
  $G artifacts repositories delete kata --location="$REGION" 2>/dev/null || true
  $G iam service-accounts delete "$KATA_SA" 2>/dev/null || true
  rm -f env.sh
  echo "ok — shared resources removed"
fi
exit $rc
