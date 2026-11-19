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
| `dashboard` | What the person does on the Artifacts page: threads, access rules. |
| `gateway` | Agent status through gateway tools, and the create, delete and repair paths. |

No `app:` or `crew:` guest is accepted, so an installed app or a script cron cannot
write a surface unit; any other `src` is refused with [`bad_src`](errors.md#bad_src).

An **anchor** is a spot on the target in its adapter's own format: shape or section
ids on a canvas, a block id, heading or quote in a doc. It is declared as an object
with no fixed members, because its shape belongs to the adapter.

A thread's messages are not in this log. They stay in the thread's own conversation,
which `thread/opened` names.

## Lifetime

The retention sweep walks `crew-log/sessions` only, so a surface unit is never aged.
It is removed when its surface is deleted.

## The surface record

`kiro_crew.surfaces.record.fold_surface` folds a unit's entries, oldest first, into
one record. It can continue an earlier record, so a reader that keeps one folds only
the entries appended since. The record:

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
