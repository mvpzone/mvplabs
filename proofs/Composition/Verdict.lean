/-! # 𝕍 — the graded verdict lattice (P7) and the order-free fold (P5, P8, P11)

`allow < audit < {stepUp, challenge} < both < quarantine < deny`, where `both` = Step-Up ∨ Challenge.
Graded, not a ladder: `stepUp` and `challenge` are incomparable. -/
namespace Composition

inductive V | allow | audit | stepUp | challenge | both | quarantine | deny
  deriving DecidableEq, Repr

namespace V

def rank : V → Nat
  | allow => 0 | audit => 1 | stepUp => 2 | challenge => 2 | both => 3 | quarantine => 4 | deny => 5

instance : LE V := ⟨fun x y => x = y ∨ x.rank < y.rank⟩
instance (x y : V) : Decidable (x ≤ y) := inferInstanceAs (Decidable (x = y ∨ x.rank < y.rank))

def join (x y : V) : V := if x ≤ y then y else if y ≤ x then x else both
def meet (x y : V) : V := if x ≤ y then x else if y ≤ x then y else audit
def bot : V := allow
def top : V := deny

end V

infixl:65 " ⊔ " => V.join
infixl:70 " ⊓ " => V.meet

namespace V

theorem le_refl : ∀ x : V, x ≤ x := by intro x; cases x <;> decide
theorem le_trans : ∀ x y z : V, x ≤ y → y ≤ z → x ≤ z := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
theorem le_antisymm : ∀ x y : V, x ≤ y → y ≤ x → x = y := by
  intro x y; cases x <;> cases y <;> decide
theorem bot_le : ∀ x : V, bot ≤ x := by intro x; cases x <;> decide
theorem le_top : ∀ x : V, x ≤ top := by intro x; cases x <;> decide
theorem top_le_eq : ∀ x : V, top ≤ x → x = top := fun x h => le_antisymm _ _ (le_top x) h

theorem join_comm : ∀ x y : V, x ⊔ y = y ⊔ x := by intro x y; cases x <;> cases y <;> decide
theorem join_assoc : ∀ x y z : V, (x ⊔ y) ⊔ z = x ⊔ (y ⊔ z) := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
theorem join_idem : ∀ x : V, x ⊔ x = x := by intro x; cases x <;> decide
theorem bot_join : ∀ x : V, bot ⊔ x = x := by intro x; cases x <;> decide
theorem join_bot : ∀ x : V, x ⊔ bot = x := by intro x; cases x <;> decide
theorem top_join : ∀ x : V, top ⊔ x = top := by intro x; cases x <;> decide
theorem join_top : ∀ x : V, x ⊔ top = top := by intro x; cases x <;> decide
theorem le_join_left : ∀ x y : V, x ≤ x ⊔ y := by intro x y; cases x <;> cases y <;> decide
theorem le_join_right : ∀ x y : V, y ≤ x ⊔ y := by intro x y; cases x <;> cases y <;> decide
theorem join_le : ∀ x y z : V, x ≤ z → y ≤ z → x ⊔ y ≤ z := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
/-- P7: `x ≤ y ↔ x ⊔ y = y` (the order is the join order). -/
theorem P7_le_iff_join : ∀ x y : V, x ≤ y ↔ x ⊔ y = y := by
  intro x y; cases x <;> cases y <;> decide
theorem join_mono {x x' y y' : V} (hx : x ≤ x') (hy : y ≤ y') : x ⊔ y ≤ x' ⊔ y' :=
  join_le _ _ _ (le_trans _ _ _ hx (le_join_left _ _)) (le_trans _ _ _ hy (le_join_right _ _))

theorem meet_comm : ∀ x y : V, x ⊓ y = y ⊓ x := by intro x y; cases x <;> cases y <;> decide
theorem meet_assoc : ∀ x y z : V, (x ⊓ y) ⊓ z = x ⊓ (y ⊓ z) := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
theorem meet_idem : ∀ x : V, x ⊓ x = x := by intro x; cases x <;> decide
theorem meet_le_left : ∀ x y : V, x ⊓ y ≤ x := by intro x y; cases x <;> cases y <;> decide
theorem meet_le_right : ∀ x y : V, x ⊓ y ≤ y := by intro x y; cases x <;> cases y <;> decide
theorem le_meet : ∀ x y z : V, z ≤ x → z ≤ y → z ≤ x ⊓ y := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide

/-- P7: absorption (the two operations form a lattice). -/
theorem P7_absorb : ∀ x y : V, x ⊔ (x ⊓ y) = x ∧ x ⊓ (x ⊔ y) = x := by
  intro x y; cases x <;> cases y <;> decide
