---
title: A remote crew asks its hub to browse
summary: "Nothing built; it changes no code. Answers [#49663](https://github.com/kirodotdev/KiroCrew/issues/49663); acceptance requested from a maintainer. Verified at `1346d63d43`: remote dispatch only pulls from hub to crew (`remote_ingest.py`, `peer_call`), the peer path fence admits only `api/chat` and `api/stream`, no route lets a crew queue browser work for its hub, and the crew does not learn its hub's identity."
status: draft
author: smeyffret
created: 2026-11-04
last-audited: 2026-12-08
audited-at: 1346d63d43
doc-pr: null
implementation-prs: []
tracking-issues: [49663]
supersedes: []
superseded-by: []
---

# RFC: A remote crew asks its hub to browse

**Status:** `draft`. Nothing here is built. Measured against main `1346d63d43`.
Phase 0 verdict: not yet run.

**Job of this document.** A Kiro Crew maintainer accepts or rejects one design.
A session on a Remote Crew asks its hub to do a browser task in the hub's own
browser, and gets the result back. Phase 1 (delegation) is the decision. Phase 2
(direct browser ops) is here only to show that Phase 1 does not block it.

**Terms.**

- **Hub**: the gateway that registered the crew and holds the SSH tunnel; here, a
  laptop with the owner's sign-in.
- **Crew**: the registered gateway (a cloud desktop). It cannot reach the hub.
- **Browse request**: one task a crew session files for the hub: plain-language
  instructions, an optional start URL, and the result shape it wants.
- **Hub browse session**: the hub chat that runs one browse request.
- **Read op** and **act op**: the two classes `browser_harness/op_classes.py`
  defines for site trust. A read op opens, scrolls or reads a page. An act op
  presses, types, picks, uploads, goes back or switches tabs. An op is unclassed
  when `host_trust_class` returns `""` for it. Today that is `cdp`, `http_get`,
  `ask`, `reflex`, `iframe_target`, `tabs` other than `new` and `switch`, a `js`
  that names a `target_id`, and any op the module does not name.

## Summary

A crew session files a browse request and ends its turn. The hub pulls it over
the existing tunnel, runs it in a visible hub session with the `browser` tool,
and posts back a summary, optional text and screenshots.

Decisions under review:

1. The crew sends a task, not ops, so a hub agent sits between the crew's text
   and the browser.
2. A separate request queue, not the work-ledger mailbox (Design 2).
3. Routes under `api/chat`; the path fence keeps its rows (Design 3).
4. The crew's owner pins one hub (Design 4).
5. Per-crew hub controls, off by default, that no request can widen (Design 6).
6. Kiro's own Chromium only, never the owner's Chrome (Design 6).
7. One hub session and browser context per request (Design 5).
8. At most once: an interrupted run reports `unknown` (Design 8).
9. Page content is not redacted; the owner accepts this at consent (Design 7).

## Motivation

### Current state

- Remote dispatch runs one way. A hub conductor creates a worker session on a
  crew, and the hub pulls its reports on the work-ledger patrol tick (300 s). The
  tunnel opens hub to crew only.
