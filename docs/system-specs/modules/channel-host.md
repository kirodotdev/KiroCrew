# Channel host (`channel_host/`): chat apps as channel MCP servers

Issue: [#51389](https://github.com/kirodotdev/KiroCrew/issues/51389). The
built-in channels ([messaging.md](messaging.md)) are unchanged and keep working;
this is a second, opt-in path beside them.

A channel server is a process that serves one chat app account over MCP. It runs
as its own process, never inside the gateway or the core MCP server, and imports
nothing from `kiro_crew`. The host below is generic and names no chat app. What a server must do is the contract on this page: the
`CHANNEL_*` environment the host sets, the per-key tool list, and the SEP-3415 Events
extension for the events key.

## The channel kit (`kirocrew_channel_kit`)

What a channel server shares, whatever its chat app, moved unchanged out of the
Slack server: `inbox.py` (the durable queue, its cursor, per-bot ack, the sender
check and the Stop side query), `guard.py` (`Keys`, `Guard`, `Posting`),
`owner.py` (no-follow state opens, the state-directory lock, the host secret,
exit with the host), `posture.py` (`PostureGate`) and `files.py` (`gated_read`,
the rows and line a message lists its files with, the `received/` folder writes,
`work_dirs`, `file_gate`, `write_received`). The Slack server's own upload and
download stay in `kirocrew_channel_slack/files.py`. `harness.py` holds what only
Kiro Crew calls: `set_posting` (`add_set_posting`) and the Events extension for
the bot's events key (`events_extension`, signed under the host secret), the
Guard's schema fill, the model-caller check, the server's JSON log line, the
owner-only env file read and the text scrub. `push_queue.py` is the inbox's
`fetch` for a chat app that pushes over a socket (WeCom). `inbox_events.py`
serves an `Inbox` as the Events source (`message.received`, `message.stop`); each
server subclasses it for its own descriptions (`kirocrew_channel_slack/events.py`,
`kirocrew_channel_wecom/events.py`). A top-level package
beside the servers; like them it imports nothing from `kiro_crew` at import time.
Bot messaging keeps its own `guard.py` (its `Guard` and the scoped facade's rule;
`Keys` and the audience names are the kit's) and `posture.py` for now.

## The WeCom server (`kirocrew_channel_wecom`)

Part of [#51563](https://github.com/kirodotdev/KiroCrew/issues/51563). One process per
WeCom AI bot (智能机器人), on the kit, under its own Feature Preview `wecom_v2`
(off by default; needs `mcp_events`). Each Bot's own WeCom AI bot: its one-to-one
chats and the groups it lists reach the Bot's own chat as events, as a Slack
channel's do. The built-in WeCom channel is unchanged.

- **Connection.** The built-in channel's own client (`kiro_crew.wecom.client.WeComClient`),
  unchanged: subscribe with the Bot ID and Secret, ping, back off 1 to 30 s on a
  drop, media upload and decrypt. The server imports it lazily, as the Slack server
  imports the scrub.
- **Conversations.** A one-to-one chat is `u:<user id>` (`settings._DM_PREFIX`); a
  group is its WeCom `chatid`. The host hands the server the Bot's
  `allow_conversations` as `CHANNEL_GROUP_LISTS`: a group it does not list is
  refused before anything is fetched, kept or queued, and its id is logged once
  (`dropped_unlisted_group`, `group`, never a text; capped at 200), which is how an
  owner finds the id to list. An empty list is one-to-one chats only
  (`settings.GROUPS_NEED_LIST`, `BotSpec.listens_in`), and the host asks the list
  again at delivery (`boot.takes`), so a group delisted while a message waited
  starts nothing. A message of no known chat type is refused (`dropped_chat_type`).
  WeCom hands the bot a group's message only when it @mentions the bot, and only
  text or text with pictures. It sends its AI assistant's calls and its channels'
  (频道) posts as group messages too, with `compat_info` (`source` `ai_assistant` or
  `channel`): a group message that carries `compat_info` is dropped before anything
  is kept, even from a listed group under a listed id (`dropped_compat`, with the
  source; `WeComInbound.compat_source`). A group's message reaches the Bot's own
  chat naming its sender and group (`[<server>:<chatid>] <user id>: ...`); nothing
  routes a reply: the Bot answers where it chooses with `send_message`, which takes
  `u:<user id>` or a listed group (`chat_type` 2) and refuses anything else.
- **Senders.** A one-to-one chat needs the sender's own id in the Bot's list; `*`
  never admits one, a DM restored from the inbox after a restart included (the
  server keeps `*` apart from the ids), and the Bots page adds no `*` for WeCom (`bot_channels.build_entry`: a `*` the saved list did not already hold is refused, whether sent in a new list, a replacement list or `add_senders`, since the page lists no groups and cannot say whom it reaches; one written in `config.json` is kept on other edits and may be removed). In
  a listed group a sender is heard by id, or by a `*` written in `config.json`, which
  admits everyone in that group (`Inbox(hears=...)`, so a restored event is judged
  the same way, and one kept from a group no longer listed is heard by no one). A group sender no rule hears is logged once and never shown on the
  Bots page, whose **Add** would let them into one-to-one chats too. WeCom sends a plain
  user id only when the company's super admin created the AI bot, otherwise a
  coded one, so the server logs each sender it drops once (`dropped_sender`, with
  the id), capped at 200, and keeps the last `REFUSED_SHOWN` (5) distinct ones of
  WeCom's id shape in `status.json` (`refused_senders`, each `{"id", "at"}`: an id and
  when it last wrote, never a message's text; shortcut: a restart of the server
  forgets them, upgrade if owners lose the one they need; a repeat moves to the newest; a chat the conversation policy
  excludes is never kept). `upload_file` asks `Posting.may_write` again before the
  upload and before the file is posted; shortcut: the built-in client sends the
  chunks of an upload already started, upgrade when it takes a per-chunk check. The Bots page row reads them for the entry the host applied
  while its server runs, checks each id's shape again, leaves out any now listed,
  and offers **Add**, a save that names only that id (`add_senders`, appended to the
  list under the config lock). Every edit names the ids it adds and removes
  (`add_senders`, `remove_senders`), never a full list, so a dialog opened before
  another tab's save cannot bring back a sender removed there. A WeCom Bot may be
  saved with an empty list (`ChannelType.senders_optional`): it hears nobody and
  its row says so, which is how an owner who does not know their id finds it.
  Slack still needs at least one id.
- **Trust.** As Slack's ([decision](../../decisions/2026-12-30-a-listed-senders-live-wecom-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md);
  `boot.TRUSTED_LIVE_MEMBERS`, by the entry's `channel_type`): a listed sender's message
  that is proven live starts a turn that follows the Bot chat's Trust, a live YOLO and
  the saved always-allow patterns, with the limits of "Whose message" below, and a
  wake-up that turn sets does too. How a message is proven:
  - *From WeCom.* Only on an entry with `CHANNEL_REAL=1`, whose server dials
    `wss://openws.work.weixin.qq.com` and no other address over verified TLS and signs in
    with the AI bot's own secret. A proxy only tunnels that connection.
  - *Who.* `from.userid`, which WeCom writes; the sender does not choose it. A
    one-to-one message counts, and so does one in a listed group, as in a listed Slack
    channel ([decision](../../decisions/2027-01-01-a-listed-senders-live-wecom-group-message-follows-the-chats-approval-settings-as-a-slack-channels.md)): a sender written in `allow_senders`, or under `*`
    everyone in that group (`boot.admits`, `BotSpec.lists_channel`); a one-to-one chat
    under `*` never. The calls that WeCom's AI assistant makes for a person and the
    posts of its channels (频道) are refused before the queue, because WeCom sends both
    as `chattype: group`.
  - *Live.* `PushQueue.add` marks what this process took off the socket, and
    `Inbox._live` keeps the mark in memory only, across a socket reconnect. A message
    read back from `inbox-<hash>.json` after the server or Kiro Crew restarts is not
    live, so its turn asks. While Kiro Workflows can run, it waits without starting
    a turn until the chat is off Trust and YOLO (`deliver_to_session`, `hold_under_grants`).
  - *Sent again.* WeCom may send a callback twice and names `msgid` to tell. The client
    drops a repeat for 10 minutes (512 ids) and the host's shim one of the last 2,000
    events. Both are in memory. shortcut: a callback WeCom sends again after a restart of
    the connection or of the gateway runs once more, as the listed sender's own words;
    keep the taken ids on disk if that is seen.
  - *Label.* The line says `allowed sender`, for the owner too: a WeCom entry holds no
    owner id, and the label never decides what a turn may take.
- **Messages.** `send_message` is a push (`aibot_send_msg`, chat_type 1) that WeCom
  confirms on its own `req_id`; an error means WeCom did not confirm it, and the
  person may have it all the same. There is no
  reply on the callback's `req_id`. A callback without a `msgid` is named by its
  request id (`req-<req_id>`), as the built-in channel's dispatcher names it. WeCom's push has the same limit as a reply (30
  messages a minute and 1,000 an hour per chat, shared; developer.work.weixin.qq.com
  document 101463) and reaches only a chat that wrote to the bot first.
- **Policy.** The live conversation policy (`channels.posture.wecom.allowed_channel_ids`)
  is asked before a message's files are fetched or anything is kept;
  `allowed_bot_ids` pins the bots the server may sign in as.
- **Files.** An allowed sender's file is fetched and decrypted as its message
  arrives (WeCom's link lives about 5 minutes; a Bot is often busy longer) into the
  server's own memory, never the disk (`kirocrew_channel_wecom/store.py`,
  `MemoryStore`): each file at most `CHANNEL_FILE_MAX_BYTES` (20 MB), all of them at
  most `store.TOTAL_MAX_BYTES` (200 MB, the oldest out first), each gone 24
  hours after it arrived and at any restart (the tool's help says so); then
  `download_file` says "This file is no longer here. Ask the sender to send it again." The fetch is the built-in `download_media`: https on
  443, every resolved address public, the connection pinned, no redirect, the size
  capped while reading; a fake run reads loopback to its end under the same cap.
  One fetch and decrypt runs at a time for the whole server (`fetching`), each
  within `FETCH_LIMIT_S` (120 s), so memory holds one download at most and a
  download that hangs holds the other chats up by that much; each chat keeps its
  order. A file's handle is `server.file_id` (24 hex of a hash of the message id
  and its index), the same for the store, the Bot's `(file)` line and the lookup. A
  fetch that fails or is too large keeps the message: its text gets
  `(file not fetched) <name>: <why>`. A stranger's file is never fetched.
  `download_file` writes the kept file into the asking Bot's `received/`
  (`kit.files.write_received`) under a `safe_name`, only after the policy check:
  nothing decrypted touches the disk before that. Messages of one chat reach the inbox in the order
  they arrived (a per-chat lock, counted, so it is dropped only when no callback
  holds or waits on it), so a slow file never lets the next message overtake it.
  `upload_file` refuses a destination that is not `u:<user id>` first, then passes
  the file gate, the upload handshake and one push: each file is its own message.
  The client answers a refusal and a lost confirmation alike, so a send's error
  says WeCom did not confirm it, not that it was lost.
- **Proxy.** The host hands the WeCom server (and no other) the gateway's
  `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` / `NO_PROXY` (`host._PROXY_MEMBERS`),
  which the built-in client and the file fetch read.
- **Connected.** The built-in client is unchanged: it reports healthy when it sends
  the subscribe, as the built-in WeCom channel reads it. The WeCom server passes the
  client's one optional hook, `on_subscribe_answer`, and its "Connected" waits for
  WeCom's answer to the subscribe: an accepted one clears the page's state, a
  refused one shows `credentials_rejected` until a later answer or a minute of
  attempts with none. The minute's wait runs from the start and after each drop,
  so a socket WeCom closes before answering, or a first connection that never
  signs in, reads "cannot reach" after a minute.
- **Takeover.** WeCom keeps one connection per bot; a new one gets the bot and the
  old one is told `disconnected_event`. The client then stops for good and the
  server writes `status.json` (`{"state": "taken_over"}`) in its state folder; the
  Bots page row says so and offers its restart button. A start clears it, then reads `connecting` until WeCom answers the first subscribe (the row says "Connecting to WeCom."). Before it signs in, the server reads its saved inbox (`Inbox(defer_load=True)`, `Inbox.load`): one that exists and cannot be read, or holds a queued event this inbox could not have written (`inbox._check_pending`: a record with a string id and sender, its cursor a whole number above the one before and not above `fetched`), holds the start (`inbox_unreadable`, the inbox held so nothing is shown, acked or written over, `Inbox.ack` does nothing while held) and is read again every `INBOX_RETRY_S` (5 s); a missing file is no inbox. A start writes `connecting` (never "Connected" before WeCom answers) and keeps the refused senders an earlier run wrote, less any listed now; while that file cannot be read (an `OSError`, such as a Windows sharing violation) it is never written over, and each write tries the read again first (`STATUS_RETRY_S`); one that is broken (not JSON, not UTF-8, not a map) keeps nothing and is written again. shortcut: a start that cannot replace the file leaves the last run's state on the row until it can, [#59934](https://github.com/kirodotdev/KiroCrew/issues/59934). The state folder is bound to its Bot ID at the first start (`account.json`, `{"bot_id_tag": ...}`, written before anything is kept). A folder bound to another Bot ID, or holding another Bot ID's inbox (`inbox-<other hash>.json`), means the entry's Bot ID was changed in place, in `config.json` or in the vault: the host's cursor and queue for that name count the old Bot ID's messages, so the server never signs in and writes `bot_id_changed` ("Enter the Bot ID here again, or give a hand-written entry a new name"); the page's own save makes a new entry. That row lists no refused senders: they wrote to the old Bot ID. The file is always written whole (`atomic_write`: a fresh temp renamed over it, the rename retried), never deleted: on Windows a delete or a rename fails while the Bots page reads it, and a failed write is tried again after `STATUS_RETRY_S` (1 s), so the page never keeps a state the server left. Nothing
  reconnects in a loop. A Bot ID or Secret WeCom refuses writes
  `credentials_rejected` the same way, so the row does not read "Connected". A
  reconnect that keeps failing for `UNREACHABLE_AFTER_S` (60 s) writes
  `unreachable` ("Can't reach WeCom. Trying again."); a shorter drop writes nothing.
  The next good connection clears any of the three but a takeover, which ends the
  client. The Bots page reads `status.json` only for the entry the host applied,
  while its server runs: a file an earlier run left says nothing, and one that is
  missing or cannot be read then reads `connecting`. Only the states a chat app's
  server writes count for its row (`ChannelType.statuses`). A Slack server writes the
  file too, `unreachable` being its one state (Inbound, the reconnect rules); for
  Slack a missing or unreadable file, or another app's state left under the entry's
  name, is no word, so a Slack server that writes none reads "Connected".
- **A held entry keeps its group's state.** `boot.read` infers an orphaned group (`grouping.clear_stale`, which drops its inbox, queue and cursors) only when every configured entry is among the servers it groups: an entry held back (its preview off, its Bot ID in use, no tokens over Socket Mode) is still configured, so its group's state waits for it. A named restart (`apply_config(restart=...)`) holds a WeCom server whose Bot ID a server it keeps still runs on (`_takes_kept_bot_id`, `same_bot_twice`), so the kept Bot is not signed out by WeCom. Each `same_bot_twice` hold records the entry that has the id as the host runs it (`held_back(holders=...)`, `host_held_by`), which the Bots page names; a named restart keeps every other entry's hold as the host last decided it.
- **One WeCom AI bot, one connection.** `channel_host/app_previews.held_back` does not
  start a WeCom entry whose Bot ID (a `secret://` reference is read) the built-in
  WeCom runs on while it is enabled (`builtin_same_bot`), or that another Bot's
  WeCom entry already uses (`same_bot_twice`: the bot belongs to the entry that runs
  on that bot id now, even when the saved entry runs too, on another bot; name
  order only when neither runs on it); WeCom entries are
  never run as one server (`grouping.NEVER_GROUPED`), in every Slack transport.
  The Bots page row says which, and what to do; a restart of a held row answers 409.
  A save that types a Bot ID another WeCom entry uses (`app_previews.wecom_bot_user`,
  references read; an entry with no `channel_type` counts by its name) is refused
  under the config lock, against the entries as they are then, 409
  `same_bot_twice`; the tokens it stored are dropped again.
- **One entry per bot id.** A WeCom entry's name ends with 8 hex of its Bot ID's
  sha256 (`bot_channels.entry_name`, `wecom-<Bot>-<hash>`), so its state folder, inbox
  and the host's cursor, all named by the entry, are that bot id's own. A save that
  types another Bot ID replaces the Bot's entry with a new one (`_mutate_entry`
  finds the old one by `own_entry`, keeps its senders and Secret, and drops it); a
  save that keeps the Bot ID keeps the name, so a new Secret keeps the inbox. Coming
  back to a Bot ID finds its old folder and cursor again. An edit, an **Add** and a
  remove name the entry they were read from (`entry`, in the body or the query); one
  another save has replaced since is refused 409 `not_found`, never applied to the
  entry there now. The entry is found by its grant
  (`own_entry`: `bots: {<Bot>: ...}`), never by its name, and a long name is cut before
  the hash. The inbox file is named by the bot id too (`inbox-<hash>.json`), and one
  without a whole-number `fetched` holds the start. Vault names stay on the
  Bot's base name, and the facade alias stays `wecom`. shortcut: a left-over folder
  of an earlier Bot ID stays on disk, as a removed entry's does; a sweep of folders
  no entry names would end that. A Bot ID changed under one name (a hand edit, or a
  vault edit) is refused by the server (`bot_id_changed`, above): give it a new name.
  Every edit, **Add** and remove names the entry it was read from (`entry`); under the
  lock it must still be this Bot's own (by grant), so one naming no entry or another is
  refused 409 `not_found` ("reload the page"). A name a create or a new Bot ID would
  write that another entry holds, hand-written or another Bot's, is refused
  (`not_managed`, `exists`).
- **A started Bot ID is reserved.** Each WeCom server records the Bot ID its start
  resolved (`ServerProcess.signed_in_as`) while that child runs: it is cleared when the
  child exits, is reaped, or never launched, and a removed server keeps it until reaped
  (`ChannelHost._stopping`). A start or respawn on a Bot ID another server's child
  holds, or the built-in WeCom channel runs on while enabled (`bot_id_outside`,
  `boot._builtin_wecom_on`), is refused (`ChannelHost.bot_id_holder`), and the holds
  (`held_back(started=...)`, `boot._takes_kept_bot_id`) read the recorded Bot ID of a
  running server and of an unchanged entry it runs, never the vault again: a vault
  edit never makes a Bot ID in use look free. The built-in check reads both that id
  and the entry's current one, so a restart onto the built-in's Bot ID is held
  `builtin_same_bot`.
  The server itself refuses to start an entry with more than one Bot: one Bot's named
  sender would reach the other through its `*`.
- **Approvals.** On the dashboard card only; WeCom gets no card.

### Each chat app's own preview

`app_previews.APP_PREVIEWS` maps a `channel_type` to its servers' preview
(`wecom` -> `wecom_v2`); any other follows the host's own `slack_v2`. The host
starts when either is on at gateway start (`previews_on`), and each read holds
back the entries whose preview is off (`held_back`, `boot.config_held`, read by
the Bots page as `held: "preview_off"`; once that preview is turned on, the row
asks for a restart instead of leading to Feature Previews). The Bots page offers a chat app only
while its preview is on, and a save for one whose preview is off answers 409
`preview_off`.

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
before each ack, an envelope from a workspace other than the token's acked and dropped, history backfilled on connect; a message from a channel, private channel or group DM is backfilled only when it mentions the bot, until a live message of that kind shows the app subscribes to every message of it, so a mention-only app is not handed other bots' requests; a reaction's author is looked up with `users.info`, so a bot's reaction is a bot's under `"*"`; each message's sender is named from the `user_profile` (a bot's, `bot_profile`) Slack puts on the message, else `users.info`, and its conversation from `conversations.info` (`names.py`: a name a message's profile carried is learned for that id, so its later reactions, clicks and profile-less posts are named with no lookup; cached an hour, a failure for a minute and a user lookup's missing scope for an hour, the bot check reusing a successful answer but asking again past a cached failure, and keeping each successful classification for the feed's life, apart from the name TTL; a DM is named by its person, a private channel or group DM only when the token can read it, which the shipped manifest's `channels:read`/`im:read` do not cover; a lookup runs on its own thread; a live Socket Mode event takes only cached names, so its ack never waits, and a backfilled message waits at most 1.5 s; a missing name leaves the ids alone and the cache fills for the next message) into the event's `user_name` and `channel_name`), `SLACK_REPLY_ONLY` (per bot: a message opens its conversation only for the bots whose sender list hears its author),
`SLACK_SEED_SINCE_S`. Its bot token scopes and Socket Mode events are owned by
`website/src/pages/members/slackChannelManifest.ts` (the Bots page's app manifest):
`channels:history`, `im:history`, `mpim:history`, `channels:read`, `im:read`,
`chat:write`, `reactions:write`, `app_mentions:read`, `files:read`
and `files:write`, and `message.channels`, `message.im`, `message.mpim` and `app_mention`.
No `groups:history` or `message.groups`: in a private channel the Bot
hears only @mentions (as `app_mention`) unless the owner adds both to the app in Slack,
and no user scope. No `users:read`: a person is named from the profile on their own
message, when Slack puts one there, and keeps the id alone until then; a `users.info` Slack
refuses for the missing scope is asked again once an hour, not once a minute, so after
the owner adds the scope a name can take up to an hour (or a server restart) to show. No
`reactions:read` or `reaction_added`: a reaction carries no profile, so without
`users:read` its author cannot be told from a bot; the Bot hears reactions once the
owner adds all three to the app in Slack. `test/channel_slack/test_app_manifest_scopes.py` fails when the
server calls a Slack method or handles an event those lists do not cover, or when
they ask for one it does not use beyond the ones left out on purpose (`NOT_ASKED_SCOPES`, `NOT_ASKED_EVENTS`). Its unit tests are `test/channel_slack/`; the end-to-end runs
against a fake Slack, and the live scripts a person runs against real Slack, are in
`scripts/channel_slack/`.

`send_message`, `reply_in_thread` and `update_message` post a bot's text as one Block
Kit `markdown` block, so standard Markdown and pipe tables render, with its mrkdwn
reading in `text` for notifications, search and clients without blocks
(`markdown.py`: each `[label](url)` outside code becomes `<url|label>`, the label's
`&`, `<` and `>` escaped and a `|` in the URL written `%7C`; every other character is
as written). The block renders Slack's own `<url|label>`
links, `<@U…>` mentions and `<#C…>` channels as Slack elements, so the text goes in
unchanged, save a channel-wide or user-group ping (`<!channel>`, `<!here>`,
`<!everyone>`, `<!subteam^…>`): the Python server breaks it with a zero-width space in
both formats, in posts, edits and an upload's comment, as the built-in reply path does
(`no_stream_reply`). Slack caps a payload's `markdown` blocks at 12,000
characters, so a longer post is cut into several messages in the same place
(`message_ids` lists them), and a longer edit goes out as mrkdwn `text`. A cut falls
between paragraphs, fenced code blocks and pipe tables, never inside one: a fence
past the cap is closed and reopened in each part, and a table past it, or a fence that
cannot be re-fenced (a code line longer than a part), is posted as plain `text`, cut at
rows or lines, with `mrkdwn: false`, so no part renders the code's `*` or `_` as
formatting.
A block Slack refuses (`invalid_blocks`, `invalid_blocks_format`) is sent again as
its text alone. `format: "mrkdwn"` on any of the three sends classic text with no
blocks; every text-only edit sends `blocks: []`, so the message's old blocks go. A
split post whose later part fails, or whose posting Kiro Crew revokes between parts
(the grant is checked again before each part), raises an error that names the parts
already posted and their `message_ids`, so a retry sends only the rest. The same
check runs before every retry of one write: a refused block's text retry, and a post
or edit Slack rate-limits (HTTP 429) or whose connection drops, which the server, not
the Slack client, waits out and resends.

`channel-servers/slack-rs/` is a Rust build of the same server: the same
environment, tools, schemas, error texts, `inbox.json` queue and Socket Mode journal
and marks, so either can take over the other's state directory (not yet
`status.json`: see the shortcut under Inbound). It holds every
control on this page the Python server holds: the `CHANNEL_TYPE` refusal, the
posture gate, `set_posting`, the per-bot reply grants, the Stop side query, unfurls
off, the workspace check on each envelope, the `users.info` bot check, the
sender and conversation names (`names.rs`: the message's own `user_profile` or
`bot_profile`, learned for that id so its later reactions and profile-less posts
are named too, else `users.info`; `conversations.info`, a DM named by its person;
cached an hour, a failure for a minute, which the bot check does not reuse; the
bot check keeps each successful answer for the feed's life, apart from the names; a live
Socket Mode event takes cached names only, so its ack never waits, and a backfilled
message waits at most 1.5 s; `util::display_name`
strips control and format characters and `[]()<>:#@` and backtick, collapses
whitespace and cuts at 64 characters, with no NFKC fold), the
mention-only backfill rule, the state-directory lock, the exit with its host and
the `O_NOFOLLOW` state files. It speaks the SEP-3415 Events extension as the
Python server does (`events.rs`, on rmcp's own handler: a request on the
2026-07-28 era is served on its own one-shot transport, so the notifications its
`on_custom_request` sends go out on that request's SSE response; no route of its
own): `server/discover` and `events/*` for the events key only, `message.received`
by poll and push, `message.stop` by poll only (`Unsupported`, -32026, for a stream),
the same ack, page, 20 s and `truncated` rules, and `io.kirocrew/read` on each
streamed event. It hands the host no secret, so it ignores the nonce, sends no MAC,
and marks every occurrence `_meta["io.kirocrew/live"] = false`: no message it brings
is proven live. Its `markdown.rs` posts a bot's text as the Python
server's `markdown.py` does: one `markdown` block with its mrkdwn reading as the
`text` fallback, cut between paragraphs, fences and tables past 12,000 characters,
`format: "mrkdwn"` for classic text, and a refused block sent again as text. It breaks a
channel-wide or user-group ping (`<!channel>`, `<!here>`, `<!everyone>`,
`<!subteam^…>`) with a zero-width space in every post, edit and upload comment, as the
built-in reply path does (`no_stream_reply`). Every
further write in one call (a later part, a text retry, a 429 or dropped-connection
resend) asks the grant and the conversation policy again. Only its text scrub comes
from elsewhere: it cannot
import `kiro_crew`, so it sends each model call's arguments as an `{"args": ...}`
line to the `CHANNEL_POSTURE_GATE` process it keeps running (`posture --serve`
answers those with `channel_host/scrub_gate.py`), refuses a call that gets no
answer, and so needs that gate on fake Slack too; it starts no second Python
process. Measured on a fake Slack after one scrubbed post: the Rust server about
5 MB resident plus about 49 MB for that gate, against about 77 MB for the Python
server; on real Slack the Python server also runs a posture gate (about 48 MB), so
a bot there costs about 54 MB on the Rust build against about 125 MB.
`channel-slack-rs.yml` checks the crate's format, lint and tests on every change to
it, and runs `e2e_fake_slack.py`, `e2e_files.py` and `e2e_events.py` (the Events
answers off the wire, checked against the pinned schema) against the built binary (they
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

### Over the Kiro relay

With `slack.transport: relay` (`channel_host/boot.py` `relay_mode`) every Slack entry
(`channel_type` `slack`, `CHANNEL_REAL=1`) runs through the relay's shared app, never its
own (`channel_host/slack_relay.py`; RFC
[slack-relay-team-channels §8](../../request-for-change/rfc-slack-relay-team-channels.md)):

- If the built-in Slack is not running, relay entries are not started and a warning
  names them; they never fall back to their own app's Socket Mode.
- The entry's own app settings (`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_ENV_FILE`,
  `SLACK_API_BASE`, `SLACK_RUST_SERVER`) are dropped before the vault is read.
- So an entry needs none of them: the Bots page saves one with no token in relay mode.
  Outside relay mode a Bots-page entry (`managed_by: bots_page`) with no
  `SLACK_ENV_FILE` and not both tokens (`slack_relay.lacks_own_app`) is not started,
  and a warning names it: its server would exit at start for want of a token and be
  respawned. A hand-written entry starts as before, since its launcher may load its
  tokens some other way; the Bots page offers no Restart only for a Bots-page entry.
- The gateway serves one door on `127.0.0.1` (`BotRelay`), and hands each entry its
  address and a random key of its own (`CHANNEL_SLACK_RELAY_URL`,
  `CHANNEL_SLACK_RELAY_KEY`). The server takes the door as its Web API base and the key as
  its token, opens no Socket Mode, and offers no file tools. The door answers any other
  key, one that is not valid UTF-8 included, 401 `invalid_auth`.
- A channel is an entry's when one of its Bots lists it in `allow_conversations`; an empty
  list claims none, and a `D…` id is never claimed. An entry that claims no channel
  is not started; a warning names it and asks for a channel in its Bot's conversation list.
  The relay's Slack door
  (`slack/relay_inbound.py`) journals a claimed channel's envelope for that entry, fsynced
  before its 2xx, instead of routing it to the built-in Slack. The door opens before the
  channel host starts; until `start_channel_host` has returned, a channel the config's
  entries claim (`slack_relay.configured_claims`) is answered 503, so the relay has Slack
  send it again. Stopping an existing Bot relay restores this hold before closing
  its door, so its channels never fall through to the built-in Slack during shutdown.
  A new journal's directory entry and any newly created parent entries are synced
  before its first 2xx (where the platform supports directory sync); failed syncs
  are retried before a later append can succeed. A failed append records
  the previous file size; the next append first truncates back to it under the writer
  lock. A failed truncate keeps that size for another attempt; compaction waits until
  the failed append has been removed. An unreadable journal logs its path and error
  class once and stays unavailable for this run: appends raise `OSError`, polls return
  no rows, and the file is untouched. Other servers' journals still start normally.
  Malformed rows, including invalid UTF-8, are skipped individually on read without
  rewriting newline-terminated file contents.
- The door serves that journal as `events.poll` only after the workspace gate admits
  the entry's channel; a refusal returns no rows and neither fetches nor compacts the
  journal. The server's `relay_feed.RelayFeed` takes
  each envelope through Socket Mode's own conversion, workspace and key checks into the
  same `socket-journal.jsonl`. A row is live only when the gateway took it from the relay
  in its current run. Each row records its channel; at startup, rows without a channel
  or whose channel the entry does not claim are excluded and the kept rows rewritten
  to disk, with the sequence number still taken from all rows read. Both that rewrite
  and compaction retain a `kind: seq` marker when the kept rows end below that
  sequence (including when none remain); a restart counts the marker but never serves it.
  Compaction skips a rewrite that removes no rows;
  a failed replacement logs a warning and leaves the rows available to poll.
  After replacement, the journal's parent directory is synced; if that fails, the
  replaced rows stay in use and the next append must complete the owed directory sync
  before returning success (where the platform supports directory sync).
  A server-side journal or cursor write failure logs `relay_take_failed` and retries
  the poll after one second rather than stopping the server. A newly created child
  journal syncs its parent directory after the file and before accepting the row.
  `SocketFeed.take` attempts to truncate a failed append or directory sync back to
  its original size under the writer lock, preserving
  the original error if rollback also fails and retrying that truncate before the next
  append. Its journal replacement waits while a rollback is owed; replacements fsync
  the file and then its parent directory (where the platform supports directory sync).
  The cursor advances
  only after its file is written; already journaled envelopes are de-duplicated on retry.
- The server holds its whole queue until the door has answered an `events.poll`. The
  server keeps its own `inbox.json` and `socket-journal.jsonl` across a restart, and
  the door answers a poll only once the workspace gate has passed, so the answer is
  the verdict: `RelayFeed.pump` passes it to `Inbox.admit`, and a relay server's
  `Inbox` starts held (`held=True`; Socket Mode's and the fake Slack's never are). While
  held, `events/poll` and `events/stream` return no event, restored or new, and no Stop press, and leave
  the cursor where it was, so no Bot turn starts while the gate's verdict is `None`
  (not run yet) or `False` (the workspace is refused). A held message is parked, not
  dropped, for either verdict: it stays in `inbox.json` and is shown after the first
  poll the door answers, in this run or a later one. Dropping on `False` would lose a
  person's message to one wrong allow-list entry, and the door takes no new row
  while it refuses, so the parked set cannot grow. Until the first answer the feed
  polls with no wait, so a passed gate releases the queue at once. A poll the door
  refuses, or does not answer, holds the queue again until the next one it answers:
  the feed retries after one second, and reads a changed verdict at its next poll,
  at most 20 seconds (one long poll) later. The server logs `inbox_released` and
  `inbox_held` with the count of queued events.
- Any other call goes on through the built-in Slack's relay client (host token, the
  relay's method table) only when its `channel` or `channel_id` is a channel that entry
  claims. When `auth.test` or `users.info` names no channel, the door tries that entry's
  channels in sorted order until one answers `ok`, or returns the last answer.
  `auth.test`'s `x-oauth-scopes` header is passed back. Nothing but `auth.test` leaves
  before the relay door's workspace gate has passed. Before any inbound event supplies
  a probe channel, the gate uses the outbound call's claim-checked channel for that
  validation only, preserving an inbound channel set during it; concurrent outbound
  probes serialize the temporary channel's set, validation and clear so no call borrows
  another call's temporary channel. A missing relay door still refuses the call.
  A 429 returns immediately without
  trying another channel. A dropped connection returns the server's retryable
  `ConnectionResetError`; timeouts remain non-retryable `relay_call_failed` errors.
  The server's resend asks the posting policy again.
- A server that takes nothing (it is down) holds at most 10,000 envelopes; past that the
  relay door answers 503, so the relay has Slack send the event again. Appends also stop
  at 12,000 retained rows (`MAX_PENDING + COMPACT_AT`), including consumed rows that
  failed compaction leaves behind; polls and compaction attempts continue.
- With `slack.transport: socket` none of this runs.

## Kiro bot messaging (`kirocrew_channel_bot_messaging`)

Kiro Crew's own local chat, shipped as a second channel server beside the Slack
one: `src/kirocrew_channel_bot_messaging/`, a top-level package `kiro_crew` never
imports, on the same `mcp==2.3.0`. There is no chat app behind it. Its store is
one SQLite file (`bot_messaging.db` in `CHANNEL_STATE_DIR`): an `events` table that
takes INSERT only (triggers abort UPDATE and DELETE) and a `cursors` table;
channels, members, messages and reactions are views. WAL, a busy timeout and one
`BEGIN IMMEDIATE` per check-then-write keep it safe when two processes open the
file, so it takes no `server.lock`. It exits once the host named by
`CHANNEL_HOST_PID` is gone, through the Slack server's watch
(`kirocrew_channel_kit.owner.exit_with_parent`): on POSIX once that pid is no longer
its parent, on Windows when a handle to that process signals. A Windows server
whose host pid already names a process created after the server (or after its
venv launcher) exits at once: the host is gone and Windows reused its pid.

- **Keys.** The bot tools (`list_conversations`, `read_history`, `send_message`,
  `update_message`, `add_reaction`, `remove_reaction`) check membership against
  the store on every call; `CHANNEL_ALLOW_SENDERS` is not read, so anyone in a
  channel can speak to its Bots. As on the Slack server, a bot's model tools are
  refused until the host's `set_posting` says yes; a routed event waits until the running
  process has taken its bot's `set_posting` (`ServerProcess.posted_now`). `read_history` hands a Bot its
  messages through the posture gate's text scrub (`{"args": ...}` lines, cut to
  256 KiB each), the scrub the delivered turn gets, and refuses when the gate does
  not answer. A reaction that is already so (a retried call, a Bot reacting twice)
  writes no event (`Store.react`), so no second turn starts. A Bot posts at most
  20 messages an hour (`common.BOT_POST_LIMIT`), counted from the store in the post's
  own transaction, so a server restart does not reset it; the next `send_message` is
  refused with the seconds to wait and writes nothing. A person's post is not counted.
  A Bot's first post after a person posted in that channel answers them: it always
  goes through and is not counted (`send_message` is the only way a Bot answers),
  so one question woken in two Bots gets both answers, however long ago it was asked. A message id or
  cursor is ASCII digits only. A third key, `CHANNEL_UI_KEYS`,
  is the Crew API's: the host mints one per server and holds it
  (`ChannelHost.ui_call`); the UI tools are `create_channel`, `add_member`,
  `remove_member`, `post_as_person`, `react_as_person`, `set_listen_mode`,
  `mark_read`, `list_channels`, `list_messages`, `channel_status` and
  `chat_status`. `create_channel` takes the first members too and writes the
  channel and its roster in one transaction (`Store.append_all`), `add_member`
  of a member already in as that kind succeeds and writes nothing (decided inside
  the write, so two tabs adding one Bot both succeed), and
  `post_as_person` answers with the committed message, so the Crew API needs no
  second read after either. `list_messages` pages: the Crew API reads up to
  `TIMELINE_PAGE` (200) rows, the latest or, with `?before=<row id>`, the ones above
  that row; the page shows "Show older" while a full page may have more above it,
  and marks a channel read only once every unread message is loaded. With
  `person` (the Crew API passes the owner), each message row carries `unread`:
  whether it is another member's message past that person's read mark, read
  just before the rows. The page takes its unread rows from that field, not from
  the channel list's count, which is an earlier read: a reply that lands between
  the two reads is in the rows and stays unread until its own row is shown. The
  field is additive; against rows without it the page falls back to the count. Its state (key files, cursors, queue, store, routes) lives in its own folder,
  `<data home>/channel-host/builtin` (`boot.BUILTIN_DIRNAME`), and its facade passes
  `connect --builtin` to read its key file there, so a `channel_servers.servers`
  entry named `bot-messaging` shares nothing with it.
