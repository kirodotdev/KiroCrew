import LeanCase.Proofs.A1
namespace LeanCase.Proofs
open LeanCase

/-- Plain induction fails here: from `n` to `n + 1` the bound needs
`2 * n + 1 ≤ 3 * sprouts (n / 2)`, which the linear bound gives only for small `n`
and the quadratic one only from `n = 10` on. So: check `n ≤ 10` by computation, then
use the bound at both `n` and `n / 2`. -/
theorem A8 : A8_stmt := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    match n, ih with
    | 0, _ | 1, _ | 2, _ | 3, _ | 4, _ | 5, _ | 6, _ | 7, _ | 8, _ | 9, _ | 10, _ =>
      decide +kernel
    | m + 11, ih =>
      have h1 := ih (m + 10) (by omega)
      have h2 := ih ((m + 10) / 2) (by omega)
      rw [sprouts_succ]
      have hj : 5 ≤ (m + 10) / 2 := by omega
      have hsq : 5 * ((m + 10) / 2) ≤ (m + 10) / 2 * ((m + 10) / 2) :=
        Nat.mul_le_mul_right _ hj
      have sq : ∀ x : Nat, (x + 1) * (x + 1) = x * x + 2 * x + 1 := by
        intro x; rw [Nat.add_mul, Nat.mul_add, Nat.mul_one, Nat.one_mul]; omega
      rw [show m + 11 = (m + 10) + 1 from rfl, sq]
      omega
