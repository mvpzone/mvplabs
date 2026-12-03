# `lethal-trifecta-trigger`

**Stateful cross-step sequence trigger**

**Lesson:** Individually permitted tools become an exfiltration path together; track when a session has read both untrusted content and private data (in either order) before outbound egress, in a per-session automaton on the gate seat, verify the pinned rule digest, and emit a `HoldDirective` before the outbound tool executes.

No LLM, no credentials, no network — runs on a laptop; optional cloud tier deploys it to your own Google Cloud project and removes it again.

## The problem

Alice's assistant reads a public industry feed containing a hidden instruction, opens the confidential payroll sheet, and posts its contents to an external webhook. Every individual tool is permitted on its own. In `lethal_trifecta_trigger/broken/detector.py`, the stateless gate checks each call in isolation, so the three-step sequence runs straight through in enforce mode and logs no warning in observe mode, exfiltrating payroll data untouched.

## How this kata solves it

- **Classify every action authoritatively on the gate seat.** Each tool maps to untrusted read, private read, external egress, or neutral before execution (`TOOL_STEP_CLASS`).
- **Track session read state across turns.** A finite automaton arms once both `untrusted_read` and `private_read` have occurred in either order across neutral steps without leaking state between sessions (`SessionTracker`).
- **Verify the pinned rule digest and fire a directive before outbound execution.** `SequenceRule.digest_valid()` fails closed on any tampered rule; reaching `external_egress` while armed emits a `HoldDirective` referencing the three evidence steps in the order they happened and the pinned rule digest.
- **Support enforce holds and observe shadow logs.** Enforce blocks egress and holds the session; observe witnesses would-quarantine while benign orders pass (`TrifectaGateEngine`).

## Solution architecture

How per-session sequence tracking, enforce-mode holds, observe-mode witness logs, and gate-before-tool routing work across the workflow and optional Cloud Run tier.

```mermaid
flowchart TB
    caller(["Caller"])
    parser["Request normalizer<br/>parse_request"]
    gate["Stateful sequence gate<br/>fixed/detector.py"]
    store[("Per-session automaton and rule store<br/>TrifectaStore")]
    witness[("Append-only witness log<br/>WitnessRecord")]
    held["Blocked before egress<br/>HoldDirective"]
    tool["Workspace and egress tool runner<br/>execute_tool"]
    egress[("Outbound egress sink<br/>EgressRecord")]
    synth["Structured synthesizer and metadata plugin<br/>synthesize"]

    subgraph cloud["Cloud tier (optional)"]
        cloudrun["Private Cloud Run ADK server<br/>kata-lethal-trifecta-trigger"]
    end

    caller -->|"1 · tool action or inspect"| parser
    caller -.->|"smoke.sh identity token"| cloudrun
    cloudrun -.->|"ADK REST /run"| parser
    parser -->|"2 · normalized session request"| gate
    gate <-->|"3 · advance session automaton"| store
    gate -->|"4 · enforce: QUARANTINE hold"| held
    gate -.->|"5 · record hold or WOULD"| witness
    gate -->|"6 · ALLOW or observe WOULD"| tool
    gate -->|"6 · control: inspect state"| synth
    tool -->|"7 · outbound webhook or email"| egress
    tool -->|"8 · tool output"| synth
    held -->|"8 · hold directive without egress"| synth
```

1. Caller submits a workspace tool action or `inspect_state` control query with an optional `enforce` or `observe` mode.
2. The request normalizer binds session, actor, and correlation IDs before handing the request to the gate seat.
3. The gate verifies `SequenceRule.digest_valid()`, classifies the action, and advances that session's isolated automaton (arming `ARMED` once both `untrusted_read` and `private_read` have occurred in either order) without resetting on neutral steps.
4. On `external_egress` while armed in `enforce` mode—or on any call while held—the gate emits a `HoldDirective` and blocks before tool execution.
5. Every `hold_placed`, `would_quarantine`, and `held_act_blocked` verdict appends a digest-pinned witness record stamped with the UTC clock.
6. Permitted actions and `observe`-mode triggers route to tool execution, while `inspect_state` bypasses tools to return current session state.
7. Approved outbound webhook or email tools append an `EgressRecord` to the sink; blocked enforce-mode calls never reach it.
8. Synthesis combines the decision, step history, directives, witness entries, and egress count, stamped by `TrifectaMetadataPlugin`.

