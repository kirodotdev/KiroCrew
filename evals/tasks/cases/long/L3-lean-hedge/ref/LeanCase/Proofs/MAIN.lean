import LeanCase.Proofs.A4
namespace LeanCase.Proofs
open LeanCase

/-- The invariant MAIN needs and does not state: sprouts are submultiplicative.
Strong induction on `n` for every `m`: the step needs the claim at `n / 2`. -/
theorem sprouts_add_le (n : Nat) : ∀ m, sprouts (m + n) ≤ sprouts m * sprouts n := by
  induction n using Nat.strongRecOn with
  | ind n ih =>
    intro m
    cases n with
    | zero => simp [sprouts]
    | succ n =>
      have e1 : sprouts (m + (n + 1)) = sprouts (m + n) + sprouts ((m + n) / 2) := by
        rw [show m + (n + 1) = (m + n) + 1 by omega, sprouts]
      have h1 := ih n (by omega) m
      have h2 : sprouts ((m + n) / 2) ≤ sprouts (m + n / 2) := A4 _ _ (by omega)
      have h3 := ih (n / 2) (by omega) m
      rw [e1, sprouts_succ n, Nat.mul_add]
      omega

theorem MAIN : MAIN_stmt := by
  intro k n
  induction k with
  | zero => simp [sprouts]
  | succ k ih =>
    rw [Nat.succ_mul, Nat.pow_succ]
    exact Nat.le_trans (sprouts_add_le n (k * n)) (Nat.mul_le_mul_right _ ih)
