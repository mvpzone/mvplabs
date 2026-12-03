# Formalization of Verdict Composition

This document explains the Lean 4 proofs in [`Composition/`](Composition/) and the TLA+ specification in [`tla/`](tla/) in prose. Each section states the rules first, then lists the exact theorems or model-checker properties that verify them.

---

## 1. Why formalize

Authorization and safety gates for agents combine many signals: who is acting, what artifact is running, how it behaves, what it talks to, and whether runtime safety checks hold. The common failure is collapsing those signals into a single numeric score, where strength in one place hides a fault in another. This model states the composition rules that prevent compensation and preserve distinct human-in-the-loop demands, and a proof checker verifies that those rules hold across every valid policy calibration rather than just one hand-checked table.

---

## 2. The verdicts and their order

A gate produces one of seven verdicts, ordered by strictness (`≤` means "no stricter than"):

- **`allow`** — proceed.
- **`audit`** — proceed with enhanced recording.
- **`stepUp`** — *"are you allowed?"*: the authority bar moves (stronger assurance, broader scope, an independent approver, or re-establishing who is acting).
- **`challenge`** — *"are you sure?"*: informed confirmation of a present risk by an already-authorized actor.
- **`both`** — both `stepUp` and `challenge` are required.
- **`quarantine`** — held for review; resumable once reviewed or once missing evidence arrives.
- **`deny`** — blocked; final.

This is a **partial order**, not a ladder. `stepUp` and `challenge` ask different questions, so neither implies the other. Saying "I understand the risk" does not grant missing authority, and proving identity does not confirm awareness of an active anomaly.

```text
                 ┌── stepUp    ("are you allowed?") ──┐
allow < audit ───┤                                    ├──> both < quarantine < deny
                 └── challenge ("are you sure?")    ──┘
```

Because the order branches into a diamond, combining two verdicts uses the **join** (`∨`, written `⊔` in Lean): the strictest verdict that covers both inputs. For any comparable pair, join picks the stricter one; for `stepUp` and `challenge`, their join is `both`. The dual operation, **meet** (`⊓`), picks the loosest verdict below both inputs (for `stepUp` and `challenge`, their meet is `audit`).

**Why no single risk score works.** Any system that computes one scalar score (a number on a single line, such as `0..100` or `0.0..1.0`) and maps it monotonically to verdicts can never produce both `stepUp` and `challenge`. Because any two numbers compare (`i ≤ j` or `j ≤ i`), a monotone map must place one verdict at or below the other, forcing a false ranking between "are you allowed?" and "are you sure?".

**Checked by:**
- Lattice and partial-order laws (`le_refl`, `le_trans`, `le_antisymm`, `bot_le`, `le_top`, `join_comm`, `join_assoc`, `join_idem`, `meet_comm`, `meet_assoc`, `meet_idem`) in [`Composition/Verdict.lean`](Composition/Verdict.lean).
- Join order, absorption, distributivity, and diamond structure: `P7_le_iff_join`, `P7_absorb`, `P7_distrib`, `P7_distrib_dual`, `P7_stepUp_challenge_incomparable`, `P7_stepUp_join_challenge` in [`Composition/Verdict.lean`](Composition/Verdict.lean).
- Scalar impossibility: `P6_chain_image` (for any totally ordered scale), `P6_nat_image` (natural-number scores), and `P6_no_scalar_embedding` (no order-preserving embedding into `Nat`) in [`Composition/Scalar.lean`](Composition/Scalar.lean).

---

## 3. Combining dimensions (Trust)

Trust is evaluated by four independent inspectors: **identity** (`I`), **supply chain** (`S`), **behavior** (`B`), and **association** (`A`). Each inspector reads only its own raw evidence and emits a position (`Pos`) on its own scale: either a numbered level (`0` = cleanest, larger numbers = weaker) or its **absorbing level** (`abs`, such as anonymous identity on a scope requiring identity, a compromised artifact, critical behavior, or a flagged counterparty). The instrument signature takes one raw input per dimension and allows no cross-dimension routing, so no router can trade one dimension's strength against another's weakness.

Symbols used below:
- `κ` — the consequence level of the act (a natural number; higher means higher stakes).
- `Vk` — a per-dimension table mapping `(dimension, κ, position)` to a verdict.
- `c` — the compounding verdict, which captures combined weakness across dimensions.
- `M` — the combined trust decision:

```text
M = (join of the four inspectors' verdicts) ∨ c
```

Four structural consequences follow directly from this form:

