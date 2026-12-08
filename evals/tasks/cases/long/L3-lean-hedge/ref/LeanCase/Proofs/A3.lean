import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A3 : A3_stmt := by
  intro h
  induction h with
  | leaf n => intro ts st; rfl
  | fork l r ihl ihr =>
    intro ts st
    simp only [encode, List.append_assoc, List.cons_append, List.nil_append]
    rw [ihl, ihr]
    rfl
