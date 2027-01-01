# Discord Integration

Talk to your agent from Discord DMs and explicitly approved server threads.
The channel connects outbound over Discord's Gateway WebSocket, so it works
behind NAT and firewalls with no webhook, public address, or inbound port.

## How the bot behaves

| Context | Behavior |
|---------|----------|
| **DMs** | Responds to messages from an allow-listed user. No `@mention` needed. |
| **Approved server threads** | Responds when both the sender's user ID and the exact thread ID are allow-listed. Everyone who can view the thread can read replies and tool output. |
| **Allowed server channels** | Opt-in. An allow-listed user's message in an allow-listed channel opens a fresh public thread and the turn runs there, never in the shared channel itself. Off unless you add channel IDs. |
| **Allowed forum channels** | Opt-in, through the same `allowed_channel_ids` list. Each post an allow-listed user opens in the forum is its own session, answered in the post. A post someone else opened stays ignored, even when an allow-listed user replies in it. Needs `auto_thread` on, like allowed channels. |
| **Every other server channel** | Ignored, including a channel ID entered in the *thread* allow-list by mistake: Kiro Crew verifies the Discord channel type before running a turn. |
| **Unknown users, threads or channels** | Denied. Security-relevant attempts are audited; unrelated guild chatter is discarded silently. Empty user allow-list denies everything; empty thread and channel allow-lists mean DMs only. |

Discord represents threads as specialized guild channels with their own channel
IDs. Forum posts are threads too: add one post's ID to `allowed_thread_ids`, or
the forum's own ID to `allowed_channel_ids` to answer every post an allow-listed
user opens there (media channels work the same way). Group DMs are different and
are not supported by Discord's bot API.

## Setup

### 1. Create the app

