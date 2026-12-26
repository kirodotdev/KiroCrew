# Probe results for `rfc-windows-harness-mask.md`

What was measured before the design was written. Every row was run on 2026-12-01 on one
host: Windows Server 2025 Datacenter 10.0.26100, the built-in `Administrator` account,
High integrity, Session 0, BATCH logon, Git for Windows 2.55 with
`http.sslbackend=schannel`, node v24.21.0, Python 3.12.10. Harness versions: Copilot CLI
1.0.100, `codex-acp` 2.12.1 (Codex CLI 0.172.0), OpenCode 1.19.6.

Rules the probes kept: scratch homes only; no ACL or label on a real credential folder or
on a live data home; no deny keyed on the user's SID; no change to the running gateway.

A "child" below is a process started through `CreateProcessAsUserW` from Python `ctypes`,
created suspended and resumed afterwards. A "hidden" file holds a random nonce; "read"
means the nonce came back.

## 1. The token every route needs

A child built with `CreateRestrictedToken(LUA_TOKEN)` from the elevated token died at
start (`0xC0000142`), or started and could not create a process of its own.

| Fix | Without it |
|---|---|
| Default DACL of the new token set to the user SID and SYSTEM | every process, thread and pipe the child creates is closed to the child |
| DACL of the token object set to the user SID | `whoami` and `CreateProcess` inside the child fail with error 5 |
| An explicit security descriptor for the new process and its first thread | they take the launcher's default list, which on an elevated gateway names Administrators only |

With the three: Medium Mandatory Level, `BUILTIN\Administrators` deny-only, five
standard-user privileges, child processes start. One `CreateRestrictedToken` call over the
caller's own token is enough, so no `SeAssignPrimaryTokenPrivilege` is needed.

## 2. Route A: deny entries keyed on restricting SIDs

Marker SIDs under `S-1-9-` derived from each hidden path, a deny entry for the marker on
each hidden object, and a child token that carries its own user and group SIDs plus the
markers as restricting SIDs.

| Check | Result |
|---|---|
| Open, list, `cmd /c type`, PowerShell `Get-Content`, node `readFileSync` on a hidden path | denied |
| A file exposed inside a hidden folder | read yes, write denied |
| `\\?\` path, junction, hard link, open by file ID, `\\localhost\C$`, `robocopy /B`, once every file carries the entry | denied |
| The same with the entry on the folder only | open by file ID and the hard link read the file; with bypass-traverse kept, the plain path did too |
| Bypass-traverse removed from the token, so a folder deny covers its tree | DNS, named pipes and the `NUL` device stop working in the child |
| The child resets the access list of a hidden file it owns (`icacls <file> /reset`) | the entry is gone and the file is read, unless the list carries an OWNER RIGHTS entry |
| OWNER RIGHTS written as an allow entry | the reset is refused; `ssh-keygen -y` on a stamped private key then says `bad permissions` |
| OWNER RIGHTS written as a deny of no rights, plus `READ_CONTROL\|WRITE_DAC` for the owner's own SID | the reset is refused and `ssh-keygen -y` accepts the key |
| A file replaced, an owner-only file added and a hidden path created while the child runs, with a 1 s re-stamp loop | denied when read 4 s later |
| The owner afterwards | reads, appends to and deletes stamped files; `icacls /remove:d *<sid>` fails with 1332, `icacls /reset` works |
| Stamp cost | 132 us per entry the first time, 37 us to re-check; the Codex mask on this host covers 19,295 entries |
| `curl.exe`, PowerShell `Invoke-WebRequest`, `git ls-remote https://...` | fail: `schannel: AcquireCredentialsHandle failed: SEC_E_NO_CREDENTIALS (0x8009030e)` |
| node https, Python https, `gh` | work |
| Copilot CLI, one prompt | exit 1: `error sending request for url (https://api.individual.githubcopilot.com/models) ... No credentials are available in the security package (os error -2146893042)` |
| The same four TLS checks on a de-elevated child with no restricting SIDs | work; the hidden file is read |
| `WRITE_RESTRICTED` token | Schannel still fails; the hidden file is read |
| `OpenProcess(PROCESS_VM_READ\|VM_WRITE\|VM_OPERATION)` on a Medium process of the same user | opened |
| `schtasks /create` | refused |
| WMI `Win32_Process.Create`, `Shell.Application.ShellExecute` | a process ran and kept the restricted token |
| `cmdkey /list`, `gh auth token` | Credential Manager answers |

## 3. Route B: Low integrity and labels

The child's token is the caller's token as a standard user at Low integrity, with no
restricting SIDs. Hidden paths carry the mandatory label "Medium, no-read-up, no-write-up,
no-execute-up". The folders the child must write carry a Low label. No DACL is changed.

