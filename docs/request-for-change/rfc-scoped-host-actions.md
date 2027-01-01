---
title: Scoped host actions for sandboxed agents, approved by the owner
summary: "Nothing built. It changes no code. Answers [#44253](https://github.com/kirodotdev/KiroCrew/issues/44253), including its native Windows comment. A maintainer accepted the direction on 2027-01-01 ([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)). Work starts with phase 0 and phase 1 only (probe and declare), and its four open decisions went as proposed. Verified at `a43d031558`: `drop_privileges` sets `NO_NEW_PRIVS` before the Linux sandbox runs the agent, so `sudo` fails there, `build_token` gives a masked Windows harness a standard-user token at Low integrity, and `sandbox_floor_refusal` refuses an enforced harness whose tier is `off` (checked again at `794379ef9c`). No typed, owner-approved route lets a sandboxed agent run a host task outside the sandbox, and none elevates. Its Windows half depends on the Windows agent channel RFC of the open [#56244](https://github.com/kirodotdev/KiroCrew/pull/56244)."
status: accepted
author: neilieva
created: 2026-12-20
last-audited: 2026-12-20
audited-at: a43d031558
doc-pr: 56341
implementation-prs: []
tracking-issues: [44253]
supersedes: []
superseded-by: []
---

# RFC: Scoped host actions for sandboxed agents, approved by the owner

- Status: `accepted` by maintainer bolichen97 on 2027-01-01
  ([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)).
  The direction is accepted, and work starts with phase 0 and phase 1 only (probe and
  declare). Phases 2 to 5 are not started. The four open decisions went as this document
  proposed, and each is marked **Decided** where it arises. Nothing is built.
