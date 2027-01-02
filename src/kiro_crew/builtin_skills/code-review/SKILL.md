---
name: code-review
description: Use when the person asks to review a diff, changes or PR. Sub-agents check correctness, security, tests and project rules; a fresh one reproduces each finding. Read-only; asks before spending credits.
triggers: code review diff, code review changes, review code changes, code review pr, code review pull
inject_on_trigger: false
---

# Code review: four lenses, every finding reproduced

Review one change the person names: the working diff, a commit range or a pull
request. Four sub-agents each read it through one lens, then a fresh sub-agent
must reproduce every finding from the code or drop it. You return one ranked
list of what held up, and what was dropped and why.

## When not to use

- The person wants a second opinion on a question or a design: use the
  `llm-council` skill.
- The person is opening or updating a pull request on the Kiro Crew repository:
  the `kirocrew-prepare-pr` skill runs its own local review.
- The diff is empty. Say so and stop.

Never start this on your own because a change looks risky.

## What this skill never does

It only reads and reports. It never posts a review or a comment, never pushes,
never edits a file, never commits, and never approves or merges. Publishing the
findings stays the person's step: give them the list, and they decide where it
goes. Every sub-agent brief below says the same.

## Step 0: pin the change

1. Work out which change the person means, and ask once if it is unclear:
   - the working diff: `git diff HEAD`, plus the untracked files that
     `git status --short` lists;
   - a commit range: `git diff <base>..<head>` with the ids the person gives;
   - a pull request: read its diff and description with the host's read-only
     command (on GitHub, `gh pr diff <number>` and `gh pr view <number>`).