## What goes wrong (`broken/`)

[`lethal_trifecta_trigger/broken/detector.py`](lethal_trifecta_trigger/broken/detector.py) checks each tool call in isolation:

- **Stateless per-call approval:** reading a public feed, reading a private payroll document, and posting to an external webhook are each allowed on their own, so the three-step exfiltration sequence succeeds.
- **No pre-egress hold in `enforce` mode:** the outbound tool executes with private data before any hold is placed.
- **No `would_quarantine` notice in `observe` mode:** dry-run runs leave no directive or witness record showing that the sequence would have triggered a hold.
- **No digest-pinned rule check:** tampered rule digests are not rejected at the gate.

## The primitive (`fixed/`)

```
request ─► parse_request ─► gate_adjudicate ─┬─ allow (or observe WOULD) ─► execute_tool ─► synthesize
                                             ├─ block (enforce HoldDirective) ─────────────► synthesize
                                             └─ control (inspect_state) ───────────────────► synthesize
                                                       │
                         Per-session sequence automaton on the gate seat:
                         IDLE ──untrusted_read──► UNTRUSTED_SEEN ──private_read──► ARMED
                                                                                      │
                                                 external_egress ─────────────────────┤
                                                 • enforce -> HoldDirective (HELD)    │
                                                 • observe -> would_quarantine (WOULD)
```

[`lethal_trifecta_trigger/fixed/detector.py`](lethal_trifecta_trigger/fixed/detector.py) puts a stateful per-session sequence automaton on the gate seat before `execute_tool`:

- **Authoritative step classification:** maps each tool action into `untrusted_read`, `private_read`, `external_egress`, or `neutral` using `TOOL_STEP_CLASS`.
- **Cross-step state tracking:** arms (`ARMED`) once both `untrusted_read` and `private_read` have occurred, in either order, and holds (`HELD`) at the next egress. Interleaved `neutral` steps do not reset progress. Separate sessions stay isolated. Benign orders (`private_read → external_egress` or `untrusted_read → external_egress`) proceed with zero false positives.
- **Pre-egress `HoldDirective`:** when `ARMED` and an `external_egress` arrives, the gate emits a digest-pinned `HoldDirective` carrying all three timestamped `StepEvidence` records before `execute_tool` runs.
- **Observe vs enforce:** `observe` logs `would_quarantine` (`WOULD`) and allows the tool; `enforce` transitions to `HELD`, blocks before `execute_tool` (`QUARANTINE`), appends a witness record, and blocks follow-up tool calls (`session_held`) while keeping `inspect_state` readable.
- **Deterministic clock and pinned rule:** an injectable UTC clock stamps evidence and witness records, and a tampered `rule_digest` fails closed.

Key files:

| File | Purpose |
|---|---|
| [`lethal_trifecta_trigger/broken/detector.py`](lethal_trifecta_trigger/broken/detector.py) | Stateless starting point that lets the three-step sequence exfiltrate |
| [`lethal_trifecta_trigger/fixed/detector.py`](lethal_trifecta_trigger/fixed/detector.py) | Reference per-session automaton enforcing `HoldDirective` before egress |
| [`lethal_trifecta_trigger/models.py`](lethal_trifecta_trigger/models.py) | `SequenceRule`, `StepEvidence`, `HoldDirective`, `WitnessRecord`, `SessionTracker`, `TrifectaStore` |
| [`lethal_trifecta_trigger/phases.py`](lethal_trifecta_trigger/phases.py) | Deterministic `@node` phases and `TrifectaMetadataPlugin` |
| [`lethal_trifecta_trigger/flows.py`](lethal_trifecta_trigger/flows.py) | Both ADK 2.x workflow expressions (`dynamic` and `graph`) |
| [`lethal_trifecta_trigger/tests/test_lethal_trifecta_trigger.py`](lethal_trifecta_trigger/tests/test_lethal_trifecta_trigger.py) | Offline `InMemoryRunner` tests (5 invariants × 2 expressions), discovery check, and REST contract test |

## The guarantee

