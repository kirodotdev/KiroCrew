import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A6 : A6_stmt := by
  intro n
  induction n using Nat.strongRecOn with
  | ind n ih =>
    match n with
    | 0 => rfl
    | 1 => rfl
    | n + 2 =>
      simp only [fibTree, forks, peb, ih n (by omega), ih (n + 1) (by omega)]
