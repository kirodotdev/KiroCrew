# Bot subscription parity: what must hold before a Bot owns what it listens to

A Bot can be the target of an MCP event subscription. A row made from the Bot's own thread
is owned by the Bot's `bot_id`; a row made before that, and every chat's row, is owned by
the session that subscribed. This spec states how messages and events reach a Bot, who may
control each path, and the test that pins each fact. A change that moves ownership to the Bot, or moves Slack onto
the same path, keeps every row here or changes the row and its test in the same commit.

The mechanisms are owned elsewhere: [channel-host.md](channel-host.md) for the channel
servers, the shims and the Bot handler, and
[rfc-mcp-events.md](../../request-for-change/rfc-mcp-events.md) for the event protocol.

## Verdict

- **The address and the owner outlive the session.** `bot:<slug>` survives a new chat, a
  restart and a rename, and so does the `bot_id` that owns a row sent to it: the same
  Bot lists and cancels it under any of its session keys. A row made before owners still
  needs the session key that subscribed.
- **Slack v2 has a pinned baseline.** Its order (store, then acknowledge), its routing and
  its trust rules each name a test below. What only a live workspace can show is listed at
  the end.
- **One source needs one reader.** Nothing removes a repeat across two readers, because
  each reader has its own event ids and its own cursor.

## Who owns a subscription

