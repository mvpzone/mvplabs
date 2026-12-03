# `delegation-hop-envelope` — instructions for a coding agent

Work only inside this folder (`kata/delegation-hop-envelope/`).

## Prerequisites

- Python 3.13 and `uv`.
- Install once from this folder:
  ```bash
  uv venv && uv pip install -e .
  ```
- No LLM, no credentials, and no network are required for local runs.

## Verify

Run all commands from this folder:

```bash
# Reference implementation (fixed)
uv run pytest -q
# Expected: 29 passed, 22 skipped

# Author self-checks (tests named *broken* are skipped unless KATA_SELFCHECK=1)
KATA_SELFCHECK=1 uv run pytest -q
# Expected: 51 passed

# Exercise starting point (broken)
KATA=broken uv run pytest -q
# Expected at start: 24 failed, 5 passed, 22 skipped

# Interactive web UI (or pass delegation_hop_envelope/apps for dynamic + graph)
uv run adk web .
```

## The exercise

Implement the per-hop conditional delegation envelope in `delegation_hop_envelope/broken/envelope.py` until `KATA=broken uv run pytest -q` passes (`29 passed, 22 skipped`, 0 failed):

1. Refuse forwarded user bearer tokens (`user-bearer:...`) and always mint a fresh ES256-signed per-hop envelope.
2. Bind `aud` to the single target callee and `rq = {htm, htu, bh}` to the exact HTTP method, URI, and canonical request body digest.
3. Enforce the 60 s default lifetime and 300 s hard cap at both mint and verify, and fail closed past `exp`.
4. Claim `jti` in `replay_store` on destinations with `side_effects=True` while allowing idempotent retries on read-only hops (`side_effects=False`).
5. Require an express delegation grant (`can_delegate=True`, `remaining_hops > 0`) and monotonic caveat narrowing against both the parent envelope and the signed root grant.
6. Evaluate only the outermost `act["sub"]` against `receiver.trusted_callers`; record nested `prior_actors` as informational telemetry only.
7. Check `revocations.is_revoked(root_grant.grant_id)` on every hop so a single revocation cascades down the chain.
8. Evaluate the per-hop region lease (`receiver.region in cond.allowed_regions`) even when identity and signature are valid, emitting `would_refuse` in `observe` mode and `refused` in `enforce` mode.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=delegation-hop-envelope` Cloud Run services and images and exits non-zero if anything remains.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `delegation_hop_envelope/broken/`.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