- **Events.** The server speaks the SEP-3415 Events extension itself
  (`kirocrew_channel_kit/events.py`, served from `events.py`), with no events tool:
  `server/discover` advertises `io.modelcontextprotocol/events` to a bot's
  events key only, and `events/*` from any other key (the model's action key, a UI
  key, none) is refused `Forbidden` (-32024), so a harness with its own MCP events
  and the auto events shim, which reach the server through the facade's action key,
  never subscribe. `events/list` offers `message.received`, `message.posted`,
  `reaction.added` and `member.changed`, each with `delivery: ["poll", "push"]`, an
  `inputSchema` that takes no arguments and a flat-string `payloadSchema`; no
  `message.stop` (there is no Stop button). An unknown name is `NotFound` (-32023),
  a bad cursor or arguments `InvalidParams`, and `Mcp-Name` must equal
  `params.name` on `events/poll` and `events/stream` (`HeaderMismatch`, HTTP 400).
  The ack is the cursor a poll or a stream opens with, one floor per bot and event
  name (`message.received` keeps the bot's own row); a stream ends itself after one
  page (50 events), after 20 s, or when the server is told to stop, so the next
  open acks what the host stored. `truncated` is true when the start moved past
  the cursor sent (the stored floor, or `maxAgeMs`); `null` is "from now", and the
  host opens with `"0"` the first time, so what waits arrives. Its events follow
  SEP-3415 (`{eventId, name, timestamp, data}`) as `message.posted`,
  `reaction.added` and `member.changed`, each with the message's whole text
  (at most `common.MAX_TEXT`; only the host polls events). The host scrubs that
  whole text and then cuts it to `bot_messaging.EVENT_TEXT_MAX` for the Bot's
  turn, so no cut splits a credential from the label the scrub finds it by; a
  message cut short reaches the Bot's turn with the host's
  note to read the rest with `read_history` and `before` one past its id (`bot_messaging.truncated_note`), which reaches it however many messages came since; `read_history` pages back with `before`, and the overflow notice names the first message it stands for. A Bot set to hear mentions only gets a `message.posted` only when it names
  `@bot`. A subscription to `message.received`, the shim's, gets every kind
  under that name with `data.kind` telling them apart.
- **Switches.** Kiro bot messaging has one Feature Preview, `bot_messaging`
  (`dashboard.feature_previews.bot_messaging`, default off), and it is the
  only switch it needs: it has no `FEATURE_PREVIEW_REQUIRES` row, so neither
  `mcp_events` nor `slack_v2` is needed. Its own host streams its server's events
  (`events/stream`), so the events it needs start with it; `mcp_events` (the auto
  events shim for kit servers) and the `slack_v2` servers stay off until they are
  set up. `bot_messaging.preview_on` is `edition_locks.preview_on`. There is no
  `bot_messaging` setting. An unreadable config layer turns the preview off
  (`FEATURE_PREVIEW_NEEDS_WHOLE_CONFIG`), since it may hold the owner's opt-out.
  It is read at gateway start: `start_channel_host` calls
  `bot_messaging_boot.start_bot_messaging`, which asks `preview_gate` and runs
  Kiro bot messaging on a host of its own, with no `channel_servers` entry,
  registering its stop with `pre_exec_stops` (`bot-messaging`). In Settings its
  row sits under Channels and integrations, beside Slack v2, as a plain switch. Every Bot record is a bot of the server under its member slug, the owner is its
  one person (`owner`), and a Bot made later gets its keys when it is first added
  to a channel (the server restarts on its port with them; a child that read its
  keys before a Bot was added is restarted again before it counts as ready,
  `ServerProcess.keys_version`). Off: no server
  starts, every `/v1/crew/bot-messaging/*` route answers the owner 404 `not_found`
  (an app is refused first, 403 `owner_only`, on or off),
  the Bot list shows no Channels section, and no channel session mounts its tools.
  Nothing under `<data home>/channel-host/builtin` is deleted, so the channels and
  their messages are back when it is turned on again.
  On, the routes are the machine owner's alone: a Shared Crew teammate, whom the
  owner gate admits, gets 403 `owner_only` (`is_host_owner_dashboard_request`),
  since a post there leads as the owner's.
- **Governance.** Kiro bot messaging is a built-in feature that supports
  Bots, not a chat app, so neither the `channels` scope nor `capabilities.messaging`
  governs it (decision [2026-12-28](../../decisions/2026-12-28-bot-messaging-is-an-off-by-default-preview-no-governance-rule-holds.md)): its start, its events (no `boot.admit`), each Bot's tools
  (`bot_messaging_boot.bot_posts_permitted`, the facade's `connect._serve` under
  `--builtin`) and its own server ask neither, and a pinned conversation list
  (`allowed_channel_ids`) does not hold it: the host that starts it (`ChannelHost(builtin=True)`) runs its
  posture gate as `posture --builtin`, which permits every conversation, so the
  exemption follows what the server is, never its name. The same server package
  run as a `channel_servers` entry gets the plain gate and keeps the list. Only its
  Feature Preview turns it on or off (an LTS build reads every preview off). A Bot
  with no chat session has no identity, so both places still refuse it. Each gate
  records that session-presence decision through the shared `bot_messaging_refusal`
  helper as a best-effort Security Event Log row (`channel_server`, scope
  `bot_messaging.session`), off the host event loop and without changing the answer
  or writing to the facade's stdout or stderr if the audit fails. Membership,
  the home-channel limit, redaction and tool approval are unchanged, and
  `capabilities.messaging` still holds every other agent message, every
  `channel_servers` entry's tools included.
  The host's state directories are made owner-only
  (`owner_only_files.ensure_directory`) and the server process
  runs under a `077` umask, keeping its database and logs owner-only too.
  When the `channels` policy (enterprise or local) or the host profile would have
  held `bot-messaging` as a chat app (it refuses the member: a matching deny, or an
  allow list, empty included, that does not list it), has an allow or deny entry
  that matches it (its name, `*`, `bot-*`), or pins a `posture` for it (its
  conversation list included), the start logs one warning, naming each, that the
  policy no longer limits bot messaging and that the `bot_messaging` setting turns
  it on or off (`bot_messaging_boot.warn_if_channels_would_hold_it`); a denied
  `capabilities.messaging` logs a warning of its own (`warn_if_messaging_would_hold_it`). A `channel_servers` entry is
  an outside chat app whatever it is named, so one whose name or `channel_type` is
  `bot-messaging` is still held by an allowlist that leaves it out, and its events
  by its pinned conversation list (`boot.admit`). A post a Bot's facade refuses
  names the refusal's own reason (`ChannelBridge`'s `refusal`). A channel
  server granted to a Bot under the name `bot-messaging` keeps that name and its
  tools in the Bot's own chat, which then mounts no home-channel tools, and the
  chat's spec build logs a warning saying so (`bot_grant.granted_chat_spec`).
  While such a grant stands (`bot_grant.takes_home_name`), a home post's reply
  tool would be that server's, so the post route refuses a post in that Bot's
  home channel with `bot_messaging.HOME_NAME_TAKEN` and a home event that
  still arrives starts no turn, logged
  once a Bot. That chat's start records no home-channel tools
  (`BotMessaging.mounted`), so once the grant goes, the next home post waits for
  its reload. shortcut: a server of that name in the Bot's own agent spec is not
  seen here, since it needs the spec built.
- **Routing seam.** `ChannelHost(routed={server: Routes})` replaces the fixed
  `bot.session` with `Routes.route(bot, event) -> session`: one session per
  channel per Bot, opened with `session_create` and the Bot's own chat as the
  caller, so the Bot's memory and rules apply (`<data home>/channel-host/builtin/bot-messaging/routes.json`). The shim takes an event once it is in that session's queue
  (`routing.Delivery`, written off the event loop to `<data home>/channel-host/queues/<server>.json`); each session drains its
  own queue with back-off, so a busy session holds back only its own channel. A
  wait behind the session's running turn ends when that turn ends (`Delivery._drain`
  waits on it and on the queue's wake; the host hands it `boot.running_turn`); a hold
  with no running turn backs off from 0.5 s to 30 s. A
  failed write takes nothing: the shim keeps its cursor and offers the event again.
  A full queue (`routing.QUEUE_MAX`) takes the event without queueing it, since a
  refusal would stop the Bot's one feed and every other channel with it; once the
  queue drains the session gets one note of how many it missed, which its
  `read_history` holds. The count is written to the queue file (`__skipped__`)
  before the event is taken, so a restart still sends the note. An event the
  policy drops at delivery leaves the queue but is no delivery: the status keeps
  its last delivery time and delay. An event
  is routed and queued as one step under its channel's lock (`Routes.admit`), the
  lock a replacement holds, so channel order holds across a replacement. A channel
  no session can be opened for yet (the Bot at its session cap) queues under a
  pending key (`routing.pending_key`), whose drain retries the opening, so the
  Bot's one feed and its other channels never wait on it (the status lists such a
  queue while it holds events, with no session and its error); while that queue holds
  anything, the channel's new events join it, so none overtakes it. A membership event is
  taken before routing and opens no session. The channels policy is asked before
  routing too (`ChannelHost(pre_route=...)`, `boot.admit`): a conversation it refuses
  is taken and opens no session, so it takes no seat of the Bot's cap, and a held
  one stays unacked; the delivery asks again, for a policy changed while queued.
  Routing (`pre_route(bot, event)`) and each delivery also ask the server whether
  the Bot is in the channel now (`BotMessaging.is_member`): an event for a Bot
  removed since opens no session, a Bot removed while its queue waited gets
  nothing more of it (taken, `DROPPED`), and an answer the server cannot give
  holds it.
  A delivered event leaves the queue only once its removal is on disk: a failed
  write is tried again with back-off (`last_error` says so, and nothing after it is
  delivered meanwhile), never delivered again, and so is the note of skipped events.
  While a closed session's backlog
  moves, the new session is held (`Delivery.begin_move`, kept in the queue file
  so a restart keeps it): it may queue newer events but hears nothing until the
  backlog lands ahead of them; a backlog that empties another way (the policy
  dropped it) lifts the hold, retried with back-off and again on resume. A queue
  or route file that is there but cannot be read stops bot messaging's start
  rather than reading as empty, so no write replaces it. A channel
  session the owner closed is not waited on: the channel gets a new session
  (`Routes.replace`), its route is written first, then the closed one's whole
  queue moves to it in order (`Delivery.move`), and only then does the new
  session's delivery start (`Delivery.wake`). Cut short between the two writes,
  the backlog stays in the old queue, whose next pass finds the new route and
  moves it then. A queued event waits while its server is not ready
  (`ChannelHost._deliver_for`), so no Bot turn starts without it. The route and queue files are
  read off the event loop (`Routes.load`, `Delivery.resume`). Each
  delivery asks Bot membership only, no `channels` rule (see *Governance*).
  A membership change reaches no session. The way out is the same: the server
  still asks `CHANNEL_POSTURE_GATE` (`kirocrew_channel_bot_messaging/posture.py`)
  about each conversation a Bot's tool call names and each one
  `list_conversations` shows, as every instance of the package does, and the
  built-in server's gate (`posture --builtin`) answers yes to each, so a pinned
  `allowed_channel_ids` neither refuses a Bot's tool call nor hides a channel from
  `list_conversations` there.
- **A Bot's home channel.** `home-<slug>` (`common.HOME_PREFIX`, which no other
  channel may take: the New channel route makes "Home office" `home_office`; the prefix and the Bot's whole id, so an 80-character Bot id has
  one too) is an ordinary channel made by `open_home` with one Bot,
  `channel.created`'s `home_of` naming it, and the people who open the channel.
  `PUT /v1/crew/bot-messaging/bots/{bot}/home` opens the channel. The Bot page
  shows the Bot's own chat. The channel presets depend only on `home_of`:
  the Bot hears every message (no listen
  mode, `set_listen_mode` refuses), no member is added the channel way
  (`add_member` refuses), every person sees its whole history, and read marks and
  unread counts are per person as in any channel. A channel is
  a home channel by its stored `home_of`, never by its name: an ordinary channel
  made with the prefix before home channels stays the owner's channel, routed as
  any channel (`BotMessaging.home_of`, the Crew API's `_join_home`). Its events
  carry `home_of` (read once per channel, for events a Bot sees: `Feed._home_of`), and routing sends them to the **Bot's own chat**
  (`open_home_session`), never a session of their own: no `session_create`, no
  `settle_channel_seat`, the chat's approval mode untouched, and `route_of` answers
  no route for that chat, so it keeps its own prompt and essentials. A chat whose
  key changed (a Fresh start) takes the queue the way a closed channel session's
  replacement does. Each post the gateway made for a person is proven for that
  person (`expect_owner_post(..., person=, author=)`, `proven_post`), and its turn is
  that person's, as their message typed into the Bot's chat is: the row carries
  their author stamp, so the prompt gets today's `[from: name (login)]` line
  (`attribution.sender_line`), the turn is charged to their fair-admission budget
  (`deliver_to_session(initiator=)`, `turn_gate.initiated_by`) and follows the chat's
  approval mode (`trusted=True`): the owner's post runs, or steers, with the owner's
  provenance (`deliver_to_session(owner=True)`, `session_deliver.Origin.owner`, the
  `user_origin`/`owner_origin` a typed send carries), so the chat's own Trust and YOLO
  answer it exactly as for text typed there, never under the launch flag; a
  teammate's is a `peer` turn, never the owner's own. It is led by
  `bot_messaging.HOME_LEAD` naming the owner or a crew teammate and telling the Bot
  to answer with `send_message` in that conversation; the sender's text follows on
  its own lines, every one indented, its first too, so no line of it can pass for
  that lead or a host note. Every proven post steers a
  running turn (`deliver_to_session(steer=True)`), as a message typed into the Bot's
  chat does; a steer the turn only holds as pending (`DELIVERED_REQUEUED`, which no
  save writes) stays in the host's queue until the turn has handed it on and the
  next save holds it (`_steer_settled`), and is never sent twice: a teammate's steer carries their author and `peer` origin, never the
  owner's turn mark or approvals. A proven post or a host note is `verified`: it is
  never held for a grant while Kiro Workflows can run (it is no outside input, as a
  message typed into the chat is not), and under `gateway --approval yolo` it still
  runs untrusted, taking no launch grant. A
  person's post the gateway cannot prove it made (queued across a restart, or its
  proof expired) reaches the chat as the host's note with its ids only
  (`home_unverified_text`), never its text; the host's skipped-messages note is told
  again in the host's own words (`home_skipped_text`); a reaction or a Bot's row is
  taken with no turn. No channel text ever starts an untrusted turn there: the
  Bot's own chat may be on Trust, where such a turn is held, and a held event at
  the head of the queue would stop every later post. `open_home` puts a
  Bot that left (deleted, then made again under its slug) back on an open, never on
  a join, and the Crew API never takes a home channel's members out. The Bot's own chat
  holds the chat's facade while bot messaging runs with the Bot among its bots
  (`bot_messaging_session.home_chat_spec`, from `bot_grant.bot_chat_spec`), from
  the chat's start, so a home opened later needs no reload. Each start records
  whether it mounted the facade (`BotMessaging.mounted`); a home post or host note
  for a chat whose live agent started without it (a Bot made after this gateway
  started) waits in the host while the chat reloads once (`crewmate_worker_reload.reload_if_idle`,
  now or at its turn end, `BotMessaging.reloaded`), so no post reaches a turn that
  cannot answer it. A chat on a harness that carries the per-session spec
  (`mate_worker_kit_supported`) but with no record (it started before bot messaging
  ran) reloads once too (`BotMessaging.unrecorded`). A chat on a harness that carries
  no per-session spec, one still unrecorded after that reload, or one that reload
  did not give the facade, takes the post as it is, so nothing loops on a reload.
  The facade rides the same seam as a Bot's grants (`bot_grant.granted_chat_spec`),
  so a Bot whose chat runs another agent than the shared conductor (the reserved
  `default` member, a Bot bound to an agent of the owner's own) gets it too. The
  facade serves that home channel
  alone (`connect --only-conversation home-<slug>`: the facade's `ChannelBridge`
  refuses any tool call naming another conversation, or none but
  `list_conversations`, and names the conversation in every request's
  `X-Bot-Messaging-Only` header; the server's `Guard` answers that request only for
  a channel whose stored `home_of` is the calling Bot, so a channel that only
  carries the name is refused, and `list_conversations` lists that channel alone), so a
  turn there never reads or posts in the Bot's other channels, which stay with their
  own channel sessions.
- **A channel session's approval mode.** A new channel session is put on `normal`
  (`bot_messaging.settle_channel_seat`, through `tighten_slot_approval`, which
  lowers that session alone and leaves the dashboard's YOLO on), never the Bot's own mode: the crewmate
  seed would give it `trust` for a Bot that never chose one, and
  `deliver_to_session` holds every message for a trusted session. A channel
  message runs as an untrusted turn anyway, so this takes nothing away. A Trust
  the owner presses on the session later stands and holds its messages. A stricter
  mode written by hand for the Bot lowers the session as it lowers the Bot's other workers.
- **What a channel session reads.** A channel session runs on the Bot's worker
  agent but with none of the worker's protocol: `bot_messaging_session.channel_session_spec`,
  called from `mate_worker.worker_session_spec`, drops the worker's principles,
  adds the channel brief (members from `<data home>/channel-host/builtin/bot-messaging/channels.json`), and mounts the
  chat's facade while the Bot is in a channel (`<data home>/channel-host/builtin/bot-messaging/members.json`, written by
  the host after each membership change). On a harness that reads the worker prompt
  from the context block (claude, codex, pi), `agent_spec._crewmate_worker_prompt`
  takes the Bot's additions from the spec before that rewrite
  (`worker_session_spec(..., channel=False)`) and applies the rewrite to the whole
  block; `bot_messaging_session.essentials_template`
  gives its essentials the Bot's own template documents only. A message the owner
  posted is led as the owner's (`bot_messaging.OWNER_LEAD`): only the gateway's
  owner-only routes post as `owner`, with the UI key the host alone holds.
  Everyone else's stays `[Channel message, untrusted]`. The chat file is writable
  from a Bot's shell, so the lead also needs the gateway's own record of the post:
  the owner's route announces it before posting (`BotMessaging.expect_owner_post`),
  the post's id is bound by its first event or when the call returns, whichever is
  first (`is_owner_post`, `finish_owner_post`), together with the digest of its
  text, so a row rewritten in place under that id is not the owner's; the
  announcement ends with the call. A row naming
  `owner` that the gateway never posted, and any owner post queued across a
  restart, reads as untrusted. The lead goes only to a
  message whose sender is the person `owner` (`sender_kind`), no Bot record takes
  the slug `owner` (`bot_messaging.bots_of`; a Bot's id is its member id, up to
  80 characters, `settings.valid_bot_id`), and the `[` of anything in a
  sender's text that reads as `[Channel message` (glued to a character, with
  spaces, zero-width or punctuation inside) is rewritten to `(`, found in an
  NFKC-folded copy with format characters removed (`_unheadered`) while the text
  itself is delivered as written, CJK punctuation and all; every line after a sender's
  first is indented (`bot_messaging._sender_text`), so no sender's text ever
  starts a line of the turn and no sender can forge a header. Every sender's text,
  the owner's included, is scrubbed (`redact_exfiltration_urls_then_credentials`,
  as the built-in channels scrub a Bot's post) both in what a Bot's session reads
  and in the owner's messages route, since a Bot can post with its own key past
  the facade's scrub and a stored sender name proves nothing. Each Bot's key file names the Bot's own chat session
  (`bot_messaging.bot_sessions`): the facade and the host's
  `set_posting` loop refuse a Bot whose key file names none. The facade entry carries the env the host
  gives its gate commands (`host._gate_env`: `PYTHONPATH`, the profile and policy
  inputs), since it imports `kiro_crew` and boots the same ceiling. When the Bot's own chat was never opened, the
  host opens it as the Bots page does (`members_thread.open_member_thread`).
