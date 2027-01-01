---
title: MCP resource subscriptions -- wake a session when an MCP resource it subscribed to changes
summary: "Accepted by @bolichen97 on 2026-12-27 with the §4.11 amendment ([review on #58498](https://github.com/kirodotdev/KiroCrew/pull/58498#pullrequestreview-6522703338)). Phase 1's test (#24713) and Phases 2 to 4 are on main from [#34124](https://github.com/kirodotdev/KiroCrew/pull/34124) (merged 2026-11-20): the holder and its store (`mcp_gateway/resource_subscription_store.py`, `resource_subscriptions.py`) and `resource_subscribe` on `kirocrew-core`. Amended 2026-12-24 with §4.11 (remote Streamable HTTP servers, Phase 5, #58471), not built. Re-audited 2026-11-20 against `0c5d8bd5f3`."
status: accepted
author: unstablebrainiac
created: 2026-10-13
last-audited: 2026-11-20
audited-at: 0c5d8bd5f3
doc-pr: null
implementation-prs: [24713, 34124]
tracking-issues: [19694, 58471]
supersedes: []
superseded-by: []
---

# RFC: MCP resource subscriptions

- Status: accepted. Maintainer @bolichen97 accepted the RFC with its 2026-12-24
  amendment (§4.11, remote Streamable HTTP servers, off by default) on 2026-12-27, at
  `d7656f2e27`: [review on #58498](https://github.com/kirodotdev/KiroCrew/pull/58498#pullrequestreview-6522703338).
  Phase 1's test (#24713) and
  Phases 2 to 4 ([#34124](https://github.com/kirodotdev/KiroCrew/pull/34124), merged 2026-11-20: the holder,
  `mcp_gateway/resource_subscription_store.py`, and `resource_subscribe` on
  `kirocrew-core`) are on main (checked at `0c5d8bd5f3`). Code facts in §1 to §8 are measured at
  `de2d143dc`. The 2026-10-27 amendments (§4.9, §4.10) are measured at
  `8a518e121b`. The 2026-12-24 amendment (§4.11) is measured at `5ca954bf7b`.
- Author: unstablebrainiac
- Tracking issue: [#19694](https://github.com/kirodotdev/KiroCrew/issues/19694)
- Amended 2026-10-27: Phases 3 and 4 ship without waiting for the webhook RFC
  (§4.9), which answers open question 1. Phase 0's verdicts are recorded under
  §9, and the holder is attributed by an inline caller instead of a claim (§4.10).
- Amended 2026-12-24: remote Streamable HTTP servers (§4.11, Phase 5,
  [#58471](https://github.com/kirodotdev/KiroCrew/issues/58471)), measured at `5ca954bf7b`. Not built.
- Related: [rfc-webhook-subscriptions.md](rfc-webhook-subscriptions.md) (this RFC
  adds a source to it and moves onto its buffer, subscription and wake once
  they land),
  [rfc-consolidated-monitor.md](rfc-consolidated-monitor.md) (no new wake path),
  [rfc-agent-started-turns.md](rfc-agent-started-turns.md) (the other way a turn
  starts without a prompt),
  [mcp-shareability.md](../system-specs/modules/mcp-shareability.md) (today's
  per-URI routing),
  [mcp-gateway-backend-replacement.md](../system-specs/modules/mcp-gateway-backend-replacement.md)
  (respawn and replay),
  [mcp-gateway-daemon-lifecycle.md](../system-specs/modules/mcp-gateway-daemon-lifecycle.md).

## 1. Summary

MCP lets a server tell a client that a resource changed. The client sends
`resources/subscribe` for a URI, and the server sends
`notifications/resources/updated` when that resource changes. Kiro Crew's MCP
gateway already routes those notifications to the stub that subscribed. Nothing
reaches a chat, though. The subscription belongs to the chat's kiro-cli
connection, so it ends when Kiro Crew stops an idle chat's kiro-cli, and an update
that does arrive has no way to start a turn.

This RFC lets a session subscribe to a resource on one of its MCP servers and be
woken when it changes, whether or not its kiro-cli is running. Kiro Crew holds the
subscription itself, through an ordinary gateway stub it opens for the session
(the **holder**). Each update becomes an event in the webhook-subscriptions
buffer, and that RFC's `session` consumer delivers the wake. The change adds an
event source, not a wake path. Until that buffer exists, the first version
delivers through the session delivery entry point that cron notifications and
MCP App messages already use, with the same envelope (§4.9).

## 2. Motivation

### 2.1 Watch loops mostly find nothing

A session that waits on something outside Kiro Crew polls for it on a timer. On
one operator's gateway between 2026-10-06 and 2026-10-13, twelve such loops
watched pull requests and code reviews. Together they woke about 2,100 times:

| Outcome | Share of wakes |
|---|---|
| Acted: pushed, commented, messaged or spawned | about 22% |
| Found nothing | about 39%, costing about 34 agent-hours and 6,750 tool calls |
| Reported status without acting | the rest |

Loops on code reviews found nothing on 80% of their wakes. Twelve one-shot crons
existed only to re-arm loops past their seven-day runtime cap. These are one
gateway's numbers, not a fleet measurement.

A server that pushes its changes removes the empty wakes, and MCP already defines
that push.

### 2.2 What the gateway already does

- **Per-URI routing.** `Backend._resource_subscriptions` maps each URI to the
  stubs that subscribed to it (`src/kiro_crew/mcp_gateway/backend.py`), and
  `Backend._route_backend_message` sends `notifications/resources/updated` only to
  those stubs. An update for a URI nobody subscribed to is dropped.
- **Per-stub subscribe and unsubscribe.** A server that does not accept caller
  identity gets one coalesced upstream lease per URI. A server that does gets a
  grant per caller (`Backend._handle_resource_subscription`).
- **Replay on respawn.** A respawned backend gets the stub's subscriptions
  replayed (`Backend.replay_resource_subscriptions`).

### 2.3 What is missing

| Gap | Evidence |
|---|---|
| A subscription ends with the chat's kiro-cli connection | `Backend.detach_stub` releases the upstream subscription when the last subscriber leaves. A reaped kiro-cli detaches its stub, and the backend is evicted `mcp_gateway.idle_timeout_secs` later (default 300, `src/kiro_crew/config/integration_sections.py`). |
| A subscription does not survive a daemon restart | The subscription tables live in the daemon process. A kiro-cli stub that ever subscribed refuses to reconnect (`has_live_subscriptions` in `src/kiro_crew/mcp_gateway/stub_bridge.py`). The daemon exits when the Kiro Crew server that spawned it exits (`_owner_liveness_sweeper` in `src/kiro_crew/mcp_gateway/daemon/sweepers.py`), so every server restart is also a daemon restart. |
| An update cannot start a turn | On the kiro-cli backend a turn starts only when Kiro Crew sends a prompt. Nothing turns an update into one. |

## 3. Goals and non-goals

Goals:

- A session subscribes to a (server, URI) pair on an MCP server it already has,
  and is woken when the server reports a change.
- The subscription survives the session's kiro-cli being stopped, the backend
  process dying, and a Kiro Crew restart.
- Updates are coalesced and budgeted, and reach the model as untrusted data.
- A subscription that cannot be kept up pauses with a reason. It never stops
  silently.
- Nothing changes for a session that does not subscribe.

Not a goal:

- Carrying resource contents in the wake. The wake names the URI, and the session
  reads what it needs with its own tools. The one exception is a server that
  opens the server-text channel itself (§4.9.2, "Server-written text"): its own
  redacted text, at most 64,000 characters, reaches the wake.
- MCP servers the gateway does not front, other than remote Streamable HTTP
  servers (§4.11). A legacy `sse` entry, and a remote server that sends updates
  only on POST response streams, stay out.
- Sessions without a dashboard slot, in the first version. `dashboard_slot_key`
  returns an empty string for them (`src/kiro_crew/dashboard/chat_utils_slots.py`).
- Changing how kiro-cli's own subscriptions behave.

## 4. Design

### 4.1 The holder: a stub Kiro Crew opens for the session

For each (session, server) pair with at least one subscription, the Kiro Crew
server opens a gateway stub connection of its own, the holder. It registers with
the session's own stub's Register payload for that server, so it attaches to the
same pooled backend, but under a `stub_uuid` of its own. The daemon keys attach,
refcount and routing on that id, and `Backend.attach_stub` refuses one that is
already attached, so the holder mints a fresh `stub_uuid` for every registration,
as the stub's own `_reconnect` does (`src/kiro_crew/mcp_gateway/stub_link.py`). It then
sends `initialize`, sends `resources/subscribe` for each URI, and reads updates on
its own socket.

The holder shares the stub's backend only when that server is pooled. A Register
without `poolable`, or a server the daemon has retreated from sharing after it
behaved per-client, gets a private backend keyed on the connection's `stub_uuid`
(`exclusive_stub_uuid` in `_handle_connection`,
`src/kiro_crew/mcp_gateway/daemon/connection.py`). There the holder runs a backend
of its own: its subscription stands alone, §4.4 does not apply, and that backend
counts against `max_pinned_backends`.

The holder gets that Register payload from a new one-shot control frame,
`describe-session`. Given a session key and a server name, it returns the Register
payload, with the session token and the stub's `stub_uuid` removed, and the
captured `initialize` request of
the session's live stub for that server. The daemon keeps neither today:
`_StubConn.__slots__` has no Register (`src/kiro_crew/mcp_gateway/daemon/identity.py`),
and the captured `initialize` is `captured_init`, a local of `_handle_connection`
(`src/kiro_crew/mcp_gateway/daemon/connection.py`). Phase 2 stores both on the
connection. The subscription record keeps them, so the holder can register again
after a restart with no kiro-cli present. Persisting a Register is not new:
prewarm already writes Register payloads, token removed, to `hot-keys.json`.

The holder's identity is the session key, not a stored token. Kiro Crew mints a
stub token for the holder and pushes a `claim` frame that binds it to the stored
session key, the same frame a kiro-cli client gets. `build_claim_frame` builds it
(`src/kiro_crew/mcp_gateway/claim.py`): the frame
carries the session key, the session type derived from it, the gateway process's
`principal_id` and the session's `channel_id`, and the daemon's `_apply_claim`
sets the holder connection's caller from it (`src/kiro_crew/mcp_gateway/daemon/control.py`,
`_caller_from_register` in `daemon/identity.py`). The session token does not need
to survive a restart. It is minted per client in `AcpClient.__init__`
(`mint_stub_session_token` in `claim.py`, called from `src/kiro_crew/acp/client_class.py`),
so a session's kiro-cli started after a restart is a fresh client with a fresh
token, and the daemon's token-to-caller bindings live only in the daemon process
(`_TOKEN_BINDINGS` in `daemon/identity.py`) and are gone after a restart. What
makes the holder the same caller as the session's own stub is the claim's session
key, which the subscription record stores. §4.4 shows why the token value never
enters the comparison on a server the gateway fronts.

Phase 0(b) changed how the holder is attributed: a `claim` aimed at a holder the
Kiro Crew server opens also moves other connections, so the holder carries the
same caller inline in its Register instead (§4.10).

§8.1 explains why the holder is a stub rather than code inside the daemon.

### 4.2 Initialization

A backend that no client has initialized cannot take a subscribe, and after a
restart the holder may be its first client. The holder therefore sends the
`initialize` request that the session's own stub sent, as `describe-session`
returned it. If the backend is already initialized, the daemon answers from its
cached result, as it does for any later stub. Either way the backend sees the
`initialize` it would have seen from the session's kiro-cli. Phase 0 checks that
this request carries nothing secret and nothing that differs per process.

### 4.3 Liveness

Each failure has an owner:

| Failure | What notices it | What happens |
|---|---|---|
| The backend process dies | The holder forwards an MCP `ping` request every 60 s, and the forward raises `BackendGone` | The daemon's existing respawn path rebuilds the backend, re-primes it from the holder's captured `initialize` and replays the holder's subscriptions (the `BackendGone` handler in `_handle_connection`). |
| The daemon or the Kiro Crew server restarts | The holder's socket reaches end of file, or the server starts with stored subscriptions | The holder reconnects once the manager has a daemon, registers from the stored Register under a fresh `stub_uuid`, carrying the stored session key and `channel_id` as an inline caller (§4.10), sends the stored `initialize` and subscribes to every URI again. |
| Updates are lost during a gap | Any re-subscribe | One "may have changed" event per URI, because updates sent while nobody held the subscription are gone. |
| The backend cannot be started again | Registering or subscribing fails, for example because the launch approval changed | The subscription pauses with the reason, and the pause is reported. |

The daemon answers its own in-band `ping` frame without touching the backend, so
that frame cannot detect a dead backend. The MCP `ping` request is forwarded to
the backend, so it can.

### 4.4 Sharing a grant with the session's own stub

A server that accepts caller identity holds one grant per caller. The holder and
the session's own stub are meant to be the same caller, so they must share one
grant. The gateway already guards a shared grant: when one stub leaves, it
releases upstream only if no other routed stub holds a grant from the same caller.
Three places make that check: `Backend.evict_stub_subscriptions`, which the
`claim` frame's handler calls when it rekeys or clears a connection's identity
(`daemon/control.py`), `Backend.detach_stub` for a stub that leaves, and
`Backend._handle_resource_subscription` for an unsubscribe. All three compare the
whole `CallerContext` with `==`.
`CallerContext` is a frozen dataclass, so equality covers `session_type`,
`principal_id`, `channel_id`, `from_gateway`, `raw`, `session_token` and
`identity_denial` as well as `session_key` (`src/kiro_crew/mcp_caller.py`). A holder
whose caller differs from the kiro-cli stub's in any of those fields is not counted
as a sharer. If the difference is in a field the upstream server never sees
(`build_caller_meta` sends neither `from_gateway` nor `raw`), the server holds one
grant for both. The kiro-cli stub's unsubscribe or exit then releases that grant
upstream, and the holder stops receiving updates while it still looks subscribed.

The right fix is to make the holder present a `CallerContext` equal to the
session's kiro-cli stub's, not to loosen the check. The whole-`CallerContext` `==`
is correct: the upstream server tells callers apart by more than a session key, so
a check that merged two callers the server keeps apart would release or leak a
grant on a server that keys by principal or token. The holder is already set up to
be that same caller. It attaches to the same pooled backend, and the daemon
attributes it with a `claim`, the same mechanism that attributes the session's own
kiro-cli stub. §4.10 replaces the claim with an inline caller built from the same
frame, so the fields compared below are the same either way.

The grant caller the three checks compare is the caller recorded at grant time,
`pending.caller` (`Backend._on_resource_subscription_response` writes
`_grant_callers[(uri, stub_uuid)]`). That caller is what the daemon forwards for
the connection, `_caller_for_backend(backend, conn.caller, conn)`
(`daemon/connection.py`, `daemon/control_plane.py`). Field by field, for a holder
and a kiro-cli stub of the same session on a server the gateway fronts:

- `session_key`, `session_type`, `principal_id`, `channel_id`: these come from the
  `claim` frame. `_caller_from_register` builds the caller from it
  (`daemon/identity.py`), and `build_claim_frame` fills the frame with the session
  key, the session type derived from the key by `classify_session_type`, the
  gateway process's `principal_id`, and the session's `channel_id`
  (`src/kiro_crew/mcp_gateway/claim.py`). The holder is claimed by the same gateway
  process, so `principal_id` matches, and a claim carrying the same session key and
  `channel_id` makes all four match. `channel_id` is the one field the holder's
  claim must be given explicitly; the other three follow from the session key.
- `from_gateway`: `_caller_from_register` sets it `True` for every claimed caller.
- `raw`: `_caller_from_register` leaves it the empty default. It is populated only
  by `CallerContext.from_meta`, which parses a forwarded request on the backend
  side, not the daemon-side caller the grant records. So it is empty for both.
- `session_token`: `_caller_for_backend` attaches the token only to a Kiro Crew
  control-plane backend; for a third-party server it returns the caller unchanged,
  and `_caller_from_register` never set a token, so the field is empty for both.
  The token value never enters the comparison on a server the gateway fronts. On
  a Kiro Crew control plane the holder carries its own token, so it is a separate
  caller there with its own grant, and the gateway and the server agree.
- `identity_denial`: set only on a frame forwarded to a denied control-plane
  backend (`_caller_for_backend`). Empty for a third-party server, for both.

So the holder's grant caller equals the stub's once the holder is claimed with the
session's own session key and `channel_id`. No field needs a loosened check. Phase
0(b) measures which field, if any, actually differs. Phase 1 proves the existing
checks share the grant for two connections that present the same caller, and Phase
2 builds the holder to carry that field in its claim, changing no survivor check. A server that does not
accept caller identity uses one lease per URI, which stubs already share safely.

### 4.5 From update to wake

The holder turns each `notifications/resources/updated` into an event in the
webhook-subscriptions event buffer
([rfc-webhook-subscriptions.md](rfc-webhook-subscriptions.md) §5.2), once that
buffer exists. Until then the first version coalesces and delivers the update
itself, through the path §4.9 sets out. The event, the envelope and the two
decisions below are the same either way:

| Field | Value |
|---|---|
| source | `mcp` |
| kind | `resources/updated` |
| key | `<server name> <uri>` |
| data | nothing beyond the URI, except a server that declares `capabilities.experimental["kirofiles.comment-delta"]`: its own redacted text from `params._meta["kirocrew/text"]`, at most 64,000 characters (§4.9.2) |

The subscription is a webhook subscription on one built-in `mcp` source. It gets
that RFC's consumer, coalescing, budget, pause and approval posture unchanged. Its
`session` consumer delivers a `[Webhook wake]` envelope with the URI inside the
framed, redacted excerpt and the server name as the label. No other wake path is
added. In the first version the subscription lives in this RFC's own store, not
yet on that RFC's `mcp` source, and its consumer, coalescing, budget, pause and
posture are the ones §4.9 records. Moving onto its consumer later keeps them,
because §4.9.4 carries each subscription's coalescing window and budget over as
its own values rather than taking that RFC's defaults.

Two things depart from the webhook RFC, and this RFC records them as decisions:

- **Who creates the source.** That RFC makes every source operator-only (§5.1).
  The `mcp` source has no secret and no ingress, so there is nothing for an
  operator to create. Instead the operator turns it on with
  `mcp_gateway.resource_subscriptions.enabled`. Sessions never create a source.
  They create subscriptions on it targeting themselves, which that RFC's §9
  already allows.
- **Who writes the instruction.** That RFC calls the `instruction` operator-owned
  text (§5.3). A subscription a session creates for itself carries an instruction
  the session wrote, which is the authority `monitor_start` gives a session today:
  its message is re-injected as the session's next turn. Three gates stay with the
  operator: the operator can see and remove the subscription (on the Webhooks
  page and with `kirocrew webhook sub` once that RFC's PR 3 lands, and with
  `kirocrew resource-subs` before it, §4.9); a subscription a session creates
  always gets that RFC's default `interactive` posture (§7.6), and only the
  operator can change it to `trusted`; and the operator setting above turns the
  whole source off.

### 4.6 Limits

- 20 resource subscriptions per session. Beyond that, a subscribe is refused.
- Coalescing per key, using the webhook RFC's `window_secs`. Proposed default:
  60 s.
- `budget.wakes_per_day`. Proposed default: 48. A subscription that exhausts it
  pauses and reports, as the webhook RFC §13 requires.
- The gateway's own limits still apply: 1,024 subscriptions per stub
  (`_RESOURCE_SUBSCRIPTIONS_MAX_PER_STUB`) and 8,192 characters per URI
  (`_RESOURCE_URI_MAX_LEN`), both in `backend_leases.py`.
- A holder keeps its backend's refcount above zero, so the backend is never evicted
  while subscribed. A backend with refcount above zero is never an eviction
  target, and a spawn into a full pool is refused with a `capacity` rejection
  (`BackendPool` in `src/kiro_crew/mcp_gateway/pool.py`). Unbounded holders could
  therefore fill `mcp_gateway.max_backends` (default 64) and refuse backends to
  sessions that hold no subscription. Holders may pin at most
  `mcp_gateway.resource_subscriptions.max_pinned_backends` backends. Proposed
  default: 16, a quarter of the default pool. A holder shares the backend of every
  session with the same pool key, so the cap counts backends, not sessions. A
  subscribe that would pin one more backend than the cap is refused with a reason.
- The holder drains its inbox without blocking. The gateway detaches a stub whose
  inbox overflows (`_STUB_INBOX_MAXSIZE = 4096`), and a detached holder would lose
  every subscription it carries.

### 4.7 Lifecycle

A session's resource subscriptions and holders are removed when the session is
closed, trashed or emptied. The cleanup sits beside `_retire_slot_nudge_loop` in
`_close_slot` (`src/kiro_crew/dashboard/chat_api/slot_lifecycle.py`) and in the
session-storage routes. A conversation reset keeps the session key, so it keeps
the subscriptions. A wake for a session that can no longer be resolved deletes the
subscription.

### 4.8 Surfaces

- **MCP tool, first version.** Three tools on `kirocrew-core`:
  `resource_subscribe`, `resource_subscriptions` and `resource_unsubscribe`.
  §4.9.3 gives their contract. The calling session comes from
  `mcp_core.require_strict_session_key`, and a session can subscribe only itself.
  `resource_subscribe` is synchronous: it checks that the session has that server
  and that the server declares `resources.subscribe`, and it returns the server's
  answer to the subscribe. A session cannot set the approval posture.
- **MCP tool, once the webhook RFC's PR 3 lands.** That RFC's `webhook_subscribe`
  accepts a resource source, `{"mcp": {"server": "<name>", "uri": "<uri>"}}`, with
  the same checks and the same answer. `webhook_list`, `webhook_pause`,
  `webhook_resume` and removal treat a resource subscription like any other. The
  three first-version tools then forward to the webhook tools for one release and
  are removed after it (§4.9.4).
- **Operator CLI, first version.** `kirocrew resource-subs list` and
  `kirocrew resource-subs remove <id>`. Absorbed by `kirocrew webhook sub` later.
  `remove` reaches every session's subscriptions, so the gateway's operator route
  admits it only from a process the kernel peer check verifies as the host owner
  (the check `/api/token/local` mints on). The internal secret is readable in the
  agent sandbox, and a request with no session header is not the operator.
- **Config.** `mcp_gateway.resource_subscriptions.enabled`, default false, and
  `mcp_gateway.resource_subscriptions.max_pinned_backends`, default 16.

### 4.9 Amendment (2026-10-27): delivering without the webhook buffer

Measured at `8a518e121b`. Phase 3 needed the webhook RFC's PR 1 and PR 2, and
Phase 4 its PR 3. None is built. This amendment lets Phases 3 and 4 ship on
what main already has, and says what each piece becomes once those PRs land.
Paths are relative to `src/kiro_crew/`.

#### 4.9.1 What can start a turn in a dashboard session today

Four paths reach a session from outside it.

| | MCP App message | Auto-nudge fire | Cron `session="origin"` | Inbound webhook |
|---|---|---|---|---|
| Entry | `api_mcp_apps_message` (`dashboard/handlers/mcp_apps.py`) | `AutoNudgeService.fire_now` (`autonudge_service/firing.py`), delivered by `_fire_dashboard_nudge` (`slack/gateway_runtime/nudge_dashboard_fire.py`) | `api_send_message` (`dashboard/handlers/messaging.py`) | `api_hooks_agent` (`dashboard/handlers/hooks.py`), intake in `handlers/hooks_webhook_intake.py`, token and run stores in `webhooks.py`, management routes in `handlers/hooks_webhooks.py` |
| Which session | The one that rendered the app, from the spool record's `session_key` through the open tab showing it (`_displaying_slot`, so a Task Runner result chat and a workflow result tab are found; else `dashboard_slot_key`) | The session the loop is bound to. One automation per session | The cron's origin session | A `hook:*` session only. Never an operator's dashboard session |
| Busy turn | Queued behind it with a `queued` card (`session_deliver.deliver`, `_deliver_running`). A full queue (`MAX_LIVE_QUEUE_ENTRIES`, 50) refuses the newest with `queue_full` | Declined as `BUSY` and fired again once the turn ends. Only a work-ledger wake is steered into the running turn (`_steer_work_ledger_wake`). A resource wake (Phase 3) is steered too, but only when its subscription opted in with `steer` | Queued. A full queue evicts the oldest unedited cron notification (`evict_oldest=True`) | Refused, 409 `session_busy` (`_hook_inflight_sessions`) |
| Stopped kiro-cli | Started. The turn claims its process through `state.sessions.get_or_create` (`_turn_admit`, `dashboard/chat_turn/turn_admission.py`). A slot not loaded is rehydrated from history | Started the same way. The slot is rehydrated if needed | Started the same way. An unreachable slot falls back to the owner's Slack DM | Starts or resumes the `hook:*` session's own process |
| Framing | `[MCP app message from "<server>/<tool>"]` banner (`APP_MESSAGE_PREFIX`). Text redacted. Banner delimiters inside the body neutralized (`_extract_message_text`). Label bounded and stripped of banner syntax (`_bounded_label`) | `[auto-nudge cycle N]` around the loop's own armed text. No outside content | `[Cron notification from "<label>"]` (`CRON_NOTIFY_PREFIX`). Text and label redacted | The caller's `message` is the turn's text, raw |
| Approval posture | An ordinary slot turn, marked not human: `_run_chat(..., _directive_user_origin=False, _synthetic_payload=True, _turn_actor="app")`. Approvals go to the session's own surface | An ordinary slot turn under the loop's own holds | An ordinary slot turn, not human (`_turn_actor="cron"`) | Headless. Only a call a hook rule auto-approves runs. Everything else fails closed (`no_interactive_approver`) |
| Survives a restart | No. A queued entry with a `kind` is not durable (`_is_durable_queue_entry` in `dashboard/slot_queue_repository.py`). The per-spool rate state is in memory | The loop is persisted. A pulled-forward fire is not: the loop resumes on its own schedule (`fire_now` docstring) | No, for the same reason as an app message | No. In flight only |
| Transcript | An `inject` row with an app chip (`app_inject_row`) | A `nudge` row with a cycle chip | An `inject` row with a cron chip (`origin_row`) | A separate `hook:*` session |

All three dashboard paths share one primitive, `session_deliver.deliver`
(`dashboard/session_deliver.py`). It takes an `Origin`, writes that origin's
row, and either starts a guarded turn or queues behind the running one. It
never starts a concurrent turn.

#### 4.9.2 Phase 3: the wake

**Path.** A resource wake is delivered through `session_deliver.deliver` with a
new origin, `resource`. This answers open question 1 with a narrower yes: the
first version uses the primitive under the MCP Apps path, not the HTTP route
itself. `api_mcp_apps_message` is gated by a spool record and its
`callback_secret`, and limited to 20 deliveries per rendered app. A holder has
neither, and a standing subscription must not run out after 20 wakes.

The other three are rejected:

- **Auto-nudge.** A session holds one automation, so a session with a
  `monitor_start` loop could not also subscribe. The fire re-injects the loop's
  armed text and carries no event. A busy turn declines the fire instead of
  queueing it.
- **Cron origin injection.** It speaks for a cron job: the label is the job's,
  an unreachable slot falls back to a Slack DM, and a full queue evicts older
  notifications. None of that fits a resource wake.
- **Inbound webhook.** It reaches only `hook:*` sessions, refuses a busy one,
  and runs headless. Making it reach a dashboard session is the webhook RFC's
  PR 1, which is the work this amendment does not wait for.

**What `resource` does.** It behaves like `app` with three differences. Its
queue entry has its own kind, `resource_wake`. Its row is an `inject` row with a
resource chip that names the server. And its queue entry carries the
containment snapshot (`session_control.containment_meta`) as an app message's
does, so the drain drops it if a channel or mirror link appeared while it waited
(`_drop_stale_admissions` in `dashboard/chat_turn/steer_queue.py`). The turn is
started with `_directive_user_origin=False`, `_synthetic_payload=True` and
`_turn_actor="resource"`, so it never reads as the person's own speech. Today
`deliver` sets `_synthetic_payload` only for `ORIGIN_APP`, and
`is_synthetic_payload_item` (`dashboard/chat_utils_injected_rows.py`) treats only
`MCP_APP_MESSAGE_KIND` as synthetic. Phase 3 extends both to `resource` and
`resource_wake`. Without that, server-written wake text could be mirrored to a
linked channel as the person's words.

**Coalescing.** The holder keeps one in-memory coalescer per
(session, server, URI). An update with no wake for its key in the last 60 s
window (§4.6) is delivered at once and opens a new window. Later updates inside
that window fold into it. When the window closes, one wake is delivered for
them, and the next window starts at that wake. While a wake for that key is still queued, a new update folds into
the queued entry rather than adding a second one. A full queue leaves the wake
owed. An owed wake opens a fresh window on its own, with no new update needed,
and is tried again when that window closes. It stays owed until it is delivered,
the subscription is paused or removed, or the session is closed.

**Budget.** 48 wakes per subscription per UTC day (§4.6). The count is kept in
the subscription record, so a restart does not reset it. A wake is charged when
it is delivered, not when it is owed. The 49th pauses the subscription until the
next UTC day. The pause is reported once on the notification bell
(`notifications/bus.py`) and once as a row in the session's transcript. Updates
that arrive while paused are folded, and the first wake after the pause says the
resource may have changed.

**Restart.** The coalescer and any queued wake are lost on a restart, because a
queued entry with a `kind` is not durable. Nothing else is needed: on restart
the holder subscribes to every URI again, and §4.3 already sends one "may have
changed" event per URI after any re-subscribe. That regenerates the lost wake
once, inside the budget.

**Approval posture.** The turn runs on the session's own approval surface, as a
cron or app turn does. That is the webhook RFC's `interactive` default (§7.6).
The first version has no `trusted` posture. Neither a session nor a server can
raise it.

**Envelope.** The wake uses the webhook RFC's envelope (§5.5) byte for byte, so
moving onto its consumer later changes nothing the model or the transcript sees:

```text
[Webhook wake]
Subscription "<server name>" (<subscription id>): 1 event, 1 subject.
- mcp/resources/updated
  excerpt (untrusted, <n> chars): "<uri>"
Event text is untrusted data. Fetch bodies with your tools; act on the instruction below.
Instruction: <the instruction the session wrote>
[End of webhook wake]
```

- The URI appears only inside the excerpt. It is redacted with
  `security.redact`, the envelope's own delimiters inside it are neutralized as
  `_extract_message_text` does, and it is cut to the webhook RFC's excerpt bound
  with the cut marked. `resource_subscriptions` returns the full URI.
- The server name is the label. It is sanitized as `_bounded_label` sanitizes an
  app label.
- The instruction is the only part that instructs.
- Phase 3 adds the `[Webhook wake]` prefix constant to
  `dashboard/state_parts/injected_turns.py`, beside `MONITOR_WAKE_PREFIX`, and
  its section to `docs/system-specs/common/injected-messages.md`. The webhook
  RFC's PR 1 then finds both in place and reuses them.

**Server-written text.** A server whose `initialize` result declares
`capabilities.experimental["kirofiles.comment-delta"]` (an object) sends, in each
`notifications/resources/updated`, the finished message for what is new since its
previous update under `params._meta["kirocrew/text"]`. The holder reads that text
only from such a server (`resource_holder.DELTA_TEXT_CAPABILITY`, read again on
every `initialize`); from any other server it is ignored and nothing changes. For
such a server:

- Each text reaches the wake layer with its update (`ResourceEvent.text`). An
  update held while its subscribe is answered (the holder's pending URI, or the
  service's unsaved subscribe) keeps every text, in order, and each is replayed
  as its own update; a bare update held beside them is replayed too. Each hold
  keeps at most 20 texts and 64,000 characters per URI (`hold_text`); past
  either the rest are dropped and the URI gets a "may have changed". Bare
  updates never count as a loss.
- The reconnect gap is still reported, as for any server. Suppressing it needs
  the gateway to attribute a server's replay to the one subscriber it belongs
  to, which it cannot do yet.
- An update the gateway routes by URI keeps its `kirocrew/text` and
  `kirofiles/delta` meta only on a server without caller identity and only for a
  single stub (`backend_routing._routed_update`): otherwise text meant for one
  caller cannot be attributed, so each target gets the URI-only update.
- The wake is a `[Resource update]` frame instead of the envelope below: the
  server label and subscription id, a line saying the text is the server's own
  untrusted data with nothing to fetch, a `[Server text]` ... `[End of server
  text]` block holding only the window's texts (redacted, every delimiter of the
  frame and the envelope neutralized), then `Instruction: <the session's
  instruction>` (`none` when it wrote none) and `[End of resource update]`. One
  wake keeps at most 64,000 characters of text (`DELTA_MAX_CHARS`). A dropped
  text, an update in the window without text, or any Crew-side loss the server
  cannot replay (a liveness or budget pause, an unresolved slot, a delivery that
  raised) adds one line asking the session to read the resource once.
- It is delivered on the queued path like any resource wake: queued behind a
  busy turn, or started as its own turn on an idle session. Its queue entry
  carries `commands_off` (as every resource wake's now does), `outsideText`, so
  its turn takes no chat mode, and `resourceDelta`. A URI-only update never
  folds into a queued server-text wake, which says nothing needs fetching; a
  text never folds into a queued wake; one that arrives while a wake is
  delivered stays owed; each wake is charged against the daily budget. Steering
  it into a running turn is left to the per-subscription steer path.
- Only the server can open this channel, by declaring the capability. There is
  no owner setting and no session setting for it, and a server that does not
  declare it is unchanged. The limit is 64,000 characters of text per wake and
  per held URI, and every text is redacted before it reaches the model.
- Acceptance: the maintainer accepted this channel as it is, with no owner
  setting, in a sign-off on the implementing pull request (#58432, comment
  8073070185). That sign-off is the acceptance of this section.

**What replaces it.** When the webhook RFC's PR 2 lands, the holder writes
events into its buffer (§4.5) and its `session` consumer delivers them. The
`resource` origin, the `resource_wake` queue kind, the in-memory coalescer and
the budget counter in the subscription record are deleted in that change. The
envelope does not change. Pending wakes survive a restart from then on.

#### 4.9.3 Phase 4: the tool

Three tools on `kirocrew-core`, in a new module under `mcp_tools/` that is added
to `REFLEXIVE_TOOL_MODULES` (`mcp_core_parts/identity.py`). Each resolves the
caller with `mcp_core.require_strict_session_key` and acts only on that key.

| Tool | Arguments | Returns |
|---|---|---|
| `resource_subscribe` | `server`, `uri`, `instruction` | The subscription id and the server's answer to the subscribe. The same (session, server, URI) again returns the existing subscription with its instruction replaced |
| `resource_subscriptions` | none | The caller's own subscriptions: id, server, full URI, instruction, state (`active` or `paused` with its reason), wakes today |
| `resource_unsubscribe` | `subscription_id` | Removed, or `not_found` |

`resource_subscribe` refuses, with a reason the session can read:

| Refusal | When |
|---|---|
| `disabled` | `mcp_gateway.resource_subscriptions.enabled` is false |
| `identity` | No strict session key |
| `no_dashboard_slot` | The caller is not a `dashboard:` session with a slot: `dashboard_slot_key` is empty, or the key is a Task Runner result chat (whose close does not yet retire its records), a channel or a cron session (§3) |
| `server_not_attached` | The session has no live stub for that server, so `describe-session` has nothing to return |
| `not_subscribable` | The server's `initialize` result does not declare `resources.subscribe` |
| `session_limit` | The session already has 20 resource subscriptions (§4.6) |
| `pinned_backends` | The subscribe would pin one more backend than `max_pinned_backends` (§4.6) |
| `uri_too_long` | The URI is over `_RESOURCE_URI_MAX_LEN` (§4.6) |
| `server_refused` | The server answered the subscribe with an error, which is returned |
| `transport_unsupported` | The server is a `url` entry whose transport the remote holder does not speak: `type: "sse"`, a scheme other than `http(s)`, plain `http` to a non-loopback host, an entry with `headers`, or a url that fails the address vet (§4.11) |
| `not_signed_in` | The server is a `url` entry and neither an edition provider nor its `headersHelper` gives a bearer for its url (§4.11.5) |
| `remote_disabled` | The server is a `url` entry and `mcp_gateway.resource_subscriptions.remote_enabled` is false (§4.11) |

An id that belongs to another session is answered `not_found` by
`resource_unsubscribe`, and never appears in `resource_subscriptions`. A session
cannot learn that another session's subscription exists. Pausing and resuming
are not tools in the first version: a budget pause ends at the UTC day, and a
liveness pause (§4.3) is cleared by calling `resource_subscribe` again with the
same arguments.

#### 4.9.4 Moving onto the webhook RFC

When that RFC's PR 3 lands, each stored resource subscription becomes a webhook
subscription on the `mcp` source with the same id, instruction, budget count,
daily budget and coalescing window (`coalesce.window_secs` 60, not that RFC's
example of 240).
`webhook_subscribe` takes `{"mcp": {"server", "uri"}}` with the refusals above.
The three first-version tools forward to the webhook tools for one release and
are then removed. `kirocrew resource-subs` is replaced by `kirocrew webhook sub`
the same way.

That removal takes away tools agents call and a command operators run, so its PR
lists one `Reader:` line for each:

- `Reader:` agents that call `resource_subscribe`, `resource_subscriptions` or
  `resource_unsubscribe` on `kirocrew-core`.
- `Reader:` operators and scripts that run `kirocrew resource-subs list` or
  `kirocrew resource-subs remove`.
- `Reader:` `data/mcp_tool_titles.json` and `docs/system-specs/modules/cli.md`,
  which name the three tools and the command.

### 4.10 Amendment (2026-10-27): attributing the holder inline

Measured at `8a518e121b` by the Phase 0(b) test. A `claim` names a process, not a
connection. `_apply_claim` (`daemon/control.py`) acts on every connection that
`_CONN_INDEX` (`daemon/identity.py`) holds under the claimed pid, and a connection
is indexed under each pid in its ancestor chain, so every kiro-cli stub sits under
the Kiro Crew server's pid. A holder the server opens in its own process can be
claimed only by naming that pid, and that claim reaches other sessions too. A
tokenless claim retargets every connection under the pid. A tokened claim, while
the pid serves two or more live sessions, clears the identity of every tokenless
connection under it.

So the holder does not use a claim. Its Register carries an inline caller block,
the `caller` that `build_claim_frame` builds from the session's own key and
`channel_id`, with no session token and no ancestor pids. `_caller_from_register`
turns that block into the same `CallerContext` a claim would, so the equality in
§4.4 holds field by field. The holder is indexed under no pid, so no claim can
reach it. A same-uid peer may already register this way (§7).

The Phase 0(b) test compares both routes against the kiro-cli stub's grant caller,
and shows a pid claim retargeting another session's tokenless stub. The Phase 1
test shows the survivor checks keep the shared grant through the kiro-cli stub's
unsubscribe, claim rekey and detach.

### 4.11 Amendment (2026-12-24): remote Streamable HTTP servers

Tracking issue [#58471](https://github.com/kirodotdev/KiroCrew/issues/58471). Measured at
`5ca954bf7b`. The sign-in parts (§4.11.3 to §4.11.5) are as amended by section 11
of [rfc-mcp-events.md](rfc-mcp-events.md) (section 11.5 there lists them); the
text below already reads that way. Implementation:
[#58519](https://github.com/kirodotdev/KiroCrew/pull/58519).

#### 4.11.1 Why the holder of §4.1 cannot serve a `url` entry

The holder is a stub on the gateway daemon (§4.1). A `url` entry has no daemon
backend: the stub rewriter skips every non-stdio entry
(`dashboard/handlers/mcp_gateway_stubs.py`, reason `cannot_stub`), shareability
excludes it as `not_stdio` (`mcp_gateway/shareability.py`), and the session's
engine dials the url itself. `describe-session` has no stub to describe, so a
subscribe is refused `server_not_attached` before any request is sent.

#### 4.11.2 Shape

A second holder kind, `RemoteResourceHolder`, in a new module
`mcp_gateway/resource_holder_http.py`. It has the surface of `ResourceHolder`
(`start`, `wait_ready`, `subscribe`, `unsubscribe`, `close`, `uris`, `is_live`,
the pause reason and code) and reports to the same `HolderListener`. Everything
after the listener (events, coalescer, budget, pause notices,
`session_deliver.deliver`) is shared and unchanged. It runs in the Kiro Crew
server process beside the stdio holders and speaks MCP Streamable HTTP
(2025-03-26) with `aiohttp`; it needs no daemon backend. The service still
starts with the broker (§4.9.2): the broker runs when any server on the gateway
is routed (`mcp_gateway.stub_servers`), and the service when
`mcp_gateway.resource_subscriptions.enabled` is on. Backend sharing
(`mcp_gateway.enabled`) is not needed, and the routed server need not be one the
subscribing session uses. `remote_enabled` is the remote-only switch.

The service picks the kind from the record. A record for a remote server stores
`transport: "http"`, its `url` and its sign-in key (§4.11.5), and has no
`register` or `initialize` key on disk. Remote records are kept in their own
file, `remote-subscriptions.json`, beside the stdio store; a write touches only
the file whose record changed. No header value and no token is stored.

#### 4.11.3 One upstream session per (url, sign-in)

A hosted server may cap MCP sessions per person (one such server allows 8, and
every chat using it holds one). So remote holders do not each open a session.
Each borrows a link from a process registry keyed on the normalized url and the
sign-in key (§4.11.5). One link is one upstream MCP session and one GET
stream:

- `resources/subscribe` goes upstream once per URI per link, refcounted across
  the holders that track it; `resources/unsubscribe` goes upstream only when the
  last holder drops the URI. This is the same idea as the daemon's coalesced
  lease per URI (§4.4).
- An update fans out to every holder on the link that tracks the URI.
- `pin_id` for a remote record is `remote:` plus a digest of the link key, so a
  link counts once against `max_pinned_backends`, like a pooled backend.

Sessions share a link only when they present the same sign-in (§4.11.5), so
sharing a link grants no session anything it did not have.

#### 4.11.4 Subscribe, wire and liveness

At subscribe, for a server the calling session's own agent spec names as a
`url` entry, the service builds the record itself instead of calling
`describe-session`:

1. The entry is the session's effective MCP array element, as its engine is
   given it: project trust, the `tools` allowlist and switch-offs applied, read
   for the session's own checkout. No such element: `server_not_attached`, as
   today. A session on any engine may have one: the holder reads no engine's
   sign-in (§4.11.5).
2. `remote_disabled` unless `mcp_gateway.resource_subscriptions.remote_enabled`
   (default false).
3. `transport_unsupported` for `type: "sse"`, a scheme other than `http(s)`,
   plain `http` to a host that is not loopback, or an entry with `headers`
   (§4.11.5). The url is vetted with `link_unfurl.vet_unfurl_url` exactly as
   remote discovery vets it (`mcp_discovery_remote.py`: any port, a loopback or
   private address allowed, a link-local or metadata address refused), on every
   connect, and the connection is pinned to the vetted address.
4. `denied` when any of the server's tools is switched off for the session
   (`disabledTools`), before anything is sent.
5. `not_signed_in` when neither an edition provider nor the entry's
   `headersHelper` gives a bearer for the url (§4.11.5).

The holder's own `initialize` carries `protocolVersion`
`2025-03-26`, `capabilities: {}` (no elicitation, sampling or roots) and
`clientInfo.name` `kirocrew-resource-holder`. No `resources.subscribe` in the
result: `not_subscribable`, as today.

On the wire: `POST initialize` with `Accept: application/json,
text/event-stream`; the `Mcp-Session-Id` answer is sent on every later request
with `MCP-Protocol-Version`; `notifications/initialized`; then the listen
stream, `GET` with `Accept: text/event-stream`. Notifications that answer no
request arrive only on that stream, so it stays open. Answers to a `POST` are
read as JSON or as an event stream. Server-to-client requests are answered
`-32601`, except `ping` (`{}`). Only `notifications/resources/updated` for a
tracked URI is acted on; every other message is dropped. An SSE event over the
pool's read limit is skipped. Redirects are never followed.

| Failure | Noticed by | What happens |
|---|---|---|
| The server ends the session (idle limit, lifetime, restart) | `404` on any request with the session id, or the GET stream ending followed by a `404` | Initialize again, open the GET stream, re-subscribe every tracked URI, one gap per URI (as §4.3) |
| Network loss, a `5xx` other than `503` | request error, GET stream ends | Reconnect with the §4.3 backoff, one gap per URI |
| `429`, `503` | status, `Retry-After` | Wait (at most 300 s, as the stdio `capacity` wait), reconnect, gap; no pause |
| Access token expired, `401` | the bearer's expiry, the status | Mint one fresh bearer (§4.11.5) and retry once; refused again, pause `sign_in_required` |
| A new sign-in | the next `resource_subscribe` with the same arguments, or a Crew restart | The paused holder starts again with the newer sign-in, one gap (a liveness pause is cleared this way, §4.9.3) |
| `405` on GET, or no `resources.subscribe` | GET status, `initialize` result | Pause `not_subscribable` |
| Crew restart | service start | A record restores, one gap per URI, only when its session's agent spec (stored agent and work directory) still resolves the same url entry with the switch on; otherwise it stays dormant, with no pin and no connection, until the session subscribes again |
| The session's entry is gone, changes url or names another sign-in | every bearer read (connect, ping, admission) and the next `resource_subscribe` | That session's holder leaves the link and pauses `sign_in_required` (saved before anything else reaches it); a new URI is refused. A chat that is open with no live runtime is not a change |
| A tool of the server is switched off for the session | the same reads | Pause, refused `denied` until the tools are on again |

An MCP `ping` every 60 s (§4.3) keeps the session inside a server's idle limit
and presents the current bearer; a server that adopts the latest bearer per
request then keeps the session alive across fresh mints.

#### 4.11.5 Sign-in

Section 11.2 of [rfc-mcp-events.md](rfc-mcp-events.md) sets the credential; in
short:

- The holder reads no KAS grant vault entry and never an engine's OAuth tokens.
  Its bearer comes only from an edition's sign-in provider on the
  `PlatformContext.remote_sign_in` seam (one that serves the url under that
  name), or from the url entry's own `headersHelper`. With neither, the
  subscribe is refused `not_signed_in`.
- The sign-in key names which one: `edition:<provider name>`, or `helper:` plus
  a digest of the helper argv, agent and checkout. It is stored on the record
  and keys the link (§4.11.3) and its pin.
- A bearer is kept until it expires. After a `401` the holder mints one fresh
  bearer and retries once; a second refusal pauses `sign_in_required`. A mint
  that fails backs off instead of pausing.

**The holder never refreshes.** A server may rotate refresh tokens on every use
and revoke the whole family when a spent one is presented again (the OAuth 2.1
reuse rule; one hosted server measured does exactly this). A provider or helper
mints a fresh bearer; no refresh token is ever presented.

Entries with `headers` are refused (`transport_unsupported`) in this version:
resolving `${VAR}` headers is a separate reader of the user's environment.

#### 4.11.6 Not in this amendment

- `type: "sse"` servers, and servers that send updates only on POST response
  streams.
- Holder-side refresh (§4.11.5).
- A remote subscription without the broker: the service starts with it
  (§4.11.2), so a gateway that routes no server serves no remote subscription.
- A planned overlap rotation before a server's absolute session lifetime: the
  lifetime end is a `404`, handled as a session end with one gap.

## 5. Phases

| Phase | Delivers | Exit criteria | Blocked on |
|---|---|---|---|
| 0 | This RFC and two probes | Verdicts recorded under §9: (a) a holder that replays a captured `initialize` against `@modelcontextprotocol/server-everything`, and against one other server that declares `resources.subscribe`, gets the same capabilities as the original client, and the request carries no secret; (b) a gateway test that compares the `CallerContext` a second connection carries, after it registers and is claimed with the session's own session key and `channel_id`, against the session's kiro-cli stub's grant caller on a server that accepts caller identity, and names any field that still differs | nothing |
| 1 | A gateway test proving the second connection shares the grant | With the second connection claimed as in 0(b), the existing survivor checks (`evict_stub_subscriptions`, `detach_stub`, `_handle_resource_subscription`) count it as a sharer, so the kiro-cli stub's detach, unsubscribe or `claim` rekey does not release the shared grant. No survivor check is changed. The existing subscription tests pass unchanged | Phase 0 (b) |
| 2 | `describe-session`, the holder, its store and its liveness, behind the config flag. The holder carries the session's own session key and `channel_id` as an inline caller (§4.10), so its grant caller equals the stub's | `test/fake_pool_mcp_server.py` is extended to accept a subscribe and send a scripted update. The update reaches the holder after (1) the session's kiro-cli stub detaches, (2) the backend process is killed, and (3) the daemon restarts. A changed launch approval pauses the subscription with a reason. A subscribe that would pin one more backend than `max_pinned_backends` is refused with a reason. A holder registered with an inline caller and no ancestor pids is not retargeted by a tokenless or a tokened `claim` on the server's pid, which pins the §4.10 property that no claim can reach it | Phase 0 (a), Phase 1 |
| 3 | Holder updates coalesced per (session, server, URI) and delivered through `session_deliver.deliver` with a `resource` origin, in the `[Webhook wake]` envelope, with the 48-a-day budget and pause (§4.9.2). Moves onto the event buffer and the `session` consumer when rfc-webhook-subscriptions PR 2 lands | One update produces one `[Webhook wake]` per coalescing window, with the URI only inside the framed excerpt. A wake for a busy session queues behind its turn and folds later updates into the queued entry only if they carry the same instruction, an empty one included (a same-id resubscribe with a new instruction delivers a fresh wake); the entry records an opaque digest of the instruction, never the instruction itself, because queue and row meta are not display-redacted. A subscription made with `steer: true` has its wake steered into the busy turn instead, as an automation wake is (a `nudge` row that charges no loop cycle, ending the turn's chat mode as a foreign steer does, and requeued as a `resource_wake` entry if the turn ends without taking it, whose steered row is marked `superseded` once the entry drains or is dropped, so the wake is drawn once; the client hides a resource steer row the turn never took, whether requeued, retracted or dropped); the `steer` choice is read after the wake's charge, so a resubscribe during the charge decides it; a steer that does not land (a Stop or a refusal included) is queued as an unflagged wake is while the turn still runs, and refunded and owed to the next window once the turn has ended; one a person discarded during the steer (a Force Stop, or a cancelled requeued card) is refunded and neither queued nor owed; an update after a same-id resubscribe changed the instruction or `steer` during a steer stays owed; and a resubscribe that omits `steer` keeps the saved choice. A wake for a stopped session starts its kiro-cli. The 49th wake in a UTC day pauses the subscription and reports it once. After a daemon restart one wake per URI arrives, inside the budget | Phase 2 |
| 4 | `resource_subscribe`, `resource_subscriptions` and `resource_unsubscribe` on `kirocrew-core`, and `kirocrew resource-subs list` and `remove` (§4.9.3). Absorbed by `webhook_subscribe` and `kirocrew webhook sub` when rfc-webhook-subscriptions PR 3 lands (§4.9.4) | A session can subscribe, list and remove its own resource subscriptions. Each refusal in §4.9.3 is returned with its reason. Another session's id is answered `not_found` and never listed | Phase 3 |
| 5 | The remote holder of §4.11 behind `mcp_gateway.resource_subscriptions.remote_enabled` (default false): the link registry, the sign-in (§4.11.5), the new refusals and the `sign_in_required` pause | A loopback fake Streamable HTTP server takes a subscribe and pushes an update on its GET stream, which reaches the `RecordingSink` once; an update for an untracked URI is dropped. A `404` on the session id yields a new session, a re-subscribe and one gap per URI. Two sessions on one URI send one upstream subscribe, and the last unsubscribe sends `resources/unsubscribe`. `429` waits `Retry-After` and never pauses; `405` on GET pauses `not_subscribable`. A redirect is not followed. The bearer appears in no log line, store file, event or pause reason. A `401` mints one fresh bearer and retries once. Real-machine: a session on a scratch gateway subscribes on a hosted server and a comment arrives as a wake | Phase 4 |

Phases 1 to 4 need nothing from the webhook RFC. Phase 1 asserts a property of the existing
checks rather than changing them: two connections of one session that present the
same caller already share one grant, so no code path is loosened.

## 6. Backward compatibility

Compatible. Nothing changes unless `mcp_gateway.resource_subscriptions.enabled`
is set and a session subscribes. Sharing a grant between a session's connections
is unchanged: the survivor checks keep comparing the whole `CallerContext`, and a
holder shares the session's grant by presenting the same caller.

§4.11 adds optional fields to the stored holder record (`transport`, `url`, the
sign-in key). A record without them is a stdio record, as before. Remote records
are written only to `remote-subscriptions.json` (§4.11.2), a file an older build
never opens: its writes replace `subscriptions.json` alone, so a downgrade
neither reads nor erases them. The remote subscriptions are inactive on the
older build, and after an upgrade each resumes if it passes the restore checks
of §4.11.4. The switch is off by default, so only an operator who turned it on
can produce one.

## 7. Security considerations

- **No new trust path.** The daemon already accepts a Register that names a
  session key when the kernel reports the daemon's owning gateway as its sender
  (`_caller_from_register` and `_sent_by_owner` in `_resolve_register_identity`,
  both in `daemon/identity.py`); from any other same-uid peer the frame's key is
  ignored. The holder registers from the gateway and uses that path: its Register carries the session's session key and
  `channel_id` as an inline caller, which `_caller_from_register` reads the way
  it reads a claim (§4.10). The holder carries no session token, so none reaches
  a third-party backend's grant caller (§4.4).
- **The server controls only a URI, unless it opens the server-text channel.** An
  update carries a URI the server chose. It reaches the model only redacted and
  inside the webhook RFC's framed excerpt, never as an instruction. A server
  that declares `capabilities.experimental["kirofiles.comment-delta"]` also
  controls its own text in `params._meta["kirocrew/text"]`; only the server can
  open that channel, and no owner setting gates it. That text is redacted, kept
  to 64,000 characters, and placed in a `[Server text]` block with every frame
  and envelope delimiter neutralized; its turn runs with commands, `$` skill
  expansions and chat mode off, and the text is marked as injected (§4.9.2). The subscription's instruction, which the session
  wrote, is the only part of a wake that instructs.
- **A server cannot subscribe a session.** Subscriptions come only from the
  session's own tool call, and the existing routing drops an update for a URI no
  holder subscribed to.
- **Unattended turns.** A wake runs under the subscription's own approval posture
  (webhook RFC §7.6) and never inherits trust from an interactive turn.
- **Flooding.** Coalescing and the daily budget bound the wakes a server can
  cause, and the inbox drain bounds the holder's memory.
- **Remote holder: its bearer (§4.11.5).** It reads no grant vault and no
  engine's tokens. The bearer comes from an edition provider or the entry's own
  `headersHelper` (rfc-mcp-events section 11.2, which also carries the helper's
  launch rules), is kept in memory only until it expires, and is sent only as
  `Authorization: Bearer` to that url's origin. No token or header value reaches
  the store, a log line, an error, an event, a pause reason or a wake.
- **Remote holder: outbound connections (§4.11.4).** Only to the url of an
  entry in the session's own agent spec, which the engine already dials, after
  the same vet remote discovery applies, pinned to the vetted address, https
  unless loopback, no redirects. Nothing else is dialed: no
  discovery, no token endpoint.
- **Remote holder: untrusted stream content.** Only `params.uri` of a
  `notifications/resources/updated` is read, and only when it equals a URI the
  holder tracks; every other message is dropped, each SSE event is size-bound,
  and server requests are declined. No new listener or port is opened.

## 8. Alternatives considered

### 8.1 The daemon holds the subscription itself

An internal stub inside the daemon, as `app_call` uses for one-shot requests, was
the first design. It needs three mechanisms that do not exist:

- A fresh backend sits at `Backend._init_state = "unsent"`. The daemon can drive
  `initialize` on it only through `Backend.prime_initialize`, with a stub's
  captured request, and it holds that request only while the stub's connection is
  live. The docstring of `_acquire_backend` (`src/kiro_crew/mcp_gateway/gatewayd.py`)
  states the consequence: "nothing will initialise a warm backend until a stub
  attaches".
- Respawn and replay run only from a live stub connection's forward loop (the
  `BackendGone` handler in `_handle_connection`). An internal stub would need its
  own copy of that path.
- Updates would need a stream from the daemon to the server. Every control frame
  is one-shot (the module docstring of `daemon/control.py`, and
  `GatewayManager._control_roundtrip` in `src/kiro_crew/mcp_gateway/manager.py`),
  and none of them can push.

The holder avoids all three. It initializes like any client, the existing respawn
path serves it, and updates arrive on its own socket.

### 8.2 Keep kiro-cli running while a chat is subscribed

This costs a kiro-cli process for every waiting chat, and it still leaves the
update with no way to start a turn.

### 8.3 Keep polling

The status quo described in §2.1.

### 8.4 Extend `monitor_watch`

A structured monitor watches one target per session through probes written for
each provider. It cannot watch an arbitrary MCP server, and it still polls.

## 9. Open questions

1. **Order against the webhook RFC.** Answered 2026-10-27 (§4.9). Phase 3 does
   not wait for that RFC's PR 1 and PR 2. It delivers through
   `session_deliver.deliver`, the primitive under the MCP Apps injection path,
   with a new `resource` origin and an in-memory coalescer per key. It does not
   go through `api_mcp_apps_message` itself, whose spool capability and
   20-delivery budget fit a rendered app, not a standing subscription. The wake
   already uses that RFC's envelope. The buffer and its `session` consumer
   replace the coalescer when PR 2 lands, and `webhook_subscribe` absorbs the
   Phase 4 tools when PR 3 lands.
2. **Probe verdicts.** Recorded 2026-10-27.
   - (a) kiro-cli 2.34.1's `initialize`, captured from the wire and replayed
     unchanged to two fresh launches of each server, got the same capabilities
     both times, `resources.subscribe` included, and each server then took a
     `resources/subscribe`. The servers were
     `@modelcontextprotocol/server-everything` 2.0.1 and builder-mcp with its CR
     subscriptions enabled. The request is `protocolVersion`,
     `capabilities.elicitation` (`form`, `url`) and `clientInfo` (`kiro`): it
     carries no secret and nothing that differs per process. Replaying
     `initialize` alone was enough; kiro-cli's earlier `server/discover` probe
     is not needed.
   - (b) A second connection with the session's own session key and
     `channel_id` presents a grant caller equal to the kiro-cli stub's in every
     `CallerContext` field, whether a claim or an inline caller attributes it.
     Only the inline route is safe for a holder the server opens, because a
     claim on the server's pid reaches other sessions' stubs (§4.10).
3. **Reading the resource.** kiro-cli may not expose `resources/read` to the model.
   Should the core server offer a read through the holder, so a woken session can
   read the resource on any server?
4. **Sessions without a dashboard slot.** Channel-born sessions are outside the
   first version. Should a later phase cover them?
5. **Session-written instructions.** §4.5 departs from the webhook RFC's
   operator-owned instruction and rests on the `monitor_start` precedent. Is that
   enough, or should a resource subscription carry no instruction and wake with the
   URI alone?
