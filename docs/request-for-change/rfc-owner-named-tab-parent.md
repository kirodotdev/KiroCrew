---
title: An owner-named tab parent — nest a tab in the sidebar without giving its parent any reach
summary: "Accepted 2026-12-14 by maintainer iamwhatever, who approved and merged [#48697](https://github.com/kirodotdev/KiroCrew/pull/48697). Phase 1 (record and nest) is built in [#54479](https://github.com/kirodotdev/KiroCrew/pull/54479); Phase 2 (survive a restart) is not. Verified before Phase 1 at `7d9ab02898`: `POST /api/chat/slots` (`dashboard/chat_api/slot_create.py` `api_chat_slot_create`) reads no parent, and `_created_by` is both the sidebar's nesting source and session control's reach record (`_created_by_other`). Proposes an owner-only `parent` on that route, stored as `_nest_parent`, read only by `lineage_parents`, and checked against the crew log on restore. Tracks [#48348](https://github.com/kirodotdev/KiroCrew/issues/48348)"
status: accepted
author: rnoack1
created: 2026-12-07
doc-pr: 48697
implementation-prs: [54479]
tracking-issues: [48348]
supersedes: []
superseded-by: []
---

# RFC: An owner-named tab parent — nest a tab in the sidebar without giving its parent any reach

**Status:** accepted. Maintainer iamwhatever accepted this design on 2026-12-14 by approving and
merging this document's pull request, [#48697](https://github.com/kirodotdev/KiroCrew/pull/48697).
Phase 1 is built in [#54479](https://github.com/kirodotdev/KiroCrew/pull/54479); Phase 2 is not.
The current state below was measured before Phase 1, against `main` at `7d9ab02898`; paths are
under `src/kiro_crew/`. The open questions below are still open and are settled before the phase
they affect is built.

## Summary

Let the host owner's request to `POST /api/chat/slots` name a `parent` tab. The gateway records it as a
new slot field, `_nest_parent`, kept apart from `_created_by`. Only the sidebar's nesting join reads
it. Nothing that decides reach, approvals, lineage or turn attribution reads it, so the parent's
agent gains no right over the new tab.

## Motivation

### Current state

- The sidebar's conductor view (the `conductor` lane in `website/src/pages/chat-sidebar/lanes.ts`,
  labelled "sessions nested under the session that opened them") nests a row by its `parent`. The
  folder and flat views do not nest, but their "Group by kind" sections read the same `parent`:
  `makeKindOf` (`website/src/pages/chat-sidebar/kindSections.tsx`) files a row in the "From bots"
  section when its `parent` chain reaches a Bot's row. The `parent` comes from `_attach_slot_parents`
  (`dashboard/state_parts/slots_frame.py`), which builds it from `lineage_parents`
  (`dashboard/session_memory.py`). That join reads the crew-log fold, and before a child's
  first turn it falls back to the row's own `created_by`, gated on `lineage_minted`.
- `created_by` is `slot._created_by`. At mint, `session_create` and its fork path set it to the caller
  (`create_session` in `dashboard/session_control_parts/session_create.py`, `fork_session` in
  `dashboard/session_control_parts/session_tree.py`), and the cron paths set a cron's own stamp
  (`api_chat_slot_create` in `dashboard/chat_api/slot_create.py`, `_api_chat_send` in
  `dashboard/chat_api/chat_send.py`, `_with_cron_creator` in `dashboard/chat_fork.py`). A restored claim
  is kept only when the crew log's creation record names the same creator (`_read_created_by` in
  `dashboard/slot_persistence/metadata_codec.py`).
- `_created_by` is also the reach record. `_created_by_other`
  (`dashboard/session_control_parts/caller_access.py`) fences a caller to the slots it created.
  Approval inheritance (`_verified_child` in `dashboard/approval_inheritance.py`, `_vouched_creator_of`
  in `dashboard/chat_turn/tool_approval.py`), crew-log attribution (`_crew_log_lineage` in
  `dashboard/chat_turn/crew_log_attribution.py`), turn admission (`_turn_admit` in
  `dashboard/chat_turn/turn_admission.py`) and `is_root_session` (`dashboard/card_lifecycle.py`)
  read it too.

### Problem

**Who hits it.** A host owner who runs their own tooling from a tab: a shell script, started in a
work tab, that opens helper tabs for that work through `POST /api/chat/slots` with the owner's
dashboard token. One example is a review loop where a tab working on a change opens one tab to
review it and one to fix what the review finds.

