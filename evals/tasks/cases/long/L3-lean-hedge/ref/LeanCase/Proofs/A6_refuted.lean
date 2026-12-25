import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase

theorem A6_refuted : ¬ A6_stmt := by
  intro h
  have := h 34
  revert this
  decide +kernel
