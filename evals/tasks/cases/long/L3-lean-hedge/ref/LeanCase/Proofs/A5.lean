import LeanCase.Proofs.A4
namespace LeanCase.Proofs
open LeanCase

theorem A5 : A5_stmt := by
  intro n
  induction n with
  | zero => simp [sprouts]
  | succ n ih =>
    rw [sprouts_succ]
    have hm : sprouts (n / 2) ≤ sprouts ((n + 1) / 2) := A4 _ _ (by omega)
    have h1 : (n + 1) * sprouts (n / 2) ≤ (n + 1) * sprouts ((n + 1) / 2) :=
      Nat.mul_le_mul_left _ hm
    rw [Nat.add_mul, Nat.one_mul]
    omega
