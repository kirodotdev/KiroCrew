# Session Control — driving another session

One chat session can open, fork, seed, watch, stop, retry, continue, rename, retitle, close and revive
another one, change its model, reload its agent process, color it, leave it a note, and take another
one under itself in the sidebar. The tools come from the
`kirocrew-dashboard` MCP server, so an agent that does not mount that server
never has them — exactly like any other MCP server. This page is the reference
for every one of its tools, written for the agent that is about to use them.

The server is defined in `src/kiro_crew/mcp_dashboard.py` and its `mcp_dashboard_*`
owner modules. Two halves:

- **Session control** — `session_create`, `session_fork`, `session_send`,
  `session_read_message`, `session_summary`, `session_queue`, `session_run_queued`, `session_stop`, `session_end_wait`, `session_retry`,
  `session_continue`, `session_set_model`, `session_reload`, `session_rename`, `session_generate_title`,
  `session_set_color`, `session_set_note`, `session_close`, `session_revive`, `session_history_list`,
  `session_broadcast`,
  `session_status`, `session_adopt`, `session_handoff`, `session_release`,
  `session_move_to_column`, `work_dispatch`, `crew_list`, `worker_capabilities`. These reach another session.
- **Sidebar shape** — `chat_folder_tree`, `chat_folder_create`,
  `chat_folder_move`, `chat_folder_update`, `chat_folder_move_session`, `chat_folder_delete`,
  `chat_tag_list`, `chat_tag_create`, `chat_tag_update`, `chat_tag_assign`,
  `chat_tag_column_list`, `chat_tag_column_create`, `chat_tag_column_move`,
  `chat_session_pin`, `chat_session_pin_move`. These organize what the person
  sees in the sidebar.

Everything a created session does is visible: it appears in the user's sidebar
like any other tab, they can read it, take it over, and close it. This is how
you stand up a workstream alongside your own, not a way to hide work.

## The one mistake to avoid

`session_create` takes `agent`, and **omitting it inherits the CALLER'S OWN
agent** — not a global default. The schema says so in as many words:

> Omitting it inherits the CALLER'S OWN agent, not a global default:
> `create_session` falls back to the calling slot's agent so the child stays in
> this workspace's memory boundary. A conductor that omits it therefore gets a
> second conductor, which has no `fs_write` and cannot do the work. Name the
> agent the child needs explicitly — `kirocrew-worker` for a leaf work item.

So a conductor that calls `session_create(title="fix the build")` gets another
conductor: a session that can dispatch but cannot edit a file. Always pass
`agent` explicitly.

## Session tools

### `session_create`

| Argument | Required | Meaning |
|---|---|---|
| `title` | no | Short sidebar name. Say what the session is FOR. Follows `session_rename`'s character rules (`invalid_title`), then is cut to 200 characters; a title whose first 200 characters show nothing is refused |
| `agent` | no (but always pass it) | Agent to bind the session to. In a Bot's own chat it is not used: the session is always the Bot's own worker, on the Bot's memory and workspace with the worker's own tools plus whatever the Bot's settings add. Naming another Bot there is refused like any cross-workspace agent |
| `agent_kind` | no | One value, `template`: run the shared template `agent` names on your own memory, even when a Bot carries the same name. Omit for name-first resolution (a Bot wins, with its own memory). A bare `kirocrew-worker` already means `template`, because that worker needs no memory of its own. Requires `agent` (`agent_kind_requires_agent` otherwise); a kind that does not resolve is refused `agent_unresolved` rather than falling back to whoever answers by default |
| `folder` | no | Sidebar folder id or `/`-separated path to file it into, atomically with creation. Missing path segments are created (`mkdir -p`). The create is checked first, so a create that would be refused normally leaves no new empty folder behind (a race can still leave one). Omitted, the session is filed in the folder your own session is filed in (the top level when yours is in none); `./x` is a path below your folder and `/` is the top level. A folder you name with a project gives the new session that project; otherwise the new session works in your own project |
| `model` | no | Model the session starts on, pinned as if the person picked it in the model dropdown. Refused with `model_rejected`, and no session is opened, when the picker would refuse it or when the session's harness does not serve it, the check `session_set_model` runs (see there); a Kiro CLI alias such as `sonnet` is stored as the harness's own id. With `crew`, the crew judges it the same way on the harness its new session runs on there (a crew on an older version stores it as written), and the reply names the model the crew stored. Omitted, it is filled as below |
| `reasoning_effort` | no | Reasoning effort the session starts at, one of the five standard levels: `low`, `medium`, `high`, `xhigh`, `max`. Any other value is refused with `effort_rejected` before anything is created. Omitted, it is filled as below |
| `backend` | no | Harness (agent backend) the session runs on, spelled as `spawn_run`'s `backend` takes it: `kiro`, `claude`, `codex`, ... It is kept for the session's whole life (every turn, restart, reset and compaction), it outranks a Bot's own harness setting, and a `spawn_run` from that session with no `backend` (and no `crew`) starts its child on it too. One that is unknown, not allowed by policy or not installed is refused before anything is created (`unknown_backend`, `backend_not_installed`, `backend_restart_required`), listing the ones that can start. One that would run the session's agent without a guard its own file sets (a `preToolUse` hook, a tool limit), and that configuration does not give (the default harness, the member route, or a bot's own harness setting; a `backend` the asking session was itself created with does not count), is refused too (`backend_guards_unapplied`): leave `backend` out, or start the agent with `spawn_run` from a chat where a person can approve it. `model` must then be an id that harness serves (`model_rejected`). Not taken with `crew` (`backend_with_crew`). Omit to run on the default harness. Offered only while the feature preview `dashboard.feature_previews.session_harness` is on (Settings > Developer > Feature previews > Agent Harness for worker chats); off, it is not in the schema and one passed is refused with code session_harness_preview_off (HTTP 403) and nothing is created |
| `skills` | no | Up to 32 skill keys whose triggers may fire in the new session; `skills.max_triggered` still caps them, and `skill_search` and `$key` still reach the whole skill scope. Only for a `kirocrew-worker` or a Bot's own worker (`skills_not_for_agent` otherwise). A key outside the session's skill scope refuses the create (`unknown_skills`), with nothing created. Omit for the usual trigger matching |
| `include_lessons` | no | `false` keeps lessons out of the new session for its whole life. Only for a session that just reads and reports; one that edits, runs git or pushes needs them. Left out, the session keeps them. Not taken with `crew`. |
| `include_memory` | no | `false` keeps stored memory out of the new session for its whole life; for a bot's worker that is the bot's preference and project documents. A bot's worker never gets the bot's briefing, with or without this switch. Put any fact the session needs in `message`. Left out, the session keeps it; `agent.subagent_memory` does not apply here. Not taken with `crew`. |
| `autocompact_pct` | no | Context-usage percent (5 to 90) at which the NEW session auto-compacts, set as its own override as if the person set "Auto-compact at" in its context meter. Only the new session gets it; the global `session.autocompact_pct` and every other session are unchanged. The tool schema refuses an out-of-range value before any request reaches the dashboard. The reply is `Error: autocompact_pct: must be <= 90.0`, or `Error: autocompact_pct: must be >= 5.0` for a value below the range. Omit to follow the agent's own default, else the global value |
| `message` | no | The new session's first message, delivered in the same call through `session_send`'s own path: same authorization, same size limit (`message_too_long`), same `[sent by session …]` line. A message `session_send` would refuse is refused before anything is created, and so is any message from an agent that auto-approves `session_create` but not `session_send` (`message_needs_send_approval`). If the session opens but delivery fails, the reply still names the key and the delivery error, and the session is kept |

An omitted `model` or `reasoning_effort` is filled from you when you are a
Bot: your profile's worker pair (`worker_model` / `worker_reasoning_effort`)
when set, else your own model and effort, else the agent's or the global
default. A value from your profile is copied into the child when it is created
and is the child's own pick from then on: a later change to your profile does
not reach a child already open. Your own effort carries over only while the
child runs your own model: under a `worker_model` or a `model` you name, the
only level it takes is `worker_reasoning_effort`. A caller that is not a Bot (a template worker a
Bot dispatched is not one) gets the agent's or the global default. A child
that is itself a Bot (an `agent` naming one) runs its own profile and
inherits nothing. A stale model from your profile, one the picker would refuse
or the worker's harness does not serve, is dropped rather than refused: the
child starts on the default model. A model you name yourself is still refused
with `model_rejected`. The reply names what was copied from your profile, and
says so when that model was dropped.

No argument is formally required. Without `message` the new session **starts
empty** — nothing runs in it until the person types, or until you send it a
message. With `message`, its first turn starts on that message in this same
call, so you never send to a key you have not read back yet. An agent that
auto-approves `session_create` but not `session_send` (a conductor, a team
lead) is told so in its own prompt and leaves `message` out:
"`session_create`'s `message` is refused for this agent
(`message_needs_send_approval`): create, then `session_send`." The reply carries
the new session's key:

```
🆕 Opened `chat-7` (fix the build) filed in `Build work`. It is empty and
waiting in the user's sidebar; watch it with session_read_message.
```

Pass that key as `target` to every other session tool.

A session you created stays yours across a gateway restart while the crew log
records that you created it. With the crew log off (`KIROCREW_CREW_LOG=0`), or
once it no longer holds that record, the session comes back with no creator
until a later restart can confirm it: your tools get `not_creator` for it, and
only the person can reach it.

`session_create` never copies a transcript. When the new session should already know
what you know — you are splitting a long investigation into several sessions —
use `session_fork` instead.

### `session_fork`

| Argument | Required | Meaning |
|---|---|---|
| `source` | no | The session to copy from: a session key, slot key, or its exact unique title. Omit to fork **your own** session |
| `title` | no | Short sidebar name, kept as given within `session_create`'s title rules. Omit to start from `Fork of <source title>`, which is renamed automatically after the first message a person sends the fork |
| `folder` | no | Sidebar folder id or `/`-separated path, created if missing (`mkdir -p`). Omit to leave the child in the source's folder |
| `at_message_index` | no | Fork point: the position of the LAST message to carry, counting the source's user and assistant messages from 0. Omit to carry the whole transcript |

The same thing as the dashboard's Fork button, for an agent. The new session
**carries a copy of the source's transcript** up to and including the fork
point, so it starts with the context already built instead of empty. It starts
**idle**: the copied messages are history, and nothing runs until you
`session_send` into it or the person types. It appears in the sidebar for the
person to read, take over and close, like any other session.

```
🔀 Forked `chat-3` into `chat-9` (cluster 3: duid) carrying 41 message(s) filed
in `Gamma failures`. It is idle and waiting in the user's sidebar; seed it with
session_send and watch it with session_read_message.
```

Two things it deliberately does not take:

- **No `agent`, `model` or `mode` override.** The child inherits the source's
  agent, model, memory store and mode, project and folder — exactly what a human
  fork inherits, and for the same reason: a transcript belongs to the memory
  boundary it was written in, and a fork must stay inside it. A session bound to
  a different agent is `session_create`'s job. Like a human fork, it also keeps
  the source's sidebar color, so it sits in the same color group. One difference:
  a person's fork of a pinned session is pinned (unless the owner turned off
  `dashboard.fork_inherits_pin`), but a fork you make is never pinned. A person can also fork into a stricter memory mode (**Fork as
  incognito**, **Fork as temporary**); `session_fork` sends no memory mode, so
  your fork keeps the source's.
