---
title: Pumble messaging channel
status: draft
author: milos-trivundza
created: 2026-11-30
last-audited: 2026-12-29
audited-at: 7f9c659a03
doc-pr: 61999
implementation-prs: []
tracking-issues: [39992]
supersedes: []
superseded-by: []
---
# RFC: Pumble messaging channel

> **Status: draft.** Nothing is on main. A complete reference implementation exists
> on the author's `feat/pumble` branch, built against main `8a197a808f` and tested
> against a live Pumble workspace. Tracks
> [#39992](https://github.com/kirodotdev/KiroCrew/issues/39992).

## Summary

Add [Pumble](https://pumble.com) as a built-in messaging channel. A user on a
fail-closed allow-list messages the bot and gets the agent's answer back, approves
tools, and controls the turn, all from Pumble. The channel is off by default.

#39992 proposed a narrow first version: text replies, the allow-list, approvals as
numbered text, and no buttons, streaming or reactions. This document describes
what those words mean concretely in Pumble and proposes shipping the complete
channel, because:

- **There is no streaming.** The answer is posted once, whole.
- **The buttons are three small, bounded controls** (Approve/Deny, Stop, and
  answer choices). Every press goes through the same allow-list and approval
  checks as a typed message.
- **The reactions are two status marks** (👀 while working, ✅ when answered). They
  carry no data and grant nothing.
- **Button presses work over socket mode with no public URL.** That was the open
  condition in the triage comment on #39992, and it is verified on the reference
  branch.

If maintainers still prefer the narrow version, [Alternative phasing](#alternative-phasing-if-the-narrow-first-version-stands)
shows how the same code ships text-only first.

## Motivation

Kiro Crew ships ten channels (the roster in `src/kiro_crew/channels.py` at `7f9c659a03`:
Slack, WeCom, Telegram, Discord, Webex, Teams, Weixin, iMessage, WhatsApp, Feishu).
Teams that chat in Pumble have none, so they must leave their chat for the
dashboard, or run a second chat platform, to reach their agent.

Pumble fits the existing outbound-only design. A Pumble app in socket mode opens a
WebSocket from Kiro Crew to Pumble, so there is no public URL, tunnel or open port,
the same as WeCom and Feishu. The channel needs no new shared seam: it follows
"Adding a channel" in
[`messaging.md`](../system-specs/modules/messaging.md#adding-a-channel).

## Goals

1. An allow-listed Pumble user can DM the bot and get the agent's answer.
2. Every sender and every button press is checked against
   `pumble.allowed_user_ids`; an empty list admits nobody.
3. A tool approval can be answered with a button or a typed reply, and denies on
   timeout.
4. The user can stop a running turn from Pumble.
5. The channel is off until the operator enables it (`pumble.enabled` defaults to
   `false`).
6. The channel inherits the shared guarantees unchanged: governance, output
   redaction, admission, SEL audit, session identity, readiness.

## Non-goals

- Streaming or editing the answer in place.
- Resuming a dashboard session from Pumble (`supports_session_resume=False`).
- File upload or download (`files_outbound=False`; paths are printed as text).
- A self-hosted Pumble setup guide. `PUMBLE_API_URL` overrides the API root but is
  not documented or shown in the UI.

## What the user sees

One turn, in a DM with the bot:

1. The user sends a message. **👀** appears on it: the bot picked it up.
2. A **"Kiro is thinking…"** message appears, visible only to that user, with a
   **Stop** button. Pressing Stop ends the turn, like `/kiro stop`.
3. If the agent needs a tool approval, a prompt appears, also visible only to that
   user: **🔐 Approve `<tool>`?** with **Approve** and **Deny** buttons. Typing `1`
   or `2` still works.
4. The answer is posted as one message (split at 4000 characters if longer). The
   "thinking…" message is deleted, and 👀 is replaced by **✅** once the answer is
   delivered.
5. If the answer ends with choices (an `[OPTIONS:]` trailer), they appear as
   buttons in a separate message. Pressing one sends that choice as the user's
   next message and rewrites the message to show the chosen option.

Commands: `/kiro help`, `new`, `stop`, `compact`, `agent`.

## Design

### Connection

`pumble/client.py` performs the socket-mode handshake
(`GET {api_base}/apps/{appId}/websocket-connection?appKey=…`, which returns a
per-connection `wss` URL), keeps it alive with a TEXT `ping`/`pong` every 25 s, and
reconnects with backoff (1 s doubling to 60 s), re-running the handshake each time.
Messages, slash commands and button presses all arrive over this one socket;
command and press frames are acknowledged immediately, before the turn runs. Sends
go over REST with the `token` (bot token) and `x-app-token` (app key) headers. The
last 512 message ids are remembered, so a frame replayed after a reconnect starts
no second turn. A rejected handshake is fatal and is shown on the settings badge.

### Credentials and configuration

| Value | Where | Secret |
|---|---|---|
| App ID | `PUMBLE_APP_ID`, or `pumble.app_id` | No |
| App key | `PUMBLE_APP_KEY` | Yes |
| Bot token | `PUMBLE_ACCESS_TOKEN` | Yes |

The two secrets are `.env`/environment only, are in
`VAULT_CHANNEL_CREDENTIAL_KEYS` (so `.env` holds `secret://` references), and are
stripped from the agent and pod environments. The bot's own user id is read from
the bot token's `workspaceUser` claim, so there is no fourth value.

The `pumble` config section (`config/sections_pumble.py`) holds `enabled`,
`app_id`, `allowed_user_ids`, `dm_activation`, `channel_activation`, the two
context thresholds and `session_folder`, and is watched live. Only the credentials
need a restart.

### Who can drive a turn

- `PumbleTransport.authorize` is deny-by-default against `pumble.allowed_user_ids`,
  and every denial is SEL-audited. A button press goes through the same check
  (`receive_interaction`) before anything else reads it.
- `may_send_to` decides from the principal only, so a route naming no principal (a
  room session) is refused for unattended sends.
- **Surface gate.** Pumble delivers every message an authorized user receives,
  including their DMs with colleagues. A conversation Pumble refuses to describe
  (403/404) is refused, and so is a DM the bot is not a member of. Nothing lifts
  this gate: no command, approval answer or button press.
- **Mode gate.** A DM with the bot follows `pumble.dm_activation` (default
  `always`); any other conversation defaults to `mention`;
  `pumble.channel_activation` overrides per conversation id. Modes: `always`,
  `mention`, `off`.

### Sessions

Sessions key on the route: `(direct, user_id)` for a DM with the bot,
`(forum, conversation_id)` otherwise, and a room turn runs with `minimal_context`,
so nothing said in a DM becomes context for a room reply.

### Replies

The renderer buffers the answer and posts it whole, split at 4000 characters; an
undelivered chunk fails the turn rather than recording it as delivered. The body
and the approval prompt go through `redact_for_target` (registered in
`security_posture_sinks_delivery.py`).

### Buttons

There are three, and no others.

| Button | Where | What a press does | Checks before it acts |
|---|---|---|---|
| **Approve / Deny** | The approval prompt, an ephemeral message only the asking user sees | Resolves that one pending approval | Allow-list; the request id and a one-time nonce carried in the button must match the open approval, so a press on an old prompt resolves nothing |
| **Stop** | The ephemeral "thinking…" message | Ends the running turn through the shared `stop_running_turn` | Allow-list; it claims the same governance pure-cancel exemption as `/kiro stop` (`_CANCEL_ALIASES`) |
| **Answer choices** | A message of its own after an answer that ends in `[OPTIONS:]` | Sends the chosen text as the user's next message | Allow-list and the surface gate; the text is model-authored, so it is never parsed as a command or an approval |

Approvals use the shared widget awaiter, `SessionApprovalDecider` over
`PendingApprovals("pumble")` (`messaging/approval.py`), the same one Webex uses
for its card buttons. It also accepts the typed `1`/`2` answers, so a dropped press
never strands a prompt, and it denies on timeout.

Answer choices are **persisted in a DM**, so a press can rewrite the message to
show the chosen option, and **ephemeral in a shared channel**, because only an
allow-listed user's press counts and others would see dead buttons.
`PumbleOfferLedger` keeps at most one live choice message per conversation: posting
a new one rewrites the previous to plain text.

### Reactions

Two, both on the user's own message that started the turn: **👀** when the turn
starts, replaced by **✅** once the answer is delivered. They are status only:
nothing reads them back, a failed reaction never fails a turn, and a refusal logs
one WARNING. The request carries `skinTone`, which Pumble requires.

### Commands

One registered slash command, `/kiro <subcommand>`, because Pumble reserves bare
names such as `/help`: `help`, `new`, `stop`, `compact`, `agent`. `/kiro stop` goes
through the shared `stop_running_turn` and is added to `_CANCEL_ALIASES`. Mid-turn
messages are steer-only.

### Setup

A guide, `src/kiro_crew/docs/pumble-integration.md`, gives a manifest for Pumble's
"Create from manifest". It declares the bot, socket mode, the scopes (including
`reaction:write`), the `NEW_MESSAGE` event, the `/kiro` command, and a
`blockInteraction` entry. Pumble requires a `url` for the command and for button
handling, but in socket mode it never calls them: the values are placeholders, and
the entries exist only so Pumble routes those events to the app's socket.

## Migration plan

### Phase 1 — the channel (one PR)

`src/kiro_crew/pumble/`, the config section, the shared-roster registrations
(channel boot, readiness, SEL, sandbox env scrub, posture, context assembly, slots
and folders, MCP messaging catalog, owner-DM roster), the setup guide, and the
messaging and config spec sections. Configured through `.env` and `config.json`.

Exit criteria:
- With `pumble.enabled=false` (the default), the gateway starts no Pumble
  connection.
- An allow-listed user's DM gets an answer; a non-listed user's message or button
  press is dropped and SEL-audited.
- An approval resolves by button or by typed `1`/`2`; a press on a stale prompt
  resolves nothing; no answer denies on timeout.
- Stop and `/kiro stop` end a running turn.
- A DM between two colleagues that the bot is not in starts no turn.
- `PUMBLE_APP_KEY` and `PUMBLE_ACCESS_TOKEN` are absent from the agent environment.

### Phase 2 — the settings panel (one PR)

The Pumble entry under Settings → Messaging Channels, on the shared
`BotChannelPanel`, plus the settings API (`GET`/`PUT /api/pumble/config`). The
panel gains an optional `identifiers` list for a non-secret value (the App ID);
a channel that declares none renders as before. This mirrors Feishu, whose panel
landed separately (#6169) after the channel (#4282).

Exit criteria:
- A user can enter all three values and the allow-list from the panel and save
  them; the secrets are stored as vault references.
- A blank App ID shows a hint naming the missing field.
- Every other channel's panel renders as before.

### Alternative phasing, if the narrow first version stands

The same code ships text-only first by changing the capabilities, not the design:

- **Phase 1a:** `rich_blocks=False`, `max_buttons=0`, `reactions=False`. Approvals
  then use the shared typed-reply decider (`TextReplyApprovalDecider`
  in `messaging/approval.py`, as WhatsApp does), answer choices are numbered text
  through the shared `render_options_as_text` (`messaging/renderer.py`, as
  Feishu does), and there is no "thinking…" message or status reaction. The
  manifest drops `blockInteraction` and `reaction:write`.
- **Phase 1b:** turn the three buttons and the two reactions back on.

## Backward compatibility

Additive. No existing key, endpoint or behaviour changes. The shared changes are
new entries in existing rosters, one new alias in `_CANCEL_ALIASES` (`/kiro stop`),
and, in Phase 2, an optional `identifiers` field on `BotChannelSpec` that existing
panels do not pass.

## Security considerations

The channel moves a trust boundary: people on another service can drive an agent
and answer its approvals.

- **Off by default**, and inert without all three credentials.
- **Fail-closed allow-list.** An installed Pumble app can be reached by the whole
  workspace, so an empty list admits nobody. Presses are checked exactly like
  messages.
- **Surface gate before the mode gate.** A colleague's DM with an allow-listed user
  is never addressed to the bot, even if it contains `/kiro`, an approval answer or
  a press.
- **Approvals.** Deny on timeout; the prompt is ephemeral to the asking user; a
  press must carry the matching request id and nonce; answers are taken only from
  the conversation that raised the prompt.
- **Answer choices** are model-authored, so a press is sent as an ordinary message
  and can never answer an approval or run a command.
- **Bot identity** comes from the bot token, so the bot cannot be configured to
  answer its own messages.
- **Secrets** stay out of `config.json`, behind vault references, and out of the
  agent and pod environments.
- **Egress.** Output passes `redact_for_target`; unattended sends go only to a DM
  with an allow-listed owner, never into a room.

## Alternatives considered

- **A Pumble ↔ Slack bridge feeding the Slack channel.** Adds an external relay
  that sees every message and needs a Slack workspace anyway.
- **An App Kit app instead of a core channel.** Governance, admission, redaction
  and session handling key on the channel today, so an app could not get the same
  guarantees without new App Kit seams.
- **Webhook mode instead of socket mode.** Needs a public callback URL, which
  defeats the outbound-only setup.
- **A channel server instead of a built-in channel** (`channel_host/` and
  `kirocrew_channel_kit`, [#51389](https://github.com/kirodotdev/KiroCrew/issues/51389)).
  It keeps the chat app out of core, and `push_queue.py` already serves a socket-push
  app (WeCom). Today it would cost the features this design needs: per
  `channel-host.md`, the WeCom server serves one-to-one chats only, has no Trust
  (approvals are answered on the dashboard), and runs behind the `wecom_v2` and
  `mcp_events` previews. So a Pumble server would have no channel threads and no
  in-chat approvals or Stop. Built-in now, with a move to a channel server once that
  path carries in-chat approvals and threads; the transport and renderer are the
  parts that would move.
- **Text-only first.** Viable, and described above. It ships a channel where an
  approval or a stop has to be typed, and the buttons and reactions follow in a
  second review of code that already exists.

## Open questions

1. **Scope.** Ship the three buttons and the two reactions in Phase 1, or use the
   alternative phasing?
