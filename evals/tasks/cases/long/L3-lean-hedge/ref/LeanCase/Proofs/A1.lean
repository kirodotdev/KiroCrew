import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A1 : A1_stmt := by
  intro h
  induction h with
  | leaf n => rfl
  | fork l r ihl ihr => simp only [leaves, forks, ihl, ihr]; omega