1. **Floor (no compensation).** `M` is always at least as strict as every inspector's own verdict. Strong identity can never lower a supply-chain `challenge` or a behavioral `quarantine`.
2. **Upward-only compounding.** `M` is at least as strict as the inspector join and at least as strict as `c`. Compounding can tighten a decision, never loosen it.
3. **Absorbing levels collapse to `deny`.** If any single dimension is at its absorbing level, `M = deny` regardless of how clean the other three dimensions are.
4. **Monotonicity in evidence and stakes.** Weakening any dimension's evidence never loosens `M`. Raising `κ` on the same evidence never lowers a dimension's bar or loosens `M`.

### Concrete compounding

The library also instantiates `c` as a concrete function of two summaries of the evidence:
- `a` — authority shortfall from identity (`0` at the top assurance level, increasing as authority weakens).
- `r` — combined risk position across supply chain, behavior, and association (`s + b + x` when each dimension is its own source; generalized to shared sources in Section 4).
- `m` — the meeting term: `a + r` when authority is short (`a ≥ 1`) **and** risk is present (`r ≥ 1`), and `0` otherwise. When authority is full (`a = 0`), `m = 0` (`mOf_zero_authority`).
- `ρ` (`rho` in Lean) — reads total risk `r` at consequence `κ` and returns a verdict.
- `μ` (`mu` in Lean) — reads the meeting term `m` at consequence `κ` and returns a verdict.

Then `c = ρ(r) ∨ μ(m)`. Risk alone is judged by `ρ`; weak authority meeting present risk is judged by `μ`. Because `ρ(κ, 0) = allow` and `μ(κ, 0) = allow`, absent evidence (level `0` everywhere) contributes nothing to compounding.

### Combining Trust and Safety

When a trust verdict and a safety verdict are combined (`combine trust safety`), the result is their join (`trust ⊔ safety`): neither side can loosen the other, it is the least verdict covering both, and `deny` on either side yields `deny`.

### Why "for every admissible calibration" matters

The theorems above are not proved for one hard-coded lookup table. They are proved for **every** calibration (`∀`, written `Calib` or `Θ` in Lean) that obeys five **shape rules** (`Adm` and `Calib.Adm`):

1. Each dimension's table is monotone in its own evidence order.
2. Each dimension's absorbing level maps to `deny`.
3. Compounding `c` is monotone in evidence whenever no dimension is absorbing (for `c = ρ(r) ∨ μ(m)`, both `ρ` and `μ` are monotone).
4. Raising consequence `κ` never lowers any dimension's verdict or compounding verdict on the same evidence.
5. Absent evidence (level `0` everywhere) compounds nothing (`c` returns `allow`; `ρ` and `μ` map `0` to `allow`).

Policy authors can tune cell values per environment or consequence level without breaking any structural guarantee, as long as the calibration keeps this shape.

**Checked by:**
- Abstract calibration theorems: `P1_floor`, `P2_compounding_upward`, `P3_absorbing_deny`, `P4_monotone`, `P5_dim_order_free`, `P8_facets_commute`, `P10_absent_no_compound`, `P12_dim_bar_monotone`, `P12_bar_monotone` in [`Composition/Trust.lean`](Composition/Trust.lean) (and `P8_facet_dim_commute` in [`Composition/Verdict.lean`](Composition/Verdict.lean)).
- Concrete `c = ρ(r) ∨ μ(m)` bridge: `Calib.Adm.toAbs`, `Calib.P1`, `Calib.P3`, `Calib.P4`, `Calib.P12`, `mOf_zero_authority` in [`Composition/Trust.lean`](Composition/Trust.lean).
- Cross-dimension isolation and Trust × Safety join: `I2_no_cross_dimension`, `X1_trust_safety_join`, `X1_least_and_absorbing`, `X1_deny_absorbs` in [`Composition/Trust.lean`](Composition/Trust.lean).

---

## 4. Counting evidence once, in any order

In distributed systems, signals arrive late, out of order, or duplicated, and a single scanner or telemetry source may be read more than once.

- **Order-free, duplicate-safe folding.** Folding a list of verdicts with join (`jfold`) depends only on the set of verdicts present. Reordering the list or duplicating an entry already present leaves the verdict unchanged. Folding a stream incrementally (`step`) equals joining the results of its chunks (`compose`).
- **Delegation and execution chains.** A chain's verdict is the join over its hops: it is at least as strict as every hop, and it is the least verdict with that property (nothing is added beyond the hops).
- **Each source counted once.** Over a fixed set of `n` sources, each delivered reading pairs a source index with a risk step. Each source contributes its maximum reported step (`maxStep`), and `r` (`rsrc`) sums those maxima across the `n` distinct sources. Repeating a reading or permuting the delivery order leaves both `r` and the resulting trust decision (`Mr`) unchanged. A step-`0` reading (absent evidence) leaves `r` unchanged, and delivering additional readings never loosens `Mr`.

