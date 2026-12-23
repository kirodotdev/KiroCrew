---
title: Worktree setup script -- run a repository's own setup step when Kiro Crew makes a worktree, with consent, off the first turn
status: draft
author: CTTY, with Kiro Crew
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 4ecc3158e0
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Worktree setup script

**Status:** draft. Nothing is built; this document changes no code. Every code
citation was checked on main at `4ecc3158e0` (2026-12-23). Acceptance is requested
from a maintainer, in particular on the consent rule in section 5 and the defaults
in section 11. Where this document and the code differ, the code wins.

## Summary

Kiro Crew makes git worktrees in four places, and each one starts as a bare
checkout: no installed dependencies, no generated files, no local `.env`. The agent
working there finds out on its first build. Similar products let a repository name
one setup script that runs when a worktree is created and show its exit status and
output when it fails.

This RFC adds that, as an opt-in the repository declares in
`.kiro/worktree-setup.json`. The script runs only after the owner said yes to those
exact bytes, and that yes carries to every linked worktree of the same repository.
It runs after `git worktree add` returns, in the background, under the same sandbox
and timeout rules as a script hook, and never holds the create route or the first
turn. A failure shows its exit status and the last lines of its output in the chat
that works in that worktree. A repository without the file costs one `stat`.

**Decision asked of the maintainer:** accept sections 4 to 8 with the defaults in
section 11, so PR 1 (runner and status record, no caller) can start.

## 1. Motivation

### Current state on main

The worktree create paths, each its own `git worktree add`:

| Path | Who starts it | Code |
|---|---|---|
| Follow-up card "Start in new worktree" | person, `POST /api/worktree/create` | `_create_worktree_sync` in `src/kiro_crew/dashboard/handlers/worktree.py` |
| Slack code channel bind | channel bind | `create_or_adopt_worktree` in `src/kiro_crew/slack/code_channels/workspace/git_ops.py`, which calls `_create_worktree_sync` |
| Bot worktree (one per Bot or per worker) | the worker's turn start | `ensure` -> `_create` in `src/kiro_crew/crewmate_worktree.py`, called from `src/kiro_crew/dashboard/crewmate_worktree_scope.py` |
| `spawn_run` `isolate: "worktree"` | a run's start | `make_run_worktree` in `src/kiro_crew/crewmate_worktree.py`, through `prepare_run_worktree` in `src/kiro_crew/subagent_worktree.py`, from `src/kiro_crew/subagent_manager/run_turn.py` |

What runs after the add today:

- **No repository code, on purpose.** Every add goes through the follow-up route's
  sandboxed `_run_git` with `_git_no_repo_code()`: `core.hooksPath` points at
  `os.devnull`, so git's `post-checkout` (the one hook `worktree add` fires) cannot
  run, and `core.fsmonitor=false`. `src/kiro_crew/git_config_hooks.py` also turns
  off config-defined hooks by name. A repository that declares a checkout filter is
  refused (`_checkout_filter`).
- **An edition hook, not a project one.** `AgentRuntime.prepare_worktree(repo,
  path)` (`src/kiro_crew/platform/interfaces.py`) runs once after a Bot worktree's
  add, and a raise undoes the add. The public build's `DefaultAgentRuntime` makes it
  a no-op, and `_is_default_hook` skips it. It is not called for the other three
  paths, and a repository cannot supply it.
- **No hook event.** The script hook events the gateway fires are `HOOK_EVENTS` in
  `src/kiro_crew/hooks.py`: `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`,
  `PostToolUse`, `Stop`, `SessionLaneChanged`. `HOOK_EVENTS_KAS_ONLY`
  (`FileCreated` and the rest) are stored but nothing fires them. None is about a
  worktree.