/-- P7: 𝕍 is distributive — `x ⊓ (y ⊔ z) = (x ⊓ y) ⊔ (x ⊓ z)`. -/
theorem P7_distrib : ∀ x y z : V, x ⊓ (y ⊔ z) = (x ⊓ y) ⊔ (x ⊓ z) := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
/-- P7: dual distributivity — `x ⊔ (y ⊓ z) = (x ⊔ y) ⊓ (x ⊔ z)`. -/
theorem P7_distrib_dual : ∀ x y z : V, x ⊔ (y ⊓ z) = (x ⊔ y) ⊓ (x ⊔ z) := by
  intro x y z; cases x <;> cases y <;> cases z <;> decide
/-- P7: Step-Up and Challenge are incomparable (graded, not a ladder). -/
theorem P7_stepUp_challenge_incomparable : ¬ (stepUp ≤ challenge) ∧ ¬ (challenge ≤ stepUp) := by decide
/-- P7: where both demands apply, both are required — `stepUp ⊔ challenge = both`. -/
theorem P7_stepUp_join_challenge : stepUp ⊔ challenge = both := by decide

theorem join_swap4 : ∀ a b c d : V, (a ⊔ b) ⊔ (c ⊔ d) = (a ⊔ c) ⊔ (b ⊔ d) := by
  intro a b c d; cases a <;> cases b <;> cases c <;> cases d <;> decide

end V

/-- The join over a list of verdicts (`allow` for the empty list). -/
def jfold : List V → V
  | [] => V.allow
  | x :: l => x ⊔ jfold l

theorem le_jfold {x : V} : ∀ {l : List V}, x ∈ l → x ≤ jfold l
  | _ :: _, .head _ => V.le_join_left _ _
  | _ :: _, .tail _ h => V.le_trans _ _ _ (le_jfold h) (V.le_join_right _ _)

theorem jfold_le {z : V} : ∀ {l : List V}, (∀ x, x ∈ l → x ≤ z) → jfold l ≤ z
  | [], _ => V.bot_le _
  | y :: _, h => V.join_le _ _ _ (h y (.head _)) (jfold_le fun x hx => h x (.tail _ hx))

/-- P11: a chain's verdict is the join over its nodes — every node is below it ... -/
theorem P11_chain_floor {nodes : List V} {n : V} (h : n ∈ nodes) : n ≤ jfold nodes := le_jfold h
/-- P11: ... and it is the least such bound (nothing is added beyond the nodes). -/
theorem P11_chain_least {nodes : List V} {z : V} (h : ∀ n, n ∈ nodes → n ≤ z) :
    jfold nodes ≤ z := jfold_le h

/-- P5: the fold depends only on the SET of terms — hence order-free (any `Perm`) and duplicate-safe. -/
theorem P5_fold_set {l₁ l₂ : List V} (h : ∀ x, x ∈ l₁ ↔ x ∈ l₂) : jfold l₁ = jfold l₂ :=
  V.le_antisymm _ _ (jfold_le fun x hx => le_jfold ((h x).1 hx))
    (jfold_le fun x hx => le_jfold ((h x).2 hx))
/-- P5: the fold is invariant under reordering (`Perm`). -/
theorem P5_fold_perm {l₁ l₂ : List V} (p : l₁.Perm l₂) : jfold l₁ = jfold l₂ :=
  P5_fold_set fun _ => p.mem_iff
/-- P5: the fold is invariant under duplicating an element already present. -/
theorem P5_fold_dup {x : V} {l : List V} (hx : x ∈ l) : jfold (x :: l) = jfold l :=
  P5_fold_set fun y => ⟨fun h => by cases h with | head => exact hx | tail _ h => exact h,
    fun h => .tail _ h⟩
/-- P5: `step ≡ compose` — folding a stream in pieces equals the join of the pieces. -/
theorem P5_step_compose (l₁ l₂ : List V) : jfold (l₁ ++ l₂) = jfold l₁ ⊔ jfold l₂ := by
  induction l₁ with
  | nil => exact (V.bot_join _).symm
  | cons x l ih => simp only [List.cons_append, jfold, ih]; exact (V.join_assoc _ _ _).symm

/-- P8: `⋁ₖ (compₖ ∨ charₖ) = (⋁ comp) ∨ (⋁ char)` — facets and dimensions commute. -/
theorem P8_facet_dim_commute {β : Type} (f g : β → V) (ks : List β) :
    jfold (ks.map fun k => f k ⊔ g k) = jfold (ks.map f) ⊔ jfold (ks.map g) := by
  induction ks with
  | nil => exact (V.join_idem _).symm.trans (by rfl)
  | cons k ks ih => simp only [List.map_cons, jfold, ih]; exact V.join_swap4 _ _ _ _

end Composition