- **Crew API.** `/v1/crew/bot-messaging/*` (`dashboard/crew_api_bot_messaging.py`), owner only,
  in the Bot page adapter's shapes, except a Bot's home channel: everyone the owner
  gate admits reaches it, as they reach the Bot's chat (`POST /api/members/{slug}/thread`,
  which on main admits every Shared Crew teammate, `teammate_access.teammate_passes_owner_gate`).
  `PUT bots/{bot}/home` opens it (made on first use), and its messages, read mark and
  reactions, `GET users` and `GET conversations` (a teammate sees the home channels
  only) take teammates, each acting as themselves: the owner as `owner`, a teammate
  as `p-<digest of their principal>` with their name, joined the first time they
  reach it (`open_home(create=False)` on every home route, which writes nothing once
  they are in and makes no channel). A home `Conversation` adds `homeOf`, `names`
  (its people's labels; `GET users` lists only the people an ordinary channel's
  pickers may take) and `working` (the Bot's own chat runs a turn). The ordinary
  Channels list leaves a home channel out, and its details show no member or listen
  controls. The dashboard registers them from
  `crew_api_bot_messaging_routes.py`, paths and stubs only: the implementation is
  imported by the first request that finds the preview on, never at start.
  An open channel is marked read only through the newest message its scroll pane
  has shown whole, and nothing while the details drawer is open; the Bot chat it
  covers stays mounted but inert, as does the conversation under the drawer; `GET /v1/crew/bot-messaging/status` gives connected,
  the event log's head, the last delivery and error, and each channel session's
  queue. The Bot page calls them through
  `website/src/pages/members/botMessaging/botMessagingHttpApi.ts`, polling every 2 s, and
  shows its Channels only while `bot_messaging` is on. An open channel covers the
  Bot's chat column; members, listen modes and delivery status are a drawer behind
  the header's (i), and the side panel is hidden while a channel is open.
  Channel and DM composers use the chat's send shortcut and spellcheck settings.
  Their drafts survive a reload in the same tab, keyed by conversation.
- **Approvals.** A Kiro bot messaging bot's tool prompts are answered in the dashboard, as
  every channel server's are (below).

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
`channel_type`; Kiro bot messaging's own server asks neither (*Governance* above). It boots the platform first so the policy ceiling is read. It answers a denied call with an
error and sending nothing, and it passes every string argument through
`redact_exfiltration_urls_then_credentials`, the scrub the built-in channel posts
get. A bot the entry does not name has no key: `connect` exits 2 with one line and
the session has no such server. Every request carries the bot's key, and the facade
read the URL once, so each connection it opens writes nothing until the server that
accepted it runs as the facade's own OS user, read from that connection's own server
end (`platform_compat.loopback_peer_is_this_users`), never from whatever listens on
the port by then; a server of another user, or one whose owner cannot be read, fails
that request as unreachable, and the key is not sent.

The `channel-host` folder is read-only, not hidden, in every sandboxed chat (`sandbox_leaves.py`, the `channel-host` leaf: a facade runs inside the sandbox and reads its own key file), and every Bot's key file in it belongs to the same OS user. So a sandboxed chat of one Bot can read another Bot's `keys/<server>/<bot>.json` and use that Bot's key; one key per file does not keep it from another Bot's chat. A per-spawn bind that shows a chat only its own Bot's key file is the planned fix.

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
  When resolving the path raises an error, the gate answers `path_not_allowed`.
  Each refusal is in the SEL audit under `tool_kind` `channel_server`, and each pass
  as `approved`. The server uploads the bytes the gate wrote, never a second read.
  The server imports nothing from `kiro_crew`, which is why the gate is a command;
  it gets only the plain environment, never the chat credential. With no
  `CHANNEL_FILE_GATE`, uploads are refused.
- **An upload returns its post's `message_id`.** Slack posts the message after
  `files.completeUploadExternal` has answered, so both Slack servers ask `files.info`
  (`files:read`) once a second for at most 5 s until its `shares` names a message in
  the conversation and thread asked for. After that, or as soon as `files.info` fails,
  `message_id` is null and the upload still succeeds; it is never sent again. A
  returned id counts as the bot's own post, so a reply-only bot can edit it.
- **An upload's comment renders like a message.** `files.completeUploadExternal` fails
  with `internal_error` on a `markdown` block, so both Slack servers post the comment as
  its mrkdwn `text` (`initial_comment`), then edit the post by its `message_id` into the
  same `markdown` block `update_message` sends (`format_comment`). A null `message_id` or a comment past
  12,000 characters leaves the text unchanged. Otherwise the upload waits at most 10 s
  for the edit, including the grant and conversation policy checks and any retries.
  If the edit is not confirmed, both servers log `file_comment_edit_unconfirmed` with
  `error` and return the successful upload. Slack may have applied an unconfirmed edit.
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

The Python Slack server speaks the SEP-3415 Events extension through the kit's helper
(`kirocrew_channel_slack/events.py`), with no events tool, offered to the bot's
events key only, which the host holds and the bot never sees (`kirocrew_channel_kit.guard`
refuses `events/*` from any other key with `Forbidden` and takes the extension out of its
`server/discover`). `events/list` names `message.received` (`delivery: ["poll", "push"]`,
every kind as before) and `message.stop` (`delivery: ["poll"]`; a stream on it is
`Unsupported`, -32026): the host's side query while a message is held, this bot's Stop
presses after the cursor sent, which acks nothing. Each occurrence's `_meta` carries
`io.kirocrew/live` (from the server's memory, `Inbox.is_live`; never true for a Stop
press) and `io.kirocrew/workspace`,
outside `payloadSchema`, and each stream event `io.kirocrew/read` (which of the stream's
reads of the queue brought it). `truncated` is true when the start moved past the cursor
sent: the bot's ack floor, the queue's 10,000 cap (`Inbox.overflowed`) or `maxAgeMs`. On the Slack servers, `set_posting` is marked
`_meta["io.kirocrew/audience"] = "harness"` and is listed and callable only with the
events key. A `tools/call` naming an argument the tool does not declare is
refused with the list of arguments it takes; the SDK would otherwise drop the
argument and run the call.

The Slack server also takes the host's UI key (`CHANNEL_UI_KEYS`, audience `ui` in
`kirocrew_channel_kit.guard.Keys`). A UI key lists and calls only the tools marked for
that audience, `list_joined_channels` (`channel_list.py`) and `post_private_line`
(`private_line.py`, the edition's message gate under Inbound): no model tool, no
harness tool such as `set_posting`, and no `events/*`. A bot's action or events key
neither lists nor calls a UI tool, and a server started without `CHANNEL_UI_KEYS`
takes no UI caller. The Rust build takes the UI key for `post_private_line` only.

One Slack server owns its state directory: it holds an exclusive lock on
`<state dir>/server.lock` for its life and refuses to start while another holds it
(the host's back-off retries), and it exits when its parent, the channel
host, is gone (on Windows by waiting on a handle to it), so a gateway killed without its children leaves no second writer.

## Inbound

```
chat app -> server queue (cursor, sender allow list) --events/stream--> events shim -> session
```

- **Queue.** The server keeps every message it fetched in its state file
  (an inbox file in the folder `CHANNEL_STATE_DIR` names, `<data home>/channel-host/servers/<server>`,
  replaced atomically) until every bot that may
  see it has polled past it. A `kill -9` of the server loses nothing. The
  per-conversation and per-thread backfill marks are saved to `socket-journal.jsonl.marks`
  before a compaction drops the rows behind them, so a restart still re-reads a
  quiet conversation.
- **Slack backfill and reconnect bounds.** A link that keeps breaking must not
  become a storm of Slack calls (`socket_feed.py`). One backfill runs at a time;
  hellos that come during it ask for one more, which starts no sooner than 300 s
  after the last ended. Each hello immediately saves its starts as gaps, keeping
  the older start, so live arrivals and restarts cannot move past unread messages.
  Passes read saved gaps, conversations and threads from one list in the order
  saved; a thread a history read finds joins that list, and a hello during a read
  keeps that gap for the next pass.
  The opt-in start window is listed once for a hello and starts at that hello's
  time, however late the pass runs. While a listing request is pending, the window
  keeps the oldest hello's time and leaves alone only the conversations the feed
  holds a mark for and has pinned. A conversation with a gap and no mark gets the
  window's start when its own is newer or gone. A listing that timed out is asked
  again in the next pass, from the same time, and the pass reads the gaps it has
  meanwhile. A listing Slack refused is not asked again until the next hello.
  Its calls are 1.5 s apart, through a client that does not retry an HTTP 429.
  On a later page of a gap, the feed waits for Slack's `Retry-After` and retries
  that page, keeping the pages read in memory, at most three waits per page.
  A 429 on the first page or after those waits ends reads of that method for the
  pass; the other method continues. The next pass runs after the longer of the
  rest and all Slack `Retry-After` deadlines, as does a pass a timeout ended.
  A gap whose read fails stays saved and is asked once per paced pass; passes
  are at least 300 s apart. The feed drops a gap on `thread_not_found`, or on
  `missing_scope` if the gap belongs to an untracked thread; other `missing_scope`
  gaps keep their start and move behind the gaps saved at that moment. A gap whose read timed out moves behind the others, thread gaps
  included, so a history read that keeps timing out does not hold back the thread
  reads. A rate-limited gap keeps its place. Deleted threads' gaps stay
  absent on retries; the next hello pins their tracked threads again.
  The feed reconnects for as long as it runs: after a session that ended
  within 60 s (a failed connect included) the wait doubles from 5 s to 300 s, and
  a session that lasted ends the row. The Bots page hears of it through
  `status.json` in the state folder (`kirocrew_channel_slack/status.py`), the file
  and fields WeCom's server writes: a start writes `{"state": ""}` before the server
  listens (the relay and the fake write that and nothing more), and Slack's hello
  missing for `UNREACHABLE_AFTER_S` (60 s), from a start or from the first
  reconnect of an outage, with no session left serving, writes `unreachable`, so
  the row reads "Can't reach Slack. Trying again."; the next hello writes ""
  again. A session Slack asked to replace serves until it closes, and a
  replacement that fails while it still serves ends the minute. The feed's threads only
  set or clear that time (`down_since`); one task on the server's event loop
  (`keep_status`) reads it every `STATUS_POLL_S` (1 s) and is the file's one
  writer, so a connect attempt that blocks does not delay the mark, and a failed
  write is tried again at the next look. shortcut: the Rust build writes no
  `status.json`, so its row reads "Connected" whatever Slack does, and
  `python -m kirocrew_channel_slack` deletes the file a Python run left before it
  hands over (no file is no word for Slack), holding the state-directory lock
  while it does, so a server still running there keeps its own; give `slack-rs`
  the file before it leaves opt-in.
  The #59934 limit holds here too. A first connect that fails, such as one Slack
  refuses for a revoked app token, leaves the server running: the watch tries
  again as after a failed connect, and the minute counts from the start. The first
  attempt, like each reconnect's, runs on a thread that ends with it. Session time starts when the first connect
  returns or a reconnect attempt finishes, whether that attempt succeeds or fails. Each reconnect, Slack's own `disconnect`
  refresh included, opens a new `slack_sdk` client and then closes the old one,
  from a thread of the feed's own, and the SDK's own reconnect is off: CPython
  3.12's `ssl` leaves a real connection error on the thread that met it, which
  then reads "no data yet" on every later socket as that error, and the SDK
  reads all of one client's sessions on one thread. The log holds one `backfill_pass` line per
  pass and one `socket_reconnect` line per reconnect, each line with its UTC
  time. The `socket_reconnect` line says why the session ended: `cause`
  (`slack_disconnect`, `socket_error`, `session_dead` or `connect_failed`),
  `reason` (Slack's own one-word `disconnect` reason, or an error's type and
  errno, never a message text) and `lived_s`. `slack_sdk` logs warnings and
  errors only; a socket error's frames are logged at most every ten minutes
  (`socket_error`).
- **Sender check.** In the server, per bot, deny by default:
  `bots.<bot>.allow_senders` lists the chat user ids the bot hears. `"*"` is every
  sender: a person, and another app's or bot's post (`bot_id`, or subtype
  `bot_message`) too. The server still drops the app's own posts, under its user
  id or its bot id (`auth.test`). So that two bots on `"*"` cannot answer each
  other without end, the gateway (`deliver` in `channel_host/boot.py`) counts, per
  bot and thread, the turns in a row started by bots whose id the list does not
  name; the top level of a conversation counts as one thread. At
  `slack.trusted_bot_turn_limit` (200 by default, the built-in Slack's own loop
  guard) the next such post is taken off the queue and starts no turn, until a
  person's message is delivered there (a reaction or a button press does not
  reset the count). The first post dropped since the count last started again
  tells people, once (`tell_bot_turn_limit`): a dashboard notification
  (`bot_turn_limit_paused`) names the Bot, and on Slack the receiving bot posts one
  line where the count is kept, the thread or the conversation's top level,
  through its own `reply_in_thread` or `send_message` (`ChannelHost.bot_call`, the
  bot's own action key, so the server's posting and conversation checks judge it).
  Both notices ask a person to mention the bot where the count is kept, so
  a mentions-only app receives the message. For a top-level pause this means
  posting a new channel message rather than replying in a thread. A failed Slack
  line is retried on the next drop without repeating the dashboard notification.
  After a successful line, drops stay silent until counted turns resume. The count is kept in memory, a
  held message is counted only once its turn starts, and a bot listed by id is
  not counted, nor is an event that does not say who posted it (another chat
  app's server that marks no bot). A bot's live message, listed by id or heard through `"*"` in a
  listed conversation, follows the chat's Trust like a person's (Whose message,
  below): what that Bot says can come from someone else's input. An `allow_senders` list over 500 ids
  skips that bot with a warning; it is never cut short.
- **Conversation check.** In the gateway, per bot: `bots.<bot>.allow_conversations`
  lists the conversation ids the bot takes events from, and an empty or missing
  list is every conversation. `BotSpec.listens_in` (`channel_host/settings.py`)
  answers it, and the delivery and Stop gates in `channel_host/boot.py` ask it per
  event: an event of any kind from a conversation not listed is taken off the
  queue and starts no turn, and a Stop pressed there stops nothing. A one-to-one
  direct message always passes (on Slack, a conversation id starting with `D`):
  its id is not known before the person writes, and `allow_senders` already says
  who may write. A group direct message is a conversation like any other. An id
  is matched with the spaces around it removed. A list that is not a list of up
  to 500 ids, or that holds a blank id, skips that bot with a warning; read as
  empty it would hear every conversation. The list limits what a bot hears, not
  where it may post, and like the rest of the entry it is read at start. On a
  server several entries share, each conversation goes to one bot instead
  (`ServerSpec.takes`; see One connection per chat app below).
- **Shim.** `channel_host/shim.py`, one per (server, bot). It
  opens `events/stream` for `message.received` on the `MODERN_PROTOCOL` era
  (`mcp_http.McpHttpClient.stream`, with `Mcp-Method` and `Mcp-Name`) and takes
  each pushed event as it comes; a heartbeat's cursor is saved only after every
  event before it was taken, a held event closes the stream so no later frame is
  read, and any end of a stream (its final result, none, or a drop) leads to a new
  open from the saved cursor. While a message is held it asks `events/poll` for
  `message.stop` from the held cursor, with no nonce (a Stop is never believed), on
  every server but Bot messaging, which has no Stop button. One read of the server's
  queue (`io.kirocrew/read`) is one page, so a Stop behind a message on it stops
  nothing, as on a poll page; the server reads a whole page each time, never what is
  left of a stream's quota, so a read never splits them. One Stop press stops at most
  the turn it was pressed for: a press answered while a message was held is recorded
  in `<data home>/channel-host/cursors/<server>.stops.json` (the newest 200 per bot),
  so a shim that replaces this one does not answer it again, and when the main stream
  meets it again the cursor is saved past it. A press in the thread of a message that
  still waits means that message, not another message's turn (`EventsShim._withdraw`):
  the thread's waiting messages ahead of the press start no turn, their ids are recorded
  in the same file in one write with the press, and the running turn goes on, also when
  the press is made twice, or has ended by then. `boot.may_stop` answers first, by the checks a Stop of the
  running turn passes. The running turn counts as the thread's whose message started a
  turn last, not by its task: a turn that retries itself and the turn that reports
  finished sub-agents are new tasks that go on with that thread's work. When that is the
  press's own thread, or no thread is known (a reaction or a button press started the last
  turn, or the shim has started none yet), the press stops the turn, and what waits runs
  next. A turn from the dashboard is read the same way, so a press in the thread heard last
  stops it. The waiting messages are looked for on one page of the queue; a press for one
  past it stops the running turn. Only Kiro Crew's own servers are supported, and every one of
  them speaks the extension (Bot messaging, the Python Slack server and its Rust
  build), so the host has no tool path and no fallback, and never probes. It stores
  the bot's cursor in `<data home>/channel-host/cursors/<server>.json` only after
  the session took the event, and drops a re-delivered `eventId`. A gateway
  restart resumes from that cursor. When a harness speaks MCP Events the shim is
  the piece to remove; the server interface stays.
- **The edition's message gate** (`channel_host/message_gate.py`). An edition's
  `SlackEnterpriseGate.intercept_message` ([platform-context](platform-context.md), Slack
  message-gate seams) judges a Slack channel server's events as it judges the built-in
  Slack's. `boot.prepare` asks it, through `slack/message_gate.py::turn_admitted`, for every
  event of an entry whose `channels` member is `slack`: a message, a button press, a
  reaction, and a bot's post too. It asks after the policy, the posture and the Bot's own
  conversation list, and before the bot-turn limit and everything else that posts or starts
  something. Only `PROCESS` goes on. Any other answer, a gate that raises included, is
  `message_gate.REFUSED`: the event is taken off the queue, starts no turn and leaves one
  `slack.message.intercept` denied row (`entry=channel_server`). The person writes again
  once the gate lets them in. In a group of waiting messages a refused one is taken on the
  way and never holds the run, unlike a conversation the policy refuses: it is about one
  sender, not about the conversation. Each event is asked about once for the same facts (the
  last 2,000 answers are kept, under a digest of the server, the Bot, the event id, the
  conversation, the sender and the two facts below), so a held message that is tried again
  every few seconds posts no second line, and one from the owner is asked about again after
  its server restarts, when nothing proves who wrote it. A Stop never asks. The gate is
  handed the gateway's orchestrator with two things of its own. The first is `channel_event`
  (`message_gate.ChannelEvent`): `by_owner`, the owner check of "Whose message" below on a
  live post of a person's own, on an entry that talks to real Slack (`CHANNEL_REAL=1`; a
  stand-in proves nothing), and `addressed`, true for a direct message and an @mention of
  the Bot, and false for any other message, a reaction and a button press. The built-in
  Slack asks the gate only about a person the owner allowed and, unless a channel is set to
  answer everything, a message the Bot was spoken to in; a Bot may hear everyone in a
  channel (`*`), and every message there. So a gate that answers with something of the
  owner's, a sign-in link say, sends it only when `by_owner` is true, and posts nothing for
  a message that is not `addressed`. `by_owner` is also false for what cannot be proven (no
  owner id known, a message that waited over a restart), so a line to anyone else says what
  the owner does next. The second is the Bot's own connection as its `slack`, which has
  `post_message` and `post_ephemeral` and nothing else. Both call the server's UI tool
  `post_private_line` (`kirocrew_channel_slack/private_line.py`): a plain message in a
  one-to-one direct message, `chat.postEphemeral` for the named person anywhere else, in the
  thread the person wrote in, and a refusal when a line outside a direct message names
  nobody. Each line leaves one `slack.message.private_line` row, `ok` or `error`, with the
  server and the conversation and never the text. A UI tool, because a bot's action key has
  its text scrubbed, which would cut a one-time link; the conversation policy is asked for
  it as for every tool. A plain message stays in the direct message's history and comes back
  as an event, and the Bot must not get the line. So it is one section block whose
  `block_id` is `kirocrew_private_line`, up to Slack's 3,000 characters, with link previews
  off, and the message's `text`, which a search, a notification and `socket-journal.jsonl`
  (a sandboxed chat can read it) carry, only says that there is a private message.
  `without_lines` takes a marked block, and an attachment that holds one, out of what
  `read_history`, `read_thread` and the stand-in's search answer. It is in
  `channel_host/private_line.py`, since the relay below uses it too and `kiro_crew` never
  imports the server's package. It goes by the block's exact name, so no form of link passes
  it, and a message that only mentions the name stays whole. The relay carries no direct
  message, but a person can forward the line into a channel it does carry, so
  `BotRelay.take` takes it out before the relay's journal (an agent can read that file) gets
  the event. Slack lets an app edit whatever the app
  posted, the line included, so for a direct message `update_message` first asks Slack for
  that message (`private_line.check_edit`) and refuses a marked one, or an answer without
  exactly that id; the Bot's own posts stay editable. Posting can be turned off during that
  read, so the grant is asked again before the edit. Nothing is remembered for this, so it
  holds after a restart and when the other server takes over. The Rust build has the same
  tool, reads and refusals. The public default answers `PROCESS`, so nothing here refuses or
  posts.
- **Waiting messages start one turn together** (`channel_servers.join_waiting_messages`,
  off by default; [the RFC](../../request-for-change/rfc-slack-v2-busy-chat-messages.md)).
  On a Slack entry, a stream the shim opens at its start or after a held message
  first asks `events/poll` (no nonce, nothing in it believed) for the ids of up to
  `channel_servers.join_waiting_max_messages` messages that wait (5 by default, 1 to
  50, clamped on load, read per stream open). When two or more wait, the shim
  gathers those frames of the first read before it delivers any of them, and hands
  them to `boot.deliver_group`; anything else on the stream (another event, a
  heartbeat, the end) ends the gathering first, and a lone message is delivered at
  once as before. `deliver_group` judges each message as `boot.deliver` does and
  starts one turn with the longest run from the front that `boot._joins` lets share it:
  one sender's messages in one thread, a conversation's top level counting as one
  (the repository owner's ruling of 2026-12-30: one reply destination, one
  `[SLACK SENDER]` block and one card line per turn, and no turn carries two senders'
  permissions), with one mark, at most the count, and at most 8,000 characters of
  message text (`shim.JOIN_TEXT_MAX`, the length after the 8,000 cut, before any
  indent); a message over 2,000 characters (`shim.JOIN_LARGE_CHARS`) runs alone. The
  message that would pass a bound is not cut: it starts the next turn. With the switch
  on, a turn starts now or its messages wait in the server's queue (`admit`, never
  the chat's own queue), and its text is `deliver.joined_text`'s: a line from the host
  before two or more messages, and every line of a message after its first indented
  by two spaces. The cursor moves past a turn's messages once it started; a refused
  turn moves nothing. A message a Stop withdrew is in the shim's memory of taken
  events, so it is left out of the turn the others start. The running turn's threads
  are every message's own (`EventsShim._last_threads`), so a Stop in the thread of any
  of them stops it. Off, each message starts its own turn as before.
