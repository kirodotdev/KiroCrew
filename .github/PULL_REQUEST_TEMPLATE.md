<!-- The first three sections (Problem / Motivation, Why it matters, Not a
     goal) state the PR's goal. They are FROZEN once the PR opens: agents
     never edit them on their own, only when a human explicitly asks. Every
     section from "What changed" down is rewritten to match the current diff.
     Omit a section only when it is genuinely not applicable, and say so
     (e.g. "N/A — ..."). Every claim here must be supported by the diff:
     before saving, read each one ("unchanged", "removes nothing", "every
     path") and each comment the diff edits against the diff. -->

## Problem / Motivation

**Goal:**

<!-- Fill in the Goal line above: ONE sentence on what this PR achieves, in
     user terms -- the outcome, not the mechanism.
     Then:
     Bug fix: the concrete symptom — what is broken or missing, ideally what the
     user observes.
     New feature / enhancement: the gap, use case, or opportunity this addresses
     — what a user cannot do (or does awkwardly) today.
     New evidence found after the PR opens goes in a PR comment, not here. -->

## Why it matters

<!-- Frozen. Impact if this is left undone: for a fix, who is hit by the bug
     and how badly; for a feature, the user/business value it unlocks. -->

## Not a goal

<!-- Frozen. What this PR deliberately does NOT do, one bullet per excluded
     scope. A review finding outside the Goal is answered (rebutted or
     deferred), never absorbed by widening this section or the Goal. A defect
     in code this PR adds or changes is always in scope and gets fixed; 'out
     of goal' applies only to new scope — a new feature, surface, or hardening
     this PR does not need. -->

## What changed (motivation → approach → change)

<!-- A short chain of thought so the reader sees *why this is the right change*,
     not just what changed:
     - Bug fix: observed symptom → underlying root cause → the specific change
       that addresses that cause.
     - New feature / enhancement: goal → the approach/design you chose (and why,
       over the alternatives you considered) → what you actually built.
     - Product-shape change (a changed default, what a loop/monitor/agent/command
       does by default, a removed or replaced user-facing capability): link the
       RFC under docs/request-for-change/ that records the decision. It must
       already be on main with status `accepted`, `in-progress`, `partial`, or
       `implemented`; an RFC shipped in this PR, or
       whose status this PR flips, does not count. Without one the First
       Principles lane BLOCKs until a maintainer records the decision with
       `/ai-review override first-principles <head-sha> owner-decision: <decision>, <link to the maintainer's decision comment>`.
       Any other non-large change (see CONTRIBUTING.md) that makes an RFC or design doc stale updates that
       doc in this same PR; no separate RFC PR is needed.
     - An RFC PR: set the front matter `status:` and its README index row to
       what is true at merge -- `accepted` with a link to the maintainer's
       sign-off, or `draft` with a line here saying it lands as a draft. -->

## Backwards compatibility

<!-- Does this change REJECT, RENAME or REMOVE anything main currently accepts
     (new required field, stricter validator, narrowed type, removed kind,
     renamed key)? One of:
       Compatible: <one line on why nothing that works today stops working>
     or:
       Breaking: <what stops working>. Writer sweep on origin/main @ <sha>:
       <every writer/caller found and how each is handled>.
     A Breaking change tightens one contract; the writers it breaks may live in
     other open PRs, so re-run the sweep on fresh main before the last push.

     Then, if the diff TAKES SOMETHING AWAY (hides a path, deletes records or
     rows, tightens a validator, migrates or prunes data, removes or renames a
     key or a public function), list every reader of that thing, one line each:
       Reader: <path>:<symbol> -- <entry: chat|cron|subagent|app|crew page|release> -- <why it still works | test name>
     Find readers by grepping origin/main across every entry point (crew page,
     chat, subagent, cron, app bundles, release branch), not by reasoning about
     the Goal; "No documented capability is removed" is not a reader list.
     If nothing is taken away, write exactly one line instead (reviewers read
     it; CI does not check it):
       Removes nothing: <why>
     PR Hygiene requires at least one Reader: line when the diff has a
     take-away shape; Removes nothing: does not satisfy it. See
     docs/system-specs/common/take-away-changes.md. -->

## Tests

<!-- Automated tests added/updated and the behavior each one locks in.
     fix PRs: add one line under this heading, pasted from the kirocrew-prepare-pr
     skill's prove.py (it reverts your production hunks and re-runs the changed tests):
       Proof: PROVEN <the tests that fail without the fix> (head <sha12>)
     or, when it cannot run:
       Proof: not provable -- <reason>
     Reasons: frontend test (prove.py runs Python only) | test-only change |
     copy-only change | docs or config only | prove.py timed out |
     other: <20+ characters>
     A new test that still passes with the fix reverted does not test the fix. -->

## Manual verification

<!-- Manual steps performed or still required where unit tests fall short
     (integration paths, UI, external services). State "N/A — unit coverage
     sufficient" only when genuinely true, with a one-line why. -->

## Real-machine verification

<!-- Reviewers treat a PR as passed only when a real machine shows the bug on
     the base, the fix on the head with the same command, and the machine
     deleted. Procedure:
     docs/system-specs/common/testing-conventions.md § Real-machine verification.
     Never paste a credential here. A diff that runs nothing (docs, comments)
     writes: N/A -- <what in the diff runs nothing>
     After names the head being merged. A later push that changes what runs
     re-runs After with the same machine and command, and moves its sha; a
     push of tests or docs only may keep it. Outside a flaky-test fix, a
     pytest or vitest run is the Tests proof: this run drives the changed
     path on a real gateway, dashboard, CLI or device.

       Machine: <EC2 type or your computer>, <OS + version>, <arch>, <vCPU / memory>
       Before (main <sha12>): `<command>` -> <failing output; a flaky test: the forced condition red, and the repeats>
       After (head <sha12>): `<command>` -> <passing output; a flaky test: the forced condition green, and the repeats>
       Cleanup: <instance terminated, security group and key pair deleted, tag search empty | own computer> -->

## Screenshots / video

<!-- MANDATORY for any user-visible UI change (new/changed panels, components,
     layouts, themes).

     For a watched frontend path with no rendered delta, keep this section and
     add two lines to the description: the `no-visual-delta` marker written as
     an HTML comment, and a bold `Why no screenshot` line ending in a colon and
     one sentence. Copy the exact shapes from "Waiving the screenshot
     requirement" in docs/ci/ci-and-reviews.md; they are not spelled out here
     because this comment block would then satisfy the check by itself.
     Maintainers may instead apply the `no-screenshots` label. Delete this
     section only when the diff does not touch a user-visible frontend
     surface.

     - Show each affected surface in its meaningful variants (e.g. desktop vs
       browser, empty vs populated, light vs dark). Capture the full application
       chrome -- nav/sidebar and the whole page or dialog with the surface in
       context -- not a cropped element shot, which draws a UX "not the real
       pane" finding.
     - Prefer a short video/GIF when the change involves motion or a multi-step
       flow (animations, transitions, interactions) — a still image cannot
       prove those.
     - Upload media as GitHub attachments; do not commit it to the repository.
       Write ordinary local paths in this section and pass the same files to
       `gh pr create|edit --attach <path>` (gh >= 2.99): each path is rewritten
       in place to a permanent https://github.com/user-attachments/assets/...
       URL that survives force-pushes, branch deletion and merge. Dragging the
       file into this box in the web UI produces the same URL. Attach before
       your last push: editing this description later starts no review (re-run
       the UX Review workflow, or push again, and it reads the current text).
         ![alt](./evidence/after.png)
         ![](./evidence/demo.mp4)   <- alone in its paragraph renders as a player
       Limits: 10 MB per image/GIF, 100 MB per video.
     - WITHOUT write access on this repository (a fork PR), `--attach` is not
       available to you: the upload endpoint answers read permission with a
       404 (cli/cli#14302). You can still upload PROGRAMMATICALLY through your
       own fork, where you are admin: `gh issue create --repo <you>/<fork>
       --attach <file>` (enable issues first with `gh api -X PATCH
       repos/<you>/<fork> -f has_issues=true`) mints account-scoped
       `github.com/user-attachments/assets/<uuid>` URLs that render cross-repo;
       embed those here and keep that issue as a reusable upload holder (GitHub
       retains unlinked media only ~30 days and whether deleting the source
       issue orphans the asset is undocumented, so keep the holder). Dragging
       the file into this box in the web
       UI works too, but is not always available -- device, network, or
       application-managed policy can block a browser upload. Committing is the
       last resort -- `git add -f temp-screenshots/<topic>/after.png`, forced
       because that directory is gitignored -- and reference the
       repository-relative path here. The review lanes read committed media the
       same way they read an attachment, with ONE limit for a committed file:
       10 MB, video included -- a bigger file is skipped, not reviewed. A
       recording over 10 MB goes into this box via the web UI, where the 100 MB
       video limit above applies.
       Know the cost: a committed file merges into main's history for good;
       the maintainer removes it from the tip afterwards, the blob stays.
     - Non-media evidence is neither attached with --attach nor committed.
       Text (a provenance JSON, a perf baseline, an assertion dump) goes in
       a fenced code block in a PR comment (65,536 characters max). A
       document (PDF, docx, zip) is dragged into a PR comment in the web
       UI (25 MB max; it becomes a permanent user-attachments/files URL).
       Link that comment's permalink from any spec that cites it.
     - Put the two or three most telling shots inline; fold full-page context
       into a <details> block.
     - Caption each frame block with the head it shows, `head <sha12>`. When a
       later push recaptures, this head's frames go first and older ones fold
       into <details>. Capture before you open the PR: a "to follow" or TBD
       line here is not evidence. -->

## Related Issues

<!-- Link to relevant issues, e.g. Fixes #123 -->

## Sibling sweep

<!-- fix/revert PRs only; delete this section otherwise. List every OTHER place
     with the same defect, found by searching for what the defect lives in (not
     for your fix), one line each:
       Swept: <the search you ran, e.g. git grep -nE "redact\(" -- src/>
       Sibling: <path>[:<line>] -- changed here | tracked in #<n> | not affected -- <why, 8+ characters>
     or, when the defect has no second site:
       Siblings: none -- <why, 8+ characters>
     PR Hygiene checks the shape and that each path exists; it cannot check that
     the list is complete, so run the search. -->

## Pattern harvest

<!-- REQUIRED for fix/revert PRs (PR Hygiene checks that this section is
     present); delete this section otherwise. Every fixed defect is a chance
     to stop its whole class: say whether this one generalizes.

     One of:
       Rule candidate: <semgrep | lint | review-prompt | agents-md>
       Pattern: <one line, e.g. "sentinel return value used in boolean context">
     or:
       Not generalizable: <one line on why this defect is a one-off> -->

## Checklist

- [ ] A Conventional Commits title (`feat|fix|docs|style|refactor|perf|test|chore|ci|build|revert: ...`); PR Hygiene does not count commits
- [ ] Existing tests pass and new tests added for new functionality
- [ ] Self-review completed; code follows project style guidelines
- [ ] Documentation updated (if applicable)
- [ ] No secrets, credentials, or internal references in the diff

## Contribution License Agreement

<!-- Contributions are accepted under the project's Apache-2.0 license; see
     the Licensing section of CONTRIBUTING.md. -->