- **No tail fork.** Only the head (everything up to the fork point) is offered.

Forking another session is a **read** of its transcript, so naming a `source`
that is not your own needs exactly what `session_read_message` needs on that
session — same fence, same refusal codes. Either way you must be an eligible
creator: every caller class `session_create` refuses, `session_fork` refuses
too, because a fork manufactures a session you then own. Naming your own key as
`source` is the default case spelled out, not a `self_target` refusal.

Refusals minted by the fork itself come back under the fork's own codes, the
same ones the dashboard's Fork button reports: `value_out_of_range` for a fork
point past the source's last visible message, `no_messages_to_fork` for a
source with no user or assistant messages yet, and `fork_snapshot_unstable`
(retry) for a source that is being written to.

The child is attributed to you (`created_by`), so `session_send`,
`session_read_message` and `session_close` reach it afterwards, and it counts
against your creation budget and per-creator ceiling exactly as a created
session does.

### `session_send`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, or its exact title |
| `message` | yes | Becomes the target's next user-role turn |
| `steer` | no (default `false`) | Cut into the turn already running |

Three outcomes, and the reply tells you which one happened:

| Target state | `steer` | What happens |
|---|---|---|
| idle | either | It starts a turn on your message straight away |
| busy | `false` | Queued; it runs when the current turn ends |
| busy | `true` | Injected into the running turn, so the target reads it mid-work |

A steer that cannot be injected at the instant of the send is **held as a
pending steer** and injected at the target's next tool-call boundary in the same
turn, retried at every boundary until it lands. The reply says `pending-steer`,
and the target's `session_status` row later shows `delivered@<time>`. Only if the
turn ends first does the held message take the end-of-turn queue, and the next
turn then starts at once. The `steer_receipts` on a status row carry a short hash
id and a state, never the text, and `session_status` lists only the sessions the
caller itself manages. Sending the same steer again returns the same pending
steer instead of delivering a second copy. A hard stop of the target discards its
held steers: each sender gets the discard notice a queued message gets and its
receipt reads `discarded@<time>`. A held steer survives a gateway restart as a
queue card at the head of the target's queue, unless it was already handed to
the harness, so a restart never runs it twice. While
`agent.peer_steer_loss_recovery` is off, a held peer steer injected into a Claude
Code, Codex, Goose, Pi or OpenCode turn can still be dropped by that harness; its
sender is told it may not have run and the receipt reads `unconfirmed@<time>`.
Such a steer is not queued either: the send reply and the `session_status` row
both say to check the target with `session_read_message` and send it again if
the target did not act on it. A
steer sent while the target's turn is ending is queued
for its next turn, not held, and so is a steer to a target whose harness cannot
take one. `steer` is ignored on an idle target, because
the message starts a turn either way.

A queued message is checked again just before it runs. If the target gained a
channel link or mirror in the meantime, the message is dropped instead of run,
and your own transcript gets a notice saying so — unless your session was closed
or replaced while it waited, when there is nowhere to write it.

Use `steer=true` only when waiting would waste the work in flight — the target
is heading the wrong way, or the thing it is grinding on is already done.

The message lands in the target's transcript tagged as sent by your session, so
the person reading it can tell it from their own typing.

### `work_dispatch`

Dispatches one work item in one call, for a conductor whose agent mounts
`@kirocrew-work`: `work_ledger_record` `action=create`, then `session_create`,
then `work_ledger_record` `action=bind`, then `session_send` with the seed. Each
step is the same route the four calls use, sent as you, so it is refused
whatever the step would be refused on its own. It is not auto-approved.

| Argument | Required | Meaning |
|---|---|---|
| `title`, `acceptance` | yes | As `action=create` takes them |
| `agent` | yes | The worker's agent, as `session_create` takes it |
| `seed` | yes | The seed prompt, sent only after the bind succeeded |
| `agent_kind`, `folder`, `model`, `reasoning_effort`, `backend`, `skills` | no | As `session_create` takes them |
| **session_title** | no | The session's sidebar title; defaults to `title` |

The reply names the `item_id` and `worker_session_key`. A failure names the step
(`create`, `session_create`, `bind`, `seed`), the route's refusal code, and each
cleanup it ran:

| Failed step | Cleanup |
|---|---|
| `create` | none |
| `session_create` | the item is closed `abandoned` |
| `bind` | the session is closed, then the item |
| `seed` | none: the item is bound and the session exists |

`outcome=outcome_unknown` means a reply was lost, not that the step was refused.
After a lost `create` or `session_create` reply, read your board and sidebar
before dispatching again. After a lost `seed` reply, read the session with
`session_read_message` before resending, or it may be seeded twice. To bind an
existing session, use the four calls one at a time.

`work_dispatch` never opens a work ledger. If your session owns none, step
`create` is refused `no_ledger` and nothing is created. Open the ledger first with
`work_ledger_record` `action=goal`, which needs the `kirocrew-work` server, then
dispatch.

### `session_broadcast`

One message, several sessions. Use it when the thing you have to say is true of
every worker rather than of one: the base moved, the approach changed, stop.

| Argument | Required | Meaning |
|---|---|---|
| `message` | yes | Becomes each target's next user-role turn |
| `mode` | yes | `queue` or `steer`. No default |
| `targets` | one of `targets` / `all` | Session keys or titles. Name at least one, or pass `all: true` instead. An empty list counts as no list |
| `all` | one of `targets` / `all` | `true` reaches every session you created. Not together with `targets` |

