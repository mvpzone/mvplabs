#!/usr/bin/env bash
# Cloud tier, step 2: prove the deployed kata over the ADK REST API.
set -euo pipefail
cd "$(dirname "$0")"
exec ./stock_auth_manager_escrow/smoke.sh
