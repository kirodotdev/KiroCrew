---
title: Session Tag-Change Event as a server-side signal on lane transitions
summary: "No acceptance is recorded, but phases 1 and 3 are on main under the name `SessionLaneChanged` ([#32962](https://github.com/kirodotdev/KiroCrew/pull/32962), [#36132](https://github.com/kirodotdev/KiroCrew/pull/36132)); phase 2 is not. The first implementation, #7669, closed unmerged. Needs a maintainer ruling. Re-audited 2026-11-20 against `0c5d8bd5f3`."
status: draft
author: (issue #7663 author)
created: 2026-09-02
last-audited: 2026-11-20
audited-at: 0c5d8bd5f3
doc-pr: 10930
implementation-prs: [7669, 32962, 36132]
implementation-scope: partial — 7669 closed unmerged; 32962 and 36132 ship phases 1 and 3 as `SessionLaneChanged`; phase 2 (`origin`, `hook_reentry_depth`) is not built
tracking-issues: [13865]
supersedes: []
superseded-by: []
---

# RFC: Session Tag-Change Event as a server-side signal on lane transitions

The kanban board records that a session moved between lanes; nothing
server-side reacts to the move. This RFC proposes a fire-and-forget event that
fires when a session's **status** tags change, so an automation can respond to a
lane transition, the motivating case being a close-out prompt that runs when a
session enters **Done**. It argues for reusing the existing script-hook engine
rather than adding a subsystem, and settles the four design questions the issue
flagged as expensive to reverse once anything subscribes. No acceptance is
recorded. Phases 1 and 3 are on main under the name `SessionLaneChanged`
([#32962](https://github.com/kirodotdev/KiroCrew/pull/32962),
[#36132](https://github.com/kirodotdev/KiroCrew/pull/36132)); phase 2 is not.

> **Event name.** This document proposes the event as `SessionTagsChanged`; the
> first implementation PR #7669 (closed unmerged) and the shipped #32962 name it **`SessionLaneChanged`**, because the event fires on a
> change to a session's **status** tags — a board-lane transition — and not on a
> change to its tags generally. The name below is the proposal as written; read
> every `SessionTagsChanged` in this document as `SessionLaneChanged`.

## Summary

Fire a server-side event when a session's status tags change so automation can
react to a lane transition (e.g. run a close-out prompt when a session enters
Done), reusing the existing user-authored script-hook mechanism rather than
adding a subsystem. The positions this RFC takes, one line each:

1. **Payload** carries the *delta* (`added` / `removed` status tag ids) **plus**
   the resulting status-tag list and the session key, so a consumer needs no
   prior-state file and does not re-invent the polling diff.
2. **Scope** is **status tags only** (tags whose definition carries
   `status: true`); non-status auto-tags, written routinely, do not fire.
3. **Failure posture is fail-open / informational, never vetoing**: unlike
   `PreToolUse` (which blocks on exit 2), a tag hook cannot veto a tag write -
   the user already performed the drag and a broken hook must not make the board
   unusable. This mirrors `rfc-mcp-lifecycle-event-log.md`'s "observability, not
   audit" posture and answers, for tag hooks, the same fail-open question
   [#7339](https://github.com/kirodotdev/KiroCrew/issues/7339) answers for
   `PreToolUse`.
4. **Re-entrancy** is settled now, not deferred: the event carries **advisory
   provenance**, following the in-repo precedent that `Stop` self-limits by
   advisory `hook_continuation_count` / `stop_hook_active`
   (`ScriptHookStore.fire`'s `Stop` payload in `src/kiro_crew/hook_runtime/script_hooks.py`) rather than an enforced cap.
5. **Placement** is a **sixth `HOOK_EVENTS` entry** (a `SessionTagsChanged`
   script-hook event), because the ask is to *run an automation now* on the
   transition, which is precisely what the script-hook engine does, not to
   fold a log after the fact, which is what an append-only event log is for.

## Motivation

### Current state

- `HOOK_EVENTS` (`src/kiro_crew/hooks.py`) carries the five agent-turn
  lifecycle events - `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`,
  `PostToolUse`, `Stop`. `ALLOWED_HOOK_EVENTS` (`src/kiro_crew/validation.py`)
  carries eleven: those five plus the six Kiro Agent triggers in
  `HOOK_EVENTS_KAS_ONLY` (`PreTaskExecution`, `PostTaskExecution`, `FileCreated`,
  `FileEdited`, `FileDeleted`, `UserTriggered`). None fires when a tag moves
  outside a turn. A tag change has no agent and no turn.
- The tag writers mutate `slot.tags`, persist, and call `push_slots_update()` to
  the browser. That push is a client render signal; nothing server-side consumes
  it. Verified: `api_chat_slot_tags` (`src/kiro_crew/dashboard/chat_tags.py`)
  and `api_chat_slot_drop` (same file) both write `slot.tags` and end in a `push_slots_update()` with no server-side consumer of the
  transition.

### Problems

- The only way to react to a tag change today is to poll
  `GET /api/chat/slots` on a timer and diff the result against a remembered
  snapshot. That makes reaction latency equal to the poll interval, and forces
  every consumer to reimplement the same two things: the diff, and the first-run
  baselining (so the first poll after a restart does not treat every existing tag
  as "just added").
- There is no natural home for "Done now means something." The board is a
  display of state, not a trigger for it.

### Prior art, and why this is a third thing

Three neighbouring issues sit around this one; none asks for it:

- **[#3456](https://github.com/kirodotdev/KiroCrew/issues/3456)** (open), expose
  session tagging as an MCP tool. That is the **write** direction: let an agent
  set its own tag. This RFC is the **read** direction: let something react once a
  tag is set. They compose (#3456 lets an agent mark itself Done, this lets Done
  mean something) but neither implies the other.
- **[#1487](https://github.com/kirodotdev/KiroCrew/issues/1487)** (open) -
  project-level `.kiro/hooks/*.kiro.hook` with new `promptSubmit` / `agentStop` /
  `userTriggered` triggers. Same *category* of ask (an event surface), and its
  reaction raised a trust question about executing hook definitions that arrive
  inside a project checkout. **That concern does not apply here**: hook
  definitions live in a single global, user-authored store
  (`_HOOKS_FILE = "hooks.json"` in `src/kiro_crew/hooks.py`), not per-agent and
  not from a checkout.
- **[#1861](https://github.com/kirodotdev/KiroCrew/issues/1861)** (closed,
  completed), an agent auto-tags its own session from context, shipped as
  `src/kiro_crew/dashboard/chat_auto_tag.py`. Relevant because that path
  **deliberately never applies status/workflow tags**: the `NEVER apply
  status/workflow tags` guard sits in `chat_auto_tag.py` (the `if existing.get("status"): return`
  guard, and `create_tag_definition(..., status=False)` for new tags), beside its
  own `slot.tags` write. This RFC does not disturb that rule: it only
  *observes* status tags; it does not write them.

### Why this is cheap and needs no new trust or consent decision

- **Global, user-authored store, not per-agent.** A tag change has no agent and
  no turn, so a per-agent config would have been a blocker; the global
  `hooks.json` store (`_HOOKS_FILE` in `hooks.py`) is not.
- **No new capability surface.** Script hooks are already governance-gated by
  `capabilities.script_hooks`, default OFF, via
  `_script_hooks_capability_denied` (`src/kiro_crew/hook_runtime/governance_gate.py`, checked
  inside `run_script_hook` (`src/kiro_crew/hook_runtime/script_hooks.py`, offloaded through its
  `asyncio.to_thread` call)). A tag-change hook rides that same gate;
  the capability surface does not widen.
- **Dispatch from an HTTP handler with no agent turn is already supported.**
  `api_hook_test` (`src/kiro_crew/dashboard/handlers/hooks_scripts.py`) calls
  `run_script_hook` with a synthesized payload, and `run_script_hook`
  (`src/kiro_crew/hook_runtime/script_hooks.py`) builds a default `hook_event` itself when passed
  `None`, requiring no session and no agent config. A tag-write
  handler firing a hook is the same shape.

## Goals

- A **fire-and-forget** server-side notification on **status-tag** change,
  carrying the delta so a consumer needs no prior-state file.
- **Cover the full status-tag write surface**, not only the two handlers the
  issue names.
- **Reuse the existing script-hook mechanism** (engine, dispatch, capability
  gate, global store) rather than adding a subsystem.

## Non-goals

- **Not a write/tagging capability.** Letting an agent set its own tag is
  [#3456](https://github.com/kirodotdev/KiroCrew/issues/3456).
- **Not a change to `chat_auto_tag`'s never-status rule**
  (`chat_auto_tag.py`). This RFC observes status tags; it does not make
  the auto-tagger write them.
- **Not project-checkout hook trust.** New trigger sources arriving with a
  checkout are [#1487](https://github.com/kirodotdev/KiroCrew/issues/1487); this
  reuses the existing global store and adds no new trust decision.
- **Not an audit trail.** This is observability that *runs an automation*, not a
  tamper-evident record. SEL remains the audit trail and is untouched.

## Design

### Question 1: Payload shape is delta plus resulting list plus key

The event carries:

- `session_key`: the slot's session key (opaque; the existing session key
  convention).
- `added`: status tag ids gained in this transition.
- `removed`: status tag ids lost in this transition.
- `status_tags`: the resulting status-tag id list after the write.

A hook that wants "Done was just added" reads `added`; it never has to keep its
own prior-state file. Carrying only the resulting list would push the diff back
onto every consumer, relocating the polling problem rather than solving it. The delta is
computed at the emit point from the pre-write and post-write status-tag sets
(the write sites already hold both: e.g. `prior_tags` / `new_tags` at
`chat_tags.py`).

### Question 2: Scope is status tags only

The event fires only when the **status** subset of `slot.tags` changes. A tag is
a status tag when its definition carries `status: true`, the same predicate the
drop handler already uses to separate lanes from labels
(`kept = [t for t in slot.tags if t in tag_index and not tag_index[t].get("status")]`,
`chat_tags.py`), and the same flag `chat_auto_tag.py` checks. Firing on every tag would make the event chatty for the case most
people want, because `maybe_auto_tag` writes **non-status** tags routinely
(`chat_auto_tag.py`, which never writes status tags by construction). So the emit
point diffs the *status* subset only: if `added` and `removed` are both empty
after filtering to status tags, no event fires.

### Question 3: Failure semantics are fail-open, informational, never vetoing

`PreToolUse` can block a tool call on exit 2. A tag-change hook must **not** be
able to veto a tag write. Two reasons: the user has already performed the drag
(the write has committed and `push_slots_update()` has told the browser), and a
broken hook that could veto would make the board unusable. So the dispatch is
fire-and-forget: the hook's exit code and output are recorded for the hook-test
surface but never gate the write, and a hook that raises, times out, or is
denied by the capability gate leaves the tag write exactly as it landed.

This is the same posture `rfc-mcp-lifecycle-event-log.md` takes for the
lifecycle log, *"this log is observability, not audit"*, and it answers, for
tag hooks, the same fail-open question that
[#7339](https://github.com/kirodotdev/KiroCrew/issues/7339) answers for
`PreToolUse`. An emitter that needs fail-closed semantics belongs in SEL, not
here.

### Question 4: Re-entrancy uses advisory provenance, settled now

A hook that reacts to a tag change by setting a tag can retrigger itself. Rather
than leave each hook to defend itself, the event carries **advisory
provenance**, an `origin` field naming what caused the write
(`user` for a drag/API call, `agent` for an MCP/auto path, `folder-inherited`
for the inheritance path, `hook` for a write a tag-change hook itself made) and a
`hook_reentry_depth` counter (0 on a user- or agent-driven transition, incremented
when the write originates from within a tag-change hook's own reaction).

This follows the settled in-repo precedent: `Stop` controls its own re-entrancy
with **advisory** signals, not an enforced cap. `hook_continuation_count` (the
depth of the current continuation run) and `stop_hook_active` (its boolean
shorthand) are stamped on the `Stop` payload unconditionally
(`ScriptHookStore.fire` in `src/kiro_crew/hook_runtime/script_hooks.py`) precisely so a hook *may* self-limit while a
real gate hook checks its own condition and ignores them. The comment there is
explicit: *"Kiro's Stop contract defines no cap ... a hook may self-limit,
diagnose, or surface the count."* We adopt the same stance: the runtime provides
the depth and origin; the hook decides. Enforced suppression is rejected because
it would silently swallow a legitimate second transition (Done → In Review → Done
in quick succession is a real workflow), and because it would be the *only*
enforced re-entrancy control in the hook engine, contradicting the `Stop`
precedent.

### Placement: a sixth `HOOK_EVENTS` entry, not an `events/` kind

Two homes exist for this signal.

**Option A: a sixth `HOOK_EVENTS` entry** (a `SessionTagsChanged` script-hook
event). This reuses the existing script-hook engine, its HTTP-handler dispatch
path (`api_hook_test` → `run_script_hook`), its capability gate
(`capabilities.script_hooks`, default OFF), and its global user-authored store
(`hooks.json`). It is additive: `SessionTagsChanged` joins the `HOOK_EVENTS`
tuple (`hooks.py`) and the `ALLOWED_HOOK_EVENTS` frozenset
(`validation.py`); existing hooks are unaffected.

**Option B: a session-domain kind in a global lifecycle-event package.** The package
this option named is deleted, so the option needs a base before it can be taken at
all. It had a `session` domain already, and `rfc-mcp-lifecycle-event-log.md` was
settling its first-emitter precedents (per-`key` monotonic `seq`, one gateway append
writer, fail-open because "the log is observability, not audit"). A
`session/tags-changed` kind would have fit its envelope (`{v, kind, src, key, ts_ms,
data}`, additive-only, opaque `key`, unknown-kind tolerance). The surviving
append-only stream is the per-unit crew log, whose scope is one crew or one session --
a cross-session tag transition has no unit to belong to, so this option would need
the `gateway` kind that stream does not yet define.

**Recommendation: Option A.** The decisive difference is what the ask *does*. An
event log is an **observe-after-the-fact** surface, a fold/read that a
consumer polls or replays (its own contract says ordering and the write path
"arrive with the first emitter", and its consumers "fold the log"). The request
here is to **run an automation now**, at the moment of transition, exactly the
script-hook engine's job. Routing through the event log would still require a
separate consumer that folds the log and *then* dispatches a hook, which is
strictly more machinery than firing the hook at the write site. The event log and
this event are not mutually exclusive: a later change may *also* emit a
`session/tags-changed` kind for history/observability once the lifecycle log has a
live writer (that is the mcp-lifecycle RFC's Phase 1), and this RFC does not block
that. But the run-now automation belongs on the hook engine.

**Where the RFC line falls.** `GOVERNANCE.md` reserves an RFC for a change to a
public interface that other parts build around and that is expensive to reverse.
A *new event other automations subscribe to* is exactly that, the payload shape
and semantics are the contract, and reversing them after anyone subscribes is the
cost the issue itself flags. That is why this is an RFC and not a plain feature
PR, even though the *mechanism* is small. The contrast is
[#3952](https://github.com/kirodotdev/KiroCrew/pull/3952), which landed
contract-level hook-*matcher* work as a plain feature PR with no RFC: matcher
semantics tune an existing event's dispatch; they do not add a new event surface
for others to build on. The design questions (payload, scope, failure, re-entrancy)
are the reversible-once-subscribed decisions, which is precisely what needs
agreeing before code.

### The full status-tag write surface, and which sites emit

The issue names two handlers; the true surface is larger. Verified sites that
write `slot.tags` at HEAD `6581a04ee`:

| Site | Location | Writes | Emits? |
|---|---|---|---|
| `api_chat_slot_tags` | `chat_tags.py` | user set-tags API | **yes** |
| `api_chat_slot_drop` | `chat_tags.py` | user drag-to-lane API | **yes** |
| folder inheritance | `_read_folder_tags` (`slot.tags.append`), ids from `validate_folder_tag_ids` (`chat_tags_store.py`) | a new slot inherits a folder's tags | **yes** |
| channel first-file / restore | both `slot.tags.append` sites in `surface_channel_session` | channel slot filing | **yes** |
| slot restore (bulk) | `chat_handlers.py` (`slot.tags = ...`) | reconstruct from stored value | **no** (load-time) |
| fork | `chat_fork.py` (`new_slot.tags = list(slot.tags)`) | fork inherits parent tags | see below |
| persistence load/prune | `chat_persistence.py` (load and prune) | load-time reconstruction | **no** (load-time) |
| auto-tag | `chat_auto_tag.py` | never writes status tags | **n/a**, no status delta ever |

The folder-inherited path is the one the issue's two-handler framing misses:
`validate_folder_tag_ids` (`chat_tags_store.py`) screens a folder tag id's **shape**
(must be a list of strings) and **vocabulary** (intersected with the live
`state._tags` when authoritative) but **not** `status: true`. So an inherited
folder status tag can put a session into a lane through
`_read_folder_tags` **without either named handler running**. Any design
that emits only from the two handlers would miss lane entries. This site must
emit.

**Load-time reconstruction must not emit.** The persistence and bulk-restore
sites (`chat_persistence.py`, `chat_handlers.py`)
rebuild `slot.tags` from the stored value on boot/reload; emitting there would
replay the entire tag history on every restart and treat every existing Done as
"just entered Done." These sites are silent. This is the same reasoning the
lifecycle-log RFC uses to keep segment loading out of the emit path.

**Fork** copies the parent's tags to a new slot; it is a genuine new lane entry
for the child, so it *may* emit, but the `origin` is `fork` and consumers that
only care about human transitions can filter it. Left as an open question below.

**Recommendation: a single choke-point emitter, not per-handler emits.** Because
the write surface is this wide and shares one invariant (`slot.tags` mutated under
`tags_write_lock`, per the comment at `chat_api/slot_create.py`), the emit
belongs at a single helper that every write site funnels through, it takes the
pre-write and post-write status-tag sets, computes the delta, and dispatches the
hook only if the status subset changed. A single choke point is the only way to
guarantee the folder-inherited path (and any future write site) cannot silently
skip the event, which is exactly the failure mode `validate_folder_tag_ids`'s own
docstring warns about for its consolidation. Per-site emits are rejected: they are
the shape that let review miss call sites twice during #7366 (as the
mcp-lifecycle RFC records) and would re-open that finding here.

**Amendment — what the implementation PR carries, and how it differs from the above.** The
single choke point stands as the target shape; the implementation PR (#7669) carries the
per-writer step toward it. It has `dispatch_session_lane_changed_bulk` AND two emit
sites: the two `chat_tags.py` writers. Both run under a dashboard request, so
`_lane_dispatch_is_permitted` applies to them unchanged and neither needed a new
authorization rule.

An earlier revision of #7669 carried the dispatcher with no emit site, and this paragraph
described that revision; the two superseded sentences are not preserved, because an
amendment recording a shape no reviewable head ever had is worse than none.

Closing-order step 1, the folder inheritance in `_read_folder_tags` reached from
`api_chat_slot_create` (`chat_api/slot_create.py`), is written but NOT in #7669: it was
held back to bring that PR under the review size cap, needs no new authorization rule,
and follows once the dispatcher reaches `main`. Until then an inherited folder status
tag is a real gap rather than a designed silence.

Still deferred, and for the stated reason rather than for convenience: the two
`slot.tags.append` sites in `surface_channel_session` (`channel_slots.py`) stay silent
until closing-order step 2 settles what authorizes a fire on a surface with no dashboard
caller, and the choke point is step 3 because it inherits that answer.

The blocker is authorization, not scheduling. The dispatch helper itself needs no
request — `_lane_dispatch_queue()` takes its loop from `asyncio.get_running_loop()`
and `dispatch_session_lane_changed_bulk` has no request parameter — so those three
callers could reach it as they stand. What needs a request is the PERMIT GATE,
`_lane_dispatch_is_permitted`, which is what confines dispatch to the dashboard
user. Routing folder filing, channel-slot filing and app-token moves through the
dispatch means deciding what authorizes a fire on a path with no dashboard caller
to check, and that decision belongs with the choke point rather than ahead of it. Until then a session can still enter a lane without the event firing — through
every writer, since none emits yet — which is the exact
failure mode this section was written to prevent. It is an open gap, and the choke
point remains the shape to build.

**Closing order.** Each writer gains emission when its own authorization question has an answer, so
the order below is set by that dependency rather than by convenience:

1. **Folder inheritance** (`_read_folder_tags`, reached from `api_chat_slot_create`) goes first,
   because it already runs under a dashboard request: `_lane_dispatch_is_permitted` applies to it
   unchanged, so it needs no new authorization rule and closes the folder-inherit gap on its own.
   It is deferred from #7669, the implementation PR, to a follow-up PR — and is not in
   the docs-only PR that adds this amendment.
2. **Channel first-filing** (both `slot.tags.append` sites in `surface_channel_session`) goes
   second, because it has no
   dashboard caller. It needs a stated rule for what authorizes a fire on a channel surface, and
   settling that is the prerequisite the choke point then inherits.
3. **The choke point** goes last. Once both callers have an authorization answer the emit moves
   under `tags_write_lock`, and the two per-writer emits in `chat_tags.py` are deleted rather than
   joined — so the per-writer shape is a step on the way to the target, never a rival to it.

## Migration plan

Design of record; nothing on main. Phases are independently shippable.

### Phase 1: the event constant and its emit choke-point (backend only)

Add `SessionTagsChanged` to `HOOK_EVENTS` (`hooks.py`) and
`ALLOWED_HOOK_EVENTS` (`validation.py`), and add one status-tag-delta emit
helper that the two `chat_tags.py` handlers, the folder-inheritance path
(`_read_folder_tags`), and the channel filing path
(`surface_channel_session`) call. Fire-and-forget through
`run_script_hook`; load-time sites stay silent.

**Exit criteria:** a hook registered for `SessionTagsChanged` fires with a
populated `added` when a slot is dragged to Done via the API, via a folder-inherited
status tag, and via a channel file; it does **not** fire on server restart, on a
non-status auto-tag, or when the status subset is unchanged; a hook that raises or
times out does not affect the tag write (assertable on `slot.tags` after the call).

### Phase 2: payload provenance and re-entrancy signals

Add `origin` and `hook_reentry_depth` to the payload; stamp `origin=hook` and
increment depth when the write originates inside a tag-change hook's reaction.

**Exit criteria:** a hook that sets a status tag in reaction observes
`hook_reentry_depth > 0` and `origin = "hook"` on the retriggered event; a
same-turn Done → In Review → Done sequence still delivers both transitions (no
enforced suppression).

### Phase 3: documentation and the hook-test surface

Extend the events documentation and let `api_hook_test`
(`dashboard/handlers/hooks_scripts.py`) synthesize a `SessionTagsChanged` payload so
the event is testable through the existing test endpoint, mirroring how it
already synthesizes the `Stop` payload.

**Exit criteria:** the hook-test endpoint returns a hook's output for a synthesized
tag-change payload; the events doc lists the new event and its payload keys.

*Blocked-on-open-question:* the exact payload key names (Open question 1) gate
Phase 1's public shape; fork emission (Open question 3) gates whether Phase 1 wires
`chat_fork.py`.

## Backward compatibility

Additive throughout. `SessionTagsChanged` is a new entry in an existing tuple
(`HOOK_EVENTS`) and frozenset (`ALLOWED_HOOK_EVENTS`); existing hooks match on
their own event and are unaffected. No store or interface is reshaped: `slot.tags`,
`hooks.json`, and the persistence format are untouched. A hook registered for the
new event on an older build simply never fires. Rollback is deletion of the constant
and the emit helper.

## Security considerations

- **No new capability surface.** The event rides the existing
  `capabilities.script_hooks` gate (default OFF,
  `hook_runtime/governance_gate.py`); a deployment that has not enabled script hooks sees no
  new behavior.
- **No new trust decision.** Hook definitions remain in the global user-authored
  `hooks.json` (`_HOOKS_FILE` in `hooks.py`); nothing executes definitions that arrive with a
  project checkout (the [#1487](https://github.com/kirodotdev/KiroCrew/issues/1487)
  concern does not apply).
- **Minimal payload.** The event carries the session key and status tag ids
  only: no transcript, no tool arguments, no environment.
- **Fail-open cannot brick the board.** Because a hook failure never gates the
  write, a broken or hostile hook degrades an automation, not the board.
- **The never-status auto-tag rule is untouched** (`chat_auto_tag.py`):
  this event observes status tags; it does not cause them to be written.

## Alternatives considered

- **Poll `GET /api/chat/slots` and diff (status quo).** Rejected: reaction
  latency equals the poll interval, and every consumer reimplements the diff and
  first-run baselining. This is the problem, not a solution.
- **A `session/tags-changed` kind in a global lifecycle-event log as the primary
  mechanism.** Rejected as *primary* because the ask is run-now automation, and the
  log is an observe-after-the-fact fold; routing through it needs a separate
  consumer that then dispatches a hook. The package that option named is deleted, so
  a secondary history/observability emit would first need a stream with a unit a
  cross-session transition can belong to; this RFC does not block one.
- **A vetoing / blocking variant (`PreToolUse`-style exit-2 block).** Rejected per
  Question 3: the user already performed the drag, and a broken hook must not make
  the board unusable.
- **Firing on all tags, not just status tags.** Rejected per Question 2:
  non-status auto-tags are written routinely, making the event chatty for the case
  most people want.
- **Enforced re-entrancy suppression.** Rejected per Question 4: it would swallow
  legitimate rapid transitions and would be the only enforced re-entrancy control
  in the hook engine, contradicting the advisory `Stop` precedent
  (`ScriptHookStore.fire`'s `Stop` payload in `hook_runtime/script_hooks.py`).

## Open questions

1. **Exact payload key names.** `added` / `removed` / `status_tags` /
   `session_key` / `origin` / `hook_reentry_depth` are proposed; the final spelling
   is the reversible-once-subscribed decision and should be locked before Phase 1
   ships.
2. **Coalescing.** Should a remove-then-re-add of the same status tag within a
   short window coalesce into no event (net-zero delta), or deliver both
   transitions? Proposed: deliver both (no debounce), matching the no-suppression
   stance in Question 4; revisit only if a real chatty case appears.
3. **Fork emission.** Should `chat_fork.py` emit for the child slot's inherited
   lane, or is a fork a load-like reconstruction that stays silent? Proposed: emit
   with `origin = "fork"` so consumers can opt in or out, but this is the least
   certain of the write-surface calls.
4. **`events/`-package alignment.** If maintainers prefer this be *observable* in
   the lifecycle log too, a `session/tags-changed` kind can be added as a secondary
   emit once that log has a live writer. This RFC recommends the hook event as the
   run-now mechanism regardless; the log emit is complementary, not a substitute.
