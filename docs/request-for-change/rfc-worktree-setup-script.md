---
title: Worktree setup script -- run a repository's own setup step when Kiro Crew makes a worktree, with consent, off the first turn
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `4ecc3158e0` (section 4.5 again at `19cb1d73af`), the four paths that make a person's worktree run git with `core.hooksPath` at `os.devnull`, so no repository step runs after create. Proposes a repository-declared `.kiro/worktree-setup.json` script, run in the background from a gateway-owned copy of the checked bytes at the operator's sandbox tier (never looser than `standard`) with the credential folders hidden, only after the owner approves its digest for that repository, with a failure notice carrying exit code and output."
status: draft
author: CTTY, with Kiro Crew
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 4ecc3158e0
doc-pr: 57673
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Worktree setup script

**Status:** draft. Nothing is built; this document changes no code. Every code
citation was checked on main at `4ecc3158e0` (2026-12-23), and those of section 4.5
again at `19cb1d73af` (2027-01-02). Acceptance is requested
from a maintainer, in particular on the consent rule in section 5, the sandbox rule
in section 4.5 and the defaults in section 11. Where this document and the code
differ, the code wins.

## Summary

Kiro Crew makes git worktrees for a person's repository on four paths this RFC
covers (a task run's worktree is left to open question 6), and each one
starts as a bare checkout: no installed dependencies, no generated files, no local
`.env`. The agent working there finds out on its first build. Similar products let a
repository name one setup script that runs when a worktree is created and show its
exit status and output when it fails.

This RFC adds that, as an opt-in the repository declares in
`.kiro/worktree-setup.json`. The script runs only after the owner approved those
exact bytes for that repository, and the approval covers every later worktree of the
same repository. The gateway runs a copy of the bytes it checked, in the background,
at the operator's sandbox tier (never looser than `standard`) with the owner's
credential folders hidden, with a bounded timeout and output cap, and never holds
the create route or the first turn. A failure shows its exit status and last lines in
the chat that works in that worktree. A repository without the file costs one
no-follow open that fails.

**Decision asked of the maintainer:** accept sections 4 to 8 with the defaults in
section 11, so PR 1 (manifest reader and digest, no caller) can start.

## 1. Motivation

### Current state on main

The paths that make a worktree of a person's repository, each its own
`git worktree add`:

| Path | Who starts it | Code |
|---|---|---|
| Follow-up card "Start in new worktree" | a person, `POST /api/worktree/create` | `_create_worktree_sync` in `src/kiro_crew/dashboard/handlers/worktree.py` |
| Slack code channel bind | a channel bind, which a non-owner can cause | `create_or_adopt_worktree` in `src/kiro_crew/slack/code_channels/workspace/git_ops.py`, which calls `_create_worktree_sync` |
| Bot worktree (one per Bot or per worker) | the worker's turn start | `ensure` -> `_create` in `src/kiro_crew/crewmate_worktree.py`, called from `src/kiro_crew/dashboard/crewmate_worktree_scope.py` |
| `spawn_run` `isolate: "worktree"` | a run's start, before its session exists | `make_run_worktree` in `src/kiro_crew/crewmate_worktree.py`, through `prepare_run_worktree` in `src/kiro_crew/subagent_worktree.py`, from `src/kiro_crew/subagent_manager/run_turn.py` |

Two other `git worktree add` calls exist, and this RFC leaves both out:

- A task run's isolation (`task_run`), in `src/kiro_crew/git_coord.py` (the add,
  and its re-add on retry). It does make a worktree in a person's repository, but
  it runs git through its own `_git_effect` -> `_git`, not `_run_git`, and does
  not pass `_git_no_repo_code()`. So unlike the four paths above, git hooks are not
  switched off there: a `post-checkout` hook can run, inside `_git`'s sandbox tier.
  Open question 6 asks whether it joins. (Checked on main at `88d56e7848`.)
- A pod job's checkout in `src/kiro_crew/cloud/host_pod_job.py`, which falls under
  the pods non-goal.

What runs after the add today:

- **No repository code, on purpose.** All four paths run git through the follow-up
  route's `_run_git`, in sandbox mode `_SANDBOX_MODE = "strict"`, with
  `_git_no_repo_code()`: `core.hooksPath` points at `os.devnull`, so git's
  `post-checkout` (the one hook `worktree add` fires) cannot run, and
  `core.fsmonitor=false`. Config-defined hooks are disabled by name
  (`src/kiro_crew/git_config_hooks.py`). A repository that declares a checkout filter
  is refused (`_checkout_filter`).
