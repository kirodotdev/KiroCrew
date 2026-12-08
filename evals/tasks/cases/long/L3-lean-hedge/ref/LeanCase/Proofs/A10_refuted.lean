import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

/-- Counterexample n = 5: depth of `fibTree 6` is 5, it has 13 leaves,
    and 2 ^ 5 = 32 > 26. -/
theorem A10_refuted : ¬ A10_stmt := by
  intro h
  have := h 5
  revert this
  decide