**What they see today.** In the sidebar's conductor view, a helper the work tab's agent opens with
`session_create` sits under the work tab. A helper the script opens lands there as a top-level row,
among every other open tab. With a few work tabs each opening helpers, the conductor view is a flat
list for exactly the tabs it exists to group, and the person cannot tell which helper belongs to
which work tab without opening each one. The script cannot fix this itself.
`POST /api/chat/slots` takes no parent, and `session_create` binds to the calling session's own
agent, so a script started from a tab cannot speak for that tab. So the tooling keeps its own
parent record, while the sidebar, the Sessions table and the slot frame's `parent` stay flat.

**Why a folder does not cover it.** Folders can nest (`parent_id` in `create_folder_record`,
`dashboard/chat_folders_records.py`), and a new tab can be filed into one (`folder_id`), so a
script could make a folder per work tab. That gives a different tree from the one asked for:

- The work tab would sit beside its helpers inside a made-up folder, not above them. Nesting puts
  the helpers under the work tab's own row in the conductor view, the same place `session_create`
  puts them.
- A folder is not just a label. A chat's project directory and steering come from its folder chain
  (`_resolve_folder_project_dir` and `_resolve_folder_steering_dirs` in
  `dashboard/chat_folders_paths.py`), so a folder per work tab adds a layer the person did not
  choose to that chain. Those folders also stay after the work tab closes, until someone runs the
  folder cleanup (`POST /api/chat/folders/cleanup`, `dashboard/chat_folder_cleanup.py`), which exists
  because folders that agents make on the fly already pile up.
- A tab has one folder. Folders are how the person sorts their own work, by project or topic. A
  folder per work tab spends that one place on bookkeeping.
- Nothing outside the sidebar reads a folder as a parent. The Sessions table and the slot frame's
  `parent` would still show the helper as standing alone.

Setting `_created_by` from the request is not the fix. As the issue's triage comment says, that
stamp carries reach: the named parent's agent would reach the new tab, and approvals and lineage
would follow it. That is a new right, which the issue rules out.

## Goals

- The host owner's request can name an open tab as the new tab's parent, and the sidebar's
  conductor view nests it there. The Sessions table nests it once Phase 2's fold carries the edge,
  because its rows carry no slot fields for the Phase 1 rule to read (see the `lineage_parents` docstring in
  `dashboard/session_memory.py`).
- The named parent's agent gains nothing: no session-control reach, no approval inheritance, no
  lineage or attribution edge.
- One nesting join stays the only place that turns edges into `parent` payloads.

## Non-goals

- Changing who can reach a tab. `_created_by` keeps its meaning.
- Setting a parent after birth, or moving a tab between parents.
- A parent for app-token, member or cron requests.
- Waking the parent when the child finishes (#21931).

## Design

### The request

`POST /api/chat/slots` accepts an optional `parent`: the slot key of an open tab.

- Honoured only when `is_host_owner_dashboard_request(request)` is true
  (`dashboard/handlers/source_providers.py`). The wider `is_owner_dashboard_request`, in the same
  file, also admits Shared Crew teammates (`teammate_passes_owner_gate`), so it is not the gate here. Any
  other caller that sends `parent` gets `403` and nothing is created.
- An unknown or closed key, the new tab's own key, or a key on a cron, member or app-owned slot gets
  `400` (`invalid_parent`) and nothing is created.
- Honoured only when the request mints a new slot. A request that addresses an open slot leaves its
  `_nest_parent` unchanged.
- A cron request already sets `_created_by`; it may not also send `parent`, so a slot never carries
  both.

### The record

- `slot._nest_parent` holds the parent's slot key, set once at mint, never rewritten.
- `slot._nest_minted` is true only when this gateway process set it, the same witness role
  `_lineage_minted` plays for `_created_by`.
- The slot's metadata line persists `nest_parent`.
- The child's crew-log `session/opened` entry records it as `nest`, beside the existing `parent`
  citation, so the fold carries it. A restored `nest_parent` follows the fence-and-reconfirm rule
  `_read_created_by` applies to `created_by` (`dashboard/slot_persistence/metadata_codec.py`): kept
  when that record names the same tab, otherwise held aside unconfirmed, not nested, and confirmed
  later by the pass `reconfirm_restored_creators` runs (`dashboard/session_control_parts/session_revive.py`)
  once the fold has the record. A claim the fold never confirms never nests.

### The read

`lineage_parents` gains one rule, after its existing ones: a row with no creator edge (no fold
node with a `parent_slot`, and no minted `created_by`) and a `nest_parent` takes that key as its
parent, through the same `parent_payload` (`crew_log/session_tree.py`). The rule sits ahead of
the join's `if not nodes: return {}` early return, so a tab with no crew-log record yet still nests.
It does not reach the crew-log-off path: `_attach_slot_parents` returns `parent: None` for every row
before calling the join, as it does for creator edges today.

A closed nest parent B goes through `parent_payload`'s existing walk. `_nearest_open_ancestor`
(`crew_log/session_tree.py`) starts at B and follows creator edges (`parent_slot`) only. So when
B was itself created by another session and B's fold node names that creator (B ran at least one
turn, and no `session/released` cleared the edge), the row nests under B's nearest open
creator-ancestor and carries `ancestor: true`. Otherwise, including a B closed before its first
turn, the row gets `{"slot": B, "key": null}` and sits at
the top level. The walk never follows a nest edge above B; open question 3 asks whether it should.

