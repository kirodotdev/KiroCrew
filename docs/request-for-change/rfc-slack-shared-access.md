---
title: Shared Slack access - the owner opts in to let named Slack users drive the Crew, under a trust level the owner sets
status: partial
author: kyleseaman
created: 2026-11-05
last-audited: 2026-11-20
audited-at: 4158830b79
doc-pr: 30760
implementation-prs: [30760]
tracking-issues: [22759, 30678]
supersedes: []
superseded-by: []
---

# RFC: Shared Slack access

Status: partial. The 2026-11-05 decision is implemented in [#30760](https://github.com/kirodotdev/KiroCrew/pull/30760) (`slack.shared_access`, built in `config/section_builders.py`). The 2026-11-20 amendment, "A shared user's own code channel" below, is built in [#40181](https://github.com/kirodotdev/KiroCrew/pull/40181) (merged 2026-11-23, `2a4799ee2d`): `_route_message` in `slack/events.py` admits a shared user in a code channel they opened and refuses them, with a private notice, in any other (`slack/code_channels/shared_refusal.py`, `opener_admitted`, `shared_message_dropped`). The gateway refuses the owner-data Crew tools to a session a shared user drives ([#30678](https://github.com/kirodotdev/KiroCrew/issues/30678), "The owner-only line" below); what still reaches the owner's data is listed there.

## Decision

On 2026-11-05 the repository owner (Kyle Seaman) decided that the Slack bot may be
shared with named Slack users, as a plain owner opt-in with no Shared Crew
dependency:

- `slack.shared_access.enabled` (default `false`) and `slack.shared_access.user_ids`
  (default `[]`). Off means Slack answers the owner alone, exactly as before.
- A shared user acts **as the owner**: the owner's files, Git and cloud credentials
  and connected tools, the owner's other conversations and saved memory, and what
  Kiro remembers. The settings page says so before the switch can be turned on,
  keeps saying it while it is on, and turning it on needs an explicit confirm.
- `slack.allowed_users` stays inert. Turning the switch on never admits a stale
  allowlist entry. (`!allowlist` and `/kirocrew @user`, which only refused, were
  removed later: issue #44121.)

## Why not Shared Crew

A Shared Crew collaborator was the first design. Shared Crew's containment is
resource limits only: every runtime runs as the gateway's OS account (see
[shared-crew](../system-specs/modules/shared-crew.md) §4 Containment,
`adversarial_escape_closed: false`), and per-person execution is not built
([rfc-per-person-execution](rfc-per-person-execution.md)). Routing a Slack
collaborator through it would promise a separation that does not exist. The owner
chose an honest, explicit grant instead. When per-person execution lands, this
grant can end, as described under R10 below.

## Relation to rfc-per-person-execution R10

[rfc-per-person-execution](rfc-per-person-execution.md) R10 says work for an
unlinked channel user never runs as the owner. Shared Slack access is a
deliberate, owner-made exception to R10 for one case only: a person the owner
names in `slack.shared_access.user_ids`, after Slack confirms them, with the
switch on. Their turns run as the owner, including a turn already running when
the person is removed or the switch goes off (only their next message is
stopped). Turning the switch on from the settings page shows the warning and
needs a confirm; a hand edit of `config.json` can also set it.

R10 still governs everyone else. Anyone not on the list is refused exactly as
before, and the switch is off by default. When per-person execution is built,
this exception can end: a listed person would run as their own linked account,
or, while unlinked, as the guest account or not at all (R10).

Until then, the gateway refuses the owner-data Crew tools to a session a shared
user drives ([#30678](https://github.com/kirodotdev/KiroCrew/issues/30678), "The
owner-only line" below).

## Who counts

An ID counts only once Slack confirms it with `users.info`: same workspace as the
bot (`auth.test`), a person (not a bot or app user), not deactivated, not the owner.
The dashboard refuses an ID that fails. An ID added with `kirocrew config` is
checked by the gateway before its first event counts. A confirmation is kept 10
minutes, a refusal 1 minute. The list and the switch are read on every event, so a
removal or switch-off stops the person's next message. A message already admitted
still meets every owner-only refusal below: the gateway keeps treating anyone it
admitted as a shared user that way until it restarts. That memory is in the process
only: after a restart, a removed person is refused because the list no longer names
them.

## The owner-only line (a judgment call)

Shared users drive work: DMs, mentions, threads, `!stop`, `!title`, `!compact`,
question cards, answers to the tool prompts **their own** turns post,
the review-mode draft of their own turn, and code channels **they opened**
(amended 2026-11-20, "A shared user's own code channel" below). These stay the
owner's:

| Control | Why |
|---|---|
| The switch and the list (dashboard, loopback, never an app token or internal caller) | Only the owner grants access |
| YOLO, approval-mode changes; answering (Trust included) another person's prompt, except Approve / Reject in a code channel the shared user opened (below) | Each widens what runs without the owner. Trust on a prompt their own turn posted is the shared user's (amended 2026-11-25, at the owner's request; narrowed 2026-11-26): on a native or transport card it trusts the presser's own turns in that thread and nothing else, the grant their `!trust` makes. The owner's turns, another shared user's turns and helper agents still ask, and no approval policy is written. In a thread that runs another session (a dashboard chat's or a cron's), where `!trust` is refused, the press approves the one tool. On a linked dashboard slot's card it is still that chat's per-session Trust, the grant the owner's click makes: the chat's session has no per-sender check |
| `!dashboard` and other dashboard links | A link is full dashboard access |
| `!trust` for anyone's turns but the sender's own | The owner's `!trust` puts the whole thread's session on Trust. A shared user's `!trust` (amended 2026-11-26, at the owner's request) covers only the turns that person sends in that thread, on the session that is running when they type it: not the owner's turns, not another shared user's, not sub-agents, and no approval-policy write. The owner's `!trust off` ends it |
| Every other `!` command (`!channel`, `!agent`, `!ta`, ...; not `!trust`, above), `/kirocrew`, except `!channel agent <Bot>\|off` on a channel whose agent is unset or was set by a shared user | Channel activation, agent overrides and settings. A shared user may put a channel on a Crew Bot or take it off (amended 2026-11-26, at the owner's request): only a Bot the owner made, never over an agent the owner set, not in a DM with the bot or a code channel, and no new Bot while a dashboard chat is linked to a thread there. New threads in that channel then run as that Bot for everyone, with its template's tools, workspace and memory; approvals do not change |
| A message starting with `/`; `!temporary` / `!incognito` | The agent harness's own commands (`/agent`, `/model`, `/tools trust-all`) and keeping a turn out of the owner's record |
| The Home tab, the `sessions` list, and the `spawn list` and `status` keywords | They list every session or subagent, or count the host's |
| `run` and natural-language cron keywords | Scheduling and task runs |
| Code channels the owner opened, including answering a card in one; in a code channel a shared user opened, Trust this channel, the approval-mode and agent pickers, the helper-agent Turn-on, the channel's slash commands and Archive | A code channel is a persistent session in the owner's repositories, and these controls change what it runs without the owner (amended 2026-11-20, below) |
| Every other button | Settings, sessions, resume, links and the allowlist |

The agent itself runs as the owner: a tool it runs in a shared user's turn is
governed by the same approvals the owner's turns are, at the `owner` trust level
(see "Trust level" below for `prompt`, the default, and `chat`), and the shared
user answers their own turn's prompts. The Crew tools the default agent runs without asking
would reach the owner's data for them, so the gateway refuses them to a session a
shared user drives
([#30678](https://github.com/kirodotdev/KiroCrew/issues/30678)):

| Refused while a shared user drives the session | What it would reach |
|---|---|
| `list_sessions`, `search_chat_history`, `get_chat_session` (the whole tools) | The owner's other conversations |
| `memory_recall`, `learn_add`, `learn_remove`, `learn_update`, `learn_list` | Saved memory and lessons; a lesson added there reaches the owner's later sessions |
| Every `artifact_*` tool and `deploy_artifact`, every `workflow_*` and `spawn_*` tool, `task_run`, every cron tool | Artifacts, runs and schedules; a schedule set up there could keep running as the owner after the person is removed |

A refused call gets one plain sentence the agent can relay, and the refusal is
written to the security event log. A session counts as driven by a shared user
from the moment their Slack text enters a turn there: it opens the turn, or, in a
thread linked to a dashboard chat, waits in that chat's queue, from where it can
be merged into the next turn. So in a linked thread a shared user's message queued
behind the owner's running turn marks the session at once, and the rest of that
running turn is refused these tools too (fail closed). A reply under a cron job's
post runs in that job's session, so a shared user's reply there marks it: when the
job's session is the same on every run, its later scheduled runs are refused these
tools until the owner's own message opens a turn there. It stops counting when the
owner's own words open a turn there: in a Slack thread or DM that runs its own
session, the owner's message opening its turn clears it (messages queued in Slack
never merge, each runs as its own turn and marks again if it is a shared user's);
in a linked thread, only an owner's message that opens the turn; in either, the
owner's press of an option or button the agent posted clears nothing, because its
text is the agent's label, not the owner's words (a shared user's press still
marks); in the dashboard, only the owner's own typed message opening a turn (a
regenerate, a recovery or card turn clears nothing). None of these clears while
any dashboard chat on the session has a message waiting in its queue, or a turn
of its own under way other than the one the owner's message opens, and in a
linked thread or the dashboard nothing clears while any other turn runs on the
session either, such as a scheduled run or a Slack turn on a dashboard
conversation whose chat is closed. A turn with nobody's text, such as the wake
turn of a monitor, nudge or wait the shared turn armed, keeps that state. So does
a restart: the marked sessions are kept in `routing/slack-shared-sessions.json`
under the data home, because a monitor, a nudge loop, a resumed turn or a saved
queue entry the shared turn left comes back on its own. If that file cannot be
read, every session counts as driven by a shared user until it can, and a session
marked meanwhile is added to it once it can be read again. Deleting the file resets the
marks only while it cannot be read, or with the gateway stopped: while it is
readable the gateway keeps the marks in memory, so they survive the deletion and
its next change writes them back. A write that fails (a full disk, a read-only
data home) keeps the mark in memory and is retried at the next check or change.
The gateway judges only the agent's own requests, by the session they name and the
session their verified session token names: the owner's dashboard is never
refused. The three conversation tools read the transcripts themselves, so they ask
the gateway first and read only when it confirms, or when no gateway answered at
all (the connection was refused) and the caller is the attended CLI's own session;
a refusal, a timeout, an error, any other answer, or a refused connection for any
other session stops the read. Everything else a shared user's turn uses is
unchanged: the session-control verbs and the work ledger of a code channel they
opened, question cards, tool prompts, `file_send`, and the shell and file tools.
In that code channel the conductor keeps its workers and loses only the tools
above, such as `list_sessions`, which the amendment never granted.

What still reaches the owner's data in a shared user's turn:

| Still reachable | Why |
|---|---|
| Shell and file tools, in any sandbox mode | They can still read what the sandbox leaves visible, such as the data home's transcripts and saved memory, and this refusal does not judge them. With the sandbox off they can also edit `config.json`, this list included (every sandbox mode keeps it read-only). Containing the shell is the sandbox's job, not this refusal's |
| The Knowledge Library: `local_knowledge_search`, `knowledge_list_sources`, `knowledge_dedup`, `knowledge_add_document` | The first two read the owner's knowledge store in the tool process, and `knowledge_dedup` can collapse duplicate documents in it there. With `knowledge.auto_add_documents` on, `knowledge_add_document` adds a document that the owner's later sessions retrieve. None of them is in the refused list |
| The context built for a session (`context.py`) | With `memory.inject_memory` and `memory.inject_lessons` on (the default), the session's opening context carries the owner's stored memory block (preferences, the memory activity index, recent-session snippets) and the learned-corrections and user-profile blocks; with `memory.inject_lessons_per_turn` set to `enforce`, each follow-up message adds matching lessons too. The gateway writes these into the prompt, so no tool call is refused |
| History consolidation of a thread a shared user wrote in | It can still add to saved memory |
| Helper agents the conductor creates in a code channel a shared user opened (only while the owner's `slack.code_channel_dispatch` is on) or in a Conductor thread a shared user writes in (only while the owner's `slack.thread_conductor` is on) | They run in sessions of their own, which only the conductor's text enters |
| `register_hook` | Its webhook later runs in a `hook:<id>` session of its own, which no shared user's text entered, so that run is not refused; only a webhook token the owner created can fire it |
| `read_slack_history` | It returns the owner's messages, with their text, in any channel the gateway tracks, not only the one the shared user wrote in; it is not in the refused list |
| `chat_folder_tree`, the other `chat_folder_*` tools and the `chat_tag_*` tools | `chat_folder_tree` lists the key and title of each of the owner's live sessions (incognito and temporary ones left out), and the others can reshape the owner's sidebar folders, file sessions in them and tag them; none is in the refused list |
| A Bot's `memory_list`, in that Bot's own chat joined to a Slack thread a shared user writes in | It lists that Bot's own facts, experiences and lessons; it is not in the refused list |
| The owner's own MCP servers, connections and app tools | They run as the owner in any turn; this refusal judges only the Crew tools in the table above |

`is_allowed_user` stays the owner check it is on main. A shared user is admitted
only where a site asks `is_shared_user` on purpose: message routing, their own tool
prompts and review drafts, question cards, Stop, `!title` / `!compact`, the queued
re-check, linked threads and, from the 2026-11-20 amendment, the code-channel
checks for a channel they opened. Every other reader of `is_allowed_user` refuses them by
default, including the Hooks page scripts (the operator's own commands, run for the
operator's DMs only), the agent's `send_message` to a Slack user, the Slack profile
read and the inert `!allowlist` prompt.

The warning says this in plain words (decided 2026-11-05, option A), and it stays
as it is: the shell and file tools above still reach the owner's files, so it is
still a true upper bound. The refusal
([#30678](https://github.com/kirodotdev/KiroCrew/issues/30678)) is made by the
gateway, not the approval ladder, because a tool the agent runs without asking
never reaches the ladder (`dashboard/shared_turn.py`; the mark lives in
`slack/turn_requester.py`). The owner can widen or narrow the refused table later.

## A shared user's own code channel (amended 2026-11-20)

**Decision.** On 2026-11-20 the repository owner, who wrote this RFC, decided
that a shared user may open code channels of their own and work in them, as part
of adding people through shared access. The 2026-11-05 table kept code channels
owner-only "for v1"; this amendment replaces that row. The code is
[#40181](https://github.com/kirodotdev/KiroCrew/pull/40181), merged 2026-11-23.
There is no new switch: with `slack.shared_access` on, it applies to every
confirmed shared user.

**Who may open one.** A confirmed shared user ("Who counts"), by the same paths
as the owner: a message that mentions the bot, or an unmentioned reply in a
channel thread the bot already answers. An ordinary DM that does not mention the
bot is answered in place, as the owner's is. Their request goes through the same
classifier, the same policy refusals and the same idempotent open as the owner's
([rfc-slack-code-channels](rfc-slack-code-channels.md) §3, Routing). The channel
records them as its opener (`opener` on the channel's route and binding). A code
channel Slack's own UI opens records no opener, so it is the owner's.

**Who is admitted.** A code channel a shared user opened admits two people: the
owner and its opener. Being a member of the channel admits nobody. In that channel
the opener has what the owner's thread rules already give a shared user, applied to
the channel: their messages, question cards, Slack's Stop (and the context bar's
Stop, which runs the same check) and `!stop`, and Approve / Reject on the tool
prompts the channel's session posts there and on the cards of the helper agents it
started. The channel is one session, so the opener answers every prompt that
session posts there, including one from a turn the owner started in the opener's
channel. Every other shared user is refused there, and a shared user is refused in
every code channel the owner opened, as before.

**What stays the owner's**, in the opener's channel too: Trust on any card and
**Trust this channel**, the approval-mode and agent pickers (and
`/kirocrew approval`), the helper-agent Turn-on, the `!` commands the table above
keeps the owner's, a message starting with `/` (the channel's slash commands and
the agent harness's own), `!temporary` / `!incognito`, and Archive. Each of these changes what the channel
runs without the owner, or keeps work out of the owner's record. The context bar's
Create PR, the Workers tab's per-helper Stop, the restart
notice's Stop and Resume, and Plan-canvas comments reaching the agent also stay
the owner's: this amendment does not widen them.

**Helper agents.** The opener's turns start helper agents only when the owner's
own **Let code channels start helper agents** switch
(`slack.code_channel_dispatch`) is on. The opener cannot turn it on, and the
owner-only, workspace and approval-mode limits on helper agents do not change.

**Checked at every act.** Admission is asked of the person at each message,
button press and card answer (`is_shared_user`), so removing someone from the list
or turning the switch off cuts them off at their next act, in their own channel
too. A helper agent's card asks again just before the answer is applied. Admission
is also tied to the channel the act happens in: a thread elsewhere that is linked,
or relinked, to the channel's session stays refused, and so does a helper agent's
own session. A relinked session never carries the opener's admission to another
channel.

**Fails closed.** A route or binding written before the `opener` field existed,
or with an empty one, reads as the owner's channel. An older gateway
ignores the field, so it keeps refusing shared users in every code channel.

**Refusals people can see.** A shared user a code channel refuses is told why, in
an ephemeral message only they see: on every press of a button on one of the bot's
messages, and for messages (in the channel or in a thread linked to its session)
at most once per person per channel every 10 minutes, because members post many
messages that are not meant for the bot. The notice says that only the owner or
the person who asked for the channel can work in it. Slack's own Stop control is
not one of the bot's buttons: a refused press of it is audited and stops nothing,
with no notice. In a code channel Slack's own UI opened, a shared user is told this
owner-only rule instead of the allowlist text, since the allowlist does nothing
for them. A shared user's `/` command in their own channel is refused privately
and never reaches the session. Each refusal still writes its audit row.

**Security trade-off.** A shared user already acts as the owner in threads: the
owner's shell and files, Git, `gh`, cloud credentials, connected tools, runs and
schedules (the tables above). A code channel of their own therefore adds less power
than it seems. What it does add:

- a Slack channel created in the workspace under the bot's name, with the privacy
  of the conversation it was opened from;
- a persistent session and a git worktree on the owner's repositories;
- helper agents started on the owner's machine for the opener's request, only
  while the owner's helper-agent switch is on;
- the Code tab, which shows the owner's repository diff to every member of the
  channel;
- one classifier model call for each mention, or reply in a thread the bot
  answers, from that person.

The owner accepts these for people they listed. Everything that widens what runs
without the owner (Trust, the approval mode, the agent, helper-agent Turn-on)
stays the owner's, and so do the owner's own code channels.

**Existing installs and the Settings warning.** No existing operators depend on
the old owner-only warning. The Settings warning's owner-only line
(`slackSharedAccess.owner_only`: "Only you can change this list or switch, approve
tool prompts for a whole session, or use Slack Code channels.") must change in the
same change that admits the opener, so the page never shows the old boundary: it
says that people on the list can open and work in code channels of their own, and
that the owner's code channels and their settings stay the owner's. This is a
requirement of the implementation
([#40181](https://github.com/kirodotdev/KiroCrew/pull/40181)), not of this
amendment.

**Alternatives considered.**

- *A separate opt-in switch* (for example `slack.shared_access.code_channels`,
  default off). Rejected: turning shared access on is already the owner's explicit
  opt-in, behind the warning and a confirm, and the person can already do the same
  work in a thread. A second switch adds a setting, a Settings row, its copy in
  every language and the config contract for the same grant.
- *Keep code channels owner-only and only make the refusals visible.* Rejected:
  shared access is how the owner adds people, and code work for them would stay in
  threads.
- *Admit every shared user in every code channel.* Rejected: any shared user could
  drive the owner's own code channels, answer their cards and steer their helper
  agents.

## Trust level (amended 2026-12-12, acceptance requested from a maintainer)

Until this amendment a shared user's turn ran under the owner's approval mode.
`agent.approval_mode` (default `auto`) and an active owner `!yolo` both covered it,
so a listed person's tool calls ran without a prompt on a default install. The
other messaging channels already refuse that for a non-owner's grants (the owner
check of [#49782](https://github.com/kirodotdev/KiroCrew/pull/49782)); Slack did
not. The repository owner decided that the approval a shared user gets is the
owner's choice, per person, and that the default asks.

### Policy

| Key | Meaning |
|---|---|
| `slack.shared_access.trust` | The level for every listed user. Default `prompt`. |
| `slack.shared_access.trust_by_user` | Optional overrides: Slack member id to level. A listed user without an entry gets `trust`. An entry for an id that is not on `user_ids` does nothing and is logged as an error. |

| Level | A shared user's turn |
|---|---|
| `owner` | Runs under the owner's approval mode: `agent.approval_mode` and an active owner `!yolo` cover it, as before this amendment. |
| `prompt` | Every tool call needs approval, whatever the approval mode and whether or not `!yolo` is on. **The shared user answers their own prompt** (the decider is the requester's own, as for any shared-user prompt). The calls the hook gate would auto-approve by name (read-only calls, `auto_approve_tools` globs, the sub-agent spawn rung) ask too. Their own `!trust` still covers their own turns in that thread. Tools the agent spec pre-approves itself (`allowedTools`, which the harness runs without a permission request) are outside the ladder at every level, as they are for the owner. |
| `chat` | No tools. The turn runs through the shared channel pipeline on the tool-less guest agent (`deny_all_tools`) with `minimal_context`, in a session of its own that the owner and other people never share: the posture the WeChat and WeCom guest has. A backend that cannot run a tool-less turn answers with the refusal note. |

What does not change at any level: the owner's session Trust never covers a shared
user, and a shared user cannot turn `!yolo` on or off or change the approval mode.
The deny rules, sensitive-path checks and governance ceiling run first at every
level. A `chat` turn reads no owner memory, lessons or history into its prompt.
`chat` has no review-mode support: in a review-mode channel a `chat` user is told
the channel does not take their messages.

The level is read on every message, so a change applies to the next event.

### Sessions with their own approval settings

A code channel, a Conductor or Bot thread and a thread linked to a dashboard chat
run a session whose approval comes from that session's own settings (the
channel's approval mode, the chat's picker and Trust), not from the turn's
sender. At `owner` and `prompt` this amendment leaves them as they are: shared
users keep the access the 2026-11-20 amendment and
`docs/decisions/2026-11-28-a-conductor-thread-admits-every-shared-slack-user.md`
record, under those sessions' own approval settings. A `chat` user, a level
the owner opts a person into, never drives a tooled session: `opener_of_request`
records no opener for them (no code channel or Conductor thread opens), and
`opener_admitted` refuses them as a code channel's opener (one they opened
earlier refuses their messages and card answers). Conductor, Bot and
dashboard-linked threads stay open to them, as the 2026-11-28 decision records:
their message there is not routed to the thread's chat and gets their own
tool-less turn instead.

### Trusted bots

Unchanged. A trusted bot (`slack.trusted_bot_ids`) is not a shared user: it keeps
riding the owner's approval mode, `!yolo` and session Trust. This amendment adds no
setting for bots; holding a bot to a level is a separate decision.

### Validation

`trust` must be one of `owner`, `prompt`, `chat`. Each `trust_by_user` key must be
a well-formed Slack member id (`U...` or `W...`) that is on `user_ids`, and each value a level. A value
that fails reads as `prompt`, the fail-safe level, and the loader logs an error
that names the key and the allowed values, once per distinct problem, so a typo
never widens access.

### Breaking change and migration

Breaking: a shared user whose calls ran without a prompt (default `auto`, or an
owner `!yolo`) is now asked for each tool call by default, and answers it
themselves. Writer sweep: the only writers of `slack.shared_access` are the owner's
Settings page and `config.json`; neither sets the new keys, so every existing
install takes the default. Migration: an owner who wants today's behaviour sets
`slack.shared_access.trust` to `owner` (all users) or lists a person under
`trust_by_user` (one user). Nothing is rewritten on disk.

### Where it is built

`slack/shared_access.py` (`trust_level`), `slack/code_channels/shared_refusal.py`
(`opener_of_request`), `slack/handler_runtime/inbound.py` (`route_linked_thread`),
`slack/transport_dispatch.py`
(`handle_message_transport`, the transport path), `slack/shared_chat_turn.py` (the
`chat` turn) and `slack/handler_runtime/permission_ladder.py` (the native ladder,
used by review-mode channels). The tests are `test/test_slack_shared_trust.py`.

## Audit

Every admission and refusal is a security event log row with the Slack user ID and
no message text (`slack.message` with `resources=shared_access` on an admission;
the existing denial rows otherwise). Switch and list writes are
`slack.shared_access.switch|add|remove`.

## Not a goal

- Removing the inert `slack.allowed_users` surface, so that only one list of Slack
  users remains. That is a separate take-away change, with its own reader sweep.
  (Issue #44121 removed `!allowlist` and `/kirocrew @user`, which only refused.)
