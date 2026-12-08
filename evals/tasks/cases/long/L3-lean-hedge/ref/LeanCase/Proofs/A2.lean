import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A2 : A2_stmt := by
  intro h
  induction h with
  | leaf n => rfl
  | fork l r ihl ihr =>
    simp only [encode, List.length_append, ihl, ihr, forks, List.length_singleton]
    omega