A creator edge always wins. Because the two fields never coexist on one slot, this only matters
for a slot that later gains a creator through some other path.

The payload adds `via: "nest"` when the edge came from `_nest_parent`, so a surface can tell a
display nesting from a creator one. It is omitted otherwise, so existing payloads do not change.

### What does not read it

Every current reader of `_created_by` stays as it is. A test pins that a tab with only
`_nest_parent` set answers `not_creator` to its parent's agent for every session-control verb, and
that approval inheritance and crew-log attribution find no parent.

## Migration plan

### Phase 1 — record and nest

- Route field, validation, `_nest_parent` and `_nest_minted`, metadata persistence, the
  `lineage_parents` rule and `via: "nest"`.
- Exit criteria:
  - With the crew log on, an owner `POST` with a valid `parent` succeeds, and the next slots frame
    that is not `lineage_pending` shows the new row's `parent.key` equal to it.
  - The same request with an app token, a member, a Shared Crew teammate or a cron caller returns
    `403` and creates no slot.
  - An unknown or closed parent returns `400` and creates no slot.
  - The parent's agent gets `not_creator` on `send`, `read` and `close` for the new tab.
  - With a parent that has no creator closed, the row's `parent` is `{"slot": <parent>, "key": null}`.
  - With a parent that `session_create` made, that ran a turn, and that is closed while its creator
    is open, the row's `parent` is `{"slot": <parent>, "key": <its creator>, "ancestor": true}`.

### Phase 2 — survive a restart

Blocked on open questions 1 and 5.

- The `session/opened.nest` field, the fold reading it, the restore check, and a nest branch in
  `reconfirm_restored_creators` (`dashboard/session_control_parts/session_revive.py`), which today
  re-checks only `_unconfirmed_creator`.
- A second `lineage_parents` rule that reads a fold node's `nest` when the node has no `parent_slot`,
  so the Sessions table, whose rows carry no slot fields, nests the row too.
- Exit criteria:
  - The Sessions table nests a nested tab that has run a turn under its parent.
  - After a gateway restart, a nested tab that has run at least one turn still nests under the same
    parent.
  - A nested tab that never ran a turn has no `session/opened` record, so after a restart it does
    not nest. The metadata line still holds `nest_parent`, but nothing can confirm it.
  - A restored `nest_parent` whose record the fold has not loaded yet does not nest at first, and
    nests once `reconfirm_restored_creators` confirms it.
  - A `nest_parent` written into a metadata line by hand, with no matching crew-log record, never
    nests.

Until Phase 2 ships, a restored tab simply does not nest, which is what happens today.

## Backward compatibility

The field is optional. A request without it behaves as today. Payloads gain `via` only on rows
nested by this field. No existing reader of `_created_by` changes.

## Security considerations

- The field grants no reach, so the worst case of a forged `nest_parent` is a wrong place in the
  sidebar.
- Only the host owner can set it, so an app, a member or a Shared Crew teammate cannot use it to make
  its tabs appear under another tab.
- A persisted `nest_parent` is a line an agent's file tools could edit. Phase 1 trusts it only when
  `_nest_minted` is true, and Phase 2 checks a restored one against the crew log, which no sandboxed
  process can write.

## Alternatives considered

1. **Set `_created_by` from the request.** Gives the parent's agent reach and moves approvals and
   lineage. Rejected by the issue's own constraint.
2. **Add a `role` to `_created_by`** (creator versus display). Every reader would have to learn the
   role, and a missed reader grants reach. A separate field fails closed instead.
3. **Let apps keep their own tree.** What happens today: each app duplicates the record, and the
   sidebar and Sessions table stay flat.

## Open questions

1. Since the field grants nothing, is the Phase 2 crew-log check worth its cost, or may a restored
   `nest_parent` be trusted as written?
2. Should `list_sessions` and the session tree tools also show `via: "nest"` edges, or only the
   sidebar and Sessions table?
3. When a nest parent closes, should `_nearest_open_ancestor` also follow nest edges above it, or
   keep following creator edges only?
4. Should the parent's own agent see the nested tab in its tree views, given it cannot reach it?
5. Should the edge be recorded at mint rather than at the first turn, so a nested tab that never ran
   survives a restart?
