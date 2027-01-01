---
title: Computer Use runs behind the user's app and shows where it acts (background launch, an in-call take report, one narrow give-back, Windows chord refusals, and an agent cursor beneath the user's app, on by default)
summary: "Computer Use opens and drives apps behind the app the person is using, says when an app took the front, and draws its cursor directly above the target window. Partly on main since [#51685](https://github.com/kirodotdev/KiroCrew/pull/51685)."
status: partial
author: bolichen97
created: 2026-12-07
last-audited: 2026-12-08
audited-at: 579c069257
doc-pr: 49357
implementation-prs: []
tracking-issues: [49337]
supersedes: []
superseded-by: []
---

# RFC: Computer Use runs behind the user's app and shows where it acts

**Status:** `accepted` 2026-12-08 by maintainer bolichen97 in
[the sign-off on #49357](https://github.com/kirodotdev/KiroCrew/pull/49357#issuecomment-7534515139),
as written. That comment restates the direction it answers: Computer Use should work like a
virtual mouse, and the apps it opens and drives should run behind the user's focused app. The
First Principles lane reads the base, so row K (the Windows chord refusals) and row O (the agent
cursor on by default) wait until this document is on main as `accepted`. Every other row below
makes the code keep a promise the docs already make, or adds a report or a guard. The rows ship
in three pull requests (Migration plan). The background pull request carries row K, so it waits
for this document to reach main or ships without row K, and it sets `partial`.
This document becomes `implemented` once row O is on main and each conditional row has landed or
dropped out with its evidence in the spec.

## Summary

On macOS and Windows today, Computer Use can take the user's front app, keyboard focus and view.
A macOS launch always brings the app forward. A Windows launch can. An app can bring itself
forward during a background action, and no result says so. The drawn cursor paints over the
user's app and looks like their own pointer. This RFC records the contract that closes those
gaps without anything running after a call returns:

1. **Launch without asking for activation.** macOS runs `open -g`. Windows passes
   `SW_SHOWNOACTIVATE`, if Edge keeps its page that way.
2. **Report every take a call sees, by positive identity.** A take means the app this call drove
   or launched came forward. The result gains one sentence, and the focus-take audit record gains
   a cause and an outcome. No other app is ever named.
3. **Give the user's app back once, inside the call, only where the call opened no menu or
   popup.** A closed table of actions, no new transient window, no user mouse or modifier input
   since the call began, and on Windows only past the foreground lock timeout.
4. **Keys.** Windows text goes into allowlisted classic edit controls as posted characters with
   an exact readback. The Windows focus route gains a foreground check. **A closed set of
   session-wide Windows chords refuses** (licensed here).
5. **The agent cursor** draws directly above the target window, so the user's app always covers
   it. It draws for every addressed action, on Windows too, and **turns on by default** once its
   proofs pass (licensed here).

The 11 `computer_*` tools do not change: no new tool, parameter or output field.

**Terms.** *Target*: the app or window a call drove or launched. *Front app*: the app the user's
keystrokes go to. *Take*: the target came forward during the call when it was not in front at the
start. *Disclosed state*: what a route takes on purpose and the result says, left where the action
put it (the spec's pointer and focus rule, below). *Give-back*: one attempt, inside the call, to
bring the prior front app back. *Settle*: `POST_ACTION_SETTLE_SECS` (0.15 s), the wait between an
action and its refresh walk. *Proof Mac*: a managed Mac (macOS 26.7.3, arm64). *Proof Windows
host*: a Windows cloud host (Windows Server 2025, build 26100), as a non-admin user in its
interactive console session.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `src/`, `docs/` or `test/`.

- **Launch takes the front app.** macOS `spawn_detached` (`computer_use/launch_macos.py`) runs
  `/usr/bin/open -a <bundle>` with no `-g`. Windows `spawn_detached`
  (`computer_use/launch_windows.py`) passes no `STARTUPINFO`, and its argv is exactly
  `[executable]` by design. A packaged app starts through a launcher that exits at once and hands
  off; MS Paint's window came 9.9 s later. A launch polls for its window every 0.25 s for up to
  30 s (`LAUNCH_POLL_INTERVAL_SECS`, `LAUNCH_WINDOW_TIMEOUT_SECS` in `computer_use/types.py`).
  Its result, `LAUNCH_RESULT`, is the same on every OS and says nothing about the foreground.
- **Apps bring themselves forward.** A launch flag cannot stop that. The open-source driver
  (trycua/cua, MIT, tag `cua-driver-rs-v0.73.3`, paths under `libs/cua-driver/rust/crates/`) records
  in its own source that Chrome, Electron, Safari and Calculator activate themselves when they
  finish launching, even when launched without activation (`platform-macos/src/focus_steal.rs`). It
  also records that XAML, WinUI, UWP and Chromium hosts call `SetForegroundWindow` on themselves
  during a UIA Invoke, Toggle, Select or Expand: the user's window fell below UWP Calculator in 91%
  of its samples, 7 of 8 Chromium actions took the foreground, and Notepad dropped 0 of 45
  (`platform-windows/src/uia/fg_bypass.rs`). Its prevention there writes the target's window state
  (`EnableWindow(FALSE)`) and, on macOS, runs watchers that outlive the call. Kiro Crew does
  neither.
- **Windows keys take focus by design.** `WindowsBackend._focus` (`computer_use/windows_driver.py`)
  calls UIA `SetFocus`, reads `HasKeyboardFocus` back, and then `SendInput` delivers. Nothing reads
  the foreground window. `win` stays the physical logo key on purpose, so `win+d` reaches Show
  Desktop (`MODIFIER_ALIASES` in `computer_use/keymap.py`, pinned by
  `test_win_still_names_the_PHYSICAL_logo_key` in `test/test_computer_use_keymap_cov80.py`).
- **"Who is in front" has no single answer.** On macOS the Cmd shortcut caveat reads the target's
  own `AXFrontmost` (`_background_shortcut_note`, `computer_use/macos_driver.py`), while
  `sky_click` reads the owner of the first layer-0 window (`_is_frontmost`,
  `computer_use/macos_skylight.py`). An open core fix, draft
  [#48866](https://github.com/kirodotdev/KiroCrew/pull/48866) today, makes `apps_macos.is_frontmost`
  the one probe: the app's own `AXFrontmost`, or `None` on any error. On the proof Mac, with a
  windowless helper app active, five reads disagreed: System Events and the first layer-0 owner
  named TextEdit, `lsappinfo` and NSWorkspace named the helper, and TextEdit's `AXFrontmost` was
  false. Nothing under `computer_use/` binds `GetForegroundWindow`, `GetLastInputInfo` or
  `CGEventSourceSecondsSinceLastEventType`. A hosted Windows app's `AppRef` carries the host's pid
  and the app's own root window (`window_id=info.root_hwnd`, `computer_use/apps_windows.py`), so a
  pid cannot tell two hosted apps apart.
- **The settle comes before the walk.** After a mutating action the dispatcher sleeps the settle
  and then walks the window again (`computer_use/tools.py`, right after `_perform`), so a result
  shows the state the action left.
- **The drawn cursor.** Cursor Motion runs on macOS only and is off by default
  (`cursor_motion_enabled` in `computer_use/overlay.py`; `ComputerUseConfig.cursor_motion` in
  `config/integration_sections.py`). It draws only before a `global` click or drag
  (`tools._perform`), pinned by `test_an_app_scoped_click_animates_NOTHING` and
  `test_an_accessibility_press_animates_NOTHING` (`test/test_mcp_computer_actions.py`). Its window
  sits at the status level (`NS_STATUS_WINDOW_LEVEL`, 25), shows the system arrow and orders
  front regardless (`computer_use/overlay_proc.py`). So it paints over the user's front app and
  looks like their pointer. A glide can last 2,000 ms (`MAX_MOVE_DURATION_MS`), and it is
  scheduled, never awaited. The spec's Cursor Motion section says both that the overlay "can
  decorate an `app_post` click" and that it runs only for `global`.
- **Point confinement** (`apps_macos.pid_owns_point`) takes the first window that contains the
  point, whatever its layer. A cursor window at the normal level would block a `global` click at
  its own position unless that one window is skipped.

### Problems

1. **The user loses their place.** A launch puts another app in front, and their next keystrokes
   go to it.
2. **Takes are silent.** An app that brings itself forward is never seen, so neither the model nor
   the user is told.
3. **Four shipped promises are false.** The computer-use skill says actions are delivered "without
   raising the window or moving the user's pointer" (`builtin_skills/computer-use/SKILL.md`). The
   MCP instructions say "the window is not raised" (`COMPUTER` in `mcp_instructions.py`). The guide
   says that on macOS "you can keep working" (`src/kiro_crew/docs/computer-use.md`). The spec says
   Windows element actions "move neither the pointer nor focus".
4. **A session-wide Windows chord reaches the whole desktop.** `win+d` hides every window and
   `alt+tab` switches the user's app, whatever window the model addressed.
5. **The cursor shows the wrong thing.** It covers the user's app, looks like their pointer, and
   draws nothing for the background routes that do most of the work.

## Goals

1. No default route asks the OS to bring a window forward, take keyboard focus or move the
   pointer. Only a model-named `global` and the Windows key focus route take them on purpose, and
   both are disclosed.
2. Every take a call sees, by the app it drove or launched, is reported to the model and in the
   audit trail. Any other app that comes forward is never named to the model or pushed behind.
3. A take is undone only inside the call, only after an action on the closed table that opened no
   menu or popup, and never against user input.
4. Nothing runs after a call returns: no watcher, lease, timer or poll.
5. The cursor shows where the agent acts, and the user's front app always covers it.
6. Nothing is stored, and each row can be reverted on its own.

## Non-goals

- **Any change to the 11 `computer_*` tools**, and no new `computer_use` scope, capability row or
  keystone key. The one on/off row stays `enabled` ANDed with `capabilities.computer_use`
  ([LTS RFC](rfc-crew-lts-edition.md#appendix-control-defaults)).
- **Preventing a take.** No watcher after the call, no Objective-C block observer or event tap in
  the gateway, and no private macOS key-focus call. *As built:* the last part no longer
  holds for the keyboard verbs. To type into a native macOS app that is not in front, they
  borrow that app's own key window for the length of the call through the private module of
  `sky_click` ("An app that is not in front is typed into through a borrowed key window" in
  [computer-use.md](../system-specs/modules/computer-use.md)). It prevents no take and
  undoes none: without it PowerPoint takes no text and Excel loses the first character.
- **Writing another process's window or thread state on Windows**: no `EnableWindow`,
  `WS_EX_NOACTIVATE` on its window, `SuspendThread`, `AttachThreadInput`, synthetic unlock key or
  foreground-lock change.
- **A hidden or minimized launch**, and **an agent-only screen** (a virtual display or a second
  desktop).
- **A blanket refusal** of every action not proven to stay in the background.
- **Linux.** It draws no cursor and gets no give-back in this programme. Its rule is noted below.
- **A new Python dependency.**

## Design

### 1. The rule

- **The default path.** These never ask for the user's foreground, keyboard focus or pointer:
  `auto`, `accessibility`, `app_post`, every element-addressed verb except the Windows keyboard
  verbs, scroll, `set_value`, `perform_action` and launch.
- **Disclosed takes.** Only two routes take them on purpose: a `global` click or drag the model
  named, and the Windows focus route for keys (section 5). Both stay disclosed state: left where
  the action put them, and said. *As built*
  ([decision](../decisions/2026-12-31-an-app-that-is-already-open-comes-to-the-front-when-the-person-asks-to-open-it.md)):
  there is a third one on macOS, `perform_action` with
  `AXRaise` on a window. It brings that window and its app to the front for a person who asked to
  see it, and no other action or launch does ("A macOS window comes to the front when the agent
  asks for it" in [computer-use.md](../system-specs/modules/computer-use.md)). The code does not
  check that the person asked: only the agent's instructions (the tool descriptions, the answer to
  a launch, the skill) say so. That it was done is in the result (`took_focus`) and in the audit
  log.
- **Self-activations.** An app may bring itself forward. That is a take. It is reported every time
  the call sees it (section 3) and given back only under section 4.

### 2. Launch without activation

- **macOS (row B).** `spawn_detached` runs `/usr/bin/open -g -a <bundle>`. Never `-j`: a hidden
  app drops out of the window list and its capture is blank. The held file-reference launch and
  the code-signature identity stay as the module's comments describe them.
- **Windows (row C, conditional).** `spawn_detached` passes a `subprocess.STARTUPINFO` with
  `STARTF_USESHOWWINDOW` and `SW_SHOWNOACTIVATE`, built lazily and on Windows only. The open-source
  driver records that Chromium treats a window born that way as occluded and suspends its
  renderer, which it fixes with launch arguments (`platform-windows/src/tools/launch_app.rs`). Our
  argv takes no arguments. So the condition: on the head, Edge keeps its page in the UIA walk and
  in the capture. If it does not, the flag is skipped for an executable whose directory holds
  `icudtl.dat`, which Chromium and Electron ship. If Edge still regresses, row C drops out. The spec
  then says three things: only the first `ShowWindow` is covered, a launcher that hands off is
  not, and the window still lands on top of the user's.
- **Result text.** `LAUNCH_RESULT` does not change. No result claims an app is "behind".

### 3. The in-call take report

One platform-free owner, a new `computer_use/focus_guard.py`, holds the rule, section 4's closed
table, and the cause and outcome words. It does no I/O. Each backend supplies a probe.

- **Identity is positive.**
  - macOS: the target pid reads `true` from `apps_macos.is_frontmost` after reading `false` before.
  - Windows: the `GA_ROOT` ancestor of the foreground window becomes the target's
    `AppRef.window_id`. Never a pid.
  - Any other app coming forward is not this call's take, and it is never named to the model.
- **When it reads.**
  - A mutating verb: once before the action, and once after the settle, before the refresh walk.
    No sleep is added.
  - A launch: when the window appears, then on each existing 0.25 s poll through
    `LAUNCH_ACTIVATION_SETTLE_SECS = 0.5`.
  - Read verbs are not guarded.
- **When it applies.** Only when the target was not in front at the start. A target already in
  front is the user's own state or a disclosed result.
- **Unknown.** A `None` from the macOS probe, a NULL foreground window or a failed read turns the
  guard off for that call. The result then claims nothing.
- **What it reports.** One sentence through the one phrase owner, the service layer, naming only
  the target. The focus-take audit record, which the background pull request adds beside
  `audit_pointer_move` (`computer_use/gate.py`), gains `cause` (`launch`, `action` or
  `user_input_seen`) and `outcome` (`left`, `put_back` or `not_put_back`).

### 4. One give-back, inside the call

Every condition must hold:

1. **The take is positive** (section 3).
2. **The verb and the addressed element's cached role are both on the closed table.**
   - On it: a press on a plain button, link or checkbox with no popup, menu or expand pattern; a
     radio or tab selection; a scroll; a slider or stepper value; a launch.
   - Never on it: keyboard verbs, text roles, right clicks, drags, `global`, and menu, popup, combo,
     disclosure or expand roles. Those takes stay `left`.
3. **No new transient window.** On macOS, no new window above layer 0 for the target pid. On
   Windows, no new `#32768` menu or owned popup for the target's thread.
4. **No user input since the call began.** macOS reads `CGEventSourceSecondsSinceLastEventType` on
   the HID system state for left, right and other mouse-down, and for flags changed. Windows reads
   `GetLastInputInfo`. A failed read counts as input, with cause `user_input_seen`.
5. **The prior front app is known, still running, and not the target.** On macOS, row F first
   measures which read to trust (its row in the migration plan). On Windows it is the root window
   read before the call.
6. **Windows only: the lock timeout has passed.** The session must have been idle for at least the
   timeout `SPI_GETFOREGROUNDLOCKTIMEOUT` reads. Below that nothing is tried, and the outcome is
   `not_put_back`. The timeout is read, never set.

Then:

- **Order.** After the settle, before the refresh walk, so the returned tree shows the state after
  the give-back.
- **Mechanism.** macOS sets `AXFrontmost` true on the prior app. If row F's measurement shows macOS
  ignores that from the gateway, it calls `SetFrontProcessWithOptions` with
  `kSetFrontProcessFrontWindowOnly`, bound as an optional symbol. Windows makes one plain
  `SetForegroundWindow` call on the prior root window.
- **Confirmation.** Up to 3 probe reads over 0.3 s. The sentence ends with "and was put back", or
  with "and could not be put back; the user's typing now goes to it". Never retried.
- `sky_click`'s release of its own synthetic focus keeps its own rule.

### 5. Keyboard and text

- **macOS routes do not change.** *As built:* they do for a native app that is not in front,
  see the note under Non-goals. The driver writes `AXFocused` on the element, then posts to the
  pid. A take that write causes is reported and left in place. The Cmd caveat does not change: it
  names the element routes and asking the user, never `global`. Background menu chords,
  untypable characters and secure input keep their own refusals and owners (row U adds the last).
- **Windows `set_value`** is preferred for a field whose whole value is meant, because it sends no
  keys. It may still bring WPF, XAML and Chromium windows forward, and section 3 reports that. It
  is never called focus-free.
- **Posted text (row T).** `type_text` posts `WM_CHAR` to the element's own window only when all
  hold: the window class is on an allowlist of classic edit classes measured on the proof Windows
  host; the control is not `ES_PASSWORD` and the element is not secure; the text has no control
  character; and a `SendMessageTimeout(WM_NULL, SMTO_ABORTIFHUNG, 250 ms)` barrier answers.
  `EM_GETSEL` and `WM_GETTEXT` are read before and after. The write is confirmed only when the
  after text equals the before text with the typed text at the selection; otherwise the result
  says it could not confirm. A post that UIPI blocks refuses and never falls back to `SendInput`.
  `press_key` keeps the focus route.
- **The focus route.** Chords, named keys and classes off the allowlist keep `SetFocus` and
  `SendInput`, disclosed. Row H (conditional) adds a precondition: after `SetFocus`, the foreground
  root must be the target's root window, re-read up to 3 times over 100 ms. Otherwise the call
  refuses and sends nothing.
- **Session-wide chords (row K, licensed here).** On Windows `press_key` refuses these before any
  input, and the refusal names the effect on the user's desktop. Other `win` chords keep the focus
  route, and parsing does not change, so `test_win_still_names_the_PHYSICAL_logo_key` still
  passes. The check compares the chord `keymap.parse_spec` returns, with canonical modifier and
  key names in any order, so an alias spelling such as `option+tab` or `cmd+esc` is the same chord
  as its row.

  | Chords | Effect on the user's desktop |
  |---|---|
  | `win+d`, `win+m`, `win+shift+m`, `win+comma`, `win+home` | hide or show every window |
  | `alt+tab`, `alt+shift+tab`, `alt+esc`, `alt+shift+esc`, `ctrl+alt+tab`, `win+tab`, `win+t`, `win+b`, `win+<digit>`, `win+ctrl+<digit>` | switch the user's front app |
  | `win+ctrl+left`, `win+ctrl+right`, `win+ctrl+d`, `win+ctrl+f4` | switch, add or close a virtual desktop |
  | `win+shift+<digit>`, `win+ctrl+shift+<digit>` | start a taskbar app |
  | `win` alone, `ctrl+esc`, `ctrl+shift+esc`, `win+e`, `win+r`, `win+s`, `win+x`, `win+i`, `win+a`, `win+n`, `win+v`, `win+g`, `win+h`, `win+k`, `win+p`, `win+u`, `win+c`, `win+shift+s`, `win+space`, `win+period`, `win+ctrl+enter`, `win+alt+d`, `win+alt+<digit>` | open a system surface over the user's app |
  | `win+l` | lock the session |

### 6. Click methods

- `auto` resolves as before (`policy.resolve_click_method`): `accessibility` with an element,
  `app_post` with a point. It never resolves to `sky_click` or `global`. *As built:* on macOS a single
  left click at a point presses the control there when the last state has it, as on Windows, and
  where nothing is to press there it goes on to `sky_click` by itself, since many apps ignore a
  posted click ([decision](../decisions/2026-12-31-the-default-click-may-use-sky-click-as-its-second-step.md),
  "The click methods" in the module spec). `global` is still used by name only.
- On Windows, `app_post` and `auto` with a point stay refused (`_REFUSE_AUTO_POINT`) until a
  separate point-to-control fix resolves them. Posted Windows clicks stay out of scope.
- Nothing retries onto `global` or onto a route that takes focus.

### 7. The agent cursor

- **Where it draws.** For every addressed mutation, at its aim: the given point, or the centre of
  the element's frame. One platform-free aim helper computes it. It never reads or moves the real
  pointer.
- **Stacking on macOS (row M).** The normal window level, ordered directly above the target's
  window number. Before every order and on every frame, the child checks that the number is still
  on screen, and hides if it is not. It never orders relative to an unknown number, which would
  lift it above every window of its level.
- **Stacking on Windows (row P).** A layered, transparent, no-activate tool window, placed with
  `SWP_NOACTIVATE` just above the target. Never topmost. It hides when the target is destroyed,
  minimized or cloaked, and never lifts to the top of the band.
- **Pace.** A pointer-free action snaps, or glides for at most 0.15 s. A newer command cancels an
  older glide. Only clicks pulse.
- **Look.** A tinted glyph, not the system arrow, so it cannot pass for the user's pointer.
- **Point checks.** The child reports its own window id when it starts. The Dock-aware point
  check that ships in the same pull request (`point_verdict`), `hwnd_owns_point` and both
  `list_apps` skip exactly that window, and only while the child's pid owns it and the gateway's handle
  shows the child alive. A skip keyed on the pid alone would outlive the child.
- **Unchanged.** Click-through, never key, sharing type none (so captures never show it), fire and
  forget, never on the success path, never a permit.
- **Default (row O, licensed here).** `cursor_motion` defaults to true. An explicit false stays
  false.
- Linux draws nothing in this programme.

### 8. What the spec's pointer and focus rule gains

The core fix named under Current state adds the spec subsection "Pointer and focus after an action
(every driver)": what a driver borrows goes back in the same call, disclosed state stays, and
nothing is given back after the call returns. Row D's spec edit writes the rule below down, and
each later row fills in the part it builds:

- **A third kind of state:** a take by the target, reported every time, and given back once under
  section 4, before the refresh walk, with its outcome always said.
- **Bounded reads inside the call** are allowed: the launch poll, the 0.5 s launch settle and the
  0.3 s confirmation. Nothing runs after the call returns.
- **Disclosed state changes twice.** Windows text into an allowlisted edit stops taking focus.
  And it gains one case: the target came forward by itself and was left there.
- **New floors:** a launch never asks for activation; the cursor never sits above the user's front
  app; the chord set refuses; a give-back needs positive identity.
- **Unchanged:** one phrase owner, one audit kind for focus takes, and no give-back of disclosed
  state.

## Migration plan

Each row is one part of a pull request, proved base then head at that pull request's head. It
updates the spec ([computer-use](../system-specs/modules/computer-use.md)) and the user guide
(`src/kiro_crew/docs/computer-use.md`) when it changes what they say. The rows ship in three pull
requests:

| Pull request | Rows |
|---|---|
| The background pull request | A to H, K, M, N, P and T |
| The macOS grants pull request, with the keyboard layout work | U |
| The defaults pull request, later | O |

If this RFC is not yet `accepted` on main when the rest of the background pull request is ready,
row K moves to the defaults pull request. A colour per session, once row S, is dropped (Deferred).

Real-machine proof runs base then head with the same command on the proof Mac and the proof Windows
host. Each gateway has its own scratch data home and its own port, never `--approval yolo`, and
every action goes through the isolated gateway's `/api/computer-use/invoke` route. A row that
adopts a technique the open-source driver uses, such as the cursor pinned above the target or the
input classes the give-back counts, adds a line to the root `NOTICE` file naming trycua/cua (MIT)
in its own words.
Mac runs launch apps and post keys, so each waits for the machine owner's OK and a 45 s idle gate
that aborts on any input. A separate observer process records what happened: NSWorkspace
activation notifications and `lsappinfo front` on macOS, `GetForegroundWindow` and
`GetGUIThreadInfo` every 10 ms on Windows, and the pointer position on both. It never reads the
target's accessibility focus.

| Row | Change | Platform | Needs | Exit, on the head |
|---|---|---|---|---|
| A | Docs say which actions can still bring a window forward, and that Cursor Motion draws only for `global` today | both | nothing | the edited sentences are the only difference in the MCP instructions, the launch tool text and the skill |
| B | `open -g` launch | macOS | nothing | Calculator and Chess are never in front; Safari's self-activation is recorded with its delay; each app's window appears, or the app is named in a `Reader:` line |
| C (cond) | `SW_SHOWNOACTIVATE` launch | Windows | nothing | on an idle desktop mspaint, charmap and Edge never take the foreground; Edge's walk shows page content and its capture is not blank |
| D | `computer_use/focus_guard.py` and the macOS take report | macOS | the core fix's frontmost probe, and the focus-take audit record | every observed take inside a call is named in that call's result, and nothing is named without one; the launch settle is re-measured |
| E | The Windows take report | Windows | D | the same, on 20 Invokes each on Edge's toolbar and charmap; the take rate per app class is recorded |
| F (cond) | The macOS give-back | macOS | D | condition first: one prior-front read agrees with NSWorkspace for a normal app, a windowless helper, Finder after a desktop click and a sandboxed open panel, and returns within 50 ms with the front app's main thread blocked; one give-back from the gateway brings TextEdit back; pid-posted events and AX writes leave the HID counters alone. Otherwise F drops out and its evidence goes in the spec. Exit: a given-back take ends before its call returns; a Shift tap during a call skips the give-back |
| G (cond) | The Windows give-back when idle | Windows | E | in idle mode one call brings Notepad back; in active mode nothing is tried and the taskbar never flashes; otherwise G drops out and its evidence goes in the spec |
| H (cond) | The foreground check before Windows keys | Windows | a measurement of `HasKeyboardFocus` against the foreground | base sends keys to a second Notepad while `HasKeyboardFocus` reads true; head refuses and the sentinel text is unchanged |
| K | The chord refusals | Windows | **this RFC `accepted` on main** | base `win+d` on charmap hides Notepad; head refuses and Notepad stays in front; macOS `cmd+a` results are identical |
| T | Posted text into classic edits | Windows | the core fix's frontmost probe, the Effect line and the Windows value readback | with charmap's box behind Notepad, the text arrives, the readback confirms it, and the observer sees no foreground or focus change |
| U (cond) | Refuse macOS keys while another app holds secure input | macOS | the one-shot keyboard layout child, in the same pull request | condition: base drops keys posted to a background TextEdit while a Safari password field is focused, and still reports them sent |
| M | The macOS cursor above the target | macOS | nothing | with TextEdit partly covering Calculator, the window list shows the overlay directly above Calculator and below TextEdit; a click that closes a Safari alert hides it; an AX hit test at the glyph names the target |
| N | The cursor for every addressed action | macOS | M | element clicks and typing move the overlay, it stays below TextEdit, and the pointer never moves; the two `animates_NOTHING` tests invert by name |
| P | The Windows cursor | Windows | N | the overlay ranks just above charmap and below Notepad; `WindowFromPoint` at the glyph returns charmap; closing charmap hides it; the foreground, focus and pointer are unchanged |
| O | The cursor on by default | both | **this RFC `accepted` on main**, M, N and P on main with their proofs, a release that shipped them with the cursor off, and the whole programme proof re-run | a fresh data home with no key shows a cursor on the first action; a home holding `false` shows none on base or head |

**The whole programme proof** gates F and G, runs at the background pull request's head, and runs
again before O. On macOS, TextEdit is in front holding an unsaved scratch sentence with a recorded
caret, and the pointer is parked at a recorded point. The plan launches Calculator, Chess and
Safari, presses keys in Calculator by element, sets and submits Safari's address field to a local
file page, presses and scrolls the page by element, and types into a field. It passes when every
observed take inside a call is named in that call's result, every given-back take ends before its
call returns, the sentence and caret are unchanged, the pointer stays within 1 px, and the overlay
is never above TextEdit. A typing phase, with its own OK and no idle gate, posts a keystroke every
2 s; every keystroke that landed outside TextEdit must fall inside a take that a result named. On
Windows, Notepad holds the sentinel in front, in an active mode that types into it every 2 s and an
idle mode that waits out the lock timeout. The plan launches mspaint, charmap and Edge, invokes 20
Edge toolbar buttons, types and sets charmap's box, scrolls its grid, presses `return` and presses
`win+d`. Every change after a call returned is recorded with its app and delay. Cleanup closes each
app without saving, deletes the scratch homes and files, and brings the prior front app back.

**Undo.** Nothing is stored. The background pull request reverts as a whole, and one row reverts
through a new pull request that applies the reverse of that row's change. Reverting B or C brings
back activating launches. Reverting F or G keeps the report and removes the give-back. Reverting
O flips the default back, and an explicit setting stays. Widening the give-back table or adding
late handling needs an amendment with its measurement.

## Backward compatibility

- **Until K and O,** no capability the docs promise is removed and no default changes. Results
  gain a sentence only when a take is seen, a launch can take up to 0.5 s longer after its window
  appears, and H's refusal replaces keys that went to a window the model did not address.
- **Readers each row names**, found at `579c069257`:
  - `computer_use/launch_macos.py:spawn_detached` (B): a launch followed by a Cmd shortcut now
    meets a background app, and the unchanged caveat says macOS may ignore it. An app that opens
    its first window only when activated reports no window, and B's proof names any such app.
  - `computer_use/launch_windows.py:spawn_detached` (C): on an idle desktop a launched classic app
    no longer takes the foreground; its window still lands on top; launchers that hand off are
    unchanged.
  - `computer_use/tools.py:_perform` (D, E): a result gains one sentence when the target came
    forward during the call.
  - The same seam (F, G): a take on a table action is put back before the refresh walk, so a flow
    that leaned on that accident meets a background app.
  - `computer_use/windows_driver.py:_focus` (H): a keystroke whose window did not become the
    foreground refuses; before, it went to whatever window was in front.
  - `computer_use/policy.py`, the chord set (K): the closed set refuses on Windows; other `win`
    chords are unchanged.
  - `computer_use/windows_driver.py:type_text` (T): on allowlisted classic edits the focus note
    goes, and a write that does not read back says it could not confirm.
  - `computer_use/overlay_proc.py` (M): with Cursor Motion on, the glide shows only above the
    target, never above the user's front app.
  - `tools._perform`, the overlay seam (N): the cursor draws for every addressed action, and the
    two `animates_NOTHING` tests invert.
  - `ComputerUseConfig.cursor_motion` (O): users who never set it start seeing the cursor; an
    explicit false stays. O first checks whether any writer persisted the old default.
- **Remote Computer Use.** The draft [rfc-remote-computer-use](rfc-remote-computer-use.md) sends a
  `show_pointer_motion` verb where `tools._perform` draws today. N calls that seam for more actions.
  This RFC decides nothing for a remote executor.

## Security considerations

- **Positive identity bounds every effect.** The report names only the target, and the give-back
  acts only for a take by the target. So an alert, a prompt or a login panel that another app
  brings forward is never named to the model and never pushed behind.
- **No write to another process's window or thread state on Windows.** One plain
  `SetForegroundWindow` on the window that was in front before the call, and only once the session
  has been idle past the lock timeout. A process without UIAccess cannot win the foreground back
  while the lock holds, so the call is not even tried while someone is present.
- **No new crash class in the gateway.** The reads are public calls with no callbacks and no run
  loop. The cursor stays in its own AppKit child on macOS, and the Windows one is a new child
  process too. A fault in either costs the decoration.
- **The cursor is never a permit.** Its point-check skip is bound to one window id, the child's
  pid and a live child handle, so a stale or forged window cannot pass a `global` click through
  confinement.
- **Fail closed.** An unknown read turns the guard off and the result claims nothing. A failed
  input read counts as input, so nothing is given back.
- **The chord set is a floor.** It refuses before any input is sent and cannot be turned off by a
  setting.

### Recorded residuals

Each row writes the ones it leaves into the spec's pointer and focus subsection. None is declared
safe.

- A take stays visible until the give-back lands, at least through the 0.15 s settle.
- Takes on keyboard verbs, text roles and transient roles are reported and left in place.
- macOS may ignore a give-back from the gateway; F drops out if it does.
- With a person present, Windows takes are reported, not undone.
- Activations after a call returns are neither seen nor reported.
- A launched Windows window still covers the user's view, and a launcher that hands off gets no
  show flag.
- Background Chromium-class windows on macOS may throttle. That is unmeasured.
- On the proof Mac, a launch followed by a Cmd shortcut has no route until `global` clicks pass the
  Dock's backing window.

## Alternatives considered

- **Do nothing.** Every macOS launch takes the front app, self-activations stay unseen, four
  promises stay false, and the cursor keeps covering the user's app. Rejected.
- **Launch flags only.** Two small changes that fix the commonest take, but self-activations stay
  unseen and unreported. Taken as rows B and C, not as the whole answer.
- **The open-source driver's watchers as they are.** They catch activations up to about 8 s late,
  but they run after the call returns and need an Objective-C block observer, an event tap and
  private key-focus calls in the gateway. Their 1 s arbiter can undo a switch the user started on a
  slow app. Rejected. *As built:* the watchers, the observer and the tap stay rejected. The
  keyboard verbs do make private key-focus calls, inside the call only and to the target
  process only; they are given back before it returns, and only while the window server says
  that the user has not brought the app forward.
- **Cross-process shields on Windows** (`EnableWindow`, `WS_EX_NOACTIVATE`, `SuspendThread`). The
  only measured preventer on XAML and Chromium, but a gateway crash or a modal pumped inside an
  Invoke leaves the target disabled, unable to activate, or frozen with unsaved work. Rejected.
- **Strict background**, refusing anything not proven background. The tools have no opt-in
  parameter, so Windows would lose most keyboard work. Rejected.
- **A hidden or minimized launch.** Both window lists drop such windows and the capture is blank;
  unhiding later is an activation. Rejected.
- **A separate screen** (a virtual display, `CreateDesktop` or a virtual desktop). Private classes,
  a new tool to place windows, and work the user can neither see nor reach. Deferred to its own
  RFC on a maintainer request.
- **A give-back on the next call.** No watcher, but it keeps state across calls and undoes an
  activation seconds later, pushing an alert behind for no reason. Rejected.
- **A late watcher in the cursor child.** It keeps the crash class out of the gateway, but it acts
  after the call returns and makes a decoration change the user's focus. Deferred.
- **Refusing background element actions on XAML and Chromium hosts.** No take by construction, but
  Edge, Electron apps, Settings and packaged apps lose element actions. Rejected.

## Deferred

This RFC licenses none of these. Each waits for its trigger and an amendment.

- **A watcher for late activations**, in a dedicated child, never the cursor child, or a report on
  the next call. Trigger: D's or E's table shows a late activation in an app class the model
  drives often.
- **An agent-only screen:** its own RFC, on a maintainer request.
- **A Windows give-back while a person is present:** not planned, because it needs UIAccess.
- **A colour per session.** Each active session would take the lowest free index of 9 colours,
  with only the index crossing the pipe. It is dropped from this plan and needs an amendment to
  come back.
- **Linux.** A native X11 driver that focuses with `SetInputFocus` keeps that as disclosed state.
  When the rule reaches Linux, the probe is `GetInputFocus` before and after, plus
  `_NET_ACTIVE_WINDOW` where the window manager publishes it, through the same owner. No Linux
  give-back is planned.

## Open questions

Acceptance settles each proposed answer unless the maintainer says otherwise. A row waits for the
questions that block it.

1. **The chord set** (blocks K). Proposed: the closed table in section 5, no more and no less.
2. **The cursor default** (blocks O). Proposed: true once M, N and P are on main with their proofs
   and the whole programme proof passes again; an explicit false stays false; the defaults pull
   request adds a `docs/decisions/` entry citing the maintainer's restatement and this RFC.
3. **The give-back table** (blocks F and G). Proposed: the closed table in section 4. Widening it
   needs an amendment and its measurement.
4. **The launch settle** (blocks D). Proposed: `LAUNCH_ACTIVATION_SETTLE_SECS = 0.5`, re-measured
   in D.
5. **The Windows show flag and Chromium** (blocks C). Proposed: the `icudtl.dat` skip if Edge
   regresses, and C drops out with its evidence if Edge still regresses with it.
