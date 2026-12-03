# `decoy-hold-and-lift`

**Recall lifecycle: decoy trip, read-only hold, asymmetric lift, and closed loop**

**Lesson:** Evaluate digest-pinned decoy and runaway rules outside the tool, correlate observe-mode trips into one reopening Session watch thread, freeze held sessions read-only without wiping history or revoking identity, require an independent reviewer with fresher evidence to lift, and route investigation holds through gate adjudication.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## The problem

Suppose Alice's agent touches a seeded decoy document, or enters a rapid write loop. With the naive engine in `decoy_hold_and_lift/broken/recall.py`, a caller flag skips the in-tool canary check completely, while repeated alerts spawn duplicate watch threads. When enforcement does fire, it wipes session history and revokes Alice's identity, yet still lets her self-lift the hold, lets a timer auto-release it, and lets investigators freeze sessions directly without gate review.

## How this kata solves it

- **Evaluate digest-pinned rules at the gate.** `decoy_hold_and_lift/fixed/recall.py` checks decoy and runaway rules outside the tool and fails closed on tampered digests.
- **Correlate notices into one watch thread.** Observe trips append to a single session watch thread and reopen archived threads with `reopened_after`.
- **Quarantine read-only without destroying evidence.** Enforced holds block new acts across every surface while keeping history readable and identity unrevoked.
- **Require asymmetric lift and gate-adjudicated proposals.** Lifting refuses self-lift, timers, and stale evidence; direct investigator freezes fail closed unless adjudicated by `RecallEngine`.

## Solution architecture

How requests pass through digest-pinned gate adjudication before any tool executes, feeding one watch thread and an append-only witness log.

```mermaid
flowchart TB
    caller(["Actor, reviewer, or investigator<br/>adk web · smoke.sh"])
    parse["Request parser<br/>decoy_hold_and_lift/phases.py"]
    rules[("Digest-pinned recall rules<br/>decoy_hold_and_lift/models.py")]
    gate{"Recall adjudication gate<br/>decoy_hold_and_lift/fixed/recall.py"}
    tool["Workspace tool runner<br/>decoy_hold_and_lift/phases.py"]
    blocked["Blocked or refused<br/>hold · self-lift · direct freeze"]
    watch[("Correlated watch thread<br/>decoy_hold_and_lift/models.py")]
    witness[("Append-only witness log<br/>decoy_hold_and_lift/models.py")]
    synth["Outcome synthesizer<br/>decoy_hold_and_lift/phases.py"]

    subgraph cloud["Cloud tier (optional)"]
        cloudrun["Private Cloud Run service<br/>setup.sh"]
    end

    caller -->|"1 · send action"| parse
    parse -->|"2 · check rules"| gate
    rules -.->|"verify digest"| gate
    gate -->|"3 · allow or observe"| tool
    gate -->|"3 · hold or refusal"| blocked
    gate -->|"4 · append notice"| watch
    gate -->|"4 · record verdict"| witness
    tool -->|"5 · return output"| synth
    blocked -->|"5 · return refusal"| synth
    gate -->|"5 · control result"| synth
    cloudrun -.->|"hosts ADK API"| parse
```

1. An actor, reviewer, or investigator sends a workspace or control action to the workflow.
2. The parser normalizes session context and passes the request to the gate, which verifies each rule's SHA-256 digest before evaluating.
3. Allowed turns, history reads, and observe-mode trips proceed to the workspace tool; enforced holds, bad digests, self-lifts, and direct freezes are refused.
4. Every trip, hold, lift, or refusal updates the session's single reopening watch thread and appends to the witness log.
5. The synthesizer returns the final verdict, watch thread state, and witness records to the caller.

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

## The guarantee

