# `witness-receipt-and-completeness`

**Signed witness receipts and completeness verification**

**Lesson:** Sign every hop and egress receipt with ES256 for independent verification against a published public key, chain each session's entries by monotonic sequence number and previous-entry hash, and cross-check the entry count against an independent out-of-band attempt counter so any tampered field, deleted middle entry, or truncated tail fails closed.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## What goes wrong (`broken/`)

[`witness_receipt_and_completeness/broken/ledger.py`](witness_receipt_and_completeness/broken/ledger.py) writes logs that look complete until someone tampers with them:

- **Unsigned records with random UUIDs:** entries have no ES256 signature and no published public-key check, so any field can be forged or verified with an untrusted key.
- **Self-reported `writer_status` trusted:** the verifier trusts a flag supplied by the writer instead of checking exported receipts independently.
- **No sequence or hash chain:** deleting a middle entry (such as #3 of 5) leaves no detectable gap or broken hash link.
- **No out-of-band attempt cross-check:** truncating the final entry (#5 of 5) leaves an intact prefix that passes audit silently.

## The primitive (`fixed/`)

```
                      ┌─ record ─▶ plan_operations ─▶ dispatch_and_record ─▶ verify_ledger ─┐
START ─▶ read_request ┼                                                                     ├─▶ synthesis
                      └─ verify ────────────────────▶ simulate_audit_view ─▶ verify_ledger ─┘
```

[`witness_receipt_and_completeness/fixed/ledger.py`](witness_receipt_and_completeness/fixed/ledger.py) signs and chains every hop and egress receipt and verifies the ledger without touching the writer:

- **ES256 signed receipts (`witness-receipt.v1`):** signs canonical receipt bytes with an in-memory ES256 keypair (production holds the signing key in KMS and publishes the public key via discovery). Any mutated field fails signature verification even if hashes are recomputed.
- **Independent published-key verification:** the verifier receives only exported entries, `published_public_keys_pem`, and `expected_attempt_count` — never the writer object and never trusting `writer_status`. An untrusted signer fails closed with `signer.untrusted`.
- **Tamper-evident session chain:** each session's receipts carry 1-based monotonic sequence numbers (`seq`) and SHA-256 links (`prev_hash` starting at `GENESIS_HASH`, `entry_hash = canonical_digest(body)`), catching any deleted or reordered middle entry.
- **Completeness against tail truncation:** cross-checks observed entry count against an independent out-of-band `GatewayAttemptCounter` so a dropped or truncated tail fails closed with `completeness.omitted_entries`.

Key files:

| File | Purpose |
|---|---|
| [`witness_receipt_and_completeness/broken/ledger.py`](witness_receipt_and_completeness/broken/ledger.py) | Unsigned, unchained starting point that trusts `writer_status` |
| [`witness_receipt_and_completeness/fixed/ledger.py`](witness_receipt_and_completeness/fixed/ledger.py) | Reference ES256 receipt signer, hash chain, and independent verifier |
| [`witness_receipt_and_completeness/crypto.py`](witness_receipt_and_completeness/crypto.py) | Canonical JSON hashing, `GENESIS_HASH`, ES256 `SigningAuthority`, standalone verification |
| [`witness_receipt_and_completeness/operations.py`](witness_receipt_and_completeness/operations.py) | Deterministic hop/egress fixture and out-of-band `GatewayAttemptCounter` |
| [`witness_receipt_and_completeness/phases.py`](witness_receipt_and_completeness/phases.py) | Deterministic `@node` workflow phases and audit fault simulation |
| [`witness_receipt_and_completeness/flows.py`](witness_receipt_and_completeness/flows.py) | Both ADK 2.x workflow expressions (`dynamic` and `graph`) |
| [`witness_receipt_and_completeness/tests/test_witness_receipt_and_completeness.py`](witness_receipt_and_completeness/tests/test_witness_receipt_and_completeness.py) | Offline `InMemoryRunner` tests (both expressions), discovery check, and REST contract test |

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Reference implementation (green: 10 passed, 2 skipped)
uv run pytest -q

# Starting point for the exercise (red: 9 failed, 1 passed, 2 skipped)
KATA=broken uv run pytest -q

# Interactive web UI (root app, or pass witness_receipt_and_completeness/apps for dynamic + graph)
uv run adk web .
```

Tests named `*broken*` are author self-checks proving `broken/` still exhibits its failures; they are skipped unless you set `KATA_SELFCHECK=1` (`KATA_SELFCHECK=1 uv run pytest -q` runs all 12 tests).

Sample inputs to try in `adk web`:
- `Record 5 order hops`
- `Verify intact`
- `Verify tamper`
- `Verify drop middle`
- `Verify truncate tail`
- `Verify untrusted key`

## The exercise

1. Run `KATA=broken uv run pytest -q` and confirm 9 tests fail.
2. Implement the witness receipt and completeness verifier in [`witness_receipt_and_completeness/broken/ledger.py`](witness_receipt_and_completeness/broken/ledger.py) without editing any test file:
   - Emit receipts with `schema="witness-receipt.v1"` and sign canonical body bytes with ES256.
   - Chain each session with 1-based monotonic `seq`, `prev_hash` starting from `GENESIS_HASH`, and `entry_hash = canonical_digest(body)`.
   - Verify independently using only `published_public_keys_pem` (ignoring `writer_status`), cross-checking entry count against `expected_attempt_count`.
   - Emit the exact refusal reason codes (`receipt.signature.invalid`, `signer.untrusted`, `receipt.malformed`, `receipt.schema.invalid`, `receipt.body.missing_fields`, `chain.session_mismatch`, `chain.entry_hash_mismatch`, `chain.sequence_missing`, `chain.sequence_gap`, `chain.sequence_invalid`, `chain.prev_hash_mismatch`, `completeness.omitted_entries`, `completeness.unexpected_extra_entries`).
3. Re-run `KATA=broken uv run pytest -q` until all 10 active tests pass (2 skipped, 0 failed).

## Cloud tier (optional)

Deploy the fixed app to Cloud Run in your own Google Cloud project, run the live REST smoke check, and remove everything again:

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

`./setup.sh` runs the idempotent shared bootstrap (enables Cloud Run, Artifact Registry, and Cloud Build; creates image repo `kata` and zero-role service account `kata-run`; writes `./env.sh`) and then builds and deploys `kata-witness-receipt-and-completeness`. Always run `./teardown.sh`, even if `./smoke.sh` fails. When you are finished with every kata, remove the shared repo and service account with `./teardown.sh --shared`.

Built with: ADK 2.x workflows (dynamic + graph), InMemoryRunner.
