import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase

theorem A2 : A2_stmt := by
  intro n
  have h1 : sprouts (2 * n + 2) = sprouts (2 * n + 1) + sprouts ((2 * n + 1) / 2) := by
    rw [sprouts]
  have h2 : sprouts (2 * n + 1) = sprouts (2 * n) + sprouts (2 * n / 2) := by
    rw [sprouts]
  rw [h1, h2, show (2 * n + 1) / 2 = n by omega, show 2 * n / 2 = n by omega]
  omega