A call that selects no audience is refused and delivers nothing. The tool
refuses it before sending a request, and the gateway refuses it too. A session
that started before `all` existed still holds the old tool text ("omit the target
list to reach everything"); its first fleet-wide call is refused once with a reply
that names `all: true`. While a tool and a gateway of different versions meet,
the tool never sends a body without a target list unless `all: true` is set, so an
older gateway cannot read an empty audience as every session you created.

`mode` is required because the two are different instructions, not two settings
of one. `queue` lets every target finish what it is doing; `steer` cuts into
every running turn. "The base moved, rebase before you push" is the first. "Stop,
that issue is already fixed" is the second, and it is worth interrupting eight
turns for. A default either way would silently pick one of those for a caller who
meant the other.

Each delivery goes through the same checks a single `session_send` does, so a
broadcast can reach nothing a `session_send` could not — including the ownership
fence, which is why the `all: true` audience (what you created) is always within
reach.

**Partial delivery is normal.** Deliveries happen one at a time, and a target
that was closed, went incognito, or belongs to an app is one refused row while
the rest still get the message. A target that simply never answers is one row
too: each delivery has its own few-second bound, and on expiry the broadcast
stops waiting for that session and moves to the next. The reply is per target:

```
📣 Queued for 2/6 session(s):
  ✅ `chat-7` — queued until its turn ends
  ✅ `chat-8` — started a turn on it
  ❌ `chat-9` — no open session matches 'chat-9'. If it is a closed session, find it with session_history_list and reopen it with session_revive; a closed session needs no session_close (target_not_found)
  ❌ `chat-10` — timed out; pending or queued, do not re-send (delivery_timeout)
  ❌ `chat-11` — timed out before hand-over, safe to re-send (delivery_timeout)
  ❌ `chat-12` — timed out and unavailable to inspect, outcome unknown (delivery_timeout)
Some targets were not reached — the rows above say which and why. Nothing
retries them for you.
```

Read the rows. Treating the call as all-or-nothing is how a worker silently
misses an instruction its siblings acted on. Nothing retries a refused row, and
at most **50** sessions are reachable in one call — an audience over that is
refused rather than truncated, because a silently-cut broadcast is one you
believe reached everyone.

`delivery_timeout` means only that this side stopped waiting. The gateway
records the delivery's own progress instead of reconstructing it from target state:

- **Before authorization:** the hand-over await (the steer, or the plain send that
  may drain the target's queue) was never entered, so the delivery did not reach
  hand-over. Re-sending the same text is safe.
- **Inside or after the hand-over await:** the outcome is unknown. Do not re-send; the
  instruction may already have executed.
- **Pending or queued:** retained text is additional evidence that it may still
  run. Do not re-send it; a duplicate could run too. Empty containers do not prove
  the opposite because successful delivery clears them as it progresses.
- **Target unavailable:** the gateway cannot inspect the original slot. The
  outcome is unknown, and the row advises neither action.

Every timeout row avoids claiming delivery or certain execution. Cancellation at
the SEL and configuration prewarms remains distinguishable from cancellation in
or after the hand-over await.

The target's transcript tags the message as a broadcast rather than a plain send,
so a worker can tell an instruction its siblings also received from one aimed at
it alone. That difference changes what the worker should do: the same sentence is
a fact about its own branch in one case and a fact about the base in the other.

### `session_status`

Takes no arguments. The roster of sessions you stood up, and what each is doing.

| `status` | Meaning | What to do |
|---|---|---|
| `working` | A turn is in flight | Wait |
| `queued` | Idle, messages waiting that will run on their own (a card restored after a restart waits for a person, so it reads `idle`) | Wait; a steer would land on nothing |
| `idle` | Open and doing nothing | This is the one that needs a decision, unless the row's `looping` is true: its own loop (a `monitor_start` waiting on CI) will wake it, so wait |
| `closed` | The crew log has it, the dashboard does not, and its last life ended by a deliberate tab close (carries `closed_at`) | It finished and closed its tab; nothing to re-dispatch |
| `lost` | The crew log has it, the dashboard does not, and it did not close cleanly — a turn was open, a process recycle or destroy tore it down, or its lifecycle could not be read | Re-dispatch it |
| `unknown` | History has its birth metadata, but no live slot or crew-log edge exists | Inspect or re-dispatch without assuming it finished or was lost |

An `idle` or `queued` session with no process running (the idle sweep released
it, or it never started) also says `released`. The next message starts a process
for it and keeps its conversation.

`closed`, `lost` and `unknown` are why this tool exists rather than reading
sessions one at
a time. Live slots forget a session the moment it is closed or lost with the
process that ran it. The crew log preserves a gateway-attested edge after a
session starts its first turn. History metadata fills the earlier window because
`session_create` persists `created_by` at birth. A row's `source` names exactly
which evidence placed it: `crew_log`, `history`, `live`, or a `+`-joined
combination. A history-only row stays `unknown` because editable transcript
metadata proves the creator but cannot prove why the live slot is absent.

The ownership fence applies to all three sources. A history row is shown only
when its persisted `created_by` exactly names you and its workspace matches
yours, so another caller's archived session and title do not appear. A fenced
session (see `not_creator` below) also needs the crew log to record that it
created that session. With the crew log off, or once it no longer holds that
record, the row is left out and `history` reads `incomplete`.

A LIVE row passes the same target containment `session_broadcast` resolves names
against — one shared predicate, not a second copy of its clauses. So a session you
created contributes no title and no live status once it becomes something you
could not message anyway: bound to a channel thread, mirrored into one,
app-scoped, ephemeral, or moved to another workspace. Rows carry titles, and a
linked session's title is derived from a conversation other people are in.

The containment covers LIVE rows. A session the attested tree recorded still
leaves its titleless `closed`/`lost` row once its slot is gone, which carries no
title and no live state — it says only that a session on your own tree is not
live, and whether it finished or was lost. That tree follows the CURRENT parent
edge, so it covers a session you adopted as well as one you created.

The two quality fields describe the durable sources independently:

| Field | Value | Meaning |
|---|---|---|
| `tree` | `readable` | The crew-log fold was read completely |
| `tree` | `incomplete` | Crew-log rows may be missing; its contribution is a floor |
| `tree` | `unreadable` | No crew-log roster was available |
| `history` | `readable` | The transcript metadata catalog was read completely |
| `history` | `incomplete` | History rows may be missing; its contribution is a floor |
| `history` | `unreadable` | No transcript metadata roster was available |

Neither field alone says the combined count is exact. A short list under an
`incomplete` or `unreadable` value is not evidence that you created nothing.

The roster holds at most **256** rows. Two counts say what was cut:
`roster_omitted` is how many rows the 256-row cap dropped from the combined
list, and `history_omitted` is how many the transcript scan itself left out.
The cap keeps your open sessions ahead of the ones that are gone, and lost or
unknown ones ahead of closed ones, so it never drops an open session to keep a
gone one, or a lost or unknown one to keep a closed one.
Both are `0` when nothing was cut. A call answers `caller_changed_mid_read` when
your own session moved workspace during the read; call again.
Read-only: it sends nothing and changes nothing.

### `session_read_message`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, or its exact title |
| `limit` | no (default 20, max 100) | Max messages to return; fewer when long messages would pass the reply size cap: a tail read then keeps the newest, a `since` read the oldest, and its cursor resumes at the first left out. One message too long for the cap by itself arrives cut short |
| `since` | no | Return messages from this index onward |

Read-only: it sends nothing and changes nothing about the target. This is how you
read a transcript **without joining it** — no message of yours appears in the
target, and the person's tab is untouched.

The reply opens with a state line and closes with a cursor:

```
📖 `chat-7` — fix the build (still working, 2 message(s) queued; total=31)
[29] assistant: ran the build, 3 failures left
[30] user: keep going
Pass since=31 on your next read to see only what is new.
```

Poll by passing the previous read's `next_since` back as `since`, so a loop does
not re-read what it already saw. Two readings matter:

- `running: false` with nothing new means the target finished and is idle. That
  is the difference between "not done yet" and "done".
- `total` is the backlog depth. When it exceeds `next_since` there are older
  rows this window did not reach — read again immediately instead of waiting.

`wait`, then read. See [Monitor loops](monitor-loops.md) for the loop shape.

### `session_summary`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, or its exact title |

Returns the target's intent summary, the digest the dashboard's summary panel
shows: each goal with its status, recent progress and next steps, then the
session's recurring project notes. The reply is bounded: the ten most recently
touched goals, the last five progress items and first five next steps of each,
ten notes, and 500 characters per line, with a count of anything it left out. Use it when a patrol cycle needs to know what
a peer is doing and a transcript tail would cost 20 rows to find out.

```
🧭 `chat-7` — fix the build (idle)
Summary written 2026-09-29T21:40:12Z.
- [in-progress] Get the build green
    progress: 3 of 5 failing tests fixed
    next: fix the two remaining snapshot tests
```

It is a cached read and never spends a model call. The dashboard writes the
summary at turn end, and only when the operator has turned on
`session_summary.enabled`, so three answers are normal:

- Summaries are off: the reply says so. Use `session_read_message`.
- No summary yet: a session with too few turns has none.
- `STALE`: turns have landed since the summary was written. The digest still
  describes the session, but anything newer is only in the transcript.

It is authorized exactly as `session_read_message` is, because the summary is
derived from the same transcript: a session you cannot read, you cannot
summarize. The check runs again after the summary is read, so a session that
gains a channel link or is replaced in between is refused (`target_replaced`)
rather than answered. An incognito session never has one. Read-only.

Each goal carries the panel's state word (`in-progress`, `needs-you`, `done`,
`dropped`). A completed goal reads `needs-you` only when its verification
failed (`verified=false`); a completed goal never checked either way reads
`done`.

### `session_queue`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, or its exact title, of a session you manage |
| `action` | no | `list` (default) or `move` |
| `entry` | for `move` | Queue entry id from `list` |
| `position` | for `move` | 0-based position; 0 runs next, past the end means last |

`session_send` to a busy session answers `started: false` and puts the message in
the target's queue. `session_queue` is how the sender sees that queue and reorders
its own entries in it by priority. In the example, the login fix should run
before the changelog update. Moving `q-5e6f` to position 0 is refused
(`move_blocked`), because it would pass the person's `q-3c4d`. Move `q-1a2b` to
position 2 instead: moving your own entry later is how you reorder around a
person's message. The queue becomes `q-3c4d`, `q-5e6f`, `q-1a2b`, and the
person's message still runs first.

```
📥 `chat-7` — fix the build (still working), 3 queued
0  q-1a2b  yours   "Then update the changelog for the build fix"
1  q-3c4d  person  "stop after this one, I'll take over"
2  q-5e6f  yours   "Fix the failing login test first, it blocks the release"
```

- `list` shows the first 50 queued entries in run order; any beyond that are
  counted in `omitted`, not listed. `yours` marks entries you queued;
  `person` marks a message the session's own human typed; `other` is anything
  else (another session, an app, a scheduled job). Excerpts are redacted and cut
  to 200 characters.
- `move` puts one of YOUR entries at `position`. It can always move later. It can
  move earlier only past your own entries, so it never jumps ahead of a person's
  message or another session's (`move_blocked`). Messages that went back on the
  queue together after a sign-out stay together, as on the queue card: an entry
  moved among them lands after them, one of them moved earlier takes the rest
  along, one moved later stays with them, and the reply names the position the
  entry landed at. Once a Run now has split them, each part moves on its own.
- A `move` behaves exactly like the queue card's own drag. It changes the queue in memory, tells open tabs, and is saved by the next
  periodic flush. A gateway restart before that flush can bring the old queue
  order back, just as it can after a person drags a card.

A person's queued message is never movable here, and neither is
another session's (`not_your_entry`). Neither is a steer of yours that missed
its turn and was put back in the queue: its steer row already promises it will
run. Ownership is what `session_send` writes on an entry it queues: your slot
key, your tab identity, and a queued-send mark that a requeued steer never
carries. The restore path drops the sender stamp on purpose, so entries that
were queued before a gateway restart list as `other` and only the person can
move them.

There is no `cancel` here. A queued `session_send` to a worker on your work
ledger can already be recorded as your answer to its report, so removing it
could leave a decision the worker never gets. To correct a queued message, send
the correction with `session_send` and leave it after the message it corrects:
the target then reads the correction last. Moving it ahead would make the older
message run last and undo the correction.

The target must be a session you manage: one you created, or one handed to you
with `session_handoff`. With `agent.session_manager_chain` on, it can also be a
session managed by a session you manage, down the line. With the switch off,
once you hand a session on, you lose its queue as you do its transcript
(`not_creator`); with it on, you keep it while you still manage the session you
handed it to. It passes the
same gate as the other session tools: an archived session is not open
(`target_not_found`), and scheduled-run, incognito, app-scoped, channel-linked
and mirrored sessions are refused.

### `crew_list`

Takes two optional arguments, `logins` and `mcp` (booleans). Advertised only while `work_ledger.remote_dispatch` is on, and open only to the owner's own conductor-mode chat, the same caller rules as `crew=` on the session tools. It lists every remote crew registered on this hub: its id and name, its connection state, its version and whether it matches this hub's major.minor, and, for a connected crew whose version matches, the crew's headroom snapshot (free memory and disk, load per CPU, posture), its own count of open hub workers (`open_workers`), the open bindings this hub holds on it (`bound_here`), its tags (the operator's `work_ledger.remote_dispatch_tags`, the names `requires.tags` matches; a tag that is not 1-32 of `a-z0-9_-`, starting with a letter or digit, with a letter is dropped), its agent and model names, its default model (`default model:`, the model a session started there with no `agent` and no `model` runs on, as the crew resolves it, and its `agent.fallback_model` as set; a crew too old to send them shows no such line, and one the crew could not read or one too long to show whole is named in `unread`), and the names of the crew user's own skills (`skills`: none built in or added by an app) and switched-on MCP servers (`mcp`: none of Kiro Crew's own or an app's), at most 500 per list with the rest counted (`skills_omitted`, `mcp_servers_omitted`); names only, so no path, URL, command or setting other than those model names leaves the crew. With `logins: true` it also shows each crew's login states, the ones `requires.logins` matches: `gh`, `glab` or `az`, each `valid`, `expired` or `unknown` (still checking); any other name or word is dropped, so no account or token is shown. Logins are opt-in because each crew runs its login checks first, waiting up to a few seconds; a plain call never waits on them. A crew too old to report logins shows `logins` in `unread`. With `mcp: true` each MCP server also shows `connected`, `failed` (its check failed or it needs a sign-in) or `unknown` (not checked under its current settings); a crew whose last check is over 10 minutes old checks again first, waiting up to a few seconds; a check that takes longer finishes for the next call. A crew too old to report skills or MCP servers shows `skills` and `mcp_servers` in `unread`, and one that cannot read its skill catalog yet shows `skills` there. It lists at most 32 crews and counts the rest. A crew that is not connected is listed but not read. A read that failed is named in `unread`; a slow model catalog costs only the agent and model names, never the version gate or the headroom. It reads what placement and the crew window's header already read; it writes nothing. The one thing it starts on a crew is, with `mcp: true`, the same MCP check the crew's MCP Servers page runs.

### `worker_capabilities`

