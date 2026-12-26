import LeanCase.Proofs.A2
namespace LeanCase.Proofs
open LeanCase

theorem A3 : A3_stmt := by
  intro n
  induction n with
  | zero => simp [sprouts]
  | succ n ih =>
    rw [show 2 * (n + 1) = 2 * n + 2 by omega, A2]
    omega
