/-
  FROZEN FILE (round 2). Do not edit. The checker compares its SHA-256.
-/
import LeanCase.Spec

namespace LeanCase

open Hedge

def B1_stmt : Prop := ∀ n : Nat, peb n + 1 ≤ 2 ^ n

def B2_stmt : Prop := ∀ n : Nat, (encode (fibTree n)).length < 2 ^ (n + 1)

/-- Main theorem of round 2: a valid encoding followed by any extra tokens
never decodes back to the same hedge. -/
def B3_stmt : Prop :=
  ∀ (h : Hedge) (ts : List Tok), ts ≠ [] → decode (encode h ++ ts) ≠ some h

end LeanCase
