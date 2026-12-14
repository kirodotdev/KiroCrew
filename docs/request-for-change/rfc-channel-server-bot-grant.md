---
title: Channel server to Bot grant — an owner-approved route from an outside channel server into one Bot
status: draft
author: zezhexu
created: 2026-12-14
last-audited: 2026-12-14
audited-at: 8a071b3246
doc-pr: null
implementation-prs: []
tracking-issues: [52950, 51389]
supersedes: []
superseded-by: []
---

# RFC: Channel server to Bot grant

**Status: draft.** Nothing built. Verified against main `8a071b3246`. Tracks
[#52950](https://github.com/kirodotdev/KiroCrew/issues/52950). Extends the
channel-host seam proposed in
[#51389](https://github.com/kirodotdev/KiroCrew/issues/51389), which is not on main
either.

## Summary

A chat app that runs outside core cannot deliver a message to a Bot. The owner
decided on #51389 that channel servers (Slack, Telegram and the rest) ship from
their own repositories, and core gets only a generic channel-host seam. That seam
needs one more part: a way for the owner to say "this channel server may talk to
this Bot".

This RFC proposes an **owner grant**. It names one channel server and one Bot
record. The gateway, not the server, opens and drives that Bot's sessions, in the
Bot's own workspace. The server only hands in events. It never names a session or
a workspace, and it reads nothing. The checks that keep a Bot's memory private stay
as they are.

## Motivation

### Current state

Built-in Slack runs inside the gateway and never calls session control. A channel
bound to a Bot (`slack.channels.<id>.agent`, see
[slack-gateway](../system-specs/modules/slack-gateway.md), "Per-channel agent
override") resolves through `resolve_channel_crew` (`session_agent_selection.py`).
The turn then opens the Bot's session itself with `SessionManager.get_or_create`
and the record's `crew_agent` and workspace `cwd`
(`slack/handler_runtime/turn.py`). `!bot <name>` links a thread to the Bot's own
chat (`slack/bot_chat.py`, `bot_chat_target` and `join_bot_chat`).

An outside channel server has no such path. Its only door into a running gateway
is session control, and three checks shut it:

| # | Check | Where (symbol) | What it refuses |
|---|---|---|---|
| A | Caller identity from the process tree | `dashboard/token_auth_callers.py` `_verify_unix_peer` (`peer_session_mismatch`, `peer_session_unbound`); `member_memory_auth.py` `session_key_is_attested`; `dashboard/handlers/_shared_member_scope.py` `member_request_scope` (`member_identity_unavailable`) | A process may speak only as the session whose runtime started it. A standalone server is no session. |
| B | Target workspace | `dashboard/session_control_parts/target_authorization.py` `authorize_target` (`workspace_mismatch`) | Any send to, read of or control of a session in another workspace. |
| C | Agent workspace on create | `dashboard/session_control_parts/session_create.py` `create_session` (`agent_workspace_mismatch`) | Opening a session that runs a Bot bound to another workspace. |

Measured on a live 0.16.0rc1 gateway, sending into a Bot's own thread:

- TCP with the local secret: 409 `member_identity_unavailable`.
- Unix socket, the caller's own attested key: 403 `workspace_mismatch`, "target
  session belongs to a different workspace; also, an agent-created session can
  only control sessions it created itself".

### Problems

1. Each check is right. A, B and C together are the memory fence: a Bot's memory
   never reaches another caller. None of them can express "the owner allowed this
   channel to reach this Bot". So only the Bot's own thread, and what it creates,
   can reach the Bot.
2. The workarounds are bad. A bare model process behind the server has no Bot
   memory, history or approval UI. Running a router as the Bot's own child process
   passes check A only while that runtime lives, and an idle reap ends it.
   Loosening A, B or C widens the fence for every route session control serves.
3. The prototype channel host delivers by session key from config, calling
   `dashboard/session_deliver.py` `deliver` directly. That skips A, B and C and
   checks no Bot. It is safe only because the key is the owner's to write, and it
   binds to a session, not to a Bot.

## Goals

- An owner can let one channel server reach one Bot, and take it back.
- The Bot's sessions open in the Bot's own workspace, with its own memory, the way
  built-in Slack does.
- The server learns nothing: no session key, transcript, memory, session list or
  status.
- Nothing in core names a channel.

## Non-goals

- Channel servers in core. Each ships from its own repository (#51389 owner
  decision).
- Any change to checks A, B or C for session control.
- Owner authority for channel messages. Every channel message stays untrusted
  data (see Open questions).
- Per-thread sessions. Phase 1 uses the Bot's own chat; per-conversation sessions
  are a later phase.

## Design

```
channel server (outside core) --events--> gateway channel host
    grant: server S may reach Bot B (owner wrote it)
    gateway: resolve_channel_crew(B) -> get_or_create(key, crew_agent=B, cwd=B's workspace)
             -> session_deliver.deliver (steer into a running turn, else start one)
Bot B's session --B's channel tools (facade)--> channel server --> chat app
```

### The grant

A row on the channel server's own config entry:

```json
"channel_servers": {"servers": {"<server>": {
  "bots": {"<grant name>": {"bot": "<Bot record>", "allow_senders": ["<platform user id>"]}}
}}}
```

- `bot` names a Bot record (a `config.agents` key). Never a session key, never a
  workspace.
- `allow_senders` is checked by the gateway on every event. The server may also
  filter, but the gateway's check is the one that counts.
- The key is on the restart list in phase 1 (`restart=True`, see
  [config](../system-specs/modules/config.md)). A live apply is a later phase.

### Who grants and who revokes

- **Grant:** the owner only, from the Bot editor or Settings, behind the
  dashboard sign-in. `config.json` is read-only to the agent sandbox, so an agent
  cannot create, widen or move a grant.
- **Revoke:** remove the row, or turn the server off. The gateway drops the
  server's per-grant key and refuses later events from it. Sessions already
  opened stay, as when a `slack.channels.<id>.agent` binding is removed.

### Trust boundary

The gateway is the boundary. The channel server is outside it and is trusted for
one fact: "this event came from this conversation, from this sender". It is not
trusted to choose where the event goes.

- **Server identity.** The gateway spawns the server and hands it a per-grant key
  in its environment. Events carry that key. The gateway maps the key to its
  grant. No process-tree claim, so check A is not touched.
- **Routing.** The gateway resolves the grant's Bot with `resolve_channel_crew`
  and opens or reuses the session with `get_or_create(..., crew_agent=<bot>,
  cwd=<bot workspace>)`, the same call built-in Slack makes. The session key is
  `channel:<server>:<conversation>[:<thread>]`, namespaced as
  [messaging](../system-specs/modules/messaging.md) Layer 3 describes. In phase 1
  every event goes to the Bot's own chat instead.
- **Delivery.** Steer into a running turn, or start one, through
  `session_deliver.deliver`. The text is wrapped as untrusted channel data.
- **Replies.** Through the Bot's own channel tools, mounted for that Bot only (the
  per-channel facade in #51389). Outbound stays under the Bot's tools and approval
  mode.
- **Audit.** One SEL row per admitted or refused event: server, grant, Bot,
  conversation. No message text. See [sel](../system-specs/modules/sel.md).

### Why the memory fence holds

The gateway opens the Bot's sessions in the Bot's own workspace. The server never
holds a session key, so it cannot name a target, and it has no read route. Checks
A, B and C still refuse every other caller of session control, the server
included.

### Lessons from the prototype

A local prototype of this seam answered real messages as a Bot in an isolated
test gateway. It found four defects. Each one becomes a rule for the real seam.

| Defect found | Fix in the prototype | Rule for the seam |
|---|---|---|
| A respawned server got a new port; the Bot's facade kept the old URL, so every tool call said "connection refused" until the chat restarted | the host keeps a server's port across a respawn | A respawn keeps every address the Bot's tools already hold. |
| The upload gate the host spawns got `KIROCREW_HOME` but not `KIROCREW_WORKSPACE`, so on a gateway that sets its workspace by environment it judged files against the default root (commit `937133139c`) | the gate gets `KIROCREW_WORKSPACE` too | Every helper the host spawns gets this gateway's own resolved paths, never a default it derives itself. |
| The server's reply-only guard kept "where a person wrote" in memory, so after a restart the Bot was refused in a thread it was already answering (commit `74bc9cd896`) | the server replays its journal into the guard on start | Any admission state the seam relies on survives a restart. Gateway-side admission reads the grant, which is on disk. |
| A log call raised before the ack, so every event skipped its ack | log call fixed | Server-side; noted because a lost ack looks like a quiet channel, not an error. The host reports a server whose events stop. |

The first two are host defects and belong in the implementation PR. The last two
live in the channel server, outside core.

## Migration plan

1. **Phase 1: grant to the Bot's own chat.** Grant schema, per-grant key,
   gateway-side `allow_senders`, delivery into the Bot's own chat, SEL rows, facade
   mounted for the granted Bot only, the two host rules above.
   Exit criteria: a server with a grant reaches the Bot's chat in the Bot's
   workspace; a server without one, or for another Bot, is refused and audited; a
   session-control call from the server still gets `workspace_mismatch`; a respawn
   keeps the facade working; removing the grant refuses the next event.
   Blocked on: the channel-host seam from #51389 landing on main.
2. **Phase 2: one session per conversation.** Keys
   `channel:<server>:<conversation>[:<thread>]`, opened with `get_or_create` in the
   Bot's workspace. Exit criteria: two threads get two sessions on the Bot's
   memory; a DM never shares a session with a channel thread.
3. **Phase 3: live apply and editor UI.** Grant edits apply without a restart; the
   Bot editor shows and revokes grants. Exit criteria: a revoke in the editor
   refuses the next event with no restart.

## Backward compatibility

Additive. No existing route, check or config key changes meaning. A gateway with
no `channel_servers` entry behaves as today. Built-in channels are not touched.

## Security considerations

- The seam must not:
  - let a server name a session key or a workspace;
  - loosen A, B or C, or add a "trusted channel" flag to `authorize_target`;
  - give a server read access to any session, memory or status;
  - let an agent create, widen or move a grant;
  - attach a Bot's memory to a session in another workspace;
  - add per-channel code to core;
  - let a server deliver for a Bot it holds no grant for, even if it holds another
    grant.
- Channel text is untrusted. It is wrapped and redacted as other channel input is,
  and carries no owner authority.
- Same-user limit: a process running as the owner's user can read the server's
  token file. Tokens stay in the server or the gateway vault, never in a Bot's
  environment. This RFC does not change the sandbox's scope.
- Cost: a Bot on a busy channel takes one turn per admitted message.
  `allow_senders` and the server's activation mode bound it.

## Alternatives considered

- **The owner pastes a command into the Bot's chat, so the Bot starts the router
  as its own child.** Passes A only while that runtime lives; needs the owner each
  time. Rejected.
- **Keep delivery by session key from config (the prototype host).** Skips A, B
  and C, and binds to a session, not a Bot. Rejected as the seam.
- **A trusted-caller exception in session control.** Widens the fence for every
  route session control serves. Rejected.
- **Built-in Slack's `slack.channels.<id>.agent`.** Works today, only for built-in
  Slack. Prior art for the routing call, not a seam for outside servers.

## Open questions

1. Should a message from a grant's named approver carry owner authority (for
   example, to start a monitor loop)? The prototype withholds it from every
   channel message. Recommended: keep it withheld in phase 1.
2. Where does the grant editor live: the Bot editor, the channel server's
   Settings card, or both? Recommended: the Bot editor, since a grant is about
   what reaches that Bot.
3. One Bot per grant, or a list? Recommended: one, so a revoke is one row.
