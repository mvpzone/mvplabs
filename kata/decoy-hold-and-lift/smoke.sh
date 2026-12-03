#!/usr/bin/env bash
# Cloud tier, step 2: prove the deployed kata over the ADK REST API.
set -euo pipefail
cd "$(dirname "$0")"
exec ./decoy_hold_and_lift/smoke.sh
