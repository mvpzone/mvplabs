# `stock-agent-identity` — instructions for your coding agent

## Build

No separate build step is needed locally. From this kata folder:

```bash
uv venv && uv pip install -e .
```

## Run

Run all commands from this kata folder:

```bash
# Interactive web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8766
uv run adk web stock_agent_identity/apps --port 8766

# Offline test suite (fixed reference variant — no network, no credentials):
uv run pytest -q

# Offline test suite (broken starting variant for the exercise):
KATA=broken uv run pytest -q

# Local laptop X.509 WIF mode (after ./setup.sh):
KATA_MODE=local uv run python -m stock_agent_identity.run_local
```

## Verify

Exact verification command (run from this kata folder):

```bash
uv run pytest -q
```

Expected result on the `fixed` variant: **`25 passed, 16 skipped`** (covering both `dynamic` and `graph` workflow expressions, X.509 chain and attribute-condition enforcement, local PKI permissions, cloud-mode metadata adapter, `AgentLoader` discovery, and the offline ADK REST API contract). Broken-variant self-checks are skipped by default; maintainers run `KATA_SELFCHECK=1 uv run pytest -q` (**`41 passed`**).

Expected result on the untouched `broken` variant (`KATA=broken uv run pytest -q`): **`20 failed, 5 passed, 16 skipped`** — every workload-identity invariant fails for the documented reason.

## The exercise

Start from `broken/identity.py` and run:

```bash
KATA=broken uv run pytest -q
```

Make every failing test pass by implementing the workload-identity primitive in `broken/identity.py` (never edit the tests):

1. In `admit_request`, strip the user's bearer token at the front door (`stripped_user_token=True`), refuse `credential_source == "user_bearer"` with `user_token_refused`, refuse `credential_source == "downloaded_sa_key"` with `downloaded_sa_key_refused`, and allow only `workload_svid` (`offline`/`local`) or `runtime_metadata` (`cloud`).
2. In `exchange_workload_identity`, refuse `user_bearer` and `downloaded_sa_key` even if called directly; in `offline` mode send the public certificate chain (never the private key) to `sts.exchange_mtls(...)` and fail closed on any STS error instead of falling back to the user's token; verify the returned token carries `token_kind == "federated_spiffe"` and `spiffe_id == request.expected_spiffe_id`.
3. In `read_bucket_as_workload`, refuse missing tokens, `user-bearer:` tokens (`user_token_refused`), and `sa-key-json:` tokens (`downloaded_sa_key_refused`) before calling `storage.list_objects(...)`, and preserve the verified `token_kind` on the returned result.

When your implementation in `broken/identity.py` is complete, `KATA=broken uv run pytest -q` will pass with zero failures (`25 passed, 16 skipped`).

## Local + cloud tier

Prerequisites: run `PROJECT_ID=<your-project> ./setup.sh` from this kata folder (it bootstraps the shared resources and writes `env.sh`).

From this kata folder:

```bash
./setup.sh     # generates .kata/ CA + SVIDs, provisions WIF kata-sai/kata-sai-x509, bucket + single SPIFFE IAM binding, and Cloud Run kata-stock-agent-identity
./smoke.sh     # validates Cloud Run runtime identity + refusals AND local laptop X.509 mTLS STS -> GCS
./teardown.sh  # deletes Cloud Run, images, bucket, WIF provider/pool by name, and local .kata/, then verifies none remain
```

Always run `./teardown.sh` even if `smoke.sh` fails. Never commit `.kata/` (gitignored).
