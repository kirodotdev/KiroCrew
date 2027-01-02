---
title: Bot-owned MCP subscriptions, Channels and authorization in Kiro Crew
summary: "Accepted 2026-12-31 by the repository owner, Zezhen (@CrysisDeu), in chat, as written at `1da3e737a31`; no signed review records it. The reactions default added after it is ours, not a ruling. The Bot's permanent `bot_id`, which stays the same across a rename, a move and a change of owner, replaced the `member_id`-plus-generation key on the owner's ruling later that day. P0 ([#62820](https://github.com/kirodotdev/KiroCrew/pull/62820), the parity tests) and P1 ([#62854](https://github.com/kirodotdev/KiroCrew/pull/62854)) are built: a new `to=\"bot\"` subscription is owned by the Bot's `bot_id` (`channel_host/bot_id.py`, `events/bot_rows.py`), so the same Bot lists and cancels it from any of its chats; rows made before P1 stay with their session. P2 ([#63561](https://github.com/kirodotdev/KiroCrew/pull/63561)) lets only the owner's own dashboard turn create, update or cancel such a row (`events/bot_rows.may_change`, `dashboard/owner_turn.py`) and adds a compare-and-swap text update. P3 is open. Verified at `16e3b36aa3`. Proposes subscriptions a Bot owns across chats and restarts, one service that authorizes every change, a listen-only binding that grants no action tools, and a later opt-in move of Slack v2 onto the same path. Permission to act on a message is out of scope; `rfc-slack-shared-roles.md` covers what a person may ask for. Tracks [#62814](https://github.com/kirodotdev/KiroCrew/issues/62814) (P0 to P3)."
status: partial
author: CrysisDeu (drafted with Codex)
created: 2026-12-29
last-audited: 2027-01-01
audited-at: 16e3b36aa3
doc-pr: 62816
implementation-prs: [62820, 62854, 63561]
tracking-issues: [62814]
supersedes: []
superseded-by: []
---

# RFC: Bot-owned MCP subscriptions, Channels and authorization in Kiro Crew

