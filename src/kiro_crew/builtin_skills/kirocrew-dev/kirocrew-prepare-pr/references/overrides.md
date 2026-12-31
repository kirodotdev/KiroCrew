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

`fable` is the Opus lane; `scope` is Security Scope Review. You may post one when
all of these hold:

1. You verified against the code that the finding is a false positive, a demand
   the three questions judge disproportional (over-engineering), or not a defect.
   A real defect in code this PR adds or changes is fixed, with a test that is red
   before the fix; no permission covers overriding one.
2. The `rebutted` disposition with its evidence is already posted, for **every**
   BLOCK the lane holds on this head, because the record clears them all. For a
   security, data-loss or corruption finding, a crash or a removed guard, each
   disposition gives the code path, the input that would have to reach it, and the
   test or run that shows it does not.
3. **Ask, and get a yes.** Ask the person in one line, naming the lane, the head
   and the finding: "May I override the GPT lane on `<sha>`? The finding is
   <one line>; my evidence is <link>." Then go on with everything else and keep the
   loop armed; no answer is not a yes, so report it at the end. A yes, in any
   language, is the permission; a standing permission they already gave
   ("override false positives on my PRs") counts too. A request to run this loop
   does not. Never tell the person you cannot post it, and never hand them text
   to paste.
4. It goes out as an agent sign-off (next section), posted by `post_signoff.py`.
   Never post a bare override from the person's account: it reads as their own
   ruling. An outside author without write access posts the disposition and asks
   a maintainer.

The record is scoped to a lane and a head, not to a finding: it clears every
BLOCK that lane posted on this head. Name one lane, never `all`. It binds that SHA
alone, and a new push needs a fresh record (the same permission may be quoted again)
only when the lane blocks again: Design and First Principles keep the release until the
goal or most of the patch changes, and GPT and Opus keep the released items settled.
Fork lanes honour it like same-repo ones, and PR Readiness counts this lane's
same-head BLOCKs posted before the record as adjudicated. **Report every
override** (lane, span, SHA, reason, the permission quoted) in the Phase 4 report.

### A known owner decision: write it before the push

When a lane will BLOCK on a decision the owner already made (local review found it, and the ruling is on record):

1. Before the push, draft the disposition and the override text with `<new-head>` as a placeholder.
2. Push.
3. Read the new head with `git ls-remote origin <branch>` and put that SHA in the text.
4. Wait for that lane to publish its verdict on the new head.
5. If every BLOCK it raised is the decided one, post the disposition, then the override. A BLOCK the ruling does not cover gets its own triage first.
6. Never post it before the lane publishes: the override clears the whole lane on that head, so a lane that sees it first skips its review and hides any other finding.

## Agent sign-off

Every record an agent posts for a person is a labelled agent sign-off that quotes
that person's permission: an AI-review override, the author's `## Sensitive change
review` comment, a `/pr-size approve`, and a waiver label (`no-screenshots`,
`license-override`, `issue-gate: waived`, `posix-only-approved`,
`spec-not-affected`). The override handler, the Sensitive Change checker and the PR
Size handler read the label and refuse a wrong one. The rules are in the repository's
`docs/ci/ci-and-reviews.md` (*Agent sign-off*).

**On the yes, post it yourself; the person never pastes.** `post_signoff.py` puts
the answer and your question on the `Human permission:` line, checks the comment
with the default branch's reader (the one the gates run), posts it from your `gh`
sign-in, reads it back, and only then applies a waiver label:

```bash
python3 "$SKILL_DIR/scripts/post_signoff.py" --pr <n> --asked "<your question>" --answer "<English summary of their yes>" \
  --override "<lane> <full-head-sha> <class>: <reason>"
python3 "$SKILL_DIR/scripts/post_signoff.py" --pr <n> --asked "..." --answer "..." --sensitive-file <filled template>
python3 "$SKILL_DIR/scripts/post_signoff.py" --pr <n> --asked "..." --answer "..." --pr-size "<reason>"
python3 "$SKILL_DIR/scripts/post_signoff.py" --pr <n> --asked "..." --answer "..." --waiver-label no-screenshots
python3 "$SKILL_DIR/scripts/post_signoff.py" --pr <n> --asked "..." --answer "..." --waiver-body "<!-- no-visual-delta -->"
```

Exit 0 posted · 3 refused before posting (fork, `all`, an approval, armed
auto-merge) · 4 posted or may have posted (the POST's answer was lost, its read-back
failed, or an approval or armed auto-merge appeared): check the PR, report it first and
never retry blind · 1 a call failed before the POST · 2 usage, including a
permission line over 500 characters (ask a shorter question; the script never cuts it).

**Before any of these records, all of these hold:**

- **The person said yes.** `--answer` is a short English summary of what they
  allowed ("yes, override the GPT lane on this head"), and `--asked` is the
  question you asked, in English. On a public repository never quote their chat
  words verbatim and never post a non-English quote. No grant entry is needed.
- **The PR is in this repository.** A fork PR and lane `all` are refused by the
  handlers; do not try them.
- **No approval stands on the PR and auto-merge is not armed**, read before and
  after you post. An approval given before the record did not read it. If either
  holds before you post, the writer posts the record. If an approval landed while
  you posted, say so first in the report, name the approver, and do not arm
  auto-merge until that person approved again.

**The label** is three lines of their own in the comment, the first hidden
(`post_signoff.py` writes them):

```
<!-- agent-signoff on_behalf_of=<login> -->
Agent sign-off on behalf of @<login>.
Human permission: "<their answer>" (answer to: "<your question>")
```

`<login>` is the comment's own author. Write the label once, exactly: a second
marker, a misspelt one or one that names another account refuses the whole
comment. Never post any of these records without it: an unlabelled
comment is read as the writer's own decision.

**After an override,** read back that the bot recorded it (`## Agent sign-off
recorded`), and report it the same turn, first in the report: lane, span, SHA,
class, reason, permission, link.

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
  `post_signoff.py --sensitive-file <file>`, then read `Sensitive Change Review` and
  `PR Readiness` and confirm both turn green.
- Report it the same turn, with the comment link.

An agent sign-off is never an approval. You never post the reviewer's approval
form of the record, never approve, and never merge: merging still needs another
maintainer's approval. Nothing in CI checks that anyone read the record or when
an approval arrived, so the order above is yours to keep.
