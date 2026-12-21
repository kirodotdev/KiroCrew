# Overrides and the agent sign-off

Read from SKILL.md's *Overriding a false positive or over-engineering* before you
post or propose an override, or fill a `Sensitive Change Review` record.

## Overriding a false positive or over-engineering

A **writer** of the repository may record a judgment that turns a lane green for
one head:

```
/ai-review override <fable|gpt|design|ux|first-principles|scope|all> <current-head-sha> <class>[ #N]: <reason, 20 to 500 characters>
```

Use `false-positive` or `not-applicable` for what follows; the other classes need an
issue or a link ([Risk release records](https://github.com/kirodotdev/KiroCrew/blob/main/docs/ci/ci-and-reviews.md#risk-release-records)).

`fable` is the Opus lane; `scope` is Security Scope Review. Decide it yourself —
do not ask — when all four hold:

1. You verified against the code that the finding is a false positive, or a
   demand the three questions judge disproportional (over-engineering).
2. The `rebutted` disposition with its evidence is already posted.
3. It is not a security, data-loss or corruption finding (any lane, including
   the ones the GPT lane fences), a crash, or a removed guard. A real one gets
   fixed. One you judge *not a defect* is never posted as this plain override:
   it goes out as an agent sign-off (next section) when the writer's grant is
   on record. Without a grant, draft the `> ` rationale and the one-line reason
   and ask a writer to verify and post it.
4. Your account has write access. Otherwise (an outside author) post the
   disposition and ask a maintainer, with the one-line reason ready to paste.

The record is scoped to a lane and a head, not to a finding: it clears every
BLOCK that lane posted on this head. Post it only when each of those BLOCKs
meets these conditions, and name each one in its own disposition first.

Start the reason with `agent:` so a reader can tell it from a person's ruling,
and post it with `gh pr comment <n> --body "<the command>"`, naming one lane
(`all` only when one ruling covers every lane). It binds that SHA alone: a
new push needs a fresh judgment. Fork lanes honour it like same-repo ones (the
handler re-runs the bound fork lane run), and PR Readiness counts this lane's
same-head BLOCKs posted before the record as adjudicated: the only same-head exit,
better than a new head. **Report
every override** (lane, span, SHA, reason) in the Phase 4 report.

### A known owner decision: write it before the push

When a lane will BLOCK on a decision the owner already made (local review found it, and the ruling is on record):

1. Before the push, draft the disposition and the override text with `<new-head>` as a placeholder.
2. Push.
3. Read the new head with `git ls-remote origin <branch>` and put that SHA in the text.
4. Wait for that lane to publish its verdict on the new head.
5. If every BLOCK it raised is the decided one, post the disposition, then the override. A BLOCK the ruling does not cover gets its own triage first.
6. Never post it before the lane publishes: the override clears the whole lane on that head, so a lane that sees it first skips its review and hides any other finding.

## Agent sign-off

This section covers two records only: an override for a finding that condition 3
above excludes, and the author's `## Sensitive change review` comment. The plain
override above keeps its unlabelled `agent:` reason. You may post these two from
the writer's account only as a labelled agent sign-off, so the record never says
the writer decided in person. The override handler and the Sensitive Change
checker read the label and refuse a wrong one. The rules are in the repository's
`docs/ci/ci-and-reviews.md` (*Agent sign-off*).

**Before either record, all of these hold:**

- **The grant is on record.** A dated decision entry on the repository's default
  branch holds the line `Agent sign-off grant: @<login>` for the account you post
  from. The default branch is not always the PR's base; fetch it, then find the
  entry:
  `git grep -nE '^Agent sign-off grant: @<login>$' refs/remotes/origin/<default-branch> -- 'docs/decisions/2*.md'`.
  No entry means no sign-off: draft the record, give the writer its file and the
  one command that posts it, and report the PR as waiting on them. A request to
  run this loop is not a grant, and neither is a chat message.
- **It is that writer's own PR, in this repository.** A fork PR and lane `all`
  are refused by the handler; do not try them.
- **No approval stands on the PR and auto-merge is not armed**, read before and
  after you post. An approval given before the record did not read it. If either
  holds before you post, the writer posts the record. If an approval landed while
  you posted, say so first in the report, name the approver, and do not arm
  auto-merge until that person approved again.

**The label** is two lines of their own in the comment, the first hidden:

```
<!-- agent-signoff on_behalf_of=<login> grant=https://github.com/<owner>/<repo>/blob/<default-branch>/docs/decisions/<entry>.md -->
Agent sign-off on behalf of @<login>.
```

`<login>` is the comment's own author. Write the label once, exactly: a second
marker, a misspelt one or one that names another account refuses the whole
comment. Never post either of these two records without it: an unlabelled
comment is read as the writer's own decision.

**A security-class override.** For a security, data-loss or corruption finding,
a crash or a removed guard that you verified is NOT a defect:

- A real defect in code this PR adds or changes is fixed, with a test that is red
  before the fix. No grant covers overriding one.
- The evidence is on the PR first, for **every** BLOCK the lane holds on this
  head, because the record clears them all: each `rebutted` disposition gives the
  code path, the input that would have to reach it, and the test or run that
  shows it does not. A lane with one BLOCK you cannot answer gets no record.
- The command is the comment's first line, with one lane, the full current head
  and class `false-positive` or `not-applicable`; the label follows it. Post it
  with `gh pr comment <n> -F <file>`.
- Read back that the bot recorded it (`## Agent sign-off recorded`), and report
  it the same turn, first in the report: lane, span, SHA, class, reason, link.

**The Sensitive Change record.** The gate stays red until the filled template
for the current head is on the PR:

- **The gate asks for it.** Open the run behind the check: workflow
  `sensitive-change-review.yml`, event `pull_request_target`, this PR's current
  head, latest attempt. Its log ends with `Sensitive path changed without a
  reasoning template for this head.` A same-named check from another workflow is
  not the gate. A run that fails with any other line wants no record. Rerun the
  failed job once without pushing, as described in
  [Before you rerun a red test](rerun-red.md). If it fails the same way again,
  report the line and stop rerunning it. The sticky comment only supplies the
  template and can be older than the run.
- **Every answer is evidence from this head.** Each line cites something you ran
  or read on the current head: the rule that changed, before and after, the
  worst case, the sandbox evidence, the no-regression runs, and how to undo it.
  Leave an answer you cannot back to the writer; never post a partial record.
- **It goes last.** A push resets the record, so post it once every other lane
  on the head is green or answered. `PR Readiness` folds this check in and stays
  red until the record lands, so do not wait for it. Put the label above the
  template heading, keep the `Head commit:` line with the full SHA, post it with
  `gh pr comment <n> -F <file>`, then read `Sensitive Change Review` and
  `PR Readiness` and confirm both turn green.
- Report it the same turn, with the comment link.

An agent sign-off is never an approval. You never post the reviewer's approval
form of the record, never approve, and never merge: merging still needs another
maintainer's approval. Nothing in CI checks that anyone read the record or when
an approval arrived, so the order above is yours to keep.
