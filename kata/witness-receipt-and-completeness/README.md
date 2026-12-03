# `witness-receipt-and-completeness`

**Signed witness receipts and completeness verification**

**Lesson:** Sign every hop and egress receipt with ES256 for independent verification against a published public key, chain each session's entries by monotonic sequence number and previous-entry hash, and cross-check the entry count against an independent out-of-band attempt counter so any tampered field, deleted middle entry, or truncated tail fails closed.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## The problem

An order-fulfillment agent logs five service hops and outbound calls to an audit store. In `witness_receipt_and_completeness/broken/ledger.py`, rows are unsigned records with random UUIDs, no sequence or hash chain, and a self-reported verified flag that the auditor blindly trusts. Altering an outcome field, deleting record three from the middle, or dropping the final fifth record all pass audit without error. Without independent signatures, chaining, or an external count, tampering and silent omission look identical to an intact log.

## How this kata solves it

- **Sign every receipt with ES256.** Signs canonical receipt bytes using `SigningAuthority` so mutating any field fails cryptographic verification even if hashes are recomputed.
- **Chain entries by sequence and hash.** Links monotonic sequence numbers and `prev_hash` digests from a fixed genesis hash so deleted middle entries break the chain.
- **Verify independently from published keys.** Evaluates exported entries in `verify_ledger` using only published public keys, never consulting the writer object or trusting self-reported status flags.
- **Cross-check count against an out-of-band counter.** Compares observed entries with `GatewayAttemptCounter` so silently truncated tail records fail completeness even when earlier entries verify cleanly.

## Solution architecture

How hop and egress receipts are signed, hash-chained, counted out-of-band, and verified independently against published public keys.

```mermaid
flowchart TB
    caller(["Caller or auditor<br/>witness_receipt_and_completeness/agent.py"])
    router{"Request router<br/>witness_receipt_and_completeness/phases.py"}
    dispatch["Operation dispatcher & signer<br/>witness_receipt_and_completeness/fixed/ledger.py"]
    counter[("Out-of-band attempt counter<br/>GatewayAttemptCounter")]
    signer["ES256 signing authority<br/>witness_receipt_and_completeness/crypto.py"]
    faults["Audit view & fault simulator<br/>witness_receipt_and_completeness/phases.py"]
    verifier["Independent ledger verifier<br/>verify_ledger"]
    fail["Failed audit verdict"]
    synth["Report synthesizer<br/>witness_receipt_and_completeness/phases.py"]

    caller -->|"1 · record or verify request"| router
    router -->|"2 · record path"| dispatch
    router -->|"2 · verify path"| faults
    dispatch -->|"3 · increment gateway count"| counter
    dispatch -->|"4 · sign chained receipt"| signer
    dispatch -->|"5 · exported ledger entries"| verifier
    faults -->|"5 · snapshot with optional fault"| verifier
    signer -.->|"published public key"| verifier
    counter -.->|"expected attempt count"| verifier
    verifier -->|"6 · all checks pass"| synth
    verifier -->|"6 · tamper, gap, or omission"| fail
    fail -->|"7 · structured failure report"| synth

    subgraph cloud["Cloud tier (optional)"]
        smoke["Authenticated REST smoke<br/>smoke.sh"]
        cloudrun["Private Cloud Run service<br/>setup.sh"]
        smoke -.->|"authenticated REST /run"| cloudrun
    end
```

1. The caller submits either a record request for order hops or a verify request with optional audit faults.
2. The request router sends record turns to the dispatcher and verify turns to the audit fault simulator.
3. For each planned hop or egress call, the dispatcher increments the independent out-of-band gateway attempt counter.
4. The dispatcher links monotonic sequence and previous-entry hashes and signs each canonical receipt body with ES256.
5. Exported ledger entries (either freshly recorded or fault-injected) pass to the standalone verifier alongside published public keys and the gateway count.
6. Intact ledgers pass directly to synthesis; any bad signature, untrusted key, chain gap, or count mismatch produces a failed verdict.
7. Failed audits flow to synthesis with machine-readable reason codes and entry-level errors, ignoring any self-reported writer status.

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

## The guarantee

