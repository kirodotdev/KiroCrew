---
title: Slack channels reach a team Crew through the Kiro relay, on the Crew's own Slack path
summary: "The contract for Slack channels reaching a team Crew through the Kiro relay: feature word `svc.slack`, frame field `service` set only by the relay, `POST /slack/events` answered 2xx at once, `slack.transport` set to `socket` (default) or `relay`, the delivery and method tables, the native owner and `slack.shared_access` rules, and (§8) a Bot's own Slack connection going through the Relay in relay mode. K1 (events) and K2 (answers) are on main (`slack/relay_inbound.py`, `slack/web_api.py`); §8 is not built yet. Answers [#39154](https://github.com/kirodotdev/KiroCrew/issues/39154). Verified at `c66e09b0e5`"
status: in-progress
author: zejiangg (drafted with an agent session)
created: 2026-12-12
last-audited: 2026-12-12
audited-at: c66e09b0e5
doc-pr: null
implementation-prs: [51556, 51573, 56335]
tracking-issues: [39154]
supersedes: [rfc-slack-unified-app-relay.md]
superseded-by: []
---

# RFC: Slack channels reach a team Crew through the Kiro relay

Status: in progress. K1, the events half, and K2, answers through the Relay ([Migration plan](#migration-plan)), are on main. `slack.transport` is a setting, `socket` by default or `relay`, read at start-up (`config/sections_slack.py`). In relay mode the relay client offers `svc.slack` (`relay_client/provider.py`), the Slack door (`slack/relay_inbound.py`) takes the events, and every Slack Web API client calls the Relay's answer door on the host token (`slack/web_api.py`). The frame sorting (`relay_client/services.py`), `events.dispatch_envelope` and `events.prepare_slack` are in. It fixes the contract the Kiro relay ("the Relay") and Kiro Crew build against, so both sides can be built and reviewed against one text. It replaces the grant design of [rfc-slack-unified-app-relay.md](rfc-slack-unified-app-relay.md) (see [What this replaces](#what-this-replaces)) and answers [#39154](https://github.com/kirodotdev/KiroCrew/issues/39154). Every Kiro Crew reference below was read at `c66e09b0e5`. The Relay is operated outside this repository; its behaviour below was read from its source on 2026-12-12 and is described, not linked.

## Summary

Today each Crew that talks to Slack has its own Slack app and opens its own Socket Mode connection with its own bot token. This RFC adds a second, optional way in for **team Crews**: **one shared Slack app whose events land on the Relay**. A Relay operator maps a Slack channel to one team Crew. A message in that channel reaches that Crew as a **service frame** on the host connection the Crew already holds. The Crew feeds it into **the same Slack code it runs today**: the same event sorting, the same session per thread, the same access rules, the same turn. Its answers go back out through the Relay, which holds the shared bot token. No Crew holds a Slack token.

A Crew opts in with one setting, `slack.transport: relay`. The default stays `socket`, which is today's behaviour, line for line.

Version 1 carries channel messages, mentions and button clicks in a message. It does not carry files, modals, the Home tab, direct messages, slash commands, lookup by email, the channel list or the code-channel calls.

### Decisions

Recorded 2026-12-12 by the author:

1. **Team Crews and channels, not personal Crews and DMs.** One channel maps to one team Crew. A Relay operator writes the mapping. No person pairs a Slack account with a Crew.
2. **Native behaviour, with tools.** A relayed message runs the same turn a message from the Crew's own Slack app runs, tools included. It is not a guest turn.
3. **Native access rules.** Only the Crew's owner (`KIROCREW_OWNER_ID`) and the people in `slack.shared_access` can start a turn. `is_open_channel` stays closed. This differs from the replaced RFC's §7 on purpose ([§6](#6-who-may-drive-the-crew)).
4. **The Relay answers Slack.** The shared bot token and the signing secret stay in the Relay. The Crew calls the Relay's answer door with the host token it already has.
5. **The Crew trusts a frame field, never a spelling.** A frame is a service frame only when it carries the `service` field, which only the Relay sets. The caller string `svc:slack:<team>:<channel>` is for display.

## Motivation

### Current state

- Slack in Kiro Crew is one Slack app per Crew, over Socket Mode, with that Crew's bot and app tokens (`init_socket_mode` in `src/kiro_crew/slack/events.py`). Without `KIROCREW_OWNER_ID` the gateway refuses to connect (same function). The module spec says "no public URL exposed" (`docs/system-specs/modules/slack-gateway.md`).
- Each envelope from Socket Mode goes to `_on_event` (a closure inside `init_socket_mode`). After the inbound admit (`admit_inbound_callback`) and the ack, it sorts the envelope: button clicks to `dispatch` in `src/kiro_crew/slack/interactions.py`, messages and mentions through trusted-bot admission and subtype filters to `_route_message` (`src/kiro_crew/slack/events.py`). The team is the envelope's outer `team_id`, never the event's.
- `_route_message` runs the access rules (`is_owner`, `is_shared_user` in `src/kiro_crew/slack/handler_runtime/access.py`), the channel mode (off, mention, review, observe), the channel allow list (`channel_refusal` in `src/kiro_crew/slack/channel_policy.py`, reading `channels.posture.slack.allowed_channel_ids`), and drops a repeated message by its time stamp (`SeenCache` in `src/kiro_crew/slack/events_inbound.py`). A person who is neither owner nor shared user gets one ephemeral "not authorized" and no turn.
- `is_open_channel` returns `False` unconditionally: "Open channels are disabled".
- The session key is the thread time stamp, or the message time stamp for a top-level message. It holds neither team nor channel, so a Crew serves one workspace.
- Every Slack call goes through `SlackClientOps`; the real one is `RealSlackClient` in `src/kiro_crew/slack/client.py`, an `AsyncWebClient` with the Crew's bot token. Its only retry handler retries connection set-up; a `429` is not retried.
- A Crew with Remote Control on holds a host connection to the Relay (`src/kiro_crew/relay_client/`). The features it offers in `hello` are `OFFERED_FEATURES` in `src/kiro_crew/relay_client/protocol.py`; none is about Slack.
- A request frame becomes a `RelayedRequest` (`src/kiro_crew/relay_client/ingress.py`) in `HttpStream._open` (`src/kiro_crew/relay_client/streams.py`) and goes to the dashboard over loopback. The frame's `service` field is not read and `_check_request` (`protocol.py`) does not check it.
- On a team Crew, `HostBinding.caller_for` (`src/kiro_crew/dashboard/kiro_relay/caller.py`) makes any well-formed caller id a teammate, and `USER_ID_RE` in `protocol.py` allows `:`. So a frame whose user is `svc:slack:T:C` would today be served as a teammate. Nothing sends one today, because the Relay sends service frames only to a Crew that offered the matching feature, and no Crew offers it.
- `slack.transport` does not exist in `src/kiro_crew/config/sections_slack.py`.

### What the Relay already does

Read from the Relay's source; built there and switched on only on test stages. Kiro Crew is the other half.

- A **service caller** kind on the hop between Relay tasks, separate from people. Its display spelling is `svc:<source>:<id>:<id>`.
- A `request` frame may carry an optional `service` field naming the source. Only the Relay task that holds the Crew's host connection writes it, and only for a service caller. A person's request never carries it.
- A Crew agrees to a source by offering the feature word `svc.<source>` in `hello`; the Relay echoes the agreed words in `ready`. The Relay sends a service frame only to a **team Crew of the external class** whose connection agreed that source. Personal and internal Crews are refused.
- A Slack door on its own host name, `slack.<client suffix>` of one Region per stage. It checks the Slack signature over the raw body and a 5-minute time window, sorts the delivery with the delivery table ([§3](#3-the-delivery-table)), looks the channel up in a mapping only operators write, and forwards to the mapped Crew.
- An answer door on the same name, `POST /api/<method>`, that checks the Crew's host token, the method table ([§4](#4-the-method-table)) and that the channel is mapped to that same Crew, then calls Slack with the shared bot token.

### Problem

1. A team that wants its team Crew in a Slack channel must build, approve and run a Slack app of its own, and someone must hold and paste its tokens.
2. The design in [rfc-slack-unified-app-relay.md](rfc-slack-unified-app-relay.md) answers a different need (a person's DMs to a personal Crew, as a tool-less guest) and is not what teams asked for: they want the bot in a channel, with the Crew's normal behaviour.
3. The Relay's half exists, but there is no agreed contract text for the Crew's half: the feature word, the frame field, the door path, the answer deadline, and which Slack calls work.

## Goals

- A team Crew answers in a mapped Slack channel exactly as it would with its own Slack app, for messages, mentions and buttons in messages.
- No Crew holds a Slack token. The Crew opens no inbound port.
- A frame without the `service` field is handled exactly as today. A Crew in `socket` mode is unchanged.
- Who may drive the Crew from Slack is decided by the same code and settings as today.
- Every Slack feature that cannot work through the Relay in version 1 fails cleanly and says so, instead of breaking a turn.

## Non-goals

- Personal Crews, direct messages and pairing a Slack account with a Crew (the replaced grant design).
- Files and images in or out, modals, the Home tab, slash commands, lookup by email, the channel list, code channels.
- A second Slack workspace per shared app, and Enterprise Grid org-wide installs (open question 1).
- How an operator maps a channel, the Relay's storage, its caps per Crew, its alarms and its roll-out. Those are the Relay's, outside this repository.
- Any change to the Kiro control plane.

## Design

### 1. The path

```mermaid
sequenceDiagram
    autonumber
    participant S as Slack
    participant G as Relay Slack door
    participant H as Relay task holding the host connection
    participant C as Team Crew (slack.transport: relay)
    C->>H: hello, features include svc.slack
    H-->>C: ready, features include svc.slack
    S->>G: POST /events or /interactivity, signed
    G->>G: signature + 5 min window; delivery table; channel row -> Crew
    G->>H: service forward, caller svc:slack:<team>:<channel>
    H->>H: team Crew, external class, agreed svc.slack
    H->>C: request frame, service = "slack", POST /slack/events
    C-->>H: 2xx at once
    H-->>G: delivered
    G-->>S: 200
    C->>C: native Slack sorting, access, session, turn
    C->>G: POST https://slack.<client suffix>/api/chat.postMessage, host token
    G->>G: method table; channel row names this Crew
    G->>S: same call with the shared bot token
```

The answer is its own call, not the response to the frame. A Crew also posts when nobody asked (a scheduled job, a finished build), and that uses the same answer door.

### 2. The frame contract

| Item | Value |
|---|---|
| Feature word | `svc.slack`. Offered in `hello` only when `slack.transport` is `relay`. The Crew treats `svc.slack` as agreed only when `ready` echoes it |
| Frame field | `service`, a string matching `^[a-z][a-z0-9-]{0,27}$`. Set only by the Relay. On a service frame its value is `slack` |
| Caller (`user`) | `svc:slack:<team id>:<channel id>`. For display and for one consistency check (below). Never used to decide that a frame is a service frame |
| Method and path | `POST /slack/events`, for both events and button clicks |
| Headers | None from Slack: no signature, no retry count |
| Access token, email, name | Absent |
| Body, event | The Slack Events API envelope as Slack signed it: `type: "event_callback"`, `team_id`, `api_app_id`, `event_id`, `event`, `authorizations`, and `enterprise_id` on Enterprise Grid |
| Body, button click | The `block_actions` payload as JSON (the Relay decodes Slack's `payload=` form field) |

The Relay's own Slack-facing paths are `/events` and `/interactivity` on its Slack name, which is where the shared app's Request URLs point. Both reach the Crew on the one path `/slack/events`; the body's `type` (`event_callback` or `block_actions`) tells them apart. That mirrors Socket Mode, where both arrive on one connection.

**How the Crew sorts a frame.** In the relay client, before the frame becomes a `RelayedRequest`, so a service frame never reaches the dashboard's HTTP routes and a person's request never reaches the Slack door:

| Frame | Crew |
|---|---|
| No `service` field | Exactly as today: loopback to the dashboard, `caller_for` as today. A `user` that starts with `svc:` changes nothing |
| `service` is not a valid source name | Frame error, as for any malformed frame |
| `service` is `slack`, `svc.slack` agreed, `POST /slack/events`, no access token | The Slack door (below) |
| `service` is `slack` but `svc.slack` not agreed, or another path or method, or an access token present | Refused with 403. Not passed to the dashboard |
| `service` is any other value | Refused with 403 and one security-log line. Not treated as Slack, not passed to the dashboard. A later source gets its own handler and its own RFC amendment |

**The Crew's Slack door.**

1. Reads the whole body, capped at the Relay's body cap (256 KiB).
2. Parses it as JSON. Reads team and channel from the fields the delivery table names. They must equal the two ids in the frame's `user`; otherwise 400.
3. Runs the inbound admit (`admit_inbound_callback`), as Socket Mode does before it acks. If it refuses (for example during an update restart), answers 503 so the Relay has Slack send the event again.
4. **Answers 2xx at once**, then runs the rest as a background task, the way Socket Mode acks first. The Relay waits about 2 seconds for this answer and then gives Slack its 200 anyway. An event the Crew answers late and then fails is lost; the Relay counts it, and no one resends it.
5. Hands the envelope to the same function Socket Mode's `_on_event` calls after its ack. K1 moves that part of `_on_event` into one function both paths call, with no change in what it does.

Repeats: Slack retries a delivery that gets no 2xx within 3 seconds. Messages are already dropped by time stamp (`SeenCache`). Button clicks have no repeat guard today; K1 adds one keyed on the action, in both modes.

### 3. The delivery table

What the Relay forwards, and the one field it reads team and channel from. The team is always the outer one, never the author's.

| Delivery | Body | Type | Team field | Channel field | Version 1 |
|---|---|---|---|---|---|
| Event | JSON | `message`, `channel_type` `channel` or `group` | outer `team_id` | `event.channel` | in |
| Event | JSON | `app_mention` | outer `team_id` | `event.channel` | in |
| Event | JSON | `reaction_added` on a message (`item.type` `message`), its item's `channel_type` absent, `channel` or `group` | outer `team_id` | `event.item.channel` | in |
| Event | JSON | `agent_session_stopped`, `agent_session_title_changed` | outer `team_id` | `event.channel` | in |
| Button click | form, `payload=` JSON | `block_actions` in a message | `team.id` | `channel.id` | in |
| Event | JSON | `reaction_added` on a file or a file comment | | | off |
| Event | JSON | `message`, `channel_type` `im` or `mpim` | | | off |
| Event | JSON | `app_home_opened` | | | off |
| Event | JSON | any other type | | | off |
| Modal | form | `view_submission`, `view_closed` | | | off |
| Button click | form | `block_actions` in a modal or the Home tab | | | off |
| Slash command | form | has `command` | | | off |

- "Off" means the Relay answers Slack 200, counts it, and forwards nothing. No rule guesses a channel.
- An event with `is_ext_shared_channel: true` is off: a mapping is for a channel of the installing workspace. A button click carries no such flag; the Crew's own access rules decide who clicked.
- `api_app_id` must be the shared app's, or the delivery is off.
- Both ids must match a strict id pattern before the Relay builds the mapping key.
- The Crew's own app subscribes to more event types today (`bot_events` in `src/kiro_crew/slack-manifest.yaml`). Of those, `reaction_added`, `agent_session_stopped` and `agent_session_title_changed` are in; no other joins version 1. Adding one is an amendment to this table.
- The shared app subscribes to those three events, and holds `reactions:read` for `reaction_added`. The agent-session events need `chat:write`, which it already holds.
- The Crew's door reads the same fields. It routes a relayed `reaction_added`, and the built-in Slack has no handler for it yet, so it is dropped after routing; it is in the table for the Slack channel server.

### 4. The method table

What the Crew may ask the answer door for. A method is on the table only when the door can check exactly one channel value against the mapping.

| Method | The one channel field |
|---|---|
| `chat.postMessage`, `chat.update`, `chat.delete`, `chat.postEphemeral`, `chat.getPermalink` | `channel` |
| `chat.startStream`, `chat.appendStream`, `chat.stopStream` | `channel` |
| `reactions.add`, `reactions.remove` | `channel` |
| `pins.add`, `pins.remove`, `pins.list` | `channel` |
| `conversations.info`, `conversations.history`, `conversations.replies` | `channel` |
| `assistant.threads.setStatus`, `assistant.threads.setTitle`, `assistant.threads.setSuggestedPrompts` | `channel_id` |
| `agents.sessions.setStatus`, `agents.sessions.rename` | `channel_id`, required (below) |
| `auth.test` | `channel`, door-only (below) |
| `users.info` | `channel`, door-only (below); the answer is cut to id, names, bot flag and time zone |

Rules the door applies, and the Crew must expect:

- **The call.** `POST https://slack.<client suffix>/api/<method>`, the host token in `Authorization: Bearer`, and nothing else carrying it. `slack_sdk` already sends it that way when the client's `base_url` points at the door. No `token` argument in the body.
- **One channel field.** The named field must be there. Any other argument whose name contains `channel` is refused. The value must be a channel id mapped to this Crew; a user id or a channel name finds no mapping, so a Crew cannot open a direct message through `chat.postMessage`.
- **Door-only channel.** `auth.test` and `users.info` take no channel at Slack. The door requires a `channel` that is one of this Crew's mapped channels, checks it, and removes it before calling Slack. So only a Crew with at least one mapped channel may ask. The Crew passes the channel of the event it is handling. At start-up, with no event yet, it uses the first channel in `channels.posture.slack.allowed_channel_ids` when one is set, and otherwise makes the call on the first relayed event.
- **Required channel.** Slack lets `agents.sessions.*` run with no `channel_id` for a direct message's session. The door does not: a call with no `channel_id` is refused, so a Crew's session is always in one of its channels. The Crew's client refuses such a call itself, with `not_available_in_relay_mode`, and sends nothing.
- **Team.** A `team_id` argument that is not the installed team's is refused.
- **Never sent.** `token`, `file`, `file_ids` and `file_comment` arguments are refused on every method.
- **Refused always.** `conversations.list`, `conversations.open`, and every method not in the table.
- **Refusals** come back in Slack's own shape, `{"ok": false, "error": "<code>"}`, so `SlackClientOps` reads them as any failed call.
- **429.** A cap per Crew per method, and Slack's own limits, which all teams share for the one bot token. Over a cap the door answers 429 with `Retry-After`; a 429 from Slack is passed back unchanged. In relay mode the Crew's client backs off for the `Retry-After` seconds and retries a bounded number of times (K2), then fails that call cleanly. Streaming already falls back to `chat.update` when `chat.startStream` fails.
- A post to a button's `response_url` needs no token and keeps working from the Crew directly.

### 5. The `slack.transport` setting

| Value | Behaviour |
|---|---|
| `socket` (default) | Today's behaviour: Socket Mode, the Crew's own bot and app tokens. `svc.slack` is not offered, so no service frame is sent, and the Slack door refuses every frame |
| `relay` | No Socket Mode, no Slack token needed. Offers `svc.slack`. Requires Remote Control's host connection and a team Crew; on a personal Crew the Settings page says relay mode is for team Crews. `RealSlackClient` is built with the answer door as its `base_url` and the host token as its token, updated each time the host token renews. Still requires `KIROCREW_OWNER_ID` ([§6](#6-who-may-drive-the-crew)) |

The start-up steps of `init_socket_mode` other than opening the socket (the owner check, `auth.test` for the bot's own ids, the enterprise origin check) run in relay mode too, through the answer door with the door-only channel. Until the bot's own ids are known, trusted-bot admission refuses every bot, as it does today.

**Off in relay mode, version 1**, each failing cleanly with a message instead of breaking a turn:

| Feature | Why | What the person sees |
|---|---|---|
| Files and images in and out, voice notes | No Slack token for the file host; file arguments are refused | The turn runs on the text; one line says files are not received in relay mode |
| Modals, the Home tab | `views.*` not on the table; not delivered | Buttons that would open a modal say the action is not available in relay mode |
| Direct messages, including owner DMs (approval and allow-list prompts) | `conversations.open` refused; DMs not delivered | Those prompts go to the thread as an ephemeral, or to the dashboard's notifications |
| Slash commands | Not delivered | `!` commands in a message keep working |
| Lookup by email | Not on the table | The feature that needs it says so |
| The channel list | `conversations.list` refused | A channel picker that needs the list says it is not available in relay mode |
| Code channels | `agents.conversations.*`, `conversations.canvases.create` not on the table | Code channels cannot be turned on in relay mode |
| Agent sessions (the native working state, Stop and rename) | A feature runs only when the install's granted scopes hold its scope, read from `auth.test`'s `x-oauth-scopes` header. In relay mode nothing reads them yet: the answer door passes back only `content-type` and `retry-after`. Once the relay's `auth.test` scope header change is deployed (its `auth.test` answer carries `x-oauth-scopes`), a separate change has the Crew read them over the relay | Threads use the older `assistant.threads.*` status and title; Slack's Stop button and renames are ignored |

### 6. Who may drive the Crew

The native rules, unchanged:

- Only the owner (`KIROCREW_OWNER_ID`) and the people in `slack.shared_access.user_ids` start a turn. A shared user works as the owner, with the owner's files, tools and credentials, as with the Crew's own app ([rfc-slack-shared-access.md](rfc-slack-shared-access.md)). A team Crew's operator must accept that before listing anyone.
- `is_open_channel` stays `False`. Relay mode does not open it. Being a member of the channel is not the right to drive the Crew. Everyone in the channel sees the answers.
- Anyone else gets the same ephemeral "not authorized" and no turn.
- Channel modes, the channel allow list and trusted-bot admission run as today.
- `slack.shared_access.verify_with_slack` needs `auth.test` and `users.info`; through the Relay these carry the door-only channel.

**Why this differs from §7 of the replaced RFC.** That RFC let relay mode run with no owner because its relayed turns were `Audience.GUEST`: no tools, no memory, no approvals. Teams asked for the Crew's normal behaviour in their channel, with tools. A turn with tools needs a person the Crew already trusts behind it, and the Crew has exactly one rule for that today. Keeping it means relay mode adds no new way to drive a Crew, and a team gets the same answer to "who can make this Crew act" in both modes.

### 7. What the Crew trusts

```mermaid
flowchart LR
  S[Slack] -- "signature (signing secret)" --> D[Relay Slack door]
  D -- "hop between Relay tasks, signed; service caller" --> H[Relay task holding the host connection]
  H -- "existing host connection; frame field service = slack" --> C[Crew]
```

- The Crew holds no signing secret and cannot check Slack's signature. It trusts that the frame came on its own host connection and carries the `service` field, which only the holding task writes. That is the same trust it places in every relayed request today.
- In depth, on the Crew: it accepts a service frame only when it agreed `svc.slack`; the ids in `user` must match the body; the channel allow list still runs; and a frame must name the Slack id of the owner or a shared user to start a turn. The first two catch a mistake in the Relay, not a forger inside it, who controls both. Slack ids are not secret.

**Accepted risk.** In relay mode the Crew's Slack security rests on the Relay. Whoever can make the Relay send a service frame to a Crew (a leak of the Relay's internal signing secret, or a bug in its Slack door) can start a turn with tools on any Crew that agreed `svc.slack`, by naming a known owner or shared-user Slack id in a channel that Crew admits. The Crew cannot check Slack's signature, so nothing on the Crew stands in for the Relay here. Socket Mode does not have this dependency. This risk is accepted for version 1 because the Relay already carries every relayed person's request to the same Crews with the same trust. A maintainer accepting this RFC accepts it too; K1 does not land before that.
- The Relay, not the Crew, decides which channel reaches which Crew. A wrong mapping sends a channel to the wrong team; the Crew's access rules still decide whether anything runs.

### 8. A Bot's own Slack connection

A Bot connected to Slack from the Bots page (a `channel_servers.servers` entry, `channel_type` `slack`, `CHANNEL_REAL=1`) normally runs its own Slack app over Socket Mode. In relay mode it goes through the Relay too, and never mixes the two:

- **No own app.** The entry's `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_ENV_FILE`, `SLACK_API_BASE` and `SLACK_RUST_SERVER` are dropped before the vault is read. The server opens no Socket Mode. Every Bot speaks as the shared app, under its one name.
- **Which channel is whose.** A channel is a Bot's when its `bots.<bot>.allow_conversations` lists it. An empty list (every conversation on a Bot's own app) claims none here, since the shared app also sits in the built-in Slack's channels. Direct messages are never claimed. A channel no Bot claims reaches the built-in Slack as before. Two Bots claiming one channel is not supported; the first entry keeps it, and the gateway logs a warning at start-up naming both.
- **In.** The Slack door ([§1](#1-the-path)) runs its checks as for any event, then journals the envelope of a claimed channel for that Bot's channel server, fsynced before it answers 2xx, and does not route it to the built-in Slack.
- **Out.** The gateway serves one door on `127.0.0.1` in the Slack Web API's shape. Each relay entry gets a random key of its own in its environment, never a Slack token or the host token. The door serves the journal as `events.poll`, refuses a call on a channel that entry does not claim, and sends the rest through the same Relay client as the built-in Slack, so the [method table](#4-the-method-table) applies unchanged. The Relay sees nothing new.
- **Off.** Files (the server's upload and download tools are not offered), search, direct messages, slash commands and the Home tab, as for the built-in Slack.
- **Trust.** An envelope is live (its sender may be named the owner) only when the gateway took it from the Relay in its current run. That is the relay form of the rule Socket Mode follows ([2026-12-20 decision](../decisions/2026-12-20-a-slack-message-a-channel-server-read-from-slack-in-its-current-run-is-proven-live.md)): a message read from Slack in the current run is live, a history backfill or a redelivery included, and a row restored from a journal file is not. The owner is recognised from the Bot's own `owner_id`.

  Why a relayed envelope counts as live: the Relay forwards a Slack event as Slack delivers it, so an envelope the gateway takes in its current run is a message posted in the channel just now, the same thing Socket Mode reads off its socket. The Relay is already trusted for exactly this on the built-in Slack (§7, accepted risk): a relayed event there starts a turn for the owner or a shared user. What stays untrusted is the same as in Socket Mode: anything read back from a file an agent could have written. In code (implementation PR #56335):

  | Step | Socket Mode | Relay |
  |---|---|---|
  | Marked live | `kirocrew_channel_slack/socket_feed.py` `SocketFeed.take` (rows read from Slack this run, backfill and redelivery included) | `kiro_crew/channel_host/slack_relay.py` `RelayJournal.take` adds the row to `_live`, which is in memory only and never saved |
  | Passed on | `SocketFeed.fetch` | `RelayJournal._page` sets `live` per row from `_live`; `kirocrew_channel_slack/relay_feed.py` `RelayFeed.take_updates` journals it with `via="relay"` only when `live` is true, else as a replay |
  | Not live | rows read back from `socket-journal.jsonl` after a restart | rows read back from the gateway's relay journal after a restart (`RelayJournal.__init__` fills `rows`, not `_live`) |
- With `slack.transport: socket` nothing here runs: a Bot's entry starts exactly as written.

## Migration plan

### Kiro Crew pull requests

| # | Pull request | Depends on | Exit criteria |
|---|---|---|---|
| K0 | This RFC | — | Status `accepted` by a maintainer |
| K1 | Events over the Relay: `slack.transport`; `svc.slack` offered in relay mode only; the frame sorting in the relay client; the Slack door on `/slack/events`; the shared dispatch function moved out of `_on_event`; a repeat guard for button clicks; relay-mode start-up | K0 | A frame with no `service` reaches the dashboard exactly as before, also with `user` `svc:slack:T:C`; `service` `slack` reaches the Slack door only when `svc.slack` was agreed; another value, another path, or an access token is refused and never reaches the dashboard; the door answers 2xx before the turn starts; the same envelope through Socket Mode and through the door reaches `_route_message` with the same arguments; in `socket` mode no new feature is offered and the door refuses every frame |
| K2 | Answers through the Relay: one place that builds the Slack client, pointed at the answer door with the host token in relay mode; the door-only channel on `auth.test` and `users.info`; bounded `Retry-After` back-off on 429; clean failures for every row of the off table | K1 | In relay mode a call goes to `/api/<method>` with `Authorization: Bearer <host token>` and no `token` argument; `users.info` carries a mapped channel; a 429 with `Retry-After` is retried after the wait and then fails cleanly; each off feature gives its message and the turn goes on; in `socket` mode the client is built exactly as today |

Each can be abandoned on its own. K1 and K2 change nothing while `slack.transport` is `socket`. K2 is separate from K1 because it hangs on the method table: if the table changes, K1 stands.

### The Relay (outside this repository)

The Relay's half is built and is off outside test stages. Before a production switch-on it still needs, on its side: the contract fixtures for the `service` field and `svc.<source>` agreement, its caps per Crew settled for a whole fleet, and its own security review. None of that is in this repository.

## Tests

| Area | Case |
|---|---|
| Sorting | No `service` → dashboard, unchanged; a person whose id is spelled `svc:slack:T:C` with no `service` → dashboard, never the Slack door |
| Sorting | `service` `slack` without `svc.slack` agreed, with an access token, on another path or method → 403, dashboard untouched |
| Sorting | `service` `github` or any other value → 403 and one security-log line; invalid source name → frame error |
| Door | `user` ids not equal to the body's team and channel → 400; inbound admit refused → 503; otherwise 2xx before the turn runs |
| Equivalence | One `app_mention` and one `block_actions`, each through Socket Mode and through the door, reach the same handler with the same arguments and the same session key |
| Access | In relay mode a non-owner, non-shared user gets the ephemeral refusal and no turn; `is_open_channel` stays `False` |
| Repeats | The same message twice runs one turn; the same button click twice acts once, in both modes |
| Answers | Relay mode sends `Authorization: Bearer <host token>`, no `token` argument, to `/api/<method>`; `auth.test` and `users.info` carry a mapped channel |
| 429 | A 429 with `Retry-After: 2` is retried after 2 seconds, at most the bounded count, then fails cleanly |
| Off features | A file in a relayed message, a modal button, an owner DM prompt and a code-channel enable each give their message and do not break the turn |
| Socket mode | No `svc.slack` in `hello`; the door refuses every frame; the client is built as today |

## Backward compatibility

Compatible. `slack.transport` defaults to `socket`, today's behaviour. A frame with no `service` field is handled exactly as today. A Crew without K1 never offers `svc.slack`, so the Relay sends it no service frame. Nothing is removed or renamed.

## Rollback

- One Crew: set `slack.transport` back to `socket` and restart.
- Code: revert K2, then K1. Both are inert in `socket` mode.
- One channel or all channels: the Relay operator removes the mapping, or turns the shared app's events off in Slack. No Crew change.

## Security considerations

| # | Threat | Mitigation |
|---|---|---|
| S1 | A person's request is taken for a Slack frame, or the reverse | The Crew sorts by the `service` field only, before `caller_for`, in the relay client; the dashboard never sees a service frame; a test pins a person spelled `svc:slack:…` |
| S2 | An old team Crew treats a Slack frame as a teammate | The Relay sends service frames only to a Crew that offered `svc.slack`; an old Crew never offers it |
| S3 | A frame names one channel in `user` and carries another in the body | The door compares them and answers 400 |
| S4 | A forged service frame (for example after a leak inside the Relay) drives a Crew | Accepted risk ([§7](#7-what-the-crew-trusts)). What is left on the Crew: the channel allow list, and a turn still needs the Slack id of the owner or a shared user, which is not secret. Agreed feature and matching ids catch Relay mistakes, not a forger |
| S5 | A Crew posts to another team's channel, or opens a DM | The answer door's method table and mapping check; user ids and names find no mapping; `conversations.open` refused |
| S6 | A Crew learns about the workspace beyond its channels | `conversations.list` refused; `users.info` cut to id, names, bot flag, time zone and only for a Crew with a mapped channel (open question 2) |
| S7 | One busy Crew uses up the shared bot's Slack limits | The Relay's cap per Crew per method; the Crew backs off on `Retry-After` |
| S8 | A shared user acts with the owner's credentials | Unchanged from the Crew's own app ([rfc-slack-shared-access.md](rfc-slack-shared-access.md)); relay mode adds no new driver |
| S9 | The Relay sees message text in transit | True of every relayed request today; the Relay stores no message body |
| S10 | A Slack token leaks from a Crew | No Crew holds one in relay mode |
| S11 | A Bot's channel server, or a process that reads its key, posts where the Bot does not listen | The gateway's door knows the server by its key and sends only calls on channels that entry claims; the host token stays in the gateway |

## What this replaces

[rfc-slack-unified-app-relay.md](rfc-slack-unified-app-relay.md) (draft, never re-accepted after its 2026-11-21 amendment) is marked `superseded` by this document.

- **Kept:** the Relay as the Slack gateway; service frames over the existing host connections with no service token; the Crew holding no Slack token; `slack.transport` with `socket` as the default.
- **Dropped:** grants, requests, the Home tab flow, match numbers, renewal, the gateway's request and grant endpoints, the fixed footer, personal Crews and DMs, and the `Audience.GUEST` turn. With them go its Decisions 1 and 3 to 8, its accepted risk, and its settings entry points.
- **Changed:** the frame user is `svc:slack:<team>:<channel>`, not `svc:slack:<grant_id>`; the Crew sorts by the `service` field, not by the `svc:` prefix in `_serve_handover`; relay mode keeps the owner requirement (its §7 dropped it).

## Alternatives considered

- **Keep the grant design.** It serves a person's DMs, as a guest, and needs a pairing flow. Teams asked for a channel with the Crew's full behaviour.
- **Open the channel to everyone in it** (`is_open_channel` true in relay mode). Rejected: anyone in the channel could run tools as the owner.
- **Guest turns for non-owners in the channel.** Not version 1. It adds a second kind of turn per channel; a later RFC can add it.
- **Sort by the `svc:` prefix of `user`.** Rejected: a real Kiro user id may be spelled that way.
- **Sort in the dashboard (`_serve_handover`).** Rejected: the `service` field is lost on the loopback hop, and the dashboard's routes would see service frames.
- **Give each Crew the bot token.** Rejected: one leak would let any Crew post anywhere in the workspace.
- **A separate Crew-side path for button clicks.** Not needed: the body's `type` tells them apart, as one Socket Mode connection does today.

## Open questions

1. **Enterprise Grid `team_id`.** On an org-wide install the outer `team_id` of an event and the team the answer door keeps for the install may differ, and the door refuses a `team_id` argument that is not the installed team's. Today the Crew adds `team_id` to some calls (`_inject_team` in `client.py`). Pick for version 1: in relay mode the Crew does not add `team_id`. Before production, test on a real Grid workspace; it is not covered by any test stage. Blocks the production switch-on, not K1 or K2.
2. **`users.info`.** Allowed with the cut answer and only for a Crew with a mapped channel. The risk if wrong: any team's Crew can read any person's name by id. The Relay's owner rules.
3. **Require a channel allow list in relay mode?** Pick: recommend it on the Settings page, do not require it in version 1. Requiring it would make an operator's mapping alone never enough to reach a Crew.
4. **Slack host name in `ready`.** Pick for version 1: the Crew derives `slack.<client suffix>` from its own host name. Optional later: the Relay names it in `ready`.
