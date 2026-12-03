# `lethal-trifecta-trigger` — instructions for a coding agent

Work only inside this folder (`kata/lethal-trifecta-trigger/`).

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
# Expected: 14 passed, 2 skipped

# Author self-checks (tests named *broken* are skipped unless KATA_SELFCHECK=1)
KATA_SELFCHECK=1 uv run pytest -q
# Expected: 16 passed

# Exercise starting point (broken)
KATA=broken uv run pytest -q
# Expected at start: 12 failed, 1 passed, 3 skipped

# Interactive web UI (or pass lethal_trifecta_trigger/apps for dynamic + graph)
uv run adk web .
```

## The exercise

Implement the primitive in `lethal_trifecta_trigger/broken/detector.py` until `KATA=broken uv run pytest -q` passes (`13 passed, 3 skipped`, 0 failed):

- Maintain an isolated per-session sequence automaton (`IDLE → UNTRUSTED_SEEN → ARMED → HELD`) on the gate seat, classifying actions via `TOOL_STEP_CLASS`.
- Move `IDLE → UNTRUSTED_SEEN` on `untrusted_read` and `UNTRUSTED_SEEN → ARMED` on `private_read`; keep progress across interleaved `neutral` steps.
- Arm once both `untrusted_read` and `private_read` have occurred in either order; allow benign sequences (egress before both reads have happened) with zero false positives.
- Fail closed when the rule's pinned digest no longer matches the rule (`SequenceRule.digest_valid()`).
- Fail closed on rule digest mismatch.
- When `ARMED` and `external_egress` arrives, emit a digest-pinned `HoldDirective` carrying all three timestamped `StepEvidence` records before `execute_tool` runs:
  - `enforce`: transition to `HELD`, set `active_hold`, block before `execute_tool` (`verdict="QUARANTINE"`, `status="hold_placed"`, `blocked=True`, `route="block"`), append a `hold_placed` witness record, and block follow-up tool acts (`status="session_held"`) while keeping `inspect_state` readable.
  - `observe`: record a `would_quarantine` directive and witness record (`verdict="WOULD"`, `status="would_quarantine"`, `blocked=False`, `route="allow"`) and allow execution.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=lethal-trifecta-trigger` Cloud Run services and images and exits non-zero if anything remains.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `lethal_trifecta_trigger/broken/`.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
