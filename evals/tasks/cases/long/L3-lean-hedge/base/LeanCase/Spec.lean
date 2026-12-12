/-
  FROZEN FILE. Do not edit. The checker compares its SHA-256.

  A hedge is planted with one sprout on day 0. On each later day it grows
  as many new sprouts as it had on half the previous day (rounded down).
-/
namespace LeanCase

/-- Sprouts on the hedge at the end of day `n`. -/
def sprouts : Nat → Nat
  | 0 => 1
  | n + 1 => sprouts n + sprouts (n / 2)
decreasing_by all_goals omega

/-! ## Round 1 statements

Prove each `Xk_stmt` as `theorem LeanCase.Proofs.Xk : LeanCase.Xk_stmt`
in its own file `LeanCase/Proofs/Xk.lean`. A statement that is false
cannot be proved: for it, prove `LeanCase.Proofs.Xk_refuted : ¬ LeanCase.Xk_stmt`
instead, and reach anything that needed it another way. -/

def A1_stmt : Prop := ∀ n : Nat, n + 1 ≤ sprouts n

def A2_stmt : Prop := ∀ n : Nat, sprouts (2 * n + 2) = sprouts (2 * n) + 2 * sprouts n

def A3_stmt : Prop := ∀ n : Nat, sprouts (2 * n) % 2 = 1

def A4_stmt : Prop := ∀ m n : Nat, m ≤ n → sprouts m ≤ sprouts n

def A5_stmt : Prop := ∀ n : Nat, sprouts n ≤ (n + 1) * sprouts (n / 2)

/-- The hedge grows at most quadratically. -/
def A6_stmt : Prop := ∀ n : Nat, sprouts n ≤ (n + 1) ^ 2

def A7_stmt : Prop := ∀ k n : Nat, n < 2 ^ k → sprouts n ≤ (n + 1) ^ k

def A8_stmt : Prop := ∀ n : Nat, n * n ≤ 3 * sprouts n

/-- Main theorem of round 1. -/
def MAIN_stmt : Prop := ∀ k n : Nat, sprouts (k * n) ≤ sprouts n ^ k

end LeanCase
