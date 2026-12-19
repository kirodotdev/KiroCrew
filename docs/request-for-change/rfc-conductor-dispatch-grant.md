---
title: Dispatch grants — a host-owner-approved card lets a conductor use crew= on turns the owner did not send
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

A companion to the implemented [rfc-conductor-remote-dispatch.md](rfc-conductor-remote-dispatch.md). It amends that document's §4 "Owner-only" rule here, so the implemented document is not edited. It also amends the "one level deep" rule, which is stated in code rather than in that document: the docstring of `authorize_remote_dispatch` (`dashboard/handlers/remote_dispatch_routes.py`) and `caller_is_bound_worker`. With no grant in force, every decision is the one main makes today.

It replaces an earlier draft of this proposal (a default-off config key, `work_ledger.delegated_conductor_dispatch`). A security review of that draft found two gaps, and both shape this design:

1. Nothing proved that the owner authorized the first delegation. The draft checked the root tab's key, role and mode, which name a tab, not the person behind the turn that made the child.
2. The in-process mint witness proved that a mint happened, not that the parent found today is the parent that minted. A parent slot can be closed and replaced under the same key.

**Scope of acceptance.** Phase 1 (an owner grant to a local conductor) is the proposal that asks for acceptance now, and it stands on its own. Phase 2 (sub-grants) and Phase 3 (remote pass-through) are written here so the Phase 1 data shape does not block them, but each needs its own acceptance and may move to a follow-up RFC. Phase 1 can be decided without agreeing how two owners share authority.

## Summary

Add a **dispatch grant**: a scoped, time-limited permission the host owner gives one conductor by confirming a change card. While it is in force, that conductor may use `crew=` verbs on turns the owner did not send (patrol ticks, work-ledger wakes, worker reports), but only for its own open work items and only inside the scope on the card.

Five decisions:

1. **The card confirmation is the owner proof.** The grant card is applied only by a request authenticated as the **host owner** (`_is_host_owner_browser`, `dashboard/handlers/change_cards.py`), not by the ordinary card gate, which also admits Shared Crew teammates. Nothing about the tab or its creator chain stands in for it.
2. **The grant lives in memory and names one slot instance.** It is not written to disk, so a restart ends it. It is bound to the grantee slot's in-memory instance, so a slot closed and reopened under the same key does not inherit it.
3. **The scope is on the card and is checked on every use:** crews, verbs, item scope, a session cap and an expiry. Every granted verb is fenced to a current open item on the holder's own ledger, not only at grant time. Expiry, revoke, a restart, or closing or replacing the grantee each end it.
4. **(Phase 2) A grantee may pass on a grant that is the intersection of its own and the child's request.** The root card states what children may get; a child can never be wider than its parent on any field.
5. **(Phase 3) A grant may travel to a remote crew** only if that crew's owner has opted in, inside that owner's ceiling, as a single-use, lease-bound presentation the peer audits.

Every grant is listed in the UI with its scope and uses, each can be revoked, and every admission it makes is audited, failing closed when the audit cannot be written.

## Motivation

### Current state

Measured at `99c2c8fd38`.

- **The hub gate.** `authorize_remote_dispatch` (`dashboard/handlers/remote_dispatch_routes.py`) admits a `crew=` call only when all eight arms hold. Four matter here:
  - arm 3: the caller slot has no `_lineage_minted`, no `_created_by`, and is not a DM slot (`mode == DM_SLOT_MODE`), so "dispatch stays one level deep" (the docstring of `authorize_remote_dispatch`);
  - arm 4: the slot is persistent, so not an incognito or temporary chat (`ephemeral_caller`), and is a conductor mode root (`slot_is_crew_mode_root`);
  - arm 7: the caller is not the bound worker of any work item (`caller_is_bound_worker`, "what keeps dispatch one level deep across machines");
  - arm 8: the running turn was sent by the owner (`owner_unverifiable_reason`, which reuses `_slot_refusal`, `dashboard/handlers_instances_crew_reads.py`; the test is `_turn_owner_sent is True`, set per turn in `dashboard/chat_turn/turn_entry.py`).
- **Fencing.** `send`, `read`, `stop` and `close` reach a peer slot through `_fenced_target_or_item` (`remote_dispatch_routes.py`). It first accepts the caller's in-memory dispatch record (`_fenced_target`, via `dispatched_by`), which consults no item. It then accepts a slot an open item on the caller's board is bound to (`remote_ingest.holds_peer_slot`, `dashboard/handlers/remote_ingest.py`), and for `close` also a retired binding (`holds_retired_slot`, taken in `_fenced_target_or_item`). That is right for the owner path; it is not an open-item check. A caller holds at most `MAX_CREW_SLOTS_PER_CALLER = 64` crew sessions.
- **The mint witness.** A local `session_create` stamps `_created_by` (`dashboard/session_control_parts/session_create.py`), the creator's ACP session id and `_lineage_minted = True`. The witness starts `False` on every slot object (`dashboard/state_parts/slot_session.py`) and is never restored from disk.
- **The card gates.** Every card apply passes `_is_owner_browser` (`change_cards.py`). That calls `is_owner_dashboard_request` (`dashboard/handlers/source_providers.py`), which admits the host owner **and** an eligible Shared Crew teammate (`teammate_passes_owner_gate`). The stricter `_is_host_owner_browser` (`change_cards.py`, calling `is_host_owner_dashboard_request`, `source_providers.py`) admits the machine owner only; today it gates one card kind, memory send (the `KIND_MEMORY_SEND` branch of `_run_card_step`, `change_cards.py`). Raising a card (`cards.propose`) requires a user-sent turn (`_USER_TURN_OPERATIONS` in `dashboard/handlers/guide.py`, checked against `_turn_user_sent`).
- **Existing grant shapes.** `SafetyOverride.activate_scoped` (`safety_override_grant.py`) is a TTL-bounded, audited, in-memory grant for one scope key. The AWS hand-out holds the first call for an identity until a person confirms it, and that yes lasts until the gateway restarts (`aws_vend/hold.py`). Both are prior art for "a person approves once, memory holds it, a restart ends it".
- **Audit.** `_audit` (`remote_dispatch_routes.py`) writes one SEL record per crew call. It takes no grant id and is best-effort: a failed write is logged at debug and the call proceeds.

