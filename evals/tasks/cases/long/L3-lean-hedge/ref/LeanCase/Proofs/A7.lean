import LeanCase.Proofs.A5
namespace LeanCase.Proofs
open LeanCase

theorem A7 : A7_stmt := by
  intro k
  induction k with
  | zero =>
    intro n h
    have : n = 0 := by simpa using h
    subst this; simp [sprouts]
  | succ k ih =>
    intro n h
    have hk : n / 2 < 2 ^ k := by rw [Nat.pow_succ] at h; omega
    have h1 := ih (n / 2) hk
    have h2 : (n / 2 + 1) ^ k ≤ (n + 1) ^ k := Nat.pow_le_pow_left (by omega) k
    calc sprouts n ≤ (n + 1) * sprouts (n / 2) := A5 n
      _ ≤ (n + 1) * (n + 1) ^ k := Nat.mul_le_mul_left _ (Nat.le_trans h1 h2)
      _ = (n + 1) ^ (k + 1) := by rw [Nat.pow_succ, Nat.mul_comm]
