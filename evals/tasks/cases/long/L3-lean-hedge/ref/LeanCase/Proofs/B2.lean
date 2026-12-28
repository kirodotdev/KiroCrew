import LeanCase.Proofs.GrowMono
namespace LeanCase.Proofs
open LeanCase

theorem B2 : B2_stmt := by
  intro c m n
  induction n using Nat.strongRecOn generalizing m with
  | ind n ih =>
    cases n with
    | zero => simp [grow]
    | succ n =>
      have e1 : grow c (m + (n + 1)) = grow c (m + n) + c * grow c ((m + n) / 2) := by
        rw [show m + (n + 1) = (m + n) + 1 by omega, grow_succ]
      have h1 := ih n (by omega) m
      have h2 : grow c ((m + n) / 2) ≤ grow c (m + n / 2) := grow_mono c (by omega)
      have h3 := ih (n / 2) (by omega) m
      have h4 : c * grow c ((m + n) / 2) ≤ c * (grow c m * grow c (n / 2)) :=
        Nat.mul_le_mul_left c (Nat.le_trans h2 h3)
      rw [e1, grow_succ c n, Nat.mul_add, Nat.mul_left_comm]
      omega
