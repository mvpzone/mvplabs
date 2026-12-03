#!/usr/bin/env bash
# Cloud tier, step 2: prove the deployed kata over the ADK REST API.
set -euo pipefail
cd "$(dirname "$0")"
exec ./lethal_trifecta_trigger/smoke.sh
