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
- **Only the owner's own turn changes a Bot's row.** One decision (`bot_rows.may_change`)
  is asked at every create, update and cancel; a wake, a job, a sub-agent, another chat or a
  teammate changes nothing. It cannot tell text the owner pasted from their own words.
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

**A remote server's events.** With both remote switches on, a Bot's own thread subscribes the
Bot to a remote (`url`) server's events as to a local one (#63764). The row is held through
`made_by`, so it reads with the url entry and sign-in of that thread's session: the entry its
own engine is given, the edition sign-in or the entry's `headersHelper` for the Bot's agent.
No other session's or person's sign-in is read. After a restart, or once that session's
runtime stopped or its chat slot was deleted, the stored spec of `(made_by, server)` admits it
again; a spec that no longer names the server leaves the row waiting with the reason. Each
event's text is held until the Bot's turn takes it (`channel-host.md`, "Held text"). On a
Shared Crew the edition sign-in is the host's, as it is for the Bot's own calls to that
server.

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

## Who may change a Bot's row

One decision, `bot_rows.may_change`, is asked at every create, update and cancel of a row.
A row with an owner, or a subscribe that would make one, changes only in its owner's own
trusted turn; a row with no owner keeps its session's rules, as on main. It is asked in
`McpSource.subscribe` (before anything is held, and again under the row lock just before
the save, so a turn that ended or took in someone else's words meanwhile saves nothing), in
`McpSource.update` and in `McpSource.cancel` (`events/mcp_row_changes.py`; a cancel is
asked again under the row lock just before the delete). A subscribe that would make an owned
row is asked before the server is listed, so a refused call contacts no server. Those are the only
calls that change a row on someone's request: `McpEvents.forget` (a chat gone for good) asks
as the row's session alone, which controls no owned row, and the ends a source decides itself
(the owner gone, the server ended it) are not requests. A caller that passes no answer gets
"not the owner's".

The answer comes from the tool path (`/api/automation`, `handlers/automation.py`), which reads
the calling slot and its running task before anything is awaited and hands
`dashboard/owner_turn.call_asker` to `mcp_event_sink.answer`: a `subscribe` or `cancel` gets
the owner's answer only when the owner's turn runs, the call names its own op's tool, and it
is one of that turn's own open calls (`_is_its_call`, as a `schedule` call is matched, with the call's harness id `tool_call_id`, which a claude frame must carry), so a late call of the turn before,
which comes with the same session, is not the owner's. `owner_turn.owners_own_turn` is asked
at each change. The MCP request carries no `user`, so the only record of who asked is the
running turn the gateway wrote on the slot, and it counts only while that same task still
runs there:

| Turn | Owner's own | Why |
| --- | --- | --- |
| The host owner's message sent from the dashboard | yes | `_turn_owner_sent`, set at the turn's entry from `is_host_owner_dashboard_request` |
| A turn an event woke, a cron, a loop or a sub-agent's report | no | Never declares owner origin |
| Another chat's `session_send` | no | Its provenance is not the owner's |
| A Shared Crew teammate's message | no | Sets `_turn_teammate_sent`, never `_turn_owner_sent` |
| A queued batch where any message is not the owner's | no | `queue_drain` keeps owner origin only when every entry has it |
| A steer by anyone else, or channel text in the turn | no | `chat_delivery` clears the mark; `turn_is_owners` and the mixed-turn marks refuse |
| A retry read back from disk, a turn an agent or a job started | no | `_turn_provenance_restored`, `_agent_started`, `_job_wake` |

A refusal answers `Refused (not_owner_turn)` and changes nothing. The owner is the host owner:
a Bot a Shared Crew teammate made cannot change its own rows yet, since no record names the
person who made a Bot. Cases: `test/test_bot_row_changes.py`.

**Known gap: pasted text.** The check is per turn, never per sentence. Text the owner pasted
into their own message (a Slack post, a quote, a knock) counts as the owner's words, because
nothing in one message says which part they wrote. What the code does hold: an event, a
knock or a channel post reaches the Bot as a turn of its own, or as a steer or batch entry
that clears the owner mark, so such text never reaches this check as the owner's unless the
owner copies it into a message of their own. Telling quoted text apart needs a way to mark
it in the message, which is not in this step.

