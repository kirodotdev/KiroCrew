# Writing and recording dispositions

Moved verbatim from the kirocrew-prepare-pr `SKILL.md` core.

## What must be answered

**What must be answered:**

- A **BLOCK** from the **whole-design lanes** — Design, First Principles, UX: every Blocker, each with its own `target=design` / `target=first-principles` / `target=ux` comment naming its `span=`. It blocks readiness. `pr_findings.py` prints each item with its `span=`, `Trigger:`, `Outcome:` and `Clears when:` line, above the line-level findings. A PASS, and every `Notes:` bullet, needs no reply.
- One-way-door concerns from Design Review — fix or justify in writing.
- Human review comments and inline threads.

**Whole-design lanes outrank line-level lanes in triage order.** Every round,
read the Design / First Principles / UX verdicts first, decide the shape the round
ends with, then triage GPT/Opus findings against that shape.

**Per concern, individually.** Never one blanket line for a batch. Reply in the
thread when it is a thread, as a PR comment when it is a top-level bot verdict, and
resolve what you addressed.

## Review rounds

The GPT and Opus lanes remember what they reviewed (`docs/ci/ci-and-reviews.md`, *Review
rounds*). The comment ends with the round and what the run read.

- **First review:** the whole diff (GPT: eight passes). Its items are the list.
- **Later review:** it settles each open item in the code, then reads only what you
  changed. A new item on a part of your patch you did not touch (no changed line within
  10 lines) does not block, unless it is about security, a crash, data loss or a removed
  guard.
- **From round 3:** a GPT finding on a rule with `blocking: true` no longer blocks for the
  flag alone. The adjudicator weighs its harm against the fix, except for a permission, an
  approval or the sandbox. Do not wait for it: fix or answer the finding in the round it
  comes up.
- **After round 5:** only those four classes block. Every other item is a `- LATER` line,
  but an open item in a file you did not change since the last review still blocks.
- **Rebase with nothing open:** no model runs and the verdict carries over.
- **Edited title or description:** GPT and Opus do not start over.

**Design and First Principles keep a pass.** They judge again when the goal changes (the
title, or the description above `## What changed`), or when you change more than 100
lines and more than half as many as the judged patch has. A maintainer's override
counts as a pass, so never ask for the same decision again after a push. After a `BLOCK`
they judge the next push in full. So write each fix below `## What changed`, and touch the goal text only
when the goal is different.

What to do:

1. Answer or fix **every** open item before you push. One push that closes the whole
   list costs one round.
2. Keep the push small. Each line you change is a line the next review can block on, so
   leave out cleanup nobody asked for.
3. Write `fixed` only when the code is fixed. Each lane opens the code, and an item that
   still fails stays open with the same id (`[R1-2]`).
4. For a `- LATER ...` line, no disposition is needed. Fix it when it costs a few lines
   in a file you already change. Otherwise list all of them in **one** follow-up issue
   before the merge, and name that issue in the report.

## Recorded decisions

The GPT lane gets the recorded decisions and running projects near your change, from the base
commit (`docs/ci/ci-and-reviews.md`, *Project memory*). `local_review.py` puts the same list
into the local GPT brief, under *Project memory*. Read it before you write code:

- When your change goes against a decision there, stop. Only a maintainer changes a
  decision, with an entry that supersedes it.
- When a lane reports a decided behaviour as a defect, rebut it with the path of the
  record and the sentence that decided it.
- When your change rests on a decision or an RFC, link its file in the description. The
  linked records come first in the list.

## Write the disposition for the ledger, not for a reader

The remote GPT lane's **ADJUDICATION LEDGER** keeps only the marker,
lines beginning `> `, and `- **title**` bullets: **twelve lines at most** per
comment. Put rationale in `> ` lines; other prose is for humans only.

- Rebut the finding's class with code evidence, not just its current location;
  a recorded tradeoff applies wherever that same class moves, not to new defects.
- For a security-class rebuttal, argue *not a defect*, not *disproportional*.
  Security/data-loss/corruption cannot converge by deferral or by accepting a
  real defect as too costly.

## Recording dispositions (Phase 3 step 3)

3. **Record dispositions.** For each fixed/rebutted GPT finding, post one comment
   beginning `<!-- ai-review-disposition target=gpt head=<prior-reviewed-sha> -->`.
   The `head=` scopes the ruling to the commit it judged, not the new fix SHA.
   Name its exact printed `span=<id>` on the `- **...**` title bullet or after the
   marker's closing `-->`, never inside `<!-- ... -->` (the marker must close right
   after `head=`, or the comment is malformed) and never in quoted evidence.
   Include outcome and rationale in `> ` lines, the outcome first
   (`> fixed in <sha>: ...`, `> Rebutted: ...`): `--rounds` reads only that line.

   ```text
   <!-- ai-review-disposition target=gpt head=<prior-reviewed-sha> -->
   - **<finding title>** span=<id>
   > fixed in <sha>: <what changed>
   ```

   **One comment covers exactly one lane, and one rationale covers exactly one finding.**
   Design, UX and First Principles use their own `target=` and one comment per item.

   `pr_status.py` and the server's `--disposition-gate` reject multiple spans,
   multiple finding-title bullets, cross-lane or nonexistent spans, or no span
   when that lane has live findings. Edit or delete an invalid comment, not code.
   A record that claims several `span=` findings also clears once you post a later
   one-finding comment for the same lane and each of its spans, one per bullet when
   findings share a span; a spanless one
   with several bullets still needs the edit. The readiness self-heal sweep picks it up within about 15 minutes, or run
   `gh workflow run pr-readiness.yml -f pr=<n> -f sha=<head>`.

   A disposition can downgrade repeats but never waives a new defect. Do not instruct
   the next reviewer, and never treat it as the current-SHA-scoped human override.
   Optional `self-added: yes`, `mechanism: <one line>` and
   `resolution: removed|narrowed|deferred ...` lines go right after the marker, OUTSIDE `> `.

## Phase 3 — Push & check

3. **Record dispositions.** One comment per lane and one rationale per finding,
   beginning `<!-- ai-review-disposition target=<lane> head=<prior-reviewed-sha> -->`.
   Read `references/dispositions.md` before you post one.

4. **Answer every open concern.** Enumerate what is outstanding, not just what is red:
   ```bash
   gh pr view <pr#> --json comments,reviews \
     --jq '(.comments[]|"COMMENT \(.author.login): \(.body[0:200])"),(.reviews[]|"REVIEW \(.author.login) [\(.state)]: \(.body[0:200])")'
   ```
   plus `pr_findings.py` for unresolved inline threads. Post a disposition for every
   item that is not a PASS and not already answered; resolve what you addressed.
