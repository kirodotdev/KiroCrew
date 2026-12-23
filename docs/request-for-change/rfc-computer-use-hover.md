---
title: Computer Use hovers over a control and reads the tooltip or menu it opens
summary: "Nothing built. It changes no code. Answers [#56486](https://github.com/kirodotdev/KiroCrew/issues/56486). Acceptance requested from a maintainer. Verified at `a84288f4b2`: `ALL_TOOLS` in `computer_use/types_tools.py` has no hover tool, and on macOS every route that moves the real pointer also presses a button (`post_mouse_global` and `post_mouse_drag_global` in `computer_use/macos_ffi.py`). The macOS walk and capture read one window (`_select_window` in `computer_use/snapshot_macos.py`, `capture_window_jpeg` in `computer_use/macos_ffi_window.py`), and `list_apps` in `computer_use/apps_macos.py` drops non-zero-layer windows such as tooltips."
status: draft
author: neilieva
created: 2026-12-21
last-audited: 2026-12-21
audited-at: a84288f4b2
doc-pr: 56528
implementation-prs: []
tracking-issues: [56486]
supersedes: []
superseded-by: []
---

# RFC: Computer Use hovers over a control and reads the tooltip or menu it opens

- Status: draft. It answers [#56486](https://github.com/kirodotdev/KiroCrew/issues/56486),
  where a maintainer asked for a design sign-off first. It builds on
  [rfc-computer-use-background-operation.md](rfc-computer-use-background-operation.md)
  (accepted 2026-12-08) and keeps its rule that the default path never takes the user's
  pointer. Every claim about today's code was checked at `a84288f4b2` (main, 2026-12-21).

## 1. Summary

Add one tool, `computer_hover`. It moves a pointer over an element or a point, waits, and
returns the app's state together with any tooltip, hover menu or hover card the app opened
in a window of its own. It never presses a button. It moves the user's real pointer only
when the model names `move_method: "global"`, the same rule `click_method: "global"`
follows today.

## 2. Motivation

Some desktop UI shows only while the pointer is over it: toolbar tooltips, hover menus and
submenus, hover previews and cards. An icon-only toolbar button may expose its name only in
its tooltip. Computer Use can read that UI only when the control also puts the text in its
accessibility tree or shows it on keyboard focus.

Main has two gaps.

- **No move without a press.** `ALL_TOOLS` in `computer_use/types_tools.py` has no hover
  tool. `computer_click` with `accessibility`, or `app_post` on macOS, never moves the
  pointer. `global` moves it and always clicks (on macOS, `macos_ffi.post_mouse_global`).
  The `sky_click` recipe in `macos_skylight.py` starts with a mouse-moved step and then always
  sends button events. `computer_drag` presses a button.
- **A popup in its own window is not read.** On macOS the walk starts from the one
  `AXWindows` entry that matches the app's window (`snapshot_macos._select_window`), and
  `macos_ffi_window.capture_window_jpeg` grabs that one window id. `apps_macos.list_apps`
  drops windows on non-zero layers, except an app-modal dialog, and names tooltips among
  them. Windows walks from `element_from_hwnd(app.window_id)` (`snapshot_windows`), and
  `apps_windows._TRANSIENT_CLASS_PREFIXES` drops WinUI popups from the app list. Going by
  that code, a tooltip that opens as its own window is not in the tree or the screenshot
  after a `global` click. Phase 0 checks this. Hover UI drawn inside the app's own window
  can already show. Linux has not been measured.

The spec already ties `global` to hover UI: "Putting the pointer back would close the hover
UI that `global` exists to reach before the refresh walk can show it"
(`docs/system-specs/modules/computer-use.md`, "Pointer and focus after an action").

## 3. Goals

- Hover over an element or a point and read what it opens, in one call.
- Keep the default pointer-free where a platform proves a route, and move the real pointer
  only when the model names `global`.
- Return popups read-only, inside a fixed time budget.

## 4. Non-goals

- Acting on an element inside a popup. Popup elements get no `element_index`. A point on a
  popup window is refused on macOS today, with one gap on `global`: a layer-0 popup
  when no window was resolved. For `global`, `point_guard_macos.point_verdict`
  awards a point only to the targeted window, or to a layer-0 window of the app when none
  was resolved. For `app_post`,
  `point_guard_macos.window_above_target` refuses a point on any window of the app above the
  target. Clicking into a hover menu is a follow-up.
- Putting the real pointer back after a `global` hover (section 10).
- Wayland. The native Linux driver sends no raw input there.
- A pointer-free hover on Windows.
- Changing what `computer_list_apps` or `computer_get_state` return.

## 5. Design

### 5.1 Tool shape

`computer_hover` takes:

- `app`, and `element_index` from the last `computer_get_state` or `x`/`y`, with the target
  rules and hit point of `computer_click`. The point gets the frame checks a coordinate
  click gets (`service.check_point_frame`, `floors.check_window_unmoved`) in both forms,
  because an element hover still lands on a screen point. A `global` hover on macOS also
  gets `point_verdict`, as a `global` click does.
- `dwell_ms`: how long to wait before the read. 0 to 3000, default 1000, since many
  tooltips open after a delay. Out of range is refused. The default is provisional until
  Phase 0 measures the delay.
- `move_method`: `targeted` (default) or `global`. There is no `auto`, and neither value
  falls back to the other. `targeted` uses a public, app-scoped route where the platform
  has one, and leaves the user's pointer alone. `global` moves the real pointer. Where a
  platform has no `targeted` route, the default is refused and the refusal says to name
  `global`, the way `computer_drag` requires a named `global` on Windows. This RFC defines
  no Windows `targeted` route, because `SendInput` cannot target a process. If Phase 0 and
  Phase 3 keep none anywhere, `global` must always be named.

A new `policy.check_move_method` validates `move_method` in `tools._run`, beside
`policy.check_click_method`, and it is the only way onto the move route. A new
`HoverRequest` carries the call. Its `moves_pointer` reads `POINTER_MOVING_METHODS`, so every
gate, audit and refusal that reads `moves_pointer` today reads it for a hover too.

### 5.2 The result

Everything is read after the dwell, with no further pointer event sent.

- The main window's tree and screenshot path, as `computer_get_state` returns them. The
  read goes through `service.snapshot`, so it replaces the session's stored snapshot for the
  app, as a click's refresh walk does. `service.snapshot` stores every walk today, so the
  hover adds a branch there: a main walk the budget cut short is returned but never reaches
  `index.put`, and the stored snapshot stays as it was. The result says its element indices
  can't be used until a later `computer_get_state` stores a complete snapshot.
- A `popups` list of at most 3 entries, nearest first. Each entry has the popup's window
  id, its screen frame, a screenshot path or the reason there is none, and its tree when
  the app exposes one. Popup trees are never stored in the session's snapshot index, so no
  later call can address them.
- The route that delivered the move and whether it is confirmed (a posted X11 move is not),
  whether the user's pointer moved, and for `global` whether the real pointer was still at
  the hover point when the read began.

The pointer note comes from `service._act` as it does for a click (`NOTE_POINTER_MOVED`).

### 5.3 Delivery

| Platform | `targeted` | `global` |
|---|---|---|
| macOS | A no-button `kCGEventMouseMoved` posted to the pid with `CGEventPostToPid`, the route `app_post` uses. `pointer_toolkit_macos.refusal` and `point_refusals_macos.outside_target_window` apply as they do to `app_post`. Kept only if Phase 0 shows it works. | A move-only global post in `macos_ffi`, beside `post_mouse_global` and `post_mouse_drag_global`, the two functions that call `CGWarpMouseCursorPosition` today. It is a new caller of the warp. The `post_mouse_global` docstring still calls itself the only caller of `CGWarpMouseCursorPosition`, so Phase 1a rewrites that docstring to name all three and the gate in front of them. It is reached only after `policy.check_move_method` sees a named `global`. It warps, posts one mouse-moved event inside `hid_witness`, and sends no button event. |
| Linux (X11) | Kept only if Phase 3 shows it opens hover UI inside the app's own window. A core MotionNotify sent with SendEvent to the window `x11_windows.post_target` picks, the way `x11_input.post_click` sends posted clicks, with no ButtonPress. The server marks it synthetic, so the result says unconfirmed, as posted clicks do. | An XTest FakeInput motion, after `x11_input.require_pointer_free`. |
| Windows | None. `SendInput` carries no window or process id (the `windows_driver` module docstring). | `SendInput` motion only. |

The private SkyLight path is never part of `targeted`. The comment on `CLICK_METHOD_SKY_CLICK`
says a private-API path "should never be reached by a model that did not ask for it".

### 5.4 Reading the popup

The call lists the target's windows before the move and again after the dwell. A popup is a
window that was not on screen before, is owned by the target, and has the nearest edge of
its frame within 200 points of the hover point. A farther window is dropped. The distance is
provisional until Phase 0 measures it. A window another process owns is never walked or
captured.

- macOS: a new window of the target pid on any layer, from
  `point_guard_macos.on_screen_windows`, the list `list_apps` reads. Pixels come from
  `capture_window_jpeg` on the popup's own id. The tree comes from the `AXWindows` entry
  whose window id matches, and from nothing else. The popup read skips `_select_window`'s
  fallbacks (a title, `AXMain`, then `AXWindows[0]`), because any of those can be the main
  window. With no exact match the popup has no tree. The `list_apps` comment says a
  non-zero-layer window's owner is often a system agent. If Phase 0 finds tooltips owned by
  another process, macOS returns no popups for them.
- Windows: a new top-level window on the target's thread, including the WinUI popups
  `_TRANSIENT_CLASS_PREFIXES` drops, walked from `element_from_hwnd` and captured by handle.
- Linux: a new AT-SPI window of the app or a new override-redirect X window of the same
  client. Phase 3 measures it, and Linux returns no popups until a later revision adds
  them.

The read order is popup pixels, then popup trees, then the main window, all inside the
budget in section 8. Popups are read nearest first until the budget runs out. A window list
that does not finish returns no popups, and the result says so. Pixels stay in
memory until the checks below pass, and only then are written to disk.

- Every candidate's title is checked before the cut to 3. A denied title refuses the call.
  A refusal after a `global` move still reports that the pointer moved.
- A popup whose tree has a secure field gets no pixels. That is the rule
  `floors.harden_snapshot` applies to the main window from `ElementRec.secure`. A secure
  field in the main window's tree withholds every popup's pixels too.
- A tree read the budget cut short counts as a secure field found, for a popup and for the
  main window alike. No popup pixels and no main screenshot come back, and the result keeps
  the partial trees and says why.
- A popup with no tree cannot be checked for a secure field, so its pixels are withheld.
  Its entry keeps the frame and gives the reason. Phase 0 records how many tooltips have no
  accessibility window. If most do, a later revision decides whether any of them can be
  shown safely.

`list_apps` and `resolve_app` do not change, so a popup never resolves as the app. The spec's
"An app's own popups are not addressable surfaces" section records why that matters.

## 6. Migration plan

Phase 0 runs first. Phase 1a builds on it and can ship alone. Every later phase builds on
1a and ships only when its own exit holds.

- **Phase 0, the macOS probe.** A script outside the product, which posts its own events
  and needs no change to product code. Targets: a Finder toolbar button, a TextEdit toolbar
  item, a link with a `title` in Safari and in Chrome, and a CSS `:hover` menu drawn inside
  the page in Safari and in Chrome. Each target is tried once frontmost and
  once in the background with its control unobscured. Each of those is tried three ways,
  with the pointer moved away and the hover UI closed between tries: a warp and one posted
  mouse-moved event (the recipe Phase 1a would ship as `global`), `CGEventPostToPid`, and no
  event. One hover card is added: a tab preview in Safari or Chrome. For each try it records:
  - Whether the expected UI appeared, and after how long.
  - Every new on-screen window, with its owner pid, layer, distance from the point,
    `AXWindows` presence by exact window id, and whether `capture_window_jpeg` on its id
    returns a frame that is not blank.
  - Whether the text is readable from the tree or only from pixels, and whether today's
    `computer_get_state` already shows it.
  - Whether the real cursor stayed put, the frontmost app, and the window under the point.
  - Whether the UI closed on its own after a `CGEventPostToPid` try, and after how long,
    since nothing posts a move away.

  Exit: the table is in section 11 of this RFC. The 1000 ms default and the 200-point rule
  are kept or changed to match it.
- **Phase 1a, the tool and macOS `global`, main window only.** Blocked on Phase 0 showing
  the warp recipe opening in-window hover UI on at least one frontmost target. `popups` is
  always empty. The spec's list of disclosed takes ("a model-named `global` click or drag"),
  the accepted RFC's list of routes that take the pointer, and the `post_mouse_global`
  docstring are updated to name the hover, and so are the `_POINTER_LANE` and
  `POINTER_LANE_WAIT_SECS` comments in `service.py` and the `hid_witness` docstring.
  `docs/system-specs/modules/computer-use.md` states the section 7 rule: an `mcp` grant of
  `@kirocrew-computer` covers the hover from the release it ships in, popup screenshots
  included, and a grant that names only other Computer Use tools does not. The Phase 1a PR
  takes nothing away, so its `## Backwards compatibility` section carries the one
  `Removes nothing:` line that `docs/system-specs/common/take-away-changes.md` asks for.
  That line gives the
  section 7 rule as its reason. While
  no `targeted` route ships, the tool description tells the model to name `global`. Exit
  assertions:
  - The schema lists `computer_hover`, and an unnamed `move_method` on macOS is refused with
    a refusal that names `global`.
  - `computer_hover` is in `MUTATING_TOOLS`, its `_CU_ACTION_CLASSES` row is `mutate` and
    `pointer`, and the read-only auto-approve does not approve it. An `mcp` deny of
    `@kirocrew-computer/computer_hover` refuses it.
  - The fake in `testing/fake_computer_use.py` records no button event for any hover, and no
    call without a named `global` reaches the move-only post.
  - A `global` hover writes the pointer audit row, posts inside `hid_witness`, and is refused
    by the desktop agent's pointer rule while the person's input is recent.
  - Two sessions' `global` hovers run one after the other, and the second waits until the
    first one's read is done.
  - From lane entry to return the call stays inside the section 8 budget, with a fake walk,
    a fake capture and a fake window-list read that never finish.
  - A main-window walk the budget cut short returns no screenshot and leaves the session's
    stored snapshot unchanged.
  - `test_computer_use_pointer_focus_notes.py` passes with the hover path in its driver list.
  - On a real macOS host, a `global` hover over a Phase 0 target that opened in-window hover
    UI returns that UI in the main tree or screenshot.
- **Phase 1b, macOS popups.** Blocked on Phase 0 showing at least one popup owned by the
  target that has an exact `AXWindows` id match and a capture that is not blank. Exit
  assertions:
  - A fake popup with an accessibility window comes back with its tree and pixels.
  - One without an accessibility window comes back with its frame and a reason, and no
    pixels.
  - A popup whose tree has a secure field comes back with no pixels, and so does every
    popup when the main tree has one.
  - A denied title on the fourth-nearest candidate still refuses the call.
  - A denied title after a `global` move still writes the pointer audit row and returns
    `NOTE_POINTER_MOVED`.
  - No popup pixels reach disk when a later check refuses.
  - No popup element resolves through `element_index` later.
  - A popup walk the budget cut short counts as a secure field found, so no popup pixels
    and no main screenshot come back.
  - On a real macOS host, the Phase 0 target that met the entry rule comes back in `popups`
    with its tree.
- **Phase 2a, Windows `global`.** Exit: on the Windows driver, a hover needs a named
  `global`, sends no button event, writes the pointer audit row and note, holds the lane
  through the read, and stays inside the budget. A desktop agent's `global` hover is
  refused, as its `global` click is today. On a real Windows host, a `global` hover over
  UI drawn inside the window, such as a CSS `:hover` menu, returns it in the main tree
  or screenshot.
- **Phase 2b, Windows popups.** Builds on 2a. It reuses the shared popup code from 1b, or
  adds it if 1b was dropped. Exit: on the Windows driver, every Phase 1b fake assertion
  holds, and a WinUI popup comes back in `popups` on a real Windows host.
- **Phase 3, Linux.** `global` through XTest and `targeted` through posted MotionNotify. The
  Linux backend does not set `serializes_real_pointer` today, so an XTest hover would not
  hold the lane. Phase 3 sets that flag on the Linux backend, which serializes XTest clicks
  and drags too (section 7). A flag scoped to the hover would let another session's XTest
  click move the pointer during the dwell. The `x11_input` docstring is updated, since it
  says only the `global` click method reaches XTest, while `xtest_drag` serves the `global`
  drag too. Exit assertions, on the Linux driver:
  - A hover needs a named `global` for XTest, sends no button event, and writes the pointer
    audit row and note.
  - Two sessions' `global` hovers run one after the other, as in Phase 1a.
  - The call stays inside the budget, with the Phase 1a fakes.
  - A posted MotionNotify hover reports its route as unconfirmed.
  - A desktop agent's `global` hover is refused, as its `global` click is today.
  - Whether a GTK 3 tooltip opened under each route, and whether it came as a new AT-SPI
    window or an override-redirect window, is written into section 11. `targeted` stays
    refused on Linux unless the posted MotionNotify opens hover UI inside the app's own
    window. Hover UI that opens only in a new window does not keep the route, because Linux
    returns no popups until a later revision. Phase 3 also tries a CSS `:hover` menu drawn
    inside a browser page.
- **Phase 4, macOS `targeted`.** Starts only if Phase 0 shows three things on every
  background target. `CGEventPostToPid` opens the UI with the cursor unmoved. The UI is
  still open when a 3 s dwell ends. It closes on its own within 15 s of the post. Otherwise
  Phase 4 is dropped and `targeted` stays refused on macOS.
  Exit assertions:
  - On those targets a hover returns the tooltip, and the real cursor position is
    unchanged. A target whose tooltip opens in its own window needs 1b to have shipped.
  - `pointer_toolkit_macos.refusal` and `point_refusals_macos.outside_target_window` refuse
    a `targeted` hover where they refuse `app_post`.
  - A `targeted` hover takes no lane and writes no pointer audit row.

## 7. Backward compatibility

The tool is new, and no existing call's arguments or results change. Three existing
behaviors do change.

- A `global` click or drag can now wait behind a hover for up to its 12 s budget. With two
  hovers ahead it can reach `POINTER_LANE_WAIT_SECS` and get `ERR_POINTER_LANE_BUSY` with
  nothing sent.
- The lane today holds one call into an app, the macOS guard's accessibility hit test,
  which ends at its first error. A hover's reads run inside it, so a wedged app can hold the
  lane for up to the 12 s budget.
- From Phase 3, Linux `global` clicks and drags enter the lane, since the Linux backend then
  sets `serializes_real_pointer`. They wait behind each other and behind hovers, and can get
  `ERR_POINTER_LANE_BUSY` as they already can on macOS and Windows.

Governance has no matcher for a Computer Use action class.
`docs/system-specs/modules/governance.md` says "There is no bundle-id or
computer-use-action matcher". The same spec says `hooks` reads the `_CU_ACTION_CLASSES`
labels for the read-only auto-approve, "the one live consumer". So the only thing the
hover's `mutate` and `pointer` row decides is that the read-only auto-approve skips it.
Beside the on/off row for Computer Use as a whole, a policy reaches the hover only through
the `mcp` scope, where "a `@server` grant covers `@server/tool`". An `mcp` grant of
`@kirocrew-computer` covers the hover as soon as it ships, popup screenshots included. A
grant that names only other Computer Use tools, such as `@kirocrew-computer/computer_click`,
does not cover it until the operator adds `@kirocrew-computer/computer_hover`.

## 8. Security considerations

The tool reuses the controls that already guard a pointer gesture. It adds no new opt-in.

- **Classification.** `computer_hover` joins `MUTATING_TOOLS` (`types_tools.py`), which the
  desktop agent's hold reads in `tools._run`. Its row in `_CU_ACTION_CLASSES`
  (`platform/governance_parts/tool_calls.py`) is `mutate` and `pointer`. Only tools classed
  `observe` are pre-approved (`_cu_read_only_auto_approve` in
  `hook_runtime/tool_identity.py`), so a hover takes the normal approval path. An `mcp` deny
  of `@kirocrew-computer` refuses it along with every other Computer Use tool, and a deny of
  `@kirocrew-computer/computer_hover` refuses it alone. No policy can deny it by class
  (section 7).
- **The named move.** `global` must be named, as the comment on `POINTER_MOVING_METHODS`
  requires. `gate.require_pointer_move` asks for no second opt-in today, and this RFC keeps
  that.
- **The pointer lane.** `service._pointer_lane` takes the `HoverRequest` too. The lane is
  entered only on a backend that sets `serializes_real_pointer`, which the macOS and Windows
  drivers do. The Linux backend does not, so Phase 3 sets it there. The lane releases when
  the driver returns, so for a hover it is widened to the move, the dwell and the reads.
  One budget of 12 s runs to the result for both methods. It starts at lane entry for
  `global` and at the first point check for `targeted`. It covers the move, the dwell,
  the window lists, the title checks, the captures and the walks. The dwell takes at most
  3 s, and each walk gets what is left in place of its own `MAX_WALK_SECS` (10 s). A window
  list or capture still running at the deadline is abandoned and its result dropped. A walk
  that runs out returns what it has and says so, and counts as a secure field found
  (section 5.4). With one hover ahead of it, a waiting session stays under
  `POINTER_LANE_WAIT_SECS` (15 s). A desktop agent's call gets the hold's
  `REFUSAL_POINTER_BUSY` while its own pointer call is in flight, as with a click. Behind
  another session's hover it waits in the lane like any caller.
- **Focus takes.** A hover is a mutating verb, so the accepted RFC's take report covers it.
  Hover is not on that RFC's give-back table, so a take stays `left`.
- **The person at the machine.** A desktop agent's `global` hover is refused when the
  person's last pointer input is under a second old (`Hold.pointer_refusal` in
  `desktop_agent/hold.py`). That check runs once, before the move. The result says so when
  the read finds the real pointer no longer at the hover point.
