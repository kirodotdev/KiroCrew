import LeanCase.Spec2
namespace LeanCase.Proofs
open LeanCase Hedge

theorem B1 : B1_stmt := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    match n with
    | 0 => decide
    | 1 => decide
    | n + 2 =>
      have h1 := ih (n + 1) (by omega)
      have h0 := ih n (by omega)
      have hm : 2 ^ n ≤ 2 ^ (n + 1) := Nat.pow_le_pow_right (by omega) (by omega)
      simp only [peb, Nat.pow_succ] at *
      omega
