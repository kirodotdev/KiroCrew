---
title: Cache redirection and owner-named write folders for the Windows harness mask
summary: "Nothing built. It changes no code. Answers [#60922](https://github.com/kirodotdev/KiroCrew/issues/60922), residual R1 and open question 4 of [rfc-windows-harness-mask.md](rfc-windows-harness-mask.md). Acceptance requested from a maintainer. Verified at `3336846973`: `wrap_harness_session` passes the launcher only the project and scratch folders to label, no setting adds one, and `child_environment` sets no cache variable, so `npm cache verify` fails under the mask. Proposes cache variables pointed at the session scratch at every tier, and an `agent.windows_harness_write_folders` list labelled Low at `auto` only, with refusals for run-later folders, `PATH` entries, the AppData roots, policy paths, the data home and the credential mask."
status: draft
author: neilieva
created: 2026-12-28
last-audited: 2026-12-28
audited-at: 3336846973
doc-pr: 61104
implementation-prs: []
tracking-issues: [60922]
supersedes: []
superseded-by: []
---

# RFC: Cache redirection and owner-named write folders for the Windows harness mask

- Status: `draft`. Acceptance is requested from a maintainer. Nothing is built.
- Tracking issue: [#60922](https://github.com/kirodotdev/KiroCrew/issues/60922).
- Amends residual R1 and the provider paragraph of section 5.6, and answers open
  question 4 of [rfc-windows-harness-mask.md](rfc-windows-harness-mask.md), which is
  `accepted`.
- Earlier attempt: [#59804](https://github.com/kirodotdev/KiroCrew/pull/59804),
  closed unmerged (section 2.3).
- Claims about main were checked at `3336846973`. This document has no new
  measurements. The results it quotes come from #60922, which took them on a
  replica of the mask's token and labels on a Windows Server 2022 VM.

## 1. Summary

A harness behind the Windows harness mask can write only the folders Kiro Crew
labels for it: the project, the session scratch, its state folders and its temp
folder. On a PC where one person owns everything, that stops ordinary work. `npm
cache verify` fails, and so does a write the owner asks for in any other folder.

This document proposes two changes to the accepted mask and one to the provider CLI
check, and nothing else:

1. **Cache redirection, at every tier.** The launcher points a short list of tool
   cache variables at folders under the session scratch, and only when the variable
   is unset. npm works with no setting. This is the optional phase 3 the mask RFC
   already names ("point well-known tool caches at the session scratch").
2. **Owner-named write folders, at `auto` only.** A new setting,
   `agent.windows_harness_write_folders`, lists folders the owner wants the harness
   to write. Each one gets the same Low label the project folder gets, through the
   same walk and the same refusals. Seven refusals are added, for places a program
   outside the mask runs from later and for Kiro Crew's own folders. At `strict` the
   setting is ignored.

The second change also brings one test to the provider CLI check (phase 2, section 8),
at every tier and whatever the setting holds: it refuses a file or folder a Low process
can write.

The token, the hide list, the keeper, the Job and the refusal of the user folder
itself stay as they are.

## 2. Motivation

### 2.1 What main does

| Step | Where (at `3336846973`) |
|---|---|
| The harness runs as a standard user at Low integrity. The token does not depend on the tier | `build_token` and `_set_low_integrity` in `sandbox_windows_launcher.py` |
| The write list is the project and the scratch folders | `wrap_harness_session` in `acp/launch.py` |
| The harness's state folders are added per harness | `WINDOWS_MASK_STATE_FOLDERS` in `agent_sdk/tool_gate.py`, `state_folders` in the launcher |
| A child with no session scratch gets a temp folder of its own | `_own_temp` in the launcher |
| A write folder is refused when it is a drive root, is or holds the user folder or the data home, holds or sits in the gateway's program, or is or sits in one of Kiro's folders. A folder that sits in the data home is not refused by this rule | `project_refusal` in the launcher |
| A write folder is also refused when it is on the credential mask or holds a governance policy file that exists at plan time | `Mask.apply` in the launcher, `ceiling` in `sandbox_windows.mask_argv` |
| Each write folder is walked in full and labelled on every spawn | `Mask.label_writable` |
| The plan's variables replace any the child inherits | `child_environment` in the launcher |
| `agent.env` is applied to the environment the launcher starts with | the `agent_env` overlay in `acp/launch.py` |
| `agent.harness_sandbox` can only raise a tier, and `auto` and `strict` apply the same mask on Windows | `harness_sandbox_mode` in `agent_sdk/tool_gate.py`, mask RFC 5.1 |
| On Windows the provider CLI walk reads each component's owner and access list, not its label | `validate_provider_executable` in `github_runner.py`, `describe` in `windows_acl.py` |
| The agent and the chat are told what approval can't unlock | `windows_write_limit` in `context_assembly/tool_names.py`, `note_write_limit` in `dashboard/harness_notice_rows.py` |

No setting is meant to add a folder to the write list.

### 2.2 What it costs

From #60922:

- `npm cache verify` and `npm view` fail, because `%LOCALAPPDATA%\npm-cache\_logs`
  is not writable at Low. The mask RFC records the same failure in R1.
- A file the owner asks for in `%USERPROFILE%`, `Documents` or a tool's folder under
  `AppData` fails with "Access is denied", after approval.
- [#57962](https://github.com/kirodotdev/KiroCrew/issues/57962) saw OpenCode's write
  of `hello.txt` to the home folder fail in all 27 Windows runs of one test story that
  reached that step. [#58031](https://github.com/kirodotdev/KiroCrew/pull/58031) made
  the chat explain why. The write still fails.

The owner becomes a copy-paste relay for every write outside the project, or gives
up the harness they picked.

### 2.3 Where the earlier attempt fell short

#59804 proposed an opt-in "account mode": a second local Windows account that runs
masked harnesses at Medium integrity, with access lists that grant owner-named
folders and deny the credential paths. Its author closed it on 2026-12-26 before
any review ran. Measured against what a maintainer has already accepted, it fell
short in five ways:

1. **It added a second mechanism beside the accepted one.** After an opt-in setup,
   the harnesses that supported it moved to a new token, a new account and a new
   launch call (`CreateProcessWithLogonW`, a window station of its own, Job UI
   limits). The label mask stayed the default, so Windows would carry two masks.
2. **It conflicted with goal 5 of the mask RFC.** That goal is "no access-list edit
   on a credential file, and nothing that can lock the owner out". Account mode
   denied the credential paths and the owner's DPAPI files through their access
   lists, and asked a maintainer to accept that (its decision 3).
3. **It needed a one-time elevated setup** that creates a local account. Among its
   reasons for setting Codex's own sandbox aside, the mask RFC names a footprint of
   the same kind: machine-wide accounts, a group and firewall rules (its 9.3).
4. **It added costs the label mask does not have.** By default the harness could
   write anywhere in the profile it was granted, including files the owner later
   runs. Processes it starts through WMI or a scheduled task run outside its Job by
   design, and the probes did not settle whether they survive. PowerShell 5.1 web
   requests failed.
5. **It left its access-list rules to a follow-up document** and asked for eight
   maintainer decisions before phase 0 could start.

#59804 also set aside the option this document picks, "owner-declared extra Low
folders", because it "never covers the home folder itself, and labelling stays slow".
Both costs are accepted here. The home root stays a non-goal (section 5), and the
walk cost falls only on an owner who names a folder (W3).

This document keeps the accepted token, labels, keeper and Job. It adds one input to
the write list the launcher already labels, one environment default and one label
test in the provider CLI check, and no new mechanism.

## 3. Threat model

The adversary is the harness and everything it starts, at Low integrity, as the
owner's own user, possibly steered by text it read. What it must not reach, in order:

| Asset | What breaks if it is reached |
|---|---|
| Credential paths | a read leaks a secret |
| The ceiling, the data home, the gateway's program | a write lets the harness set its own ceiling or run code above Low |
| Places a program outside the mask runs from later | a write runs the harness's code at the owner's next login or command |
| The owner's ordinary files | a write is the point of the request. The owner's choice of folder is the control, because a shell write reaches no approval card that names its path (mask R6) |

**One owner or several.** A mandatory label binds only processes below its level.
Other accounts reach a folder through its access list, and nothing here edits one.
So another account's ordinary programs gain nothing. Its Low-integrity programs
gain writes to a named folder only where its access list already lets that account
write. The design needs no single-owner check. The install guide warns against
naming a folder other accounts share.

**What a Low label does widen.** Every Low process of the owner can write a labelled
folder, not only this harness: another masked session, a browser's Low-integrity
helper. The label stays after the session ends. The mask RFC accepts both for the
project folder (its R2 and section 7). This design extends them to the folders the
owner names, and to no folder the owner did not name.

## 4. Goals

1. npm, pip, uv, Yarn 1, Go and NuGet use a writable cache under the mask with no
   setting.
2. The owner can name folders the harness may write, and the harness can write
   them at `auto`.
3. A credential path stays unreadable, and nothing on the second row of the threat
   table becomes writable. On the third row, the places Windows itself runs from, the
   Python user sites 7.2 lists, Windows' per-user programs folder and the Python
   install manager's default runtime folder stay refused. Other applications'
   run-later folders are the owner's choice (W2).
4. `strict` on Windows labels no named folder.

## 5. Non-goals

- Writing at the top of the user folder (`%USERPROFILE%\hello.txt`). It stays
  refused (option F, section 6).
- `HKCU`. Low can write only keys labelled Low, such as `HKCU\Software\AppDataLow`.
  A `reg add` to any other key in `HKCU` fails today (#60922), and that stays.
- A grant per chat or per approval (option G).
- A command that takes labels off. The mask RFC's section 7 already names it as a
  follow-up.
- Any change on Linux or macOS, where these folders are writable.
- The mask for Claude Code ([#56543](https://github.com/kirodotdev/KiroCrew/issues/56543)).

## 6. Options considered

| | Option | npm works | Owner folder | Home root | New Low folders | Keeps goal 5 |
|---|---|---|---|---|---|---|
| A | Status quo and the chat note | no | no | no | none | yes |
| B | Cache redirection only | yes | no | no | none | yes |
| C | Owner-named folders only | no | yes | no | owner's | yes |
| D | B and C | yes | yes | no | owner's | yes |
| E | Label the profile Low, seal exceptions | yes | yes | yes | whole profile | yes |
| F | Low label on the profile root only | no | no | new files | profile root | yes |
| G | Label at approval time | partly | partly | partly | each approval | yes |
| H | A harness account (#59804) | yes | yes | new files | none | no |
| I | Use KAS, Claude Code or WSL | n/a | n/a | n/a | none | n/a |
| J | Document `agent.env` cache variables | if set | no | no | none | yes |
| K | A write broker at Medium | partly | partly | partly | none | yes |

**D is the pick.** B alone fixes the tools and leaves every file the owner asks for
refused. C alone makes the owner name a folder before npm works. D gets both, and
each half ships and can be dropped on its own (section 8). Neither half changes the
token or adds a launch path.

**E** matches Linux and macOS, where the home is writable except the masks and seals.
On Windows it would turn off a system default for every Low process of the owner,
for good: a Low process can't write the profile, and that is what keeps a browser's
Low helper out of it. Labels are one host-wide state and outlive the uninstall. The
run-later places on Windows have no fixed list either: Start Menu, PowerShell
profiles and modules, the npm global prefix, editor extension folders, Python's user
site folder. The first walk would also label every entry in the profile, on the
start path.

**F** lets the harness create new files at the top of the profile. That is where
`.gitconfig`, `.npmrc` and Git Bash's `.bash_profile` get created when they are
absent, and each one runs code in the owner's next command. Linux `standard` leaves
such files writable too (`sandbox_run_later.py`), but only inside one sandboxed
process tree. A Low label on the profile root is host-wide and stays. #59804 granted
this and then needed deny entries for named files.

**G** labels a folder when the owner approves a write in it. A label covers the
folder and outlives the approval, so one "yes" widens every later session. A shell
approval names a command, and the gate has no folder it could label from it (mask
R6). The accepted mask keeps approval out of its boundary, and #58031's note says so
to the owner.

**H** is section 2.3.

**I** gives up the harness the owner picked. #60922 explains why WSL is heavy.

**J** works today for a tool whose cache folder the owner points into a write
folder. It needs one setting per tool, and the session scratch has no fixed path to
point at. It does nothing for a file the owner asks for outside the project.
`agent.child_env_defaults` has the right precedence, but it accepts only two
thread-count names and reaches Kiro CLI spawns only.

**K** is the broker #59804 also rejected: the harness's shell and its edit tool
write from their own processes, so a broker sees only the writes routed to it. The
one broker that covers the shell runs an approved command at Medium, where it can
read every credential.

## 7. Design

### 7.1 Cache redirection

The plan gains a `default_cache_env` map from a variable name to a folder name. The
launcher resolves it last, after `_own_temp` has run, against the folder the child's
`TEMP` then names: the session's scratch, or the temp folder `_own_temp` made for a
version or read-back child. It sets each variable only when no variable of that name
is present, compared case-insensitively as `child_environment` compares. A value in
the gateway's environment or in `agent.env` is present, so it wins.

| Tool | Variable | Folder under `TEMP` |
|---|---|---|
| npm | `npm_config_cache` | `cache\npm` |
| pip | `PIP_CACHE_DIR` | `cache\pip` |
| uv | `UV_CACHE_DIR` | `cache\uv` |
| Yarn 1 | `YARN_CACHE_FOLDER` | `cache\yarn` |
| Go | `GOCACHE`, `GOMODCACHE` | `cache\go-build`, `cache\go-mod` |
| NuGet | `NUGET_PACKAGES`, `NUGET_HTTP_CACHE_PATH` | `cache\nuget`, `cache\nuget-http` |

The folders sit inside a write folder, so they carry its Low label and need no new
one. This applies at every tier, because it writes only where the harness can write
today.

Each process gets a fresh scratch tree, so a cache starts empty and a new session
downloads again. A lasting cache is out of scope. Pointing a variable in `agent.env`
at a named folder is the wrong way to get one: `agent.env` also reaches unmasked
harnesses, which would then read, at Medium, cache entries a Low process planted.

Each row is one line in a tuple, one unit test and one check in a masked session
(section 8). A row whose check fails is dropped. A tool that keeps its credentials or
programs in the same folder as its cache (Cargo's `CARGO_HOME`) is never added.

### 7.2 Owner-named write folders

`agent.windows_harness_write_folders`: a list of absolute folders, a leading `~`
expanded, empty by default. It is read on Windows only, for the harnesses the mask
covers, at an effective tier of `auto`: the tier after the `agent.harness_sandbox`
floor (`harness_sandbox_mode`) and the governance floor (`effective_sandbox_mode`).
At `strict`, from `agent.sandbox`, `agent.harness_sandbox` or a governance
`sandbox.min_level` floor, the list is not passed to the launcher. That labels nothing new. It does not take off a label an
earlier `auto` session wrote, because labels are host-wide and stay (section 9).

The data home holds `config.json` and is never labelled Low (rule 6 of the mask
RFC), so the harness can't add a folder to its own list.

**At save.** `kirocrew config set` and the dashboard refuse an entry that is relative,
does not exist, is not a folder, is a link, sits on a volume that keeps no labels, or
fails a rule below. The refusal names the entry and the check or rule it fails. The
save stores the entry's resolved path. It warns when the folder holds more than 10,000
entries (W3).

**At spawn.** `wrap_harness_session` adds the entries to the plan's `write` list,
and not to `grant`, because Kiro Crew did not create them and must not edit their
access lists. The launcher then applies every rule it applies to the project folder,
plus seven:

| New refusal | Folders |
|---|---|
| Run-later folders: is, holds or sits in | the user's Start Menu, Startup and SendTo folders, the Windows PowerShell and PowerShell 7 profile folders under `Documents` (profiles and auto-loaded modules), and Python's user site: `%APPDATA%\Python`, every `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.*` folder, and the folder `PYTHONUSERBASE` names in the gateway's environment, or in the user or machine environment saved in the registry. The Microsoft Store build points `PYTHONUSERBASE` at its `LocalCache\local-packages` when the variable is unset. `%LOCALAPPDATA%\Packages` itself is refused, because any such folder would sit in it, whether or not one exists yet. A `.pth` file in a user site runs in the owner's next Python |
| Program search path: is, holds or sits in | each entry of the harness's own `PATH`, and of the user and machine `PATH` saved in the registry (this covers `%LOCALAPPDATA%\Microsoft\WindowsApps` and the npm global prefix when they are on it) |
| Per-user programs: is, holds or sits in | `%LOCALAPPDATA%\Programs` (`FOLDERID_UserProgramFiles`), the known folder for per-user program installs, and `%LOCALAPPDATA%\Python`, where the Python install manager puts each runtime and the shared `bin` folder for commands by default. The python.org "just for me" installer puts Python under `Programs` and leaves it off `PATH` by default. Adding the install manager's `bin` to `PATH` is an optional first-run step |
| Profile roots: is or holds | Roaming and Local AppData |
| Policy targets: is or holds | every governance policy path a governance variable names, whether the file exists or not |
| Crew and Kiro homes: sits in | the data home and every Kiro home |
| Credential mask: is, holds or sits in | every path on the harness's credential mask |

The Start Menu, Startup, SendTo, `Documents`, both AppData roots and the per-user
programs folder are resolved through their known-folder IDs, never from the
environment, because folder redirection and OneDrive can move them and the child's
environment can name anything. `%APPDATA%\Python`, `%LOCALAPPDATA%\Python` and the
Store package folders are found under those AppData roots, not through `%APPDATA%`
and `%LOCALAPPDATA%`. The
registry `PATH` is read because the owner's later programs search it, and it can
differ from the gateway's. The policy-targets row closes a gap the project folder has
too: today a policy file that does not exist yet is not in the plan's `ceiling`, so a
write folder that holds its path passes. The rules are by path, whether or not the
folder exists yet, so `Documents` itself is refused (it holds the PowerShell folders)
and only its other subfolders can be named. The Store package folders are matched by
name, because the Python version is part of the name and a package installed later
must be refused too. The credential-mask row keeps named folders out of the mask's R7,
where a hidden file in a write folder can be deleted or replaced.

The run-later list is a tuple with one test per row, in the shape of
`LINUX_RUN_LATER_DIRS` in `sandbox_run_later.py`. Each row needs a measured or cited
reason.

A folder that fails a rule at spawn refuses the session, as a refused state folder
does today. The line names the setting, the entry's index and the rule, never the
path, because the launcher's refusal lines name no path. A folder that has gone
missing since the save is skipped and logged, and the chat note says so. So is an
entry that now resolves to another place than the one saved, which a junction swapped
in would cause. One missing folder should not stop every masked session. A folder that
was moved keeps its label at its new place.

A rule that fails at spawn stops the label from being written again. It does not
take off a label an earlier spawn wrote. So the refusal line also gives the undo
command, with the folder left for the owner to fill in, and says the undo leaves the
files (W1). The install guide says the rules guard labelling only.

**Provider programs.** `validate_provider_executable` in `github_runner.py` walks a
provider CLI and each folder above it, and on Windows reads only their owner and
access list (`windows_acl.describe`). A Low label changes neither, so today a folder
labelled Low passes unless it sits in one of the `agent_writable_roots` trees, where a
CLI is refused outright (the project and the workspace root). On Windows the walk
gains one test. A component is refused when its label lets a Low process write it,
which is when `shuts_low_out` is false. `_ceiling_held` in the launcher uses the same
predicate. A component with no label, or with a Medium no-write-up label, passes this
test. A label that can't be read is a refusal, as an access list that can't be read is
today. Each refusal from this test says the label is the reason. A component on a
volume that keeps no labels (FAT, exFAT) or on a network share never reaches the label
test: the walk already refuses an unreadable descriptor, a NULL access list and a
volume that is not local. The test reads the label itself, so it holds after a folder
leaves the list, after a move to `strict`, and for a project folder an earlier session
labelled. `validate_provider_directory`, which checks the fallback folders a
credential-bearing child's `PATH` gets, runs the same test. `agent_writable_roots`
stays as it is.

**What the owner is told at save.** The save confirms the folder with one line: the
harness can put files there that other programs run, so name only folders whose
contents nothing runs.

### 7.3 What the agent and the owner see

- The session guidance behind `windows_write_limit` lists the named folders beside
  the prepared ones.
- At `auto`, the chat note from `note_write_limit` names the setting, in a sentence
  of its own after the one about the user folder: "To let it write another folder, add the folder to agent.windows_harness_write_folders." At
  `strict` it says the setting is off at that tier. Both surfaces learn the effective
  tier from the launch, and list only folders the launcher was given.
- `docs/guides/windows-install.md` gains the setting, the refusals, the tier rule,
  the warning against shared folders and the undo command. The guide says the undo
  leaves the files, so the owner stops masked sessions and checks the folder for
  programs before running the undo command.

### 7.4 What stays enforced

- The token: standard user, Low integrity, the standard-user privilege set, at every
  tier.
- The hide list and its labels, the keeper and the Job. A hidden path inside a named
  folder ends hidden, because write folders are labelled first (mask RFC rule 3).
- Every refusal the project folder gets: drive roots, the user folder and the data
  home and what holds them, the gateway's program, Kiro's folders, the credential
  mask, governance policy files.
- The top of the user folder and `HKCU`.
- A hard-linked file is never labelled Low.

## 8. Phases

| Phase | Contents | Exit criteria |
|---|---|---|
| 1 | `default_cache_env` in the plan and the launcher, the cache table, the install guide, R1 in the mask RFC | On Windows 10 and 11, in a masked OpenCode session with no setting: `npm cache verify` and `npm view left-pad version`, which fail on the base, succeed, and nothing is written under `%LOCALAPPDATA%\npm-cache`. Each other row's tool fetches one package and writes its cache under `TEMP`. With `npm_config_cache` in `agent.env`, npm uses that value. A version child gets the variables too. A unit test pins that a name present in any case is left alone |
| 2 | The setting, save checks, the plan entries, the seven refusals, the provider label test, the `strict` rule, the guidance and note, the install guide, open question 4 and the provider paragraph of the mask RFC | On Windows 10 and 11 at `auto`: a file created in a named folder from the harness's shell succeeds, and a masked start with a 10,000-entry named folder stays under each harness's start timeout. A request from the masked harness to the dashboard's config routes can't set the key. A planted file under `~/.aws` stays unreadable. `%USERPROFILE%\hello.txt` still fails. Naming the Startup folder, `Documents`, a folder on the registry `PATH`, Local AppData, `%LOCALAPPDATA%\Packages` on a machine with no Store Python, a Store Python's `LocalCache` folder, a folder under `%LOCALAPPDATA%\Programs`, a folder under `%LOCALAPPDATA%\Python`, a folder in the data home or a folder that holds an absent policy path (each folder made for the test where it is absent, the policy path left absent) is refused at save and at spawn, and the refusal names its rule. At `strict`, a named folder no earlier session labelled is not writable. `icacls "<folder>" /setintegritylevel M /T` makes a labelled folder unwritable again. A provider CLI that an override points at, inside a named folder a masked session has labelled, is refused at `auto`, after the folder leaves the list, and at `strict`. So is one inside a project folder an earlier session labelled. Each refusal says the label is the reason. The stock `gh` and AWS CLI installs still pass, and provider start time with the label test is measured |

The phases don't depend on each other, and either can ship alone. Dropping both
leaves the mask as it is today.

## 9. Backward compatibility

- The setting is empty by default, so no folder is added until the owner sets it.
- Cache redirection changes where npm, pip, uv, Yarn 1, Go and NuGet write inside a
  masked harness. Today those writes fail at their defaults, or the tool runs without
  a cache. Outside the mask nothing changes.
- **Labels on named folders stay.** Removing a folder from the list, or moving to
  `strict`, does not take its label off, as for a project folder today. The install
  guide gives the `icacls` command from the mask RFC's section 7.
- **The provider label test applies whatever the setting holds.** On Windows a provider
  CLI in a folder a Low process can write is refused, where main accepts it today: an
  old project folder an earlier session labelled, for one. Section 5.6 of the accepted
  mask RFC argues the validator is safe because no folder on its walk carries a Low
  label. This test checks that. The `icacls` command above takes the label off. It
  leaves the files, so the owner stops masked sessions and checks the CLI and the
  folders above it first (W1).
- No file format changes. One config key is added.

## 10. Security considerations

| | Residual | Why it is accepted |
|---|---|---|
| W1 | A named folder is writable by every Low process of the owner, and stays so after it leaves the list or the tier moves to `strict` | The owner named it. It is the mask's R2 extended to that folder. The undo is one command. A provider CLI in a folder a Low process can write is refused whatever the list or the tier says (7.2). The undo changes labels and leaves the files, so a program planted while the folder was labelled passes the check once the undo has run. The owner stops masked sessions and checks the folder before running the undo command |
| W2 | A named folder that holds something a program outside the mask runs later (a scripts folder, an editor's extensions, a folder of git repositories with their hooks, a cache an unmasked tool reads) lets the harness run code there. The refusals cover the places Windows itself runs from, the Python user sites 7.2 lists, the per-user programs folder and the Python install manager's default runtime folder, and can't list every application's. A per-user install outside `%LOCALAPPDATA%\Programs` and `%LOCALAPPDATA%\Python`, and a Python whose user site the Python row doesn't name, are the same case. So is a runtime the Python install manager puts elsewhere through `--target` or a moved `install_dir`. The amd64 3.12, 3.13 and 3.14 runtimes it installs use the stock `site.py`, so their user site is under `%APPDATA%\Python` or under the folder `PYTHONUSERBASE` names, and the Python row refuses both | The owner chose the folder, as for a project folder that holds a credential (mask R7). `strict` labels no named folder |
| W3 | Each named folder is walked on every spawn, so a large one slows every masked start, and a very large one could push a harness past its start timeout. The mask RFC measured 112 microseconds per entry for a first label. #59804 measured 0.19 to 1.9 ms per entry on other hosts | It costs only the owner who names a large folder. The save warns above 10,000 entries, and phase 2 measures start time |
| W4 | A redirected cache sits in the scratch, which another masked session can write while it runs (mask R2) | The scratch is already shared that way. A fresh tree per process keeps a planted entry from outliving the session |
| W5 | Inside a named folder the harness's shell can delete or overwrite any file with no card | The same holds for the project folder today. The owner chose the folder |

The credential mask is unchanged. No access list is edited. No path becomes readable
that is unreadable today.

## 11. Test plan

Unit tests, which run on every platform:

- `default_cache_env` sets a name only when it is absent, in any case, `agent.env`
  wins, and the value sits under the `TEMP` that `_own_temp` leaves.
- The plan's `write` list carries the named folders at `auto` and not at `strict`,
  including a `strict` that comes from `agent.harness_sandbox` or a governance floor.
- Each new refusal, for "is", "holds" and "sits in" where the table says so, through
  `project_refusal`'s path handling (case, loopback shares, links resolved). An absent
  policy path inside a named folder is refused.
- The save check refuses each kind of bad entry, and the refusal names the entry and
  the check or rule it fails.
- The Python row refuses `%APPDATA%\Python`, a
  `PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0` folder that does not exist,
  `%LOCALAPPDATA%\Packages` with no Python package in it, and a folder that a
  `PYTHONUSERBASE` in the registry or in the gateway's environment names.
- The provider walk and `validate_provider_directory` each refuse a file or folder
  whose label lets Low write or can't be read, and accept one with no label or a
  Medium no-write-up label.

On a Windows 10 and a Windows 11 machine, through a real masked session: the exit
criteria of section 8, before and after each phase, then the machine is cleaned up.

## 12. Open questions

1. **The key.** `agent.windows_harness_write_folders`, Windows only, or a
   cross-platform name? Recommended: the Windows-only name. On Linux and macOS these
   folders are writable already, so a shared key would mean nothing there.
2. **`strict`.** Should `strict` ignore the list? Recommended: yes. It gives `strict`
   its first meaning on Windows, and Linux and macOS `strict` also seals more than
   `auto` (`START_FILE_TIERS` in `sandbox_run_later.py`).
3. **Where caches live.** Session scratch, or one lasting folder per harness?
   Recommended: scratch. A lasting folder, even one inside the harness's own state
   folder, keeps planted entries past the session that wrote them, and every masked
   harness can write every state folder (mask R4).
