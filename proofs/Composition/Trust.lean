import Composition.Verdict
/-! # Effective Trust — `M = ⋁ₖ Vₖ ∨ c` over an arbitrary admissible calibration

Dimensions I·S·B·A; each evidence position is a level (0 = best) or the dimension's absorbing level.
Every theorem is ∀ calibration satisfying admissibility. -/
namespace Composition

inductive Dim | I | S | B | A deriving DecidableEq, Repr
def Dim.all : List Dim := [.I, .S, .B, .A]
theorem Dim.mem_all (d : Dim) : d ∈ Dim.all := by cases d <;> simp [Dim.all]

/-- Evidence position in one dimension: a level (0 best, larger = weaker) or the absorbing level. -/
inductive Pos | lvl (n : Nat) | abs deriving DecidableEq, Repr

/-- Evidence order: levels by `≤`; the absorbing level is the top. -/
def Pos.Le : Pos → Pos → Prop
  | _, .abs => True
  | .lvl n, .lvl m => n ≤ m
  | .abs, .lvl _ => False
instance : LE Pos := ⟨Pos.Le⟩
def Pos.step : Pos → Nat | .lvl n => n | .abs => 0

abbrev Ev := Dim → Pos
def Ev.Le (e e' : Ev) : Prop := ∀ d, e d ≤ e' d
def NoAbs (e : Ev) : Prop := ∀ d, e d ≠ Pos.abs

theorem Pos.step_mono {p q : Pos} (h : p ≤ q) (hq : q ≠ .abs) : p.step ≤ q.step := by
  cases p <;> cases q <;> first | exact absurd rfl hq | exact h | exact h.elim

/-- The decision `M = (⋁ₖ Vₖ) ∨ c`, for an arbitrary per-dimension table `Vk` and compounding `c`. -/
def floorV (Vk : Dim → Nat → Pos → V) (κ : Nat) (e : Ev) : V :=
  jfold (Dim.all.map fun d => Vk d κ (e d))
def Mabs (Vk : Dim → Nat → Pos → V) (c : Nat → Ev → V) (κ : Nat) (e : Ev) : V :=
  floorV Vk κ e ⊔ c κ e

/-- Admissibility A1–A5 (shape only, never values). -/
structure Adm (Vk : Dim → Nat → Pos → V) (c : Nat → Ev → V) : Prop where
  /-- A1: each dimension's table is monotone in its own evidence order. -/
  a1 : ∀ d κ p q, p ≤ q → Vk d κ p ≤ Vk d κ q
  /-- A2: the absorbing level maps to Deny (⊤). -/
  a2 : ∀ d κ, Vk d κ .abs = V.deny
  /-- A3: `c` is monotone in evidence (where no dimension is absorbing — there Deny already holds). -/
  a3 : ∀ κ e e', Ev.Le e e' → NoAbs e' → c κ e ≤ c κ e'
  /-- A4: the bar never lowers as κ rises (tables and `c`). -/
  a4 : ∀ κ κ', κ ≤ κ' → (∀ d p, Vk d κ p ≤ Vk d κ' p) ∧ (∀ e, c κ e ≤ c κ' e)
  /-- A5: absent evidence (level 0 everywhere) compounds nothing. -/
  a5 : ∀ κ e, (∀ d, e d = Pos.lvl 0) → c κ e = V.allow

section
variable {Vk : Dim → Nat → Pos → V} {c : Nat → Ev → V}

/-- P1: the floor — `M ≥ Vₖ` for every dimension k; no compensation. -/
theorem P1_floor (κ : Nat) (e : Ev) (d : Dim) : Vk d κ (e d) ≤ Mabs Vk c κ e :=
  V.le_trans _ _ _ (le_jfold (List.mem_map.2 ⟨d, Dim.mem_all d, rfl⟩)) (V.le_join_left _ _)

/-- P2: compounding is upward only — `M ≥ ⋁ₖ Vₖ` and `M ≥ c`. -/
theorem P2_compounding_upward (κ : Nat) (e : Ev) :
    floorV Vk κ e ≤ Mabs Vk c κ e ∧ c κ e ≤ Mabs Vk c κ e :=
  ⟨V.le_join_left _ _, V.le_join_right _ _⟩

/-- P3: a dimension at its absorbing level ⇒ `M = deny`. -/
theorem P3_absorbing_deny (h : Adm Vk c) (κ : Nat) (e : Ev) (d : Dim) (hd : e d = .abs) :
    Mabs Vk c κ e = V.deny := by
  have := P1_floor (Vk := Vk) (c := c) κ e d
  rw [hd, h.a2] at this
  exact V.top_le_eq _ this

/-- P4: monotone — more weakness in any dimension's evidence never loosens `M`. -/
theorem P4_monotone (h : Adm Vk c) (κ : Nat) {e e' : Ev} (hle : Ev.Le e e') :
    Mabs Vk c κ e ≤ Mabs Vk c κ e' := by
  by_cases hn : NoAbs e'
  · refine V.join_le _ _ _ (jfold_le fun x hx => ?_) ?_
    · obtain ⟨d, -, rfl⟩ := List.mem_map.1 hx
      exact V.le_trans _ _ _ (h.a1 d κ _ _ (hle d)) (P1_floor κ e' d)
    · exact V.le_trans _ _ _ (h.a3 κ e e' hle hn) (V.le_join_right _ _)
  · obtain ⟨d, hd⟩ := Classical.not_forall.1 hn
    rw [P3_absorbing_deny h κ e' d (Classical.not_not.1 hd)]; exact V.le_top _

/-- P12: raising κ never lowers a dimension's bar, on the same evidence. -/
theorem P12_dim_bar_monotone (h : Adm Vk c) {κ κ' : Nat} (hk : κ ≤ κ') (d : Dim) (p : Pos) :
    Vk d κ p ≤ Vk d κ' p := (h.a4 κ κ' hk).1 d p

/-- P12 / Q4: raising κ never loosens `M` on the same evidence (bar-monotone, NOT verdict-monotone
across windows). -/
theorem P12_bar_monotone (h : Adm Vk c) {κ κ' : Nat} (hk : κ ≤ κ') (e : Ev) :
    Mabs Vk c κ e ≤ Mabs Vk c κ' e := by
  obtain ⟨h1, h2⟩ := h.a4 κ κ' hk
  refine V.join_le _ _ _ (jfold_le fun x hx => ?_) (V.le_trans _ _ _ (h2 e) (V.le_join_right _ _))
  obtain ⟨d, -, rfl⟩ := List.mem_map.1 hx
  exact V.le_trans _ _ _ (h1 d _) (P1_floor κ' e d)

/-- P10: absent evidence compounds nothing — all-absent evidence has `c = allow`. -/
theorem P10_absent_no_compound (h : Adm Vk c) (κ : Nat) (e : Ev) (he : ∀ d, e d = .lvl 0) :
    c κ e = V.allow := h.a5 κ e he

/-- P5: the floor over dimensions is order-free — any reordering of the dimension list agrees. -/
theorem P5_dim_order_free (κ : Nat) (e : Ev) {ds₁ ds₂ : List Dim} (p : ds₁.Perm ds₂) :
    jfold (ds₁.map fun d => Vk d κ (e d)) = jfold (ds₂.map fun d => Vk d κ (e d)) :=
  P5_fold_perm (p.map _)

/-- P5/P8: facets commute with dimensions — `⋁ₖ(compₖ ∨ charₖ) = (⋁ comp) ∨ (⋁ char)`
for per-dimension component/characteristic verdicts. -/
theorem P8_facets_commute (comp char : Dim → V) :
    jfold (Dim.all.map fun d => comp d ⊔ char d)
      = jfold (Dim.all.map comp) ⊔ jfold (Dim.all.map char) := P8_facet_dim_commute comp char _
end

/-! ## The concrete `c = ρ(r) ∨ μ(m)` -/

/-- A calibration: per-κ tables `Vk` (non-absorbing levels), risk reading `rho`, meeting reading `mu`. -/
structure Calib where
  Vk : Dim → Nat → Pos → V
  rho : Nat → Nat → V
  mu : Nat → Nat → V

def aOf (e : Ev) : Nat := (e .I).step
/-- Risk position: each dimension is its own source (shared sources: `Sources.lean`). -/
def rOf (e : Ev) : Nat := (e .S).step + (e .B).step + (e .A).step
/-- `m = a + r` where authority is short and risk is present, else 0. -/
def mOf (a r : Nat) : Nat := if 1 ≤ a ∧ 1 ≤ r then a + r else 0
def cOf (Θ : Calib) (κ a r : Nat) : V := Θ.rho κ r ⊔ Θ.mu κ (mOf a r)
def Calib.c (Θ : Calib) (κ : Nat) (e : Ev) : V := cOf Θ κ (aOf e) (rOf e)
def Calib.M (Θ : Calib) (κ : Nat) (e : Ev) : V := Mabs Θ.Vk Θ.c κ e

/-- Admissibility of a concrete calibration (A1–A5, on shape only). -/
structure Calib.Adm (Θ : Calib) : Prop where
  a1 : ∀ d κ p q, p ≤ q → Θ.Vk d κ p ≤ Θ.Vk d κ q
  a2 : ∀ d κ, Θ.Vk d κ .abs = V.deny
  a3 : ∀ κ r r', r ≤ r' → Θ.rho κ r ≤ Θ.rho κ r' ∧ Θ.mu κ r ≤ Θ.mu κ r'
  a4 : ∀ κ κ', κ ≤ κ' → (∀ d p, Θ.Vk d κ p ≤ Θ.Vk d κ' p) ∧
         (∀ r, Θ.rho κ r ≤ Θ.rho κ' r) ∧ (∀ m, Θ.mu κ m ≤ Θ.mu κ' m)
  a5 : ∀ κ, Θ.rho κ 0 = V.allow ∧ Θ.mu κ 0 = V.allow

theorem mOf_mono {a a' r r' : Nat} (ha : a ≤ a') (hr : r ≤ r') : mOf a r ≤ mOf a' r' := by
  unfold mOf; split <;> split <;> omega

/-- The concrete `c = ρ r ∨ μ m` satisfies A3 (and the rest of A1–A5) whenever `ρ`, `μ` are monotone. -/
theorem Calib.Adm.toAbs {Θ : Calib} (h : Θ.Adm) : Composition.Adm Θ.Vk Θ.c where
  a1 := h.a1
  a2 := h.a2
  a3 := fun κ e e' hle hn => by
    have hr : rOf e ≤ rOf e' := by
      have h1 := Pos.step_mono (hle .S) (hn .S)
      have h2 := Pos.step_mono (hle .B) (hn .B)
      have h3 := Pos.step_mono (hle .A) (hn .A)
      unfold rOf; omega
    have ha : aOf e ≤ aOf e' := Pos.step_mono (hle .I) (hn .I)
    exact V.join_mono ((h.a3 κ _ _ hr).1) ((h.a3 κ _ _ (mOf_mono ha hr)).2)
  a4 := fun κ κ' hk => ⟨(h.a4 κ κ' hk).1, fun e =>
    V.join_mono ((h.a4 κ κ' hk).2.1 _) ((h.a4 κ κ' hk).2.2 _)⟩
  a5 := fun κ e he => by
    have hr : rOf e = 0 := by simp [rOf, Pos.step, he]
    have ha : aOf e = 0 := by simp [aOf, Pos.step, he]
    simp only [Calib.c, cOf, hr, ha, mOf, (h.a5 κ).1]
    simp [(h.a5 κ).2, V.join_idem]

/-- P1 over a concrete admissible Θ. -/
theorem Calib.P1 (Θ : Calib) (κ : Nat) (e : Ev) (d : Dim) : Θ.Vk d κ (e d) ≤ Θ.M κ e :=
  P1_floor κ e d
/-- P3 over a concrete admissible Θ. -/
theorem Calib.P3 {Θ : Calib} (h : Θ.Adm) (κ : Nat) (e : Ev) (d : Dim) (hd : e d = .abs) :
    Θ.M κ e = V.deny := P3_absorbing_deny h.toAbs κ e d hd
/-- P4 over a concrete admissible Θ. -/
theorem Calib.P4 {Θ : Calib} (h : Θ.Adm) (κ : Nat) {e e' : Ev} (hle : Ev.Le e e') :
    Θ.M κ e ≤ Θ.M κ e' := P4_monotone h.toAbs κ hle
/-- P12 over a concrete admissible Θ. -/
theorem Calib.P12 {Θ : Calib} (h : Θ.Adm) {κ κ' : Nat} (hk : κ ≤ κ') (e : Ev) :
    Θ.M κ e ≤ Θ.M κ' e := P12_bar_monotone h.toAbs hk e

/-- Past-perimeter and authority-short compounding: Step-Up arises only where identity is short —
with `a = 0` the meeting term `m` is 0. -/
theorem mOf_zero_authority (r : Nat) : mOf 0 r = 0 := by simp [mOf]

/-! ## X1 and I2 -/

/-- X1: the Trust × Safety verdict is the join of the two. -/
def combine (trust safety : V) : V := trust ⊔ safety
/-- X1: neither side is lenient-able by the other — the combination is above both. -/
theorem X1_trust_safety_join (t s : V) : t ≤ combine t s ∧ s ≤ combine t s :=
  ⟨V.le_join_left _ _, V.le_join_right _ _⟩
/-- X1: it is the least such — and a Deny on either side is a Deny (no compensation). -/
theorem X1_least_and_absorbing (t s z : V) (ht : t ≤ z) (hs : s ≤ z) : combine t s ≤ z :=
  V.join_le _ _ _ ht hs
theorem X1_deny_absorbs (t s : V) (h : s = V.deny ∨ t = V.deny) : combine t s = V.deny := by
  cases h with | inl h => subst h; exact V.join_top _ | inr h => subst h; exact V.top_join _

/-- I2: an instrument for dimension `d` reads raw evidence of `d` and emits ONE position on `d`'s scale. -/
structure Instruments (Raw : Dim → Type) where
  read : (d : Dim) → Raw d → Pos
/-- The composer's input is `Ev = Dim → Pos`: a slot per dimension, filled by that dimension's instrument. -/
def Instruments.ev {Raw : Dim → Type} (I : Instruments Raw) (raw : (d : Dim) → Raw d) : Ev :=
  fun d => I.read d (raw d)
/-- I2: slot `d` of the composer's input depends on dimension `d`'s raw evidence alone —
the signature admits no cross-dimension input (a router across dimensions would be compensation). -/
theorem I2_no_cross_dimension {Raw : Dim → Type} (I : Instruments Raw) (raw raw' : (d : Dim) → Raw d)
    (d : Dim) (h : raw d = raw' d) : I.ev raw d = I.ev raw' d := by
  simp [Instruments.ev, h]

end Composition
