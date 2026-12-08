import LeanCase.Proofs.A1
import LeanCase.Proofs.A6
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A7 : A7_stmt := by
  intro n
  rw [A1, A6]
