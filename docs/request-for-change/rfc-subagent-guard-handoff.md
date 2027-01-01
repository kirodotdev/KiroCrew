---
title: Guards on a delegated start -- tell the person, or ask first, when the backend does not run an agent's own guards
summary: "Accepted 2026-12-08 by maintainer bolichen97 in [his review of #47740](https://github.com/kirodotdev/KiroCrew/pull/47740#pullrequestreview-6232985142). Built in [#53238](https://github.com/kirodotdev/KiroCrew/pull/53238), which takes effect when it merges and replaces #46706 with the same change; read as #46706 sat on main `d266aa2328d8`. Tracks [#45684](https://github.com/kirodotdev/KiroCrew/issues/45684). It covers an agent that starts as a sub-agent, a workflow step or a new chat on a backend that does not run its own guards (a `preToolUse` hook, `toolsSettings` limits). On a backend the person's settings chose, no prompt is added and one line says so once. Any other backend waits for a person on the sub-agent approval prompt. A start with nobody to ask is refused (`backend_guards_unapplied` in the security log). Not a security boundary. The run with real harness processes is recorded in #53238's description. The KAS hand-off itself is [#45686](https://github.com/kirodotdev/KiroCrew/pull/45686), outside this document."
status: accepted
author: buluoray, with kirocrew-worker
created: 2026-12-05
last-audited: 2026-12-08
audited-at: d266aa2328d8
doc-pr: 47740
implementation-prs: [53238]
tracking-issues: [45684]
supersedes: []
superseded-by: []
---

# RFC: Guards on a delegated start

