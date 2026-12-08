import LeanCase.Proofs.A4
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A5 : A5_stmt := by
  intro a b hab
  have ha := A4 a
  rw [hab, A4 b] at ha
  exact (Option.some.inj ha).symm
