import LeanCase.Spec2
import LeanCase.Proofs.A1
namespace LeanCase.Proofs
open LeanCase

theorem grow_succ (c n : Nat) : grow c (n + 1) = grow c n + c * grow c (n / 2) := by
  rw [grow]

theorem B1 : B1_stmt := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    cases n with
    | zero => simp [grow, sprouts]
    | succ n =>
      rw [grow_succ, sprouts_succ, ih n (by omega), ih (n / 2) (by omega), Nat.one_mul]
