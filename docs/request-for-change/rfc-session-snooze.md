---
title: Snooze a session until a chosen time
status: partial
author: Pearcekieser
created: 2026-10-24
last-audited: 2026-12-16
audited-at: 590e4bae47
doc-pr: 23906
implementation-prs: [54553]
tracking-issues: [21448]
supersedes: []
superseded-by: []
---

# RFC: Snooze a Session Until a Chosen Time

> **Status:** `partial`. bolichen97 accepted it on 2026-11-05 and approved
> the later changes §11 lists in a
> [review of #23906](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-6381283988)
> on 2026-12-16, at `ef31b3651a`; the document merged as `590e4bae479b`.
> Phase 1, the backend (§6 step 1), lands with the pull request that sets
> this status: `chat_folders.api_chat_slot_snooze`, the wake in
> `dashboard/session_snooze.py` on the flush tick, the stored values and the
> shared keep in `dashboard/snooze_values.py`. Phase 2, the frontend, is not
> built. Audited at `590e4bae47` before phase 1. Verified at `31c4cc1bcf`: a session row's menu
> (`website/src/components/SessionActionsMenu.tsx`, shared by the chat header
> title dropdown, the row's right-click menu and the row's ⋮ menu) offers Pin
> and Mute but no way to set a session aside until a time, and the only
> time-based hiding is the dormant collapse in
> `website/src/pages/staleCollapse.ts`, which reads last activity and never
> brings a row back by itself. This document lands first because it adds a
> per-session state the sidebar hides rows by, and the First Principles lane
> reads that decision from the base branch.

## 1. Summary

A person can snooze a session from any of its three menus: the chat header
title dropdown, right-click on the sidebar row, and the row's ⋮ menu. They pick
a preset (1 hour, 3 hours, tomorrow morning, next Monday morning) or a custom
date and time. The gateway stores the due time in the session's metadata line.
The row then moves into a collapsed "N snoozed sessions" zone at the bottom of
its container, drawn grayed out with a clock marker and its due time.

When the due time arrives, the gateway clears the snooze and records the wake
time. Due times that passed while the gateway was down are handled the same way
on the first sweep after boot. The row returns to its place, is marked unread,
counts as fresh activity so dormant and age filters show it, and raises one
dashboard notification that opens it. The person can also wake it early from
the same menus.

Snooze never closes, deletes, stops or rebinds a session. It is a time-bound
attribute on an open session, like Pin and Mute, and not a new lifecycle state.

## 2. Background

Measured at `31c4cc1bcf`.

- The three menus render one item list. `SessionActionsMenu.tsx` picks
  `DropdownMenuItem` or `ContextMenuItem` by its `variant`, and its callers are
  `pages/chat/ChatHeaderMenu.tsx` (the title chevron), and
  `pages/chat-sidebar/SessionRow.tsx` for the right-click menu and both ⋮
  menus. The sidebar board lane draws the same `SessionRow`, so it gets the
  same menus.
- Per-session user flags already persist this way. Mute
  (`api_chat_slot_muted` in `src/kiro_crew/dashboard/chat_folders.py`, through
  the shared `_toggle_slot_user_flag` body) is a
  `PATCH /api/chat/slots/{slot}/muted` route that refuses non-user callers,
  persists the flag through a `Field` in
  `dashboard/slot_persistence/metadata_codec.py` before it changes the live
  slot, and publishes a `slot_patch` frame through `state.push_slot_patch`.
- The dormant collapse (`splitStaleSlots` in `pages/staleCollapse.ts`, driven
  by `useStaleCollapse` in `pages/chat-sidebar/stale.ts`) hides an open session whose last activity
  (`slotActivityTs` in `pages/chat/sessionOrder.ts`: `last_turn_ts`, then
  `last_ts`, then `created`) is older than a threshold. It exempts pinned,
  focused, running, unread and attention-needing rows. It is a pure client
  view and holds no due time.
- Unread is client state. `markSlotUnread` in `store/dashboardSlice.ts` takes an
  object payload for a message arrival. Every open window applies an arrival
  from its own WebSocket and writes it to the browser's shared unread record
  (`mc-unread-shared` in localStorage, `store/dashboard/unread.ts`), which a
  later load restores. A read in any window clears it through the gateway's
  read relay (`lib/slotReadRelay.ts`). A string payload is a manual reminder
  that lives only in that tab's sessionStorage.
- The gateway raises dashboard notifications with `state.notify(kind, title,
  body, meta=..., url=...)` through `NotificationCoordinator`.

Two open issues frame where snooze must sit. #18235 asks that the sidebar stop
growing overlapping lifecycle states, and that Pin and Folder stay attributes.
#12601 (timed Do Not Disturb) settled on persisting an until-time and not
trusting a client timer, so the state survives a restart.

## 3. Goals

1. Snooze from all three menus, with presets and a custom time.
2. Snoozed rows are visibly grayed and kept in a collapsible zone below the
   container's dormant zone.
3. The gateway owns the due time and the wake. A wake survives a gateway
   restart, including a due time that passed while it was down, and needs no
   open browser.
4. A woken session reads as unread and as fresh, and raises one notification,
   as #21448 asks.
5. Early unsnooze from the same menus.
6. Snoozing and waking keep the session's transcript, identity, folder, pin,
   tags, mute and running turn exactly as they were.

## 4. Non-goals

- No agent-facing snooze tool. Snooze is a person's choice about their own
  sidebar, the same reason the mute routes refuse agent callers.
- No Slack, phone or email delivery of the wake. The dashboard notification is
  the first version, as #21448 scopes it.
- No change to Dormant, Older sessions, closing, or folder behaviour for a
  session that was never snoozed. §5.3 and §5.4 change how a snoozed or
  woken session is treated, for example in the restore budget, the restore
  window, a folder's Chat expiry time, the idle sweep, "Clean up sessions"
  and the wake-time activity floor.
- No recurring snooze.
- No new close rule and no wake for a closed session. Every close that closes
  a pinned tab also closes a snoozed tab, whether the person, a crewmate, a
  conductor or an app makes it. The sweep reads live slots only, so a closed
  session gets no notification while it stays closed. Only the automatic
  restore and idle-sweep filters keep a snoozed tab, as they keep a pinned tab
  (§5.3).

## 5. Design

### 5.1 State

One new field on the slot metadata line, `snoozed_until`, an epoch-seconds
float, absent when the session is not snoozed. One more, `snooze_woke_at`,
epoch seconds, written when the gateway ends a snooze at its due time. Both
round-trip through `metadata_codec.FIELDS` like `muted`, are projected by
`SlotProjection`, and join `_SLOT_PATCH_FIELDS` so changes ride the existing
`slot_patch` frame. Both also join `SLOT_OWNED_META_KEYS` in
`history_schema.py`, as `muted` does, because an unsnooze or a wake writes no
`snoozed_until` key: without that, `carry_unowned_metadata` would put a
cleared snooze back on the next save. An older gateway that reads the line
ignores the unknown keys and shows the row as normal.

### 5.2 Route

`PATCH /api/chat/slots/{slot}/snooze` with body `{"until": <epoch seconds>}`
to snooze or `{"until": null}` to wake early. It follows the mute route's
contract: the same ownership and app fences, refusal of agent and
unattributable callers, persist before the live flag changes, and publish
after. The gateway validates the instant. It must be a finite number at least
60 seconds ahead and at most 366 days ahead, or the route returns 400 with
`snooze_until_invalid`. Presets are computed in the browser from local time
and sent as an absolute instant, so the gateway needs no time zone.

### 5.3 Wake

The wake check adds no periodic task of its own. It runs on the gateway's
existing 5-second dirty-slot flush tick (`_flush_loop` in
`src/kiro_crew/dashboard/dashboard_persistence.py`), after that tick's flush,
and is guarded so a failed wake is logged and never stops the flush. Riding
that tick also stops the check cleanly at shutdown, with the flush. It skips
the check while `state.restoring_open_slots` is true, the flag the flush path
already reads. It does not wait on `open_slots_restored`, which stays false for
the whole process when `open_slots.json` cannot be read. It also skips a slot
in `_slots_under_construction`, as the flush does, so a wake never saves a
half-built slot. A slot whose `snoozed_until` is
at or before now is woken: the gateway
clears `snoozed_until`, sets `snooze_woke_at` to now, persists both and publishes
the patch. The frontend pull request (§6 step 2) adds the `state.notify` call
with a link to the session, after the save. The save comes
first on purpose. If the gateway stops after the save and before the notify,
that one wake loses its bell entry, but `snooze_woke_at` is saved, so each
browser still marks the session unread on its next load (§5.4). A notify
before the save would instead repeat the bell entry after such a stop, and on
every tick while the save fails. Two live tabs can share one
transcript, and the snooze is stored once, on its line. Before the save, under
the same lock the snooze route holds, the wake reads the line. If the line
holds a different snooze than the slot, another tab extended or ended it, so
the slot takes the stored pair and nothing is saved or announced. A tab that
was bound without a read of its line takes the line's pair before it can wake
(at most 25 such tabs per tick, in slot order after the last tab taken), and the
route reads the line
before it answers. A tab whose line cannot be read is not trusted, whatever
it read before: the failed read clears its stamp, so it does not wake and the
route answers 503. The wake
captures the slot's transcript key before that read and uses the same key for
the save and the sibling sync, and a wake whose slot was rebound to another
transcript during the read saves nothing and leaves the slot to the next tick.
After the route or the wake commits, every other live tab on the transcript takes the
same pair with a slot patch and no note, so one snooze ends once and sends one
reminder. Because the due
time lives in the metadata line, a restart loses no due time. The sweeps after boot
wake the sessions that came due while the gateway was down, each once. After
a restart every tab is unstamped, so due sessions wake as their line is read, 25 tabs
per tick in slot order. No tab has a priority, and a tab whose line cannot be read
takes one place per rotation, not one per tick. So one rotation reads each unstamped
tab within `ceil(N / 25)` ticks, with N the live count: 20 ticks (about 100 s) at 500
tabs. The bound holds while the last tab taken stays open. A close of that tab before
the next tick starts the order at the head once.
The sweep reads the clock through one injectable function so tests drive it
with a fake clock.

The wake check reads live slots only. A snoozed tab is idle by design, and
four automatic age filters drop idle tabs today. Each gets the exemption that
`pinned` already has:

- The open-tab restore stops building ordinary tabs at `RESTORE_SLOT_BUDGET`
  (400). `_kept_past_budget` in
  `src/kiro_crew/dashboard/chat_persistence_parts/restore_drivers.py` also
  returns true when the metadata line has `snoozed_until`, so a restart builds
  every snoozed tab, whatever its age.
- After the open-tab restore, every boot runs `restore_recent_sessions_async`,
  which builds each recent session that the open-tab restore did not build.
  Its `_prefetch_recent_session` in `chat_persistence_parts/slot_builders.py`
  skips a session older than `restore_window_minutes`, and every session in
  the folders-only restore, unless the session is pinned or foldered. Neither
  restore builds a channel session. The channel reconciler is their only
  builder, and on every boot its `eligible_channel_sessions` in
  `channel_slot_eligibility.py` (re-exported by `channel_slots.py`) applies
  the same age cutoff. Both filters treat
  `snoozed_until` as they treat `pinned`, so the recent-sessions restore and
  the channel reconciler build a snoozed tab whatever its age, and its wake
  fires.
- A snooze can last 366 days, so these three builders keep a snoozed tab only
  while the live count is under `MAX_LIVE_SLOTS` (500)
  (`channel_slot_eligibility.snooze_room`). Past it, a snoozed tab that is not
  pinned stays in History with its due time on its line, like "Closed while
  snoozed" in §5.5. A pinned tab is kept as before. Each builder reads the count
  before it builds a tab that only its snooze keeps. The two restores read it
  with no await between the read and the slot insert. The channel reconciler
  does not default-file a session that only its snooze keeps. Its room read
  also sits directly before the slot insert. The tab stays unfiled. If it later
  surfaces while recent, the normal default filing applies. A tab that another
  keep holds, such as a pin, a folder or the open-tab restore's open crew work
  item, builds as before, and a count that cannot be read counts as room. A tab
  that the open-tab restore leaves in History is counted
  in the startup notification with the other tabs left there. The channel
  reconciler also reads the count once per pass, as a filter that can only take
  sessions out. A session it defers on the later read sets the pass as not
  complete, and a later pass builds it once the count is under the cap.
- Every exemption in this list, the idle checks below included, asks one
  predicate, `snooze_values.kept_like_pinned`.
- `select_idle_slot_keys` and the re-check `_still_idle_check` in
  `src/kiro_crew/dashboard/slot_retention.py` skip a slot that has
  `snoozed_until` set. The idle sweep (`sweep_idle_slots`) uses both for the
  high-water pass (`SWEEP_HIGH_WATER`) and for a folder's Chat expiry time
  (`folder_expiry_cutoffs`). The "Clean up sessions" route
  (`api_chat_slots_cleanup`) selects through `select_idle_slot_keys`. None of
  these archives a snoozed tab, so a snoozed chat is kept past its folder's
  Chat expiry time, as a pinned chat is.

The wake clears `snoozed_until`, so a woken tab loses the exemption.
`snooze_values.wake_activity` accepts `snooze_woke_at` only when it is at or
before the current time. Three readers combine it with their existing activity
time. `_open_slot_restore_plan` uses the later transcript mtime for restore
order. `recent_session_wanted` uses the later listing `modified` time for recent
restore. `eligible_channel_sessions` uses the later listing `modified` time for
channel restore. The recent restore and channel reconciler repeat that calculation
in their build-time `recent_enough` decision. To keep the sweep from archiving it
at once, `slot_last_activity` in `slot_retention.py` returns the later of the newest
message time and a non-future `snooze_woke_at`. A woken tab thus ages from its wake
time on the gateway, as it does in the browser (§5.4). `release_idle_windows` in
`slot_window_release.py` also reads `slot_last_activity`, so a woken tab keeps
its loaded window for `RELEASE_IDLE_SECS` (600 seconds) after the wake. That
costs memory only.

Snooze adds no rule to `close_slot` in `chat_api/slot_lifecycle.py`. Each
close that closes a pinned tab today also closes a snoozed tab:

- the person's tab close, `api_chat_slot_delete`
- a crewmate's `session_close`, and a session that closes itself, through
  `close_target` in `session_control_parts/turn_control.py`
- the workers that `_close_managed` in `chat_api/conductor_close.py` closes
  with their conductor
- an app's close of its own tab, through that route or App Kit
  `ChatSlotSDK.archive` in `apps/chat_slot_sdk.py`
- the thread of a Bot the person deleted, `retire_stale_member_slot`
- the empty-session discard, `api_chat_slot_discard`

The person makes each of these closes, or gives it to a crewmate, a conductor
or an app. A refusal would also leave a snoozed worker open after its
conductor closes. `rfc-conductor-close-closes-workers` removed that stuck
state, and this document does not bring it back.

A snooze set on a session that is later closed stays in its metadata line. If
the session is reopened before the due time, it comes back snoozed. If it is
reopened after, the next sweep wakes it and raises the notification then.

### 5.4 What the browser does

- The sidebar removes snoozed rows from each container's list before the
  dormant split and renders them after the dormant expander, inside the
  container's row block, so the lane's "Show all older sessions" row stays
  its last line
  (`docs/decisions/2026-09-05-sidebar-lanes-end-with-a-show-all-older-sessions-row.md`).
  The zone sits behind a
  "Show N snoozed sessions" toggle built like the dormant toggle, with
  `aria-expanded` and `aria-controls`. The toggle's open state persists in
  localStorage, like the crew collapse.
- Snoozed rows are drawn at reduced opacity with a clock marker. Hovering or
  focusing the marker names the due time.
- A snoozed session that needs the person, because it has a pending approval or
  an unanswered question, stays in the normal list with the marker, so a
  blocked turn is never hidden. Unread alone does not do this; hiding unread
  work is what snoozing is for.
- When an open window sees a session's `snooze_woke_at` move forward from the
  value it last held, it marks the session unread the way a message arrival
  does, with `markSlotUnread({ slot, ts })`, where `ts` is `snooze_woke_at` as
  an ISO timestamp. The gateway minted that instant, so every window records
  the same watermark. Without `ts` the mark would fall back to the session's
  pre-snooze `last_ts`, and a read taken before the snooze covers that time,
  so the next slot-list reconcile (`clearCovered` in
  `hooks/websocket/serverReads.ts`) would clear the badge. The new value can
  come in a `slot_patch` or in the slot list the window fetches after its
  WebSocket reconnects, so a tab that slept through the wake also marks it.
  On every path, a patch, a reconnect or a load, the window first applies the
  read floor described below and skips the mark when a read already covers
  the wake, so a tab that reconnects after the wake was read elsewhere shows
  no stale badge. Every open window does this on its own. The mark goes into the shared unread
  record, so a tab opened later and a reload show it. A manual reminder is not
  used: it lives in one tab's sessionStorage, so no other tab would show the
  wake.
- A read of a woken session carries a watermark no older than its
  `snooze_woke_at`. Both read paths fold the row's wake time in, the same way
  `emitSlotRead` already folds an unsaved row's ts. `markSlotRead` in
  `store/dashboardSlice.ts` uses it to clear this browser's shared unread
  record, and `emitSlotRead` in `lib/slotReadRelay.ts` relays it to the other
  windows and the gateway's `last_read_ts`. Without this a read would carry
  the newest message time, which is older than the wake, and the badge would
  stay or come back on a reload.
- A window that has the woken session in focus does not mark it. In focus
  means the three on-screen tests a message arrival passes before the window
  relays it as read, in the order `attendArrival` in
  `hooks/websocket/attention.ts` applies them: `isSlotOnScreen(slot)` is true,
  the tab is visible and the window has focus, and
  `isSlotRenderedVisibly(slot)` is true. The reconnect guard that
  `attendArrival` checks first does not apply, because a wake found in the
  reconnect slot list must still be marked or read. Such a window
  records the wake and relays a read for the session with that watermark, as
  it does for a message that arrives in the focused session, so the badge
  clears in the other windows. In every other case the window marks the
  session, even when it is the active session in a hidden tab. The wake path
  does not call `recordShown` directly. That function does not test
  `isSlotOnScreen` before it relays a read, and in a hidden tab it keeps the
  wake as shown here (`noteShownHere`), so the next reconcile would clear the
  mark.
- The browser records each wake it has marked or seen in focus in localStorage. On a load, a
  wake that is already recorded is not marked again, and its badge, if it is
  still unread, comes back from the shared record. A wake that is not recorded
  is marked, unless a read already covers it. The check uses the floor that
  `badgeMissed` in `serverReads.ts` uses for a message. That floor is the
  read `clearCovered` computes, the newest of the row's `last_read_ts`, this
  browser's kept read and the reads relayed to this window (`shownHere`),
  then `read_epoch`. So a wake read in another browser is not marked again
  here. A row with no `read_epoch`, which a gateway sends before it has
  loaded its read store, gets no wake check yet. The window leaves that wake
  unrecorded and checks it at the next slot list, as `badgeMissed` does for a
  message. `slotActivityTs` takes the
  later of its current answer and `snooze_woke_at`, so the woken row sorts as
  fresh and leaves the dormant collapse.
- Each browser keeps its own record, so a person who uses two browsers or
  devices sees the woken session marked unread in each, and a read in one
  clears it in the others through the read relay and the gateway's
  `last_read_ts`, as it does for a message. This is intended: unread badges
  already live in each browser, and the gateway keeps only per-session read
  times. Moving the wake record to the gateway would add the only
  server-side unread badge state in the dashboard.
- A browser with no acknowledgement record yet, such as a new device or one
  whose storage was cleared, needs no special case. The floor decides its
  first load. Every read of a woken session stores a `last_read_ts` no older
  than the wake, and a wake older than `read_epoch` is not marked, so the
  load marks only wakes that nobody has read. This is the two-browser rule
  above. The check compares no browser clock: `snooze_woke_at`,
  `last_read_ts` and `read_epoch` are all gateway time.
- The menus show "Snooze" with a submenu of presets and "Custom…", which opens
  a small dialog with date and time inputs. A snoozed session shows
  "Unsnooze" and its due time instead, with a note that closing it skips the
  reminder at the due time (§5.5).

### 5.5 Interactions

| Case | Behaviour |
|---|---|
| Running turn | Keeps running. Snooze only changes where the row is drawn. |
| Queued messages | Untouched. |
| Pinned | Pin is kept. The row sits in the snoozed zone while snoozed and returns to the pinned band on wake. The pinned flag that patrol tools read does not change. |
| Muted | Mute is kept. The wake notification is still raised and the session is still marked unread, because the person asked for this reminder. |
| Dormant | A snoozed row is never counted as dormant. On wake its activity time is the wake time, so it is fresh. |
| Closed while snoozed | Keeps its due time and raises no notification while closed. Reopened before the due time, it comes back snoozed; reopened after, the next sweep wakes it and the notification fires at the reopen. See §5.3. |
| Focused session | Snoozing the open session keeps it open in the chat pane. The row moves to the snoozed zone. |
| Restore budget, restore window, idle sweep, folder Chat expiry time, Clean up sessions | Kept, as a pinned tab is. A restart builds a snoozed tab past `RESTORE_SLOT_BUDGET`, and the recent-sessions restore and the channel reconciler build it past `restore_window_minutes`, while the live count is under `MAX_LIVE_SLOTS`. The high-water sweep, a folder's Chat expiry time and "Clean up sessions" do not archive it. A woken tab ages from its wake time. See §5.3. |
| Closed by a crewmate, its conductor or its app | Closes, as a pinned tab closes. The snooze stays in its metadata line, as in "Closed while snoozed". See §5.3. |

## 6. Migration plan

1. **Backend PR.** The two fields, the route, the sweep,
   `docs/system-specs` and feature-map updates, and tests. Exit criteria:
   a snoozed slot survives a save and reload with its `snoozed_until`; the
   route refuses an agent caller, a past instant and a non-number; with a fake
   clock the sweep wakes a due slot once and persists the clear before it
   publishes; no tick publishes while the save keeps failing, and the first
   tick whose save succeeds publishes exactly once; an error in
   the wake path does not stop the flush loop; a slot whose due time passed before boot is woken
   by the first sweep after restore; a woken or unsnoozed slot, saved and
   reloaded, comes back unsnoozed and does not wake again; a
   snoozed tab past `RESTORE_SLOT_BUDGET` is still built on restore and its
   wake fires, and is left in History once the live count reaches
   `MAX_LIVE_SLOTS`; on an ordinary restart, a snoozed tab older than
   `restore_window_minutes` that the open-tab restore did not build is built
   by the recent-sessions restore and its wake fires, also in the
   folders-only restore; on an ordinary restart, a snoozed channel session
   older than `restore_window_minutes` is built by the channel reconciler and
   its wake fires;
   `select_idle_slot_keys` and `_still_idle_check` skip a snoozed slot,
   also in a folder whose Chat expiry time has passed; a woken slot is not
   idle until `snooze_woke_at` is older than the sweep cutoff; a crewmate's `session_close` and a conductor close each
   close a snoozed tab and leave `snoozed_until` in its metadata line; the
   wake check runs when `open_slots.json` cannot be read.
2. **Frontend PR.** The menu items, the custom dialog, the snoozed zone, the
   grayed row, the wake handling, the wake notification, i18n in every locale,
   and a `test/gui_user/features.json` entry. Exit criteria: with a fake clock
   the wake raises one notification after the save that is not silenced, also
   for a muted slot; no tick raises a notification while the save keeps
   failing, and the first tick whose save succeeds raises exactly one; a woken
   slot, saved and reloaded, raises no second notification; each of the three menus
   snoozes and unsnoozes a row; the zone toggles from the keyboard and
   announces its state; a snoozed row with a pending approval or an
   unanswered question stays in the normal list with the marker; a woken
   row, muted or not, is unread, fresh and out of the snoozed zone in every
   open tab that does not have it in focus, including a tab
   whose socket was down at the wake once it reconnects; a tab opened after
   the wake shows it unread until it is read; a woken session that was read
   before it was snoozed stays unread through a slot-list reconcile and a
   reload; a read in one tab clears it in
   the others; a reload after a
   read does not mark it unread again; a browser that loads or reconnects
   after the wake was read in another browser does not mark it; a woken
   session that is the active session of a hidden tab is marked; a focused
   window that shows a different session marks it; a new browser marks a
   wake that nobody has read and does not mark one read elsewhere; a tab that
   reconnects before a restarted gateway has loaded its read store does not
   mark a wake read before the restart;
   the layout holds on a 375 px viewport.

## 7. Backward compatibility

Additive. Nothing changes for a session that is never snoozed. The new metadata
keys are optional. An older gateway does not read them, so it shows a snoozed
session as a normal row and never wakes it. Its saves keep the keys: a slot save
passes every metadata key it does not own through unchanged
(`carry_unowned_metadata` in `src/kiro_crew/history_schema.py`). After an
upgrade back, the sweep wakes any snooze whose due time passed during the
downgrade, late but once. Nothing else is lost: the transcript and every other
field are untouched, and an older gateway never hides a session because of
snooze.

## 8. Security considerations

The route is user-only and inherits the mute route's fences, so an agent, an
app or a crewmate cannot hide a session from its person. The body is a single
number, validated for type and range. The wake notification carries only the
session's title and key.

## 9. Alternatives considered

- **A browser timer as the source of truth.** Rejected for the reason #12601
  records: it does not survive a restart and does nothing when no tab is open.
- **Hide snoozed rows entirely,** as #21448 first proposes. Rejected because
  the person then has no way to find or wake one before its time. A collapsed
  zone keeps them findable at one row's cost.
- **A new lifecycle state beside Dormant.** Rejected per #18235. Snooze is an
  attribute on an open session.
- **Reset the activity timestamp on the server** by rewriting `last_ts`.
  Rejected because `last_ts` names the newest message and other code reads it
  as a watermark. A separate `snooze_woke_at` keeps that meaning intact.

## 10. Open questions

1. Resolved in review: the wake check rides the existing 5-second flush tick
   (§5.3) in place of a new 15-second loop, so it adds no periodic task. Each
   tick scans at most `MAX_LIVE_SLOTS` (500) in-memory slots, the same slots
   the flush already visits, and a wake lands within about 5 seconds of its
   due time.
2. Should snooze be offered on peer (remote instance) rows? This document says
   no for the first version, because the route acts on the local gateway's
   slots only.

## 11. Acceptance

Proposed 2026-10-24 by Pearcekieser. Accepted 2026-11-05 by bolichen97
(@bolichen97, maintainer). The design brief on 2026-11-05 picked "accept as
written" and asked for two changes: run the wake check on an existing periodic
task, and say in the UI copy what happens to a session closed while
snoozed
([review](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-5778994182)).
Both are in §5.3, §5.4 and §10. The re-read at `855253c7ee` kept that pick
([review](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-5781665398)),
and the maintainer signed the direction: snooze rides the existing flush tick,
and the Unsnooze menu carries the note for sessions closed while snoozed
([comment](https://github.com/kirodotdev/KiroCrew/pull/23906#issuecomment-6653075739)).
After review, §5.4 changed how a woken session shows as unread: every open
window marks it like a message arrival in the shared unread record, in place
of a per-tab reminder. The maintainer's re-read at `39a4955d4e` called this a
fix inside the same direction
([review](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-5816294226)).
A later review round found that a mark with no time of its own fell back to
the pre-snooze `last_ts`, which a read taken before the snooze already covers.
§5.4 now gives the mark the gateway's wake time, makes every read of a woken
session cover that time, and skips a wake that a stored read already covers.
It also names the exact focus tests, applies the read floor on reconnect as
well as on load, defers the check for a row whose read state has not loaded,
and drops the first-load clock cutoff, because the gateway's read floor
already tells read wakes from unread ones. A later round found that the
restore budget and the idle sweep could drop a snoozed tab before its wake,
which broke Goal 3. §5.3 now keeps a snoozed tab through both, as a pinned
tab is kept, and a woken tab ages from its wake time. The exemptions reuse
the pin exemptions to meet Goal 3. A draft in the same round also made
`close_slot` refuse a snoozed tab for every close but the person's. That
draft broke §4 and kept a snoozed worker open after its conductor closed, so
snooze adds no close rule.

The maintainer's last re-read was at `fdd005dd0a`
([review](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-5821893401)).
These changes came after that re-read:

- the §5.4 wake watermark round: the mark's `ts`, the wake time that
  `markSlotRead` and `emitSlotRead` fold into a read, the read floor that a
  load, a reconnect and a patch apply before a mark, the focus tests, the
  dropped first-load cutoff, and the corrected statement that the gateway
  keeps per-session read times
- the §5.4 placement of the snoozed zone inside the container's row block
- the §5.3 wake-check gate on `restoring_open_slots` in place of the wait for
  the open-slot restore, so the check runs when `open_slots.json` cannot be
  read, and its skip of a slot under construction
- the §5.3 restore and sweep exemptions, folder Chat expiry time included,
  and the §4 non-goal on folder behaviour narrowed to match
- the wake-time activity floor in `slot_last_activity`
- the §4 and §5.3 statement that snooze adds no close rule
- the §6 exit criteria for a muted session's wake and for a snoozed row that
  needs the person, which test rules already in the `fdd005dd0a` text

bolichen97 (@bolichen97, maintainer) approved these changes in a
[review](https://github.com/kirodotdev/KiroCrew/pull/23906#pullrequestreview-6381283988)
on 2026-12-16, at `ef31b3651a`. #23906 merged as `590e4bae479b`.

The backend pull request adds the bound in §5.3 that a snoozed tab is
built past the restore budget, the restore window and the channel
reconciler's age cutoff only while the live count is under
`MAX_LIVE_SLOTS`. The design review of `ecdb3385d0` asked the backend pull
request to state what happens at that limit, and §5.3 and §5.5 now say it.
The backend pull request also leaves the wake notification to the frontend
pull request: §5.3 and §6 move it and its exit criteria from step 1 to step 2.
Only a maintainer's approval of #54553 in review accepts this bound and that
move. An approval by an automation account does not.