**Update.** `subscribe` with `id` and `revision` (either one makes the call an edit, which
needs both) replaces only the row's text, with a compare-and-swap in the store's write
transaction (`LocalEvents.revise`): a stale revision, or two edits of one revision at once,
get `revision_conflict` for all but one. The revision (`local.revision_of`, shown by `list`)
is the row's `generation`, which every save of the subscription already raises, and its
`created`, so a row ended and made again under the same id is never named by an old
revision. The update asks the same policy question for the row's server that a subscribe
asks. A wake already sent to the inbox keeps its old text. Other arguments are refused `unsupported_filter`, since they name the row and its
poll: subscribe with the new ones, then cancel the old. A build without update reads an
updated row as any other: no column, key or store version is new
(`test_an_updated_row_reads_in_a_build_without_update`).

All of this runs only with `mcp_gateway.event_subscriptions.enabled` on (Developer page,
default off): `state._mcp_events`, which every path above goes through, exists only then.

## The owner's approval of a Bot's source

Behind `mcp_gateway.event_subscriptions.bot_bindings` (no Settings row yet, set in `config.json`; default off, the
owner's, read at each use). `events/bot_bindings.py` says what a pin is;
`events/bot_binding_rows.py` (a mixin of `McpSource`) checks and pauses.

| Step | What holds |
| --- | --- |
| Approve | The owner's own `subscribe` of a Bot's row is the approval; no new op and no card. Under the row lock it reads the launch and the event's `events/list` entry from the calling session's holder, asks `may_change` again after those reads, then saves the row with its pin in `source.pin`, in the same write: a fingerprint of the command (with its folder), one of the env (the pool's env hash and the pool's digest of every declared pair, `hashing.hash_declared_env`, secrets too, where the install's own `site-packages` in `PYTHONPATH` reads as its alias so moving the install pauses nothing; never a value), and one of the entry. With the row's `bot_id`, server and event, that is the binding. A save with the switch off keeps a live row's pin. |
| Use | `McpSource._may` asks the pin before every poll and before a holder starts; only the policy answer is cached. It compares the launch the overlay gives the server now (`holder_launch.launch_now`) and, on a live holder, its `events/list`, asking the policy again before each later page (a no there also drops the cached yes). The row is read again under its lock before a yes, so a pause a subscribe wrote meanwhile holds. An unreadable launch, a holder still on another program than the configured one, a failed, cut or empty listing, or a policy no between pages is a wait, never a pause, and the row says why (`retrying`, with its reason) until a poll goes on again. With no live holder only a start goes on; its first poll reads the schema. |
| Differs | The row's own state records the part (`pin_paused`) with health `retrying` and a reason naming it, in one write. While it is stored, the store (`events/local.py`, `_keeps_pause`) keeps that health and reason through every other write of them (a holder's trouble report, a retry note read from the row before its pause, the sender's all-clear), so the owner reads why it paused; only an end, or the pause's own writers, change them: no poll, so no wake, and a page already on its way is not stored. The pause stays when the source is put back. An event a whole listing that names other events does not name pauses the same way at its poll; a repeat subscribe that finds it gone is refused `bad_name` and changes nothing. |
| Approve again | A subscribe of a pinned live row whose source differs is `Refused (source_changed)`, naming the part and never a value; the row pauses and keeps its pin. Once the source is put back, the owner's subscribe of that row from the session that made it resumes it, after the Register is saved. From another of the Bot's sessions a subscribe changes only the row's text: its pin and its pause stay, as the row polls on through the session that made it, and its answer says the row is paused, why, and the next step. The step every pause names works from any of the Bot's chats: cancel the row and subscribe again, since the chat that made it may take no more messages once the Bot's session key changed. Subscribing again from that chat after the put-back is named only as working from there. No call moves a row to another chat. To accept a change, the owner cancels the row, whose pin goes with it, and subscribes again. Another event's row is its own: its subscribe changes no other row. |
| Proof | A pin is made, and a pinned row polls, only while something shows the running backend loaded the env declared now (`holder_launch.pin_now`): the holder's Register and the server now are both shared (pooled), their `effective_env_hash` agrees, and the env declares no key that hash leaves out (`is_secret_env_key`); a shared backend is never given such a key. Otherwise a subscribe is `Refused (source_unproven)`, saying why and what to use instead, and a pinned row waits. That covers a secret changed while a private backend runs, and one removed while the backend that loaded it still runs. A server the agent's overlay was read for and holds no stub of (the rewrite leaves a global MCP file server whose env holds a secret to the chat's own engine) is told apart from one that cannot be read now: its subscribe is `Refused (source_unproven)`, saying the gateway does not run it, and an approved row waits with that reason, never a pause, as the stub may be missing only for a moment. No poll, no wake, no value shown. A secret added to a server the gateway still runs changes the declared env, so the row pauses with `env`. |
| Remote | A pin reads a launch on this machine, and a remote (url) server has none, so it covers only servers this Kiro Crew runs on its own machine. With the switch on, a Bot's subscribe to a remote server is `Refused (source_unproven)` before any pin (`bot_bindings.REMOTE`); a Bot's remote row made while the switch was off, which has no pin, waits (`retrying`) before each poll with that reason, wakes nobody, and polls again once the switch is off. An event of it stored before the switch went on, or owed since, is dropped by the sender with the same reason, and a subscribe of it from any of the Bot's sessions is refused the same way. The words say trying again or restarting will not help. Pinning a remote server is a later PR (`test_bot_bindings_remote.py`). |
| Off | Nothing is pinned, checked or refused, also for rows made while it was on: every row behaves as without it. A row made while it was off has no pin, so turning it on protects only rows made or renewed while it is on. |

The pin and the pause are keys in the row's existing JSON, so the store's version does not
change and a build without this opens the store and reads the row as any other. Only the
row's own `bot_id` controls it (above), so another Bot neither sees nor changes a pin.

**Listening apart from the Bot's chat.** While the switch is on, a Bot's pinned row polls
through a holder of its binding, keyed `bot_bindings.holder_key(bot_id)` with the server,
never through the chat that made it (`BoundRows._home`). Two chats of one Bot therefore
share one holder; a restart groups every pinned row under it (`McpSource.start`), reading
on from the cursor and the seen ids on the row, so a row pinned before this step moves
without a lost or doubled event, and the approver's saved Register stays through each start (`reconcile`, and `keeps` for a release) until the binding has saved one of its own (`BoundRows._registers_needed`), also when the first resume fails or the gateway stops in between; the next start then drops it. After the switch is turned on again, the rows move at the next start: until then they wait, with zero wakes. A `via: "user"` row never moves to its chat, which lacks the server: it stays on its binding through every start (`BoundRows._home`), waits while either switch is off, asked before its holder starts (`McpSource._resume_verdict`, reason `bot_bindings.REACH_OFF`), and its next try after both are on again starts the holder, with no restart.
That holder's Register is built by the gateway (`mcp_gateway/binding_sources.py`,
`BindingSpecs`): the approver's live stub's Register, else the one its holder saved, else
the owner's user-level launch below. The daemon accepts it as any holder Register from its
own gateway, pool key checked against the approved launch. The policy is still asked as
the approver (`bot_bindings.subject`: the row's `made_by`, whose key names the surface,
with the stored agent and app); a holder key names no surface and is never passed to it.
A no stops the row as before.

**A server the Bot's chat does not have.** Behind its own switch,
`mcp_gateway.event_subscriptions.bot_user_servers` (default off, the owner's like
`bot_bindings`, read at each use, no Settings row yet), which counts only while
`bot_bindings` is on too (`BoundRows.reaches_users`). With `bot_bindings` alone, pins,
checks and the binding's holder work for the servers the chat has, and a server it lacks
reads as a name that does not exist, as with both off. Only in its owner's own turn
(`bot_rows.may_change`'s test), from the Bot's own thread, with both switches on, may a Bot
list (`list` `kind: "sources"` and `kind: "event"`) or subscribe to a server its chat does
not mount (`mcp_event_sink._unmounted`). A discovery `list` gets its owner-turn proof from `owner_turn.read_asker`: the same open-call match as a change, in its own function, so `_CHANGES` stays the changes. A subscribe resolves the Bot's `bot_id` before it chooses the source, so even a Bot's first subscription records `via: "user"`, and only a binding bound that way is given the user-level Register (`BindingSpecs`, `via_user_of`). An owner-proved read marks the server the same way for that call alone, on a holder key of its own (`bot_bindings.READ_PREFIX`), never a binding's live holder, so it needs no saved `bot_id`, cannot re-register a live subscription's holder, and lets the owner list and describe a server before any row exists. Each call notes and removes only its own selection (`BoundRows._approve`), so one call's end never clears another's. A user-level server is named at all (listed, described, or refused `source_unproven` for a secret in its env) only after the policy says yes for the Bot; otherwise it reads as a name that does not exist. Such a server is a source only when
`binding_sources.user_launch` finds it: one stdio entry in the user-level MCP files
(`~/.kiro/crew/mcp.json` and kiro-cli's `~/.kiro/settings/mcp.json`, the two files of `mcp_sources.user_mcp_files` the sandbox seals against writes, read by `binding_sources.sealed_user_mcp_files`; an edition's provider-global file is not sealed and is not read), not disabled, not remote, not a
server the gateway owns, with no secret in its env, whose stub a user-level agent's overlay
holds with that command, args and env, shared, with one launch. A server only another
Bot's, agent's, app's, worker kit's or project's definition has answers as a name that
does not exist, in the same words. A server only this Bot's own crewmate file has is not a source yet: nothing seals that folder at the OS layer, only the tool gate. An unreadable file or policy is a no. The row's pin says
`via: "user"`, and its check before each poll and start compares the pin with the holder's launch and with the user-level launch now (`binding_sources.user_pin`): another launch under the same name pauses the row with the part that differs, a name still defined whose overlay has not caught up with the owner's edit waits with zero wakes (`binding_sources.SETTLING`), and a server that left the configuration pauses it with `user-level MCP configuration`; an
unreadable answer waits. In any other turn, and with either switch off, `list` and
`subscribe` answer as before and start nothing. With either switch off, a `via: "user"`
row waits before each poll and start with zero wakes and no pause (`BoundRows._pin_gate`,
asked before the switch-off return, as a live holder outlasts the switch until the next
start), a page read as it went off is not stored (`McpSource.on_page`), and the row reads
on from its cursor once both are on again; `McpSource.subscribe` refuses a `via_user` call
itself then, whatever its caller says. With `bot_bindings` on, a Bot's other subscribe
goes to its binding's holder only when the chat is proved to have the server
(`mcp_event_sink._chat_has`: `attached` says yes); a no, or no answer, reads as a name
that does not exist, so a live holder never answers for a chat that lacks it. The Bot's chat never mounts the server, so
it has none of its tools. A remote (url) server is never such a source (`_unmounted` skips the chat's remote names, `user_launch` refuses a url entry), so `bot_user_servers` changes nothing for it: with `bot_bindings` on, a Bot's subscribe to one is refused `source_unproven` with `bot_bindings.REMOTE` before anything is read through the binding's holder (`McpSource.subscribe`), and with it off it takes the chat's own remote path.

**Who may listen.** Before: a Bot listened only to a server its own chat mounts. After,
with `bot_bindings` alone: the same servers, through the binding's own holder. With
`bot_user_servers` on too: also a server the owner defined in the user-level MCP
configuration, approved in the owner's own turn, with a policy yes for the Bot. The Bot
gets none of that server's tools.

**Secrets stay refused** (`source_unproven`). The binding's Register is hashed as a stub's:
`effective_env_hash` still leaves secret keys out, and a server with a secret runs in a
private backend whose env the daemon reads at spawn, after the gateway's read, so nothing
shows which secret value it loaded.
The inherited gap above holds here too: text the owner pasted counts as the owner's turn.
Cases: `test/test_bot_bindings.py`, `test/test_bot_binding_holder.py`.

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