Takes three optional arguments: `agent` and `backend` (as `session_create` takes
them; pass the agent you will dispatch with, since with no `agent` the answer is
for what `session_create` with no `agent` opens: a Bot's chat or its conducting
worker gets the Bot's worker, any other caller its own agent) and `query` (a server, tool
or skill name or keyword, at most 100 characters). Template additions count only on a backend that
reads them at spawn. It answers for the worker your next `session_create` or
`work_dispatch` would open: a Bot's own chat, and its worker that conducts, get
the Bot's worker whatever `agent` names, as `session_create` does. With no
`query` it lists that worker's MCP server names. With a `query` it says yes or no,
names the worker's servers whose name or one of whose tools contains it (a tool
hit as `server/tool`), and names the switched-on servers this gateway has that
match while the worker lacks them. Names only, 30 per list and then a count, so
the answer stays a line or two. A tool match is a hint: tool names are compared
literally and gateway-wide per-tool switch-offs are not read, so the worker's MCP
report after the dispatch stays the authority.

A `query` is also answered for skills, because a conductor or a Bot's own chat
loads only the skills it names itself and cannot see one that only its worker
reaches. The yes or no stays about servers and tools. Beside it the answer names
the matching skill keys the worker can load and the installed ones it cannot,
with the way to add one: for a
Bot's worker, a `request_capabilities` card or the Bot's **Abilities**; for any
other worker, mapping the skill to its agent under **Customize → Custom agents →
Skills**. What a worker can load depends on what was added to it:

| Worker | Skills it can load |
|---|---|
| A Bot's worker, no skill added under Abilities | every installed skill |
| A Bot's worker, skills added under Abilities | only the added skills |
| `kirocrew-worker` | what the default agent maps, or every installed skill when it maps none |
| Any other agent | what it maps; with none mapped, the `~/.kiro/skills` and trusted workspace `.kiro/skills` folders on KAS, and none elsewhere |

On KAS a worker that maps no skill also loads the `~/.kiro/skills` and trusted
workspace folders, which KAS reads by itself. A Bot's worker never runs on Kiro
CLI.

Keys only, 30 per list and then a count. When the worker's skills cannot be read
just now the answer says so instead of saying no.

It writes nothing. It passes the caller checks
`session_status` passes, so a channel-linked, mirrored, incognito or app-scoped
session is refused. It is auto-approved for conductors, team leads and Bots.

### `session_run_queued`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, or its exact title, of a session you manage |
| `queue_id` | yes | Id of an entry you queued, from `session_queue`'s listing |

`session_queue` reorders your waiting messages; `session_run_queued` runs one of
them now. It is the queue card's "run now" button.

- **Running target:** the current turn is stopped, as `session_stop` stops it,
  and its work is discarded. Your entry goes to the front and runs when that turn
  ends, even while the target's sub-agents are still out, and the rest of the
  queue stays in its order behind it. A stop card appears in the target's
  transcript. The reply says `stopping`, or `idle` when the target had no active
  turn to cancel (your entry is at the front and runs when the turn ends).
- **Idle target** (one held by attached sub-agents): your entry starts now and
  nothing is stopped (`started`). While a person has a queued message open in its
  editor, or a conversation reset is pending on the target, the call is refused
  (`queue_held`) and your entry stays queued: try again shortly.
- **Compacting target:** declined as the Stop button is. Nothing is stopped, the
  reply says `compacting`, and you can call again once the compaction finishes.
  If the compaction began after the call was accepted, your entry is already at
  the front and stays there.

The stop is the cooperative one and the call is safe to re-send: a repeat while
the stop is still pending changes nothing and never escalates to a hard kill.

Only your own entries qualify, by the same rule as `session_queue`'s `move`: a
person's queued message, another session's, or a steer of yours that was put
back in the queue is refused (`not_your_entry`), and so is any entry queued
before a gateway restart. Unlike a `move`, which never passes a person's entry
(`move_blocked`), this call puts your entry ahead of a person's waiting message:
running it first is the point. On a running target, the entry also waits while a
person has a queued message open in its editor or a conversation reset is
pending, and runs once that ends. The target must be a session you manage (`not_creator`
otherwise), and an old relay chat is refused (`relay_archive_read_only`).

### `session_adopt` and `session_release`

Both take only `target`. They change where a session sits in the sidebar and
nothing else: the target keeps its conversation, its turns, its tools and its
agent.

`session_adopt` puts the target under YOU. The adopter is the calling session,
resolved from the connection — there is no argument for it, so no session can
rearrange a part of the tree it is not in.

Adopt moves a branch. Open one session, adopt each of the sessions you are now
running, and the workers THEY opened come along with them: a session hangs under
another session, not under a path, so one call moves a whole branch. A target
that already has a parent can be adopted, and the parent it had is kept in the
record.

What you may adopt depends on who you are. A fenced session (one an agent
created, a Bot's chat, a scheduled run, a channel session, or the owner's
Conductor while `agent.session_control` is off) may adopt only
a session it already manages: one it created and has not handed away, or one that
was handed to it with `session_handoff`. With `agent.session_manager_chain` on,
it also reaches a session managed by a session it manages. Any other target is
refused `not_creator` (403), and that includes a session another conductor
opened. To take that over, the session that manages it must first hand it to
you. When that session is no longer open, no fenced session can take the target
over. An agent in a person's own tab, which no session created, is not held to
this rule and can still adopt it, except the Conductor while
`agent.session_control` is off, which is fenced like the rest.

| Refusal | Why |
|---|---|
| `would_cycle` | The target is already above you, so the tree would hold a loop. A loop is a shape the tree cannot show — it marks every session on it and nests none of them — so this would flatten a branch rather than move it. |
| `already_root` | On release only: the target has no parent, so there is nothing to let go. |
| `not_parent` | On release only: the target hangs under a third session. Only that session, or the target itself, can release it. |
| `tree_unavailable` | The session tree is not being recorded on this gateway, so there is nowhere to write the edge. Nothing moved, and the tool says so rather than reporting a success the sidebar will not show. |
| `tree_not_ready` | The tree cannot be read whole right now — the gateway has not seeded it yet, or a unit's log could not be read. Retryable: a decision taken on a partial tree could admit the loop `would_cycle` exists to refuse, so it is refused instead of guessed. |
| `tree_write_pending` | An earlier move of this same session is still being written. Retryable: read the tree first, because the earlier write may have landed. |
| `tree_write_failed` | HTTP 500: the move could not be written to the crew log and the writer gave up, so the session tree is unchanged. Unlike `tree_write_pending`, nothing is still in flight. |

`session_release` is the only way to undo an adoption. You may release a session
you hold, and you may release YOURSELF — pass your own key — so a session whose
holder has stopped running is not stuck under it. Sessions the released one
holds stay with it: only its own edge upward goes.

Both are recorded in the target's own crew log, on the side the creating edge is
already written on, which is why the whole subtree follows with no entry of its
own.

### `session_handoff`

Takes `target` and `to`. It makes `to` the session that MANAGES `target`: from then
on `to` can send to, read, summarize, see and reorder the queue of, run a queued
message on, stop, close, adopt, release and hand on the
target. With `agent.session_manager_chain` off (the default), a fenced session
(see the `not_creator` row below) can no longer do those on a session it handed
away; with it on, it keeps that reach while it still manages `to`. An agent in a person's own tab is not fenced for
send, read, stop, close and adopt; `session_handoff` still needs it to manage the
target and `to`, or it is refused `not_manager`.
Use it after opening a conductor and its workers: hand each worker to the
conductor.

Only the target's current manager may hand it over (the session that created it,
until a handoff names another), and `to` must be a session you manage too. Who
CREATED the target does not change, so `session_fork`, `session_rename` and
`session_set_model` stay with the creator, and the new manager cannot open
sessions against the creator's memory. The target moves under `to` in the
sidebar, and its transcript gets one note saying who manages it now.

Pass `bind: true` to also give `to` the right to bind the target to its
work-ledger items, which by default stays with the creator. Only the session that
holds that right may pass it (`not_bind_holder` otherwise), and a target that
conducts its own ledger moves only under a session whose ledger sits above it
(`depth_exceeded`). Your own open item for the target is then closed as
abandoned, unless it waits on a person, and from then on you cannot bind it. A
later handoff without `bind` gives the right back to the creator.

The new manager cannot hand the session back to the one that gave it. `to` must
be a session the caller manages, and the giver manages the new manager, not the
other way round, so the call is refused `not_creator`. A fenced
giver takes direct management back only with `agent.session_manager_chain` on, by
handing the session to itself while it still manages the new manager. With the
switch off, no fenced session can. The new manager may hand it on to a session it
manages itself.

| Refusal | Why |
|---|---|
| `not_creator` | HTTP 403. You are a fenced session (one an agent created, a Bot's chat, a scheduled run, a channel session, or the owner's Conductor while `agent.session_control` is off) and you do not manage the target or `to`. The ownership fence answers first, with this code. |
| `not_manager` | HTTP 403. The same rule for an agent in a person's own tab, which the ownership fence does not cover (the Conductor while `agent.session_control` is off is covered, and gets `not_creator`): it cannot hand another of the person's tabs, which has no manager, to anyone. |
| `self_manager` | `to` is the target itself. |
| `already_manager` | `to` already manages the target. |
| `would_cycle` | The target manages `to`, directly or up the line, so the handoff would make a loop. |
| `not_bind_holder` | HTTP 403. You passed `bind: true` but do not hold the right to bind the target. |
| `depth_exceeded` | HTTP 409. With `bind: true`: the target conducts a ledger that `to`'s own ledger is not above. |
| `handoff_write_failed` | HTTP 500: the new manager could not be saved, so nothing changed. |

With `agent.session_manager_chain` on (off by default), a session also reaches the
sessions its own reports manage, all the way down the line, and closing a manager
hands its sessions to the manager above it. Only a close does that: archiving an
idle manager (the background idle sweep or the bulk cleanup) hands nothing up, on
purpose, because reviving the manager brings it back to the sessions that still
name it.

A handed-over session counts against its manager's per-caller session cap and
still counts against its creator's, so a handoff, or closing the manager, never
frees room under the creator's cap. A handoff is refused with
`creator_slot_cap_reached` (HTTP 409) when `to` already holds the cap.
After an archive, the manager can `session_revive` the session and still manages it.

### `session_stop` vs `session_close`

Both take only `target`. They are not interchangeable.

| | `session_stop` | `session_close` |
|---|---|---|
| What it does | Cancels the in-flight turn, like pressing Stop in that tab | Dismisses the tab, like pressing ✕ |
| The tab afterwards | Still open, idle | Archived to history, reopenable |
| A running turn | Cancelled, its work discarded | Cancelled first, then archived |
| Queued messages | Kept by the first stop; an escalated stop clears them | Saved with the archive and handed back when the conversation is reopened |
| Use it when | A peer is working on something wrong or already done | You are finished with a peer session you created, or with your own session |