- **Invariant:** For every session ledger verified by `witness_receipt_and_completeness/fixed/ledger.py`, `verify_ledger` returns `valid=True` if and only if every entry matches `witness-receipt.v1` and `session_id`, verifies under ES256 against a key in `published_public_keys_pem` (ignoring `writer_status`), has `entry_hash == canonical_digest(body)`, forms an unbroken 1-based monotonic `seq` and `prev_hash` chain from `GENESIS_HASH`, and has `len(entries) == expected_attempt_count`.
- **Assumes:** The `SigningAuthority` private key is held exclusively by the witness writer, `published_public_keys_pem` is delivered to verifiers over a trusted channel, and `GatewayAttemptCounter` increments atomically outside the writer for every dispatched hop or egress attempt.
- **Does not cover:** Equivocation (forking two valid chains of equal length from the same signing key without a global transparency log or witness checkpoint), compromise of the signing private key, or attempts that bypass the gateway so `GatewayAttemptCounter` never increments.
- **Checked by:** `test_1_intact_logs_verify_independently_across_ten_runs`, `test_2_tampering_any_field_or_untrusted_key_fails_signature_verification`, `test_3_deleting_middle_entry_fails_sequence_and_hash_chain`, `test_4_truncating_final_entry_fails_attempt_count_crosscheck`, `test_6_adk_rest_api_end_to_end`, `test_7_broken_variant_exhibits_all_expected_failures`.

## Design notes and standards

- **Independent verifier taking only published public keys and exported JSON.** Passing the writer object or trusting `writer_status="verified"` — rejected because a compromised or buggy writer can self-certify tampered or truncated entries.
- **Out-of-band `GatewayAttemptCounter` alongside hash chaining.** Relying on sequence numbers and `prev_hash` alone — rejected because truncating the final entry (#5 of 5) leaves entries #1–#4 cryptographically intact with zero chain breaks.
- **Resolve verification keys only from the caller's published key set.** Trusting a public key embedded inside each receipt — rejected because an attacker could re-sign forged receipts with a freshly generated rogue keypair.
- **Builds on:** ECDSA P-256 with SHA-256 (`ES256`, FIPS 186-5 / RFC 7518 algorithm naming), SHA-256 hash chaining, SubjectPublicKeyInfo PEM/DER public-key encoding, canonical sorted-key JSON, ISO 8601 UTC timestamps, and ADK 2.x `@node` workflows.
- **Related work:** RFC 9162 (Certificate Transparency Version 2.0) defines Merkle-tree Signed Tree Heads and inclusion/consistency proofs; IETF SCITT (RFC 9943, *An Architecture for Trustworthy and Transparent Digital Supply Chains*, and IETF draft `draft-ietf-scitt-scrapi`) defines signed statements and transparency-service inclusion receipts; C2SP `tlog-checkpoint` defines cosigned transparency-log checkpoints against split-view equivocation (this kata teaches a minimal per-session hash chain without Merkle trees or anti-equivocation cosigning; see *Does not cover*).
- **Where the standard is silent:** ECDSA signatures and per-session hash chains prove entry integrity and interior continuity, while transparency logs (RFC 9162, RFC 9943, C2SP checkpoints) prove inclusion and consistency of entries once registered; catching an attempt omitted at the tail before registration (or truncated without a cosigned checkpoint) still requires cross-checking an independent gateway attempt counter.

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

## Where you saw this

When an audit log records an agent's delegation hops and outbound calls, querying stored rows alone cannot prove nothing was altered or silently omitted:

- Cryptographically signed receipts let any third party verify every hop and egress entry offline against a published public key without trusting the writer.
- Per-session sequence numbers and hash chaining expose deleted middle entries, while an independent gateway attempt counter catches silently truncated tails.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Not covered by this kata.* Action authorization happens before operations are witnessed in the ledger.
2. **Whose agent is it? (Tell apart)** — *Supporting.* Each signed hop and egress receipt binds explicit `caller`, `callee`, and `writer_id` identities to every recorded handoff.
3. **Can you prove it? (Witness)** — *Primary.* ES256-signed receipts, monotonic per-session hash chains, published-key verification, and an independent gateway attempt counter catch tampering, middle deletions, and truncated tails.
4. **Can it be taken back? (Recall)** — *Not covered by this kata.* Halting an agent or revoking keys after an audit failure belongs to recall controls.

**The claim behind it:** *What is not attested by the witness is neither real nor true.*