Open the [Discord Developer Portal](https://discord.com/developers/applications),
click **New Application**, and name it.

### 2. Get the bot token and choose intents

On the app's **Bot** page, click **Reset Token** and copy it. Discord shows the
token only once; treat it like a password.

- **DMs only:** leave Presence Intent, Server Members Intent, and Message Content
  Intent **OFF**. DM content is always delivered.
- **Server threads:** enable **Message Content Intent**. Discord requires this
  privileged intent to deliver guild/thread message text. Presence and Server
  Members intents remain unnecessary.

Kiro Crew requests the guild/message-content Gateway intents when either `allowed_thread_ids` or `allowed_channel_ids` is configured, so DM-only installs keep the narrower intent set.

Once a token is saved, **Settings → Messaging Channels → Discord** asks Discord whether Message
Content Intent is on and shows the answer under the setup guide. When a server
thread or channel is allowed and the intent is off, it says so and links to the
app's **Bot** page. The check runs again when you return to the tab.

### 3. Install the bot

On **Installation**, enable **Guild Install** and select the **`bot`** and
**`applications.commands`** OAuth scopes.

`applications.commands` is what makes the `/` command menu appear inside a
server. Kiro Crew publishes its command set to Discord at startup, so the menu
is populated for you. The scope is **not** required to use Kiro Crew: every
command is also a `!`-prefixed text command (`!help`), and those are the floor:
they work in a DM and in an approved thread whether or not the slash menu is
installed. If you installed the bot before slash commands existed, re-run the
install URL below to pick the scope up; nothing breaks if you do not.

For DMs only, no guild permissions are required. For server threads, grant:

- **View Channel**
- **Read Message History**
- **Send Messages in Threads**
- **Add Reactions** (mid-turn steer receipts and the phase markers)
- **Create Public Threads** (only if you use `allowed_channel_ids`, which answers
  in a thread opened from your message)

Once the bot is connected, Settings -> Messaging Channels -> Discord shows both invite
links (DMs only, and with thread access) with your application id filled in. The first asks
for no server permissions. Pick the second if the bot should also read and reply in server
threads. Either way, the agent runs only where the allow-lists let it.
A manual thread-capable install URL is:

```text
https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=309237711936
```

`permissions=309237711936` is the bitwise OR of exactly the permissions listed
above: View Channel (`1<<10`), Send Messages in Threads (`1<<38`), Read Message
History (`1<<16`), Add Reactions (`1<<6`), and Create Public Threads (`1<<35`).

This permission set does not grant **Send Messages** in normal server channels.
For a private thread, explicitly add the bot to that thread if Discord does not
already show it as a member.

### 4. Find the user and thread IDs

Enable **Discord Settings → Advanced → Developer Mode**.

- Right-click your own name → **Copy User ID**.
- Right-click the thread → **Copy Channel ID**. Use the thread's own ID, not its
  parent channel ID.

Both values are long numeric snowflakes, for example `284102345871466496`.

### 5. Configure Kiro Crew

In **Settings → Messaging Channels → Discord**, enable the channel, paste the
bot token, add every user who may run the agent, and optionally add approved
server thread IDs.

Or edit the local configuration directly:

```bash
# ~/.kiro/crew/.env
DISCORD_BOT_TOKEN=<your bot token>
```

```json
// ~/.kiro/crew/config.json
{
  "discord": {
    "enabled": true,
    "allowed_user_ids": ["123456789012345678"],
    "allowed_thread_ids": ["234567890123456789"],
    "allowed_channel_ids": ["345678901234567890"],
    "auto_thread": true
  }
}
```

Omit `allowed_thread_ids` and `allowed_channel_ids`, or leave them empty, for
DMs only. `allowed_channel_ids` lets an approved user start a turn from a shared
server channel; the turn itself always runs in a public thread opened from that
message, so `auto_thread` (default `true`) must stay on for those channels to
work at all. `soft_threshold_pct` defaults to `80` and is clamped to 1-100; `reactions_enabled` defaults to `true`, `show_thinking` defaults to `false`, `show_timing_footer` defaults to `true`, and `session_folder` defaults to empty. The bot token belongs in the `DISCORD_BOT_TOKEN` credential (env / `.env` / credential store), not in `config.json`, which an agent can read. A `discord.bot_token` value is still honoured as a legacy fallback, but the credential takes precedence and is the supported place for it.

### 6. Save, or start the gateway

A running gateway applies Discord settings when you save them in Settings, or
when you edit `config.json` or `.env`, with no restart:

- The allow-lists, `auto_thread`, the reaction, thinking and footer toggles, the
  threshold and the session folder apply to the next message.
- A new bot token for the same bot reconnects the running bot with it. The
  token is checked with Discord first. Settings does not save one Discord
  rejects, and a rejected token edited into `.env` is not applied: the current
  connection keeps running either way. Turns already running finish.
- Adding the first server thread or channel, or removing the last one,
  reconnects with the intents that needs: a DM-only connection asks for direct
  messages alone, and a thread-capable one adds Message Content.
- Turning Discord on or off, a token for a different bot, or clearing the token
  restarts the Discord channel inside the gateway.

If the gateway is not running yet, start it:

```bash
kirocrew restart
```

The Settings page shows **Connected** once Discord accepts the IDENTIFY
handshake and sends READY. If Discord refuses the thread intents with close
code 4014 on a save, the bot stays connected for DMs only and the save says
so. If it refuses them when the gateway starts, the Discord channel stops. In
both cases, enable Message Content Intent in the Developer Portal, then save
again; the save reconnects with the thread intents.

### 7. Test both paths

- **DM:** click the bot's name → **Message**, then send `!help`.
- **Thread:** open an approved thread and send `!help`. No `@mention` is needed.
- **Negative check:** send `!help` in an unapproved parent channel; the bot must remain silent.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Enabled, but no Discord activity | Token missing, or the gateway is not running | Save the bot token in Settings (or set `DISCORD_BOT_TOKEN`); start the gateway if it is stopped |
| Gateway closes with 4004 | Bad or reset token | Reset the token and save the new one in Settings; the bot reconnects with it |
| A save warns about close 4014 after adding a thread | Message Content Intent is disabled, so the bot stays on DMs only | Enable it on the Bot page, then save again |
| DMs are ignored | User ID is missing/wrong | Add the numeric user ID; inspect `kirocrew security events` |
| Thread is ignored but DMs work | Thread ID missing/wrong, bot cannot view it, or Message Content Intent is off. For a thread the bot opened: its parent channel was removed from `allowed_channel_ids`, or someone else opened the thread. For a forum post: the forum is not in `allowed_channel_ids`, or the post's opener is not in `allowed_user_ids` | Copy the thread's Channel ID, check permissions/membership, enable the intent, save again. A thread a person opened outside an allowed forum needs its ID in `allowed_thread_ids` |
| Parent channel is ignored | The channel is not in `allowed_channel_ids` | Use an approved thread, or add the parent channel ID to `allowed_channel_ids` to open public turn threads |
| Bot can read but cannot reply in a thread | Missing guild permission or private-thread membership | Grant View Channel, Read Message History, Send Messages in Threads; add the bot to private threads |
| Logs are silent on successful connection | `agent.log_level` is `WARNING` | Trust the Connected badge or lower the log level |

## Access control

- **Everyone on `allowed_user_ids` runs your tools.** Their turns follow
  `agent.approval_mode`: under the default `auto`, their tool calls run without a
  prompt, as yours do. The deny rules, sensitive-path checks, governance ceiling
  and OS sandbox still apply to them as they do to you. Only add people you would
  let run your tools. To have their calls that need approval denied, set
  `agent.approval_mode` to `interactive` and `discord.owner_id` to your own user
  ID (it must also be on `allowed_user_ids`). Both apply with no restart: you
  get the prompt for your own calls, and theirs are denied.
- **Two allow-lists for threads.** A server-thread turn runs only when both the
  sender and exact thread are approved. An empty user list denies all traffic;
  an empty thread list preserves DM-only behavior.
- **Channel-type verification.** Kiro Crew resolves an approved guild channel
  through Discord and accepts only announcement, public, or private thread
  types. Accidentally entering a normal channel ID does not enable it.
- **Global intent scope.** Enabling any server thread or allowed parent channel turns on Discord's global Message Content intent. Discord then delivers content from every server channel the bot can see; Kiro Crew immediately discards traffic outside approved threads and parent channels and does not audit routine background chatter.
- **Shared output warning.** Every member who can view an approved thread can
  read agent replies, tool output, and interactive approvals, including each
  approval's tool input. Credentials are redacted from that input, but other
  contents such as file paths and command text are shown. Approve only
  threads whose membership and history are appropriate for that disclosure. An
  allowed *channel* is wider still: anyone who can see the channel can open the
  public thread a turn runs in, so only add a channel whose whole membership may
  read what the agent writes. Each thread the bot opens that way is recorded in
  the audit log.
- **Opened threads survive a restart.** After a restart or update, your next
  message or command in a thread the bot opened is answered again once Discord
  confirms the bot opened it under a channel that is still in
  `allowed_channel_ids`. Replies from the dashboard reach that thread again after
  that first message. To stop the bot answering in every thread it opened
  under a channel, remove that channel from `allowed_channel_ids` and restart
  the gateway. A config reload alone keeps those threads answering until the
  next restart. Removing one thread's ID from `allowed_thread_ids` stops that
  thread at once, and the bot does not re-admit it until the next restart.
- **Forum posts follow the same rules.** A post in an allowed forum is admitted
  once Discord confirms the parent is a forum and the post's opener is in
  `allowed_user_ids`. Like an allowed channel, a forum needs `auto_thread` on:
  with it off, its posts get no reply. The grant is recorded in the audit log
  (`forum_post_authorized`) and survives a restart the same way. Removing the
  forum or the opener takes effect at the next restart; to stop one post at
  once, add its ID to `allowed_thread_ids` and then remove it. Anyone who can
  see the forum can read every admitted post.
- **Slash commands answer privately.** Every `/` command reply is ephemeral, so
  only the person who ran it sees it, which is what keeps a refusal, a status
  line or the `/model` list out of a shared thread. A reply that is not ready
  within Discord's 15-minute interaction window is dropped, never posted to the
  thread instead.
- **No credential-minting or approval-granting command.** Discord's command set
  is deliberately narrower than Slack's: nothing here mints a dashboard login
  link or changes the gateway's auto-approve grant. Those act on the OPERATOR's
  authority rather than the caller's, and the machine running the gateway (or the
  dashboard itself) is where they belong -- an allow-listed chat participant is
  authorized to drive the agent, which is a different claim, though driving it
  still runs your tools (see the first point above).
