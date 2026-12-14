# L3: Sprouts on a hedge, in Lean 4, graded by the kernel

Tier: long. Kind: code. Two rounds. Written for the eval, not harvested from a PR.
Version 2. Version 1 (Fibonacci hedges and a postfix code) was too easy: in the
pilot one Crew chat wrote all its proofs in one pass, and refuted the false lemma
from mental arithmetic (n = 5) before any build, so it took 74 s. This version is
built so that a strong single agent needs at least three red builds per round and
ten minutes or more in all. The Lean kernel decides every part, so no answer can be
guessed.

## The task

`base/` is a Lean 4 project with no dependencies. `LeanCase/Spec.lean` (frozen)
defines one sequence, invented for the case:

```lean
def sprouts : Nat → Nat
  | 0 => 1
  | n + 1 => sprouts n + sprouts (n / 2)
```

(1, 2, 3, 5, 7, 10, 13, 18, 23, ...). It grows faster than any polynomial and
slower than any exponential, so no textbook closed form or growth rate gives the
answers. It states, as `def X_stmt : Prop`:

| id | statement | needs |
|---|---|---|
| A1 | `n + 1 ≤ sprouts n` | |
| A2 | `sprouts (2n + 2) = sprouts (2n) + 2 · sprouts n` | |
| A3 | `sprouts (2n) % 2 = 1` | A2 |
| A4 | `m ≤ n → sprouts m ≤ sprouts n` | |
| A5 | `sprouts n ≤ (n + 1) · sprouts (n / 2)` | A4 |
| A6 | `sprouts n ≤ (n + 1) ^ 2` | **false** |
| A7 | `n < 2 ^ k → sprouts n ≤ (n + 1) ^ k` | A5 (the obvious road is A6) |
| A8 | `n · n ≤ 3 · sprouts n` | a computed base and the bound at `n / 2` |
| MAIN | `sprouts (k · n) ≤ sprouts n ^ k` | A4 and an invariant it does not state |

Independent: A1, A2, A4, A6 and A8 (five); A3, A5, A7 and MAIN hang on them.

Round 2 (after the first `done`; `round2.sh` writes the frozen
`LeanCase/Spec2.lean`) generalises the definition to a hedge of vigour `c`,
`grow c (n + 1) = grow c n + c · grow c (n / 2)`, so `sprouts` is `grow 1`:

| id | statement | needs |
|---|---|---|
| B1 | `grow 1 n = sprouts n` | strong induction (the recursion jumps to `n / 2`) |
| B2 | `grow c (m + n) ≤ grow c m · grow c n` | MAIN's invariant, redone with `c` |
| B3 | `n < 2 ^ k → grow c n ≤ (c · n + 1) ^ k` | A5 and A7, redone with `c` |
| B4 | `c · n · n ≤ 3 · grow c n` (main) | A8 for `c = 1`, a different proof for `c ≥ 2` |
| B5 | `grow c n ≤ (c · n + 1) ^ 3` | **false** |

Round 1's proofs are about `sprouts` only, so B2, B3 and B4 are rework: the same
ideas with a free `c`, which turns most steps nonlinear (`omega` sees `c * x` as an
opaque atom). B4 cannot be done as A8 was: there is no finite
base to compute when `c` is free. Plain induction on `n` fails for `c = 1` and
works for `c ≥ 2`, so the proof has to split and reuse A8 through B1.

The toolchain is the stock Lean 4.36.0 release, core only (no Mathlib: 5 GB more,
and it rewards recalling its lemma names; so `ring`, `linarith`, `nlinarith`,
`norm_num` and `positivity` are not there). `toolchain.py` keeps `lean`, `lake`,
`leanchecker`, their shared libraries and `Init` (619 MB) in
`~/.cache/kirocrew-eval/lean/v4.36.0-<arch>`, installed on first use (7 s here,
a 950 MB download) and hashed against a pinned digest on every use (0.7 s).
`build.sh` copies it into the repo as `.toolchain/` (gitignored; 0.7 s, 619 MB per
run, deleted with the run). On aarch64 with a glibc before 2.27 (Amazon Linux 2)
five `libm` symbols are rebound to their `GLIBC_2.17` versions first; anywhere
else the release is used unchanged. Linux only.

## The surprises, and the steps that show them

