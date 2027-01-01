# Decisions

A record of product and design decisions a person on the team made. It exists
so that nobody — a human, a review lane, the nightly tester, an agent — undoes
one by accident while fixing something else.

A decision record is history, so an entry may cite the pull requests, issues,
commits and dates it rests on. That is the one place in `docs/` where such
citations belong; this front page states the rules in present tense and carries
none.

Two homes, one boundary. [`request-for-change/`](../request-for-change/README.md)
holds the design of a large or contested change and the debate around it; an
entry here holds one settled outcome — a label, a placement, a behaviour — in a
few lines, so it can be grepped before a change and never edited after. The
`recorded-decisions-are-not-regressions` rule and issue triage read only this
directory: a decision an RFC settles is protected here only once it also has an
entry.

## Rules

1. **One file per decision**, named `YYYY-MM-DD-<slug>.md`, where the date is the
   day the decision was made. The directory holds this README and flat regular
   `*.md` entries and nothing else; the gate refuses anything else.
2. **Entries are immutable.** An entry is never edited, renamed or deleted.
   `scripts/check_decisions_history.py` enforces this in Fast Gate (the
   `decision-ledger-history` step of its `source-gates` job): every entry present at the base of a pull
   request must exist at its head byte-identical. An entry dated before 2027-01-08 may gain
   a missing `Summary:` line once. New entries need exactly one nonempty `Summary:`
   line in the header. A duplicate, empty or wrapped summary fails at any date.
   A missing summary only warns for entries dated before 2027-01-08.
   This README is free to change.
3. **A change of mind is a new entry** that names the one it replaces on a
   `Supersedes:` line. It is written by a maintainer, or quotes one, and it
   ships in its own pull request: the `recorded-decisions-are-not-regressions`
   rule blocks that PR by design, and a maintainer's override is what lets it
   land. The same
   path corrects a typo or a wrong date in a shipped entry: a superseding entry
   may exist solely to fix wording, and says so in its `Why`.
4. **An agent never decides.** An agent may add an entry only when it records
   a decision a human made, names that human, and links the on-record artifact
   that carries the decision — an issue, a pull-request comment or a commit. A
   private conversation is not evidence: the person restates the decision on
   the pull request that adds the entry, and the entry cites that comment. The
   person is a maintainer listed in `MAINTAINERS.md`; anyone else's statement
   is a proposal until a maintainer restates it.
5. **An entry outranks a report.** A friction report, an AI-review finding, a
   failing expectation in a test, or a first-time-user observation that collides
   with an entry is not a bug. It is a feature request against a settled
   decision: link the entry by its file path and leave it to a maintainer, who
   either closes it as decided or changes the decision the one way it can be
   changed — a dedicated pull request carrying the superseding entry, merged
   with a maintainer override of the reviewer rule. No fix is made from the
   report itself. The entry's path is its one canonical
   thread: a search for it across issues lists every report that collided with
   the decision, so a decision that keeps drawing reports stays countable for
   the maintainer who could supersede it. Issue triage checks this directory before investigating an
   issue (the Issue Radar crew brief and Investigate prompt both say so), and
   the `recorded-decisions-are-not-regressions` rule in `AUTOSDE.yaml` holds
   reviewers to it. An entry outranks a report that contradicts it; a report that
   the product does not match an entry is a bug, and the entry is its spec.
6. **Grep this directory before changing any user-facing label, wording,
   placement or behaviour.** A pull request that reverses an entry without a
   superseding entry is a regression and is blocked.

## Entry format

```
# <Decision in one sentence>

Summary: <one or two sentences on one line, with the words people search for>
Decided by: <name and role>
Date: YYYY-MM-DD
Supersedes: <file>            (optional)

## Decision
One sentence.

## Why
Only what is true and was said at the time.

## Evidence
Links to the pull requests, issues and commits that carry the decision.
```

## Entries

Each entry carries its own summary, on the `Summary:` line of its header. There
is no list to add a row to. Look in two steps, from the repository root; the
commands are the same in bash, PowerShell and `cmd`.

1. **Read the summaries.** This prints all of them, oldest first:

   ```
   git grep "^Summary: " -- "docs/decisions/2*.md"
   ```

   That is a long read, so narrow it to a topic, with one `--and -e` per word:

   ```
   git grep -iF -e "Summary: " --and -e "sidebar" -- "docs/decisions/2*.md"
   ```

2. **Search the full text of every entry**, because a summary can leave out the
   word you know. Try the label, the setting key and the everyday word:

   ```
   git grep -ilF -e "sidebar" -e "session list" -- "docs/decisions/2*.md"
   ```

Before you rely on an entry, run step 2 with its file name as the word. A later
entry that names it on a `Supersedes:` line has changed it.