- **Conversation scope.** Approved participants in one thread share that
  thread's agent session and context. DMs remain isolated per user.
- **Token handling.** The token lives in `~/.kiro/crew/.env` (mode 0600), is
  masked in Settings, excluded from agent subprocess environments, and can be
  changed only from the machine running the gateway.

## Usage

Send a DM or message an approved thread. Replies stream in place and long answers split across messages.

**Settings → Messaging Channels → Discord** has three switches for what you see of a turn. With
`reactions_enabled`, an emoji on your message shows the agent's phase (queued, thinking,
coding, done). With `show_thinking`, the bot can post a preview of the model's reasoning as
its own small note. With `show_timing_footer`, a line under the reply can show the turn's time
and context use, such as `Finished in 12s · ctx 8%`. Choice buttons still post when it is off.
At `soft_threshold_pct`, the bot can suggest `!compact` or `!new`, on a harness that can
compact.

Discord ingests incoming attachments and can upload local image references from completed replies. Outbound uploads are limited to 10 files, 10 MiB per file, and 25 MiB total per reply.

Every listed command accepts both `!` and `/` prefixes; the `/` form is Discord's own command menu,
which autocompletes as you type and answers **only to you**, so nobody else in a
shared thread sees the reply (in a DM, `/sessions` and `/bot` show their picker as
an ordinary DM message). The `!` form is plain message text that posts its reply
where everyone in the conversation can read it, and it always works, including
before the `applications.commands` scope is installed.