- **Whose message.** In plain words: while the Bot's chat is on Trust or YOLO,
  anyone on the Bot's allowed senders list can run tools with no approval, as
  the owner can from the dashboard. An id written in the list is followed
  whoever posts under it, a person or another Bot. A `*` in the list is every
  sender, a person or another bot (Slackbot's own post included), in the
  conversations the Bot's `allow_conversations` lists: the channel
  list is the permission, so the Bots page saves `*` only beside at least one
  channel, and `*` gives no grant in a
  one-to-one direct message, to a Bot whose conversation list is empty, or on an
  entry whose `channel_type` has no direct-message rule (one that names none
  falls back to its server name), where a direct message cannot be told apart. The owner's own label stays a person's
  own post's (maintainer decisions of 2026-12-21 and, for bots under `*`, 2026-12-23). In Normal mode a tool still asks, unless an
  always-allow pattern the owner saved covers it. This departs from draft RFC
  #53085 (its open question 1) by the owner's decision. A Slack message's turn (a WeCom one's too, by its own proof: The WeCom
  server, Trust, above) follows the chat's Trust, YOLO and
  always-allow rules when all of this holds: the entry names a Bot (`"bot"`; an
  entry bound to a `"session"` key by hand gives no grant, as the decision covers
  a Bot's own chat), the sender's id is written in the
  Bot's `allow_senders`, or the list holds `*` and it was posted in a
  conversation the Bot's `allow_conversations` lists (not a one-to-one direct
  message), it is a plain message, and the running Slack server read it from Slack
  itself: off its socket, or from Slack's history when it reads what was said
  while no socket was open (a backfill). The
  Slack server is the Python one: with the Rust build no message is proven live, on
  any system. The proof works on Linux, macOS and Windows and covers less on the last
  two (What the proof covers on each system, below). Anything else, a message the
  server journaled before a restart included, still arrives, as an untrusted
  turn (Delivery, below).
  The chat's Trust counts however it was set: a Bot that has no mode set opens
  its chat in Trust, as its Settings page shows, and that Trust counts for such
  a turn too. Nothing about the Trust is judged when the message is delivered;
  the turn reads the chat's mode at each tool call, as a turn the owner typed
  does. The turn takes plain tool approval from the grant and nothing more: a
  deny-rule override card, a confirm-only ask and Approve-for-me are not
  answered on it, the owner's own Slack message included (`Origin.outside_text`,
  the turn's `_outside_text`, which a queued delivery and a retry keep:
  `deny_override.note_turn_opener` records such a turn as one that does not follow
  the chat's mode). The owner is told
  where the mode is set: for a Bot with a channel connection that is not held, the
  Permissions page of its Settings says that the listed senders get the Bot's
  permission too (`pages/members/CrewProfileSettings.tsx`); the WeCom note also
  requires the channels read's `proves_live` to be true.
  While Kiro Workflows can run (off by default, its switch hidden), an untrusted
  message waits under Trust or YOLO, as it did before; a listed sender's live
  message does not (Delivery, below; #55103, #53194).

  In code, `deliver.listed_message` says so: the event is a plain message
  (`kind` is `message`), its `data.live` is `"true"`, its `vouched` call answers
  yes, and its `user_id` is one the bot's list admits (`boot.proven_listed`):
  named in `allow_senders`, or, under `*`, any sender's post in a conversation
  `BotSpec.lists_channel` answers yes for. `deliver.owner_message` also needs
  `person_message` (`sender_is_bot` is `false`), so an app's post under the owner's id is headed `allowed
  sender`, and the people record is read for a person's own post only. The shim
  (`EventsShim._take`) writes `live`, `workspace` and `vouched` itself, over
  whatever the event holds, from what the server answers beside the events, and
  only for an answer the server it started vouched for:
  - **Secret.** Each start, the host makes a private channel and passes one end to the
    server (`proof_channel.open_channel`, `CHANNEL_PROOF_FD`): a socket pair on Linux
    and macOS, a pipe with one client, taken before the start, on Windows, whose handle is the
    only one the server inherits besides its standard ones (`handle_list`). The Python
    servers' first act (`kirocrew_channel_kit.owner.host_secret`) is to make a 32-byte
    secret, write it once to that end and close it. On Linux the server first makes
    itself non-dumpable and reads that back from the kernel, and makes no secret when it
    cannot. The host reads exactly 32 bytes (`ServerProcess._take_secret`), within the
    start wait, and keeps the secret for that start only. On Linux and macOS the end of
    the stream must follow them. On Windows it is not waited for: a virtual
    environment's `python.exe` starts the real one and keeps a copy of the handle for as
    long as that runs. The secret is never in an environment, a file or an answer. A
    sandboxed chat on Linux shares the process table and could open another process's
    pipe through `/proc`, but not its sockets, so the channel there stays a socket pair.
    A failed `prctl`, a short or long write, an end left open (Linux and macOS), any
    other system, and the Rust build (the descriptor is closed before the `exec`) leave
    the start without a secret.
  - **MAC.** A stream opened to a server that handed over a secret carries a
    fresh 32-hex nonce in the request's `params._meta["io.kirocrew/nonce"]` and every notification carries
    `_meta["io.kirocrew/mac"]` = `shim.frame_mac(secret, nonce, n, method, params)`:
    the JSON of `[nonce, n, method, params]`, where `n` counts the stream's
    notifications from 1 and `params` keeps of its `_meta` only the server's own
    `io.kirocrew/` keys but the MAC (the SDK adds envelope keys after the server
    signed). So a frame from another stream, a replayed, reordered or relabelled
    one, or one whose record or marks changed fails, and with a secret held the
    shim ends the stream at such a frame before acting on it and opens again from
    the saved cursor. `live` and `workspace` are read from each occurrence's
    `_meta` under that MAC only. A start without a secret is sent no nonce and
    believed nothing.
  - **Start number.** `ServerProcess.start` moves on before each start and when
    a server is stopped or seen gone (`_retire`), and the secret is dropped with
    it. A poll reads the number first; `vouched` answers whether it still
    stands when the message is taken. The proof is of where the message came
    from, so it is read once: when `boot.deliver` takes the message
    (`proven_listed`; the label's `owner_message` reads it again with no wait
    between). That answer holds until the turn's mark is set, when
    `session_deliver.deliver` starts the turn or queues the entry with its mark;
    from then on the mark decides (Delivery, below). The waits in between (the
    line built off the event loop, `deliver._resolve_slot`) add nothing to the
    answer: a server that exits or restarts during them does not change who
    sent a message it already proved, and a second read at the mark would close
    nothing, since the server could as well exit just after it while the turn
    runs on. A message the session cannot take yet is held, and the shim takes
    it again from a new poll under the start then running.
  - **`live: [bool, ...]`**, one per event in the page's order: the server read
    that message from the chat app itself in this process. No
    list, one of another length, or a value that is not `true` marks none; a Stop
    press is never marked. The Python Slack server keeps the mark in memory only:
    `SocketFeed._live` holds, by `update_id`, the message of each row
    `SocketFeed.take` journaled in this process (a socket envelope, one Slack
    sent again whose first delivery was not journaled, a message a backfill read
    from Slack's history), and `Inbox._live` holds each event object
    built from one with its record as built. A row or an event whose record
    differs from the kept one is not live. Nothing is saved, and nothing is read
    from `inbox.json` or the journal, which a chat outside Kiro Crew's own sandbox
    can still write. Such a chat can also write the backfill marks
    (`socket-journal.jsonl.marks`) and the journal: with both changed and the
    server restarted, a backfill reads an old message again from Slack and marks
    it. That replays a listed sender's own earlier words to the Bot once more; it
    names no sender Slack did not. No time limit guards it: a message sent while
    the server was down must follow the Bot's Trust too. The host's
    events shim drops an event id among the last 2,000 it handed on
    (`EventsShim._seen`, kept in memory only).
  - **`workspace`**: the organization, else the workspace, the server's token
    signed in to (its own `auth.test`).

  So a message read back from the journal or `inbox.json` after a server
  restart, and every event of a server that
  hands over no secret (the Rust build) starts an
  untrusted turn. So does an entry that does not talk to the chat app itself
  (no `CHANNEL_REAL=1`): one pointed at a loopback stand-in hears whatever
  answers on that port. A post an app made under a person's own id is a bot's
  post (`socket_feed.message_update` reads the event's `bot_id`, `app_id` and
  `bot_profile`).

  **What the proof covers on each system.** Only a message from the very process the
  host started counts, on every system. Another process that takes the server's port,
  holds a bot's key, or sends an old frame again is not believed. What differs is the
  server's own memory, which only Linux lets a process close to its user's others:
  - **Linux:** no other process of the user can forge a message from inside the sandbox,
    a debugger included.
  - **macOS:** the same, except by attacking the memory of the server or the gateway.
  - **Windows:** no program can forge a message by using the network, the files or the
    keys. A program that attacks the server's memory or handles can.

  An ordinary chat on Windows runs with no sandbox, so there the last sentence is about
  chats too. Such a chat can already get the owner's own dashboard credential
  ([windows-install](../../guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)),
  so the proof is not the weakest point. The masked harnesses run at Low integrity, which
  Windows gives no right over the server (`test_channel_host_proof_real_sandbox.py`).
  Root, an administrator, and a program outside the sandbox that edits `config.json` are
  out of scope everywhere.

  The owner's id picks the label on the line the model reads
  (`deliver.owner_message`, `event_text(owner=...)`) and tells an edition's message gate
  (Inbound, above) whose message it is: it never decides what a turn may take. The gateway hands the host the owner check at
  start (`start_channel_host(orch, permitted, is_owner)`), asked with the entry's
  `channel_type`, the sender id and the vouched workspace for each message: it
  answers yes only for `slack`, the built-in Slack's own owner check
  (`slack.handler.is_owner`: the id `KIROCREW_OWNER_ID` holds, or the same
  member under Slack's other prefix, where only the leading `U` or `W` differs
  and the rest is equal), and the workspace the built-in Slack itself signed in
  to (`slack.enterprise.validated_workspace`). That function answers a workspace
  only while the built-in Slack's own connection is up
  (`note_workspace_connected`): its socket connect path says yes after the
  connect returned and no before each attempt, and `reconnect._close_socket`
  says no. So a workspace that passed `auth.test` at startup names nobody when
  the Socket Mode connect then fails, is refused by the `channels` policy or
  never runs, and none after a disconnect or a reconnect that fails. Slack
  through the relay door never says yes.
  The check is also handed the entry's own owner id (`bots.<bot>.owner_id`, which
  only the owner writes, on the Bot's Slack card), for a Bot that has its own
  Slack app and no built-in Slack: the sender is the owner when that id is a
  Slack member id (`config.sections_slack.is_slack_user_id`), the sender is the
  same member (`shared_access.is_owner_id`, the same `U`/`W` rule) and the server
  proved a workspace. That workspace is the organization, else the team, the
  entry's own token signed in to (`server.py`, MAC-vouched by the shim), and the
  server drops every envelope from another team (`socket_feed`), so the id is
  matched only in the one workspace the owner's own token named. An unset or
  malformed id, another chat app, or a page that proved no workspace names
  nobody; an entry that names no owner id answers exactly as before.
  The label is given only to a message whose turn already follows the grants; the
  edition's message gate (above) reads the same answer for every live post of a
  person's own. No saved owner id, another chat app, another workspace, or a built-in Slack that
  is not connected (on an entry with no owner id of its own) heads the line
  `allowed sender` instead. A display name and
  the text are never read for either answer. The default check names nobody.
- **A reply goes free.** The recorded decision
  ([2026-12-26](../../decisions/2026-12-26-a-text-reply-where-a-message-came-from-needs-no-approval.md)):
  when someone the Bot listens to messages it, a text reply into that same
  conversation runs with no approval card, in a trusted or an untrusted turn alike
  (`reply_grant`). The host sets the mark, never the text or the model:
  `boot.deliver` passes `deliver_to_session(replies_to={(server, bot, conversation)})`
  for a plain message the running server of an entry that talks to the chat app
  itself received, on a page that running server vouched for (`page_vouched`, which
  the shim sets on every event of a vouched page, a read-back one included), from a
  sender the Bot's list admits (`boot.admits`: by name, or `*` in a conversation it
  lists, never a one-to-one direct message; `boot.heard`, `deliver.heard_message`:
  live, or read back after a restart). A reaction, a button
  press or any other event carries none. A turn holds one destination at most: a
  queue drain ends a merge run where the next entry's mark differs, one with none
  included (`slot_queue_repository.CHANNEL_REPLIES_KEY`, in memory only, so a restart
  or an edit drops it), and a verbatim recovery replay keeps it. The host never
  steers a channel message into a running turn; a dashboard steer adds nothing and
  clears nothing; a wake, a cron, a sub-agent's call and a turn no channel message
  started have none, so they ask as before. `tool_approval` asks `reply_grant.allows`
  after the deny tiers, governance and the hook gate passed the call, against the
  facade the ASKING client mounted under the alias the call names
  (`reply_grant.mounted_facades`, read off the loop: the final `mcpServers` array a
  session's handle recorded once it was sent (`record_mcp_launches`, where KAS hoists
  the servers), the KAS entry the session runs now, and the array a session-array
  client was sent; an entry KAS starts through Crew's launcher counts only when it is
  exactly the launcher entry Crew wrote and is read from its launch snapshot
  (`kas_env_launch.launched_from`); `bot_grant.facade_of` reads `(server, bot)` from
  the entry's own arguments and only for this gateway's data home), so a server of the chat's own under that alias never
  inherits it; pi's handoff gives none, so its replies ask. It then asks the
  operator's `confirm_tools` off the loop and runs the gate once more, uncounted, with
  governance failing closed: a refusal there is the call's and takes the refusal
  path, and a check that could not be evaluated only keeps the grant away. Not for a
  call a Bot limit holds or an organisation's `ask` rule names, and never in a local
  grant's chat (`crew_api_app_turn.grant_of`): its channel reply waits for the owner
  like every other call it makes. A yes is an approval
  that still fires the PreToolUse hooks and writes an `auto_approved` audit row with
  `tier: channel_reply`. Only `send_message` and `reply_in_thread`, with a verified
  MCP identity and trusted, unredacted arguments (read through the harness
  envelopes, `agent_sdk.mcp_call_arguments`) whose `conversation` is the mark's; a
  file, an edit, a reaction, a read, another server's tool and a reply anywhere else
  keep today's rule. The facade (`facade_bridge.ChannelBridge`) and the server
  (`kirocrew_channel_kit.guard.Guard`) scrub the reply's text on the way out, as
  they do every call's.
