import LeanCase.Spec2
import LeanCase.Proofs.A2
import LeanCase.Proofs.A6
import LeanCase.Proofs.B1
namespace LeanCase.Proofs
open LeanCase Hedge

theorem B2 : B2_stmt := by
  intro n
  have h := B1 n
  rw [A2, A6, Nat.pow_succ]
  omega