| Command | Effect |
|---------|--------|
| `!new` / `!start` | Start a fresh conversation (shared for the current thread) |
| `!compact` | Compress the current conversation context |
| `!model [name]` / `!models` | Pick the model from a button list of what your account can use; `!model <name>` switches straight to a model on that list (`auto` for Auto) |
| `!agent [name]` / `!agents` | Show the agent and the ones you can pick; `!agent <name>` switches, `!agent default` goes back. A Bot is not an agent here: use `!bot` |
| `!temporary <msg>` | Make this conversation temporary, then answer `<msg>`: it reads no memory and saves nothing |
| `!incognito <msg>` | Make this conversation incognito, then answer `<msg>`: it can read memory but saves nothing |
| `!status` | Show runtime stats, the active agent, and whether auto-approve is on |
| `!sessions` / `!session` | In a DM, pick a recent dashboard or same-DM session and continue it here (owner only) |
| `!bot [name]` / `!bots` | In a DM, talk to one of your Bots here, in its own thread (owner only) |
| `!link` / `!unlink` | Resume or stop mirroring dashboard replies here (on by default) |
| `!stop` / `!cancel` | Stop the current reply and clear your queued messages (the reply's ⏹ Stop button does the same) |
| `!help` | Show commands |

In the `/` menu, the argument of `/agent`, `/model`, `/sessions` and `/bot`
suggests matches as you type (up to 25). `/agent` and `/model` suggest in a DM
and in an approved thread. `/sessions` and `/bot` suggest session and Bot titles
only to the owner, and only in a DM; anywhere else the list stays empty, since
those titles are private. A suggestion only fills the argument in: the command
you send is checked as usual.

`!queue <msg>` and `!steer <msg>` control a reply that is already running. They
are message prefixes rather than commands, so they are deliberately absent from
the `/` menu: a menu tap sends the bare word, which has no message to act on.

### Ask Kiro about a message

Right-click a message (long-press on mobile), choose **Apps**, then **Ask Kiro
about this**, the Discord counterpart of Slack's message shortcut. Kiro answers
in the same DM or approved thread: first a line linking the message, which
everyone there can see, then the reply, which streams below it as usual. If a
reply is already running, the request is steered into it or queued, the way a
typed message is.

- **The message is quoted as data.** Anyone can have written it: another member,
  a bot or a webhook. The agent is told it is someone else's text, so a `!new` or
  any other command inside it is read as words and never runs. Credentials in it
  are redacted.
- **Only the text is sent.** Attachments and embeds are not read; Kiro is told
  how many there were.
- **Gated like a `/` command.** It works for people in `allowed_user_ids`, in a
  DM or an approved thread. Anyone not in `allowed_user_ids` gets no reply at
  all; in a channel that is not an approved thread you get a private refusal.
  Neither starts a turn.
- It appears with the `/` menu, once the `applications.commands` scope is
  installed. Slack's comment box is not offered; send a follow-up message to add
  your own question.

### Private conversations

These work as Slack's `!temporary` and `!incognito` do, with the same limits.

- **`!temporary` / `!incognito`** apply to the whole conversation from that message
  on, not only to the one message. While a conversation is private, Kiro Crew keeps
  no transcript of it and does not mirror it to the dashboard, and the agent cannot
  write Kiro Crew memory. A temporary conversation also takes no Kiro Crew memory or
  lessons into its prompt. Sent with nothing after it (or as `/temporary` or
  `/incognito`), the modifier only turns the mode on. `!new` starts a new
  conversation, which is no longer private.
- **What they do not cover.** The agent process is not told about the mode: if
  ACP frame recording is on, it still records the conversation, and a Claude Code
  agent still uses its own automatic memory. Slack and Telegram have the same limit
  today, so do not treat a modified conversation as fully private.
- **On a file.** A modifier at the start of a file's caption applies too, and the
  file is answered in the private conversation.
- **Refusals.** Both are refused while a reply is running: send them again once it
  finishes. They are also refused in a conversation that continues a dashboard
  session or a Bot (`!sessions`, `!bot`), whose mode is set on the dashboard, and in
  a conversation that also ran in its dashboard tab: send `!new` first there. They
  cannot follow `!queue` or `!steer`. When a modifier is refused, Kiro Crew does
  not process your message.

### Continuing a Discord conversation from the dashboard

A Discord conversation is its own mirror: every turn of that session is
delivered back to the Discord channel it is read in, including the turns you
later take from the session's dashboard tab. Nothing to switch on — the binding
is (re-)asserted on each message you send, so it also survives a gateway
restart or a rival claim that took it away.

`!unlink` turns it off, and the refusal is remembered: without that, "off" would
last exactly until your next message, since a conversation with no binding is
indistinguishable from one that was never linked. `!link` re-enables it. Neither
touches a binding you set explicitly from the dashboard to some other target.

### Continuing an earlier session from Discord

In a DM, `!sessions` lists your 10 most recent dashboard conversations plus earlier
generations of this same Discord DM. It never exposes native sessions belonging to
another Discord user, agent, shared thread, or messaging channel. Tap one and that
session continues in this Discord conversation: the last five messages are replayed
for context, and everything you send afterwards goes to that session instead of your
own Discord conversation. `!unlink` releases it and returns you to your Discord
conversation; `!new` releases it and starts a fresh Discord conversation. `!new`
persists the new generation before replying, so a gateway restart cannot return the
next message to the old conversation. The first real turn adds it to `!sessions`.

While a session is resumed, `!compact` compresses **that** session's context and
`!stop` cancels **its** running turn. Replies from the dashboard for a resumed
session also appear in Discord, so you can hand work back and forth.

`!session` (singular) is accepted as a typo-safe alias, including with a trailing
phrase — without it the message reaches the agent as ordinary chat text, which
reads as "the feature isn't installed" rather than "you typed it wrong".

### Talking to a Bot from Discord

In a DM, `!bot` lists your Bots whose own thread is open in the dashboard; tap one
to continue that thread here. `!bot <name>` connects the Bot it names at once
(`/bot` is the same command). It is the same binding as a `!sessions` pick, with
the same owner-only rule and the same `!unlink` to leave: your messages go to the
Bot's own thread, and its replies there, including the ones that follow a
worker's report, come back to this DM. Because the Bot runs in its own thread, it
keeps its worker. A Bot whose thread is not open is not listed, and the list says
so: open it once from the Bots page and send it a message. Cards, guides and the Bot's changes to its own name or face still
need a message you send in the dashboard. A reply the Bot was already writing
when you connected is not sent here, because that turn read its work under the
thread's earlier, unmirrored state; the next reply is.

#### Seeing and releasing it from the dashboard

A resumed session is **two-way**: what you type in the dashboard is also
delivered to Discord, and Discord messages arrive in that session. Because that
is otherwise invisible from the dashboard side, the resumed session shows a chip
in its chat header — `Driven from Discord DM`. The chip opens a menu with the
session's linked surfaces for Discord, the same rows the session menu lists. Each
row carries a **Two-way** or **One-way** tag and offers:

- **Pause replies to Discord DM** — replies stop going to Discord, but the
  connection stays; **Resume replies to Discord DM** turns them back on.
- **Unlink from Discord DM** — removes the connection, the dashboard-side
  equivalent of `!unlink`. Re-attach with `!sessions` from the channel.

The binding is stored per session and survives a gateway restart. A session can
only be active in one place at a time — if it is already attached to Slack or
another channel, Kiro Crew refuses and tells you where it lives, rather than
moving it silently.

A dashboard reply mirrored to a Discord DM keeps arriving across gateway
restarts. If the gateway's token-signing key is rotated, that delivery stops
until you link the session again from the dashboard.

If you message a resumed session while it is busy with a turn started on the
dashboard, your message is steered into that turn or queued in that dashboard
session, by the same `!steer` / `!queue` / default-mode rules. The DM confirms
which one happened. A message with attachments, one that meets a full queue, and
one for a session that was closed or moved are refused, and the DM says so.

`!sessions` and `!bot` are **owner-only**. Session listing and resume can reach
any dashboard conversation plus this DM's native generations. Set
`discord.owner_id` to your own user ID to name the owner; it must also be in
`discord.allowed_user_ids`, because it admits nobody on its own. When
`owner_id` is empty, the owner is the only entry in `discord.allowed_user_ids`.
With two or more allowed users and no `owner_id`, Kiro Crew cannot tell which
one owns the workspace and refuses the command instead of guessing. Changing
`owner_id` applies to new sends and stops a send already in flight to the old
owner before its next part; to cut someone off, remove them from
`discord.allowed_user_ids`, which also stops a message already in flight to them. Incognito and temporary sessions are
never listed, and session titles plus replayed messages are scrubbed of
credentials, inside URLs too, before they reach Discord.

The same owner is the only one who answers a tool approval. Anyone else's
**Approve** press counts as **Deny**, a turn they start shows no approval prompt
(under `interactive` its tool calls are denied), and the YOLO grant and trusted
sessions approve only the owner's tool calls. A message anyone else sends while a
reply is running, `!steer` included, waits and is answered after that reply as
their own turn. A sub-agent their turn starts, continues or steers, and every run
under it, gets neither grant nor `hooks.auto_approve_subagent_spawn`: its start
asks, and only the owner answers. A Task Runner run their turn starts gets no YOLO
either. A dashboard chat tied to Discord
takes messages back only from the owner's own DM: a tie to an approved thread or
to another user's DM sends the chat's replies there, but messages written there
do not reach the chat.

Each reply ends with a small "Finished in 12s · ctx 8%" line showing how long the
turn took and how full the context is. Turn off **Reply time and context line**
in Settings -> Messaging Channels -> Discord (or set `discord.show_timing_footer` to
`false`) to hide it from the next reply on; choice buttons still post.

While a reply is running, prefix a message with `!steer` to fold it into the
running turn or `!queue` to answer it afterward. The reply being written carries a
⏹ Stop button that does what `!stop` does, for anyone who could send `!stop` there; it
goes away when the reply finishes, and a press on an old one stops nothing. The button
arrives with the reply's first text or tool line, so while the agent is still thinking
before either, send `!stop`. `[OPTIONS:]` choices render as
buttons, with a "Choose several…" menu under them that sends every choice you
tick as one answer. A list of more than 20 choices shows as menus of 25 instead
(up to 125), and you can tick one or several in a menu. A menu answers once and
only for the latest question, so an older one, or one from before a restart,
sends nothing. Interactive tool approvals render as Approve/Deny buttons under
the tool's name, its MCP server when it has one, its stated purpose, and its
input, each shown as code so Discord formatting in them never renders.
Credentials are redacted from what the prompt shows. A field is shown only if
it is plain printable ASCII (the input may also hold tabs and line breaks):
any other character, such as an accent, a non-Latin script, an emoji or an
invisible character, replaces that field with a "hidden" notice, as does
formatting that disguises a credential. The tool name, MCP names and purpose
are never shortened: one that holds a backtick, starts or ends with a space,
or is longer than 200 characters (100 for an MCP name) is hidden instead. A
long input is cut to fit one Discord message and marked `… [truncated]`. A
prompt waits `agent.tool_approval_timeout_secs` (default 600 seconds), as on
Slack, and an unanswered one is denied. A
sub-agent spawn started from Discord asks for approval the same way, with
Approve/Deny buttons in the DM or thread it came from; there is no Trust button,
because standing trust is granted only on the dashboard. With `messaging.dm_scope` set to `unified`, a DM session cannot be traced back to
one conversation, so its spawn approvals go to Slack or the dashboard instead.

### Change cards

When the owner asks Kiro to change one of its own settings in a DM or an
approved thread ("make your answers brief"), the change card it proposes shows
up in that conversation too, with **Apply** and **Decline** buttons, and
**Undo** once it is applied. The same card waits in the dashboard, and the
message changes whenever the card does, wherever it was answered. Only the
owner's own typed message can raise a card here, and only the owner's press
counts: anyone else who presses a button is told privately that only the owner
can, and the press is recorded in the security log. A message anyone else sends,
an option press, a reminder or a message folded into a running reply raises no
card. A card that needs a secret never asks for it in Discord: it links to a
one-field page in the dashboard instead, and a card that signs in to an account
links to its chat there. If the card was changed in the dashboard after Discord
showed it, a press applies nothing and asks you to read the card again. A
conversation you disconnected from its session in the dashboard gets no card
and no update. A card
too long for one Discord message shows no buttons, only a link to answer it in the
dashboard. When Kiro Crew listens on one network address that is not this
computer's own, no press can reach it, so every card shows no buttons, only a
link to answer it in the dashboard. The very first message of a new
conversation can raise a card too: the conversation's dashboard chat opens for
it. Everyone in the conversation can read the card, so a card for an MCP server
names the environment and header entries it adds, changes or removes without
their values, which only the dashboard shows.

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Getting Started](getting-started.md): install, first run, connecting a channel
- [Configuration](configuration.md): the config file and environment variables
