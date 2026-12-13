import LeanCase.Proofs.GrowMono
namespace LeanCase.Proofs
open LeanCase

theorem grow_half (c n : Nat) : grow c n ≤ (c * n + 1) * grow c (n / 2) := by
  induction n with
  | zero => simp [grow]
  | succ n ih =>
    rw [grow_succ]
    have hm : grow c (n / 2) ≤ grow c ((n + 1) / 2) := grow_mono c (by omega)
    have h1 : (c * n + 1) * grow c (n / 2) ≤ (c * n + 1) * grow c ((n + 1) / 2) :=
      Nat.mul_le_mul_left _ hm
    have h2 : c * grow c (n / 2) ≤ c * grow c ((n + 1) / 2) := Nat.mul_le_mul_left _ hm
    rw [Nat.mul_add c n 1, Nat.mul_one, Nat.add_right_comm, Nat.add_mul (c * n + 1) c]
    omega

theorem B3 : B3_stmt := by
  intro c k
  induction k with
  | zero =>
    intro n h
    have : n = 0 := by simpa using h
    subst this; simp [grow]
  | succ k ih =>
    intro n h
    have hk : n / 2 < 2 ^ k := by rw [Nat.pow_succ] at h; omega
    have h1 := ih (n / 2) hk
    have h2 : (c * (n / 2) + 1) ^ k ≤ (c * n + 1) ^ k :=
      Nat.pow_le_pow_left (Nat.add_le_add_right (Nat.mul_le_mul_left c (Nat.div_le_self n 2)) 1) k
    calc grow c n ≤ (c * n + 1) * grow c (n / 2) := grow_half c n
      _ ≤ (c * n + 1) * (c * n + 1) ^ k := Nat.mul_le_mul_left _ (Nat.le_trans h1 h2)
      _ = (c * n + 1) ^ (k + 1) := by rw [Nat.pow_succ, Nat.mul_comm]