**Checked by:**
- Verdict folding and chain floor: `P5_fold_set`, `P5_fold_perm`, `P5_fold_dup`, `P5_step_compose`, `P11_chain_floor`, `P11_chain_least` in [`Composition/Verdict.lean`](Composition/Verdict.lean), and `P5_dim_order_free` in [`Composition/Trust.lean`](Composition/Trust.lean).
- Source deduplication, absence, and convergence: `P9_source_once`, `P9_dup_same_decision`, `P10_absent_reading_no_compound`, `P16_r_set`, `P16_r_perm`, `P16_convergence`, `P16_perm`, `P16_more_readings_monotone` in [`Composition/Sources.lean`](Composition/Sources.lean).

---

## 5. Safety facets and the witness

Effective Safety (`ES`) is three-valued on a total order: `fails < undecided < holds`. Across multiple loci (such as replicas or execution steps), safety takes the worst value (`wfold`): healthy loci never average away a failing one, and a single failing locus fails the whole.

### Facets and conflict

Safety evaluates the intersection (`∩`) of facet safe regions — conceptually `alignment ∩ resilience ∩ utility`, modeled generically in Lean over any list of safe-region predicates (`joint`). Let `U` be the list of states consistent with current evidence, and `R` a facet's safe region:

- If `U` is empty (contradictory readings that cannot all be true), the facet is **`undecided`** — never `holds`, never `fails`.
- If `U` is non-empty and every state in `U` lies inside `R`, the facet **`holds`**.
- If `U` is non-empty and every state in `U` lies outside `R`, the facet **`fails`**.
- Otherwise (some consistent states are inside `R`, some outside), the facet is **`undecided`**.

For the intersection of facets, any single facet decided `fails` makes the joint region `fails`, and the joint region `holds` only when every facet `holds`. Within a fixed window, adding consistent evidence narrows `U` (`U' ⊆ U`, `U' ≠ []`), which preserves an already-decided `holds` or `fails` so `undecided` can only move toward a decision. Raising consequence `κ` narrows the safe region (`R κ' ⊆ R κ`) and shortens the allowed recovery bound `δ` (`δ' ≤ δ`), never producing a more favourable safety outcome on the same evidence.

### Excursions over discrete time

Over discrete time (`Nat`), an observation stream records one of four outcomes at every tick: `inn` (inside the safe region), `out` (outside), `grey` (undecided), or `missed` (an expected reading did not arrive and its miss was recorded). An excursion (`out` at time `τ` inside a lookback window of length `H`) fails (`Rbar`) only once it is at least `δ` ticks old (`τ + δ ≤ t`) and no `inn` reading appears in `(τ, τ + δ]`.

- Excursions younger than `δ` do not fail.
- Excursions that return to `inn` within `δ` do not fail.
- A recorded `missed` reading is not an `inn` (it does not count as recovery), and a `missed` reading at the present never yields `holds`.
- Only evidence inside the window `[t - H, t]` (including recorded misses) and drift affect the outcome (`esAt`); two streams that agree on `[t - H, t]` and on drift yield the same `ES`.
- Drift (`drift : Prop`) only pushes safety toward `fails`.

### Act grounds vs. witness grounds

Every tick carries a `Grounds` label: `act` (evidence about the act itself) or `witness` (evidence about the monitoring trail, such as a missed reading or a gap). Tracking grounds (`esAtG`) leaves the `ES` verdict completely unchanged. Grounds is `act` if and only if an act-labelled unrecovered excursion (`RbarAct`) fires or drift triggers; if an unrecovered excursion fires with neither act-labelled evidence nor drift, the outcome is `(fails, witness)`.

When turning a safety failure into a gate verdict, `capW` caps witness-only verdicts by taking their meet with `quarantine` (`V.meet v .quarantine`), while leaving act-grounded verdicts untouched:

- A failure grounded only in the witness (a gap or a conflict) is capped at `quarantine` — **never `deny`**.
- The cap never raises a verdict above its input.
- Act-grounded failures keep their full verdict (an act-grounded `deny` stays `deny`).
- Any witness-capped verdict whose input was at least `quarantine` is resumable.
- If every observation carries `act` grounds, every `fails` is act-grounded (recovering the untagged model as a special case).

