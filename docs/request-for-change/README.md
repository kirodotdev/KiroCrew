# Request for Change

Design documents for changes that are large enough, risky enough, or contested
enough to be worth writing down before building. An RFC here is a **proposal and
a record of a decision** — not a description of what the code does today. For
that, read the code, or the `status` field described below.

## Finding an RFC

Each document carries its own title, status and summary in its front matter. There
is no list to add a row to. Run these from the repository root; they are the same
in bash, PowerShell and `cmd`.

1. **List the titles with their status:**

   ```
   git grep -E "^(title|status): " -- ":(glob)docs/request-for-change/*-*.md"
   ```

2. **Search the summaries for a word:**

   ```
   git grep -iF -e "summary: " --and -e "sidebar" -- ":(glob)docs/request-for-change/*-*.md"
   ```

   If the matching line does not start with `summary:`, it is body text.

3. **Search the full text**, because a summary can leave out the word you know:

   ```
   git grep -ilF -e "sidebar" -e "session list" -- ":(glob)docs/request-for-change/*-*.md"
   ```

A status is verified against the code, definitions *and* callers, and against merged
PR history, never taken from the document's own claims. Documents are re-audited in
waves rather than all at once, so `last-audited` and `audited-at` are the freshness
signal: when they are far behind main, distrust the status and the summary.

An `implemented` document is one whose design landed whole and whose summary names
the spec that owns the shipped behaviour. A `superseded` one names its replacement — the
spec that records the retirement of a shipped feature, or the RFC that absorbed
a design before it was built.

## Implementation plans

[plans/](plans/README.md) holds the dated, task-by-task execution plans derived
from documents in this directory. A plan is the *how* and belongs beside the RFC
it executes; the RFC stays the *what* and the *why*. A plan's checkboxes are its
own progress record and are not a status source — read the RFC's `status` for
that, and read the plan's own head note for whether it is live or dormant.

## Front matter

Every document carries YAML front matter as the machine-readable record. The
prose header below it stays human-readable and carries the *why*; front matter
carries the *what*.

```yaml
---
title: Channel Plugin Architecture — shared runtime, channels as app extension points
summary: "What it changes, in one or two sentences, in the words people search for."
status: partial            # see vocabulary below
author: zezhexu
created: 2026-07-28
last-audited: 2026-08-03   # when status was last verified against code
audited-at: 0ab6ed48       # the commit it was verified against
doc-pr: 689                # the PR that merged this document
implementation-prs: [777, 1019, 1234]
tracking-issues: []
supersedes: []
superseded-by: []
---
```

`summary` is one line in double quotes, so a search finds it whole; a `"` inside
it is written `\"`.

Optional keys: `kind: framework` for docs that are policy
([version-compliance-framework.md](version-compliance-framework.md)) rather than a
reviewable change to a named component, and `revision:` where a document is
versioned across review rounds.

`last-audited` and `audited-at` exist because a bare `status: partial` rots
silently. If those two fields are far behind main, distrust the status.

### Status vocabulary

| Status | Meaning |
|---|---|
| `draft` | Proposed. Nothing built. |
| `accepted` | Design agreed and locked. Nothing built yet. |
| `in-progress` | Implementation is live in an open PR or an active branch. |
| `partial` | Some phases are on main; the rest are open. The prose status line names which. |
| `implemented` | Every phase is verifiably on main. |
| `superseded` | Replaced. `superseded-by` names the replacement. |
| `withdrawn` | Accepted, then dropped before implementation, with nothing replacing it. The body is kept for history; the prose status line names who dropped it and why. |

