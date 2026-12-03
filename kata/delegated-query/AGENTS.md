# `delegated-query` — instructions for your coding agent

Work only inside this kata folder.

## Build
Install the dependencies once from this kata folder:
```bash
uv venv && uv pip install -e .
```
No LLM, no credentials, and no `.env` are needed for offline execution (`KATA_MODE=offline`, the default).

## Run
From this kata folder:
```bash
# Interactive ADK Web UI (all katas or this kata's dynamic/graph expressions)
uv run adk web .
uv run adk web delegated_query/apps

# Run the offline test suite (defaults to KATA=fixed, KATA_MODE=offline)
uv run pytest -q
```

## Verify
Exact verification command (run from this kata folder):
```bash
uv run pytest -q
```
Expected result: **`15 passed, 2 skipped`** (offline, deterministic, no network; the 2 author self-checks of `broken/` run with `KATA_SELFCHECK=1 uv run pytest -q` → **`17 passed`**).

## The exercise
1. Start from the `broken` variant:
   ```bash
   KATA=broken uv run pytest -q
   ```
   Confirm that **12 tests fail** (2 passed, 3 skipped) for the right reasons: the broad agent identity skips STS, unlisted actors are allowed, dropped/spoofed/injected SQL filters leak other users' rows, and a user with no RLS policy grant still receives rows.
2. Implement the two-lock primitive inside `delegated_query/broken/delegation.py` until every invariant holds:
   - `obtain_query_credential`: obtain the user OIDC JWT (`request.subject_token`, or mint via `runtime.idp.mint_user_jwt(...)` with `subject=request.user`, `audience=request.audience_override or runtime.config.audience`, `actor=request.actor`, `ttl_seconds=request.ttl_seconds`; fail closed with `401` / `missing_subject_token` if neither is available). Call `runtime.sts.exchange(audience=runtime.config.audience, subject_token=subject_token)`. On any non-200 response or missing `access_token`, fail closed with `allowed=False`, `credential_mode="refused"`, and `reason="actor_not_allowed"` when STS rejects the actor attribute condition (`unauthorized_client` / `"attribute condition"`). On 200, return `ExchangeResult(..., allowed=True, credential_mode="federated_sts", subject_principal=runtime.config.principal_for(subject), access_token=access_token, token_fingerprint=token_fingerprint(access_token))`.
   - `build_orders_query`: never interpolate `request.filter_user` or `request.user` into SQL. When `request.drop_filter` is True, return the unfiltered `SELECT ... FROM \`{config.fq_table}\` ORDER BY order_id` with `{}` parameters (letting BigQuery RLS enforce isolation). Otherwise return `... WHERE owner = @asker ORDER BY order_id` with `{"asker": request.filter_user if request.filter_user is not None else authenticated_subject}`.
3. **Never edit any test** to make it pass. You are done when `KATA=broken uv run pytest -q` exits `0` with all 14 active tests passing (3 fixed-only self-check/smoke tests skipped).

## Local mode (laptop → real STS + real BigQuery)
Requires `./setup.sh` (which creates `.kata/` keys + WIF pool/provider + BigQuery dataset/RLS):
```bash
KATA_MODE=local uv run python -m delegated_query.run_local
# or:
./delegated_query/run_local.sh
```
No service account key and no ADC are used for the BigQuery queries — only the per-invocation STS federated token.

## Cloud tier
`PROJECT_ID=<your-project> ./setup.sh` (from this kata folder) first bootstraps the shared resources (image repository `kata`, zero-role service account `kata-run`, `env.sh`), then runs this kata's own setup.
Run from this kata folder:
```bash
./setup.sh
./smoke.sh; rc=$?
./teardown.sh; td=$?
echo "smoke=$rc teardown=$td"
```
Always run `teardown.sh` even when `smoke.sh` fails, and confirm its final listing reports zero remaining services, images, dataset, IAM bindings, active WIF pool/provider, and local `.kata/` files.
