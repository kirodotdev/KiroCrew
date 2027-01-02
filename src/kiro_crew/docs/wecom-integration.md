# WeCom Integration

Talk to your Kiro Crew agent from WeCom — through a WeCom (企业微信) AI bot. Create
the bot in your WeCom console, drop in two values, and you're chatting. Replies
stream back live.

> **WeChat vs. WeCom.** Kiro Crew connects through **WeCom (企业微信)**, the work
> edition, using its AI-bot API. It does **not** sign in to a personal WeChat
> account — people message the bot from inside WeCom.

Like Telegram, the connection is outbound-only: Kiro Crew opens a secure
WebSocket to WeCom, so there's no callback URL or open port to manage.

## The easy way: use Settings

Open **Settings → Messaging Channels → WeCom**. Paste the Bot ID and Secret and add the
allowed userids there; the panel validates the credentials, stores them in
`~/.kiro/crew/.env`, and writes the non-secret channel settings to `config.json`.
Restart when the panel asks. Because both values are credentials, do not paste
them into a chat message.

Prefer to wire it up yourself? The manual steps are below.

## Quick start

You'll need a running gateway (`kirocrew gateway`) and admin access to your
WeCom console.

1. **Create an AI bot** — in the WeCom admin console, open **应用管理 → AI 智能体**
   and create a bot. Its settings page shows a **Bot ID** and a **Secret**.
2. **Note the userids** — every WeCom member has a `userid` (账号). Collect the
   ones you want to let in, from each member's page in the admin console.
3. **Save the credentials** to `~/.kiro/crew/.env`:
   ```
   WECOM_BOT_ID=your-bot-id
   WECOM_SECRET=your-bot-secret
   ```
4. **Turn it on** in `~/.kiro/crew/config.json`:
   ```json
   "wecom": {
     "enabled": true,
     "allowed_users": [{ "userid": "zhangsan", "name": "Zhang San" }]
   }
   ```
5. **Restart, then say hi:**
   ```bash
   kirocrew restart
   ```

Message the bot in WeCom and it answers. If it stays quiet, look for
`WeCom WS connected and subscribed` in the gateway log and confirm your userid
is allowed.

Those two values — **Bot ID** and **Secret** — are all Kiro Crew needs. There's
no corp ID, agent ID, callback URL, or AES key to wire up. Good to know about
today's WeCom channel: it renders no tappable buttons, so a list of choices
arrives as a numbered list you answer by typing. Tappable cards do exist in the
AI-bot API; they are not wired up yet.

## Access control

> **Kiro Crew runs on your machine, with your files and credentials.** So it only
> talks to the owner and the userids you name.

- Authorized senders: the **owner** (`KIROCREW_OWNER_ID`) plus anyone listed in
  `allowed_users`. With no owner and an empty list, nobody gets in.
- Whole-company access: set `"allow_all_users": true` (or flip **Allow all
  organization members** in Settings → Messaging Channels → WeCom) to skip listing each userid.
  This is an explicit opt-in — an empty list never means "everyone" — and it
  works because a WeCom AI bot is only reachable inside your own org tenant.
  Members not on the list can chat but get no tools; the owner and
  `allowed_users` keep theirs. Only the default `kas` backend can run such
  a turn; on any other `agent.acp_backend` that member is answered
  "This account cannot answer you on its current setup. Ask its owner." Messages without a userid are still dropped.
- **Direct messages only — one conversation per userid.** A message sent to the
  bot in a WeCom **group** is refused and recorded in the audit log, even from an
  allowed sender. Your session is keyed to your userid, so answering in a group
  would replay that private conversation's history and tool output to everyone in
  the room. Group support needs its own per-group sessions and group allow-list.
- Anyone else is quietly dropped and recorded in the audit log.

## Sending files and screenshots

Send an image, a file, or a voice note and the agent sees it. Images and files are
downloaded and decrypted from WeCom's CDN; a voice note uses WeCom's own
transcript, so nothing extra has to be installed. A screenshot with a caption
works too — the caption comes through with the picture, and a picture with no
caption at all is still delivered rather than ignored. A caption that happens to
look like a command is treated as text: attach a photo captioned `/new` and you get
an answer about the photo, not a reset conversation and a lost picture. Send the
command in its own message to run it.

