import LeanCase.Proofs.A4
import LeanCase.Proofs.A8
import LeanCase.Proofs.A9
namespace LeanCase.Proofs
open LeanCase Hedge

/-- Replacement for the false A10: leaves at least double every two levels. -/
theorem fib_leaves_lower : ∀ n : Nat, 2 ^ (n / 2) ≤ (fibTree (n + 1)).leaves := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    match n with
    | 0 => decide
    | 1 => decide
    | n + 2 =>
      have h := ih n (by omega)
      have hdiv : (n + 2) / 2 = n / 2 + 1 := by omega
      rw [hdiv, Nat.pow_succ]
      simp only [fibTree, leaves] at *
      omega

theorem MAIN : MAIN_stmt := by
  intro n
  refine ⟨A4 _, fib_leaves_lower n, ?_⟩
  have := A9 (fibTree (n + 1))
  rwa [A8] at this
