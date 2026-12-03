#!/usr/bin/env bash
# delegated_query — run the agent locally on the laptop against real Google STS + BigQuery RLS.
# Requires ./delegated_query/setup.sh to have run first (writes .kata/config.json and .kata/idp_key.pem).
set -euo pipefail
KATA_DIR="$(cd "$(dirname "$0")" && pwd)"
CHASSIS_DIR="$(cd "${KATA_DIR}/.." && pwd)"

if [ ! -f "${KATA_DIR}/.kata/config.json" ] || [ ! -f "${KATA_DIR}/.kata/idp_key.pem" ]; then
  echo "missing ${KATA_DIR}/.kata/ — run ./delegated_query/setup.sh first" >&2
  exit 2
fi

cd "${CHASSIS_DIR}"
export KATA=fixed
export KATA_MODE=local

if [ -n "${KATA_PYTHON:-}" ] && [ -x "${KATA_PYTHON}" ]; then
  exec "${KATA_PYTHON}" -m delegated_query.run_local "$@"
elif [ -x "${CHASSIS_DIR}/.venv/bin/python" ]; then
  exec "${CHASSIS_DIR}/.venv/bin/python" -m delegated_query.run_local "$@"
elif command -v uv >/dev/null 2>&1; then
  exec uv run python -m delegated_query.run_local "$@"
else
  exec python3 -m delegated_query.run_local "$@"
fi
