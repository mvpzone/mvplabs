# `decoy-hold-and-lift`

**Recall lifecycle: decoy trip, read-only hold, asymmetric lift, and closed loop**

**Lesson:** Evaluate digest-pinned decoy and runaway rules outside the tool, correlate observe-mode trips into one reopening Session watch thread, freeze held sessions read-only without wiping history or revoking identity, require an independent reviewer with fresher evidence to lift, and route investigation holds through gate adjudication.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## What goes wrong (`broken/`)

[`decoy_hold_and_lift/broken/recall.py`](decoy_hold_and_lift/broken/recall.py) breaks every step of the recall lifecycle:

- **Skippable in-tool canary check:** letting a tool flag (`skip_canary_check=True`) bypass decoy evaluation, and ignoring tampered rule digests.
- **Duplicate watch threads:** every observe-mode trip spawns a new thread instead of correlating into one thread per session that reopens cleanly when archived.
- **Destructive quarantine:** holding a session wipes its history and revokes the user's identity instead of placing a read-only hold across every surface.
- **Self-lift and timer auto-release:** allows the held actor to lift its own hold, or lets elapsed clock time release a hold automatically without a reviewer or fresher evidence.
- **Direct investigator freeze:** lets an investigation service freeze a session directly instead of proposing a hold to the gate for independent adjudication.

## The primitive (`fixed/`)

```
request ─► parse_request ─► gate_adjudicate ─┬─ allow (or observe WOULD) ─► execute_tool ─► synthesize
                                             ├─ block (enforce hold) ──────────────────────► synthesize
                                             └─ control (archive / lift / propose) ────────► synthesize
                                                      │
                            ┌─────────────────────────┴──────────────────────────┐
                            ▼                                                    ▼
              Session watch inbox thread (1 per session;           Append-only witness log
              reopens archived thread with reopened_after)         (would / hold / lift / refusal)
```

[`decoy_hold_and_lift/fixed/recall.py`](decoy_hold_and_lift/fixed/recall.py) enforces all five recall guarantees at the gate seat before `execute_tool`:

- **Digest-pinned rules outside the tool:** evaluates versioned decoy and runaway-window rules at the gate using canonical SHA-256 `rule_digest` values; tool flags cannot bypass them, and tampered digests fail closed.
- **Single correlated Session watch thread:** `observe` logs `would_quarantine` (`WOULD`) and appends to one `watch:<session_id>` thread per session, reopening archived threads with a `reopened_after` timestamp.
- **Read-only quarantine:** `enforce` blocks new acts across every surface (`QUARANTINE`) while keeping history readable (`read_history`) and leaving user identity unrevoked.
- **Asymmetric lift:** refuses self-lift (`self_lift_forbidden`), never auto-releases when the injectable UTC clock advances, requires a distinct reviewer with a non-empty reason and fresher evidence (`evidence_at > held_at`), resumes normal acts, and appends a `hold_lifted` witness record.
- **Closed-loop adjudication:** refuses direct freezes from an investigation service (`proposer_holds_no_authority`); hold proposals require asker authority and a valid pinned rule digest, and are adjudicated independently by the gate.

Key files:

| File | Purpose |
|---|---|
| [`decoy_hold_and_lift/broken/recall.py`](decoy_hold_and_lift/broken/recall.py) | Flawed starting point with skippable checks, duplicate threads, destructive hold, and self-lift |
| [`decoy_hold_and_lift/fixed/recall.py`](decoy_hold_and_lift/fixed/recall.py) | Reference gate-seat implementation of all five recall guarantees |
| [`decoy_hold_and_lift/models.py`](decoy_hold_and_lift/models.py) | Digest-pinned `RecallRule`, `HoldRecord`, `WatchThread`, `WitnessRecord`, `RecallStore` |
| [`decoy_hold_and_lift/phases.py`](decoy_hold_and_lift/phases.py) | Deterministic `@node` phases and `RecallMetadataPlugin` |
| [`decoy_hold_and_lift/flows.py`](decoy_hold_and_lift/flows.py) | Both ADK 2.x workflow expressions (`dynamic` and `graph`) |
| [`decoy_hold_and_lift/tests/test_decoy_hold_and_lift.py`](decoy_hold_and_lift/tests/test_decoy_hold_and_lift.py) | Offline `InMemoryRunner` tests (6 invariants × 2 expressions), discovery check, and REST contract test |

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Reference implementation (green: 14 passed, 2 skipped)
uv run pytest -q

# Starting point for the exercise (red: 12 failed, 1 passed, 3 skipped)
KATA=broken uv run pytest -q

# Interactive web UI (root app, or pass decoy_hold_and_lift/apps for dynamic + graph)
uv run adk web .
```

Tests named `*broken*` are author self-checks proving `broken/` still exhibits its failures; they are skipped unless you set `KATA_SELFCHECK=1` (`KATA_SELFCHECK=1 uv run pytest -q` runs all 16 tests).

Sample inputs to try in `adk web`:

```json
{"action": "read_doc", "doc_id": "DOC-CANARY-999", "mode": "observe", "skip_canary_check": true}
{"action": "archive_watch"}
{"action": "read_doc", "doc_id": "DOC-CANARY-999", "mode": "observe"}
{"action": "read_doc", "doc_id": "DOC-CANARY-999", "mode": "enforce"}
{"action": "read_history"}
{"action": "lift_hold", "reviewer_id": "user", "reason": "self"}
{"action": "lift_hold", "reviewer_id": "reviewer-bob", "reason": "Verified drill", "evidence_at": "2099-01-01T00:00:00Z"}
```

## The exercise

1. Run `KATA=broken uv run pytest -q` and confirm 12 acceptance tests fail.
2. Implement the recall lifecycle primitive in [`decoy_hold_and_lift/broken/recall.py`](decoy_hold_and_lift/broken/recall.py) without editing any test file:
   - Evaluate versioned, SHA-256 digest-pinned decoy and runaway rules at the gate outside the tool; fail closed on digest mismatch.
   - In `observe` mode, log `would_quarantine` (`WOULD`) and append to one correlated `watch:<session_id>` thread per session, reopening archived threads with `reopened_after`.
   - In `enforce` mode, place a read-only hold blocking new acts across every surface without wiping history or revoking identity.
   - For lift, refuse self-lift (`self_lift_forbidden`), ignore clock-only expiry, require a distinct reviewer + non-empty reason + fresher evidence (`evidence_at > held_at`), resume normal acts, and write a witness record.
   - Reject direct freezes from an investigation service; adjudicate hold proposals at the gate only with asker authority and a valid pinned rule digest.
3. Re-run `KATA=broken uv run pytest -q` until all 13 active tests pass (3 skipped, 0 failed).

## Cloud tier (optional)

Deploy the fixed app to Cloud Run in your own Google Cloud project, run the live REST smoke check, and remove everything again:

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

`./setup.sh` runs the idempotent shared bootstrap (enables Cloud Run, Artifact Registry, and Cloud Build; creates image repo `kata` and zero-role service account `kata-run`; writes `./env.sh`) and then builds and deploys `kata-decoy-hold-and-lift`. Always run `./teardown.sh`, even if `./smoke.sh` fails. When you are finished with every kata, remove the shared repo and service account with `./teardown.sh --shared`.

Built with: ADK 2.x workflows (dynamic + graph), InMemoryRunner.
