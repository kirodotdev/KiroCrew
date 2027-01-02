# Webex Integration

Chat with your Kiro Crew agent from Cisco Webex — on your phone, your laptop,
anywhere. Create a bot on the Webex developer portal, paste one token, and
you're talking.

Webex needs no public URL and no webhooks: Kiro Crew registers a device with
Webex and receives messages over an outbound WebSocket, so it works from
behind a firewall or NAT. Replies finish as one or more messages split at the 7,000 UTF-8-byte transport cap, with a live status placeholder ("🤔 Thinking…" → "🔧 Running: …") while the agent works.

## The easy way: use Settings

Open **Settings → Messaging Channels → Webex**. Paste the bot token and add your Webex
email there; the panel validates the token, stores the credential in
`~/.kiro/crew/.env`, and writes the non-secret channel settings to `config.json`.
Restart when the panel asks. Because the bot token is a credential, do not paste
it into a chat message.

Prefer to wire it up yourself? The manual steps are below.

## Quick start

You'll need a running gateway (`kirocrew gateway`) and a Webex account.

1. **Create a bot** — log in at [developer.webex.com](https://developer.webex.com),
   open **My Webex Apps** under your avatar, click **Create a New App** →
   **Create a Bot**, and fill in the name/username/icon. Copy the **Bot access
   token** shown on the confirmation page (it's displayed only once; you can
   regenerate it later from the app's edit page).
2. **Save the token** to `~/.kiro/crew/.env`:
   ```
   WEBEX_BOT_TOKEN=YmFzZTY0…
   ```
3. **Turn it on** in `~/.kiro/crew/config.json` — your own Webex account email
   is the allow-list:
   ```json
   "webex": { "enabled": true, "allowed_emails": ["you@example.com"] }
   ```
4. **Restart, then say hi:**
   ```bash
   kirocrew restart
   ```
   Search for your bot's username in Webex and send it a direct message.

## Using it in a group space

Spaces are off by default and are a separate, deliberate decision: a reply in a
space is readable by every member, including people your `allowed_emails` list
excludes. Four things have to line up.

1. **Add the bot to the space** — from the space's *People* menu in Webex. A bot
   that is not a member never sees the space at all.
2. **@mention the bot in every message.** Webex delivers a space message to a bot
   ONLY when the message mentions it. An unmentioned message produces no reply
   **and no log line** — the gateway never receives it, so silence there is Webex
   filtering, not a fault. Commands need the mention too, before the slash:
   `@YourBot /new`.
3. **Get the space's ID.** It is an opaque string with no UI that shows it:
   ```bash
   curl -H "Authorization: Bearer $WEBEX_BOT_TOKEN" https://webexapis.com/v1/rooms
   ```
   The `id` of the space you want is what you need. (An @mention in a denied space
   also records the id in the security event log, so a single failed attempt
   surfaces it.)
4. **Turn it on and name the space** — the switch alone grants nothing:
   ```json
   "webex": {
     "enabled": true,
     "allowed_emails": ["you@example.com"],
     "allow_group_rooms": true,
     "allowed_room_ids": ["Y2lzY29zcGFyazovL3VzL1JPT00v…"]
   }
   ```

A space is its OWN conversation, shared by everyone in it — not a branch of your
DM. `/new` there resets the space's conversation and leaves your DM untouched,
and `/sessions` there lists the space's history rather than yours. The agent answers
a space without your memory, lessons, chat folder, board tags or the output of the hooks
on your Hooks page, also when you write in the space's tab on the dashboard. When it is
asked to look them up there, it says that they are left out. A project you
pick for that tab still applies. The output of the agent's own hooks reaches it when
someone writes in the space, not when you write in the tab. When a hook refuses a call,
the agent is told the reason in the space, and in the tab only that a hook refused it.
What the engine loads by itself applies there as in every chat: with Kiro the rules in
`~/.kiro/steering`, with Claude Code your `~/.claude/CLAUDE.md` and your Claude Code
hooks. Keep nothing private in those.

## Commands

| Command | What it does |
|---|---|
| `/new` (or `/start`) | Start a fresh, restart-safe conversation; its first turn adds it to `/sessions` |
| `/compact` | Compress the conversation context. Text after it (`/compact keep the API decisions`) is passed to the compaction; the KAS backend's compaction takes no instructions, so there the text is ignored |
| `/model` | List the models this account can use, and pick one |
| `/agent [name]` | Show the agent and the ones you can pick; `/agent <name>` switches, `/agent default` goes back |
| `/sessions` | List this conversation's earlier sessions |
| `/yolo on \| off \| renew` | Auto-approve every tool for a while (owner only; anyone can read the status with `/yolo`) |
| `/link` | Resume mirroring dashboard replies here (on by default) |
| `/unlink` | Stop mirroring dashboard replies here |
| `/stop` (or `/cancel`) | Stop the current reply and clear the queue |
| `/kirocrew dashboard [2h]` | Get a dashboard login link (**DM only**); it reaches your chats only when your email is `webex.owner_email` |
| `/help` | Show available commands |

`/help` is generated from the same table the parser uses, so it cannot go stale.

In a group space every command needs the bot's @mention in front of it
(`@YourBot /new`), because Webex only delivers mentioned messages. A dashboard
link is a credential every member of a space could read, so that one command is
refused outside a direct message.

### While a reply is running

A message the owner sends mid-reply is folded into the running turn by default;
anyone else's is queued. Prefix it to choose:

| Prefix | What it does |
|---|---|
| `/queue <message>` | Answer it after the current reply finishes |
| `/steer <message>` | Fold it into the running reply now |

Set `messaging.queue_mode` to `queue` to make queueing the default. A queued
message gets a `⏳ Queued` receipt that updates in place, and a burst is answered
as one reply rather than several.

### Approving a tool

When a tool needs your approval the bot posts Approve / Deny buttons on an
Adaptive Card, and the same question as text:

```
🔐 Approve `fs_write`?

Reply 1 to approve or 2 to deny.
```

Press a button, or reply `1` / `2` — either resolves it. The text always ships
alongside the card, so the prompt is answerable even where the card does not
render. Anything that is not an answer is treated as an ordinary mid-turn
message, so you can redirect the agent instead of answering. An unanswered prompt
is **denied** after five minutes.

## Access control

- **Deny-by-default** — an empty `allowed_emails` list rejects everyone.
  Anyone in an org can message a Webex bot, so add only your own email(s).
- **`allowed_emails` lets people run their own turns; the owner holds the
  switches.** Everyone on the list can chat, and their tool calls follow the
  configured approval mode (`agent.approval_mode`; the default `auto` runs most
  tools without asking). So add a second address only for someone you trust to
  run tools on this machine. The owner is the address in `webex.owner_email`, or,
  when that is unset, the one address on `allowed_emails`; with several and no
  `owner_email`, nobody is. Only the owner can turn `/yolo` on, off or renew it
  (it auto-approves tools for the whole process, and the dashboard toggle and CLI
  drive the same grant). While YOLO is off in the dashboard, as it is by default,
  `/yolo on` is refused: turn YOLO on in Settings > Security first. Only the owner
  can also approve a tool (anyone else's Approve or `1` counts as a
  deny), or steer a running reply (anyone else's message is queued as its own
  turn). Under `interactive`, `/yolo` does not approve anyone else's tool calls,
  and a prompt in someone else's direct message ends denied, since only they see
  it. A sub-agent someone else's turn starts, continues or steers, and every run
  under it, gets neither `/yolo` nor `hooks.auto_approve_subagent_spawn`: its
  start asks, and only the owner answers. A Task Runner run their turn starts
  gets no `/yolo` either.
- **`/kirocrew dashboard` gives your own session only to `webex.owner_email`.**
  Anyone on the list can ask for a link in a direct message, but only that
  address gets your own dashboard session, chat included; anyone else's link
  stays under their own address and cannot chat in your sessions. Being the only
  address on the list is not enough here. `/yolo` and `/kirocrew dashboard` both
  write a SEL record naming the sender, so who took a grant or a link is always
  reviewable in the audit log.
- **Direct messages by default** — group spaces are off until you turn them on
  AND name the spaces, because a reply in a space is readable by every member,
  including people your allowed-emails list excludes. Turning the switch on alone
  answers nothing.
- **Files are scanned before the agent sees them** — Webex scans attachments for
  malware, and a file that is still scanning, infected, or unscannable is refused
  rather than handed over.
- **A group turn will not upload a file or mint a dashboard link** — both would
  disclose more than the reply itself, so they stay DM-only. A reply that
  references a local file keeps printing the path in a space instead of shipping
  the bytes.
- **Shared turn pipeline** — Webex turns run on the same TurnDriver as Slack:
  credential redaction, the tool-approval ladder, and security
  event logging all apply.
- **Approvals fail closed** — a prompt nobody
  answers is denied, and a policy that denies this channel blocks an approve
  while still letting a deny through, so a refused tool never hangs. Turning
  `/yolo` on does not weaken the security gate: sensitive paths, the governance
  ceiling and the deny-list all run ahead of auto-approval, so a hard deny still
  wins.

## Settings reference

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `false` | Turns the channel on |
| `allowed_emails` | `[]` | Webex account emails allowed to use this Crew; they run your tools under `agent.approval_mode` (empty = nobody) |
| `owner_email` | `""` | Your own Webex email, also on `allowed_emails`: the owner (see [Access control](#access-control)) |
| `allow_group_rooms` | `false` | Answer in group spaces, not just DMs |
| `allowed_room_ids` | `[]` | Spaces the bot may answer in (empty = none) |
| `reply_in_thread` | `true` | Reply under the message's own thread |
| `wdm_base` | `""` | Pin the Device Manager host, which must be an https Webex host (empty = discover it) |
| `soft_threshold_pct` | `80` | Context % where the bot suggests `/compact` |
| `hard_threshold_pct` | `95` | Context % where the bot force-compacts |
| `bot_token` | `""` | Token fallback if `WEBEX_BOT_TOKEN` isn't set |
| `session_folder` | `""` | Folder that Webex sessions are filed under |

Prefer the `WEBEX_BOT_TOKEN` env var over `bot_token` — it keeps your secret
out of `config.json`.

### Delivery destinations

Dashboard delivery uses `target_id` values `user:<email>` for allow-listed DMs and, when group spaces are enabled, `room:<room-id>` for allow-listed spaces. Each destination is revalidated against the current allow-list before delivery.

**If something's off:** no reply usually means your email isn't in
`allowed_emails` or `enabled` is `false`; a missing `Webex channel started`
line in the logs means the token isn't set or is invalid. In a group space, no
reply and no log line means the message did not @mention the bot (Webex never
delivered it); a reply refusal with nothing in the log but a
`denied_room_not_permitted` security event means the space is not in
`allowed_room_ids`.

In Settings:

- **Enable Webex channel**: The channel starts with the gateway once a bot token is set. The
  token is the bot's access token from developer.webex.com, under My Webex Apps.
- **Allowed emails**: Webex account emails permitted to DM the bot. Empty = nobody (fail
  closed). Anyone in an org can message a Webex bot. Add only your own.
- **Answer in group spaces**: Off by default. A reply in a space is visible to everyone in it,
  including people not on the allowed-emails list.
- **Allowed space IDs**: Empty means no space is answered. Turning the switch on alone grants
  nothing, and the sender must also be on the allowed-emails list. The steps above show how to
  get the space's ID.
- **Reply in thread**: Reply under the message's own thread when it has one, which keeps a busy
  space readable.
- **Soft context threshold %**: After a turn that passes this percentage, the bot suggests
  `/compact` or `/new`.
- **Hard context threshold %**: After a turn that passes this percentage, the bot compacts
  without waiting for your reply. Both need an Agent Harness that takes `/compact`.

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Slack Integration](slack-integration.md)
- [Telegram Integration](telegram-integration.md)
- [WeCom Integration](wecom-integration.md)
- [Getting Started](getting-started.md)