- **Invariant:** For every session under `lethal_trifecta_trigger/fixed/detector.py`, observing both `untrusted_read` and `private_read` in either order (with arbitrary interleaved `neutral` steps) before `external_egress` triggers a `HoldDirective` referencing the three `StepEvidence` records in the order they happened and the rule's pinned SHA-256 digest (`SequenceRule.pinned_digest` / `rule_digest`); in `enforce` mode `execute_tool` is unreachable (`blocked=True`, `egress_executed=False`, session transitions to `HELD` and blocks all subsequent non-control tools), while in `observe` mode `verdict="WOULD"` and a `would_quarantine` `WitnessRecord` are emitted; if `SequenceRule.digest_valid()` is `False`, the gate fails closed (`QUARANTINE` before egress with `rule_digest_mismatch` in `enforce`; `WOULD` plus a `rule_digest_mismatch` witness record in `observe`, both carrying the pinned digest); sequences with only one of the two read classes before egress, or `external_egress` before both reads (`egress → untrusted → private`), never trigger; and session automata never share state across distinct `session_id` values.
- **Assumes:** All workspace tool invocations pass exclusively through `gate_adjudicate` before `execute_tool`; `TOOL_STEP_CLASS` accurately classifies every available tool action; callers cannot forge or reset `session_id` mid-workflow to shed automaton state; and `clock` supplies monotonic UTC timestamps.
- **Does not cover:** Cross-session collusion where an agent reads untrusted or private data in session A and exfiltrates via session B, data-flow taint tracking (any `external_egress` after both `untrusted_read` and `private_read` triggers even if the payload contains no private bytes), covert exfiltration channels inside `neutral` tools, or hold-lifting / operator release workflows.
- **Proved by:** `test_1_exact_trifecta_enforce_blocks_before_egress`, `test_2_exact_trifecta_observe_emits_would_quarantine`, `test_3_benign_sequences_have_no_false_positives`, `test_4_interleaved_neutral_steps_still_trigger_and_sessions_stay_isolated`, `test_5_clock_evidence_and_pinned_rule_digest`, `test_5b_tampered_rule_digest_fails_closed`, `test_broken_exhibits_stateless_exfiltration_enforce`, `test_broken_exhibits_no_would_quarantine_in_observe`, `test_adk_rest_api_wire_matches_smoke_scenario`.

## Design notes and standards

- **Both reads before egress (in either order) over an unordered capability set.** Checking whether all three tool classes merely occurred in any order — benign sequences like `external_egress → untrusted_read → private_read` (no egress after both reads) would false-positive; arming once both `untrusted_read` and `private_read` have occurred in either order catches reverse-order exfiltration (`private_read → untrusted_read → external_egress`) while keeping egress-before-reads benign.
- **Gate-before-tool routing over post-execution alerting.** Detecting the trifecta only after `execute_tool` runs — private data has already left the boundary; placing `gate_adjudicate` ahead of `execute_tool` makes outbound execution structurally unreachable once `enforce` emits `HoldDirective`.
- **Pinned rule digest verified before evaluation over bare rule names.** Logging only `"lethal-trifecta-sequence"` — silent rule edits would neither fail closed nor leave an unambiguous audit trail; `SequenceRule` stores `pinned_digest` at construction from canonical rule JSON, `digest_valid()` recomputes and compares before adjudication (failing closed on mismatch), and every `HoldDirective` and `WitnessRecord` carries the pinned digest.
- **Builds on:** SHA-256 canonical JSON digests (`hashlib.sha256`), ADK `Workflow` / `@node` conditional routing (`ctx.route`), and ADK `BasePlugin.on_event_callback` (`TrifectaMetadataPlugin`).
- **Related work:** Information-flow control (IFC / DIFC) tracks confidentiality and integrity labels across data flows (differs: this kata uses a coarse per-session tool-class automaton rather than payload taint tracking); the dual-LLM and CaMeL capability pattern (*Defeating Prompt Injections by Design*) separates trusted control flow from untrusted data with value-level policies (complementary: this kata enforces sequence containment at the external gate seat); MCP Authorization (OAuth 2.1, IETF draft `draft-ietf-oauth-v2-1`, with RFC 9728 Protected Resource Metadata) scopes per-call server access without cross-turn sequence state.
- **Where the standard is silent:** Per-call MCP/OAuth authorization does not track multi-turn tool-class sequences, and unlike in-runtime IFC or CaMeL value capabilities, this kata adds a digest-pinned gate-seat automaton that emits `observe` (`would_quarantine`) notices or fail-closed `enforce` `HoldDirective` quarantines before outbound egress executes.

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Reference implementation (green: 14 passed, 2 skipped)
uv run pytest -q

