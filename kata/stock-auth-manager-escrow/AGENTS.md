# `stock-auth-manager-escrow` — instructions for your coding workspace

## Build

Install the dependencies once from this kata folder:

```bash
uv venv && uv pip install -e .
```

No LLM, no `.env`, and no cloud credentials are needed for the offline suite.

## Run

Run all commands from this kata folder:

```bash
# Interactive web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8766
uv run adk web stock_auth_manager_escrow/apps --port 8766

# Offline acceptance suite (fixed reference variant — no network, no credentials):
uv run pytest -q

# Offline test suite (broken starting variant for the exercise):
KATA=broken uv run pytest -q

# Local laptop mode against real Auth Manager + Places echo Cloud Run (after ./setup.sh):
KATA_MODE=local uv run python -m stock_auth_manager_escrow.run_local
```

Optional local-mode override against your own Google Maps Places key (never required, never committed):

```bash
KATA_MODE=local \
  PLACES_URL="https://places.googleapis.com/v1/places:searchText" \
  KATA_AUTH_PROVIDER="projects/${PROJECT_ID}/locations/${REGION}/authProviders/<your-places-provider>" \
  uv run python -m stock_auth_manager_escrow.run_local --scenario lookup --query "coffee near Ferry Building"
```

## Verify

Exact verification command (run from this kata folder):

```bash
uv run pytest -q
```

Expected result on the `fixed` variant: **`23 passed, 2 skipped`** (covering byte-identical `places_lookup` tool source across variants, both `dynamic` and `graph` workflow expressions, `X-Goog-Api-Key`-only outbound headers, zero secret leaks in ADK `session.state` and events, 1 h rotation cache, fail-closed `""` on retrieval errors, loud `NonEscrowableCredentialError` refusal for ADC / service accounts, host allow-listing before retrieval, IAM binding revocation, provider disable/delete/restore, REST wire-format checks, Places echo server `400` mixed-auth rejection, `AgentLoader` discovery, and the offline ADK REST API contract). Broken-variant self-checks are skipped by default; maintainers run `KATA_SELFCHECK=1 uv run pytest -q` (**`25 passed`**).

Expected result on the untouched `broken` variant (`KATA=broken uv run pytest -q`): **`18 failed, 4 passed, 3 skipped`** — the leak test catches `GOOGLE_MAPS_API_KEY` leaking into `session_state`, `events`, and output, and every escrow invariant fails across both expressions.

## The exercise

Start from `broken/escrow.py` and run:

```bash
KATA=broken uv run pytest -q
```

Notice that `places_lookup(query, ...)` in `broken/escrow.py` is **already byte-identical** to `fixed/escrow.py` — do **not** edit `places_lookup` and do **not** edit the tests. Transparent escrow means moving the Maps API key out of env/`.env` into Agent Identity Auth Manager is **ONE setting**:

1. Open `broken/escrow.py`.
2. Flip `CUSTODY: CustodyMode = "local"` to `CUSTODY: CustodyMode = "auth_manager"`.
3. Re-run `KATA=broken uv run pytest -q`.

Verify what flipping that single setting changes without touching a single character of `places_lookup`:
- `GOOGLE_MAPS_API_KEY` is never read from env/`.env` and never enters ADK `session.state`, agent memory, or events.
- `MapsKeyResolver` retrieves the key under `kata-sam` from provider `kata-sam-key` with a 1 h in-memory rotation cache and **fails closed to `""`** on any retrieval error (never falling back to a stale cached or local copy).
- Non-escrowable credential kinds (`adc`, `service_account`, `impersonated_sa`) are refused loudly with `NonEscrowableCredentialError`.
- Outbound Places requests send ONLY `X-Goog-Api-Key` (no `Authorization` or `X-API-Key` alongside), and echoed headers/errors are scrubbed.
- Revoking `roles/agentidentity.user` or disabling/deleting `kata-sam-key` fails closed without restarting the agent.

When complete, `KATA=broken uv run pytest -q` passes with zero failures (`22 passed, 3 skipped`).

## Local + cloud tier

Prerequisites:
- Run `PROJECT_ID=<your-project> ./setup.sh` from this kata folder (it bootstraps the shared resources and writes `env.sh`).
- Ensure `agentidentity.googleapis.com` and `agentidentitycredentials.googleapis.com` are enabled in your project.
- Dedicated kata service-account short code: **`kata-sam`** (used for `kata-sam-key` retrieval and Cloud Run execution; deleted by `teardown.sh`).

From this kata folder:

```bash
./setup.sh     # creates kata-sam, kata-sam-key (handles soft-delete), approved IAM bindings, Places echo + agent Cloud Run services, and .kata/
./smoke.sh     # verifies Cloud Run + local laptop impersonation + scrub checks + non-escrowable refusal + live remove-iam-policy-binding refusal without restart
./teardown.sh  # deletes Cloud Run services, images, IAM bindings, kata-sam-key, kata-sam, and .kata/, then verifies none remain
```

Always run `./teardown.sh` even if `smoke.sh` fails. Never commit `.kata/` (gitignored).
