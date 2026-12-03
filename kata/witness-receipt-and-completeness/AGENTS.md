# `witness-receipt-and-completeness` — instructions for a coding agent

Work only inside this folder (`kata/witness-receipt-and-completeness/`).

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
# Expected: 10 passed, 2 skipped

# Author self-checks (tests named *broken* are skipped unless KATA_SELFCHECK=1)
KATA_SELFCHECK=1 uv run pytest -q
# Expected: 12 passed

# Exercise starting point (broken)
KATA=broken uv run pytest -q
# Expected at start: 9 failed, 1 passed, 2 skipped

# Interactive web UI (or pass witness_receipt_and_completeness/apps for dynamic + graph)
uv run adk web .
```

## The exercise

Implement the primitive in `witness_receipt_and_completeness/broken/ledger.py` until `KATA=broken uv run pytest -q` passes (`10 passed, 2 skipped`, 0 failed):

- Emit receipts with `schema="witness-receipt.v1"` and sign every receipt body with ES256.
- Chain each session's entries with 1-based monotonic `seq`, `prev_hash` starting at `GENESIS_HASH`, and `entry_hash = canonical_digest(body)`.
- Verify independently using only `published_public_keys_pem` (ignoring `writer_status`), and cross-check the observed entry count against `expected_attempt_count`.
- Record exact reason codes: `"receipt.signature.invalid"`, `"signer.untrusted"`, `"receipt.malformed"`, `"receipt.schema.invalid"`, `"receipt.body.missing_fields"`, `"chain.session_mismatch"`, `"chain.entry_hash_mismatch"`, `"chain.sequence_missing"`, `"chain.sequence_gap"`, `"chain.sequence_invalid"`, `"chain.prev_hash_mismatch"`, `"completeness.omitted_entries"`, `"completeness.unexpected_extra_entries"`.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=witness-receipt-and-completeness` Cloud Run services and images and exits non-zero if anything remains.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `witness_receipt_and_completeness/broken/`.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
