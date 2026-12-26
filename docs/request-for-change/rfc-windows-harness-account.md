---
title: Run masked Windows harnesses under a harness account so they can write outside the project
status: draft
author: neilieva
created: 2026-12-26
last-audited: 2026-12-26
audited-at: fe284dd1f8
doc-pr: 59804
implementation-prs: []
tracking-issues: [39421]
supersedes: []
superseded-by: []
---

# RFC: Run masked Windows harnesses under a harness account so they can write outside the project

- Status: draft (no acceptance recorded). Nothing is built and this document changes
  no code. Claims about main were checked at `fe284dd1f8`. Citations name a file and a
  symbol in it. Paths are under `src/kiro_crew/` unless they start with `docs/`.
- Author: neilieva
- Answers [#39421](https://github.com/kirodotdev/KiroCrew/issues/39421), whose triage
  reply asks for a design through this directory. It builds on
  [rfc-windows-harness-mask.md](rfc-windows-harness-mask.md), called "the first RFC"
  below, and reopens its residuals R1 and S5 and its open questions 3 and 4. It has to
  fit the agent channel of [rfc-windows-agent-channel.md](rfc-windows-agent-channel.md).
- Related: [#57962](https://github.com/kirodotdev/KiroCrew/issues/57962),
  [#58031](https://github.com/kirodotdev/KiroCrew/pull/58031),
  [#52619](https://github.com/kirodotdev/KiroCrew/issues/52619),
  [#52680](https://github.com/kirodotdev/KiroCrew/issues/52680),
  [#57433](https://github.com/kirodotdev/KiroCrew/pull/57433),
  [#56055](https://github.com/kirodotdev/KiroCrew/issues/56055),
  [#56341](https://github.com/kirodotdev/KiroCrew/pull/56341).
- This document proposes a direction. It names the mechanisms, what was measured and
  what is open, and asks for the decisions in section 12. It does not specify every
  access-list rule. Those come in a follow-up document if the direction is accepted.
  The measurements were taken on one Windows Server 2022 test VM.

## 1. Summary

The harness mask runs OpenCode, Codex, Copilot CLI and Strands at Low integrity on
native Windows. Low integrity can write only folders labelled Low, so on a single-owner
PC the harness can't create a file in the home folder or use `npm`'s default cache. It
also leaves DPAPI (Windows' per-user data protection) and Credential Manager readable.

I propose a second, opt-in Windows mask, "account mode". A one-time elevated setup
creates one standard local account for the harness. The launcher starts the harness
under that account, on a window station of its own, in a Job with UI limits. Windows
access lists decide what it can touch:

- The project, the harness's state folders, scratch and temp, and the folders the owner
  names grant the harness account Modify. At the top of the profile it can create new
  files and folders, and setup adds no entry for it on the owner's existing ones. The
  owner can choose to grant the whole profile instead.
- Every path on the credential mask (the credential files and folders a masked harness
  may not read), plus the owner's registry hive and DPAPI files, carries an explicit
  deny for the harness account.
- Run-later folders such as Startup and the PowerShell profiles, and Kiro Crew's own
  folders, carry a deny-write. This document calls them "seals".

Access lists add to what any local standard user may already do (A7). They don't
replace it. The label mask stays the default. Nothing changes for an owner who does not
run setup.

In my tests a real OpenCode turn under the harness account created a file in the
owner's home folder and was denied `~/.aws/credentials` in the same command. Under
today's mask both were denied. The owner's user-scoped DPAPI data did not decrypt for
the harness.

No candidate I measured meets every goal. Account mode's main costs are in section 8.
The harness can write files the owner later runs (A1). A credential file that appears
at a hidden path mid-session is readable until the launcher's next background check
(the keeper, 5.5) denies it, and a read can't be undone (A4). Processes it starts
through WMI or a scheduled task run outside its Job and can outlive the session (A3).
The owner-named-folder default makes A1 smaller but leaves the profile root and the
named folders open.

## 2. Motivation

### 2.1 What the mask blocks today

| Fact | Source |
|---|---|
| The harness token is a standard user at Low integrity | `build_token` in `sandbox_windows_launcher.py` |
| It can write only folders labelled Low: the project, its state folders, scratch and temp | `label_writable` in `sandbox_windows_launcher.py`, `WINDOWS_MASK_STATE_FOLDERS` in `agent_sdk/tool_gate.py`, `docs/guides/windows-install.md` |
| The home folder, the data home or a drive root can never be a write folder | `project_refusal` in `sandbox_windows_launcher.py` |
| An enforced harness can't run on Windows without the mask | `sandbox_floor_refusal` in `agent_sdk/tool_gate.py` |
| Asking OpenCode for `hello.txt` in the home folder fails after approval in 27 of 27 Windows runs | #57962, closed by #58031, which explains the refusal. The write still fails |
| `npm cache verify` and `npm view` fail at Low, because `_logs` under `%LOCALAPPDATA%\npm-cache` is not writable | measured |

This is the first RFC's residual R1. It recommended accepting R1 for phase 1 (open
question 4), and the acceptance on #45518 left its section 8 residuals as written.

### 2.2 What labels cost

Labels are written on the start path. Reports on #52619 and #52680 put the walk at
0.19 to 1.9 ms per entry on real hosts. That pushes Codex past its 90 s `initialize`
budget on a large data home
(#52619) and times out OpenCode's start checks (#52680). The owner also can't label an
ssh key that `ssh-keygen` made, because the key grants the owner Modify without
`WRITE_OWNER` (#52680, #57433).

### 2.3 What Low leaves readable

The security spec says Credential Manager and DPAPI are "per-user, not per-level"
(`docs/system-specs/modules/security.md`), and the first RFC lists this as residual
S5. It recommended accepting S5 for phase 1 (open question 3). In my tests a Low child
of the owner decrypted the owner's DPAPI blob with `CryptUnprotectData` and listed the
owner's Credential Manager entry.

## 3. Goals

1. On a single-owner PC, a masked harness can create, change and delete files in the
   folders the owner grants it, minus the credential paths and the seals.
2. The harness and every process it starts can't read a path on its credential mask
   (`adapter_hidden_credential_dirs` in `agent_sdk/tool_gate.py`).
3. Schannel (Windows' built-in TLS) works: curl.exe, PowerShell web requests, git over
   https.
4. The label mask stays the default.
5. Python standard library and `ctypes` only, like the current launcher.

Account mode meets goals 4 and 5. It meets goal 1 with the limits of 5.6. It meets
goal 2 for direct reads of credential paths that exist, with the race of A4 and the
shared sign-in files of A6. It meets goal 3 except for PowerShell 5.1's web requests
(section 9).

The first RFC's goal 5 was "no access-list edit on a credential file, and nothing that
can lock the owner out". Account mode writes a deny entry on each credential path. The
entry names only the harness account, and in my tests it did not lock the owner out or
break OpenSSH. A grant is different: OpenSSH refused an owner key outside `~/.ssh` that
inherited a harness grant. Files the harness creates are another case (section 9).

## 4. Non-goals

- Elevated admin tasks (#56341).
- A general Windows sandbox backend. `detect_backend()` stays `none`, as in the first
  RFC.
- PCs where more than one person signs in, and managed machines whose policy forbids
  local accounts.
- Closing every way the harness can leave code for the owner to run (A1).

## 5. Design

### 5.1 Shape

Account mode is a second Windows mask beside the label mask. `sandbox_floor_refusal`
in `agent_sdk/tool_gate.py` and `mask_refusal` in `sandbox_windows.py` keep their shape.
The plan that `mask_argv` writes gains one field that names the mask kind, label or
account, and the launcher branches on it. It is separate from `mask_argv`'s existing
`mode` argument, which stays the sandbox tier. Before setup every harness uses the label
mask. After setup each harness that supports account mode uses it (section 7), the
others keep the label mask, and remove puts every harness back on it.

### 5.2 The harness account

- One local standard user per owner, in `Users` only, with a random password that never
  expires. Every masked harness shares it until the optional phase 3.
- The password is encrypted with the owner's DPAPI key and stored in a data-home file
  on the credential mask.
- The account is hidden from the sign-in screen (not measured).
- Its token is a normal Medium token of a different user. It has no restricting SIDs,
  so Schannel works, and no Low label, so access lists decide file access.
- It has its own registry hive, Credential Manager vault and DPAPI keys. The owner's
  user-scoped DPAPI data does not decrypt for it, and the owner's Credential Manager
  entries are not listed. Data protected with `CRYPTPROTECT_LOCAL_MACHINE` is different:
  any user of the machine can decrypt it, so it is safe only on the credential mask.

### 5.3 Access lists

The gateway writes the entries as the owner, who can change the access list of their
own files without elevation. Where the owner can't, setup and the start check refuse.
Only creating the account needs an administrator.

| Where | Entry for the harness account |
|---|---|
| The project, each harness's state folders, scratch, temp, and each folder the owner names (default scope) | Modify |
| The harness's install folder, Kiro Crew's program folders, and tool folders on `PATH` in the profile | read and run |
| The top of the profile (default scope) | create new files and folders. The owner's existing files there carry no harness entry |
| The whole profile (an explicit owner choice) | Modify on each top-level folder |
| Every path on the credential mask, the owner's hive files, DPAPI and Credential Manager folders | explicit deny |
| Seals: Startup, the PowerShell profile folders, the global git config files and the paths they name, Kiro Crew's program and data folders | deny-write. The harness can still read and run what is there |

Parents of protected paths carry a delete deny so they can't be renamed aside. Setup
creates absent seal folders, and absent credential files that have a known safe empty
form, as the owner, so the harness can't create them first and own them. Other absent
credential paths stay open to A4. New files inherit these entries, so the start path
walks no tree in full.

These rules are where most of the work is. Several of my first versions failed when
measured. One example: a deny on a single file does not survive an owner tool that
saves by writing a new file and renaming it over the old one, as git does. The new
file inherits only its folder's entries. Sealed files need an inheritable deny on the
folder that holds them. The follow-up document specifies every rule with its
measurement.

### 5.4 Launch

The launcher runs a shallow start check: each credential root and seal carries its
entry and is not owned by the harness account. It writes what is missing and refuses
on anything it can't repair. It then starts the harness with `CreateProcessWithLogonW`,
naming a desktop on a window station the gateway creates with
`CreateWindowStationW(NULL)`. A window station is the Windows object that holds a
session's desktops, clipboard and atoms. A standard user can create an unnamed one
where a named one fails. The harness gets no entry on the owner's `WinSta0`. The
launcher puts it in a kill-on-close Job with UI limits, which block its access to other
processes' windows, the clipboard, display settings and log-off. The environment points
`USERPROFILE`, `APPDATA` and `LOCALAPPDATA` at the owner's profile. node, Python and
PowerShell's `$HOME` follow them. `SHGetKnownFolderPath` for the profile does not: it
returns the harness account's own profile.

Why its own window station: on the owner's own desktop the harness found owner windows,
posted to them, read the clipboard, copied the screen and saw the owner's keys through
a hook. On a private desktop inside `WinSta0` it could log the owner off. With no
desktop named, its token carried the owner's logon SID and it opened `WinSta0`. On the
launch above none of these worked. The gateway creates one window station, and every
session shares it. Each session's Job UI limits keep it from the others' windows,
clipboard and atoms. Every other process the launcher starts as the harness account
uses the same window station and Job.

### 5.5 Keeper and sweeper

The keeper walks the credential trees and the seals while the session runs, as today's
keeper walks labels. When it finds an entry that admits the harness, it writes the
deny. When the harness owns the entry, the entry can't be repaired, or a sealed file
changed in a way the harness could have written, it ends the session and names the
entry to the owner. A best-effort sweeper ends leftover processes of the harness
account when the session ends. Matching by the account is enough with one session at
a time. Two sessions at once need the sweeper to match one session's processes, by
the logon id in their tokens, and that was not measured.

### 5.6 What the harness keeps and loses

| | Label mask | Account mode |
|---|---|---|
| New files at the top of the home folder, writes in owner-named folders | no | yes |
| `npm` with its default cache | no | in the whole-profile scope. In the default scope the launcher points `npm_config_cache` at scratch |
| Edit a file the owner already has at the profile root | no | no |
| Read the owner's `~/.gitconfig` | yes | no. The harness's `git` gets its own config through `GIT_CONFIG_GLOBAL`. The owner's `git` refuses a repository the harness created ("dubious ownership") |
| Read owner files outside the granted folders | yes | in the whole-profile scope only |
| Hard-linked package files (a pnpm store or uv cache in the profile) | readable | not readable or replaceable, so `pnpm install` fails there |
| Writes in the owner's `HKCU` | no | not through the registry API. `reg add HKCU` lands in the harness account's own hive. The harness can create an `NTUSER.MAN` at the profile root, which Windows may load at the owner's next sign-in (not measured). The keeper ends the session on one |
| Owner's Credential Manager (Copilot CLI's `gh` sign-in) | readable | not reachable. Copilot CLI needs a token from the gateway or its own sign-in |
| PowerShell 5.1 web requests | yes | no (section 9) |
| Kiro Crew's gateway tools | refused (first RFC R5) | refused until the agent channel admits the harness account (section 6) |

### 5.7 Setup and surfaces

`kirocrew windows harness-account setup` has two halves. An elevated step creates and
hides the account. A non-elevated step, run as the owner, stores the password and
writes the access lists. That keeps the DPAPI key and the owner SID right when the
owner elevates with a different administrator account. `... remove` would remove every
entry by the account's SID, then delete the account. Neither command exists yet, and
remove was not measured.

Setup is a one-time cost that grows with the profile. With `icacls /T`, a 20,000-file
tree took about 10 s as the owner. The design needs a walk that skips credential
trees, and that walk was not timed on a real profile. Today's mask pays its walk on
every start.

Setup refuses when the Secondary Logon service is disabled, when a local account can't
be created, and on the first RFC's refusals of a project that is the profile, the data
home or a drive root. Settings and `kirocrew doctor` say which mask is in effect. Setup
tells the owner that the harness can write files the owner later runs.

## 6. The agent channel

The agent-channel RFC proposes two pipes for masked harnesses. Its gate checks that the
peer's owner SID is the user's and that its level is exactly Low, and each client checks
the server's pid and level before it writes. Under account mode the harness runs as
another SID at Medium, so that design does not admit it as drafted. This document
leaves Kiro Crew's gateway tools refused in account mode, as they are under the label
mask today. A later revision of the agent-channel RFC would need to settle:

- The pipe descriptor. As drafted, it grants the user's SID and carries a Low label. It would
  grant the harness account instead, and the gate's token-user check would keep the
  owner's other processes out, as the exact-Low check does today.
- The client's server check. It opens the server process, and the harness was measured
  unable to open an owner process. The variant needs another way to check the server.
- Process hardening. The threat moves from the owner's other Low processes to other
  processes of the harness account: leftovers of an earlier session and other masked
  harnesses (A3, A6). The descriptor would limit the harness account and still let the
  gateway query the peer. Whether the owner's processes can open the harness's by
  default was not measured.

None of this is designed or measured. Once the agent channel ships, an account-mode
harness would also lose the `request_server` call that a maintainer
[asked that channel to carry](https://github.com/kirodotdev/KiroCrew/pull/56244#issuecomment-7973054511),
until the variant exists.

## 7. Phases

| Phase | Contents | Exit criteria |
|---|---|---|
| 0 | The follow-up document with every access-list rule. Measure on Windows 10 and Windows 11: local and Microsoft-account owners, OneDrive folder moves, Defender on, each harness's longest command line, start time | the rule document is accepted. An OpenCode turn and the credential, protected-folder and UI checks of section 10 pass on Windows 10 and Windows 11 |
| 1 | Setup and remove, account mode in the launcher for OpenCode, the keeper, doctor row, docs | a real OpenCode turn writes in a granted folder and is denied each planted credential. Remove leaves no harness entries |
| 2 | Codex, Copilot CLI, Strands | the same checks per harness. Copilot CLI needs a real turn with its own sign-in or a token from the gateway. A start alone does not count |
| 3, optional | One account per harness | two masked harnesses can't read each other's state (the first RFC's R4). Concurrent sessions of one harness still share an account. It adds an account per harness (decision 2) |

## 8. Security considerations

What an attacker who controls the harness can still do in account mode:

| | Residual |
|---|---|
| A1 | **Files the owner later runs.** The harness can write npm globals, Python user site-packages, `%LOCALAPPDATA%\Programs`, editor extensions, project hooks, an `NTUSER.MAN` at the profile root, or a program that shadows one later on the owner's `PATH`. That code runs as the owner and reads every credential. Seals close the places listed in 5.3, but no list of such places is complete. A sealed entry that gains a harness write right between keeper passes stays writable until the next pass, which ends the session. In one test the harness appended to a sealed git file in the project after the owner's git rewrote it by rename, before the next pass. In the default scope A1 covers the top of the profile and the named folders. The label mask already lets the harness write project hooks. Linux `standard` also leaves shell start files and git config writable |
| A2 | It reads every owner file in its granted folders that is not on the credential mask |
| A3 | It can start processes through WMI and create scheduled tasks as itself. They stay inside the access lists but run outside the Job, so its UI limits don't bind them, and they can outlive the session. On the launch of 5.4 the WMI child exited at once and the task never ran, and I didn't trace why. In an earlier run with a `LogonUserW` token instead of the real launch, a WMI child lived and undid a keeper repair until the sweeper ended it. Whether such a child could log the owner off was not measured |
| A4 | **Races.** A credential file that appears at a hidden path mid-session is readable until the next keeper pass. Today's mask has the same window for a file the owner moves in. Account mode adds a case. In one timed run with the whole profile granted, the harness created `.docker\config.json` between an owner tool's delete and rewrite and read the owner's content 31 ms later. The owner's next delete removed the trace before the keeper ran |
| A5 | It can delete or overwrite owner files in its write set, as any write sandbox can |
| A6 | Masked harnesses share one account, so each can read the others' state folders and sign-in files, as under the label mask (first RFC R4). Access lists name the account and can't tell harnesses apart, so when Codex uses account mode every account-mode harness can read Codex's exposed `~/.aws/config`. Phase 3 closes it between harnesses |
| A7 | It can do what any local standard user can, which Low couldn't: create files where `Users` may add them (under `C:\` on the test VM) and use local services. Through native `Nt*` calls it can also take `Global\` object names first and open the owner's named objects that allow Everyone |
| A8 | The harness account's own profile and hive carry over between sessions, so one session can leave a PowerShell profile or Startup entry that a later session runs as the harness account |

Section 10 lists what the harness was measured unable to do. The races of A1 and A4
are the exceptions.

Compared with the label mask, account mode keeps the owner's user-scoped DPAPI data and
Credential Manager away from the harness token (S5), though code it plants under A1
can still reach them as the owner. It removes the label failure on ssh keys and takes
the full walk off the start path. It widens A1 from the project to the granted folders, opens WMI and tasks at Medium where
Low refused them (the first RFC's S2), and gives up PowerShell 5.1's web requests.

## 9. Known gaps and open questions

- **Sealing and A1.** The rules of 5.3 are the main maintenance cost, since each new
  run-later place a tool adds needs a new seal. I don't see a way to close A1 without
  giving up writes in the profile. Decisions 1 and 5 ask about both.
- **PowerShell 5.1.** `Invoke-WebRequest` loads `rasapi32.dll`, which creates the named
  mutex `Global\RasPbFile` and fails when it can't. Through the Win32 calls the harness
  can't create named objects in the owner's session. Granting it create rights on the
  owner's session namespace (`\Sessions\<n>\BaseNamedObjects`) fixes PowerShell 5.1 but
  lets the harness take names the owner's programs then open. I recommend no grant,
  with PowerShell 7 as the supported shell for web requests. Edge headless fails on the
  same cause.
- **Windows 10 and 11.** Untested. The test VM ran Windows Server 2022. Its standard
  users ran PowerShell 5.1 in ConstrainedLanguage mode and could not run some programs
  from their profile, and I didn't trace why.
- **Owner access.** The harness owns the files it creates and can set a list that
  leaves the owner out. The owner could not open or rename one such file at the profile
  root, and whether the owner can delete it was not measured. OpenSSH refused an owner
  key outside `~/.ssh` that inherited a harness grant, and the owner's `git` refuses a
  repository the harness created (5.6).
- **Endpoint agents.** A new hidden local account looks like a known persistence
  pattern, so an endpoint agent may flag setup.
- **Launcher code.** The keeper, the start check and the access-list writes ran as
  test scripts. None of them is launcher code yet. Start time against the harness start
  budgets was not measured.
- **Command line.** `CreateProcessWithLogonW` refused a command line over 1,024
  characters. A longer harness command line needs a short stub that reads it from a
  file.

## 10. What was measured

On a Windows Server 2022 test VM, with real standard-user accounts, from the owner's
own interactive session, in both scopes:

- On the launch of 5.4, OpenCode 1.19.6 over ACP and a Codex turn against a local mock
  model each created a file in the owner's home folder, were denied
  `~/.aws/credentials`, and ran curl, git and npm. A Strands turn driven by a mock model
  ran its shell tool as the harness. On an earlier launch with a private desktop,
  Strands tool calls gave the same results and Copilot CLI started. Its turn needs a
  GitHub sign-in I didn't have.
- HTTPS worked from curl, PowerShell 7, git, node and Python. PowerShell 5.1's web
  request failed (section 9).
- The owner's user-scoped DPAPI data did not decrypt and the owner's Credential Manager
  entry was not listed.
- A batch of 71 operations gave the expected result for each. Reads and listing of
  credential paths, writes and renames in protected folders, a hard link to
  `~/.aws/credentials`, `icacls /reset` and `takeown` were refused. Reads of files left
  exposed on purpose and writes in granted folders worked.
- On the launch of 5.4, `ExitWindowsEx`, `shutdown /l` and `logoff.exe` failed, the
  owner stayed signed in, and the harness saw only its own clipboard and atoms. Two
  sessions on the one window station could not reach each other's windows, clipboard or
  atoms.
- Timed races: 286,414 harness reads of `~/.aws/credentials` while the owner replaced it
  by rename 100 times were all denied. The `.docker\config.json` case of A4 won once in
  20 delete-and-rewrite cycles.

## 11. Alternatives considered

- **Keep only the label mask** and fix messages. #58031 closed #57962 by explaining the
  refusal. The write still fails, and the #39421 use case stays open. Pointing
  `npm_config_cache` at scratch would fix npm under the label mask too. It does nothing
  for writes in the home folder.
- **A Medium write broker for the Low harness.** The harness's shell and OpenCode's own
  edit tool write files from their own processes, so a broker sees only the writes
  routed to it. The one broker that covers the shell is "run this approved command at
  Medium", and that command can read every credential.
- **Owner-declared extra Low folders.** This helps caches but never covers the home
  folder itself, and labelling stays slow.
- **Codex's own Windows sandbox.** The first RFC set it aside, noting that it creates
  machine-wide accounts, a group and firewall rules, and covers Codex only. Account mode
  also creates a machine-wide account, and like Codex's it is created only on opt-in.
  The differences are one account, no group, no firewall rule, and one account for
  every masked harness. A remove command is proposed and not yet built. Phase 3 would
  add an account per harness, and decision 2 asks about it.
- **A restricted token or an AppContainer.** The first RFC rejected them because
  restricting SIDs break Schannel and AppContainer breaks node and the shell. Unchanged.
- **WSL.** Rejected in the first RFC. Unchanged.

## 12. Decisions for a maintainer

Accepting this RFC accepts the direction and the answers below, and lets phase 0 start.
The access-list rules come in a follow-up document that needs its own acceptance before
phase 1.

1. Is a second Windows mask that needs a one-time elevated setup acceptable as an opt-in,
   with the label mask the default, given the sealing cost of section 9? Recommended:
   yes, gated on phase 0.
2. Is one machine-wide local account acceptable at all? If not, the rest is moot. Is an
   account per harness (phase 3) acceptable later? Recommended: yes to the first, and
   decide the second with phase 3. Hiding the account from the sign-in screen was not
   measured, so it is not part of that yes.
3. Is a deny entry on the owner's credential files acceptable, given the first RFC's
   goal 5? Recommended: yes. It names another account only.
4. Is the default scope the project, owner-named folders and new files at the top of the
   profile, with the whole profile an explicit owner choice? Recommended: yes.
5. Is residual A1 acceptable for an owner who opts in and is told at setup?
   Recommended: yes. Linux `standard` also leaves shell start files and git config
   writable.
6. Can account mode ship phases 1 and 2 with Kiro Crew's gateway tools refused, before
   the agent-channel variant of section 6 is designed? Recommended: yes.
7. Does the launcher grant the harness the owner's session namespace for PowerShell 5.1?
   Recommended: no.
8. Does account mode count as the answer to the first RFC's open questions 3 (S5) and 4
   (R1) for owners who opt in? The label mask's accepted answers stay. Recommended: yes.