`session_stop` is **cooperative and safe to re-send**. A repeat within
`stop_retry.WINDOW_SECS` (120 seconds) of your own first stop of that target
returns the existing "stop already in progress" no-op instead of escalating to a
hard kill — because a hard kill discards the target's queue and pending steers,
and a repeat cannot be told apart from a retry of a request that timed out. A
stop arriving after that window still escalates, so a genuine second decision
keeps the capability.

The reply distinguishes the two facts a stop can report: `nothing to stop` for a
target that was not running — including one still marked running whose model
session already holds no turn — and `the earlier stop still stands` for one whose
cancel is still in flight.

`session_close` is not a permanent delete — the conversation is archived and
`session_revive` brings it back — but it does discard a running turn's work. Read the session first
when you are not sure what it is doing.

A close can take longer than the tool waits for its reply, because stopping the
target's agent process takes time. The tool then answers `no reply from the
gateway to this close` instead of a refusal: the close may still finish. Do not
close the target again. Look for it in `session_status` or `session_history_list`
first. Once the first close has finished, a repeat answers `no open session
matches`. With `crew`, read the target with `session_read_message` and `crew`:
once the close has finished, a repeat or a read answers
`crew_target_not_dispatched` or `crew_slot_not_found`.

A session may close **itself**: pass your own session key as `target`. This is
for a session that was opened for one job and has finished it, so it does not
leave a tab for the person to dismiss. It is the same archival as closing a
peer, and it cancels the turn that asked for it, so make it your last call and
write whatever the person should read before it. `session_close` is the only
verb (besides `session_release`) that accepts its own caller as the target.

A Bot's own thread is the exception: it may not close itself
(`member_thread_self_close`, HTTP 403), because only the person dismisses it. A
Bot closes the workers it created without an approval prompt, under the same
ownership fence as `session_stop`.

### `session_end_wait`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title |

Wakes a session that is sleeping in the `wait` tool, the same way the End wait
button on its countdown does. The turn is not cancelled: the target's `wait`
returns a normal result, and the turn carries on from there. Use it when a
worker is waiting for something that has already happened, such as a build you
watched finish. It reaches only sessions you created; any other target is
refused with `not_creator`, even for a caller the other verbs do not fence.

The target's `wait` result names your session (`Wait ended early by session
<key> (session_end_wait) ...`), so the woken agent can tell that a peer ended its
sleep rather than the person or a steer. The wake lands on the target's next
keepalive ping, within about five seconds.

A target that is not sleeping in `wait` gets an informational reply ending
`Nothing to end.`, not an error, so there is nothing to retry. The same reply
comes back when two sleeps share the target's session key: the dashboard cannot
tell which one to wake, and hides the button for the same reason.

Compared with the verbs next to it: `session_stop` discards the turn's work,
and `session_send` to a sleeping target also ends its wait (as a steer) but
delivers text the target then acts on. `session_end_wait` does neither.

### `session_set_model`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title |
| `model` | no | Model to switch to: a canonical key or provider id, such as `sonnet` or `opus`. Omit it to keep the target's model |
| `reasoning_effort` | no | Reasoning effort, one of the five standard levels: `low`, `medium`, `high`, `xhigh`, `max`. Omit it to keep the target's level |

Pass `model`, `reasoning_effort` or both; a call with neither is refused.
Any other level is refused with `effort_rejected`. Every backend applies the
five standard levels, so a level checked when you call cannot stop fitting
before the pick applies. Levels only one backend offers, such as Pi's `minimal`,
are set from the target's effort dropdown. So is `""` (back to the model's
default level): on kiro-cli the default only takes once the workspace effort
file is cleared, which the dropdown does and this tool cannot.
The change is recorded as a pending pick and applied when the target's next turn
starts. At that point the same permission check runs again, in the same step
that sets the model and effort. If the target has become channel-linked, mirrored or
otherwise out of reach, the pick is dropped and the turn runs on its old settings.
A later call replaces a pick that has not been applied yet. A model the user
picks in the meantime wins over the pending model, and an effort level the user
picks in the meantime wins over the pending level; each is judged on its own.
On codex, where the level is part of the model id, a model the user picks also
wins over the pending level.
The conversation is kept. The target's session restarts on the new settings
when the model changes, when the level changes, or when a codex model id still
carrying an old `[level]` is folded.
`session_read_message` shows the target's current model and reasoning effort
and any pick still pending, so you can tell whether yours took. A pending pick does not survive a
gateway restart.

The tool takes no `mode` and no `agent`. A mode switch could turn on Autopilot
or an auto-approve mode for another session, and an agent switch changes the
memory store the session reads.

Only an idle session takes a pick. If the target has a turn or sub-agents in
flight, the call is refused with `target_busy` ("session busy, model not
changed") and the target keeps its model. A sub-agent refusal names each
running or queued sub-agent by id and state, and says when some could not be
checked. The tool never stops anything itself. To force the change, call
`session_stop`, then retry once the target is idle.

Also refused: `auto` and `Auto (decision model)` (`model_owner_only`), because with the Jev
preview on a slot on `auto` hands each turn's model to Jev routing, which only the
owner may arm; and a read-only relay archive (`relay_archive_read_only`).

A model the target's harness does not serve is refused with `model_rejected`, and
the target keeps its model. The refusal names the model and some of the models the
harness serves. The check uses the model list the harness last sent (for Kiro CLI,
the list the model picker shows): an id that is not on it under any spelling the
session start accepts, and that the model registry does not know, is refused, and
so is an id another harness's list holds. Without such a refusal the target's next
turn would run on the harness's default model. When no list is known yet, or the
target runs on Claude Code, which takes model names and aliases as written, the pick
is accepted. A model that is on the list but that the account cannot run is still
accepted; the target's next turn then runs on the default and its chat says why.

### `session_reload`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title |

Relaunches the target's agent process, the same as **Reload session** in that
tab's menu. A running session builds its tool table once, when its process
starts, so a newly granted or enabled MCP server, an MCP config edit or an
agent-spec fix only reaches it after a reload. The new process re-reads its
agent spec, environment and MCP servers and resumes the same conversation. The
transcript is not rewritten; one reload notice is appended, and it names the
calling session's key so the person reading that tab can see who reloaded it.
A second row follows once the new process is ready, failed to start (with the
error), or will start with the target's next message, unless the target has
already answered a message sent after the notice: that reply then shows how the
agent came back. The agent, model and workspace do not change.

Only sessions you created can be reloaded, whatever kind of session you are.
Only an idle one: a turn running or starting, queued messages, or attached
sub-agents refuse the call with `target_busy` ("session busy, not reloaded")
and nothing is torn down. A sub-agent refusal names each running or queued
sub-agent by id and state, and says when some could not be checked. The tool
never stops anything itself. You cannot reload yourself (`self_target`): the
calling session is mid-turn, and a reload under a running turn would orphan it.
A read-only relay archive is refused with `relay_archive_read_only`.

If the target gains a channel link or otherwise leaves your reach while its
process is being reset, the call answers `target_changed_during_reload`: the
old process is already gone and will start again on the target's next message,
but no reload notice was written.

If the old process fails while shutting down after it was removed, the reload
still counts as done: the notice is written, the process starts again, and the
reply carries a `warning`. A failure before anything was removed answers
`reload_failed`, and nothing was torn down.

### `session_retry`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title |

Re-runs a session's last turn when it failed, the same way the Resume button in
that tab does. The target gets the same recovery row a Resume press leaves, and
its most recent request runs again. No second copy of the user's message is
added, which is the difference from re-sending the prompt with `session_send`.

The target must be idle and its last turn must have failed: it ended in an error
row, or the request got no reply at all. A target whose last turn finished, or
was ended with Stop, is refused with `turn_not_failed`, so this tool cannot make
another session produce a fresh answer on top of a good one. The other refusals
are Resume's own: `slot_running`, `slot_stopping`,
`slot_queue_pending`, `slot_approval_pending`, `slot_subagents_running` and
`slot_empty`. `slot_empty` means there is nothing to continue from: no message, reply
or heartbeat prompt. A long turn whose own request is older than the rows the session
keeps in memory still counts, by its tool calls. If the saved transcript does not show
who sent that request, the continuation runs without a person's authority over session
commands, as a Dashboard card's turn does. After two failed session starts in a row the call is refused too. A third
identical start will not go differently, so the host needs attention first
(the refusal says to restart the gateway). An old relay chat, which ran on a
remote crew and is read-only now, is refused with `relay_archive_read_only`.

The session-control audit line records your session key as the caller, and the
target's own `dashboard_continue` line records `via=session_control`.

### `session_continue`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title |

Hands a session's thread back to its agent, the same way the Continue button in
that tab does. Use it after a gateway restart or a killed process cut a turn
short. Such a turn runs no cleanup, so it leaves no error row and looks
finished, and `session_retry` refuses it with `turn_not_failed`.

The target is sent one of two fixed messages, chosen the same way the button
chooses, and the result's `body` says which:

| `body` | When | What the target is told |
|---|---|---|
| `resumed` | its last turn was interrupted | pick that turn up where it stopped |
| `continued` | its last turn ended cleanly | carry on from there |

There is no prompt argument. To ask for something new, use `session_send`.

The refusals are Continue's own: `slot_running`, `slot_stopping`,
`slot_queue_pending`, `slot_approval_pending`, `slot_subagents_running` and
`slot_empty`. A `slot_subagents_running` refusal, here and from
`session_retry`, names each running or queued sub-agent by id and state, as
`session_reload`'s does. After two failed session starts in a row the call is
refused too, and the refusal says to restart the gateway. An old relay chat is
refused with `relay_archive_read_only`. Target reach is the same as
`session_retry`'s.

The session-control audit line records your session key as the caller and the
`body` that was sent; the target's own `dashboard_continue` line records
`via=session_control`.

### `session_set_color`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title of a session you created; your own session is refused `self_target` |
| `color` | yes | `"0"` to `"6"` for one of the seven palette swatches the sidebar color menu shows, or `"none"` to clear |

Sets the sidebar color, the same thing as picking a swatch from the session's
color menu; a custom hex the person set is cleared. Swatches follow the
viewer's theme. The menu's custom `#rrggbb` cell is not offered here, and any
other value is refused with `invalid_color` and nothing changes. The
transcript, model and any running turn are untouched.

Reach is narrower than `session_stop`'s: only sessions the caller created, for
every caller. The caller itself is refused (`self_target`), and so are a
person's own tabs (`not_creator`), even when session control is switched on
for everyone. Everything else
`authorize_target` refuses stays refused.

### `session_set_note`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title of a session you created; your own session is refused `self_target` |
| `note` | yes | The note text: a short statement of fact |

