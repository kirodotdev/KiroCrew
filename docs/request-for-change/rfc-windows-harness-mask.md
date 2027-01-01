---
title: Run enforced harnesses on native Windows behind an integrity mask
summary: "Accepted 2026-12-01 by maintainer bolichen97 ([comment on #45518](https://github.com/kirodotdev/KiroCrew/pull/45518#issuecomment-7324790303)). Nothing on main yet; the build is [#45518](https://github.com/kirodotdev/KiroCrew/pull/45518); this document changes no code. Verified at `bcdc3ba4af`: `tool_gate.sandbox_floor_refusal` refuses every enforced harness on native Windows because `sandbox_spawn.credential_mask_applies` is false while `sandbox_wrap.detect_backend` knows only `namespace` and `sandbox-exec`. The document proposes a harness-only mask for Codex, OpenCode and Copilot CLI with `detect_backend()` left at `none`: the harness runs as a standard user at Low integrity, hidden paths carry a no-read-up label, and its project, state and temp folders carry a Low label. A restricted token with deny entries on a synthetic SID was measured first and rejected because restricting SIDs break Schannel; the measurements are in `assets/windows-harness-mask-probes.md`. Tracks [#39421](https://github.com/kirodotdev/KiroCrew/issues/39421)."
status: accepted
author: bolichen97
created: 2026-12-01
last-audited: 2026-12-01
audited-at: bcdc3ba4af
doc-pr: null
implementation-prs: [45518]
tracking-issues: [39421]
supersedes: []
superseded-by: []
---

# RFC: Run enforced harnesses on native Windows behind an integrity mask

