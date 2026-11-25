# The surface's log entry types

**Local page, not a mirror.** Part of the [crew log reference](README.md), which is
marked as a named exception in [the Reference index](../README.md).

A surface is an artifact, a markdown doc or a canvas, that a person drives work
from. Its log is a `surface`-kind crew log, one unit per surface, keyed by the
surface id. It uses the same file layout, header rules and envelope as every other
kind ([envelope.md](envelope.md)). The artifact the surface is about names the unit
in its `surfaces` metadata field ([artifacts](../../system-specs/modules/artifacts.md)).

## Domains and writers

The surface kind owns four domains: `surface`, `thread`, `access` and `status`.
A type from any other domain is refused with
[`event_type_not_owned`](errors.md#event_type_not_owned), and a surface type
written into another kind's log is refused the same way.

Two `src` values may write a surface unit:

| `src` | Writes |
|---|---|
| `dashboard` | What the person does on the Artifacts page: `surface/conductor_set`, `thread/*`, `access/set`. |
| `gateway` | Agent status (`status/*`) through the surface tools, and `surface/opened` from create. |

No `app:` or `crew:` guest is accepted, so an installed app or a script cron cannot
write a surface unit; any other `src` is refused with [`bad_src`](errors.md#bad_src).
Which `src` an entry carries, and which types a caller may write, is decided by the
route the call came through, never by the request body
(`kiro_crew.surfaces.store`: `PERSON_TYPES`, `AGENT_TYPES`).

An **anchor** is a spot on the target in its adapter's own format: shape or section
ids on a canvas, a block id, heading or quote in a doc. It is declared as an object
with no fixed members, because its shape belongs to the adapter.

A thread's messages are not in this log. They stay in the thread's own conversation,
which `thread/opened` names.

## Lifetime

The retention sweep walks `crew-log/sessions` only, so a surface unit is never aged.
It is removed when its surface is deleted.

**Write order.** Create appends `surface/opened` to the new unit, then adds the id to
the target artifact's `surfaces`; delete removes the id, then the unit. A crash
between the two steps of either leaves a unit no artifact names. The repair sweep
(`kiro_crew.surfaces.store.repair`, run on the hourly transcript-archive pass) re-links
such a unit to its target, or removes it when the target is gone. An id in `surfaces`
whose unit is gone is dropped when the artifact's surfaces are read.

## Which conversation works on a surface

A conversation is created with a `surface_tag`, `{"id"}` for a conductor or
`{"id", "thread"}` for a thread (`POST /api/chat/slots` body `surface_tag`; persisted with
the slot's metadata). The tag only says where to look. A conversation works on the
surface only while the unit names it too: as the conductor (`surface/conductor_set`)
or as an open thread (`thread/opened`, not yet `thread/closed`). The person's route
refuses a conductor or thread entry naming a conversation whose tag does not point at
that surface and thread, so the two halves are written together.

## Routes and tools

The person's routes are owner-only cookie auth and refuse an internal-secret caller
(`kiro_crew.dashboard.handlers.surfaces`):

| Route | Does |
|---|---|
| `POST /api/surfaces` `{artifact, name?}` | Creates a surface over an artifact. The adapter follows the artifact's kind: `canvas`, `md` for markdown, `generic-file` otherwise. |
| `GET /api/surfaces/{id}` | The surface record. |
| `POST /api/surfaces/{id}/entries` `{type, data}` | One `dashboard` entry of the person's types. |
| `DELETE /api/surfaces/{id}` | Removes the surface, in the write order above. |
| `GET /api/artifacts/{slug}/surfaces` | The artifact's live surfaces. |

The agent's routes are under the strict `/api/surface/agent` prefix: loopback and the
internal secret, an attested session key, a live dashboard slot, and a surface that
names that slot (`kiro_crew.dashboard.handlers.surface_agent`). The `kirocrew-core`
tools behind them send the strict session key and never name a surface:

| Tool | Route | Does |
|---|---|---|
| `surface_state` | `GET /api/surface/agent/state` | The record, and whether the caller is the conductor or a thread. |
| `surface_status_set` | `POST /api/surface/agent/status` | `status/set` on an anchor, with the caller's slot as `conversation`. |
| `surface_status_clear` | `POST /api/surface/agent/status/clear` | `status/cleared` on an anchor. |
| `canvas_summary` | `GET /api/surface/agent/canvas/summary` | The surface's own canvas as a short outline: containers with their arrangement and whether they still fit their layout, cards in order with ids, loose shapes and lines; with `ids`, those shapes in full (`kiro_crew.surfaces.canvas_summary`). |
| `canvas_apply` | `POST /api/surface/agent/canvas` | A batch of up to 60 steps applied to the surface's own canvas and saved as one agent version (`kiro_crew.surfaces.canvas_ops`): `container` steps the gateway lays out (`grid`, `sequence`, `tree`, `cluster`, nested, placed clear of the board by `kiro_crew.surfaces.canvas_layout`), and `add`, `move`, `text`, `style`, `delete`, `connect`, `unlink` by id. |

A subagent, an app, an unattested session and a conversation not on a surface are
refused, and each conversation may write 60 entries a minute; a `canvas_apply` batch
counts as one. A batch applies whole or not at all: a step that cannot apply, or that
would change a shape in a section agents may not change, refuses it with the step's
index, and a batch saved over a canvas that changed since it was read is refused with
`canvas_changed`. A container step that would overlap the board or leave the grid is
refused rather than applied.

**Layout memory.** What a container was laid out as is data the editor never reads, so
it never changes how the board behaves: each of its cards carries
`"layout": {"in": "<container>", "at": <place>}`, a titled container's section carries
its arrangement and options, and an untitled container (a mind map, a frameless
sequence) keeps them in the document's top-level `layouts` map, pruned when the
container has no shapes left. Membership comes from the field, not position; a pasted
copy that repeats another card's place is treated as loose.

The canvas brief has the conductor read the board with `canvas_summary`, describe new
content with `container` steps, and send a whole change in one call,
in a natural order, splitting it only past the 60-step limit.

**Limits the writer enforces.** An anchor is a non-empty object of at most 2 KiB; a
thread id is one plain name of at most 64 characters, unique on the surface; a thread
change names an open thread and carries either `anchor` or `lost: true`; a status
label is at most 200 characters; a surface holds at most 500 threads and 200 access
rules.

## The surface record

`kiro_crew.surfaces.record.fold_surface` folds a unit's entries, oldest first, into
one record. It can continue an earlier record, so a reader that keeps one folds only
the entries appended since.

The gateway is the only writer, so it keeps each surface's record current as it
writes and saves it beside the unit (`<unit dir>/surface-record.json`, with the
unit's `createdAt` and a resume point). A read loads that savepoint and decodes only
the entries after it, which is normally none. The one read from the first entry,
`kiro_crew.surfaces.rebuild`, runs when the savepoint is missing, damaged, or names a
unit created at another time.

The record:

| Field | From |
|---|---|
| `target`, `name` | `surface/opened`, then the latest `surface/target_changed` |
| `conductor` | the latest `surface/conductor_set` |
| `threads` | `thread/opened`, updated by `thread/anchor_changed` and `thread/closed` |
| `access` | the latest `access/set`; `allow` with no rules before the first one |
| `status` | `status/set` per anchor, removed by `status/cleared` |

Status and access rules are keyed by the anchor's members, so two anchors with the
same members in a different order name the same spot. A reader walking the unit
declares the surface types it knows, so an entry from a newer build that is not marked
ignorable stops the fold with [`unknown_entry_type`](errors.md#unknown_entry_type).

## Types

The tables below are generated from `SURFACE_ENTRY_TYPES` in
`kiro_crew.crew_log.entry_types`, the declarations the append path enforces.

### `surface/opened`

A surface was created over a target artifact.

The first entry of every surface unit.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `target` | object | required | -- | The artifact this surface is about. |
| `target.adapter` | string | required | `canvas` \| `md` \| `generic-file` | How the target is read, written and anchored. |
| `target.artifact` | string | required | -- | The target artifact's slug. |
| `name` | string | optional | -- | The surface's display name. |

### `surface/conductor_set`

A conductor conversation was attached to the surface, or replaced.

The latest entry names the conductor; an earlier one is history.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `conversation` | string | required | -- | The conductor conversation's slot key. |
| `agent` | string | required | -- | The agent it runs on. |

### `surface/target_changed`

The surface was pointed at another artifact.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `target` | object | required | -- | The artifact this surface is about. |
| `target.adapter` | string | required | `canvas` \| `md` \| `generic-file` | How the target is read, written and anchored. |
| `target.artifact` | string | required | -- | The target artifact's slug. |

### `thread/opened`

A thread started on a spot of the surface.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `thread` | string | required | -- | The thread's id on this surface. |
| `anchor` | object | required | -- | The spot on the target. |
| `conversation` | string | required | -- | The thread's own conversation, where its messages live. |
| `agent` | string | optional | -- | The agent the thread runs on. |

### `thread/anchor_changed`

A thread's anchor was moved, found again, or lost.

Carries either `anchor` or `lost: true`. The writer enforces that; a conditional requirement has no spelling in a declaration.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `thread` | string | required | -- | The thread's id on this surface. |
| `anchor` | object | optional | -- | The new spot. Absent when the anchor is lost. |
| `lost` | bool | optional | -- | True when the spot can no longer be found. |
| `last_text` | string | optional | -- | The anchored text last seen, kept so a lost thread can be re-placed. |

### `thread/closed`

A thread was resolved or removed.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `thread` | string | required | -- | The thread's id on this surface. |

### `access/set`

The person changed which parts of the target agents may change.

Each entry replaces the whole access state; the latest one is in force.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `default` | string | required | `allow` \| `deny` | What applies to a spot no rule names. |
| `rules` | array[object] | optional | -- | Per-anchor exceptions to the default. |
| `rules[].anchor` | object | required | -- | The spot on the target. |
| `rules[].rule` | string | required | `allow` \| `deny` | Whether agents may change this spot. |

### `status/set`

An agent showed progress on a spot of the surface.

Replaces any earlier status on the same anchor.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `anchor` | object | required | -- | The spot on the target. |
| `state` | string | required | `running` \| `waiting` \| `blocked` \| `done` \| `failed` (open) | Where the work on this spot stands. |
| `label` | string | optional | -- | Short text drawn beside the state, as text. |
| `conversation` | string | optional | -- | The conversation doing the work. |

### `status/cleared`

An agent cleared the progress shown on a spot.

| Field | Type | Req/Opt | Values | Meaning |
|---|---|---|---|---|
| `anchor` | object | required | -- | The spot on the target. |