The First Principles review lane reads this field, from the **base** commit,
as the record of a product-shape decision: a change to a default, to what a
first-class loop, monitor, agent, skill or command does by default, or a
removal or replacement of a user-facing capability, must trace to a document
here whose status is one of `accepted`, `in-progress`, `partial` or `implemented`
(a closed set: `draft`, `superseded`, `withdrawn` and any undefined value are not a decision,
and a `partial` plan main deliberately diverged from does not cover the diverged
shape) -- or to a maintainer's
`/ai-review override first-principles <head>` on the PR. A PR that flips this
field, or ships the RFC beside the change, has proposed a decision, not
recorded one; see `docs/ci/ci-and-reviews.md`. That applies only to a new
product-shape item. A fix or tuning inside a shape an RFC here already covers
edits the RFC's wording in the same PR as the code; only a large change (see
CONTRIBUTING.md) goes RFC-first as its own PR.

`partial` is the most common status and the most dangerous one to read
carelessly — several documents here describe a plan that main only partly
follows, and two describe a plan main **deliberately diverged from**.

## Reading a `partial` or divergent RFC

Three failure modes are live in this directory. Each document's prose status line
calls out its own, but the patterns are worth knowing before you trust any of them:

1. **The plan was overtaken.** `rfc-resumable-subagent-sessions.md` had its
   Phase 0 probe return a negative verdict, which redirected the whole design —
   what shipped (continuable conversations) is not what the phases below it
   describe. `rfc-workspace-config-evolution.md` had its Phase 3 vector-store
   isolation affirmatively reversed by a later commit. Neither document was
   revised afterwards. `rfc-appstore-official-registry.md` is the same pattern
   caught late but *revised*: four of §4's decisions about categories were
   reversed as R1 shipped, and the section now opens with a note saying which,
   so the reasoning survives as a record without still reading as the contract.
2. **The credit is not the RFC's.** `rfc-i18n-measurement.md` shows `partial`,
   but the proposals that shipped were already in flight under a separate
   program, one of them merging 18 hours before the document did.
3. **A dependency claim is overstated.** `rfc-notification-bridge.md` asserts the
   bus RFC's phases "all shipped". The phases the bridge actually needs are real;
   the blanket claim is not.

When a document and the code disagree, the code wins and the document is a bug.
Fix it in the same PR that discovers the drift.

## Writing a new RFC

[GOVERNANCE.md](../../GOVERNANCE.md) covers who decides whether an RFC is
accepted, and the scope test for when a change needs one at all.

- File as `rfc-<topic>.md`, kebab-case. Framework or policy docs that propose no
  reviewable change to a named component drop the prefix and set `kind: framework`.
- Open with front matter, then an H1 `# RFC: <Title>`, then the prose header.
- Write in English.
- Structure that has worked here: Summary → Motivation (current state, problems)
  → Goals → Non-goals → Design → Migration plan (phased, each phase PR-sized with
  **exit criteria**) → Backward compatibility → Security considerations →
  Alternatives considered → Open questions.
- Phases earn their keep by being independently shippable and independently
  abandonable. State exit criteria as assertions someone can test, and mark any
  phase whose entry depends on an unanswered open question as blocked on it.
- **Verify before asserting.** Claims of the form "X does not exist" or "Y is
  unused" are the ones that most often turn out wrong. Grep for callers, not just
  definitions — a defined-but-uncalled symbol means the behavior does not happen,
  which is a different (and usually more interesting) finding than absence.
  Cite the file and a symbol in it, not a line number: docs-lint reports every
  `file.py:NNN` citation, because the number rots on the next refactor while a
  function or class name survives it. Name the commit you measured at, as
  `rfc-i18n-measurement.md` does.
- A probe phase that exists to answer a question must write its verdict down
  somewhere durable and the RFC must be updated to point at it. PR #1023 recorded
  its Phase 0 verdict in the PR description; the RFC still does not reference it,
  which is why that document now needs a reader's warning.

## Keeping this honest

When you land an implementation PR for anything here, update the document's
`summary`, `status`, `implementation-prs`, `last-audited` and `audited-at` in the
same PR, and re-audit the whole directory whenever the statuses start feeling
plausible rather than checked. The audit is cheap: for each document, extract its
named deliverables, grep for each one's definition and callers, and check the PR
history for the phase that claims to have landed it.
