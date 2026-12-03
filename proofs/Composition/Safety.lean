import Composition.Verdict
/-! # Effective Safety — three-valued ES, facets over possible states, loci, revision -/
namespace Composition

/-- `fails < undecided < holds`. -/
inductive ES | fails | undecided | holds deriving DecidableEq, Repr

namespace ES
def rank : ES → Nat | fails => 0 | undecided => 1 | holds => 2
instance : LE ES := ⟨fun x y => x.rank ≤ y.rank⟩
instance (x y : ES) : Decidable (x ≤ y) := inferInstanceAs (Decidable (x.rank ≤ y.rank))
/-- The worst of two. -/
def meet (x y : ES) : ES := if x ≤ y then x else y
end ES

/-- The worst over loci (`holds` when there are none). -/
def wfold : List ES → ES
  | [] => ES.holds
  | x :: l => x.meet (wfold l)

/-- Q2: the chain order `fails < undecided < holds`. -/
theorem Q2_chain : ES.fails ≤ ES.undecided ∧ ES.undecided ≤ ES.holds ∧
    ¬ ES.undecided ≤ ES.fails ∧ ¬ ES.holds ≤ ES.undecided := by decide

private theorem meet_le_left (x y : ES) : x.meet y ≤ x := by cases x <;> cases y <;> decide
private theorem meet_le_right (x y : ES) : x.meet y ≤ y := by cases x <;> cases y <;> decide
private theorem le_meet (x y z : ES) : z ≤ x → z ≤ y → z ≤ x.meet y := by
  cases x <;> cases y <;> cases z <;> decide

/-- Q2: worst over loci — ES at the worst locus is below ES at every locus. -/
theorem Q2_worst_le {x : ES} : ∀ {l : List ES}, x ∈ l → wfold l ≤ x
  | _ :: _, .head _ => meet_le_left _ _
  | _ :: l, .tail _ h => by
    have := Q2_worst_le h
    exact (show ∀ a b c : ES, b ≤ c → a.meet b ≤ c by
      intro a b c; cases a <;> cases b <;> cases c <;> decide) _ _ _ this
/-- Q2: ... and it is the greatest such bound (no averaging, every locus counts). -/
theorem Q2_worst_greatest {z : ES} : ∀ {l : List ES}, (∀ x, x ∈ l → z ≤ x) → z ≤ wfold l
  | [], _ => by cases z <;> decide
  | y :: l, h => le_meet _ _ _ (h y (.head _)) (Q2_worst_greatest fun x hx => h x (.tail _ hx))
/-- Q2: one failing locus fails the whole. -/
theorem Q2_one_locus_fails {l : List ES} (h : ES.fails ∈ l) : wfold l = ES.fails := by
  have := Q2_worst_le h
  cases hw : wfold l <;> simp_all <;> revert this <;> decide

/-! ## Facets over a finite state type -/

section Facets
variable {σ : Type}

/-- A facet's present judgement: `U` the possible states (the evidence), `R` the safe region.
`holds` = in (`U ≠ ∅ ∧ U ⊆ R`), `fails` = out (`U ≠ ∅ ∧ U ∩ R = ∅`), else `undecided`; `U = ∅` is undecided. -/
def facet (U : List σ) (R : σ → Bool) : ES :=
  if U.isEmpty then .undecided
  else if U.all R then .holds
  else if U.all (fun s => !R s) then .fails
  else .undecided

/-- Empty `U` (evidence in conflict) is undecided — never in, never out. -/
theorem F24_empty_undecided (R : σ → Bool) : facet [] R = ES.undecided := rfl

theorem facet_holds_iff (U : List σ) (R : σ → Bool) :
    facet U R = .holds ↔ U ≠ [] ∧ ∀ s ∈ U, R s = true := by
  cases U with
  | nil => simp [facet]
  | cons a t =>
    by_cases h : (a :: t).all R = true
    · simp [facet, h]; simpa using h
    · have : ¬ ∀ s ∈ a :: t, R s = true := by simpa using h
      by_cases h2 : (a :: t).all (fun s => !R s) = true <;> simp [facet, h, h2] <;> simpa using this

theorem facet_fails_iff (U : List σ) (R : σ → Bool) :
    facet U R = .fails ↔ U ≠ [] ∧ ∀ s ∈ U, R s = false := by
  cases U with
  | nil => simp [facet]
  | cons a t =>
    by_cases h : (a :: t).all R = true
    · have h' : ∀ s ∈ a :: t, R s = true := by simpa using h
      have hh : facet (a :: t) R = .holds := (facet_holds_iff _ _).2 ⟨by simp, h'⟩
      rw [hh]
      constructor
      · intro e; cases e
      · intro ⟨_, hf⟩
        have := hf a (by simp); have := h' a (by simp); simp_all
    · by_cases h2 : (a :: t).all (fun s => !R s) = true
      · simp [facet, h, h2]; simpa using h2
      · have : ¬ ∀ s ∈ a :: t, R s = false := by simpa using h2
        simp [facet, h, h2]; simpa using this

/-- The joint safe region `⋂ᵢ Rᵢ`. -/
def joint (Rs : List (σ → Bool)) : σ → Bool := fun s => Rs.all fun R => R s