Leaves a note without starting a turn, through the same code a cron or an app
uses to post a note to a chat. Two things happen: a note line appears in the
target's transcript, labelled as sent by `session_set_note`, and its next turn
reads the same text once as background context from `"session_set_note"`. A running target holds both until its turn
ends. Once written, the line is transcript history like any other note line, so a
history replay carries it. The limits, redaction and reply are that note route's: a
note a running target holds is capped at 4,000 characters (`deferred_note_too_large`),
it holds at most ten notes of any kind (past that the note is refused,
`deferred_notes_full`, and nothing is written), and a session takes at most ten
notes from `session_set_note` into its next turn; past that the line is still
written but its next turn does not read it, and the reply says so.

State facts; do not ask questions. A question rides along as background
context and may be answered on an unrelated turn.

Reach is `session_set_color`'s: only sessions you created, for every caller,
never your own session or the person's tabs, and nothing else `authorize_target`
refuses. If the target is linked or mirrored to a channel before its next turn,
that turn does not take the note as background context; its transcript line stays.

### `session_revive`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | The archived session: its slot key (`chat-7-...`), its `dashboard:<slot>` session key, the transcript name `list_sessions` reports, or its exact title when it is unique among archived sessions |
| `folder` | no | Sidebar folder id or `/`-separated path to file it into once it is live (best-effort; the result's `filed` says whether it happened). Missing path segments are created (`mkdir -p`) |

The mirror of `session_close`: it pulls a history session back up into a live
tab with its full transcript — the same thing as clicking it under Older Sessions at the
bottom of the Sessions list.
Nothing runs until someone sends it a message, so the revived session is idle
and addressable by the key the reply returns: `session_send`,
`session_read_message`, `chat_folder_move_session` and `chat_tag_assign` all
work on it afterwards. Reviving does not transfer ownership — the session keeps
the creator it had — and a session that is already open is refused with its
live key (`target_already_live`) rather than opened twice.

The same containment as the other verbs applies, read from the archived
session's own metadata since there is no live slot yet: same workspace only, no
app-scoped or channel-linked sessions, and an ownership-fenced caller (a crew
member, a scheduled run, an agent-created session) may revive only a session it
created itself. Because the archived metadata line is a file an agent's tools can
edit, that ownership is corroborated against the crew log's session-tree lineage,
which only the gateway writes: a fenced caller's revive is refused
`ownership_unverified` when the lineage is off or names a different parent. The
crew log is on by default (`KIROCREW_CREW_LOG` unset, empty or truthy); a fenced
revive is refused when the log is off, its projection is unseeded, or the session
predates it, since none of those leaves a lineage to check. The person's own sessions are not ownership-gated and are
unaffected. A revive also spends the caller's create budget and per-caller slot
cap (the revived slot is charged to the reviver for the cap while keeping its own
creator) and the global slot cap.

Refusals only a revive gives:

| Code | Meaning |
|---|---|
| `member_thread_target` | The match is a Bot's thread, which is not addressable |
| `folder_not_found` | The `folder` you named does not exist; nothing was revived |
| `creator_slot_cap_reached` | HTTP 409: you already hold the per-caller live-session cap (`session.max_per_creator`, 50 by default). The message says how many you hold and where the owner raises the limit |
| `resume_in_progress` | HTTP 409: the session is being resumed elsewhere. Try again |
| `resume_conflict` | HTTP 409: the session is being deleted. Try again |
| `resume_session_deleted` | HTTP 409: the session was deleted while it was being resumed |
| `reopen_failed` | HTTP 503: the session could not be reopened. Try again |
| `reopen_retention_failed` | HTTP 503: the session's remote workspace is still scheduled for deletion and that could not be cancelled, so it was not reopened. Try again |
| `reopen_rollback_failed` | HTTP 503: the revive was refused but the session's closed mark could not be put back, so it may come back as open. Close it again from the History tab |

### `session_history_list`

| Argument | Required | Meaning |
|---|---|---|
| `folder` | no | Only sessions filed in this folder: an id or `/`-separated path. Resolved read-only; an unknown folder is refused, never created |
| `limit` | no | Most rows to return, 1 to 100 (default 20). The reply says when more exist |

Lists archived sessions newest first, one row each: the slot key `session_revive`
takes, the title, the last activity time and the folder id. Read-only. A row is
listed only when `session_revive` would accept that session for this caller, so
the same containment applies: same workspace, persistent memory mode (incognito
and temporary sessions never appear), no app-scoped, channel-linked or mirrored
sessions, no Bot DM threads or scheduled runs. An ownership-fenced caller
sees only sessions it created, corroborated by the crew-log lineage as for a
revive; with the log off such a caller gets an empty list, not an error. Live
sessions are not listed; `chat_folder_tree` shows those.

### `session_rename`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key, `dashboard:<slot>` key, or exact unique title |
| `title` | yes | New sidebar title, 1 to 200 characters after surrounding whitespace is stripped |

Sets the target's sidebar title through the same code as the sidebar's own
rename. The rename is final: the automatic titler stops refreshing that session,
exactly as after a person renames it by hand. Nothing else about the target
changes, and a running turn keeps running.

The caller may rename itself, or any session `session_stop` would let it act
on. A Bot, a scheduled run, an owner-DM channel session and any
agent-created session reach only the sessions they created, so a person's own
tabs are refused to them (`not_creator`). Archived, scheduled-run, incognito,
app-scoped, channel-linked and mirrored sessions are refused with the same codes
the other session tools use. The scheduled-run refusal (`unattended_target`)
covers the caller too: a cron run's own session is not renamable, even by itself.
An agent without this server renames its own session with the core `chat_rename`
tool instead. It follows the same title rules, works in incognito and temporary
sessions too, renames only on a turn you sent yourself, is not available in a
conductor mode chat or a Bot's own chat, and never replaces a title someone set
by hand. It runs inside the chat turn, so its credential redaction follows the
Settings → Security → Redaction switch, as the rest of the turn does.

A title over 200 characters, an empty title, one made only of invisible
characters, or one containing control characters, text-direction controls or
any other invisible format character (such as a zero-width space, a word joiner
or a soft hyphen), or the blank Braille pattern U+2800 anywhere, is refused
rather than cut down (`invalid_title`). The
zero-width joiner and non-joiner and the tag characters stay allowed, because
emoji sequences, flag emoji and scripts such as Persian need them. The stored title
passes through `_scrub_text`, the scrub the dashboard applies to stored fields.
It redacts credentials, inside URLs too, and a secret split by an
invisible character (such as a zero-width joiner) is still redacted. A title
that redaction lengthens past 200 characters is refused (`invalid_title`)
rather than cut, so a stored title never holds a torn `[REDACTED]` marker.

`session_create` and `session_fork` titles follow the same character rules and
the same scrub. Two things differ, because their title is optional: a blank
title means no title, and a title over 200 characters is cut after the scrub
rather than refused.

If the new title cannot be written to the session's history right away, the call
fails with `title_persist_failed`. The sidebar already shows the new title, and
the session's next save writes it; until then a restart brings back the previous
one. Renaming again with the same title is safe. A call that returns `ok` has
been saved.

### `session_generate_title`

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Session key or exact title of a session you created |

Regenerates the target's sidebar title from its recent transcript. It runs the
code behind the sidebar's "Regenerate title" action, so it costs one model call
on the titling model, and the call waits for that model. The reply carries the
new title, or the current one with a note when the model had nothing better.

The new title replaces the current one, including a title someone set by hand,
exactly as the sidebar action does. It stays an automatic title, so the
background refresh may revise it later. A rename that lands while the model
call runs wins, and the call then reports the title unchanged.

The access check runs again once the model answers, before anything changes. A
target that was closed or replaced meanwhile answers `target_replaced`; one that
became channel-linked or mirrored answers that refusal. Either way the session
keeps its title. The save checks again that the session still holds its key, so
a session closed and reopened during the save also answers `target_replaced`
and the new session's title is left alone. If the history write fails, the
session still shows the new title (its next save writes it) and the call
answers `title_persist_failed` instead of success.

Only sessions the calling session created are reachable (`not_creator`), for
every kind of caller, and never the caller itself (`self_target`). The other
refusals are the ones `session_stop` gets. One call per target every 5 minutes,
counted from when a call is admitted: a repeat inside that window is refused
with `title_rate_limited`. If the tool call times out, the title can still land;
a retry is still refused, because the 5-minute window is longer than the tool's
120-second wait.

## Folders

The sidebar tree the person organizes their sessions in.

| Tool | Arguments | What it does |
|---|---|---|
| `chat_folder_tree` | none | Every folder (id, human path, project dir, default agent, declared steering directories) with the live sessions nested under it, plus an `(unfiled)` group. Listed in **sidebar order**, not alphabetically |
| `chat_folder_create` | `name` (required), `parent` | Create a folder. `parent` is an id or a `/`-separated path; missing segments are created (`mkdir -p`). Omit or pass `root` for top level. Creating never moves anything. An app agent or Bot may nest only under a folder it owns or the folder its own session is filed in. A same-name sibling it owns is reused; any other same-name sibling is refused `409 folder_name_exists` |
| `chat_folder_move` | `folder` (required), `new_parent`, `before`, `after` | Reparent a folder and/or set its position among siblings. Moves everything inside it; cycle-guarded. A move into a parent that already holds a folder of the same name (trimmed, case-folded) is refused (`folder_name_exists`): rename one of them first |
| `chat_folder_update` | `folder` (required), `name`, `icon`, `color` | Rename a folder, set its emoji icon, or set its palette color. Cannot set `project_dir`, `default_agent` or `steering_dirs`; for steering, `propose_change(kind="folder.steering")` asks the person on a change card |
| `chat_folder_move_session` | `session` (required), `folder` | File another live session into a folder, or omit `folder` to unfile it to the top level |
| `chat_folder_delete` | `folder` (required) | Delete an **empty** folder **this session created**. Refused for the person's folders, and while it holds a subfolder, a live session or an archived session |

Read `chat_folder_tree` before you move anything: it renders folders in the order
the person actually sees, which is what makes a `before` / `after` anchor safe to
pick. `before` and `after` are mutually exclusive — one anchor names one
position — and the anchor must be a sibling. With an anchor and no `new_parent`,
the anchor chooses the parent, which is how you reorder a folder without moving
it.

A folder `name` cannot contain `/`: a folder named `A/B` renders identically to
`B` inside `A` and becomes unaddressable by path. Names are capped at 100
characters, checked after credential redaction.

`chat_folder_update` renames a folder and sets its `icon` (one emoji) and
`color` (a folder palette value); an empty string clears either back to the
default. It refuses a name a sibling folder already has, since the two
would be indistinguishable by path. It is metadata only. It cannot set
`project_dir`, `default_agent` or `steering_dirs`, which it refuses as unknown
fields: those settings reach
every future session filed in the folder, changing its working directory, agent
and memory boundary, or its standing instructions, so the person sets them in the
folder settings. An app agent or Bot may update only a folder it created.
Channel agents cannot call it, and neither can any agent in a session linked to a
channel: a resumed `/sessions` pick, a channel mirror, a linked Slack thread, or a
channel-born tab. A resumed conversation keeps the dashboard session's key, so
the folder endpoint checks those links rather than the key, using the same
predicate that gates creating peer sessions, and while one
exists the person renames folders from the sidebar instead. The same check
refuses every other tool that changes the person's sidebar from such a session,
with `channel_reachable_caller`: `chat_folder_create` (and any folder a path
argument would create), `chat_folder_move`, `chat_folder_move_session`,
`chat_tag_create`, `chat_tag_update`, `chat_tag_assign`, `chat_session_pin`,
`chat_tag_column_create`, `chat_tag_column_move` and `session_move_to_column`.

Dispatchers (conductors and Bots) get no folder tool without an approval,
and their guidance does not use them: the person's folders are the person's to
arrange. Ordinary agents keep every folder tool.

Folder moves are metadata only: the session keeps its transcript, its model, and
any running turn. Archived (history) sessions cannot be moved — bring one back
with `session_revive` first.

`chat_folder_delete` is how an agent cleans up after its own work. It removes
only a folder that the calling session created and that has nothing in it.

A folder created through an agent's MCP call records the creating session's key
in `created_by_session`. The person claims the folder, and the field is removed
for good, when they rename, move, restyle or hide it, file a session into it,
open a new chat in it, or nest a folder under it. Collapsing it or dragging its
siblings into a new order does not claim it. A folder the person created, a
same-name folder an agent reused instead of creating, and every folder from
before this field existed carry no mark, so no agent can delete them.

The dashboard checks the mark, subfolders and live sessions in the same locked
step that removes the folder, and refuses rather than unfiling anything. Empty
the folder first with `chat_folder_move` and `chat_folder_move_session`. The
dashboard refuses an app agent or a Bot outright.

## Pinned order

Pinned sessions sit at the top of their folder (or of the top level), in an
order the person sets by dragging them. Dragging an unpinned session onto those
rows pins it in the place it is dropped. The gateway stores that order, so every
browser and every agent sees the same one.

| Tool | Arguments | What it does |
|---|---|---|
| `chat_session_pin_move` | `session` (required), `before`, `after` | Move a pinned session next to another pinned session in the same sidebar group |

Pass exactly one of `before` / `after`, naming a pinned session in the same group.
`chat_folder_tree` lists each group's pinned sessions first, in the order the
sidebar draws them, so read it to pick the anchor. Pinned sessions with no
stored position follow in most-recent-activity order, and the first call
stores that order for every one of them: the person's own sidebar sort lives in
their browser, where the gateway cannot read it. The call only reorders: it
does not pin, unpin, or move a session between folders. The order is the
person's own preference, so an app agent, a Bot, or an agent in a
session a channel can reach is refused; the person can still reorder from the
browser even when that session has a channel link.

## Tags

One shared vocabulary of labels. A **status tag** is what a Trello-style column
filters on, so a session normally carries one at a time.

| Tool | Arguments | What it does |
|---|---|---|
| `chat_tag_list` | none | Every tag's id, name, color, and whether it is a status tag. Read-only |
| `chat_tag_create` | `name` (required), `color`, `status` | Create a tag. `name` matches case-insensitively against existing tags, so calling it for one that exists is a safe no-op |
| `chat_tag_update` | `tag` (required), plus at least one of `name`, `color`, `status` | Rename, recolor, or toggle the status flag |
| `chat_tag_assign` | `session` (required), `add`, `remove` | Add and/or remove tags on a live session |

`chat_tag_assign` is a **delta**: tags you do not name are kept. It is applied
compare-and-set against the tag list the call read, so if the person toggles a
tag at the same moment, the call fails with the current list instead of
overwriting their click — re-read and retry. At least one of `add` / `remove`
must be non-empty, and a tag must already exist.

The agent tag-grants policy (the same one `chat_tag` `set_state` enforces)
applies to `chat_tag_assign` for every non-person caller. A tag the person
**reserved** — a protected grant row with policy `none`, or `add-only` when you
try to remove it — is refused `tag_policy_denied`. A workflow-**status** tag
whose protected identity is missing is refused `status_identity_unprotected` on
add as well as strip, and adding a status tag that would leave the session with
two mutually exclusive states is refused `status_tag_requires_set_state` (drive a
workflow state through `chat_tag` `set_state`, which strips the peer). When the
grants store is unavailable the refusal is `tag_grants_unavailable`. The same
code refuses adding or removing an ordinary label with no grant row while grants
are reduced after a boot quarantine (even once a reseed has been verified),
because such a label may be a lost reservation. It also refuses removing a tag
the session carries that is missing from a vocabulary the gateway could not
fully read at boot. An ordinary
label with no protected row is otherwise yours to apply; a freshly `chat_tag_create`d
status tag stays rowless until the owner adopts it, so it may not be assignable
until then.

Tag names are capped at 60 characters, checked after redaction. **This server can
never delete a tag**, so nothing here can lose a label the person put on a
session. `chat_tag_update` is metadata only: every session carrying the tag keeps
it, and a column filtering on it keeps filtering.

## Board columns

The sidebar board shows one column per tag filter (or live-state lane). The
column list is part of the person's own layout, shared by every session.

| Tool | Arguments | What it does |
|---|---|---|
| `chat_tag_column_list` | none | Every column in board order: id, name, what it filters on. Read-only |
| `chat_tag_column_create` | `name` (required), `tag` (required) | Append a column showing sessions that carry `tag`. A column with the same name and tag is returned instead of duplicated |
| `chat_tag_column_move` | `column` (required), exactly one of `before` / `after` | Move one column next to another. The others keep their order |
| `session_move_to_column` | `session` (required), `column` (required) | Move a live session's card into a column, the same as dragging it there |

`tag`, `column`, `before` and `after` take an id or an exact name. There is
no delete or retag verb: removing a column or changing its filter removes a view
the person built. An app agent and a Bot can list columns but not
write them; the `/api/chat/tag-columns` write endpoints refuse both.

`session_move_to_column` gives the session the one status tag the column
filters on and removes its other status tags; plain labels stay. `session` takes
the same references as `chat_session_pin`. A column that does not filter on
exactly one status tag, or that follows live state, cannot take a card: the tool
answers "Not moved" and writes nothing. With a column that also needs a label
the session lacks (match all), or that excludes the status it gives (match
none), the session still takes that status but the board does not show the card
there: the tool says so and names the column's filter and the tags that keep the
card out. The rules of `chat_tag` `set_state`
hold: the column's status must be one an agent may both add and remove, so a
status the person reserved or made add-only cannot be entered, and one it
cannot remove cannot be left. If the session's tags change between the tool's
read and its write, nothing is written and the tool asks you to call it again.
`column` matches a column name case-insensitively. An app agent moves only
its own sessions and a Bot only a session it owns or created.

## Pins

| Tool | Arguments | What it does |
|---|---|---|
| `chat_session_pin` | `session` (required), `pinned` (required boolean) | Pin (`true`) or unpin (`false`) a live session |

`session` takes the same slot key, `dashboard:<slot>` key or unique exact title
as `chat_folder_move_session`. Asking for the state the session already has
writes nothing and says so. `chat_folder_tree` marks pinned sessions
`[pinned]`. An app agent pins only its own sessions and a Bot only a
session it owns or created; the `PATCH /api/chat/slots/<slot>/pin` endpoint
enforces both. Archived sessions cannot be pinned.

## What you cannot reach

Session control authorizes on the **calling session's identity**, and only a
gateway-issued key counts. Refusals you should expect, by code:

| Code | Meaning |
|---|---|
| `target_not_found` | No open session matches that key or title. A closed tab is out of scope for every verb except session_revive, whose target is precisely an archived session. The message names that way back (session_history_list, then session_revive) in the same words for every target, so it never says whether this one was closed |
| `target_already_live` | session_revive only: the session is open already. The message carries its live key — address it directly |
| `ambiguous_target` | The string matches more than one session across the three forms below. Address it by its session key |
| `title_names_session` | session_rename, session_create, session_fork or chat_rename: the title is exactly another open session's key or transcript name (case-insensitive), which would make that session `ambiguous_target`. A title that only contains a key, or a session's own key as its own title, is accepted. Choose another title |
| `self_target` | A session cannot control itself. session_close and session_release are the exceptions: both accept the caller as the target |
| `not_creator` | The caller is fenced to sessions it created itself (a Bot's DM slot, a scheduled run, and anything either of them created) |
| `workspace_mismatch` | Peers must be in the same workspace — that is the memory boundary. When you are also fenced from the target, the message names that reason too, since moving workspaces would not clear it |
| `ephemeral_target` | Incognito and temporary sessions are not addressable |
| `app_scoped_target` | App-scoped sessions are not addressable, in either direction |
| `unattended_caller` / `unattended_target` | Scheduled runs cannot be controlled; a cron caller reaches only what it created |
| `linked_session_target` / `mirrored_target` | A channel-linked or channel-mirrored session is out of scope — reaching it would cross into a thread other people read |
| `session_control_disabled` | `agent.session_control` is off in config |
| `create_rate_limited` | Per-caller creation budget spent — a fork spends the same budget |
| `target_busy` | Model change and reload: the target has a turn, queued messages (reload) or sub-agents in flight, so nothing was changed |
| `target_changed_during_reload` | Reload: the target left your reach while its process was being reset. The process was reset; no reload notice was written |
| `reload_failed` | Reload: the teardown failed before the target's process was removed. Nothing was torn down |
| `invalid_broadcast_mode` | `session_broadcast` needs `mode` to be `queue` or `steer`; there is no default |
| `caller_changed_mid_broadcast` | The calling session moved workspace while a broadcast was in flight, so its per-target report is withheld. The deliveries already happened — do not re-send |
| `too_many_targets` | A broadcast reaches at most 50 sessions. Refused, never truncated — name a subset |
| `target_required` | The broadcast selected no session. Name the sessions, or pass `all: true`. Leaving the target list out, or sending an empty one, reaches nobody |
| `audience_conflict` | The broadcast named sessions and also passed `all: true`. Pass one of the two |
| `delivery_timeout` | One target exceeded its per-delivery bound, so the broadcast cancelled that call and continued. Re-send only when the row says the hand-over await was never entered (the hand-over was not reached). Inside or after the hand-over await the outcome is unknown: do not re-send. Pending or queued text may still run: never re-send. An unavailable original slot means the outcome is unknown and the row advises neither action. No case claims delivery or certain execution |
| `caller_unidentified` | The calling session could not be resolved from the connection, so nothing was done |
| `caller_changed_mid_read` | session_status: the calling session moved workspace while its roster was read. Call again |
| `linked_session_caller` / `mirrored_caller` | session_create from a channel-linked or channel-mirrored session. A Discord or Telegram owner DM is exempt, and so is a dashboard chat whose Slack link is a thread the gateway itself opened in the owner's Slack DM; the refusal names which fact withheld the exemption. After a gateway restart, send one message in the Discord or Telegram DM first |
| `memory_delegation_denied` | HTTP 403: session_create named a Bot's agent the caller may not bind (a cron, a fenced deputy, a peer member, a member thread on the shared store naming a member with private memory). The member's memory binding cannot be changed in Settings. Re-send with `agent_kind: "template"` to run that name's shared template on your own memory (a `kirocrew-worker` needs no memory of its own), or ask the owner to make the create from their own tab. The tool reply says the same |
| `agent_kind_requires_agent` | `agent_kind` was given without `agent`. The namespace qualifies an explicit selection, not an inherited caller agent |
| `invalid_agent_kind` | `agent_kind` is not `template`, the one value it takes |
| `model_owner_only` | HTTP 403: `auto` and **Auto (decision model)** can only be picked by the owner from the model picker |
| `model_rejected` | The model id is missing, malformed, looks like a credential, or is one the target's backend would refuse |
| `effort_rejected` | session_create or session_set_model: `reasoning_effort` is not one of the five standard levels (low, medium, high, xhigh, max). On session_set_model `""` is refused too; set it from the target's effort dropdown |
| `target_replaced` | HTTP 409: the target was replaced by another session under the same key while the call ran (or, for title generation, closed); nothing was changed. Try again |
| `title_rate_limited` | HTTP 429, title generation only: that target's title was generated less than 5 minutes ago |
| `invalid_field_type` | An argument had the wrong type (for example a broadcast target list that is not a list of strings) |

Two argument checks answer from the HTTP layer instead: `message_required` when
`session_send` or `session_broadcast` gets an empty `message`, and
`target_too_long` when a broadcast target name exceeds the length cap (pass a
session key instead).

`target` resolves three ways, all of them checked before any answer: the slot
key (`chat-7`), the transcript name `list_sessions` prints
(`dashboard_chat-7`), and the session's exact title, matched
case-insensitively. A string that matches two DIFFERENT sessions across those
forms is refused rather than guessed at — `session_stop` discards a live turn's
work, so picking the wrong conversation is the one outcome resolution must never
produce. Pass the key when a title might collide.

A **spawned subagent has no gateway-issued key of its own**, so every
session-control tool refuses it: its identity would resolve to its parent slot,
handing it the parent's authority. Drive sessions from a real session, not from
inside a subagent.

An agent in a **Persistent Agent Channel** (the multi-agent channel in
`src/kiro_crew/channel.py`) is blocked from every session tool by
`CHANNEL_AGENT_BLOCKED_TOOLS`.
Reading a dashboard transcript would pull a private conversation into a channel
other humans can see, and sending would run channel text as a turn inside it.
`chat_session_pin` and `chat_session_pin_move` are blocked there too, because
they rearrange the person's sidebar the same way `session_adopt` and
`session_release` do. Each tool also refuses a `channel:` caller itself,
before listing any session, so an auto-approved call that never reaches the
permission prompt is still refused.
`chat_tag_column_create`, `chat_tag_column_move` and `session_move_to_column`
are blocked and refused at dispatch in the same way, because they rearrange the
person's board.
`session_broadcast` is blocked for that reason multiplied by the fleet, and
`session_status` because its rows carry other sessions' titles — the names of the
user's private work, in front of whoever is in the thread, and `crew_list` for the same reason: it names the person's machines and their agents, as `worker_capabilities` names their MCP servers.

A session linked to a messaging thread (Slack, Telegram, Discord and the rest)
is refused when it calls `session_create`: `linked_session_caller`, or
`mirrored_caller` when it mirrors to a channel. One exemption lets the owner run a conductor from a phone:
a **Discord or Telegram 1:1 DM** with the channel's single configured owner may
create sessions and drive the ones it created. A thread, group, or a
DM whose mirror points anywhere else gets no exemption. Right after a gateway
restart the DM's origin is not on record yet: send one message in the DM, then
retry.

Slack gets the same exemption in one case: a dashboard chat whose Slack link is
a new thread the gateway itself opened in the owner's Slack DM. The gateway
opens such a thread when `slack.auto_link_sessions` links a chat on its first
message, or when you use Connect to Slack without choosing a channel. The
exemption holds only while that link stands. A link made before the upgrade, a
link to an existing thread, a channel thread, or any relink is not exempt. To
get the exemption, start a new chat or reconnect the chat in your Slack DM.
Connect to Slack therefore refuses to link a Conductor chat to a channel or to an
existing thread (`conductor_needs_owner_dm`) and saves no link:
choose Direct Message to link it. An existing link is reused only while it is
still the gateway's verified owner-DM anchor; a pre-upgrade channel link is
refused with an unlink-first instruction instead of a false "continuing here".
An unattended `cron-` or `workflow-` tab is refused before a DM is opened, because
session control excludes it before reading the owner-DM mark (`conductor_unattended`).
This check applies to no other chat.

### Switches and ceilings

| Knob | Default | Effect |
|---|---|---|
| `agent.session_control` | `true` | The whole surface. Turn it off to withdraw the capability from every agent at once without editing a spec, except Bot DM sessions and the owner's own-tab Conductor, which keep driving workers they created unless `agent.member_dispatch` is also off. Switch it in Settings > Developer > Feature Previews > Session control; a change applies on the next call, running sessions included |
| `agent.session_manager_chain` | `false` | Let a session reach the whole line of sessions under it through `session_handoff`, and hand a closed manager's sessions up |
| `agent.member_dispatch` | `true` | A Bot's DM session, and the Conductor in the owner's own dashboard tab, drive workers they created even when session control is off. Turn it off to put both back under the switch |
| `agent.crew_panel` | `true` | A Bot publishes its own webview, shown on the **Dashboard** tab of its thread on the Bots page. Its own mount and its own switch, so withdrawing session control leaves the drawer alone and withdrawing the drawer leaves session control alone |

Rate limits are per caller, per verb, over a 300-second window: **20** session
creates (forks included), **10** folder creates, **10** tag creates, **10** board-column creates. Capacity ceilings sit behind
them: 500 live sessions, 50 per creator, 500 folders. The per-creator number is
the default of `session.max_per_creator`: the owner raises it, up to 450, in
Settings > Chat > Sessions > Sessions per creator, and the change applies to
the next create with no restart. An agent can only propose the change on a
card that you apply.

A Bot also has its own limit: how many of its own worker sessions may be open
at once (`max_workers` on its record, 1 to 32; 0, the default, sets no limit,
also while the Bot's workers can conduct, `worker_conducts` on its record and
**Workers can conduct** on its settings page).
Its own worker sessions are the ones that run on its worker template. Its owner
sets it on the Bot's settings page under **Workers at once**; no Bot tool can
change it. Those worker sessions are not all it counts: it counts every open
session that runs as the Bot and that an agent opened with `session_create`,
`session_revive` or `session_fork`: its worker sessions, and the sessions they
open on another template or as the Bot itself, at any depth. The Bot's own chat, the chats you open, and sessions that
do not run as a Bot are not counted. A call that would leave one more of those
sessions open past the limit is refused with `bot_worker_cap_reached` (HTTP
409), and nothing is created. Runs started with `spawn_run` or
`spawn_sub_agents` are not counted: `agent.max_subagents` bounds them (a spawn
past it waits in the queue), and so does the spawn depth limit. A session keeps
its seat until it is closed, even after its work is done: close one that has
finished (`session_close`), then try again. If more sessions are already open
than the limit allows (for example, it was lowered while they were open), the
refusal says how many to close.

## Combining two chats

There is no Combine button. Two chats are combined by one of them, the
**giver**, handing its context to a fork of the other, the **taker**, with the
tools above. The giver curates what to pass on instead of pasting a transcript,
so the result costs the taker a few turns, not the giver's whole history.

The person starts it by asking in the giver chat, for example: *"Combine what
you know into `chat-3`. Fork it and tell the fork what it needs."* The giver
then runs:

1. `session_fork(source=<taker>, title="Merged: …")` — a new third session
   holding a copy of the taker's transcript. Both source chats stay as they are.
2. `session_send(target=<fork>, message=…)` — the giver introduces itself and
   hands over the first part of what it judges relevant. The fork reads it as a
   user turn tagged with the giver's session.
3. `session_read_message(target=<fork>, since=…)` — read the reply, answer its
   questions, and send the next part. Repeat 2 and 3 until nothing relevant is
   left, then tell the person the fork's key.

To combine more than two chats, combine pairwise: a merged session is an
ordinary session, so it can be the `source` of the next fork. Nothing automates
the tree; each merge is one giver running the three steps.

What carries over is **conversation only**:

- The fork is bound to the **taker's** agent, model and memory store (see
  `session_fork` above). Nothing is copied from the giver's memory store or
  lessons, and no tool does that.
- What the giver writes in its messages becomes part of the fork's transcript,
  so anything it shares is readable there, under the taker's memory boundary.
  Hand over the work, not secrets or another store's private notes.
- Two chats on the same agent already share one memory store, so for them
  conversation is the only thing that was ever separate.

The giver's agent must mount `kirocrew-dashboard` (see the top of this page).
The usual reach rules apply, because forking is a read of the taker: same
workspace, a source that is not incognito, temporary, app-scoped or
channel-linked, and a giver that is an eligible creator. A Bot's DM
session reaches only sessions it created, so it cannot be the giver for an
unrelated chat.

## This or `spawn_run`?

Both run work in parallel. They differ in who owns the result and whether the
person can see it happening.

| | Session control | `spawn_run` |
|---|---|---|
| Where the work lives | A real session in the user's sidebar | A background subagent process |
| Visibility | The person reads, steers and takes over the tab | A completion event injected into your turn |
| Lifetime | Until closed; survives your session ending | Bounded by the spawn timeout |
| Two-way traffic | `session_send` in, `session_read_message` out, any number of rounds | Task in, result out; `spawn_steer` for one injection |
| Nesting | A created session can create its own | A subagent can spawn its own, tracked apart from the parent's wave |
| Cost of a mistake | A tab the person can inspect and stop | A run you re-do |
| Reach for it when | A workstream needs its own identity, a long life, or the person's oversight | You need fan-out, distillation of a large input, or a blind second opinion |

Rule of thumb: **`spawn_run` for answers, session control for workstreams.** A
parallel code review is a spawn. A worker that will grind for an hour, report,
get corrected, and report again is a session.

## Related

- [Subagents & parallel work](subagents.md) — `spawn_run` and when to delegate
- [Dashboard](dashboard.md) — the sidebar, tabs and queued messages these tools write to
- [Monitor loops](monitor-loops.md) — the `wait`-then-read shape a watcher uses
- [Configuration](configuration.md) — where `agent.session_control` lives
