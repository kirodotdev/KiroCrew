# Channel host (`channel_host/`): chat apps as channel MCP servers

Issue: [#51389](https://github.com/kirodotdev/KiroCrew/issues/51389). The
built-in channels ([messaging.md](messaging.md)) are unchanged and keep working;
this is a second, opt-in path beside them.

A channel server is a process that serves one chat app account over MCP. It runs
as its own process, never inside the gateway or the core MCP server, and imports
nothing from `kiro_crew`. The host below is generic and names no chat app. What a server must do is the contract on this page: the
`CHANNEL_*` environment the host sets, the per-key tool list, and `events_poll`.

## The Slack server (`kirocrew_channel_slack`)

Kiro Crew ships one channel server in its package: `src/kirocrew_channel_slack/`,
a top-level package beside `kiro_crew` that `kiro_crew` never imports. It runs as
its own process, started by the host from an entry such as
`"command": ["<the gateway's python>", "-P", "-m", "kirocrew_channel_slack"]`; its one
added dependency, `mcp==2.3.0`, is in `install_requires`, and Slack's Web API and
Socket Mode come through `slack-sdk`, which core already pins. Its environment is
listed in `server.py`'s docstring: `SLACK_ENV_FILE` (an owner-only file holding
`SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`, so the gateway config names a path, never a
token), `CHANNEL_REAL=1` for real Slack (Socket Mode inbound, journaled and fsynced
before each ack, an envelope from a workspace other than the token's acked and dropped, history backfilled on connect; a message from a channel, private channel or group DM is backfilled only when it mentions the bot, until a live message of that kind shows the app subscribes to every message of it, so a mention-only app is not handed other bots' requests; a reaction's author is looked up with `users.info`, so a bot's reaction is a bot's under `"*"`; each message's sender is named from the `user_profile` (a bot's, `bot_profile`) Slack puts on the message, else `users.info`, and its conversation from `conversations.info` (`names.py`: a name a message's profile carried is learned for that id, so its later reactions, clicks and profile-less posts are named with no lookup; cached an hour, a failure or missing scope for a minute, the bot check reusing a successful answer but asking again past a cached failure, and keeping each successful classification for the feed's life, apart from the name TTL; a DM is named by its person, a private channel or group DM only when the token can read it, which the shipped manifest's `channels:read`/`im:read` do not cover; a lookup runs on its own thread; a live Socket Mode event takes only cached names, so its ack never waits, and a backfilled message waits at most 1.5 s; a missing name leaves the ids alone and the cache fills for the next message) into the event's `user_name` and `channel_name`), `SLACK_REPLY_ONLY` (per bot: a message opens its conversation only for the bots whose sender list hears its author),
`SLACK_SEED_SINCE_S`. Its bot token scopes and Socket Mode events are owned by
`website/src/pages/members/slackChannelManifest.ts` (the Bots page's app manifest):
the four `*:history` scopes, `channels:read`, `im:read`, `users:read`,
`chat:write`, `reactions:read`, `reactions:write`, `app_mentions:read`, `files:read`
and `files:write`, and the four `message.*` events, `app_mention` and
`reaction_added`. `test/channel_slack/test_app_manifest_scopes.py` fails when the
server calls a Slack method or handles an event those lists do not cover, or when
they ask for one it does not use. Its unit tests are `test/channel_slack/`; the end-to-end runs
against a fake Slack, and the live scripts a person runs against real Slack, are in
`scripts/channel_slack/`.

`channel-servers/slack-rs/` is a Rust build of the same server: the same
environment, tools, schemas, error texts, `inbox.json` queue and Socket Mode journal
and marks, so either can take over the other's state directory. It holds every
control on this page the Python server holds: the `CHANNEL_TYPE` refusal, the
posture gate, `set_posting`, the per-bot reply grants, the Stop side query, unfurls
off, the workspace check on each envelope, the `users.info` bot check, the
mention-only backfill rule, the state-directory lock, the exit with its host and
the `O_NOFOLLOW` state files. Only its text scrub comes from elsewhere: it cannot
import `kiro_crew`, so it sends each model call's arguments as an `{"args": ...}`
line to the `CHANNEL_POSTURE_GATE` process it keeps running (`posture --serve`
answers those with `channel_host/scrub_gate.py`), refuses a call that gets no
answer, and so needs that gate on fake Slack too; it starts no second Python
process. Measured on a fake Slack after one scrubbed post: the Rust server about
5 MB resident plus about 49 MB for that gate, against about 77 MB for the Python
server; on real Slack the Python server also runs a posture gate (about 48 MB), so
a bot there costs about 54 MB on the Rust build against about 125 MB.
`channel-slack-rs.yml` checks the crate's format, lint and tests on every change to
it, and runs `e2e_fake_slack.py` and `e2e_files.py` against the built binary (they
run it when `SERVER_COMMAND` holds its argv as a JSON list) on every change to
either server, the channel host or those scripts.

Each platform wheel (`build-platform-wheels.yml`: Linux x86_64 and aarch64, macOS
arm64 and x86_64) carries the Rust build at
`kirocrew_channel_slack/bin/kirocrew-channel-slack`
(`scripts/kas_platform_wheel.py --channel-slack-bin`), with the license and notice
texts of every crate it is built from beside it in `THIRD-PARTY-NOTICES.txt`
(`packaging/slack_rs_notices.py`, which fails the leg when a crate has no license
file). The Linux legs build it in the
digest-pinned `manylinux_2_28` image, so it needs no glibc past the 2.28 floor the
wheel's tag promises, and a gate fails the leg when `objdump -T` shows a later
`GLIBC_` version. `python -m kirocrew_channel_slack` execs it only when the entry's
`env` sets `SLACK_RUST_SERVER=1` and it is there and executable; otherwise (the
default, the pure wheel, Windows, a source checkout) the Python server runs, so an
entry's `command` is the same everywhere. The build stays opt-in until it has run
against real Slack on each platform wheel.

## What the bot sees

A bot gets a channel's tools only when its agent spec lists the stdio facade for
that server and the server entry names that bot:

```json
"mcpServers": {
  "chat": {
    "command": "<python with kiro_crew>",
    "args": ["-P", "-m", "kiro_crew.channel_host", "connect", "--server", "chat", "--bot", "momo"]
  }
}
```

`connect` (`channel_host/connect.py`) reads the bot's action key from the host's
owner-only key file, `<data home>/channel-host/keys/<server>/<bot>.json` (one per
bot, holding only that bot's key), and relays the
session's MCP traffic to the server through `channel_host/facade_bridge.py`'s
`ChannelBridge`, a `kas_http_bridge.Bridge` that keeps the header in that process and
follows no redirect. On every `tools/call` it asks the two gates the core
`send_message` tool asks, for the bot's own session (both written into the key
file): its `capabilities.messaging` grant and its `channels` member for the entry's
`channel_type`. It boots the platform first so the policy ceiling is read. It answers a denied call with an
error and sending nothing, and it passes every string argument through
`redact_exfiltration_urls_then_credentials`, the scrub the built-in channel posts
get. A bot the entry does not name has no key: `connect` exits 2 with one line and
the session has no such server. Every request carries the bot's key, and the facade
read the URL once, so each connection it opens writes nothing until the server that
accepted it runs as the facade's own OS user, read from that connection's own server
end (`platform_compat.loopback_peer_is_this_users`), never from whatever listens on
the port by then; a server of another user, or one whose owner cannot be read, fails
that request as unreachable, and the key is not sent.

The server filters `tools/list` per bearer key, so a bot lists only model tools
(send, reply in a thread, edit, react, read history, and the like), and its
`instructions` say what its chat app has and has not. A server that moves files
keeps both directions under the `CHANNEL_FILE_MAX_BYTES` cap (20 MB by default):

- **Upload passes file_send's gate.** The host sets `CHANNEL_FILE_GATE` to
  `python -P -m kiro_crew.channel_host gate-file --server <name>` (`channel_host/file_gate.py`,
  with the gateway's `KIROCREW_HOME`, `KIROCREW_WORKSPACE` and `PYTHONPATH`, so a
  gateway whose workspace is set by env judges uploads against its own root). The
  server runs it once per upload; it calls
  `dashboard.handlers.files._gate_upload_file`, the same gate `file_send` uses: the
  outbox or the workspace root only, the descriptor-safe read, the binary MIME
  allowlist and the credential content scans, so a file holding a key is refused.
  Each refusal is in the SEL audit under `tool_kind` `channel_server`, and each pass
  as `approved`. The server uploads the bytes the gate wrote, never a second read.
  The server imports nothing from `kiro_crew`, which is why the gate is a command;
  it gets only the plain environment, never the chat credential. With no
  `CHANNEL_FILE_GATE`, uploads are refused.
- **The account passes the policy's posture.** The host sets `CHANNEL_POSTURE_GATE`
  to `python -P -m kiro_crew.channel_host posture --member <channel_type>`
  (`channel_host/posture_gate.py`). Once the server knows which account its token
  signed in to, it asks with those ids (`{leaf: value}`), and each is checked as
  `vet_and_audit("channels", "<member>/<leaf>:<value>")` (fail closed), the
  policy-only `channels.posture` ceiling the built-in Slack checks, and each
  decision, grant or refusal, writes its SEL record under the operation
  `channel_server.posture:<member>`; an empty id is probed so a pinned leaf denies
  it, and any error answers no. The Slack server asks with
  `allowed_team_ids` and `allowed_enterprise_ids` and does not start on real Slack
  without a yes.
  With `--serve` the gate stays up and answers a line per question: the Slack
  server asks it for every conversation a bot names (`allowed_channel_ids`, the
  leaf the built-in Slack asks on each read and write) before the tool runs, and for
  a file's conversations before a download, each question carrying the admitted
  workspace ids too, so a workspace the policy later revokes refuses every call.
  The server also asks the workspace alone every 30 s and exits after two refusals
  in a row; the host's respawn then meets the refusal at start. The host drops an
  inbound message from a conversation that leaf refuses, as the built-in Slack
  does. The server applies the same check to Kiro Crew's own tools.
- **Download goes to the bot's work dir.** The host sets `CHANNEL_WORK_DIRS` to each
  bot's session work dir (`config.loader._session_work_dir(<bot session>)`, under the
  workspace root). A server writes a file a person posted under its `received/`
  (created `O_EXCL|O_NOFOLLOW`, path kept inside it), and reads a relative upload
  path from it, so a received file can be sent back through the gate.

`events_poll` is marked `_meta["io.kirocrew/audience"] = "harness"` and is
listed and callable only with the bot's events key, which the host holds and the
bot never sees. A `tools/call` naming an argument the tool does not declare is
refused with the list of arguments it takes; the SDK would otherwise drop the
argument and run the call.

One Slack server owns its state directory: it holds an exclusive lock on
`<state dir>/server.lock` for its life and refuses to start while another holds it
(the host's back-off retries), and on POSIX it exits when its parent, the channel
host, is gone, so a gateway killed without its children leaves no second writer.

## Inbound

```
chat app -> server queue (cursor, sender allow list) --events_poll--> events shim -> session
```

- **Queue.** The server keeps every message it fetched in its state file
  (an inbox file in the folder `CHANNEL_STATE_DIR` names, `<data home>/channel-host/servers/<server>`,
  replaced atomically) until every bot that may
  see it has polled past it. A `kill -9` of the server loses nothing. The
  per-conversation and per-thread backfill marks are saved to `socket-journal.jsonl.marks`
  before a compaction drops the rows behind them, so a restart still re-reads a
  quiet conversation.
- **Sender check.** In the server, per bot, deny by default:
  `bots.<bot>.allow_senders` lists the chat user ids the bot hears. `"*"` is every
  person, never a bot: another app's or bot's post (`bot_id`, or subtype
  `bot_message`) reaches a bot only when its own id is listed, so two bots on `"*"`
  cannot answer each other without end. An `allow_senders` list over 500 ids
  skips that bot with a warning; it is never cut short.
- **Shim.** `channel_host/shim.py`, one per (server, bot), long-polls
  `events_poll` (`{name, cursor, timeoutMs}` in, `{events, cursor, hasMore,
  nextPollMs}` out, the SEP-3415 `events/poll` shape) with a 20 s wait. It stores
  the bot's cursor in `<data home>/channel-host/cursors/<server>.json` only after
  the session took the event, and drops a re-delivered `eventId`. A gateway
  restart resumes from that cursor. When a harness speaks MCP Events the shim is
  the piece to remove; the server interface stays.
- **Delivery.** `channel_host/deliver.py` frames the event as
  `[Channel message, untrusted] [<server>:<conversation> thread:<id>] [msg <id>] <user>: <text>`
  (with the event's `channel_name` and `user_name`, when the server sent them, after
  the ids: `[slack:C1 #general thread:<id>] [msg <id>] W1 (Bolin Chen): <text>`, a
  conversation id starting with `D` shown as `@<person>`). A name is text its owner
  can change, so it goes through `display_name`: NFKC-folded, control, format and
  separator characters and the frame's own marks (`[]()<>:#@` and backtick) removed,
  spaces collapsed, cut to 64 characters, so it can neither close the header nor
  pass for another sender. Names are for memory and addressing; the sender list and
  every owner or approver check read the ids only. Then it calls `session_deliver.deliver` with the `peer` origin to start a new turn
  when the session is idle, and saves the slot (`flush_slot_now`) before it
  reports the message taken. `flush_slot_now` returns True only when the window
  is on disk; a save that raised, was refused, or was put off (a guarded save in
  flight) returns False. That save is retried with a growing wait up to 30 s, never
  reported as not taken: the turn has started, and a retry by the shim would start
  a second one. A close in progress is waited out: the message counts as taken
  once the close's archival save commits (`note_close_recorded`), a close that is
  abandoned leaves the slot open, so the save is retried, and a slot still gone
  without that mark after 120 s is reported not taken, so the shim delivers the
  message again (a close that handed the key to a replacement can therefore
  deliver it twice). The delivery is `peer(steer=False, untrusted=True)`: its turn
  starts as a Dashboard card's turn does (`_card_origin`), taking neither YOLO nor
  Trust for its whole length, a recovery included, however the grant changes
  while it runs. On an idle slot whose queue already holds work, the text queues
  behind it with the card mark (`cardOrigin`), so its drain runs it the same way,
  and that counts as taken. It is never steered into a running turn (an unused
  steer is requeued without the mark); a busy or paused session leaves the cursor
  and the shim retries. A message is held, not delivered, while the `channels`
  policy denies the entry's `channel_type` (asked per message, so a deny needs no
  restart), while a dashboard YOLO grant is live (`is_yolo_active`), and while the
  bot's session trusts all tools (`_slot_is_trusted`). A session that cannot take
  it (closed, no dashboard) leaves the cursor before that event, and the shim
  retries with back-off.

## Tool approvals

A channel server bot's tool prompts are answered in the dashboard, as any
session's are. Approval cards in the chat are not part of this preview yet: they
are to be built on the notification bridge's action binding
(`notifications/bridge_actions.py`), the one path chat buttons resolve a live
decision through, rather than on a second relay.

## Credentials

- An entry's `env` is passed to that server process only. A credential-shaped key
  (`TOKEN`, `SECRET`, `PASSWORD`, `KEY`, `COOKIE`) must be a `secret://NAME`
  reference; `mcp_gateway/secret_uri.resolve_secret_uris` resolves it at spawn
  and the host clears its copy once the child has started. A literal is refused
  and the entry skipped.
- The server holds the line itself, so a bot that reads its action key and calls the
  server without the facade gets no more than through it: it refuses a bot's
  model-tool calls until the host says that bot may post (`set_posting`, a
  `harness` tool the host calls with each bot's events key when the server starts
  and every 30 s, from the bot session's `capabilities.messaging` grant and its
  `channels` member), and it passes every string argument through the same
  `redact_exfiltration_urls_then_credentials` scrub. The Python Slack server imports
  that scrub from the package it ships in, the Rust build asks it of its posture
  gate process and refuses the call when that gate gives no answer, and a real
  Slack server without it does not start.
- The bot holds only its action key, and each bot's key file holds only its own
  key. A key file holds no chat credential.
  On one uid the bot's own shell can still read the key file and the server's
  `/proc/<pid>/environ`; the OS sandbox is the boundary for that, as for every
  local MCP server.
- A key goes only to a server run by the gateway's own OS user, the user the key
  files are restricted to, judged on each connection's own server end before
  anything is written on it: readiness, each respawn's readiness, the events shims,
  `set_posting`, and the bot facade. Another local user who binds the server's
  port first, before a start or in a respawn gap, gets no key file and no key. A
  server of the gateway's own user is not refused: it can read the key file anyway,
  and the OS sandbox is the boundary there.
- The server and host run outside the agents' sandbox, and an agent can write
  in the data home, so their state writes never follow a link planted there: a
  replaced file is written through `atomic_write` (a random `O_EXCL` temp renamed
  over it), and every other open of a state file (the journal's append, read and
  torn-tail cut, the inbox and marks reads, `server.lock`, `server.log`) passes
  `O_NOFOLLOW` (`owner.open_state`).

## Lifecycle

`channel_host/boot.py::start_channel_host` runs at the end of
`_start_channel_transports` and does nothing unless the `channel_servers` Feature
Preview is on (`dashboard.feature_previews.channel_servers`, read through
`edition_locks.preview_on`, so it is always off in an LTS build). It is read at
start only: a switch takes effect after a gateway restart, and its row in Settings >
Developer > Feature previews shows the restart pill. The gateway reports the value it started with as `channel_servers_at_start` on `/api/status` (`boot.preview_at_start`), and the row compares the saved switch with it, so a saved flip the gateway has not applied still asks for a restart after a browser reload. `/api/status` also reports `channel_servers_configured`: until `channel_servers.servers` has an entry, turning the switch on offers no restart (a restart would start nothing), and the row's first line, a link to Settings > Developer > Config, says to add each bot's Slack app there first. Each server's start is also asked of the `channels` governance
gate (`_channel_transport_permitted`) by its `channel_type` (the entry's name when
unset), so a policy that denies a chat app's channel name denies every entry of
that `channel_type`. Two bots on one chat app are two entries (for example
`<app>-a` and `<app>-b`), each with its own token, process, port, key file, cursor
file and state directory, and both carry the app's `channel_type`. The host
passes that member to the server as `CHANNEL_TYPE`, and the shipped Slack server
refuses to start on real Slack unless it is `slack`, so naming an entry otherwise
cannot move it out from under an administrator's Slack deny or posture. The host starts each server in its
own process group on a free loopback port, writes the key file once it listens
(a failed write reaps the child). It listens only when a connect to the port
succeeds and the server that accepted that connection runs as the gateway's own OS
user (`platform_compat.loopback_peer_is_this_users`, which on Linux reads the
socket's owner); a server of another user, or one whose owner cannot be read, is logged
and the start fails like one that never listened. Every 30 s it asks the `channels` policy for the
entry's `channel_type` and stops a server whose app is now denied, starting it again
once allowed, so the deny holds on the server itself, not only in the facade. It
respawns it with back-off (1 s doubling to
60 s) when it exits; keys and the port are kept across a respawn, because a running
facade holds the URL it read once. What keeps the host's own calls to the server
(each bot's events shim and `set_posting`) and their key from a port that changed hands
is that each new connection their client opens is checked the same way before a
request is written on it. Any exception from one server's start or wait,
or from one bot's events poll, is logged and retried with back-off, never raised:
every server and shim runs in one `TaskGroup`, so a raise would stop them all. `stop_channel_host`, called from `_shutdown` before the MCP
broker stops, cancels the host, which stops every server
(`platform_compat.terminate_and_reap`) and removes the key files. The host also
registers that stop with `pre_exec_stops` (`channel-host`), so the in-place restart's
exec, which skips `_shutdown`, does not leave a server holding its state lock.

## The Bots page

While the preview is on, a Bot's Profile card has a Channels group
(`website/src/pages/members/BotChannelsSection.tsx`). It adds, edits and removes
one connection per chat app per Bot, through the one writer for those entries:

| Route | Who | Does |
|---|---|---|
| `GET /api/members/{slug}/channels?member=<name>` | owner | the Bot's connections, and whether the preview is on |
| `PUT /api/members/{slug}/channels/{kind}` | owner, from the gateway's own machine | add (`create: true`) or edit one |
| `DELETE /api/members/{slug}/channels/{kind}?member=<name>` | owner, from the gateway's own machine | remove one (its tokens stay in the vault) |

`handlers/bot_channels.py` serves them; `kiro_crew/bot_channels.py` is the catalog
(`CHANNEL_TYPES`, one row per chat app the package ships a server for, Slack today)
and builds the entry, which the host's own `parse_server` must accept. For Bot
`momo` on Slack the entry is `slack-momo`: `command` is the gateway's Python with
`-P -m kirocrew_channel_slack`, `env` holds `CHANNEL_REAL=1`, `PYTHONPATH` set to
the folder holding that package (found with `importlib.util.find_spec`, never
imported, so a gateway run from a source checkout starts it too) and
`secret://channel-slack-momo-bot_token-<rev>` / `app_token-<rev>` references (the
server reads the bot's own user id from `auth.test`, so the page does not ask for
it), and `bots.momo` is `{"bot": "momo", "allow_senders": [...]}`. Each save stores
the tokens it was given under its own `<rev>` before the entry is written, and the
entry is built under the config lock, keeping the reference of a token left out.
A save the config write refuses (a second tab's create, a hand-written entry)
drops its own names, which nothing else references, and leaves every stored token
as it was. A written edit or a remove deletes no token: the one it replaces stays
in the vault, listed under Settings > Secrets for the owner to delete, because a
running host's servers resolve the references they started with on every respawn
and a hand-written entry may reference the same name (in any `secret://` form). The
remove confirmation says so. A read returns only `has_bot_token` /
`has_app_token`, never a value. The entry carries `managed_by: "bots_page"` and `updated_at`; one
without that mark is hand-written, listed read-only, and never edited or removed
from the page. A write from anywhere but the gateway's own machine is refused
(`403 local_only`), as every channel settings save is. Each row says
`restart_needed` while the host has no key file for that Bot, or while the entry
differs from the one the running host started with: the host keeps
`settings.entry_fingerprint` of each entry in its start-time snapshot
(`boot.config_applied`). A server's respawn rewrites its key file but runs that
entry, and a save made while the gateway was starting is not in it, so neither
the key file's age nor a clock is the test. An entry the `channels` policy denied
at start (`boot.config_denied`) reads `denied` instead, never `restart_needed`, and
its row says the organization's policy turned it off. While a row needs a restart, the group asks
again every 15 s, since nothing announces a key file. A save the config floor
refuses (`ConfigWriteRefused`, such as a change outside Kiro Crew awaiting
review) answers 409 with its code and drops this save's tokens. The edit dialog's
footer holds Remove and Save; the dialog's own close button cancels.

Delivery holds every message while the Bot's chat trusts all tools (Inbound,
above), and a Bot whose record names no approval mode opens its chat in Trust. So
the read also says `trust_holds_messages` when the Bot has a connection and its
chat trusts all tools: the open chat's own grant (`_slot_is_trusted`) when it is
open, else the mode its record opens it with. The Channels group then shows a
warning that Slack messages will not reach the Bot until Trust is turned off, with
a button that opens the Settings page on the same card, where that mode is set.
The hold itself is not loosened for a Bot's chat.

Before the token fields, the Connect dialog offers **Create the Slack app**: a link
to Slack's own "Create an app" page (`api.slack.com/apps?new_app=1&manifest_json=…`)
with the Slack server's manifest (above) filled in under the Bot's name, Socket Mode on, no
`assistant:write` and no interactivity. It is built in the browser; no route serves it.

A bot entry that names a Bot (`"bot": <name>`, never together with `session`) is
given to that Bot (`channel_host/bot_grant.py`): at start, `resolve_grants` sets its
session to the Bot's own chat (its pinned thread, else the derived one; a slug
bound to another Bot gives none), and `bot_chat_spec` adds the facade to that
chat's MCP servers after its app servers
(`bot_chat_app_tools.conductor_session_spec`), under the entry's `channel_type` as
the alias, so the Bot's tools read `slack/...`; a server of the same name wins.
The facade is kept out of the app servers that module records and reconciles,
since a grant changes only at a restart, so an app change never reads it as
taken away. It is mounted from the running host's start-time grants
(`boot.host_grants`, built by `grant_facades` from the servers the host runs),
matched by the Bot's exact name: a grant saved since or denied by the policy has
no server to answer it, and one removed since still delivers until the restart,
so a Bot's tools and its inbound messages change together. Only harnesses that
carry a Bot chat's extra servers (`bot_chat_app_tools.carries_app_tools`) mount it.

## Settings

The on/off switch is the Feature Preview above (default off); the section has no
switch of its own. `channel_servers.servers` is `restart=True`. An entry is `{command, env, account, bots, channel_type}`; `command[0]`
must be an absolute path, names are plain (`[A-Za-z0-9._-]`, at most 64), and a
bad entry is skipped with a warning that names the field, never a value.

## Not built yet

- Streaming replies drawn by the server (a gateway-only render tool) (#51389
  design). Approval cards have no Trust button, no card for background (cron,
  subagent) prompts, and no requester rule (a shared user answering their own
  turn's prompt).
- A destination check (`may_send_to`) before a send: the bot may post to any
  conversation the chat app lets its token post to.

## Tests

`test/test_channel_host.py` (settings, cursor rules, delivery, boot, connect, the
upload and posture gate commands, the scrub the posture gate also answers),
`test/test_channel_host_runtime.py` (the CLI, the MCP client, the server process
loop, boot wiring, delivery lookups) and `test/test_bot_channels.py` (the Bots page
catalog, the grant and the routes); `test/channel_slack/` for the Slack server, and
the crate's own `cargo test` for its Rust build. The `scripts/channel_slack/e2e_*.py`
runs start real processes and are not pytest tests.