- The maintainer said
  [#44253](https://github.com/kirodotdev/KiroCrew/issues/44253) needs a design sign-off
  before any change for it can merge
  ([comment of 2026-11-29](https://github.com/kirodotdev/KiroCrew/issues/44253#issuecomment-7248480551)).
  This document is that design.
- Author: neilieva
- Tracks [#44253](https://github.com/kirodotdev/KiroCrew/issues/44253) and the native
  Windows case in its
  [comment of 2026-12-20](https://github.com/kirodotdev/KiroCrew/issues/44253#issuecomment-7893515269).
  Related: [#55733](https://github.com/kirodotdev/KiroCrew/issues/55733) (asks whether
  Computer Use should refuse terminals and OS permission prompts by default),
  [#54245](https://github.com/kirodotdev/KiroCrew/issues/54245) and the open
  `rfc-windows-agent-channel.md` (PR
  [#56244](https://github.com/kirodotdev/KiroCrew/pull/56244)), which this design's
  Windows half depends on (5.3), and the closed
  [#39721](https://github.com/kirodotdev/KiroCrew/issues/39721), which scoped the sandbox
  in the other direction.
- Claims about main were checked at `a43d031558`, and those in section 2.1 again at
  `d9a786943b`. The edits of 2026-12-27 were checked at `794379ef9c`, and those of
  2026-12-31 at `1483d18fd6` and `19cb1d73af`. Each claim names a file and a symbol.
  A claim this document could not check on a running host says "unverified" where it
  is made. Section 10 lists them, and phase 0 measures the ones a phase depends on.
- The four decisions this document asked the maintainer for are marked **Decided**
  where they arise, each with a link to the decision. Section 6 names what each phase
  still waits on. The decision starts work with phases 0 and 1 only.
- This is a large change under CONTRIBUTING.md: it moves a trust boundary. The sandbox
  itself stays as it is, and a new, owner-approved path leads out of it.

## 1. Summary

An agent in the sandbox cannot run a host task as root on Linux, or as an
administrator on Windows. On Windows it also cannot write most places outside its
project. So on a host the owner runs alone, every such step goes through the owner by
hand: the agent prints a command, the owner pastes it into a terminal, and pastes the
result back.

This document proposes **host actions**: named, typed tasks the owner declares ahead
of time. An agent asks for one with one tool. The gateway holds the call for the
owner, records an approval for that one call, and runs it outside the sandbox.
Elevated actions run through a small runner that only an administrator can install
or change, and the runner runs nothing the gateway has not approved and handed it
itself. The sandbox does not change for anything.

It reuses the shape `aws_access` has on main: a tool call held for a person by
`person_ask`, an approval recorded only for a call the hold saw, a gateway that acts
outside the sandbox, and a security event log row for each step. Section 5.4 says
where it needs a stricter contract than the AWS one.

## 2. Motivation

### 2.1 What main does

| Step | Where (at `d9a786943b`) |
|---|---|
| The Linux launcher drops every capability and sets `NO_NEW_PRIVS` before it runs the agent, so `sudo` inside the sandbox fails | `drop_privileges` in `src/kiro_crew/sandbox_launcher_parts/exec_lockdown.py` |
| The Linux sandbox shares the host's process ID namespace, so a sandboxed process may see other processes' command lines (unverified that `/proc` shows them inside the sandbox) | the docstring of `install_seccomp` in `src/kiro_crew/sandbox_launcher_parts/exec_lockdown.py` ("no CLONE_NEWPID here") |
| On native Windows, the harnesses in `WINDOWS_MASK_STATE_FOLDERS` (Codex, OpenCode, Copilot CLI and Strands) run as a standard user at Low integrity, and the folders they must write get a Low label. Windows' default no-write-up rule keeps a Low process out of every other folder, as the #44253 Windows comment reports | `WINDOWS_MASK_STATE_FOLDERS` in `src/kiro_crew/agent_sdk/tool_gate.py`, module docstring and `build_token` in `src/kiro_crew/sandbox_windows_launcher.py`, started by `_windows_mask_argv` in `src/kiro_crew/acp/launch.py` through `sandbox_windows.mask_argv` |
| An enforced harness does not start unmasked. Its tier is `agent.sandbox` raised to its `agent.harness_sandbox` floor and then to the governance `sandbox.min_level` floor when one is set. On Linux and macOS the session is refused when that tier is `off`, when the gateway already runs inside a Kiro Crew sandbox, or when there is no sandbox backend. On native Windows a harness in `WINDOWS_MASK_STATE_FOLDERS` starts masked unless `mask_refusal` gives a reason (a tier of `off` is one), and any other enforced harness is refused | `harness_sandbox_mode` and `sandbox_floor_refusal` in `src/kiro_crew/agent_sdk/tool_gate.py`, `credential_mask_applies` in `src/kiro_crew/sandbox_spawn.py`, `mask_refusal` in `src/kiro_crew/sandbox_windows.py` through `effective_sandbox_mode` in `src/kiro_crew/sandbox_tiers.py` |
| So the owner's only way out today is `agent.sandbox=off` with an unenforced harness, which removes the sandbox for every agent on that harness. Where a governance `sandbox.min_level` floor above `off` is set, even that fails, because `wrap_argv` raises `off` to the floor for every harness | same, and `harness_sandbox_mode` in `src/kiro_crew/agent_sdk/tool_gate.py`, which raises `off` only by the `agent.harness_sandbox` floor of each enforced harness, and `wrap_argv` in `src/kiro_crew/sandbox_wrap.py`, which applies the governance floor |
| A tool call can be held for a person. Two kinds of call stay held under every approval mode: an organization's `ask` rule on a KAS call, and a deny rule held for a person (a disk or home wipe, a refused protected-branch push, a reverse shell). Every approval mode and the Trust and YOLO sweeps answer a first use of the AWS access tool. In a messaging conversation only the owner's own Trust or YOLO answers it | `needs_person`, `held_past_trust` and the module docstring in `src/kiro_crew/person_ask.py`, the module docstring of `src/kiro_crew/web_ask_rule.py`, `HELD_FOR_A_PERSON_RULE_IDS`, `HELD_FOR_A_PERSON_PREFIXES` and `DEFAULT_STOP_HELD` in `src/kiro_crew/security/deny_scope.py` |
| The AWS route acts outside the sandbox only for a call the hold saw, but its spend matches session and argument digest only and ignores the call id | `aws_vend.state.note_approval` and `aws_vend.state.take_approval` in `src/kiro_crew/aws_vend/state.py` |
| Each AWS step leaves one security event log row, and a failed write never stops the answer | `audit` in `src/kiro_crew/aws_vend/handout.py`, through `SecurityEventLog.log_api_access` in `src/kiro_crew/sel.py` |
| A case-insensitive search of `src/kiro_crew` for the "no new privileges" text finds no guidance for the `sudo` failure | `src/kiro_crew/deny_guidance.py` |
| The gateway's systemd unit sets no `NoNewPrivileges`, so the gateway can run `sudo` where the owner's sudoers allows it | `render_unit` in `src/kiro_crew/service/linux_unit.py` |
| `/etc/kirocrew` is where that unit reads its `EnvironmentFile` | `ENV_DIR` and `ENV_FILE_PATH` in `src/kiro_crew/service/linux_unit.py` |
| Script cron bodies are agent-writable and run in a sandboxed subprocess through `wrap_argv`. Native Windows has no OS sandbox backend. There a script cron with no secret grant runs unconfined (`wrap_argv` hands back its argv unwrapped) when `sandbox_allow_unsandboxed_exec` is true (the Windows default) and no governance `sandbox.min_level` floor requires a sandbox. Otherwise `wrap_argv` refuses, and the cron does not start. A cron with a secret grant is refused whenever it would run unconfined | module docstring and `run_script_sandboxed` in `src/kiro_crew/cron_script.py`, `wrap_argv` in `src/kiro_crew/sandbox_wrap.py`, `_no_backend_guidance` in `src/kiro_crew/sandbox_unavailable.py` |

### 2.2 What it costs

The #44253 owner runs Kiro Crew on their own cloud VM, alone, from the dashboard only.
Adding swap, installing a systemd unit or restarting a docker service each ends with a
`sudo` block the owner copies by hand. The commands run as root anyway. The owner only
carries them.

On native Windows the request has a second half. Clearing caches, reading event logs,
running `sfc` and `DISM`, and managing startup apps and updates write to
`%LOCALAPPDATA%`, `%ProgramData%` or the registry, which the Low harness cannot write.
The admin steps fail because the harness token is a standard user's. The comment says
`agent.sandbox=off` removes the mask. On main it does not: `mask_refusal` refuses a
masked harness whose tier is `off` instead (2.1). So the masked harnesses have no way
out on Windows at all.

Both cases push the owner toward `agent.sandbox=off` with an unenforced harness. Or
the owner writes their own root helper, with no record and no card. The
`rfc-host-credential-vending.md` section "Why it matters" saw the same pattern with
credentials: a sandbox with no sanctioned path moves the work somewhere worse.

## 3. Goals

1. An agent can run a task the owner declared, outside the sandbox, as the owner or
   elevated, after the owner approves that one call.
2. The agent cannot add, change or widen an elevated action. Only an administrator,
   acting outside Kiro Crew, can.
3. What the owner approves is what runs: the declaration as it stands at approval,
   its exact argv, and whether it is elevated, as the gateway renders them.
4. Each request, approval and refusal leaves a security event log row, and each run
   leaves one before it starts, all joined by one request id.
5. It works on Linux and native Windows. macOS gets user actions with Linux, and
   gets elevation once phase 0 shows the Linux shape holds there.
6. A person who never declares an action sees no change.

## 4. Non-goals

- No blanket root and no admin shell. There is no "run this command" action, and
  section 5.2 refuses declarations that would amount to one.
- No change to the sandbox: no tier, mask, seccomp rule, `NO_NEW_PRIVS` or integrity
  label moves for any agent.
- No per-agent or per-session sandbox off switch. Section 9.4 says why.
- No Kiro Crew handling of the owner's password. Kiro Crew never asks for it, sees it
  or stores it.
- No Computer Use route to an elevation prompt. #55733 asks to move the other way.
- No unattended elevation on Windows (5.7).
- No remote crew or connected computer runs a host action on another machine (5.9).
- No approval by anyone but the owner (5.4).

## 5. Design

### 5.1 Shape

```
agent (sandboxed) --> host_action tool --> kirocrew-core MCP --> gateway /api/host-action
                                                                   |
                     person_ask holds the call. The owner's card   |
                     shows the gateway's rendering                 | approved call only
                                                                   v
                                  +- user action: gateway runs argv as the owner
                                  +- elevated action: gateway mints a one-use ticket,
                                       starts the runner, and the runner pulls the
                                       approved request back from the gateway
                                       Linux, macOS: sudo -n <runner> (one sudoers rule)
                                       Windows: ShellExecuteEx "runas" (UAC consent)
```

Two kinds of action:

- A **user action** runs as the gateway's own account, outside the sandbox, with no
  elevation. On Windows it runs at Medium integrity, so it can write `%LOCALAPPDATA%`
  and HKCU. On Linux it covers `systemctl --user`, user caches and similar.
- An **elevated action** runs as root or as an administrator, through the runner of
  5.6 and 5.7.

A user action runs with the owner's rights, which is the point of it. Section 5.2 keeps
its program and params away from Kiro Crew's own state and the credential homes, and
the owner sees each declaration whole before it exists.

### 5.2 Declaring an action

A declaration is one JSON object, checked against a versioned JSON Schema that phase 1
publishes with canonical rendering rules:

| Field | Meaning |
|---|---|
| `id` | short name, `[a-z0-9-]{1,48}` |
| `title` | one line the card shows, at most 80 characters |
| `program` | absolute path of the program to run |
| `args` | a list of fixed words and `{param}` slots. A shell string is refused |
| `params` | each slot's type: `enum` (a listed set), `int` (a range, rendered in decimal), `path` (under listed roots, resolved before the check), `name` (an anchored pattern in a fixed regex dialect), each with a length cap and a `dash_ok` flag, false by default |
| `elevated` | `true` or `false` |
| `read_only` | the owner's statement that the action changes nothing. Only a `read_only` user action may use `ask: first` |
| `ask` | `each` (every call) or `first` (the first call in a session for one argv, 5.4). Elevated actions are always `each` |
| `timeout_s` | wall clock cap, default 300 |
| `sha256` | the hash of `program` and of any script it is given as a fixed argument. Required unless the file is root-owned (POSIX) or admin-only (Windows) |
| `output` | `capped` (stdout and stderr, capped) or `exit_code` (only the exit code). Elevated actions default to `exit_code` |

Refused at declare time and at run time, for both kinds:

- A `program` that elevates or switches user: `sudo`, `su`, `doas`, `pkexec`, `run0`,
  Windows `runas.exe` and `sudo.exe`, matched on the resolved file.
- A shell or an interpreter (`sh`, `bash`, `zsh`, `cmd.exe`, `powershell.exe`,
  `pwsh`, `python`, `node` and the like) unless its script is a fixed argument with a
  `sha256`, and every param is an `enum` or an `int`. Free text never reaches a
  program that runs text as code.
- A `program` or script in a folder the agent can write: its project, its scratch, a
  Low-labelled folder on Windows, or any folder below one (5.8).
- A fixed word in `args` that names an existing file or folder the agent can write. For
  an elevated action, also one a non-admin can write. A fixed word is checked like a
  `path` root, so the bytes root reads cannot change under an unchanged argv.
- A `program`, script or `path` root inside the data home, or one that
  `security.is_sensitive_path` refuses. That check covers `sensitive_home_dirs()` and
  the installed apps' declared credential masks. So no action reads a credential home
  or writes Kiro Crew's own state through a param. The one exception is the
  `host-actions-scripts` folder below, where a declared script runs from.
- On macOS, a user action whose `program` has the setuid or setgid bit, because macOS
  has no `NO_NEW_PRIVS` to stop it running with raised rights (5.5).
- On Windows, a `.cmd` or `.bat` program, and `cmd.exe` as a program, because their
  argument parsing differs from `CreateProcess` quoting.
- For an elevated action, a `path` root that a non-admin can write (5.8).

The list of refused programs is a floor. It cannot be complete, since many programs
can run other programs given the right arguments. That is why every declaration is shown whole to
the owner before it exists, and why free text is kept away from interpreters.

Where they live:

| Kind | Store | Who can write it |
|---|---|---|
| user action | a new keystone leaf `host_actions.json` in the data home. A script a user action names is copied at declare time into a `host-actions-scripts` folder beside it with the same disposition, and runs from there | the owner, through an owner-gated Settings route behind `require_owner_dashboard_request` (`src/kiro_crew/dashboard/handlers/_shared_access.py`), or `kirocrew host-actions` in their own terminal. A new `host_actions.manage` row in `OWNER_RULES` (`src/kiro_crew/shared_crew/teammate_rules.py`), reason `SECURITY`, names every route that writes a declaration. The Settings control reads the same row through `useOwnerOnlyAction`. The AGENTS.md rule "A teammate has the owner's rights, and one table holds the exceptions" asks for both. Without a row the gate admits a Shared Crew teammate (`teammate_passes_owner_gate` in `src/kiro_crew/shared_crew/teammate_access.py`). The leaf joins `_CREW_SECRET_LEAVES` in `src/kiro_crew/security/paths_lists.py`, beside `computer_use.json`, and takes the `READONLY` disposition the AGENTS.md "Keystone" invariant describes, pinned by `test_sandbox_governance_mask.py`. Agent file tools cannot read or write it. A sandboxed shell can read it and cannot write it |
| elevated action (Linux, macOS) | `/etc/kirocrew/host-actions.d/*.json`, root-owned, mode `0644`, in a root-owned `0755` folder | root only |
| elevated action (Windows) | `%ProgramData%\KiroCrew\host-actions\`, with an access list that lets SYSTEM and Administrators write and the owner read | administrators only |

An agent may propose a user action through the change card route. The card shows the
whole declaration, and only the owner's press in the dashboard writes it, as the
capability card works (`rfc-bot-capabilities-no-switch.md`, section 3, "The owner's
press"). That table also records that approval modes approve the tool call that raises
the card. They do not approve the card itself. An agent cannot propose an elevated
action at all.

The owner adds an elevated action with an administrator step outside Kiro Crew's
runner (5.6, 5.7). The step validates the declaration, applies every refusal above,
prints the declaration as the card would render it with the script's hash, and asks
the owner to type the action id to confirm. Only then does it copy any script into the
catalog folder and record its hash. The declaration will often be one the agent
drafted, so this rendering is the owner's one review of a standing root action.

The shipped catalog is empty. Phase 5 adds example declarations to the docs (add swap,
restart one named systemd unit, `sfc /scannow`, `DISM /Online /Cleanup-Image
/RestoreHealth`, read one event log channel). They are examples to copy, never
installed by default.

### 5.3 Asking

One new `kirocrew-core` tool, `host_action`, with three arguments: `action` (an id),
`params` (an object) and `task` (one line on why, at most 200 characters, shown as the
agent's words). It is a thin call to a new strict internal route `/api/host-action`,
built the way `aws_access` is: `require_strict_session_key` in
`src/kiro_crew/mcp_core_parts/identity.py` on the tool side, and
`session_key_is_attested` on the route, as `api_aws_access` in
`src/kiro_crew/dashboard/handlers/aws_access.py` does.

On native Windows a masked harness cannot reach a gateway-backed tool on main: its
Kiro Crew servers get no credential and its stubs cannot open the gateway's pipe
(#54245). `rfc-windows-agent-channel.md` (PR #56244) proposes the channel that fixes
this. Until its phase 1 lands, `host_action` works on Windows only for a harness
without the mask, and the Windows phases of section 6 are blocked on it.

The tool joins `LOCAL_ONLY_CORE_TOOLS` in `src/kiro_crew/session_environment.py`,
beside `aws_access`, so a remote grant never carries it.

The session's context gets a short block, like `[AWS ACCESS]`, that lists the declared
action ids and titles, and on a Linux host one `sudo` line. When none are declared the
block is absent. The line says that `sudo` fails inside the Linux sandbox and that this
tool runs a declared task instead. A row in `src/kiro_crew/deny_guidance.py` would never
show: that module answers a call the gate refuses, and a `sudo` failure is the result of
a command the gate let run. That line is this document's answer to the error-message
half of the third ask of #44253. This document is the other half, the documented
pattern. The line is not added to the failed command's result.

A call with an unknown id, a missing or extra param, or a value that fails its type is
refused at once, with the reason and no card. Only a call that could run raises a
card.

### 5.4 Approving

A new source in `person_ask`, `host_actions.hold`, built like `aws_vend.hold.first_use`.
It needs edits in each explicit branch of `src/kiro_crew/person_ask.py`:
`needs_person`, `held_phrases`, `card_notice`, `strip_standing_grants` (which today
acts only on the AWS and soft-confirm terms) and `headless_reason` (whose `else`
branch would otherwise file a host action under `web_ask_rule`).

1. It identifies the call by the transport's trusted tool identity. A title or a
   payload is never used for this.
2. It renders the card text itself: the action title, the program, the exact argv
   after substitution, "elevated" or not, and the agent's `task` line in a separate,
   marked field below them. The tool call row's own input is replaced, as
   `first_use` replaces it with `identity.card_text`. Control and bidirectional
   characters in `task` are shown escaped.
3. It answers a term for every elevated call, and for a user action as its `ask`
   says.

**Who approves.** Only the owner, on the dashboard, can answer the card. A teammate on
a shared crew, a channel card (Slack, Telegram), a Bot's worker and a sub-agent's
surface cannot. A surface with nobody to ask refuses the call. This is narrower than
the AWS card, which any person can answer. Which check proves that the browser that
answers is the owner's is unverified. Phase 2 reuses the owner check the decision
`docs/decisions/2026-12-12-a-shared-crew-teammates-own-turn-is-not-the-owners-turn.md`
relies on.

**Approval modes.** This document proposed that the host action term is held past
every approval mode. That makes it a new held class. On main every approval mode
answers a first AWS use: `held_past_trust` drops `aws_hold.HELD_PHRASE`, and the
`person_ask` module docstring says every mode and the Trust and YOLO sweeps answer it.
Main holds two kinds of call past every mode: an organization's `ask` rule on a KAS
call and the deny rules held for a person (`deny_scope.HELD_FOR_A_PERSON_*`, section 2.1).
**Decided:** AGENTS.md ("YOLO and Trust stay unbound") and
`docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md` forbid a new card,
held rule, cap or extra approval beyond the table in
`docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`.
Only a new decision entry can add one. It must quote @bolichen97's words, link the
comment they are in, and say which calls ask, in which mode and how often.
This design adds several: the host action card held past every mode
(each elevated call, and each `ask: each` user action), the owner-only answer, and the
fatigue limits below. This document asked @bolichen97 for one entry that covers them,
scoped to `host_action` calls only. The maintainer decided this point as recommended,
in these words: "YOLO mode still shows the approval card"
([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)).
On this point the comment names YOLO only. Trust, the owner-only answer and the
fatigue limits rest on "decided as recommended". AGENTS.md requires a
`docs/decisions/` entry that quotes @bolichen97 and links the comment before any phase
ships the card.
The fallback, which the ruling did not take, was the soft-confirm shape of
`docs/decisions/2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md`,
as the 2026-12-21 entry amends it: under YOLO the call runs with no card, and under
Trust a person answers one card whose yes lasts for the session. A surface with nobody
to ask runs the call and writes a security log entry, as the 2026-12-12 entry says.
Under that fallback a prompt injection can run a declared elevated action with no person
asked in a YOLO chat or on a surface with nobody to ask, and in a Trust chat it can run
any action that a yes in that session already covers. Goal 1 and the "Every elevated call
asks the owner" row of section 8 then hold only outside Trust and YOLO and only where a
person can answer, and the person who answers need not be the owner.

**The approval record.** It is its own small store, `host_actions.state`, with a
stricter contract than `aws_vend.state`:

- Recorded only for a call the hold saw, keyed on session, call id, a digest of the
  normalized arguments and a digest of the declaration as the card rendered it.
- Spent once, by the route, which must present the same call id and the approval's
  token. The AWS `take_approval` matches session and argument digest only. How the call
  id and token reach the route is unverified: `note_approval` reads the call id from
  the gate event, and `api_aws_access` receives only `X-Session-Key` and a body.
  Phase 0 names the channel.
- Short-lived (60 seconds proposed).
- Checked again at run time: a declaration whose digest changed since the card is
  refused `declaration_changed`.

An `ask: first` yes is remembered for that action, that argv digest and that
declaration digest, in the session the yes was given in, until that session or the
gateway stops. This is narrower than `aws_vend.state.confirm`, which remembers an
identity for every chat. A different session, a different argument or an edited
declaration asks again.

**Fatigue.** The owner sets which actions can ask. The gateway limits how often:

- One pending host action card per session. A second call waits for the first answer
  or is refused.
- A denied call (same action, same argv) is refused with no card for 10 minutes.
- At most 10 host action cards per session per hour, then refusals until the hour
  ends. The numbers are proposals for phase 2 to tune.

A call that reached the tool any other way (a pre-approved server entry, a harness
that approves inside itself, an approval mode that never asked the hold) finds no
approval and is refused. That answers, for this one tool, the question
`rfc-sandbox-ipc-capability.md` section 2 leaves to #10429. This document does not
depend on or change that RFC's IPC design.

### 5.5 Running a user action

The gateway runs `program` with the substituted argv:

- No shell. The argv goes to `asyncio.create_subprocess_exec`.
- On Linux the child sets `NO_NEW_PRIVS` before it runs the program, so a user action
  cannot become root through `sudo` or a setuid file even on a `NOPASSWD: ALL` host.
  macOS and Windows have no such flag. There the refusals of 5.2 (setuid and setgid
  programs on macOS among them) and the declaration review carry it.
- The program file is opened, checked and hashed when declared. On Linux that same
  open file runs.
- On Windows, `CreateProcess` takes a path, not an open file. So the gateway opens the
  program, and any script it names, with no write or delete sharing, and hashes the
  bytes through each handle when a hash is declared. It runs the path and keeps the
  handles open until the program exits, so a later open cannot write, replace or delete
  those files while the program runs. The elevated runner opens its program with the
  same sharing and holds the handle while it starts the program (5.7). The gateway
  already opens a file this way on main: `_authenticated_ffmpeg` in
  `src/kiro_crew/transcribe_ffmpeg.py` hashes the bundled decoder through the handle
  `_open_windows_read_locked` opens, and holds it until `CreateProcess` has opened the
  image. Whether an interpreter can open a script the gateway holds this way is
  unverified (section 10). If it cannot, the interpreter starts, fails to open the
  script and runs none of it.
- macOS has no `fexecve` and no `/proc/self/fd`, so there the gateway runs the path it
  checked (5.8).
- An environment built from a short allowlist (`PATH` from a fixed default, `HOME`,
  `LANG`, `SystemRoot` on Windows). On Linux it also gets `XDG_RUNTIME_DIR`, and
  `DBUS_SESSION_BUS_ADDRESS` when one is found, as `systemctl_user_env` in
  `src/kiro_crew/service/common.py` resolves them, because `systemctl --user` cannot
  reach the owner's bus without them.
  No other variable of the gateway's environment is passed
  through, so no Kiro Crew secret leaks into it.
- The working folder is the owner's home.
- Stdin closed, stdout and stderr each capped (64 KiB proposed) and passed through the
  redaction the shell tool output takes before it reaches the agent (which redactor
  is unverified: phase 0 names it). Redaction is a second layer. The first is that
  the owner declared an action that reads what it reads.
- The `timeout_s` cap, then the process tree is killed.

On an elevated Windows gateway (`rfc-windows-harness-mask.md` section 5.6) a user
action must not run elevated. `build_token` today always lowers its token to Low
(`_set_low_integrity` inside it), so a Medium standard-user token needs a new helper
beside it. Until phase 4 adds that helper and phase 0 measures it, a user action on an
elevated Windows gateway is refused with one line.

### 5.6 Elevation on Linux and macOS

The gateway is not under `NO_NEW_PRIVS` (2.1), so it can run `sudo`. It never runs
`sudo <program>`. It runs one fixed command with no arguments:

```
sudo -n -- /usr/local/libexec/kirocrew/host-runner
```

and writes a one-use ticket (128 random bits) to the runner's stdin. The ticket is
never in a command line, because the Linux sandbox may be able to read other
processes' command lines (2.1).

The runner pulls the request. It connects, as root, to the gateway's runner socket,
whose path is written in the runner's own root-owned config at install. It presents
the ticket. The gateway answers with the approved request (action id, params,
declaration digest, request id) only for a live, unspent ticket it minted for an
approved call, and marks the ticket spent. The socket sits in a crew-home folder with
the `HIDDEN` disposition, so a sandboxed process cannot reach it or put a fake socket
in its place. The runner also checks the peer of the socket (`SO_PEERCRED` on Linux,
`getpeereid` on macOS) is the owner uid its config names, and that the peer's pid is
the process that ran `sudo`. A process that did not start the runner cannot answer it.

What this proves is narrower than "the gateway approved it". A sandboxed process
cannot reach the socket path, so one that could start the runner (macOS, 10) gets
nothing from it. A process of the owner outside the sandbox can both start the runner
and serve its own socket, and then run any catalog action with no card. Such a process
is on the owner's side (section 8) unless an agent drives it, so "Who may elevate"
below refuses elevation while an agent can.

The runner then:

1. reads the declaration from the root-owned catalog only, and refuses one whose
   digest differs from the approved one.
2. checks every param again with the same types and the same test vectors as the
   gateway, resolving each `path` with `realpath`. Elevated `path` roots are
   root-writable only (5.2), so nobody below root can swap a link under them after
   the check.
3. refuses a value that starts with `-` unless its slot has `dash_ok`, and any NUL,
   newline or control character. On Windows a leading `/` counts as a switch too, and
   a `path` that is a UNC path, a device path (`\\?\`, `\\.\`) or names an
   alternate data stream is refused.
4. opens the program with `O_NOFOLLOW`, checks owner root and no group or other write
   on it and on every parent folder, and for a declared `sha256` hashes the bytes it
   opened. It runs that same open file (`fexecve`, or `/proc/self/fd/<n>` on Linux).
   macOS has neither, so there the runner runs the path it checked (5.8).
   An interpreter gets its script as a `/proc/self/fd/<n>` path to a file the runner
   holds open (Linux). On macOS the script must be root-owned in the catalog folder.
5. builds the environment from nothing, sets the working folder to `/`, and runs the
   argv with no shell and the timeout.
6. returns the capped output and exit code to the gateway over the same socket.
7. writes one line to syslog (`LOG_AUTHPRIV`) with the request id, the action id, an
   argument digest, the exit code and the duration.

**Each run.** The runner also checks that the catalog file, its folder and every parent
are root-owned with no group or other write, and refuses otherwise. The runner and the
gateway exchange a protocol version first, and a mismatch is refused with a line that
names the install step.

**Who may elevate.** Elevated actions are refused while Computer Use is on and does
not refuse terminals (the `terminal` row #55733 asks about), because an agent can then
type into a terminal outside the sandbox, start the runner and answer it (5.9). On
Linux and macOS they are also refused while any agent on the gateway can run
unsandboxed: `agent.sandbox` resolving to `off`, or `sandbox_allow_unsandboxed_exec`
on a host with no sandbox backend. An unsandboxed agent can do what the owner's
account can, so it could answer its own card. The install step and `kirocrew doctor`
check these rules, and the route checks them on each elevated call. Native Windows
has its own rule for unconfined processes, in 5.7. The unsandboxed rule would refuse
elevation on every default native Windows install. On native Windows,
`sandbox_allow_unsandboxed_exec` defaults to true
(`unsandboxed_exec_platform_default` in `src/kiro_crew/config/loader_document.py`),
and the host has no sandbox backend (2.1).

**Install.** The runner is a stdlib-only Python file run by the system's root-owned
`python3` with `-I -S`, as the Windows launcher runs (module docstring of
`src/kiro_crew/sandbox_windows_launcher.py`). The gateway's own interpreter and the
`kirocrew` command are never run as root, because the owner's account can write them,
and an agent may have touched what the owner's account can write. So the install step
is not `sudo kirocrew ...`. Each release publishes the runner and a small
installer with their hashes. A check the installer runs on itself proves nothing, and
the `kirocrew` command that prints a hash is owner-writable, so the check runs before
any installer code does. `kirocrew host-actions install-runner` (no `sudo`) prints one
line for the owner to run. It copies the installer into a root-owned folder, checks the
copy with the system `sha256sum -c` against the hash, and only then runs the copy with
`sudo /usr/bin/python3 -I -S`. The owner compares that hash with the one on the release
page before running the line. The verified installer then checks the runner's hash the
same way. It writes:

- The runner, root-owned, mode `0755`, in a root-owned folder.
- The runner config (socket path, owner uid), root-owned.
- One sudoers file, checked with `visudo -c` before it is moved into place:
  `<owner> ALL=(root) NOPASSWD: /usr/local/libexec/kirocrew/host-runner ""`. The
  trailing `""` allows the runner with no arguments only.
- The catalog folder of 5.2.

Adding an elevated action uses the same installer, with `--add <declaration>`.

`sudo` with a password is not offered. The agent cannot type it, and Kiro Crew does not
take it.

**What the sudoers rule adds.** On a host where the owner's `sudo` needs a password,
the rule gives every process the owner runs outside the sandbox a way to start the
runner with no password. The ticket check limits that to requests the gateway
approved. A process that controls the gateway itself can approve its own requests, so
on such a host the rule widens what a gateway compromise reaches, from nothing to the
declared catalog. On a host that already gives the owner `NOPASSWD: ALL`, as many cloud
images do, it adds nothing. The install step says which case the host is in.

**Decided:** whether a host where the owner's `sudo` needs a password gets elevation at
all. This document proposed allowing elevation only with an explicit opt-in: on such a
host the installer refuses and writes no sudoers rule unless the owner opts in, and the
line it prints says what the rule then adds. The other answer was no elevation on that
host class. The maintainer decided as proposed: `sudo` that needs a password must be
turned on explicitly
([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)).
Phase 3, and macOS elevation in phase 5, follow that ruling.

**macOS** takes the same runner, config and rule, with one difference that phase 0 must
settle. The macOS sandbox child is not under `NO_NEW_PRIVS`, so whether it can run
`sudo -n` on the runner is unverified. The ticket check means it would get nothing if
it could, and macOS elevation is blocked until phase 0 records the answer. Whether
`/usr/local/libexec` survives macOS updates is also unverified.

### 5.7 Elevation on Windows

Windows has no `sudo` that a background service can use without a prompt, and the
harness has a standard user token. An administrator step needs UAC consent, which the
owner gives at the PC. Kiro Crew does not click it, and an agent cannot:

- UAC consent runs on the secure desktop by default, which no application can read or
  drive, and UIPI stops a non-elevated process from driving an elevated window. The
  `WindowsBackend.probe_permissions` docstring in
  `src/kiro_crew/computer_use/windows_driver.py` records both.
- When the secure desktop is off, only UIPI stands between Computer Use and the
  prompt's buttons. Today Computer Use refuses no OS prompt by policy
  (`_DENIED_BUNDLE_PREFIXES` in `src/kiro_crew/computer_use/policy.py`), which is what
  #55733 asks to change. **Decided:** Windows elevation is blocked on either the
  `os_authorization` floor of #55733 or a phase 0 record that Computer Use cannot press
  the consent prompt with the secure desktop off. The maintainer decided as proposed:
  Windows elevation waits until that prerequisite is met
  ([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)).
  The install step and the route, on
  each elevated call, read `PromptOnSecureDesktop` and `ConsentPromptBehaviorAdmin`
  and refuse elevated actions when the secure desktop is off or the prompt is skipped.

**Who may elevate on Windows.** Elevation is allowed while agents, script crons and
other processes of the owner run unconfined. On a gateway that is not elevated, each
elevated run needs the owner's consent at the PC, and a process of the owner cannot
press that prompt (the two points above). An unconfined process can raise a consent
prompt with no card, or answer its own card as 5.6 describes. Either way it cannot
approve the prompt, so the owner's consent at the PC is the person step. Section 8 lists
the prompt with no card as a residual. The checks above refuse elevation when the prompt
is off the secure desktop or skipped. On an elevated gateway there is no prompt, so the
card is the only person step. A process the gateway starts unconfined there can answer
that card, but it already runs as an administrator, so a host action adds no reach for
it (9.7). A process of the owner that the gateway did not start is on the owner's side
(section 8) unless an agent drives it. The Computer Use rule of 5.6 applies on Windows
too, and it refuses elevation while Computer Use can drive such a process.

The steps:

1. The owner approves the card (5.4). The card says "Windows will ask you to approve
   this on the PC" and shows the first eight characters of the request id.
2. The gateway mints a ticket and calls `ShellExecuteExW` with the verb `runas` on the
   runner. The runner is a small host program that the release signs and the
   installer copies into the admin-only catalog folder, so the consent prompt names
   "Kiro Crew host runner" and its publisher. Whether the release can sign this file
   is unverified. If it cannot, the fallback is the in-box Windows PowerShell 5.1 with
   `-NoProfile -NonInteractive -File` and a runner script in the same folder, and the
   prompt then names Windows PowerShell. The ticket is the only argument.
3. The owner answers the consent prompt.
4. The elevated runner pulls the request from the gateway over a named pipe whose
   access list admits Administrators and SYSTEM and refuses Low. Before it sends the
   ticket it checks the pipe's server process (`GetNamedPipeServerProcessId`) runs as
   the owner's account, from the admin-written config, at Medium or above, and is the
   process that started the runner (unverified that Windows reports the caller of
   `ShellExecuteExW` as the elevated runner's parent: phase 0 records it). So a Low or
   Medium process that created the pipe name first, and did not raise the prompt, gets
   nothing. It gets back only an approved, unspent request. The pipe needs its own
   descriptor. `_install_pipe_factory` in `src/kiro_crew/mcp_gateway/transport.py`
   gives every pipe the owner-only one today, and `rfc-windows-agent-channel.md`
   proposes a per-address registry for it. The runner pipe registers there, and its
   peer checks follow that RFC's server-pid check.
5. It does what 5.6 lists, with the Windows value rules of step 3 there, and starts
   the program with `CreateProcess` itself, so no shell or PowerShell parses the
   arguments again. It reads the catalog only, checks the declaration digest
   and every param again, opens the program by handle with no write or delete
   sharing, checks its access list and, when declared, its hash while it holds that
   handle, and runs it.
6. It returns the capped output and exit code over the same pipe. No result file is
   written.
7. It writes one event to the Windows Application log with the request id, the action
   id, the argument digest and the exit code.

On an elevated gateway `runas` raises no prompt, so the card is the only person step.
The card says so.

Any process of the owner at Medium can raise a consent prompt for the runner, since
that needs no secret. On Windows that includes script crons, whose bodies an agent can
write (9.7). Such a process can serve its own pipe to the runner it started, so if the
owner consents, it runs any catalog action. The consent prompt cannot show the request
id, because the ticket is the runner's only argument. So the owner cannot tell a real
prompt from one with no card. The card tells the owner to consent only to a prompt
that appears right after it. Section 8 lists this as a residual, and the #55733 decision above
weighs it. A Low process raising the prompt is unverified. Phase 0 records it.

Every ticket carries a not-after time of the action's `timeout_s`. If nobody answers
the consent prompt by then, the gateway gives up and spends the ticket. A prompt the
owner answers later then runs nothing. The agent is told the owner did not approve it
at the PC. Whether the process that raised a pending consent prompt can cancel it is
unverified. Running the PowerShell fallback under `AllSigned`, AppLocker or
constrained language mode is unverified, and the install step must detect it and
refuse with one line.

The administrator install on Windows has the shape of 5.6. `kirocrew host-actions
install-runner` prints the command for an elevated terminal. The command checks the
installer's hash before it runs it, and the installer checks the runner's hash before
it writes anything. It refuses a `%ProgramData%\KiroCrew` folder that already exists and is not owned by
Administrators or SYSTEM.

Unattended elevation (a task the owner registers to run with highest privileges, which
the gateway starts by name) would move consent from each call to the install. It is out
of scope. It would need its own sign-off, because it makes each approved card an
administrator action with nobody at the PC.

### 5.8 Integrity of programs and paths

A declared program or script is a TOCTOU target: it is checked, then replaced, then run.
A path param is one too.

- Elevated programs and scripts live where only an administrator can write. The runner
  still hashes the bytes it opened. On Linux it runs that open file. On Windows it
  holds the program's handle with no write or delete sharing while it starts the
  program (5.7). On macOS, which cannot run an open file, the runner runs the path it
  checked. The root-only or admin-only parent folders stop any process that does not
  run as root or as an administrator from swapping a program or script between the
  check and the run.
- A user action's program and any script it names must carry `sha256` unless the file is
  root-owned or admin-only. The gateway opens these files the same way and hashes each
  one that declares a hash. On Linux it runs the program's open file, and on Windows it
  holds the handles until the program exits (5.5). On macOS it runs the path it checked
  instead. A swap in that window needs write access to the file or to a folder above it.
  The next bullet refuses a file in a folder the agent can write, so only a process
  outside the sandbox should be able to make the swap. That bound is unverified, and
  phase 0 probes it (section 10). Section 8 lists this as a residual.
- A program, a script or an elevated `path` root in a folder the agent can write is
  refused at declare time and at run time. On Windows that set is the folders the
  harness mask labels Low, which is each live plan's `write` list (validated by
  `load_plan` in `src/kiro_crew/sandbox_windows_launcher.py`), plus every project
  folder. On POSIX it is the sandbox's write roots, from the plan the launcher builds
  (which symbol holds them is unverified: phase 0 names it).
- A user action's `path` params are checked by the gateway, and the program then opens
  them as the owner. Swapping a link there needs a process of the owner outside the
  sandbox, which is already on the owner's side (section 8).

### 5.9 Surfaces and scope

- The Settings page gets a Host actions panel. It shows the user actions (the owner
  can edit them), the elevated catalog (read-only, with the install line), whether the
  runner is installed, and the last runs from the security event log.
- `kirocrew doctor` gains one row: runner present, its hash right, sudoers rule valid,
  catalog folder owned by root (Linux, macOS), or catalog access list right (Windows).
- Governance: a new `host_actions` entry in `SCOPE_CATALOG`
  (`src/kiro_crew/platform/governance_parts/catalog.py`), with `user` and `elevated`
  values, a data change as AGENTS.md requires for a new scope. It ships in phase 2,
  before anything can run. It was the same question as "Decisions needed" 4 of
  `rfc-host-credential-vending.md`. The ruling below names this feature only.
  **Decided:** this document proposed that a governed host
  allows neither kind unless its ceiling allows it, and that a host with no ceiling
  follows the owner's declarations. The maintainer decided as proposed: if a managed
  host does not allow it, nothing in this feature runs there
  ([decision](https://github.com/kirodotdev/KiroCrew/pull/56341#issuecomment-8276995834)).
- A remote crew or a connected computer gets no host action on another machine. The
  tool is local-only (5.3).
- Pods: a pod gateway runs no host actions. A pod runs gateway code from a worktree
  (`pod_up` in `LOCAL_ONLY_CORE_TOOLS`), so the tool is refused there and the pod's
  route answers that host actions are off.
- Computer Use cannot answer the card: it refuses Kiro Crew's own window
  (`_DENIED_BUNDLE_PREFIXES`, row `kirocrew_self`). It can type into an open terminal
  on main, which is why elevation is refused while it can (5.6) and #55733 matters
  (5.7).

### 5.10 The record

Each step is one security event log row, operation `host_action`, through
`SecurityEventLog.log_api_access`, as `aws_vend.handout.audit` writes its rows. Every
row carries the request id, so one request reads as one line of rows:

- `asked`, with the session, action id, `elevated`, argv digest, the rendered argv
  (params shown as their types allow) and the agent's `task`.
- `approved` or `denied` (who answered, on which surface).
- `refused` with a code.
- `ran` with the exit code and the duration, `timed_out`, or `consent_not_given`.

For an elevated action the `asked` and `approved` rows, and a `started` row written
just before the program runs, use `critical=True`, which `log_api_access` documents
for fail-closed audits. If any of those writes fails, the action does not run. The
`ran`, `timed_out` and `consent_not_given` rows come after the effect and are best
effort. The output is never in the record. The runner's syslog or
Application log line is a second record the owner's account cannot edit.

## 6. Phases

Each phase is one PR and can stop on its own. A phase marked blocked does not start
until the named decision or probe is recorded. The 2027-01-01 decision starts phases 0
and 1 only, so phases 2 to 5 are not started.

| Phase | Ships | Exit criteria | Blocked on |
|---|---|---|---|
| 0 | Probes only, recorded in `docs/request-for-change/assets/host-actions-probes.md`, and this RFC updated to point at each verdict | each item of section 10 marked for phase 0 has a dated result from a real host | nothing |
| 1 | The schema, the keystone leaf with its `READONLY` disposition, the owner-gated Settings route with its `OWNER_RULES` row and `kirocrew host-actions` for user actions, and a host actions section in `docs/system-specs/modules/security.md` and the command in `docs/system-specs/modules/cli.md`. No tool | the leaf is in `_CREW_SECRET_LEAVES` and in the disposition pin. An agent file tool read and write are refused, and a sandboxed shell write fails. A malformed or unreadable file reads as no actions. The route answers 403 to a non-owner, a Shared Crew teammate included. Every refusal rule of 5.2 has a test | phase 0 POSIX write-roots probe (5.8) |
| 2 | The `host_action` tool, the route, the hold and its `person_ask` edits, the approval store, the fatigue limits, the governed scope and its line in `docs/system-specs/modules/governance.md`, the record, the context block with its `sudo` line, the agent's proposal of a user action through the change card, user actions on Linux, macOS and a non-elevated Windows gateway, and the security spec section updated | the tests of 6.1 for these parts pass. A user action on Linux cannot `sudo`. A setuid program is refused as a macOS user action. A user action on an elevated Windows gateway is refused | not started. The `docs/decisions/` entry for the YOLO ruling (5.4), the phase 0 owner-check, redactor and call-id channel probes. For masked Windows harnesses, also phase 1 of `rfc-windows-agent-channel.md` |
| 3 | Linux elevation: the runner, its installer, the sudoers file, the ticket socket, the `doctor` row | an approved elevated call runs as root. The owner's account cannot edit the catalog, runner or config. The runner started by hand, by the owner or from the sandbox, runs nothing without a live ticket. The ticket socket's folder is in `_CREW_SECRET_LEAVES` and in the `MASKED` list of `test_sandbox_governance_mask.py`, which checks the `HIDDEN` disposition on Linux and macOS in every sandbox mode. `_CREW_SECRET_LEAVES` puts the folder on the tool gate, so the same file's disposition pin covers it too. Every runner refusal of 5.6 has a test. On a host where the owner's `sudo` needs a password, the installer refuses and writes no sudoers rule unless the owner opts in (5.6), and a test pins that behavior | not started. Phase 0 runner probes |
| 4 | Windows elevation and Medium user actions on an elevated gateway | the consent prompt names the runner. A declined prompt reports `consent_not_given`. The runner started with no ticket, or from a Low process, runs nothing. The install step refuses with the secure desktop off | not started. The `os_authorization` floor of #55733 or the phase 0 consent prompt record (5.7), phase 0 Windows probes, phase 1 of `rfc-windows-agent-channel.md` |
| 5 | macOS elevation, the Settings panel, the example declarations | the Linux phase 3 criteria hold on macOS. The examples install and run on one Linux and one Windows host | not started. macOS elevation also waits for the phase 0 macOS probe |

### 6.1 Tests

Unit tests, in the shape of the `aws_vend` tests:

- The schema refuses a shell string in `args`, an unknown param type, an `id` outside
  its pattern, an elevated action with `ask: first`, `ask: first` without `read_only`,
  a `path` param with no roots, an escalator as `program`, an interpreter with a free
  `name` param, and a program in an agent-writable folder.
- The hold answers its term for every elevated call under `normal`, `trust_reads`,
  `trust` and, as decided in 5.4, YOLO. It answers for a user action as its `ask` says.
  `strip_standing_grants` leaves no Trust offer on the card. `headless_reason` names
  the host action term.
- Only the owner's dashboard answer approves. A teammate, a channel card and a
  sub-agent surface cannot.
- The card text is the gateway's rendering. A `task` line that holds a fake argv, a
  fake "not elevated" mark, or bidirectional characters shows only, escaped, in the
  agent's field.
- `note_approval` records nothing for a call the hold did not see. A second spend
  fails. A spend with the right digest and the wrong call id fails. A params change
  fails the digest check. A declaration edited after the card is refused
  `declaration_changed`.
- A malformed call raises no card. A second pending call in one session waits or is
  refused. A denied call is refused with no card inside its cooldown. The hourly cap
  holds.
- The route refuses an unattested session, an unknown action and a call with no
  approval, and writes a `denied` or `refused` row for each, all with one request id.
- Param checks, run in the gateway and in the runner on one shared set of vectors:
  `-rf`, `--output=/etc/shadow`, `-5` without `dash_ok`, `a\nb`, NUL, `../`, a symlink
  out of a root, a value over its cap.
- The runner refuses an id not in the catalog, a ticket that is unknown, spent or
  expired, a group-writable program, a program under a user-writable folder, a hash
  mismatch, and a script replaced after the open (the test swaps the file and proves
  the old bytes ran or nothing ran). It refuses a socket or pipe server that is not
  the process that started it, and sends that server no ticket. It refuses a fixed
  argument that names a file the agent can write.
- The environment the action gets holds none of the gateway's own variables.

Integration tests, gated on the platform like the Windows mask probes:

- Linux: install the runner in a throwaway VM from the release hash, approve one
  elevated action, check it ran as root, then prove the owner's account cannot edit the
  catalog or the runner, and that `sudo -n` of the runner from the sandbox and from the
  owner's terminal, with no ticket, runs nothing.
- Windows: approve one elevated action, answer the consent prompt, check the result.
  Decline it and check `consent_not_given`. Start the runner from a Low process and
  from a Medium one with no ticket and check it runs nothing.

## 7. Backward compatibility

Nothing changes until an owner declares an action. With no declarations the tool
answers that none exist, the context block is absent and no runner is installed. The
keystone leaf and the catalog folders are new, and only an install step creates the
catalog.

Removal runs in this order: the installer's `--uninstall` (removes the sudoers file
first, then the runner, its config and the catalog, or on Windows the catalog folder),
then the revert. The installer is a standalone file from the release, so it still works
after the revert. This document's `doctor` row ships in phase 3, so the reverted build
has no check for these files and the installer checks them: `--uninstall` lists each
path it could not remove, and when run again after the revert, it lists any that are
still there.

## 8. Security considerations

The boundary this design keeps is the one the sandbox draws: a sandboxed agent does not
reach root or the owner's account except through a call the owner approved, for an
action the owner declared. Processes the owner runs outside the sandbox are on the
owner's side of that line. On Windows that includes KAS, MCP servers and hooks, which
run unconfined there per the #44253 Windows comment (unverified here), and script crons
where 2.1 lets them run.

| Threat | What stops it |
|---|---|
| A prompt injection tells the agent to run a host action | The agent can only pick a declared action. The card shows the gateway's rendering, with the agent's words in a separate field. Every elevated call asks the owner. A surface with nobody to ask refuses |
| The agent adds or widens an elevated action | The catalog is root-owned or admin-only. The keystone leaf is not writable from the sandbox. The runner reads only the catalog and checks the approved declaration digest |
| A user action used as a back door to root | Linux children run under `NO_NEW_PRIVS`. Escalators are refused as `program`, and setuid programs on macOS. Interpreters never get free text. A program that reaches root through a daemon the owner's account may drive (the docker socket, for one) stays a residual: the card shows it as not elevated, so the owner's review of the declaration carries it |
| Argument injection | No shell. Params are typed, capped and checked by the gateway and again by the runner. A leading `-` needs `dash_ok`. Paths are resolved before the root check |
| A changed call after the yes | The approval is keyed on call id, argv digest and declaration digest, spent once with its token |
| TOCTOU on a program, script or path | Elevated files and path roots are admin-only. Hashes are checked on the bytes opened. On Linux that open file runs. On Windows the runner holds the checked handle with no write or delete sharing while it starts the program (5.7), and the gateway holds its own handles until a user action's program exits (5.5). macOS runs the checked path, a residual below (5.8) |
| A forged call from a harness that approves inside itself | No approval is recorded unless the hold saw the call |
| Anything starts the runner directly | The runner pulls its request with a one-use, short-lived ticket from a socket or pipe the sandbox cannot reach, served by the process that started it, and runs nothing without one. A process of the owner outside the sandbox can start the runner and serve it. So elevation is refused while Computer Use can drive such a process. On Linux and macOS it is also refused while an agent can run unsandboxed (5.6). On Windows, a process of the owner that starts the runner directly raises a consent prompt it cannot press. The exception is a process that an elevated gateway started unconfined. It already runs as an administrator, so direct runner access adds no reach (5.7, 9.7) |
| An unsandboxed agent answers its own card | Elevated actions are refused while Computer Use can drive a terminal, and on Linux and macOS also while any agent can run unsandboxed (5.6). On Windows the owner still consents at the PC for each run, except on an elevated gateway, where the processes it starts unconfined already run as an administrator (5.7, 9.7). Computer Use refuses Kiro Crew's own window |
| A user action reads a credential home or writes Kiro Crew state through a param | Programs, scripts, path roots and fixed file arguments under the data home or refused by `security.is_sensitive_path` are refused (5.2) |
| Approval fatigue | One pending card per session, a denial cooldown, an hourly cap, no card for a malformed call. Elevated calls always ask, so the card stays rare and means root |
| The agent presses the Windows consent prompt | The secure desktop and UIPI, plus the refusal when the secure desktop is off, plus #55733's floor if it lands (5.7) |
| A Medium process of the owner (a script cron an agent wrote) raises its own consent prompt and serves its own pipe | Residual. The owner sees a consent prompt with no card and should decline it. The prompt cannot show a request id (5.7) |
| On macOS, a user action's program or script is swapped between the gateway's hash and its run | Residual. macOS has no `fexecve` and no `/proc/self/fd`, so the gateway runs the path it checked. Files in folders the agent can write are refused (5.8), so the swap should need a process outside the sandbox, which already has the owner's reach. That bound is unverified, and phase 0 probes it (section 10). A process below root cannot swap an elevated program this way, because only root can write it and its parents (5.6) |
| Secrets in output | The owner declared what the action reads. Output is capped, redacted as a second layer, and never logged |
| The gateway account is compromised | It can approve its own requests for any catalog action. On a host where `sudo` needs a password this is new reach, limited to the catalog (5.6). The runner's syslog and Application log lines record each run |

Prior art this stays consistent with: the root helper of `rfc-per-person-execution.md`
(R3: one sudoers rule, one root-owned helper, fixed argv, no shell string), and the
owner-confirmed hand-out of `rfc-host-credential-vending.md` and
`rfc-aws-owner-granted-access.md`.

## 9. Alternatives considered

### 9.1 An owner allowlist of commands matched in the agent's shell

The owner lists command lines, and the gateway lets a matching `sudo ...` call through.
Rejected. A `sudo` inside the sandbox cannot run at all (2.1), so the gateway would have
to intercept and re-run the text, and matching shell text is the weak point soft
confirm names (`src/kiro_crew/security/soft_confirm.py` docstring: wrappers, SDK calls
and harness shells it cannot see). A typed declaration has no text to match. The
allowlist idea survives as the declaration list of 5.2.

### 9.2 A root runner fed by a queue

Option 3 of #44253. A root runner reading an owner-reviewed queue is close to this
design, and its runner is kept (5.6). As the whole answer it lacks the per-call card
and the typed params. A free-form queue entry amounts to a root shell.

### 9.3 Scheduled tasks or systemd units the agent triggers

The owner registers a unit or task per job, and the agent starts it by name. This needs
no runner and no prompt per call. It suits fixed jobs with no params, which is why it is
named for unattended Windows elevation (5.7). It is not the base, because a fixed job
cannot take a unit name or a path, and starting a unit from the sandbox needs a bus the
sandbox may not reach (unverified for `systemctl --user` from the Linux sandbox).

### 9.4 A per-agent or per-session elevation grant

Option 1 of #44253: one "host admin" agent runs without `NO_NEW_PRIVS`, or one session
gets the sandbox off. Rejected. The grant covers everything that session reads, so one
prompt injection in it gets root for the rest of the session with no card. It also
widens the sandbox, which the non-goals rule out. `agent.harness_sandbox` already
scopes the sandbox per harness the other way (#39721), and this document does not
extend it.

### 9.5 Drive an elevated terminal or the consent prompt with Computer Use

Rejected. The secure desktop and UIPI stop it on Windows (5.7), and #55733 asks for
policy rows that refuse terminals and OS prompts. A keystroke into a terminal runs
outside every gate.

### 9.6 An owner-written MCP server that runs as root

It works today with no Kiro Crew change, which is the point #44253 makes: "Owners will
build their own root helpers, without the audit trail Kiro Crew could give." It has no
typed card, no record and no admin-only catalog. It is the path this design replaces.

### 9.7 Script crons on Windows

On Windows a script cron runs unconfined under the default of 2.1, so an agent could do
user-level work through one today. It has no per-call card, its body is
agent-writable (`cron_script.py` docstring), and on a non-elevated gateway it cannot
elevate. On an elevated gateway it already runs as an administrator, and so do the
other unconfined surfaces. A host action adds no reach there. It is the
owner-reviewed, typed form of the same reach. Where
`sandbox_allow_unsandboxed_exec` is false, or a governance floor requires a sandbox, a
script cron does not start, so this comparison does not hold for script crons there.

### 9.8 Document the copy and paste route, and fix the message

This is the floor of option 3. Phase 2 ships the context block's `sudo` line anyway. On
its own it leaves the owner as the relay.

## 10. Not measured

Nothing here ran on a host. These were read from source only, or not at all. Items
marked (P0) are phase 0 probes.

- Which redactor the shell tool output uses, for 5.5 (P0).
- Whether `/proc` inside the Linux sandbox shows other processes' command lines (P0).
- Which check proves the card's answer came from the owner (P0).
- A Medium standard-user token on an elevated Windows gateway, for 5.5 (P0).
- Whether the macOS sandbox child can run `sudo -n` on the runner (P0).
- `/usr/local/libexec` across macOS updates (P0).
- Whether the release can sign a Windows runner program (P0).
- A Low process, and a Medium one, raising a consent prompt for the runner (P0).
- Cancelling a pending UAC prompt from the process that raised it (P0).
- Whether a Low process can create the runner's pipe name before the gateway does (P0).
- Whether Windows reports the caller of `ShellExecuteExW` as the elevated runner's
  parent, for the pipe server check of 5.7 (P0).
- How the call id and the approval token reach `/api/host-action`, for 5.4 (P0).
- The PowerShell fallback under `AllSigned`, AppLocker or constrained language mode (P0).
- Computer Use pressing the consent prompt with the secure desktop off (P0).
- Which launcher symbol names the POSIX sandbox write roots, for 5.8 (P0).
- Whether an interpreter a Windows user action names can open its script while the
  gateway holds it with no write or delete sharing, for 5.5 (P0).
- That a sandboxed process on macOS cannot replace a user action's program or script
  between the gateway's hash and its run. The macOS residual in section 8 rests on
  this (P0).
- `systemctl --user` from the Linux sandbox, for 9.3.
- Whether each enforced harness sends a `host_action` call through a permission
  request the hold sees. Where one does not, the call is refused, as an `aws_access`
  call is.
- That KAS, MCP servers and hooks run unconfined on Windows, taken from the #44253
  comment. The script cron case was read from source (2.1).