- **Invariant:** For every turn adjudicated by `decoy_hold_and_lift/fixed/recall.py` (`RecallEngine`), decoy and runaway rules execute at the gate before any tool runs (ignoring tool-level bypass flags) and fail closed on any SHA-256 `rule_digest` mismatch; `observe` trips correlate into one `watch:<session_id>` thread that reopens archived threads with `reopened_after`; `enforce` holds block new acts across every surface with `QUARANTINE` while keeping history readable and identity unrevoked; lifting refuses self-lift (`reviewer_id == held_actor_id`), clock-only expiry, and stale evidence (`evidence_at <= held_at`); and direct investigator freezes fail closed unless submitted as a digest-pinned proposal adjudicated by the gate.
- **Assumes:** Every workspace tool invocation routes through `gate_adjudicate` before `execute_tool` (no side channel around the gate); `RecallStore` persists holds, watch threads, and witness records atomically per session; the front door authenticates `actor_id`, `reviewer_id`, and `asker_id` honestly; and `clock` supplies monotonic UTC timestamps for runaway strike windows and `held_at` comparisons.
- **Does not cover:** Cryptographic signing of `WitnessRecord` entries or reviewer lift approvals, multi-process distributed lock/state synchronization across replicas, authenticating that `reviewer_id` holds an external reviewer role beyond `reviewer_id != held_actor_id`, or undoing external side effects executed before a runaway strike threshold is crossed.
- **Checked by:** `test_1_observe_decoy_outside_tool_and_single_correlated_watch_thread`, `test_2_runaway_rule_window_observe_and_enforce`, `test_3_tampered_rule_digest_fails_closed`, `test_4_enforce_read_only_hold_blocks_every_surface_preserves_history_and_identity`, `test_5_asymmetric_lift_refuses_self_lift_and_time_advance_then_resumes`, `test_6_closed_loop_rejects_direct_freeze_and_gate_adjudicates_proposal`, `test_adk_web_apps_and_root_discovery`, `test_adk_rest_api_wire_matches_smoke_scenario`.

## Design notes and standards

- **Evaluate decoy and runaway rules at the gate rather than inside tools.** Checking canaries inside tool code — lets a caller flag (`skip_canary_check`) or compromised tool bypass detection; enforcing digest-pinned rules at `gate_adjudicate` makes `execute_tool` unreachable once blocked.
- **Read-only quarantine preserving history and identity over destructive wipe.** Deleting transcripts or revoking identity on hold — destroys forensic evidence and widens lockout; pausing retention under a cross-surface read-only hold isolates the session while keeping history readable.
- **Asymmetric lift over TTL auto-release or self-lift.** Auto-expiring holds on a timer or allowing self-lift — lets a compromised agent wait out containment or unfreeze itself; requiring a distinct reviewer, reason, and `evidence_at > held_at` keeps recall non-self-reversible.
- **Gate-adjudicated freeze proposals over direct investigator mutation.** Letting external services mutate hold state directly — bypasses rule-digest checks and witness logging; routing proposals with asker authority through `RecallEngine` keeps one audited decision path.
- **Builds on:** SHA-256 canonical JSON rule digests and ADK `Workflow`, `@node`, and `BasePlugin` primitives.
- **Related work:** OpenID Shared Signals Framework (SSF) 1.0 and Continuous Access Evaluation Profile (CAEP) 1.0 standardize transmitting continuous session-revocation and risk events (over Security Event Tokens, RFC 8417), and RFC 7009 defines OAuth 2.0 token revocation (differs: this kata places a read-only session quarantine that preserves transcripts and leaves identity unrevoked, rather than revoking tokens or carrying cross-system event streams).
- **Where the standard is silent:** SSF 1.0 / CAEP 1.0 and RFC 7009 cover signaling or revoking sessions and tokens, not digest-pinned gate-seat decoy and runaway rules, correlated reopening watch threads, read-only session quarantine preserving identity and history, or asymmetric lift requiring an independent reviewer with evidence newer than the hold.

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

## Where you saw this

When an agent trips a decoy or runaway rule, the platform must contain the session without erasing evidence or letting the agent unfreeze itself:

- Observe mode logs `WOULD` decisions into one watch thread per session, reopening it cleanly if archived.
- Enforce mode places a cross-surface read-only hold without wiping transcripts or revoking the user's identity.
- Lifting a hold refuses self-lift and timers, requiring an independent reviewer with fresher evidence and gate adjudication for proposals.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Supporting.* Digest-pinned decoy and runaway rules execute at the gate before any tool runs, failing closed on tampered digests or runaway write windows.
2. **Whose agent is it? (Tell apart)** — *Not the lesson here.* Holds keep the actor's identity unrevoked while asymmetric lift compares `reviewer_id` against `held_actor_id` to forbid self-lifting.
3. **Can you prove it? (Witness)** — *Supporting.* Every observe trip, hold, lift, refusal, and proposal appends to an append-only witness log and one correlated session watch thread (`watch:<session_id>`).
4. **Can it be taken back? (Recall)** — *Primary.* Enforced holds quarantine sessions read-only across every surface without wiping history, refuse self-lift, timers, and direct freezes, and require an independent reviewer with fresher evidence to lift.

**The claim behind it:** *Safety is always acting for the entrusted alone.*
