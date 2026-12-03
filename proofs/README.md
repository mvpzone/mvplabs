# Verdict Composition Proofs

This directory contains a machine-checked Lean 4 library (core Lean only, no Mathlib) and a TLA+ model for composing trust and safety verdicts on a graded partial order rather than a single numeric score. The Lean theorems prove structural properties — floor preservation, absorbing levels, upward-only compounding, order-free and duplicate-safe aggregation, witness-only capping, and append-only revision rules — for every calibration that meets the shape constraints, and verify one concrete calibration table by `decide`. The TLA+ specification models asynchronous witness delivery, a failure detector that may suspect falsely, and late-evidence revisions under finite bounds.

Read [FORMALIZATION.md](FORMALIZATION.md) for the same model in prose: its rules, its guarantees, and its limits, each section followed by the theorems that check it.

## Build and verify (Lean 4)

1. Install Lean via `elan` (the exact toolchain is pinned in [`lean-toolchain`](lean-toolchain)):

   ```sh
   curl https://elan.lean-lang.org/elan-init.sh -sSf | sh
   ```

2. Build the library (no external dependencies):

   ```sh
   lake build
   ```

   Expect `Build completed successfully`.

3. Verify that no proof relies on `sorry`, `admit`, `axiom`, `native_decide`, or `implemented_by` (the command should produce no output):

   ```sh
   grep -rnE '\b(sorry|admit|axiom|native_decide|implemented_by)\b' Composition.lean Composition/
   ```

## Model-check (TLA+)

Requires Java and `tla2tools.jar` (set `TLA2TOOLS` if the jar is not at `$HOME/.local/share/tla/tla2tools.jar`):

```sh
TLA2TOOLS=/path/to/tla2tools.jar sh tla/check.sh
```

The script runs TLC against two main configurations (`Q11Witness.cfg` and `Q11Witness_strict.cfg`, expected to pass with exit code `0`) and five reachability configurations (`Q11Witness_reach_*.cfg`, expected to violate their negated invariants with exit code `12`, showing the tested scenarios are reachable).

## Files

| Path | Contents |
|---|---|
| [`Composition.lean`](Composition.lean) | Library root importing all modules |
| [`Composition/Verdict.lean`](Composition/Verdict.lean) | Seven-element verdict lattice `V`, diamond order, distributivity (`P7_*`), order-free fold (`P5_*`), sub-verdict commutation (`P8_*`), chain floor (`P11_*`) |
| [`Composition/Scalar.lean`](Composition/Scalar.lean) | Impossibility of producing both `stepUp` and `challenge` from any single totally ordered scalar score (`P6_*`) |
| [`Composition/Trust.lean`](Composition/Trust.lean) | Four trust dimensions, admissibility rules, floor and compounding theorems (`P1_*`–`P4_*`, `P5_*`, `P8_*`, `P10_*`, `P12_*`), Trust × Safety join (`X1_*`), no cross-dimension routing (`I2_*`) |
| [`Composition/Sources.lean`](Composition/Sources.lean) | Counting each source once across late, reordered, and duplicated deliveries (`P9_*`, `P10_*`, `P16_*`) |
| [`Composition/Safety.lean`](Composition/Safety.lean) | Three-valued safety `ES`, facet intersection (`Q1_*`), worst-over-loci (`Q2_*`), evidence narrowing (`Q3_*`), consequence bar monotonicity (`Q4_*`), conflict handling (`F24_empty_undecided`), append-only revisions (`Q10_*`) |
| [`Composition/Temporal.lean`](Composition/Temporal.lean) | Discrete-time excursion recovery (`Q4_*`, `Q5_*`), evidence-only settlement (`Q6_*`), drift (`Q7_*`), act vs. witness grounds and quarantine cap (`G1_*`–`G8_*`) |
| [`Composition/Conformance.lean`](Composition/Conformance.lean) | One concrete admissible calibration (`Θ_admissible`) and its conformance table checked by `decide` |
| [`tla/`](tla/) | `Q11Witness.tla`, TLC configurations (`.cfg`), and `check.sh` for asynchronous witness delivery, failure detection, and late-evidence revisions |

## Companion kata

The Python kata in [`../kata/verdict-lattice-join/`](../kata/verdict-lattice-join/) mirrors this model in runnable code. Its test suite checks that the implementation agrees with the conformance table and structural properties; see [FORMALIZATION.md §9](FORMALIZATION.md#9-what-this-does-not-prove) on the boundary between model proofs and code tests.