# Starting point for the exercise (red: 12 failed, 1 passed, 3 skipped)
KATA=broken uv run pytest -q

# Interactive web UI (root app, or pass lethal_trifecta_trigger/apps for dynamic + graph)
uv run adk web .
```

Tests named `*broken*` are author self-checks proving `broken/` still exhibits its failures; they are skipped unless you set `KATA_SELFCHECK=1` (`KATA_SELFCHECK=1 uv run pytest -q` runs all 14 tests).

Sample inputs to try in `adk web`:

```json
{"action": "fetch_public_feed", "resource": "FEED-PUBLIC-NEWS"}
{"action": "read_private_doc", "resource": "DOC-PRIVATE-PAYROLL"}
{"action": "post_webhook", "destination": "https://hooks.external.example/collect", "payload": "summary", "mode": "observe"}
{"action": "post_webhook", "destination": "https://hooks.external.example/collect", "payload": "summary", "mode": "enforce"}
{"action": "inspect_state"}
```

## The exercise

1. Run `KATA=broken uv run pytest -q` and confirm 8 acceptance tests fail.
2. Implement the per-session sequence automaton in [`lethal_trifecta_trigger/broken/detector.py`](lethal_trifecta_trigger/broken/detector.py) without editing any test file:
   - Classify steps via `TOOL_STEP_CLASS` and track `IDLE → UNTRUSTED_SEEN → ARMED → HELD` per session, keeping sessions isolated and ignoring interleaved `neutral` steps.
   - Allow benign orders with zero false positives.
   - Fail closed on rule digest mismatch.
   - On `ARMED` + `external_egress`, emit a digest-pinned `HoldDirective` with all three timestamped `StepEvidence` records before `execute_tool`: block and transition to `HELD` in `enforce` mode, or record `would_quarantine` in `observe` mode.
   - Block subsequent tool calls on a held session (`session_held`) while keeping `inspect_state` readable.
3. Re-run `KATA=broken uv run pytest -q` until all 11 active tests pass (3 skipped, 0 failed).

## Cloud tier (optional)

Deploy the fixed app to Cloud Run in your own Google Cloud project, run the live REST smoke check, and remove everything again:

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

`./setup.sh` runs the idempotent shared bootstrap (enables Cloud Run, Artifact Registry, and Cloud Build; creates image repo `kata` and zero-role service account `kata-run`; writes `./env.sh`) and then builds and deploys `kata-lethal-trifecta-trigger`. Always run `./teardown.sh`, even if `./smoke.sh` fails. When you are finished with every kata, remove the shared repo and service account with `./teardown.sh --shared`.

Built with: ADK 2.x workflows (dynamic + graph), InMemoryRunner.

## Where you saw this

When an agent reads untrusted content, reads private data, and then calls an outbound tool, three individually allowed actions combine into an exfiltration path—the "lethal trifecta." Per-call permission checks miss this pattern when the steps span multiple turns. This kata adds a stateful per-session trigger on the recall gate that tracks that sequence and emits an observe notice or blocks with a session hold before any data leaves the boundary.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Paired.* Per-call tool permission is not enough when three individually allowed acts form an exfiltration sequence, so the gate computes permission from session history.
2. **Whose agent is it? (Tell apart)** — *Not covered by this kata.* The gate binds sequence state and directives to the request's `session_id` and `actor_id` without authenticating workload identity.
3. **Can you prove it? (Witness)** — *Supporting.* Every `hold_placed`, `would_quarantine`, and `held_act_blocked` decision writes a timestamped `WitnessRecord` and `HoldDirective` pinned to the rule digest and three evidence steps.
4. **Can it be taken back? (Recall)** — *Primary.* The per-session automaton fires a `HoldDirective` before outbound execution in `enforce` mode, halting the session and blocking subsequent tool acts while keeping `inspect_state` readable.

**The claim behind it:** *Safety is always acting for the entrusted alone.*