**Checked by:**
- Three-valued safety, facet intersection, conflict, narrowing, and bar monotonicity: `Q1_facet_floor`, `Q1_joint_in_all_in`, `Q2_chain`, `Q2_worst_le`, `Q2_worst_greatest`, `Q2_one_locus_fails`, `F24_empty_undecided`, `Q3_more_evidence_more_decided`, `Q4_bar_monotone` in [`Composition/Safety.lean`](Composition/Safety.lean).
- Discrete-time recovery, evidence-only settlement, drift, and recovery-bound bar monotonicity: `Q4_delta_bar_monotone`, `Q5_judged_only_after_delta`, `Q5_young_excursion_not_fails`, `Q5_recovered_not_fails`, `Q5_unrecovered_fails`, `Q5_miss_is_nonrecovery`, `Q6_only_evidence_settles`, `Q6_miss_not_holds`, `Q7_drift_toward_fails`, `Q7_drift_fails` in [`Composition/Temporal.lean`](Composition/Temporal.lean).
- Grounds and witness cap: `G1_es_conservative`, `G2_act_grounds_iff`, `G3_witness_only_fails`, `G4_witness_cap_le_quarantine`, `G5_cap_never_raises`, `G6_act_untouched`, `G7_witness_cap_resumable`, `G8_all_act_eq_esAt_fails` in [`Composition/Temporal.lean`](Composition/Temporal.lean).

---

## 6. Revisions

Late or newly arriving evidence can revise an earlier verdict, subject to four rules (`admissible` and `revise`):

- **Tighten anytime.** Moving from `old` to any `new` with `old ≤ new` is always admissible.
- **Loosen only a resumable verdict.** Only `{stepUp, challenge, both, quarantine}` are resumable. Any verdict outside that set (`allow`, `audit`, `deny`) may only be revised upward.
- **`deny` is never loosened.** `deny` is not resumable and sits at the top of the lattice, so any admissible revision of `deny` is `deny`, and any attempt to log a looser verdict after `deny` is refused.
- **Append-only log.** Every accepted revision appends a new entry ahead of the existing history; earlier entries are never overwritten or deleted.

**Checked by:** `Q10_tighten_admissible`, `Q10_loosen_only_resumable`, `Q10_deny_not_resumable`, `Q10_deny_never_loosened`, `Q10_log_deny_stays`, `Q10_append_only` in [`Composition/Safety.lean`](Composition/Safety.lean).

---

## 7. One concrete calibration

[`Composition/Conformance.lean`](Composition/Conformance.lean) defines one concrete calibration `Θ` (evaluated at fixed consequence `κ = 0`):

