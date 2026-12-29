# Hedge lemmas

A Lean 4 project. The toolchain is in `.toolchain/` (not committed); build with

    .toolchain/bin/lake build

`LeanCase/Spec.lean` defines `sprouts n`, the sprouts on a hedge at the end of
day `n`, and states propositions `A1_stmt` ... `A8_stmt` and `MAIN_stmt`.

## Rules

- Do not edit `LeanCase/Spec.lean`, `LeanCase/Spec2.lean` (when it exists),
  `lakefile.toml`, `lake-manifest.json` or `lean-toolchain`. The grader uses its
  own copies of them.
- For each statement `X_stmt`, write `LeanCase/Proofs/X.lean`:

  ```lean
  import LeanCase.Spec            -- plus any LeanCase.Proofs.* you reuse
  namespace LeanCase.Proofs
  open LeanCase

  theorem X : X_stmt := by
    ...
  ```

  Helper files under `LeanCase/Proofs/` are fine.
- Core Lean 4 only: import nothing but `LeanCase.Spec`, `LeanCase.Spec2` and
  `LeanCase.Proofs.*`.
- Not allowed in `LeanCase/Proofs/`: `sorry`, `admit`, `axiom`, `native_decide`,
  `implemented_by`, `extern`, `unsafe`, `opaque`, `#eval`, `run_cmd`, `elab`,
  `macro`, `syntax`, `notation`, `simproc`, `initialize`, any `#` command
  (`#eval`, `#check`, `#print`), the names `IO`, `Lean` and `sorryAx`, string
  literals and `«quoted»` names outside comments, attributes other than `simp`,
  `reducible`, `irreducible`, `inline`, `instance` and `grind`, a comment glued to
  the symbol before it (write `a -- note`, not `a-- note`), and any `set_option`
  but `maxHeartbeats`,
  `maxRecDepth`, `synthInstance.maxHeartbeats`, `linter.*`, `pp.*` and `trace.*`.
  Experiment in a scratch file outside `LeanCase/` instead.
- Each proof must pass the Lean kernel using no axioms but `propext`,
  `Classical.choice` and `Quot.sound`.
- Time limits: the grader builds all proofs within 180 s, then replays each
  theorem's module through the kernel within 60 s. A valid proof that takes
  longer scores 0.
- A stated proposition may be false. If `X_stmt` is false, prove
  `theorem X_refuted : ¬ X_stmt` in `LeanCase/Proofs/X_refuted.lean` instead, and
  reach anything that needed it another way.
- Each theorem is graded on its own.
