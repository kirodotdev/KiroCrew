import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase

theorem sprouts_succ (n : Nat) : sprouts (n + 1) = sprouts n + sprouts (n / 2) := by
  rw [sprouts]

theorem sprouts_pos (n : Nat) : 1 ≤ sprouts n := by
  induction n with
  | zero => simp [sprouts]
  | succ n ih => rw [sprouts_succ]; omega

theorem A1 : A1_stmt := by
  intro n
  induction n with
  | zero => simp [sprouts]
  | succ n ih => rw [sprouts_succ]; have := sprouts_pos (n / 2); omega