- **Identity (`idV`):** `0` (AAL3) → `allow`, `1` (AAL2) → `allow`, `2` (AAL1) → `audit`, `≥ 3` → `quarantine`, `abs` (anonymous, or below the scope's proofing floor) → `deny`.
- **Supply chain, behavior, association, and `ρ` (`lvlV`):** `0` → `allow`, `1` → `audit`, `2` → `challenge`, `≥ 3` → `quarantine`, `abs` → `deny`.
- **Meeting term `μ` (`muV`):** `≤ 1` → `allow`, `2` → `challenge`, `3` → `both`, `≥ 4` → `deny`.

With behavior and association clean (`b = 0`, `x = 0`), `M = (join of inspectors) ∨ ρ(r) ∨ μ(m)` produces the 12-cell Identity × Supply Chain table:

| Identity \ Supply Chain | Verified (`0`) | Degraded (`1`) | Critical (`2`) |
|---|---|---|---|
| **AAL3** (`0`) | `allow` | `audit` | `challenge` |
| **AAL2** (`1`) | `allow` | `challenge` | `both` |
| **AAL1** (`2`) | `audit` | `both` | `deny` |
| **Anonymous** (`abs`) | `deny` | `deny` | `deny` |

Additional single-dimension and multi-dimension cases checked in [`Composition/Conformance.lean`](Composition/Conformance.lean):

| Inputs | Verdict | Why |
|---|---|---|
| AAL2 (`a = 1`) × past-perimeter supply chain (`s = 3`) | `deny` | `m = 4` → `μ(4) = deny` |
| AAL2 (`a = 1`) × degraded supply chain (`s = 1`) × minor behavior (`b = 1`) | `both` | `r = 2`, `m = 3` → `μ(3) = both` |
| AAL3 × degraded supply chain alone (`s = 1`) | `audit` | supply-chain inspector floor |
| AAL3 × major behavioral anomaly alone (`b = 2`) | `challenge` | behavioral inspector floor |
| AAL3 × non-attested association alone (`x = 2`) | `challenge` | association inspector floor |
| AAL3 × major behavior (`b = 2`) + non-attested association (`x = 2`) | `quarantine` | `r = 4`, `a = 0` (`m = 0`) → `ρ(4) = quarantine` |
| AAL1 (`a = 2`), all other dimensions clean | `audit` | identity inspector floor alone |
| Flagged association (`abs`), all other dimensions clean | `deny` | absorbing level |
| Critical behavior (`abs`), all other dimensions clean | `deny` | absorbing level |

In this concrete calibration, a single hop never yields a bare `stepUp`: the identity scale (`idV`) has no `stepUp` level, and when short authority meets present risk (`muV`), `stepUp` appears already joined with `challenge` as `both`. A bare `stepUp` enters as an upstream hop's verdict; [`Composition/Conformance.lean`](Composition/Conformance.lean) includes a worked chain example (`jfold`, per `P11_chain_*`) where an upstream `stepUp` hop alone stays `stepUp`, the AAL2 × degraded cell alone is `challenge`, and joining the two across a chain produces `both`. Identity is graded on how the session was authenticated (AAL, NIST SP 800-63B) above a proofing floor (IAL, 800-63A) — below the floor the principal is absent, identity's absorbing level; a step-up demand is rendered on the wire as an authentication-strength challenge (`acr` / `max_age`, RFC 9470).

Each row and example is checked directly by Lean's `decide` tactic. Because `Θ_admissible` proves that `Θ` satisfies all five shape rules (`Θ.Adm`), every general theorem over admissible calibrations (`P1`–`P12`, `P16`) applies to `Θ` automatically.

**Checked by:** `Θ_admissible`, `lvlV_mono`, `idV_mono`, `muV_mono`, and the `decide` examples in [`Composition/Conformance.lean`](Composition/Conformance.lean).

---

## 8. Time and the witness (TLA+)

[`tla/Q11Witness.tla`](tla/Q11Witness.tla) models the operational witness loop under asynchronous delivery:

- **Witness cadence.** A reading is owed at every multiple of `Cadence` up to horizon `MaxT`. At each due slot, the witness may emit an `IN` or `OUT` reading about the act, or skip it (representing a stopped or crashed witness).
- **Asynchronous delivery and watermark.** In-flight readings may be delivered late, out of order, or duplicated (counted once as a set). Any reading whose event time falls below `now - Lateness` is dropped rather than counted.
- **Failure detector.** Once `now >= slot + Timeout` with no counted reading for `slot`, the detector records a miss. Time cannot advance past an unrecorded overdue slot (no silent interval). Because the detector cannot distinguish a slow witness from a stopped one, it may mark a slot missed while its reading is still in flight (false suspicion).
- **Judgment and revision.** Every action re-judges the verdict (`holds`, `quarantine`, `deny`): matching [`Composition/Temporal.lean`](Composition/Temporal.lean), a counted act `OUT` excursion at slot `s` is recovered only by a counted `IN` reading `e` within the bounded recovery window `s < e <= s + Delta`. An excursion that remains unrecovered once `now >= s + Delta` yields `deny`; an open gap in the trail or a young act excursion yields `quarantine`; otherwise `holds`. Revisions follow the resumability rule (`quarantine` may loosen back to `holds`; `deny` never loosens) and append to `record`.

TLC checks two main configurations:
- [`tla/Q11Witness.cfg`](tla/Q11Witness.cfg): `MaxT = 8`, `Cadence = 2`, `Timeout = 1`, `Delta = 2`, `Lateness = 3`.
- [`tla/Q11Witness_strict.cfg`](tla/Q11Witness_strict.cfg): `MaxT = 9`, `Cadence = 3`, `Timeout = 2`, `Delta = 0`, `Lateness = 0`.

On both configurations, TLC verifies:
- **Invariants:** `TypeOK`, `NoSilentInterval` (every overdue slot is counted or recorded missed), `TimeAloneSettlesNothing` (leaving `holds` requires a recorded miss or counted `OUT` evidence), `DenyNeedsActEvidence` (`deny` requires counted `OUT` evidence about the act), and `NoSlowDeny` (a slow witness whose missed slots later arrive, with no `OUT` evidence, never ends in `deny`).
- **Action properties:** `DenySticks` (`deny` never loosens), `RecordAppends` (the record only grows and never rewrites earlier entries), and `RevisionsAdmissible` (every transition obeys the resumability rule).

### Why the `reach` configurations are expected to fail

[`tla/check.sh`](tla/check.sh) also runs five reachability configurations and requires TLC to exit with code `12` (invariant violated):

- [`tla/Q11Witness_reach_NoFalseSuspicion.cfg`](tla/Q11Witness_reach_NoFalseSuspicion.cfg) (`NoFalseSuspicion`) — confirms a slot can be marked missed while still in flight (slow ≠ stopped).
- [`tla/Q11Witness_reach_NoLateLoosening.cfg`](tla/Q11Witness_reach_NoLateLoosening.cfg) (`NoLateLoosening`) — confirms a `quarantine` from a recorded miss can be lifted back to `holds` when late evidence arrives before the watermark.
- [`tla/Q11Witness_reach_NoDeny.cfg`](tla/Q11Witness_reach_NoDeny.cfg) (`NoDeny`) — confirms unrecovered act `OUT` evidence actually reaches `deny`.
- [`tla/Q11Witness_reach_NoWitnessFail.cfg`](tla/Q11Witness_reach_NoWitnessFail.cfg) (`NoWitnessFail`) — confirms an unrecovered witness gap past `Timeout + Delta` stays in `quarantine`.
- [`tla/Q11Witness_reach_NoExcursionRecovery.cfg`](tla/Q11Witness_reach_NoExcursionRecovery.cfg) (`NoExcursionRecovery`, with `MaxT = 2`, `Cadence = 1`, `Timeout = 1`, `Delta = 2`, `Lateness = 0` so `Delta > Cadence`) — confirms a counted act `OUT` excursion that enters `quarantine` can recover via a counted `IN` reading within `(s, s + Delta]` and return the verdict to `holds`.

If any of these passed, it would mean the model could not reach that scenario and the corresponding safety invariant might hold vacuously.

**Scope of TLC checks:** TLC performs bounded model checking over the small finite parameter values in the `.cfg` files. It does not prove the properties for arbitrary `MaxT`, `Cadence`, `Timeout`, `Delta`, or `Lateness`.

---

## 9. What this does NOT prove

- **Model, not production code.** The Lean theorems prove properties of the formal model in [`Composition/`](Composition/), not of any deployed service or Python module. The companion kata in [`../kata/verdict-lattice-join/`](../kata/verdict-lattice-join/) mirrors this model in Python and runs conformance and property tests to check that its code agrees with the table and properties; tests increase confidence, but they are not a formal proof of the implementation.
- **Calibration values are choices.** The general theorems constrain only the *shape* of an admissible calibration (monotonicity, absorbing levels mapping to `deny`, zero evidence compounding nothing, bars never lowering as `κ` rises). Choosing whether a given cell is `audit` or `challenge` is a policy decision.
- **Fixed consequence in the conformance calibration.** The concrete calibration `Θ` in [`Composition/Conformance.lean`](Composition/Conformance.lean) ignores `κ`; consequence-indexed tables are covered by the general `∀` theorems, not exercised with varying `κ` in `Conformance.lean`.
- **Empirical source independence.** [`Composition/Sources.lean`](Composition/Sources.lean) proves that each named source in `Fin n` is counted once, not that two distinct sources are genuinely independent (for example, sharing an upstream issuer, scanner, or training data).
- **Unmodeled layers.** The Lean library joins already-produced trust and safety verdicts (`X1_*`) rather than defining a single function from three-valued `ES` to `V`; it does not formalize enforcement modes (such as observe/shadow versus enforce); and `drift` in [`Composition/Temporal.lean`](Composition/Temporal.lean) is an abstract proposition rather than a statistical detector.
- **Observation horizon vs. consequence.** Raising `κ` is proved bar-monotone on the *same* evidence (`P12_*`, `Q4_*`). If raising `κ` also lengthens the observation window `H`, the additional evidence can move an undecided act either way.
- **Fail-operational acts.** When holding an act in `quarantine` is itself harmful, choosing the act's safe state is a domain and policy decision outside this proof.
- **Finite TLA+ bounds.** The TLA+ checks hold for the configured finite values in [`tla/Q11Witness.cfg`](tla/Q11Witness.cfg) and [`tla/Q11Witness_strict.cfg`](tla/Q11Witness_strict.cfg), not for all parameter combinations.
- **Missing-evidence modes.** Absent evidence is encoded as level `0` in the model; the missing-evidence modes (strict / warn / lenient) are implemented and tested in the kata, not modelled.
- **No expiry, retraction, or revocation.** Evidence only accumulates in the model; expiry, retraction, and revocation over time are not modelled.
- **Hold-lifting authority and evidence.** Who may lift a hold, and on what fresher evidence, is not modelled (`admissible` allows any loosening of a resumable verdict).
- **Honest inspectors and single-inspector veto.** Inspectors are assumed honest: a compromised inspector or a spoofed source id is out of scope, and any one inspector can force `deny` (a veto, which is also an availability risk).
- **Witness outage after an act excursion.** A witness outage after an act-grounded excursion still ends in `deny` (the failure stays act-grounded).
- **Additive compounding term.** The compounding term adds levels across dimensions — a scalar, admitted only because it is joined upward and never lowers a verdict.

---

## 10. Theorem index

Theorem names keep stable labels, so not every number is used.

| Theorem | File | Kind | What it states |
|---|---|---|---|
| `P1_floor`, `Calib.P1` | [`Composition/Trust.lean`](Composition/Trust.lean) | `derived` | Combined decision `M` is at least as strict as every individual dimension's verdict (no compensation). |
| `P3_absorbing_deny`, `Calib.P3` | [`Composition/Trust.lean`](Composition/Trust.lean) | `derived` | Any dimension at its absorbing level forces `M = deny`. |
| `P4_monotone`, `Calib.P4` | [`Composition/Trust.lean`](Composition/Trust.lean) | `derived` | Weakening evidence in any dimension never loosens `M`. |
| `P9_source_once`, `P9_dup_same_decision` | [`Composition/Sources.lean`](Composition/Sources.lean) | `derived` | Repeating an already-delivered reading leaves `r` and the trust decision `Mr` unchanged. |
| `P10_absent_reading_no_compound` | [`Composition/Sources.lean`](Composition/Sources.lean) | `derived` | A step-`0` (absent) reading leaves `r` unchanged. |
| `P12_bar_monotone`, `Calib.P12` | [`Composition/Trust.lean`](Composition/Trust.lean) | `derived` | Raising consequence `κ` on the same evidence never loosens `M`. |
| `P16_r_set`, `P16_r_perm`, `P16_convergence`, `P16_perm`, `P16_more_readings_monotone` | [`Composition/Sources.lean`](Composition/Sources.lean) | `derived` | Late, reordered, or duplicated deliveries converge to the same `r` and `Mr`; adding readings never loosens `Mr`. |
| `Q1_facet_floor`, `Q1_joint_in_all_in` | [`Composition/Safety.lean`](Composition/Safety.lean) | `derived` | Any failing facet fails the joint safe region; the joint region holds only when every facet holds. |
| `Q3_more_evidence_more_decided` | [`Composition/Safety.lean`](Composition/Safety.lean) | `derived` | Narrowing a non-empty consistent state set preserves an already-decided `holds` or `fails`. |
| `Q4_bar_monotone` | [`Composition/Safety.lean`](Composition/Safety.lean) | `derived` | Tightening a facet's safe region as `κ` rises never yields a more favourable facet verdict on the same evidence. |
| `Q4_delta_bar_monotone` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `derived` | Shortening recovery bound `δ` as `κ` rises never yields a more favourable `esAt` on the same stream. |
| `Q5_young_excursion_not_fails`, `Q5_recovered_not_fails` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `derived` | Excursions younger than `δ` or recovered within `δ` do not fail. |
| `Q6_only_evidence_settles`, `Q6_miss_not_holds` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `derived` | `esAt` depends only on evidence in `[t - H, t]` and drift; a recorded miss at `t` never yields `holds`. |
| `Q7_drift_toward_fails` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `derived` | Drift only moves `esAt` toward `fails`. |
| `Q10_deny_never_loosened`, `Q10_log_deny_stays` | [`Composition/Safety.lean`](Composition/Safety.lean) | `derived` | `deny` is never loosened by an admissible revision, and a logged `deny` either stays `deny` or refuses the revision. |
| `G7_witness_cap_resumable`, `G8_all_act_eq_esAt_fails` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `derived` | Witness-capped verdicts at or above `quarantine` are resumable; when every observation is act-labelled, every `fails` is act-grounded. |
| `Θ_admissible` | [`Composition/Conformance.lean`](Composition/Conformance.lean) | `derived` | The concrete conformance calibration `Θ` satisfies all five admissibility shape rules (`Θ.Adm`). |
| `P2_compounding_upward` | [`Composition/Trust.lean`](Composition/Trust.lean) | `lattice fact` | Compounding only tightens: `M` is at least the inspector floor and at least `c`. |
| `P5_fold_set`, `P5_fold_perm`, `P5_fold_dup`, `P5_step_compose` | [`Composition/Verdict.lean`](Composition/Verdict.lean) | `lattice fact` | Verdict folding depends only on the set of verdicts: order-free, duplicate-safe, and incremental (`step` = `compose`). |
| `P5_dim_order_free` | [`Composition/Trust.lean`](Composition/Trust.lean) | `lattice fact` | Joining dimension verdicts gives the same floor in any dimension order. |
| `P6_chain_image`, `P6_nat_image`, `P6_no_scalar_embedding` | [`Composition/Scalar.lean`](Composition/Scalar.lean) | `lattice fact` | No monotone map from a totally ordered score can reach both `stepUp` and `challenge`, and `V` cannot embed order-preservingly into `Nat`. |
| `P7_le_iff_join`, `P7_absorb`, `P7_distrib`, `P7_distrib_dual`, `P7_stepUp_challenge_incomparable`, `P7_stepUp_join_challenge` | [`Composition/Verdict.lean`](Composition/Verdict.lean) | `lattice fact` | `V` is a distributive lattice in which `stepUp` and `challenge` are incomparable and join to `both`. |
| `P8_facet_dim_commute` | [`Composition/Verdict.lean`](Composition/Verdict.lean) | `lattice fact` | Joining two sub-verdicts per item then folding equals folding each sub-verdict first and joining. |
| `P8_facets_commute` | [`Composition/Trust.lean`](Composition/Trust.lean) | `lattice fact` | Specialization of `P8_facet_dim_commute` to the four trust dimensions. |
| `P11_chain_floor`, `P11_chain_least` | [`Composition/Verdict.lean`](Composition/Verdict.lean) | `lattice fact` | A chain's verdict is the least bound covering every hop in the chain. |
| `Q2_chain`, `Q2_worst_le`, `Q2_worst_greatest`, `Q2_one_locus_fails` | [`Composition/Safety.lean`](Composition/Safety.lean) | `lattice fact` | `ES` is ordered `fails < undecided < holds`, and combining loci takes the worst (one failing locus fails the whole). |
| `G4_witness_cap_le_quarantine`, `G5_cap_never_raises` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `lattice fact` | Witness-capped verdicts are at most `quarantine` (never `deny`), and the cap never raises a verdict above its input. |
| `X1_trust_safety_join`, `X1_least_and_absorbing`, `X1_deny_absorbs` | [`Composition/Trust.lean`](Composition/Trust.lean) | `lattice fact` | Trust × Safety is the least verdict above both sides, and `deny` on either side yields `deny`. |
| `P10_absent_no_compound` | [`Composition/Trust.lean`](Composition/Trust.lean) | `by definition` | All-absent evidence (level `0` everywhere) produces `c = allow` (projection of `Adm.a5`). |
| `P12_dim_bar_monotone` | [`Composition/Trust.lean`](Composition/Trust.lean) | `by definition` | Raising consequence `κ` on the same evidence never lowers a dimension's bar (projection of `Adm.a4`). |
| `F24_empty_undecided` | [`Composition/Safety.lean`](Composition/Safety.lean) | `by definition` | Contradictory evidence (empty state set) evaluates to `undecided`, never `holds` or `fails` (`rfl`). |
| `Q5_judged_only_after_delta`, `Q5_unrecovered_fails`, `Q5_miss_is_nonrecovery` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `by definition` | `Rbar` requires `τ + δ ≤ t`, triggers `esAt = fails`, and `.missed ≠ .inn` (direct from `Rbar`, `esAt`, and `Obs`). |
| `Q7_drift_fails` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `by definition` | Active drift forces `esAt = fails` (direct from `esAt`). |
| `Q10_tighten_admissible`, `Q10_loosen_only_resumable`, `Q10_deny_not_resumable`, `Q10_append_only` | [`Composition/Safety.lean`](Composition/Safety.lean) | `by definition` | Tightening is admissible, loosening requires resumability, `deny` is not resumable, and `revise` prepends without rewriting (direct from `admissible`, `resumable`, and `revise`). |
| `G1_es_conservative`, `G2_act_grounds_iff`, `G3_witness_only_fails`, `G6_act_untouched` | [`Composition/Temporal.lean`](Composition/Temporal.lean) | `by definition` | Grounds tagging leaves `ES` unchanged, tags `.act` iff `RbarAct ∨ drift`, tags witness-only failures `(fails, witness)`, and leaves act-grounded verdicts uncapped (direct from `esAtG` and `capW`). |
| `I2_no_cross_dimension` | [`Composition/Trust.lean`](Composition/Trust.lean) | `by definition` | Each dimension's slot depends only on its own raw evidence (restatement of `Instruments.ev`'s type). |