- **Consent for repository commands exists, per folder or per repository.**
  `src/kiro_crew/project_hooks_consent.py` decides whether a folder's own
  `.kiro/hooks` and project-only agent hooks run (`hooks_enabled`): the owner's Crew
  choice, bound to a fingerprint of those files, else kiro-cli's workspace trust,
  else off. It is keyed by folder (`folder_key`), so a new worktree folder never has
  it. The harness project-config yes (`harness_project_consented`) and the Claude
  settings yes (`claude_settings_consented`) are bound to a digest of the files and
  carry to "a folder at the same place in another checkout of the same repository"
  (`_same_repo_harness_keys`, `_same_repo_claude_keys`), using `checkout_of` in
  `src/kiro_crew/agent_sdk/linked_worktree.py`. kiro-cli's trust never counts there.

### The problem

A worktree made for an agent is not ready to work in. The agent spends its first
turn discovering that `node_modules` or `.venv` is missing, guesses the install
command, or builds against nothing and reports a false failure. A person who knows
the right command (`npm ci`, `uv sync`, copy `.env.example`) has no place to put it
once for every worktree. Git's own `post-checkout` hook would be that place, and
Kiro Crew turns it off for a good reason: it is repository code that would run with
no one asked.

## 2. Goals and non-goals

Goals:

- A repository names one setup script, in a file it ships.
- It runs on every worktree Kiro Crew makes of that repository, from all four paths.
- It runs only after the owner approved those bytes, and that approval reaches new
  worktrees of the same repository without asking again.
- It never delays the create route or the first turn.
- A failure shows exit status and output where the person and the agent look.
- No cost when a repository has no such file.

Non-goals:

- Running git's `post-checkout` or any other git hook. Those stay off.
- Teardown on worktree removal. A later RFC can add `on_remove` if asked for.
- Worktrees a person or an agent makes by hand with `git worktree add` in a shell.
  Kiro Crew does not see them.