`McpSource` in `events/mcp_source.py` holds the rows. `row_id_of` builds a row's id from the
maker, the address, the server, the event and the arguments. The maker of a row made from a
Bot's own thread is the Bot's `bot_id` (`events/bot_rows.py`), alone: `agents.<name>.bot_id`,
`bot_` and a UUID v4 as 32 hex characters (#55167, any other form reads as unknown), which every
create writes into the new entry, an adopt included
(`persist_member_config`). It holds no slug, no `member_id` and no person, so it stays the
same through a rename or a change of who owns the Bot, and nothing reuses one. A Bot made
before `bot_id` gets one at the next gateway start (`bot_id.give_each_bot_one`, a start pass
after the Bots move onto their own files, in `start_around_tabs`), or at its first subscribe
if that comes first; both go through one writer (`bot_id._write_missing`), which writes only
while the entry has none (or the empty one a whole-record save writes). The start makes one
write for every Bot missing one and none when no Bot is; a write that fails is logged once
per Bot and tried again at the next start or subscribe. Neither writes while a live row at
the Bot's address has an owner: then its `bot_id` was lost, and a new one would end those
rows, so the Bot is left as it is (logged once) and its subscribe is refused until it is put
back. An id that exists but reads as unknown, or that another entry holds too, is never
written over. The start's write changes only `agents.<name>.bot_id`, which no applier
reads and no field of which takes a restart, so what a Bot answers is the same as with an
id its first subscribe wrote. An update of the Bot keeps the stored
`bot_id`, even one written from an older read. The row carries it as `source.owner`; its
address `bot:<slug>` names the Bot whose `bot_id` it must match, so a Bot that is still there
with a `bot_id` that cannot be read is told apart from one that is gone. `made_by` is the
session that made it, which it polls through and is checked as (P3 moves both to the Bot).
Any other row has no owner and is its session's.

This `bot_id` is the Crew config field. It is not Slack's or WeCom's bot id, nor the Bot name
the Crew API's `{bot_id}` path segment carries.

| Case | What happens | Kind |
| --- | --- | --- |
| The Bot's thread, not linked, same memory store | Same session key, full control | keep |
| Restart under the same key | The row is listed and can be cancelled | keep |
| The thread is linked to a channel session, or its memory store changes | Another session key | fact |
| Changed key, the Bot's row | The Bot lists and cancels it, after a restart too | keep |
| Changed key, the Bot's subscription made again, or made from two keys at once | The same row, its text replaced. It polls on through the session that made it. One event, one delivery | keep |
| Same key, a live row made before owners, made again after the upgrade | That row, its text replaced, still the session's. Cancelled meanwhile, the call is refused, and the next makes the Bot's own | keep |
| Changed key, a row made before owners | It still delivers to the Bot's inbox. The Bot cannot list or cancel it | **gap** |
| Changed key, a row made before owners, made again | A second row. One event gives two inbox deliveries, which may share one turn | **gap** |
| Another Bot | Lists none of the row, and its cancel answers as for an unknown id | keep |
| Same subscription, new arguments | A second row. The first keeps listening | **gap** |
| Same subscription, new text | The row is kept and its text replaced | keep |
| A Bot is deleted, and another adopts its memory store or a new one takes its name | The new Bot has another `bot_id`: it lists none of the row and cannot cancel it. No wake of the row reaches it, one waiting in the Bot's inbox included, and the next check ends the row | keep |
| The Bot's `bot_id` is missing or not one this build wrote (a hand edit, a whole-file save from an older read) | Its owner cannot be told: the row is kept, holds what it owes and sends nothing; the Bot lists none of it | keep |
| Two live entries hold the same `bot_id` (one copied by hand) | Neither is its owner: the rows are kept and send nothing, neither lists them, and a subscribe is refused | keep |
| The Bot is renamed (its display name) | Same `bot_id`, full control | keep |
| A Bot is deleted and another adopts its memory store, a row made before owners | The new Bot inherits the row unless a fresh check finds no Bot with that id in between | **gap** |

All of these are in `test/test_bot_subscription_parity.py`, the `bot_id`'s own cases in
`test/test_bot_id.py`, and the inbox's in `test/test_bot_inbox.py`
(`test_a_waiting_wake_of_a_bots_row_wakes_only_its_bot_id`). A gap is what ownership by
the Bot is meant to close; the gaps left are rows made before owners, which keep their
session's rules, and the new-arguments case.

The owner is checked in three places. The check before a poll is `McpSource._may`, which
reuses its answer for `CHECK_SECS` unless asked for a fresh one, so the owner is also checked
before every send: an owned row whose owner is not the Bot at its address sends nothing, and
ends at the next check. A wake already sent carries the owner in its event (`data.owner`,
unsigned like `source`: removing it gives no more than a wake without one), and `BotInbox`
drops one whose owner is not the `bot_id` of the Bot at the inbox's address now, at the first
look, in a batch and at the
turn's start; while that cannot be told, it waits. It is asked again off the loop just
before a turn is handed over: in `_receive` for one wake, and through the batcher's `hold`
hook for several (`bot_inbox._hold`). Chat inboxes never ask it. A config that is not read
whole, a `bot_id` that cannot be written, one this build did not write, or one two entries
hold gives no owner: a subscribe to
the Bot is then refused `unavailable`, and a list or a cancel acts as the session alone. Two
deliveries need not mean two turns: `BotInbox.read` groups a waiting batch with
`wake_batch.plan`.

The row limit `ROWS_PER_MAKER` still counts `made_by`: a Bot's rows count toward the session
that made each, not toward the Bot across its sessions
(`test_the_row_limit_counts_a_bots_rows_per_session_that_made_them`). The daily wake count is
keyed by `made_by` too, as before owners.

**A build without owners.** The owner is one more key in the row's `source` JSON and the store
version stays 1, so a build that does not read it opens the store and treats an owned row as
the row of the session in `made_by`: that session lists, cancels and polls it, as before
owners, and an adopting Bot on that thread key inherits it as before
(`test_a_build_that_does_not_read_owners_opens_the_store_and_sees_a_session_row`). It keeps the
`bot_id` key in the Bot's config entry, unread.

A same-named Bot created without adopting gets a new id, so it inherits nothing:
`test_a_same_named_create_without_asking_still_starts_fresh` in
`test/test_member_memory_adopt.py`.

## Every reader, and when it acknowledges

| Reader | Source | Acknowledges | Its cursor |
| --- | --- | --- | --- |
| `SocketFeed` (`kirocrew_channel_slack/socket_feed.py`) | Slack Socket Mode | To Slack, after the journal is synced to disk | Its own row number |
| `RelayFeed` (`kirocrew_channel_slack/relay_feed.py`) | The gateway's relay door | Saves the gateway's number after the rows | The gateway's number |
| `EventsShim` (`channel_host/shim.py`) | A channel server's stream | Saves its cursor after `deliver` took the event | The server's row number |
| `SpecEventsShim` (`channel_host/shim.py`) | Any MCP server's poll | Saves its cursor after the whole page was taken | The server's own, opaque |
| `EventHolder` (`mcp_gateway/event_holder.py`) | A local MCP server's poll or stream | `on_page` stores the cursor and the events in one step | The server's own, opaque |
| `BotInbox` (`channel_host/bot_inbox.py`) | The `bot:` inbox | Removes the row once the Bot's chat holds the message | The inbox's order |
| Built-in Slack (`slack/events.py`) | Slack Socket Mode | To Slack, **before** it routes the message | None |

`SpecEventsShim` runs only for a chat whose harness does not read MCP events itself
(`_wanted` in `channel_host/auto_boot.py`).

An event is recognised as a repeat by a different key in each place:

| Place | Key |
| --- | --- |
| Slack journal | Posts and mentions: channel and message `ts`. Reactions, Stop, title and interactive events: their own keys (`message_update`, `interactive_updates`) |
| Channel server event | App, account and message key |
| MCP event row | The server's `eventId`, the last `SEEN_MAX` per row |
| `bot:` inbox | The row id and the `eventId` |

## Slack routing

`BotSpec.listens_in` and `ServerSpec.takes` in `channel_host/settings.py` decide.

| Connection | Channel list | Takes | Pinned by |
| --- | --- | --- | --- |
| Direct | Empty | Every conversation, direct messages too | `test_no_list_and_an_empty_list_are_every_conversation` |
| Direct | Has channels | Those channels and every direct message | `test_a_list_is_asked_per_conversation` |
| Shared | Has channels | Those channels only | `test_each_bot_takes_only_its_own_channel_and_its_stop` |
| Shared | Empty | What no other Bot lists, direct messages too | `test_the_bot_with_no_list_takes_direct_messages_and_what_no_bot_lists` |
| Relay | Empty | Nothing. The entry is not started | `test_boot_skips_a_relay_entry_that_claims_no_channel` |
| Relay | Has channels | Each listed channel that no earlier relay entry claims (`slack_relay.claims`), never a direct message | `test_a_channel_is_a_bot_s_only_when_its_conversation_list_names_it` |

The tests are in `test/test_channel_host_conversations.py`,
`test/test_channel_host_shared_connection.py` and `test/test_channel_host_slack_relay.py`.
**An empty list means everything on a direct connection.** A Bot-owned model that starts
with no subscriptions must never be read back as an empty list.

A Bot that joins or leaves a shared connection starts from now:
`test_a_bot_that_joins_or_leaves_a_shared_connection_starts_from_now`.

## Whose message follows the Bot's Trust

The table says whether a turn may inherit the chat's grants, its Trust and its chat YOLO.
Only a plain Slack message that is live, from an admitted sender, to a connection bound to
a Bot may. A reaction, or a connection bound to a session key by hand, never does:
`test_an_entry_bound_to_a_session_key_by_hand_keeps_a_listed_sender_asking`.

The launch flag `gateway --approval yolo` is not chat YOLO. Under it, even a listed sender's
live Slack turn is marked untrusted:
`test_the_launch_flag_s_yolo_grant_is_not_spent_on_the_owner_s_slack_message`.

A separate reply grant (`reply_grant`) does not depend on turn trust. A message from an admitted
sender on a vouched page marks its conversation, even one read back from the journal:
`test_a_heard_message_marks_where_its_text_reply_may_go`. A text reply to that conversation
through the Bot's own facade then runs with no card, unless a deny or confirmation rule
applies. Files and other places do not get it. These are in
`test/test_channel_reply_grant.py`: `test_only_a_text_reply_where_the_turn_came_from_is_allowed`,
`test_an_untrusted_turn_s_reply_home_runs_with_no_card` and
`test_a_deny_or_governance_refusal_still_wins`.

| Sender | Where | Live | May inherit the grants | Pinned by |
| --- | --- | --- | --- | --- |
| Listed by id | Anywhere it is heard | Yes | Yes | `test_an_allowed_sender_who_is_not_the_owner_runs_a_tool_with_no_card` |
| Listed by id | Anywhere it is heard | No | No | `test_an_allowed_sender_s_message_not_proven_live_still_asks` |
| Through `*`, a person | A listed channel | Yes | Yes | `test_under_the_wildcard_a_person_in_a_listed_channel_runs_a_tool_with_no_card` |
| Through `*`, a bot | A listed channel | Yes | Yes, up to the bot turn limit | `test_under_the_wildcard_a_bot_in_a_listed_channel_runs_a_tool_with_no_card` |
| Through `*` | A direct message, or an empty list | Any | No | `test_the_wildcard_gives_no_grant_outside_a_live_message_in_a_listed_channel` |
| An MCP event | The `bot:` address | n/a | No | `test_a_signed_event_wakes_the_bots_thread_as_an_untrusted_turn` |

The Slack rows are in `test/test_channel_host_owner_turn.py`, the last in
`test/test_bot_inbox.py`.

**Live means this run of the server read it from Slack.** A message read from Slack's
history after a reconnect is live. One read back from the server's own file is not:
`test_a_listed_senders_backfilled_message_is_live_and_a_journal_row_is_not` in
`test/channel_slack/test_channel_slack_server.py`. Live says where a message came from. It
does not say how old it is.

## Stop and restart

| Case | Pinned by |
| --- | --- |
| Stop is answered while a message waits | `test_a_stop_press_does_not_wait_behind_a_held_message` |
| A stopped message that waits never starts | `test_the_running_turn_goes_on_and_the_stopped_message_never_starts` |
| A Stop replayed behind a message delivered on the same page stops nothing | `test_a_replayed_stop_after_a_restart_stops_nothing` |
| An answered Stop is not answered again by a new reader | `test_a_stop_answered_while_held_is_not_answered_again_by_a_new_shim` |
| A restart goes on from the stored cursor | `test_a_restart_resumes_from_the_stored_cursor` |
| The Slack queue survives a restart | `test_the_queue_survives_a_restart` |
| Across a crash, an unacknowledged send is retried with the same id and the inbox keeps one entry | `test_a_crash_between_any_two_steps_sends_each_event_once` |

These are in `test/test_channel_host.py`, `test/test_channel_host_held_wait.py`,
`test/test_channel_host_stream_mac.py`, `test/channel_slack/test_channel_slack_server.py`
and `test/test_events_mcp_source.py`. An unanswered Stop that comes first on a replayed
page, before any delivered message, is still delivered by `EventsShim._take`. For an
admitted conversation the host then calls `stop_session` (`boot.py`), which ends a running
turn. An MCP event subscription has no Stop of its own.

## Not known

Each needs a measurement before Slack traffic moves to another reader.

- How long Slack sends an unacknowledged envelope again, and how far back a workspace's
  history can be read. These bound how long a handover may take.
- How often a real shared channel exceeds the daily wake limit of an MCP event row.
- How long a Stop takes to end a turn on a busy Bot.
- When the relay outside this repository gives up on a message the gateway refuses.
