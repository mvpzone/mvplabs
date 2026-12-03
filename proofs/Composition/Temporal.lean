import Composition.Safety
/-! # Discrete time: (R̄), missed readings (A8), drift — Q4(δ) · Q5 · Q6 · Q7

Time is `Nat`. A reading stream is TOTAL (`Nat → Obs`): there is no silent interval — each expected
reading arrives or its miss is recorded as `Obs.missed` (A8). A miss is evidence about the witness. -/
set_option linter.deprecated false

namespace Composition

inductive Obs | inn | out | grey | missed deriving DecidableEq, Repr
abbrev Stream := Nat → Obs

/-- (R̄) at time `t`, window `H`, recovery bound `δ`: an excursion `out` at `τ` in the window, judged only
once `τ ≤ t − δ`, with no `in` anywhere in `(τ, τ+δ]` (a recorded miss is not an `in`). -/
def Rbar (H δ t : Nat) (o : Stream) : Prop :=
  ∃ τ, t ≤ τ + H ∧ τ + δ ≤ t ∧ o τ = .out ∧ ∀ τ', τ < τ' → τ' ≤ τ + δ → o τ' ≠ .inn

open Classical in
/-- ES at `t`: fails iff (R̄) or drift; holds iff not fails and the present is `in`; else undecided. -/
noncomputable def esAt (H δ t : Nat) (drift : Prop) (o : Stream) : ES :=
  if Rbar H δ t o ∨ drift then .fails else if o t = .inn then .holds else .undecided

theorem ES.fails_le (x : ES) : ES.fails ≤ x := by cases x <;> decide
theorem ES.le_refl' (x : ES) : x ≤ x := by cases x <;> decide

/-- Q5: (R̄) is judged only for `τ ≤ t − δ` — a failure witness is an excursion at least `δ` old. -/
theorem Q5_judged_only_after_delta {H δ t : Nat} {o : Stream} (h : Rbar H δ t o) :
    ∃ τ, τ + δ ≤ t ∧ o τ = .out := by
  obtain ⟨τ, -, h2, h3, -⟩ := h; exact ⟨τ, h2, h3⟩

/-- Q5: an open excursion younger than `δ` is never a failure — (R̄) does not fire. -/
theorem Q5_young_excursion_not_fails {H δ t : Nat} {o : Stream}
    (h : ∀ τ, t ≤ τ + H → o τ = .out → t < τ + δ) : ¬ Rbar H δ t o := by
  rintro ⟨τ, h1, h2, h3, -⟩
  have := h τ h1 h3; omega

/-- Q5: an excursion that returns within `δ` is never a failure. -/
theorem Q5_recovered_not_fails {H δ t : Nat} {o : Stream}
    (h : ∀ τ, t ≤ τ + H → τ + δ ≤ t → o τ = .out → ∃ τ', τ < τ' ∧ τ' ≤ τ + δ ∧ o τ' = .inn) :
    ¬ Rbar H δ t o := by
  rintro ⟨τ, h1, h2, h3, h4⟩
  obtain ⟨τ', a, b, c⟩ := h τ h1 h2 h3
  exact h4 τ' a b c

/-- Q5: an excursion older than `δ` with evidence of non-recovery (no `in` in `(τ, τ+δ]`) fails. -/
theorem Q5_unrecovered_fails {H δ t : Nat} {o : Stream} (drift : Prop) {τ : Nat}
    (h1 : t ≤ τ + H) (h2 : τ + δ ≤ t) (h3 : o τ = .out)
    (h4 : ∀ τ', τ < τ' → τ' ≤ τ + δ → o τ' ≠ .inn) : esAt H δ t drift o = .fails := by
  unfold esAt
  rw [if_pos (Or.inl ⟨τ, h1, h2, h3, h4⟩)]

/-- Q5 / A8: a recorded miss is evidence of non-recovery (it is not an `in`) -/
theorem Q5_miss_is_nonrecovery {o : Stream} {τ : Nat} (h : o τ = .missed) : o τ ≠ .inn := by
  rw [h]; intro e; cases e

/-- Q4 (δ monotone toward strict): a smaller recovery bound `δ' ≤ δ` (higher κ) fails whenever the
larger one does. -/
theorem Rbar_mono_delta {H δ δ' t : Nat} {o : Stream} (hd : δ' ≤ δ) (h : Rbar H δ t o) :
    Rbar H δ' t o := by
  obtain ⟨τ, h1, h2, h3, h4⟩ := h
  exact ⟨τ, h1, by omega, h3, fun τ' a b => h4 τ' a (by omega)⟩