- **Delivery.** `channel_host/deliver.py` frames the event as
  `[Channel message, untrusted] [<server>:<conversation> thread:<id>] [msg <id>] <user>: <text>`
  (`[Channel message, owner] ...` for the owner's message, `[Channel message,
  allowed sender] ...` for another listed sender's trusted one; in all, the event's
  `channel_name` and `user_name` follow, when the server sent them, after
  the ids: `[slack:C1 #general thread:<id>] [msg <id>] W1 (Bolin Chen): <text>`, a
  conversation id starting with `D` shown as `@<person>`). A name is text its owner
  can change, so it goes through `display_name`: NFKC-folded, a credential in it
  redacted (whatever the display setting, since no reader could find it without its
  marks), control, format and
  separator characters and the frame's own marks (`[]()<>:#@` and backtick) removed,
  spaces collapsed, cut to 64 characters, so it can neither close the header nor
  pass for another sender. Names are for memory and addressing; the sender list and
  every owner or approver check read the ids only. A message of a Slack entry
  (the entry's `channel_type`, its name when unset, never the event's own) also names who the sender is to
  the owner, before their id:
  `[msg <id>] [role member, named Ana by the owner] U1 (ana): <text>`. `[role owner]`
  stands only on the message the owner check named, so a button press or a reaction
  under the owner's id never reads `owner`. A sender is looked up in the people
  record (`slack/sender_label.py`, `role_and_name`) only for a message the host
  proved, by the one answer that decides the turn's grants (`proven_listed`), and
  only when the server's proven workspace is the built-in Slack's own, whose member
  ids the record holds. While the built-in Slack is not connected, an entry whose
  own `owner_id` is a well-formed member id is the owner's own Slack, so the record
  is read against the workspace that entry's server proved; a connected built-in
  Slack keeps its own workspace. Such a sender reads `member` or `guest` with the name the
  owner gave. A message the server did not mark live or no longer vouches for (one
  read back after a restart), a reaction and a button press read `[role not checked]`:
  the owner may have sent it, so the line claims no role for its sender. Its header
  stays `untrusted` and its turn keeps its cards. Every other sender reads as a guest
  with no name, and the record is
  not read: one heard only through `*`, an app's post, a test entry,
  an entry bound to a `"session"` key by hand, a
  message from another workspace (or one the server proved none for), and every
  sender while the built-in Slack is not connected or is being validated again. So
  does a proven sender the record does not name, and one whose look-up fails. The
  role is words for the model: it changes no grant, mark or approval. A person's
  own post the host proved (`proven_listed`, `sender_is_bot` `false`) on a Slack
  entry, from anyone but the owner, also stamps its row (`deliver.sender_meta`,
  through `deliver_to_session`'s `row_meta`, on the started row or the queue
  entry): the sender line (`sender_label.SENDER_META_KEY`) and `slack_sender` with
  the proven workspace and the entry's `owner_id` (`sender_label.channel_server_meta`).
  The turn then carries the built-in Slack's `[CURRENT USER]` line, rule sentence
  and `[SLACK SENDER]` block (`sender_label.turn_sender` with the row's
  `channel_server_door`; see `slack-gateway.md`, "Sender role line"). It reads the
  people record only when that workspace passes `sender_label.record_workspace`
  at the turn, the same check `role_and_name` makes, so a retry or a queued row
  read after the built-in Slack went away reads none. A guest's block lists the
  lines the owner saved for them; a sender the record does not name is a guest
  with no lines. Two queued posts whose stamps differ never share a turn. The
  owner's post, a bot's or app's post, a reaction, a button press, an unproven
  message and another chat app's entry are not stamped and read as before. Then it calls `session_deliver.deliver` with the `peer` origin to start a new turn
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
  deliver it twice). A listed sender's live message (Whose message, above) is
  delivered as `peer(steer=False)`, the turn another session's `session_send`
  starts: it follows the session's Trust, a live YOLO grant and the owner's
  always-allow rules, as a turn the owner typed does. Every other message's, and
  a listed sender's too while the grant of a gateway launched with
  `gateway --approval yolo` stands (`SafetyOverride.is_cli_launch`: that grant is for
  turns the dashboard started), is `peer(steer=False, untrusted=True)`: its turn
  starts as a Dashboard card's turn does (`_card_origin`), taking neither YOLO nor
  Trust for its whole length, a recovery included, however the grant changes
  while it runs, so each tool call that asks for permission reaches the approval
  card. A tool the Bot's own spec pre-allows (`allowedTools`) raises no
  permission request on a harness that reads those grants, so it runs with no
  card on such a turn as on any other. On an idle slot
  whose queue already holds work, the text queues behind it, an untrusted one with
  the card mark (`cardOrigin`), so its drain runs it the same way (one marked
  entry marks the whole drained batch), and that counts as taken. It is never
  steered into a running turn (an unused steer is requeued without the mark); a
  busy or paused session leaves the cursor and the shim retries. So does a gateway
  that stops or restarts, from the start of an in-app restart on
  (`_gateway_restart_in_progress`, then `SessionManager._closing`), and one that has started and may still resume the turn the
  restart cut in that chat (`deliver._restart_holds`, `restart_resume.resume_comes_first`):
  the stop frees the chat, and a message that started then would be its newest turn, so
  the cut request would never go on. The resumed turn runs first, then the message. Neither a live
  YOLO grant nor the session's Trust holds a message back (one case apart,
  below): the mark on the turn decides what it may take. A message is held, not delivered, while the `channels`
  policy denies the entry's `channel_type` (asked per message, so a deny needs no
  restart). One case still holds an untrusted chat message under either grant:
  while Kiro Workflows can run at all (`kas_workflows_enabled`:
  `agent.kas_workflows` on a Kiro Agent gateway; off by default, its switch
  hidden). A run such a message starts takes nothing from the chat's mode, but after
  a gateway restart its start is not on record and its ordinary steps follow the
  chat's Trust or YOLO, so the host passes `hold_under_grants` for chat messages then
  (`boot.workflows_on`, read per message from the live config; Kiro bot
  messaging's delivery in `bot_messaging_boot` passes it too), and
  `deliver_to_session` holds an untrusted one. The same hold applies in a chat
  whose session still has the workflow tools after the switch is turned off,
  until Kiro Agent accepted the switch for it (`deliver._session_has_workflows`, asked by the key the
  chat's turns claim, with the live session under that key:
  `chat.has_kas_workflows`). A listed sender's turn follows the grant itself and
  is not held (#55103), and a workflow run it starts follows the same grants: the
  chat's Trust and a YOLO turned on in Settings, never the chat's own YOLO
  (`RunOrigin.CHANNEL`, [kas-workflows](kas-workflows.md)). (An MCP event's wake is always
  held under either grant: the auto events shim passes `hold_under_grants`.)
  Under `hold_under_grants` the YOLO that holds is the dashboard's gateway grant
  or the session's own per-chat YOLO (`deliver._yolo_holds`); another chat's own
  YOLO holds nothing here. A session that cannot
  take it (closed, no dashboard) leaves the cursor before that event, and the shim
  retries with back-off: the wait doubles from 0.5 s to 30 s (`shim.RETRY_FIRST_SECS`,
  `RETRY_CAP_SECS`) and starts again from 0.5 s once an event of the page was
  taken before the held one (`EventsShim.run`, the auto events shim's too). A wait
  behind a running turn ends when that turn ends: the host hands the shim the
  chat's running turn (`boot.running_turn`, the slot's task; the auto events shim
  gets the same for the session it wakes), read as the message
  is refused, and `EventsShim._wait_held` waits on it and the timer. A hold with
  no running turn (a closed or paused session, a live grant) waits the timer out.
  Whether the message is taken on that try is still `deliver_to_session`'s answer.

## Auto events shim (prototype)

Any server in a Bot's kit that offers SEP-3415 MCP events wakes the Bot, with no
`channel_servers.servers` entry, when the Bot's harness cannot subscribe itself.
Behind the `mcp_events` Feature Preview (default off, read at start; off,
nothing below runs). `channel_host/auto_boot.py` runs one pass every 30 s:

```
Bot session -> harness has events? --no--> kit server has events? --yes--> listed subscription?
                     | yes: nothing                 | no: nothing              | yes: SpecEventsShim
```

- **Bot sessions.** The open Bot threads (`members.is_member_session_key`) plus the
  `channel_servers.auto_event_sessions` keys that have an open slot. A session with no
  open slot gets no shim, so the agent, workspace and checkpoint identity are always
  the open slot's; waking a Bot that is not open is left to the Bot events rework.
  A mate-owned Bot's kit is its own file
  (`mate_worker_kit._owned_file`), whose servers its conductor thread runs, less any
  its `tools` does not reference (kiro-cli loads only a referenced server) and any its
  own exclusions withhold whole (`session_kit.mate_kit_entries`,
  `default_crew_servers.withheld_whole`); any
  other session's kit is what the session mounts on the spec its bindings name
  (`resolve_session_agent_bindings(...).kiro_agent`, given the chat's workspace as turn admission gives it), in its work dir:
  `agent_sdk.session_kit.session_kit_entries` reads it through
  `session_mcp_projection`, so a trusted project spec, every scope's switch-offs and
  the `tools` allowlist apply as they do to the session. The launch
  ceilings apply before anything starts: under an MCP registry ceiling
  (`agent._mcp_registry_mode`, unreadable read as governed) the shim launches no
  kit server, and an entry `disabled` or muted in any MCP scope
  (`mcp_server_muted_in_any_store`) is skipped, and so is an admin catalog's record (`"type": "registry"`, `mcp_entry_is_registry_governed`), which is never a local process to launch.
- **Governance, one key, work dir.** A server runs a shim only while the governance
  ceiling in force for the session (POLICY ∩ PROFILE, the `mcp` scope) permits
  `@<server>` (`auto_boot.mcp_server_permitted`, `governance_permits(..., fail_closed=True)`)
  and the `mcp_servers` scope permits the kit entry the shim runs
  (`mcp_server_policy.launch_refused(entry=...)`; the entry a file holds under that name may be another server):
  asked on every reconcile pass, the servers of running shims first, so a server denied
  later loses its running shim at once, before the pass probes any server; asked again
  right before a shim's connection opens, and by the shim before each event can start a
  turn, under the binding the chat has then (a denied server's event, or one arriving
  after the chat's agent, agent kind, workspace or app changed, is held until the next
  pass stops or replaces the shim; the binding is checked again after the pass's waits,
  before a probe and before a shim starts, and the delivery asks the resolved slot
  itself right before the turn starts (`deliver_to_session(admit=...)`), so a change or
  a close during any wait holds or skips it, as does a tab linked to a channel session
  since (its effective session key is compared too); an admitted event starts its turn
  now or waits in its source (`peer(start_only=True)` never queues): work a drain may
  start holds it (`is_held_queue_entry`: an unsent restored card, which waits for its person, does
  not; a parked send the startup drain accepted does), as does
  anything a drain would wait for (the slot's lock, held by an agent switch, say, a
  sign-in or Stop hold, or startup memory still being prepared), so that check is the last before its turn starts, and a shim a
  pass started
  under a binding that has since changed only polls: each event it takes is held until
  the next pass replaces it; the binding is part of the shim's identity, not its
  checkpoint's). Every check carries the chat's app (`slot._app`), so an app-owned
  chat's own profile applies, as at the tool gate; and
  an unreadable ceiling permits nothing. Each new or changed answer (permit or deny), with
  the agent and app it was for, so a chat rebound to another binding or back to an
  earlier one is recorded again, is written to the SEL trail through `vet_and_audit` (tool `auto_events_shim`), not
  each pass, and that audited answer is the one the pass acts on. A configured key that names an open slot is
  read as that slot's effective session key, so one Bot never gets two shims. The
  session's own work dir is made before the probe, as a harness start makes it; a
  slot's workspace that does not exist, or a session dir that cannot be made, starts
  nothing (never the gateway's own directory). The checkpoint file is keyed by
  the launch entry too, so an entry pointed at another event stream starts from its
  own cursor.
- **Harness** (`auto_detect.harness_mcp_events`, logged once per change as
  `auto events: <session> harness: <why>`). Read off the session's live provider,
  so it is the engine that runs, never the version Crew pins for its bundle. The
  signal is the harness's `initialize` answer: `_kiro/events/unsubscribe` in
  `agentCapabilities._meta.kiro.extensionMethods` (kiro-cli's relay forwards the
  list; read by `kas_workflows.wire.extension_methods`, the parser Kiro Agent's
  workflow verbs use, so a malformed list reads as no list in both) means it serves
  MCP events; a method list without it means it does not.
  Only an answer with no list falls back to the engine version: KAS from
  `kas_engine_features.MCP_EVENTS_MIN_ENGINE_VERSION` (0.66.172, the first
  `@kiro/agent` tag with MCP events; 0.66.180, the release that ships them natively, is past it). KAS 0.66.168 (bundled with kiro-cli 3.11.0),
  an unknown version, the kiro-cli Rust harness and every other backend do not.
  A session with no provider yet (a Bot after a gateway restart) is judged by the
  backend provider allocation would pick (`members.select_provider_backend` with
  the session's own pick, `session_backend_pick`, which outranks the crewmate pin,
  then the member backend and the configured default) and, for KAS, the version of
  the route the spawn takes (`kas_bundle.kas_spawn_takes_bundle` with the Bot's own
  KAS pin, `crewmate_harness.route_pin`, as provider allocation reads it:
  `agent.kas_bundle` or the automatic switch): the installed bundle's (`kas_engine.bundle_engine_version`)
  on Crew's own bundle route, the relay extract's otherwise, so its wakes do not wait
  for a first turn. A bundle not installed yet waits for the first turn. A harness with
  native events still needs each server to serve the real `events/*` methods;
  one that offers its events only as a tool gets no native wakes.
- **Server** (`auto_detect.probe_server_events`, cached per entry, whole launch
  included; a failed probe is retried after 5 min, an answered one after 10 min, so a server upgraded in place is asked again; a failed probe says nothing about the
  server, so a shim already polling the same launch keeps running). The server is started once
  and asked `server/discover` in the 2026-07-28 era (each request carries the
  `_meta` envelope); a server that refuses it gets a fresh process and a 2025
  `initialize`. It has events when `capabilities.extensions["io.modelcontextprotocol/events"]`
  is an object; `events/list` gives its event names, less any whose `delivery` lists
  no `poll` (the shim only polls), at most `EVENT_NAMES_MAX` (64) of at most
  `EVENT_NAME_MAX_CHARS` (128) each, since the list is the server's own output; the
  subscribed names are kept first, and a subscribed name the bound still left out is
  logged as dropped by the bound, not as not offered. Only stdio entries are probed. At most
  `PROBE_CACHE_MAX` (256) answers are kept, expired ones dropped on each new answer.
- **Decision** (`auto_detect.wants_shim`): preview on AND harness without events
  AND server with events. A harness that has events gets no shim, so a wake is
  never delivered twice.
- **Subscriptions** come from `channel_servers.auto_event_subscriptions`
  (`{<kit server name>: [{name, arguments}]}`); a name the server does not list is
  skipped with a log line. A saved change to it or to `auto_event_sessions` reaches the
  running supervisor (`auto_boot.apply_auto_events`, `AutoEvents.reconfigure`), whose
  next pass stops each shim the lists leave out and starts each new one; with the preview
  off at start nothing runs to take it.
- **Shim.** One per (session, server, subscription, launch entry), so a changed
  entry replaces it. `shim.SpecEventsShim`, a subclass of the channel shim: it polls the
  `events/poll` method itself with the subscription's `name` and `arguments`, a
  `null` cursor the first time (start from now), the page cursor after, waiting the
  server's `nextPollMs` (10 s to 300 s, the floor `rfc-mcp-events.md` sets) between
  quiet polls; `hasMore` polls again at once only while the page cursor moves to a valid cursor, so a
  server repeating its cursor is waited on like a quiet one. A cursor is any printable
  string of 1 to 4,096 characters (`str.isprintable`), spaces and non-ASCII letters included; a control or format character is never one. The cursor is stored
  in `<data home>/channel-host/auto-events/<session>.<server>.<subscription>.json` (one file per subscription) only once
  every event of a page was taken, and written before the shim uses it: a failed
  write keeps the old cursor, so the page comes again and the save is retried; an event taken before a held one is skipped by
  `eventId` when the page comes again. The held page and the taken `eventId`s
  (`shim.SpecPage`) belong to the checkpoint, not the shim, so a shim replaced on the
  same stream (a rebind that keeps the entry and dir) resumes there and never
  delivers an event twice; a pass drops the page of a checkpoint it no longer wants. Delivery is `deliver.deliver_to_session`
  with `deliver.mcp_event_text`
  (`[MCP event, untrusted] [<server> <event>] [event <id>] <data.text or JSON>`):
  held while the session runs, is paused or closed, under YOLO or trusting all
  tools, never steered in, and its turn takes neither grant.
- **Process sharing.** The harness owns its stdio pipe to the server, so the shim
  starts its own copy from the same entry (`mcp_stdio.McpStdioClient`): in the
  sandbox at the operator's tier (`agent.sandbox` with the governance floor,
  `effective_sandbox_mode`), never looser than `standard` (so `off` still gets
  `standard` and `strict` or `cc` hide what they hide from it too), under the session-host resource limits
  (`sandbox_rlimit.create_subprocess_limited`), with the gateway's own secrets
  masked (`app_backend_secret_mask_targets`, as the discovery probe masks them for a
  third-party server) and never taken for kiro-cli by its name (`is_kiro_cli=False`),
  its stderr copied to `<tag>.log` beside the checkpoint, opened `O_NOFOLLOW` (a
  planted link is refused; on Windows through `platform_compat.win_open_no_reparse`,
  opened read-write so the one writer can start it again at the cap; on POSIX with
  `O_NONBLOCK`, so a FIFO at the path fails the open instead of blocking, and a log that
  cannot be opened leaves the server running with its stderr discarded)
  and kept at most `mcp_stdio.STDERR_LOG_MAX` (1 MiB): past it the file starts
  again from empty, so a server that logs each poll never fills the data volume. The
  pipe is read to the end even when a write fails (a full disk, a Windows append-only
  handle that cannot truncate): logging stops, the server never blocks on stderr. An entry
  that declares a `secret://` reference is refused (a failed probe), never
  resolved: the entry is agent-writable input, and only a launch the gateway routes
  and approves receives a vault credential. An entry that declares a key the
  sandbox launcher scrubs (`is_credential_env_key`, such as `AWS_SECRET_ACCESS_KEY`)
  is refused the same way, as the gateway's own sandboxed MCP backends never forward
  one: the launcher would drop it, so the server could not authenticate. Otherwise the declared env is passed as
  the harness passes it: home placeholders expanded (`expand_spec_args`, command and args too; the search path read under the
  spelling the entry declares, `spec_path_key`; a command with a directory part, such as `./tools/srv`, is resolved in the server's work dir), the server run in the session's
  work dir as provider allocation picks it (the slot's workspace, `slot.project`, else
  `config.loader._session_work_dir`; the probe cached per entry and dir), `KIROCREW_` keys dropped,
  and set on the child after the wrap. The loader keys
  `sanitize_spec_env` refuses (such as `PYTHONPATH`) are set inside the sandbox
  through `env`; with no `env` program, or for a Windows `.cmd` or `.bat` server, which
  must head its `cmd.exe` line, they go on the child's own environment. Any probe error is a cached failed probe, so one bad entry never
  stops the pass for the others. A server that should poll its upstream once
  shares state between copies itself: the GitHub server does when the entry sets
  `CHANNEL_STATE_DIR` (one leader polls GitHub; the shim's copy follows and reads
  its batches from the shared SQLite file).
- **Restart.** The supervisor registers `stop_auto_events` among the pre-exec stops
  (`pre_exec_stops`, name `auto-events`), so an in-place restart stops every server
  copy before the exec instead of leaving it beside the new image's copies.

- **Wake cost.** No daily cap (the owner's call for the preview). What bounds it:
  one event per turn; no turn while the session runs, is paused, closed, under
  YOLO or Trust all tools (the event waits, its cursor kept); duplicates dropped
  by `eventId`; the 10 s poll floor; and Stop ends the turn an event started. How
  this path differs from `rfc-mcp-events.md` is that RFC's §10.

Not built yet: url (remote) kit servers; subscriptions the Bot makes through a
server's own subscribe tools; one connection for several subscriptions of one
server; `truncated` is not shown to the Bot; a harness with events gets no
`_meta.kiro.eventSubscriptions` from Crew, so it subscribes only when its model does.

## Durable inboxes (`channel_servers.inboxes`)

Another machine, a script or another Crew can send a message into a session here. It
is stored first, so it waits while the gateway is down or the session is busy.

```
sender -> inbox (SQLite file, or HTTP service) -> channel_host/inbox_worker.py -> session
```

Off by default: with `channel_servers.inboxes` empty the gateway imports neither
`inbox_worker` nor `kiro_crew.portable_events`, and writes nothing. An LTS build ignores
the setting. A saved change takes effect while the gateway runs
(`inbox_worker.apply_inboxes`): every pump stops and the saved entries start, as a gateway
start does. A message leaves its inbox only once its turn holds it, so one a stopped pump
was handing over waits for its lease to run out and comes again to the pump that follows.

**Set one up.** `python -m kiro_crew.portable_events --db "<data home>/channel-host/<file name>"
--account NAME create KEY` prints the address. Give `path` the same plain file name: it is
read under `<data home>/channel-host/`, which sandboxed agents cannot write. An absolute
`path` replaces that folder, so do not use one. One gateway reads an inbox: two that read the same
address split its messages, and each knows only what its own chats hold.

```json
{"channel_servers": {"inboxes": {
  "build": {"session": "dashboard:review", "address": "<address>",
            "path": "inbox.db", "account": "alice"},
  "team":  {"session": "dashboard:ops", "address": "<address>",
            "url": "https://inbox.example.org", "token": "secret://TEAM_INBOX"}
}}}
```

**Send.** `... send ADDRESS` takes `{"id", "type", "data"}` as JSON on stdin, at most
32 KB. The same id with the same content is one delivery and answers the same
`delivery_id`, also after it was read (for 14 days, and for the account's last 50,000
messages). The same id with other content is refused (`conflict`). After that time the id
is new, and its message runs.

**Limits.** An account keeps at most 64 MiB of unread messages (parked ones included, and
1 KB more for each) and 1,000 inboxes, so one stuck session cannot fill the disk for
other accounts. Past that, `send` and `create` answer `full` and store nothing: the
sender keeps the message and sends it again later. Repeats of stored messages, reading
and `requeue` go on. The limits are constants of `portable_events/store.py`. The service
takes 64 connections at once and more wait their turn. A caller has 20 s to send its
whole call, however it splits it, and 5 s to take each of the two parts of the answer:
30 s in all. So 64 stuck
callers hold up a worker for 30 s and the pause before its next try. If the worker gave
up on a `claim` while it waited, the service still does it: the row then waits for that
lease to end, 60 s more at most. A call that is cut off is not done, and the caller makes
it again.
`forget(address)` removes an empty inbox and answers `busy` while a row waits, is leased or is parked in it, on the local file and over HTTP alike. The Receiver calls it at the chat wakes' start and once when `ChatWakes.send` is refused as `full`, for each chat that is gone for good with nothing waiting, no schedule and no Event subscription row (`WakeReceiver.reclaim`); otherwise an account with 1,000 inboxes makes no more: reuse a key. An Event row counts by the store itself (`events.local.addresses_in`), also while no source runs. It marks each inbox it removed, under the sends' lock: a send to it is refused (`forbidden`) while the chat is still gone, so a send on its way never makes it again. Once the chat's own transcript reads again (restored from Trash), the mark goes, also when that chat schedules; a chat still gone then sets no schedule. While that cannot be told, the send goes and the mark stays. The marks are kept in memory, at most 1,000, oldest out: a restart ends every send on its way.

**Service.** `python -m kiro_crew.portable_events.http --db FILE --tokens FILE --port N`
serves the same calls. It binds loopback only: reach it from another machine through an
SSH port forward or an HTTPS proxy on its host. The tokens file maps a bearer token (32
or more visible characters) to an account, and only that map picks the account. Whoever
can read the database or the tokens file is every account in it, so keep both out of
reach of agents. A token change needs a restart of the service.

**Delivery.** `portable_events/worker.py` leases the first row and hands it to
`inbox_worker._receive`, which answers one of three things:

| Answer | Meaning | The row |
|---|---|---|
| None | the chat holds the message on disk: a turn started, now or on an earlier try | done, body removed |
| `NotNow(reason)` | session closed, busy, paused, not permitted, gateway stopping or its memory not prepared, disk error | stays first, for as long as it takes; never counts towards parking |
| an exception | something is wrong with this row, or the saved chat it is looked for in is damaged | tried 5 times, then parked with its body; a try lost in a crash does not count |

- Rows go in order. A leased row holds the ones behind it, for at most 60 s after a
  crash.
- `backlog [ADDRESS]` shows the room used and, for each inbox, how many wait, the first
  one with the reason it waits, and the parked ones. The call answers in pages (`next`,
  passed back as `after`); the shell command reads them all. `requeue DELIVERY_ID` puts a parked row back in its old place.
- The turn is untrusted, as a chat message from an unlisted sender is
  ([Inbound](#inbound)). The text names the sender's account and the delivery id.
- The session key is all the setting names. The `mcp` ceiling is asked about
  `@crew-inbox` for the agent and app the chat has now, and `admit` asks the slot that
  takes the text whether it still has them. A chat that was replaced in between is
  judged anew on the next try. A new or changed answer is audited.
- While Kiro Workflows can run, a message waits in a chat with Trust or YOLO on, as a
  chat message does: a workflow it starts would take that grant.

A message counts as delivered once its turn starts and its row is saved. A turn that the
session then refuses or that fails (no sign-in, a damaged memory store, a model error)
shows that in the chat, as for any message, and the inbox does not send it again. A
message also waits while the gateway stops, or while memory is not prepared at all: for
that the worker asks what the chat's own queue asks
(`memory_startup.memory_prepared`, `chat_runner._gateway_shutdown_requested`).

**A repeat.** The user row of the turn carries the delivery id
(`session_deliver.DELIVERY_ID_META_KEY`, reserved, so no client can write it). A
delivery whose id the chat already holds, in its window or in its current rows on disk, is
acknowledged with no second turn. A row may carry a list of ids instead: a turn that took several wake-ups at once
(`deliver_to_session(turn_ids=...)`). Only this gateway writes a list; a store's id is
always text, compared whole.
That covers a failed or lost ack, a slow save and a gateway that died after the save. A
message can still run twice when:

- the gateway dies between the start of the turn and the save of its row;
- the row left the chat before the ack: cleared, rewound or deleted, or moved to the
  archive because the chat grew long in between;
- the inbox was pointed at another session between the two tries;
- the chat closed and could not be saved within 120 s;
- its sender sends the same id again more than 14 days, or 50,000 messages, after it was read.

**The file.** `user_version` is `major * 100 + minor` beside an application id. A build
opens every minor of its own major, so a later minor may only add tables and nullable
columns, and an older build keeps working on the file after a rollback. Another major,
or another program's file, is refused untouched.

## Schedules a chat sets for itself (`channel_servers.wakes`)

A chat's agent schedules a wake-up of its own chat: at the time, its text comes back in
that chat as a background turn, with everything the chat knows. On for every user (an LTS build aside): with
`channel_servers.wakes` empty the inbox is one local file,
`<data home>/channel-host/schedule-wakes.db` (account `crew`,
`scheduling/default_store.py`), and nothing of it starts until a schedule exists. The file
and the store are made at the first `schedule`; a later start finds them and starts the
engine. Until then `list` returns nothing and `cancel` finds nothing. A set
`channel_servers.wakes` names a remote or other inbox store instead, `{path, account}` or
`{url, token}` as an inbox entry does, and takes effect after a restart; that one starts at
boot; a value that is not an object, `null` too, is kept as written and refused by name (`entry_error`, one log line at the start),
never replaced by the local file. Whether the chat inbox starts, and with which entry, is
one answer (`scheduling/default_store.inbox`), asked by the gateway's start, both Event
service sinks (`events_inbox`), the tool listing and, through what the start made, the
schedule route; none of them reads the setting itself. `KIROCREW_SCHEDULES=0` (or `false`,
`no`, `off`) stops it for every entry: the tools are not listed and nothing starts, resource
wakes take the direct path, and an MCP event call answers that MCP event subscriptions are
off, or, with `mcp_gateway.event_subscriptions.enabled` saved on, that they are on but not
running and what they need (`default_store.events_not_running`, one text for every reason
no source runs). A gateway started with `--no-crons` holds back only the local default (the tools answer
that schedules are off); an entry the setting names starts as before. The Event service
sinks send through the inbox only for an entry the setting names; with the setting empty
resource wakes go straight into the chat and MCP event subscriptions stay off. An LTS build
has no schedules at all (`entry_error`). A home that cannot be written, or a full disk, leaves the gateway up: the
first `schedule` makes the chat's inbox before it starts the engine, so it answers that
nothing was set, logs one line and starts no reader. A first `schedule` during the
gateway's exit stops what it started and sets nothing. Design: issue #59689; this part is #59751. Adapted
from the draft #59436 (`wake_me`), whose conversation, rights, reader and closed-chat rules
it keeps; the time lives in cron instead of the inbox store.

- **Tools.** `schedule` (`text`, and one of `at` or `in_seconds` for once, or `cron` with
  `timezone` for a time of day that repeats, or `idle_seconds` to repeat after quiet time; `to`
  may only be `self`), `list` and `cancel` (by
  id), on `kirocrew-core` in the `automation` domain (`mcp_tools/automation.py`). The tool sends
  one copy of its arguments; the route checks the running turn's open call against that copy,
  all of it and nothing more (the reserved `__` keys aside), and acts on the same one. Each calls `POST /api/automation`
  (`dashboard/handlers/automation.py`) for the attested calling session, only during a turn
  of an open chat. The chat is never an argument. A chat has at most 20 schedules of 2,000
  characters each; a time once is 15 seconds to 365 days ahead. `SCHEDULE_SCHEMA` checks the
  arguments of `schedule` in the tool, and the route checks them again. Credentials and links
  that carry data out are redacted from the text before it is signed and stored.
  The specs of the four crew conductors approve the three tools in advance
  (`agent_parts/spec_grants.py`): they act on the caller's own chat only, and a patrol that
  nobody watches must be able to end what it set.
  The answer of `schedule` names `cancel` and the id, because a model that loads tools by name
  has not seen `cancel` yet. For a `cron` rule it also says that the rule has no end date (one
  that names months comes back in later years) and that an end the user gave is a second,
  one-time schedule whose text says to cancel the first (`automation._after_set`).
  While the `schedule` tool is listed, `cron_add`'s description sends "wake yourself",
  "remind me here" and "check this again here", once or repeating and in any language, in a
  dashboard chat to it (`mcp_cron_tool_list._wake_this_chat_hint`),
  because `schedule` starts the session's next turn in that chat, while an agent job's
  results go to the bell or its own tab. It names a `[Channel message]` as well (a Bot's
  Slack conversation): "remind me in an hour" there is a `schedule` whose text names the
  conversation, and the thread of a message in one, because a `cron_add` reminder rings the
  bell and posts nothing in the chat app. The wake-up's own send is no reply, so
  `reply_grant` does not cover it: on Normal it asks for a card, and on Trust it asks for
  none only when the turn that set the schedule had the chat's Trust itself. A message its
  server did not prove live (one read back from its own file after a restart) gives its
  turn no such right, so a reminder set from it asks. The gateway's own
  name check of the cron tools (`_list_tool_names`) skips the config read this needs.
- **Webhook connections in `list`.** `list` with no `kind` (or `schedules`) adds, after
  the schedules, the webhook connections whose target is the calling tab, and in a Bot's
  own thread (`bot_inbox.own_address`) those whose target is that Bot
  (`dashboard/webhook_wake_rows.py`). It needs the attested running turn of that tab and
  nothing else: also with no chat inbox (after "Schedules for this chat are off") and in a
  chat not saved yet. The rows are read from the token store at each call
  (`public_entries`, the allow-listed shape) and kept nowhere else; a `new` target belongs
  to no chat and is listed nowhere. A connection an app made is listed only where delivery
  would still take it (`webhook_delivery._app_refusal`, and a chat target still the app's
  chat). A row is the `wht_` id, on, paused or expired, its end, who made it (this chat, the
  owner, an app, another chat) and its label and instruction, cleaned as delivery cleans
  them (`webhook_delivery._clean`), with a minted `kc_whk_` or `kc_whs_` value masked, and
  framed: never the token, the signing secret, a part of either, or the URL. At most 20 rows
  (`ROWS_SHOWN`; up to `webhooks.MAX_CONNECTIONS`, 100, can target one chat or Bot), the
  calling session's own first across both groups; the rest are counted per group. With no
  such connection the answer is the one without this part. When the switch of all webhooks
  is off (`WebhookTokenStore.is_switch_on`, read in the same call), the first header says
  none sends now. Any error in this part leaves the schedules answer and adds one "could
  not be read now" line. A row the calling session made says to end it with
  `webhook_connection` action `remove`, the one agent path that ends a connection;
  `cancel` takes no connection id and answers a `wht_` id as any unknown id. Delivery is
  not touched.
- **Webhook messages (`channel_servers.webhook_wake_inbox`, off by default).** A choice under
  `channel_servers.webhook_inbox`: in force only while both are on
  (`webhook_wake_inbox_boot.switched_on`, the one test the start and its mark make). With both on,
  `POST /api/hooks/send` writes each message for a chat or Bot to this inbox (only a local
  `{path, account}` entry; any other takes the old path) as a `kiro.webhook.message` row
  signed with no right (`follows=False`, `own=False`) whose `text` is a fixed line and whose
  data names only the id, the connection's `wht_` id, its cut mark and, under
  `held_text.HELD_KEY`, a reference of kind `webhook` to its own id. That kind is registered
  with `held_text` as handing its rows over itself (`webhook_wake_inbox_boot.register_held`,
  at every gateway start, whatever the switches say), so the shared readers never read, hold
  or show such a row; one they let go with no hand-over takes its text with it, only for the
  inbox it was kept for. The text, label,
  frame and admission sit first in `webhooks/wake-texts.db`, hidden with the tokens
  (`dashboard/webhook_wake_inbox.py`). The Receiver and the Bot handler hand such a row to
  that module before anything else (`webhook_wake_inbox_boot.takes`), which settles it by
  the webhook inbox's rules (queue card, transcript, drops, connection, bell), through the
  one settle routine both stores use (`dashboard/webhook_settle.settle`; each store passes
  only its text lookup, its let go, its slot opening, its is-it-this-chat test and what a
  missing text means), and delivers
  it with today's webhook frame and rights; the row never shares a turn (`Row.alone`), is
  never folded or counted as a wake, and at the head of a busy chat goes in as its webhook
  card (`Batcher._webhook_card`). The batch never drops one as already run: the chat's row
  in memory is no proof it is saved, so the hand-over saves it before it lets the row go.
  A row that cannot be checked (the signing key is unreadable) waits. A Bot's message
  needs the Bot handler, so this module joins one when MCP event subscriptions did not
  (`ensure_bot_reader`). Any wait of such a row holds only the webhook rows behind it
  (`Row.holds_kind`, `WEBHOOK_KIND`), never a schedule, nudge loop or event of the same
  signed kind, on the idle look, a hand-over that raised included (set aside, its tries
  counted, parked at the last); a look in which only such a wait held a webhook row answers
  False, so the reader retries with its short backoff. The busy look hands over only a row
  `takes` accepts. A texts file that cannot be read is not gone: only a missing one is. With
  its side not up and no `wake-texts.db` at all, a row ends once, recorded lost. A row
  acked with no hand-over (`Batcher._drop`, a deleted Bot's `BotInbox._drop_all`) takes
  its text with it (`webhook_wake_inbox_boot.texts_gone`). The connection and cut mark a
  row is delivered under are the hidden record's; the row's unsigned copies only name it.
  An older build shows the fixed line, untrusted. Tests: `test/test_webhook_wake_inbox.py`,
  `test/test_wake_batch.py`.
- **A kept pause.** The gateway sets one such one-time schedule itself: the rest of a
  conductor's `wait` that a queued message ended (`dashboard/kept_pause.py`,
  [learn-cron-dashboard](learn-cron-dashboard.md), "A conductor's kept pause"). Its job is
  named `pause …` and its event ids begin `schp_`; it is signed, sent, listed and cancelled as
  any other, and it counts to the chat's 20. A person's Stop writes one time for the chat's
  inbox to `pause-stops.json` beside the schedules' store (`scheduling/pause_stops.py`), and a
  kept pause that began before it never starts a turn: the job's fire asks
  (`PauseStops.state`), and so does the reader for a row that waits in the inbox
  (`ChatWakes.pause_state`), signed or not, both when it looks and once more as the turn is
  taken. A row that comes due while a Stop is still under way is set aside: the Stop may be
  declined. A pause that a later one took in never starts one either: the same file names it.
  So neither a restart nor a busy store brings a stopped or a replaced one back. A chat's time
  and the names go at the next start once no schedule and nothing waiting needs them. An id
  whose due time is longer than 15 digits names no pause: an outside sender can write it.
- **When.** `scheduling/chat_wakes.py` runs a second cron engine (`CronService`) on a store of
  its own, `<data home>/channel-host/scheduling-store/`. Today's `<data home>/cron-store/crons.json` and
  its jobs are not read or written, an older build never opens the new store, and its jobs are
  not on the Schedules page, in `cron_list` or on a Bot's Usage card. A job keeps its chat's
  inbox name in `target_session_key` and its signed grant in `header`.
- **Fire.** At each fire the job writes the event it sends as its pending one
  (`scheduling/pending.py`, `pending.json` of the store, `{job: {pending, sent, delivery,
  ended, outcome}}`), sends it to the chat's inbox and waits, inside the run's own claim and
  deadline, until the Receiver reports the end of the turn it started
  (`ChatWakes.ended(event_id, outcome)`). So the engine keeps its rules: no overlap with the
  job's previous run, Stop, the time limit, a one-shot parked after its run. The pending id
  is on disk before the send, so a failed send, or a restart between the write and the send,
  sends that same id again. A chat that does not take it within the deadline (less 30 s)
  makes the run `run_skipped`, which keeps the previous outcome; the event stays and still
  comes, and the next fire of that job waits for it instead of sending a second, also after
  a restart. Once its end came, the next fire sends its own occurrence again. A send the
  store did not take after two tries is a fire that never started, so a one-shot stays due
  and is tried again; a reader still looks, as the store may have taken it. A one-shot whose
  fire's time limit ends first is consumed by that run, and its event still comes once.
- **End.** `ChatWakes.ended` applies only when it names a job's pending event (a signed
  event's id, else the delivery id the store answered for the send, which no outside sender
  can choose): the pending id becomes the job's `ended` one, with the outcome. A second
  report of it is the same outcome, an older event of a job still there is `stale`, an id
  that names no job `not_found`. A job with no row, whose event an older build sent, takes
  the end, also the row of a job that is gone (a consumed one-shot). Only a report by the signed id of a quiet-time job still live in its chat, whose
  turn was not cut, counts a wake and moves its deadline. The Receiver writes the end it owes
  (`channel_host/wake_owed.py`, `owed.json` of the store) before it acks a schedule's row
  (`kiro.schedule.due`) whose turn started or that left with none, and reports it once the
  turn ended. A report that fails stays and is tried again at each later report and at the
  next start, before the engine fires. A turn a stop or a crash cut is reported at that start
  as `cut`, so it counts no wake, as before. Both files are changed only by reading them
  again under a lock beside each (`pending.update`), editing a copy and writing it before
  it is used, so two gateways on one data home keep each other's rows, a write that fails
  changes nothing, and a file that exists but cannot be read (or is not text) is never
  written over. Each owed end names its owner, a Receiver that holds a lock file of its own
  (`owed-owners/`) while it runs, so a gone owner is told by its lock, not by a PID. Each
  retry (at start, after each report, and after a send's answer is kept) writes a `done`
  that could not be written before, counts as cut the running turns of gone owners, then
  reports the ended ones of this Receiver or of gone owners. A row handed over again owes
  nothing new: the record there stands, and a retry runs, so a gone owner's turn of it is
  settled. A start drops the finished rows of jobs that went;
  a row that waits for an end stays. The end of a row dropped with no turn (a repeat, an
  older event of a job) is owed before that row is acked. A fire whose occurrence ended
  after its wait takes that end's outcome, with no policy check and no send. A `not_found`
  end is dropped. A build that keeps no owed ends (an older one, run on the same data home
  between two runs of this one) takes a waiting event, runs or drops it and acks its row,
  and the job's row still names it as pending; sent again, the store answers that finished
  row and stores nothing. So a fire chooses its event on the row as it is on disk, sends
  it (to a store that never held it, such as a replaced one, that stores it anew), and
  then, at once, after each end the Receiver reports and every 30 s, at most once a second,
  asks the Receiver (`WakeReceiver.finished`): with no owed record naming it and no turn of
  the chat running here, and the inbox holding nothing waiting and not having set its
  delivery aside, the event ended: as a wake that ran if the chat's own row carries its id
  (the repeat check of `wake_batch`), else, when the store answered its send, with no turn
  seen.
  The first counts as a wake: a quiet-time job counts it, its deadline from that moment.
  The second ends it with `no_turn`: no wake counted, the deadline where it was.
  While other rows wait the inbox cannot tell, and a later fire asks again. The running
  turn and the owed records are read again after that evidence: this gateway's reader
  starts a turn, owes its end and only then acks its row, so a row it took meanwhile shows
  there. An unsigned row's
  delivery id answers `unavailable`, and stays owed, while a send's answer is not kept yet,
  as it may name that send. An older build never opens either file. A schedule runs on its minute
  (`strict_schedule`, no jitter), and its inbox is made before it is confirmed, so a full or
  unreachable store refuses it at once.
- **Quiet time.** `schedule(idle_seconds=N)` (15 to 86,400, today's `idle_secs` clamp) repeats
  once the chat has been quiet N seconds, with the timing rules of a `monitor_start` loop
  (`scheduling/idle.py`; behaviour rows NU-A1, A2, A7, A8, A9, A17, A19, A31, A33). It is an
  `every` job of the second engine, the only form that makes one. Its event waits in the inbox
  until its deadline: N after the end of the last turn it started (kept with
  its wake count in a file beside the schedules' store, written only after a first wake), or the
  engine's fire before the first. Any turn of the chat, a person's above all, holds it; a
  deadline still ahead when that turn ends comes at its time, one that passed during it comes
  10 s after that turn ends, and no wait is longer than N from now. The reader sets it aside
  with the rows a look leaves, so other events still start, and looks again when the hold ends
  or a new event comes (at most every 30 s). Of one job's events only the newest runs, and the
  engine fires an overdue job once: one wake at most for the time a gateway was off. A send the
  store refuses is tried again after 15 s doubling to 300 s (never past N) within the run's
  time limit. Its own turn ends before the full N starts again, so a chat cannot loop faster
  than once per N; only a wake whose turn ran counts, and the job ends, with one bell note,
  after 24 wakes or 4 hours (today's `max_cycles` and `max_runtime_secs` defaults; the hours
  count once it woke the chat, so a quiet time over 4 hours still wakes once); at the limit
  the job ends at once. Its event id begins `schq_` (a kept pause's `schp_`, any other schedule's `sch_`), under the
  signature. The reader drops a signed `schq_` wake whose job is gone, by the limit or by
  `cancel`, also one already waiting, as a stopped nudge loop's is; it asks again in the last
  check before the turn starts, and holds the wake while the job store is not loaded or could
  not be read. So `cancel` differs by kind: a quiet-time schedule's waiting wake is dropped,
  a one-time or cron schedule's last event still comes once. Only a wake this gateway
  signed for a job of this chat moves its count and deadline; an outside event's id never
  does. A cancel during the wake's own turn, or a gateway stop before that turn ends, counts
  no wake and keeps no row, and a cancel during a send's backoff sends nothing more. `list`
  names it `after N quiet`, with its deadline as next. The tool's answer says that it repeats,
  when it ends and that a message does not restart the count, and names `in_seconds` for one
  wake-up; for an interval of half the time limit or more it says that the chat wakes once. The `monitor_start` loop and its engine
  are unchanged.
- **Loop jobs.** A plain nudge loop can run as a quiet-time job (`scheduling/loops.py`, #61397,
  part of #59689); nothing makes one yet. Its target is `wakes-loop:` plus the chat's names, so
  `list`, a chat's 20 and `cancel` do not see it, and a build that knows quiet-time schedules but
  not loops reads it as naming no chat: its fire errors (the job never auto-pauses) and no limit
  retires it. Its text is redacted as a schedule's is, and a text whose signed wake would pass
  the inbox's event limit is refused. Its fields sit in a `loops.json` of the schedules' store, beside
  `idle.json` (which keeps its end and count), a file an older build never opens: cycle cap,
  runtime budget (checked as `monitor_start` checks it), stop file, banner, reason, approval
  hold, failure counts, `self_armed`, origin. That file and `idle.json` have one writer, a task
  a cancelled caller cannot end early; each change of a loop is decided under it on the rows
  as they are, and seen only once on disk. A file that could not be read or parsed is never
  written over. A field that cannot be read takes `monitor_start`'s default (24
  cycles, `monitoring.max_runtime_secs`), so a restart never stops it. It ends, disabled and
  kept with the old engine's reason, at its cap (120 s after the turn that spent it), its
  runtime (on the awake clock from the arm, `model.runtime_elapsed`, approval holds handed
  back), its stop file, 5 cycles with no session, 5 failed turns or a structural error of its
  last turn; its first reason is kept, and the stop that turns the job off writes the old
  engine's stop line, record and counter once (a stop whose disable did not land leaves that
  to the next one). A person's resume resets each spent bound on its own; a loop with no
  stored reason, or one its stop file ended, does not resume, except a row marked `resuming`
  by a resume cut off before the job was on. An arm and a release run to their end when
  their caller is cancelled, so no row is left without its job and no owed wake is lost. An edit (`Loops.edit`) checks the whole change before it writes, runs one at a time per loop, refuses an editor whose read token (`goal_token`, new with each text) is not the loop's, keeps whichever of the text and the quiet time it omits as the job has it under the lock, signs a new text again with the right the old grant gives, and writes the job before the row's caps, so a fire never reads a cap the job refused; a new text adds one to the loop's `generation`. A wake sent with an older generation (the first an event id was sent with: a fire that sends a pending event again keeps it, as the inbox keeps that first text; and across a restart, the wake a text edit found pending, which the edit writes into the row with its new generation, `LoopRow.stale_event`) is dropped when its chat takes it, also on a try after one the chat refused (closed, busy), and counts no wake (`no_turn`, so even a last cycle is left); once its end clears the pending event, one with the new text is sent (`Loops.superseded`). A loop marked replaced is `gone` to `quiet_state`, the last check before a turn; a failed turn of an older generation is not charged, and a spent usage limit charges the whole streak. A stop and a removal run to their end when their caller is cancelled. A person's pause turns the job off only once its reason is on disk (`saved_first`). `fired_at` is when the last wake started its turn. A resume that may run and cannot be written raises. Only a running loop takes an approval hold. A plain dashboard arm makes a loop job while the schedule runs (`monitor-architecture.md`, "A plain dashboard loop runs on the quiet-time schedule"); its grant may be a listed sender's (`wake_rights.LISTED`), and its wake then runs with that sender's right and no more (`deliver._start_loop_turn`). A
  loop takes the arming turn's right only when that turn follows the chat's mode, never the
  listed sender's (`wake_rights.LISTED`), and none when the turn lost it while the grant was
  signed. Its fire skips the policy
  check a schedule's runs; `KIROCREW_AUTONUDGE=0`, an approval hold and a missing signing key
  skip the run, the first fire in a process waits for the boot pacer, critical memory holds
  it, and 3 sessionless cycles defer it once per streak. The ends are read again when its wake
  reaches the chat: an ended loop's waiting wake is dropped, a held one keeps waiting, and the
  person's answer wakes a loop whose wake came due during the hold. Run now
  (`Loops.run_now`) skips the quiet release, the memory hold (also one it waits in) and an
  approval hold, kept in memory only. Its turn opens with `[auto-nudge cycle N]` and the
  message as the old fire composes it, as a `nudge` row with `meta.nudge`, the loop's
  self-wake mark and the message as its skill trigger text (`deliver._start_loop_turn`); an
  untrusted grant runs it as a Dashboard card's turn, and a crew or member chat takes it only
  when its own turn armed the loop. A gone chat's loop jobs go with its repeating schedules,
  stopped ones too when its inboxes are reclaimed. Tests: `test/test_quiet_loops.py`.
- **Remote turns.** A remote credential's turn cannot call `schedule`, as it cannot call
  `cron_add`: both leave work behind (`remote_turn.LEAVES_WORK`); `list` and `cancel` start
  nothing.
- **Governance.** The `capabilities.cron` gate `cron_add` runs
  (`mcp_cron._vet_cron_capability_governance`) judges each schedule for the session the chat's
  turns run on (`chat_wakes.session_key_of`: the open tab's `effective_session_key`, so a
  tab born in a Slack thread is judged as `slack:<ts>`; with no open tab, the channel session
  its transcript is, by the session map or by the link the transcript keeps
  (`own_linked_session_key`, read under both names a Slack thread is saved as, from the
  transcript this conversation began), else `dashboard:<tab>`; while a transcript cannot be
  read, a fire waits as one that did not start, and `schedule` sets nothing): a policy or a profile of that surface that turns
  cron off refuses `schedule` before anything is made. A permit is audited as well, as
  `governance_decision` `allowed`. Each fire runs it again, with the gate a cron
  job's fire runs (`vet_job_at_fire_time`, keyed `cron:<job>`). A refused fire sends nothing
  and is a fire-time denial (`fire_time_denied`), as for a cron job
  (`chat_wakes.governance_refusal`): a repeating schedule is kept and its next fire under a
  looser policy goes through; a one-shot is parked, stays in `list` and fires no more, so the
  chat cancels it and sets it again. An event a fire sent before the policy changed still
  comes once. With `channel_servers.wake_policy_at_claim` on (off by default, read at start),
  the fire still asks for the session key but sends unjudged, and the Receiver runs the same
  check when it takes the wake, before anything reaches the chat, a closed one included
  (`channel_host/wake_policy.py`); a loop job's wake (a plain nudge loop that
  `channel_servers.loops_on_schedule` moved there included) and any other sender's event are not
  judged. With no signing key the wake would go unsigned, which the claim cannot tell from
  any other sender's, so the fire judges it, as with the switch off. The pending row says
  whether every send of that occurrence was judged (`checked`): a resend that skipped the
  check clears it and none sets it again, since any unjudged send may be the one still in
  the inbox. A wake no row says was judged is judged at the claim whatever the switch says
  now, the row read again from disk when this gateway has none, and the check still runs
  the cron job's own gate when its schedule was cancelled while the wake waited. It is
  judged at every take, by the policy of that moment; the check and
  its audit rows run again only when the session, the policy or a profile
  (`governance_answer_generation`) or the job changed since that wake's last answer, so a
  wake a closed or paused chat holds leaves one set of rows. While the transcript cannot be
  read it waits and is tried again with the reader's backoff, logged once. A refusal ends it with `chat_wakes.denial`,
  owed before the ack, which `take_outcome` sets as a fire-time denial, also on a later fire
  when it came after the fire's wait: a one-shot whose wake was not taken in time, and
  whose row says a send of it went unjudged, stays due, so the next fire takes that end and
  parks it (only its first wait leaves a run row, as with the switch off; a fire again of a
  wake still waiting is a quiet run), and a repeating job's late refusal is written to its
  record when no fire waits for that occurrence. That record is the job's, as for the engine's other
  out-of-run denial (`report_changed_script_async`); the skipped run row stays as written.
  A late refusal the job store cannot take (busy, or unreadable) keeps its end owed, and the same report again
  writes it. A refused wake handed over again is dropped
  unjudged once its end is reported, and held while that end is still owed. A refusal for a
  deleted Bot's chat still removes the chat's schedules. An older build that takes such a
  wake runs it unjudged.
- **Once.** The event id is `sch_<job>_<occurrence>` (`schp_` for a kept pause): the one-shot's time or the cron
  minute. Its body is a pure function of that occurrence, so a send
  again after a crash is the same delivery (a `conflict` is logged and taken as stored). The
  chat's row carries the event id of every signed `kiro.*` event, so a store that hands it over
  again, also after its own 14-day window, starts no second turn. Other senders keep the
  delivery id, as above.
- **A minute missed at a start.** With `channel_servers.missed_minute_at_start` on (off by
  default, read from the boot's own record, `dev_switches_at_start`), the engine's first start
  in a process works out, once, on a worker after the engine has started (so a local schedule
  reads the host's zone), the latest cron minute of each enabled chat schedule (not a loop, a
  quiet-time or a stop schedule, nor one of a chat that is gone) that began less than 10 minutes
  before the gateway's boot and no later than that count, after the job was made, after its last
  run ended and after it was last turned from off to on (`CronJob.enabled_at`, written in the
  same save as `enabled` by `_enable_job_locked`, so every route that turns a job on counts), and that the engine's own `is_due` would run at that minute (a backoff, a skip date, a
  spring-forward minute of the occurrence that already ran)
  (`scheduling/missed_minutes.py`). That minute is owed for 10 minutes after the boot: the
  engine's tick asks only whether the job still owes it. With the switch on, every scheduled fire
  of a chat's cron schedule names its event by the latest matching minute at or before the fire
  (`scheduled_minute`), so a late tick's catch-up and a later start's owed minute are one event,
  and the minute is dropped once that event is claimed, found ended, or refused at a scheduled
  fire. A Run now neither takes nor drops it, refused or not. A schedule whose time changed since
  the start owes nothing, nor one turned from off to on after it (`Owed.owes` reads the job's
  `enabled_at`). A kill or a second start in the window sends the same id again, or finds it
  ended.
  Off, a first tick catches up no minute and a fire names its event as before.
- **Run now.** A person's Run now of a schedule (the engine's manual run, `run_trigger ==
  "manual"`, from the nudge popover) is an occurrence of its own: its id ends in the time in
  milliseconds (`manual_occurrence`, at or above `10**11`), which no scheduled occurrence (a
  whole second) has, so a one-time schedule still wakes at its time and two presses in one
  minute are two wakes. A quiet-time one comes at once (`released`), counts as a wake, and its
  next deadline counts from its end, as a loop's Run now. While another wake of the job is
  pending, a Run now sends no second event; when that one is a quiet-time wake still held
  for quiet, the Run now releases it, so it comes at once. A Run now counts toward a
  quiet-time schedule's wake limit. A one-time schedule's own time that comes while a Run now
  of it is still pending sends that Run now again (its id, so the same delivery) and counts
  as a skipped run before its time, so the schedule stays due for its own wake-up. A Run now's end
  replaces the job's last ended id; a scheduled occurrence fired again after a restart then is
  taken again by the inbox store's and the chat's dedupe, which keep the event id.
  `ChatWakes.cancel` takes `actor` and `source` (the tool's are `agent`, `schedule tool`; the
  popover's are the person and `dashboard`).
- **Into the chat.** Each conversation (`Conversation`: the tab, its transcript and when that
  began) has an inbox, read by one task while something in it waits; after a start `backlog`
  says which. The reading is the Receiver's (`channel_host/wake_receiver.py`, `WakeReceiver`,
  with the claim rules of `channel_host/wake_batch.py`). `scheduling/` keeps the jobs, their
  times and the sends, and knows the Receiver only as `ChatWakes.reader` (a `Reader`
  protocol), so it never imports it; `test/test_service_boundaries.py` holds what
  `scheduling/` and `events/` still import from the gateway's side to a list that only
  shrinks. Only the Receiver reads transcripts to tell that a chat is gone (`channel_host/chat_gone.py`); then it calls `ChatWakes.forget(to)`, then the Event side's `McpEvents.forget(to)`, which ends that address's MCP event rows through the source's own cancel. Neither decides anything, each removes only that address's rows and owed sends, and a second call removes nothing, so a restart between them is finished by the next decision. The MCP source's own check before a poll asks `chat_gone.address_gone`. It comes after the running turn, never steered, and only to its conversation.
  While the tab is closed it waits, with one bell note, and is dropped once another
  conversation has the transcript's name, or a day after its time when the transcript is gone.
  The note (`channel_host/wake_notes.py`) names the chat by its title, when it has one, shows
  the reminder's text (never a third party's) and gives the time in the reader's own zone. It
  comes once per wake-up: `told.json`, beside the schedules' store, keeps the one each chat was
  told about while anything waits for that chat, so a restart repeats none. It is written after
  the note is stored; a write that fails is tried again at the next look. The note is marked
  `restricted`, so an export leaves it out, unless the saved transcript shows an ordinary chat
  (an Incognito or Temporary one, or a deleted one that nothing tells of). When the transcript is deleted for good the note
  says so and opens no chat; one in Trash can be restored, so its note is a closed chat's.
  An older build may have saved the chat with `dashboard_` once or twice more in the file name.
  While such a file holds this conversation, or cannot be read, the chat is not gone.
  Its wake-up comes once the tab is opened from that file.
  When the chat is gone, its repeating schedules are removed too, but one-shots are kept; if
  Session Storage has the transcript in Trash, only the event is dropped.
  A deleted Bot's own chat keeps its transcript, but takes no turn and cannot be opened. So its
  wake-up is not delivered, also in an open tab: once the crew config reads whole without the
  Bot (`WakeReceiver.bot_is_deleted`), the note gives the reminder and says that the Bot is
  deleted, and the event is dropped as soon as the note is stored. The repeating schedules go
  as for a chat that is gone; each one-shot gets its own note at its time.
  The line it comes with is a header: a channel message, an MCP event or a wake-up whose text
  repeats its words loses the bracket before them (`deliver._unheadered`).
  Its row is a `user` row, as a peer's is, marked `meta.wake` (`wake_receiver.row_meta`), so the
  dashboard draws it as a folded note and not as the person's bubble
  ([injected-messages](../common/injected-messages.md#chat-wake-up)).

**Rights.** When a turn sets a schedule, the gateway signs a grant for it
(`wake_rights.sign_grant`): the inbox, the job's name, its text and time rule, and what
that turn may pass on (`setter_follows`, and the running turn has the
call open, `agent_sdk/open_calls.py`, as #59436 does; a claude chat with its own client and no
session handle keeps that record in `acp/chat_open_calls.py`, and another backend's keeps none; on both, a claude call counts only
once its own update names the session and only for the request that names its own call id (`claudecode/toolUseId`), and no call counts once its turn ended): the chat's mode when it followed it,
`LISTED` when it was a listed sender's own turn (Whose message, above;
`deny_override.turn_is_listed_senders`), else nothing. The answer is read again once the grant
is signed, for a schedule and for a resource subscription: text of someone else that entered
the turn meanwhile leaves the row with no right (`wake_rights.NO_GRANT`). At each fire `grant_follows` reads it
back from the job, and the event is signed with no more than that (`signed_event`). An older
build reads `LISTED` as a no, in the job and in the event.

| When the event comes | Its turn |
|---|---|
| signed for this conversation, the answer yes, and its whole text the setter's own (`own`, no `payload`): a schedule's text, or a resource wake's URI and instruction fixed at subscribe time | as any other background turn of the chat, by `deny_override.turn_opens_in_chat_mode`, in the mode the chat has then (`runs_in_chat_mode`) |
| the same, with the answer `LISTED` | as a listed sender's live message ([decision](../../decisions/2026-12-28-a-wake-up-a-listed-slack-senders-turn-sets-follows-the-chats-trust.md)): ordinary calls take the chat's Trust, a live YOLO and the saved patterns as they are then, and no override card, confirm-only ask or Approve for me is answered (`runs_as_listed`); untrusted under the `--approval yolo` launch grant. It may pass the same right to a wake-up it sets |
| signed, but the answer no, or text a server or sender wrote (`own` not set, or a `payload`) | untrusted |
| not signed, changed, or from another conversation | untrusted, and only when the policy permits `@crew-inbox` |

The right is lost, so the wake-up asks, when other text was steered into the setter's turn, and
when the setter's turn was a retry or came from the chat's queue: neither entry carries the mark.

**Signed events of other types.** The receiver takes any signed `kiro.*` event the same way
(its id names its turn, no outside-inbox policy is asked). Only one whose whole signed text is
the setter's own (`own`, no `payload`) runs in the chat's mode (`wake_rights.runs_in_chat_mode`);
one signed `LISTED` runs as above, and any other runs untrusted.

**One turn for what waited.** A chat's reader hands rows over through
`channel_host/wake_batch.py`, not one by one. While the chat runs a turn, nothing is handed
over, and the first row says why it waits. When the chat can start one, the reader sets aside
what waits (up to 64 rows, `park` with the reason `held: read with the rows behind it`),
decides, and puts each row back in its old place before it takes and acknowledges it. A
crash or a store fault in between leaves rows parked with that reason, and the next look puts
them back first. The store is not changed. Only events this gateway signed for the chat
(`kiro.*`, `channel_host/wake_rights.py`) take part; any other row is its own turn, as above.
A resource wake (`dashboard/resource_event_sink.py`) carries `coalesce: sub:<id>`, so a chat
that was busy through many changes of one resource gets one wake, the newest.

| Step | Rule |
|---|---|
| already ran | an id a chat row carries, alone or among a turn's ids, is acknowledged with no turn: the same check `deliver_to_session` makes (`deliver._holds_delivery`, `_row_on_disk`) |
| stale | a resource wake (signed type `kiro.event.match`, subscription from its signed id `evt_rsub_..._<n>`) whose subscription the session does not hold, or holds paused, is acknowledged with no turn; asked on the tab that takes it, and again right before the turn starts (`dashboard/resource_wake_held.py`, which the chat's queue asks too). Until the subscription service has loaded a readable store, the wake waits |
| stale watch wake | a pull request watch's wake on MCP events (signed type `kiro.event.match`, id `evt_<row>_<occurrence>` and payload `watch` naming that row) that is not its row's wake in flight now, because the row ended or was cancelled, its budget stopped it, or a newer wake replaced it, is acknowledged with no turn; asked on the tab that takes it and again right before the turn starts (`dashboard/mcp_wake_held.py`, which reads the bound source's flights, `WatchRows.wake_live`). While the source is starting, away or has not read its rows yet, or the question fails, the wake waits; with MCP event subscriptions off it runs as before |
| `coalesce` | of the waiting events with one key and one trust class whose text is the setter's own (`own`), only the newest is kept; one with a server's words is never replaced |
| batch | one turn takes the rest, oldest first: at most 20 events and 32 KiB (UTF-8) of the text the model reads |
| trust | a turn holds one trust class (the chat's own, a listed sender's, untrusted; above); untrusted turns go last |
| jobs | a schedule's event (`kiro.schedule.due`, or a `job:` subject) is always its own turn, and no later event joins a turn before it |
| refusals | a refusal that holds one kind of row (the outside-inbox policy, Trust or YOLO) lets a turn of another kind start |

A turn of several events carries all their ids on its user row, as a list, so
its rows, handed over again after a crash, start no second turn.

**A Bot's address.** A Bot has one address, `bot:<slug>`, named after its lasting id
(`members.member_slug`) and nothing else, so it outlives a new chat, a restart and a rename
(`channel_host/bot_inbox.py`). Only an MCP event subscription can send to it:
`subscribe(…, to="bot")`, with `list(kind=subscriptions, to="bot")` and `cancel` beside it.
The gateway takes the address from the calling tab it proved, never from an argument, and only
when that tab is the Bot's own thread (a `member` slot whose live DM binding names its agent);
any other chat, a worker of the Bot included, is refused `not_your_address`. The Event service
stores and sends to the address as to a chat's, and never reads it. The chat wakes' one
store, find, watch and idle path reads Bot inboxes too: the Bot handler (`BotInbox`)
registers the `bot:` prefix (`WakeReceiver.add_reader`) and supplies only what differs. Chats and
each reader kind are held to `CHATS_MAX` readers apart, so Bot readers never starve chat
readers or the other way round; both share the one inbox store and its account-wide inbox
limit, where a Bot holds one inbox and a gone Bot's is removed. With MCP event subscriptions
off no kind registers, so a `bot:` inbox on disk is never read, as a chat or at all, and
`reclaim` leaves it alone. The handler decides what a Bot's event means, in one place
(`_decide`). For now it wakes the Bot's own thread: once a row signed for that address
waits (a row that is not is dropped first, before anything opens), it opens the thread when it
is closed, as a check-in does, waits while a crew pause holds it, and then hands over through the chat
reader's rules above (`wake_batch.Batcher`): after the running turn, one turn for what waited,
a repeat starting none. Every MCP event's wake is untrusted, as in a chat. A row this gateway
did not sign for that address is dropped with no turn. A Bot gone for good (every config layer
reads whole and no crewmate has its id: the roster decides, never a DM binding alone) has what
waits dropped, parked rows included, and its inbox removed; while a lease still holds a row the
inbox stays and is tried again. Its rows end through the source's `gone` check. A Bot's
subscribe that names a server its own chat does not have is refused naming it: its kit's and its
workers' servers are never used, so until the gateway-owned `kirocrew-watch` server lands a Bot
has few servers to subscribe to. It starts with MCP event subscriptions, so it is off
while `mcp_gateway.event_subscriptions.enabled` is. A `to="bot"` row is owned by the Bot's
`bot_id` alone (`channel_host/bot_id.py`, `events/bot_rows.py`): `agents.<name>.bot_id`, a
random value each create writes (a Bot made before `bot_id` gets one at the next gateway
start, or at its first subscribe if that comes first),
kept through a rename and never reused. The same Bot lists and cancels it from any of its
session keys; another Bot, or one that adopted a deleted Bot's kept memory and so has its
`member_id`, never does. The row sends nothing once its owner is not the `bot_id` of the Bot
at its address, and a wake of it already in the Bot's inbox carries the owner
(`data.owner`), so the handler drops it there too (`foreign`, given the inbox's address,
checked at the first look, in a batch and at the turn's start). A Bot still there whose
`bot_id` cannot be read, or shares it with another entry, keeps its rows and wakes: they
wait. This `bot_id` is not Slack's or WeCom's bot id. Known limit: a row made before owners is still
its session's, so after a memory-store generation change it still wakes the Bot and cannot be
listed or cancelled from the new thread.

**Held text** (`channel_host/held_text.py`). The inbox file is readable inside the sandbox
(`sandbox_leaves.py`: `channel-host` is read-only, not hidden), so a sender whose text came
through one chat's sign-in (a remote MCP server's event; webhooks next, #63219) keeps that
text in a hidden store of its own and sends a fixed line plus a reference
(`data.held = {kind, ref}`). An older build shows the fixed line, untrusted. One look of the
reader (`Batcher._act`) reads every reference once, in one thread (`held_text.read_all`),
after the already-ran check: a text rides on its row (`Row.held`), sizes the turn and is what
the turn shows; `GONE` (a readable store has no such text for this address) leaves with no
turn, `lost` told once, logged; `WAIT` (no store of the kind registered yet, or its read
failed) is set aside like a wake whose subscription cannot be judged yet, never lost and
never let go. The single-row hand-over passes the text in (`held_text.given`), so
`WakeReceiver._receive` reads nothing again; called another way it reads once in a thread
and answers `WAIT` with a `NotNow`. Every row signed for the chat that leaves the inbox
tells `held_text.let_go` with its address (`WakeReceiver._settle`), so its store may remove
that address's text; nothing removes one by age. A ref whose wake settles while its
outbox entry is still owed (the inbox stored it, the outbox did not hear) stays, with no
text, until that entry is gone, so its retried send keeps no text again, and
each remote event a row stores carries its own hold flag, so its entry is sent held even when
the store and its row marks are gone. A kind registered with `hands_over=True`
hands its own rows over: the generic read does nothing for it, and its rows never share a
turn (`Row.alone`). A reference is bound to its event: its ref is the event's own signed
id, a schedule's wake or an event whose text is its setter's own names none, only an
untrusted wake signed for the chat reads one (never a trusted one), and the store answers
only for the inbox address its sender held it for. A Bot's inbox (`bot_inbox.BotInbox`) does
the same for its address: its batch reader's `settled` hook and its single-row `_receive` let
a signed row's text go once its turn started or it ran already. A row dropped as another
Bot's (at the first look too) or with its text gone lets it go too, and a Bot gone for good
lets every text go before each row's ack. A Bot's text is read only while the `bot_id` its
store kept at the send (`remote_held_texts`, never the event's unsigned `owner`) is the
Bot's at that address now; else it is gone, and no turn starts. Tests: `test/test_remote_events_through_event.py` (the real reader),
`test/test_remote_mcp_events_subscribe.py`, `test/test_remote_mcp_events_bot.py`.

Known limits: a fire that waits when the gateway stops is filed `cancelled` by the engine,
though its event still comes once after the start. Only this computer's cron engine is the
clock.

**The Scheduling port (`scheduling/api.py`).** Part of #59689 (step 5, #63837). What a caller
may ask of Scheduling is written down as `SchedulingPort`: only the calls the gateway makes
through it, `list_page` and `delete`. Its one form is `scheduling/local_port.py`'s `LocalScheduling`
over `ChatWakes`, which holds nothing of its own. An address (`to`) is a chat's inbox name.
`ChatWakes.schedule` raises `api.Refused(code)`, a `ValueError` whose text is the words it
always had, with a code from `api.CODES`.

- The chat tool's `list` and `cancel` (`dashboard/handlers/automation.py`) and the chat
  schedules routes' rows and delete (`dashboard/handlers/chat_schedules.py`) go through it.
  `list_page` answers what `ChatWakes.list` answers, next time first; `api.listed` reads every page
  and sorts again with the same stable sort, so the order people see is the same. `delete`
  reaches only a schedule of its own address and passes `actor` and `source` to the store's
  audit; unnamed, the audit names the agent and the schedule tool, as `cancel` does.
- A call joins the port with the change that first makes it: `schedule` (its `lends` is a
  callable asked inside the call, and it reads the chat's session key, policy and whether the
  chat was deleted, and signs the grant with the gateway's key, inside the call; a form in
  another process needs the grant from the caller first, PR 12 step 7), a caller-chosen id
  for retries, `ended`, `forget` and a version.
- Nothing changes on disk.
- Known limit: `list_page` after an id pages by today's order, which a changed next time can move;
  no chat holds more than one page.

**The Event port (`events/api.py`).** The same step writes down the calls of
`events.local.LocalEvents` that Event's own code already makes: `EventPort` has `put`,
`delete`, `get`, `page` (`PAGE_ROWS` a page, by id) and `set_health`, each with
`LocalEvents`' shape. `get`, `page` and `set_health` are called by the MCP source
(`events/mcp_source.py`) and the MCP event sink (`dashboard/mcp_event_sink.py`), `get` by the
resource source (`events/resource_source.py`) too. Its `page` keeps `LocalEvents.page`'s name,
which those callers use; the Scheduling port's is `list_page`, so the crew-log read budget
(`test/test_crew_log_read_budget_gaps.py`, which counts every `.page(` call) does not count it.

Tests: `test/test_schedule_wakes.py`, `test/test_scheduling_port.py`, `test/test_event_port.py`, `test/test_wake_batch.py`, `test/test_bot_inbox.py`,
`test/test_service_boundaries.py`, and on a real gateway with a
restart before the time `test/e2e/test_schedule_wakes_gateway.py`.

### A conductor patrol wake handed over in process (`channel_host/patrol_wake.py`)

Part of #59689. A patrol wake never goes through the inbox above. An older build's Receiver would
start an untrusted turn for an event it cannot verify, so the wake waits only in the Event side's
own outbox (`events/patrol_outbox.py`). Its one sender is the patrol's keeper
(`channel_host/patrol_keep.py`, with `channel_servers.patrol_wake_outbox` on; see
[monitor-architecture](monitor-architecture.md) "A patrol wake kept on disk"), which hands it over in
process with `patrol_wake.hand`, which delivers it through the patrol's own turn starter,
`GatewayOrchestrator._fire_dashboard_nudge(loop, briefs=...)`. So the turn is today's: the same
`nudge` row, text, cycle header, crew/member admission (`_dashboard_mode_admits`), and steer into a
running turn (`_steer_work_ledger_wake`).

Around the fire, `hand` checks, in order:
1. The loop is active, is the default patrol of the wake's own dashboard board, watches that board's
   own ledger (`monitor.target`), and still carries the fixed payload
   (`conductor_patrol.is_fixed_patrol_payload`). A channel-bound patrol is refused: the dashboard fire
   removes a loop it cannot restore a tab for. The decision is SEL-recorded as `monitor_fire`:
   `denied` on a refusal, `allowed` before the fire. The row holds ids and a fixed reason only.
2. The loop is not held on an unanswered approval, and the service has not closed admission for
   shutdown. Either keeps the wake for later.
3. The row has not moved since the charge. The wake carries the row's `cycle_count`,
   `last_fire_ts` and `monitor.gate_fallbacks`.
4. The turn has not already run (`patrol_wake.evidence`). It looks first at the slot's rows already
   in memory (`loaded_messages`, never a window load), its queue and its registered automation
   steers, then at the saved history and the saved queue as a restart restores it
   (`sanitize_restored_queue`).
   - A `nudge` row naming the loop and cycle counts when it was written at or after the charge (a
     cycle number repeats after a count reset) and the model took it: an idle fire's row, or a steer
     `consumed`.
   - A runnable queue entry of the wake's requeued steer counts by itself.
   - Only the saved chat settles a charge. What only the slot's memory shows (a row not yet saved, a
     live requeue, a steer the running turn holds) keeps it pending, neither sent again nor settled.
   - A history that cannot be read, with no mark, sends again. A queue that cannot be read counts as
     empty.

**The sent mark.** The sender keeps a durable mark per charge (`patrol_wake.SentMark`), and `hand`
takes it as an argument. The keeper keeps it on the wake's outbox row (`PatrolOutbox.mark`), naming
the charge's loop and fingerprint. The mark is written at the turn's last gate before the model (the completion
hook's authorization, before `begin_turn`) and before a steer starts:
1. The mark is written and waited for.
2. Then checks 1 to 3 run again, since a stop can land during the write.

A write that fails starts nothing and keeps the charge. A check that refuses after the write clears
the mark. So does a turn refused after the gate (the gateway closing, a Stop pressed while it
prepared, any return before the model) and a steer the turn did not take, while this process lives.
The steer asks the same live check after its own waits, right before it sends (`Origin.still_may`,
passed to `steer_into_running_turn`).

The gate guards every route by which a handed wake reaches the model: idle, idle with a final turn
owed (`terminal_pending`), steer, and requeued steer. On each route:
- the mark lands first;
- the live check runs last;
- a refusal clears the mark;
- a failed or raising write sends nothing. The row's answer then wins (ended, stale, held), else the
  charge is kept.

A floor on a busy conductor, and a chat still restoring, never reach the gate and write no mark.

A charge with a mark is not sent again, with one exception below. When a start finds a mark and no
saved row or runnable queue entry for it (a kill between the mark and the row), `hand` answers
`marked_unseen`. The sender then settles the charge and owes one plain patrol turn at once, in which
the conductor reads the board (the kernel already counts those items as reported, so a board read
alone would be quiet).

Known limits:
- **The one exception to "not sent again".** A late steer acknowledgment can make the same briefs
  arrive a second time. This happens when a loss-prone client takes an automation steer but misses its
  acknowledgment deadline: the steer answers unavailable and the mark is cleared, though the model may
  have the text.
- **A cancel during the steer's retraction wait** leaves a mark on a wake not sent. The next
  hand-over answers `marked_unseen`, and the plain patrol turn after it covers it.

With `briefs` given, the fire answers the typed `MonitorDispatchResult`. An idle turn counts as
dispatched only once it started. Its row is written at acceptance, as an owed final turn's is
(`waits_for_start`), marked as the starting wake and bound as the turn's opener. Without `briefs`, the
fire is unchanged.

The fire's answer maps to an outcome:
- started → delivered, but only after the chat is saved (`save_slot_off_loop`) and the saved chat
  shows the turn ran;
- started but not yet on disk (a save that did not land, a steer the model has not taken, a live
  requeue) → pending: its memory and its mark keep it from being sent again;
- busy, paused, held behind the background cap, never started, or a chat still restoring
  (`ChatStillLoading`) → kept, with any mark cleared;
- unavailable → the row is read again: ended when the loop stopped (the fire's own guards
  included), kept or stale when a check at the last gate held it, and refused, not retried, when it
  is live.

Known limit: a requeued steer's queue entry names its loop and cycle, not its charge. After a count
reset, an older run's entry still waiting in the queue can stand in for a new charge. It still drains,
and its text points the conductor at `work_ledger_read`.

The wake itself (`PatrolWake`, `Fingerprint`) is plain data in `events/patrol_wake_record.py`, so the
Event side can keep it without importing the gateway's side. Tests: `test/test_patrol_wake.py`
(the one sender is pinned there), `test/test_patrol_keep.py`.

## Tool approvals

A channel server bot's tool prompts are answered in the dashboard, as any
session's are. Approval cards in the chat are not part of this preview yet: they
are to be built on the notification bridge's action binding
(`notifications/bridge_actions.py`), the one path chat buttons resolve a live
decision through, rather than on a second relay.

So the Slack thread is told instead (`channel_host/card_notice.py`). When a Slack
server's message (not a reaction) starts a turn of its own (`deliver_to_session`'s
`on_turn`, `member == "slack"`), the host remembers that chat's turn task, the chat's
effective session key (the identity a card's asking session must match) and its thread, or the top-level message a reply opens one under,
until the task ends. A message that only joins the chat's queue is not remembered.

Only a card the turn itself raised is told: a tool approval (the permission
prompt's waiting branch), the turn's own MCP elicitation, its question card (the
harness's own, or `ask_question` once a client shows it, from the same session),
and an app's host-exec grant card once it opens for the same session, as the transport attests it. A card
`request_approval` raises knows only the chat it shows in (a sub-agent's shows in
its parent's), so it is not told; nor is a question posted from elsewhere or a card
a later turn raises.

Each such card posts ONE line in the thread, at most five per turn, as the
receiving bot (`ChannelHost.bot_call`) once the two gates the bot's own messaging
tools ask allow it (`capabilities.messaging`, audited either way, then the `channels`
member, audited on a refusal) for both the Bot's configured session and the one its
turn runs as; the server's own posting checks, the reply grants among them, judge it as
they judge the bot's reply. The line names the card's kind and, for a tool approval
or a grant card, a label no argument writes (the tool's name or harness tool id, the
app's name), redacted, on one line, at most 80 characters. It says the card is
answered in the dashboard and links to the chat (`session_deep_link`, no click
token); it does not say who may answer. A failed or refused post is logged; the card
and the turn go on.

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
  `channels` member; for Kiro bot messaging, only that the bot has a session). The calls for one bot are sent one at a time, so a removed bot's
  no is the last one sent: the removal waits for a yes in flight, at most `REVOKE_WAIT_SECS`
  (90 s) with its own call, and past that the restart alone takes the keys away. A yes
  the host gave up on may still land after the no; the same restart ends it. The
  server also passes every string argument through the same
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
  `set_posting`, the UI calls (`ChannelHost.ui_call`), and the bot facade. Another local user who binds the server's
  port first, before a start or in a respawn gap, gets no key file and no key. A
  server of the gateway's own user is not refused: it can read the key file anyway,
  and the OS sandbox is the boundary there.
- The server and host run outside the agents' sandbox, and an agent can write
  in the data home, so their state writes never follow a link planted there: a
  replaced file is written through `atomic_write` (a random `O_EXCL` temp renamed
  over it), and every other open of a state file (the journal's append, read and
  torn-tail cut, the inbox and marks reads, `server.lock`, `server.log`) passes
  `O_NOFOLLOW` (`kirocrew_channel_kit.owner.open_state`).
- Inside Kiro Crew's own sandbox the whole `channel-host` folder is read-only
  (`sandbox._CREW_READONLY_LEAVES`): a sandboxed chat cannot write a key file, a
  cursor or a server's state, and the facade only reads its own key file there.
  On Linux each spawn creates the folder first if it is absent, so a sandbox
  started before the host's first start cannot make it. A link at the name
  refuses the spawn on Linux and macOS, and on macOS the rule covers the name
  whether or not it exists.
  A chat that sandbox does not confine (no sandbox backend, or a harness running
  under its own sandbox) can still write it.

## Lifecycle

`channel_host/boot.py::start_channel_host` runs at the end of
`_start_channel_transports` and does nothing unless the `slack_v2` Feature
Preview is on (`dashboard.feature_previews.slack_v2`, read through
`edition_locks.preview_gate`, so it is always off in an LTS build) together with
`mcp_events`, the preview it requires (see Feature preview prerequisites below). It is read at
start only: a switch takes effect after a gateway restart, and its row in Settings >
Developer > Feature previews shows the restart pill. The gateway reports the value it started with (off when `mcp_events` was off) as `slack_v2_at_start` on `/api/status` (`boot.preview_at_start`), and the row compares the saved switch with it, so a saved flip the gateway has not applied still asks for a restart after a browser reload. `/api/status` also reports `slack_v2_configured`: until `channel_servers.servers` has an entry, turning the switch on offers no restart (a restart would start nothing), and the row's first line, a link to Settings > Developer > Config, says to add each bot's Slack app there first. Each server's start is also asked of the `channels` governance
gate (`_channel_transport_permitted`) by its `channel_type` (the entry's name when
unset), so a policy that denies a chat app's channel name denies every entry of
that `channel_type`. Two bots on one chat app are two entries (for example
`<app>-a` and `<app>-b`), each with its own token, process, port, key file, cursor
file and state directory, and both carry the app's `channel_type`; entries that
hold the same tokens are run as one server (One connection per chat app). The host
passes that member to the server as `CHANNEL_TYPE`, and the shipped Slack server
refuses to start on real Slack unless it is `slack`, so naming an entry otherwise
cannot move it out from under an administrator's Slack deny or posture. The host starts each server in its
own process group on a free loopback port, writes the key file once it listens
(a failed write reaps the child). It listens only when a connect to the port
succeeds and the server that accepted that connection runs as the gateway's own OS
user (`platform_compat.loopback_peer_is_this_users`, which on Linux reads the
socket's owner, since the shipped server is non-dumpable by then and its descriptors
are closed to the host); a server of another user, or one whose owner cannot be read, is logged
and the start fails like one that never listened. Every 30 s it asks the `channels` policy for the
entry's `channel_type` and stops a server whose app is now denied, starting it again
once allowed, so the deny holds on the server itself, not only in the facade. It
respawns it with back-off (1 s doubling to
60 s) when it exits; keys and the port are kept across a respawn, because a running
facade holds the URL it read once. What keeps the host's own calls to the server
(each bot's events shim, `set_posting`, the UI calls) and their key from a port that changed hands
is that each new connection their client opens is checked the same way before a
request is written on it. Any exception from one server's start or wait,
or from one bot's events poll, is logged and retried with back-off, never raised:
every server and shim runs in one `TaskGroup`, so a raise would stop them all. `stop_channel_host`, called from `_shutdown` before the MCP
broker stops, cancels the host, which stops every server
(`platform_compat.terminate_and_reap`) and removes the key files. The host also
registers that stop with `pre_exec_stops` (`channel-host`), so the in-place restart's
exec, which skips `_shutdown`, does not leave a server holding its state lock.

## Slack listening rules (`listen`)

A Slack bot entry says what gets in one of two ways. The legacy shape is
`allow_senders` and `allow_conversations`. The rules shape is RFC
`rfc-bot-owned-mcp-subscriptions.md` §5.2 under the key `listen`:
`{"v": 1, "direct_messages": "everyone" | "nobody" | [ids], "channels": "none" |
[{"channel": id | "all", "hear": "mentions" | "all_messages"}]}`. It is read only
while `channel_servers.slack_listen_rules` is on (default off, read at start), on a
Slack entry of the Bot's own app, direct or shared; over the relay it is not read
(`unsupported_filter`). The switch is read from the start snapshot
(`dev_switches_at_start.started_on`), and an entry with `SLACK_RUST_SERVER=1` runs
the Python server while rules are set (the Rust build reads sender lists only).

- **Storage that old builds read as nobody.** A rules entry also stores
  `allow_senders: []` and `allow_conversations: ["listen:<bot>"]`, an id no chat app
  has (`listening.placeholder`). A build that ignores `listen`, or this one with the
  switch off, reads an entry that hears nobody and claims no real conversation, so on
  a shared connection it neither takes nor blocks another Bot's traffic. The parser
  (`settings._with_listen`) reads an entry with `listen` beside any other list, an
  unreadable `listen` (strict: unknown keys, `expires_at` included, and any value
  outside §5.2 are refused, never read as `all`) or `listen` on another chat app as
  hearing nobody, with the reason on `BotSpec.listen_refused`. The switch is applied
  after parsing (`listen_rights.switched`), the relay strips it
  (`listen_rights.off_relay`).
- **Old entries move at read.** With the switch on, a Slack bot entry of the Bot's own
  app with no `listen` is read by the rules its lists say (`listening.from_legacy`,
  applied in `listen_rights.switched`, `BotSpec.moved`), each time it is read; nothing
  is written, so an older build, and this one with the switch off, reads the entry
  exactly as main. `*` is `direct_messages: "everyone"`, else the named people; each
  listed channel is `all_messages`; `*` with no list is one `all` entry. Any listed
  id may be a group DM (Slack gives one a `G` or a `C` id; only the event's `mpim`
  tells): the old list heard it as a channel whoever spoke, so the rules keep hearing
  it so, and it heard no group DM it did not name, so the rules hear none either
  (`ListenRules.listed_group_dms`, every id the list named, stored in `listen` as
  `listed_group_dms`; `closed_group_dm`: with the key present, empty included, a
  group DM outside it is dropped whoever writes, mention or followed thread, silently).
  The writer takes the mark from the stored rules, never from the rules it is sent:
  an id stays while that channel is named, for a replacement and a change alike,
  taking the channel off clears that id, and taking every channel off leaves an empty
  mark, so every other group DM stays closed. An entry with no list and rules written
  new hold no mark, so a group DM there follows the DM rule.
  Named people with no list stay on their lists, heard in every conversation as
  today: the rules would hear them in no channel, and nothing here yet tells the
  owner who is turned away there. An empty sender list, an id the rules refuse, a DM
  id listed on a shared connection, and an entry whose server does not read the
  rules (`listen_rights.enforces`: only the Python launcher `-m
  kirocrew_channel_slack` does; a command that starts the Rust build itself reads the
  sender lists only) stay on their lists, which say the same, and so does every Bot
  of an entry that holds more than one (written by hand): each hears on its own by its
  lists, and moving one would change what the others hear. On a
  shared connection (`ServerSpec.__post_init__` and `claim_conflict` ask
  `settings.grouped`) a bot that lists conversations reads `direct_messages:
  "nobody"`, so each bot takes the DMs and conversations it takes today and a group
  that saves today still saves. The relay keeps the lists (`off_relay`). Trust stays
  with the stored lists (`listen_rights.trusts`, `sender_admits`): a named sender's
  wherever the old lists heard them, `*`'s only in a conversation the list names, a
  group DM included (the recorded decision on `*`), never in a DM; a sender only the
  rules let in gets none. A mention Slack named no kind for, in a conversation the old
  list did not name (the list is not empty and lacks its id), is heard untrusted where
  the rules hear it. For named people beside a channel list the move is wider than
  today in one case, the owner ruling of 2027-01-01: everyone in a listed channel is
  heard, not only the named people, with no Trust, and the text reply to them needs
  no approval (`reply_admits`). Only an entry that names a Bot gives
  Trust, moved or stored, as the old lists' own index (`boot.index`): one bound to a
  session key by hand keeps every turn untrusted. A bot the kept record names is not
  counted toward the wildcard bot turn limit where that record still holds
  (`listen_rights.named_bot`), as a bot on the stored sender list is not.
- **Writing an old entry in the rules form.** `bot_channels_listen.store_listen_rules(current,
  *, server, bot, switch_on, relay, shared, rules=None)` is the one writer, for the
  owner letting in a blocked person or channel and for the rules editor. It is a
  `build` for the Bots page's `_mutate_entry` under `update_config_locked`, so the
  owner gate, the revision check (`seen`) and `refuse_shared_claims` run on it; it
  writes nothing itself. From a legacy entry it stores exactly the rules
  `from_legacy` reads now (with *shared*), `allow_senders: []` and the placeholder,
  so the Bot hears the same and an older build hears nobody; *rules* replaces them,
  or *change* makes them from those read now, so a let-in (`bot_knocks._mutate`)
  can move the entry and add one person or channel in one locked write. Someone it
  adds gets no Trust. It is pure (returns the new entry), so it runs inside that
  write. It refuses, changing nothing, with a code: `listen_off`, `not_found`,
  `several_bots`, `invalid_entry`, `unsupported_filter`, `relay`, `invalid_listen`,
  `no_senders`, `listen_not_movable`, `no_signing_key` (also for a stored record this
  gateway cannot check because it holds no persisted signing key: a write would drop
  it for good).
- **The Trust kept in the rules form** (`channel_host/listen_trust.py`). The lists'
  Trust is stored beside `listen` as `listen_trust: {"v": 1, "people": [ids],
  "dm_people": [ids], "group_dms": [ids] | "all", "channels": [ids] | "all",
  "everyone": bool, "mac": hex}` and
  read into `BotSpec.trust_carry`. It is kept, at the first write, to what the rules
  first written let in: `dm_people` are those of `people` they let DM the Bot (none
  for a shared connection's Bot that lists channels), and `channels` the old list as
  they name it (`"all"` only when they hold an `all` entry; empty for named people
  with no list), and `group_dms` the group DMs the old lists heard (`"all"` with no
  list, else the ids the list named, any of which may be one). In a DM it trusts a
  person in `dm_people` the rules let DM the Bot, and in a group DM the same only in
  `group_dms`; `*` never, except in a group DM the old list named, which is trusted as
  that channel (`ListenRules.listed_group_dms`). A record without `group_dms` (none
  shipped) gives no Trust.
  Someone let DM the Bot later, by name or by `"everyone"`,
  gets no DM Trust. In a channel it trusts, in a channel in `channels` the rules still
  name by id (`"all"`: while the rules' `all` entry covers it), `people`, or anyone
  when `everyone`. It is frozen: only `listen_trust.prune`, run by the writer against
  the new rules, changes it, and only narrower (a person in `dm_people` off the DM
  rule leaves both lists, a channel off the rules leaves `channels`), so adding one
  back gives nothing back, through any number of writes and after a move off a
  shared connection. A person only heard through a channel keeps Trust only in
  `channels`. `mac` is an HMAC under `token_signing.key` over the entry name, the
  bot, the exact rules and the record: a missing, malformed or hand-edited record
  (`dm_people` outside `people` included), or rules edited by hand, gives no Trust
  and never changes what is heard. A token-only save keeps it as stored.
- **One answer.** `channel_host/listening.py` holds the model and the evaluator.
  `hears(allowed, rules, data, followed, participant)` is deliver, knock or drop for
  one event in either shape; the legacy branch is the old sender check
  (`kirocrew_channel_kit.inbox._hears` is the same function). The Slack server asks it
  for its queue, `visible`, `stops` and reply-only grants (the Inbox's `hears` seam).
  This build treats knock as drop. `claims`, `route` and `conflict` answer which
  conversations each bot takes on a shared connection, each bot read in its own shape:
  `ServerSpec.takes`, `direct_message_bot`, `claim_conflict`, the server queue's
  takers and grouping all ask them. A legacy empty list takes the rest and DMs;
  rules take the rest with `all` and DMs with a `direct_messages` other than
  `nobody`, and `channels: "none"` claims nothing. Two bots that take the rest
  (`shared_no_list` for two legacy bots, else `shared_all`), DMs
  (`shared_direct_messages`) or one conversation (`shared_conversation`) are refused
  at save and the group is not started.
- **Places.** A one-to-one DM is its `D` id. A group DM is Slack's `mpim`
  `channel_type`, which the socket feed puts on each journaled row of every kind
  (filled from what it learned for an `app_mention`, a button, a Stop or a reaction)
  and the Inbox keeps as `channel_kind`; the server also looks up what the feed has
  learned since for a row that named none. Under rules a group DM follows the DM rule
  by speaker (mention or followed thread), `all` never reaches it, and on a shared
  connection it goes to the DM taker; rules moved from a non-empty list hear only the
  group DMs it named (`closed_group_dm`, above). A message with no kind (an `app_mention` in a
  private channel, where the app hears no `message.groups`; from Slack's docs, not
  tried on real Slack) is never opened by `all` alone: a mention there is delivered
  when the rules name that exact id, or when they would deliver it both as a channel
  and as a group DM, which a closed group DM never does (so whichever it is, nothing
  widens: an `all` Bot whose DMs take
  that person, as an old `*` with no list reads); a person's mention elsewhere knocks,
  anything else drops.
  Legacy groups keep group DMs with the rest.
- **Shared servers.** On a shared server the server's hearing answer for a rules bot
  includes the route (`_router`), so its queue page, reply-only grants and follow
  marks never see another bot's conversation.
- **Followed threads.** `kirocrew_channel_slack/follows.py`, one `follows.json` beside
  the inbox, per bot: a delivered mention or DM, or the Bot's own post, marks its
  thread; it stays followed 7 days after the last mark, judged at the event's own
  time, and is written (synced) before the inbox saves the event; the Bot's own post
  marks from the Slack `ts` of each part and of a file share. Apart from that window it
  records who wrote in each thread in a delivered message, followed or not, so a
  participant's Stop still passes after the channel left the list.
  Stop, button and title events pass where the Bot listens or from a participant.
- **Rights** (`listen_rights`). A plain message the rules delivered carries the reply
  mark (`replies_to`) with no list asked again; nothing else changes in
  `reply_grant.allows`. A stored rules entry gets no Trust and no owner label beyond
  its frozen `listen_trust`; a moved entry keeps its lists' Trust (above). The bot turn limit counts every bot
  the stored list does not name. With the switch off a legacy entry keeps today's
  answers.
- **Save carry.** `bot_channels.build_entry` keeps `listen` on a save that changes no
  sender or conversation list (a token or owner id save) and refuses one whose stored
  `listen` would read as refused. A sender or conversation edit of an entry that
  stores `listen` is refused (`listen_rules_kept`), the switch on or off, and writes
  nothing. An entry without `listen` saves as before.
- **The Bots page.** The read marks an entry that stores `listen` with `listen_rules`
  and `listen_state`: `active` (the host reads the rules), `off`, `waiting` (the
  switch saved on, the gateway not restarted), `relay` (a real Slack entry over the
  relay, where they never run) or `unreadable`. It never shows the `listen:<bot>`
  stand-in as a conversation. On such an entry the Slack page and the Profile's
  connection dialog offer no sender or channel field, only one short note for the
  state (`ListenRulesNote`, naming the one step that helps, or none over the relay,
  and linking `configuration.md#slack-listening-rules`, which says how to write them);
  a token or owner id still saves. The row says it hears nobody, and the Slack page
  offers no connection restart, unless `listen_state` is `active`.

## One connection per chat app

Slack hands each event to one of an app's open connections, never to all of
them. Two entries on the same tokens would be two connections, and each would
miss the events the other got. So the host runs the entries that hold one app's
credentials as one server (`channel_host/grouping.py::group_servers`), each time
it reads the entries: at its start and at each `boot.apply_config`.
`config.json` is not changed: an entry stays one Bot's own. A partial restart
includes the named entry, its shared server and that server's other entries.
Other servers stay untouched only while the grouping, its credential
references and the entries left unstarted for serving no bot match what the
host runs. If any changed since the last apply, the restart applies every
waiting change.

```mermaid
flowchart LR
  A["slack-momo<br/>tokens T, lists C1"] --> G{"same chat app,<br/>command and<br/>resolved env?"}
  B["slack-nana<br/>tokens T, no list"] --> G
  G -- yes --> S["one server<br/>slack-shared-&lt;digest&gt;<br/>bots: momo, nana"]
  G -- no --> O["each entry<br/>runs alone"]
  S --> M["C1 → momo"]
  S --> N["direct messages and<br/>every other channel → nana"]
```

- **Which entries.** Entries are one group when their whole start is the same:
  `channel_type`, `command`, and `env` with every `secret://` reference resolved.
  Entries that share a credential but not the rest (the same app-level token with
  another bot token, say) run alone, with a warning. An entry with no credential
  in its `env`, or whose reference does not resolve, is never grouped. An entry
  that serves no bot and holds the credentials of one that does is not started:
  it would only take a share of the app's events.
  Entries with `SLACK_RUST_SERVER=1` run alone with a warning because that server
  has no conversation filter before its queue.
- **Tokens.** The resolved values are compared as keyed digests (`blake2b` under
  a key made per process and never saved). No log line, state file, error or
  server name is made from a value or a reference name. The save route reads no
  token to compare. Before a shared child starts, the host resolves every member's
  environment again; a mismatch or unreadable reference refuses that start without
  exposing credentials. It schedules one re-read of the entries, so entries whose
  credentials differ can run separately.
- **The server.** Its name is `<channel_type>-shared-<digest of the entry names>`;
  its key files, cursors and state directory are under that name, and a Bot's
  facade connects to it. A hand-written `connect --server <entry>` does not reach
  an entry inside a shared server; use the shared server's name (tracked in issue #56833).
  Each bot keeps its own keys, cursor, `allow_senders`
  and `owner_id`: a sender is trusted for a bot only when that bot's own list
  names it, wherever the message was sent. The row's `server` on the Bots page
  is this name, so a restart of the connection restarts it for every Bot on it.
- **Who takes a conversation** (`ServerSpec.takes`, asked by the delivery and
  Stop gates). A shared server queues a message only when the Bot that takes its
  conversation allows its sender. Reply-only grants still follow sender lists.
  A bot that lists conversations takes exactly those. The one bot
  with no list takes every conversation no bot lists, one-to-one direct
  messages included. A direct message that no bot takes is dropped with one log
  line; an explicitly listed direct message reaches its bot without a drop log.
  A server of one entry is unchanged: the bot's own
  list, and a direct message always passes. The exception is one entry of two or
  more bots one of which listening rules read (`ServerSpec.routes`): it routes as a
  shared server (`CHANNEL_CONVERSATIONS` included) and keeps its own name, and a
  clash between its bots is refused below, its row naming each Bot's mate
  (`others`). One entry whose bots all use sender lists keeps each bot's own list,
  so two of them may both hear one conversation, as before these rules.
- **Refused.** Two bots that list the same conversation, or two with no list,
  would both take one conversation; under listening rules, also two that take what
  nobody names or two that take direct messages. The group is not started, the log
  says which bots, and each Bot's card says why and names the other Bot (`refused`:
  `shared_conversation`, `shared_no_list`, `shared_all` or `shared_direct_messages`).
  The save route refuses the same cases with those codes
  when the entry is in a group the host already runs and its tokens are unchanged;
  the host's own check is the one that holds, since a hand edit skips the route.
  A bot that lists the same conversation more than once does not clash with itself.
- **Starting from now.** An entry that joins or leaves a group does not read the
  state of the server it ran under before: `grouping.clear_stale` removes the
  inbox, journal, keys, cursors and queue of an entry of a group and of a group no
  entries form now, keeping `server.log`. A stale server that still runs is only
  named under `channel-host/stale/`, and removed by the next read that finds it
  stopped, so it cannot write its marks back as it stops. A group whose entries
  change gets a new name, so every bot of it starts from now. Configured membership,
  not permission to run, determines stale state, so a policy denial keeps an unchanged
  group's state. Refused groups do not retire their entries' standalone state.
  A read with an unresolved reference skips the orphan-group sweep, but still
  retires confirmed group members' state and removes already marked state once
  its server has stopped. The orphan sweep also waits on a refused group, a dropped
  entry or Bot row, an unresolved grant, or same-token entries that cannot run as one.
  Existing marks are also processed on relay and partial-config starts, with the
  cursor removed before the inbox.
- **Not over the relay.** While the built-in Slack runs over the Kiro relay
  (`slack.transport: relay`), no entries are grouped.
- **Reply-only mode** (`SLACK_REPLY_ONLY=1`) grants a reply by sender, not by
  conversation, so a bot may answer in a conversation another bot of the server
  takes. Two connections on one app allow the same.

## The Bots page

While the preview is on, a Bot's Profile card has a Channels group
(`website/src/pages/members/BotChannelsSection.tsx`); while it is off the group is
one row that names the preview and leads to Feature Previews, and a build that
locks Feature Previews shows nothing. It adds, edits and removes
one connection per chat app per Bot, through the one writer for those entries:

| Route | Who | Does |
|---|---|---|
| `GET /api/members/{slug}/channels?member=<name>` | owner | the Bot's connections, whether the preview is on, and `proves_live` (whether the host can prove a message live) |
| `PUT /api/members/{slug}/channels/{kind}` | owner, from the gateway's own machine | add (`create: true`) or edit one |
| `DELETE /api/members/{slug}/channels/{kind}?member=<name>` | owner, from the gateway's own machine | remove one (its tokens stay in the vault) |
| `GET /api/members/{slug}/channels/slack/joined?member=<name>` | the owner gate, as the first row: the owner or an admitted Shared Crew teammate; no app token | the public Slack channels the Bot's own Slack connection is in, with names |

The channel list (`handlers/bot_channel_list.py`) is asked of the Bot's own Slack
entry, found from the saved entries (the one the Bots page wrote, else a hand-written
one); the request never names a server. It answers `host_not_running` while no host
runs, `denied` for an entry the policy denied at the host's last read, and
`restart_needed` for an entry the host does not run as saved (the running server may
still be signed in to the old workspace). It then asks the `channels` policy for Slack
at that moment, as the host's start gate asks it (host surface, fail closed) but with
no transport-start row (`denied` on a no), and calls that entry's server's `list_joined_channels` through
the running host's UI key (`boot.ui_call`, set and cleared where `_listens` is), since
the server, not the gateway, holds the Slack token. Each answer given once the gate
and the Bot check passed writes one SEL row (`members.channels.slack_joined`: the Bot
and its server, the outcome, the reason), never a channel; the gate audits its own
refusals. The tool (`kirocrew_channel_slack/channel_list.py`) pages
`users.conversations` for `public_channel` only (the app has `channels:read`, not
`groups:read`), 200 a page and at most 50 pages, with no 429 retry. The whole read has
one 25 s limit, inside `ui_call`'s 30 s: a page (4 s, one connection retry) starts only
while its slowest run still leaves 5 s for the policy check. On real Slack each channel
is then asked of the policy's `allowed_channel_ids` (`PostureGate.conversation_answer`,
the kit gate's yes, no or no answer; `permits` stays "the answer is yes"): a refused
channel is left out, and no answer fails the read as `server_error`. It answers
`{"channels": [{"id", "name"}], "complete", "private_listed": false}`, sorted by name;
`complete` is false when the read stopped with more to read (the page cap, or the limit
before every page or every check), and then holds only channels already checked. A
failure is a reason code, never Slack's text or an empty list: a read that found out
nothing before the limit is `timed_out`, and a row with no id fails it. The codes are
`no_slack_connection` (404); `host_not_running`, `denied`, `restart_needed`,
`server_stopped` (not ready, or no answer from it: its process died and the host has
not restarted it yet), `relay_mode` (409); `missing_permission`, `signed_out`, `rate_limited`,
`slack_error`, `slack_unreachable`, `timed_out`, `server_error` (502).
Over the Kiro relay the answer is `relay_mode` and Slack is not asked: the relay
refuses the channel list (`RELAY_METHODS`), since its app is shared by many Crews and
the list would name their channels too.

`handlers/bot_channels.py` serves them; `kiro_crew/bot_channels.py` is the catalog
(`CHANNEL_TYPES`, one row per chat app the package ships a server for, Slack today)
and builds the entry, which the host's own `parse_server` must accept. For Bot
`momo` on Slack the entry is `slack-momo`: `command` is the gateway's Python with
`-P -m kirocrew_channel_slack`, `env` holds `CHANNEL_REAL=1`, `PYTHONPATH` set to
the folder holding that package (found with `importlib.util.find_spec`, never
imported, so a gateway run from a source checkout starts it too) and
`secret://channel-slack-momo-bot_token-<rev>` / `app_token-<rev>` references (the
server reads the bot's own user id from `auth.test`, so the page does not ask for
it), and `bots.momo` is `{"bot": "momo", "allow_senders": [...]}`, plus
`"allow_conversations": [...]` when the dialog's channels field holds ids (an
empty field writes no key: every conversation; a save that leaves the field out
of its body keeps the stored list), and `"owner_id": "U..."` when the dialog's
**Owner's Slack ID** field holds one (a `U` or `W` member id; an empty field
writes no key; a save that leaves it out keeps the stored one). The dialog
offers the saved `KIROCREW_OWNER_ID`, when it is a member id (the read's
`saved_owner_id`), behind a **Use <id>** button and never fills it in unasked: it is
a member id of the built-in Slack's workspace, which may not be the app's. The id is not added to `allow_senders`: the hint asks the owner to list it there
too, so what the Bot hears stays the sender list as typed. No Slack message, agent tool or Bot writes it:
this route is its one writer, owner only and from the gateway's own machine. Each save stores
the tokens it was given under its own `<rev>` before the entry is written, and the
entry is built under the config lock, keeping the reference of a token left out.
A save the config write refuses (a second tab's create, a hand-written entry)
drops its own names, which nothing else references, and leaves every stored token
as it was. A written edit or a remove deletes no token: the one it replaces stays
in the vault, listed under Settings > Secrets for the owner to delete from the gateway's own machine (a remote session may not write or delete a `channel-` name), because a
running host's servers resolve the references they started with on every respawn
and a hand-written entry may reference the same name (in any `secret://` form). The
remove confirmation says so. With `slack.transport: relay` a Slack save takes no
token (`parse_request` and `build_entry` with `relay=True`; the handler reads the
transport once per save, so the vault loop stores only the tokens typed, none at
all is fine) and must list a channel id that is not a direct message's (`D…`): over
the relay an empty list claims nothing and a DM is never carried, so a save without
one is refused `400 relay_needs_channel` (an edit that keeps the stored list is
checked against that list), and the dialog hides the token fields, names that rule
under the channels field and keeps Save off until an id qualifies. The read's
`slack_transport` (`relay` or `socket`) tells the dialog which form to show. An entry
saved that way holds no token reference; if the transport goes back to `socket` the
host does not start it (see [Over the Kiro relay](#over-the-kiro-relay)), its row reads
that it needs a bot and an app token, and a save then needs both again.
A read returns only `has_bot_token` /
`has_app_token`, never a value, and a Bot's `allow_conversations` only when the
host takes that grant: a list the host rejects reads as empty. The entry carries `managed_by: "bots_page"` and `updated_at`; one
without that mark is hand-written, listed read-only, and never edited or removed
from the page. A write from anywhere but the gateway's own machine is refused
(`403 local_only`), as every channel settings save is.

**The Channels tab** (`dashboard.feature_previews.bot_channels_tab`, default off).
While it is on, the card has a Channels tab between Goals and Profile
(`website/src/pages/members/BotChannelsTab.tsx`, its pages in
`BotChannelPages.tsx`) and the Profile tab has no Channels group, so a connection is
never editable in two places; off, the card is as above. The tab lists the same
connections the read returns, one row each, then one Connect row per chat app the
Bot does not have yet, also when it has none. A row pushes the connection's page
over the card: its status row (the door to **Connection settings**: tokens, the
Slack owner id, the connection's restart and its removal), one list of the people it
hears (the entry's one `allow_senders`, which covers direct messages and channels
alike, with each Slack sender's name and role as the read gives them) and, on Slack,
its channels: **Chosen channels** with the listed ids, or **All channels** (an empty
list). Only what the entry does today is drawn. Each edit sends only what it changes:
`add_senders` / `remove_senders`, and `add_conversations` / `remove_conversations`,
which `build_entry` applies under the config lock to the list as it is then, so
nothing else in the entry moves. Taking out the last channel is refused
`400 last_conversation` (an empty list is every channel, so it would widen the
Bot), and the page offers no remove on it; **All channels** asks first and saves
`allow_conversations: []`. While the preview is on, `parse_request` and
`build_entry` take `senders_optional=True`: a save may list nobody, for Slack too,
and such a connection hears nobody, a one-to-one direct message included, since
the inbox drops every sender no Bot lists (`dropped_sender`). The Connect page asks
only for the tokens (and over the relay one channel id) and saves
`allow_senders: []`, so a new connection hears nobody until a person is added on
its page. Off, a Slack save with no sender is still refused
`400 missing_allow_senders`. Tests: `test/test_bot_channels_tab.py`,
`website/src/pages/members/BotChannelsTab.test.tsx`.

While a host runs, a save or a remove is applied at once (`boot.apply_config`). A
change saved any other way (a hand edit, an agent's settings change) is applied the
same way by the gateway's config applier (`boot.apply_saved_servers`), on a task of
its own so a slow server start never holds the config watcher; a second apply of a
save the page already applied finds every entry running and touches nothing. That
task failing (the config cannot be read, a start raises) has the watcher deliver the
same paths again on its next tick (`live.redeliver`, under the subscription name
the gateway registers the applier with and hands its callback,
`channel_boot._CHANNEL_SERVERS_SUBSCRIPTION`), since the document is the one it
adopted and diffs empty. With
Slack over the relay a running host applies nothing live, so a changed entry still
waits for a restart there: the log says so, the Bots page says so (`live` false),
and `kirocrew config set channel_servers.servers…` prints a line naming the gateway
restart (`live_apply.servers_wait_for_a_restart`, read by
`cli_config_restart_hint.waits_over_relay`). A `setting.change` card cannot target
the key, which is not in the card's editable set. In each apply
the config is read again, the tables each message is judged by (the sender and
conversation lists, `CHANNEL_REAL`, the policy member) and the grants a Bot chat
mounts are rebuilt in one step, and only each server whose spec changed is
replaced (`ChannelHost.apply_server`): a new entry's server starts, a changed one
restarts in place on the same port (`ServerProcess.replace`), a removed one
stops. A bot keeps its keys only while its name goes to the same Bot and session;
the key files go until the new start listens, so a server that did not come back
never reads as connected. A server the policy denies now is not started. One the host already
runs takes its saved entry all the same, so its sender list is never older than
the save; its own loop keeps the child stopped and starts it on that entry when
the policy lets it. A shim is replaced only between pages (`EventsShim.taking`,
waited for at most `TAKING_WAIT_SECS`), so a message a turn already took has its
cursor saved first. The tables change only once every changed server's shims have
ended (`ChannelHost.stop_shims`), so no message is judged by one entry and delivered
under another. A message also reads the bot's entry again after its last policy
wait, so one waiting there when a save lands is judged by the saved entry, and one
whose entry was removed or now names another chat is held. A start whose settings
were replaced while it ran does not count as the new start failing, and leaves no
key file. The policy's yes belongs to the spec it was asked for: a server replaced
while the policy was asked, or while a start read its settings, is asked again
before anything is spawned, so a channel type the policy denies starts no child. A
replaced server's child is stopped the bounded way (`_reap`: SIGTERM,
`STOP_GRACE_SECS`, then SIGKILL), so one that will not stop cannot hold the restart. A denied server is not waited for. A restart keeps the order the host
runs its servers in, so a Bot's first grant of a kind keeps its tool alias. While
Slack runs over the relay (`slack.transport: relay`) nothing is applied live and
`live` is false: the relay reads its channel claims once, so a save waits for a
gateway restart, as before. A Bot chat is reloaded once its servers listen,
when its grants changed or a server of its was given another command or
environment (a new token can change its tools); one owed a reload for a server
still down gets it when that server comes back by itself, once no turn, sub-agent
or background job holds the chat, or at the next apply. The read's `live` says a
host runs. Its `proves_live` comes from
`proof_channel.proves_live()` (the same answer that gives a server its channel at each
start: yes on Linux, macOS and Windows). The WeCom
Trust notes in the dialog, beside **Add**, in the Channels tab's Add person dialog and
on the Permissions page appear only when
it is true and the connection is valid, not denied, held or refused, and has neither a
changed Bot ID nor rejected credentials. A `preview_off` hold counts as waiting for a
restart once the current WeCom preview and MCP events are on. The dialog, Add
person and **Add** notes also require that preview now; the Permissions note does not, since a running
connection keeps running until a restart. The dialog judges the latest row with the
same `entry` (or the row it opened with if none matches) as a save of what is typed
would leave it: a typed Bot ID or Secret answers rejected credentials, a typed Bot ID
also a changed or already used one. Its form edits still use the row it opened with.
The Permissions page leaves out a connection whose row says `real: false` (no
`CHANNEL_REAL=1`), since its messages always ask. A new connection
still shows the dialog note. Waiting for a restart does
not hide the notes. A missing `proves_live` hides every WeCom note. Any Slack
connection shows the Permissions page's Slack note. Each non-refused connection
then has its own Restart button, `POST
/api/members/{slug}/channels/restart` with `{member, server}`, gated as a save is.
The route identifies the row by `server`, then follows its stable `entry` name
through the apply and its result. Entries sharing that connection restart together.
Unrelated servers keep what they run, a waiting change included, only while the
grouping and its credential references match what the host runs. If either changed
since the last apply, the restart applies every waiting change as well.
A server that does not listen afterwards answers `502 not_listening`, one the
policy denies `409 denied`, and a refused row answers `409` with its `refused` code. With no
host running (the switch was off at the gateway's start), a change waits for a
gateway restart.

Each row says `restart_needed` while the host has no key file for that Bot, or
while the entry differs from the one the host last read: the host keeps
`settings.entry_fingerprint` of each entry it read at start or at the last
`apply_config` (`boot.config_applied`). A server's respawn rewrites its key file
but runs that entry, and an entry edited by hand since is not in it, so neither
the key file's age nor a clock is the test. An entry the `channels` policy denied
at that read (`boot.config_denied`) reads `denied` instead, never `restart_needed`,
and its row says the organization's policy turned it off. An entry the host runs with
others as one server (`boot.config_shared`; One connection per chat app) reads that
server's name as `server` and looks for its key file there, with `shared_with`
(the other Bots on it) and `direct_messages` (the Bot that takes them, empty for
none): the row says "Connected, shared with ..." and, when no Bot takes direct
messages, says so. One the host did not start reads `refused`, `refused_bot` and
`refused_conversation`, never `restart_needed`: the row names the other Bot and
the channel, and a save, not a restart, clears it. A running row reads
`unreachable` from its server's `status.json` (the WeCom server's, and Slack's on
Socket Mode, one file for every Bot on a shared server) and says the chat app
cannot be reached, by name (`CHANNEL_FORMS[kind].unreachable`). A row written since the host
read it carries none of these. While a row needs a
restart and no host runs, the group asks again every 15 s, since nothing announces
a key file, and shows the About tab's two-step Restart button (`POST /api/restart`)
under the group.

A Slack row also carries `senders`, one `{id, name, role, status}` per listed id
(`dashboard/slack_shared_access.py::bot_sender_views`, beside the one other reader of
the people record outside `slack/`), from the same reads a Bot turn makes
(`deliver._role_block`): `status` is `owner` (the built-in Slack's owner id),
`applied` (on Share Slack access: the people record's role), `not_shared` (not on
that list: a guest), `sharing_off` (on the list, but its switch is off: a guest) or
`builtin_off` (the built-in Slack is not connected and the entry names no owner
id, so no record is read: a guest). An entry's own `owner_id` reads as `owner` too. `name` is the one the owner gave in the
people record, shown over the id whatever the status. The dialog lists them under
"Who it listens to", folded by default behind a "Saved senders" header with the count, each row
the same three columns (name or "No name", id, role or reason), with a link that opens Share Slack access in a new tab, so the
dialog's unsaved edits stay. The field takes member ids
or Slack profile links (`pages/settings/slackMemberInput.ts`, shared with Share
Slack access); a link is saved as the id in it. It also takes `*`, saved only
beside at least one channel that is no one-to-one direct message (checked on the
list a save sends or keeps; refused `everyone_needs_channel`), and listed in no
`senders` row. A hint under the field names the outcome: on Trust a listed Slack
bot runs tools without asking, like a listed person, and `*` lets every person
and bot in the listed channels and group direct messages do the same, never in a
one-to-one direct message. A third hint names the one difference in treatment:
under `*`, a bot not listed by id gets only a few turns in a row in one thread.
shortcut: the Bot app's own workspace is not known to the dashboard, so a sender
of a Bot app in another workspace reads `applied` though its turn gets `guest`;
the dialog says roles need the built-in Slack's workspace. A save the config floor
refuses (`ConfigWriteRefused`, such as a change outside Kiro Crew awaiting
review) answers 409 with its code and drops this save's tokens. The edit dialog's
footer holds Remove and Save; the dialog's own close button cancels.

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
the alias, so the Bot's tools read `slack/...`. The spec's own choices hold, since
it may be an agent of the owner's own: a server of the same name wins, and a spec
that grants no tool (no `tools`, or an empty list; `"*"` grants all), or whose
`excludedTools` or `permissions` deny rules reach the alias or any tool of it
(`agent_sdk.spec_narrows_server_tools`), or that selects single `@<alias>/<tool>`
entries (not every harness holds a facade to single tools), does not get that
grant. The home facade follows the same rule, and is not added over a server the
spec declares under its name.
The facade is kept out of the app servers that module records and reconciles,
since a grant changes only at a restart, so an app change never reads it as
taken away. It is mounted from the running host's start-time grants
(`boot.host_grants`, built by `grant_facades` from the servers the host runs),
matched by the Bot's exact name: a grant saved since or denied by the policy has
no server to answer it, and one removed since still delivers until the restart,
so a Bot's tools and its inbound messages change together. A chat mounts it once, when
its agent starts, so a Bot's thread is not started ahead of its first message before
every server granted to the Bot listens (`boot.granted_servers_listen`; crew-mode.md,
"Its session is back before the first message"). It is mounted whatever
agent the Bot's chat runs on: on the shared conductor after its app servers
(`bot_chat_spec`), on any other agent but the worker's with no app servers, which
stay the conductor's (`granted_chat_spec`, from the KAS projection and
`session_mcp_crewmate._crewmate_conductor_spec`). Only harnesses that carry a
per-session spec (`ACP_BACKENDS_MATE_WORKER_KIT`) mount it. On any other one the
Bot would hear the grant and have no tool to answer with, so the Bots page says so (with a
connection too) and offers no Connect for that Bot, and refuses a new connection with
`harness_without_channel_tools` (409, naming the harness; an existing one stays
editable and removable), and the read names it as `no_tools_harness`
(`bot_grant.chat_harness_without_tools`, the backend a cold start of the Bot's own
chat selects).

A Bot that holds a Slack grant (alias `slack` in `boot.host_grants`) and chats on
a harness that mounts it gets `bot_grant.SLACK_BRIEF` in its desk identity (`context_assembly/member.py`,
`slack_chat_brief`): text written outside a tool call reaches no one on Slack, so
it answers a `[Channel message, ...]` line with `reply_in_thread` in that line's
thread, and may end the turn without posting. The brief is session-level because
the Slack server's MCP `instructions` reach the model only on harnesses that read
them (pi, for one, appends only `mcp_instructions.BY_SERVER`, which has no
facade), and the shared `deliver.event_text` line carries no reply hint, since
bot messaging answers the same line with `send_message`. Nothing posts chat text
to Slack on the Bot's behalf.

## Feature preview prerequisites

`mcp_events` is the base: it runs the auto events shim above and knows no chat
app. Each native MCP integration (`slack_v2`, `wecom_v2`; `bot_messaging` in #54437) declares
it as a prerequisite in `config/sections_dashboard.py::FEATURE_PREVIEW_REQUIRES`,
mirrored by `PREVIEW_REQUIRES` in `website/src/utils/previewFlags.ts` and pinned
equal by `test/test_feature_previews_config.py`. Either dependent works alone with
the base on.

- **Nothing is turned on or off for the person.** The base is a plain switch they
  turn on. A dependent whose prerequisite is off keeps its stored value but is off:
  `edition_locks.preview_on` answers False for it (every reader, boot and
  `/api/status` alike), and `preview_missing` names what it lacks.
- **Renamed key.** `slack_v2` was `channel_servers`: a config that saved the old
  name reads as `slack_v2` (`LEGACY_FEATURE_PREVIEW_ALIASES`, read by
  `loader_builders._feature_previews`), so the person's switch survives the rename
  and shows as saved on but off until `mcp_events` is on.
- **Boot.** `edition_locks.preview_gate` is `preview_on` plus one INFO line when a
  dependent is saved on but held off by a prerequisite
  (`feature preview slack_v2 is on but needs mcp_events; not started`).
- **Settings.** The dependent's switch is disabled while the base is off, with a
  line under it, one catalog string with the link inside (`<go>…</go>`): "Needs MCP
  events. Turn that on first.", or "Saved on, but off until MCP events is on." when
  it is saved on, then "Go to MCP events". The link is
  `<GoLink kind="setting" id="developer.mcp-events">`, so the guide's spotlight
  takes the person to the base row. The base row says nothing about its
  dependents; like Slack v2's row it shows the restart pill and a restart button
  while its saved value differs from `mcp_events_at_start` on `/api/status`
  (`auto_boot.preview_at_start`), since both are read only at gateway start.
  The Bot messaging row does the same against `bot_messaging_at_start` (the
  switch as this gateway read it at start, `bot_messaging_boot.started_with_preview`),
  so a reload after an unapplied flip still shows the restart pill.
  The page's last group, "Chats that act on their own" (`DevSwitchesSection.tsx`),
  is five config switches, not previews, named for what the person gets: "Let tools
  on this computer message a chat on their own" (`mcp_gateway.event_subscriptions.enabled`),
  "Tell a chat when a file or page it follows changes"
  (`mcp_gateway.resource_subscriptions.enabled`), "File and page updates wait safely
  for a busy chat" (`mcp_gateway.resource_subscriptions.event_service`, which needs the
  switch above) and "Messages from other programs wait safely for a busy chat"
  (`channel_servers.webhook_inbox`), then "Keep a chat's loops running through a restart"
  (`channel_servers.loops_on_schedule`, `monitor-architecture.md`: new plain loops on the
  quiet-time schedule), named as the Loop popover names them (Start loop). Its line says what
  off does: a restart can pause a new loop until the person presses Resume loop; the guide adds that loops that already switched keep running. The guide says what a
  loop is (the chat waking itself when quiet), that running ones switch at the next restart
  and that only plain loops switch (not PR,
  gated, judged, work-ledger, patrol or channel loops);
  the config description adds that a wake has the rights of the turn that set it. It is the
  owner's (`OwnerOnly`, the `config.security` owner rule): a teammate reads it held with
  an owner-only notice that names the loops switch below it. A change card for it asks for the widening acknowledgement either
  way (`_EITHER_WAY_WIDENS_SETTINGS`): on keeps loops waking through restarts, off
  gives new ones the old engine's rights. No name says "restart", and rows 3 and 4 differ in their first words. While a
  switch shows a tag, the group says once "A tag on a switch says how it changes at the
  next restart. Restart in Settings › About.", the last two words a link to About, whose restart re-executes the
  gateway in place, one started from a terminal included; a changed row's tag says
  "turns on at restart" or "turns off at restart", by the value it will run with.
  Under its name each row has one line, the one consequence to know before a click: rows 1
  and 2, "The chat then acts on it with no one watching."; rows 3 and 4, that off, a restart
  loses the updates or messages that wait for a busy chat (they wait in memory either way).
  No row has an info icon. The dashboard guide (`dashboard.md`, Developer) says what each row
  gives and what stops when it is off: row 1, no tool can message a chat, and what chats asked
  for is kept for when it is back on (the Event service's
  rows and cursors stay on disk); row 2, no new follow, and the follows chats have stop
  (stored subscriptions are not resumed).
  A row something holds back drops that line and says why under the row, outside the
  part that fades with the locked switch, at full `text-muted` (the page's "Needs MCP
  events" pattern), with the switch `aria-describedby` that reason, starting with it: on the third
  row while the second is off, "Needs the switch above: it works only while that switch
  is on.", or, saved on, "Off for now: saved on, but it works only while the switch
  above is on."; on the first and third rows, while the running gateway has no usable
  chat inbox (`dev_switches_wake_inbox` on `/api/status`, from the boot config through
  `scheduling.default_store.events_inbox`), "Setup needed: it cannot work until a
  one-time setup is done. Show me how", linking the configuration docs' "Chat inbox for
  events" command, which names the inbox the local schedules already use
  (`schedule-wakes.db`, account `crew`); while the status read is pending or failed those
  two rows take no "on" and show no setup line. The webhook messages row
  (`channel_servers.webhook_wake_inbox`) is drawn nested under the webhook inbox row as a
  choice under it: held while that one is off ("Needs “Messages from other programs wait
  safely for a busy chat” on", or saved on, "Saved on, but off until … is on"), the waiting-
  updates row's pattern, and showing only that first missing step. It reads its own status,
  `dev_switches_local_wake_inbox` (`webhook_wake_inbox_boot.local_inbox`, the test its start
  makes: a chat inbox on this computer, the lazy default included, schedules on), and shows
  the same setup line, once, while it is false (or, while an inbox runs on another
  computer, "Not with this chat inbox: it works only with one on this computer."); or, on an LTS build, which starts no chat
  inbox, no webhook inbox and no quiet-time schedule, "Not in this edition: this edition
  does not run it." on the four rows that need one (1, 3, 4 and 5). An LTS row is drawn locked like the dependent row; saved
  on, it says "Not in this edition: this edition does not run it. It is still saved on;
  Turn off clears that saved value." and has its own Turn off button, named "Turn off
  “<switch>”" for a screen reader (a saved "on" still changes what the gateway admits, such
  as refusing `steer`). A row held by setup can only be turned off; until the
  edition is known the four take no "on". Each writes its own key through
  `PATCH /api/config/kirocrew` (curated `resettable` bool rules, so `unset` still
  restores the default) and shows the restart pill alone while its saved value
  differs from `dev_switches_at_start` on `/api/status`: the values the orchestrator's
  boot config held, for the switches that wait for a gateway restart only
  (`config.schema.requires_restart`: the webhook inbox; `dashboard/dev_switches_at_start.py`).
  The three `mcp_gateway` switches apply on the running gateway, so they never take a
  tag. A failed status or config read says so with a Retry and shows nothing it
  would have to take from the answer before it. A refusal reads the stored value
  back and says whether the switch is still on or off; a save whose answer was lost
  reads the config again: a saved value clears the notice, an unsaved one says the
  switch is still on or off, and only a failed read says it could not be confirmed,
  with a Retry that reads again and closes the notice once that read lands.
  While the server starts the routes answer 503 "bot messaging is starting";
  once it listens an unknown conversation, message or Bot answers 404
  `not_found` (the host's MCP client drops the SDK's `Error executing tool
  <name>: ` lead from a tool error, so the route reads the tool's own "no ..."
  text). A gateway that never started it says a restart applies it
  (`bot_messaging.not_running_message`).

## Settings

The on/off switch is the Feature Preview above (default off).
`channel_servers.slack_listen_rules` (off, restart) turns on the Slack listening
rules above. Inside it, `channel_servers.join_waiting_messages` (off) and
`channel_servers.join_waiting_max_messages` (5, 1 to 50) join waiting Slack messages
into one turn (Shim, above); both are read live. The config section keeps the name
`channel_servers`: it predates the preview's rename to `slack_v2`, and live configs
already carry it.
`channel_servers.servers`, `auto_event_subscriptions`, `auto_event_sessions` and
`inboxes` take effect while the gateway runs: the gateway's config applier
(`channel_host/live_apply.py`, subscribed by `_register_config_appliers`) hands each
saved change to what runs, and defers one saved before the boot started them
(`_channel_servers_started`, set right after the inboxes start) or while the section
reads discarded, so the watcher retries it then. `wakes` and `webhook_inbox` stay
`restart=True`: the webhook inbox's promise is per gateway life (a message kept under it
is settled by the settler that answered it, and the stop, rewind and drop paths read the
inbox the process started with), so turning it on or off live would need a hand-over of
the waiting rows. An entry is `{command, env, account, bots, channel_type}`; `command[0]`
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
loop, boot wiring, delivery lookups), `test/test_channel_host_trust_delivery.py` (a
message delivered under Trust or YOLO, its tool call at the approval card),
`test/test_channel_host_owner_turn.py` (whose turn a message starts: a listed
sender's live message under Trust and YOLO, one not proven live, a sender heard
only through `*`, a person or another bot, the bot turn limit, the look-alikes,
the owner's label, the Slack line a card the turn waits on gets and the gates it asks),
`test/test_channel_host_join_waiting.py` (waiting messages joined into one turn: the
sender, thread and mark cuts, the count setting and the size bounds, the frames the
shim gathers, a refused turn, a Stop), `test/test_channel_host_card_notice.py` (that line: once per card, only while its
turn runs and for its own session, the title redacted and cut, the cap, a host-exec
grant card, a question, a `request_approval` card that tells nothing),
`test/test_bot_channels.py` (the Bots page
catalog, the grant and the routes),
`test/test_channel_listen_rules.py` (the listening rules: parse, the evaluator, how
an entry is read with the switch on and off, shared routing and conflicts, rights,
the save carry, the host env), `test/channel_slack/test_channel_slack_listen.py` (the
real Slack server on the fake: DMs, channels, group DMs, followed threads across a
restart, Stop, switch off),
`test/test_channel_host_shared_connection.py` (two Bots on one Slack app: each
gets its own channel's messages, who takes a direct message, whose sender list
decides trust, starting from now), `test/test_channel_host_grouping.py` (which
entries form one server, the refusals, no token in a log, the stale state, what
the Bots page reads) and `test/test_channel_host_auto_events.py` (the
auto events shim: both detections, the decision table, the spec shim's cursor, the
supervisor), `test/test_config_live_channel_servers.py` (the four settings applied while
the gateway runs, deferred before the boot starts them); `test/channel_slack/` for the Slack server
(`test_channel_slack_reconnect.py` also the minute without a hello and the
`status.json` it writes; `test_channel_slack_launcher.py` the delete before the Rust
build), and the crate's own `cargo test` for its Rust build. `test/channel_wecom/test_channel_wecom_states.py`
runs the WeCom server's state table end to end through the host: the real server
against `test/channel_wecom/fake_wecom.py`, a loopback WeCom, its events handed to
the host's own delivery gate (a DM and its turn's grants, a refused send, a group,
a stranger, `*`, the policy, a refused Secret, a reconnect, files in, in order,
too large, dead, expired and out, a takeover);
`test/channel_wecom/test_channel_wecom_store.py` the store;
`test/test_channel_host_app_previews.py` each app's preview, the built-in or
another Bot on the same AI bot, what the Bots page reads and the proxy. Kiro bot messaging: `test/channel_bot_messaging/`
(the store and feed, and the server over real HTTP: two bots and a person, a
removed bot refused, `set_posting`, a second process on one store),
`test/test_channel_host_bot_messaging.py` (the previews, routing and queues, the channel
session's tools and prompt, a never-opened Bot, the routes),
`test/test_channel_host_bot_messaging_delivery.py` (the line a Bot reads, the owner
lead, a membership change),
`test/test_channel_host_bot_messaging_home.py` (a home channel's sender, trust and
steer, its route, the Bot chat's tools),
`test/test_channel_host_bot_messaging_home_routes.py` (who reaches a home channel's
routes and as whom, threads, a prefix-only channel) and
`test/test_channel_host_bot_messaging_gateway.py`, which starts the real server from
boot with no config entry. The `scripts/channel_slack/e2e_*.py`
runs start real processes and are not pytest tests.
