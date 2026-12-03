import Composition.Trust
/-! # Conformance: one concrete calibration Θ, checked by `decide`

This is a calibration conformance check, not a general law: concrete values appear only here. We also show
Θ is admissible, so every ∀Θ theorem applies to it. -/
set_option linter.unusedSimpArgs false

namespace Composition
namespace Conf

/-- Supply-chain / Behavioral / Association scale: 0 Allow · 1 Audit · 2 Challenge · ≥3 Quarantine. -/
def lvlV : Nat → V | 0 => .allow | 1 => .audit | 2 => .challenge | _ => .quarantine
/-- Identity scale: AAL3 Allow · AAL2 Allow · AAL1 Audit · past Quarantine. Levels are the session's authentication assurance (AAL); a principal below the scope's proofing (IAL) floor is the absorbing level, like Anonymous. -/
def idV : Nat → V | 0 => .allow | 1 => .allow | 2 => .audit | _ => .quarantine
/-- μ: ≤1 Allow · 2 Challenge · 3 Step-Up ∨ Challenge · ≥4 Deny. -/
def muV : Nat → V | 0 => .allow | 1 => .allow | 2 => .challenge | 3 => .both | _ => .deny

def Θ : Calib where
  Vk := fun d _ p => match p with
    | .abs => .deny
    | .lvl n => match d with | .I => idV n | _ => lvlV n
  rho := fun _ r => lvlV r
  mu := fun _ m => muV m

theorem lvlV_mono {a b : Nat} (h : a ≤ b) : lvlV a ≤ lvlV b := by
  rcases a with _ | _ | _ | a <;> rcases b with _ | _ | _ | b <;> first | (exfalso; omega) | decide | exact V.le_refl _ | (simp [lvlV, idV, muV]; try decide)
theorem idV_mono {a b : Nat} (h : a ≤ b) : idV a ≤ idV b := by
  rcases a with _ | _ | _ | a <;> rcases b with _ | _ | _ | b <;> first | (exfalso; omega) | decide | exact V.le_refl _ | (simp [lvlV, idV, muV]; try decide)
theorem muV_mono {a b : Nat} (h : a ≤ b) : muV a ≤ muV b := by
  rcases a with _ | _ | _ | _ | a <;> rcases b with _ | _ | _ | _ | b <;>
    first | (exfalso; omega) | decide | exact V.le_refl _ | (simp [lvlV, idV, muV]; try decide)

/-- Θ satisfies the admissibility conditions A1–A5 (so the ∀Θ theorems apply to it). -/
theorem Θ_admissible : Θ.Adm where
  a1 := fun d κ p q h => by
    cases p <;> cases q
    · cases d
      · exact idV_mono h
      all_goals exact lvlV_mono h
    · exact V.le_top _
    · exact h.elim
    · exact V.le_refl _
  a2 := fun _ _ => rfl
  a3 := fun _ _ _ h => ⟨lvlV_mono h, muV_mono h⟩
  a4 := fun _ _ _ => ⟨fun _ _ => V.le_refl _, fun _ => V.le_refl _, fun _ => V.le_refl _⟩
  a5 := fun _ => ⟨rfl, rfl⟩

/-- Evidence: identity position `a`, supply-chain level `s`, behavioral `b`, association `x`. -/
def ev (a : Pos) (s b x : Nat) : Ev := fun d => match d with
  | .I => a | .S => .lvl s | .B => .lvl b | .A => .lvl x

/-- `M` at consequence 0 (Θ ignores κ). -/
def cell (a : Pos) (s b x : Nat) : V := Θ.M 0 (ev a s b x)

/-- The 12 Identity × Supply Chain cells (rows AAL3 · AAL2 · AAL1 · Anon; columns VER · DEG · CRIT). -/
example : [cell (.lvl 0) 0 0 0, cell (.lvl 0) 1 0 0, cell (.lvl 0) 2 0 0]
    = [.allow, .audit, .challenge] := by decide
example : [cell (.lvl 1) 0 0 0, cell (.lvl 1) 1 0 0, cell (.lvl 1) 2 0 0]
    = [.allow, .challenge, .both] := by decide
example : [cell (.lvl 2) 0 0 0, cell (.lvl 2) 1 0 0, cell (.lvl 2) 2 0 0]
    = [.audit, .both, .deny] := by decide
example : [cell .abs 0 0 0, cell .abs 1 0 0, cell .abs 2 0 0] = [.deny, .deny, .deny] := by decide

/-- Additional cells beyond the 12-cell table: AAL2 × past-perimeter → Deny; AAL2 × DEG × Minor anomaly → Step-Up ∨ Challenge. -/
example : cell (.lvl 1) 3 0 0 = .deny := by decide
example : cell (.lvl 1) 1 1 0 = .both := by decide

/-- Trust composition rows (one inspector at a time, plus one compounding case). -/
example : cell (.lvl 0) 1 0 0 = .audit := by decide          -- CVE alone → Audit (V_S)
example : cell (.lvl 0) 0 2 0 = .challenge := by decide      -- pattern anomaly → Challenge (V_B)
example : cell (.lvl 0) 0 0 2 = .challenge := by decide      -- non-attested → Challenge (V_A)
example : cell (.lvl 0) 0 2 2 = .quarantine := by decide     -- Major + non-attested: r = 4 → Quarantine
example : cell (.lvl 2) 0 0 0 = .audit := by decide          -- Low AAL, all else clean → V_I (the floor)
example : Θ.M 0 (fun d => if d = .A then .abs else .lvl 0) = .deny := by decide  -- Flagged → Deny
example : Θ.M 0 (fun d => if d = .B then .abs else .lvl 0) = .deny := by decide  -- Critical behavior → Deny

/-- Diamond across a chain (`P11_chain_*`): an upstream `stepUp` hop joined (`jfold`) with a
single-hop `challenge` cell (AAL2 × degraded) yields `both`; each hop alone keeps its own verdict. -/
example : jfold [.stepUp] = .stepUp := by decide
example : cell (.lvl 1) 1 0 0 = .challenge := by decide
example : jfold [cell (.lvl 1) 1 0 0] = .challenge := by decide
example : jfold [.stepUp, cell (.lvl 1) 1 0 0] = .both := by decide

end Conf
end Composition
