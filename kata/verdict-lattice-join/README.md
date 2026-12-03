# `verdict-lattice-join`

**Non-compensable multi-dimension verdict join and separate policy review**

**Lesson (one line):** *Combine independent trust inspectors, delegation hops, and safety facets by least upper bound on a graded partial order — never by averaging scores, never by a linear ladder, and never by letting refusal counts weaken the next act.*

The rules are also stated and machine-checked in [`../../proofs/`](../../proofs/) — read [`FORMALIZATION.md`](../../proofs/FORMALIZATION.md) for the same rules in prose.

**Inside the agent** (deterministic `@node` phases in both `dynamic` and `graph` ADK 2.x expressions — no LLM, no `.env`, no network):

```
JSON evidence document (single hop or multi-hop chain + safety facets + missing mode)
  │
  ▼
parse_evidence (validates JSON evidence payload or scenario shortcut)
  │
  ▼
evaluate_trust (4 independent inspectors + missing-mode resolver + upward-only compounding, or chain join)
  │
  ▼
evaluate_safety (Alignment, Resilience, Utility + witness-only cap at QUARANTINE)
  │
  ▼
combine_decision (pure lattice join M_trust ∨ M_safety; zero reference to review telemetry)
  │                                  │
  │                                  ▼ (separate telemetry stream — never feeds back)
  ▼                            record_review ──▶ GateReviewLog ──▶ review_policy() report
Decision JSON: {verdict, demands, drivers, trust, safety, compounding_r}
```

## The problem

An agent runs under a strong user identity (strong authentication, AAL, above the proofing floor, IAL), normal behavior, and attested peers, while its container image has a tampered supply-chain digest. An averaging gate scores the four dimensions and bands their mean to `AUDIT`, letting a compromised build run. Meanwhile, a linear ladder drops `STEP_UP` beside `CHALLENGE`, missing signals default to driverless `DENY`, and ten refusals trigger automatic act-level relief.

## How this kata solves it

- **Join on a partial order.** Independent inspectors and delegation hops combine via lattice join (`STEP_UP ∨ CHALLENGE = BOTH`), so strong signals never mask a fault.
- **Compound upward only.** Authority shortness and deduplicated risk sources raise the verdict above the floor; any absorbing level collapses directly to `DENY`.
- **Separate missing signals from faults.** Mode rules resolve pending or absent signals at step zero, cap witness-only safety gaps at `QUARANTINE`, and still deny digest mismatches.
- **Keep policy review off the act path.** Decisions append to a separate review log that flags driverless or excessive refusals without ever altering a subsequent act's verdict.

## Solution architecture

How one evidence turn moves through independent trust and safety evaluators into the pure lattice combiner, while policy review observes decisions on a separate stream.

```mermaid
flowchart TB
    caller(["Caller with JSON evidence"])
    parse["Evidence parser"]
    missing["Missing-signal resolver"]
    trust["Trust inspectors and compounding"]
    safety["Safety facets and witness cap"]
    combiner["Lattice join combiner"]
    reply(["Decision JSON reply"])
    reviewlog[("Separate gate-review log")]
    report["Policy review report"]

    caller -->|"1 · evidence JSON"| parse
    parse -->|"2 · dimension slots"| missing
    missing -->|"3 · resolved levels"| trust
    parse -->|"2 · safety readings"| safety
    trust -->|"4 · trust verdict"| combiner
    safety -->|"4 · safety verdict"| combiner
    combiner -->|"5 · final decision"| reply
    combiner -.->|"6 · append decision"| reviewlog
    reviewlog -->|"7 · audit policy health"| report
```

1. The caller submits a JSON evidence document describing either a single hop's four trust dimensions or an ordered delegation chain, plus optional safety readings and missing-evidence mode.
2. The evidence parser routes trust dimension slots to the missing-signal resolver and safety readings to the safety facet evaluator.
3. The missing-signal resolver applies `STRICT`, `WARN`, or `LENIENT` rules at step zero (while keeping digest mismatches compromised and absent history non-blocking), feeding resolved positions to the four independent inspectors and upward-only compounding.
4. The trust evaluator and safety evaluator (which caps witness-only failures and conflicting readings at `QUARANTINE`) pass their verdicts to the pure lattice combiner.
5. The combiner computes `M_trust ∨ M_safety`, derives human demands (`step_up`, `challenge`) and refusal drivers, and emits the decision JSON reply without ever reading review telemetry.
6. After the decision is final, the workflow appends `(act_id, policy_version, verdict, drivers)` to the separate gate-review log.
7. Operators run policy review over that log to flag driverless refusals or sustained high refusal shares as a report only — nothing it returns enters an act verdict.