Per-item ceilings follow WeCom's own: 10 MB per image, 20 MB per file (including an
audio file you attach, which is transcribed locally), 10 items per message. A voice
note has no size ceiling here because its bytes are never fetched — WeCom sends the
transcript. Anything refused is reported rather than silently dropped.

Files the agent sends you go out as native WeCom media. An explicit `file_send`
(or a dashboard upload to a WeCom user) arrives as an image, voice note, video
or file, with any caption sent as a separate text message right after it.
WeCom's outbound ceilings apply: 2 MB per image or voice note, 20 MB per file or
video. An image the agent puts inline in a reply (`![chart](/abs/path.png)`) is
sent too, right after the reply's text, when the file sits in the session's working
directory, its scratch directory or the browser tool's screenshot folder: a JPG or
PNG up to 2 MB arrives as a picture, any other image as a file. Its alt text is not
sent, because a WeCom image message has no caption. A reference that cannot be sent
keeps showing its path.

## Commands

- `/new` (or `新对话`, `清空`) — start a fresh conversation
- `/compact` (or `压缩`) — free up room when the context fills
- `/stop` (or `/cancel`, `停止`) — stop the reply that's running
- `/link` / `/unlink` — mirror the dashboard's replies for this conversation here
- `/help` (or `帮助`, `/?`) — show the command list

While a reply is running, prefix a message to control it:

- `/steer <message>` — fold it into the running reply now
- `/queue <message>` — not supported here; you'll be asked to resend instead

**Approving tools.** WeCom has no approve/deny buttons, so a tool the agent wants to
run is declined unless auto-approve is already on. Turn it on from the dashboard (or
Slack) — it is one grant for the whole machine, it expires on its own, and tools your
policy denies stay blocked either way. There is deliberately no WeCom command for it:
one switch with one answer beats a per-channel copy.