- **An edition hook, not a project one.** `AgentRuntime.prepare_worktree(repo,
  path)` (`src/kiro_crew/platform/interfaces.py`) runs once after a Bot worktree's
  add, and a raise undoes the add. The public build's `DefaultAgentRuntime` makes it
  a no-op, and `_is_default_hook` skips it. It is not called on the other three
  paths, and a repository cannot supply it.
- **No hook event.** The script hook events the gateway fires are `HOOK_EVENTS` in
  `src/kiro_crew/hooks.py`: `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`,
  `PostToolUse`, `Stop`, `SessionLaneChanged`. `HOOK_EVENTS_KAS_ONLY`
  (`FileCreated` and the rest) are stored but nothing fires them. None is about a
  worktree.
- **Consent for repository files exists, per folder or per repository.**
  `src/kiro_crew/project_hooks_consent.py` decides whether a folder's own
  `.kiro/hooks` and project-only agent hooks run (`hooks_enabled`): the owner's Crew
  choice bound to a fingerprint of those files, else kiro-cli's workspace trust,
  else off. It is keyed by folder (`folder_key`), so a new worktree folder never has
  it. The harness project-config yes (`harness_project_consented`) and the Claude
  settings yes (`claude_settings_consented`) are bound to a digest of the files and
  carry to "a folder at the same place in another checkout of the same repository"
  (`_same_repo_harness_keys`, `_same_repo_claude_keys`), using `checkout_of` in
  `src/kiro_crew/agent_sdk/linked_worktree.py`. kiro-cli's trust never counts there.
  The record sits on the keystone floor that the agent's file tools and sandboxed
  shell cannot write. Its HTTP writer is owner-gated by `is_owner_dashboard_request`,
  and its docstring states the limit: the gate "is an identity check, not proof that
  a human clicked".

### The problem

A worktree made for an agent is not ready to work in. The agent spends its first
turn finding that `node_modules` or `.venv` is missing, guesses the install command,
or builds against nothing and reports a false failure. A person who knows the right
command (`npm ci`, `uv sync`, copy `.env.example`) has no place to put it once for
every worktree. Git's own `post-checkout` hook would be that place, and Kiro Crew
turns it off for a good reason: it is repository code that would run with no one
asked.

## 2. Goals and non-goals

Goals:

- A repository names one setup script, in a file it ships.
- It runs on every worktree Kiro Crew makes of that repository on the four paths in
  section 1.
- It runs only after the owner approved those bytes for that repository, and the
  approval reaches later worktrees without asking again.
- It never delays the create route or the first turn.
- A failure shows exit status and output where the person and the agent look.
- No process, thread or record when a repository has no such file.

Non-goals:

- Running git's `post-checkout` or any other git hook. Those stay off.
- Teardown on worktree removal. A later RFC can add it if asked for.
- Worktrees made by hand with `git worktree add` in a shell. Kiro Crew does not
  make those for a person.
- A task run's worktree (section 1), for now; see open question 6.
- Passing credentials to the script. It gets the scrubbed environment and cannot
  read the credentials section 4.5 hides.
