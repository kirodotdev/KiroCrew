---
title: Session terminal — the agent and the person share the chat's side panel terminal
status: draft
author: rinbn, with kirocrew
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 3fc5f661f5
doc-pr: null
implementation-prs: []
tracking-issues: [50293, 19935]
supersedes: []
superseded-by: []
---

# RFC: Session terminal — the agent and the person share the chat's side panel terminal

- Status: `draft`. Acceptance is requested from a maintainer; the status flips to `accepted` when one records it on this line with the date. Nothing is built, and this document changes no code.
- Tracking issues: [#50293](https://github.com/kirodotdev/KiroCrew/issues/50293) (Run in terminal opens in the chat's side panel) and [#19935](https://github.com/kirodotdev/KiroCrew/issues/19935) (a live terminal in the right pane for an agent's command).
- Code references were read on main at `3fc5f661f5` (2026-12-23). They cite symbols, not line numbers. Backend paths are under `src/kiro_crew/` and frontend paths under `website/src/`.
- This document lands first for three reasons from `CONTRIBUTING.md`: it changes where an action people already use opens its shell, it adds agent tools, and it puts a sandboxed shell behind the terminal routes, which are unsandboxed today.

## Summary

A session terminal is the terminal in a chat's side panel, used by both the person and the agent of that chat. This RFC proposes three changes:

1. **Run in terminal** can open its tab in the chat's side panel instead of the app-wide dock, behind a setting that keeps the dock as the default.
2. The agent can start a long command in a terminal tab of its own chat. The shell runs in the same sandbox tier as the agent's shell tool. The person watches the output live, and the agent reads it on request.
3. When that command ends, the same chat wakes, and the person can type into the tab or press Ctrl+C while it runs.

The agent's tab is recorded as a background task, so the job list, the wake limit, and the busy-chat rule of [rfc-crew-background-jobs.md](rfc-crew-background-jobs.md) apply to it unchanged.

## User experience

One scenario, start to finish. The person works in a chat on the Claude Code backend and asks for a build that takes three minutes.

**Step 1. The agent starts the build in the chat's terminal and ends its turn.**

```
You:    Build it. If it passes, open the PR.

Agent:  The build takes a few minutes, so I started it in this chat's terminal.
        [ terminal · make release · running ]      <- click opens the side panel
```

The chat is idle. The person can send another message.

**Step 2. The person opens the side panel and watches the build.**

```
+--[ agent: make release ]--[ zsh ]-------------------------+
| Started by the agent · same sandbox as its shell tool     |
| $ make release                                            |
| [cc] compiling 412 files ...                              |
| [test] running test_workflow_step ...                     |
+-----------------------------------------------------------+
```

The first tab is the agent's and carries a marker in its title. The second is the person's own shell.

**Step 3. The person switches to another chat and comes back.** The agent's tab belongs to this chat only. It is still there, and the output continued while the person was away.

**Step 4. The build ends, and the agent continues without a message from the person.**

```
Agent:  The build passed (exit 0, 3 min 12 s). The commit is ready.
        The push needs your credentials:

        +--------------------------------------------------+
        | git push origin feature-x      [Run in terminal] |
        +--------------------------------------------------+
```

**Step 5. The person clicks Run in terminal.** The confirmation appears as today. The command runs in the person's own tab in this chat's side panel, and its output reaches the agent on the next turn.

| Step | Today on main | With this RFC |
|---|---|---|
| 1 | The build runs inside the agent's shell tool. The chat shows a tool call and stays busy, or the backend moves the command to the background. | The build runs in a terminal tab of the chat. The turn ends. |
| 2 | On Claude Code and Codex the person cannot see the output of a background command. | The person watches the output live in the side panel. |
| 3 | Not applicable. | The tab stays with its chat and keeps running. |
| 4 | Only a KAS job or a Claude Code background shell wakes the chat. | The end of the command wakes the chat on every backend. |
| 5 | The tab opens in the app-wide dock, which every chat shares. | With the setting on, the tab opens in this chat's side panel. |

## Motivation

### Current state on main

1. **Two terminal views share one backend.** The dock (`useBottomTerminal` in `hooks/useBottomTerminal.ts`) holds one tab list for the whole app. The side panel (`usePanelTabs` in `hooks/usePanelTabs.ts`) holds one tab list per chat slot. Both attach to the same PTY sessions through `api_terminal_ws` in `dashboard/handlers/terminal.py`.
2. **Run in terminal always opens a dock tab.** `useRunInTerminalBridge` calls `addDockTerminal`. Its comment gives the reason: the dock persists across routes, "unlike chat-scoped terminal tabs", so the running shell survives navigation. A person with long commands in several chats finds them all in one shared list.
3. **A side panel shell survives the same four cases as a dock shell.** The WebSocket lives at module scope (`conns` in `utils/terminalRegistry.ts`), and the xterm lives in `termCache` in `components/CliPanel.tsx`. Both are keyed by session id and sit outside either tab store. A chat switch, a route change, and a closed panel unmount `CliPanel` and leave the socket and the PTY in place. After a reload, both views restore their tabs through the same check against `GET /api/terminal/sessions` (`createTerminalHydrateRuling` in `utils/terminalHydrateRuling.ts`). This answers the open question on [#50293](https://github.com/kirodotdev/KiroCrew/issues/50293).
4. **The output of Run in terminal already reaches the agent.** [#56842](https://github.com/kirodotdev/KiroCrew/pull/56842) added `dashboard/terminal_run_output.py`. It keeps the last 200 lines or 16 KB (`MAX_LINES`, `MAX_CHARS`), reports a command as still running after 120 s (`WAIT_SECONDS`), and hands the result to the chat's next turn. It starts no turn, and `_watchable` accepts only a tab the person started for that chat.
5. **The dashboard terminal is unsandboxed on purpose.** `api_terminal_ws` spawns `[shell, "-l"]` with the person's environment (`_pty_child_env` in `dashboard/handlers/terminal_shell.py`). The code comment calls it the person's own interactive terminal.
6. **The agent's shell tool has no terminal.** On Claude Code, the harness spawns each command as its own `zsh -c` child, without a PTY, inside the runtime's sandbox tier. The gateway holds no sandboxed PTY: the only `openpty` call in `src/kiro_crew` is the one in `api_terminal_ws`.
7. **Background tasks are recorded for every backend, and exposed unevenly.** `agent_sdk/background_tasks.py` keeps one `BackgroundTask` per task. On KAS the record supports cancel and read output. On Claude Code the record comes from `task_started` and `task_notification` (`acp/raw_sdk_tasks.py`) and supports neither. On Codex there are no rows. [rfc-crew-background-jobs.md](rfc-crew-background-jobs.md) lists "Interactive jobs (stdin, TTY), streaming output into the chat while the job runs" under Non-goals.
8. **Terminal sessions have one global cap.** `_MAX_SESSIONS` is 12 (`dashboard/handlers/terminal_session.py`). At the cap, `_shell_to_evict` ends the shell that has been detached longest, and the sweep ends any shell detached for more than 12 hours (`_ORPHAN_TIMEOUT_S` in `dashboard/handlers/terminal_lifecycle.py`).

### The decisions this records

1. Run in terminal may open in the chat's side panel. This changes where an existing action opens its shell.
2. The gateway may run a command for the agent in a PTY it owns, inside the agent's sandbox tier. This is a new trust boundary on the terminal routes.
3. A terminal tab may belong to the agent and be listed as a background task.

## Goals

1. A person finds a chat's commands in that chat's side panel.
2. A person sees the live output of a long command the agent started, on every backend.
3. The agent reads the progress of that command when it needs it, at the cost of one tool call.
4. The end of that command wakes the same chat.
5. A person can answer a prompt of that command or stop it from the tab.
6. The agent's tab grants the agent nothing its shell tool lacks.

## Non-goals

1. Replacing the agent's shell tool. Short commands stay there.
2. Feeding terminal output into the model's context as it arrives. The agent reads on request, on its next turn, or when woken.
3. Agent access to the person's own terminal tabs.
4. Agent input into a running command. The agent starts, reads, and stops.
5. Remote Session Environment tabs and Windows ConPTY tabs in the first version.
6. Implementing ACP client terminals (`terminal/create`).
7. Changing which browser owns a PTY. That is [rfc-terminal-session-ownership.md](rfc-terminal-session-ownership.md).

## Design

### 1. Run in terminal opens in the chat's side panel

A new setting, `dashboard.terminal.run_in_chat_panel`, defaults to off. Off is today's behaviour.

With the setting on, the bridge adds the tab to the side panel store of the chat that owns the message, opens that chat's side panel on its terminal tab, and waits for the shell's `ready` frame before it types the command. Three details follow from how the side panel mounts:

1. A tab record creates no PTY. The PTY appears when `CliPanel` mounts and dials. The bridge therefore opens the panel, or dials the session directly, before it waits for `ready`.
2. After a reload, side panel terminal tabs are withheld until the restore check settles (`usePanelTerminalsPending`). The bridge waits for that check, as the dock path waits for `useTerminalHydratePending`.
3. On failure, the bridge removes the tab from the panel store. Today it removes it from the dock store.

The confirmation, the "Reuse the current terminal" setting, the output hand-off of #56842, and the session cap apply unchanged. The session already carries the chat slot (`_TerminalSession.chat_slot`), so `_watchable` accepts it.

### 2. The agent's terminal tab

**Tools.** `kirocrew-core` gains three tools, registered like every core tool (a descriptor under `mcp_tools/catalog/` and a handler in the domain's `HANDLERS`). All three resolve the calling chat with `require_strict_session_key`, so a call acts only on its own chat.

| Tool | What it does | What it returns |
|---|---|---|
| Start | Starts one command in a new terminal tab of the calling chat. | The task id, at once. It does not wait for the command. |
| Read | Reads the recent output of one of the chat's agent tabs. | A snapshot with the limits of `terminal_run_output` (200 lines, 16 KB, secrets scrubbed), whether the command is running, and the exit code once known. |
| Stop | Ends the command and its process tree. | The final state. |

The tool names are set in the implementing PR, together with their titles in `data/mcp_tool_titles.json`.

**Where the command runs.** The gateway opens a PTY and spawns the shell through `sandboxed_spawn_argv_async`. The tier is the calling runtime's tier, read with `confinement_mode(runtime)` in `mcp_gateway/runtime_confinement.py`. `wrap_argv` raises the tier to the governance floor again at spawn, so the tab is at least as confined as the agent. The environment is the scrubbed one that `sandboxed_spawn_argv` returns. The working directory is the chat's project directory. On a host with no sandbox backend, `wrap_argv` raises `SandboxUnavailableError`, and the start tool refuses.

**What the person sees.** The tab appears in the chat's side panel store with a marker in its title and one line above the output: who started it and that it runs in the agent's sandbox. The agent's message carries a chip that opens the tab. In the first version the tab is view-only for the person, with a Stop button.

**The record.** The gateway writes one `BackgroundTask` per agent tab (kind `shell`, with cancel and read output available). This is one more adapter under owner ruling 7 of Revision 2 in [rfc-crew-background-jobs.md](rfc-crew-background-jobs.md): one backend-neutral record, fed per backend. The job list, the cancel route, and the output route then cover the tab with no new UI.

**Limits.**

1. A session gains an owner field: person or agent. A person's tab is never evicted to make room for an agent tab.
2. An agent tab with a running command is exempt from `_shell_to_evict` and from the 12-hour sweep. Once its command ends, the normal rules apply.
3. Agent tabs have their own cap per chat, outside the 12 sessions people use. The number is an open question.
4. A chat with a running agent tab is busy, as owner ruling 5 states for jobs: Crew does not idle-expire, recycle, or close it.
5. Closing the chat ends its agent tabs.

### 3. Wake the same chat when the command ends

When the command of an agent tab exits, the gateway queues one entry for the owning chat with a new injected-row kind and starts a turn if the chat is idle. This is the path a finished sub-agent takes (`queue_append` and `_start_next_queued_turn` in `dashboard/chat_turn/queue_drain.py`). The entry carries the command, the exit code, the duration, and the output tail with the limits above.

The wake counts toward the limit of 10 wake turns per chat per hour in [rfc-crew-background-jobs.md](rfc-crew-background-jobs.md). A command the person started with Run in terminal keeps today's behaviour: its output reaches the next turn and starts none.

### 4. The person types into the agent's tab

The tab accepts the person's keystrokes, including Ctrl+C. Everything typed there runs inside the agent's sandbox tier, and the marker says so. On the `standard` tier `~/.ssh` and `~/.aws` are visible, so `git push` works there. On `strict` they are hidden, and the person uses their own tab.

The agent's Read tool returns what the tab shows, which includes what the person typed and its output.

## Migration plan

Each phase is one PR and ships on its own. Phases 0 and 1 are independent of each other.

**Phase 0 — probe (no product code).** A script spawns `sandboxed_spawn_argv([shim, shell, "-l"], tier)` on a PTY, for each of the four tiers, on Linux and macOS. It records:

1. `tty` output, `stty size` after a resize, and SIGWINCH delivery.
2. Ctrl+C, Ctrl+Z, and `sleep 100 & fg`.
3. The pid the gateway receives. On Linux the namespace launcher forks (`main` in `sandbox_launcher_program.py`), so that pid is the launcher's. `_session_title`, `_session_cwd`, and `_kill_session` all assume it is the shell's.
4. Whether closing the session removes the launcher, the shell, and its children.
5. Whether the controlling-terminal shim (`spawn_shim_argv` in `sandbox_rlimit.py`) belongs inside or outside the sandbox wrapper, and whether it runs under `strict`.

Exit criteria: the results are written into this document, with the chosen shim placement and the way the gateway learns the shell's pid. If a tier cannot hold an interactive shell, section 2 names the tiers where the start tool refuses.

**Phase 1 — Run in terminal in the side panel.** Section 1.

Exit criteria: with the setting on, a click opens the tab in the chat's side panel and runs the command; the shell keeps running across a chat switch, a route change, a closed panel, and a reload; the output reaches the chat's next turn; with the setting off, nothing changes.

**Phase 2 — the agent's tab, view-only.** Section 2.

Exit criteria: on Claude Code and on KAS, the start tool returns at once and a marked tab appears in the calling chat only; the shell's tier equals the runtime's; the read tool returns a snapshot while the command runs; the stop tool ends the process tree; the job list shows the tab; 12 open person tabs do not block an agent tab, and an agent tab with a running command is not evicted.

**Phase 3 — wake.** Section 3.

Exit criteria: the exit of the command starts one turn in an idle chat and queues behind a running turn; the eleventh wake in an hour waits; a Run in terminal command starts no turn.

**Phase 4 — the person's input.** Section 4.

Exit criteria: keystrokes and Ctrl+C reach the command; the marker is visible while the tab accepts input; the read tool returns the person's input and its output.

## Backward compatibility

Nothing is removed. With `dashboard.terminal.run_in_chat_panel` off, Run in terminal opens a dock tab as today. An agent that never calls the new tools behaves as today. Existing terminal sessions keep the 12-session cap and gain an owner of "person".

## Security considerations

1. **The agent's tab is no wider than its shell tool.** Same tier, read from the runtime, raised to the governance floor at spawn, with the scrubbed environment. The start tool refuses when no sandbox backend exists.
2. **The tools pass the tool gate.** `kirocrew-core` declares no `autoApprove`, so each call runs through `hooks.on_tool_call` (deny floor, sensitive paths, governance ceiling). Whether the command-text deny rules read the start tool's command argument is open question 2.
3. **The agent cannot reach the person's tabs.** The tools act on sessions whose owner is the agent and whose chat is the caller's. The person's tabs stay unsandboxed and unread, apart from the Run in terminal hand-off that exists today.
4. **Output is scrubbed before the model reads it**, with the same `scrub_text` pass `terminal_run_output` uses.
5. **A person's input in the agent's tab is visible to the agent.** The marker states it. A person who types a secret there has shown it to the agent, as with any text typed into the chat.
6. **The terminal switch still applies.** Turning `dashboard.terminal.enabled` off, or the `boot.allow_terminal` policy, ends agent tabs with every other shell, and the start tool refuses.

## Alternatives considered

1. **Show the backend's own job output in a tab, and run nothing in the gateway.** This keeps the gateway out of running commands. Claude Code reports only the start and the end of a background shell and exposes no output, and Codex reports nothing, so the tab is empty on both. No backend accepts the person's input.
2. **ACP client terminals.** The protocol has `terminal/create`, `terminal/output`, `terminal/wait_for_exit`, and `terminal/kill`, which match this design. Crew declares `"terminal": False` in `ACP_CLIENT_CAPABILITIES` (`acp/types.py`) and answers `terminal/create` with `-32601`. The Claude Code adapter (`claude-agent-acp` 0.113.0) does not call `terminal/create`, so declaring the capability changes nothing for that backend. An MCP tool reaches every backend that mounts `kirocrew-core`.
3. **Run the agent's command in the person's unsandboxed tab.** The agent would run commands with the person's credentials and no approval. The Run in terminal button already covers the case where the person approves one command.
4. **Keep everything in the dock.** One list for every chat is the problem #50293 reports.
5. **Attach to the harness's own shell process** ([#19935](https://github.com/kirodotdev/KiroCrew/issues/19935) as first written). On Claude Code the harness spawns its commands without a PTY, so there is no terminal to attach to.

## Open questions

1. Revision 2 of [rfc-crew-background-jobs.md](rfc-crew-background-jobs.md) records the owner's ruling that KAS chats use KAS's own jobs and that Crew does not run jobs itself first. Is a Crew-owned PTY acceptable as one more adapter under ruling 7, given that only a PTY the gateway owns can be shown live and typed into?
2. Should the command-text deny rules that apply to the shell tool also read the start tool's command argument? This RFC assumes yes.
3. Should KAS chats get the start tool, or only backends whose background commands expose no output (Claude Code, Codex)?
4. How many agent tabs may one chat hold? This RFC suggests 3.
5. After Phase 1 has been on main for a release, should `dashboard.terminal.run_in_chat_panel` default to on?