- Pods. Issue [#23414](https://github.com/kirodotdev/KiroCrew/issues/23414) asks for
  an operator-owned pod bootstrap and rules out worktree-provided code there. This
  RFC does not touch pods.
- Caching dependencies across worktrees.
  [rfc-shared-dependency-cache.md](rfc-shared-dependency-cache.md) covers that for
  Kiro Crew's own pods.

## 3. Prior art and related work

- Similar products on the market run a per-repository setup script on worktree
  create, show a running state, and show the exit code and output on failure. Some
  also ask before running it the first time.
- Dev container `postCreateCommand`: runs once after the container is made, output
  in a log, failure shown, container still usable.
- Inside Kiro Crew: an app's `setup.onEnable` script runs with a bounded timeout
  (`src/kiro_crew/apps/manifest_lifecycle_timeouts.py`), and a failure is shown as a
  notice. Script hooks run through `run_script_hook`
  (`src/kiro_crew/hook_runtime/script_hooks.py`): the sandbox chokepoint, a
  credential-scrubbed environment, capped output (`stream_caps.py`), and a timeout
  that kills the whole process tree (`killpg` on POSIX, `taskkill /T` on Windows).
- [rfc-task-profile-script-hooks.md](rfc-task-profile-script-hooks.md) is about
  which governance profile decides an agent's spec hooks. It does not cover
  worktrees.

## 4. Design

### 4.1 Declaration

The repository ships `.kiro/worktree-setup.json` at its root, next to the
`.kiro/hooks` and `.kiro/agents` folders Kiro Crew already reads:

```json
{
  "version": 1,
  "script": "scripts/worktree-setup.sh",
  "windows_script": "scripts/worktree-setup.ps1",
  "timeout_seconds": 600
}
```

- `script` is a path relative to the worktree root. It must resolve to a regular
  file inside the worktree (no `..`, no link leading out), read with the same
  no-follow rule `linked_worktree._pointer_line` uses.
- How it starts, with no shell: on POSIX the file is run directly and must be
  executable (its `#!` line picks the interpreter). On Windows `windows_script` is
  used when set, else `script`; `.ps1` runs under `powershell -NoProfile -File`,
  `.cmd` and `.bat` under `cmd /c`, any other suffix is refused with a plain reason.
- `timeout_seconds` defaults to 300 and is clamped to 1 to 1800.
- Unknown keys are refused, not ignored, so a later version cannot be misread.

### 4.2 What the digest covers

The approval is bound to a SHA-256 over the manifest's bytes and the bytes of the
script file the platform will run. A change to either asks again. Files the script
itself calls (`package.json` scripts, a `Makefile`) are not in the digest. Section 7
says why that is acceptable.

### 4.3 When it runs

After each path's own success point, never inside it:

| Path | Fires after |
|---|---|
| Follow-up card, code channel | `_create_worktree_sync` returned status 200, and not when it reused an existing tree (`reused`) |
| Bot worktree | `_create` logged the new tree, after `prepare_worktree` unlocked it |
| `isolate: "worktree"` | `prepare_run_worktree` recorded the worktree, and only on a first make, not a reuse for the same run id |

Each point calls one function, `worktree_setup.schedule(repo, path, kind, owner_session)`,
which reads the manifest and returns at once. The run itself goes to a small
executor (at most 2 setups at once, one per worktree). The create route answers,
the follow-up card sends its prompt, and the first turn starts while setup runs.

### 4.4 How it runs

Through the same chokepoint a script hook uses (`sandboxed_spawn_argv`), under the
sandbox tier of the session that asked for the worktree, with the same
credential-scrubbed environment builder. Working directory: the worktree root.
Extra environment:

| Variable | Value |
|---|---|
| `KIROCREW_WORKTREE_PATH` | the new worktree root |
| `KIROCREW_WORKTREE_SOURCE` | the main checkout it was made from |
| `KIROCREW_WORKTREE_BRANCH` | its branch, empty when detached |
| `KIROCREW_WORKTREE_BASE` | the commit it was made at |
| `KIROCREW_WORKTREE_KIND` | `followup`, `channel`, `bot` or `run` |

On timeout the process tree is killed the way `run_script_hook` kills it.

### 4.5 Output and how a failure is shown

stdout and stderr go to one log, drained with a cap of 1 MiB (the rest is counted
and dropped), at `<data_home>/worktree-setup/<id>.log`. That is a gateway-owned
folder, not the worktree, so the agent cannot rewrite what the owner sees. A status
record beside it holds path, repository, digest, start, end, exit code, timed out,
and the last 40 lines.

| Where | Running | Succeeded | Failed |
|---|---|---|---|
| Chat scoped to the worktree | "Setting up worktree..." chip | chip clears | notice: exit code (or "timed out after N s"), last 40 lines, Open log, Run again |
| The agent's next turn | one context line with the log path | nothing | one context line: exit code and log path |
| `spawn_status` / completion event of an isolated run | `worktree_setup: running` | `exit 0` | exit code and log path |

A failed setup never removes the worktree or blocks the chat. The worktree stays
usable, as a dev container does after a failed `postCreateCommand`.

### 4.6 Cost when unset

One `os.lstat` of `<worktree>/.kiro/worktree-setup.json` at each success point. No
git process, no thread, no record. A missing file returns before anything else.

## 5. Consent and carry-over

A new record kind in the same store as `project_hooks_consent.json`, written by the
same owner-gated writers, keyed `worktree_setup: {folder_key: digest}`. It follows
`harness_project_consented`, not `hooks_enabled`:

- Only the owner's own yes counts. kiro-cli's workspace trust does not, and neither
  does the folder's KAS hooks `on`.
- A yes given in one checkout covers the same digest in any other checkout of the
  same repository, matched by `checkout_of` (same git common dir, same inner path),
  the rule `_same_repo_harness_keys` already uses. A worktree is a new folder each
  time, so a per-folder yes could never reach it.
- A Turn off in any checkout pops every carried yes for that repository, as
  `_drop_carried_harness_on` does.
- An unreadable store fails closed: setup does not run.

Asking: when a worktree has the file and no yes for its digest, setup does not run.
The chat scoped to the worktree shows a notice, "This repository has a worktree
setup script", with Review. Review opens a card with the manifest and the script's
text (first 64 KiB, with its size) and three answers: Run once, Always for these
bytes, Not now. Only the owner can answer (`is_owner_principal`). An agent, a
shared-crew member or a channel user cannot. An isolated run with no person present
records "skipped: not approved" in its status and goes on.

## 6. Governance

The `capabilities.script_hooks` governance row already decides whether script hooks
may run for a surface. A setup script is repository code of the same kind, so it is
checked against that row with the surface of the session that asked for the
worktree. A refusal records "skipped: refused by policy" and shows that line.

## 7. Threat model

| Threat | Answer |
|---|---|
| A cloned repository runs code with no one asked | Nothing runs without the owner's yes for these exact bytes (section 5) |
| A branch edits the script after approval | The digest changes, so it asks again |
| A branch edits a file the script calls (`package.json`) | Not covered by the digest. The script runs in the session's sandbox tier with a scrubbed environment, the same bound a consented `.kiro/hooks` command has today. The card says so |
| The agent approves its own script | The card is owner-only, and the store is on the floor the agent's tools cannot write |
| The agent forges the log the owner reads | The log is under the data home, not the worktree |
| A script that never ends | Timeout, then the process tree is killed |
| A script that floods output | 1 MiB cap, the rest drained and dropped |
| `post-checkout` sneaks back in | Unchanged: every add still passes `_git_no_repo_code()` |

## 8. Invariants and tests

- A repository with no manifest: no thread, no record, no git process (count calls).
- No yes: the script never starts; the status says "skipped: not approved".
- A yes in checkout A runs in a new worktree B of the same repository; a yes for a
  different digest does not; a yes in another repository does not.
- A changed script byte asks again.
- The create route returns before the script ends (a script that sleeps 30 s).
- Timeout kills a child the script started (POSIX and Windows).
- A failure shows the exit code and the last lines; the worktree is kept.
- A reused worktree (follow-up `reused`, run reuse) does not run setup again.
- A path outside the worktree or a link leading out is refused before any run.

## 9. Alternatives

| Alternative | Why not |
|---|---|
| Let git run `post-checkout` | Repository code with no consent, and on every checkout, not only create |
| A new `WorktreeCreated` script hook event | Hooks are the owner's commands, stored in Crew config; the gap is the repository's own step. A hook event can be added later on top of the same success points |
| Owner-only setting, no repository file | Every person on a team writes the same command again. Kept as open question 2 |
| Run before the first turn | Puts a slow install on the first-message path. Kept as open question 1 |

## 10. Rollout and back-out

Off unless a repository ships the file and the owner says yes. Back-out is deleting
the file, or Turn off. Removing the feature leaves only the status folder under the
data home, which nothing reads.

## 11. Open questions, with proposed defaults

1. Should a manifest be able to ask that the first turn wait for setup
   (`"before_first_turn": true`)? Default: no. The agent is told setup is running.
2. Should the owner also be able to name a setup script per repository in Crew's own
   settings, with no repository file and no consent card? Default: not in this RFC.
3. Should setup run again on Run again only, or also when the script's digest
   changes in a living worktree? Default: Run again only.
4. Default timeout 300 s, cap 1800 s, log cap 1 MiB, 2 at once. Default: as stated.

## 12. PR plan

| PR | Content | Size |
|---|---|---|
| 1 | `worktree_setup` module: manifest parse, digest, runner through the sandbox chokepoint, log and status record, tests. No caller | ~250 lines plus tests |
| 2 | Consent record kind and carry-over in `project_hooks_consent.py`, owner-gated route | ~150 lines plus tests |
| 3 | Call `schedule` from the four success points; status in `spawn_status` | ~80 lines plus tests |
| 4 | Dashboard: running chip, failure notice, Review card, Run again | ~250 lines plus tests |
| 5 | User docs: `src/kiro_crew/docs` page and the feature map row | docs only |