- Every hub-to-crew call passes one helper: a path fence of `api/chat` and
  `api/stream`, a reply size cap and secret redaction. A plain 404 shows the crew
  lacks a route (#42917).
- The browser is the gateway's Browser Harness: one browser per gateway, the
  owner's own Chrome when one runs, else Kiro's own Chromium. Every op passes one
  door, `run_browser_op`.

### Problem

The owner runs agent sessions on a cloud desktop. Many internal sites need the
owner's device-bound sign-in, which only the laptop holds. A crew session cannot
ask the laptop for it. Today the owner copies the request to a laptop chat by
hand and pastes the answer back.

## Goals

- A crew session gets a browser task done on its hub without the owner relaying it.
- The crew never connects to the hub and holds no hub credential.
- The person at the laptop sees every remote request run, and can take over or stop.

## Non-goals

- Direct browser ops from the crew (Phase 2).
- General reverse control: a crew creating arbitrary hub sessions, running hub
  tools other than the browser, or reading hub memory.
- Driving the owner's own Chrome profile.
- Opening a crew's pane on the hub (rfc-remote-crew-pane-relay.md) or limiting
  peer steering (rfc-peer-steer-policy.md).

## Design

### 1. The flow

```mermaid
sequenceDiagram
  participant S as Crew session
  participant C as Crew gateway
  participant H as Hub gateway
  participant B as Hub browse session
  S->>C: file browse request (task, URL, result shape)
  C-->>S: request id, state queued
  loop every 30 s, per consented crew
    H->>C: one pull: write advertisement, list queued
  end
  H->>C: claim (request id, lease, claim token)
  H->>B: new agent-origin session, task as untrusted data
  B->>B: browser tool in its own context, hub gates
  H->>C: renew lease while running
  H->>C: post result (claim token, request id)
  C->>S: queue result as an agent-origin message
```

Filing returns at once, and the result arrives later as a message in the same
session. No tool call stays open, so a 10-minute takeover hold never trips the
crew's 600-second tool-stall watchdog.

The start URL travels base64-encoded in the pull reply, so the pull's redaction
cannot rewrite an exfiltration-shaped URL before the hub's URL gate reads it.

### 2. Queue: a separate one, not the work-ledger mailbox

The work-ledger mailbox does not fit:

- **Direction.** The hub creates a mailbox item and owns its title and
  acceptance. A crew-originated request has no hub item for the patrol pull to
  walk, and its author would write the fields the hub owns.
- **Lifecycle.** A work item can be redispatched to another crew. Redispatching a
  browse request would run it twice.
- **Size.** One ledger entry is capped at 64 KB. Screenshots exceed it.
- **Cadence.** The mailbox is read on the 300 s patrol tick, too long for a person
  waiting on a browse result.

The queue reuses `peer_call` and its plain-404 test, and one call per crew per
tick under a per-crew timeout. It also reuses the request-id resend contract of
session control (#43468) and a Feature Previews switch. The hub's pull is a new
gateway task that runs every 30 s, only for crews with consent on.

Reopen trigger: if crews gain general delegation to the hub, fold browse requests
into a reversed ledger instead of keeping two queues.

### 3. Routes and the path fence

The crew serves four routes under `api/chat`: a pull that writes the hub's
advertisement and lists queued requests, claim, renew a lease, and post a result.
Remote dispatch made the same choice for its work-item routes, so the fence keeps
its two rows.

Reopen trigger: if these routes need an auth rule other than the owner token
every `api/chat` route uses, give them a named, test-pinned fence row.

### 4. Hub binding, advertisement and consent

**Hub binding.** The crew accepts browse calls from one hub. The first
advertisement from a hub shows a one-time confirm on the crew dashboard that names
it. Until the crew's owner confirms, the pull lists nothing and the crew's tool
reports `hub_unconfirmed`. After it, the crew pins that hub and refuses its four
routes to any other gateway with `hub_not_pinned`. Only the crew's owner can
re-pin.

The pin is the hub's `gateway_id` (`gateway_identity.py`). Today only the hub
reads an id over the tunnel: the crew's, from `/api/health`. The hub sending its
own id in each call is new work. The pin stops a second hub from claiming the
crew by mistake. A hostile gateway with the crew's owner token already controls
the crew and can state any id. The pin is no defence against it, and this design
claims none.

**Advertisement.** Each pull writes the hub's `gateway_id`, this crew's consent,
credential and act-op switches, and the hub's version as information only. The
crew's tool reads it before filing.

- **Consent per crew, off by default, durable.** New, stored with the crew's
  registration. Only a person on the hub dashboard sets it, never the internal API
  or a `setting.change` card. Turning it off sends one last advertisement
  with consent off; then the hub makes no call to that crew, and the crew's tool
  reports `consent_off`.
- **The hub-wide switch.** New, in Feature Previews, off by default. Off, the hub
  never polls and the crew's tool reports `no_hub`.

### 5. The hub browse session

On claim, the hub opens a hub browse session for the request and closes it when
the request ends. A chat's context is disposed with the chat
(`session_contexts.py`), so each request gets a fresh conversation and browser
context. The sessions sit in one "Browser for <crew>" folder, where the person
watches, takes over and stops them.

- **Slot.** A dashboard slot, so the live card, the takeover and the in-band
  approval card all reach it, with a remote-browse mark the gates read.
- **Origin of the turn.** The turn is agent-origin (`agent_origin.py`): it holds
  none of the rights a person's typed turn holds. New code makes
  `trusts_all_tools` and `site_grant_host` answer false for the slot. The Trust
  menu is not offered.
- **Agent.** The hub's model, under a spec whose only tool is
  `@kirocrew-core/browser`, on KAS (pinned), behind the gateway-side approval row
  that Phase 0 proves. The task text is wrapped as untrusted data. A hub agent
  with shell or file tools would turn a browse request into code execution on the
  laptop.
- **Governance.** The slot resolves to the hub dashboard's browse ceiling. A hub
  that denies browsing denies remote browsing.

### 6. Hub-side controls per crew

Every check below runs in `run_browser_op`. Appendix B lists what exists today for
each row.

| Control | Rule for a remote-browse slot |
| --- | --- |
| Consent | Per-crew switch, off by default |
| Browser kind | After `supervisor.ensure()`, the connected handle's `choice.kind` must be `kiro_chromium`; anything else, unknown included, refuses `owner_chrome_in_use`, naming `browser.choice`. Never switch browsers for a remote request |
| Context | Always its own context, whatever `browser.isolation` says |
| Credentials | Per-crew switch that narrows `browser.credentials.enabled` and cannot widen it. Off: no cookie is seeded and the sign-in guard signs nothing for this caller. On: a cookie is seeded only when it is a host-only cookie (no `Domain` attribute) for an allowlisted hostname; a domain cookie is never seeded, including `.wiki.example.com` for an allowlisted `wiki.example.com`, because the browser would send it to off-list subdomains. A site whose session cookie is a domain cookie cannot sign in remotely; that is the accepted cost; the guard signs only allowlisted origins |
| Origins | Per-crew allowlist, applied as an app slot's `browserSites` is, so it binds the op, every landing and every sign-in answer |
| Act ops | Read ops run. An act op needs the per-crew act switch and a card, refused `act_not_approved` when unanswered within 2 minutes. Unclassed ops, `js` and `upload` are refused. `tabs list` is unclassed, so the hub agent cannot list its tabs after a popup opens; it works in the tab it opened |
| Request cap | Four queued requests per crew session, one running per crew, and a per-crew daily cap the hub owner sets (default 50), refused `queue_full` |
| Audit | Each SEL row for a browser op names the crew and request id |

**The browser-kind precondition.** With `auto`, a laptop that runs Chrome drives
the owner's Chrome. Remote browsing then refuses every request until the hub sets
`browser.choice` to `kiro_chromium` or `headless`. That setting is gateway-wide:
every local chat on the hub then loses the owner's Chrome. The consent screen
says so.

**The allowlist fails closed.** Each entry is an `https://<hostname>` origin plus a
path pattern, in the `browserSites` syntax (`apps/browser_sites.py`). An IP literal
or a loopback name is refused when the entry is saved. Consent needs a non-empty
allowlist, and an empty one admits no origin. A listed name may resolve to a
private address; listing it is the owner's choice.

**Exact-host cookies.** A parent-domain cookie would also reach every off-list
subdomain, through subresources and redirect hops. The cost: a site whose session
cookie is scoped to a parent domain starts signed out. It signs in only through
the sign-in guard or by the person's takeover. The rule stays.

`upload` is refused because it hands the page files from the laptop. `cdp` reaches
every tab and cookie in the browser.

When credentials are on, the edition's declared sign-in hosts are admitted as
landings, because a sign-in the background signer cannot finish goes on to them
(#47617). Any other page load off the allowlist stops the run.

### 7. Result

The result carries a status, a summary of at most 16 KB and optional text of at
most 64 KB. It may add up to three viewport PNG screenshots as base64 bytes, never
a hub path.
The whole body is capped at 2 MiB. `peer_call` bounds no request body, so the hub
enforces the cap before posting and the crew again on read. The hub adds
screenshots in order while the encoded body fits, and says how many it dropped.

The summary and text pass the scrub remote dispatch applies to agent text bound
for a crew (`_outbound`: exfiltration URLs, then credentials). Page content is
not otherwise redacted. Turning a crew on means that content leaves the laptop,
and the consent screen says so.

### 8. Lifecycle

| State | Entered when | Next |
| --- | --- | --- |
| `queued` | Crew session files | `claimed`, `expired`, `refused` |
| `claimed` | Hub claims; crew issues a claim token and a 120 s lease | `done`, `failed`, `unknown` |
| `done` / `failed` | Hub posts a result with the claim token | terminal |
| `unknown` | Lease lapses, or a restarted hub finds a run it did not finish | terminal |
| `expired` | Not claimed within 10 minutes | terminal |
| `refused` | Hub refuses with a typed code | terminal |

- At most once: a claimed request is never offered again, and `unknown` is never
  re-queued; the session decides whether to file a new one.
- Resends: a claim or result call cut off in transit (`crew_peer_interrupted`) is
  sent again with the same request id. The crew answers from the kept reply.
- Late results: a result without the current claim token, or for a terminal
  request, is refused `request_closed`.
- Clocks: leases and expiry run on the crew's clock alone.
- Run cap: 15 minutes (the 10-minute takeover hold plus work).

The crew session can also see `no_hub` (no advertisement) and `hub_unreachable`.
The second means an advertisement with consent on is older than three pull
intervals. An advertisement with consent off does not go stale.

## Phase 2: direct ops

Phase 2 would let the crew session send `browser` ops one at a time, through an
op request type and a faster pull. Trigger to start: summaries prove too coarse,
seen as repeated follow-ups for one goal or tasks that need a decision between
steps. Phase 1 does not block it: the queue, the advertisement and the Design 6
controls carry over. It needs its own RFC; Appendix A lists what that RFC
inherits.

## Migration plan

Each phase sits behind the hub-wide switch and the crew's own copy of it.

0. **Browser-only boundary proof.** Runs before the queue or consent work. The
   control is a gateway-side approval row that refuses every tool other than
   `browser` on the remote-browse slot, whatever the backend. The session runs on
   KAS, pinned. Exit: tests show the approval row refuses a crafted task's shell,
   file, session and configuration calls. A test also shows KAS's live tool
   catalogue is exactly `browser`; that is a check, not the control. The verdict
   is recorded in this RFC's Status before Phase 3 starts.
1. **Crew queue and tool.** Routes, request store, resend replay, hub pin and
   confirm, filing tool. Exit: with no hub a request expires; a forged late result
   is refused; a resent claim returns the first reply; another gateway gets
   `hub_not_pinned`.
2. **Hub pull and consent.** Exit: consent off yields `consent_off` and no further
   call; the switch off yields no call; an older crew's 404 is skipped.
3. **Hub browse session and gates.** Depends on Phase 0. Blocked on the open
   questions on the act card and identity-provider landings. Exit: each Design 6
   row has a test, among them: an unknown browser kind is refused, and an act op
   waits for the card even with trust-all-tools on. Request B cannot read a
   cookie, storage item or tab from request A.
4. **Result return.** Summary, text, scrub, screenshot bytes, cap, delivery into
   the crew session, restart recovery. Exit: a hub killed mid-run yields
   `unknown`, never a second run.

## Backward compatibility

No existing behavior changes. An older crew answers 404 and is skipped. An older
hub never polls, so a new crew reports `no_hub`. The `browser.isolation` setting
keeps its meaning for every other chat. The browser-kind precondition changes
nothing until the owner sets `browser.choice` to turn remote browsing on.

## Security considerations

**Attacker.** An injected agent on the crew: a poisoned repo, issue or page steers
a crew session into filing requests. A compromised crew is the same case.

**What it reaches.**

- *Credentials on for that crew.* Every allowlisted origin the edition can sign:
  the credential domain lists do not narrow per-origin sign-in. Bulk cookies only
  for exact allowlisted hostnames in both domain lists. With act ops on and each
  card approved, actions as the owner there.
- *Credentials off.* Allowlisted origins only, a private host only if the owner
  lists it. A sign-in the person typed during a takeover ends with that request's
  context.
- *Never.* The owner's Chrome profile and the person's default-context cookies.
  Hub tools other than the browser, hub memory and the hub's dashboard routes. Hub
  files: no `upload`, and screenshots only as bytes the hub takes.

**What bounds it.** The controls in Design 6, a hub agent whose only tool is the
browser, and an agent-origin turn that no trust setting widens. Also a visible
session the person can take over or stop. The hub's model judging the request is
a mitigation, not a control: an injected task can also try to inject the hub
agent.

**Residuals.** Redirect hops are judged after the page commits: the request-stage
guard of #40225 was removed in #47617. A public page that redirects to an off-list
host has already sent that request when the run stops. DNS rebinding between the
gate's lookup and the browser's is not caught (`host_vet.py`). A `navigate` is a
read op and needs no card, so an allowlisted GET URL that approves, unsubscribes
or logs out runs as the owner. Path patterns narrow this; they do not remove it.

Page text returning to the crew is untrusted tool output, as in local browsing.

## Alternatives considered

| Alternative | Why not now | Reopen if |
| --- | --- | --- |
| `ssh -R` reverse port | Opens a crew-to-hub socket and exposes hub routes to the crew | Never for this case |
| Outbound instance transport RFC | Right carrier for many reverse capabilities; too large for one | A second crew-to-hub capability is proposed |
| Direct ops first | More new code and attack surface for latency the use case does not need | Phase 2 trigger above |
| Ride the patrol-tick pull | A 300 s wait, and only boards with crew-bound items are pulled | Remote dispatch gains a shorter general pull |
| Drive the owner's Chrome for remote requests | Its profile is the person's; one browser serves the whole gateway | A per-session browser choice exists, so remote requests can use Kiro's Chromium while local chats keep the owner's Chrome |

**Related draft.** rfc-peer-steer-policy.md (#45638) adds a per-agent
`peerSteer` switch at `send_to_target`. This design never calls `send_to_target`,
so that switch does not stop a crew agent filing browse requests (open question).

## Open questions

| Question | Who decides | What changes |
| --- | --- | --- |
| Is an approval card per act op acceptable when the laptop is unattended? The card is refused where no window is open. | Kiro Crew maintainers | If not, act ops stay off entirely in Phase 1. |
| Should landings on an identity provider behind the edition's sign-in hosts be admitted, or stop the run for a takeover? | Kiro Crew maintainers | Admitted: more sign-ins finish unattended, and the allowlist gains hosts the crew did not list. Stopped: the person signs in by takeover. |
| Should a crew agent with `peerSteer: false` also lose browse requests? | Kiro Crew maintainers | Yes: one switch reads both. No: browse requests need their own key. |

## Effort

AI writes and reviews the code. Humans review Design 4, 6 and 8 and run the
preview test.

- Effort: about 5 to 8 engineer-days of human attention across the five phases.
- Calendar: about 3 to 4 weeks, set by five sequential PRs, CI and review rounds.

## Appendix A: Implementation notes

- Crew routes: `POST api/chat/hub-requests/pull` (writes the advertisement, lists
  queued), `POST api/chat/hub-requests/{id}/claim`,
  `POST api/chat/hub-requests/{id}/lease`, `POST api/chat/hub-requests/{id}/result`.
  All owner-token, like the rest of `api/chat`, and all checked against the pinned
  `gateway_id`.
- Hub calls them through `peer_call`, which applies `_proxy_canonical_path`, the
  `PROXY_REDACT_BUFFER_MAX_BYTES` reply cap and `_redact_peer_payload`, and returns
  `(404, None)` for a plain 404. The 2 MiB cap reuses the value of
  `PROXY_REQUEST_BODY_MAX_BYTES`, which today bounds only the browser-facing chat
  proxy.
- Resends: the request id and replay follow `mcp_session_once._post_once` and
  `session_control_replay.once`.
- Hub pull task: new, iterating registered instances with consent on, modelled on
  `remote_batch_pull.pull_crew` for the one-call-per-crew shape.
- Slot: a dashboard slot per request with a remote-browse mark, created with the
  hub's per-crew folder id (slot create takes `folder_id`). It must be a person's
  dashboard slot: the approval card opens only there (`_person_slot`), so a
  non-dashboard key would refuse every act op. `run_browser_op` reads the mark and applies the checks: the
  connected handle's `choice.kind` after `supervisor.ensure()` (not
  `runs_kiro_chromium`, which answers true while a start is under way and the
  choice is still unset), the forced context (`relay.ensure_session_context`,
  seeded through `seed_context` only when the crew's credential switch is on, with
  each cookie kept only if its domain equals an allowlisted hostname), the allowlist through `_site_gate`, and the
  act gate.
- Sign-in guard: the per-crew credential switch is read in `_may_act`, which
  already keys on the tab's caller. The allowlist reaches the guard as the tab's
  caller URL gate (`OpContext.url_allowed`), which `note_caller` records. The
  guard exists only while `browser.credentials.enabled` is on.
- Act gate: `op_classes.host_trust_class` picks the class (`tabs new` is read,
  `tabs switch` is act, every other `tabs` action is unclassed); the card is
  `browser_card_ask.open_card` widened to act ops on this slot; `trusts_all_tools`
  and `site_grant_host` answer false for it.
- Turn origin: the hub turn and the crew's delivered message carry the
  `agent_origin.py` mark.
- Screenshot bytes: the route reads the PNG at the path `_screenshot` returns,
  base64-encodes it into the result, and deletes the file.
- Crew delivery: the crew queues the result into the requesting slot the way
  `POST api/chat` queues a send on a busy slot.
- Hub pin: the hub's `gateway_id` is read locally with `gateway_identity.gateway_id`
  and sent in each call; nothing sends it today. The crew stores the confirmed id.
- Pull cadence: remote dispatch dropped its own 30 s task for the patrol tick
  (#37673). A browse pull has no patrol to ride on, and once no crew has consent
  it makes no further call.
- Phase 0 backend: KAS projects the spec's `tools` list into the custom
  agent's catalogue (`to_client_custom_agent`, `_project_tools`). Codex enforces
  `tools: []` only at the permission request (`turn_spec_hooks.py`). Claude Code
  mounts a control-plane server the spec names per tool whole, and the server
  refuses a call to a tool a per-tool `excludedTools` entry matches, though it may
  still list it (`agent-host-contract.md`). The gateway-side approval row is the
  control for every backend. It builds on the heartbeat agent's restricted
  toolset and gateway-side allowlist (`spec_rebuild.py`, `_heartbeat_approval`).
- What a Phase 2 RFC inherits: ops enter through `run_browser_op` under the
  remote-browse slot; op arguments get the start URL's encoding (Design 1);
  screenshots travel as bytes; each op has an op id and lease, and an interrupted
  act op reports `unknown`. Sub-second latency needs a long-poll per crew under
  the 120 s tunnel idle bound; the owner closed a long-poll for remote-dispatch
  reports unmerged (#39528), so Phase 2 must make its own case for one.

## Appendix B: Evidence at 1346d63d43

| Claim | Source |
| --- | --- |
| Hub only pulls; peer never connects back | `src/kiro_crew/dashboard/handlers/remote_ingest.py` (module docstring); `src/kiro_crew/dashboard/handlers/remote_puller.py` (module docstring); `docs/request-for-change/rfc-conductor-remote-dispatch.md` (Summary, Backward compatibility) |
| Pull on the 300 s patrol tick, 30 s puller dropped; board cut-off 10 s; item pull 4 s | `src/kiro_crew/conductor_patrol.py` (`PATROL_INTERVAL_SECS`); `src/kiro_crew/work_ledger_remote.py` (`REMOTE_PULL_FRESH_SECS`); `src/kiro_crew/dashboard/handlers/remote_puller.py` (`BOARD_TIMEOUT_SECS`); `src/kiro_crew/dashboard/handlers/remote_ingest.py` (`PULL_TIMEOUT_SECS`); commit `f00bdf758f` (#37673) |
| One batch call per crew per tick; plain 404 falls back | `src/kiro_crew/dashboard/handlers/remote_batch_pull.py` (module docstring) |
| Long-poll for reports closed unmerged | `docs/request-for-change/README.md` (Index row for `rfc-conductor-remote-dispatch.md`) |
| Mailbox exists because the hub created the item; hub owns title, acceptance | `src/kiro_crew/remote_dispatch_mailbox.py` (module docstring, `WORK_ITEM_KEYS`) |
| Path fence is `api/chat`, `api/stream`, new rows explicit and test-pinned | `src/kiro_crew/dashboard/handlers_instances_peer.py` (`_PROXY_ALLOWED_PREFIXES`) |
| `peer_call`: fence, reply cap, redaction, plain 404; body not size-checked | `src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py` (`peer_call`) |
| 2 MiB body cap enforced on the chat-proxy route only | `src/kiro_crew/dashboard/handlers_instances_peer.py` (`api_instances_proxy`) |
| A version skew never refuses; a down crew or an unreadable version still does; plain 404 means a missing route | `src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py` (`check_version`, `skewed_reply`) |
| Agent text bound for a crew is scrubbed | `src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py` (`_outbound`) |
| Redaction covers secrets in decoded JSON strings | `src/kiro_crew/dashboard/handlers_instances_peer.py` (`_redact_peer_payload`) |
| Request-id resend for crew calls | commit `90239b3fb2` (#43468) |
| Stable random gateway id per data home. The hub reads the crew's id from the crew's credential-free `/api/health` and compares it with its own locally; the hub's id does not cross the tunnel | `src/kiro_crew/gateway_identity.py` (module docstring); `src/kiro_crew/instances/ssh_tunnel_manager_transport.py` (`_peer_gateway_id`, `_peer_identity`, `_chain_cycle_reason`) |
| Agent-origin mark removes person rights | `src/kiro_crew/dashboard/agent_origin.py` (module docstring) |
| Body cap 2 MiB; redaction buffer 8 MiB; tunnel read-idle 120 s | `src/kiro_crew/instances/constants.py` (`PROXY_REQUEST_BODY_MAX_BYTES`, `PROXY_REDACT_BUFFER_MAX_BYTES`, `DEFAULT_PROXY_READ_IDLE_TIMEOUT_SECS`) |
| Crew HTTP body limit 60 MiB | `src/kiro_crew/dashboard/server.py` (`start_dashboard`), its `web.Application(client_max_size=...)` |
| One door `run_browser_op`: lock, tab binding, governance re-check, hold, live card | `src/kiro_crew/dashboard/handlers/browser_ops.py` (module docstring, `_OP_LOCK`, `caller_checked_call`, `_open_turn`, `_bind_target`, `_held`, `run_browser_op`) |
| Per-chat contexts under `per_session`; default `shared`; disposed when the chat ends; person's cookies never reach a chat's context | `src/kiro_crew/browser_harness/session_contexts.py` (module docstring); `src/kiro_crew/dashboard/handlers/browser_ops.py` (`_bind_target`) |
| Slot create takes a `folder_id` at birth | `src/kiro_crew/dashboard/chat_api/slot_create.py` (`api_chat_slot_create`) |
| Each new context seeded from the edition provider, every cookie in both domain lists | `src/kiro_crew/browser_harness/supervisor.py` (`HarnessSupervisor.seed_context`); `src/kiro_crew/browser_harness/credentials.py` (module docstring) |
| App slots narrow the gate with `browserSites`; origin plus path-pattern syntax | `src/kiro_crew/dashboard/handlers/browser_ops.py` (`_site_gate`, `slot_sites`); `src/kiro_crew/apps/browser_sites.py` (module docstring) |
| In-band card for `js`, `cdp`, `http_get`, `upload`; the default spec grants all of `@kirocrew-core`; lifted by trust-all and YOLO, never in a Dashboard card's turn; refused where nobody can answer | `src/kiro_crew/dashboard/handlers/browser_card_ask.py` (module docstring, `_person_slot`, `_card_turn`, `trusts_all_tools`); commits `21a62f9aa2` (#42496), `deb0a98019` (#49047) |
| `_card_turn` reads card-turn marks only, not the agent-origin mark | `src/kiro_crew/dashboard/handlers/browser_card_ask.py` (`_card_turn`); `src/kiro_crew/dashboard/card_send.py` (`card_turn_seen`) |
| Read and act op classes; `ask`, `reflex`, `iframe_target` in `NO_HOST_TRUST_OPS`; `navigate` is a read op; `host_trust_class` gives `tabs new` read, `tabs switch` act, and `""` for every other `tabs` action, `tabs list` included | `src/kiro_crew/browser_harness/op_classes.py` (`READ_ONLY_OPS`, `CARD_ONLY_OPS`, `NO_HOST_TRUST_OPS`, `_OPEN_OPS`, `_ACT_OPS`, `host_trust_class`) |
| `ask` is route-only; `run_op` checks only takeover first | `src/kiro_crew/browser_harness/ops.py` (`OPS`, `run_op`) |
| Screenshot returns a hub path, with no size bound | `src/kiro_crew/browser_harness/ops.py` (`_screenshot_path`, `_screenshot`); `src/kiro_crew/mcp_tools/browser.py` (`_result_text`) |
| Tool redaction is credentials and exfiltration URLs | `src/kiro_crew/mcp_tools/browser.py` (`_redacted`) |
| Hold 10 min; takeover idle 5 min; lock wait | `src/kiro_crew/browser_harness/budgets.py` (`HOLD_TIMEOUT_S`, `TAKEOVER_IDLE_S`, `LOCK_WAIT_S`) |
| 600 s tool-stall watchdog and keepalive while parked | `src/kiro_crew/dashboard/handlers/browser_ops.py` (module docstring); `src/kiro_crew/mcp_tools/browser.py` (`KEEPALIVE_PATH`, `HOLD_KEEPALIVE_SECS`) |
| Browser order prefers owner's Chrome; `browser.choice` is one gateway-wide setting | `src/kiro_crew/browser_harness/discover.py` (module docstring, `CHOICES`) |
| `runs_kiro_chromium` answers true while a start is under way with no choice yet | `src/kiro_crew/browser_harness/supervisor.py` (`HarnessSupervisor.runs_kiro_chromium`) |
| Allow sheet waits without deadline | `src/kiro_crew/browser_harness/supervisor.py` (module docstring) |
| Credentials opt-in, both domain lists for bulk cookies, never the owner's Chrome | `src/kiro_crew/browser_harness/credentials.py` (module docstring, `PlacedCookies`) |
| Per-origin sign-in not narrowed by domain lists; bounded by the caller's URL gate, switch, ceiling | `src/kiro_crew/browser_harness/sign_in_guard.py` (module docstring, `SignInGuard._callers`); commit `97de990390` (#46406) |
| `_may_act` keys on the tab's caller; the guard exists only while credentials are on | `src/kiro_crew/browser_harness/sign_in_guard.py` (`SignInGuard._may_act`, `prepare`) |
| Guard never refuses; bounce goes on to sign-in hosts; request-stage nav guard removed | commit `7d0322913c` (#47617) |
| URL gate judges spelling; gateway refuses names answering loopback or link-local, admits private | `src/kiro_crew/browser_harness/url_gate.py` (module docstring, `target_is_public`); `src/kiro_crew/browser_harness/host_vet.py` (module docstring) |
| Governance resolves per session key | `src/kiro_crew/browser_harness/governance.py` (`browse_denied`) |
| Per-session tabs and takeover in the live hub | `src/kiro_crew/browser_harness/live_hub.py` (`LiveHub.bind_target`, `LiveHub.bind_context`, `LiveHub.claim`) |
| Restricted toolset with a gateway-side allowlist; spec `tools` list; KAS projects that list into the custom agent's catalogue; Codex enforces `tools: []` only at the permission request; on Claude Code a control-plane server the spec names per tool mounts whole, and a per-tool `excludedTools` match is refused server-side | `src/kiro_crew/agent_parts/spec_rebuild.py` (`_write_heartbeat_spec`); `src/kiro_crew/agent_spec_schema.py` (`_SCHEMA_FRAGMENTS`); `src/kiro_crew/acp/kas_agents.py` (`to_client_custom_agent`, `_project_tools`); `src/kiro_crew/dashboard/chat_turn/turn_spec_hooks.py` (`_notice_steer_upgrade`); `docs/system-specs/modules/agent-host-contract.md` (section 10, custom-agent row) |
| Page reads run in an isolated world | `src/kiro_crew/browser_harness/frames.py` (module docstring, `WALKER_WORLD`) |

What exists today, per Design 6 row:

| Control | Exists today |
| --- | --- |
| Consent | No |
| Browser kind | One supervisor per gateway; `browser.choice` is gateway-wide and `auto` prefers the owner's Chrome |
| Context | `browser.isolation: per_session` gives each chat its own context; gateway-wide, default `shared` |
| Credentials | Bulk cookies seeded into each new context, scoped by both domain lists; per-origin sign-in by the sign-in guard, scoped only by the switch, the caller's URL gate and the ceiling (#46406) |
| Origins | Public http(s) plus listed loopback origins; names resolving to loopback or link-local refused; an app slot's `browserSites` narrows the gate |
| Act ops | In-band Allow/Deny card for `js`, `cdp`, `http_get` and `upload` only |
| Request cap | No |
| Audit | SEL rows per browser op |

Not verified by a code read:

- that a hub session runs with `browser` as its only tool on the pinned backend
  (Phase 0 proves it);
- that the sign-in hosts an edition declares cover every landing its sign-in
  reaches.

## Appendix C: Sources

- Design review council, round 1, 2026-11-04: brief, three seat reports
  (Anthropic, OpenAI, Moonshot) and synthesis, measured at f713818fe1. Refreshed
  2026-12-08: every cited source above was re-read at 1346d63d43.
- Design review council, round 2, 2026-12-08: three seat reports (Anthropic,
  OpenAI, Moonshot) at 1346d63d43, and the author's rulings on hub binding, the
  browser-only proof, the owner's Chrome and per-request sessions.
- `docs/request-for-change/rfc-conductor-remote-dispatch.md`
- `docs/request-for-change/rfc-remote-computer-use.md`: shares the pull shape and
  the rule that a switch on the driven machine holds against a compromised
  gateway; it drives native apps through an executor, so the two stay separate.
- `docs/request-for-change/rfc-outbound-instance-transport.md`
- `docs/request-for-change/rfc-remote-crew-pane-relay.md`
- `docs/request-for-change/rfc-peer-steer-policy.md`
- `docs/system-specs/modules/browser.md` (Credentials, Per-chat contexts)
