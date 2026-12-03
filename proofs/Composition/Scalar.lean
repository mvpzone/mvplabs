import Composition.Verdict
/-! # P6 — no scalar yields the graded scale -/
namespace Composition

/-- P6: the image of a monotone map from ANY chain never contains both `stepUp` and `challenge`. -/
theorem P6_chain_image {α : Type} (le : α → α → Prop) (total : ∀ a b, le a b ∨ le b a)
    (f : α → V) (mono : ∀ a b, le a b → f a ≤ f b) :
    ¬ ((∃ i, f i = V.stepUp) ∧ (∃ j, f j = V.challenge)) := by
  rintro ⟨⟨i, hi⟩, ⟨j, hj⟩⟩
  cases total i j with
  | inl h => have := mono _ _ h; rw [hi, hj] at this; exact V.P7_stepUp_challenge_incomparable.1 this
  | inr h => have := mono _ _ h; rw [hi, hj] at this; exact V.P7_stepUp_challenge_incomparable.2 this

/-- P6, the `(Nat, ≤)` case: a monotone scalar score never reaches both Step-Up and Challenge. -/
theorem P6_nat_image (f : Nat → V) (mono : ∀ i j, i ≤ j → f i ≤ f j) :
    ¬ ((∃ i, f i = V.stepUp) ∧ (∃ j, f j = V.challenge)) :=
  P6_chain_image (· ≤ ·) Nat.le_total f mono

/-- P6: no scalar score is an order-embedding of 𝕍 (`x ≤ y ↔ s x ≤ s y` is impossible). -/
theorem P6_no_scalar_embedding : ¬ ∃ s : V → Nat, ∀ x y, x ≤ y ↔ s x ≤ s y := by
  rintro ⟨s, h⟩
  cases Nat.le_total (s V.stepUp) (s V.challenge) with
  | inl H => exact V.P7_stepUp_challenge_incomparable.1 ((h _ _).2 H)
  | inr H => exact V.P7_stepUp_challenge_incomparable.2 ((h _ _).2 H)

end Composition
