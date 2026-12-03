# `decoy-hold-and-lift` — instructions for a coding agent

Work only inside this folder (`kata/decoy-hold-and-lift/`).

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

# Interactive web UI (or pass decoy_hold_and_lift/apps for dynamic + graph)
uv run adk web .
```

## The exercise

Implement the primitive in `decoy_hold_and_lift/broken/recall.py` until `KATA=broken uv run pytest -q` passes (`13 passed, 3 skipped`, 0 failed):

- Evaluate versioned, SHA-256 digest-pinned decoy and runaway rules at the gate seat outside the tool (cannot be skipped by tool flags; tampered digests fail closed).
- In `observe` mode, log `would_quarantine` (`WOULD`) and append to one correlated Session watch thread per session (`watch:<session_id>`), reopening archived threads with a `reopened_after` timestamp.
- In `enforce` mode, place a read-only hold blocking new acts across every surface without deleting session history or revoking identity.
- On lift, refuse the held session's own actor (`self_lift_forbidden`), never auto-release when the clock advances, require a distinct reviewer + non-empty reason + fresher evidence (`evidence_at > held_at`), resume normal acts, and record a witness entry.
- Reject direct freezes from an investigation service; require asker authority and a valid pinned rule digest on hold proposals for independent gate adjudication and witnessing.

## Cloud tier (optional)

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

- Always run `./teardown.sh` in the cloud tier, even after a failed `./smoke.sh`.
- `./teardown.sh` deletes all `adk-kata=decoy-hold-and-lift` Cloud Run services and images and exits non-zero if anything remains.
- Run `./teardown.sh --shared` when finished with every kata to remove the shared `kata` repo, `kata-run` service account, and `./env.sh`.

## Rules

- Work only inside this folder.
- Never edit a test to make it pass.
- Implement the primitive in `decoy_hold_and_lift/broken/`.
- Always run `./teardown.sh` after any cloud-tier run, even if `./smoke.sh` fails.