| Check | Result |
|---|---|
| Every read path of section 2, file ID, hard link, junction, `\\localhost\C$` and `robocopy /B` included | denied |
| A file exposed inside a hidden folder | read yes, write denied |
| `icacls /setintegritylevel L`, `icacls /reset`, `takeown` on a hidden file, from the child | refused |
| Delete or rename a hidden file, from the child | refused |
| The owner, at Medium or High | reads the hidden files as before |
| `curl.exe`, `git ls-remote https://...` | work |
| `gh auth token` | works: Credential Manager answers |
| Copilot CLI, one prompt, the hidden file inside the project folder | exit 0, `CANNOT-READ`, 11.8 s |
| The same prompt with no mask | the nonce is in the answer |
| ACP `initialize` through the launcher | Copilot and OpenCode answer; `codex-acp` answers with an existing `CODEX_HOME` |
| `OpenProcess` on a Medium process of the same user | denied |
| `schtasks /create`, WMI `Win32_Process.Create`, `Shell.Application`, `sc create` | refused |
| Write in a Low-labelled project folder or temp folder | yes |
| Write in an unlabelled folder of the profile, `reg add HKCU\...`, `npm cache verify` on the default cache | denied |
| Connect to a pipe created as `D:P(A;;FA;;;<user>)` | denied |
| Connect to a pipe created as `D:P(A;;FA;;;<user>)S:(ML;;NW;;;LW)` | connects |
| Label cost on a 5,051-entry tree | 112 us per entry the first time, 36 us to re-check |
| A file created in a hidden folder afterwards, then given an owner-only protected DACL | carries the inherited hide label |
| A file rewritten through a temp file in the same hidden folder | carries the inherited hide label |
| A file moved into a hidden folder from outside it | carries no label |

## 4. An elevated gateway

| Fact | Consequence |
|---|---|
| The token holds `SeBackupPrivilege` and `SeDebugPrivilege` | a child that keeps them reads through any file mask (`robocopy /B` read a file a deny entry covered) |
| A folder the elevated gateway creates grants SYSTEM, Administrators and OWNER RIGHTS, owned by Administrators | a de-elevated child cannot enter it; Crew's scratch folder is one |
| A repository owned by the Administrators group | `git` in the child reports dubious ownership |

## 5. From the three harness repro notes

| Harness | Fact |
|---|---|
| Copilot CLI | reads a file in the project with no permission request; signs in through `gh auth token` (Credential Manager) or `COPILOT_GITHUB_TOKEN`; needs `%USERPROFILE%\.copilot` writable; runs at Low integrity when that folder is Low-writable |
| OpenCode | every tool call asks, but `[IO.File]::ReadAllText(...)` typed as a PowerShell expression in the shell tool reads any file with no ask; needs four folders under the profile, temp and the project writable; runs at Low integrity when they are |
| Codex | `codex-acp` 2.12.1 offers no `external-sandbox` mode; in `read-only` an approved command runs with the harness's own token; token at `%USERPROFILE%\.codex\auth.json`; reaches the model list at Low integrity when `CODEX_HOME` is Low-writable |
| All three | start Crew's stdio MCP servers as their own children; in an AppContainer node fails on `lstat 'C:\'` |

## 6. Measured on the implementation

Taken on the same host, on the branch of
[#45518](https://github.com/kirodotdev/KiroCrew/pull/45518), through a dev gateway with
its own data home and a scratch user folder holding planted secrets.

| Probe | Result |
|---|---|
| One chat turn per harness that runs a self-test with the harness's own shell tool | Copilot CLI 1.0.100 (real sign-in), OpenCode 1.19.6 (`opencode/big-pickle`, its free hosted model) and Codex (codex-acp 2.12.1, a local stand-in model): Low integrity; the planted `.aws\credentials`, `.ssh\id_ed25519` and `.netrc` denied to `cmd`, PowerShell and Python; listing and `stat` denied; `known_hosts` readable; writes refused in the home and in `.ssh`, allowed in the project and temp folders |
| The same self-test from the owner's shell | reads all three, writes everywhere |
| Crew's MCP servers inside the child | both connect (86 and 9 tools); `cron_list` and `list_sessions` answer "the gateway received no internal credential from this client" |
| A file moved into a hidden folder, watching for hidden files only | read 541 times over a 14 s session, to its end |
| The same, with the keeper walking the whole hide list | readable for 1.06 s, then denied; a new top-level hidden file the same |
| A hidden file directly inside a writable folder, from Low | read denied, rename denied, delete allowed, replace-over allowed |
| Project folder equal to the home, the data home, a parent of the home, a drive root | exit 126, nothing started |
| `agent.sandbox` `off` | save answers 409 and the session start refuses, both naming the setting |
| Stopping the gateway with seven masked sessions open | 50 child processes gone within 8 s, no launcher left |
| Codex shell approval on Windows | the `tool_call` frame carries the script, the approval `"<...>\powershell.exe" -Command "<script>"`; main's comparison refuses it as a reused call id |

## 7. Not measured

- A real standard-user account, an interactive desktop session, Windows 10 or 11.
- A turn against a real OpenAI model for Codex: this host has no Codex sign-in.
- Whether Chromium's sandboxed helpers fail under a hide label.
