---
title: Computer Use drives a macOS app on another Space
summary: "Answers [#51722](https://github.com/kirodotdev/KiroCrew/issues/51722). The pull request that sets this status builds it and asks a maintainer for acceptance: `computer_use/other_space_macos.py` finds windows on another Space (`macos_ffi.all_windows` with the private Space read in `macos_skylight.on_other_spaces`), `list_apps`, `resolve_app`, `window_bounds` and `snapshot_macos` use it, typing, `app_post` and `sky_click` work there, and `global` is refused. Not built: pressing File > New for an app that makes no window when it is launched in the background (§3.4). Deviations are in its §9."
status: partial
author: unstablebrainiac
created: 2026-12-10
last-audited: 2026-12-26
audited-at: b08be9936ce
doc-pr:
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Computer Use drives a macOS app on another Space

- Status: partial. The pull request that sets it builds everything but the menu-bar New
  window of §3.4, see [As built](#9-as-built); acceptance is asked for there. The RFC builds on
  [rfc-computer-use-background-operation.md](rfc-computer-use-background-operation.md)
  ([#49357](https://github.com/kirodotdev/KiroCrew/pull/49357), accepted 2026-12-08), which
  keeps Computer Use behind the user's app on the current Space and defers "a separate
  screen (a virtual display, `CreateDesktop` or a virtual desktop)" to its own RFC
  (its Alternatives considered, "A separate screen"). This is that
  RFC, for macOS Spaces only. Every claim about today's code was checked at `6cd6311a1b`
  (main, 2026-12-15).
- [#51685](https://github.com/kirodotdev/KiroCrew/pull/51685) (merged 2026-12-13) implements
  the background-operation RFC. It touched the files this one changes (`apps_macos.py`,
  `macos_ffi_window.py`, `launch_macos.py`), and the claims below are read with it applied.
- The behaviour below was measured on a real Mac (macOS 26.7.3), see [Proof](#7-proof).

## 1. Summary

Let Computer Use find, see and drive a window that sits on another macOS Space, so the agent
can work in an app the user parked on a second desktop or in its own full-screen Space while
the user keeps working on theirs. No Space switch, no activation, no pointer move, no second
display. The `computer_*` tools keep their names and arguments.

## 2. Problem

On a single-display Mac, the only place a user can put the agent's app out of their way is
another Space. Today that hides the app from Computer Use, although most of the driver
already reaches it.

Does main already do this? No. Checked at `6cd6311a1b`:

- **Finding the app.** `macos_ffi_window.window_list()` is the only pid and window resolver
  (its docstring in `src/kiro_crew/computer_use/macos_ffi_window.py`). It asks CoreGraphics
  for `kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements`, and a
  window on an inactive Space is not on screen. `apps_macos.list_apps()` reads only that list,
  through `point_guard_macos.on_screen_windows()`, which drops the agent cursor's overlay
  window; so does `resolve_app`, and the spec states the rule
  (`docs/system-specs/modules/computer-use.md`, "`pgrep` is the wrong way to resolve an app to
  a pid"). Measured: with TextEdit's only
  window on another Space, the on-screen list returned 0 entries and `list_apps()` did not
  list TextEdit.
- **`sky_click`.** Before clicking, `_window_is_current` re-checks that the window is in
  `window_list()` and owned by the pid (`macos_skylight._window_is_current`), and `sky_click`
  refuses otherwise with `_REFUSAL_STALE_WINDOW`. `apps_macos.window_bounds`, which the driver uses to convert the point, reads the
  same list. Measured through the raw FFI: an off-Space window is refused with "the
  sky_click target window is no longer on screen or no longer belongs to that application".
  Through the driver, `window_bounds` finds no such window first.
- **Launching.** `launch_macos.spawn_detached` runs `/usr/bin/open -g -a` (since #51685),
  which does not bring the app forward. `backend.await_launched_window` then
  polls the on-screen list (`computer-use.md`, "A launch is confirmed by finding the WINDOW"). Measured on TextEdit: `open -g` started
  the app and its CG windows existed, off screen, but `AXWindows` stayed empty for 18 s over
  two opens; one activated open exposed the window in 0.5 s. So a background launch can end
  with no window the agent can address.

Search on 2026-12-12 of open and merged PRs, issues and RFCs found no work on macOS Spaces.
[#44239](https://github.com/kirodotdev/KiroCrew/issues/44239) is the Windows counterpart for
the launch check (a cloaked window on another virtual desktop).

## 3. Decision

### 3.1 Listing and window lookup

- `window_list()` stays exactly as it is: on-screen windows only. A new
  `macos_ffi_window.window_list_all_spaces()` returns those windows plus the ones a second read
  with `kCGWindowListOptionAll | kCGWindowListExcludeDesktopElements`, layer 0, adds, and each
  of its `WindowInfo` entries carries `on_current_space: bool`. Only the readers named below
  call it.
- `point_guard_macos.point_verdict` (the confinement check for `click_method: global` clicks
  and drags, through `_verdict` and `_read_again`) and `point_guard_macos.window_above_target`
  (the own-window check for `app_post`) both read `point_guard_macos.on_screen_windows()`, and
  so does `list_apps` today. That shared helper stays on-screen only, and `point_verdict` keeps
  reading it. Fed an off-Space window, `point_verdict` would award a point over the user's own
  screen to an off-Space window of the target app at the same coordinates, and a `global`
  click would land on whatever the user has there. `list_apps` stops calling the helper and
  gets its own read: `window_list_all_spaces()` with the same overlay-window filter.
  `apps_macos.is_modal_dialog` also keeps `window_list()`: it explains a refused gesture on a
  modal dialog, and a dialog on another Space takes no gesture either.
- `window_above_target` gets a wider list of its own, and for an on-screen target nothing
  else in its walk changes. On today's list it finds no off-Space target, so `_own_windows_above` returns `None` and
  every `app_post` click or drag on such a window (`macos_driver` click and drag, through
  `point_refusals_macos.under_own_window`) would be refused with "the window this call
  targets is not in the on-screen window list". This widening keeps the trust boundary
  because `app_post` is confined by the pid, not by the point: the event goes to the pid
  `policy.check_app` authorized, and the walk already passes over every other application's
  window. The walk only decides which of that app's own windows would take the click, so a
  wider list cannot send input to another process.
- That list is not `window_list_all_spaces()`. Its layer-0, Space and `AXWindows` filters
  (below) are for listing, and they would drop the windows this walk exists to see: the app's
  own popups over the target (an address-bar dropdown, a popover). The walk counts those
  "whatever its layer" (the `window_above_target` docstring), and for an off-Space target they
  are off-Space too. So `window_above_target` reads `on_screen_windows()` and then every window
  of the target pid from the same `kCGWindowListOptionAll | kCGWindowListExcludeDesktopElements`
  read that is not already in it, with any layer, no Space test and no `AXWindows` test. A
  target found in `on_screen_windows()` is on-screen and keeps today's walk, which stops at the
  target. A target found only in the second read is off-Space, and a target in neither read
  still refuses as "not in the on-screen window list". For an off-Space target the
  walk does not rely on the order of that second read, which has not been measured for windows
  on an inactive Space: every other window of the pid in either read counts as above it,
  wherever it is listed. Any of them that contains the point, or has no readable bounds,
  refuses. That fails closed. The walk may refuse a click it could have allowed (§6), but an
  own window over the target never lets the click through.
- An added window counts as on another Space only when SkyLight
  `SLSCopySpacesForWindows(connection, mask 7, [window_id])` returns Space ids that do not
  include `SLSGetActiveSpace(connection)`. The all-windows list also holds windows that are
  on no Space the user can reach (measured: TextEdit's off-screen windows after `open -g`),
  and those are not added. If the SkyLight call is unavailable, no window is added and today's
  behaviour holds. Both are in the private SkyLight framework the driver already loads for
  `sky_click`; measured, the call returned the right id ([3446]) for a full-screen Space.
- The window must also be in the app's `AXWindows`, read by pid. A window the app does not
  expose to accessibility cannot be driven, so it is not listed.
- `list_apps` prints `(on another Space)` after such a window's title, and the snapshot
  header says the same, so the model knows the user cannot see it.
- `list_apps` picks an app's window from its current-Space windows first, and from its
  off-Space windows only when it has none: the sort key gains `on_current_space` after the
  modal key and before the sharing-indicator and untitled keys. Otherwise an app whose only current-Space window is untitled (the Notes dialog case in
  the `list_apps` docstring) would be represented by a titled window the user cannot see. The
  denylist step (`floors.representative_window`) reads every window, off-Space ones included,
  so a denied title on another Space now refuses the whole process. Today that window is not
  listed, so this is a new refusal: input is delivered per pid, and a denied window on another
  Space is reachable by the same input.
- Pid resolution stays window-list based; the `pgrep` ban
  (`computer-use.md`) holds.
- `window_bounds` uses the widened lookup, with the same pid check, because the `app_post`
  checks `point_refusals_macos.outside_target_window` and `window_moved` read the target's
  rectangle from it. `sky_click` on an off-Space window stays refused until a run shows the
  click lands (§7). Only its refusal text changes, to name `app_post` and the element route.
  To tell an off-Space window from a stale one, the driver refuses before `sky_click` runs
  when the widened lookup has the target with `on_current_space` false for the same pid. A
  stale window keeps `_REFUSAL_STALE_WINDOW`. So the implementation PR leaves
  `_window_is_current` on `window_list()`. Widening it buys
  nothing while `sky_click` is refused, and it moves to the PR that measures the click.

### 3.2 Capture

- Keep `CGWindowListCreateImage` (`macos_ffi_window.capture_window_jpeg`). Measured on an off-Space
  window: 1600x1003 images, and the byte count changed after the text edits (30876, then
  31312), which points to a live image. The pixels were not inspected; the PR's proof must
  read the image.
- `/usr/sbin/screencapture -l` failed on the same window (rc 1, "could not create image from
  window"), so it is not a fallback.
- A capture that comes back blank is refused with "this window is on another Space and macOS
  returned no live image", and the element tree is still returned.

### 3.3 Actions

Measured on an off-Space window, with no Space switch, no focus change and no pointer move:

- Element routes (`AXSetValue`) work unchanged.
- Text posted to the pid (`post_text`) works unchanged.
- An `app_post` click reaches the app but did not move the text caret, the same as on the
  current Space. That is today's behaviour, not something this RFC changes. The probe posted
  it through the raw FFI. Through the driver it passes the own-window check only once
  `window_above_target` reads the wider list (§3.1), and the PR's proof runs it through the
  driver.
- A Cmd shortcut (Cmd+A) did not act, the same as on the current Space. The existing Cmd
  shortcut caveat (`computer-use.md`, "The ctypes layer: four findings from running real
  code", enforced by `menu_bar_macos.background_chord_refusal`) applies, and its text gains
  "the app is on another Space".
- `click_method: global` is refused for an off-Space window: the real pointer can reach only
  the current Space, so the click would land on whatever the user has there.
- Nothing here switches Spaces or activates an app. If the target takes the foreground
  (which switches the user to its Space), #49357's take report says so.

### 3.4 Creating a window in the background

A background launch must not end with an app that has no window to address.

1. Launch with `open -g -a`, as today, and wait on the widened lookup (§3.1) plus `AXWindows`,
   not on the on-screen list.
2. If no window appears within 10 s, press the app's own File > New through its menu bar by
   `AXPress`. Whether this makes a window for a background app, and whether it leaves the app
   in the background, is not yet measured (§7).
3. If there is still none, report "the app made no window while in the background" and do not
   activate it. The result tells the model to ask the user to bring the app forward once.

Step 3 is a deliberate refusal. Activating, as the probe had to, switches the user to the
app's Space when it opens full screen (measured: Space 3446 became active for a moment).

## 4. Non-goals

- Creating, moving or removing Spaces, or moving windows between them. The user places the
  app; no private Space-management call (`SLSSpaceCreate`, `SLSMoveWindowsToManagedSpace`) is
  added.
- A virtual display or a headless screen for the agent.
- Windows virtual desktops and Linux workspaces (#44239 covers Windows launch).
- Any new `computer_*` tool, scope or setting.

## 5. Backward compatibility

- Today's on-screen windows keep their indexes, order and text. An app with any window on the
  current Space is represented by the same window as today (§3.1), so a model that picks an app
  by name gets the window it gets now. One exception tightens: a process with a denied title
  on another Space (for example a browser window showing the dashboard) now refuses (§3.1),
  where today it can be driven.
- An app that was "not found" can now be found. A model that read that refusal as "not
  visible" now reads `(on another Space)`.
- No config key, no stored data.

Readers of the new lookup: `apps_macos.list_apps`, `apps_macos.resolve_app`,
`apps_macos.window_bounds`, `backend.await_launched_window`, and the `snapshot_macos` header (new, for the
`(on another Space)` note; it reads bounds from accessibility today). Readers that stay on the
on-screen list: `point_guard_macos.on_screen_windows` and its reader
`point_guard_macos.point_verdict`, `macos_skylight._window_is_current` until `sky_click` is
measured off-Space (§3.1), and `apps_macos.is_modal_dialog`, which reads `window_list()`
directly. `snapshot_macos.app_windows` also stays on `window_list()`; it keeps the target
window itself, so a dialog an action opens on another Space is not named as opened, and the
reply reads as if nothing opened. `point_guard_macos.window_above_target` reads its own wider list
(§3.1): `on_screen_windows()` plus every window of the target pid from the all-windows read,
with no layer, Space or `AXWindows` filter.

## 6. Risks

- `SLSCopySpacesForWindows` and `sky_click` are private SkyLight calls and may change between
  macOS releases. Both degrade to today's behaviour when unavailable.
- A full-screen Space was measured; a Mission Control desktop Space was not. The PR's proof
  must add a desktop-Space run.
- Only TextEdit was measured. Electron and Catalyst apps may expose a partial tree, or none,
  for a window on an inactive Space.
- `point_verdict` must stay on the on-screen list. If `on_screen_windows` were widened instead
  of `list_apps` and `window_above_target` getting their own reads, `point_verdict` would fail
  open for `global` (§3.1). The implementation PR adds three tests: an off-Space window of the
  target app does not win `point_verdict` at a point it covers; `window_above_target` grants
  an off-Space target when no other window of the pid contains the point; and it refuses an
  off-Space target when any other window of the same pid contains the point: a current-Space
  window, or one from the all-windows read on any layer, listed before or after the target.
- For an off-Space target, `window_above_target` refuses wherever any other window of the app
  covers the point (§3.1). The all-windows read also returns windows on no Space (measured:
  TextEdit's off-screen windows after `open -g`), and many apps keep hidden helper windows.
  If one of those covers the target, every `app_post` click there is refused. That is the safe
  direction, but it could make off-Space `app_post` unusable for some apps. The PR's proof runs
  `app_post` through the driver (§3.3) and must show whether TextEdit is one of them.
- Capture uses only `CGWindowListCreateImage`, which Apple has deprecated in favour of
  ScreenCaptureKit. The driver binds it through ctypes, so a macOS release that removes it
  ends window capture on every Space, not only off-Space. ScreenCaptureKit (§8) is the
  replacement.
- An app that activates itself on input switches the user to the agent's Space. #49357's take
  report covers reporting it; this RFC does not prevent it.

## 7. Proof

A probe run on a real Mac (macOS 26.7.3, 2026-12-12) with the installed Kiro Crew
interpreter and the driver's own FFI. It opened a scratch TextEdit document, put its window on
a full-screen Space, returned to the user's app, and recorded the active Space, the window's
Space ids, the frontmost app, the pointer and the document text before and after each step.
The user's Space was 3239, the window's 3446, and every step ran with the user's Space
active, the user's app in front and the pointer unmoved.

| Step | Path | Off-Space result | Same-Space result (earlier run) |
|---|---|---|---|
| list | on-screen list / `list_apps` | not found | found |
| list | `kCGWindowListOptionAll` + `SLSCopySpacesForWindows` | found, Space [3446] | found |
| capture | `CGWindowListCreateImage` | 1600x1003 image | 1600x655 image |
| capture | `screencapture -l` | fails (rc 1) | 3440x1410 image |
| set value | `AXSetValue` | works | works |
| type | `post_text` to the pid | works | works |
| click + type | `app_post` | text lands, caret not moved | text lands, caret not moved |
| click + type | `sky_click` | refused: "no longer on screen" | works, caret moved |
| shortcut | Cmd+A posted to the pid | no select-all | no select-all |
| press | `AXPress` on a window button | not measured (none found) | not measured |

Setup caveat: `open -g` gave TextEdit no accessible window in 18 s. Only an activated open
did, and that window opened already full screen. So the setup took focus once, and the
off-Space steps above ran after focus was given back.

Still to measure, in the PR: `sky_click` landing on an off-Space window once the lookup is
widened, menu-bar `AXPress` File > New on a background app (§3.4), a Mission Control desktop
Space, one Electron app, and whether an off-Space `app_post` click through the driver is
refused by the app's own hidden windows (§6).

## 8. Alternatives considered

- **Switch to the target Space for each action and back.** Works with today's code, but every
  action flashes the user's screen and takes their keyboard focus. Rejected: it is the
  interference this RFC removes.
- **Keep the app on the current Space behind the user's app.** That is #49357. It needs room on
  one screen, and a full-screen user app leaves none.
- **A virtual display.** No public API on macOS, only private `CGVirtualDisplay` classes.
  Deferred, as #49357 deferred it.
- **Activate once after a background launch and give focus back.** This is what the probe did.
  It switches the user's Space when the app opens full screen. Rejected as a default (§3.4).
- **ScreenCaptureKit for capture.** Not needed while `CGWindowListCreateImage` returns an image
  for off-Space windows. It would need a helper binary, since main binds frameworks through
  ctypes.

## 9. As built

`other_space_macos.py` holds the lookup, and `computer-use.md` ("A window on another Space")
describes the behaviour. Measured again on macOS 26.7.4 with scratch documents in full
screen on their own Space, another app in front, and the driver's own code; the active Space,
the app in front and the pointer were compared after each step and never changed.

| Step | PowerPoint | Excel | TextEdit |
|---|---|---|---|
| listed by `AXWindows` | no | no | no |
| tree and live picture | works | works | works |
| `AXPress` or `AXSetValue` | works | not run | works |
| typing with the borrowed key window | works after a click | works | works |
| `app_post` | arrives, selects nothing | arrives, selects nothing | arrives, caret not moved |
| `sky_click` | works | works | works |

A Chromium page took text, `set_value` and `sky_click` there; its picture stood still and its tree
came seconds late. `AXPress` reached it when the page had been on the screen once with
Chromium's complete accessibility mode on, and never before that. The editor of VS Code took no text in the background, on
another desktop or on the current one. With two browser windows, one titled Kiro Crew and
focused on another desktop, text and keys for the other window went into that one only.

It differs from §3 in these points:

- **`AXWindows` is not required (§3.1).** PowerPoint, Excel, TextEdit, Chrome, Finder and System Settings
  leave it empty for a window elsewhere and answer `AXFocusedWindow` and `AXMainWindow`
  with it, so listing needs the Space read only, and a read asks those two as well. An app
  that hands out neither (Calendar did) is listed, and reading it is refused with that reason.
- **`sky_click` and the key-window borrow are allowed (§3.1, §7).** Both land and switch no
  Space, so `_window_is_current` accepts such a window. Without the borrow PowerPoint takes no
  text there.
- **`AXRaise` on a window activates its app and shows the window's Space (§3.3,
  [decision](../decisions/2026-12-31-an-app-that-is-already-open-comes-to-the-front-when-the-person-asks-to-open-it.md)).** That is for a
  person who asked to see it: the agent names the action, the result says that the user's keys go
  there now, and nothing else here switches a Space ("A macOS window comes to the front when the
  agent asks for it" in `computer-use.md`).
- **`window_above_target` skips the app's windows on no Space (§3.1).** They are drawn nowhere,
  and counting them would refuse every `app_post` click in an app that keeps hidden helpers.
- **A denied title there refuses its window and not the app (§3.1, §5).** The owner decided on
  2026-12-26 that the desktop an app is on must not matter, and many people keep a dashboard
  tab, a repository folder or a web page with that name open. Such a window is never listed,
  chosen or pictured, and `other_space_macos.has_keys` keeps keys out of it. On
  the screen the rule is as before.
- **The picture of a web page stands still there (§3.2).** Chromium counts the page as hidden.
  Its picture can show what the tree holds no more, so none is taken, and a read says that and
  that the tree is late.
- **The blank picture has no text of its own (§3.2).** No blank one was seen, and the shared
  capture note says that the tree is complete.
- **Hidden and minimized windows are found too (§3.1 left them out).** The owner decided on
  2026-12-26 that it must not matter where an app's window is. `computer-use.md` ("A hidden or
  minimized window") has what was measured and what is done.
- **File > New for an app that makes no window (§3.4, step 2) is not built.** The launch waits
  and reports that no window appeared, as before.
