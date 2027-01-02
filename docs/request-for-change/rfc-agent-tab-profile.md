---
title: A Settings choice of the Chrome profile agent tabs open in
summary: "Nothing built; it changes no code. Settles the trust boundary for a Settings > Browser \"Profile for agent tabs\" choice decided on [#24085](https://github.com/kirodotdev/KiroCrew/issues/24085). Verified at `17406643fe`: the supervisor never runs the person's Chrome binary today (`_user_browser_ws_url` only reads `DevToolsActivePort`), and discovery's Chrome path can come from `PATH` or a home folder, so the launch can't reuse it. Offered on Linux only: a maintainer accepted the residual risk in its open question 5 on 2026-12-30 ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)). macOS and Windows stay unavailable, and Edge is out of scope."
status: accepted
author: neilieva
created: 2026-11-11
last-audited: 2026-12-19
audited-at: 17406643fe
doc-pr: 35116
implementation-prs: []
tracking-issues: [24085]
supersedes: []
superseded-by: []
---

# RFC: A Settings choice of the Chrome profile agent tabs open in

- Status: `accepted` by maintainer bolichen97 on 2026-12-30 ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)). The residual risk in open question 5 is accepted, and the option ships on Linux only. macOS and Windows stay unavailable, and Edge is out of scope. Nothing is built.
- Tracking issue: [#24085](https://github.com/kirodotdev/KiroCrew/issues/24085)

This document settles one thing before any code: Kiro Crew starting the person's own Chrome to open a tab in a chosen profile. That moves a trust boundary, so the maintainer decision on #24085 asked for it to be argued here first. The product shape is already decided there and is not reopened here.

## Problem

When the live browser drives the person's Chrome, every agent tab opens in whichever regular profile was used last. There is no way to say "agent tabs go in my work profile". The person has to click a window of that profile before each chat, and any later tab follows whatever window they clicked last.

## Current behavior

Verified at `17406643fe`:

1. Discovery (`browser_harness/discover.py`) picks the person's Chrome and its user data dir. It never launches anything (the `discover` module docstring). Its Chrome path comes from `/Applications` or `~/Applications` on macOS, `shutil.which` and then `/opt/google/chrome/chrome` on Linux (`_CHROME_LINUX_BINS`, `_CHROME_LINUX_PATHS`), and `%PROGRAMFILES%`, `%PROGRAMFILES(X86)%` or `%LOCALAPPDATA%` on Windows (`_WIN_INSTALL_ROOTS`, `_find_chrome`). On Windows with no Chrome, discovery can choose Edge, as kind `edge` (`choose_browser`).
2. For the person's Chrome or Edge, the supervisor only connects. `_start` in `browser_harness/supervisor.py` calls `_user_browser_ws_url`, which reads `<user data dir>/DevToolsActivePort` through `_devtools_ws_url`. The relay then holds a loopback TCP connection to the port that file names. This path never reads `BrowserChoice.executable` and never runs the person's browser.
3. `DevToolsActivePort` is written when the person turns on remote debugging in `chrome://inspect` (the `BrowserUnavailable` error that `_user_browser_ws_url` raises asks for that). In Chrome that switch is a saved setting, so a Chrome started later on the same user data dir opens a debugging port and rewrites the file. That part is Chrome's behavior, not code in this repo, and the spike confirms it. The file and `Local State` sit in the person's user data dir, which the agent's account can write. The macOS Seatbelt profile is `(allow default)` with targeted write denies (`_SEATBELT_PROFILE` in `sandbox_seatbelt.py`).
4. Each chat browses in a window of its own (`browser_harness/windows.py`, decided on #43372). A chat's first op goes through `_bind_target` in `dashboard/handlers/browser_ops.py`. It keeps the chat's own tab. When that tab was a popup that has closed, it goes back to the tab that opened it. Otherwise, in the default context, it adopts its window's current tab when that is an agent tab no other chat owns. Otherwise it opens a tab. `tabs new` asks for the same `new_tab` helper (`browser_harness/tabs_op.py`), and `browser_windows.window_call` turns that call into `windows.open_tab`.
5. The gateway opens every agent tab itself. `CdpRelay.open_agent_tab` sends `Target.createTarget {url: "about:blank", newWindow: true, background: true}`, and adds `browserContextId` only when the chat has a per-chat context (Current behavior 9). The relay answers any `Target.createTarget` the daemon sends with an error and sends nothing upstream (`_forward_client_message`). With no `browserContextId`, Chrome opens the tab in `ProfileManager::GetLastUsedProfile()`. `createTarget` accepts only the last-used profile's context id or an off-the-record context, so it can't target another regular profile. The Chromium source for this (`target_handler.cc` `CreateTarget`, `DevToolsBrowserContextManager::GetProfileById`) is quoted in the issue thread, not in this repo.
6. The relay records a tab as the agent's when its own create returns (`_name_agent_tab`, which calls `_record_agent_target`). It also records a popup an agent tab opens itself (`window.open`, `target=_blank`). `CdpRelay._observe_event` passes `Target.targetCreated` and `Target.targetInfoChanged` from the relay's own connection to `_observe_popup`. That records any page whose `openerId` is already in the ledger and copies the context the relay recorded for its opener (`_target_contexts`), if any. It never reads the popup's own `browserContextId`. Session end closes only ledgered tabs (`CdpRelay.close_agent_targets`). `CdpRelay.send` is the relay's own command path, separate from the daemon's.
7. The supervisor already starts its children in a new session on POSIX and a new process group on Windows (`_spawn`).
8. The repo already resolves the process on the far end of an established loopback TCP connection: `platform_compat.get_tcp_peer_pid` (in `platform_compat_ports.py`) reads `/proc` socket inodes on Linux, `lsof` from a fixed system path on macOS (`trusted_system_bin`) and the owner-PID table on Windows. It is written for the accepting side. A client finds the server's pid by passing the endpoints swapped, as `_connected_tcp_peer_pid` in `cli_server_peer.py` does, from a worker thread. `process_executable_path` (in `platform_compat_identity.py`) reads a pid's image on Linux (`/proc/<pid>/exe`) and macOS, and `None` on Windows. On Linux it strips a trailing ` (deleted)`. On Windows, `windows_process_image_path` (in `platform_compat_identity.py`, added in `09be67772f`) reads a pid's image path and checks it against the process start id. `process_argv` (in `platform_compat_identity.py`, added in `402250189f`) returns a pid's argv as a list. On Linux it splits `/proc/<pid>/cmdline` on NUL. On macOS it calls `darwin_process_argv` (in `platform_compat_proctable.py`). On Windows a process has one command-line string, so it splits that by the Microsoft C runtime's rules with `windows_command_line.split_command_line`, as the process itself split it. A quoted argument comes back without its quotes, so `--user-data-dir="C:\A B"` is the one token `--user-data-dir=C:\A B`. An unreadable or empty argv is `None`.
9. Under `browser.isolation: per_session` (#37821) each chat's tabs open in an off-the-record context that the relay makes with `Target.createBrowserContext` (`CdpRelay.ensure_session_context` in `browser_harness/relay.py`). Such a context starts without the person's site logins. On Kiro Crew's own Chromium the gateway seeds it with the edition's credentials (`HarnessSupervisor.seed_context`).

## Decision (from #24085)

- Settings > Browser gets "Profile for agent tabs": "Last used" (the default) plus each profile by display name.
- No `profile` argument on the agent's ops. No per-chat picker in this change.
- With "Last used", nothing changes. No process is launched and no code path below runs.

The setting is stored as the profile's folder name (`Default`, `Profile 2`) under `browser`, because `browserContextId` changes on every Chrome restart.

## Where the option is offered

The option is offered only on Linux with Google Chrome at `/opt/google/chrome/chrome`, for this version. A maintainer accepted the residual risk in open question 5 ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)). Settings shows it as unavailable, with the reason, in every other case:

- Edge (discovery kind `edge`): out of scope. The rules below are written for Chrome's install paths.
- A distro Chromium that discovery finds on `PATH` as kind `user_chrome` (`_CHROME_LINUX_BINS`): its image fails the fixed-path rule.
- macOS: a maintainer decided the option stays unavailable (open question 1).
- Windows: a maintainer decided the option stays unavailable (open questions 2 and 3).
- Kiro Crew's own Chromium: it has no regular profiles.
- `browser.isolation: per_session`: each chat already browses in its own context (Current behavior 9).

## Design

Under `browser.isolation: per_session` this RFC proposes that the profile setting has no effect. Chats keep their off-the-record contexts and no launch runs (open question 7).

Every step below fails closed. A missing CDP field (including an absent `browserContextId`), an error reply, a timeout or a failed check fails the op with a reason. Nothing falls back to a bare `createTarget` in the wrong profile. A popup that fails the checks in "Later tabs in the same chat" is not recorded, and fails no op.

### The chosen folder

The folder comes from Settings, never from the agent. On use:

1. Its name must be `Default` or `Profile ` followed by a number with no leading zero (`Profile 1`, `Profile 12`). Nothing else is accepted, so no name can carry a quote, a separator, a NUL, a leading `-` or a drive prefix, and the Windows command line has nothing to misparse.
2. It must be a key of `profile.info_cache` in `<user data dir>/Local State`.
3. `lstat` on `<user data dir>/<folder>` must report a plain directory, not a symlink, junction or other reparse point. Its real path must equal the user data dir's real path joined with the name. A link such as `Profile 2 -> Default` fails here.

`Local State` and the folder are agent-writable (Current behavior 3), so these checks only keep the argv well formed and catch an obvious swap. The Profile Path check after launch is what proves the tab's profile.

### Which browser the relay is talking to

`DevToolsActivePort` is agent-writable, so the relay's peer could be an agent-run endpoint that answers CDP and fakes every reply, including `SystemInfo.getProcessInfo` and `chrome://version`. Kiro Crew ignores what the peer says about itself. Before any launch, it identifies the peer from the OS:

1. The relay's upstream socket is an established loopback TCP connection. `get_tcp_peer_pid`, called with the endpoints swapped as Current behavior 8 describes, resolves the pid on its far end for that exact 4-tuple. An unresolvable or ambiguous answer fails closed. The far end of an established connection can't change hands without closing it, and a close fails the op (`on_upstream_closed`).
2. That pid's image must pass the binary rules below. A fake CDP server, or a proxy that forwards to the real Chrome, is a different program, so it fails here.
3. As a quick check only: that pid's argv must be a Chrome browser process (no `--type=`) whose `--user-data-dir` resolves to the discovered dir, or names none when the discovered dir is the platform default. A same-account process controls its own argv, environment (`CHROME_USER_DATA_DIR`, `LD_PRELOAD`) and memory, so this catches a stale port file, not an attacker.

What this proves, if the spike passes, is that the peer is the genuine Chrome binary. It does not prove the peer is the person's own browser or that its code is unmodified. An agent that starts the genuine Chrome on the same user data dir, with injected code or extra flags, passes every check here. That agent already holds the person's profiles and logins without Kiro Crew, so the launch hands it nothing new. What Kiro Crew still guarantees in that case is the binary rules: it never runs a program the agent planted. That residual risk is open question 5. A maintainer accepted it, and the option ships on Linux only.

### Opening a chat's first tab in the chosen profile

1. Check the folder, the peer and the binary, as described in this document.
2. Run the binary with an argv list, no shell, its own session or process group (as `_spawn` already does, Current behavior 7) and an allowlisted environment: `<binary> --user-data-dir=<dir> --profile-directory=<folder> --new-window about:blank#<nonce>`. The nonce is 32 random alphanumerics. Chrome's process singleton hands the URL to the running browser, which opens it in that profile, and the launched process exits. The tab has to open in a new window, so that it is the chat's own window as `windows.py` counts it.
3. Watch `Target.targetCreated` and `Target.targetInfoChanged` on the relay's own upstream connection for a page whose URL is `about:blank#<nonce>` and that has no `openerId`, with a timeout. The relay then reads the nonce tab's window with `Browser.getWindowForTarget` and compares it with the windows of the other page targets. Another page target is skipped when Chrome answers that it has no browser window, since it then can't share the nonce tab's window. Any other failed read of another page target's window, or a timeout there, closes the nonce tab and fails the op. The same happens when the nonce tab reports no window, when its own window can't be read, or when it shares a window with another tab. The skip needs Chrome's no-window answer to differ from every other failed read, which the spike checks. If the answers don't differ, no target is skipped, and any failed read closes the nonce tab and fails the op, as the rule at the top of "Design" says.
4. Prove the profile: on a relay-owned session, navigate that tab to `chrome://version` and read its Profile Path. Its real path must equal the real path from the folder check. Then navigate it back to `about:blank`. This runs on the relay's own session, not as an agent op, so the agent's URL gate doesn't apply. A tab that fails is closed and never bound.
5. Record the tab through `_record_agent_target` with its `browserContextId` as the context, so it gets the relay-owned session with focus emulation and session end still closes it. Keep that id on the relay for that connection, keyed by the chosen folder and apart from `_session_contexts`, so it is never passed to `Target.disposeBrowserContext`. Bind it to the chat with `LiveHub.bind_context(key, id, relay)`. Under shared isolation `_bind_target` binds `""` today, so the code PR binds the proven id there while a profile is chosen. Every chat on that connection then tries `open_agent_tab` with the id before it launches anything. When that create returns, the code PR applies `tag` and `on_open` first, as `_name_agent_tab` does, and then checks the tab before `_record_agent_target`. The tab is bound only when it has no `openerId` and its `browserContextId` is that same id. The create's reply names only the target, so how the code PR reads `openerId` and `browserContextId` is a spike item. A tab that opens but fails either check, or whose fields can't be read, is closed and the op fails. Its tag and the chat's claim on it are dropped. The op does not fall back to the launch. A change of the profile setting or a new relay connection drops the id, and the next tab proves it again.
6. With a profile chosen, `windows.open_tab` opens the first tab and every `tabs new` in the order in "Later tabs in the same chat": `open_agent_tab` with the proven context id when the relay has one, and this launch when it has none or Chrome refuses that create and opens nothing. `windows.open_tab` passes the same `tag` and `on_open` on both paths. On the launch path the code PR applies them after the nonce target has been matched and before the window and Profile Path checks, as `_name_agent_tab` applies them after a create returns and before it records the target. An `on_open` that answers `False` drops the tag, closes the tab and fails the op, as it does there. If the op is cancelled before the nonce tab is matched, the launch's cleanup still runs, as `open_agent_tab` finishes naming a tab after a cancel. The launched process is killed with its group if it outlives its timeout. The watch runs until the nonce tab arrives or the watch times out, and closes the tab if it arrives in that time. Whether a nonce tab that arrives after the watch times out is closed, as `_close_late_tab` closes a tab whose create answered too late, is open question 8. If the op is cancelled during the checks, the chat already owns the tab through `on_open`, so it closes with the chat's window although it isn't ledgered yet. A tab that fails a check is closed, and its tag and the chat's claim on it are dropped. The tab joins the ledger only at step 5, so the agent can't act on a tab that hasn't passed. From `on_open` on, the chat's window close covers the tab. Once it is ledgered at step 5, the sign-in guard covers it under the chat's `tag`. The window cap and the idle close treat the chat's window as they do today. A chat keeps a tab only when the context recorded for it equals the proven id. Until an id is proven on the connection a chat keeps no tab, and with a profile chosen `_bind_target` never adopts its window's current tab. Under `per_session` this path isn't used.

The launch has no background mode, so it brings a Chrome window to the front.

The nonce is not a secret from the agent. It is in the launched process's argv, and the relay forwards target events to the daemon. It only keeps Kiro Crew from matching some other tab by accident. The checks that decide what gets bound are the peer check, the tab arriving on the relay's own connection, the window check and the Profile Path check.

### Which binary is run (requirement 1: nothing the agent could have planted)

The launch never uses `BrowserChoice.executable`, `PATH`, or a path built from the home folder or `%LOCALAPPDATA%`. Instead:

1. Open `/proc/<pid>/exe` of the peer once, with `O_PATH`, and pin the pid's start time from `/proc/<pid>/stat`.
2. `fstat` on that descriptor must show the same device and inode as `/opt/google/chrome/chrome` with every symlink resolved. A ` (deleted)` image, left behind by a Chrome update, fails, because its inode no longer matches.
3. That file and every folder above `/opt/google/chrome/chrome` must not be writable by the account the gateway runs as. The agent runs as that account, so anything it can write counts as agent-writable. This means root-owned, no group or world write bit, and no ACL entry granting that account write.
4. Just before the launch, re-confirm that the pid still owns the relay's connection and has the same start time. Then run the binary from the pinned descriptor (`execveat(fd, "", AT_EMPTY_PATH)`), not from any path. A file swapped in afterwards, or a pid the agent recycled after killing Chrome, is never run.
5. The environment is an allowlist. On Linux the starting set is `HOME`, `DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `XDG_RUNTIME_DIR` and `DBUS_SESSION_BUS_ADDRESS`. The spike confirms the handoff works with exactly these. `LD_*` and `CHROME_*` variables never pass.

A person-installed Chrome under the home folder or a `PATH` entry fails these checks, and Settings shows the option as unavailable with the reason.

macOS and Windows have no rules here, because the option stays unavailable there (open questions 1 to 3).

### Which Chrome gets the tab (requirement 2: only the connected one)

The singleton handoff goes to whichever browser owns the singleton for `--user-data-dir`. If the spike passes, the peer check shows the connected browser is the genuine Chrome binary, and in the normal case it is the one on that dir, so the handoff reaches it. The gates that decide the outcome are:

- The tab must arrive on the relay's own upstream connection with the exact nonce URL, and pass the Profile Path check. Nothing else is recorded.
- The launched process runs in its own session or process group. If it is still running after a short timeout, it became a new browser, and Kiro Crew kills the whole group and fails the op.
- After the handoff, the relay's upstream connection must still be open (`on_upstream_closed`), and the peer pid and its start time must be unchanged.

One race is left, and the agent can trigger it on purpose by killing the browser or deleting the `Singleton*` files in the user data dir. If the connected browser exits between the peer check and the handoff, the launched process becomes a full Chrome on the person's profile until the timeout kills it. Remote debugging is a saved setting (Current behavior 3), so that browser can open its own debugging port and rewrite `DevToolsActivePort` while it lives. The window is the timeout, so the timeout should be as short as the spike's measured handoff allows. A window may show briefly. The op fails, because the relay's connection closed. The agent could start that same Chrome itself without Kiro Crew.

### Later tabs in the same chat (requirement 3: nothing reachable from the opener)

Kiro Crew never opens an agent tab with `window.open`.

1. Call `open_agent_tab` with the proven `browserContextId`. It already sends `newWindow: true, background: true`. Chrome accepts the id only while that profile is the last-used one. Otherwise the create fails and opens nothing.
2. If that create fails, fall back to the launch above.

This order also applies to a chat's first tab once the relay holds a proven id.

A tab made by `createTarget` has no opener, so no page can reach it through `window.opener` or a `window.open` return value. Before a tab Kiro Crew opens with `createTarget` is bound, it must have no `openerId` and its `browserContextId` must equal the chat's.

A popup that a page in an agent tab opens itself is in the ledger today (Current behavior 6), and it stays there with a profile chosen. This RFC reads requirement 3 as covering the tabs Kiro Crew opens. A maintainer should confirm that reading (open question 6). A popup is the page's own. Its opener can reach it whether or not the relay records it, as it can today with "Last used", so choosing a profile changes nothing there. Not recording it would stop the agent finishing a sign-in window, which is why #38219 added this path, and would leave the popup open after session end.

With a profile chosen, the code PR changes `_observe_popup` to read the popup's `browserContextId` and compare it with the one recorded for its opener's chat. It records the popup only when both are present and equal, so a recorded popup is in the chosen profile even if Chrome opens a popup outside its opener's context. Any other popup is left alone like the person's own: the agent can't drive it and session end doesn't close it. Chrome is expected to open a page's `window.open` in its opener's context. `_observe_popup` already assumes this for per-chat isolation contexts (its comment says so), and the spike checks it for regular profiles. If the spike fails, popups go unrecorded there, and no tab is bound in the wrong profile.

## Backward compatibility

The default is "Last used", which is today's path with no launch. A config with no `browser` profile key reads as "Last used". Where the option is unavailable (see "Where the option is offered", `per_session` included), a stored profile is kept, reads as "Last used", and Settings says why.

## Security considerations

- The gateway gains one capability: running the person's Chrome binary. The design sections above are the limits on it, one per requirement from #24085.
- `DevToolsActivePort`, `Local State`, the profile folders, the nonce, the peer's argv and environment, and every CDP reply are reachable or forgeable by the agent. None of them is trusted on its own. What is trusted comes from the OS: the peer pid of the relay's connection, that pid's image inode and start time, and the descriptor Kiro Crew runs from.
- No check here stops an agent-started genuine Chrome on the person's user data dir. That agent already has the profiles without Kiro Crew. The design's guarantee is narrower: Kiro Crew never runs a program the agent planted, and never binds a tab outside the chosen profile of the browser it is connected to.
- A tab is bound only when it arrives on the relay's own connection and either its Profile Path matches the chosen folder's real path, or Kiro Crew opened it with `createTarget`, it has no `openerId`, and its `browserContextId` equals the id proven earlier on the same connection for the same folder. A popup is recorded only when its opener is ledgered and its own `browserContextId` equals that proven id.
- A launch that didn't hand off is killed with its whole process group.
- The agent still can't choose the profile. Only Settings can, so the person decides which logins the agent gets.
- The live browser's rule stays: the agent acts only on tabs in the relay's ledger.

## Alternatives considered

- Reuse discovery's executable: it can come from `PATH` or a home folder (see Current behavior 1).
- Trust `SystemInfo.getProcessInfo` for the browser's pid: the peer answers it, and the peer may be fake.
- Tie the browser to `<user data dir>/SingletonLock`: the lock is a symlink in an agent-writable folder, so the agent can make it name any pid.
- Pass another regular profile's `browserContextId` to `createTarget`: Chrome rejects it.
- `Target.createBrowserContext`: off-the-record, so no logins.
- A bare `createTarget` and then close it if the profile is wrong: shows a tab in the wrong profile first.
- A second Chrome per profile: it can't share the running Chrome's user data dir, so no logins.
- `window.open` with `noopener` from an isolated world, run with `Runtime.evaluate` and `userGesture: true`, for later tabs. `userGesture` gives the whole frame user activation, not only the isolated world. The page's own script could then open a popup and keep a reference to it, or use up the activation so Kiro Crew's call fails.
- Trust the first nonce tab's `browserContextId` as the profile's id without the Profile Path check: that is circular, since a tab in the wrong profile would set its own expected value.

## Open questions

1. macOS: how is the binary trusted? `/Applications` is `root:admin` with mode `775`, so an admin account can rename `Google Chrome.app` and put another bundle in its place, and a drag-installed bundle is often owned by the installing user. The not-writable rule fails on most Macs, and macOS has no `/proc/<pid>/exe` to run from, so the check and the launch are two steps on one path. One candidate: verify the bundle with `/usr/bin/codesign --verify --strict -R='anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"'`, which pins Google's team id, and add a Seatbelt write deny on the bundle path. That deny only covers sandboxed agents, it must cover the bundle's own rename as well as writes inside it, and a genuine Google-signed bundle the agent placed would still pass. The other choice is to leave the option unavailable on macOS. A maintainer chose to leave the option unavailable on macOS ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)).
2. Windows: what ties the connected browser to the process singleton for the user data dir? `windows_process_image_path` now reads a pid's image there (Current behavior 8). `process_argv` reads argv there by the C runtime's rules, so `--user-data-dir="C:\A B"` comes back as one token (Current behavior 8). That argv is still only the string the process was started with, which its starter chose, so the question is what ties it to the process singleton that owns the dir. If nothing reliable exists, the option stays unavailable on Windows. A maintainer decided the option stays unavailable on Windows ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)).
3. Windows: is a file and folder ACL check enough for the binary, or should the code PR also verify the Authenticode signer? A maintainer decided the option stays unavailable on Windows, so neither check is needed ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)).
4. Edge: should a later version cover it, with Edge's install paths? A maintainer decided Edge is out of scope ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)).
5. Is the residual risk acceptable? On Linux the peer lookup reads `/proc` for the exact connection the relay holds, so the agent can't forge which pid owns it, and a fake server or proxy fails the image check. It is unproven that the DevTools socket's far end is Chrome's browser process on every supported Chrome, which the spike tests. Even if it is, nothing ties the peer to the person's own browser or proves its code unmodified: an agent-started genuine Chrome on the same dir, with injected code, passes. Kiro Crew's own launch doesn't add such code: on Linux its environment is an allowlist that never passes `LD_*` or `CHROME_*`, and its argv is the fixed list in this design. A process that starts Chrome as its own child can also attach to it with ptrace, where the kernel's ptrace scope allows it, or pass extra command-line flags such as `--load-extension`, so the checks in this design can't tell a modified genuine Chrome from an unmodified one. The argument above is that such an agent gains nothing from the launch. That holds only where the agent can read and write the person's user data dir and start Chrome. The macOS Seatbelt profile is `(allow default)` (`_SEATBELT_PROFILE`), so it allows both unless the dir is in a masked or read-only tree. Whether the Linux namespace sandbox does is unconfirmed. On macOS, whether Chrome's hardened runtime ignores `DYLD_INSERT_LIBRARIES` is unverified, and how the binary is trusted there is open question 1. macOS (`lsof`) and Windows (owner-PID table) would need their own review. A maintainer accepted the residual risk, and the option ships on Linux only ([decision](https://github.com/kirodotdev/KiroCrew/pull/35116#issuecomment-8236487949)).
6. Does requirement 3 also cover a popup a page opens itself? The decision on #24085 predates #38219, and it also says the agent acts only on tabs it created. If it does, leaving popups out of the ledger doesn't satisfy it: such a popup stays open after session end and is still reachable from its opener. Sign-in windows would also stop working while a profile is chosen, so the code design would need a separate way to prevent or close those popups.
7. Precedence with `browser.isolation: per_session`: this RFC proposes that per-chat isolation wins and the profile option is unavailable. The other choice is that a chosen profile turns per-chat isolation off. A maintainer should pick.
8. A nonce tab that arrives after the watch has timed out, with or without a cancel, has no owner. Should the code PR close it, as `_close_late_tab` closes a tab whose create answered too late, or leave it open like a tab the person opened?

## Spike items for the code PR

As the decision on #24085 asked, the code PR updates `docs/system-specs/modules/browser.md` in the same diff and carries the macOS and Windows spike results. For each platform it enables, it also carries the results below:

- `get_tcp_peer_pid`, called with the endpoints swapped, on the relay's upstream connection returns the Chrome browser process's pid, and that pid's argv shows the expected `--user-data-dir` (or none for the default dir).
- Running from an `O_PATH` descriptor of `/proc/<pid>/exe` with `execveat` hands off to the running browser like a normal launch.
- A Chrome started later on the same user data dir with remote debugging turned on opens a port and rewrites `DevToolsActivePort`.
- A tab in a profile that isn't the last-used one shows up in `Target.targetCreated` on the existing connection, and the relay can attach to it and drive it (Page, Runtime, Input, screencast). The issue thread notes that tabs in different profiles report different `browserContextId` values, but nobody has driven one through the relay yet.
- `Target.createTarget` still rejects another loaded regular profile's `browserContextId` on current Chrome. If it doesn't, that path replaces the launch.
- Confirm that `--new-window about:blank#<nonce>`, handed to a running browser, opens the URL as given in a new window of the chosen profile.
- The launched process exits after the handoff, how long it takes, and that it works with exactly the allowlisted environment.
- `chrome://version` can be loaded and its Profile Path read over a relay-owned session.
- `Target.createTarget` with `newWindow: true`, `background: true` and a regular profile's `browserContextId` succeeds while that profile is the last-used one, and fails and opens nothing otherwise.
- Whether a regular profile's `browserContextId` changes when its last window closes and reopens in the same Chrome process. If it changes, a create with the old id fails and opens nothing.
- `Browser.getWindowForTarget` on the relay's connection returns a window id for a tab in a profile that isn't the last-used one, and two tabs in one window report the same id.
- What `Browser.getWindowForTarget` answers for a page target that has no browser window, and whether that answer differs from any other failed read. If it doesn't, no target is skipped and every failed read fails the op.
- How the code PR reads the `openerId` and `browserContextId` of a tab the proven-id create opened, since `_name_agent_tab` reads only `targetId` from the create's reply (for example `Target.getTargetInfo` on the relay's own connection).
- `targetCreated` for the nonce tab carries the URL, or only `targetInfoChanged` does.
- A popup an agent tab opens (`window.open` and `target=_blank`) in a profile that isn't the last-used one reports a `browserContextId` equal to its opener's, and whether `targetCreated` carries it or only `targetInfoChanged` does.

