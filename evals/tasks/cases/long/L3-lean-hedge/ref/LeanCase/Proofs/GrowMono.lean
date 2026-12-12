import LeanCase.Proofs.B1
namespace LeanCase.Proofs
open LeanCase

theorem grow_mono (c : Nat) {m n : Nat} (h : m ≤ n) : grow c m ≤ grow c n := by
  induction h with
  | refl => exact Nat.le_refl _
  | step _ ih => rw [grow_succ]; omega
