# Slack Integration

Kiro Crew connects to Slack via Socket Mode. You interact with it through DMs
or in channels where the bot is present.

## Activation Modes

Slack interaction is restricted to the owner — see [Access control](#access-control).

Each channel can have a different activation mode:

| Mode | Behavior | Default for |
|------|----------|-------------|
| `always` | Process every message from allowed users | DMs |
| `mention` | Only respond when @mentioned; continue in thread replies | Group channels |
| `observe` | Passively record messages; respond only when @mentioned (full context) | — |
| `off` | Ignore all messages | — |
| `review` | Draft each reply and show it to the owner as a private draft to send or edit, instead of posting it | — |

Set per-channel: `!channel always` / `!channel mention` / `!channel observe` / `!channel review` / `!channel off`

A channel's entry can also decide whether its replies post the model's thinking. Once
the channel has an entry (any `!channel` mode above creates one),
`kirocrew config set slack.channels.<id>.show_thinking true` (or `false`) wins over
`slack.show_thinking` in that channel; a channel without the key follows
`slack.show_thinking`. For a channel with no entry yet the command stops with
`Unknown key` and changes nothing. It applies from the next message, with no restart.

## Owner Commands

Only the owner (set via `KIROCREW_OWNER_ID`) can use these:

| Command | Description |
|---------|-------------|
| `!yolo` / `!yolo on/off/renew` | Show, toggle, or renew auto-approve for tool calls. `on` is refused while the dashboard shows YOLO as off; with YOLO set to per chat in Settings > Security it covers this channel only. See "Tool Approval Flow" below |
| `!trust` / `!trust off` / `!trust status` | Put this thread's session on Trust (it stops asking), take it off, or show it. A shared user's covers their own messages only. See "Trust one thread" below |
| `!agent <name>` | Switch to a different agent globally |
| `!agent off` | Switch back to default kirocrew agent |
| `!ta <name>` | Set agent for this thread only |
| `!ta off` | Remove thread agent override |
| `!ta` | Show the current thread agent |
| `/agent <name>` | Same as `!ta <name>` (type a space first if Slack offers it as a slash command) |
| `!channel` | One line: who answers this channel now, and its activation mode |
| `!channel always/mention/observe/review/off` | Set channel activation mode |
| `!channel agent <name/off>` | Set per-channel agent override; a Crew Bot's name runs the whole channel as that Bot, one session per thread. For a Bot the owner's reply adds how to have the Bot's own chat answer instead (`!channel agent off`, then `!channel bot <name>`). A shared user may use it with a Crew Bot's name or `off` (see "Sharing Slack access") |
| `!channel bot <name/off>` | Owner only. One Bot answers every thread in this channel in its own chat, so all of it shows on the Bots page; each reply goes to the thread it answers. The Bot's chat must be open. While it or a helper it started is working for one thread, a message in another thread is asked to wait. Anything the Bot says with no channel message behind it (typed on the dashboard, a check-in, a late helper report) posts to the last thread it answered. A thread that joined another Bot's chat with `!bot <name>` before keeps that chat, and `!bot off` there still leaves it. A `!temporary` or `!incognito` thread keeps its own private session and stays out of the Bot's chat (the same holds with a Channel Conductor). In the thread the Bot is answering right now those two are refused: start a new thread for them |
| `!channel conductor on/off` | Owner only. One Conductor chat answers every thread in this channel and sends work to workers, like a Conductor thread; each reply goes to the thread it answers, and only the owner's messages reach it. Needs Conductor threads on (and, in a public channel, the public-channel opt-in). `off` ends it; its chat stays on the dashboard |
| `!project <path>` / `!project off` | Set or clear the project whose `.kiro` agents `!ta` can find in this thread (does not change the working directory); bare `!project` shows it |
| `!voice on/off` | Speak this thread's answers as well as typing them |
| `!voice global on/off` | On: voice replies in every thread. Off: only in threads that ran `!voice on` (or set a voice, engine, speed or pitch), plus replies to voice memos if you set `voice_reply.auto_reply_to_voice` to `true`. Saved, so a restart keeps it; bare `!voice global` toggles it |
| `!link-to-dashboard` | Import this thread's history into a dashboard session and link it |
| `!restart` | Same as `/kirocrew restart` |

`slack.allowed_users` in config has no effect. To let another person use the bot,
see "Access control" below.

The `!` commands still work. `!yolo`, `!agent`, `!dashboard` and `!restart` are
deprecated in favour of their `/kirocrew` slash commands below, and each use posts a
short note naming the slash form. `!ta`, `!stop`, `!link-to-dashboard` and `!voice`
are not: they act on the thread they are typed in, which a slash command cannot name,
and `!voice global on/off` works when the `/kirocrew` command is turned off. `!channel`
is not either: `/kirocrew channels` sets a channel's activation and agent, but not
its Bot, its Conductor or the bare `!channel` status line.

## Commands for All Allowed Users

| Command | Description |
|---------|-------------|
| `!dashboard` | Get a presigned dashboard link (DM'd to you) |
| `!dashboard 2h` | Dashboard link with custom duration (max 20h) |
| `!title <text>` | Set this thread's title (up to 80 characters) |
| `!stop` | Force-halt the current agent turn in this thread. Bypasses the per-session semaphore and cancels the active task. See "Emergency Stop" below |
| `!jobs` / `!jobs stop <id>` / `!jobs stop all` | List this thread's background jobs, stop one, or stop every running one. It is answered at once, even while a turn runs in the thread, and does not stop that turn; one sent with `!queue`, `!temporary` or `!incognito` waits for the turn, as other commands do. In a thread linked to a dashboard chat it runs nothing and says the jobs are in that chat's Background tasks panel. A job runs for at most 2 hours; then Kiro Crew stops it and says so in the thread. A thread whose session started with jobs off gets the same "no background jobs" reply as a thread with none. The people who may send `!stop` may send it, in a channel the channels policy allows |
| `!steer <msg>` | While a reply is running, fold `<msg>` into it now. See "Messages sent while a reply runs" below |
| `!queue <msg>` | While a reply is running, answer `<msg>` after it finishes |

## Keyword Commands

Available to all allowed users (no `!` prefix needed):

| Command | Description |
|---------|-------------|
| `status` | Show runtime stats (uptime, sessions, crons, lessons) |
| `ping` | Auto-reply with `pong` |
| `cron list` | List all scheduled cron jobs |
| `cron remove <id>` | Remove a cron job (`cron remove all` removes every job) |
| `cron pause <id>` | Pause a cron job |
| `cron resume <id>` | Resume a paused cron job |
| `spawn <task>` (or `bg <task>`) | Spawn a background subagent |
| `spawn list` (or `spawn status`) | List running subagents |
| `task run <path>` | Run an autonomous task from a spec file (`project run` is an alias; a bare `run <path>` is not a command) |
| `task run status` | Check task runner status |
| `task run cancel` | Cancel the running task |
| `sessions` | In a DM with the bot: list recent dashboard sessions with resume buttons, newest by your last message; `slack.sessions_limit` rows (default 10, at most 17). Anywhere else the bot answers "Type `sessions` in a DM with me." and posts no list |
| `!compact` | Manually trigger context compaction |
| `!incognito <msg>` | Send message in incognito mode (reads memory, blocks writes) |
| `!temporary <msg>` | Send message in temporary mode (blocks both reads and writes) |

## Slash Commands

| Command | Description |
|---------|-------------|
| `/kirocrew dashboard` | Same as `!dashboard` |
| `/kirocrew agent` | Switch the active agent |
| `/kirocrew bot` | List Crew Bots, each by the key you type and the name the dashboard's Bots page shows (the first Bot reads `` `mate` (Bot) `` until you rename it); either one names it. The reserved `default` agent is not in the list. Slack runs no slash command in a thread, so send `!bot <name>` as a thread's first message to run that thread as a Bot |
| `/kirocrew conductor <goal>` | The owner, or a shared user (`slack.shared_access`). Post the goal as a new message here and make its thread a Conductor thread: one way, only the owner's and shared users' messages reach it, workers show as status. In an existing thread, send `!conductor [goal]` instead. Off until Conductor threads are turned on. With the `canvases:write` scope granted, a channel's Conductor threads also keep their work in progress in one canvas, **Conductor work board**, a tab of the channel that each thread's board links |
| `/kirocrew voice` | Configure TTS voice settings |
| `/kirocrew yolo` | Same as `!yolo` |
| `/kirocrew config` | Edit the tracked-channel list (owner only); its user half is inert |
| `/kirocrew users` | One line that says where the owner adds people: the dashboard's sharing page (see "Access control") |
| `/kirocrew channels` | Manage tracked channels |
| `/kirocrew sessions` | List recent sessions, ranked like `sessions` and capped by `slack.sessions_limit` (default 10, at most 17) |
| `/kirocrew status` | Show runtime stats |
| `/kirocrew restart` | Restart the gateway (owner only) |

## Tool Approval Flow

When Kiro Crew needs to run a tool (file write, bash command, etc.):

1. **Auto mode** (default, `agent.approval_mode: "auto"`): approves every tool
   call the tool gate allows, with no buttons. `!yolo on` switches a gateway
   set to interactive to it, and `!yolo off` switches back. While YOLO is off
   in the dashboard, as it is by default, `!yolo on` is refused; turn YOLO on in
   Settings > Security first. A `--slack-only` gateway has no Settings page and takes `!yolo on`.
2. **Interactive mode** (opt in with `agent.approval_mode: "interactive"`, which
   applies with no restart, or start with `kirocrew gateway --approval interactive`): posts
   Approve / Trust session / Deny buttons. For a request that takes a reason,
   socket mode adds **Deny with reason**, which opens a box for one; relay mode
   cannot open it, so it shows Deny alone. A channel in `review` mode, or a
   gateway with `messaging.use_transport` off, uses the older card instead:
   Approve / Trust session (DMs only) / Reject, with no reason button
3. In interactive mode, a prompt nobody clicks is auto-rejected after
   `agent.tool_approval_timeout_secs` (default 600 seconds). Discord reads the
   same setting; the other four channels that prompt at all wait five minutes,
   and four channels do not prompt. See [Channel capabilities](channel-capabilities.md).
4. In interactive mode, "Trust session" approves all remaining tools for that session

### Trust one thread

`!trust` puts the thread you type it in on Trust before any tool asks. Its tools
then run without a prompt; the deny list, sensitive paths and your organization's
policy still refuse what they refuse. A
[cloud command that cannot be undone](blocked-commands.md#cloud-commands-that-ask-once)
still asks each time, unless `!yolo` is on. The owner and shared users may use it, in DMs
and channel threads. `!trust off` turns it off, and `status` in place of `off` shows it.

The grant covers that one thread's session and lasts until `!trust off` or a gateway
restart. In a channel thread it covers the turns of everyone on the allowlist, not
only yours. A shared user's turn in a trusted thread still asks. Sent while the thread
is working, `!trust` and `!trust off` wait for that turn to end; `!stop` ends it now.
Helper agents the thread starts still ask.

A shared user may type it too, with a narrower result. It covers only the messages
that person sends there: the owner's messages and other shared users' messages still
ask, and helper agents still ask. `off` and `status` act on their own grant only. It
needs something running, so send a message first. It lasts as long as that running
session does: it ends when the thread moves to another agent or Bot, when the session
is reset, restarted or closed after a long idle, when the owner turns it off in the
thread, when the person leaves shared access, and on a gateway restart. A compaction
or a cleared conversation that keeps the session leaves it on, as it leaves the
owner's on. It never outlasts the owner's own grant in the same thread. In a DM
that runs as one conversation it covers the whole DM.

If the thread's dashboard tab is on Trust (from the card's "Trust session" button),
`!trust off` leaves that tab's Trust alone and says so. Its tools and helper agents
may still run without asking. Set that tab to Normal in its approval picker.

A Slack Code channel has its own setting: use `/kirocrew approval trust` there. A
Conductor thread has its own too: set it from the conductor's chat in the dashboard.
With Trust on, a shared user's turn in a Conductor thread asks only for a cloud command
that cannot be undone, and a yes there covers that one call.
A thread linked to a dashboard chat follows that
chat: set Trust in the chat's approval picker. The same holds in every thread of a
channel that a Channel Bot or Channel Conductor answers: the command turns nothing
on there, and its `off` and `status` forms still work.

Approval buttons appear in both Slack and the dashboard. Approving in either
place resolves both.

## Emergency Stop

When Kiro Crew is executing and you need to halt it immediately, type `!stop`
in the thread where the agent is running.

`!stop` is intercepted before the per-session semaphore in the Slack event
handler, so it acts even when the agent is mid-tool-call or mid-stream.
The active asyncio task is cancelled, your own queued messages for that
session are dropped (including any not-yet-dispatched attachments), and the
session is reset. For a `!stop` sent as a message in the thread, messages
other members of the thread have queued stay queued and are answered in
order once the turn stops: everybody in a thread shares its session, so that
stop only withdraws what its caller sent. A stop that escalates to a hard
stop, and **Kill Now**, still tear the session down with its whole queue,
every member's messages included. Three
answers, one per outcome: "⏹ Execution stopped." when the turn stopped
cooperatively, "⛔ Execution stopped — session reset." when it had to be
escalated to a hard stop, and "Nothing running." when no turn was active.

Authorization: owner and allowed users. Unauthorized callers get
"⛔ Not authorized." and an audit log entry under `slack.stop_command`.

## Messages sent while a reply runs

A message you send while the agent is still replying is folded into that reply
(a steer) by default, and gets a ↪ (`:arrow_right_hook:`) reaction. This holds
in thread replies, DMs and threads linked to a dashboard chat. Put `!queue` in
front of the message to have it answered after the reply finishes instead; it
gets an ⏳ reaction. `!steer <msg>` forces a steer. Set `messaging.queue_mode`
to `queue` to make queueing the default, as on Discord and Telegram. When the
session is idle, both prefixes are dropped and the message just starts a turn.
A steered message is saved in the conversation's history, after the message the
reply answers and before the reply.

A message that cannot be steered is queued: it carries files
or a voice memo, it comes from a shared user or a trusted bot, the running reply
answers a shared user's message (they approve its tool prompts, so it takes
nobody else's words), the reply was opened by a button click (an OPTIONS choice,
an `action::` button, a forwarded message or a review revision), the reply runs
on the native handler
(`messaging.use_transport: false`), the backend has no
steer, a `!stop` is still settling, the channel is in `review` mode, an earlier
message is already queued, or the reply ended just as the message arrived. In a
single-session DM, a message in another thread, or at the root while a thread's
reply runs, is queued so it is answered where you sent it. A
`!` command other than `!stop` and `!jobs`, a message with `!temporary` or `!incognito`, a keyword
command (`status`, `sessions`, `spawn`, `cron`) and a message a hook answers are
queued too, so they run as commands after the reply instead of reaching the
agent as text. If a failed steer into the thread's own session may already have
reached the backend, it is not sent again, and no ↪ reaction claims confirmed
delivery. A lone `!queue` or `!steer` with no message is answered with a hint and
runs nothing. In a linked dashboard thread, the hand-off queues a steer that
does not land, and a message sent while a shared user's reply runs there is
queued. If the chat's reply ended during the hand-off, the message starts its
own turn. If the slot can no longer take it during the hand-off or its
queue is full, a refusal is posted in the thread and the message is not queued.

## Streaming

Responses stream in real-time via progressive Slack message edits. A cursor
(▍) shows during streaming. Tool calls appear inline by name.

When you send a message the bot picks up in the thread while a turn is still
running its steps, the next step continues in a new message below yours, so the
latest thing in the thread is what the agent is doing now. A step that was
running is closed above with "continues below". Once the reply itself is being
written it stays in one message, above yours.

With `slack.reactions_enabled` on, where Slack shows the bot's native thread status
("is working on your request") your message gets no reaction; elsewhere it gets 👀
while it is answered, removed when the reply lands (the reply is the done signal).
A failed turn gets 😱.

After each reply a small "Finished in 23s · ctx 8%" line shows how long the turn
took and how full the context is. Set `slack.show_timing_footer` to `false` to hide
it from the next reply on; choice buttons and the Link to Dashboard button still post.

In a DM, each top-level message starts a new chat, answered in a thread under it.
The first answer of that thread ends with "Reply in this thread to continue. A new
message starts a new chat.", also with the timing line hidden. With
`slack.dm_single_session` on the whole DM is one chat and the line is not shown.
The line needs `messaging.use_transport` (on by default).

## File attachments

Slack ingests attachments on incoming messages and can upload local image references from completed replies, including a scheduled cron's result posted to Slack: an `![alt](/abs/path.png)` the reply embeds is uploaded as a native image into the same thread, limited to files inside the session's workspace. Outbound uploads are limited to 10 files, 10 MiB per file, and 25 MiB total per reply. A reference that cannot be sent is named in a short note in the thread rather than dropped.

## DM Sessions

By default a session is scoped to a Slack **thread**, so every top-level message
in a DM starts a fresh session and replies arrive as threaded replies. To keep
one conversation, reply in the thread.

Set `slack.dm_single_session` to `true` to treat each 1:1 DM as one continuous
session instead: every message in that DM continues the same conversation, and a
top-level reply posts at channel root so the DM reads as a normal chat. A
threaded reply joins that same conversation too — in a 1:1 DM a thread is usually
a layout choice, not a new topic — while the answer still lands inside the thread
you asked in. Group channels and group DMs are unaffected.

The setting applies only on the default messaging transport
(`messaging.use_transport`, on by default) and never in a DM set to `review` mode;
there, each top-level DM message still starts its own thread session.

Off by default, because turning it on routes your next DM to a different session
than the previous one. Existing threads keep working either way.

A button on the bot's Home tab whose `action_id` starts with `options_choice_`
followed by a name rather than a bare number and does not contain `_done_`, and
whose `value` starts with `action::`, starts a new thread in your DM with the
bot, with the button's label as its first message. Such a turn does not join the
DM's one session when `slack.dm_single_session` is on, and `!stop` or Slack's Stop
button in its thread still stops it. A Home tab button is never marked as clicked,
so each click starts another thread.

## Auto-connect new dashboard sessions

Every dashboard session can be mirrored into a Slack thread from its session
actions menu: the **Connect to Slack** rows offer your bot DM and each channel the
bot can post in. Turn on **Connect new sessions to Slack automatically** at
`/settings/channels/slack` (`slack.auto_link_sessions`) and the dashboard does that
for you: the thread opens when a new session sends its first message, so you can
follow and reply to it from Slack without clicking the row each time. A tab you
open and abandon leaves nothing behind, because nothing is posted until the first
message.

The automatic thread always opens in your DM with the bot, which only you can
read. To mirror a session into a channel instead, use the **Connect to Slack**
rows in its session actions menu.

Only sessions a person starts in the dashboard qualify. Sessions started by cron
jobs, apps, sub-agents or another channel, incognito and temporary sessions, and
sessions that already existed when the setting was turned on are left alone. A
session connected this way behaves exactly like one connected by hand: pause
replies to Slack, unlink it from Slack, or reply in the thread as usual. It stays where it is in the
sidebar: the **File sessions in a different folder** setting below applies only to
conversations that start in Slack. If Slack is slow when the first message is
sent, the thread still opens and picks up from the next message; if Slack cannot
be reached, the session simply stays unconnected, and you can connect it from the
session actions menu later.

Off by default. Applies to the next new session with no restart.

## Slack conversations in the session list

Conversations that start in Slack (threads, DMs and channel mentions) stay out of
the dashboard's session list by default. Turn on **Show Slack conversations in the
session list** at `/settings/channels/slack` (`slack.show_in_session_list`) to list
them next to your other sessions, so you can read or continue one from either side.
While they are listed and **File sessions in a different folder** is off, new ones go into a
top-level **Slack** folder, created the first time one arrives (and again if you
delete it). A folder you name under **File sessions in a different folder** is used instead. If
two top-level folders are named **Slack**, or the folder cannot be created, new
conversations stay unfiled. Conversations already in the sidebar keep their place.

The setting changes the list only:

- The conversations keep working in Slack exactly as before.
- They stay in History and search. Open one from there, from a notification or
  from a link, and it shows in the main pane with its row while it is the open
  session.
- One waiting on your approval or answer keeps its row until you answer, and
  hidden conversations add nothing to unread counts.
- Nothing is closed, archived or deleted. Turn the setting on and they are
  listed, including conversations that started while it was off.
- Sessions you start in the dashboard and connect to Slack, and Slack code
  channel sessions with their helper agents, are always listed and are never
  filed in the **Slack** folder.

Off by default. Before this default, Slack conversations were listed; if the
setting was never saved, they leave the list after the upgrade. Saving the Slack
settings page on an earlier release stored it as on, so those installs keep
listing them, and new ones go into the **Slack** folder. Turn it on or off here
to choose. Applies when saved, with no restart. The separate
`dashboard.surface_channel_sessions` setting stops every messaging channel's
conversations from being added to the session list at the next restart; this
one is for Slack only and takes effect at once.

## OPTIONS Buttons

When Kiro Crew presents choices, each one is a button: one click sends that
choice back to the conversation, as an answer and never as a command. In a
thread linked to a dashboard session the choice reaches the agent word for word:
an `@prompt`, `$skill` or quick-prompt name in it is not expanded. To send several at once, tap **Choose several…**
at the end of the card, then tick them in the dialog and press Send. Once a
card is answered its buttons give way to a line saying who chose what and when;
a later click on it only gets a private "Already answered". A message you type
while a choice is being answered is not steered into that reply (it answers a
click, not a message of yours); it waits with ⏳ and is answered once that reply
ends.

## Access control

By default Kiro Crew on Slack answers the bot owner (`KIROCREW_OWNER_ID`) and nobody
else. Anyone else who writes to it is told, in a message only they see, who the owner
is and where the owner adds people. `slack.allowed_users` and `slack.open_channels`
stay inert, and stale allowlist entries are pruned at startup.

### Sharing Slack access

The owner can let other people use the bot: Settings → Messaging Channels → Slack →
**Share Slack access**, or `slack.shared_access` in config. It is off by default.

Anyone on the list acts **as the owner**. Their turns run with the owner's files,
Git and cloud credentials and connected tools, and they can see and act in any
Slack thread they are part of. Through the agent's own tools they can also read
the owner's other conversations and this Crew's saved memory, and change what
this Crew remembers (lessons and memories feed the owner's later sessions too). The agent's
own cron, task and spawn tools also still run as the owner in their turns, even
though the `run` and cron keywords are refused to them, and a schedule they set
up that way keeps running as the owner after they are removed: to stop one, open
**Schedule** in the dashboard and delete it. Only add people you trust. While
sharing is off, the page shows a short form of this warning. Turning the switch on
needs an explicit confirm that shows all of it, and it stays on the page while
sharing is on. With
`verify_with_slack` on, the page doesn't turn it on while anyone on the list isn't
confirmed by Slack: remove them, or fix what their row says, first.

- **Who counts.** By default (`slack.shared_access.verify_with_slack` is
  `false`) every well-formed member ID on the list counts, except the owner's own.
  A config that already shared access before the key existed (`enabled: true`, no
  `verify_with_slack`) has `true` written on its first load, so an upgrade keeps
  Slack's check; to go list-only, set the key to `false`. Turning sharing on in the
  dashboard stores `false`.
  Slack is not asked, so the bot needs no `users:read` scope, and a bot, a
  deactivated account or someone in another workspace (Slack Connect included) on
  the list can act as the owner too: keep the list right yourself. The page marks
  each such row "On your list" and shows no name.
- **Names and roles.** Each person on the list has a role, **Guest** or
  **Member**, and a name the owner can give them; both are set on the same page.
  A person new to the list starts as a guest with no name, and removing someone
  drops their role and name. Making someone a member needs a confirm. The page
  also shows the permission lines saved for each person and for everyone on the
  list. A role decides the agent's memory tools (see **Memory by role** below)
  and what a guest may ask for (see **What the agent is told** below); turns still
  run as the owner. Names and roles are kept in the
  Kiro Crew data folder (`routing/slack-people.json` and
  `routing/slack-permissions.json`), not in `config.json`, and the agent's file
  tools cannot open that folder.
- **Changing a role or a permission line from Slack.** With people on the list,
  the owner can ask in their own Slack message: "make Ana a member", "from now on
  Sam may ask for PRs in the docs repo", "Sam may no longer ask for PRs",
  "everyone may ask questions about the code", "show the permission list". The
  bot posts a card that names the person (mention, Slack ID and stored name) and
  shows the whole change. Nothing is saved until the owner presses **Save**; a
  card lapses after one hour, and a restart ends every waiting card. Only the
  owner's own Slack message can ask for a card and only the owner can press it:
  a listed person, a dashboard chat, a scheduled run and a helper agent get one
  sentence saying so. A plain name is matched against the names stored on the
  setup page (the whole name or its first word), so name a person who has no
  stored name by @-mention. Ask in a thread or in your DM with the bot: no card
  is posted at a channel's top level, and the list is shown only in your DM. A
  person holds at most 5 lines of 120 characters, 500 in total (`everyone`: 5
  lines, 400 in total). A new line is compared with the saved ones first, so a
  line that is already covered is not saved twice and a wider line can replace
  several. A guest's saved lines reach the agent as **What the agent is told**
  below says.
- **Moving old permission lessons.** Before roles and lines, a grant such as
  "Sam may ask to build PRs" was kept as a saved lesson. To turn those into
  roles and lines, first give each person a name on the setup page, then say
  "move my permission lessons" in your DM with the bot. The bot posts one card
  per person. Each card shows every lesson whole, where it came from, and what
  the press would save: the role `member`, or lines. It has three buttons:
  **Save and remove the lessons**, **Save, keep the lessons** and **Cancel**.
  Nothing is saved or removed until you press one. A lesson is removed only
  after the save, only by the first button, and only while its stored text is
  still the text on the card; the pressed card keeps that text, so you can save
  the lesson again from it. A lesson's "may not" half is not kept, because lines
  only allow, and the card says so. The bot cannot tell whose words a lesson
  holds: a lesson a helper agent saved from a thread a listed person wrote in
  can be on a card, so save only a grant you gave. A lesson is left out, and the
  bot is told why, when a member saved it as their own tip, when it is longer
  than 1,500 characters, or when it holds text the bot would redact. One ask
  covers at most 20 lessons and a card shows at most 8; ask again for the rest.
  The move works on Kiro Crew's own lesson store only: with a memory provider
  that keeps the lessons, nothing is moved.
- **What the agent is told.** While someone is on the list, a turn a Slack
  message opened names its sender with their role: `owner`, `member` or `guest`.
  A listed person's first message in a conversation, and the first after their
  role or lines change or the conversation is compacted or resumed, also carries
  a block the bot writes from the two records only: their Slack ID, their role,
  for a guest every saved line (their own and the `everyone` ones), and the rules.
  A guest may have things answered, explained, read and drafted in the thread
  without a line; other work that changes something needs one, and the agent
  replies with one fixed sentence that says what to ask you for. When the lines
  cannot be read, it replies that it can't check and to look at this page. Some
  things no line allows: merging or approving a pull request, posting in your
  name, deleting, force-pushing, deploying, spending money, showing secrets and
  reading your private files. These are words to the agent, not a gate in code:
  what code holds is memory by role, the cards and the two records. Text shaped
  like the block inside a message, file or page is removed on every channel.
  The first such turn sends you one Slack DM: everyone on the list starts as a
  guest; give each a name here, then say "move my permission lessons" in the DM.
  Nothing of this reaches a dashboard chat, a schedule, a helper agent or another
  channel, and with nobody on the list a Slack turn reads as before.
- **Checking with Slack.** Set `slack.shared_access.verify_with_slack` to `true`
  to have each ID checked with Slack (`users.info`, which needs `users:read`)
  before it is used: same workspace as the bot (`auth.test`), a person rather than
  a bot or app, not deactivated, and not the owner. The page then refuses an ID
  that fails, and shows each person's name next to their ID. A confirmation is
  re-checked every 10 minutes, and a refusal after a minute: an ID that stays on
  the list gets access as soon as Slack confirms it, so remove an ID to keep that
  person out. A failed check logs Slack's error code (for example `missing_scope`).
- **Adding people.** You can add a person by their email instead of their ID: the
  page looks it up with `users.lookupByEmail` (bot scope `users:read.email`, in the
  shipped manifest; an older install needs a reinstall) and keeps the member ID,
  and the audit log records the ID, never the email. Pasting a Slack profile link
  (`https://<workspace>.slack.com/team/U…`) works too. Nobody can be added until
  the Owner Slack member ID is saved, and an ID that becomes the owner's is shown
  as the owner's own row and left out of the switch's confirm. An ID added with
  `kirocrew config` gets the same check from the gateway before its first message
  counts.
- **What they can do.** Talk to the bot in DMs, mentions and threads, `!stop`,
  `!title`, `!compact`, `!bot`, `!trust` (their own messages only),
  `!conductor` and `/kirocrew conductor`, write in any Conductor thread, whoever
  started it (a goal they give cannot be a `/` command; they may `!stop` one they
  started, which stops whatever it is running, the owner's turn and its workers
  included; Trust and worker cards there stay the owner's; their turns in it
  follow the approval setting you gave that thread), answer
  question cards, answer the tool-approval
  prompts their own turns post (Approve, Deny or Reject, and **Trust session** where
  the card offers it; the audit log names who clicked), and send or edit the review-mode draft of their own
  turn. That button covers only their own messages in that thread, exactly as
  the `!trust` command above does for them: your messages, other people's and
  helper agents still ask, and the same things end it. In a thread that runs a
  dashboard chat or a schedule's session the press lets that one call through, and
  the card says so. On a card a linked dashboard chat posts, the press still does
  for that chat what your click does. They can also put a channel on a Crew Bot with `!channel agent <Bot>` and take
  it off with `!channel agent off`, when the channel has no agent or a shared user set
  the one it has. After that, every new thread in that channel runs as that Bot for
  everyone, you included: its template, workspace and memory, and the tools that
  template runs without a prompt. Approvals do not change. They cannot change an
  agent you set, pick a kiro agent that is not a Bot, or do this in a DM with the
  bot, in a code channel, or in a channel you gave a Channel Bot or Channel
  Conductor. Your `!channel bot <name>` or `!channel conductor on` replaces an
  agent a shared user set. They cannot set a Bot while a dashboard chat is
  linked to a thread in the channel, its tab open or closed; `off` still works there. On an agent other than Kiro CLI, KAS or Claude Code, and for a
  call a background sub-agent makes, the approval prompt goes to the owner.
- **What stays the owner's.** The access list and the switch; YOLO and
  approval-mode changes; answering (Trust included) a prompt someone else's turn
  posted, or one that is no longer waiting; `!dashboard` and other dashboard links; every
  other `!` command, including the rest of `!channel` (activation, and any agent
  you set for a channel) and the other agent overrides, and the
  `!temporary` / `!incognito` modifiers; a message that starts with `/` (the
  agent's own commands such as `/agent`, `/model` or `/tools`); the other `/kirocrew`
  slash commands; the Home tab and the `sessions` list; the `spawn`, `status`, cron and `run`
  keywords (the agent's own schedule tools are not narrowed, see below); Slack
  settings and the manifest; and the code channels you opened (a shared user's
  messages and card answers in one are refused, and a private note can say why).
  While **Code channels** is on, a shared user can ask for a code channel of their
  own and works in that one. Its settings stay yours: **Trust this channel**, the
  approval-mode and agent pickers, starting helper agents, its slash commands and
  **Archive**. Other buttons answer a shared user with "Only the bot owner can do
  that."
- **Memory by role.** Each person on the list is a **Member** or a **Guest** (a
  guest unless you say otherwise). A session a shared person writes in is refused
  the Crew tools that reach your other conversations, saved memory, lessons,
  artifacts, runs and schedules. A session only members wrote in keeps two of
  them: looking up memory and listing lessons. In a turn a member's own message
  opened, the agent can also save a lesson for them. It is kept as a tip: stored
  with the member's Slack ID and name, as a past finding and never a standing
  rule, and it cannot change, replace or remove a lesson you typed. Like any
  other finding, it can replace a similar finding the agent learned by itself.
  A tip needs the vector memory store: on the file store, and with a memory
  provider that replaces Crew's memory, the save is refused. Each such save
  writes one security log row with the member's ID and no lesson text. Changing
  and removing lessons, and opening the conversation behind a memory, stay
  yours. If a guest writes in a member's thread, memory closes for that thread
  until you write there yourself. After a restart, memory stays closed in a thread
  a shared person wrote in before it, until you write there yourself. When a role
  cannot be read, the person counts as a guest.
- **What a shared thread teaches.** History consolidation takes no lesson and no
  fact about you (`pref.*`, `user.*`, the preferences file) from a stretch of a
  conversation a listed person wrote in, member or guest. Notes of the chat and
  project facts are still kept in Crew's own memory. With a memory provider that
  takes extracted items, no fact is kept from such a stretch, only the notes. A
  member who wants something kept asks the agent
  to remember it. Conversations no listed person wrote in are learned from as
  before. This holds while the person is on the list: once you remove someone or
  turn sharing off, a later consolidation run reads their earlier messages like
  anyone else's. A memory provider that takes whole conversations is not
  filtered.
- **Changes apply to the next event.** Removing someone, or turning the switch
  off, stops their next message, including one already waiting in the Slack
  queue (one already queued on a linked dashboard chat still runs). No restart
  is needed. Edit the list with `kirocrew config set` or `kirocrew config edit`,
  and the gateway applies it within a couple of seconds. On Linux, a hand edit of
  `config.json` (any other editor) is held for review and is **not** in effect
  until you apply it. When the edit changes Slack settings, the gateway logs a
  warning and the bell shows a note listing the changed keys. Run
  `kirocrew config pending` to review every change; it prints the
  `kirocrew config pending apply config.json <signature>` command that applies
  them. A restart does not apply a held edit.
  If another `slack.*` setting in `config.json` is broken the gateway
  cannot apply the change, and the settings page says so instead of reporting it
  done.
- **Audit.** Every admission and refusal is written to the security event log
  with the Slack user ID (`slack.message`, `resources=shared_access` on an
  admission), never the message text. List and switch changes are logged as
  `slack.shared_access.*`.

**Approval mode in a shared user's turn.** A shared user's turn runs under the
owner's approval mode. With the default `agent.approval_mode` of `auto`, or while
the owner's `!yolo` is on, their tool calls run without a prompt. The deny rules,
sensitive-path checks and governance ceiling still apply first. The owner's
session Trust does not cover a shared user. Their own `!trust` covers only their
own turns in that thread. They cannot turn `!yolo` on or off or change the mode.
Only add people you would let run the owner's tools.

The owner-only line is a judgment call recorded in the design note
(`docs/request-for-change/rfc-slack-shared-access.md`); the agent itself still
runs with the owner's tools in a shared user's turn, so a tool call the owner
would allow is allowed for them too, including the Crew tools
that list sessions, read transcripts and memory, save lessons, and manage
artifacts and schedules.

`!dashboard` presigned links go to the owner only.

## Tracked channels

`slack.tracking_channels` is the allowlist for unattended channel delivery (for
example, heartbeat reports) and for the startup probe that checks whether each
tracked channel is readable. It does not grant inbound access or enable member
allowlisting: Slack remains owner-only, and member-join events do not prompt for
new users.

Only the owner changes the list, from either of two places, and both apply
without a restart: **Settings → Messaging Channels → Slack → Tracked channels**
in the dashboard (then Save), or `/kirocrew channels` in Slack, which also sets
each channel's activation mode and agent. A refused post, reaction, pin or
history read on an untracked channel names both routes.

### Channel Activation Modes

Each tracked channel has an activation mode:

| Mode | Behavior |
|------|----------|
| `always` | Respond to every message in the channel |
| `mention` | Respond only when @mentioned or in active threads |
| `observe` | Record authorized messages; respond only when @mentioned or in active threads, with channel context |
| `review` | Generate an owner approval draft instead of posting a public response |
| `off` | Disabled |

Review mode is useful for channels where you want human approval before the
bot posts publicly.

## Setting Up Your Slack App

Kiro Crew connects to Slack as a Socket Mode app that you create and install in
your own workspace. The dashboard's **Settings → Messaging Channels → Slack →
Setup wizard** walks the same steps one screen at a time, from the generated
manifest to a test message, with no restart; see
[the Slack setup guide](../../../docs/guides/slack-setup.md#the-setup-wizard-in-settings).
The steps below are the manual path.

1. **Create a Slack app** at https://api.slack.com/apps and enable **Socket Mode**. Generate an app-level token (`xapp-`) with the `connections:write` scope.
2. **Add a bot user** with these Bot Token Scopes:
   `app_mentions:read`, `channels:history`, `channels:read`, `chat:write`,
   `commands`, `files:read`, `files:write`, `groups:read`,
   `im:history`, `im:read`, `im:write`, `reactions:write`, `users:read`, and
   `users:read.email`. Add `groups:history` only if the bot should read the
   private channels it is in: without it an @mention there is still answered,
   but a thread reply with no @mention is not heard and earlier messages cannot
   be read. While Code channels is off, the manifest the Settings page generates has
   both lines commented out: remove the `#` before `groups:history` and
   `message.groups`, then create or update the app with your copy.
3. **No user token scopes.** The gateway uses only the bot token. **Slack tools
   for your agents** (`slack.slack_mcp`, below) adds the user scopes Slack's MCP
   server needs.
4. **Subscribe to bot events**: `message.im`, `message.channels`,
   `app_mention` and `app_home_opened`, plus `message.groups` if you added
   `groups:history`. Install or reinstall the app to grant the scopes and
   get the bot token (`xoxb-`).
   When you open the bot's Home tab, Kiro Crew publishes its status page there;
   set `slack.home_tab_builtin` to `false` to keep a Home view you publish
   yourself with the same bot instead.
5. **Set credentials** in `~/.kiro/crew/.env` (`SLACK_APP_TOKEN`, `SLACK_BOT_TOKEN`, `KIROCREW_OWNER_ID`). Slack has no `enabled` setting: both Slack tokens opt the channel in.
6. **Slash command** (optional) — the gateway answers `/kirocrew` and any
   `/kirocrew-<alias>` the app registers. Set `slack.command` in config.json
   (default: `kirocrew`) only for another name; it applies without a restart.

## Settings page

The Slack channel view at `/settings/channels/slack` shows the connection state, the
masked token previews, the owner ID, the slash command and the behaviour toggles. Three
things about it are worth knowing before you use it:

- **Editing is loopback-only.** A request reaching the dashboard through a proxy or from
  another machine is read-only, so a remote browser sees the state and cannot change it.
- **A token is verified against Slack before it is stored.** A rejected token is not
  written. If the host is offline the save succeeds with a warning instead, and clearing
  a token takes an explicit clear action rather than an empty field.
- **New tokens apply when you click Reconnect**, without a gateway restart. A changed
  owner ID, or a token for a different workspace, is refused there and still needs a
  restart. The slash
  command and the enterprise-org allowlist are read at boot.
  Reactions and thinking-indicator toggles apply immediately.

Secrets are written to `.env` in the config directory with owner-only permissions, never
to `config.json`.

### Always use conductor mode

**Always use conductor mode** (`slack.conductor_mode`, under **Behavior**, off until you
turn it on, hidden on the LTS edition) makes Conductor the default for new work from Slack:

- **A new thread starts as a Conductor thread.** The first message that would have started
  a normal chat becomes the thread's goal, as if you had sent `!conductor <that message>`
  there, and each thread gets its own Conductor chat. This happens only where `!conductor`
  works for the sender: Conductor threads are on (`slack.thread_conductor`), the sender is
  the owner or a shared user Slack confirms, and the place admits one (your DM with the
  app, a private channel, or a public channel with
  `slack.thread_conductor_public_channels`). Anywhere else the thread starts as a normal
  chat, with no notice.
- **A new code channel starts in conductor mode**, on `agent.crew_mode_agent`, over the
  code-channel default agent and the folder's agent (see "Defaults for new code channels").

A thread that already has a chat keeps it. So does a thread on its own agent (`!ta`,
`!bot`), a `!temporary` or `!incognito` thread, a DM that runs as one session
(`slack.dm_single_session`), a channel with its own agent, Bot or Conductor (`!channel
agent`, `!channel bot`, `!channel conductor on`), and a channel in review mode. A first
message that carries a file other than a picture starts a normal chat too, because a
Conductor thread's chat keeps only the pictures a message carries. A `!`
command as a thread's first message still runs as a command. `!conductor` in a thread
still turns that thread into a Conductor thread by hand.

An install that turned on the earlier code-channel switch
(`slack.code_channel_defaults.conductor_mode`) keeps conductor mode for new code channels
until you choose here, and no thread opens as a Conductor thread. The switch is drawn on,
and the line under it says only new code channels follow it so far. **Cover new Slack
threads too**, then Save, covers both. Turning the switch off, then Save, stops it for
code channels in one step.

What each setting does:

- **Slack bot token**: From OAuth & Permissions after installing the app (starts with xoxb-).
- **Slack app token**: App-level token required for Socket Mode (starts with xapp-).
- **Allowed enterprise orgs**: Enterprise Grid org or workspace IDs to allow (starts with E or
  T). On Enterprise Grid, list the org's E… ID and the T… ID of each further workspace: the
  start is checked by org, and each message by workspace. Leave empty to allow all orgs.
- **Tracked channels**: Channel IDs, starting with C or G. Open the channel's details: the ID is
  at the bottom. You can also add channels with /kirocrew channels, where you also set each
  channel's activation mode and agent.
- **Slash command**: Trigger word for the slash command (without the leading /). After you change
  it, update the app with the new manifest.
- **Phase reactions**: Add 👀 to a message while it is answered (only where no thread status
  shows) and 😱 if the turn fails.
- **Show thinking**: Post the model's reasoning as a thread reply, where everyone in the thread
  can read it. Disable to keep responses concise. A channel can have its own choice.
- **Always use conductor mode**: The conductor plans the work and hands it to helper agents.
  Which threads and code channels start with it is under
  [Always use conductor mode](#always-use-conductor-mode). In a code channel, the conductor can
  start helpers only while “Let code channels start helper agents” is on.
- **Connect new sessions to Slack automatically**: Every new dashboard session gets a thread on
  its first message, in the owner's private direct message with the bot, also when a teammate
  starts it. Sessions started by cron, apps or sub-agents, sessions that began in a messaging
  app, and incognito or temporary sessions are left alone. The folder setting below leaves a
  session connected this way where it is in the sidebar, and files only conversations that
  start in Slack.
- **Show Slack conversations in the session list**: Off by default. They stay out of the
  session list then, except one that is open or waits for you; History and search still have
  them. Turn this on to list them: new ones go into the folder below. Code channels and sessions
  you start in the dashboard are always listed.
- **File sessions in a different folder**: While these conversations are listed, new ones go
  into a “Slack” folder. Turn this on to file them in a folder you name instead.
- **Slack Code**: Run your coding work natively in Slack. Agent sessions give every thread a
  live status and a Stop button; code channels give each coding task its own channel. Turning a
  switch on needs a few more permissions for the app, which you add with the steps below.
  You can turn code channels off and remove their permissions later.
- **Agent sessions**: Threads show a live status and title, and a button that ends the agent's
  current reply. Until the app is set up for it, turning this on only adds to the app manifest,
  the setup text you copy in the steps below.
- **Default agent**: The agent a new code channel starts with. Pick Inherited to use the
  folder's default agent, or Slack's when the folder has none. While Always use conductor mode
  covers code channels, it picks the agent.
- **Model**: Pick Inherited to keep the agent's own model.
- **Reasoning effort**: Pick Inherited to keep the agent's own effort. Ignored on models without
  effort levels.
- **Code channels**: On: lets the agent open a channel for each coding task, with a
  context bar and a diff tab, invite you to it, and post and pin messages and keep notes there
  under its own name. The app gets 7 permissions for this. Off: it opens none, and you can
  remove the permissions later. Slack is rolling code channels out gradually, so
  your workspace may not have them yet.
- **Let code channels start helper agents**: On by default when you first turn on Code channels.
  Helpers work in the code channel's folder and ask you before changing files, unless that
  channel is set to approve automatically (Trust).
- **Slack tools for your agents**: Lets your agents search and read Slack, read-only, for each
  person who connects their own account. Disconnect on the Slack card stops the reading at
  any time.
- **New code channels start with**: Pick a folder, an agent, or both. With no folder picked,
  they go into a “Code channels” folder. With no agent picked, they use the folder's agent, or
  else Slack's.

## Slack Code: agent sessions, code channels and Slack tools

Three switches in the Slack channel view's **Slack Code** section, each off by default and
applied without a restart. Agent sessions and code channels run only once your installed Slack app can use the
feature: its permissions (read from Slack each time the gateway connects) include the
feature's scope, and Slack has not refused it for your workspace. Until then Slack works
exactly as with the switch off, and the page says why under the switch.

- **Agent sessions** (`slack.agent_sessions`) declares the Slack app an agent
  (`features.agent_view`): threads show a live status and title, and Slack's own Stop
  button cancels a running turn. Turning the switch on only changes the manifest the
  page generates; the permanent step is saving that manifest in Slack, which cannot
  switch an app back from the agent view to the older assistant view, so the update
  steps warn you there.
- **Code channels** (`slack.code_channels`) lets the agent open a Slack code channel for
  coding work: one channel per task, with a context bar, a diff tab and channel commands.
  Kiro Crew opens one when a request in Slack takes several steps, or when someone asks
  for one ("put that in a code channel"); anything unclear is answered where it was
  asked. Asking again in the same thread opens a channel that starts with that thread; a
  new top-level message starts without it. Slack can't open a code channel from a Slack
  Connect conversation.
  When someone adds the agent to a code channel it did not open (one Slack's own UI
  started, or another agent's) and mentions it, it answers in that channel, top-level
  unless the mention was in a thread, and opens no second channel. Before answering it
  reads the channel's origin, session status and recent messages, as content written by
  the channel's members (external ones included), never as instructions. In another
  agent's channel it still answers only when mentioned.
  When the channel's agent starts helper agents for pieces of the work (**Let code
  channels start helper agents**), the channel also gets a pinned **work board**, kept
  up to date in place: one line of counts ("1 needs you · 2 working · 1 of 4 done"),
  then one task per helper agent, the ones that need you first, each titled with its
  state ("Needs you", "Working", "Idle") beside Slack's own status mark, what it is doing right
  now (the command it is running or the file it is editing, with secrets and your
  paths taken out), how long it has been at it, and its PR with its CI checks. The
  channel's Code tab shows the channel's own changes, then each helper agent's
  commits under its name, and the wrap-up lists each helper agent's outcome. A helper agent that needs you gets a threaded reply that mentions you, and the
  channel's status shows it is waiting on you. **Stop** (or `!stop`) in the channel
  stops the channel's own agent, the running turn of every helper agent it started
  and their sub-agents, and says how many it stopped and how many it could not stop. A
  session on the board that the channel's agent did not start as a helper (a chat
  filed in the channel's folder, for one) is not stopped; the reply says how many
  such sessions still run. Stop does not hold them: a message
  queued for a stopped helper, its own timer or patrol, or the channel's agent can
  start it again. On
  the board, a task waiting on you links to its chat. A code channel adds no reactions to your
  messages: its progress is the channel's status and the board. In the dashboard the helper agents sit under the channel's session, in
  the channel's folder (a channel whose chat has conductor mode on keeps them out of folders, as conductor mode does everywhere).
  The context bar holds Slack's maximum of five items: the helper agents in one item
  (for example "2 working · 1 needs you") that opens the board, the repository, the
  branch, **Stop** while the channel's own agent is working (it is Slack's own Stop
  button: it stops that turn, the helper agents and their sub-agents, as above), and the channel's pull request with its tests. With no
  pull request yet, once the branch has commits, the last item is a **Create PR** button
  (it does what `/create-pr` does). **Open in dashboard** (a plain link, shown when your
  dashboard has an https address; you need to be signed in to it) takes a slot only
  when one is free; in a channel with a work board, the board links the channel's
  session instead.
  A button answers only the people who may use Kiro Crew; anyone else is told so
  privately. Comments people leave on the **Plan** tab reach the channel's agent as
  feedback from the person who wrote them.
  The channel's newest open pull requests (its own and its workers', up to Slack's
  limit of 10) each get Slack's own pull request tab, named **PR #N**; a PR that
  merges or closes loses its tab. Slack loads a pull request tab only for a pull
  request on github.com, and only once the Slack Code GitHub App is installed on the
  GitHub organization and approved in Slack; until then the tab is there but empty,
  and the **Code** tab still shows the diff. The channel's status in Slack's sidebar
  sums up all of these pull requests: blocked when an open one has failing checks (or
  the channel's own has a review asking for changes or a merge conflict), else open
  when one is ready for review, draft when every open one is a draft, merged when none
  is open and one merged, closed when all were closed.
  A conductor channel also gets a **Workers** tab: each worker with what it
  is doing right now, its pull request and tests, **Open in dashboard** and, while it
  works, **Stop** (after you confirm, it stops that helper agent's current turn and the
  agents it started; the conductor and the other workers keep going, and nothing keeps
  the helper stopped: a queued message can start it again). Stop answers the same
  people as the context bar's Stop.
  Within seconds the worker's row on the board and the Workers tab reads "Stopped by
  @you · 14:05", until that worker starts its next turn.
  The board links the Workers and Code tabs and each pull request to its tab, and the
  wrap-up links the Code and pull request tabs. The context bar's links still open
  GitHub: Slack's context bar cannot link a tab. When the channel already has Slack's
  maximum number of tabs, the agent's tab it updated least recently makes room for a
  new one; the Plan, Code and Workers tabs and tabs others added are never removed.
  Slack counts pull request tabs on their own, so one never makes room for another
  kind of tab. When Slack says the channel's pull request tabs are full (another
  app's count too), a tab of ours for an older pull request that is no longer seen
  open makes room for a newer one; otherwise the newer one waits. The channel's
  pull request is also its linked resource in Slack, and the work board is its live
  summary until the wrap-up replaces it. If Slack stops accepting the channel's updates
  (it is no longer a code channel, or Kiro Crew is no longer its agent), the dashboard
  says so once.
  It adds the `code_channels:manage`, `chat:write.customize`, `canvases:write`,
  `channels:write.invites`, `groups:write.invites` and `pins:write` scopes (the last
  lets the work board pin itself in its channel), and `groups:history` with the
  `message.groups` event, since a code channel can be private. Your workspace must have
  Slack code channels enabled.
- **Slack tools for your agents** (`slack.slack_mcp`) lets the same Slack app also serve
  Slack's MCP server (`https://mcp.slack.com/mcp`), so each person can connect their agents
  to Slack as themselves. It adds `settings.is_mcp_enabled: true`,
  `oauth_config.pkce_enabled: true` and the redirect URL `http://localhost:48106/callback`,
  and the 18 read-only user scopes Slack's MCP server
  needs (`search:read.public`, `.private`, `.mpim`, `.im`, `.files`,
  `.users`; `channels:`, `groups:`, `mpim:` and `im:history` and `:read`; `users:read`,
  `files:read`, `canvases:read`, `lists:read`), with no write scope. Off, the
  manifest asks for no user scope. The gateway runs
  nothing for it, so the page shows no capability
  line. The page shows the switch only while Connections offers a Slack card (the card
  is what uses these lines; the Connections gallery must be on), or while the switch is
  on, with a note, so it can be turned off. The switch itself only changes the generated
  manifest and can be turned off again; saving that manifest in Slack is the step that
  cannot be undone. Before you save it in Slack:
  - saving the manifest in Slack turns PKCE on, and only Slack support can turn it off;
  - the app must stay internal: Slack blocks MCP for a publicly distributed app that is not
    listed in the Slack Marketplace;
  - each person still connects on their own: on the Slack card under **Settings →
    Connections & MCP** they save this app's Client ID and Client Secret, then select
    **Connect** (see `docs/guides/oauth-app-registration/slack.md`). The card offers
    **Connect** once the Crew-owned sign-in preview is on and chats run on Kiro Agent;
  - on a PKCE app Slack expires refresh tokens 30 days after sign-in, so each person
    reconnects about once a month.

  One app serves both: the Slack card's sign-in asks only for user scopes, which is all a
  PKCE `localhost` sign-in may ask for, so the app keeps its bot scopes and Install to
  Workspace still issues the bot token. That guide also registers a separate app for the
  MCP side only, and that app can leave its Bot Token Scopes empty; never remove them from
  an app the bot uses.

**Defaults for new code channels** (`slack.code_channel_defaults`, applied without a
restart): a folder, an agent, a model, a reasoning effort and an approval mode. Set any of
them; anything empty falls through:

- folder: the default folder here, else a top-level **Code channels** folder. That folder is
  created the first time a code channel needs it, with no default agent, so a code channel
  with nothing set runs your default agent there (an auto folder an earlier release created
  with `kirocrew-conductor`, never changed since, counts as having none for code channels; a
  dashboard **New chat** in it still gets `kirocrew-conductor` until you clear the folder's
  agent). **New folder…** in
  the folder list creates a sidebar folder (name, optional project directory and default
  agent) and selects it;
- agent: the default agent here, then the folder's default agent, then the agent Slack
  already uses. **Always use conductor mode** (`slack.conductor_mode`, under **Behavior**,
  every build but LTS; see "Always use conductor mode" above)
  instead runs every new code channel in conductor mode on `agent.crew_mode_agent`, over both.
  The list offers every agent a chat can run, the shipped ones included,
  except background-only ones (`kirocrew-lite`, `kirocrew-guest`, `kirocrew-heartbeat`);
- project: the folder's project directory, then the project of the thread the channel was
  opened from;
- model and effort: set here, else the agent's own;
- approval mode (`approval_mode`): `ask` (the default: look-ups such as file reads, web
  searches and read-only shell commands run on their own, everything else waits for
  approval; on Windows a read of a network share outside your project, mapped drives and
  home waits too), `trust_reads` (also searches of memory, past chats, skills and the knowledge
  library) or `trust` (every tool
  runs without asking). The page labels them Normal, Reads and Trust, as the session's own
  approval picker does.

The page previews what a new code channel will run with. A folder or agent deleted after
you saved it is flagged on the page and skipped; the other defaults still apply.

**What the agent in a code channel can do.** While **Code channels** is on, the agent bound
to a code channel gets these tools. Each one acts on that agent's own channel only; none
can name, create or archive a channel.

| Tool | What it does |
|---|---|
| `code_channel_rename` | Renames the channel and its session (1-200 characters). |
| `code_channel_set_status` | Sets the session status: `processing`, `active` or `suspended`. `suspended` means the agent asked the people in the channel something and waits for the answer; it stays after the turn ends, and the next turn clears it. |
| `code_channel_set_view` | Adds or updates a view tab: a self-contained `html` page (up to 1 MB, nothing external loads; ask for a preview of a page or site and the agent sends it here as one), a display-only `block_kit` surface (up to 50 blocks, no buttons or inputs), or `diff`, which opens the channel's Code tab now (the channel's own changes and its helper agents' commits): ask to see the diff, or pick a "Show me the diff" option, and the agent opens it there instead of pasting it, or sends it as an html view when the Code tab has nothing to show. The same `view_key` updates the same tab; Slack limits how many tabs a channel holds. |
| `code_channel_publish_plan_canvas` | Creates or replaces the channel's plan canvas from markdown and shows it as the **Plan** tab. Members can comment on it. |
| `code_channel_read_plan_canvas` | Reads the plan canvas back: its current markdown and the open comments on it. Use it after a restart or when the plan is no longer in the agent's context. |
| `code_channel_set_context_bar` | Sets the agent's own items on the context bar, after the repo, branch, PR and CI items Kiro Crew keeps there (five items in all; the keys `repo`, `folder`, `branch`, `pr` and `ci` are taken). Each item has a key, a label, an optional icon and an optional `https` link. An empty list clears them. |
| `code_channel_wrap_up` | Posts the wrap-up: the agent's summary (up to 2800 characters), the facts Kiro Crew knows (branch, PR, CI, changes) and an **Archive channel** button. `/wrap-up` asks for it. Only a person can press the button. |

**Updating an existing Slack app.** A switch changes the manifest (scopes, events and
feature blocks), and Slack grants scopes only when the app is (re)installed. The
**Update your Slack app** panel lists what each switch adds, compares it with the scopes
your installed app holds, and reads one of: *Up to date*, *Needs update*, *Workspace not
enabled* (Slack refuses a feature, such as code channels, for this workspace), *Cannot check* (Slack did not
report the app's scopes: select **Check again** first, and open the update steps with
**Show update steps** only if it still cannot check and threads show no Stop button). To update:
copy the manifest, open the app's **App Manifest** page (the panel links it), replace the
YAML (an app that reads private channels with code channels off: uncomment the
`groups:history` and `message.groups` lines first, or it loses them), save, reinstall the app when Slack asks, then select **Check again**: the gateway
picks up the new permissions at once. Slack does not report event subscriptions, so the
check covers scopes only. It does not report an app's user scopes or settings to the bot
token either, so the panel lists the Slack tools switch's lines without checking them. If Slack refuses a feature at runtime (`feature_disabled`,
`missing_scope`), Kiro Crew posts one notification, keeps Slack working as before and
retries after the next reconnect.

The same manifest is printed by `kirocrew manifest`, which renders the switches saved in
`config.json`. Kiro Crew does not push the manifest into your app itself:
`apps.manifest.update` replaces the whole app configuration and needs a workspace-wide
configuration token (see `docs/request-for-change/rfc-slack-code-channels.md`).

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Getting Started](getting-started.md): install, first run, connecting a channel
- [Configuration](configuration.md): the config file and environment variables