2. Note the base and head commit ids, the files touched and the changed line
   count of the change you picked, never of the bare worktree: `git diff --stat HEAD`
   for the working diff (add the untracked files' lines), `git diff --stat
   <base>..<head>` for a range, and the pull request's own additions and
   deletions (on GitHub, `gh pr view <number> --json additions,deletions,files`).
   Read the diff and each touched file around its hunks with your read tools.
3. Over about 2,000 changed lines, say so and propose reviewing it in parts by
   folder. Review one part per run.
4. Pass the change to sub-agents by its commit ids and the command that prints
   it. Never paste the diff into a task.

## Step 1: count and cost

Show the person, before anything runs:

- the change: base, head, files and changed lines;
- four lens sub-agents, then one reproduce sub-agent per finding, at most ten,
  so at most fourteen sub-agents in all;
- the models, when the person named any. Otherwise every sub-agent runs on the
  default model.

Call `resource_status` before you show the count, and read it:

- posture `critical`: stop, and say the review waits until memory frees;
- the `Subagent spawn floor` line contains `BLOCKED:` (new top-level subagents
  cannot start now; they wait in the queue): say the review would wait in the
  queue, and ask whether to start it now or later;
- posture `tight`: run the lenses as two `spawn_run` calls of two lenses each,
  the second after the first reports, and the reproducers two at a time. Say
  so with the count.

Then wait for a typed yes. This skill is not a spending limit: it only asks
before it spends.

## Step 2: one batch of lenses

Make one `spawn_run` call (two on `tight`, see Step 1): `cwd` is the
repository root, `task_kind` is `"review"` (so the operator's review model and
effort apply; a model the person named goes in each task's `model`), `tasks`
has four `{task, label}` entries labelled
`correctness`, `security`, `tests` and `project-rules`, and `include_memory`
and `include_lessons` are both `false`, so no lens inherits this session's
framing of the change or its lessons. Each task is the shared brief followed
by its lens text.

Shared brief, filled in:

> You review one change, read-only. The change is printed by `<command>`
> (base `<base>`, head `<head>`), and it touches `<files>`. Read the diff and
> the touched files. Run read-only commands only. Post no review or comment,
> approve and merge nothing, and edit, create, commit and push nothing. A
> finding is a defect with a trigger and an outcome: the input or state that
> sets it off, and what goes wrong then. A style preference, a
> naming taste or a missing comment is not a finding. Report each finding as
> one block: file, line, trigger, outcome, evidence (the lines of code, or the
> command you ran and its output). Report at most eight, the most serious
> first. If you find none, write "no findings" and list the files you read.
> Stop when you have read every touched file for your lens.

Lens texts:

- **correctness**: Look for a wrong result, a crash, an unhandled error path, a
  missed await, a race on shared state, an off-by-one in a loop, window or
  retry, a resource left open, unbounded growth, and a caller of a changed
  function that the change breaks. Search for the callers before you judge one.
- **security**: Look for text from a person, a file, the network or a model
  that reaches a shell, a query, a path, a template or a page without a check;
  a secret written to a log, a file or an error message; a check the change
  weakens or skips; and a new listener or permission wider than it needs.
- **tests**: For each behaviour the change adds or alters, find the test that
  covers it, and say whether that test fails without the change, from its
  assertions read against the base code. A changed behaviour that no test
  would catch is a finding: name the behaviour and the case a test needs. A
  test whose result depends on timing, order or the host is a finding too.
- **project-rules**: Read the project's contributor and agent instruction
  files that exist (`AGENTS.md`, `CONTRIBUTING.md`, files under
  `.kiro/steering/`) and the files they point at for the touched area. A
  finding is a place the change breaks a rule they state: quote the rule and
  name its file. If none of those files exists, write "no rule files" and stop.

## Step 3: wait for every lens

Follow the spawn receipt: a batch's results arrive as one
`[Subagent batch completion event]` digest, not one event per lens, so wait for
the digest (or the per-run events the receipt names) until every lens has
reported. When the receipt warns that completion events will not arrive, poll
`spawn_list` and read each run's result file as it says instead of waiting.
Do not review the change yourself
while you wait. A lens that failed is reported as "not run" with its reason;
carry on with the rest. Two findings with the same file, line and outcome
become one finding that names both lenses.

## Step 4: the reproduce pass

Take the findings, the most serious first, at most ten. With no findings,
skip this pass and go to Step 5. Otherwise make one `spawn_run` call with one
task per finding (two at a time on `tight`), with the same `cwd`,
`task_kind` and named `model` as Step 2; `include_memory` and `include_lessons` are both
`false`. A fresh
sub-agent gets only the finding (file, line, trigger, outcome) and the code:
the command that prints the change. It never gets the lens's reasoning or the
name of the lens that found it.

Reproduce brief, filled in:

> You check one finding about a change, read-only. The change is printed by
> `<command>`. The finding: `<file>`, line `<line>`; trigger: `<trigger>`;
> outcome: `<outcome>`. Run or read until the finding is shown true on the
> code, or write "dropped: <why>". Shown true means you name the lines that
> produce the outcome under the trigger, or you ran a read-only command whose
> output shows it. Never soften a finding to keep it: if the code shows a
> smaller outcome than the one claimed, drop it and say what the code does
> show. Post no review or comment, approve and merge nothing, and edit,
> create, commit and push nothing. End with one line, "reproduced: <how>"
> or "dropped: <why>".

A finding whose reproducer failed or never reported stays out of the ranked
list and goes under "Not checked".

## Step 5: one ranked list

Report in this shape:

1. **Reviewed**: base and head, files and changed lines, the lenses that ran.
2. **Findings**, ranked: first a security hole or lost data, then a wrong
   result or a crash, then a missing or unreliable test, then a broken project
   rule. Each finding gives the file and line, what is wrong (trigger and
   outcome), how it was reproduced, and the lens that found it.
3. **Dropped**: each finding with the reproducer's "dropped: <why>".
4. **Not checked**: findings past the ten, findings whose reproducer failed,
   and lenses that did not run.

End with one line saying nothing was posted, and that where the findings go is
the person's call.

## Refusals to relay, not work around

- `spawn_run` is not in your tools: say so and stop. Do not run the lenses
  yourself one after another and call them independent.
- Any refusal from a tool (not a git repository, an unknown commit, a pull
  request the host cannot read): quote it to the person as written.
