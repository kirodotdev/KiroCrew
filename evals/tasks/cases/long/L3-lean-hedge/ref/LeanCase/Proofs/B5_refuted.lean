import LeanCase.Spec2
namespace LeanCase.Proofs
open LeanCase

/-- B5 holds far for small vigour (to `n = 264` for `c = 1`, to `n = 62` for
`c = 10`) and fails first at `n = 31` for `c = 100`. A witness with a small `n` keeps
the kernel's work small: it evaluates `grow` without memoisation, so `c = 2, n = 159`
already takes 100 s. -/
theorem B5_refuted : ¬ B5_stmt := by
  intro h
  have := h 100 31
  revert this
  decide +kernel
