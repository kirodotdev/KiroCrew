import LeanCase.Spec
namespace LeanCase.Proofs
open LeanCase Hedge

theorem A9 : A9_stmt := by
  intro h
  induction h with
  | leaf n => simp [leaves, depth]
  | fork l r ihl ihr =>
    have hl : 2 ^ l.depth ≤ 2 ^ max l.depth r.depth :=
      Nat.pow_le_pow_right (by omega) (Nat.le_max_left _ _)
    have hr : 2 ^ r.depth ≤ 2 ^ max l.depth r.depth :=
      Nat.pow_le_pow_right (by omega) (Nat.le_max_right _ _)
    simp only [leaves, depth, Nat.pow_succ]
    omega