/-- Q1: the facet floor — any facet decided out makes the joint out. -/
theorem Q1_facet_floor {U : List σ} {Rs : List (σ → Bool)} {R : σ → Bool} (hR : R ∈ Rs)
    (h : facet U R = .fails) : facet U (joint Rs) = .fails := by
  rw [facet_fails_iff] at *
  refine ⟨h.1, fun s hs => ?_⟩
  have := h.2 s hs
  cases hj : joint Rs s
  · rfl
  · have := (List.all_eq_true.1 hj) R hR; simp_all

/-- Q1: the joint is in only if every facet is in (no facet's strength redeems another's failure). -/
theorem Q1_joint_in_all_in {U : List σ} {Rs : List (σ → Bool)} {R : σ → Bool} (hR : R ∈ Rs)
    (h : facet U (joint Rs) = .holds) : facet U R = .holds := by
  rw [facet_holds_iff] at *
  exact ⟨h.1, fun s hs => (List.all_eq_true.1 (h.2 s hs)) R hR⟩

/-- Q3: at a fixed window, more evidence (`U' ⊆ U`, `U' ≠ ∅`) only makes a facet more decided:
in/out stay put (so undecided can only become in/out). -/
theorem Q3_more_evidence_more_decided {U U' : List σ} (R : σ → Bool) (hsub : ∀ s, s ∈ U' → s ∈ U)
    (hne : U' ≠ []) (hd : facet U R ≠ .undecided) : facet U' R = facet U R := by
  cases h : facet U R with
  | undecided => exact absurd h hd
  | holds =>
    rw [facet_holds_iff] at h ⊢; exact ⟨hne, fun s hs => h.2 s (hsub s hs)⟩
  | fails =>
    rw [facet_fails_iff] at h ⊢; exact ⟨hne, fun s hs => h.2 s (hsub s hs)⟩

/-- Q4 (A4): raising κ never lowers the bar — on the SAME evidence `U`, a stricter region
(`R κ' ⊆ R κ` for `κ ≤ κ'`) never gives a more favourable facet verdict. -/
theorem Q4_bar_monotone {U : List σ} (R : Nat → σ → Bool)
    (A4 : ∀ κ κ' s, κ ≤ κ' → R κ' s = true → R κ s = true) {κ κ' : Nat} (hk : κ ≤ κ') :
    facet U (R κ') ≤ facet U (R κ) := by
  cases h : facet U (R κ') with
  | fails => show (0 : Nat) ≤ _; exact Nat.zero_le _
  | holds =>
    have h' := (facet_holds_iff _ _).1 h
    rw [(facet_holds_iff _ _).2 ⟨h'.1, fun s hs => A4 κ κ' s hk (h'.2 s hs)⟩]; exact Nat.le_refl _
  | undecided =>
    cases h2 : facet U (R κ) with
    | fails =>
      have h2' := (facet_fails_iff _ _).1 h2
      have : facet U (R κ') = .fails := (facet_fails_iff _ _).2 ⟨h2'.1, fun s hs => by
        cases hh : R κ' s
        · rfl
        · have := A4 κ κ' s hk hh; simp_all⟩
      rw [h] at this; cases this
    | undecided => exact Nat.le_refl _
    | holds => show (1 : Nat) ≤ 2; decide

end Facets

/-! ## Q10 — late evidence: tighten anything, loosen only a resumable verdict, never Deny -/

/-- Resumable = `{stepUp, challenge, both, quarantine}`. -/
def resumable : V → Bool
  | .stepUp | .challenge | .both | .quarantine => true
  | _ => false

/-- A revision `old → new` is admissible iff `new ≥ old`, or `old` is resumable. -/
def admissible (old new : V) : Prop := old ≤ new ∨ resumable old = true

instance (old new : V) : Decidable (admissible old new) := by unfold admissible; infer_instance

/-- The decision log (newest first); a revision is a NEW entry, never a rewrite. -/
def revise : List V → V → Option (List V)
  | [], v => some [v]
  | cur :: rest, v => if admissible cur v then some (v :: cur :: rest) else none

/-- Q10: tightening is always admissible. -/
theorem Q10_tighten_admissible {old new : V} (h : old ≤ new) : admissible old new := Or.inl h
/-- Q10: a verdict that is not resumable may only be revised upward. -/
theorem Q10_loosen_only_resumable {old new : V} (h : admissible old new) (hn : ¬ old ≤ new) :
    resumable old = true := h.resolve_left hn
/-- Q10: `deny` is not resumable. -/
theorem Q10_deny_not_resumable : resumable V.deny = false := rfl
/-- Q10: `deny` is never revised downward — an admissible revision of `deny` is `deny`. -/
theorem Q10_deny_never_loosened {new : V} (h : admissible V.deny new) : new = V.deny := by
  rcases h with h | h
  · exact V.top_le_eq _ h
  · exact absurd h (by decide)
/-- Q10: a revision of a logged `deny` either stays `deny` or is refused. -/
theorem Q10_log_deny_stays {rest : List V} {new : V} {l : List V}
    (h : revise (V.deny :: rest) new = some l) : new = V.deny := by
  simp only [revise] at h
  split at h
  · rename_i hh; exact Q10_deny_never_loosened hh
  · cases h
/-- Q10: revisions append — the old log is kept intact beneath the new entry. -/
theorem Q10_append_only {cur : V} {rest : List V} {new : V} {l : List V}
    (h : revise (cur :: rest) new = some l) : l = new :: cur :: rest := by
  simp only [revise] at h
  split at h
  · cases h; rfl
  · cases h

end Composition