## Test plan

Unit tests for:

- the folder checks, including a name outside `Default` and `Profile <n>`, and a symlinked folder;
- the peer check refusing an unresolvable peer, a peer whose image fails the binary rules, a peer on another user data dir, and a peer whose pid or start time changed before the launch;
- each rejected binary path kind and an accepted one;
- the argv list and the environment allowlist;
- matching and recording the nonce target, and ignoring one that arrives anywhere but the relay's connection;
- the Profile Path check rejecting a wrong profile, compared on real paths;
- killing the process group of a launch that didn't hand off;
- the fallback order for later tabs;
- a tab Kiro Crew opens with `createTarget` that has an `openerId` or a different context never being bound;
- with a profile chosen, a popup from a ledgered tab being recorded only when its `browserContextId` equals the chat's, and never when the field is missing;
- the proven id reused by a second chat on one connection, and dropped on a new connection and on a change of the profile setting;
- a nonce tab that shares a window with another tab being closed and never bound;
- a chat ending with a profile chosen sending no `Target.disposeBrowserContext` for the proven id;
- a nonce tab that reports no window, or whose window can't be read, being closed;
- if the spike finds a distinct no-window answer, another page target with that answer not failing the op, and otherwise every failed read of another page target closing the nonce tab and failing the op;
- an error or a timeout on another page target's window read closing the nonce tab and failing the op;
- a cancel before the nonce tab is matched still killing a launch that didn't hand off and closing the tab if it arrives before the watch times out, and a cancel during the checks leaving a tab that closes with the chat's window;
- an `on_open` that answers `False` on the launch path closing the tab and failing the op;
- a tab the proven-id create opens getting `tag` and `on_open` before its checks, and being closed with the op failing and no launch when a check fails or its fields can't be read;
- "Last used" keeping today's path, and the option reading as unavailable on Edge, macOS and Windows, and under `per_session`.

The relay tests' fake browser needs `browserContextId`, `openerId` and a window id on its targets, and an answer to `Browser.getWindowForTarget`, including the answer for a target with no window. By hand on Linux with two profiles.
