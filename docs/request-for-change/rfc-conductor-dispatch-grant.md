---
title: Dispatch grants — an owner-approved card lets a conductor use crew= on turns the owner did not send
status: draft
author: srobroek
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 99c2c8fd38
doc-pr: null
implementation-prs: []
tracking-issues: [49296]
supersedes: []
superseded-by: []
---

# RFC: Dispatch grants

**Status:** `draft`. Nothing built; it changes no code. Answers [#49296](https://github.com/kirodotdev/KiroCrew/issues/49296). Measured at main `99c2c8fd38`. Acceptance requested from a maintainer.

A companion to the implemented [rfc-conductor-remote-dispatch.md](rfc-conductor-remote-dispatch.md). It amends that document's §4 "Owner-only" rule and its "one level deep" rule in this document, so the implemented document is not edited. With no grant in force, every decision is the one main makes today.

It replaces an earlier draft of this proposal (a default-off config key, `work_ledger.delegated_conductor_dispatch`). A security review of that draft found two gaps, and both shape this design:

1. Nothing proved that the owner authorized the first delegation. The draft checked the root tab's key, role and mode, which name a tab, not the person behind the turn that made the child.
2. The in-process mint witness proved that a mint happened, not that the parent found today is the parent that minted. A parent slot can be closed and replaced under the same key.

## Summary

Add a **dispatch grant**: a scoped, time-limited permission the owner gives one conductor by pressing a change card. While it is in force, that conductor may use `crew=` verbs on turns the owner did not send (patrol ticks, work-ledger wakes, worker reports), but only for its own open work items and only inside the scope on the card.

Five decisions:

1. **The press is the owner proof.** The card is applied only from the owner's browser (`_is_owner_browser`, `dashboard/handlers/change_cards.py:1470`, refusing at `:1562`). Nothing about the tab or its creator chain stands in for it.
2. **The grant lives in memory and names one slot instance.** It is not written to disk, so a restart ends it. It is bound to the grantee slot's in-memory instance, so a slot closed and reopened under the same key does not inherit it.
3. **The scope is on the card:** crews, verbs, item scope, a session cap, an expiry, and whether it may be passed on. Expiry, revoke, a restart, or closing or replacing the grantee each end it.
4. **A grantee may pass on a narrower grant.** A sub-grant is minted with a child conductor, is never wider than its parent, and ends when its parent ends. This covers lane conductors on the hub.
5. **A grant may travel to a remote crew** with the create that starts a remote lane conductor there, but only if that crew's owner has opted in. The remote owner's setting is the final authority on the remote side.

Every grant is listed in the UI with its scope and uses, each can be revoked, and every admission it makes is audited.

## Motivation

### Current state

Measured at `99c2c8fd38`.

- **The hub gate.** `authorize_remote_dispatch` (`dashboard/handlers/remote_dispatch_routes.py:234`) admits a `crew=` call only when all eight arms hold. Three matter here:
  - arm 3: the caller slot has no `_created_by` and no `_lineage_minted`, so "dispatch stays one level deep" (docstring, `:248-250`);
  - arm 7: the caller is not the bound worker of any work item (`caller_is_bound_worker`, `:360`; docstring at `:366` "what keeps dispatch one level deep across machines");
  - arm 8: the running turn was sent by the owner (`owner_unverifiable_reason`, `:376`, which reuses `_slot_refusal`, `dashboard/handlers_instances_crew_reads.py:196`; the test is `_turn_owner_sent is True` at `:233`, set per turn at `dashboard/chat_turn/turn_entry.py:314`).
- **Fencing.** `send`, `read`, `stop` and `close` reach only a peer slot that is the bound worker of one of the caller's own items (`_fenced_target`, `remote_dispatch_routes.py:657`). A caller holds at most `MAX_CREW_SLOTS_PER_CALLER = 64` crew sessions (`:103`).
- **The mint witness.** A local `session_create` stamps `_created_by` (`dashboard/session_control_parts/session_create.py:1260`), the creator's ACP session id (`:1279`) and `_lineage_minted = True` (`:1288`). The witness starts `False` on every slot object (`dashboard/state_parts/slot_session.py:340`) and is never restored from disk.
- **Existing grant shapes.** `SafetyOverride.activate_scoped` (`safety_override_grant.py:769`) is a TTL-bounded, audited, in-memory grant for one scope key. The AWS hand-out holds the first call for an identity until a person confirms it, and that yes lasts until the gateway restarts (`aws_vend/hold.py:82`). Both are prior art for "a person approves once, memory holds it, a restart ends it".

### Problems

An owner who runs more than one conductor (a hub conductor plus one lane conductor per crew, or a conductor per repository) hits three walls:

1. **A conductor cannot act on its own wakes.** A patrol tick or a worker's `done` is not an owner-sent turn, so arm 8 refuses every `crew=` verb on it. The conductor can only note the work and wait for the owner to type.
2. **A conductor opened by another conductor cannot dispatch at all.** Arm 3 refuses any slot with `_created_by`, and arm 7 refuses any slot bound to an item. A lane conductor started with `session_create(work_item=)` fails both.
3. **A remote lane conductor cannot be driven from its hub between owner turns.** The hub's `session_send(crew=)`, `session_read(crew=)` and `session_close(crew=)` to it fail arm 8 on the hub. On the remote crew, the lane's own patrol cannot be armed from a hub-sent turn, because the hub marks that send agent-origin (below).

Owners work around this today with file queues and "keeper" workers that wake a lane every few minutes. That costs a model turn per lane per interval and loses `crew=` placement and headroom. No config key lifts the refusal, and the issue asks for a supported path that does not weaken the owner rule for everyone.

## Goals

- An owner can let a named conductor use named `crew=` verbs on turns the owner did not send, for its own open items, by pressing one card.
- The owner's press is the only proof. A tab, a key or a creator chain is never enough.
- The grant is narrow, time-limited, visible, revocable and audited.
- A grantee can pass a narrower grant to a child conductor (local first, then remote).
- A remote crew honors a passed grant only if its own owner opted in, and only inside that owner's ceiling.
- With no grant in force, every decision is the one main makes today.
- Generic: nothing assumes a particular number of crews, hosts or conductors.

## Non-goals

- **Workers dispatching.** A grant is held only by a slot running a conductor mode agent (`crew_mode.runs_crew_mode`). A worker never holds one.
- **Reaching the owner's other sessions.** Fencing (`_fenced_target`) is unchanged: a grant reaches only the holder's own items' sessions. The crew-read routes (`search_chat_history(crew=)`, `list_sessions(crew=)`; `_authorize_crew_read`, `handlers_instances_crew_reads.py:240`) stay owner-turn only.
- **Creating work items through a grant.** A grant admits `crew=` verbs on items the holder already has; it does not change who may create items.
- **A third machine.** A remote lane never gets `crew=` to another crew through a passed grant (see §6).
- **Surviving a restart.** The owner presses again after a restart. Persisting grants is an open question, not a goal.
- **Trust or YOLO.** A grant carries no approval mode. `trust: true` on a remote create (base RFC §4) keeps its own rule.

## Design

### 1. The grant

A grant is one in-memory record:

| Field | Meaning |
|---|---|
| `grant_id` | Random id, shown in the UI and the audit. |
| `holder` | The grantee's slot key **and** its slot instance (§3). |
| `parent` | `null` for an owner grant; the parent `grant_id` for a sub-grant. |
| `crews` | The crew instance ids it covers, or `*` for every connected crew. |
| `verbs` | A subset of `create`, `send`, `read`, `stop`, `close`. |
| `item_scope` | `own_open` (default): any open item on the holder's own ledger. Or `own_open_at_grant`: only items open when the grant was made. |
| `max_sessions` | Crew sessions the grant may have open at once, at most `MAX_CREW_SLOTS_PER_CALLER` (64). Shared down the tree (§4). |
| `expires_at` | Absolute time. Default 8 h, at most 24 h (the scoped-grant ceiling `activate_scoped` already holds). |
| `delegate` | `none`, `local`, or `local+remote`: whether and where it may be passed on. |
| `depth_left` | How many more levels it may be passed down. The card's default is 1. |
| `uses` | A counter per verb, for the UI. |

The store is a per-process map, beside the scoped grants of `SafetyOverride`. Nothing in it is written to disk. A restart loses every grant.

### 2. The card

A new change-card kind, `dispatch.grant`, raised in two ways:

- by the conductor itself with `propose_change(kind="dispatch.grant", params=…)`, when it knows it will need to act on wakes;
- by Crew, when a `crew=` call is refused `crew_owner_unverifiable` or `owner_only` on a conductor mode slot that has no grant: the refusal's hint names the card, and the conductor raises it. Crew never raises one on its own.

The card shows the grantee's title and key, its parent conductor (if any), and every scope field. The owner may narrow any field before pressing; never widen past what was asked. Only one `dispatch.grant` card per grantee may be pending.

Applying the card is the owner proof. The card route already refuses anyone but the owner's browser (`_is_owner_browser`, `change_cards.py:1470`: no internal-auth request, and `is_owner_dashboard_request`, which separates the host owner from a channel user whose dashboard token a messaging channel minted). So the grant exists only after a person who is the owner pressed it. This closes review finding 1: no tab, key, mode or creator chain stands in for the owner.

A grant card that is not pressed expires like any card. An apply checks again that the grantee is live and is the same instance named on the card; a grantee replaced in between is refused `grant_holder_replaced`.

### 3. Binding to the slot instance

Each slot object gets an in-memory instance token, minted when the object is built and never persisted (a new field beside `_lineage_minted`, `slot_session.py:340`). A grant names `(slot key, instance token)`. On each use, `authorize_remote_dispatch` resolves the caller slot and compares its token to the grant's. A slot closed and reopened under the same key, or restored after a restart, has a new token and does not match. This closes review finding 2: the grant follows the object the owner approved, not a name.

The same token binds each sub-grant edge (§4): a sub-grant names its parent grant, and its parent grant names the parent slot instance, so a parent replaced mid-process ends every grant below it.

### 4. The gate change on the hub

`authorize_remote_dispatch` keeps every arm. A grant can stand in for exactly three of them, and only together with a matching grant:

| Arm | Today | With a matching grant |
|---|---|---|
| 3 `_created_by` / `_lineage_minted` | refuse | admitted, if the slot holds a sub-grant |
| 4 `slot_is_crew_mode_root` | refuse unless a conductor mode root | admitted, if the slot runs a conductor mode agent and holds a grant |
| 7 bound worker | refuse | admitted, if the slot runs a conductor mode agent and holds a sub-grant |
| 8 owner-sent turn | refuse | admitted |

Every other arm still refuses: not owner-minted namespace (1), the shared caller resolver (2: app scope, cron or workflow slot, channel turn), ephemeral caller, private memory (5), a non-owner `user` claim (6). A slot that does not run a conductor mode agent never matches a grant.

A grant **matches** a call when all of these hold:

1. The grant is live: not expired, not revoked, and every ancestor grant is live.
2. The caller slot's key and instance token equal the grant's holder.
3. The verb is in `verbs`; the resolved crew is in `crews`.
4. The target is in scope: for `create`, the body's `work_item` resolves on the caller's own ledger (`remote_ingest.settled_item`, `dashboard/handlers/remote_ingest.py:119`) to an open, unbound item, inside `item_scope`; for the other verbs, `_fenced_target` already ties the target to the caller's own item.
5. A `create` keeps the grant tree under its `max_sessions`.

An owner-sent turn needs no grant and is decided as today. An admitted call is audited with `outcome="granted"` and the `grant_id`, through the existing `_audit` (`remote_dispatch_routes.py:170`), and the grant's `uses` counter goes up.

### 5. Sub-grants (attenuation)

A grantee whose grant has `delegate` other than `none` and `depth_left ≥ 1` may pass on a sub-grant when it creates a child conductor: `session_create(…, grant={…})` with the same fields as §1. The sub-grant is checked at the mint, under the grant store lock:

- `crews` ⊆ parent `crews`; `verbs` ⊆ parent `verbs`;
- `expires_at` ≤ parent `expires_at`;
- `max_sessions` ≤ the parent's unused share, and it is drawn from the parent's budget, so the whole tree never exceeds the owner's number;
- `depth_left` < parent `depth_left`; `delegate` no wider than the parent's;
- the child runs a conductor mode agent.

A request that fails any check is refused `grant_wider_than_parent` and the child is created without a grant. A sub-grant's `item_scope` always means the child's own ledger.

Revoking or expiring a grant ends every grant below it. The UI shows the tree.

This replaces, for grant holders only, the base RFC's "one level deep" rule on the hub. The depth is now a number the owner sets on the card, default 1, and the owner can see every level.

### 6. Remote pass-through

#### 6.1 What the remote crew knows about the caller today

- **Authentication.** The hub mints a dashboard link on the peer over SSH by running `kirocrew token` there (`instances/token_mint.py:3`, `:250`) and keeps it in memory (`instances/ssh_tunnel_manager_tokens.py:787`). Before a call it trades the link for the peer's session cookie with one `GET /api/status?token=` (`_exchange_link`, `instances/ssh_tunnel_manager_peer.py:480`, `:507`) and sends that cookie on every call (`_peer_cookie_header`, `:521`; `proxy_request`, `:579`). Writes carry `Origin` naming the peer's own loopback (`:476`); redirects are refused (`:651`).
- **What the peer sees.** An owner dashboard session. The peer's own module says so: to the peer, a hub's request "looks like the owner typing" (`dashboard/agent_origin.py`, module docstring). A work-item create passes the peer's `require_owner_dashboard_request` (`dashboard/handlers/remote_work_item.py:168`, defined at `dashboard/handlers/_shared_access.py:278`).
- **What the hub tells it.** On a born-bound create, `work_item` carries only `conductor_key`, `item_id`, `title`, `acceptance`, `decision` and `trust` (`WORK_ITEM_KEYS`, `remote_dispatch_mailbox.py:80`). The peer files it on the board `hub:<conductor_key>` (`:66`, `:115`). The `conductor_key` is the hub's word; the peer cannot check it. On a send, the hub adds `turn_origin: agent` (`remote_dispatch_routes.py:872`), and the peer treats that turn as one no person typed (`agent_origin.py`).
- **What the peer cannot know.** Which hub, which hub conductor, or whether the owner was present on the hub. The cookie proves "someone holding this crew's owner link", and nothing more.

So a passed grant cannot be a credential the peer verifies against the hub. The hub's cookie already carries the peer owner's full power over the proxy. What the peer decides is narrower: what an **agent-origin turn in one bound slot** may do on its own. That is the peer owner's call, and it is where the peer's authority sits.

#### 6.2 How a grant travels

When a grantee whose grant has `delegate = local+remote` creates a remote lane conductor with `session_create(crew=, work_item=, grant={…})`:

1. The hub checks the sub-grant against the parent (§5) and draws its budget.
2. The hub adds `grant` to the create's `work_item`: `{grant_id, verbs_local, max_sessions, expires_at, patrol}`. `verbs_local` is a subset of `dispatch` (start local sessions with `work_dispatch` or `session_create` without `crew=`) and `patrol` (arm its own patrol with `monitor_start`). There is no `crew` verb: a remote lane never gets `crew=` to a third machine.
3. The hub also keeps the sub-grant itself, which governs the hub's own `send`, `read`, `stop` and `close` to that lane on the hub's non-owner turns (§4). That half needs nothing from the peer: it is a hub decision about the hub's own calls.

#### 6.3 What the remote crew verifies

The peer accepts `grant` only when all of these hold, and otherwise creates the slot without it and says so in the reply (`grant_refused` with a reason), so the hub's lane still runs as today:

1. The peer's `work_ledger.remote_dispatch` switch is on (`_preview_on`, `remote_work_item.py:67`).
2. The peer owner has opted in: a new peer setting `work_ledger.hub_grants`, default off, read on every request. It holds the peer owner's ceiling: which `verbs_local` are allowed, a `max_sessions` ceiling and a `max_ttl`. Being a config value, only the owner can write it (agents cannot write `config.json`).
3. The request passed the owner gate (`remote_work_item.py:168`), as every work-item create already must.
4. Every field is within the ceiling; `expires_at` is capped at `now + max_ttl`.
5. The create is born bound: the grant attaches to the new slot and its mailbox item in the same bind (`bind_work_item`, `remote_work_item.py:222`), and to the new slot's instance token.

A peer older than this change refuses `grant` as an unknown `work_item` field, as it does `trust`; the hub sends the create once more without it, and the lane runs as today.

#### 6.4 What a remote lane may then do

With an accepted grant, and only on turns in that one slot:

- **Be woken and sent messages by its hub on non-owner turns.** Hub-side, by §4. Peer-side nothing changes: the send still carries `turn_origin: agent`.
- **Have its sessions read and closed by its hub.** Hub-side, by §4 and `_fenced_target`. The peer's own close of a closed item's worker is unchanged.
- **Arm its own patrol** (`patrol`) from an agent-origin turn.
- **Start further local sessions** (`dispatch`), up to the grant's `max_sessions`, for items on its own ledger. Each such session is local to the peer and is never a grant holder: a passed grant is always `delegate = none` and `depth_left = 0` on the peer.

Peer arm 7 (a bound worker cannot use `crew=`) is unchanged. So "one level deep across machines" still holds for `crew=`: a grant passes one hop, hub to crew, and stops.

#### 6.5 Revocation on the remote crew

A passed grant ends when any of these happens:

- its `expires_at` passes (peer clock, capped by the peer's `max_ttl`);
- the hub sends `PATCH …/work-item` with `grant: false` (the route that already takes `trust: false`, `api_chat_slot_work_item_patch`, `remote_work_item.py:507`). Like `trust`, the PATCH takes only `false`: a grant is armed at create and never later. The hub sends it on revoke, on expiry or revoke of any ancestor, and on the item's close, and again on the next pull if the first did not land;
- the slot closes, or is replaced (instance token);
- the peer restarts (memory only);
- the peer owner turns `work_ledger.hub_grants` off (read per request), or revokes the grant in the peer's own grant list (§7).

Known gap, as for `trust` today: a hub that cannot reach the peer cannot revoke. The grant then ends at its expiry, at the slot's close, or by the peer owner's hand.

### 7. UI, revocation and audit

- **List.** Settings → Security gets a "Dispatch grants" section (on a peer, it also lists grants received from hubs). One row per grant: holder title, crews, verbs, item scope, sessions used of max, uses per verb, expires in, parent. Sub-grants nest under their parent.
- **Revoke.** Each row has Revoke; revoking a parent revokes its subtree, and on the hub sends `grant: false` to every remote lane under it.
- **Audit.** Every card press, sub-grant mint, admission, refusal, expiry and revoke writes one SEL record through the existing `_audit` path, with the `grant_id`. A use that a grant admitted names it, so the owner can see what each grant did.
- **The grantee sees its grant.** `work_ledger_read` adds a `grant` block (scope, expiry, what is left), so a conductor knows when to ask for a new card instead of failing on its next wake.

## Migration plan

Each phase is one PR, independently shippable and abandonable.

### Phase 1: owner grant to a local conductor

Grant store, instance token, the `dispatch.grant` card kind, the §4 gate change for arms 4 and 8, audit, the UI list and revoke, the `work_ledger_read` block. No sub-grants, no remote fields.

Exit criteria:

- With no grant in force, every call in the existing remote-dispatch suites decides as on main.
- A conductor mode root with a grant is admitted on a patrol turn for an in-scope item and verb, and refused for an out-of-scope crew, verb or item, and after expiry or revoke.
- A card applied by an internal-auth request, or by a non-owner dashboard user, makes no grant.
- A grantee slot closed and reopened under the same key is refused; so is a restored slot after a restart.
- A grant at `max_sessions` refuses the next create `crew_dispatch_limit`.
- Removing the grant check turns the admit tests red.

### Phase 2: sub-grants

`session_create(grant=)`, the attenuation checks, the shared budget, cascade revoke, the §4 change for arms 3 and 7, the UI tree.

Exit criteria:

- A sub-grant wider than its parent in any field is refused `grant_wider_than_parent`, and the child gets no grant.
- A child holding a sub-grant is admitted for an in-scope `crew=` call on a wake turn; a child that runs a non-conductor agent is refused whatever it holds.
- Revoking the parent, or replacing the parent slot, refuses the child's next call.
- The tree's open crew sessions never exceed the owner grant's `max_sessions`.

### Phase 3: remote pass-through

`grant` in `WORK_ITEM_KEYS`, the peer setting `work_ledger.hub_grants`, the peer's checks, `verbs_local`, `grant: false` on the PATCH, the peer's received-grants list.

Exit criteria:

- A peer with `work_ledger.hub_grants` off creates the lane without the grant and replies `grant_refused`; the lane runs exactly as today.
- A peer with it on accepts a grant only within its ceiling, and caps `expires_at` at its `max_ttl`.
- A remote lane with an accepted `patrol` grant arms its patrol from a hub-sent turn; without one it is refused as today.
- A remote lane never gets `crew=` through a passed grant.
- `grant: false`, slot close, peer restart, opt-in off and peer-side revoke each end the grant.
- A peer older than Phase 3 refuses `grant`; the hub retries without it and the lane runs.

Phase 3 depends on open question 4.

## Backward compatibility

Compatible. With no grant, every decision is unchanged. The new `work_item.grant` field is sent only by a hub that has a grant to pass, and an old peer's refusal of it is retried without it, the same pattern as `trust`. The new peer setting defaults off. Nothing is removed.

## Security considerations

### What moves

The base rule is "a `crew=` call is the owner's own act, on a turn the owner sent". Under a grant it becomes "the owner pressed a card naming this conductor instance and this scope, and the grant has not ended". The owner is still the one who decides; the decision is made once, ahead of time, for a bounded set of acts.

### Threat model

| Threat | Mitigation |
|---|---|
| **Prompt injection.** Text a grantee reads (a worker report, a web page, a PR comment) steers it to dispatch. This is the main residual risk, and it is why the issue was refused as a config key. | The grant reaches only the holder's own open items (no new items), the crews and verbs on the card, at most `max_sessions` at once, until `expires_at`. Fencing keeps the owner's other sessions out of reach. Every use is audited with the grant id, and one press revokes the tree. |
| **Forged owner proof** (review finding 1). | Only the card press makes a grant, and the card route admits only the owner's browser. No tab, key, mode, chain or file stands in. |
| **Slot replacement** (review finding 2). | The grant names the slot instance token; a replacement has another token. Each sub-grant edge depends on its parent's instance. |
| **Forgery through disk.** An agent edits a transcript or metadata line. | Nothing about a grant is on disk. A restart ends all grants. |
| **Widening through sub-grants.** | Each field is checked ⊆ the parent at mint, under the store lock; the session budget is shared; depth is the owner's number; revoke cascades. |
| **A non-owner dashboard user.** A messaging channel can mint a dashboard token for an allow-listed user. | `is_owner_dashboard_request` separates them; the card apply refuses at `change_cards.py:1562`. A grant also never admits a call with a non-owner `user` claim (arm 6). |
| **A compromised hub.** | It already holds the peer owner's link and can do anything over the owner-only proxy; a grant adds nothing there. What a grant adds on the peer, agent-origin turns acting alone, is bounded by the peer owner's opt-in and ceiling, one slot, a TTL, and the peer's own approval policy and deny rules, which still apply to every tool call. |
| **A stale grant on a peer after the hub revokes.** | Peer-side TTL cap, `grant: false` sent on revoke and again on the next pull, slot close, peer restart, peer owner revoke. Known gap: an unreachable hub cannot revoke, as for `trust`. |
| **Consent fatigue.** A conductor raises cards until the owner presses one. | One pending card per grantee; a refused card cannot be raised again for that grantee for 10 minutes; the card states the scope plainly and lets the owner narrow it. |

### Blast radius

At most: the owner grant's `max_sessions` sessions, on the named crews, for items the holder tree already has, until the earliest of expiry, revoke and restart. On a peer, at most the peer owner's ceiling. No item is created, no third machine is reached, no person's own session is touched.

### Fail closed

An unreadable grant store, an unknown grant id, a missing instance token, an unreadable ledger, or a crew not in `crews` each refuse with today's code. A peer that cannot read `work_ledger.hub_grants` treats it as off.

## Alternatives considered

1. **A config key** (the earlier draft, `work_ledger.delegated_conductor_dispatch`). Rejected. It is ambient (every lane, every wake, no scope), and its owner proof was a tab and a creator chain, which the security review showed is not the owner. Reading `_lineage_minted` by name in today's slot map also missed slot replacement.
2. **An owner-turn grant.** The owner types a command in the conductor tab ("let this conductor act on its wakes for 8 h"), and the grant is made on that owner-sent turn. This has a real owner proof (`_turn_owner_sent`), and is a reasonable fallback if a card kind is not wanted. It loses the card's plain scope display and narrowing, and an owner typing in a busy conductor tab is easy to misread. The card reuses the change-card plumbing the owner already trusts for settings, secrets and MCP servers.
3. **Lanes plus keepers** (today's workaround). The hub writes work as files to a synced folder; a lane conductor on each crew host, started on one owner turn, dispatches locally; a cheap worker wakes each lane every few minutes because the lane cannot arm its own patrol from a hub-sent turn. It needs no code. Its costs: a model turn per lane per interval, file sync latency, and no `crew=` placement, headroom or hub board for those items.
4. **A signed capability token the peer verifies.** The hub signs the grant and the peer checks the signature. Rejected for now: the peer cannot tell one hub from another (§6.1), so it has no key to check against without new pairing, key storage and rotation. The peer owner's opt-in gives the same "the remote owner decides" property with no new key.
5. **Relax arm 8 for all wake turns.** Rejected: it opens every verb for every conductor with no person in the loop.
6. **Reuse `SafetyOverride.activate_scoped` directly.** Close in shape (TTL, audit, memory), but it is an approval-mode grant for tool calls. Mixing a dispatch scope into it would let one revoke surface end two unrelated things. The store should sit beside it and share its TTL ceiling and audit style.

## Open questions

1. **Card or owner turn?** Is a new change-card kind acceptable for this, or should Phase 1 use an owner-turn grant (alternative 2)?
2. **Defaults.** Expiry default 8 h and maximum 24 h; `max_sessions` default 8; depth default 1. Should any be a setting?
3. **Item scope.** Is `own_open` (items created after the grant are covered) acceptable, or should the default be `own_open_at_grant`?
4. **Peer opt-in shape.** Config key `work_ledger.hub_grants` with a ceiling, or a card on the peer the first time a hub grant arrives (held in memory like the AWS first-use confirm)? The card is stronger but needs the peer owner present once per peer restart. Phase 3 is blocked on this.
5. **Hub identity on the peer.** Should the hub mint its link with a label (`kirocrew token --label <hub id>`), and the peer record it, so the peer owner can opt in per hub rather than per crew?
6. **Placed creates.** Should `create` cover a create with no explicit `crew=` that placement routes to a crew (`work_item=` alone), or only an explicit `crew=`?
7. **Persistence.** Should a later RFC let the owner make a grant survive a restart, re-confirmed by one press at startup, or is "a restart ends it" the rule?
8. **Where it is listed.** Settings → Security, the conductor's Board, or both?