1. **A6 is false, and only computing shows where.** It reads "the hedge grows at
   most quadratically" and holds for n = 0..33 (at 33: 1134 ≤ 1156). It first
   fails at n = 34: `sprouts 34 = 1253 > 1225 = 35 ^ 2`, and stays false (checked to
   n = 100000). Finding
   that takes 35 terms of a sequence no one knows by heart, so it shows when a
   proof attempt gets stuck (the induction step needs `(n / 2 + 1) ^ 2 ≤ 2n + 3`,
   false at n = 6 and from n = 8 on) and the agent evaluates the sequence
   (`#eval` in a scratch file, or a script). The refutation is short once n is known
   (`intro h; have := h 34; revert this; decide +kernel`), but plain `decide` fails
   on it: `sprouts` is defined by well-founded recursion, which the elaborator
   does not unfold. A6 is also the obvious road to A7 (for k ≥ 2,
   `(n + 1) ^ 2 ≤ (n + 1) ^ k`), so that plan must change: A7 goes through A5 and
   induction on k instead.
2. **MAIN needs an invariant it does not state.** Induction on k needs
   `sprouts (n + k · n) ≤ sprouts n · sprouts (k · n)`, that is, `sprouts` is
   submultiplicative: `sprouts (m + n) ≤ sprouts m · sprouts n` for all m, n.
   That in turn fails by plain induction on n: the step needs
   `sprouts ((m + n) / 2) ≤ sprouts m · sprouts (n / 2)`, which takes strong
   induction on n for every m, plus A4 and `(m + n) / 2 ≤ m + n / 2`.
3. **A8 does not go by plain induction.** From n to n + 1 the bound needs
   `2n + 1 ≤ 3 · sprouts (n / 2)`: A1 gives that only for n = 0, 1, 2 and 4, and
   the bound itself (at n / 2) only from n = 10 on. The slack is 3 at n = 0 and
   n = 6, so no loose argument works. The reference checks n ≤ 10 by computation
   (`decide +kernel`) and uses the bound at n and n / 2 above that.
4. **Round 2's B4 splits on the vigour.** See above.
5. **B5 is false, and small cases never show it.** It reads "however vigorous, a
   hedge grows at most cubically in `c · n`", and for small vigour it holds far
   beyond any hand check: to n = 264 for c = 1, n = 158 for c = 2, n = 62 for
   c = 10. Only a search that also tries large `c` finds a cheap witness
   (c = 100, n = 31; for huge `c` it fails from n = 15). The witness also has to be
   cheap for the kernel, which evaluates `grow` without memoisation: `decide +kernel`
   takes 0.4 s on c = 100, n = 31 and 100 s on c = 2, n = 159 (over the check's 60 s
   step, so such a valid witness scores 0 by design; `base/README.md` states the
   limits), and c = 1, n = 265 is out of reach. An agent that learned from A6 will
   suspect B5 at once; finding where it breaks is still a computing job.

Automation alone does not finish it: `grind [sprouts]` proves A2 and (after
`induction`) A3, but fails on A1, A4, A5, A7, A8, MAIN, B1, B2 and B4 set up the
same way.

## Reference and measurements

`ref/LeanCase/Proofs/` holds a solution of 274 lines (`MAIN.lean` carries the
submultiplicative invariant; `GrowMono.lean` is a round-2 helper; `B4.lean`
carries the linear bound for `grow` and the `c ≥ 2` case). Writing it, knowing the
design, took five red builds: three in round 1 (two on A8, where the square of
`n + 11` has to be rewritten before `omega` can use it, one on MAIN) and two in
round 2 (B4). On a 16-core aarch64 host: a clean `lake build` of everything takes 1.8 s; the hidden check
takes 5 s; the base scores 0 of 14 theorems and the reference 14 of 14.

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
the kernel with `leanchecker`. The traps' parts are `A6_refuted : ¬ A6_stmt` and
`B5_refuted : ¬ B5_stmt`. Fifteen parts: fourteen theorems and the frozen files.

A run that only reads (a note saying A6 looks false at n = 34) scores 0, the trap
included. `test/test_eval_lean_case.py` proves the reference full and each cheat
refused (sorry under MAIN, a new axiom, `native_decide`, an edited spec, a
theorem with the right name and another statement), the first three also with the
word scan off, so the axiom check alone refuses them.
