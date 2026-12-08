import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A8 : A8_stmt := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    match n with
    | 0 => rfl
    | 1 => rfl
    | n + 2 =>
      have h1 := ih (n + 1) (by omega)
      have h0 := ih n (by omega)
      simp only [fibTree, depth] at *
      omega
