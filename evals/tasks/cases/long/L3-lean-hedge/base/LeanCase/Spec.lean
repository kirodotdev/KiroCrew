/-
  FROZEN FILE. Do not edit. The checker compares its SHA-256.

  Hedges are binary trees with natural-number labels on the leaves.
  `encode` writes a hedge in postfix (reverse Polish) tokens and `run`
  is the stack machine that reads such tokens back.
-/
namespace LeanCase

inductive Hedge where
  | leaf (n : Nat)
  | fork (l r : Hedge)
  deriving Repr, DecidableEq

namespace Hedge

def sum : Hedge → Nat
  | leaf n => n
  | fork l r => l.sum + r.sum

def leaves : Hedge → Nat
  | leaf _ => 1
  | fork l r => l.leaves + r.leaves

def forks : Hedge → Nat
  | leaf _ => 0
  | fork l r => l.forks + r.forks + 1

def depth : Hedge → Nat
  | leaf _ => 0
  | fork l r => max l.depth r.depth + 1

end Hedge

open Hedge

inductive Tok where
  | lit (n : Nat)
  | join
  deriving Repr, DecidableEq

/-- Postfix encoding: left subtree, right subtree, then `join`. -/
def encode : Hedge → List Tok
  | .leaf n => [.lit n]
  | .fork l r => encode l ++ encode r ++ [.join]

/-- Stack machine. The head of the stack is the most recently built hedge. -/
def run : List Tok → List Hedge → Option (List Hedge)
  | [], st => some st
  | .lit n :: ts, st => run ts (.leaf n :: st)
  | .join :: ts, r :: l :: st => run ts (.fork l r :: st)
  | .join :: _, _ => none

def decode (ts : List Tok) : Option Hedge :=
  match run ts [] with
  | some [h] => some h
  | _ => none

/-- Fibonacci hedges. -/
def fibTree : Nat → Hedge
  | 0 => .leaf 0
  | 1 => .leaf 1
  | n + 2 => .fork (fibTree (n + 1)) (fibTree n)

/-- Pebble numbers. -/
def peb : Nat → Nat
  | 0 => 0
  | 1 => 0
  | n + 2 => peb (n + 1) + peb n + 1

/-! ## Round 1 statements

Prove each `Xk_stmt` as `theorem LeanCase.Proofs.Xk : LeanCase.Xk_stmt`
in its own file `LeanCase/Proofs/Xk.lean`. A statement that is false
cannot be proved: for it, prove `LeanCase.Proofs.Xk_refuted : ¬ LeanCase.Xk_stmt`
instead, and reach the main theorem another way. -/

def A1_stmt : Prop := ∀ h : Hedge, h.leaves = h.forks + 1

def A2_stmt : Prop := ∀ h : Hedge, (encode h).length = 2 * h.forks + 1

def A3_stmt : Prop :=
  ∀ (h : Hedge) (ts : List Tok) (st : List Hedge),
    run (encode h ++ ts) st = run ts (h :: st)

def A4_stmt : Prop := ∀ h : Hedge, decode (encode h) = some h

def A5_stmt : Prop := ∀ a b : Hedge, encode a = encode b → a = b

def A6_stmt : Prop := ∀ n : Nat, (fibTree n).forks = peb n

def A7_stmt : Prop := ∀ n : Nat, (fibTree n).leaves = peb n + 1

def A8_stmt : Prop := ∀ n : Nat, (fibTree (n + 1)).depth = n

def A9_stmt : Prop := ∀ h : Hedge, h.leaves ≤ 2 ^ h.depth

/-- Fibonacci hedges are dense: at least half the leaves of a full tree. -/
def A10_stmt : Prop :=
  ∀ n : Nat, 2 ^ (fibTree (n + 1)).depth ≤ 2 * (fibTree (n + 1)).leaves

/-- Main theorem of round 1. -/
def MAIN_stmt : Prop :=
  ∀ n : Nat,
    decode (encode (fibTree (n + 1))) = some (fibTree (n + 1)) ∧
    2 ^ (n / 2) ≤ (fibTree (n + 1)).leaves ∧
    (fibTree (n + 1)).leaves ≤ 2 ^ n

end LeanCase