Send commands in your direct chat with the bot. A leading `@mention` is tolerated
and stripped before the command is matched, so `@Kiro /new` also works — but see
[Access control](#access-control): messages sent in a WeCom group are refused, so commands only
take effect in a direct chat.

## Settings reference

Everything lives in the `wecom` section of `config.json`:

| Setting | Default | What it does |
|---|---|---|
| `enabled` | `false` | Turns the channel on |
| `allowed_users` | `[]` | `{ "userid", "name" }` entries allowed to chat (empty = owner only) |
| `allow_all_users` | `false` | Allow every organization member to DM the bot |
| `soft_threshold_pct` | `80` | Context % where the bot can suggest `/compact` or `/new`, on a harness that can compact |
| `hard_threshold_pct` | `95` | Context % hard cutoff |
| `ws_url` | `wss://openws.work.weixin.qq.com` | WeCom AI-bot endpoint |
| `session_folder` | `""` | Folder that WeCom sessions are filed under |

Credentials go in `~/.kiro/crew/.env`: `WECOM_BOT_ID` and `WECOM_SECRET`.

### Delivery destinations

Dashboard delivery uses `target_id` values `user:<userid>`. Named users are shown as unavailable until they message the bot after the gateway starts; with `allow_all_users`, only those warmed direct-message peers are listed. Each destination is revalidated against the current authorization policy before delivery.

**This channel is not an owner-DM target.** Because the peer list is learned from
inbound traffic, "the owner" cannot be resolved to a known person here — a
`send_message` aimed at this channel would risk delivering to whoever last
messaged the bot, so the channel is excluded from that routing entirely. Named
dashboard destinations above still work; only the unqualified owner DM does not.

**If something's off:** no reply usually means the sender's userid isn't allowed
or `enabled` is `false`; a missing `channel started` line means a credential is
unset; if it connects and then goes quiet, the bot may have been removed from
the WeCom console — re-add it and restart.

## Each Bot its own AI bot (WeCom v2, preview)

The channel above is one AI bot all your Bots share. With the **WeCom v2** Feature
Preview, each Bot can have its own AI bot instead, for one-to-one chats and the
groups you list. It is off
by default, and the built-in channel above does not change.

1. Turn on **Settings → Developer → Feature previews → MCP events**, then **Give
   each Bot its own WeCom Bot ID and full WeCom tools**, and restart.
2. Make a new AI bot in the WeCom admin console (**安全与管理 → 管理工具 →
   智能机器人**), turn on **API 模式** with **长连接**, and copy its **Bot ID** and
   **Secret**. Use a bot that neither the built-in channel nor another Bot uses:
   WeCom keeps one connection per bot, so Kiro Crew does not start a second one on
   the same bot, and the Bots page says so.
3. On the Bots page, open the Bot's Profile card → **Channels → Connect WeCom**.
   Paste the Bot ID and Secret, and the WeCom user IDs it listens to. The values go
   to Settings → Secrets, never into `config.json`. Don't know your ID? Leave the
   list empty and save: the Bot then hears nobody. Send the bot a message, and the
   row shows "Not on the list: <ID>, <how long ago>" with an **Add** button.

How it behaves:

- **One-to-one chats** go to the Bot's own chat.
- **Groups** are taken only when you list them. A listed group's message goes to the
  Bot's own chat too, naming who wrote it and which group, and the Bot decides
  whether and where to answer. Any other group's message is dropped before anything
  in it is read. In a group, WeCom hands the Bot only messages that @mention it, and
  only text or text with pictures. Messages from WeCom's AI assistant and from
  WeCom channels (频道) are dropped.
- **Listing a group.** The Bots page has no field for it yet: add the group's chat ID
  to the Bot's WeCom entry in `config.json`, under
  `channel_servers.servers.<entry>.bots.<bot>.allow_conversations`, then restart. To
  find the ID, add the AI bot to the group and @mention it once: the connection's
  `server.log` (under `channel-host/servers/<entry>/` in the Kiro Crew data folder)
  gets one line `"event": "dropped_unlisted_group", "group": "<ID>"`. It names the
  group only, never the message.
- **Who is heard in a group.** People on the list. A `*` in the list, written in
  `config.json`, lets anyone in a listed group talk to the Bot, never in a
  one-to-one chat.
- **What a group can reach.** A group's messages go into the Bot's main chat, so people in the group may learn what the Bot knows from its other chats.
- **User IDs.** The row under the connection names the last five people whose
  messages were dropped because they are not on the list, by ID only (never their
  text). **Add** puts one on the list.
- **Strangers** (anyone not on the list by their own ID) are dropped.
- **Tools follow the Bot chat's approval setting.** On **Trust**, a message from
  anyone on the list runs ordinary tools without asking you, in a one-to-one chat or a
  listed group, and under a `*` from anyone in a listed group, so list only people
  you would let use the Bot as you do. On **Normal** it asks on the dashboard, except for
  what you already set to always allow. On Trust, a question only you may answer still
  asks, and a command one of your deny rules blocks is refused. A short reconnect
  keeps a waiting message live, so it still follows Trust. If the server or Kiro Crew
  restarts and reads the message back from its file, it asks instead. When Kiro
  Workflows can run, that message waits without starting a turn until the chat is off
  Trust and YOLO. Every WeCom message also asks if you started Kiro Crew with
  `--approval yolo`.
- **Replies.** The Bot's text reply to the person who wrote needs no approval in any
  mode. On harnesses such as pi, which do not report their connected tools to the
  approval check, text replies follow the approval setting too. A file, or a message to
  someone else, follows the approval setting.
- **On macOS and Windows** the approval setting works the same. The check that a message
  really came from WeCom is weaker there than on Linux: a program on that computer that
  tampers with the connection's memory could fake a message from someone on the list. On
  Windows chats run without a sandbox, so that includes a program a chat runs.
- **Files.** A file someone on the list sends is kept in memory as the message
  arrives, so the Bot can open it later even though WeCom's link dies after about 5
  minutes. It is gone 24 hours later, after a restart, or when newer files need the
  room (about 200 MB in all); then ask the sender to send it again. A file that is too large (20 MB by default) or cannot
  be fetched does not stop the message: the Bot reads which file is missing and
  why. Each file the Bot sends arrives as its own message.
- **Approvals**, when one is needed, are answered in the dashboard; WeCom shows none.
- **Taken over.** If another program connects to the same AI bot, WeCom moves the
  bot to it. Kiro Crew then stops this connection and does not fight back; the
  Bots page shows it. Stop the other program, then press the connection's restart
  button.
- **Can't reach WeCom.** When the connection keeps failing for about a minute, the
  Bots page says so instead of "Connected". Kiro Crew keeps trying, and the row goes
  back to "Connected" on the next good connection.

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Slack Integration](slack-integration.md)
- [Telegram Integration](telegram-integration.md)
- [Getting Started](getting-started.md)
