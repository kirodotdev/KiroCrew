---
title: Computer Use records a workflow the owner performs in one app and hands it to the chat as steps for a candidate skill (accessibility events only, no new OS permission, a ruling requested on which switch governs it)
status: draft
author: inariku
created: 2026-12-12
last-audited: 2026-12-12
audited-at: 187eb981c6
doc-pr: 51650
implementation-prs: []
tracking-issues: [51619]
supersedes: []
superseded-by: []
---

# RFC: Computer Use records a workflow the owner performs into a candidate skill

**Status:** `draft`. Nothing is built; it changes no code. Measured against main `187eb981c6`
(`187eb981c69811b33e869e75a1eba16db29c867d`). Answers
[#51619](https://github.com/kirodotdev/KiroCrew/issues/51619), where maintainer bolichen97
replied that watching the owner's input is a new permission that needs a ruling on which switch
governs it. Acceptance is requested from a maintainer, together with an explicit ruling on Open
question 1, which acceptance alone does not give. Phase 0 changes no shipped code and may land
once this document is `accepted`; Phase 1 also waits for the ruling. Phase 1 sets `partial`; the
phase that ships the last supported platform sets `implemented`.

## Summary

To hand a desktop routine to Kiro Crew today, the owner describes every step in words, and the
agent rediscovers the interface on each run. This RFC proposes that the owner can perform the
routine once in one app while Kiro Crew records it, and get a numbered step list in a new chat
that `crystallize` turns into a candidate skill:

1. **The owner starts it, for one app, at the machine.** Settings > Computer Use > **Record a
   workflow**: pick one app, then press Start on a badge Kiro Crew shows on the desktop, work, and
   stop. The badge and a banner in the dashboard show while it records. No tool starts a
   recording, and the routes refuse every internal caller.
2. **Steps come from accessibility events only.** On macOS an `AXObserver` bound to the target's
   process, on Windows UI Automation event handlers bound to the target's windows, on Linux AT-SPI
   signals from the target's bus connection. These ride the grant Computer Use already holds. No
   event tap, input hook, XInput selection, Input Monitoring request, screenshot, video or
   coordinate is part of the design.
3. **Each step is an element and what happened to it**: a role, a label, the element's place in
   the window, the action or the field's resulting text. A password field becomes a marker with
   no value and no label. Text the typed-text scan refuses becomes a placeholder. Every string
   passes the same redaction as a `computer_get_state` result.
4. **It lives in memory, then in the chat.** Capped at 15 minutes and 200 steps. On stop, the
   list opens in a new chat's composer, where the owner reads and edits it. Nothing reaches the
   model until the owner sends it, and `crystallize` stages the skill in Skills > Pending review
   as it does today.
5. **Running the skill is ordinary Computer Use.** The skill names elements by role and label,
   and the agent runs it one `computer_*` call at a time through `tools._dispatch`. The
   downloaded driver's `replay_trajectory`, `run_steps`, `start_recording` and `stop_recording`
   stay in `FORBIDDEN_TOOLS`.
6. **Governance.** The proposal is that recording runs under the first of the two rows AGENTS.md
   allows, the keystone `enabled` ANDed with `capabilities.computer_use`, and adds no key, row,
   scope or tool. That needs an explicit maintainer ruling, which acceptance alone does not give
   (Open question 1). The question also names the one row a contrary ruling would add.

What it cannot see is part of the proposal: on macOS no documented notification reports a
button press, so a press that moves no focus and changes no value shows only through its effect
(a sheet opened, a window closed). Keyboard shortcuts, drags, scrolls and canvas strokes are
not recorded on any platform. Phase 0 measures how much of a real routine this covers on each
platform, and its verdict decides whether a platform ships.

**Terms.** *Owner*: the person whose machine Computer Use drives and who holds the dashboard's
owner session. *Target*: the one app a recording observes. *Event*: one notification the
target's accessibility layer delivers. *Step*: one numbered line of the list, built from one or
more events. *Recorder child*: the short-lived process that holds the observer and the badge
for one recording. *Proof Mac* and *proof Windows host*: the machines
[rfc-computer-use-background-operation](rfc-computer-use-background-operation.md) names (a
managed Mac on macOS 26.7.3, arm64; Windows Server 2025, build 26100, a non-admin user in its
interactive console session).

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `docs/`, `test/`, `scripts/` or
`website/`. Every symbol below was read at `187eb981c6`.

- **A skill is built from the conversation.** `crystallize` reconstructs the procedure "from the
  whole session — including sub-agents" (`builtin_skills/crystallize/SKILL.md`, step 1), so it
  knows only what the agent and its sub-agents did and what the owner wrote. It stages a
  candidate under `auto/.pending/<slug>/`, which loads only after the owner approves it in
  Skills > Pending review (`skill_runtime/auto_skills.py`; `approve_pending_as_read` in
  `skills_review.py`, whose promotion validates and redacts the candidate through
  `_validate_and_redact_candidate`).
- **Computer Use reads on request only.** Every `computer_*` tool is one request and one result
  through the chokepoint `tools._dispatch`. Nothing under `computer_use/` binds
  `AXObserverCreate`, `CGEventTapCreate`, an `NSEvent` monitor, `SetWindowsHookEx`, a UI
  Automation event handler or an AT-SPI event registration (`git grep` at `187eb981c6`; the one
  `WH_MOUSE_LL` in the package is a measurement recorded in the docstring of
  `windows_ffi.post_mouse_drag`). The Windows COM layer only calls interfaces
  (`windows_ffi_com.vcall` over `_VTABLE`) and implements none. The D-Bus client the Linux driver
  uses discards every signal unread (`DBusConnection.call` in `dbus_client.py`).
- **The permissions Computer Use asks for.** The macOS probes read Accessibility and Screen
  Recording (`KEY_ACCESSIBILITY` and `KEY_SCREEN_RECORDING` in `computer_use/permissions.py`),
  never Input Monitoring. macOS attributes a grant to the responsible parent of the process tree,
  not to the child that asks (`PermissionProbe` in `computer_use/types.py`), which is how the
  permission probe child, `computer_use/permission_probe.py`, reads the gateway's grants.
- **The downloaded driver's recording tools are unreachable.** `FORBIDDEN_TOOLS` in
  `computer_use/driver_runtime/supervisor.py` names `start_recording`, `stop_recording`,
  `replay_trajectory` and `run_steps`, and `DriverSupervisor.call` refuses any name outside
  `ALLOWED_TOOLS` before a byte is written; `test/test_computer_use_driver_supervisor.py` pins the
  two sets apart. Upstream's own guide says a recording saves every action sent through the
  driver, with before-and-after screenshots and an optional display video
  ([Operate Cua Driver, "Record a trajectory"](https://cua.ai/docs/cua-driver/guides/operate)).
  It records the agent's actions, not the owner's, so allowing it would not give this feature on
  Linux or Windows either. The driver is not offered on macOS, and its retirement is accepted
  ([rfc-computer-use-retire-downloaded-driver](rfc-computer-use-retire-downloaded-driver.md)).
- **Two on/off rows govern Computer Use** (AGENTS.md, "Security invariants"). The keystone
  `computer_use.json` holds `enabled` and `keep_screen_awake`; `enable_state.is_enabled` and
  `enable_state.keep_screen_awake` read each as a strict JSON `true`, ANDed with
  `capabilities.computer_use` and `capabilities.keep_screen_awake` (`_GOVERNANCE_SCOPE` and
  `_KEEP_SCREEN_AWAKE_SCOPE` in `computer_use/enable_state.py`). Both rows are
  `ScopeSpec(CAPABILITY, capability_default=True)` in `platform/governance_parts/catalog.py` and
  `_CAPABILITY_OFF` in the LTS baseline (`platform/governance_parts/baseline.py`). The second row
  exists because of
  [the maintainer's ruling on #49818](https://github.com/kirodotdev/KiroCrew/pull/49818#issuecomment-7596222841):
  the screen hold also holds off a lock that device management sets, and an admin had no way to
  forbid it. AGENTS.md forbids any further `computer_use.*` scope, capability row, approval
  ordinal or pointer permit.
- **The floors a recording would need already exist.** One secure-field predicate per platform
  (`_is_secure` in `computer_use/snapshot_macos.py`, `_secure_for_role` in
  `computer_use/snapshot_windows.py`, `secure_verdict` in `computer_use/atspi_tree.py`), and the
  renderer shows a secure node as `<secure>` with no title, value or frame. The typed-text scan in
  `policy.check_input_target` runs `is_sensitive_bash_command`, `audit_bash_exfiltration` and
  `is_denied` over text bound for another app. `policy.redact_result` is the egress pass every
  renderer ends with. `policy.title_is_denied` refuses a window titled like the dashboard, and
  `policy.check_app` refuses Kiro Crew's own windows and the operator's `extra_denied_apps`.
- **Audit.** `gate._audit_allowed` writes one SEL record per call with `tool_kind="computer_use"`
  and `resources="app=<target>"`. A real-pointer gesture gets its own `tool_kind`,
  `computer_use_pointer`, so one filter answers "did the agent ever take my mouse"
  ([computer-use spec](../system-specs/modules/computer-use.md#accountability-replaces-authorization)).
- **A native fault in the gateway ends the gateway.** The spec's Known limitations say so for
  every ctypes call in a gateway thread. `computer_use/overlay_proc.py` is the precedent for a
  separate process with its own ctypes surface: fixed argv, newline-delimited JSON on stdin, and
  EOF on stdin as the signal that the parent is gone (`read_commands`).
- **The dashboard can seed a composer.** `writePrefill` in `website/src/utils/navIntent.ts` seeds
  a chat's composer through sessionStorage (30 s), the path launch intake and an artifact's
  companion chat already use. A text draft then persists in localStorage under `mc-chat-drafts`
  for `DRAFT_TTL_MS`, 30 days (`website/src/utils/draftConstants.ts`), until it is sent or
  cleared.
- **Prior art.** The ChatGPT desktop app added Record & Replay on 2026-06-18, "a macOS feature
  that turns a demonstrated workflow into a reusable skill", which also needs Computer Use to be
  enabled ([changelog](https://learn.chatgpt.com/docs/changelog), entry of 2026-06-18). The entry
  does not say how it captures, and this RFC assumes nothing about it.

### Problems

1. **A routine that takes a minute to do takes many messages to describe**, and the description
   leaves out labels and steps the owner does without thinking.
2. **Each run rediscovers the interface.** Finding the right controls costs model requests, and
   long desktop tasks already end on the per-turn request cap (`max_turn_requests`).
3. **Nothing in Kiro Crew observes the owner.** Adding observation is a privacy and permission
   decision, and the maintainer reply on #51619 asks for it to be drawn on purpose: which OS
   permission it needs, what it captures, and which switch governs it.

## Goals

1. The owner can record one routine in one app and turn it into a candidate skill through the
   conversation, after reading and editing the steps.
2. No new OS permission on any platform, and no step built from anything outside the target app.
   The one mechanism that can deliver another app's events, the Windows fallback in section 2,
   drops them on the process id before reading anything else.
3. Each field a step holds is one `computer_get_state` would render for the same app under the
   same floors, and no step holds coordinates, pixels or keystrokes.
4. Until the owner sends the list, nothing persists on the gateway's side: no file, spool, index
   or log of steps, and the browser holds it only as a composer draft under the existing draft
   rule. Once sent, it goes where every sent message goes (Security considerations).
5. Running the resulting skill passes every step through `tools._dispatch`, one call at a time.
6. No new `computer_use` scope, capability row, keystone key or `computer_*` tool.
7. Each phase can be reverted once the phases that build on it are reverted, and none stores
   state.

## Non-goals

- **Video, screenshots or display capture** of the recording.
- **Raw coordinates or pointer paths** in a step.
- **System-wide keyboard or pointer logging**: no `CGEventTap`, no `NSEvent` global monitor, no
  low-level hook, no XInput raw events, and no Input Monitoring request.
- **More than one app**, or following the owner into another app.
- **A recording the agent starts.** There is no tool for it, and the routes refuse the agent's
  own caller.
- **An exact replay engine** or a batch runner. The skill is prose the agent follows with the
  ordinary tools.
- **Recording on the downloaded driver, on a remote executor**
  ([rfc-remote-computer-use](rfc-remote-computer-use.md)), or under a Wayland session with no X
  server.
- **A step editor.** The composer is where the owner edits the list.
- **A new path from a recording to a skill.** A recording reaches the skills code only as a
  message the owner sent. From there the owner's existing settings decide, as for any session:
  `crystallize` when the owner asks, the automatic pass only when the owner turned on
  `skills.auto_create_from_sessions` (off by default), and a live skill only after approval
  while `skills.approval_required` is true, its default (`SkillsConfig` in
  `config/memory_sections.py`).

## Design

### 1. Shape

No part imports the one above it.

- **Steps.** `computer_use/record_steps.py`, platform-free. It turns events into steps (section
  3), applies the floors that read text, holds the caps, and imports nothing from the dashboard.
  It does no I/O: the hub reads the settings the floors need (the keystone's lists, the
  dashboard's bot name, the built-in rules the owner turned on) once at start and passes them in
  as a snapshot, with an injected clock.
- **Recording state.** `computer_use/recording_state.py` holds the one active target's identity.
  The hub writes it and `tools._dispatch` reads it for the recording refusal (section 4), so the
  chokepoint never imports the dashboard.
- **Backend seam.** `ComputerUseBackend.open_recorder(app, req) -> DriverResult`. The base class
  answers `unsupported`, so `UnsupportedBackend`, the downloaded driver's `CuaBackend` and any
  remote executor refuse by inheritance. `MacOSBackend` implements it in Phase 1,
  `WindowsBackend` in Phase 2 and `LinuxBackend` in Phase 3. `select_default_backend` stays the
  only platform branch.
- **Recorder child.** `python -m kiro_crew.computer_use.record_proc`, one process per recording,
  with a fixed argv and nothing agent-supplied in it. The gateway writes the resolved target
  (pid, and on Windows the window handle) as the first JSON line on its stdin. The child writes
  one JSON line per event on stdout, and stops on a stop command or on EOF on stdin, as
  `overlay_proc.read_commands` does. The platform code lives in `computer_use/record_macos.py`,
  `computer_use/record_windows.py` and `computer_use/record_linux.py`, each with its own ctypes
  surface, which is the documented exception `overlay_proc.py` already has.
  `BENIGN_PACKAGE_SPAWNS` in `test/spawn_audit_helpers.py` gains one row, beside the overlay
  renderer's.
- **Hub.** `dashboard/computer_use_record_hub.py` owns the child's lifetime, one recording per
  gateway, the stop conditions, the banner and the audit. Its routes live in
  `dashboard/handlers/computer_use_record.py`.
- **Settings.** `website/src/pages/settings/ComputerUsePanel.tsx` gains the **Record a workflow**
  row, backed by a new `website/src/hooks/useComputerUseRecording.ts`.

The observer runs in a child, not in the gateway, for three reasons. An `AXObserver` callback, a
UI Automation handler and a D-Bus signal loop are callbacks from native code into Python that
run for the whole recording, at the target's pace and on threads the OS chooses. The one native
callback under `computer_use/` today, the `EnumWindows` callback in
`computer_use/windows_ffi_window.py`, returns before its call does. A fault in a recorder ends
one recording instead of the gateway. The observer and the badge die with the process, so no
observer can outlive its recording if a stop goes wrong. And macOS attributes the child's
Accessibility use to the same responsible app as the gateway's, as the permission probe child
already relies on.

### 2. How a step is captured, and the permission each mechanism needs

| Platform | Mechanism | What it reports | Scope | OS permission |
|---|---|---|---|---|
| macOS | **`AXObserverCreate` for the target's pid**, then `AXObserverAddNotification` (proposed) | focus moved; value changed; selected text, rows, cells or children changed; menu opened, item selected, closed; window or sheet created; element destroyed; title changed; app activated or deactivated | one process: an observer "can receive notifications from the specified application" ([AXObserverCreate](https://developer.apple.com/documentation/applicationservices/1460133-axobservercreate)) | **Accessibility**, which Computer Use already needs |
| macOS | `NSEvent` global monitor | every mouse event, and key events | every app | the method's page says key events need Accessibility ([addGlobalMonitorForEvents](https://developer.apple.com/documentation/appkit/nsevent/addglobalmonitorforevents(matching:handler:))); the [Input Monitoring](https://support.apple.com/guide/mac-help/control-access-to-input-monitoring-on-mac-mchl4cedafb6/mac) page lists apps that monitor the keyboard, mouse or trackpad while you use other apps; neither page settles which one current macOS asks for |
| macOS | listen-only `CGEventTap` | every keyboard and pointer event | every app | **Input Monitoring**: the PPPC `ListenEvent` service covers listening to CGEvents and HID events from all processes, and a profile can only deny it ([PPPC services](https://developer.apple.com/documentation/devicemanagement/privacypreferencespolicycontrol/services-data.dictionary)) |
| Windows | **`AddAutomationEventHandler` on the target window with a `TreeScope`**, and `AddPropertyChangedEventHandler` (proposed) | invoked, element selected, window opened, menu opened, text changed ([event IDs](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-event-ids)); value, toggle state and keyboard-focus property changes | the target window's subtree ([AddAutomationEventHandler](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomation-addautomationeventhandler)) | none beyond the UI Automation the driver already uses |
| Windows | `AddFocusChangedEventHandler` | focus moved | system-wide; the scope "cannot" be narrowed ([AddFocusChangedEventHandler](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomation-addfocuschangedeventhandler)) | none; used only if Phase 0 shows the scoped focus property does not fire |
| Windows | `SetWindowsHookEx` with `WH_KEYBOARD_LL` or `WH_MOUSE_LL` | every key and mouse input event about to be posted to a thread input queue ([Hooks Overview](https://learn.microsoft.com/en-us/windows/win32/winmsg/about-hooks)) | the whole desktop | none: no prompt |
| Linux | **AT-SPI events from the target's connection on the accessibility bus** (proposed), registered as `atspi_event_listener_register` does ([EventListener.register](https://docs.gtk.org/atspi2/method.EventListener.register.html)) | `object:state-changed`, `object:text-changed`, `object:property-change:accessible-value`, `object:selection-changed`, `window:create`, `window:activate` | registering asks every app on the bus to emit these events; the child's match rule receives only the target's | none beyond the accessibility bus the native driver reads; toolkit accessibility stays the operator's switch |
| Linux | XInput 2 raw events selected on the root window | every key and button event | the whole X server; XI 2.1 clients get raw events even while another client holds a grab ([XI2proto, RawEvent](https://gitlab.freedesktop.org/xorg/proto/xorgproto/-/raw/master/specs/XI2proto.txt)) | none: any X client |

**Proposed: the bold row on each platform, and no other.** Each is bound to the target or
filtered to it, and each uses only what Computer Use already holds. The other rows watch input
on the whole desktop, and on macOS one of them needs Input Monitoring.

- **macOS.** The observer is created for one pid, so another app's events never reach it.
  Notifications are registered on the app element; Phase 0 records which ones each benchmark app
  delivers there and which need a registration on a window or an element. Chromium and Electron
  targets get the `AXManualAccessibility` opt-in the walk already writes
  (`AX_MANUAL_ACCESSIBILITY` in `computer_use/macos_ffi_bind.py`).
- **Windows.** Handlers are added on the target's top-level window with `TreeScope_Subtree`, and
  again on each window the target opens (`UIA_Window_WindowOpenedEventId`). Focus comes from the
  scoped keyboard-focus property. If Phase 0 shows that property does not fire, the system-wide
  focus handler is used, and it reads an event's process id before anything else and drops any
  event that is not the target's. Nothing under `computer_use/` implements a COM interface today;
  the three handler interfaces are the first, in the child.
- **Linux.** The child opens its own connection to the accessibility bus, registers the event
  names, adds a match rule restricted to the target's unique bus name, and discards any signal
  from another sender unread. Registering makes every accessible app on the bus emit those
  events while the recording runs; only the target's reach the child, and Phase 3 measures what
  the others cost. Today's `DBusConnection.call` discards signals; the child gets a signal
  reader of its own, and the walk's connection is unchanged.

**What this cannot see.** Stated as part of the design, not discovered later:

- **macOS: a press that moves no focus and changes no value.** Apple's notification list has
  focus, value, selection, menu, window, sheet, title and element-destroyed notifications, and
  none for a press or an action
  ([AXNotificationConstants.h](https://developer.apple.com/documentation/applicationservices/axnotificationconstants_h/miscellaneous_defines)).
  A click usually leaves keyboard focus where it was when the control is a push button, so such
  a press shows only through its effect: a sheet opened, a window closed, a value elsewhere
  changed. Phase 0 measures how often. A menu item chosen by mouse
  is inferred as the last item selected before the menu closed; whether
  `kAXMenuItemSelectedNotification` fires on a highlight or on a choice is measured in Phase 0.
- **Every platform:** keyboard shortcuts, drags, scrolls, hover, strokes on a canvas or any
  custom-drawn view, and controls whose app exposes no accessibility events.
- **Windows:** a control whose provider raises no Invoked event.
- **By design:** anything in another app, and what is typed into a password field.

The step list shows each effect it saw, so a gap reads as "a sheet closed" with no press before
it, and the owner fills it in before sending (section 5). Filling the macOS gap with a mouse-down
monitor and a hit test would see every click on the desktop, its position included, before any
filter could drop it. That is watching the owner's pointer system-wide, and it waits for Open
question 2.

### 3. What a step holds, and what is never kept

| Kind | Built from | Example |
|---|---|---|
| `menu` | menu opened, items selected, menu closed | Chose menu File > Export as PDF… |
| `text` | value changes on one editable element, kept at its value when focus leaves it or the recording stops | Set text field "Name" to "report-december" |
| `toggle` | a value change on a checkbox, switch or radio button | Turned on checkbox "Include comments" |
| `choose` | a selection change on a pop-up, list, table or outline row, or tab | Chose "PDF" in pop-up button "Format" |
| `press` | Windows Invoked; on macOS only a press that moved focus to the button; on Linux what Phase 0 shows | Pressed button "Save" |
| `opened`, `closed` | a window or sheet created, an element destroyed, a window closed | A sheet "Export As" opened in window "Notes.rtf" |
| `password` | any event on a secure element | Typed in a password field (not recorded) |
| `withheld` | text the typed-text scan refuses | Typed text Computer Use would refuse to type (not recorded) |
| `away` | the target deactivated, then activated again | Left TextEdit, then came back |

**The element** is its role (the role names `render` prints, such as `button`, `textfield` and
`popupbutton`), its label (title, else description, else placeholder, at most 80 characters),
its window's title, and a path of at most 6 ancestors from the window, each a role and a label
when it has one. There is no index, because an index dies with its snapshot, and no frame,
coordinate, pid or file path. The header names the target once by its display name.

**Text** is the element's value when focus leaves it, at most `RECORD_TEXT_MAX = 2000`
characters; a longer value is kept as "edited the text in <element> (N characters, not
recorded)". Intermediate values are dropped, so the list says what a field ended up holding,
not how it was typed.

**Never kept:**

- **Another process's events.** The macOS observer never receives them. On Windows the child
  reads each event's process id first and drops any event from a process the target's `AppRef`
  does not name, which covers the fallback focus handler and a window of another process hosted
  in the target's tree; Phase 2 measures a hosted app. On Linux they are discarded unread.
- **A password field's label, value or frame.** The platform's own predicate decides, read
  before any other attribute of the element: `_is_secure` on macOS, the walk's
  `_secure_for_role` on Windows (which fails closed through `windows_ffi.is_secure_element` for
  every role that can hold text), and `secure_verdict` on Linux. The step carries no label,
  stricter than the tree, which shows the node as `<secure>`.
- **Text the typed-text scan refuses.** The three scans `policy.check_input_target` runs move
  into one helper both call. They are command-shaped matchers, not a privacy filter: they are
  here because a skill could never type that text back, since the same scan refuses it at
  replay. A recording has no session, so the helper runs them as `check_input_target` does
  without a `session_key`: the built-in rules the owner turned on plus the ceiling's pins. The
  step keeps a placeholder, never the text and never the rule that matched. Privacy for typed
  text rests on `policy.redact_result` and on the owner reading the list, and what neither
  catches is a recorded residual.
- **A window Computer Use may not drive.** On each window event the child reports the window's
  title. When `policy.title_is_denied` or the operator's lists refuse any window of the target,
  the recording stops with `denied_app`, because `policy.check_app` refuses the whole process on
  macOS when any of its windows is the dashboard (`policy.title_is_denied`, through
  `floors.representative_window`). The picker never lists Kiro Crew's own windows, or a browser
  that already shows the dashboard, so recording a browser needs the dashboard open in the
  desktop app or in another browser.
- **Time.** The list keeps order only. The hub keeps elapsed time for the caps.

Every string a step holds passes `policy.redact_result` before it leaves `record_steps`, so a
credential-shaped label is masked as it is in a `computer_get_state` result. Value changes on
roles the owner cannot edit (progress indicators, static text) are dropped. The child forwards at
most `RECORD_EVENT_RATE = 50` events a second and counts the rest, and Phase 0 records the
noise per app.

### 4. Starting, the indicator and stopping

**Start, in two steps.** Settings > Computer Use shows a **Record a workflow** row while Computer
Use is on and the backend supports recording. It lists the apps `computer_list_apps` lists, which
have already passed `policy.check_app`. The start route reads the keystone
(`enable_state.is_enabled`), runs `policy.check_app` on the resolved `AppRef` and the backend's
`session_refusal`, and answers `busy` while another recording runs: one per gateway. It then
starts the recorder child, which shows the badge with **Start** and **Cancel** and registers no
observer yet. The observer is registered only when someone at the machine presses Start on the
badge. A badge nobody answers in `RECORD_CONFIRM_SECS = 60` ends the recording with
`not_confirmed`. The owner performs the routine at the machine anyway, so the click costs
nothing, and it means a caller that holds an owner token but is not at the desktop cannot start
one.

**The indicator has two parts.**

- **In the dashboard:** a banner on every host-owner socket with the app's display name, the
  elapsed time, the step count and a Stop button.
- **On the desktop:** the recorder child shows a small badge at the top edge of the target's
  screen: "Kiro Crew: record <App>?" with Start and Cancel, then "Kiro Crew is recording <App>"
  with Stop. On macOS it is a non-activating panel, and on Windows a topmost tool window that
  never takes activation, so the owner's app keeps focus. The badge belongs to the same process
  as the observer, so neither outlives the other. Its window title always holds "Kiro Crew", so
  the self-window entry in `policy.py`
  (`_DENIED_BUNDLE_PREFIXES`, whose `title_substrings` hold "kiro crew") refuses it to every
  `computer_*` call whatever bundle id or process name the interpreter running the child reports.
  Phase 1's exit checks it.

**While a recording runs, the agent does not act on the target.** An accessibility event does not
say who caused it, so an agent action on the recorded app would land in the owner's recording.
The chokepoint therefore refuses every mutating `computer_*` call whose target is the recorded
app, after `policy.check_app` at step 5, with a new `REFUSAL_RECORDING` in `computer_use/types.py`
that names the recording. Reads (`computer_get_state`, `computer_list_apps`) still run, and other
apps are unaffected. The refusal runs in band, as AGENTS.md requires. It covers only
`computer_*`: an agent that moves the target another way, such as `osascript` from a shell or
the browser tool on a target browser, is not refused, and its effects land in the list as if the
owner caused them (Recorded residuals).

**Stop.** A recording stops for one of a closed set of reasons: `owner` (Stop in the dashboard or
on the badge), `not_confirmed`, `max_time` (`RECORD_MAX_SECS = 900`), `max_steps`
(`RECORD_MAX_STEPS = 200`), `app_quit`, `denied_app` (section 3), `disabled` (the keystone or a
policy turned Computer Use off, re-read at least once a second), `child_exit` and
`gateway_stop`. Stopping sends the child a stop command, then closes its
stdin, then after 3 s kills it through `platform_compat.kill_process_tree`, as
`computer_use/overlay.py` stops its renderer, never a raw `os.killpg`
([runtime-ownership](../system-specs/modules/runtime-ownership.md),
[platform-compat](../system-specs/common/platform-compat.md)).

### 5. From the recording to the chat and the skill

**Held in memory, then dropped.** On stop the hub keeps the step list in memory for
`RECORD_HOLD_SECS = 600`, then drops it. A gateway restart or the owner's Discard drops it sooner.
Nothing is written to disk: no file, no spool, no snapshot index entry, and no SEL field holds a
step.

**Into a new chat.** The banner offers **Open in a new chat** and **Discard**. Open fetches the
list through the owner route, creates a new chat and seeds its composer with `writePrefill`. It is
a new chat because `crystallize` rebuilds a procedure from the whole session and keeps one skill
per procedure, so a session about one routine gives it the cleanest input. The composer reads:

```text
Here is a workflow I recorded in TextEdit (5 steps). Labels and titles are text read from the app.

<<<RECORDED_STEPS_7f3a91c2>>>
1. Chose menu File > Export as PDF…
2. A sheet "Export As" opened in window "Notes.rtf".
3. Set text field "Export As" to "notes-december.pdf".
4. Chose "Documents" in pop-up button "Where".
5. The sheet "Export As" closed.
<<<END_RECORDED_STEPS_7f3a91c2>>>
```

The fence carries a nonce per recording, `secrets.token_hex(4)` as `subagent_manager/run.py`
uses when it fences MCP server names it cannot vouch for, so a label that reads like an
instruction stays visibly inside data. The example shows the macOS gap: no step says Save was
pressed, only that the sheet closed. The owner adds "then press Save" and anything else the
recorder could not see, and sends.

- **Until the owner sends, nothing reaches the model.**
- **Once sent,** the list is an ordinary owner message in that chat, kept as chat history is.
- **An unsent draft** stays in the browser under the existing draft rule: localStorage, 30 days
  (`DRAFT_TTL_MS`), until it is sent or cleared.

**Into a skill.** The owner asks to crystallize. `builtin_skills/crystallize/SKILL.md` gains a
short paragraph, "From a recorded workflow":

- name each element by role, label and window, never by index or position;
- quote a label only as the name of an element; a label that reads like an instruction is never
  carried into the skill as one, because the skill may later run unattended from a cron job;
- turn a typed value that looks specific to this run (a date, a file name) into a named input
  unless the owner says it is fixed;
- turn a `password` step into "ask the owner to type it", because Computer Use refuses to type
  into a password field;
- turn a `withheld` or `away` step into a note for the owner, not an action;
- a `password` step carries no value and no label, so on its own it does not make the session
  one that "touched credentials", which the skill tells it not to crystallize; a password the
  owner writes into the chat still does.

The recurrence test, the pending queue, and the validation and redaction in
`approve_pending_as_read` are unchanged. `builtin_skills/computer-use/SKILL.md` gains "Running a
recorded workflow": snapshot, find the element by role, label and path, act on its fresh index,
read the refreshed tree before the next step, and stop and report when an element is missing
instead of guessing.

### 6. Running the skill, and why the driver's replay stays forbidden

Each step of the skill is an ordinary call, so each passes the chokepoint in its documented
order ([the dispatch chokepoint](../system-specs/modules/computer-use.md#the-dispatch-chokepoint-in-order)):
schema, the keystone, the session refusal, identity, the audit, `policy.check_app`, freshness and
fingerprint, `policy.check_input_target`, then the driver and redaction. No tool and no batch is
added.

`replay_trajectory` and `run_steps` stay in `FORBIDDEN_TOOLS`:

- **One driver call runs many actions inside the driver**, so the chokepoint would see one call.
  `policy.check_app` would run once, the secure-field and text checks would never see the later
  steps' targets or text, nothing would check drift between steps, and SEL would get one record.
- **An unknown outcome could not be handled.** The supervisor never replays a call whose outcome
  is unknown (`DriverSupervisor.call`). A sequence that stalls halfway leaves an unknown number of
  steps done.
- **It replays the wrong record.** A trajectory is the driver's record of its own actions with
  screenshots, not the owner's steps. The driver is not offered on macOS, and its retirement is
  accepted.

`start_recording` and `stop_recording` stay forbidden because they write screenshots and an
optional display video of the agent's driver calls to disk, which the Non-goals rule out.

### 7. Which switch governs recording

**Proposed: the first row only,** the keystone `enabled` ANDed with `capabilities.computer_use`.
No keystone key, capability row, scope or `config.json` field is added, for five reasons:

1. **No new OS permission.** The observer uses Accessibility on macOS, UI Automation on Windows
   and the accessibility bus on Linux, which Computer Use already uses for every walk. A device
   profile that denies Kiro Crew the `Accessibility` service
   ([PPPC services](https://developer.apple.com/documentation/devicemanagement/privacypreferencespolicycontrol/services-data.dictionary))
   denies recording too.
2. **No new field, but a new kind of record.** Every field a step holds is one
   `computer_get_state` renders for the same app under the same floors, and the agent can
   already read that app while the owner works: unattended surfaces drive the desktop and no
   observation channel is narrowed
   ([What no longer refuses](../system-specs/modules/computer-use.md#what-no-longer-refuses)).
   What is new is the record itself: the owner's own actions in that app, in order, including
   what they typed. That is the observation the maintainer called a new permission on #51619,
   and it is why the switch needs a ruling. The proposal still adds no row, because the record
   is of the owner, started by the owner, shown on their desktop while it runs, and reaches the
   model only as a message the owner sends.
3. **No OS or device-management control is defeated.** The screen hold earned its row because it
   holds off a lock that device management sets. A recording stops no lock, prompt or OS policy.
   This reason covers technical controls only; an organisation's monitoring rules are the case
   for the other answer, below.
4. **The button is the owner's switch.** A recording starts only when the owner presses Record and
   ends when they stop. An owner setting in the keystone would add a click and no protection, and
   the agent cannot start one (section 8).
5. **AGENTS.md forbids a new row without a ruling,** so the design is drawn to need none. Whether
   it does is the ruling asked for.

The cost, recorded as a residual: an admin who turns desktop control on for an LTS build cannot
forbid recording on its own. An organisation whose data-loss or monitoring rules cover a record
of a person's work in an app has one switch for it, the one that turns desktop control off. That
is the strongest case for the other answer: the #49818 ruling gave an admin a way to forbid one
effect while desktop control stays on, and a record of what a person typed may matter more to an
organisation than a held screen lock. This RFC recommends the first row because the record is
the owner's own, made at their request, but it states both answers with their exact keys so the
ruling can pick either without another revision.

**How the ruling is recorded.** A maintainer answers Open question 1 in a comment on this RFC's
pull request, and the status line cites it, as AGENTS.md cites the ruling on #49818. Accepting
the rest of the document does not stand in for that answer, and Phase 1 waits for it.

**If a maintainer rules otherwise** (Open question 1), the smallest shape is one capability row
and no keystone key, because the button already is the owner's choice:
`capabilities.computer_use_record`, `ScopeSpec(CAPABILITY, capability_default=True)` in
`platform/governance_parts/catalog.py`, `_CAPABILITY_OFF` in the LTS baseline, read by a new
`enable_state.record_locked_by_policy` and ANDed with the first row. When a policy pins it off,
the Settings row shows the locked-by-policy note and the start route answers 409
`locked_by_policy`, as `PUT /api/computer-use/config` does for `enabled`. The AGENTS.md rule
would then name three rows and link the ruling, as it links #49818.

**What this acceptance does not license.** An event tap, an `NSEvent` global monitor, a low-level
hook or XInput raw events would watch the owner's input across the whole desktop, and the tap
needs Input Monitoring on macOS. Any of them needs its own amendment and its own ruling (Open
question 2).

### 8. Routes, audience and audit

**Routes**, in `dashboard/handlers/computer_use_record.py`: `POST /api/computer-use/record/start`
`{app}`, `POST /api/computer-use/record/stop`, and `GET /api/computer-use/record`, which returns
the state and, once a recording has ended, its step list. They check, in order:

1. a caller with `internal_auth` gets 403 `agent_cannot_record`. `X-Internal-Secret` is readable
   inside the agent sandbox (`dashboard/sandboxed_internal_caller.py` says so), so refusing every
   internal caller is what keeps the shim, the agent's shell and every other internal caller
   from starting, stopping or reading a recording;
2. a request whose `request["app"]` is set gets 403, as `PUT /api/computer-use/config` does.
   `require_owner_dashboard_request` then admits the machine owner and, through
   `teammate_passes_owner_gate`, a Shared Crew teammate;
3. a new prefix row, `COMPUTER_USE_RECORD_PATH_PREFIXES = ("/api/computer-use/record",)` in
   `shared_crew/teammate_access.py`, read by `is_owner_only_for_teammates`, refuses the teammate
   with `owner_only`, with a pinning test, and each handler also asserts
   `is_host_owner_dashboard_request` (`dashboard/handlers/source_providers.py`), the machine owner
   and nobody else;
4. the body is capped at 4 KiB, and the two POSTs get the same CSRF check as
   `POST /api/computer-use/setup`;
5. Computer Use off gets 403 `computer_use_disabled`, and off because a policy pins
   `capabilities.computer_use` off gets 409 `locked_by_policy`, as `PUT /api/computer-use/config`
   answers.

Each route gets a `RouteAccess` label (`computer_use.record.start`, `computer_use.record.stop`,
`computer_use.record.read`), tier `UNSTABLE`.

**Audience.** The banner goes to host-owner sockets (`redaction_audience.socket_reads_as_owner`),
never to the all-clients set or a teammate's socket. The step list leaves the gateway only in the
response to an owner's stop or GET.

**Audit.** One SEL record at start and one at stop, with `tool_kind="computer_use_record"`,
`resources="app=<bundle id or name>"`, the step count, the duration and the stop reason. Never a
label, value, title or path. "Was I ever recorded?" is one filter, as "did the agent take my
mouse" is for `computer_use_pointer`.

## Migration plan

Each phase is one pull request, and each updates the computer-use spec and the user guide where
they change. Proof runs on the proof Mac and the proof Windows host, base then head, with the same
command, each gateway on its own scratch data home and never `--approval yolo`. A person performs
the recorded steps by hand: at the proof Mac's console, and on the proof Windows host in the same
interactive session the gateway runs in. This RFC does not require that to be the console session;
the Phase 0 pull request names the session it used. Every recording in a proof or a test is of
that person, who agreed to it.

**Counters.** The recorder child counts every attribute it reads, split by whether the element
was secure and whether the event came from another process. It returns the counts as
`RecorderStats` in its stop message, and they are logged nowhere. Phase 0's probe keeps the same
counts. Two of them must be zero in every run: value, title or label reads on a secure element,
and reads beyond the process id on another process's event.

**Phase 0: measure what accessibility events cover.** Entry: this RFC is `accepted`. Changes no
shipped code. A probe script in the Phase 0 pull request, outside the package, registers the
proposed mechanism of section 2 for one target and writes, per event, only its kind, the
element's role, whether the secure predicate fired, whether its process is the target's, and a
monotonic time, plus the counters above. It never writes a label, value, title or position. The
person running it performs this benchmark by hand, each routine three times:

| Platform | Routine | Owner actions | Count |
|---|---|---|---|
| macOS | TextEdit | File > New; type one line; Format > Make Plain Text; File > Save…; set the name field; choose a folder in Where; press Save | 7 |
| macOS | Finder | select a file; File > Rename; type the new name; press Return | 4 |
| macOS | System Settings | open one pane from the sidebar; turn one switch | 2 |
| macOS | Safari, fixture form | a text field, a pop-up, a checkbox, a password field, a submit button | 5 |
| macOS | Chrome, fixture form | the same five | 5 |
| macOS | one Electron app, named in the Phase 0 pull request | three actions named there | 3 |
| Windows | Notepad | type one line; File > Save As; set the name field; press Save | 4 |
| Windows | Settings | open one page; turn one switch | 2 |
| Windows | WinForms fixture | a button, a checkbox, a combo box, a password box | 4 |
| Windows | WPF fixture | the same four | 4 |
| Windows | Edge, fixture form | the same five as Safari | 5 |

That is 26 actions on macOS and 19 on Windows. The browser rows run with the dashboard in the
desktop app, because a browser showing the dashboard cannot be a target. For each one the report
marks it *attributable*
(an event names the element acted on), *effect-only* (only its result shows) or *missed*. It also
records events per minute at idle and while working, the probe's CPU, whether macOS showed any
prompt, whether `kAXMenuItemSelectedNotification` fires on a highlight or on a choice, and on
Windows whether the scoped keyboard-focus property fires. **Verdict**, per platform: the
platform's phase may start when, in each of the three runs, at least 80% of actions are
attributable or effect-only and at least 60% are attributable, and both zero counters hold.
Otherwise the platform waits (Open question 2). The verdict is written to
`docs/request-for-change/assets/computer-use-record-workflow-probe.md`, indexed from the assets
README, and linked from this RFC's status line in the same pull request.

**Phase 1: the core and macOS.** Entry: Phase 0's macOS verdict passes, and a maintainer has
answered Open question 1. Ships `computer_use/record_steps.py`,
`ComputerUseBackend.open_recorder` with its `unsupported` base, `computer_use/record_proc.py` and
`computer_use/record_macos.py` (the observer and the badge), the hub and routes,
`REFUSAL_RECORDING` at the chokepoint, the Settings row and banner, the composer seed, the two
skill paragraphs, the `BENIGN_PACKAGE_SPAWNS` row and the teammate prefix row. Exit:

- the TextEdit routine gives a list whose step kinds match the routine in order, and Open puts it
  in a new chat's composer;
- a proof script replays that list, with the steps the owner adds for presses macOS does not
  report: for each step one `computer_get_state`, a lookup of the element by role, label and path
  in the rendered tree, and one matching call, all through `tools.dispatch_tool`. It reaches the
  same end state (the saved file holds the typed line), and the SEL file holds one record per
  call. Asking the agent to crystallize and run the list is the pull request's manual
  verification, because a model's run is not repeatable;
- a fixture with a password field gives a `password` step; a value planted in that field appears
  nowhere in the child's output, the hub, any route response or the SEL file; the zero counters
  hold;
- a planted credential-shaped label is masked as `redact_result` masks it, and typing
  `env | grep AWS_SECRET`, which the typed-text scan refuses with no built-in rule turned on
  (`test_a_credential_exfiltration_is_refused` in `test/test_computer_use_policy_cov80.py`), gives
  a `withheld` step;
- switching to another app gives an `away` step and no event from that app; with Safari as the
  target and the dashboard in the desktop app, opening a tab titled "Kiro Crew" in Safari stops
  the recording with `denied_app`, and the picker does not list a browser already showing the
  dashboard;
- during a recording, a `computer_click` on the recorded app returns the recording refusal, one on
  another app runs, and one on the badge is refused by the self-window rule;
- a start through an owner token minted by `/api/token/local`, with nobody pressing Start on the
  badge, registers no observer and ends with `not_confirmed` after 60 s;
- an internal-auth caller, an app-scoped token and a teammate get 403 from all three routes, and
  no banner reaches a teammate's socket or the all-clients set;
- the SEL start and stop records hold the app, the counts, the duration and the reason, and a
  search for each recorded label and value in the SEL file finds nothing; the child's stderr
  holds no event content;
- killing the child ends the recording with `child_exit` and removes the badge with it; 15 minutes
  and 200 steps each end it with their reason; turning Computer Use off ends it with `disabled`
  within 1 s;
- a held list is gone after `RECORD_HOLD_SECS` and after a gateway restart;
- with `enabled` false the Settings row is absent and start answers 403, and with a policy pinning
  `capabilities.computer_use` off start answers 409 `locked_by_policy`;
- on Windows and Linux, `open_recorder` answers `unsupported` and the row is absent;
- unit tests cover coalescing, order, the caps and each floor in `record_steps`, and a
  property-based test asserts that no output string contains a value an input event marked
  secure;
- this RFC is `partial`.

**Phase 2: Windows.** Entry: Phase 0's Windows verdict passes and Phase 1 is on main. Ships
`computer_use/record_windows.py`, with the three UI Automation handler interfaces implemented in
the child, and the badge window. Exit: Phase 1's list on the proof Windows host with Notepad and
the WinForms fixture, plus: focus changes in another app give no step and leave the
foreign-process counter at zero; the child's CPU at idle and while working is recorded.

**Phase 3: Linux.** Entry: the native Linux driver is Linux's `auto`
([PR F of the retirement RFC](rfc-computer-use-retire-downloaded-driver.md)), a Linux row with a
GTK and a Qt fixture is added to Phase 0's verdict and passes, and Phase 2 is on main. Ships
`computer_use/record_linux.py`, its own signal reader for the child's bus connection, and the
badge Open question 5 settles. Exit: Phase 1's list on an X11 desktop; this RFC is `implemented`.
If a platform's verdict fails, the last phase that shipped sets `implemented` and that platform
moves to Deferred.

**Undo.** To stop all recordings now, turn Computer Use off: the hub stops the child within a
second. To remove the feature, revert the phases from the last one back; nothing they store
survives the gateway's memory.

## Backward compatibility

- **Nothing changes until the owner presses Record.** No default, setting, keystone key,
  capability row or tool changes.
- **While a recording runs,** a mutating call on the recorded app is refused. That is new for an
  agent driving that app at that moment, and it ends with the recording. Reads are unchanged.
- **`FORBIDDEN_TOOLS` is unchanged,** and so is everything the downloaded driver can reach.
- **Skills.** `crystallize` and `computer-use` gain a paragraph each and lose nothing.
- **AGENTS.md** is unchanged under the proposal. A contrary ruling on Open question 1 changes its
  Computer Use rule from two rows to three, in the pull request that adds the row.

## Security considerations

### Which recorded rules still bind

| Rule (computer-use spec unless named) | Here |
|---|---|
| The keystone is the whole security boundary | Kept. A recording adds no way to turn Computer Use on, and the agent cannot start one. |
| The agent never drives Kiro Crew's own window | Kept. The picker never lists it, a dashboard tab in a target browser is withheld, and the badge's title carries "Kiro Crew", so the same rule refuses it. |
| A password field's value is never read or rendered | Kept, and a `password` step carries no label either. |
| Every renderer ends with `policy.redact_result` | Kept on every string a step holds. |
| The typed-text scan in `policy.check_input_target` | Kept for recorded text, through the same helper. |
| Refusals run in band on `tools._dispatch` | Kept. `REFUSAL_RECORDING` runs there. |
| `click_method: "auto"` never resolves onto `"global"` | Unaffected. A skill runs through ordinary calls. |
| Every call is audited (`gate._audit_allowed`) | Kept for the skill's calls; a recording adds a start and a stop record under its own `tool_kind`. |
| The driver's recording and replay tools are unreachable (`FORBIDDEN_TOOLS`) | Kept. |
| A ctypes fault can terminate the gateway | Not widened. The new native callbacks run in the recorder child. |

### Who can start a recording

Only an owner request through the dashboard routes, confirmed by a click on the desktop badge.
Every `internal_auth` caller is refused first, which covers the shim and any process in the agent
sandbox that reads the internal secret; app-scoped tokens and teammates are refused; and there is
no tool.

Some callers pass the owner check without being the person at the dashboard. `/api/token/local`
mints an owner token for a caller that holds the local secret and passes its host-process leg
([token spec](../system-specs/modules/dashboard-token-auth.md)): an app backend this gateway
spawned (basis `spawned-app`, which Crew Tunnel uses to proxy the dashboard), an unsandboxed
process on macOS (`darwin-unsandboxed`), and on Windows any process, since Windows has no
positive host-process check (`win32-unverified`) and no OS sandbox. On Windows that includes the
agent's own shell. Such a caller can open a pending recording, and the badge confirmation is what
stops it from recording anyone: it needs a click at the desktop. It can also read a list held
after a recording ends, as it can already read the chat transcripts the dashboard reads. This RFC
does not refuse the mint.

An agent that can run its own native code in an unsandboxed shell needs none of this. On Windows
any desktop process can add UI Automation handlers or a low-level hook, with no prompt, and on
macOS a process whose responsible app holds Accessibility can create its own `AXObserver`, or
click the badge with UI scripting. The fence against that agent is the OS sandbox, as it is for
every other capability, and this feature does not widen what such an agent can already do.

### What a label can do

Labels and titles are text an app chose. Once the owner sends the list, that text sits in an owner
message, which a model weighs as the owner's words, rather than in a tool result. On a dashboard
chat with YOLO or "Trust all tools" on, an owner-sent turn answers deny-rule override cards and
confirm-only MCP asks with no card
([2026-12-08 decision](../decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md)).
That grant binds on the turn, not on where the text that steered the model came from, so app text
the model reads in a `computer_get_state` result during an owner-sent turn is under it today. What
the list changes is the weight: the same text, inside the owner's own message. This RFC adds no
condition to YOLO or Trust, which AGENTS.md forbids. Three things bound it: the owner reads the
list before sending it, the fenced block says where its text came from, and a list holds at most
200 steps of at most 80-character labels. Delivering the list as data on the owner's next turn
instead of as the owner's text needs a turn-context seam main does not have; the draft
[rfc-mcp-app-model-context-and-frame-storage](rfc-mcp-app-model-context-and-frame-storage.md)
proposes one for MCP apps (Open question 7).

### After the owner sends

A sent list is an ordinary owner message, so it goes everywhere every sent message goes: the chat
transcript, the model provider that serves the chat, and whatever memory, summary and skill
passes the owner has turned on. A candidate skill built from it holds element names and the
values the owner chose to keep. Once approved, that skill can run unattended from a cron job or a
sub-agent, so a label carried into it stays in front of later runs; `crystallize` quotes labels
only as element names (section 5), and with `skills.approval_required` turned off a candidate
goes live without review, as any candidate does.

### Recorded residuals

Each is bounded. None is declared safe.

- An admin who turns desktop control on cannot forbid recording on its own (section 7).
- On macOS a push-button press that moves no focus is not recorded, and neither are shortcuts,
  drags, scrolls or canvas strokes on any platform. The list shows effects, and the owner fills
  the gaps.
- Text the owner types that is private but neither command-shaped nor credential-shaped (a name,
  an address, a card number, a one-time code, a key in a format the redactor does not know) is
  kept, because it is what the routine does. `crystallize` turns run-specific values into inputs,
  and the owner reads the list first (Open question 8).
- A label that reads like an instruction can reach an approved skill that later runs unattended,
  if the owner keeps it and `crystallize` does not catch it.
- A caller that can mint an owner token can open a pending recording and read a held list; on
  Windows that includes the agent's own shell. An agent that runs its own native code needs no
  route at all. The OS sandbox is the fence for both.
- An unsent list stays in the browser's localStorage for up to 30 days, under the existing draft
  rule, unless the owner sends, clears or discards it.
- On Windows, if Phase 0 makes the system-wide focus handler necessary, the child receives focus
  events from every app and must drop each on its process id. Phase 2's exit pins that it reads
  nothing else.
- An agent that moves the recorded app without `computer_*` (a shell `osascript`, the browser tool
  on a target browser) is not refused, and its effects appear in the list as the owner's. The
  owner reads the list before sending it.
- App text in a sent list carries the weight of the owner's message, including under YOLO or
  Trust ("What a label can do").
- Until Phase 3 settles the Linux badge, the dashboard banner may be the only indicator there.

## Alternatives considered

- **Describe the routine and crystallize the session** (today). No code, but slow to set up, and
  the description misses steps. Kept as the fallback for anything recording cannot see.
- **Allow the driver's `start_recording` and `replay_trajectory`.** They record the agent's own
  driver calls with screenshots and video, not the owner's, one call would run many actions past
  the chokepoint, and the driver is not on macOS and is being retired. Rejected.
- **An event tap, an `NSEvent` monitor, a low-level hook or XInput, with a hit test at each
  click.** Sees macOS button presses, but watches every key or click on the desktop, its position
  included, and on macOS the tap needs Input Monitoring. Rejected here; Open question 2.
- **Record the screen and infer steps from pixels.** Captures other apps' pixels, uses the Screen
  Recording grant for a new purpose, needs video on disk, and gives guesses instead of elements.
  Rejected.
- **Poll `computer_get_state` during the recording and diff the trees.** No new native surface, but
  a walk takes 40 to 70 ms on macOS and about 630 ms on a large Windows Chromium window (spec,
  "Index lifecycle" and "The Windows driver"), so fast steps fall between walks and the target's
  accessibility thread stays busy. Rejected.
- **Observe in the gateway process.** No spawn row, but a fault in a native callback would end the
  gateway, and an observer could outlive a failed stop. Rejected.
- **Hand the list to the model directly, or append it to the current chat.** Saves a click, but the
  model would read app text before the owner does, and `crystallize` works best on a session about
  one routine. Rejected.
- **A tool the agent calls to start a recording.** It would let the agent record the owner.
  Rejected.

## Deferred

This RFC licenses none of these.

- **Starting from the live view.** The panel appears only when a frame arrives and has no toolbar
  button (`website/src/components/ComputerUseLiveView.tsx`).
- **Pointer- or key-assisted capture:** Open question 2, with its own ruling.
- **A step editor,** on a maintainer request.
- **Recording on a remote executor:** only through
  [rfc-remote-computer-use](rfc-remote-computer-use.md) and its author.

## Open questions

Acceptance settles each proposed answer unless the maintainer says otherwise, except question 1,
which needs its own answer. A phase waits for the questions that block it.

1. **Which switch** (blocks Phase 1; needs an explicit ruling, recorded as section 7 says).
   Proposed: the first row only, `enabled` ANDed with `capabilities.computer_use`, with the
   residual in section 7. If refused: one row, `capabilities.computer_use_record`, default on in
   `catalog.py` and off in the LTS baseline, with no keystone key, and AGENTS.md updated to three
   rows.
2. **A platform whose Phase 0 verdict fails** (blocks that platform's phase). Proposed: it waits.
   Pointer- or key-assisted capture, which would fill the macOS button gap, comes only as an
   amendment that states its OS permission and asks for its own ruling.
3. **The Phase 0 thresholds** (block every platform phase). Proposed: at least 80% attributable or
   effect-only, at least 60% attributable, no event from another process and no secure value read.
4. **The caps** (block Phase 1). Proposed: `RECORD_MAX_SECS = 900`, `RECORD_MAX_STEPS = 200`,
   `RECORD_TEXT_MAX = 2000`, `RECORD_HOLD_SECS = 600`, `RECORD_EVENT_RATE = 50` and
   `RECORD_CONFIRM_SECS = 60`.
5. **The Linux badge** (blocks Phase 3). Proposed: an X11 window from the child that never takes
   focus; otherwise the banner alone, recorded as a residual.
6. **The scope of the recording refusal** (blocks Phase 1). Proposed: mutating calls on the
   recorded app only. The alternative, every mutating call while a recording runs, also stops
   unrelated work in other apps.
7. **How the list reaches the model** (blocks Phase 1). Proposed: as composer text the owner
   reads, edits and sends, with the residual in "What a label can do". The alternative is to send
   it as untrusted data on the owner's next turn, which waits for a turn-context seam on main.
8. **Typed text by default** (blocks Phase 1). Proposed: kept, because most routines depend on
   what was typed (a file name, a search term) and the owner reads the list before sending it.
   The alternative is to keep "typed N characters" unless the owner ticks a box at start, which
   protects the private text the scans miss and makes every recorded routine need the owner to
   fill in its values.