/-- Q4: on the same evidence, a smaller `δ` (higher κ) never gives a more favourable ES. -/
theorem Q4_delta_bar_monotone {H δ δ' t : Nat} (drift : Prop) (o : Stream) (hd : δ' ≤ δ) :
    esAt H δ' t drift o ≤ esAt H δ t drift o := by
  unfold esAt
  by_cases h' : Rbar H δ' t o ∨ drift
  · rw [if_pos h']; exact ES.fails_le _
  · have h : ¬ (Rbar H δ t o ∨ drift) := fun hh => h' (hh.imp (Rbar_mono_delta hd) id)
    rw [if_neg h', if_neg h]; exact ES.le_refl' _

/-- Q6: only evidence settles ES — two streams that agree on the window `[t−H, t]` (recorded misses
included) give the same ES; nothing outside the evidence, and no clock, enters. -/
theorem Q6_only_evidence_settles {H δ t : Nat} {drift drift' : Prop} {o o' : Stream}
    (hagree : ∀ τ, t ≤ τ + H → τ ≤ t → o τ = o' τ) (hd : drift ↔ drift') :
    esAt H δ t drift o = esAt H δ t drift' o' := by
  have hR : Rbar H δ t o ↔ Rbar H δ t o' := by
    constructor
    · rintro ⟨τ, h1, h2, h3, h4⟩
      exact ⟨τ, h1, h2, (hagree τ h1 (by omega)) ▸ h3, fun τ' a b => by
        rw [← hagree τ' (by omega) (by omega)]; exact h4 τ' a b⟩
    · rintro ⟨τ, h1, h2, h3, h4⟩
      exact ⟨τ, h1, h2, (hagree τ h1 (by omega)).symm ▸ h3, fun τ' a b => by
        rw [hagree τ' (by omega) (by omega)]; exact h4 τ' a b⟩
  unfold esAt
  have e1 : (Rbar H δ t o ∨ drift) ↔ (Rbar H δ t o' ∨ drift') := or_congr hR hd
  rw [hagree t (by omega) (Nat.le_refl _)]
  by_cases hh : Rbar H δ t o' ∨ drift'
  · rw [if_pos hh, if_pos (e1.2 hh)]
  · rw [if_neg hh, if_neg (fun x => hh (e1.1 x))]

/-- Q6: a recorded miss at the present is never read as safe — absence is not `holds`. -/
theorem Q6_miss_not_holds {H δ t : Nat} (drift : Prop) {o : Stream} (h : o t = .missed) :
    esAt H δ t drift o ≠ .holds := by
  unfold esAt
  by_cases hh : Rbar H δ t o ∨ drift
  · rw [if_pos hh]; intro e; cases e
  · rw [if_neg hh, if_neg (by rw [h]; intro e; cases e)]; intro e; cases e

/-- Q7: drift only moves ES toward fails — more drift never raises ES, and drift forces `fails`. -/
theorem Q7_drift_toward_fails {H δ t : Nat} {d d' : Prop} (o : Stream) (h : d → d') :
    esAt H δ t d' o ≤ esAt H δ t d o := by
  unfold esAt
  by_cases h' : Rbar H δ t o ∨ d'
  · rw [if_pos h']; exact ES.fails_le _
  · have h2 : ¬ (Rbar H δ t o ∨ d) := fun hh => h' (hh.imp id h)
    rw [if_neg h', if_neg h2]; exact ES.le_refl' _

theorem Q7_drift_fails {H δ t : Nat} {d : Prop} (o : Stream) (h : d) : esAt H δ t d o = .fails := by
  unfold esAt; rw [if_pos (Or.inr h)]

/-! ## Grounds extension

The rule modelled: "A failure grounded only in the witness — a gap or a conflict,
no evidence against the act — is a Quarantine, resumable after review, never a Deny." and
"A reading that was due and did not come is evidence about the witness: the miss is recorded,
a gap in the trail, a Resilience excursion with its own recovery bound."

Design: `es_at` returns `(ES, grounds: ACT | WITNESS)`; composition caps a WITNESS-only FAILS
at QUARANTINE. The theorems below prove this property of the design. -/

/-- Every observation is labelled as either act-evidence or witness-evidence. -/
inductive Grounds | act | witness deriving DecidableEq, Repr

/-- (R̄) restricted to excursions whose start-time is labelled `.act` by the grounds function `g`.
A due-miss (`out` on the Resilience stream from the witness) carries `.witness`; act evidence
carries `.act`. -/
def RbarAct (H δ t : Nat) (o : Stream) (g : Nat → Grounds) : Prop :=
  ∃ τ, t ≤ τ + H ∧ τ + δ ≤ t ∧ o τ = .out ∧ g τ = .act ∧
       ∀ τ', τ < τ' → τ' ≤ τ + δ → o τ' ≠ .inn

open Classical in
/-- ES-with-grounds at `t`: ES component is exactly `esAt`; grounds is `.act` iff
the excursion that fires (R̄) is act-labelled, or drift triggered (drift is act-grounded:
the disposition itself worsening is always about the act, not the witness). -/
noncomputable def esAtG (H δ t : Nat) (drift : Prop) (o : Stream) (g : Nat → Grounds) :
    ES × Grounds :=
  (esAt H δ t drift o,
   if RbarAct H δ t o g ∨ drift then .act else .witness)

/-- Cap a verdict by grounds: witness-only evidence caps at quarantine (resumable after review);
act-grounded failures are uncapped. When `v` is incomparable with `.quarantine` (i.e. `stepUp`,
`challenge`), `V.meet v .quarantine` resolves to `v` (both have rank < 4, so `v ≤ quarantine`)
and the cap leaves them untouched — the meet is defined to be `audit` only for the
incomparable pair `{stepUp, challenge}` itself, never for either against `quarantine`. -/
def capW (gr : Grounds) (v : V) : V :=
  match gr with
  | .witness => V.meet v .quarantine
  | .act     => v

/-! ### G-theorems: grounds tagging is a pure extension (G1–G8) -/

/-- G1: the grounds tag is a pure extension — the ES component is unchanged. -/
theorem G1_es_conservative (H δ t : Nat) (drift : Prop) (o : Stream) (g : Nat → Grounds) :
    (esAtG H δ t drift o g).1 = esAt H δ t drift o := rfl

/-- G2: grounds is `.act` iff the act-restricted (R̄) fires or drift holds. -/
theorem G2_act_grounds_iff (H δ t : Nat) (drift : Prop) (o : Stream) (g : Nat → Grounds) :
    (esAtG H δ t drift o g).2 = .act ↔ (RbarAct H δ t o g ∨ drift) := by
  simp only [esAtG]
  by_cases h : RbarAct H δ t o g ∨ drift
  · rw [if_pos h]; exact ⟨fun _ => h, fun _ => rfl⟩
  · rw [if_neg h]; exact ⟨fun e => absurd e (by decide), fun hh => absurd hh h⟩

/-- G3: (R̄) fires but no act-labelled excursion exists and no drift → result is `(fails, witness)`.
Doctrine: a witness-only failure is Quarantine, never Deny. -/
theorem G3_witness_only_fails (H δ t : Nat) (drift : Prop) (o : Stream) (g : Nat → Grounds)
    (hR : Rbar H δ t o) (hna : ¬ RbarAct H δ t o g) (hnd : ¬ drift) :
    esAtG H δ t drift o g = (.fails, .witness) := by
  simp only [esAtG, esAt]
  rw [if_pos (Or.inl hR)]
  simp only [Prod.mk.injEq, true_and]
  rw [if_neg (fun h => h.elim hna hnd)]

/-- G4: a witness-capped verdict is at most `.quarantine` — never a Deny. -/
theorem G4_witness_cap_le_quarantine (v : V) : capW .witness v ≤ .quarantine := by
  cases v <;> decide

/-- G5: the cap only tightens toward resumable, never raises past `v`. -/
theorem G5_cap_never_raises (gr : Grounds) (v : V) : capW gr v ≤ v := by
  cases gr with
  | act     => exact V.le_refl v
  | witness => cases v <;> decide

/-- G6: act-grounded failures keep their full verdict (a Deny on evidence stays a Deny). -/
theorem G6_act_untouched (v : V) : capW .act v = v := rfl

/-- G7: a witness-capped verdict, when the input was at least `.quarantine`, is resumable.
(`resumable` from Safety.lean: `{stepUp, challenge, both, quarantine}` are resumable.) -/
theorem G7_witness_cap_resumable (v : V) (h : V.quarantine ≤ v) :
    resumable (capW .witness v) = true := by
  cases v <;> (first | (exfalso; revert h; decide) | (revert h; decide))

/-- G8: when every observation carries act-evidence, a FAILS is always act-grounded —
the old all-act model is the special case of the grounds extension. -/
theorem G8_all_act_eq_esAt_fails (H δ t : Nat) (drift : Prop) (o : Stream) (g : Nat → Grounds)
    (hall : ∀ τ, g τ = .act) :
    (esAtG H δ t drift o g).2 = .act ∨ (esAtG H δ t drift o g).1 ≠ .fails := by
  simp only [esAtG, esAt]
  by_cases hd : Rbar H δ t o ∨ drift
  · -- ES = fails; show grounds = .act
    rw [if_pos hd]
    left
    -- Need RbarAct ∨ drift
    rcases hd with ⟨τ, h1, h2, h3, h4⟩ | hdr
    · rw [if_pos (Or.inl ⟨τ, h1, h2, h3, hall τ, h4⟩)]
    · rw [if_pos (Or.inr hdr)]
  · -- ES ≠ fails
    rw [if_neg hd]
    right
    by_cases hot : o t = .inn
    · rw [if_pos hot]; intro e; cases e
    · rw [if_neg hot]; intro e; cases e

end Composition