- Pods. Issue [#23414](https://github.com/kirodotdev/KiroCrew/issues/23414) asks for
  an operator-owned pod bootstrap and rules out worktree-provided code there.
- Session folders. Issue [#49170](https://github.com/kirodotdev/KiroCrew/issues/49170)
  asks for a post-create hook when a session folder is made: a different trigger.
- Caching dependencies across worktrees.
  [rfc-shared-dependency-cache.md](rfc-shared-dependency-cache.md) covers that for
  Kiro Crew's own pods.

## 3. Prior art and related work

- Similar products on the market run a per-repository setup script on worktree
  create, show a running state, and show the exit code and output on failure. Some
  ask before running it the first time.
- Dev container `postCreateCommand`: runs once after the container is made, output
  in a log, failure shown, container still usable.
- Inside Kiro Crew: an app's `setup.onEnable` script has a bounded timeout
  (`src/kiro_crew/apps/manifest_lifecycle_timeouts.py`), and a failure is shown as a
  notice. Script hooks (`run_script_hook` in
  `src/kiro_crew/hook_runtime/script_hooks.py`) spawn through `sandboxed_spawn_argv`
  at the operator's tier (`_spawn_tier()`, section 4.5), with a credential-scrubbed
  environment, output drained
  with a cap (`hook_runtime/stream_caps.py`), and a timeout that kills the process
  tree (`platform_compat.kill_process_tree_async`). This RFC builds a new runner
  from those pieces; it does not call `run_script_hook`, which takes a shell command
  string and an event payload.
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

- `script` is a path relative to the worktree root, with no `..` part.
- `timeout_seconds` defaults to 300 and is clamped to 1 to 1800.
- Unknown keys are refused, not ignored, so a later version cannot be misread.
- The manifest may be at most 4 KiB and the script at most 64 KiB. A larger file is
  refused with a plain reason, so the owner always sees every byte they approve.

### 4.2 Reading, digest and the copy that runs

The manifest and the script are opened by a no-follow walk from the worktree root,
one component at a time (`pinned_fs_dirs.open_pinned_descendant_dir`, the walk
`crewmate_worktree._claim_folder` already uses), and the file itself is opened with
`O_NOFOLLOW` under the last directory descriptor, so a link at any level is refused.
Each file is read once from its descriptor. On a host that cannot pin a walk
(Windows), the helper checks by `lstat` and then opens by name, so it refuses a
planted link but not a swap race; Windows runs setup only under the unsandboxed
opt-in (section 4.5). The digest is a SHA-256 over the
manifest bytes and the script bytes.

The gateway then writes those same script bytes to a read-only file in a
gateway-owned folder, `<data_home>/worktree-setup/<id>/`, and runs that copy with
the worktree as its working directory. The agent can change the worktree while the
setup waits in the queue; it cannot change what runs. The status record keeps the
digest of what ran.

`worktree-setup` is a new crew-home leaf, and a leaf the sandbox lists in none of
`_CREW_HIDDEN_LEAVES`, `_CREW_READONLY_LEAVES` and `_CREW_SANDBOX_VISIBLE_LEAVES`
(`src/kiro_crew/sandbox_leaves.py`) is writable from a sandboxed shell. So PR 2 adds
it to `_CREW_READONLY_LEAVES`, and to `_CREW_CHILD_WITHHELD_LEAVES` (a foreign harness has
no need to read it), the pairing `test_sandbox_governance_mask` checks: the script can still run its own copy, and neither the
agent nor the script can change the copy, the log or the status record. A test pins
that a sandboxed process cannot write under it. Files the script itself calls (`package.json` scripts, a
`Makefile`) are read from the worktree and are not in the digest. Section 7 says why
that is acceptable.

### 4.3 When it runs

One call, `worktree_setup.schedule(repo, path, kind, notice_target)`, sits at each
path's success point. It returns at once; the run goes to a small executor, at most
2 at once, one per worktree.

| Path | Called after | Notice goes to |
|---|---|---|
| Follow-up card | `_create_worktree_sync` answered 200, new or reused | the dashboard chat the card opens on the worktree |
| Code channel | `create_or_adopt_worktree` returned a worktree it made or reused | the owner's dashboard bell, never the channel |
| Bot worktree | `ensure` returned a worktree | the worker's dashboard chat |
| `isolate: "worktree"` | `prepare_run_worktree` returned | the parent session's chat, plus the run's `spawn_status` and completion event |

`schedule` is called on reuse too, and runs only when that worktree path has no
record that setup ran to an end (an exit code or a timeout) for that digest. A skip
(not approved, no sandbox, refused by policy) and an `interrupted` run are not such a
record. So a tree whose first setup was lost to a crash or a failed bind gets its
setup on the next reuse, a skipped tree runs once the reason is gone, and a tree set
up once is not set up again. A code channel that adopts its own earlier worktree whose HEAD moved
(`adopt_confirmed_worktree` in `git_ops.py`) does not call `schedule`: that tree was
made by an earlier bind, which already scheduled its setup. The follow-up card sends its prompt and the first turn starts while setup
runs.

### 4.4 Platforms

On POSIX the copy is run directly, with no shell; its `#!` line picks the
interpreter, and the copy is made executable. On Windows `windows_script` is used
when set, else `script`. A `.ps1` runs under `powershell -NoProfile -File`, which
obeys the host's execution policy; a refusal by that policy is a normal failure, and
the gateway never bypasses the policy. A `.cmd` or `.bat` needs `cmd.exe`, so it is
refused when the worktree path or the copy's path holds `&`, `^`, `%`, `|`, `<` or
`>`. Any other suffix is refused. Section 4.5 decides whether Windows runs at all.

### 4.5 Sandbox, environment, governance

- **The operator's tier, never looser than `standard`.** Every setup spawns through
  `sandboxed_spawn_argv` at the tier `_spawn_tier()` returns
  (`src/kiro_crew/channel_host/mcp_stdio.py`): the operator's `agent.sandbox`, raised
  to the governed `sandbox.min_level` floor, and then never below `standard`. So
  `auto` and `off` give `standard`, and `cc` and `strict` stay as set. Script hooks
  use the same rule (`_prepare_at_hook_tier` in
  `src/kiro_crew/hook_runtime/script_hooks.py`), and so do a task run's git spawns
  (`operator_spawn_tier` in `src/kiro_crew/git_coord.py`). The reason is the same
  here: the agent can write the files the script loads, so `strict` and `cc` must
  hide from the script what they hide from the agent. The tier is the same as a
  hook's; what is hidden is more, because a hook passes no extra paths to hide and
  setup does (next bullet). `_spawn_tier()` reads config
  and the floor, not a session, and none of the four create functions carries one.
  The floor is read in the caller's platform context, so `schedule` captures that
  context (`contextvars.copy_context`, as `run_script_hook` does), and the executor
  reads the tier and runs the spawn in it, when the run starts. (Checked on main at
  `19cb1d73af`.)
- **Credential folders and token files are hidden.** `standard` leaves `~/.aws`,
  `~/.ssh` and `~/.kube` readable on purpose (the top of `src/kiro_crew/sandbox.py`),
  and `~/.config/gh` too: it is in `_STRICT_DIRS` and not in `_STANDARD_DIRS`
  (`src/kiro_crew/sandbox_tiers.py`). It also leaves the home token files readable
  that only `cc` and `strict` hide (`_CC_FILES`): `~/.netrc`, `~/.git-credentials`,
  `~/.pypirc` and `~/.npmrc`. So the spawn passes the four folders and the first
  three files, each where its tier leaves it visible, as `extra_hidden_dirs`. That
  parameter of `sandboxed_spawn_argv` takes a file as well as a folder
  (`sensitive_files` in `src/kiro_crew/sandbox_plan.py`), and a channel server's
  spawn already uses it to hide the gateway's secret files (`mcp_stdio.py`). Both
  backends apply it, the Linux namespace and the macOS Seatbelt profile, and a path
  that does not exist is skipped. `~/.npmrc` stays readable at `standard`, because
  an install from a private registry reads it (open question 3).
  - `strict` already hides all of these, but for `~/.ssh/known_hosts`.
  - `cc` already hides `~/.aws` (but for a read-only copy of `~/.aws/config`),
    `~/.kube` and the four files. Setup adds `~/.ssh` and `~/.config/gh` there.
  - The cost: a setup that needs one of them, such as a private git dependency over
    SSH, fails there, and the failure notice shows the error.
- **Network.** The script can use the network at every tier. The Linux launcher
  makes a user and a mount namespace and no network namespace (`sandbox.py`), and
  the Seatbelt profile denies only named unix sockets. The Review card says so
  (section 5).
- **No sandbox, no run.** Where the host has no sandbox backend, which is every
  Windows host today, setup is skipped with "skipped: no sandbox" unless the owner
  set `agent.sandbox_allow_unsandboxed_exec`, the same opt-in `_run_git` honours.
  The opt-in does not apply under a policy floor that mandates a sandbox. Under the
  opt-in the spawn is not wrapped, so nothing is hidden (`credential_mask_applies`
  in `src/kiro_crew/sandbox_spawn.py`); the Review card says that too.
- **Environment.** The allowlisted environment script hooks get
  (`_HOOK_BASE_ENV_KEYS` in `src/kiro_crew/hooks.py`), so what `npm` or `uv` finds
  there is what a script hook finds today. `SSH_AUTH_SOCK` is not on that list, and
  `sandboxed_spawn_argv` does not forward it, so the script cannot use the owner's
  ssh-agent. Added to it:

| Variable | Value |
|---|---|
| `KIROCREW_WORKTREE_PATH` | the new worktree root |
| `KIROCREW_WORKTREE_SOURCE` | the main checkout it was made from |
| `KIROCREW_WORKTREE_BRANCH` | its branch, empty when detached; an agent can pick it, so quote it |
| `KIROCREW_WORKTREE_BASE` | the commit it was made at |
| `KIROCREW_WORKTREE_KIND` | `followup`, `channel`, `bot` or `run` |

- **Governance.** The runner asks `capabilities.script_hooks` the way
  `run_script_hook` does, with no session key (policy-only resolution): the
  capability check, then `event_refusal` with event `WorktreeSetup`, then
  `hook_refusal` with a synthetic hook named `worktree-setup` and the copy's path as the command. A
  policy that lists only other events, hooks or commands therefore refuses it, which
  fails closed. A policy with no `capabilities.script_hooks` key leaves it
  ungoverned, as it leaves script hooks. A refusal records "skipped: refused by
  policy".
- **Timeout.** The process tree is killed through `platform_compat`, as for a
  script hook.

### 4.6 Output and how a failure is shown

stdout and stderr go to one log at `<data_home>/worktree-setup/<id>/log`, drained
with a cap of 1 MiB (the rest is counted and dropped). That folder is the gateway's,
not the worktree's, so the agent cannot rewrite what the owner reads. A status record
beside it holds path, repository, digest, start, end, exit code, timed out, and the
last 40 lines.

| Where | Running | Succeeded | Failed |
|---|---|---|---|
| Notice target (section 4.3) | "Setting up worktree..." chip | chip clears | notice: exit code (or "timed out after N s"), last 40 lines, Open log, Run again |
| The agent's next turn in that worktree | one context line: setup is running | nothing | the exit code and the last 20 lines, inline, marked as untrusted tool output |
| `spawn_status` / completion event of an isolated run | `worktree_setup: running` | `exit 0` | exit code and last 20 lines |

A failed setup never removes the worktree or blocks the chat. The worktree stays
usable, as a dev container does after a failed `postCreateCommand`.

At gateway start, a record still marked running becomes `interrupted`. Records and
logs are pruned when their worktree is removed, and any older than 30 days.

### 4.7 Cost when unset

At each success point: one no-follow open of `<worktree>/.kiro`, then of
`worktree-setup.json`. A missing entry returns before anything else: no git process,
no thread, no record.

## 5. Consent and carry-over

A new record kind in the same store as `project_hooks_consent.json`, on the same
floor:

- **Keyed by repository, not folder.** `worktree_setup: {<git common dir>: digest}`,
  with the common dir from `checkout_of`. Every worktree of one repository answers
  the same common dir, so the approval keeps covering new worktrees after the one
  it was given in is removed. Same bytes in another repository still ask.
- **Only the owner's own yes counts.** kiro-cli's workspace trust does not, and
  neither does the folder's KAS hooks `on`.
- **One digest per repository**, on purpose: a repository whose branches carry two
  versions of the script asks again when the version changes, so an approval never
  covers bytes older than the last one given. Open question 5 asks
  whether a small set per repository is better.
- **Turn off** drops the repository's entry. An unreadable store fails closed.
- **Cap.** 1000 repositories, as `_MAX_FOLDERS`; a full record refuses a new
  approval rather than drop an old one.

Asking: when a worktree has the file and no approval for its digest, setup does not
run. The notice target shows "This repository has a worktree setup script", once per
repository and digest, with Review. Review opens a card with the whole manifest and
script text and three answers:

| Answer | Stores |
|---|---|
| Run once | a one-shot grant for this worktree path and digest, used by that run |
| Always for these bytes | the repository's entry with this digest |
| Not now | nothing; asks again for the next new digest |

Above the answers the card says, in plain words:

- The script, and any program it starts, runs on this computer each time Kiro Crew
  makes a worktree of this repository. It can change files in the repository.
- Only the two files shown are checked. The script can run other files of the
  repository, such as the scripts in `package.json`. Those can change on any branch,
  and a change to them does not ask again.
- The script can use the network.
- The script cannot read the credentials in `~/.aws`, `~/.ssh`, `~/.kube` or
  `~/.config/gh`, or the files `~/.netrc`, `~/.git-credentials` and `~/.pypirc`.
  Two files stay readable at some sandbox levels: `~/.aws/config` at `cc`, and
  `~/.ssh/known_hosts` at `strict`.
- The script can read your other files as far as this computer's sandbox level
  allows. At `standard` the card names `~/.npmrc`, which can hold a registry token.
- Where the owner turned on running without a sandbox: nothing is hidden from the
  script on this computer.

Run once and Always both start setup in the worktree the notice came from.
The card's answer carries a nonce minted with that card and bound to the digest and
path, and is accepted only through `is_owner_dashboard_request`. A plain `PUT` with
the right body and no live card is refused. The limit the existing consent route
states holds here too: the owner gate is an identity check, not proof that a human
clicked.

## 6. Where the digest's bytes come from

From the new worktree's own checkout. For a reused Bot branch that holds agent
commits, those bytes may be agent-written. The digest then differs from the approved
one, so the owner sees the Review notice instead of a silent run. That notice is the
defence, and the card shows the bytes in full for that reason.

## 7. Threat model

| Threat | Answer |
|---|---|
| A cloned repository runs code with no one asked | Nothing runs without the owner's approval of these exact bytes (section 5) |
| A branch edits the script after approval | The digest changes, so it asks again |
| The script is swapped between the check and the run | The checked bytes are copied to a gateway-owned file and that copy runs (section 4.2) |
| A link points the manifest or script outside the worktree | The no-follow walk refuses a link at any level |
| Text past what the card shows | Files over the cap are refused, so the card shows every byte |
| A branch edits a file the script calls (`package.json`) | Not in the digest, and no new question. It runs at the operator's `agent.sandbox` tier with the policy floor, never looser than `standard` (section 4.5), with a scrubbed environment. That is the tier a consented `.kiro/hooks` command runs at (`_prepare_at_hook_tier`), with more hidden: four folders and three token files. Skipped where there is no sandbox. The card says so |
| That edited file reads the owner's credentials and sends them out | At `standard` the tier leaves `~/.aws`, `~/.ssh`, `~/.kube`, `~/.config/gh` and the home token files readable, and no tier blocks the network. So setup hides the four folders and `~/.netrc`, `~/.git-credentials` and `~/.pypirc`, each where its tier leaves it visible, and passes no `SSH_AUTH_SOCK` (section 4.5). The script cannot read the credentials in them. Two exceptions the tiers make stay: a read-only `~/.aws/config` at `cc`, and `~/.ssh/known_hosts` at `strict`. Still readable at `standard`: `~/.npmrc`, which an install from a private registry reads (open question 3), and the person's other files. The card says each of these (section 5) |
| The host is set to `strict` or `cc` and the script runs looser | It does not: the tier is the operator's, never looser than `standard`, so the script sees no more than an agent's shell at that tier (section 4.5) |
| The agent approves its own script | The store is on a floor the agent cannot write, and the route needs the owner gate and a live card's nonce. The owner gate is an identity check (section 5) |
| The agent forges the log the owner reads | The log is under the data home, not the worktree |
| A non-owner causes a worktree (code channel) | The notice and card go to the owner's dashboard, never the channel |
| A script that never ends, or floods output | Timeout, then the process tree is killed; 1 MiB cap |
| `post-checkout` sneaks back in | Unchanged: every add still passes `_git_no_repo_code()` |
| The script plants a hook in the repository's shared `.git/hooks` | In that worktree it can do what a shell at the operator's tier can do, no more; outside it, less, as the credential folders and token files are hidden. A planted hook would run on the person's own later git commands outside Kiro Crew; an agent's shell at that tier can do the same today. The card says the script can change files in the repository |

## 8. Invariants and tests

- A repository with no manifest: no thread, no record, no git process (count calls).
- No approval: the script never starts; the status says "skipped: not approved".
- An approval for repository R runs in a new worktree of R after the worktree it was
  given in is removed; a different digest does not; another repository does not.
- Rewriting the script after `schedule` and before the run changes nothing that runs.
- A symlinked `.kiro` or `scripts` folder is refused.
- A script over 64 KiB is refused before any card.
- The create route returns before the script ends (a script that sleeps 30 s).
- Timeout kills a child the script started.
- A failure shows the exit code and the last lines; the worktree is kept.
- A tree already set up is not set up again on reuse; a tree whose setup never ran
  is set up on its next reuse.
- No sandbox backend and no opt-in: "skipped: no sandbox".
- With `agent.sandbox` set to `strict`, the setup script runs at `strict`; `cc`
  gives `cc`; `auto`, `standard` and `off` give `standard`; a policy floor of
  `strict` over `auto` gives `strict` (the cases of
  `test/test_script_hooks_sandbox_tier.py`).
- At `standard` the spawn names `~/.aws`, `~/.ssh`, `~/.kube`, `~/.config/gh`,
  `~/.netrc`, `~/.git-credentials` and `~/.pypirc` as hidden, and not `~/.npmrc`. A
  script run there cannot read a file in the folders, or one of the three files.
- At `cc` the spawn names only `~/.ssh` and `~/.config/gh`, so `~/.aws/config` stays
  readable; at `strict` it names none.
- The script's environment has no `SSH_AUTH_SOCK`.
- A card answer without a live nonce is refused.
- A sandboxed process cannot write under `<data_home>/worktree-setup/`.
- A skipped tree runs after approval; a tree `adopt_confirmed_worktree` adopts is not scheduled again.

## 9. Alternatives

| Alternative | Why not |
|---|---|
| Let git run `post-checkout` | Repository code with no consent, and on every checkout, not only create |
| A new `WorktreeCreated` script hook event | Hooks are the owner's commands in Crew config; the gap is the repository's own step. An event can be added later on the same success points |
| Owner-only setting, no repository file | Every person on a team writes the same command again. Kept as open question 2 |
| Run before the first turn | Puts a slow install on the first-message path. Kept as open question 1 |
| Take the tier from the asking session | The create functions carry no session, and a run's session does not exist yet. The operator's tier needs none (section 4.5) |
| Always run at `standard` | On a host set to `strict` or `cc`, files the agent can edit would run with more access than the agent has |
| Ask again when a file the script calls changes | The gateway cannot know which files a script will load: `npm ci` alone reads `package.json`, the lock file and every install script of a dependency. A digest over a guessed list asks on most branches and still misses files. Hiding the credential folders and token files bounds every called file at once |

## 10. Rollout and back-out

Off unless a repository ships the file and the owner approves it. Back-out is
deleting the file, or Turn off. Removing the feature leaves only the status folder
under the data home, which nothing reads after that.

## 11. Open questions, with proposed defaults

1. Should a manifest be able to ask that the first turn wait for setup
   (`"before_first_turn": true`)? Default: no. The agent is told setup is running.
2. Should the owner also be able to name a setup script per repository in Crew's own
   settings, with no repository file and no card? Default: not in this RFC.
3. Should a private registry token reach the script? Default: none is passed in.
   The script reads what its tier lets it read, less what section 4.5 hides. At
   `standard` that includes `~/.npmrc`; hiding it too would break an install from a
   private registry on a `standard` host. `cc` and `strict` already hide it.
4. Limits, one place: timeout 300 s (cap 1800 s), manifest 4 KiB, script 64 KiB, log
   1 MiB, 2 setups at once, 30-day retention. Default: as stated.
5. Should the record keep a small set of approved digests per repository (say the
   last 4), so two long-lived branches with different scripts do not ask again on
   every switch? Default: no, one digest. A set keeps old approved bytes runnable
   after the owner approved newer ones, which is more than one yes said. It also
   weakens section 6: a reused branch could go back to an older approved,
   agent-written script with no Review notice.
6. Should a task run's worktree (`git_coord.py`) get the same no-hooks guard and the
   consented setup? Default: not in this plan, and not one of the eight PRs in
   section 12. The guard alone is a small, separate fix worth its own PR.

## 12. PR plan

Each PR stays under about 300 lines of code; tests are extra.

| PR | Content |
|---|---|
| 1 | Manifest parse, size caps, no-follow reader, digest. No caller |
| 2 | Runner core: gateway-owned copy, `worktree-setup` in `_CREW_READONLY_LEAVES`, spawn through `sandboxed_spawn_argv` at `_spawn_tier()` with the captured context and the credential folders and token files hidden, governance checks, timeout, log drain, status record. No caller |
| 3 | Runner edges: executor, Windows mapping and refusals, startup reconcile, pruning |
| 4 | Consent record kind keyed by common dir, one-shot grant, owner-gated route with card nonce |
| 5 | `schedule` at the four success points and the status in `spawn_status`, plus the agent context line |
| 6 | Dashboard: running chip and failure notice with Run again |
| 7 | Dashboard: Review card, with the plain-words lines of section 5 |
| 8 | User docs: a `src/kiro_crew/docs` page (quote the env values) and the feature map row |
