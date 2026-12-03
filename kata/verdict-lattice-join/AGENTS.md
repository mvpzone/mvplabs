# `verdict-lattice-join` — instructions for a coding agent

Work only inside this folder (`kata/verdict-lattice-join/`).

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
# Expected: 61 passed, 1 skipped

# Author self-checks (tests named *broken* are skipped unless KATA_SELFCHECK=1)
KATA_SELFCHECK=1 uv run pytest -q
# Expected: 62 passed

# Exercise starting point (broken)
KATA=broken uv run pytest -q
# Expected at start: 48 failed, 13 passed, 1 skipped

# Interactive CLI:
printf 'aal2_critical\nexit\n' | uv run adk run verdict_lattice_join

# Interactive web UI (or pass verdict_lattice_join/apps for dynamic + graph):
uv run adk web .
```

The `fixed` suite covers all 21 calibration conformance cells, exhaustive lattice/witness/combined/revision laws, Hypothesis property checks for floor/absorbing/monotonicity/order-free/duplicate-safe behavior, every cell of the missing-evidence mode table, identity scored on authentication (AAL) above a proofing floor (IAL), 50-refusal invariance, policy review excursion detection, both ADK 2.x expressions (`dynamic` and `graph`), `AgentLoader` discovery, and the offline ADK REST API smoke contract.

## The exercise

Implement the non-compensable verdict lattice join in `verdict_lattice_join/broken/` until `KATA=broken uv run pytest -q` passes (`61 passed, 1 skipped`, 0 failed) — **never edit any test**:

1. **Graded partial order (`verdict_lattice_join/broken/lattice.py`)**: replace the linear ladder and `max` combiner with the partial order `ALLOW < AUDIT < {STEP_UP || CHALLENGE} < BOTH < QUARANTINE < DENY`, where `STEP_UP` and `CHALLENGE` are incomparable, their join is `BOTH`, and their meet is `AUDIT`. Never use `max`, `severity`, or sorting by rank.
2. **Independent inspectors and upward-only compounding (`verdict_lattice_join/broken/trust.py`, `verdict_lattice_join/broken/compound.py`, `verdict_lattice_join/broken/chain.py`)**: remove numeric score averaging. Score identity on session authentication (AAL) above a proofing floor (IAL) — in mapping form `{"aal": ..., "ial": ..., "ial_floor": ...}`, `ial < ial_floor` (default `IAL1`) collapses identity to `ABSORBING` (`DENY`). Combine independent per-dimension inspector verdicts with `join_all`, deduplicate risk findings by `source` (taking each source's largest step), compute `c = rho(r) join mu(m)` with `m = a + r` when `a >= 1` and `r >= 1` else `0`, join `floor join c`, and join delegation hops via `join_all`.
3. **Missing-evidence mode table and witness cap (`verdict_lattice_join/broken/missing.py`, `verdict_lattice_join/broken/safety.py`)**: resolve pending/absent evidence at step zero by `STRICT`/`WARN`/`LENIENT` mode, treat an omitted dimension as absent evidence, resolve `absent_history` to `ALLOW` (step zero) in every mode, map `digest_mismatch` to supply-chain absorbing `DENY` in every mode, cap witness-grounded safety readings via `meet(v, QUARANTINE)`, join act-grounded facet readings (an act-grounded `DENY` is never loosened), resolve a flagged conflict or disagreeing witness readings to `(QUARANTINE, WITNESS)`, and populate non-empty `drivers` on every `QUARANTINE` or `DENY`.
4. **No act-level relief (`verdict_lattice_join/broken/decide.py`)**: remove the session refusal counter and band-lowering relief so identical acts always produce identical verdicts regardless of prior refusal volume.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- `./setup.sh` runs the idempotent shared bootstrap (writes `./env.sh`, creates image repo `kata` and zero-role runtime service account `kata-run`) and deploys `kata-verdict-lattice-join` (`fixed`).
- `./smoke.sh` proves `ALLOW`, `COMPROMISED -> DENY` (no masking), and `AAL2 x CRITICAL -> BOTH` (both demands) over the authenticated ADK REST API.
- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=verdict-lattice-join` Cloud Run services and images and verifies none remain; no IAM role grants and no additional APIs are required.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `verdict_lattice_join/broken/`.
- Run the verify commands and show their output before claiming anything works.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