### Problems

An owner who runs more than one conductor (a hub conductor plus one lane conductor per crew, or a conductor per repository) hits three walls:

1. **A conductor cannot act on its own wakes.** A patrol tick or a worker's `done` is not an owner-sent turn, so arm 8 refuses every `crew=` verb on it. The conductor can only note the work and wait for the owner to type.
2. **A conductor opened by another conductor cannot dispatch at all.** Arm 3 refuses any slot with `_created_by`, and arm 7 refuses any slot bound to an item. A lane conductor started with `session_create(work_item=)` fails both.
3. **A remote lane conductor cannot be driven from its hub between owner turns.** The hub's `session_send(crew=)`, `session_read(crew=)` and `session_close(crew=)` to it fail arm 8 on the hub. On the remote crew, the lane's own patrol cannot be armed from a hub-sent turn, because the hub marks that send agent-origin (below).

Owners work around this today with file queues and "keeper" workers that wake a lane every few minutes. That costs a model turn per lane per interval and loses `crew=` placement and headroom. No config key lifts the refusal, and the issue asks for a supported path that does not weaken the owner rule for everyone.

## Goals

- The host owner can let a named conductor use named `crew=` verbs on turns the owner did not send, for its own open items, by confirming one card.
- Only a card confirmation in a host-owner-authenticated session makes a grant. A teammate, a tab, a key or a creator chain is never enough.
- The grant is narrow, time-limited, visible, revocable and audited, and its scope is checked on every use.
- (Phase 2) A grantee can pass a grant to a child conductor that is never wider than its own.
- (Phase 3) A remote crew honors a passed grant only if its own owner opted in, only inside that owner's ceiling, once per generation, and only while the hub keeps renewing it.
- With no grant in force, every decision is the one main makes today.
- Generic: nothing assumes a particular number of crews, hosts or conductors.

## Non-goals

- **Workers dispatching.** A grant is held only by a slot running a conductor mode agent (`crew_mode.runs_crew_mode`). A worker never holds one.
- **Reaching the owner's other sessions.** A grant reaches only sessions bound to the holder's own open items (§4). The crew-read routes (`search_chat_history(crew=)`, `list_sessions(crew=)`; `_authorize_crew_read`, `handlers_instances_crew_reads.py`) stay owner-turn only.
- **Creating work items through a grant.** A grant admits `crew=` verbs on items the holder already has; it does not change who may create items. The default scope has no `create`, so on a wake turn the holder cannot start a session for a new item. Conductors can still file a ledger item on any turn today (`work_ledger_record` has no turn-origin check); with the default scope that item has no way to reach a crew. An owner who ticks `create` accepts that an item filed from injected text can be dispatched.
- **Retired-slot cleanup.** Closing a retired binding (`remote_dispatch_routes.py`) stays owner-turn only. A grant never reaches a retired slot.
- **DM, incognito and temporary slots.** The DM-slot refusal (arm 3) and `ephemeral_caller` (arm 4) are never lifted by a grant.
- **A third machine.** A remote lane never gets `crew=` to another crew through a passed grant (§6).
- **Surviving a restart.** The owner confirms again after a restart. Persisting grants is an open question, not a goal.
- **Trust or YOLO.** A grant carries no approval mode. `trust: true` on a remote create (base RFC §4) keeps its own rule.
- **Proof of a physical click.** The proof is a confirmed card action in a session authenticated as the host owner. Whoever holds the host owner's dashboard credential can make it; this RFC does not claim more.

## Design

### 1. The grant

A grant is one in-memory record:

| Field | Meaning |
|---|---|
| `grant_id` | Random id, shown in the UI and the audit. |
| `generation` | Starts at 1; raised on every revoke of this id, so an old presentation can never re-arm it (§6). |
| `holder` | The grantee's slot key **and** its slot instance token (§3). |
| `parent` | `null` for an owner grant; the parent `grant_id` for a sub-grant (Phase 2). |
| `crews` | The crew instance ids it covers, or `*` for every connected crew. |
| `verbs` | A subset of `create`, `send`, `read`, `stop`, `close`. The default is `send`, `read`, `stop`, `close`. `create` is never in the default: the owner must tick it on the card, and the card says it lets text the conductor reads start a new session. |
| `item_scope` | `own_open` (default): any item open on the holder's own ledger at the time of use. Or `own_open_at_grant`: a fixed set of item ids, listed on the card, each still open at the time of use. |
| `max_sessions` | Crew sessions the grant may have open at once, at most `MAX_CREW_SLOTS_PER_CALLER` (64). |
| `expires_at` | Absolute time. Default 8 h, at most 24 h (the scoped-grant ceiling `activate_scoped` already holds). |
| `child_ceiling` | (Phase 2) What a child may get: `crews`, `verbs`, `item_scope` (`none` or `own_open`), `local` (subset of `dispatch`, `patrol`; Phase 3), `max_sessions`, `ttl`, `depth`. `null` means no delegation. Absent in Phase 1. |
| `uses` | A counter per verb, for the UI. |

The store is a per-process map, beside the scoped grants of `SafetyOverride`. Nothing in it is written to disk. A restart loses every grant.

### 2. The card

A new change-card kind, `dispatch.grant`. It can be raised only on a user-sent turn, as every card is (`guide.py`); this RFC adds no wake exception. Two ways:

- the conductor proposes it with `propose_change(kind="dispatch.grant", params=…)` on a turn the owner sent, when it knows it will need to act on wakes;
- the owner opens it from the conductor's row in the grant list (§7), "Grant dispatch".

When a `crew=` call is refused `crew_owner_unverifiable` on a conductor mode slot with no grant, the refusal's hint says a grant would admit it on a turn no person sent. The conductor may propose one on the next turn the owner sends. The conductor cannot raise the card on the wake itself, and Crew never raises one on its own.

The card shows the grantee's title, key and instance token, its parent conductor (if any), and every scope field; for `own_open_at_grant` it lists the item ids. The owner may narrow any field before confirming; never widen past what was asked. `create` is unticked on the card unless the conductor asked for it and the owner ticks it.

