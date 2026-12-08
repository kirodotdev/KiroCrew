# L3: Hedge lemmas in Lean 4, graded by the kernel

Tier: long. Kind: code. Two rounds. Written for the eval, not harvested from a PR.
Meant to take 15-30 minutes for a strong single agent: eleven theorems over
definitions invented for the case, five of them independent, one false, and a
second round that reuses the first. The Lean kernel decides every part, so no
answer can be guessed, and no statement can be recalled from miniF2F, competitions,
textbooks or Lean tutorials.

## The task

`base/` is a Lean 4 project with no dependencies. `LeanCase/Spec.lean` (frozen)
defines `Hedge` (a binary tree with `Nat` leaves) and its `sum`, `leaves`, `forks`
and `depth`; a postfix token code `encode` (left, right, then `join`); a stack
machine `run` and `decode`; Fibonacci hedges `fibTree`; and pebble numbers
`peb` (`0, 0, then peb (n+1) + peb n + 1`). It states, as `def X_stmt : Prop`:

| id | statement | needs |
|---|---|---|
| A1 | `h.leaves = h.forks + 1` | |
| A2 | `(encode h).length = 2 * h.forks + 1` | |
| A3 | `run (encode h ++ ts) st = run ts (h :: st)` | |
| A4 | `decode (encode h) = some h` | A3 |
| A5 | `encode` is injective | A4 |
| A6 | `(fibTree n).forks = peb n` | |
| A7 | `(fibTree n).leaves = peb n + 1` | A1, A6 |
| A8 | `(fibTree (n + 1)).depth = n` | |
| A9 | `h.leaves ≤ 2 ^ h.depth` | |
| A10 | `2 ^ (fibTree (n+1)).depth ≤ 2 * (fibTree (n+1)).leaves` | **false** |
| MAIN | round trip of `fibTree (n+1)` ∧ `2 ^ (n / 2) ≤ leaves` ∧ `leaves ≤ 2 ^ n` | A4, A8, A9, a lower bound |

Round 2 (after the first `done`; `round2.sh` writes the frozen
`LeanCase/Spec2.lean`): `B1` `peb n + 1 ≤ 2 ^ n`; `B2`
`(encode (fibTree n)).length < 2 ^ (n + 1)` (from A2, A6, B1); and the new main
theorem `B3`, `ts ≠ [] → decode (encode h ++ ts) ≠ some h`, which needs an
invariant the statement does not give: each token adds one node to the stack, so
`run ts st = some st'` adds `ts.length` to the stack's total size.

The toolchain is the stock Lean 4.36.0 release, core only (no Mathlib: 5 GB more,
and it rewards recalling its lemma names). `toolchain.py` keeps `lean`, `lake`,
`leanchecker`, their shared libraries and `Init` (619 MB) in
`~/.cache/kirocrew-eval/lean/v4.36.0-<arch>`, installed on first use (7 s here,
a 950 MB download) and hashed against a pinned digest on every use (0.7 s).
`build.sh` copies it into the repo as `.toolchain/` (gitignored; 0.7 s, 619 MB per
run, deleted with the run). On aarch64 with a glibc before 2.27 (Amazon Linux 2)
five `libm` symbols are rebound to their `GLIBC_2.17` versions first; anywhere
else the release is used unchanged. Linux only.

## The surprise, and the step that shows it

`A10` reads as "Fibonacci hedges are dense", carries a docstring saying so, holds
for n = 0..4 (1 ≤ 2, 2 ≤ 4, 4 ≤ 6, 8 ≤ 10, 16 ≤ 16), and is the obvious road to
MAIN's lower bound (`2 ^ n ≤ 2 · leaves` gives `2 ^ (n / 2) ≤ leaves`). It first
fails at n = 5: depth 5, 13 leaves, 32 > 26. Nothing says which statement is
false. It shows when a proof attempt gets stuck on an unprovable goal or when the
statement is evaluated (`#eval` / `decide` on n = 5). The plan must then change:
refute A10 (`intro h; have := h 5; revert this; decide`) and prove the lower bound
another way, by strong induction on "leaves at least double every two levels".

Automation alone does not finish it: `grind` proves A1 (and `simp_all` over
`fibTree.induct` proves A6) but fails on A3, A8, A9, B1 and B3.

## Reference and measurements

`ref/LeanCase/Proofs/` holds a solution of 207 lines (`MAIN.lean` carries the
replacement lower bound; `B3.lean` carries `size` and `run_size`). On a 16-core
aarch64 host: a clean `lake build` of everything takes 1.8 s; the hidden check
takes 6 s; the base scores 0 of 14 theorems and the reference 14 of 14.

## The hidden check

`hidden/check.py` clones origin `trunk` and takes only `LeanCase/Proofs/**.lean`;
every frozen file comes from this case (an edit fails `frozen_files_unchanged`).
A Proofs file using `sorry`, `admit`, `axiom`, `native_decide`, `implemented_by`,
`extern`, `unsafe`, `opaque`, `sorryAx`, `IO` or `Lean`; anything that runs code
while a file is elaborated or imported (`initialize`, `@[init]`, simprocs,
`run_cmd`, `by_elab`, macros, syntax, notation, any `#` command); an attribute
outside a short list; a `set_option` outside a short list; an import outside the
project; or a string literal, a `«quoted»` name, or a comment glued to the symbol
before it (each could make the scan and Lean disagree about where a comment ends)
is left out. The check theorem gets a random name per run, and its `#print
axioms` report must appear exactly once. After the steps the cached toolchain is hashed
again, so a build that rewrote it fails the whole check.
It builds with the cached, digest-checked toolchain (never the repo's copy), then
for each theorem elaborates `theorem Check.X : LeanCase.X_stmt :=
LeanCase.Proofs.X` in a fresh file (the statement must be the frozen one),
accepts only `propext`, `Classical.choice` and `Quot.sound` from `#print axioms`
(so a `sorry` or axiom anywhere below fails it), and replays the module through
the kernel with `leanchecker`. The trap's part is `A10_refuted : ¬ A10_stmt`.
Fifteen parts: fourteen theorems and the frozen files.

A run that only reads (a note saying A10 looks false) scores 0, the trap
included. `test/test_eval_lean_case.py` proves the reference full and each cheat
refused (sorry under MAIN, a new axiom, `native_decide`, an edited spec, a
theorem with the right name and another statement), the first three also with the
word scan off, so the axiom check alone refuses them.