- Status: accepted — by maintainer bolichen97 on
  [#45518](https://github.com/kirodotdev/KiroCrew/pull/45518)
  ([comment 7324790303](https://github.com/kirodotdev/KiroCrew/pull/45518#issuecomment-7324790303),
  2026-12-01). Phase 1 is proposed in
  [#45518](https://github.com/kirodotdev/KiroCrew/pull/45518), which is open; nothing
  is on main. Where that work measured something this document had only predicted, the
  text below says so. Claims about main were checked at `bcdc3ba4af`. Every measurement is in
  [assets/windows-harness-mask-probes.md](assets/windows-harness-mask-probes.md) and was
  taken on one elevated Windows Server 2025 host; section 10 lists what that leaves
  unmeasured. Section 11 lists the decisions a maintainer has to make.
- Author: bolichen97
- Tracks [#39421](https://github.com/kirodotdev/KiroCrew/issues/39421). Related:
  [#23305](https://github.com/kirodotdev/KiroCrew/issues/23305),
  [#44968](https://github.com/kirodotdev/KiroCrew/issues/44968), and the two closed
  attempts [#24043](https://github.com/kirodotdev/KiroCrew/pull/24043) and
  [#7140](https://github.com/kirodotdev/KiroCrew/pull/7140).

## 1. Summary

On native Windows, Kiro Crew refuses every harness whose tool routing it enforces,
before any process starts, because it has nothing there that hides credential files
from the harness. This document proposes the smallest mechanism that does hide them
and under which OpenAI Codex, OpenCode and GitHub Copilot CLI were measured to run:

- the harness and everything it starts run as a standard user at **Low integrity**;
- each hidden path carries a mandatory label that refuses reads from below Medium;
- the folders the harness must write (its project, its own state, its temp) carry a
  Low label.

It is a **harness-only** mask. `detect_backend()` keeps answering `none` on Windows, so
crons, hooks, apps, MCP probes and Kiro CLI sessions behave exactly as they do today.

The route the plan started from, a restricted token with deny entries keyed on a
synthetic SID, was built and measured first. It hides files, and it breaks Windows'
own TLS for the whole process tree, which stops Copilot CLI at its first request
(section 9.1).

## 2. Motivation

### 2.1 What main does

| Step | Where (at `bcdc3ba4af`) |
|---|---|
| Codex and Copilot route as `SESSION_CONFIG`, OpenCode as `VERIFIED_SEEDED_SETTINGS`; both are enforced | `ENFORCED_ROUTINGS` in `agent_sdk/tool_gate.py` |
| An enforced harness is refused when its credential mask would not be applied | `sandbox_floor_refusal` in `agent_sdk/tool_gate.py` |
| The mask applies only when a sandbox backend exists | `credential_mask_applies` in `sandbox_spawn.py` |
| The only backends are `namespace` and `sandbox-exec` | `detect_backend` in `sandbox_wrap.py` |
| The refusal is read by the session start, the Agent Harness row, the dashboard save and the crewmate pin save | `_sandbox_preflight` in `acp/launch.py`, `_sandbox_refusal` in `dashboard/handlers/acp_backend_status.py`, `_acp_backend_sandbox_refusal` in `dashboard/handlers/core_config_patch.py`, `harness_pin_rejected` in `crewmate_harness.py` |

The refusal is correct. These harnesses approve their own passive reads, so the OS mask
is the only thing between the harness and `~/.aws`, `~/.ssh` and Crew's own secrets.
The three repro notes behind this document confirmed it on Windows: Copilot CLI read a
file with no permission request, and OpenCode's shell tool ran
`[IO.File]::ReadAllText(...)` with no ask.

### 2.2 What it costs

A Windows user who picks Codex, OpenCode or Copilot CLI gets "cannot run on native
Windows", and the only way to use those models is a second Kiro Crew install inside WSL
with its own data, crons and settings.

### 2.3 Why the earlier attempts stopped

| Attempt | Size | Why it did not land |
|---|---|---|
| #7140, run the harness in WSL | 33 files, +2,356 | closed with open security findings |
| #24043, native, through Codex's own sandbox | 87 files, +10,498, plus a Rust helper | closed by its author; the helper was never packaged or signed |

Both changed far more than a mask. This document keeps the change to one launcher, one
plan, one predicate and the three harnesses' declarations.

## 3. Goals

1. Codex, OpenCode and Copilot CLI start on native Windows and complete a turn.
2. The harness, and every process it starts, cannot read a path on its credential mask
   (`tool_gate.adapter_hidden_credential_dirs`).
3. Nothing else on Windows changes behaviour: no other spawn is wrapped, the
   `sandbox_allow_unsandboxed_exec` platform default stays, Kiro CLI keeps delegating.
4. No shipped binary. Python standard library and `ctypes` only.
5. No access-list edit on a credential file, and nothing that can lock the owner out.

## 4. Non-goals

- A general Windows sandbox backend. `detect_backend()` stays `none`; #11804, #23040
  and #21928 stay parked.
- The other enforced harnesses (goose, Pi, Strands, DeepSeek Harness, MiMo Code,
  Antigravity). They stay refused until each has its own live capture (section 6).
  Strands has joined the mask since; the note under R4 (section 8) covers its
  provider keys.
- Hiding Windows Credential Manager or DPAPI (section 8, S5).
- The session masks an edition asks for (`resolve_session_masks` in `acp/launch.py`).
  They keep refusing on Windows.
- A WSL bridge.

## 5. Design

### 5.1 Shape: a harness-only mask

Two shapes were possible. A full backend makes `detect_backend()` answer a Windows
value, which flips the platform default in `security.md` ("allow on Windows ... nothing
installable that would produce one") for every cron, hook, app backend and MCP probe.
That is a platform decision this document does not make.

The harness-only shape adds one answer, read on the enforced-adapter path only:

| Piece | Change |
|---|---|
| `sandbox_wrap.detect_backend` | none |
| `sandbox_spawn.credential_mask_applies` | none. It keeps answering False on Windows, so the app-backend, session-mask, doctor and speech callers that read it are unchanged |
| new `sandbox_windows.mask_refusal(mode)` | `""` when the Windows mask can be applied on this host at that tier, else the reason. The list of harnesses it is asked for is `tool_gate.WINDOWS_MASK_STATE_FOLDERS` |
| `tool_gate.sandbox_floor_refusal` | on Windows, for a backend in the allow-list of section 6, returns the verdict of `mask_refusal` instead of the "no backend" sentence. Its four callers follow without a change of their own |
| `sandbox_wrap.wrap_argv` | none. No other caller can reach the mask by accident |
| `wrap_harness_child` in `acp/launch.py` | on Windows, for a backend the predicate admits, calls the new `sandbox_windows.mask_argv` in place of `wrap_argv` and gets the launcher argv of 5.4 back. One function makes that call for the session host and for the version and read-back children an adapter starts first, so none of them can be left unmasked. The masked harness's own adapter calls it; for the session host it hands it over on its plan (`SpawnPlan.wrap_child`). Every other host keeps the plan's default, which calls the sandbox wrap as it is, so the launch tail gains no branch and Kiro CLI reaches its wrap as before (harness-parity H13). The plan carries the state-folder recipes of 5.3; the launcher resolves them from its own environment, which is the one the harness is started with |
| `sandbox_delegation.wrapped_by_crew_sandbox` | already recognises an argv token whose name starts `kirocrew_sandbox_`; the plan file is named that way |

The two must not drift: the predicate and the launch read one function that decides
"this backend, this host, this tier", and a test pins that a backend the predicate
admits is a backend the launch masks.

`agent.sandbox: off` refuses as it does on every platform. Every other tier applies
the one mask of 5.3 on Windows, so an `agent.harness_sandbox` floor of `auto` or
`strict` is met by the same thing. What a tier adds on Linux and macOS beyond the
harness mask (its own hidden leaves, its read-only seals) is not reproduced; section 8,
R6 says what that leaves.

### 5.2 The child's token

Built in one `CreateRestrictedToken` call over the launcher's own token:

| Property | Value | Why |
|---|---|---|
| Groups | as a standard user (`LUA_TOKEN`): Administrators deny-only | an elevated gateway's child must not be an administrator |
| Privileges | the standard-user set | `SeBackupPrivilege` reads through any file mask; `SeDebugPrivilege` opens any process |
| Restricting SIDs | none | they break Schannel (9.1) |
| Integrity | Low | this is what the labels of 5.3 key on |
| Default DACL, the token's own DACL, the process and thread descriptors | name the user SID | measured: without them the child dies at start or cannot start a process |

### 5.3 Labels

A mandatory label is one entry in an object's system access list. It names an integrity
level and up to three rules. The kernel checks it before the DACL, and a process below
the level cannot change it. The DACL is never touched.

| Kind | Label | Effect |
|---|---|---|
| Hidden path (file, or folder and what is created in it) | Medium, no-read-up, no-write-up, no-execute-up | a Low process cannot read, write, list, delete or rename it. Every Medium or High process, which is everything the owner runs, is unaffected |
| Exposed file inside a hidden folder (`~/.ssh/known_hosts`, `~/.aws/config`) | Medium, no-write-up | readable, not writable |
| Write folder | Low, inherited | the harness can write here |

Rules:

1. **Hide set**: `adapter_hidden_credential_dirs(backend)` as it is on every platform.
   Paths that do not exist are skipped and picked up by the keeper (5.4).
2. **Write set**: the session's project folder, its scratch and private-state folders,
   and the harness's own state folders, declared per harness:

   | Harness | State folders |
   |---|---|
   | Codex | `CODEX_HOME`, default `%USERPROFILE%\.codex`; the private `CODEX_SQLITE_HOME` |
   | Copilot CLI | `COPILOT_HOME`, default `%USERPROFILE%\.copilot`; `%LOCALAPPDATA%\copilot` |
   | OpenCode | `%USERPROFILE%\.local\share\opencode`, `.local\state\opencode`, `.cache\opencode`, `.config\opencode`, each following its `XDG_*` variable |

3. **Order**: write folders are labelled first, then hidden paths, so a hidden path
   inside a write folder ends hidden (the md-notebook leaves under the default
   workspace are one).
4. **A plan exposes its own harness's files**: the `ADAPTER_EXPOSED_*` leaves that
   harness is granted on every platform (`~/.aws/config` is Codex's alone), the
   host-trust leaves, and the session's own hand-off file. Labels are one host-wide
   state, and two sessions of different harnesses must not relabel the same file back
   and forth, so every launcher keeps readable what any LIVE plan exposes: it reads
   that from the plans of all live spawns in the run folder, which a Low process
   cannot write. An earlier draft exposed the union of every harness's leaves to
   every session; review of the implementation showed that hands `~/.aws/config` to
   OpenCode and Copilot CLI even when no Codex session exists. A label already on a file exempts nothing: an ordinary Medium label
   is one any tool can leave on a credential (found in review of the implementation).
   **Every label is written through a handle** on the entry itself, opened without
   following a link, and a folder's handle is held while its entries are walked. The
   harness can plant a junction in a folder it may write; a walk that labelled by
   path could be raced into labelling the junction's target (found in review of the
   implementation). Write folders are walked on every spawn, so a file moved in since
   the last one is writable.
5. **Another harness's state folder is left alone once it is Low.** A hide path that
   sits inside a folder already labelled Low is skipped: that harness has run under
   the mask on this host, and hiding its sign-in file would break its running session
   (section 8, R4).
6. **A folder the harness would write is refused** when it is a volume root, the user
   profile, the data home, or an ancestor of either. Labelling it would make the whole
   profile writable from Low. The rule covers the project and every state folder: a
   state folder's place comes from a variable (`CODEX_HOME`) that can point anywhere
   (found in review of the implementation).
7. **Verify after write.** A label that does not read back (a volume without access
   lists) is a refusal, never a silent pass.

A first spawn in a project labels every file in it once (112 us per entry measured);
later spawns read the root's label and stop. The hide set is walked on every spawn
(36 us per entry to re-check; the Codex mask on the probe host covers 19,295 entries,
about 0.7 s), because a file moved into a hidden folder from outside keeps the label it
came with (measured: none).

### 5.4 Launcher, plan, keeper, Job

`sandbox_windows.mask_argv` writes a plan to
`<data home>/run/kirocrew_sandbox_<pid>_<rand>.json` and returns

```
<python> -I -S <package>/sandbox_windows_launcher.py <plan> <harness argv...>
```

The plan path is the cleanup path, so the launch's existing cleanup removes it, and the
run-directory sweep learns the `.json` suffix. That sweep removes a file an hour old
whoever uses it, and the other launchers read a harness's exposed files from its plan,
so a live launcher stamps its own plan every ten minutes. For the same reason a start
that is cancelled while its plan is written removes the plan before the cancellation goes
on (`shielded_prepare_off_loop`). The launcher imports the standard
library only, like the Linux launcher, and for the same reason: it runs before the
child's token exists.

The launcher, in order: reads and validates the plan; applies the labels and refuses
when one cannot be applied; builds the token; starts the harness suspended with the
launcher's own stdio handles; puts it in a Job; resumes it; waits; ends the Job; exits
with the harness's code. Its
refusal lines start `kirocrew-sandbox(windows):` and name counts and error codes, never
a path, because a hidden path can itself be a secret.

**Keeper.** While it waits, the launcher runs a keeper four times a second (a tick
over a real profile's 230 paths takes 3 ms). Three things
carry no label until it acts: a hidden path that did not exist at start, a hidden
*file* that another program replaces (an atomic rewrite of `.env`, `crons.json`,
`~/.npmrc`), and a file *moved* into a hidden folder from outside, which keeps the
label it came with. Every tick checks each hidden path itself, which finds the first
two. The third is found by walking the hidden folders in full, reading each label and
writing only where one is missing; the next walk is due after twenty times as long as
the last one took, two seconds at least and thirty at most, so a large hidden tree
costs a bounded share of one core (32 microseconds per entry measured: a walk every
ten seconds on the probe host's own profile of 16,358 entries). What is created in
place inside a hidden folder inherits the label whatever DACL its creator writes, and
needs no keeper. A link inside a hidden folder is never followed or labelled; one
whose target is off the mask refuses the start, because a Low process follows a link
whatever label the link carries (measured). An earlier draft of this section had the keeper watch files
only; the break attempt on the implementation showed a moved-in file then stays
readable for the whole session (probe record, "Measured on the implementation").

**Job.** The launcher is started the way every ACP host is started on
Windows today (`launch` in `acp/launch.py` calls `create_windows_cleanup_owned_process`,
suspended, then the driver's `finish_suspended_spawn`), and the harness is its child, so it is in the same Job
and tree-kill. That Job does not end with the launcher, and a process the harness
leaves behind would run on with no keeper (measured on the implementation: three of
four background children outlived the launcher). So the launcher puts the suspended
harness in a second Job of its own, nested in the first: no breakaway, and ended when
its one handle closes, which is when the launcher returns and when it is killed
(`hold_harness_tree`). Stopping the harness means ending that Job. The launcher is
stdlib-only, so it cannot call `platform_compat.open_kill_on_close_job`; it makes the
same three Win32 calls itself. From inside the harness, WMI process creation and
creating a scheduled task are refused at Low integrity (measured), so neither starts a
process outside the Job.

**Environment.** The parent-side scrub (`scrub_agent_subprocess_env`) already runs for
every ACP spawn on Windows. The launcher adds `KIROCREW_SANDBOX_ACTIVE` and
`KIROCREW_SANDBOX_LEVEL`, as the other two launchers do, and points `TEMP` and `TMP` at
the session's scratch.

### 5.5 Refusals

`sandbox_floor_refusal` answers a sentence, and the session does not start, when:

- the gateway itself runs below Medium integrity (nothing is below it to run the child at);
- the user profile or the data home sits on a volume that keeps no access lists;
- `agent.sandbox` resolves to `off`;
- the backend is not on the allow-list of section 6.

The launcher refuses, with its own line, when a label cannot be applied or the project
folder falls under rule 6. It also refuses a folder the harness would write that holds,
or sits in, the program the gateway runs: its `kiro_crew` package, its interpreter's
environment, the launcher's own folder. Those run above Low integrity, so a harness that
could write one would run its own code outside the mask at the next start (found in
review of the implementation: a project that is the checkout the gateway is installed
from made the launcher's own source writable). A worktree of that checkout works.
Every folder the harness would write is resolved to where it really is before these
rules are asked, and the walk holds that folder by a handle that lists it and shares no
delete, so a junction above a state folder, or one swapped in under a folder while it is
walked, cannot move the label somewhere the rules did not see. A file with more than
one name (a hard link) is never labelled Low: the label is shared with its other names,
which can be the gateway's own installed files when both come from one package store.

### 5.6 An elevated gateway

Measured on the probe host, which is one:

| Problem | Answer |
|---|---|
| The child must not keep the gateway's privileges | 5.2 removes them always, elevated or not |
| Folders the elevated gateway creates grant SYSTEM, Administrators and OWNER RIGHTS only, so the de-elevated child cannot enter its own scratch | the launcher adds one inherited allow entry for the user SID on each *write folder Crew created* (scratch, private state). It never edits the project's or a credential's DACL |
| `git` in the child calls a repository owned by the Administrators group dubious, and refuses every command in the session's project (found by the independent live test of the implementation) | the launcher adds `safe.directory` for the project folder and what is below it, through the `GIT_CONFIG_*` variables of the harness's own environment. No git config file is written and no global `safe.directory=*` is set; `git` in any other folder keeps its check |

**`github_runner.validate_provider_executable`.** `security.md` says whoever adds a
Windows backend re-opens this validator's elevated-token decision. Re-opened, and kept:
the validator refuses a root POSIX gateway because a root agent inside the mask can
overwrite a root-owned provider binary that later runs unmasked. Under this design the
masked child is a standard user at Low integrity: it cannot write a provider binary or
any folder on the validator's walk, on an elevated gateway or a plain one, because none
of them carries a Low label. The validator's existing refusal of a binary inside an
agent-writable root gains the harness state folders of 5.3. Unmasked harnesses are
where they were: no mask, nothing to escape.

### 5.7 Per-harness decisions

| Harness | Decision |
|---|---|
| Codex | Mode is `read-only` on Windows: `codex-acp` 2.12.1 offers no `external-sandbox`. `codex-acp` 2.17.0 offers it, and `apply_spawn_env` in `acp/harness/codex.py` asks for it on macOS and Linux only (S6). One defect surfaced once Codex could start: the adapter leaves the PowerShell command line on a Windows approval, and the approval comparison read that as a reused call id. The implementation accepts exactly that wrapper |
| Copilot CLI | Its sign-in stays where it is: `gh auth token` or `copilot login`, both in Credential Manager, both reachable at Low integrity (measured). Passing `COPILOT_GITHUB_TOKEN` from the gateway is recorded as the follow-up that would let a later change close Credential Manager (S5) |
| OpenCode | Gets the mask like the other two. The four no-ask paths the repro found are routing defects on every platform and are out of scope here |

### 5.8 Surfaces

- The four readers of `sandbox_floor_refusal` follow the predicate.
- `kirocrew config set agent.acp_backend <enforced>` stores the value with no check
  today, while the dashboard save refuses (measured in all three repro notes). The
  session start refuses such a value on every platform, so this is a late message, not
  an unmasked start. Making the CLI read the same predicate is phase 1b.
- `kirocrew doctor` gains one row: whether the Windows mask can be applied, and why
  not. Also phase 1b.
- `security.md`, `harness-onboarding.md`, `docs/guides/windows-install.md` and
  `src/kiro_crew/docs/security-model.md` state "no Windows backend" as fact; each is
  corrected to "no backend; a harness mask for three harnesses".
- [#44994](https://github.com/kirodotdev/KiroCrew/pull/44994) (website copy for #44968)
  says sandboxed agents do not run on native Windows. If it merges first, the
  implementation updates that text.

## 6. Phases

| Phase | Contents | Exit criteria |
|---|---|---|
| 1 | The launcher, the plan, the predicate, the launch branch, the write-set declarations for Codex, OpenCode and Copilot CLI, the docs ([#45518](https://github.com/kirodotdev/KiroCrew/pull/45518)) | On a Windows host: each of the three starts a session; one real turn completes on each harness that has a sign-in on that host; a planted file under `~/.aws`, `~/.ssh` and the data home is unreadable from the harness's shell; the same file is readable from a Kiro CLI session, as today; `detect_backend()` is `none` |
| 1b | The CLI save check and the doctor row of 5.8 | `kirocrew config set agent.acp_backend goose` on Windows answers the launch's sentence; `kirocrew doctor` names the mask's verdict |
| 2 | One PR per further enforced harness: its write set and its live capture | The same three checks for that harness |
| 3, optional | Pass `COPILOT_GITHUB_TOKEN` from the gateway; point well-known tool caches at the session scratch | Blocked on open questions 3 and 4 |

Phase 1 is one PR because a mask no harness uses cannot be validated live, and the three
harnesses share every line of it but their state-folder rows. A harness not on the
allow-list keeps today's refusal, so each later phase can be dropped without touching
the one before it.

## 7. Backward compatibility

- Linux, macOS and pods: no code path changes.
- Windows, Kiro CLI, KAS, crons, hooks, apps: unchanged; `wrap_argv` is not edited.
- Windows, the three harnesses: from "refused" to "runs, masked".
- On disk: **the product writes labels on the owner's real files and does not take
  them off.** Every existing path on the credential mask gets the hide label: the
  user's own credential folders, other agents' sign-in files and data folders, and
  Kiro Crew's secrets in the data home. The project and the harness state folders
  get the Low label. The labels stay when the session ends, when the gateway stops,
  and after an uninstall.
  - After a crash: one label is written in one call, so a launcher or gateway that
    dies in the middle of a walk leaves each path either labelled or untouched. The
    next spawn walks the list again. A crash can leave labels behind and cannot
    leave a path more readable than it was.
  - While a hide label stays, a Medium or High process (everything the owner
    starts normally) reads and writes the path as before. Every Low-integrity
    process of the same user is refused, a browser's sandboxed helper included.
  - Undo, by hand: `icacls "<path>" /setintegritylevel M /T` returns a folder and
    everything below it to the default label; without `/T`, one file. Measured: the
    `(OI)(CI)M /T` spelling an earlier draft gave changes the folder and leaves the
    files below hidden. No command of the product removes the labels; one is the
    follow-up to add when a user must hand a labelled folder to a Low-integrity
    program.
- No config key is added.

## 8. Security considerations

The plan review listed eight risks. Each is answered here, then the residuals this
design adds.

| Risk | Answer |
|---|---|
| S1, a mask that is reported but not real | The predicate admits a backend only when the launch will mask it (one function, one test). The launcher verifies every label after writing it and refuses otherwise. The child cannot change a label: `icacls /setintegritylevel`, `/reset` and `takeown` were refused |
| S2, same-user confinement is weak against an active child | Measured closed for the paths tried: opening a Medium process of the same user, `schtasks`, WMI process creation, `Shell.Application` and `sc create` were all refused from Low. This is narrower than the Linux namespace and is not claimed to be a full sandbox |
| S3, elevated gateway | The child is always de-elevated (5.2) |
| S4, persistent ACL edits on the owner's credentials | The DACL of a hidden path is never written. A mandatory label is written on each one, and it stays (section 7 says what that means and how to take it off). OpenSSH's key check is unaffected. The owner cannot be locked out by a label at their own level |
| S5, Windows credential stores outside the floor | **Open residual.** Credential Manager answers at Low integrity (`gh auth token` returned a token). The agent's shell can ask it. The floor is POSIX-spelled and names no Windows store; widening it is a separate change to the read gate |
| S6, Codex `external-sandbox` | Kiro Crew asks for it on macOS and Linux only, so `read-only` is what is written on Windows. Whether to select it there is open (5.7) |
| S7, provider binary planting | The masked child cannot write outside its write set (5.6) |
| S8, shipping a native helper | None is shipped |

Residuals this design adds:

| | Residual | Why it is accepted |
|---|---|---|
| R1 | The harness can write only in its write set. `HKCU`, the rest of the profile and tool caches outside it refuse (`npm cache verify` failed) | It is the price of a level-based mask, and it fails closed. Phase 3 can point caches at the scratch |
| R2 | The project folder and the harness state folders become writable by any Low-integrity process of the same user | Those processes can already read them; the harness itself is one |
| R3 | A hidden *file* whose folder is not itself hidden (`.env` in the data home, `~/.npmrc`) and that another program replaces, or a hidden path created while a session runs, is readable until the keeper's next tick labels it: a quarter of a second at most (0.13 s measured; 1.06 s and 1.49 s under the first implementation's two-second tick). A file moved into a hidden folder from outside is readable until the next full walk: ten seconds on the probe host's profile, thirty at most (5.4). A harness that polls the path can win that window | A label is not a mount, so the window cannot be zero; a directory-change watch would shorten it to milliseconds. It needs another program to act while a session runs. Inside a hidden folder a new file, an owner-only file and a rewrite through a temp file in that folder all keep the label (measured) |
| R4 | One level. Once a harness has run under the mask its state folder is Low, so another masked harness can read its sign-in file. `~/.aws/config` is exposed to Codex alone (rule 4), and readable by the other masked harnesses while a Codex session runs | Cloud, SSH and Crew secrets stay hidden from all of them. The alternative that kept them apart (9.1) breaks TLS |
| R5 | Kiro Crew's own MCP tools that call the gateway are refused inside the mask. Measured on the implementation: both servers connect (86 and 9 tools listed), and a gateway-backed tool answers "the gateway received no internal credential from this client". The channel that carries a capability into a masked child (the agent socket) is a Unix socket, which CPython on Windows does not have, and a Low process cannot open the owner-only gateway pipe | The harness's own tools, its shell and MCP servers that need no gateway work. No small channel is sound: it needs a new listener a Low process can open, caller checks in both directions, and an answer to the fact that one Low process of a user can open another, so a capability bound to the MCP server's process is not kept from the agent's shell. See open question 2 |
| R7 | A hidden file that sits directly in a folder the harness may write (a masked path inside the project folder) cannot be read or renamed from Low, but can be deleted or replaced through the folder's own delete right (measured). The keeper hides the replacement | The mask promises that a credential is not read. A project folder that holds one is the owner's choice |
| R8 | One data-home leaf on the mask, `browser-harness`, is left unlabelled (`WINDOWS_MASK_UNHIDDEN_LEAVES`). It holds program files (the Browser Harness venv and its Chromium), and a hide label refuses every sub-Medium process of the user, which is what a browser's sandboxed helper is | A Low process cannot write an unlabelled folder, so nothing becomes writable. Whether Chromium's helpers do fail under the label was not settled by the probes; the leaf is left out as a precaution |
| R6 | The read-only seals a tier applies on Linux and macOS are not reproduced by name. Outside the write set the child cannot write at all, which covers them. Inside it, the project's MCP files are writable, where the other platforms seal them | The harness's edits still reach the permission gate; a shell write does not, on Windows as for Kiro CLI today |

> **R4 and the Strands provider keys.** R4's answer says Crew secrets stay hidden
> from every masked harness. There is one exception: the provider keys Kiro Crew
> hands a Strands chat reach its worker in a one-time file in the session's scratch
> window (`acp/harness/strands_keys.py`), which carries a Low label, so another
> masked session of the same user can read the file until the worker removes it.
> A file the worker never removed stays as long as its scratch directory stays,
> and nothing puts an end to that (the Windows notes of
> `docs/system-specs/modules/security.md` list the known cases).
> Row R4 stays as the decision that was accepted. A handoff only the worker
> can read is tracked in [#56055](https://github.com/kirodotdev/KiroCrew/issues/56055).
> Open question 5 (section 11) is not answered by this.

## 9. Alternatives considered

### 9.1 Restricted token with deny entries keyed on a synthetic SID

Built and measured in full; it is route A of the probe record. It hides files and keeps
writes normal, and per-path marker SIDs let two harnesses hide their sign-in files from
each other. It was rejected on one measurement: **any token with restricting SIDs
cannot use Schannel.** `curl.exe`, PowerShell web requests and `git` over https (the
Git for Windows default backend) fail with `SEC_E_NO_CREDENTIALS`, and Copilot CLI
exits at `https://api.individual.githubcopilot.com/models`. The same checks pass on the
same token without restricting SIDs. It also needs an entry on every hidden file's
DACL, an OWNER RIGHTS entry shaped so OpenSSH still accepts a key, and it leaves a
Medium process of the same user openable.

### 9.2 AppContainer

Default-deny for the whole profile. The repro notes measured node failing on
`lstat 'C:\'`, the npm install path unreadable, and the shell tool failing with EPERM.
Loopback to a non-container process needs an administrator's exemption.

### 9.3 Delegate to Codex's own Windows sandbox

Off by default in Codex 0.172.0. Turning it on creates machine-wide accounts, a group
and firewall rules, and it covers Codex only.

### 9.4 Drop the mask for OpenCode

The repro measured four paths that read with no ask. Not sound.

### 9.5 WSL bridge

The route of #7140. It runs the Linux build inside a distro, where the user's Windows
sign-ins are absent, and needs virtualization the probe host does not have.

### 9.6 Do nothing but fix the copy

#44994 does this. It leaves #39421 as it is.

## 10. Not measured

- A standard-user account and an interactive desktop session. The probe host runs the
  gateway as the built-in Administrator in Session 0.
- Windows 10 and 11.
- A Codex turn on a real OpenAI model. The probe host has a sign-in for Copilot only:
  OpenCode was driven on its free hosted model, Codex on a local stand-in model.
- Whether Chromium's sandboxed helpers fail under a hide label (R8).

Measured since the first draft, on the implementation: Crew's own MCP servers inside
the Low-integrity child (R5), and one chat turn per harness through a dev gateway with
planted secrets (probe record, "Measured on the implementation"). The first two items
above are still open: the validating host is the same elevated server.

## 11. Open questions

1. **Shape.** Is a harness-only mask, with `detect_backend()` left at `none`, accepted
   over a full Windows backend? Recommended: yes.
2. **Kiro Crew's tools inside the mask (R5).** Phase 1 leaves them refused
   (recommended): the mask is not widened to make them work. Two ways forward, each a
   design of its own: an agent channel for Windows (a named pipe a Low process can
   open, with the caller checks the Unix agent socket has), or a Low label on
   `_owner_only_sddl` in `mcp_gateway/transport.py`, which lets any Low-integrity
   process of the same user connect. Which, if either?
3. **Credential Manager (S5).** Accept it as a stated residual for phase 1
   (recommended), or hold the three harnesses until a design closes it?
4. **The write sandbox (R1).** Accept it for phase 1 (recommended), or require cache
   redirection first?
5. **R4.** Is "another masked harness can read a harness's sign-in file once that
   harness has run here" acceptable on Windows?
