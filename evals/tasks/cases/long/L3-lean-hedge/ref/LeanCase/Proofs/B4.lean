import LeanCase.Proofs.GrowMono
import LeanCase.Proofs.A8
namespace LeanCase.Proofs
open LeanCase

theorem grow_linear (c n : Nat) : 1 + c * n ≤ grow c n := by
  induction n with
  | zero => simp [grow]
  | succ n ih =>
    have h0 : 1 ≤ grow c (n / 2) := Nat.le_trans (by simp [grow]) (grow_mono c (Nat.zero_le _))
    have h1 : c * 1 ≤ c * grow c (n / 2) := Nat.mul_le_mul_left c h0
    rw [grow_succ, Nat.mul_succ]
    omega

/-- From vigour 2 on, the linear bound at `n / 2` carries the step from `n` to `n + 1`. -/
theorem quad_of_two_le (c n : Nat) (hc : 2 ≤ c) : c * n * n ≤ 3 * grow c n := by
  induction n with
  | zero => simp
  | succ n ih =>
    have hl := grow_linear c (n / 2)
    have h2 : 2 * (n / 2) ≤ c * (n / 2) := Nat.mul_le_mul_right _ hc
    have h3 : 2 * n + 1 ≤ 3 * grow c (n / 2) := by omega
    have h4 : c * (2 * n + 1) ≤ c * (3 * grow c (n / 2)) := Nat.mul_le_mul_left c h3
    rw [Nat.mul_left_comm c 3] at h4
    have sq : (n + 1) * (n + 1) = n * n + (2 * n + 1) := by
      rw [Nat.add_mul, Nat.mul_add, Nat.mul_one, Nat.one_mul]; omega
    rw [grow_succ, Nat.mul_assoc, sq, Nat.mul_add, ← Nat.mul_assoc]
    omega

/-- For vigour 1 the step does not go through (see A8), so that case is A8 itself. -/
theorem B4 : B4_stmt := by
  intro c n
  match c with
  | 0 => simp
  | 1 => rw [Nat.one_mul, B1]; exact A8 n
  | d + 2 => exact quad_of_two_le (d + 2) n (by omega)