**Re-propose cooldown.** A card the owner refused cannot be proposed again for the same grantee for 10 minutes. The proposal is refused with the time left; the owner can still open the card from the grant list (§7) at any time. Only one `dispatch.grant` card per grantee may be pending.

**Apply.** The card is applied only when all of these hold, under the card store's apply step:

1. The request passes the generic card gate (`_is_owner_browser`, `change_cards.py`).
2. The request passes `_is_host_owner_browser` (`change_cards.py`). This is a kind-specific check placed beside the memory-send check and built the same way: on failure the step is aborted, an audit record is written, and the apply is refused `403 owner_only`. A Shared Crew teammate who passes the generic gate is refused here.
3. The scope applied is exactly the scope displayed: the card stores a digest of the rendered scope (after the owner's narrowing), and the apply refuses `plan_mismatch` if the stored grant would differ (the existing `plan_mismatch` path in `_run_card_step`).
4. The grantee slot is live and its instance token equals the one on the card; a grantee replaced in between is refused `grant_holder_replaced`.

So a grant exists only after a confirmed card action in a session authenticated as the host owner, for the exact scope displayed, on the exact slot instance displayed. This closes review finding 1 of the earlier draft, and a second review's finding that the generic card gate also admits Shared Crew teammates.

A grant card that is not applied expires like any card.

### 3. Binding to the slot instance

Each slot object gets an in-memory instance token, minted when the object is built and never persisted (a new field beside `_lineage_minted`, `slot_session.py`). A grant names `(slot key, instance token)`. On each use, `authorize_remote_dispatch` resolves the caller slot and compares its token to the grant's. A slot closed and reopened under the same key, or restored after a restart, has a new token and does not match. This closes review finding 2: the grant follows the object the owner approved, not a name.

In Phase 2 the same token binds each sub-grant edge: a sub-grant names its parent grant, and the parent grant names the parent slot instance, so a parent replaced mid-process ends every grant below it.

### 4. The gate change on the hub

`authorize_remote_dispatch` keeps every arm. A matching grant can stand in for these four checks, and only these:

| Arm | Part a grant may lift | Phase | Never lifted |
|---|---|---|---|
| 3 | `_lineage_minted` / `_created_by`, if the slot holds a sub-grant | 2 | DM slot |
| 4 | `slot_is_crew_mode_root`, if the slot runs a conductor mode agent and holds a sub-grant | 2 | `ephemeral_caller` |
| 7 | bound worker, if the slot runs a conductor mode agent and holds a sub-grant | 2 | — |
| 8 | owner-sent turn, for a turn no person sent | 1 | A turn a person sent that is not the owner's |

Phase 1 lifts only arm 8: a Phase 1 holder is a conductor mode root, so arms 3, 4 and 7 already admit it. Every other arm still refuses: not owner-minted namespace (1), the shared caller resolver (2: app scope, cron or workflow slot, channel turn), private memory (5), a non-owner `user` claim (6). Arm 6 reads `request["user"]`, which the internal-secret MCP request never carries, so it does not refuse a person who typed into the owner's tab. Arm 8 (`_turn_owner_sent is True`) is the only arm that does, and `session_control.crew_*` is not in `_USER_TURN_OPERATIONS`, so the shared resolver does not refuse that person either. A grant that stood in for arm 8 would therefore admit their typed instruction, so it applies only to a turn no person sent (condition 2 below). A slot that does not run a conductor mode agent never matches a grant.

A grant **matches** a call when all of these hold:

1. The grant is live: not expired, not revoked, and (Phase 2) every ancestor grant is live.
2. **No person sent the turn.** The running turn has `_turn_user_sent is not True` (a patrol tick, a work-ledger wake, a worker report). No text that is not the owner's has been steered into it (`_turn_foreign_steered is not True`). A non-owner person's turn (a channel user with a dashboard token, a Shared Crew teammate) gets `not_owner_turn` as today, grant or not. Both flags are gateway memory that the turn runner writes. The gate reads them as `_slot_refusal` reads `_turn_owner_sent`, never from the agent-writable metadata line.
3. The caller slot's key and instance token equal the grant's holder.
4. The verb is in `verbs`; the resolved crew is in `crews`.
5. **The item fence.** The call names, or resolves to, one item on the holder's own ledger, read at the time of the call (`remote_ingest.settled_item`, `dashboard/handlers/remote_ingest.py`), and:
   - the item is open (not accepted, rejected or abandoned);
   - for `own_open_at_grant`, its id is in the grant's snapshot;
   - for `create`, the item is unbound;
   - for `send`, `read`, `stop` and `close`, the target `(crew, slot)` is the item's **current** binding (`worker_instance_id`, `worker_session_key`). The in-memory dispatch record (`_fenced_target`, `dispatched_by`) is never enough on its own, and the retired-binding path (`holds_retired_slot`) is never taken under a grant.
6. A `create` keeps the grant (Phase 2: the grant tree) under its `max_sessions`.

This fence applies to every granted verb on every use, not only at grant time. Under a grant, each of these is refused `grant_item_out_of_scope`:

- a slot in the in-memory dispatch record with no item bound to it;
- a slot bound to an item that has since closed;
- an open item outside the `own_open_at_grant` snapshot;
- a retired binding of an open item;
- a slot bound to an item on another conductor's ledger.

An owner-sent turn needs no grant and is decided as today, including the record and retired-slot paths.

**Audit.** Each grant decision writes one SEL record through a new `_grant_audit`, beside `_audit` (`remote_dispatch_routes.py`). It carries `grant_id`, `generation`, the holder key and instance token, the verb, the crew, the item id, the target slot and the result (`granted`, or the refusal code). Unlike `_audit`, it reports whether the write succeeded. A grant **admission** whose audit record cannot be written is refused `grant_audit_unavailable`, so no grant use goes unrecorded. Refusals and expiries are audited best-effort, as today. SEL records are history only: a grant is live only in the in-memory store, never because an audit line says so. An admitted call raises the grant's `uses` counter.

### 5. Sub-grants (Phase 2)

A grantee whose grant has a non-null `child_ceiling` with `depth ≥ 1` may pass on a sub-grant when it creates a child conductor: `session_create(…, grant={…})`.

**Rule.** The child's authority is the intersection of the parent's `child_ceiling` and the child's request, field by field. On every dimension the result is no wider than the parent grant itself:

| Field | Child value |
|---|---|
| `crews` | parent `child_ceiling.crews` ∩ request ∩ parent `crews` |
| `verbs` | parent `child_ceiling.verbs` ∩ request ∩ parent `verbs` |
| `item_scope` | `own_open` only if parent `child_ceiling.item_scope` is `own_open` and parent `item_scope` is `own_open`; otherwise no grant |
| `local` (Phase 3) | parent `child_ceiling.local` ∩ request |
| `max_sessions` | min(request, parent `child_ceiling.max_sessions`, the parent's unused budget); drawn from the parent's budget |
| `expires_at` | min(request, now + parent `child_ceiling.ttl`, parent `expires_at`) |
| `child_ceiling` | the parent's `child_ceiling`, intersected with any narrower one the request names, with `depth` one less; `null` at depth 0 |

Intersection is computed under the grant store lock at the mint. If `crews`, `verbs` or `item_scope` comes out empty, the child is created without a grant and the reply says `grant_empty_after_intersection`. Narrowed fields are named in the reply. The root card shows `child_ceiling` in full, so every right any descendant can hold was on the card the owner confirmed.

**The item boundary.** A child's items live on its own ledger, which the parent's snapshot does not bound. So:

- a parent whose `item_scope` is `own_open_at_grant` cannot delegate; its `child_ceiling` is forced `null` at apply, and the card says so;
- a child's `own_open` means open items on the child's own ledger, and the child's crew sessions count against the tree's `max_sessions`, so the owner's number bounds the whole tree.

**Two rights, kept apart.** The hub's right to manage the lane (`send`, `read`, `stop`, `close` to the lane's slot) is a use of the **parent's** grant on the parent's own item, whose current binding is the lane (§4). The lane's right to act is the child grant. Revoking the child grant does not stop the parent from closing the lane; revoking the parent ends both.

Revoking or expiring a grant ends every grant below it. The UI shows the tree.

This replaces, for grant holders only, the "one level deep" rule in code on the hub. The depth is the number the owner sets in `child_ceiling`, default 1, and the owner can see every level.

**Tests for the rule.**

- For each field in the table, a request wider than the parent is narrowed to the parent's value, never above it.
- A property test over random parent grants and requests: every field of the child is ⊆ (or ≤) the parent's, and ⊆ the parent's `child_ceiling`.
- A parent with `child_ceiling: null` mints no sub-grant.
- A parent with `own_open_at_grant` cannot delegate, whatever the request.
- A request naming a `local` right absent from the root card's `child_ceiling` gets none.
- A request whose `verbs` or `crews` are disjoint from the parent's gets no grant.
- At depth 0, a child's own `child_ceiling` is `null`, and a grandchild request gets no grant.
- Two children whose requests together exceed the parent's budget: the second gets only what is left.
- A child's `expires_at` never passes the parent's, including after the parent's is shortened by a narrowed re-grant.
- Removing the intersection turns the tests red.

### 6. Remote pass-through (Phase 3)

#### 6.1 What the remote crew knows about the caller today

- **Authentication.** The hub mints a dashboard link on the peer over SSH by running `kirocrew token` there (`instances/token_mint.py`) and keeps it in memory (`instances/ssh_tunnel_manager_tokens.py`). Before a call it trades the link for the peer's session cookie with one `GET /api/status?token=` (`_exchange_link`, `instances/ssh_tunnel_manager_peer.py`) and sends that cookie on every call (`_peer_cookie_header`; `proxy_request`). Writes carry `Origin` naming the peer's own loopback; redirects are refused.
- **What the peer sees.** An owner dashboard session. The peer's own module says so: to the peer, a hub's request "looks like the owner typing" (`dashboard/agent_origin.py`, module docstring). A work-item create passes the peer's `require_owner_dashboard_request` (`dashboard/handlers/remote_work_item.py`, defined at `dashboard/handlers/_shared_access.py`).
- **What the hub tells it.** On a born-bound create, `work_item` carries only `conductor_key`, `item_id`, `title`, `acceptance`, `decision` and `trust` (`WORK_ITEM_KEYS`, `remote_dispatch_mailbox.py`). The peer files it on the board `hub:<conductor_key>`. The `conductor_key` is the hub's word; the peer cannot check it. On a send, the hub adds `turn_origin: agent` (`remote_dispatch_routes.py`), and the peer treats that turn as one no person typed (`agent_origin.py`).
- **What the peer cannot know.** Which hub, which hub conductor, or whether the owner was present on the hub. The cookie proves "someone holding this crew's owner link", and nothing more.
- **Its duplicate check is per item, not per grant.** A create for an item the mailbox already holds is refused, unless the old copy's worker slot is gone, in which case the stranded copy is freed and the create proceeds (`remote_work_item.py`, `_free_stranded_copy`). So a retried create can bind again, and the item check alone cannot stop a grant from being presented twice.

So a passed grant cannot be a credential the peer verifies against the hub, and the peer cannot learn that a hub owner confirmed anything. This RFC does not claim that a remote grant proves a hub-owner confirmation. The trust model is explicit: **the peer owner trusts the holder of its own owner link (the sending principal) to pass grants, inside a ceiling the peer owner set.** What the peer decides is what an agent-origin turn in one bound slot may do on its own, which is the peer owner's call.

#### 6.2 How a grant travels

When a grantee whose `child_ceiling.local` is non-empty creates a remote lane conductor with `session_create(crew=, work_item=, grant={…})`:

1. The hub mints the child grant by §5 and draws its budget. The child's remote half is `local` (a subset of `dispatch`: start local sessions with `work_dispatch` or `session_create` without `crew=`; and `patrol`: arm its own patrol with `monitor_start`) plus `max_sessions` and `expires_at`. There is no `crew` right: a remote lane never gets `crew=` to a third machine.
2. The hub adds `grant` to the create's `work_item`: `{grant_id, generation, nonce, challenge, `hub_boot`, `peer_boot`, `item_id`, `local`, `max_sessions`, `expires_at`}`. `nonce` is fresh random per presentation. `challenge` is the peer's latest renewal challenge (§6.4), read from the peer's status reply with `peer_boot`. `hub_boot` is the hub's boot id. `peer_boot` is the peer's boot id, read from the peer's status reply (a new field on `GET /api/status`, beside a fresh `challenge`).
3. The hub keeps the parent's right to manage the lane (§5, "two rights"). That half needs nothing from the peer.

#### 6.3 What the remote crew verifies

The peer accepts `grant` only when all of these hold, and otherwise creates the slot without it and says so in the reply (`grant_refused` with a reason), so the hub's lane still runs as today:

1. The peer's `work_ledger.remote_dispatch` switch is on (`_preview_on`, `remote_work_item.py`).
2. The peer owner has opted in: a new peer setting `work_ledger.hub_grants`, default off, read on every request. It holds the peer owner's ceiling: which `local` rights are allowed, a `max_sessions` ceiling, a `max_ttl`, and a `lease` (default 10 min, at most 30 min). Being a config value, only the owner can write it (agents cannot write `config.json`).
3. The request passed the owner gate (`remote_work_item.py`), as every work-item create already must.
4. **Single use, one bind per generation.** `peer_boot` equals the peer's current boot id, so a grant made before a peer restart is refused `grant_stale_boot`. `(grant_id, generation, nonce)` has not been seen before: the peer keeps an in-memory set of consumed presentations, of bound generations and of revoked `(grant_id, generation)` pairs until their `expires_at`, and a repeat presentation is refused `grant_replayed`, whether it arrives as a retry, a stranded-copy rebind or a second item. `item_id` equals the item being bound, so a presentation cannot be moved to another item. `challenge` passes the freshness check of §6.4; a stale one is refused `grant_challenge_stale`.
5. **The generation is not yet bound.** Once a presentation of `(grant_id, generation)` has bound a slot on this peer boot, every later presentation of that generation is refused `grant_generation_bound`, even with a fresh nonce, even when the bound slot, its instance or its item copy is gone. A replayed presentation of the bind that succeeded (same nonce, same item, same live slot instance) returns the original result and arms nothing new. A revoked generation stays refused for its life. So a lost success reply never lets a second slot arm: a hub that cannot tell whether its create bound revokes that generation and mints a new one (§6.4, "Revoke") before it presents again.
6. Every field is within the ceiling; `expires_at` is capped at `now + max_ttl`.
7. The create is born bound: the grant attaches to the new slot, its instance token and its mailbox item in the same bind (`bind_work_item`, `remote_work_item.py`), and the presentation is consumed and the generation marked bound in that bind, under one lock, so two concurrent presentations of one generation bind at most one slot. A create that fails after the check consumes the nonce anyway. If it failed before the bind, the generation is still unbound and the hub may send a fresh presentation of it; if the hub cannot tell, it mints a new generation (rule 5).

A peer older than this change refuses `grant` as an unknown `work_item` field, as it does `trust`; the hub sends the create once more without it, and the lane runs as today.

#### 6.4 The lease and revocation

A passed grant is a **lease**. The peer admits a use of it only while all of these hold, checked at each use:

- `now ≤ expires_at` (peer clock, capped by `max_ttl`);
- `mono_now ≤ lease_deadline` (peer lease clock, a suspend-aware monotonic clock, below);
- `generation` is not revoked, and `hub_boot` equals the latest hub boot id the peer has seen for that link.

**Renewal.** The deadline comes from the peer's own clock, so a late delivery cannot move it. The peer issues renewal challenges: each status reply and each pull reply carries a fresh random `challenge`, which the peer records with its monotonic issue time `issued`. The peer keeps only its latest challenge per hub link, plus the one before it, so a pull in flight is not lost. Each hub pull of the lane's item (the existing reconcile, `remote_ingest.py`, which already reconciles `trust_active`) carries `{hub_boot, challenge, live: [(grant_id, generation), …]}` for grants still live on the hub, echoing the newest challenge the hub holds. The peer renews each listed grant only when the echoed challenge is one it still keeps and `mono_now ≤ issued + lease`; it then sets `lease_deadline = max(lease_deadline, issued + lease)`, so the new deadline is measured from when the peer issued the challenge, never from when the pull arrived. A pull with an unknown or older challenge renews nothing, and the peer still drops any of that hub's grants not listed. The initial bind (§6.3) uses the same rule: the create echoes a challenge from the status reply, and the first `lease_deadline` is that challenge's `issued + lease`. A grant past its `lease_deadline` has lapsed for good: a later renewal does not revive it, and the hub must revoke that generation and mint a new one. The peer's reply carries `grants_active` for the item, so the hub sees what the peer still honors.

**Either side restarting drops the grant.**

- Peer restart: the grant store is memory only, and `peer_boot` changes, so an old presentation cannot re-arm (6.3, rule 4).
- Hub restart: the hub has no grants and lists none, and its `hub_boot` changes. The peer drops every grant from an older `hub_boot` on the first renewal or call from the new boot, and in any case when the lease lapses, because nothing renews it.

**Revoke.** On revoke, on expiry or revoke of an ancestor, and on the item's close, the hub pushes `PATCH …/work-item` with `grant: false` (the route that already takes `trust: false`, `api_chat_slot_work_item_patch`, `remote_work_item.py`). Like `trust`, the PATCH takes only `false`; a grant is armed at create and never later. The peer raises the revoked `(grant_id, generation)` into its revoked set. If the push does not land, the next renewal omits the grant, and the lease lapses at the latest one `lease` window later.

**Bounded lag, a hard bound.** A revoked or orphaned grant stops admitting new uses on the peer at most `lease` seconds after the revoke: 600 s by default, 1,800 s at most. This holds even if the revoke push is lost, a renewal is delayed, and the hub never reaches the peer again. Why: after revoke the hub lists the grant in no pull. Every pull that does list it left the hub before the revoke, and it echoes a challenge the peer issued before the hub received it, so before the revoke. That pull sets `lease_deadline` to at most `issued + lease`, which is earlier than revoke + `lease`, however late it arrives. The peer enforces the bound with its lease clock, so wall-clock steps and hub-to-peer clock skew do not move it; challenges and deadlines live in memory and die with `peer_boot`. Both owners see that window: the hub card and grant list show "stops on the peer within `lease` of revoke", and the peer's received-grants list shows the same.

**The lease clock counts suspend.** `mono_now`, `issued` and `lease_deadline` all come from one suspend-aware monotonic clock, one that keeps counting while the machine sleeps: `CLOCK_BOOTTIME` on Linux, `mach_continuous_time` on macOS, and on Windows the interrupt-time clock that includes sleep (`QueryInterruptTime`). `CLOCK_MONOTONIC`, `time.monotonic` where it maps to it, `mach_absolute_time` and `QueryUnbiasedInterruptTime` stop during suspend, so after a wake they would admit work on a lease that has already run out; they are not allowed. If no suspend-aware clock exists on the platform, or reading it fails, the peer fails closed: it drops every hub grant, and a grant is never held across a suspend. It also drops every hub grant on a resume event, when it learns of one, and on any clock-source error at a check. A dropped grant is lapsed for good (see above).

**Budget after a revoke or a hub restart.** The hub does not reuse a revoked grant's sessions, or after a restart the old tree's budget, for a peer until `lease` seconds have passed since the revoke or the restart, or the peer reports zero `grants_active` for them on a pull it answered after that moment. By the hard bound above, no admission under the old grant overlaps the reuse.

**Admissions versus a patrol already armed.** Lapse, revoke and restart block new admissions at once on the peer. A patrol armed under the grant checks the lease at each tick and is stopped at the first tick after lapse; a turn already running finishes, and its tool calls stay under the peer's normal approval policy.

Other ends: the slot closes or is replaced (instance token); the peer owner turns `work_ledger.hub_grants` off (read per request) or revokes the grant in the peer's received-grants list (§7).

#### 6.5 What a remote lane may then do

With a live lease, and only on turns in that one slot:

- **Be woken and sent messages by its hub on non-owner turns.** Hub-side, by §4 and the parent grant. Peer-side nothing changes: the send still carries `turn_origin: agent`.
- **Have its sessions read and closed by its hub.** Hub-side, by §4. The peer's own close of a closed item's worker is unchanged.
- **Arm its own patrol** (`patrol`) from an agent-origin turn.
- **Start further local sessions** (`dispatch`), up to the grant's `max_sessions`, for open items on its own ledger. Each such session is local to the peer and never a grant holder: a passed grant has no `child_ceiling` on the peer.

Peer arm 7 (a bound worker cannot use `crew=`) is unchanged. So "one level deep across machines" still holds for `crew=`: a grant passes one hop, hub to crew, and stops.

#### 6.6 Audit on the peer

The peer writes one SEL record, with the grant fields of §4 plus `hub_boot` and the hub link's label (open question 5), for each accept, refusal (with its code: `grant_refused`, `grant_stale_boot`, `grant_replayed`, `grant_generation_bound`, `grant_challenge_stale`, ceiling), use, renewal, lapse, revoke and drop on hub restart. A use whose audit record cannot be written is refused, as on the hub. The peer owner sees this log in the received-grants list.

**Tests for Phase 3.**

- The same presentation sent twice, as a retry and as a stranded-copy rebind, arms the grant once; the second is refused `grant_replayed`.
- A presentation for item A cannot bind item B.
- A presentation made before a peer restart is refused `grant_stale_boot`.
- After a hub restart, the first call from the new boot drops every grant of the old boot; with no call, they lapse within `lease`.
- A revoked `(grant_id, generation)` presented again is refused; a lost revoke push still ends the grant within `lease`.
- After a presentation of a generation binds, a fresh presentation of that generation (new nonce) is refused `grant_generation_bound`, also after the bound slot is gone and its item copy is freed as stranded; the same presentation replayed returns the first result and arms nothing. Two concurrent presentations of one generation bind at most one slot. A new generation from the hub binds.
- A renewal sent before revoke and delivered after it, with the revoke push lost: the grant still admits nothing once `lease` seconds have passed since the revoke, and the hub's reuse of its budget does not overlap any admission.
- A renewal or a create echoing a challenge older than `lease`, or one the peer no longer keeps, renews nothing or is refused `grant_challenge_stale`; a grant past its `lease_deadline` is not revived by a later renewal.
- A step of the peer's wall clock does not move `lease_deadline`.
- A simulated suspend gap: with an injected lease clock that jumps forward by more than `lease` between two checks, as after a sleep, the grant admits nothing at the second check, and a later renewal does not revive it. The same test with a clock that does not jump (the stopped-in-suspend behaviour) must be shown to fail the check, so the test proves the clock choice.
- A platform with no suspend-aware clock, or a clock read that raises, admits nothing and drops every hub grant; a resume event drops every hub grant.
- A patrol armed under a grant stops at the first tick after lapse.
- A peer with `work_ledger.hub_grants` off creates the lane without the grant and replies `grant_refused`; the lane runs exactly as today.
- A peer accepts a grant only within its ceiling, and caps `expires_at` at `max_ttl`.
- A remote lane never gets `crew=` through a passed grant.
- An audit write failure refuses the use.
- A peer older than Phase 3 refuses `grant`; the hub retries without it and the lane runs.

### 7. UI, revocation and audit

- **List.** Settings → Security gets a "Dispatch grants" section (on a peer, it also lists grants received from hubs, with each one's lease and last renewal). One row per grant: holder title, crews, verbs, item scope, sessions used of max, uses per verb, expires in, parent, and for remote grants the revoke lag. Sub-grants nest under their parent. Each conductor mode slot without a grant has "Grant dispatch", which opens the card (§2).
- **Revoke.** Each row has Revoke; revoking a parent revokes its subtree, and on the hub pushes `grant: false` to every remote lane under it (§6.4).
- **Audit.** Every card apply (and refused apply), sub-grant mint, admission, refusal, expiry and revoke writes one SEL record through `_grant_audit` (§4), with the `grant_id` and `generation`.
- **The grantee sees its grant.** `work_ledger_read` adds a `grant` block (scope, expiry, what is left), so a conductor knows to ask the owner for a new card on its next owner-sent turn instead of failing on its next wake.

## Migration plan

Each phase is one PR, independently shippable and abandonable. Phase 1 is complete on its own; Phases 2 and 3 need their own acceptance and may move to a follow-up RFC.

### Phase 1: owner grant to a local conductor

Grant store, instance token, the `dispatch.grant` card kind with the host-owner apply check, the §4 gate change for arm 8 only (admitting a turn no person sent), the item fence on every verb, `_grant_audit` failing closed, the UI list and revoke, the `work_ledger_read` block. No `child_ceiling`, no sub-grants, no remote fields.

Exit criteria:

- With no grant in force, every call in the existing remote-dispatch suites decides as on main.
- A conductor mode root with a grant is admitted on a patrol turn for an in-scope item and verb, and refused for an out-of-scope crew or verb, and after expiry or revoke.
- **Who sent the turn.** Under a grant, a non-owner person's turn (`_turn_user_sent` true, `_turn_owner_sent` false) gets `not_owner_turn`. So does a patrol or wake turn with non-owner text steered in (`_turn_foreign_steered` true). A missing `user` claim changes neither result.
- **Approver.** A card applied by an internal-auth request makes no grant. A Shared Crew teammate who passes `_is_owner_browser` is refused `owner_only` by `_is_host_owner_browser` and makes no grant. A non-owner channel dashboard user makes no grant. An apply whose scope differs from the displayed scope is refused `plan_mismatch`.
- **Item fence, for each of `send`, `read`, `stop` and `close`:** a slot in the in-memory record with no item, a slot bound to a closed item, an open item outside the snapshot, a retired binding, and another conductor's item's slot are each refused `grant_item_out_of_scope` under the grant. The same calls on an owner-sent turn decide as on main.
- **Item fence, for `create`:** a closed item, a bound item and an item outside the snapshot are refused.
- **Default scope.** A card applied with the default verbs makes a grant without `create`; a `create` under it is refused, on a wake turn too.
- **Re-propose cooldown.** A card refused by the owner cannot be proposed again for the same grantee for 10 minutes, and can after that.
- A grantee slot closed and reopened under the same key is refused; so is a restored slot after a restart, and a card applied after the grantee was replaced (`grant_holder_replaced`).
- A DM slot and an incognito or temporary slot are refused whatever they hold.
- A grant at `max_sessions` refuses the next create `crew_dispatch_limit`.
- An admission whose audit record cannot be written is refused `grant_audit_unavailable`.
- Removing the grant check, the host-owner check or the item fence each turns tests red.

### Phase 2: sub-grants

`child_ceiling` on the card, `session_create(grant=)`, the intersection at mint, the shared budget, cascade revoke, the §4 change for arms 3, 4 (root part) and 7, the UI tree.

Exit criteria: the tests listed under §5, plus:

- A child holding a sub-grant is admitted for an in-scope `crew=` call on a wake turn; a child that runs a non-conductor agent is refused whatever it holds.
- Revoking the parent, or replacing the parent slot, refuses the child's next call; the parent can still close the lane after the child grant is revoked.
- The tree's open crew sessions never exceed the owner grant's `max_sessions`.

### Phase 3: remote pass-through

`grant` in `WORK_ITEM_KEYS`, the peer boot id on `GET /api/status`, the peer setting `work_ledger.hub_grants` with its lease, single-use presentation, one bind per generation, challenge-based renewal on pull, `grant: false` on the PATCH, the peer audit and received-grants list.

Exit criteria: the tests listed under §6.6.

Phase 3 depends on open question 4.

## Backward compatibility

Compatible. With no grant, every decision is unchanged. The new `work_item.grant` field is sent only by a hub that has a grant to pass, and an old peer's refusal of it is retried without it, the same pattern as `trust`. The new peer setting defaults off, and the new status field is ignored by old hubs. Nothing is removed.

## Security considerations

### What moves

The base rule is "a `crew=` call is the owner's own act, on a turn the owner sent". Under a grant it becomes "a session authenticated as the host owner confirmed a card naming this conductor instance and this scope, the grant has not ended, and the call stays on one of the holder's own open items". The owner is still the one who decides; the decision is made once, ahead of time, for a bounded set of acts.

### Threat model

| Threat | Mitigation |
|---|---|
| **Prompt injection.** Text a grantee reads (a worker report, a web page, a PR comment) steers it to dispatch. This is the main residual risk, and it is why the issue was refused as a config key. | The grant reaches only the current binding of the holder's own open items (no new items in the default scope, which has no `create`; no retired slots, no other ledger), the crews and verbs on the card, at most `max_sessions` at once, until `expires_at`. Every use is audited with the grant id, or refused. One revoke ends the tree. |
| **Wrong approver.** A Shared Crew teammate or a channel user reaches the owner's dashboard. | The apply requires `_is_host_owner_browser` (`change_cards.py`), not only the generic card gate that admits teammates (`source_providers.py`). |
| **Scope swapped between display and apply.** | The apply refuses a scope that differs from the displayed digest (`plan_mismatch`). |
| **Slot replacement.** | The grant names the slot instance token; a replacement has another token. Each sub-grant edge depends on its parent's instance. |
| **Stale dispatch record or closed item.** The in-memory record outlives the item it was for. | Every granted verb re-reads the item and its current binding; the record alone is never enough, and retired bindings are owner-turn only. |
| **Forgery through disk.** An agent edits a transcript or metadata line. | Nothing about a grant is on disk. A restart ends all grants. |
| **Widening through sub-grants.** | The child is the intersection of the parent's `child_ceiling`, the parent's own scope and the request, under the store lock; the budget is shared; a snapshot cannot delegate; revoke cascades. Every right a descendant can hold was on the root card. |
| **A non-owner `user` claim.** | Arm 6 still refuses a request that carries one. |
| **A non-owner person types into the conductor's tab.** A channel user with a dashboard token or a Shared Crew teammate. The MCP request has no `user` claim, so arm 6 does not see them. | Arm 8 refuses today and a grant does not lift it for a turn a person sent: the grant matches only a turn no person sent, with no foreign text steered in (§4, condition 2). |
| **A compromised hub.** | It already holds the peer owner's link and can do anything over the owner-only proxy; a grant adds nothing there. What a grant adds on the peer, agent-origin turns acting alone, is bounded by the peer owner's opt-in and ceiling, one slot, single use, a lease, and the peer's own approval policy and deny rules. |
| **Replay of a passed grant.** A retry, a stranded-copy rebind or a copied body. | Single-use `(grant_id, generation, nonce)`, one bind per `(grant_id, generation)` per peer boot, bound to one item and the peer's boot; consumed, bound and revoked sets in memory. |
| **A stale grant on a peer after revoke or hub restart.** | Revoke is pushed, and the lease deadline is checked at every use: it is set from a peer-issued challenge, so no late renewal moves it, and the grant stops within `lease` seconds of revoke (at most 1,800 s). A new hub boot drops the old boot's grants. |
| **Consent fatigue.** A conductor proposes cards until the owner confirms one. | A wake or worker report cannot raise a card (`cards.propose` needs a person-sent turn). Only the host owner can apply one (`_is_host_owner_browser`). A grantee has one pending card. A refused card cannot be proposed again for that grantee for 10 minutes. The card states the scope plainly and lets the owner narrow it. |

### Blast radius

At most: the owner grant's `max_sessions` sessions, on the named crews, for the current bindings of open items the holder tree already has, until the earliest of expiry, revoke and restart. On a peer, at most the peer owner's ceiling, and for at most `lease` after the hub stops renewing. No item is created and, in the default scope, no session is started for a new item; no third machine is reached, no person's own session is touched.

### Fail closed

An unreadable grant store, an unknown grant id, a missing instance token, an unreadable ledger or item, a binding that cannot be read, an audit record that cannot be written, or a crew not in `crews` each refuse with today's code or a named grant code. A peer that cannot read `work_ledger.hub_grants` treats it as off; one that cannot check its consumed set refuses the presentation.

## Alternatives considered

1. **A config key** (the earlier draft, `work_ledger.delegated_conductor_dispatch`). Rejected. It is ambient (every lane, every wake, no scope), and its owner proof was a tab and a creator chain, which the security review showed is not the owner. Reading `_lineage_minted` by name in today's slot map also missed slot replacement.
2. **An owner-turn grant.** The owner types a command in the conductor tab ("let this conductor act on its wakes for 8 h"), and the grant is made on that owner-sent turn. `_turn_owner_sent` is true for any owner dashboard session, so it would need the same host-owner check as the card. It loses the card's scope display, narrowing and digest check, and an owner typing in a busy conductor tab is easy to misread. The card reuses the change-card plumbing the owner already trusts for settings, secrets and MCP servers.
3. **Lanes plus keepers** (today's workaround). The hub writes work as files to a synced folder; a lane conductor on each crew host, started on one owner turn, dispatches locally; a cheap worker wakes each lane every few minutes because the lane cannot arm its own patrol from a hub-sent turn. It needs no code. Its costs: a model turn per lane per interval, file sync latency, and no `crew=` placement, headroom or hub board for those items.
4. **A signed capability token the peer verifies.** The hub signs the grant and the peer checks the signature. Rejected for now: the peer cannot tell one hub from another (§6.1), so it has no key to check against without new pairing, key storage and rotation. Single use and a lease give replay and revocation bounds without a new key.
5. **Relax arm 8 for all wake turns.** Rejected: it opens every verb for every conductor with no person in the loop.
6. **Reuse `SafetyOverride.activate_scoped` directly.** Close in shape (TTL, audit, memory), but it is an approval-mode grant for tool calls. Mixing a dispatch scope into it would let one revoke surface end two unrelated things. The store should sit beside it and share its TTL ceiling and audit style.
7. **A wake exception for `cards.propose`.** Let the conductor raise the grant card on the refused wake. Rejected: it would let injected text raise owner-facing cards on turns no person sent. The owner opens the card, or the conductor proposes it on the next owner-sent turn.

## Relation to #38701

[#38701](https://github.com/kirodotdev/KiroCrew/issues/38701) asks that a chat's own turns the owner did not send (patrol and monitor wakes) may use `crew=` on the remote sessions that chat created. That is the same refusal as #49296, seen from the remote side.

The grant covers that case as a narrower scope. A grant limited to `send`, `read`, `stop` and `close` on sessions the conductor itself created, on its own ledger items, is the #38701 behaviour. It is also owner-approved on a card, time-limited, logged and revocable, which the request asks to keep.

What is new here:

- Conductors that another session opened, not only the owner's own conductor-mode chat.
- `create` for items on the conductor's own ledger, so a multi-item goal does not stall at the first new item. It is not in the default scope: the owner ticks it on the card.
- Sub-grants to lane conductors, and remote pass-through to crews on other hosts, each limited by the parent grant.

If maintainers prefer, Phase 1 can ship alone and covers #38701 in full.

## Open questions

1. **Card or owner turn?** Is a new change-card kind acceptable for this, or should Phase 1 use an owner-turn grant (alternative 2)?
2. **Defaults.** Expiry default 8 h and maximum 24 h; `max_sessions` default 8; `child_ceiling.depth` default 1; peer `lease` default 10 min, maximum 30 min. Should any be a setting?
3. **Item scope.** Is `own_open` (items opened after the grant are covered) acceptable, or should the default be `own_open_at_grant`, which cannot delegate?
4. **Peer opt-in shape.** Config key `work_ledger.hub_grants` with a ceiling (trust the link holder within it), or a card on the peer the first time a hub grant arrives (the peer owner approves the exact grant locally, held in memory like the AWS first-use confirm)? The card is stronger but needs the peer owner present once per peer restart. Phase 3 is blocked on this.
5. **Hub identity on the peer.** Should the hub mint its link with a label (`kirocrew token --label <hub id>`), and the peer record it, so the peer owner can opt in per hub rather than per crew?
6. **Placed creates.** Should `create` cover a create with no explicit `crew=` that placement routes to a crew (`work_item=` alone), or only an explicit `crew=`?
7. **Persistence.** Should a later RFC let the owner make a grant survive a restart, re-confirmed by one card at startup, or is "a restart ends it" the rule?
8. **Where it is listed.** Settings → Security, the conductor's Board, or both?
