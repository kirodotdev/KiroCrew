# Telegram Integration

Chat with your Kiro Crew agent right from Telegram — on your phone, your laptop,
anywhere. Create a bot, paste one token, and you're talking. Replies stream back
live, with tappable option buttons.

Telegram is the quickest channel to set up: just a bot token, no plugins, and it
works from behind a firewall — Kiro Crew reaches out to Telegram, so there's
nothing to expose.

## The easy way: use Settings

Open **Settings → Messaging Channels → Telegram**. Paste the BotFather token and add your
numeric user ID there; the panel verifies the token, stores the credential in
`~/.kiro/crew/.env`, and writes the non-secret channel settings to `config.json`.
Restart when the panel asks. Because the bot token is a credential, do not paste
it into a chat message.

Prefer to wire it up yourself? The manual steps are below.

## Quick start

You'll need a running gateway (`kirocrew gateway`) and a Telegram account.

1. **Create a bot** — message **@BotFather**, send `/newbot`, and follow the
   prompts. You'll get a token like `123456789:AA…`.
2. **Find your user ID** — message **@userinfobot**; it replies with your number
   (e.g. `123456789`). That's the only account your bot will answer.
3. **Save the token** to `~/.kiro/crew/.env`:
   ```
   TELEGRAM_BOT_TOKEN=123456789:AA…
   ```
4. **Turn it on** in `~/.kiro/crew/config.json`:
   ```json
   "telegram": { "enabled": true, "allowed_user_ids": [123456789] }
   ```
5. **Restart, then say hi:**
   ```bash
   kirocrew restart
   ```

Send your bot a message and it answers. If it stays quiet, check that your ID is
in `allowed_user_ids` and look for `Telegram channel started` in the gateway
log.

## Access control

> **Kiro Crew runs on your machine, with your files and credentials.** So it only
> talks to people you name — and only in private chats.

- Trusted numeric IDs go in `allowed_user_ids`; an empty list means nobody. Anyone on
  Telegram can find a bot by its @username, so the list is what keeps others out.
