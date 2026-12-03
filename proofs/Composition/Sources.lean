import Composition.Trust
/-! # Each source counted once — `r = Σ_{distinct sources} max step` (P9, P10, P16) -/
namespace Composition

/-- Max over a list of naturals (0 for the empty list). -/
def mfold : List Nat → Nat
  | [] => 0
  | x :: l => max x (mfold l)

theorem le_mfold {x : Nat} : ∀ {l : List Nat}, x ∈ l → x ≤ mfold l
  | _ :: _, .head _ => by simp only [mfold]; omega
  | _ :: _, .tail _ h => by have := le_mfold h; simp [mfold]; omega

theorem mfold_le {z : Nat} : ∀ {l : List Nat}, (∀ x, x ∈ l → x ≤ z) → mfold l ≤ z
  | [], _ => Nat.zero_le _
  | y :: l, h => by
    have := h y (.head _); have := mfold_le (l := l) fun x hx => h x (.tail _ hx)
    simp [mfold]; omega

theorem mfold_set {l₁ l₂ : List Nat} (h : ∀ x, x ∈ l₁ ↔ x ∈ l₂) : mfold l₁ = mfold l₂ :=
  Nat.le_antisymm (mfold_le fun x hx => le_mfold ((h x).1 hx))
    (mfold_le fun x hx => le_mfold ((h x).2 hx))

/-- A reading: which of `n` sources reported it, and the step it reports. -/
abbrev Reading (n : Nat) := Fin n × Nat

/-- The largest step source `s` reported (0 if it reported nothing: absent evidence is step 0). -/
def maxStep {n : Nat} (l : List (Reading n)) (s : Fin n) : Nat :=
  mfold (l.map fun x => if x.1 = s then x.2 else 0)

/-- `r` = the sum over the `n` sources of that source's max step: each source once. -/
def rsrc (n : Nat) (l : List (Reading n)) : Nat := ((List.finRange n).map (maxStep l)).sum

/-- P9: two reading lists with the same SET of readings give the same `maxStep` per source. -/
theorem maxStep_set {n : Nat} {l₁ l₂ : List (Reading n)} (h : ∀ x, x ∈ l₁ ↔ x ∈ l₂) (s : Fin n) :
    maxStep l₁ s = maxStep l₂ s := by
  refine mfold_set fun v => ?_
  simp only [List.mem_map]
  exact ⟨fun ⟨x, hx, e⟩ => ⟨x, (h x).1 hx, e⟩, fun ⟨x, hx, e⟩ => ⟨x, (h x).2 hx, e⟩⟩

/-- P9/P16: `r` depends only on the SET of readings — reordered and duplicated delivery agree. -/
theorem P16_r_set {n : Nat} {l₁ l₂ : List (Reading n)} (h : ∀ x, x ∈ l₁ ↔ x ∈ l₂) :
    rsrc n l₁ = rsrc n l₂ := by
  have : maxStep l₁ = maxStep l₂ := funext (maxStep_set h)
  simp [rsrc, this]

/-- P9: each source counted once — repeating a reading already delivered leaves `r` unchanged. -/
theorem P9_source_once {n : Nat} {x : Reading n} {l : List (Reading n)} (hx : x ∈ l) :
    rsrc n (x :: l) = rsrc n l :=
  P16_r_set fun y => ⟨fun h => by cases h with | head => exact hx | tail _ h => exact h,
    fun h => .tail _ h⟩

/-- P16: reordering the delivery leaves `r` unchanged. -/
theorem P16_r_perm {n : Nat} {l₁ l₂ : List (Reading n)} (p : l₁.Perm l₂) : rsrc n l₁ = rsrc n l₂ :=
  P16_r_set fun _ => p.mem_iff

/-- P10: a reading of step 0 (absent evidence) never changes `r` — absence never compounds. -/
theorem P10_absent_reading_no_compound {n : Nat} (s : Fin n) (l : List (Reading n)) :
    rsrc n ((s, 0) :: l) = rsrc n l := by
  have : maxStep ((s, 0) :: l) = maxStep l := by
    funext t
    unfold maxStep
    simp only [List.map_cons, mfold]
    have : (if s = t then 0 else 0) = 0 := by split <;> rfl
    rw [this]; simp
  simp [rsrc, this]

/-- The decision from delivered readings: the floor from per-dimension tables, `c` from `rsrc`. -/
def Mr (Θ : Calib) (n : Nat) (κ : Nat) (e : Ev) (l : List (Reading n)) : V :=
  floorV Θ.Vk κ e ⊔ cOf Θ κ (aOf e) (rsrc n l)

/-- P16: late, reordered or duplicated delivery reaches the same `M` once the evidence is in
(the same set of readings gives the same decision). -/
theorem P16_convergence (Θ : Calib) (n κ : Nat) (e : Ev) {l₁ l₂ : List (Reading n)}
    (h : ∀ x, x ∈ l₁ ↔ x ∈ l₂) : Mr Θ n κ e l₁ = Mr Θ n κ e l₂ := by
  simp [Mr, P16_r_set h]

/-- P16: reordered delivery. -/
theorem P16_perm (Θ : Calib) (n κ : Nat) (e : Ev) {l₁ l₂ : List (Reading n)} (p : l₁.Perm l₂) :
    Mr Θ n κ e l₁ = Mr Θ n κ e l₂ := P16_convergence Θ n κ e fun _ => p.mem_iff

/-- P9: a duplicated delivery of a reading already in is the same decision. -/
theorem P9_dup_same_decision (Θ : Calib) (n κ : Nat) (e : Ev) {x : Reading n}
    {l : List (Reading n)} (hx : x ∈ l) : Mr Θ n κ e (x :: l) = Mr Θ n κ e l := by
  simp [Mr, P9_source_once hx]

/-- P16: more readings never loosen `M` (monotone in the delivered set), given monotone `ρ`, `μ`. -/
theorem P16_more_readings_monotone (Θ : Calib) (h : Θ.Adm) (n κ : Nat) (e : Ev) (x : Reading n)
    (l : List (Reading n)) : Mr Θ n κ e l ≤ Mr Θ n κ e (x :: l) := by
  have hle : rsrc n l ≤ rsrc n (x :: l) := by
    unfold rsrc
    have : ∀ s, maxStep l s ≤ maxStep (x :: l) s := fun s =>
      mfold_le fun v hv => by
        obtain ⟨y, hy, rfl⟩ := List.mem_map.1 hv
        exact le_mfold (List.mem_map.2 ⟨y, .tail _ hy, rfl⟩)
    generalize List.finRange n = ss
    induction ss with
    | nil => simp
    | cons s ss ih => simp [List.sum_cons]; have := this s; omega
  unfold Mr
  exact V.join_mono (V.le_refl _) (V.join_mono ((h.a3 κ _ _ hle).1) ((h.a3 κ _ _ (mOf_mono (Nat.le_refl _) hle)).2))

end Composition
