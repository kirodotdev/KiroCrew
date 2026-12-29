import LeanCase.Proofs.A1
namespace LeanCase.Proofs
open LeanCase

theorem sprouts_le_succ (n : Nat) : sprouts n ≤ sprouts (n + 1) := by
  rw [sprouts_succ n]; omega

theorem A4 : A4_stmt := by
  intro m n h
  induction h with
  | refl => exact Nat.le_refl _
  | step _ ih => exact Nat.le_trans ih (sprouts_le_succ _)