- **Everyone on `allowed_user_ids` runs your tools.** Their turns follow
  `agent.approval_mode`: under the default `auto`, their tool calls run without a
  prompt, as yours do. The deny rules, sensitive-path checks, governance ceiling
  and OS sandbox still apply to them as they do to you. Only add people you would
  let run your tools. To have their calls that need approval denied, set
  `agent.approval_mode` to `interactive` and `telegram.owner_user_id` to your own
  ID. Both apply with no restart: you get the prompt for your own calls, and theirs
  are denied (see [Approving a tool](#approving-a-tool)).
- Direct messages always work. A **group** is served only when it is a supergroup
  with Topics on, `allow_forum` is `true`, AND its `chat_id` is in
  `allowed_forum_chat_ids` — then each Topic becomes its own conversation, the
  way a Slack thread does. Ordinary groups and a supergroup's **General** chat
  are always refused, because a reply there is readable by everyone in the group.
- Anyone else is quietly dropped and recorded in the audit log.

## Commands

At startup the bot publishes the menu commands from `COMMAND_SPEC` through `setMyCommands`, so typing `/` in Telegram offers autocomplete. `COMMAND_SPEC` also drives `/help`; commands that need an argument appear in the help footer instead of the menu.

- `/new` (or `/start`) — start a fresh conversation
- `/compact` — free up room when the context fills. Text after it (`/compact keep the API decisions`) is passed to the compaction; the KAS backend's compaction takes no instructions, so there the text is ignored
- `/model` (or `/models`) — pick the model from an inline-button list. Button-only on purpose:
  the choices are what this account's backend actually advertised, so there is
  no model name to guess and no typo to reject mid-conversation. The pick is
  applied to the running session in place when one is idle. In a native Telegram
  conversation it is also remembered for later sessions (it outlives `/new`, and
  is held in memory, so a gateway restart returns to the configured default). In
  a resumed dashboard session it changes only that session, and the button is
  refused if `/new`, `/unlink`, or another binding change moved the chat before
  the press.
- `/yolo [on|off|renew]` — report or change the auto-approve grant. This is the
  SAME process-wide grant the dashboard toggle and Slack's `/kirocrew yolo`
  drive, so it expires on one clock everywhere. There is deliberately no
  `telegram.yolo` setting and no per-channel wrapper around it: an approval grant
  is global by nature, and an operator who turns auto-approve off expects it off
  everywhere rather than off in whichever surface they happened to type it in.
  While YOLO is off in the dashboard, as it is by default, `/yolo on` is refused:
  turn YOLO on in Settings > Security first. It
  does not weaken the PreToolUse gate: sensitive-path, governance-ceiling and
  deny-list blocks still refuse a tool. Only the owner can change it: the ID in
  `telegram.owner_user_id`, or, when that is unset, the one ID in
  `allowed_user_ids`. Anyone else can read the status.
- `/link` / `/unlink` — resume or stop mirroring dashboard replies here; a
  conversation is its own mirror by default, so `/link` only withdraws an
  earlier `/unlink`
- `/stop` (or `/cancel`) — stop the current reply and clear the queue
- `/steer <msg>` — while a reply is generating, fold this message into it
  (overrides `queue_mode` for this message)
- `/queue <msg>` — while a reply is generating, hold this message and answer
  it after the current turn (overrides `queue_mode` for this message)
- `/agent` (or `/agents`) — pick the agent from an inline-button list of the specs installed on
  this machine, except Kiro Crew's own internal agents and app-installed
  (`<app>--<agent>`) agents. A Bot's own copy of a template is labelled with the
  Bot's name as the Bots page shows it. It shows at most 24; a final inert
  "… and N more not shown" row counts the rest. Button-only for the same reason `/model` is. Unlike a model, an
  agent cannot be swapped inside a running session — the spec decides which MCP
  servers and skills that process loaded at spawn — so a pick opens a fresh
  conversation. The previous one is not destroyed: switching back returns to it.
- `/bots` (or `/bot`) — pick one of your **bots** from an inline-button list,
  each marked 🤖 with its display name, the built-in `default` bot included (the
  Default row goes back to the default agent template). A bot picked here runs
  that conversation as the bot: its own agent, workspace folder and memory, the
  same as Slack's `!bot`. Like an `/agent` pick, it opens a fresh conversation.
  Only a `/bots` pick runs as a bot: a template picked with `/agent` stays a
  template even when a bot has the same name.
  With forum Topics on, each Topic keeps its own pick, so one forum can give
  every bot a Topic of its own. As on Slack, a bot run outside its thread on the
  **Bots** page has no worker, so abilities added to the bot do not reach it. A
  pick is kept in memory: after a gateway restart a Topic is back on the default
  agent until you pick again. Bots are owner-only, because a bot pick opens
  that bot's memory to everyone in the Topic: `/bots`, a press on a bot row, a
  bot's turn and a message sent while it runs (a `/steer` or a queued follow-up)
  are all refused unless the owner sends them: `telegram.owner_user_id`, or, when
  that is unset, the one ID in `telegram.allowed_user_ids`, the same owner who
  answers approvals and turns `/yolo` on. On a bot's conversation every command
  that acts on it (`/compact`, `/model` and its buttons, `/stop`, `/new`,
  `/spawn`, `/task run` and the rest) is owner-only too, while `/help`, `/ping`,
  `/status` and the listings still answer everyone. A
  conversation bound to a bot's memory only runs as that bot: reached any other
  way (an `/agent` pick of the bot's name, say) it is refused, and `/new` starts
  a fresh one. This holds for a bot on Global memory too: its first turn records
  the conversation as the bot's. A bot and a template that share a name keep
  separate conversations: switching to one, or pressing **Default** when the
  default template has the bot's name, never lands on the other's. Under
  `messaging.dm_scope: unified` a bot conversation stays Telegram-only: it never
  joins the shared cross-channel conversation, so no other channel reaches it.
- `/status` — uptime, message counts, tool decisions, sessions
- `/ping` — answers `pong`. Answered by the gateway itself, never by the model,
  so it still works when the thing that is wedged is the model.
- `/session [search words]` (or `/sessions [search words]`) — with no words,
  show the ten most recent eligible conversations; with words, use the same ranked
  title-and-message-content search as dashboard history. Results are inline buttons:
  tap one and ordinary messages in this DM immediately continue it. Eligible rows are
  dashboard conversations plus generations from this exact Telegram DM bucket; native
  sessions belonging to another user, agent, forum Topic, or messaging channel are
  excluded. The bot replaces its outbound-only native mirror automatically, so no
  preparatory `/unlink` is required. `/new` leaves the resumed session, durably
  records the fresh Telegram generation before replying, and starts that conversation;
  its first real turn adds it to `/sessions`. `/unlink` returns to the existing Telegram
  conversation. Incognito and temporary transcripts stay excluded. **Direct message only**: a forum Topic is readable by the
  whole supergroup, so listing or resuming there would expose host-wide titles to
  members outside `allowed_user_ids`. It also refuses when `allowed_user_ids` contains
  several people, because the bot cannot tell which one owns the host-wide history.
- `/title <text>` — rename this conversation, so its dashboard sidebar row reads
  as something other than the first forty characters you happened to type. On a
  resumed dashboard session the live sidebar row and durable metadata change
  together, so a later dashboard save cannot restore the old name.
- `/cron` (or `/crons`) `list | pause <id> | resume <id> | remove <id>|all` — manage scheduled
  jobs. The same jobs the dashboard and Slack see.
- `/spawn <task>` (or `/bg`) — run a task in a background subagent.
  `/spawn list` shows what is running.
- `/task` (or `/tasks`) `run <spec> | status | cancel` — drive the unattended task runner.
- `/kirocrew dashboard [<N>h|<N>m]` — get a dashboard login link (DM only). The
  link opens your own dashboard session, chat included, only when your ID is
  `telegram.owner_user_id`; anyone else's link cannot chat in your sessions.
- `/temporary` — this conversation reads and saves no memory: no memories or
  lessons are added to the prompt, and nothing is written to the transcript. A bare
  `/temporary` just marks the conversation; `/temporary <question>` marks it and
  answers, the same as Slack's `!temporary`. While a dashboard session is resumed,
  `/temporary` and `/incognito` are refused and any attached question is **not
  processed**: the dashboard slot owns its memory mode, so changing only Telegram's
  channel state would claim privacy while the persistent slot kept recording. Use
  `/unlink` or `/new` first.
- `/incognito` — this conversation MAY read memory but saves nothing. That is the
  whole difference from `/temporary`, and it is the reason for two commands:
  incognito keeps the context you have built up and leaves no trace, temporary does
  neither. Both survive a restart, and both apply to the conversation the next
  message will actually run in rather than the one that has just rolled over.
- `/voice [on|off]` — speak this conversation's answers as well as typing them,
  using the global `voice_reply` provider settings. A bare `/voice` reports the
  current state rather than toggling, so you cannot flip it the wrong way in a
  room where you meant to turn it off. Short answers are not spoken, and the text
  reply always lands first — an answer that existed only as audio would be lost
  whenever TTS was unavailable. The conversation's choice survives `/new`;
  `telegram.voice_replies` is the default a new conversation starts from.
- `/help` — list the commands

`/steer` and `/queue` are absent from the `/` menu because the Telegram client
SENDS a menu entry the moment it is tapped, and both need a message body to act
on — a menu row for them would only ever produce the usage hint. `/spawn`,
`/title` and `/task` are absent for the same reason, and are documented in the
`/help` card's footer instead.

`/cron`, `/spawn` and `/task` reach the same code Slack's keyword commands do
(`messaging/commands.py`), so their answers are identical on both channels. Each
one reports plainly when its service is not running on this instance rather than
failing silently.

## Approving a tool

When the agent wants to run something that needs your say-so, you get three
buttons: **Approve** this one, **Deny** it, or **Trust this conversation** —
which auto-approves the rest of this conversation's tools, except a cloud command that
cannot be undone, which asks each time. The prompt shows the
tool's actual arguments, so "approve bash?" becomes "approve `rm -rf
/tmp/build`?", which is the difference between a decision and a guess. These
prompts appear only while `agent.approval_mode` is `interactive`; under the
default `auto`, no prompt is shown.

Trust is the same per-session grant Slack's Trust button gives, and it is
narrower than `/yolo`: one conversation, held in memory only, gone on restart.
Each prompt's buttons carry a one-time value, so a button left in your scrollback
cannot approve a later tool even if the agent restarts and reuses the same
internal request number: pressing an old one reports that it expired.
Neither weakens the security gate — a denied-by-policy tool is still refused.

Only the owner (the same person `/yolo` names) answers these prompts. A turn
someone else on `allowed_user_ids` started gets no prompt, so a tool that needs
approval is denied, and their press on Approve or Trust counts as Deny. The same
holds while the owner's `/yolo` grant is on or the conversation is trusted: neither
approves a tool for someone else on the list. A sub-agent their turn or `/spawn`
starts, continues or steers, and every run under it, gets neither grant nor
`hooks.auto_approve_subagent_spawn`: its start asks, and only the owner answers.
A Task Runner run their turn or `/task run` starts gets neither grant either.
Teams and Webex keep the same owner
rule but still post the prompt, in the chat the turn runs in, and anyone else's
press there counts as Deny.

Answer-choice buttons are tied to the conversation that created them. If you
start a new conversation, switch agents, or press an old button after that
conversation moved, the choice is refused instead of being sent somewhere else.
A choice such as `/new` is always treated as answer text for the agent, never as
the command itself; if the target conversation is busy, type the choice after it
finishes rather than queueing a button press whose origin could go stale.

## Pictures, and what else comes back

When the agent produces an image — a chart, a screenshot, a rendered diagram —
Telegram gets the **picture**, uploaded as its own message right after the
answer. Only real images are
sent, decided by the file's leading bytes rather than its name, and only from
inside the session's own working directory; anything refused keeps its original
markdown so you can see what was skipped and why.

While a reply is forming you get a live typing indicator and a `🔧 tool…` footer
naming what the agent is doing. If nothing moves for a while the footer says so
(`🥱` at 15 seconds, `😨` at 45), which is the one thing the typing indicator
cannot tell you. A tool waiting on your approval is not a stall, so the mark
stays away while a prompt is open.

When a turn is worth commenting on, a quoted line under the answer reports it —
`Finished in 1m 20s · 🟠 ctx 54%`. It appears only past a threshold (10 seconds,
or 50% context): a footer under every single reply is one you learn to skip,
including on the turn where the context warning finally matters.

Scheduled jobs report back **here**. A cron you create from Telegram delivers its
result to this conversation, not only to the dashboard bell.

With topics on in your private chat, a topic is a destination of its own:
`topic:<your user id>:<topic id>`, where the topic id is the
`message_thread_id` Telegram puts on every message in that topic. Use it
wherever a Telegram target id is accepted (for example, ask the agent to send a
job's report there). Only a topic in the private chat of a user in
`allowed_user_ids` is accepted.

On the **Schedule** page, a job's **Telegram destination** sends what the job
reports to your private chat or one of its topics. An agent job's results and
every job's failure alerts go there in place of the chat that created the job and
of your Slack DM, which gets them only if Telegram refuses the send. A script's
`Report` and `Done` go there as well as to the dashboard chat that created the
job. All of it still shows on the dashboard. A command job, or one that runs
several crews in turn, reports only its failures. A
script's own `ctx.notify(...)` and an agent's `send_message` still go where they
are addressed. Editing the destination keeps the job's id, history
and times. Telegram does not let the bot list your topics, so the list shows the
topics that have a conversation open on the dashboard: create the topic in
Telegram, send one message there, and it appears. A job has one destination, so
picking one empties its Slack **Channel ID**, and filling in a Channel ID turns
the Telegram destination off.

To point several jobs at one topic, check them on the **Schedule** page and pick
**Actions** → **Set Telegram destination**, then the chat or topic. The menu row
shows how many of the checked jobs it changes, and after you pick, a line says
how many jobs now report to that chat or topic. A job with a Slack
**Channel ID** keeps it; it is listed as not updated, with any job whose update
failed, and those jobs stay checked.

Proactive messages (a cron's report, an agent's `send_message`) are plain text by
default, so `**bold**` arrives with its asterisks. Pass `format="markdown"` to
`send_message`, or to `ctx.notify(...)` in a cron script, to get bold, italics,
code and links rendered. In that mode a `*` or `_` in the text itself (a file
name, a figure) is read as markup too.

## Settings reference

Everything lives in the `telegram` section of `config.json`:

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `false` | Turns the channel on |
| `allowed_user_ids` | `[]` | Numeric IDs allowed to use this Crew; they run your tools (empty = nobody) |
| `soft_threshold_pct` | `80` | Context % where the bot can suggest `/compact` or `/new`, on a harness that can compact |
| `show_thinking` | `false` | Post the model's reasoning after each answer as a collapsed, expandable quote. Off by default: Telegram's rate limit is per chat and shared with the streaming edits the answer already spends, so this costs one extra message per turn |
| `voice_replies` | `false` | Speak each answer as a voice/audio message alongside the text, using the global `voice_reply` provider settings. The default for a new conversation; toggle one conversation with `/voice on\|off`. Off because it costs a second message per turn and TTS may not be installed |
| `allow_forum` | `false` | Serve a supergroup's Topics as per-Topic conversations |
| `allowed_forum_chat_ids` | `[]` | Supergroup `chat_id`s allowed to do that (they are NEGATIVE, e.g. `-1001234567890`); empty = no group at all |
| `forum_activation` | `"always"` | When to answer inside an allow-listed Topic: `always`, `mention` (only when `@YourBot` is used or one of its own messages is replied to), or `off`. Slack's channel equivalent defaults to `mention`; this defaults to `always` so an existing forum keeps working after an upgrade. A value that is present but unrecognized falls back to `mention`, not `always`, so a typo cannot widen who the bot answers in a shared Topic. Never applies to a 1:1 DM, which is always served |
| `session_folder` | `""` | Sidebar folder these conversations are filed into |
| `max_text_inject_kb` | `50` | How much of an attached text file or document is put into the model's prompt, in KiB. A longer one is cut with a marker that says how much was shown, and the agent gets its whole text as a temporary file it can read for that turn. Raise it to put a long CSV or log in the prompt whole. At least `1` |
| `bot_token` | `""` | Token fallback if `TELEGRAM_BOT_TOKEN` isn't set |
| `accounts` | `{}` | Deprecated compatibility map for former named bots; it is parsed but starts no channel |

Prefer the `TELEGRAM_BOT_TOKEN` env var over `bot_token` — it keeps your secret
out of `config.json`.

**Behind a network that blocks `api.telegram.org`?** Set `TELEGRAM_API_BASE_URL`
to a reverse proxy that forwards to the Bot API. It is a full method template
containing `{token}` and `{method}`, e.g.
`https://your-proxy.example.com/bot{token}/{method}`. A path prefix is kept, so
`https://your-proxy.example.com/tg/bot{token}/{method}` sends both method calls
and file/photo downloads under `/tg`. When set, it is used for all Bot API
method calls, the dashboard's token verification (`getMe`), and file/photo
downloads (whose origin and path prefix are derived from it). When unset,
everything uses the public `https://api.telegram.org` host exactly as before.

File and photo downloads are derived by replacing the trailing
`bot{token}/{method}` with `file/bot{token}/<path>`, so they need the template to
end in exactly that, with no query string after it. A template of any other
shape, such as `https://your-proxy.example.com/tg/{token}/{method}`, still serves
method calls, but a download is refused with an error naming
`TELEGRAM_API_BASE_URL` instead of being requested from a guessed URL.

Because the URL carries your bot token, the scheme must be `https`. A plaintext
`http://` value is accepted **only for a loopback host** (`127.0.0.1`, `::1`,
`localhost`), where the token never leaves the machine — useful for a local dev
proxy. Any other `http://` value, or a template missing `{token}`/`{method}`, is
ignored with a warning and the public host is used instead.

This is distinct from `HTTPS_PROXY`: use `HTTPS_PROXY` for an ordinary forward
proxy, and `TELEGRAM_API_BASE_URL` when the API host itself must be swapped for a
reverse-proxy origin.

**If something's off:** no reply usually means your ID isn't allowed or
`enabled` is `false`; a missing `Telegram channel started` line means the token
isn't set; slow replies behind a proxy mean you should set `HTTPS_PROXY` for the
gateway, or a proxy in the OS proxy settings (macOS System Settings, Windows),
which is used when no proxy variable is set (`NO_PROXY` alone still uses it, and a
host listed in `NO_PROXY` is reached directly). In a group, check `allow_forum` AND that the supergroup's negative
`chat_id` is allow-listed — either one missing refuses every message there. If the
bot is in the Topic and still silent, check `forum_activation`: on `mention` it
answers only when addressed, and on `off` it answers nothing.

The `getUpdates` cursor is kept in `~/.kiro/crew/routing/telegram_offset.json`, so a restart continues from it. Delete that file only if you want a deliberate replay of whatever Telegram still holds.

Transport capabilities: streaming, edits, reactions, inbound and outbound files, rich blocks, forum-topic threads, native tables, and proactive sends are enabled. Text chunks are capped at 4,000 characters and interactive prompts at 25 buttons; excess choices become numbered text.

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Slack Integration](slack-integration.md)
- [WeCom Integration](wecom-integration.md)
- [Getting Started](getting-started.md)