- **Audit.** A `global` hover writes `gate.audit_pointer_move` with action `hover`. On macOS
  its posted events go through `hid_witness`, so the hold does not count them as the
  person's input. The hold reads the person's input only through
  `macos_ffi.seconds_since_input` (`hold._read_idle`), and `Hold._newest_person_input`
  counts a read that fails as input made now. So on Windows and Linux a desktop agent's
  `global` hover is refused, as its `global` click is today. That fails closed, and this RFC
  leaves it so.

## 9. Alternatives considered

- **A move-only `click_method`.** A move needs a dwell and returns more than a click does.
  It would also add a no-press value to the vocabulary `auto` resolves over.
- **Hover options on `computer_get_state`, or a move tool followed by `computer_get_state`.**
  The first turns the one read-only state tool into a `mutate` and `pointer` tool. The second
  costs a model round trip, and a short tooltip can close in between. Both still need the
  popup read.
- **Keeping popups in `list_apps`.** Dropping the macOS layer filter or the Windows popup
  filter for everyone would put popups back in the app list, which is the failure the
  spec's popup section records.
- **`computer_perform_action`, a help attribute, or keyboard focus.** These work when a
  control exposes its tooltip text or shows it on focus. Hover menus and previews are out of
  reach that way.

## 10. Putting the pointer back

A `global` hover leaves the real pointer over the target. A `restore` option was left out.
The spec says "Nothing gives disclosed state back", and the accepted RFC keeps every `global`
take where it was (its section 1). Putting the
pointer back would also close a hover menu before the agent's next call. A give-back can
come as its own RFC once the tool exists.

## 11. Proof

Empty until Phase 0 runs.
