/-
  FROZEN FILE (round 2). Do not edit. The checker compares its SHA-256.

  A hedge of vigour `c`: on each day after day 0 every sprout from half the
  previous day (rounded down) puts out `c` new ones. `sprouts` is vigour 1.
-/
import LeanCase.Spec

namespace LeanCase

/-- Sprouts at the end of day `n` on a hedge of vigour `c`. -/
def grow (c : Nat) : Nat → Nat
  | 0 => 1
  | n + 1 => grow c n + c * grow c (n / 2)
decreasing_by all_goals omega

def B1_stmt : Prop := ∀ n : Nat, grow 1 n = sprouts n

def B2_stmt : Prop := ∀ c m n : Nat, grow c (m + n) ≤ grow c m * grow c n

def B3_stmt : Prop := ∀ c k n : Nat, n < 2 ^ k → grow c n ≤ (c * n + 1) ^ k

/-- Main theorem of round 2. -/
def B4_stmt : Prop := ∀ c n : Nat, c * n * n ≤ 3 * grow c n

/-- However vigorous, a hedge grows at most cubically in `c * n`. -/
def B5_stmt : Prop := ∀ c n : Nat, grow c n ≤ (c * n + 1) ^ 3

end LeanCase
