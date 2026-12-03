#!/usr/bin/env bash
# Install AGENT_GATEWAY_ROOT_CERT (PEM bundle from CA Service) into the Debian trust store
# and point Python/OpenSSL/gRPC runtimes at the merged CA bundle before starting the server.
set -euo pipefail

if [ -n "${AGENT_GATEWAY_ROOT_CERT:-}" ]; then
  python3 - <<'PY'
import os
import pathlib

raw = os.environ.get("AGENT_GATEWAY_ROOT_CERT", "")
if "\\n" in raw and "\n" not in raw:
    raw = raw.replace("\\n", "\n")

marker = "-----BEGIN CERTIFICATE-----"
parts = [p.strip() for p in raw.split(marker) if p.strip()]
out_dir = pathlib.Path("/usr/local/share/ca-certificates")
out_dir.mkdir(parents=True, exist_ok=True)
for idx, body in enumerate(parts, start=1):
    cert_pem = f"{marker}\n{body}\n"
    (out_dir / f"agent-gateway-{idx}.crt").write_text(cert_pem, encoding="utf-8")
PY
  update-ca-certificates --fresh >/dev/null
  export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
  export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
  export GRPC_DEFAULT_SSL_ROOTS_FILE_PATH=/etc/ssl/certs/ca-certificates.crt
fi

exec "$@"