**Status** — Accepted 2026-12-31 by the repository owner, Zezhen (@CrysisDeu), in chat: "接受这份 RFC" (I accept this RFC). No signed review on GitHub records it. It covers the document as written at `1da3e737a31` on [#62816](https://github.com/kirodotdev/KiroCrew/pull/62816). The reactions default in §5.2 was added after that, as our default; the owner was told it and raised no objection. The Bot identity (`bot_id`, §5.1) was also changed after acceptance, on the owner's ruling in chat at about 07:57 UTC the same day. Nothing is built.  
**Code baseline** — [Kiro Crew main at 2f858c4f6b][main]. Source and test inspection. Proposed behavior and acceptance tests below await implementation.  
**Related decisions** — Extend [MCP Events][request-for-change-rfc-mcp-events-md] §§8.4 and 10. Update the [Channel Host contract][modules-channel-host-md] as implementation lands. The existing [listed sender][listed] and [live message][live] decisions remain in force for legacy connections. Owner, member and guest roles come from [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md). This RFC proposes new approval cards (owner review of a binding, the **Ask** outcome in §5.3). Under the [only the owner adds an approval card][cards] decision, each needs its own decision entry that quotes maintainer bolichen97 before the PR that adds it merges. Accepting this RFC is not that entry.  
**Tracking issue** — [#62814](https://github.com/kirodotdev/KiroCrew/issues/62814) covers P0 to P3.

## 1. Decision

**A user should be able to connect Slack once, tell a Bot what to listen to in its main chat, and see the resulting subscription in Channels.** A trusted delegate can later manage a limited part of that subscription inventory. The Bot keeps listening while its harness is stopped.

These boundaries are accepted for the first implementation.

| Product decision | Engineering consequence |
| --- | --- |
| Keep **Channels** as a first-class place to set up and inspect communication. | Channels and MCP Servers resolve the same binding. Changes from the UI and tool calls pass through one authorization service. |
| Use standard MCP Tools and MCP Events for the integration. | The provider implements its own API, event schema and filters. The Shared MCP Gateway acts as client and persists the subscription inventory. |
| Separate connection, subscription and authorization. | Connecting creates no message subscription. A subscription admits events. Each subscription change requires its own authority. |
| Let the model interpret conversations. | Pass through the provider payload and tool descriptions. Keep origin, recipient and scope checks in trusted code. No universal conversation schema is required. |
| Preserve a Bot's authorized subscriptions across restarts and chat changes. | Reuse the existing Bot address, member identity and event store. Protect a deleted Bot's grants from identity reuse. Keep existing chat subscriptions compatible. |

**Scope.** This RFC covers which messages are delivered to a Bot, and who may change that. Permission to act on a message is out of scope. What a person may ask a Bot to do already has a home: [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md) (status `partial`, document [#53030](https://github.com/kirodotdev/KiroCrew/pull/53030), tracking issue [#53024](https://github.com/kirodotdev/KiroCrew/issues/53024), closed). It gives each listed person a role and permission lines, and [#58344](https://github.com/kirodotdev/KiroCrew/pull/58344) brought saved lines to a Bot's own Slack app. Code enforces its records and memory access by role. Its permission lines are mostly guidance to the model. A hard code check on each action is separate future work, outside this RFC's phases.

**Start with P0–P2 in §6.** P3 demonstrates management on a test source without granting its action tools. Slack production traffic stays on the existing reader through P6. The implementation can proceed alongside the broader event-system work.

## 2. User experience

### 2.1 Connect once, then describe the work

1. **Create a Bot.** An authenticated person creates Release Bot in Crew and is its owner. The owner is that Crew account, not a Slack ID: no Slack owner ID is required. Its main chat is a trusted place to give the first instruction. Nobody in Slack has special standing at first, including the first person to send a message.
2. **Connect Slack.** Select Slack under Channels or add its MCP server. Reuse the same approved installation when possible. Complete the provider's sign-in and choose an account if needed. Show the identity used for posting and the installation’s access limits. Start with **Connected · hears nothing**: no direct messages and no channels. Anyone can pull the Bot into a new channel, so connecting must not open one. An owner who wants everything, as today, chooses the widest values explicitly (§5.2). An existing provider installation may already receive traffic for other consumers.
3. **Give an instruction in the main chat.** The Bot discovers supported events, resolves names using permitted tools and proposes a specific change. Unknown or ambiguous accounts require clarification. The owner can link a Slack identity separately through a verified account flow. A display name alone is insufficient.
4. **Inspect or edit.** The Bot reports what is active, who authorized it and when it ends. The same revision appears in Channels. Editing a filter there or asking the Bot to edit it produces the same policy decision.

> In #release, listen only to mentions. For the next two hours Michael may ask you to follow one more channel, mentions only.

Assume both channels are within the installation's approved scope, Michael's account is verified and the adapter supports both settings. These are separate decisions, with one initial channel entry and one unused delegation. DMs stay `"nobody"` until the owner chooses otherwise. If only part of the instruction succeeds, report the status of each part.

| Event | Expected result |
| --- | --- |
| A colleague posts an ordinary message in #release | With #release on `"mentions"`, the message never enters this Bot's context. |
| A colleague replies in a #release thread where the Bot was mentioned | Delivered: a followed thread counts as a mention (§5.2). |
| An unfamiliar user mentions the Bot and asks it to follow #incident | The mention is delivered. No setting changes. |
| Someone mentions the Bot in #incident before any change | Dropped. The Bot is told someone knocked, with who, where and when, never the text (§5.2). |
| Michael mentions the Bot in #release and asks it to follow #incident | The admitted request consumes his one-use grant and adds `{"channel": "C_INCIDENT", "hear": "mentions"}` with `expires_at` at the grant's deadline, atomically. Two concurrent requests cannot claim two channels. |
| Michael requests the whole channel or cancels a protected alert | Preserve the existing rule. Ask the owner once if an exception is possible. Deny a change beyond the binding's ceiling. |
| The two hours elapse with the Bot offline | The #incident entry expires at the original deadline. On recovery, queued items with no remaining authorization cannot wake the Bot. The #release rule continues. |
| The owner asks “what changed?” after the visitor's request | Keep the conversational context. The new question provides no approval for the earlier request. |

### 2.2 What the control plane shows

| Surface | Primary question | Display |
| --- | --- | --- |
| **Bot → Channels** | Where can people reach this Bot? | Account, workspace, who may DM, which channels and how each listens, blocked knocks waiting for an answer, reply destination, last verified receipt and last successful send. Offer a scoped test message with an explicit destination. |
| **MCP Servers** | Which integrations can this Bot use? | Binding, transport, sign-in, health, supported events, permitted tools and diagnostics. |
| **Subscriptions** | What is being delivered and why? | Source, filters, destination, requester, grant, expiry, revision, last delivery reason and backlog. |
| **Permissions** | Who may change what this Bot hears? | Verified subjects, allowed subscription changes, scope, pending requests, expiry, audit and revocation. |

Distinguish **configured**, **listening** and **last successful delivery**. An expired credential, no matching event and an exhausted wake budget call for different remedies. The views read the same underlying records. A UI does not need a second copy of the listener configuration.

## 3. What main already does

Two paths already consume MCP Events independently of a running harness. They solve different parts of the problem.

| Path | Current behavior at the pinned commit | Implication |
| --- | --- | --- |
| Slack V2 | [socket_feed.py][kirocrew-channel-slack-socket-feed-py] `SocketFeed` journals before the Slack acknowledgement. [kirocrew_channel_slack/server.py][kirocrew-channel-slack-server-py] `create_server` uses [kirocrew_channel_kit/events.py][kirocrew-channel-kit-events-py] `ChannelEvents` and [kirocrew_channel_kit/inbox_events.py][kirocrew-channel-kit-inbox-events-py] `InboxSource`. [channel_host/host.py][channel-host-host-py] `ChannelHost._shim` starts a per-Bot HTTP reader. | This already implements real MCP event consumption. Extract its transport and channel guarantees into the shared runtime. Keeping the Slack server avoids a second Slack client. |
| Generic local MCP | [automation_subscribe.py][catalog-automation-subscribe-py] declares `subscribe`. [catalog/automation.py][catalog-automation-py] `schemas` declares `list` and `cancel`. [mcp_event_sink.py][dashboard-mcp-event-sink-py] `_target` and `_subscribe` validate a chat's attached server and destination. [event_holder.py][mcp-gateway-event-holder-py] `EventHolders` retains a local stdio connection per session and server. | Reuse discovery, poll, push, recovery and the tool vocabulary. A session attachment still controls the generic path. |
| Durable ownership gap | [mcp_source.py][events-mcp-source-py] `row_id_of` includes the session, target, server, event and argument digest. `McpSource` uses the creating session for management. Repeating the same arguments replaces `text`. Changing arguments creates another row. | `to="bot"` selects a durable destination. Management still checks the creator key. A filter edit can accidentally leave the old listener active. |
| Bot routing | [bot_inbox.py][channel-host-bot-inbox-py] `own_address`, `address_of` and `BotInbox` resolve `bot:<slug>` to the current thread and handle unavailable or removed Bots. [wake_batch.py][channel-host-wake-batch-py] `Batcher` groups wakes. | Keep routing and batching. Bind authority to the Bot's permanent `bot_id` and each delivery before batching. |
| Other listeners | [channel_host/auto_boot.py][channel-host-auto-boot-py] `_wanted` skips the native path. Automatic listening can use a separate kit server through `SpecEventsShim` in [channel_host/shim.py][channel-host-shim-py]. [slack/events.py][slack-events-py] contains the older built-in Slack path. | Inventory existing readers and pick one owner for a source. Leave legacy Slack and unrelated automatic subscriptions unchanged. |

### 3.1 What filters Slack delivery today

1. **Slack installation and visibility.** Membership, granted scopes and event types bound the input. [slackChannelManifest.ts][members-slackchannelmanifest-ts] `SLACK_CHANNEL_BOT_EVENTS` defaults to mentions for private-channel messages. A local “all messages” choice cannot supply events Slack never sent.
2. **Channel routing.** [BotChannelsSection.tsx][members-botchannelssection-tsx] exposes `allow_conversations` and `allow_senders`. In [channel_host/settings.py][channel-host-settings-py], `BotSpec.listens_in` treats an empty conversation list on a direct, single-Bot socket as all visible conversations. A 1:1 DM bypasses that conversation list and still faces sender checks. For shared apps, `ServerSpec.takes` routes a named conversation to one Bot, with an empty-list fallback for unclaimed traffic including DMs. Relay mode requires explicit channels.
3. **Sender and provenance checks.** [kirocrew_channel_kit/inbox.py][kirocrew-channel-kit-inbox-py] `Inbox` applies visibility and suppresses self-echoes. [channel_host/boot.py][channel-host-boot-py] `proven_listed` and `deliver` check the live route, attach sender context and bound loops. Wildcard senders can include other bots. A proven live sender in an explicitly listed wildcard channel can currently inherit session Trust or YOLO. The wildcard alone never gives that right in a 1:1 DM or with an empty conversation list. See the [listed sender decision][listed].
4. **Origin and freshness.** Under the [live message decision][live], a running server's own reads from Slack include socket delivery, Slack retries and history backfill. These can all be proven live. An earlier run's local journal replay cannot. `SocketFeed.take` records the path. Proof of origin alone says nothing about the age of a request.

**Two layers.** The Slack app's registration decides what Slack sends: which channels the app is in and which events it receives there. That is managed on the Slack side, as step 1 describes. The subscription (§5.2) is Crew's second filter, on what has arrived. Every "all" in §5.2 is all of what arrived, never more.

The link between sender filters and Trust matters. A change that expands the audience must not silently expand Trust. Preserve the legacy contract until the owner reviews the effective difference.

### 3.2 How a Bot gets tools today

[mate_worker.py][kiro-crew-mate-worker-py] `conductor_mcp_servers` and [service_agents.py][agent-materialization-service-agents-py] `_install_mate_conductor_agent` build a constrained main chat with `includeMcpJson=False`. Ordinary worker customization does not automatically populate it. There are explicit paths.

- [bot_grant.py][channel-host-bot-grant-py] `resolve_grants` and `grant_facades` pin a channel grant to the Bot chat. [channel_host/connect.py][channel-host-connect-py] `connect` proxies the scoped tool facade. [kirocrew_channel_kit/guard.py][kirocrew-channel-kit-guard-py] `Guard` separates action and event credentials.
- [bot_chat_app_tools.py][kiro-crew-bot-chat-app-tools-py] `conductor_session_spec` handles owner-approved App contributions through `contributes.botChatServers` in preview.
- [owned_targets.py][mcp-gateway-owned-targets-py] `OWNED_TARGETS`, [mcp_owned_watch.py][dashboard-mcp-owned-watch-py] `owned_watch_permitted` and [mcp_watch_rows.py][events-mcp-watch-rows-py] `WatchRows` provide a narrow precedent for `kirocrew-watch`. Generalize the registration and recheck pattern for approved event-only bindings.

Today the owned-watch path is conversation-specific and the generic subscribe flow excludes owned servers. The proposed event-only Bot binding extends that pattern. Approve listening and action tools independently.

### 3.3 Two identity details that affect implementation

- **Chat changes.** [chat_utils_slots.py][slots] `effective_session_key` uses a linked session or a key derived from the slot. [members_thread.py][threads] `_member_thread_slot` chooses a deterministic Bot DM slot. A new conversation can retain the same key. Holding the Bot destination constant, a different effective key fails the existing creator check in `McpSource.rows` and `cancel`. Test both cases.
- **Memory adoption.** [member_space.py][slug] `member_slug` prefers the persisted `member_id`. [memory_stores.py][allocate] `_allocate_member_id` normally reserves existing IDs. [member_memory_adopt.py][adopt] `_adopt_member_store` deliberately reuses a kept store's identity, and `retire_stale_member_slot` in [members_thread.py][threads] describes the resulting thread-key reuse. So `member_id` names the memory, not the Bot. A Bot that adopts a kept store keeps that memory but gets a new `bot_id` (§5.1), so it inherits no subscription or grant.

## 4. Scope and protocol choices

**In scope.** One durable subscription inventory and one management API, with Slack Channels V2 as the first provider. Keep provider setup, identity linking, status and reply diagnostics visible in Channels. Support multiple authorized sources for a Bot. Each source keeps its own credentials and disclosure limits.

**Outside this change.** Replacing the Slack SDK, migrating built-in Slack V1, defining a universal channel profile, implementing every transport, building enterprise IAM, changing legacy Trust by default, requiring users to lend the Bot their credentials, or deciding what a Bot may do with a message it receives. That last one is [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md) today, and a hard code check on each action is separate future work (§1, Scope). The first release supports approved connections and existing poll/stream paths.

| Contract | What Crew does |
| --- | --- |
| [MCP Events][events-spec] | Discover event types and their `inputSchema`, `payloadSchema` and delivery modes through `events/list`. Use `events/poll` or `events/stream` as advertised. The client keeps its subscription list. `events/subscribe` is the webhook method and stays outside this rollout. |
| MCP Tools | Use server tools for provider operations such as looking up a thread or replying. A Tools-only server remains useful for actions. Report listening as unavailable if the required event capability is missing. |
| Crew management tools | `subscribe`, `list`, `update` and `cancel` operate on Crew's records. Keep the protocol methods and the Crew tools distinct. Any service-specific change to the account or credential still requires owner authorization. |

## 5. Architecture

**Channels owns the communication experience. The Shared MCP Gateway owns the listening lifecycle.** The Slack MCP server uses Slack's native API. Crew consumes that server through MCP. Retain the existing channel transport's proof, control and reply safeguards as implementation details.

```mermaid
flowchart TD
  U["Channels and MCP Servers"] --> A["Subscription service"]
  T["Management tool call"] --> A
  A --> P{"Authorized change?"}
  P -->|Ask| O["Owner review"]
  O -->|Recheck| A
  P -->|Deny| D["Keep current rule"]
  P -->|Allow| S[("One subscription store")]
  S --> G["Shared MCP Gateway"]
  G <-->|MCP Events| M["Provider MCP server"]
  M <-->|Native API| N["Slack or another provider"]
  G --> J["Checkpoint and outbox"]
  J --> I["Bot Inbox"]
  I -->|Admit per event| H["Bot chat"]
```

| Component | Responsibility |
| --- | --- |
| Channel Host | Run the provider process, protect credentials, resolve shared installations and publish approved per-Bot bindings. Keep one upstream connection where Slack requires sharing. |
| Provider MCP server | Preserve native event content. Validate and apply filters. Expose tools and their descriptions. Provide trustworthy sender evidence where available. |
| Shared MCP Gateway | Act as Crew's MCP client. Reconcile approved rules, hold the reader, persist positions and receipts, retry and report status. The subscription service is a logical module within Crew. It needs no separately deployed service. |
| Inbox and runtime | Resolve the subscriber, recheck the subscription before injection and wake an eligible chat. |
| Model and memory | Interpret messages, look up relevant context, select a reply tool and thread, decide whether to respond and consolidate permitted facts. |

### 5.1 Stable records and ownership

The following are proposed logical records. Reuse existing persistence where its transaction boundaries fit.

| Record | Essential fields and invariants |
| --- | --- |
| Bot | `bot_id`, `owner_principal`, `owner_epoch`, `member_id` and delivery address. `bot_id` is the key: unique by itself and never reused, like an ID card. It stays the same after a rename, a chat replacement, a move to another machine or to the cloud, and a change of owner. The owner is a fact about the Bot, never part of the key. A create, a copy, or a new Bot that adopts a deleted Bot's memory gets a new `bot_id`. `member_id` stays the id of the memory, and the delivery address stays `bot:<slug>` for now. |
| Binding | `binding_id`, `bot_id`, provider account or installation, approved server identity and configuration fingerprint, secret reference, permitted event types and maximum readable scope, independent action grants, `epoch`. One shared installation may have several isolated Bot bindings. |
| Subscription | Opaque `id`, `bot_id`, binding, event, server arguments, schema fingerprint, wake instruction, destination, validity window, grant reference, revision, state and creator evidence. `created_by_session` is audit metadata. |
| Grant | Issuer, verified subject, original instruction, scope constraints, permitted operations, expiry, delegation limit, revocation version and approval evidence. Store separately from editable memories. |
| Stream checkpoint | Source identity, provider-defined cursor domain, reader generation, last durable cursor, replay receipts and pending outbox. Preserve opaque cursors. Preserve occurrence identity across filter revisions. |

A binding links one Bot to an approved installation. A subscription selects a subset of its events. A grant determines who can request a change. The subscriber, requester, approver and runtime credential are independent. Route by `bot:<slug>` and verify the `bot_id` before using a record. The management service derives these identities from trusted state.

Only the owner can approve a new binding, expand its ceiling, change the server executable or redirect its credentials in the first release. A team owner later resolves through authenticated membership with an explicit approver role. Until that resolver exists, offer individual ownership only.

**A change of owner (later work, not P1 to P3).** A Bot can change owner, and its `bot_id` stays the same; that much is the owner's ruling ("bot可以换owner的，botid应该和身份证一样": a Bot can change owner, and its bot id should be like an ID card). The rest of this paragraph is our proposal, to which the owner has not objected. Subscriptions and memory stay with the Bot. The old owner's credentials do not move. Grants the old owner gave are suspended until the new owner confirms them, and the owner epoch increments. A cloud registry that refuses a duplicate `bot_id` is also later work. The rule that a copy gets a new `bot_id` is likewise our proposal.

**The name `bot_id` is decided; today it means other things.** On main, `bot_id` in the Crew API paths (`dashboard/crew_api_bot_goals.py`) is the Bot's name, which changes on a rename. In `apps/webhook_connections_sdk.py` it is passed to `_check_member_id`, so it is a `member_id`. WeCom's `WECOM_BOT_ID` (`bot_channels.py`) and Slack's event field are a chat app's own ids. None of these is the permanent id above. The owner settled the name in chat on 2026-12-31: the Bot's permanent id is `bot_id`. Its form is `bot_` plus a UUID v4 written as 32 hex characters. The other systems' ids take another name in Crew's own code, such as `slack_bot_id` and `wecom_bot_id`. Fields that Slack or WeCom send on the wire keep their names. Those renames are later work, outside P1. The Crew API's `bot_id`, which holds the Bot's name today, is tracked in [#63239](https://github.com/kirodotdev/KiroCrew/issues/63239), and its existing callers must not break suddenly. The wider Bot id work is [#55167](https://github.com/kirodotdev/KiroCrew/issues/55167).

**One source of truth.** An unmigrated channel reads existing configuration. After cutover, connection settings define the ceiling and the subscription service owns active rules. The UI reads effective scope from that service. A legacy configuration edit must go through the same authorization and revision check or be refused. A startup reconciler restores approved active rows only. It cannot recreate a cancelled subscription from an old default.

### 5.2 One management API, provider-defined arguments

Keep the existing Crew tool surface. In the new mode, `list(kind="sources")` includes approved Bot bindings and `list(kind="event", …)` returns the server's bounded schema. Add Bot-scoped inventory, explicit revisioned updates and revisioned cancellation. Existing self subscriptions and unconverted Bot-targeted rows keep their old semantics. The example below is a proposed Crew tool call. The Gateway maps it to the server's existing event protocol.

```json
{
  "tool": "subscribe",
  "input": {
    "to": "bot",
    "binding_id": "b_release",
    "server": "slack",
    "event": "message.received",
    "arguments": {
      "direct_messages": "nobody",
      "channels": [
        { "channel": "C_RELEASE", "hear": "mentions" }
      ]
    },
    "text": "Triage release questions. Reply only when useful.",
    "request_id": "req_91"
  }
}
```

**Dispatch and compatibility.** Add `binding_id` to distinguish new Bot requests. For a new rule require `to="bot"` plus a valid `binding_id`. Preserve the legacy path for calls without the new field and classify existing rows by their stored owner kind. An unknown binding, stale instance or inaccessible source must never fall back to the caller's personal connection. For inspect and change, resolve the opaque row ID in the authorized scope first. Return the same failure for inaccessible and unknown rows.

The argument names above are **proposed Slack schema fields**. Current V2 filtering lives partly in channel configuration. The service resolves the Bot and binding from the authenticated invocation, checks the alias and refuses mismatches. Callers cannot supply an issuer, a command, a credential, a new destination or an arbitrary URL. An authenticated owner may set an exact scope in natural language without a second approval when the trusted resolver can bind it unambiguously. A model can request a shorter lifetime. For temporary subscriptions the runtime binds the grant reference and expiry outside the model's arguments. The service caps lifetime at the authorization deadline.

**The Slack listening rules.** A Bot's Slack setting has two required fields. Both name who or where explicitly; nothing is implied.

| Field | Values | Meaning |
| --- | --- | --- |
| `direct_messages` | `"everyone"`, a non-empty list of member IDs, or `"nobody"` | Who may reach the Bot by 1:1 direct message |
| `channels` | `"none"`, or a non-empty list of entries | Which channels, and how each one listens |

Each `channels` entry is `{ "channel": <channel ID or "all">, "hear": "mentions" | "all_messages" }`, with an optional `expires_at`. An entry for `"all"` stands alone in the list. There is no per-channel choice of people: in a channel the Bot hears everyone the Slack app sees there. `"everyone"` in a DM and everyone in a channel include other bots, as today's `*` does (`_hears` in `kirocrew_channel_kit/inbox.py`), never the app's own posts. A thread takes only so many posts in a row from bots, up to `slack.trusted_bot_turn_limit` (`wildcard_bot_turn_limit` in `channel_host/boot.py`). The field names are proposals. The tool call's `text` is a hint to the Bot on how to handle what arrives, never authority.

**Right after connecting, the Bot hears nothing:** `direct_messages: "nobody"` and `channels: "none"`. Anyone in Slack can pull the Bot into a new channel, so joining one must not open it. Hearing everything stays possible by choosing the widest values on purpose: `direct_messages: "everyone"` and `channels: [{ "channel": "all", "hear": "all_messages" }]`. That delivers what an unfiltered direct connection delivers today. A missing or invalid value is refused, never read as everything or "all".

**What `"mentions"` covers.** A post that mentions the Bot directly (`<@bot id>`; `@here`, `@channel` and user groups do not count). Also a later reply in a thread where the Bot was mentioned or has posted. A followed thread stays followed for 7 days after the last mention of the Bot or the Bot's own last post there (a default, not yet ruled on). That record must survive a restart. Today's nearest record, `ReplyGrants` in `kirocrew_channel_slack/server.py`, keeps its threads in process memory only and is used only in reply-only mode, so this is new code.

**Group direct messages** (Slack `mpim`) are a third kind of place, told only by the `channel_type` Slack puts on the event (kept through the server's journal, a restart and its queue), never by the id's first letter, which a group DM shares with private channels. They follow `direct_messages` by speaker: a message is heard when its sender may DM the Bot and it mentions the Bot or is in a thread the Bot follows there; others in the group are not heard. A `channels` entry, `"all"` included, never reaches a group DM. A mention by someone who may not DM the Bot is a knock, and its remedy is the DM choice. A message whose kind Slack did not name (an `app_mention` in a conversation this server has not seen a message from) is never opened by `"all"`. In a private channel that is the only event that arrives: the shipped app subscribes to `message.mpim` but not `message.groups`, and no new Slack permission is asked for (this follows Slack's documentation and was not tried on real Slack). So a mention with no kind is delivered when the rules name that exact conversation id, since the owner chose it; `"all_messages"` there still gives mentions only, because nothing else arrives. A person's mention in a conversation the rules do not name knocks, `"all"` set or not. Once the kind is known to be `mpim`, the DM rule decides, even for a named id. On a shared connection a group DM goes to the Bot that takes direct messages, once any Bot there is read by these rules; a group of legacy Bots keeps sending group DMs with the rest.

**Reactions follow the channel's setting** (a default we chose, like the 7-day threads, not a ruling). With `"mentions"`, the Bot receives only reactions on its own messages and on messages in threads it follows. With `"all_messages"`, it receives reactions in that channel. A reaction event names only the message it is on, not that message's thread (`message_update` in `kirocrew_channel_slack/socket_feed.py`), so the followed-thread record must also keep the messages seen in each followed thread. The shipped Slack app does not hear reactions at all. Its manifest (`slackChannelManifest.ts`) asks for neither `reactions:read` nor the `reaction_added` event, nor `users:read`. Reactions arrive only after the owner adds all three to the app in Slack; without them this rule delivers nothing.

**Not filtered.** Stop, button and thread title events are control events for work the Bot is already doing. These rules never filter them: a setting that changes mid-turn must not stop a Stop. Edited (`message_changed`) and deleted (`message_deleted`) messages are left out in the first version, under the widest values too, as today (`message_update` in `kirocrew_channel_slack/socket_feed.py` drops both).

**Known limit: people from another company.** The Slack app does not have the `users:read` scope (`slackChannelManifest.ts`), so Crew cannot tell a Slack Connect member from another company apart from a colleague. `"everyone"` and an open channel include them, as today. There is no field for them.

On a shared connection, a channel entry for `"all"` means what no other Bot on that connection lists, as for today's Bot with no list. Only the first such Bot takes direct messages (`ServerSpec.direct_message_bot`). A relay connection requires listed channels and never takes a direct message. There, an `"all"` entry and any `direct_messages` other than `"nobody"` are refused with `unsupported_filter`.

**When a message is blocked (a knock).** A DM from someone `direct_messages` does not allow, or a mention in a channel `channels` does not list, is dropped by the system. The system tells the Bot that someone knocked: who, where and when, never the message text.

- The Bot chooses whom to ask, only from the able-to-approve list the system supplies. It cannot approve anything itself. Before the rule changes, the system checks that the click came from someone on that list.
- One notice per person and place, with repeat knocks combined, so strangers cannot keep waking the Bot. Display names are untrusted data.
- A refusal is remembered. With no answer the knock stays blocked and stays visible in the Channels tab.
- The blocked person gets one short private Slack line (a default, not yet ruled on).
- **Version one:** only the owner approves, in Crew, by a click or by telling the Bot in words. A click is a new approval card, so it needs its own decision entry under the approval-card decision (§Related decisions).
- **Version two:** people with an approver right in the roles list of [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md) approve inside Slack. They can only let messages in. They cannot give permissions or name other approvers. That right does not exist in that list today, so version two depends on it being added there.

Listening changes only what is delivered. It grants no Trust and no right to act; what a person may ask the Bot to do belongs to [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md) (§1, Scope).

- **Create** returns an ID, revision, expiry and status. Scope request IDs by verified caller, `bot_id` and binding. After an access check, replaying the same request ID and payload returns the prior result. Reusing it with different bytes is a conflict.
- **Inspect** lists rules visible to the caller, effective filters, authorization source, health and last delivery reason. Redact identities, inaccessible source names and message content as appropriate.
- **Update** takes the ID, expected revision and full desired rule. Authorize the diff including `text`, duration and filter changes. The Bot destination is immutable. Moving the subscription requires a new grant and a new row. Compare-and-swap prevents two writers overwriting each other. Activate at a recorded checkpoint. A failed expansion keeps the prior approved rule. A revocation takes effect immediately even when the provider is down.
- **Pause, resume and cancel** each require permission. Disabling an alarm can be as consequential as adding a listener. Pause preserves the checkpoint. Resume revalidates scope and replay limits. Cancel writes a tombstone. Audit every transition. A failed remote unsubscribe cannot authorize another local delivery.

The Gateway validates the structural envelope. A registered provider adapter may prove a new filter stays inside a grant. Without a trusted comparator, accept only a previously approved exact canonical request under the same schema and binding, or ask for a fresh review. Unknown schema changes suspend the affected rule. An owner can approve an exact new rule only within a verified binding ceiling. If that ceiling cannot be enforced, refuse the binding. Never treat an invalid filter as “listen to everything.” Only the explicit widest values above select everything.

For a shared Slack feed, send a single effective filter set for that Bot to the server. Return the matched channel entry and revision with a single occurrence. Apply shared-app route selection first. If the adapter cannot change one channel entry at an atomic filter boundary, allow only whole-setting changes until it can. This constrains the temporary-channel example in §2.1 to adapters that can add one entry. Distinct provider cursor domains keep independent readers and checkpoints. The matched entry is a proposed Slack adapter detail. A generic provider only needs its documented event contract.

**Proposed management results.** A successful change returns `id`, `revision`, `status`, `expires_at` and a redacted scope summary. `pending_approval` returns a review reference and leaves the active revision intact. `revision_conflict` requires a reread. `unsupported_filter` identifies the unsupported field. Report `listening` only after the reader confirms activation. Store the approved intent separately from the reader's observed health.

### 5.3 Permission for the listening tool

Managing subscriptions is a tool permission. Use the same authorization entry point for a UI edit, a management tool, a scheduled trigger or a delegated worker. Treat creating a grant as a separate privileged operation. Granting the right to follow a channel gives no right to grant that permission to another person.

This section covers the **right to change what a Bot hears**. The **right to submit a message** is the subscription itself. What a Bot may do with a message is out of scope (§1, Scope). Being allowed to change a subscription gives no right to act.

| Actor or evidence | Subscription rights |
| --- | --- |
| Authenticated owner | Manage bindings and subscriptions through a trusted surface |
| Verified delegate | Only named subscription changes, resources and time window |
| Unknown or unlinked sender | May request a change. No mutation |
| Autonomous Bot | Explicit standing grants only, with a recorded trigger. Cannot delegate to itself |
| Forwarded text, backfill, retrieved content or unsigned event metadata | None |

**A verified natural-language instruction can itself be an authorization.** Retain the original words with authenticated issuer, Bot, time and scope in protected storage. The model can interpret them against a proposed call. Keep a small deterministic boundary around that interpretation.

1. A trusted ingress binds the sender's provider, tenant, installation and stable provider user ID to the specific live message. For new authorizations, require authenticated delivery origin, message time within the permitted freshness window and a previously unused request ID. A retry may recover the original decision. A historical read or an unknown origin needs fresh confirmation for a new subscription change. This is an additional check for migrated Bots. A verified link can map that identity to an owner or delegate. Display names, quotes and model-provided IDs never establish a link. An unknown sender can still talk to the Bot.
2. An independent authorization check receives that evidence, the relevant protected instruction, the requested tool and canonical arguments, target audience and current binding version. The working chat cannot write those facts. Hard limits on issuer, resource, expiry, delegation and revocation run outside the model.
3. **Allow** when the call is covered by enforceable constraints. **Ask** when meaning or scope needs clarification. Notify the owner once per pending change with requester, source, before/after scope, expiry and risk. Bind the single-use response to that exact change. **Deny** on a hard violation, forged evidence or missing enforcement. Keep the old configuration while waiting. A pending request expires at its deadline or on a relevant grant, identity or binding change.
4. When the change is applied, recheck the binding, principal, grant version, expiry and exact operation. Record the decision and outcome. Expiring a delegation ends temporary rules created under it unless the owner explicitly adopts them. Revocation invalidates derived grants and rules immediately. Adopting a temporary rule requires a fresh owner grant. An approval to create a listener never authorizes an instruction embedded in a later event.

For the first release, exact owner instructions resolved to enforceable arguments and explicit approvals suffice. A later authorization model can reduce unnecessary prompts. It cannot override a denial. A generic server may supply event data without a verified human identity. Such data can trigger a Bot-owned standing task but cannot impersonate the owner.

**Example.** A stranger asks the Bot to follow #incident. Later the owner asks “what changed?” Both messages may share the main session. The subscription service requires an authorized instruction for the concrete change. A recent owner turn, a batch containing an owner message or a model claim of approval supplies none. For ambiguous references such as “do that”, show the concrete change for approval.

### 5.4 Reuse and limits of current authorization code

| Existing mechanism | Keep | Add |
| --- | --- | --- |
| [bot_channels.py][handlers-bot-channels-py] `_gate` | Existing local dashboard owner check | Common mutation service for settings, tools, automation and imports. Check access on reads too. |
| `owner_id` on a Bot's Slack entry ([channel_host/settings.py][channel-host-settings-py]) | A label only: it picks the owner's label on the line the model reads | Nothing. The owner who approves is the Crew account that created the Bot (§2.1), never a Slack ID. |
| The roles list of [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md) | Roles and permission lines, unchanged | Version two only: an approver right that lets a person let messages in from Slack (§5.2, knocks). It does not exist there today. |
| [permission_store.py][slack-permission-store-py] `lines_for` and [sender_label.py][slack-sender-label-py] `sender_block` | Owner-authored guidance and guest labels from [rfc-slack-shared-roles.md](rfc-slack-shared-roles.md), unchanged | Nothing. A permission line grants no subscription right and is never promoted to one. |
| [permission_cards.py][slack-permission-cards-py] `handle_press` and [owner_actions/grants.py][owner-actions-grants-py] `GrantStore` | Patterns for single-use actions, expiry and revocation | A new subscription scope with fresh checks. Existing narrow App grants confer no subscription rights. |
| [mcp_event_sink.py][dashboard-mcp-event-sink-py] `signed_event` and [channel_host/deliver.py][channel-host-deliver-py] `deliver_to_session` | Generic wakes signed with `own=False` and `follows=False`, plus the separate channel sender metadata | Preserve an authenticated reference per triggering event. A signed wrapper proves its origin. Payload identity claims still need independent verification. |

A subscription change is refused unless it passes the decision function. A route that changes a row without it, such as a direct config write, is closed for Bot-owned rows.

### 5.5 Delivery contract

Retain the existing host process and connection grouping. [channel_host/grouping.py][channel-host-grouping-py] `clear_stale` illustrates why a group change needs special care. The current group identity can change with membership and reset its cursors. Use a stable installation and feed identity or require a supervised rebind. Do not assume two Slack sockets will both receive identical events.

1. **Acquire.** The Gateway reconciles approved rows against the live binding. One fenced reader generation holds the right to advance each cursor. A stale process cannot commit. Keep [event_stream.py][mcp-gateway-event-stream-py] `push_loop` for local sources. Expose the HTTP reader in [channel_host/shim.py][channel-host-shim-py] `EventsShim` through the same lifecycle. Share `read_frame` and `StreamPosition` from [channel_host/stream_frames.py][channel-host-stream-frames-py]. Never hand the events key to the harness.
2. **Verify and filter.** Preserve HTTP frame authentication and per-connection nonce checks, sender and workspace evidence, explicit route selection, echo suppression and bot-loop limits. Verify the binding and current matched rules. Derive the target from Crew state. Keep unauthenticated payload fields outside the trusted envelope.
3. **Commit.** Extend [events/local.py][events-local-py] `LocalEvents.take` so the checkpoint, occurrence receipt and frozen pending delivery commit together. For a filtered event, persist the decision before advancing. A retry uses the same bytes. Advance the channel server's acknowledged position only from committed state. Slack's earlier transport acknowledgement remains tied to the server journal.
4. **Deliver.** Reuse [portable_events/api.py][portable-events-api-py] `Port.send`, `claim`, `ack`, `release` and `park`. Key the receipt by installation, provider event namespace and stable occurrence ID, `bot_id` and semantic delivery purpose. Overlapping filters for one message produce one conversation delivery. Exclude chat, rule revision and reader generation from that key. A duplicate with disagreeing content is quarantined.
5. **Admit at use.** Before injection, check the `bot_id`, binding epoch, active grant, matching rule revision, expiry and intended audience for each event. A cancelled row may already have a queued delivery. Drop it with a recorded reason if no matching grant remains. For changed rules, replay only with a verified current match and compatible instruction, otherwise hold for review. Never combine authority across a batch.
6. **Handle control separately.** Preserve the poll-only `message.stop` check, thread matching and durable answered-stop receipts in `CursorStore`. Stop can overtake a held message without moving the message cursor. Do not delay it for a model, a daily wake budget or a full conversational batch. Rules never filter Stop or button events (§5.2). Recheck the issuer.

**Delivery guarantee.** Expect at-least-once delivery. The portable event limit is 32 KiB and its duplicate window is finite. The generic `McpSource` also keeps a bounded set of 256 seen IDs. Persist migration receipts through the longest supported replay and rollback window. Beyond that window, pause and reconcile uncertain positions. For an oversized message use a bounded reference with a fresh access check or record an explicit failure.

**Pressure and cost.** The existing generic default of 48 wakes per row per UTC day is a wake budget. Applying it as a Slack intake cap would lose context. Account separately for admitted events, pending bytes and model wakes across the Bot and binding. Coalesce compatible events, hold on backpressure, expose backlog age and show an explicit gap if the provider can no longer replay. Editing or recreating a rule must not reset the Bot budget.

### 5.6 Observe, remember and react

**Listening and replying are distinct choices.** “Only listen to mentions” is a server filter. “Read the channel but only reply when mentioned” admits eligible messages and constrains replies. When the provider cannot enforce the requested intake filter, explain the limitation. Do not broaden intake silently. How the Bot replies is out of scope (§1, Scope).

Within one authorized audience, multiple sources can feed the same main chat. Pass the provider's event payload, the approved instruction and an immutable origin reference separately. The model can infer who is being addressed, fetch a thread with permitted tools and decide where and how to reply. Today's channel reply grant (`reply_grant`) is kept as it is for a Bot read by its sender list. For a Bot read by its Slack listening rules, a message the rules delivered may get a text reply where it came from with no approval, a one-to-one DM let in by `"everyone"` and a channel heard only through an `"all"` entry included ([decision][reply-rule], which supersedes the [2026-12-26 entry][reply-old] in part). A model-selected thread cannot expand a subscription.

Use [memory_extraction_guidance.py][kiro-crew-memory-extraction-guidance-py] `guidance_block` and [history_consolidation_pass.py][kiro-crew-history-consolidation-pass-py] with `memory.extraction_instructions` to guide what survives from the transcript. Retain [memory_origin_gate.py][kiro-crew-memory-origin-gate-py] `gate_consolidation_lessons` checks. A consolidation prompt may select useful facts within allowed retention and audience boundaries. It cannot create grants, remove origin constraints or remember an event that never entered its input.

Later, evaluate a small model before injection for **wake now**, **defer** or **ignore**. It operates only on already admitted data. Keep security decisions, Stop and revocation deterministic. Measure missed relevant events, latency and cost against the main-model baseline. Explicitly design a separate authorized input if deferred events should ever enter memory.

### 5.7 One delegated change end to end

```mermaid
sequenceDiagram
    participant O as Owner
    participant B as Bot chat
    participant G as Gateway
    participant S as Slack MCP
    O->>B: Allow Michael one more channel for two hours
    B->>G: Propose a scoped grant
    G->>G: Verify issuer and subject, record deadline
    S->>G: Michael mentions Bot in an admitted channel
    G->>B: Deliver event with protected origin reference
    B->>G: Request a #incident entry, mentions
    G->>G: Authorize, reserve use and persist the entry
    G->>S: Apply the approved setting
    S-->>G: Reader ready
    G-->>B: Active entry and original expiry
    G->>G: At expiry, block queued and future deliveries
    G->>S: Remove the expired entry
```

If provider activation fails after the local commit, show the entry as pending or failed and retry it with its original deadline. A retry must never spend the grant again or open a second slot. Outbound notifications use the approved audience. The UI reads the result even while the Bot is asleep.

## 6. Implementation sequence

### 6.1 Code changes at the boundary

| Current entry point | Proposed change |
| --- | --- |
| `mcp_event_sink.answer`, `_target`, `_subscribe` and the owner settings handler | Resolve a verified principal and `bot_id` before passing a typed request to one service. Reject a forged Bot target. Retain session-scoped dispatch for legacy rows. |
| `McpSource._subscribe`, `rows`, `cancel`, `start`, `_may` and `keeps` | Use an explicit owner kind and binding for new rows in every lookup, recovery and permission check. Avoid changing the meaning of `made_by` for legacy rows. |
| `LocalEvents.put` and `take` | Add an expected revision check in the write transaction. Persist the consumed grant with its mutation, or use a recoverable reservation keyed by request ID if the stores differ. Fence checkpoint writes with the reader generation. |
| `EventHolders`, `ChannelHost._shim` and `SpecEventsShim` | Resolve a registered Bot binding in place of a live chat attachment for the new path. Let the runtime select one transport and reject a second reader for the same feed. |
| `BotInbox._decide`, `Batcher` and `deliver_to_session` | Validate delivery evidence before grouping. Keep channel-specific reply grants and Stop handling. |
| [_api_kirocrew_agents_create][create], [_delete_crew_member][remove] and `retire_stale_member_slot` | Issue a new `bot_id` on create and on adoption, and retire the old one on delete; never reuse it. A rename keeps it. Fail closed if retirement or ownership cannot be established. |
| `BotChannelsSection` and `bot_channels._gate` | Split connect from subscribe for opted-in bindings. Show the effective scope from the common service. Never translate an empty setting into the legacy empty-list wildcard. Everything is offered only as the explicit widest values (§5.2). |

### 6.2 Rollout order

Each row is a separate PR. Each step builds on the ones before it, so revert them newest first. Update the RFC metadata and affected module contracts with each merge. **Start P0, then P1 and P2.** P2 can proceed against P1's record shape. P3a is required and follows P2. P3 opens only once main shows this RFC accepted. P4 and P5 can progress in parallel after P3. No Slack user is switched by P0–P6.

| PR and dependency | Deliverable | Testable exit criteria | Safe stopping point |
| --- | --- | --- | --- |
| **P0 · Pin behavior** — none | Add sanitized fixtures for direct, shared, relay, DM, wildcard, history, Stop, restart and changed chat. Cover both retained and changed effective session keys. Record a reader inventory, event identity, cursor domains and verdict in proposed `docs/system-specs/modules/bot-subscription-parity.md`. Link the verdict from this RFC in that PR. | Fixtures reproduce the old routing and Trust matrix. Each possible reader and the point at which it acknowledges are named. Unknowns are recorded explicitly. | Tests and documentation only. |
| **P1 · Durable owner** — P0 | The owner of a new `to="bot"` row is the Bot's `bot_id`, persisted with the agent entry. It is unique by itself and never reused. A rename keeps it; create and adopt issue a new one. `member_id` stays the memory's id. Bot-scoped `list` and `cancel` go live for new `to="bot"` rows through today's tool path (`mcp_event_sink.answer`, `McpSource.rows` and `cancel`). The same call still names the same row: the row ID is derived as today, with the `bot_id` in place of the creating session. The fields live in the row's existing JSON, with no `user_version` bump, so a build without P1 still opens the store. Rows made before P1 keep today's session ownership and its gaps. | Store-level tests. Replace chat A with chat B for the same Bot: both list and cancel the row. Another Bot cannot list it. The same call twice names one row. Rename a Bot: it still lists its row. Delete a Bot and adopt its kept memory store: the adopting Bot gets a new `bot_id` and lists nothing. A build without P1 opens a P1 store. The test pins whose rows the per-maker row limit counts. | Revert P1 after P2 and P3. Pre-P1 rows are untouched. |
| **P2 · Authorized changes** — P1 | One decision function on the tool path that exists today, called for every change. Add `update` with an expected revision and compare-and-swap. A Bot-owned row changes only from the owner's trusted turn. A turn an event woke is refused. Session-owned rows keep today's rules. | An owner turn creates, updates and cancels a Bot-owned row. The same calls from an event-woken turn produce zero changes. A stale revision gets a conflict, and two concurrent edits yield one conflict. Session-owned rows behave as on main. | Revert P2 before P1. |
| **P2a · Expiry, approvals and delegation** — P1, P2 | Add expiry, owner notification, single-use approval and audit. Link a verified provider subject and let an authenticated owner grant one operation for a bounded time. Support revocation. The owner's grant is the approval: the delegate approves nothing, and never approves a knock (§5.2, version one). Not part of the current build. | Unknown issuer, changed arguments after approval, expired delegate and stale approval produce zero changes. Requests for #incident and #ops race for one use. One commits. Retrying the winner gives the same rule. An unrelated actor and a forwarded quote both fail. | Disable new grants. Keep expiry and revocation enforcement. |
| **P3a · Channels UI (required)** — P2 | A new tab on the Bot profile named **Channels**: one row per chat app connection, and a row opens its own page. Its pages read and change the same records through P2's decision function. Without it the owner cannot add or change who may change a subscription. The bot channel settings code (`bot_channels.py`) today writes only Slack channel config. | A settings edit and a tool call give the same verdict. A change made in one appears in the other. A new connection shows that it hears nothing and receives zero messages, including DMs. Open knocks appear here once P5a lands. | Hide the tab. Records stay. |
| **P3 · Event-only binding** — P1, P2, this RFC accepted on main | Two PRs. **First:** split `events/mcp_source.py` by responsibility, then add the binding record (`events/bot_bindings.py`) behind `mcp_gateway.event_subscriptions.bot_bindings`, default off. The owner's own `subscribe` is the approval: it pins the `bot_id`, the server, fingerprints of its command and env (never env values), the event types and each type's `events/list` schema, checked at every start and before every poll. The test source is a configured stdio server (`test/fake_pool_mcp_server.py` in events mode), not a watch pattern and not an `OWNED_TARGETS` entry. This PR alone does not separate listening from tools: the holder still runs on the Bot's own chat, which mounts the server, so the switch-off of its tools is agent configuration (`disabledTools`), not something the binding enforces. **Second:** move the holder key (`Holders.ensure` in `McpSource._resume` and `_subscribe`), the policy subject (`_permitted` in `McpSource._may` and `_resume_verdict`) and the daemon Register (`owned_register` in `mcp_gateway/owned_targets.py`) from the creating session to the binding, and add Bot-scoped discovery, so the Bot's chat need not have the server at all. | With the harness stopped, restart the Gateway. The same Bot in a new chat can manage an existing authorized subscription. A changed command, env or schema pauses it with zero wakes; a subscribe does not approve the change again. No account check: the test source has none. First PR: the Bot's chat, with `emit_update` switched off, subscribes and cannot call it, and a binding adds no tool, mount or grant. Second PR: the Bot's chat lacks the server's action tools because it does not mount the server. Self subscriptions remain compatible. | Switch off. Cancel the Bot's rows on the server to remove the binding. Revert the second PR before the first, and P3 before P2. |
| **P4 · Durable delivery** — P3 | Extend the transaction and Inbox with receipts, fencing, per-event authorization and stale-delivery handling. | Crash before and after commit, send and acknowledgement. A replay creates one logical delivery within the supported window. Cancel after queueing produces no wake. A mixed batch cannot use owner authority for a guest. | Disable the new consumer and retain pending records. |
| **P5 · Slack listening rules** — P3, Q1 for single-entry changes | The §5.2 rules themselves run first in the existing Slack reader, ahead of this row and of P3, on a Bot's own app (direct or shared, never the relay), behind the default-off switch `channel_servers.slack_listen_rules` ([#63728](https://github.com/kirodotdev/KiroCrew/issues/63728)): no binding. What is left here is the binding: expose Slack's filters and HTTP transport through a registered binding with the §5.2 rules. Keep channel proofs, control and reply behavior. Persist followed threads. Render a read-only effective-scope preview. | Direct, shared and relay fixtures match P0 for routing. A new connection hears nothing. DMs from `"everyone"`, chosen people and `"nobody"`; channels `"none"`, chosen and `"all"`, each `"mentions"` or `"all_messages"`; the widest values hear what today's unfiltered connection hears. Everyone includes other bots up to the bot turn limit. `"mentions"` takes a direct mention and a reply in a followed thread, also after a restart, and drops the thread 7 days after the last mention or Bot post. Stop, button and title events pass every setting. Edits and deletes are not delivered. A missing or invalid value, and an option a relay cannot serve, are refused. No second socket opens. A held message can still be stopped. | Test adapter only. Keep the production shim. |
| **P5a · Knocks** — P5, P2a | Drop a blocked DM or mention and tell the Bot who knocked, where and when, never the text. Supply the able-to-approve list; version one lists only the owner. Approve by a click in Crew or the owner's words. Combine repeat knocks, remember refusals, show open knocks in the Channels tab, and send the blocked person one short private line. | A blocked message never reaches the Bot. One person and place gives one notice however often they knock. The Bot cannot approve, and a click from anyone off the list changes nothing. A refused knock stays refused. A display name never decides anything. | Stop sending notices; blocked messages stay dropped. |
| **P5b · Approve in Slack** — P5a, an approver right added to rfc-slack-shared-roles.md | Version two of knocks: a person with that approver right approves inside Slack. | An approver can only let messages in: the change adds a DM person or a channel entry and nothing else. An approver cannot give permissions or name another approver. A click from someone without the right changes nothing. | Turn Slack approval off; owner approval in Crew keeps working. |
| **P6 · Compare** — P4, P5 | Feed the new evaluator a read-only copy of the existing reader's verified frames and fixture replays. Compare routes, matches, evidence, Stop and wake decisions. | Zero unexplained differences across P0 and the agreed canary sample. Zero shadow wakes, replies, remote acknowledgements, persistent memory writes or subscription mutations. Explain intended Trust differences to the owner. | Remove the comparison tap. |
| **P7 · Cut over one installation** — P2a, P3a, P6, Q2 and Q3 | Add owner review, fenced handoff and rollback for one direct, isolated Slack installation. Enable editing for settings the §5.2 rules can say exactly. | No setup gets wider at cutover: a setup with no exact §5.2 equal, such as only one person in one channel, keeps working unchanged until the owner edits it. The cutover gives nobody more authority than before it: the same people can change subscriptions, and each sender's Trust and grants are equal or narrower. Reply rights are the one recorded exception ([decision][reply-rule]): a text reply where a delivered message came from needs no approval under the rules, so a DM let in by `"everyone"` and a channel heard only through `"all"`, which ask first today, no longer ask. Owner explicitly approves scope, Trust and reply differences. A restart and rollback drill shows no missing fixture IDs, duplicate deliveries, new authority or stale wakes. Revoke a queued grant during the drill. | Restore the fenced legacy reader under §7 or pause safely. |
| **P8 · Prove portability** — P4, independent of P7 | Migrate one additional approved source such as a WeCom test binding through the same API and delivery path. | Its own schema drives discovery and filters. No Slack fields appear in core. Unverified identity cannot change a subscription as the owner. | Disable this binding independently. |
| **P9 · Expand and retire** — P7, P8 | Exercise shared-app regrouping and relay separately. Migrate one reviewed group at a time. Remove only the reader branches with no remaining owners. | Group membership changes preserve routing and position or explicitly block. No active consumer depends on a removed branch. The agreed rollback window has elapsed. | Keep compatibility adapters until each consumer qualifies. |

A pre-injection model, team principals and broader natural-language interpretation can ship independently after their respective enforcement boundaries exist. None is required to prove the first Bot-owned subscription.

## 7. Compatibility, cutover and rollback

[sections_mcp_events.py][config-sections-mcp-events-py] `McpEventSubscriptionsConfig` defaults to off, requires `channel_servers.wakes` and is read at startup. Leave existing defaults, `slack_v2`, `mcp_events` and auto-subscription behavior alone. Introduce an explicit per-installation migration state under an opt-in Bot subscription feature. A disabled prerequisite pauses a migrated source and reports why. It must never implicitly enable an older, broader listener.

| State | Authoritative input | Reader with side effects |
| --- | --- | --- |
| Legacy | Existing config and cursors | Existing channel shim |
| Compare | Existing config, proposed mapping read-only | Existing shim alone. Candidate evaluates copied frames only. |
| Handoff | Frozen revision, checkpoint and durable pending work | Neither may commit new work until the next generation is fenced in. |
| Active | Approved binding plus Bot-owned subscriptions | Shared runtime with channel transport |
| Paused | Last committed state and audit | No conversation delivery. Authorized recovery remains available. |

**New installation.** Start hearing nothing: `direct_messages: "nobody"` and `channels: "none"`. Treat legacy empty lists only through the migration mapping. Disabling the new feature cannot select the legacy wildcard path.

**The rules form on disk.** An entry in the rules form stores them under `listen` beside `allow_senders: []` and `allow_conversations: ["listen:<bot>"]`, a conversation id no chat app has. A build that does not read `listen` (an older one, or this one with `channel_servers.slack_listen_rules` off) therefore reads an entry that hears nobody and claims no real conversation: on a shared connection it neither takes nor blocks another Bot's traffic. An entry with `listen` beside any other stored list is refused at save and read as hearing nobody.

**Import.** Preview effective scope for channel IDs, DMs, sender lists, wildcard humans and bots, shared routes, reply rights, Trust, outstanding delegations and wake limits. Treat a generic `to="bot"` row as session-owned until the owner explicitly adopts it. Never infer ownership from the target alone. Map today's routing as pinned in the [parity doc][parity] "Slack routing" table. **A setup never gets wider at cutover**, except the text reply the [decision][reply-rule] allows, and everyone in a listed channel being heard (owner ruling, 2027-01-01). Today a `*` sender's message gets the reply with no approval only in a channel the list names, never in a one-to-one DM. So the rows below that import `*` as `"everyone"` DMs or as a `"channel": "all"` entry let the Bot reply with no approval where it asks today.

**The move happens at read** (owner ruling, 2027-01-01, [#63728](https://github.com/kirodotdev/KiroCrew/issues/63728)). With `channel_servers.slack_listen_rules` on, a Slack entry of a Bot's own app that stores no `listen` is read by the rules below each time it is read (`listening.from_legacy`). Nothing is written: the stored entry is rewritten only when the owner next saves it in the rules form (`bot_channels_listen.store_listen_rules`), so an untouched Bot still works on an older build. That write keeps the Trust the lists gave, frozen and signed beside the rules (`listen_trust`): it only narrows when the rules do, and a person or channel taken off and added back gets none. With the switch off everything reads as on main. The rules have no choice of people inside a channel, and none is added or reserved: a listed channel hears everyone in it.

| Today | Read as |
| --- | --- |
| Direct, empty channel list, `*` (named people beside `*` too) | `direct_messages: "everyone"`, `channels: [{"channel": "all", "hear": "all_messages"}]` |
| Direct, listed channels, `*` | `direct_messages: "everyone"`, an `"all_messages"` entry per listed channel |
| Direct, listed channels, named people | `direct_messages`: those people; an `"all_messages"` entry per listed channel, where everyone is heard |
| Direct, empty channel list, named people | Not moved yet: read by its lists as today. The rules would hear them in no channel, so the move waits for the let-in that tells the owner who was turned away |
| Shared, no list | As direct: `"all"` is what no other Bot names; the DMs it takes today |
| Shared, listed channels | An `"all_messages"` entry per listed channel, `direct_messages: "nobody"`: DMs stay with the Bot that takes them today |
| Relay | Not moved: read by its lists as today |
| Empty sender list | Not moved: its lists hear nobody, as `direct_messages: "nobody"`, `channels: "none"` would |
| A list the rules cannot name (an id they refuse; a DM id listed on a shared connection) | Not moved: read by its lists as today |
| An entry already in the rules form (`listen`) | The same fields, as they are |

Every moved channel entry is `"all_messages"`, since today's lists filter no mentions. A group DM a non-empty list did not name is not heard, as today, whoever writes: every write keeps it so, with every channel taken off too. One the list named stays heard as that channel while the channel is named. With no list, group DMs follow the DM rule (a mention by someone who may DM the Bot, or a thread it follows), narrower than today for `*`. Named people beside listed channels are wider than today in one case, the owner ruling above: everyone in a listed channel is heard, with no Trust, and the text reply to them needs no approval. The move adds no Trust and keeps what the stored lists give: a named person keeps it; `*`'s stays only in the conversations the list names (a group DM it names included), never in a DM, and a channel added to the rules later gets none; someone newly heard in a channel gets none. On a shared connection each Bot keeps the DMs and conversations it takes today, so a group that saves today still saves. Preserve the legacy row and migration mapping as inactive rollback state. Resolve duplicate sources and refuse ambiguous identity or incompatible filters.

**Switch.** Freeze edits, maintain the existing provider journal, fence the old reader, drain or transfer held messages, pending outbox entries and answered Stop receipts, and persist the handoff checkpoint. Start the new generation from that position. Test a crash at every boundary. Resume edits only after reconciling occurrence IDs, pending work and permissions. Switch all consumers sharing a connection together once shared mode is supported.

**Reverse.** Fence the new generation. Transfer the current checkpoint, receipts and pending work back using the same protocol. Restore only an equivalent or narrower scope with current revocations. Never restore wider Trust, an expired delegation or a stale configuration from a snapshot. If old code cannot enforce the effective policy, remain paused and notify the owner. Rollback cannot recall messages already shown to the model.

## 8. Verification and operational safety

The suites below are regression anchors at the pinned revision. The new assertions are implementation requirements. This RFC reports no passing rollout tests.

| Area | Extend existing suites | New assertions |
| --- | --- | --- |
| Setup and identity | [BotChannelsSection.test.tsx][ui-tests], [test_member_memory_adopt.py][adopt-tests] | No delivery on connect. Same rule appears through both entry points. Adopted memory restores no prior grant, queued item or active listener. |
| Durable state and ownership | [test_events_local.py][test-test-events-local-py], [test_events_mcp_source.py][test-test-events-mcp-source-py], [test_events_subscribe_tool.py][test-test-events-subscribe-tool-py] | Chat replacement, delete and recreate, conflicting edits, tombstone retention, one-thread concurrent use and queued revocation |
| Approved bindings | [test_mcp_owned_targets.py][test-test-mcp-owned-targets-py], [test_monitor_watch_events.py][test-test-monitor-watch-events-py], [test_channel_host_auto_events.py][test-test-channel-host-auto-events-py] | Discovery with no tool grant, denied replacement, no native or automatic duplicate |
| Push, retry and Inbox | [test_mcp_events_push_gateway.py][e2e-test-mcp-events-push-gateway-py], [test_mcp_event_stream.py][test-test-mcp-event-stream-py], [test_bot_inbox.py][test-test-bot-inbox-py] | Crash matrix, exhausted budget, full Inbox, oversized payload, stale reader, mixed sender batch |
| Slack source and sharing | [test_channel_slack_server.py][channel-slack-test-channel-slack-server-py], [test_channel_host_grouping.py][test-test-channel-host-grouping-py], [test_channel_host_shared_connection.py][test-test-channel-host-shared-connection-py] | One active connection, DM and fallback parity, no fan-out on regroup, explicit gap on uncertain cursor |
| Proof, control and reply | [test_channel_host_stream_mac.py][test-test-channel-host-stream-mac-py], [test_channel_host_held_wait.py][test-test-channel-host-held-wait-py], [test_channel_host_owner_turn.py][test-test-channel-host-owner-turn-py], [test_channel_reply_grant.py][test-test-channel-reply-grant-py] | Distinguish fresh post, Slack retry, live backfill and disk replay. Stop overtakes waiting messages. Private replies stay scoped. |
| Authorization and memory | [test_slack_permission_store.py][test-test-slack-permission-store-py], [test_owner_action_grant_cards_and_routes.py][test-test-owner-action-grant-cards-and-routes-py], [test_memory_origin_gate.py][test-test-memory-origin-gate-py] | Approval replay, guest quoting owner, expiry while a change is applied, invalid delegation, no cross-audience recall or grant from memory |

Track accepted, filtered, parked, delivered and suppressed occurrences by reason. Track oldest pending age, cursor lag, active readers per source, duplicate suppression, approval outcomes, stale grants, control latency and wake cost. Correlate opaque request, receipt and subscription IDs. Keep raw message bodies, keys and full identity claims out of operational logs. Restrict access and retention for the separate authorization record.

Automatically pause a canary on an unexplained routing difference, duplicate delivery, unauthorized subscription change, missing receipt or Stop failure. Alert the owner with the affected binding, last known checkpoint and recovery action.

## 9. Alternatives considered

| Alternative | Reason to decline |
| --- | --- |
| Maintain a separate listener and subscription store for each provider | Duplicates policy, restart ownership and tooling. Channel-specific setup and diagnostics can use the shared records. |
| Mount every action tool to receive an event | Exposes unrelated capabilities and ties listening to the chat’s tool configuration. |
| Send Slack V2 events through today's generic wake path unchanged | Loses channel proofs, priority Stop and scoped replies. The wake budget also has different semantics. |
| Require all providers to adopt one conversation and filter schema | Forces Crew to anticipate every platform's thread and identity model. Pass through provider payloads and verify privileged identity claims at a trusted boundary. |
| Trust a prompt or a shared approval mode for the entire chat | A mixed conversation needs evidence for the exact subscription change and its requester. |

## 10. Decisions before rollout

| Decision | Recommended default | Blocks |
| --- | --- | --- |
| **Q1. Can the Slack adapter switch filters at a known boundary and identify the matching channel entry?** | Limit the first adapter to whole-setting changes per Bot feed until it proves stable cursor and match semantics. Adding one temporary entry, as in §2, needs this support. | P5 expanded filters only |
| **Q2. How do migrated bindings change inherited Trust?** | Separate delivery from authority. Obtain maintainer agreement for the updated policy and owner acceptance of the effective changes. Retain current behavior for unconverted Bots. | P7 |
| **Q3. What replay window and operational thresholds can we support?** | Measure provider retention, receipt lifetime, a representative traffic window and Stop latency in P0. Require zero unexplained differences and a restart and rollback drill. Hold migration if replay cannot be bounded. | P7 |

**First PR.** Capture the current routing, identity and acknowledgement behavior described in §3, including the two key-reuse cases. Keep production paths unchanged. Record the results in the P0 parity document.

**First demo at P3.** From the Bot's authorized main chat, add a listener to an approved test source with no action tools. Stop the harness, restart the Gateway and open the same Bot under a different effective chat key. Verify that the rule is still visible and manageable. Another Bot must fail to inspect or cancel the active rule without learning whether it exists. Cancel from the original Bot's new chat and verify the tombstone survives a restart. Delete a Bot that holds a rule and create one that adopts its kept memory store. The adopting Bot cannot list or cancel the old rule and gets no wake from it.

[live]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/decisions/2026-12-20-a-slack-message-a-channel-server-read-from-slack-in-its-current-run-is-proven-live.md
[reply-rule]: https://github.com/kirodotdev/KiroCrew/blob/3f9d4d1dc80ad92a643746e367c146c42677e665/docs/decisions/2027-01-01-a-message-a-bots-slack-listening-rules-delivered-may-get-a-text-reply-with-no-approval.md
[reply-old]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/decisions/2026-12-26-a-text-reply-where-a-message-came-from-needs-no-approval.md
[listed]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/decisions/2026-12-21-a-listed-id-a-bots-included-and-everyone-in-a-listed-channel-under-star-follow-a-slack-bots-trust.md
[parity]: https://github.com/kirodotdev/KiroCrew/blob/2270c931f7df4625cc1fbcb38ede3843d6b46676/docs/system-specs/modules/bot-subscription-parity.md#slack-routing
[cards]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md
[request-for-change-rfc-mcp-events-md]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/request-for-change/rfc-mcp-events.md
[modules-channel-host-md]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/docs/system-specs/modules/channel-host.md
[kirocrew-channel-slack-socket-feed-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_slack/socket_feed.py
[kirocrew-channel-slack-server-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_slack/server.py
[kirocrew-channel-kit-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_kit/events.py
[kirocrew-channel-kit-inbox-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_kit/inbox_events.py
[channel-host-host-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/host.py
[catalog-automation-subscribe-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mcp_tools/catalog/automation_subscribe.py
[catalog-automation-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mcp_tools/catalog/automation.py
[dashboard-mcp-event-sink-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/mcp_event_sink.py
[mcp-gateway-event-holder-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mcp_gateway/event_holder.py
[events-mcp-source-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/events/mcp_source.py
[channel-host-bot-inbox-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/bot_inbox.py
[channel-host-wake-batch-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/wake_batch.py
[channel-host-auto-boot-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/auto_boot.py
[channel-host-shim-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/shim.py
[slack-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/slack/events.py
[members-slackchannelmanifest-ts]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/website/src/pages/members/slackChannelManifest.ts
[members-botchannelssection-tsx]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/website/src/pages/members/BotChannelsSection.tsx
[channel-host-settings-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/settings.py
[kirocrew-channel-kit-inbox-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_kit/inbox.py
[channel-host-boot-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/boot.py
[kiro-crew-mate-worker-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mate_worker.py
[agent-materialization-service-agents-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/agent_materialization/service_agents.py
[channel-host-bot-grant-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/bot_grant.py
[channel-host-connect-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/connect.py
[kirocrew-channel-kit-guard-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kirocrew_channel_kit/guard.py
[kiro-crew-bot-chat-app-tools-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/bot_chat_app_tools.py
[mcp-gateway-owned-targets-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mcp_gateway/owned_targets.py
[dashboard-mcp-owned-watch-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/mcp_owned_watch.py
[events-mcp-watch-rows-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/events/mcp_watch_rows.py
[handlers-bot-channels-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/handlers/bot_channels.py
[slack-permission-store-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/slack/permission_store.py
[slack-sender-label-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/slack/sender_label.py
[slack-permission-cards-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/slack/permission_cards.py
[owner-actions-grants-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/owner_actions/grants.py
[channel-host-deliver-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/deliver.py
[channel-host-grouping-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/grouping.py
[mcp-gateway-event-stream-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/mcp_gateway/event_stream.py
[channel-host-stream-frames-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/channel_host/stream_frames.py
[events-local-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/events/local.py
[portable-events-api-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/portable_events/api.py
[kiro-crew-memory-extraction-guidance-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/memory_extraction_guidance.py
[kiro-crew-history-consolidation-pass-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/history_consolidation_pass.py
[kiro-crew-memory-origin-gate-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/memory_origin_gate.py
[config-sections-mcp-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/config/sections_mcp_events.py
[test-test-events-local-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_events_local.py
[test-test-events-mcp-source-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_events_mcp_source.py
[test-test-events-subscribe-tool-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_events_subscribe_tool.py
[test-test-mcp-owned-targets-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_mcp_owned_targets.py
[test-test-monitor-watch-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_monitor_watch_events.py
[test-test-channel-host-auto-events-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_auto_events.py
[e2e-test-mcp-events-push-gateway-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/e2e/test_mcp_events_push_gateway.py
[test-test-mcp-event-stream-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_mcp_event_stream.py
[test-test-bot-inbox-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_bot_inbox.py
[channel-slack-test-channel-slack-server-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/channel_slack/test_channel_slack_server.py
[test-test-channel-host-grouping-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_grouping.py
[test-test-channel-host-shared-connection-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_shared_connection.py
[test-test-channel-host-stream-mac-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_stream_mac.py
[test-test-channel-host-held-wait-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_held_wait.py
[test-test-channel-host-owner-turn-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_host_owner_turn.py
[test-test-channel-reply-grant-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_channel_reply_grant.py
[test-test-slack-permission-store-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_slack_permission_store.py
[test-test-owner-action-grant-cards-and-routes-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_owner_action_grant_cards_and_routes.py
[test-test-memory-origin-gate-py]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_memory_origin_gate.py
[slots]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/chat_utils_slots.py
[threads]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/handlers/members_thread.py
[slug]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/members_parts/member_space.py
[allocate]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/memory_stores.py
[adopt]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/member_memory_adopt.py
[create]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/agent_admin/crew_records.py
[remove]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/src/kiro_crew/dashboard/agent_admin/crew_removal.py
[ui-tests]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/website/src/pages/members/BotChannelsSection.test.tsx
[adopt-tests]: https://github.com/kirodotdev/KiroCrew/blob/2f858c4f6bcec07447552c172a707f5adecf3725/test/test_member_memory_adopt.py
[main]: https://github.com/kirodotdev/KiroCrew/commit/2f858c4f6bcec07447552c172a707f5adecf3725
[events-spec]: https://modelcontextprotocol.io/extensions/events/overview
