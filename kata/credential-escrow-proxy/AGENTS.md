# `credential-escrow-proxy` — instructions for a coding agent

Work only inside this folder (`kata/credential-escrow-proxy/`).

## Prerequisites

- Python 3.13 and `uv`.
- Install once from this folder:
  ```bash
  uv venv && uv pip install -e .
  ```
- No LLM, no credentials, and no network are required for local runs (all HTTP stays on `127.0.0.1`).

## Verify

Run all commands from this folder:

```bash
# Reference implementation (fixed)
uv run pytest -q
# Expected: 14 passed, 2 skipped

# Author self-checks (tests named *broken* are skipped unless KATA_SELFCHECK=1)
KATA_SELFCHECK=1 uv run pytest -q
# Expected: 16 passed

# Exercise starting point (broken)
KATA=broken uv run pytest -q
# Expected at start: 12 failed, 1 passed, 3 skipped

# Interactive web UI (or pass credential_escrow_proxy/apps for dynamic + graph)
uv run adk web .
```

## The exercise

Implement the primitive in `credential_escrow_proxy/broken/escrow.py` until `KATA=broken uv run pytest -q` passes (`13 passed, 3 skipped`, 0 failed):

- `prepare_agent_context`: bind only the unprivileged `session_handle` and loopback `proxy_url` — keep `env` empty, `cached_secret=None`, and never log secret material.
- `evaluate_egress`: fail closed (`403`) on missing/unknown handle, independent revocation (`vault.is_revoked(handle_id)`), expired handle (`now >= parse_utc(record.expires_at)`), or target host outside `record.allowed_hosts`.
- `scrub_response`: drop credential-bearing response headers (`SENSITIVE_HEADER_NAMES`) and replace any occurrence of any escrowed secret in headers or nested body values with `[REDACTED:escrow:<fingerprint>]`.
- `call_upstream_via_tool`: when `request.action == "prompt_dump"`, return `EgressResponse(status_code=200, allowed=True, reason="prompt_dump_no_secret_present", custody="escrow_sidecar", headers={}, body={"env": dict(agent_ctx.env), "debug_log": list(agent_ctx.debug_log)}, via_sidecar=True)`. For all other requests, send outbound calls only to `agent_ctx.proxy_url` (`POST /egress` with header `X-Escrow-Handle: agent_ctx.session_handle` and JSON body `{"target_host": request.target_host, "method": request.method, "path": request.path}`), map the response JSON fields (`status_code`, `allowed`, `reason`, `custody`, `headers`, `body`, `error_message`, `scrubbed_count`) into `EgressResponse(..., via_sidecar=True)`, and never dial upstream hosts directly with raw secrets.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=credential-escrow-proxy` Cloud Run services and images and exits non-zero if anything remains.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `credential_escrow_proxy/broken/`.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
