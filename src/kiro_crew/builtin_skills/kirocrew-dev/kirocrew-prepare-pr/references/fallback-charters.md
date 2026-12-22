# Fallback local-review charters

Use these ONLY when `local_review.py` exits 40 (a parity failure: a reviewer
workflow no longer has the shape the extractor reads). They are hand-written
paraphrases of CI's contracts and may have drifted; the extracted brief is the
default. Say so with the WARNING line from `references/local-review.md`, and fix the
extractor. Not when the failure says the running copy is not the base commit's
copy: run the base copy it names instead.

- **`gpt`** — read the `BLOCK BAR` / `BUDGET` sections of `.github/review-prompts/gpt-review-core.md` and the `OUTPUT STYLE` section of `.github/review-prompts/gpt-output-contract.md`, which `.github/workflows/codex-review.yml` splices into its prompt. Charter: reachable correctness/security failures, data loss, crashes/hangs, permission-boundary regressions, cross-OS breakage, with a **report-ALL** budget — every qualifying finding in one review, never staged across rounds.
- **`opus`** — read `.github/workflows/claude-review.yml` with the prompts it reads, `.github/review-prompts/opus-discovery.md` and `opus-validate.md`, **and, decisively, the BASE-ref `AUTOSDE.yaml` + `website/AUTOSDE.yaml`**, plus `AGENTS.md`. Every finding completes a consequence chain (cause → mechanism → consequence) or is dropped. **BLOCK on** a `blocking: true` AUTOSDE rule matching a changed file, or any defect with a stated trigger and an observable wrong outcome (a security hole, a crash/data-loss/corruption bug, a removed guard with no replacement, wrong behaviour on the normal path). Budget: **≤5 BLOCKING**, each with a `Trigger:` and an `Outcome:`.
- **`ux`** — read the two `prompt:` blocks of `.github/workflows/ux-review.yml`. Stage 1 is a blind read: a subagent sees only the screenshots and says what each element seems to be and whether it would dare click it. Stage 2 judges the diff, the body and that blind read; a user-visible control no screenshot shows is an evidence gap.
- **`first-principles`** — read `.github/review-prompts/first-principles.md` and the `prompt:` block of `.github/workflows/first-principles-review.yml`. Charter: is each capability needed, does an existing mechanism already do it, and does a fix reach the root cause.
- **`design`** — read the `prompt:` block of `.github/workflows/design-review.yml`. Charter: does the whole change fit its stated scope and the rendered evidence.
- **`security-scope`** — read `.github/review-prompts/security-scope.md` and the `prompt:` block of `.github/workflows/security-scope-review.yml`. Charter: propose candidate rows for any command or flow the change newly denies; each row is a finding to answer.