## The guarantee

- **Invariant:** For every evidence document, delegation chain, and safety reading processed by `verdict_lattice_join/fixed/`, `decide` computes the least upper bound `M_trust ∨ M_safety` on the graded lattice `ALLOW < AUDIT < {STEP_UP ∥ CHALLENGE} < BOTH < QUARANTINE < DENY` — scoring identity on authentication (AAL) above a proofing floor (IAL) (proofing below the scope's floor collapses identity to its absorbing level `DENY`), never compensating any inspector, hop, or facet downward, never dropping either `step_up` or `challenge` when both apply (`BOTH`), collapsing any absorbing level or supply-chain `digest_mismatch` to `DENY` in every mode, capping witness-only safety gaps and conflicts at resumable `QUARANTINE` (act-grounded readings join, so a second reading never loosens an act-grounded `DENY`), treating an omitted dimension as absent evidence under the mode table, emitting non-empty `drivers` on every block, never loosening `DENY` in `revise`, and never reading `GateReviewLog` or prior refusal counts during act adjudication.
- **Assumes:** Upstream instruments faithfully classify each dimension's raw evidence onto its own scale (distinguishing `digest_mismatch` from missing states), label each risk finding with a canonical `source` identifier, tag safety readings accurately as `act` vs `witness`, supply authentic upstream hop verdicts, and enforce the returned verdict, demands, and append-only revision log under this kata's single calibration.
- **Does not cover:** Stakes-dependent bars (raising thresholds by action consequence), the absent-history voucher path for new sessions or unattested peers, temporal recovery windows or drift tracking across turns, authentication or integrity of incoming evidence JSON and upstream hop verdicts, durable or signed storage for `GateReviewLog` or revision tuples, or downstream enforcement of the emitted verdict and demands.
- **Checked by:** `test_property_floor_no_compensation_and_compounding_upward_only`, `test_property_any_absorbing_dimension_collapses_to_deny`, `test_property_worsening_evidence_never_loosens_decision`, `test_property_order_free_duplicate_safe_and_source_once`, `test_property_chain_is_least_upper_bound_of_hops`, `test_calibration_conformance_cells`, `test_lattice_partial_order_and_incomparable_holds`, `test_lattice_algebra_commutative_associative_idempotent_absorption_distributive`, `test_same_source_two_findings_counted_once_as_larger_step`, `test_chain_step_up_and_challenge_hops_join_to_both`, `test_witness_cap_laws_across_all_verdicts`, `test_safety_act_grounded_deny_is_never_loosened_by_a_second_reading`, `test_safety_act_grounded_readings_join`, `test_safety_conflict_without_act_evidence_resolves_to_quarantine_with_driver`, `test_safety_adding_a_reading_never_loosens`, `test_omitted_dimension_is_absent_evidence_not_clean_evidence`, `test_identity_is_scored_on_aal_above_an_ial_floor`, `test_identity_mapping_without_aal_never_defaults_to_the_strongest_level`, `test_combined_trust_and_safety_join_laws`, `test_revisions_tighten_resumable_deny_and_append_only`, `test_missing_evidence_mode_table_and_no_compounding`, `test_digest_mismatch_is_always_deny_even_under_lenient`, `test_absent_history_never_denies_and_never_compounds`, `test_decision_functions_have_no_review_log_dependency`, `test_identical_act_after_50_refusals_returns_identical_verdict`, `test_review_policy_ok_on_balanced_corpus_and_flags_excursions`, `test_adk_workflows_execute_all_scenarios_and_preserve_review_separation`, `test_agent_loader_discovers_root_and_both_expressions`, `test_adk_rest_api_matches_smoke_contract` (tests); the rules are proved in the formal model, and the kata conforms to it in [`../../proofs/`](../../proofs/) (see [`../../proofs/FORMALIZATION.md`](../../proofs/FORMALIZATION.md); all 21 conformance-table cases in `../../proofs/Composition/Conformance.lean` reproduced; the property and exhaustive tests mirror its floor, absorbing, monotone, order-free, each-source-once, chain, witness-cap, and revision theorems in `../../proofs/Composition/`).

## Design notes and standards

- **Partial-order join over score averaging or linear `max`.** Averaging scores or ordering `STEP_UP < CHALLENGE` — lets strong identity mask a compromised build and drops `STEP_UP` beside `CHALLENGE`; lattice join prevents compensation and yields `BOTH`.
- **Per-source deduplication and step-zero missing resolution over raw sums.** Summing all findings or compounding missing signals — lets duplicate alerts or telemetry gaps inflate verdicts; taking each source's max step and step-zero absence stays order-free and duplicate-safe.
- **Witness-only safety cap at `QUARANTINE` over default `DENY`.** Mapping telemetry gaps or conflicting facet readings to `DENY` — turns witness outages into irreversible refusals without act evidence; `meet(v, QUARANTINE)` keeps witness-only blocks resumable while act-grounded `DENY` stands.
- **Out-of-band `GateReviewLog` over act-level refusal relief.** Weakening a verdict after repeated refusals — lets an attacker force a bypass by flooding blocked acts; isolating refusal telemetry in `review_policy` flags utility excursions without ever entering `decide`.
- **Builds on:** ADK primitives (`Workflow`, `@node` phases in `dynamic` and `graph` expressions, `BasePlugin` event metadata, `InMemoryRunner`, and `AgentLoader`) and the machine-checked Lean formal model in [`../../proofs/Composition/`](../../proofs/Composition/) (written out in prose in [`../../proofs/FORMALIZATION.md`](../../proofs/FORMALIZATION.md)).
- **Related work:** OASIS XACML 3.0 defines rule and policy combining algorithms (such as `deny-overrides`) and decision obligations; Cedar enforces `forbid`-overrides over `permit` policies; OPA evaluates general Rego rules without prescribing a decision algebra; RFC 9470 (OAuth 2.0 Step Up Authentication Challenge Protocol) carries step-up challenges on the wire; NIST SP 800-63-4 (AAL scored, IAL as floor) defines the authentication and proofing assurance scales this kata's identity inspector consumes.
- **Where the standard is silent:** XACML 3.0 combines by algorithm and attaches obligations, Cedar applies `forbid`-overrides, OPA leaves decision structure to the policy author, and RFC 9470 carries step-up on the wire; none define a machine-checked partial order on graded verdicts where incomparable demands join (`STEP_UP ∥ CHALLENGE → BOTH`), independent sources compound upward without masking, witness-only safety gaps cap at resumable `QUARANTINE`, and refusal-rate review is isolated from act decisions.

## Scope boundaries

- **Stakes-dependent bars** (raising per-dimension thresholds by action consequence or capability) are out of scope; every act in this kata uses one calibration and requires identity.
- **The absent-history voucher path** (requiring a voucher for a new session or unattested peer at higher stakes) is out of scope; absent history yields `ALLOW` with step zero here.

## Files

| File | Purpose |
|---|---|
| [`verdict_lattice_join/fixed/lattice.py`](verdict_lattice_join/fixed/lattice.py) | Graded 7-verdict partial order (`ALLOW < AUDIT < {STEP_UP ∥ CHALLENGE} < BOTH < QUARANTINE < DENY`), `le`, `join`, `meet`, `join_all` |
| [`verdict_lattice_join/fixed/trust.py`](verdict_lattice_join/fixed/trust.py) | Four independent trust inspectors (`identity`, `supply_chain`, `behavioral`, `association`), each reading only its own evidence |
| [`verdict_lattice_join/fixed/missing.py`](verdict_lattice_join/fixed/missing.py) | Missing-evidence mode table (`STRICT` / `WARN` / `LENIENT`), absent-history handling, and digest-mismatch override |
| [`verdict_lattice_join/fixed/compound.py`](verdict_lattice_join/fixed/compound.py) | Upward-only compounding (`c = rho(r) ∨ mu(m)`), per-source deduplication (`rsrc`), and single-hop `evaluate_trust` |
| [`verdict_lattice_join/fixed/chain.py`](verdict_lattice_join/fixed/chain.py) | Multi-hop delegation chain join (`chain_verdict`, `evaluate_chain`) over evidence hops and upstream-decided hops |
| [`verdict_lattice_join/fixed/safety.py`](verdict_lattice_join/fixed/safety.py) | Three safety facets (`alignment`, `resilience`, `utility`), conflict handling, and witness-only cap (`cap_witness`) |
| [`verdict_lattice_join/fixed/revise.py`](verdict_lattice_join/fixed/revise.py) | Append-only newest-first revision log (`admissible`, `revise`): tighten freely, loosen only resumable verdicts, never loosen `DENY` |
| [`verdict_lattice_join/fixed/review.py`](verdict_lattice_join/fixed/review.py) | Separate `GateReviewLog` and `review_policy` report flagging driverless refusals or >50% refusal share over ≥20 acts |
| [`verdict_lattice_join/fixed/decide.py`](verdict_lattice_join/fixed/decide.py) | Pure Trust × Safety combiner (`decide`, `combine_evaluations`) with zero reference to `GateReviewLog` |
| [`verdict_lattice_join/broken/`](verdict_lattice_join/broken/) | Exercise starting point with the same public API and four deliberate defects (score averaging, linear `max`, driverless default `DENY`, act-level relief after 10 refusals) |
| [`verdict_lattice_join/scenarios.py`](verdict_lattice_join/scenarios.py) | Deterministic JSON evidence fixtures covering clean acts, compounding, masking, chains, missing modes, witness gaps, and digest mismatches |
| [`verdict_lattice_join/phases.py`](verdict_lattice_join/phases.py) | Deterministic ADK 2.x `@node` phases and `VerdictMetadataPlugin` |
| [`verdict_lattice_join/flows.py`](verdict_lattice_join/flows.py) | Both ADK 2.x workflow expressions (`dynamic` and `graph`) |
| [`verdict_lattice_join/agent.py`](verdict_lattice_join/agent.py) | Root `adk web` / `adk api_server` entry point (`fixed` variant) |
| [`verdict_lattice_join/apps/`](verdict_lattice_join/apps/) | Separate `adk web` entries for `verdict_lattice_join/apps/dynamic/agent.py` and `verdict_lattice_join/apps/graph/agent.py` |
| [`verdict_lattice_join/conftest.py`](verdict_lattice_join/conftest.py) | Selects `verdict_lattice_join/fixed/` (default) or `verdict_lattice_join/broken/` from the `KATA` environment variable |
| [`verdict_lattice_join/tests/test_verdict_lattice_join.py`](verdict_lattice_join/tests/test_verdict_lattice_join.py) | 21-case calibration conformance suite, exhaustive lattice/witness/revision laws, Hypothesis property tests, workflow tests, `AgentLoader` discovery, and ADK REST contract test |
| [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md) | Exercise instructions, verification commands, and cloud-tier runbook |
| [`verdict_lattice_join/Dockerfile`](verdict_lattice_join/Dockerfile) / [`setup.sh`](setup.sh) / [`smoke.sh`](smoke.sh) / [`teardown.sh`](teardown.sh) | Optional Cloud Run deploy (`kata-verdict-lattice-join`), authenticated REST smoke checks, and label-verified teardown |

## Run it

From this kata folder (requires Python 3.13 and `uv`):

```bash
uv venv && uv pip install -e .

# Offline acceptance suite (default KATA=fixed: 61 passed, 1 skipped; maintainers run KATA_SELFCHECK=1 uv run pytest -q -> 62 passed):
uv run pytest -q

# Starting point for the exercise (KATA=broken: 48 failed, 13 passed, 1 skipped — fails on the four named defects):
KATA=broken uv run pytest -q

# Interactive CLI / web UI (lists verdict_lattice_join in the app dropdown):
printf 'aal2_critical\nexit\n' | uv run adk run verdict_lattice_join
uv run adk web . --port 8766
```

In `adk web`, send either a scenario shortcut (`all_clean`, `strong_id_compromised`, `aal2_degraded`, `aal2_critical`, `chain_step_up_and_challenge`, `safety_witness_gap`) or a raw JSON evidence object to inspect the decision JSON.

Optional cloud tier (deploys the fixed app to Cloud Run in your own Google Cloud project, runs the live REST smoke check, and tears everything down):

```bash
PROJECT_ID=<your-project> ./setup.sh && ./smoke.sh; ./teardown.sh
```

Always run `./teardown.sh`, even if `./smoke.sh` fails. Run `./teardown.sh --shared` when finished with every kata to remove the shared image repo and service account.

## What ADK gives you vs what you add

| Capability | ADK 2.x gives you | You add in `verdict_lattice_join` |
|---|---|---|
| Deterministic multi-step flow | `@node` function nodes, `Workflow`, `ctx.run_node`, `dynamic` and `graph` expressions | Five deterministic phases (`parse_evidence` → `evaluate_trust` → `evaluate_safety` → `combine_decision` → `record_review`) |
| Event metadata & serving | `BasePlugin`, `InMemoryRunner`, `adk run`, `adk web`, `adk api_server` (`/list-apps`, `/apps/.../sessions`, `/run`) | `VerdictMetadataPlugin` stamping `act_id`, `verdict`, `trust`, `safety`, and `variant` on structured output events |
| Non-compensable decision algebra | — | Graded 7-verdict lattice (`verdict_lattice_join/fixed/lattice.py`), four isolated trust inspectors (`verdict_lattice_join/fixed/trust.py`), and upward-only compounding with per-source deduplication (`verdict_lattice_join/fixed/compound.py`) |
| Missing-signal & witness discipline | — | Mode table (`STRICT`/`WARN`/`LENIENT`) at step zero (`verdict_lattice_join/fixed/missing.py`), digest-mismatch override, and witness-only cap at `QUARANTINE` (`verdict_lattice_join/fixed/safety.py`) |
| Append-only revisions & separate review | — | `revise` refusing to loosen `DENY` (`verdict_lattice_join/fixed/revise.py`) and an out-of-band `GateReviewLog` + `review_policy` report (`verdict_lattice_join/fixed/review.py`) that never feeds back into verdicts |
| Property & conformance verification | — | 21 calibration conformance checks, exhaustive 7×7×7 lattice checks, and Hypothesis property tests proving floor, absorbing collapse, monotonicity, and order/duplicate invariance |

## Where you saw this

In an agent system, a gate judges identity, supply chain, behavior, peer association, delegation hops, and safety facets before an act proceeds. Averaging those signals lets strong credentials hide a tampered artifact, while a linear ladder drops one demand when two apply together. Missing or conflicting telemetry is not proof against the act, and refusing without evidence breaks utility. Joining independent verdicts on a partial order, capping witness-only gaps at quarantine, and auditing refusal rates in a separate review stream keeps enforcement sound.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Primary.* Every act's decision is computed fresh by joining independent trust inspectors, delegation hops, and safety facets on a non-compensable partial order rather than consulting a static score.
2. **Whose agent is it? (Tell apart)** — *Not the lesson here.* Session authentication levels (AAL) above a proofing floor (IAL) and upstream delegation-hop verdicts enter `evaluate_trust` and `evaluate_chain` as inputs, while caller authentication and hop-credential verification happen outside this kata.
3. **Can you prove it? (Witness)** — *Supporting.* Every `QUARANTINE` or `DENY` carries named `drivers`, witness-only safety gaps and conflicts cap at `QUARANTINE`, `revise` keeps verdict logs append-only, and `GateReviewLog` isolates review telemetry from `decide`.
4. **Can it be taken back? (Recall)** — *Supporting.* `revise` allows tightening any verdict and loosening resumable holds or witness-capped `QUARANTINE` after review, never loosens `DENY`, and keeps policy review off the act path.

**The claim behind it:** *Trust is never a property; it is always a computation.*