- Status: accepted. Maintainer bolichen97 accepted it as written on 2026-12-08, in
  [his review of #47740](https://github.com/kirodotdev/KiroCrew/pull/47740#pullrequestreview-6232985142).
  [#53238](https://github.com/kirodotdev/KiroCrew/pull/53238) builds all of it and
  takes effect when it merges. It replaces #46706 with the same change. The run with
  real Claude Code and Codex harness processes is recorded in #53238's description
  (section 6).
- Tracking issue: [#45684](https://github.com/kirodotdev/KiroCrew/issues/45684).
  The hand-off inside KAS that the issue reports is a separate change,
  [#45686](https://github.com/kirodotdev/KiroCrew/pull/45686), and is not part of
  this design.
- Code read in #46706 as it sat on main `d266aa2328d8`; #53238 carries the same
  change. Unless another file is
  named, a symbol below is in `src/kiro_crew/subagent_backend_guards.py`. Code is
  cited by file and symbol name. Main was `4a7e0c83a1` when this was first written.
  Where this document and the code differ, the code wins and this document is the bug.

Words used here. A **guard** is something an agent's own file sets to hold the agent
back: a `preToolUse` hook, or a limit on shell commands, file paths or web addresses.
A **backend** is the agent harness a session runs on (KAS, Kiro CLI, Claude Code,
Codex and others). A **delegated start** is a start a tool makes for a person: a
sub-agent run, a workflow agent step, or a new chat an agent creates.

## 1. Summary

A person puts a guard on an agent because they rely on it. Backends differ in which
guards they run. Today a delegated start says nothing about that, and one that cannot
go ahead gives no reason.

With this change, before an agent starts on a backend that does not run one of its
guards, the person is told or asked first, or the start is refused with the reason.
Which of these depends on who chose the backend. On a backend the person's own
settings chose, no new prompt is added and one line says so once. On any other
backend the start waits for a person to approve. Where nobody can be asked, the
start is refused with the reason and the next step.

This is about what a person expects to see. It is not a security boundary: the
sandbox and the deny rules are unchanged, and no approval is weakened. The sub-agent
approval is only made stricter for these prompts (section 5.5).

## 2. Motivation

### Current state

- Which guards a backend runs is a property of the backend. An agent file's
  `preToolUse` hooks run on Kiro CLI, which reads the file itself, and on the
  backends where Kiro Crew's turn loop fires them
  (`ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS`,
  in `src/kiro_crew/agent_sdk/backends_routing.py` on main: KAS, `goose`,
  `opencode`, `strands`). They do not run on any other backend. Which `toolsSettings`
  limits reach which backend differs again.
  `src/kiro_crew/docs/agent-spec-fields.md` has the table.
- A chat a person opens gets notice rows at its start for the hooks and the
  `toolsSettings` its backend does not run
  (`src/kiro_crew/dashboard/chat_turn/turn_spec_hooks.py`).
- A caller can name the backend of a sub-agent run
  ([rfc-subagent-backend-selection.md](rfc-subagent-backend-selection.md)), of a
  workflow step, and of a new chat (`session_create`, `work_dispatch`). So an agent
  can start on a backend the person never picked.
- Nothing on main judges a delegated start by the guards it would run without:
  `git grep backend_guards -- src` is empty at `4a7e0c83a1`.

### Problems

1. A delegated start is not a chat the person is reading. An agent with a hook can
   start as a sub-agent on a backend that does not run the hook, and the person who
   asked for the work is not told.
2. The person did not always choose that backend. A tool call can name it.
3. A hand-off that stops gives no reason and no next step
   ([#45684](https://github.com/kirodotdev/KiroCrew/issues/45684)), which sends the
   person to the logs.

## 3. Goals

- Before an agent starts as a sub-agent, a workflow step or a new chat on a backend
  that does not run that agent's own guards, the person is told or asked first, or
  the start is refused with the reason.
- A start that is refused names the guards and the next step.
- An agent whose file sets no guard sees no change.

## 4. Non-goals

- Making a backend run guards it does not run.
- Changing the hand-off refusal inside KAS that #45684 describes. That is #45686.
- An approval prompt for a workflow agent step or for a new chat. Both are refused
  with the next step.
- Sub-agents that the KAS engine starts inside its own turn.
- A new setting, or a standing "always allow" for an agent and a backend.
- A security boundary. See section 8.

## 5. Design

### 5.1 What counts as a guard

An enabled `preToolUse` hook that the agent file itself declares
(`declares_pre_tool_use_hook` in
`src/kiro_crew/agent_materialization/kiro_hooks.py`), and a `toolsSettings`
limit. A key that only grants is not a limit, and neither is a key set to `false`,
`[]` or `{}`. The full list is in `docs/system-specs/modules/subagent.md` as #53238
writes it. Hooks on other events, and a narrowed `tools` or `mcpServers` list, are
not counted.

One function reads what a start would lose: `start_guards`. It names the agent
the start runs and reads that agent's file through the reader the session itself
uses. A file that exists and cannot be read counts as a loss, so the person is asked
more often, never less.

### 5.2 Which backend the person's settings chose

A backend counts as chosen by the person's settings when it is one of these
(`_configured_for`, `configured_backends`):

- the configured default backend;
- the member route;
- a bot's own harness setting;
- KAS, for a bot that has no harness setting of its own and that Kiro Crew runs on
  KAS because of what the bot's worker needs.

Naming a backend on a call does not put it on this list. A named backend that is
already on the list counts as chosen. The backend a tool created a chat on is not on
the list either.

### 5.3 What the person sees

| The start runs on | What the person sees |
|---|---|
| a backend their settings chose | No new prompt: the start goes through the ordinary sub-agent approval exactly as on main. One notice line names the guards that do not run there and, when one can be worked out, an installed agent harness that runs them and where to switch. |
| any other backend, and a person can be asked | The existing sub-agent approval prompt, opening with the sentence below. Approve or reject only. A prompt left unanswered until it closes ends like any other unanswered prompt: the agent does not start. |
| any other backend, and nobody can be asked (for example a cron or a channel turn with no approver to reach) | The start is refused. The message names the guards and says to start the agent on a backend that runs them. |
| any other backend, for a workflow agent step or a new chat | Refused too: these two have no approval prompt. For a new chat the message says to leave `backend` out, or to start the agent with `spawn_run` from a chat where a person can approve. |
| any backend, an agent whose file sets no guard | Nothing new. |

How a refusal is reported differs by path. A refused sub-agent run returns the
sentence to the calling agent and records the reason `backend_guards_unapplied`
(`REFUSED_REASON`) in the security log. A refused new chat returns the sentence
with that same value as its error code, and logs it (`judge_create_backend` in
`src/kiro_crew/dashboard/session_control_parts/session_create_guards.py`). A
refused workflow step fails with the sentence (`judge_step_session`).

### 5.4 The wording

The sentence makes the guard its subject, and names a `preToolUse` hook by what it
does (`guard_sentence`):

> code-reviewer's check before each tool call doesn't run on OpenAI Codex.

A second sentence names one installed agent harness that runs the guard:

> The check runs on Kiro Agent.

The name is worked out when the line is written, from the harnesses this install can
start: the install's default harness when it runs the guard, else Kiro Agent, else
the first by its label in the picker (`harness_that_runs`). When the hook is the
only lost guard and no installed harness runs it, the line says "No installed agent
harness runs it." In every other case where no harness can be worked out, the line
names none. For a lost limit only Kiro CLI is checked.

On the approval prompt only, a last sentence says what approving does, at the
maintainer's request in review of #53238:

> Approving lets only this sub-agent run go ahead without the check; the next one asks again.

The one notice line also says where to switch, when it names a harness
(`guard_notice`). In a dashboard chat it ends with a link, "Open Agent
Harness", that opens Settings on the Agent Harness tab. Where no link can be drawn it
ends "Switch in Settings > Agent Harness.", and for a bot with a harness of its own,
"Switch in the bot's Profile > Agent harness."

The backend writes the sentence in English. Only the link's label is in the locale
files.

### 5.5 Where the sentence shows, and who can answer

The prompt reuses the surfaces a sub-agent approval already has. The dashboard shows
the sentence once in each place a person can decide: under the task on the approval
bar, on the Subagents panel, in the command center and in the notification body. The
label, heading or title there still names the task. The channel prompts put the
sentence first in the prompt text.

Only a person's own approve or reject answers this prompt
(`admission_holds`, `host_answer`). In the dashboard an automatic approval
mode and a Trust change leave it waiting, and the card above the message box offers
no "Approve all" while one is pending. On Telegram and Slack the prompt offers
approve or reject only; a Trust answer that reaches it anyway approves only that one
start and makes no standing grant. The reason: the question is whether this person
accepts this agent running without this guard, and a standing answer given for other
prompts did not consider it.

The one notice line of section 5.3 goes into the chat the work came from when that
chat has a dashboard tab (`_line_place`). Otherwise a sub-agent run carries it on
its own result as `guard_note`: the completion event and the completion notification
start with it, `spawn_status` and `spawn_list` print it, a blocking
`spawn_sub_agents` batch returns it beside that member's result, `kirocrew spawn
list` prints it under the run's row, and `kirocrew spawn run` prints it to stderr so
a pipe still receives only the result. A workflow step's line goes to the workflow
run's log.

### 5.6 What is remembered

- An approval is recorded on the run as the agent, the backend and the guards it
  covered (`guard_consent` in the run's `state.json`; `record_consent`,
  `consent_covers`). A continuation and a retry of that run carry it. It covers
  a later start of that run on the same agent and backend that loses nothing else. It
  is not a standing grant for other runs.
- Each notice line said is recorded in `guard-lines.json` under the data home's
  sub-agents folder (`already_said`), so the same line is not repeated while
  its record lasts. The record is kept per agent, backend, set of guards and place:
  a note on a run's result does not stop a later row in a chat. It holds 512 entries
  (`_SAID_CAP`); the oldest drop out first, and a dropped line can be said again.

### 5.7 Where it is decided

The decision is made where the session is really obtained, not only where the call
arrives:

- a sub-agent run: at admission (`spawn_holds`, `admission_holds`), before
  the session is asked for (`check_start`), and again on the session that came
  back, before the first prompt (`check_started`);
- a workflow step: on the session it obtained, before its first prompt
  (`judge_step_session`). A refused step gives back its lease and its own
  session is closed; a session the step was given by name is kept
  (`_end_step_session`);
- a new chat: before anything is created (`judge_create_backend`);
- a run that moves to another backend after a failure moves only onto one that
  loses nothing or that the person's settings chose (`failover_members`).

A configuration, run registry or dashboard state that cannot be read never holds or
refuses a start that loses nothing. For a start that loses a guard, a configuration
that cannot be read gives no chosen backend, so the start is asked about or refused.
A chat of origin that cannot be worked out gives none for that chat; the run's own
configured default still counts.

## 6. Migration plan

One phase, built in #53238. Exit criteria:

- An agent with a `preToolUse` hook, started with `spawn_run` on a backend that does
  not run the hook and that the person's settings did not choose, does not start
  until a person approves, under every approval mode.
- The same start with nobody to ask is refused. The answer names the hook, and the
  security log carries `backend_guards_unapplied`.
- The same agent started on the configured default backend gets no prompt beyond the
  ordinary sub-agent approval, and the notice line is written once.
- A workflow agent step and `session_create` with `backend` are refused in that case
  with the next step.
- An agent whose file sets no guard starts exactly as on main on every path above.

One run with real Claude Code and Codex harness processes, main and the head of
#53238 side by side on one machine, checked the first three criteria. Neither
harness was signed in to a model account, so each run that started failed at its
first model call; every decision above is made before that call. The result is
recorded in #53238's description under Real-machine verification.

## 7. Backward compatibility

For an agent whose file sets a guard, a start on a backend that does not run it and
that the person's settings did not choose no longer goes ahead by itself.
`spawn_run`, `spawn_sub_agents` and `spawn_continue` wait for a person, or are
refused when nobody can be asked. A workflow agent step, and `session_create` /
`work_dispatch` with `backend`, are refused.

Starts on a backend the person's settings chose, and agents with no guard, behave as
before. No stored data, config key or file format changes shape: the two records in
section 5.6 are new and additive. A `git revert` of #53238 restores main's behaviour.

## 8. Security considerations

This change is not a security boundary and moves none. The sandbox, the deny rules
and the tool approvals are what hold an agent, and none of them is weakened. The
sub-agent approval is only made stricter for the prompts in section 5.5. A guard
that a backend does not run did not run there before this change either. What
changes is that a person learns of it, and decides where their own settings did not.

The checks serve the ordinary paths a person uses. The cases in section 10 are
accepted limits of that, and they are stated so nobody reads this design as a
guarantee that an agent can never start without one of its guards.

Two properties are kept on purpose:

- A prompt held for a guard is answered only by a person. No automatic approval mode
  and no bulk approve answers it.
- A reading that fails errs toward asking. An unreadable agent file counts as a
  loss, and an unreadable configuration gives no chosen backend.

## 9. Alternatives considered

- **Leave main as it is.** A delegated start on a backend the person did not pick
  keeps running without the guard and without a word. Those are problems 1 and 2.
- **Fix only the KAS hand-off (#45686).** It answers the reported case. It says
  nothing about the other backends, so it lands on its own and this design stays
  needed.
- **Always ask, on every backend.** A person who set their default backend already
  chose it. Asking on every run there trains people to approve without reading. One
  line, once, tells them without asking.
- **Only tell, never ask.** On a backend a tool call named, the person made no
  choice, and a line in a place they may not be reading is not a decision.
- **Judge once more where a session becomes usable**, for a fresh, a reused, a
  pooled and a shared session alike. This is the more complete design, since the
  agent that really runs is only known there. It changes how sessions are handed
  out and how a shared session is passed on, which is a larger change than the
  problem here needs. The limits in section 10 are the cost of not doing it now.
- **A setting, or a standing allow for an agent and a backend.** A new control to
  explain and maintain. A person who wants no prompt on a backend can make it their
  default (section 5.2), which gives the one line in place of the prompt.

## 10. Known limits

These are accepted in #53238 and are not fixed there.

| Limit | Detail |
|---|---|
| No prompt on two paths | A workflow agent step and a new chat are refused on a backend the person's settings did not choose, never asked about. |
| Engine-side sub-agents | A sub-agent the KAS engine starts inside its own turn does not pass these checks. |
| A hook added in the middle of a turn | An agent file that gains a hook while a turn runs is read again at the next start, not before. |
| Switching the agent of an existing chat | A chat is judged when it is created. A person who then switches its agent is not asked again. |
| A start that names a bot | A start that names a bot, such as a workflow step, is judged by that name. When the bot's session runs another agent file in its place, that file's guards are not judged, so the person is not told or asked about them. |
| A record that names no template | A new chat whose inherited record names no template is judged as its slot's agent. |
| Other hooks, tool lists | Hooks on events other than `preToolUse`, and a narrowed `tools` or `mcpServers` list, are not counted as guards. |
| A hook Kiro Crew's conversion rejects | A declared, enabled `preToolUse` command still counts as a hook when the conversion would drop it (for its matcher or its length), so that agent is asked about more often than needed. |
| A queued run after a restart | A run waiting in the durable queue does not keep its approval. It is asked about again, or refused when nobody can be asked. |
| Run views with no chat row | When the line rides on a run's result, the Subagents panel, the command center and the run detail show the run and not the line. The run status and run list answers carry it. |
| Channel and cron chats | The parent agent receives the line with the run's completion. The person reads that agent's reply, which may leave the line out, and a cron that reports nothing sends no notification. |
| A run read back after a restart | `guard_note` lives on the running record and is not written to the run's `state.json`, so a run read back from disk has no line. |
| Failover | A hop reads a bot's own worker as its stock file, so a run can move onto a backend where that worker's start is then refused. |
| The harness named | One only. For a lost limit only Kiro CLI is checked. |
| A bot's own harness | The line names the place in words; no link opens that control. |
| English only | The backend writes the sentence. |

## 11. Open questions

1. The real-harness run in section 6 had no model account signed in, so no tool call
   was made. If a signed-in Claude Code or Codex process behaves differently, this
   document and #53238 change together.
2. Should the final check where a session becomes usable (section 9) be built
   later? It would cover the rows "Switching the agent of an existing chat" and "A
   start that names a bot" of section 10. No issue is open for it yet.
3. Should the sentence be translated? The backend writes it in English today, so
   a translation needs that text to reach the locale files.
