---
title: Session Notes panel — a per-session scratchpad in the chat side panel
summary: "Nothing built; it changes no code. Answers [#44985](https://github.com/kirodotdev/KiroCrew/issues/44985); acceptance requested from a maintainer. Verified at `0c5e2efe3b`: the side panel has no place for a user's own text, and pins (`chat_pins.json`, `dashboard/chat_pins.py`) hold only references to existing messages. Proposes a `notes` view opened from the + menu like Pins, one plain-text note per session saved in a new `chat_notes.json` that copies the pins store's load, lock and redaction rules and refuses app tokens, and a revision check so two tabs never overwrite each other."
status: draft
author: sanaawadood
created: 2026-11-30
last-audited: 2026-12-07
audited-at: 0c5e2efe3b
doc-pr: 48431
implementation-prs: []
tracking-issues: [44985]
supersedes: []
superseded-by: []
---

# RFC: Session Notes Panel

> **Status:** `draft`. Nothing is built and this document changes no code. It
> answers [#44985](https://github.com/kirodotdev/KiroCrew/issues/44985) and asks
> a maintainer to accept the design before any implementation pull request is
> opened. Every file and symbol cited below was read at `0c5e2efe3b`.

## Summary

Add a **Notes** view to the chat side panel: one plain-text scratchpad per
session, saved on the gateway with that session. It is built the way Pinned
Messages is built today, on both sides. The frontend gets one new view kind
beside `pins`, opened from the + menu. The backend gets a `chat_notes.json` store
and two routes that copy the pins store's loading, locking, app isolation and
redaction rules.

## Motivation

### Current state

- The side panel's views are the `ViewKind` union in
  `ViewKind` in `website/src/hooks/usePanelTabs.ts`. `pins` is one of them, and its body is
  rendered by `PinnedMessagesPanel` from
  `website/src/pages/chat/ActivityViewer.tsx`.
- Pins are stored per session on the gateway: `chat_pins.json`
  (`_CHAT_PINS_FILE` in `state_parts/dashboard_state.py`), loaded off the event loop at startup
  (`load_chat_pins`, called from `dashboard/server.py`), read and written under `_chat_pins_lock`
  (`DashboardState._chat_pins_lock`), and served by `GET/POST/DELETE /api/chat/pins`
  (registered in `dashboard/routes/sessions.py`, handlers in `dashboard/chat_pins.py`).

### Problem

While working in a session, a user collects things worth keeping that are not
messages: the key line out of a long answer, a to-do list for this session and
for later, reminders to themselves, and findings they want to reach while the
chat scrolls on. Pins can only hold a whole existing message, by reference
(a pin stores at most a 200-character preview of an existing message, in
`api_chat_pins_create`). There is no place in a session for the user's own text, so it ends up
in another app, away from the work it is about.

## Goals

1. A user can type, edit and keep free text attached to one session.
2. The text survives a reload, a gateway restart, and opening the same session
   from another browser or machine.
3. Two open tabs on the same session never silently overwrite each other.
4. The feature follows the existing Pins shape, so it adds one store, one view
   and no new mechanism.

## Non-goals

- Notes shared across sessions, or a global notebook.
- Notes the agent can read or write. The note is never added to the agent's
  context, the transcript, memory or a channel message.
- Rich text or rendered markdown in v1. The text is stored as typed, so
  rendering can be added later without a migration.
- More than one note per session, ordering, or tags.
- Export or import.

## Design

### Placement: a + menu view, like Pins

Notes is a new `ViewKind`, `'notes'`, opened from the + menu. It is **not** added
to the permanent pinned block (`PINNED_VIEWS` in `usePanelTabs.ts`, which holds
`changes`, `artifacts` and `files`). The comment above it
keeps `pins` out of that block because the block is always visible and pins do
not earn a permanent slot, and keeps `issues` out because most sessions would
show an empty tab. Both reasons apply to Notes.

Notes opens only from the + menu, and stays open for the session once opened, like
any tab. It does not open itself when a session with a note loads: Pins opens
automatically only on a session's first pin and never on load, and the comment
above `PINNED_VIEWS` calls that deliberate, so opening on load would be a new
mechanism. Whether Notes should open on a session's first note can be decided
once the view exists.

Adding `'notes'` to `ViewKind` forces its entries in the exhaustive
`Record<ViewKind, …>` tables (title, + menu label and description), so the
compiler catches a missing label. The body is a new
`website/src/pages/chat/SessionNotesPanel.tsx`, rendered next to
`PinnedMessagesPanel` in `ActivityViewer.tsx`, and `'notes'` joins `VIEW_KINDS`
in `website/src/pages/chat/SidePanel.tsx`.

### The panel

- One text area filling the panel body, with an empty state inviting the first
  note.
- Autosave 800 ms after the last keystroke and on blur, with a small
  "Saving… / Saved" line under the text area.
- Plain text, stored exactly as typed apart from the redaction below.

### Storage: `chat_notes.json`, modeled on pins

A new gateway store keyed by `slot_key`, one record per session:

```json
{ "slot_key": "…", "text": "…", "revision": 7, "updated_at": "2026-12-07T10:00:00Z" }
```

Notes belong to the dashboard user only. An app token gets a 404 on both routes,
for every session, including sessions the app owns (see Security considerations).

It copies the pins store's contract rather than inventing one:

- **File:** `config_dir() / "chat_notes.json"`, next to `chat_pins.json`.
- **Load:** on the first `GET` or `PUT` after startup, under `_chat_notes_lock`
  and off the event loop, not during gateway boot. Pins load before the gateway
  accepts requests, but a notes file grows with every session that has a note,
  so loading it at boot would make every launch wait on it. The load keeps the
  pins rule that a file which fails to parse is never overwritten by an empty
  list (`load_chat_pins` in `state_parts/sidebar_stores.py`).
- **Bound:** a `PUT` for a session the gateway does not know returns 404 and
  writes nothing, so the store holds at most one note per real session.
- **Write:** under its own `_chat_notes_lock`, saved with `asyncio.to_thread`, as
  `chat_pins.py` does after each change.
- **Size:** at most 65,536 characters per note, counted after decoding. A longer
  note is refused with 413 before anything is written. The request body is read
  with a byte limit of 4 × 65,536 plus 8 KiB for the JSON envelope, so a note at
  the cap in any script (up to 4 bytes per character in UTF-8) is never refused by
  the reader before the character check runs. Redaction can lengthen the text,
  so the cap is checked again on the redacted text before it is stored.

The per-session metadata line (`dashboard/slot_persistence/metadata_*`) was
considered and rejected: it holds short per-session values that the agent's own
tools can write (`metadata_values.py` says so in its first lines), and a
free-text body of up to 64K characters does not belong in it.

### API

| Route | Behaviour |
|---|---|
| `GET /api/chat/notes?slot=<slot_key>` | `{text, revision, updated_at}`; an empty note returns `text: ""`, `revision: 0`. |
| `PUT /api/chat/notes` with `{slot, text, revision}` | Saves when `revision` matches the stored one and returns the new record, plus `redacted: true` when the stored text differs from what was sent (see below). A stale `revision` returns 409 with the current record and writes nothing. |

Both routes are registered beside the pins routes in
`dashboard/routes/sessions.py`. Every successful `PUT` calls
`state.broadcast_ws_owners("notes_changed", {"slot_key": …, "revision": …})`, the same call pins
make in `api_chat_pins_create`, so other open tabs reload the note.

### Two tabs editing the same note

The revision check makes a lost update impossible. When a tab gets a 409, it keeps
the user's local text, shows "This note changed in another tab", and offers
**Load theirs** or **Keep mine** (which re-sends with the new revision). A tab
with no unsaved edits simply reloads on `notes_changed`.

### A save that masked a secret

The gateway stores the note redacted (see Security considerations), so the stored
text can differ from what the user typed. Swapping the masked text into the text
area would rewrite it under the user while they may still be typing inside the
autosave window. So:

- **The tab that saved keeps its own text** and shows one line under the text
  area: "A secret was masked in the saved copy." It ignores the `notes_changed`
  event for the revision it just wrote.
- **Every other tab** reloads the stored, masked text, as it does for any save.
- The masked form is what the user sees after a reload, which is the same
  posture pins take.

## Migration plan

Each phase is one pull request that can ship or be dropped on its own.

**Phase 1 — gateway store and API.** `chat_notes.json`, the lock, the two routes,
the broadcast.

Exit criteria:
- `GET` on a session with no note returns `text: ""`, `revision: 0`.
- `PUT` then `GET` returns the saved text; after a gateway restart it still does.
- A `PUT` with a stale revision returns 409 and leaves the stored text unchanged.
- A note over 65,536 characters returns 413 and writes nothing.
- A note of exactly 65,536 non-ASCII characters (4-byte UTF-8) saves.
- A `PUT` whose text holds a credential stores and returns the masked text with
  `redacted: true`; a `PUT` with nothing to mask returns `redacted: false`.
- An app token gets a 404 from `GET` and `PUT`, including on a session that app
  owns, and a note typed in the dashboard is never returned to it.
- A `chat_notes.json` that fails to parse is not replaced by the next save.
- Gateway startup does not read `chat_notes.json`; the first notes request does.
- A `PUT` for an unknown session returns 404 and writes nothing.

**Phase 2 — the Notes view.** `'notes'` in `ViewKind`, `SessionNotesPanel.tsx`,
autosave, the conflict prompt.

Exit criteria:
- The + menu lists Notes; it is absent from the permanent pinned block.
- Typing, waiting one second and reloading the page shows the same text.
- Loading a session with a note does not open the Notes view by itself.
- With two tabs open, a save in one updates the other when it has no unsaved
  edits, and shows the conflict prompt when it does.
- Typing a credential leaves the saving tab's text area unchanged and shows the
  "masked in the saved copy" line; the other tab shows the masked text.

## Backward compatibility

Compatible. Both phases only add: a new file, two new routes and a new view kind.
No existing file format, route or view changes, and a gateway without
`chat_notes.json` behaves as if every note were empty. Rolling back either phase
leaves `chat_notes.json` unread on disk and touches nothing else.

## Security considerations

- **App isolation.** Notes are dashboard-only: any request carrying an app token
  gets the same 404 that `slot_not_found()` gives, on every session. Pins need
  more than `_authorize_app_slot` for this: `slot_pins` also filters each record
  by its `origin_app`, so a pin made in the dashboard never reaches the app that
  owns the session. A note record has no `origin_app`, so the session check alone
  would let that app read and overwrite a note the user typed. Refusing app
  tokens outright closes that, and no app needs a note in v1.
- **Bounded input.** The `PUT` body is read with `read_bounded_json` and an
  explicit `max_bytes` of 4 × 65,536 plus 8 KiB; its default, 64 KiB, would refuse
  a note at the character cap. The 65,536-character check runs before the lock is
  taken.
- **Credentials in notes.** A user may paste a token into a scratchpad. Pins
  already redact their free text on the way in (`api_chat_pins_create`) and again on
  the way out (`_redacted_pin`). Notes do the same with
  `redact_credentials` and `redact_exfiltration_urls`, so a pasted secret is not
  stored in `chat_notes.json` in clear. The cost is that the user sees the masked
  form of a secret they typed. That matches the posture pins already take and
  keeps a new plain-text store of user input from becoming a place secrets
  accumulate.
- **No new exposure.** The note is served only to the session's owner through the
  dashboard API. It is never sent to the agent, a channel, memory, or a transcript.

## Alternatives considered

- **Browser storage (`localStorage`).** Simplest to build, but the note would be
  tied to one browser on one machine and lost on a reinstall, which breaks
  Goal 2.
- **The per-session metadata line.** Rejected above: it is for short values the
  agent's tools can write, not a user's free text.
- **Reuse pins for free text.** A pin points at an existing message; giving pins
  a free-text kind would change the pin record every pins reader relies on, for
  less benefit than a separate store.
- **A note as a special chat message.** It would enter the transcript and the
  agent's context, which the Non-goals rule out.
- **The permanent pinned block.** Rejected by the rule in the comment above `PINNED_VIEWS`
  that keeps Pins and Issues out of it.

## Test plan

- Backend, beside `test/test_dashboard_chat_pins.py` and
  `test/test_dashboard_chat_pins_ownership.py`: one test per Phase 1 exit
  criterion, including the restart, the 409, the 413, the non-ASCII note at the
  cap, the app-token 404 on the app's own session and the unparseable-file case.
- Frontend, beside `website/src/test/chatPins.test.tsx`: autosave, the conflict
  prompt, the + menu entry, and that loading a session with a note does not open
  the view.
- A screenshot of the empty state and of a filled note on the Phase 2 pull
  request.

## Not covered

- **Session deletion.** Pins are not removed when a session is deleted: on
  `0c5e2efe3b` `remove_chat_pins_for_slots` exists in `sidebar_stores.py`, but
  nothing outside the tests calls it. Notes behave
  the same in v1, as [maintainer review](https://github.com/kirodotdev/KiroCrew/pull/48431#issuecomment-7479171610) suggested, since a leftover note is capped
  and harmless. Removing a deleted session's pins and note together is a
  separate change for both stores, to be tracked in one issue of its own.

## Open questions

None.
