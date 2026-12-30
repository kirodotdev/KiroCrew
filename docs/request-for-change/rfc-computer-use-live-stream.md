---
title: Computer Use streams the window it drives to its owner (read-only, each frame under the screenshot floor, off by default)
summary: "Accepted 2026-12-08 by maintainer bolichen97 in [the sign-off on #49357](https://github.com/kirodotdev/KiroCrew/pull/49357#issuecomment-7534515139). Answers [#49336](https://github.com/kirodotdev/KiroCrew/issues/49336). Part C is on main (`config/sections_computer_use.py`). The stream pull request builds part L (the shared frame codec `live_frames.py` and `website/src/live/`) and part M: `computer_use/live_source.py`, `dashboard/computer_use_live_hub.py`, the two owner-only routes in `dashboard/handlers/computer_use_live.py`, the card (`website/src/hooks/useComputerUseLive.ts`), the `computer_use.live` setting (off) and the macOS source `computer_use/live_capture_macos.py`, and part W, the Windows source `computer_use/live_capture_windows.py`. Each frame is a fresh walk then an in-memory capture under the model's screenshot floor, sent as binary frames only to owner sockets no teammate opened. Part C shipped in #49706 and parts L, M and W in #51883. Amended 2026-12-20 at the maintainer's request: the live view is a card in the chat on macOS, Windows and Linux in place of the floating panel, up to 3 sessions stream at once under one shared duty budget with `busy` past the cap, and part X adds the Linux X11 source with Wayland reported `unsupported` once; signed off in [the sign-off on #56767](https://github.com/kirodotdev/KiroCrew/pull/56767#issuecomment-7929522533) and shipped in #56767, setting off. Part O (on by default) waits for the defaults pull request. Re-audited 2026-12-22 against `b3e283b9c8`."
status: partial
author: bolichen97
created: 2026-12-07
last-audited: 2026-12-22
audited-at: b3e283b9c8
doc-pr: 49357
implementation-prs: [49706, 51883, 56767]
tracking-issues: [49336]
supersedes: []
superseded-by: []
---

# RFC: Computer Use streams the window it drives to its owner

**Status:** `partial`. Accepted 2026-12-08 by maintainer bolichen97 in
[the sign-off on #49357](https://github.com/kirodotdev/KiroCrew/pull/49357#issuecomment-7534515139),
as written, measured against main `579c069257`. Part C is on main
(`config/sections_computer_use.py`). The stream pull request builds part L
(`live_frames.py`, `website/src/live/`) and part M: the rules (`computer_use/live_source.py`),
the hub and routes (`dashboard/computer_use_live_hub.py`,
`dashboard/handlers/computer_use_live.py`), the card and the setting, and the macOS source
(`computer_use/live_capture_macos.py`), and part W, the Windows source
(`computer_use/live_capture_windows.py`), with `computer_use.live.enabled` off. Part W's
proof showed `PrintWindow` blocking for the whole of a 10 s hang, so part W adds the
`not_responding` pre-check, as `windows_ffi.window_responds` with a 250 ms bound. Part M's proof caught a password field that appeared between a
tick's walk and its capture in a frame, so every frame leaves on a walk read after its
capture, and that walk serves as the walk before the next frame's capture, so a running
stream still walks once per frame. Part O (on by default)
waits for the defaults pull request, which sets `implemented`.

Amended 2026-12-20 at the maintainer's request (below, [Amendment: the live view in the
chat, many streams, Linux X11](#amendment-the-live-view-in-the-chat-many-streams-linux-x11)):
the live view is a card in the chat on macOS, Windows and Linux, several sessions stream
at once, and part X adds the Linux X11 source. The amendment is signed off
([the sign-off on #56767](https://github.com/kirodotdev/KiroCrew/pull/56767#issuecomment-7929522533))
and #56767 built it, with `computer_use.live.enabled` still off. Re-audited against main
`b3e283b9c8`: part C shipped in #49706, parts L, M and W in #51883, and the amendment in
#56767.

## Amendment: the live view in the chat, many streams, Linux X11

- Status: signed off 2026-12-21 on behalf of maintainer bolichen97 in
  [the sign-off on #56767](https://github.com/kirodotdev/KiroCrew/pull/56767#issuecomment-7929522533),
  and on main since #56767. Where this section differs from the accepted text, this
  section stands. The sign-off covers the section as #56767 merged it, not the last
  bullet, "Changed since, not signed off".
- **What the maintainer asked for, in plain words:** show the live view of the window the
  agent drives inside the chat, in real time, on macOS, Windows and Linux, not in a small
  floating window; and let several chats show their live views at the same time.
- **The card (replaces "The panel keeps its placement and states" under Transport, auth
  and audience).** The live view is a card in the chat transcript, one per turn that
  drives a window, placed after the turn's last Computer Use call and in the browser
  card's shell, on all three systems. It replaces the floating panel, which is removed.
  The card watches while its turn runs and it is on screen or expanded in a visible tab,
  which is condition f's "panel open and visible". While the turn runs its header stays
  in view as the chat scrolls past it, and once the turn ends it keeps its last picture.
  The chat page, a crewmate's chat and each pane of a split view or of the session grid
  draw their own card, and each card watches under its own client id. With the setting off the card says
  so, and its link, "Turn on in Settings", opens Settings at the switch; the chat never
  turns the setting on. The header names the window's app alone ("Agent's window" when
  the picture names none), a picture the card no longer updates says "Not updating"
  beside its time whichever capture it came from, and before the first picture the card
  says "No picture yet." with the password rule in an info tip beside it.
- **Many streams (replaces "At most one stream runs per gateway. A second session gets
  `busy`" under Process model).** Each watched session that drives a window gets its own
  stream, up to `MAX_LIVE_STREAMS` (3, one fewer than the dispatch pool, so a model call
  always has a worker). All streams run on the one `computer-use-live` thread and take
  turns under one shared duty budget: `LIVE_TARGET_DUTY` (0.25) bounds the walks and
  captures of all streams together, not of each one, and each stream keeps its own
  `max_fps` cap, rung, ack, pause and audit records. A new stream's first tick waits for
  the shared duty gap alone, and its `max_fps` cap counts from that tick on. A session past the cap is told
  `busy` once and starts when another stream ends. When the stream whose turn it is has
  its own model call running, the next tick waits up to `LIVE_TURN_HOLD_SECS` (1 s) for it.
- **Part X, Linux X11 (replaces the Linux non-goal and the deferred "Linux X11 source").**
  Route `x` streams: a real X11 session and the private desktop's Xvfb. Each tick asks the
  session bus's screen savers whether the screen is locked and pauses with
  `screen_locked` on any lock, error or timeout (fail closed); walks the window over the
  AT-SPI connection the model shares, yielding the tick when a model call holds it and
  telling the stream `paused` with `another_window` until its own next tick returns a
  frame; reads the window with `GetImage` in memory; and walks again before the frame
  leaves. Wayland (routes `wa` and `wx`) is reported `unsupported` once: the backend says
  so before a stream opens (`live_streams_here`), so no stream opens and no start and stop
  records are written. Xwayland that only its server shows refuses its `DISPLAY` for 60 s, and a
  tick then asks again, so an X11 login on the same `DISPLAY` streams with no restart. Exit, base then head with the same commands on a Linux cloud host in an
  X11 session:
  - base sends no live frame; head with the setting on gives at least 1 fps while
    typing in a text editor, and the ended card keeps the last live frame;
  - two and three chats driving windows at once all stream, and a fourth is told `busy`
    once and starts when another stream ends;
  - a model call that holds the AT-SPI connection makes the tick yield with nothing sent,
    and the stream reads `another_window`, not `live`, until its own next frame;
  - a tick that returns at its 1.5 s deadline on a window that does not answer tells
    every other stream `another_window` when it returns, before the hub's held check;
  - a Wayland session's dispatches open no stream and write no start or stop record,
    shown on a real Wayland session where the host can run one and stated as not
    proven where it cannot;
  - the private desktop streams.
- **Sub-agents, and a message into a running turn (added 2026-12-22, asked for by the
  maintainer, who signs it off on its own pull request; the sign-off covers this entry
  alone).** The panel showed a sub-agent's
  window and the card did not. A sub-agent's window now has the same card in the parent
  chat, in the turn that started the run, with the sub-agent's name. The gateway names the
  chat: the tab every other frame of that run goes to, which for a nested run is the first
  session above it that a person can open. Both routes take an optional `run`, checked
  against that tab before the settings (404 `unknown_run`); no route, sink, audience or
  setting is added. Each such run counts as one session under `MAX_LIVE_STREAMS` and the
  shared duty budget. The card follows the run, so it can outlive the chat's turn, and
  the run's end is an end of driving and of its watches; its card stands
  under a row of the chat, and goes and comes with that row. A message sent into a running turn no longer ends the
  card above it: the newest part of the running work that holds a call keeps its card. A
  scheduled run shows no steps in its chat while it runs, so it gains no card; that needs a
  surface this RFC does not propose.
- **Unchanged:** the floor on every frame, the audience, the closed set of reasons (one
  added, `another_window`, above), the setting (off by default), part O and its defaults pull request, and every non-goal
  except Linux on X11.
- **Changed since, not signed off.** The pull request that follows #56767 changes
  three sentences above, on its own authority:
  - The caption rule. "Not updating" for every still picture hid which one it was. A live
    frame that stopped now says "Last live picture" with its time, and the agent's own
    screenshot "Agent's screenshot" with its time.
  - The lock sources. Each tick asks the screen savers on every session bus, not the first
    one, and also xscreensaver's property on the display and the login manager's
    `LockedHint`. Any one of them that says locked pauses the stream; an error or a timeout
    still does.
  - The closed set of reasons. It gains a second one, `not_allowed`: a policy or this
    edition keeps Computer Use off, so the switch cannot turn it on.

## Summary

The Computer Use live view, the floating picture-in-picture panel, shows only the JPEG that the
model's own `computer_get_state` capture made. It updates once per screenshot and shows nothing
while the agent clicks and types. This RFC proposes a real live stream of the window Computer Use
drives, for the owner's dashboard only:

1. **Each frame passes the model's own floor.** A frame is one fresh accessibility walk of the
   target window, then one in-memory capture. No frame leaves a window that holds a password
   field, whose walk was cut short, or whose window id is unknown.
2. **It runs only while someone drives and someone watches.** A session is driving that window,
   an owner panel for that session is open and visible, and the new `computer_use.live.enabled`
   setting is on. The setting is off by default.
3. **Frames stay in the dashboard.** They are binary JPEG websocket messages to owner sockets
   that no Shared Crew teammate opened. They are never written to disk, indexed or returned to
   the model, so watching costs the model no tokens.
4. **The rate is capped by a duty limit.** The stream holds the target's accessibility thread at
   most a quarter of the time, and never runs faster than `computer_use.live.max_fps`.
5. **It is read-only.** No input relay, no click-through, no control channel.

The rollout has three pull requests. Part C, a config move with no behaviour change, ships in a
core Computer Use pull request. Parts L, M and W ship together in the stream pull request with
`computer_use.live.enabled` off: a shared frame codec, then macOS, then Windows. Part O, in a
later defaults pull request, turns the setting on by default once a measured budget holds, and
adds the `docs/decisions/` entry.

**Terms.** *Relay*: today's live view, which mirrors the model's screenshots. *Stream*: the
design here. *Stage 1*: the stream as designed below, inside the gateway. *Stage 2*: a capture
child, only on a named trigger. *Target*: the window of the session's latest `computer_*` dispatch. *Tick*: one walk
and one capture. *Floor*: `floors.screenshot_withheld_reason` in `computer_use/floors.py`, the one
predicate every model capture reads. *Owner socket*: a dashboard websocket in
`_owner_ws_clients`. *Host-owner socket*: an owner socket no teammate opened, as
`redaction_audience.socket_reads_as_owner` decides.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `docs/`, `test/` or `website/`.

- **The relay.** `ComputerUseService.snapshot` (`computer_use/service.py`) hardens the snapshot,
  spools the image and calls `floors.emit_live_frame` once, for every backend. That hands the
  frame to `screencast.emit_snapshot_frame` (`computer_use/screencast.py`), which applies three
  suppressions: a surface published by `frame_scope`, the snapshot's `has_secure`, and
  `gate.permitted_observation_channels`. It then POSTs base64 to the loopback
  `/api/computer-use/frame` ingress on a daemon thread, and the ingress sends a
  `computer_use_frame` event to every owner socket. One SEL line is written per frame.
- **It is a relay by design.** The [computer-use spec](../system-specs/modules/computer-use.md#the-live-view-in-the-chat)
  says there is no timer, no second capture and no way for the panel to ask for a frame, so
  opening it cannot make the agent screenshot anything. Its Known limitations say the panel is
  sparse and the Settings copy must not imply otherwise. No `docs/decisions/` entry records this
  rule; it lives only in the spec. The spec also says `capture_snapshot_image` hands the frame
  over, while the code does it from `service.snapshot`, as `computer_use/capture_macos.py` says.
- **Actions make no frames.** A mutating tool refreshes with `want_image=False`
  (`computer_use/tools.py`, where it inherits the cached walk budget), so a run of clicks and
  typing shows nothing.
- **Watching costs tokens.** To update the panel, the model must call `computer_get_state` with a
  screenshot: about 8,256 tokens at the shipped 1280px, quality 55 default (spec, "Screenshot
  pipeline").
- **Teammates see relay frames.** A teammate's dashboard socket is an owner socket and gets every
  owner frame ([shared-crew spec](../system-specs/modules/shared-crew.md#what-a-teammate-may-do)).
- **The browser already streams.** The live card of the agent's browser
  ([rfc-browser-live-harness](rfc-browser-live-harness.md), `implemented`) sends binary frames
  built by `browser_harness.screencast.encode_frame` through `deliver_ws_owners_bytes`, paced by
  `/api/browser/live/visibility` and `/api/browser/live/ack` with `CARD_ACK_TIMEOUT_S`.
- **The floor and what a walk costs.** Both capture modules refuse a window with a secure element,
  because a password field's rendered glyphs are a credential even when the tree hides the value,
  and refuse a truncated walk, because "none seen" is not "none present". Truncation is the
  normal state for a Chromium or Electron window at the 1,200-node default
  (`computer_use/render.py`). A
  fresh walk measured 40 to 70 ms on macOS (Finder at 145 nodes, Chrome at 1,431) and about
  630 ms at the 1,200-node budget on a Windows Chromium window (spec, "Index lifecycle" and "The
  Windows driver").
- **Settings.** `ComputerUseConfig` (`config/integration_sections.py`) has no `enabled` field by
  design, because an agent shell can write `config.json`. `browser.live.enabled` already lives in
  `config.json` as a display preference (`BrowserLiveConfig` in `config/sections_browser.py`).

### Problems

1. **A person watching cannot see the work.** Between screenshots the panel is still, so typing,
   clicks and scrolls are invisible exactly when someone wants to follow them.
2. **Watching is paid for by the model.** Each picture is a model capture and its tokens.
3. **A new frame source must pick its audience.** The relay reaches every owner socket. A source
   that captures on its own timer is a new data boundary and needs its audience stated.

## Goals

1. While a session drives a window and its owner watches, the panel shows that window at up to
   `max_fps`, with no model tokens.
2. No frame leaves the gateway that the model's own screenshot of that window, at that moment,
   would not be allowed. Each frame passes the floor on a fresh walk.
3. Nothing persists: no frame reaches the disk, the snapshot index or the model.
4. Nobody gets the stream without choosing it until a measured budget turns it on.
5. Turning the setting off falls back to the relay, and the stream pull request reverts as a
   whole and stores no state.

## Non-goals

- **Takeover**, or any input from the viewer. It gets its own RFC, on a maintainer request after
  part O, modelled on the browser's input lock, op fence and hold (`browser_harness/takeover.py`).
- **A stream from a remote executor** ([rfc-remote-computer-use](rfc-remote-computer-use.md)) or
  from the downloaded driver, and **Linux on Wayland**, which is reported `unsupported`
  once. Linux on X11 is part X (Amendment).
- **Recording**, **display or desktop capture**, a hosted or link-bearer viewer, H.264, and any new
  binary or Python dependency.
- **Any change to the 11 `computer_*` tools**, and no new `computer_use` scope, capability row or
  keystone key. The one on/off row stays `enabled` ANDed with `capabilities.computer_use`
  ([LTS RFC](rfc-crew-lts-edition.md#appendix-control-defaults)).
- **An indicator at the machine** that someone is watching (deferred, below).
- **Closing the app-token gap** described under Security considerations. That waits for the
  app-scoped token path the [token spec](../system-specs/modules/dashboard-token-auth.md) names.

## Design

### Shape

No part imports the one above it.

- **Source.** `computer_use/live_source.py`, platform-free. It holds the start, stop, rate and
  flow rules below, takes an injected clock and an injected sink, does no I/O and imports nothing
  from the dashboard.
- **Backend seam.** `ComputerUseBackend.live_frame(app, req) -> DriverResult`. The base class
  answers `unsupported`, so `UnsupportedBackend` and any remote executor
  refuse by inheritance. `MacOSBackend` implements it in
  `computer_use/live_capture_macos.py` (part M) and `WindowsBackend` in
  `computer_use/live_capture_windows.py` (part W). `select_default_backend` stays the only platform
  branch.
- **Service.** `ComputerUseService.live_frame(app, req)` applies `floors.harden_snapshot` and
  requires `floors.screenshot_permitted` on the result. It never writes the index, never spools
  and never calls `emit_live_frame`. A floors helper maps the withheld reason to a stream reason.
- **Hub.** `dashboard/computer_use_live_hub.py` owns the thread, the hop to the event loop, the
  visibility and ack state, the sinks and the audit. Its routes live in
  `dashboard/handlers/computer_use_live.py`.
- **Relay.** Unchanged. It is the fallback when the stream does not run, and it is what teammates
  get.

### The floor on every frame

- One frame is one in-memory capture of the target window between two walks of it at the
  session's latest walk budget (`Snapshot.walk_budget`), in that order, inside `live_frame`.
  A capture that attached a JPEG is followed by a fresh walk at the same budget, and the
  frame leaves on that walk: a secure element, a truncated walk or another window in it
  holds the frame. That walk is kept and serves as the walk before the next frame's
  capture when it read the same window at the same budget less than 6 s ago (the longest
  gap the duty cap leaves between two ticks that did not stall) and permits a screenshot;
  otherwise the next frame walks afresh.
- The backend refuses before it encodes when the walk holds a secure element, was truncated or
  depth-truncated, or names an unknown window: the same check as `capture_snapshot_image`. The
  service checks again. A walk is never kept past the next frame.
- There is no focus-only probe. The system-wide focused element answers for whatever the person
  at the machine is using, which is the wrong element for a background window
  (`_focused_element` in `computer_use/snapshot_macos.py` says why), so it is not read.
- The window-identity re-check around a capture (pid, layer and bounds before and after, a
  separate fix not yet on main) runs before and after each frame. A mismatch drops the frame.
- Every hold the model's capture path has before it captures applies to the stream through the
  same functions, such as a blank-frame drop on macOS once that fix ships.
- **macOS** captures through `_encode_window` and `macos_ffi.capture_window_jpeg`. A NULL image
  gives `window_unavailable`.
- **Windows** captures through `_capture_window_bitmap` (`PrintWindow` only), then a strided
  bitmap digest, then the GDI+ encode. A minimized window gives `minimized` and a uniform buffer
  gives `blank`. Never `BitBlt`, never DXGI, never the display.
- A weaker floor, such as a walk every N frames plus a focus probe, needs an amendment here.

### When a stream runs

A stream starts only when all of these hold, and stops when any one fails. Each is re-read at
least once a second.

| | Condition | Reason when it fails |
|---|---|---|
| a | `enable_state.is_enabled` is true | `disabled` |
| b | `computer_use.live.enabled` is true | `live_off` |
| c | `gate.permitted_observation_channels` holds `screenshot` for the session's scope | `observation_withheld` |
| d | `policy.check_app` passes on a window title read in the last second | `denied_app` |
| e | the session drives the target (below) | `not_driving` |
| f | a host-owner panel for that session is open and visible, with a heartbeat every 10 s; 25 s of silence fails it | `not_watched` |
| g | macOS only: a model capture returned an image in this gateway run, or the macOS desktop check (`computer_use/desktop_check.py`, recorded per install by `check_record.py`) has a passed record for this install | `consent_pending` |
| h | no walk or capture of this stream took longer than `LIVE_SLOW_CALL_SECS = 1.5` s | `stalled` |
| i | the backend's desktop-session check and the macOS screen-lock check pass | `no_desktop_session`, `screen_locked` |

- **Driving.** A `computer_*` dispatch for the session is in flight, or the last one returned less
  than `LIVE_IDLE_STOP_SECS = 10` s ago, and the turn has not ended. The turn's end or
  `computer_end_turn` ends the stream. `frame_scope` enter and exit mark a dispatch in flight, and
  `service.snapshot` publishes the target `AppRef` and walk budget beside `emit_live_frame`, keyed
  by the active scope.
- **Stalled.** After a slow call the stream does not restart in this gateway run until a model
  capture of that window returns an image.
- **Consent.** On macOS 15 and later a capture can raise the system's direct-capture question.
  Condition g keeps the stream from being the first capture that asks it.
- **Nothing persists.** Frames are never written to disk, indexed or returned to the model, as
  for the browser card ([browser spec](../system-specs/modules/browser.md)).
- **The reasons are a closed set:** `secure_field`, `walk_incomplete`, `window_unavailable`,
  `minimized`, `blank`, `denied_app`, `observation_withheld`, `not_driving`, `not_watched`,
  `consent_pending`, `stalled`, `not_responding` (Windows, from part W's pre-check), `busy`,
  `disabled`, `live_off`, `unsupported`, `no_desktop_session` and `screen_locked`. As built,
  2026-12-30: `no_screen_recording` too, when macOS does not let Kiro Crew record the screen, and
  `check_pending`, while the desktop agent's pictures wait for the owner's Run check.

### Rate and encoding

- **JPEG only.** A non-JPEG frame is refused, not relabelled. Picture rungs: 1280 at quality 55
  (the model's default), 960 at 45, 800 at 40 and 640 at 30.
- **`computer_use.live.max_fps`** accepts 1, 2 or 5. The default is 5.
- **Duty cap.** A tick starts no sooner than `(walk_s + capture_s) / LIVE_TARGET_DUTY` after the
  previous one started, with `LIVE_TARGET_DUTY = 0.25`. From the measured walk times and an
  assumed 45 ms capture, which nothing has measured yet, that is about 3 fps on a small macOS
  window and about 2 fps at 1,400 nodes. The measured Windows walk alone keeps a large tree under
  0.5 fps. Part M records the real capture time, and the Settings copy states the measured rates.
- **Flow control.** One frame is in flight per stream. The card acks `(stream, seq)` after it
  paints. The hub waits at most `CARD_ACK_TIMEOUT_S` (2.0 s), and a late ack steps down one rung.
- **Unchanged frames are not sent.** macOS compares the encoded JPEG's digest. Windows compares the
  bitmap digest and skips the encode.
- **Idle step-down.** After 2 s with an unchanged walk fingerprint, ticks drop to 1 fps. They
  return to the full rate when the fingerprint changes, a dispatch starts or ends, or visibility
  changes. The end of each dispatch wakes the next tick early: at the full rate, still
  within the duty cap and `max_fps`.
- **Contention.** A tick is skipped, never queued, while a model walk or capture of the same window
  is in flight.
- **Nominal resolution.** `kCGWindowImageNominalResolution` goes on the stream path only if part M's
  measurement shows it saves at least 30% of capture time. The model's path is unchanged.
- **Bandwidth,** derived and not measured: about 25 KB per frame, so about 0.6 Mbit/s at 3 fps.

### Process model

- Stage 1 runs in the gateway on one dedicated daemon thread, `computer-use-live`, never on the
  shared `executors.subprocess_executor` pool or a computer-use dispatch pool.
- Up to `MAX_LIVE_STREAMS` (3) streams run at once and share one duty budget; a session
  past the cap gets `busy` (Amendment; the accepted text allowed one stream per gateway).
- A native call that does not return holds only that thread, until the target recovers or exits.
  While it is held past `LIVE_SLOW_CALL_SECS`, and when such a tick returns, the session
  whose tick it holds is told `stalled`, and every other running stream is told `paused`
  with `another_window` (the picture waits for another chat's window), and its own state
  again once its own next tick returns a frame or a reason of its own. A tick that yields
  to another chat's model call tells its own stream the same (Amendment; the accepted
  text answered every new stream `stalled`).
- Frames reach the event loop through `loop.call_soon_threadsafe`: no loopback POST and no thread
  per frame.
- On Windows the thread sets up its own MTA and its own per-thread COM client, as dispatch
  threads do.
- Stage 1 adds no crash-class native surface, such as private struct offsets or a hand-built
  block ABI. It calls the existing walk and capture more often, and the one binding it may add
  is part W's hang pre-check.

### Transport, auth and audience

- **Header,** through the shared codec: `{type: "computer_use_live_frame", session_key, stream,
  seq, w, h, app}`. `app` is the display name, bounded by the relay's `_APP_LABEL_RE` charset,
  never the window title. There is no mask field.
- **Sinks.** A new `deliver_ws_host_owners_bytes` and a text sibling for state events. Both filter
  `_owner_ws_clients` through `redaction_audience.socket_reads_as_owner`. The state event is
  `computer_use_live` with `{session_key, stream, state: live|paused|ended, reason}`.
- **Routes.** `POST /api/computer-use/live/visibility {session_key, visible}` and
  `POST /api/computer-use/live/ack {session_key, stream, seq}`. They check, in order:
  1. an `internal_auth` caller gets 403 `internal_secret_required`, so the agent cannot claim to
     watch;
  2. `require_owner_dashboard_request` refuses app-scoped tokens and anyone who is not an owner;
  3. a new prefix row, `COMPUTER_USE_LIVE_PATH_PREFIXES = ("/api/computer-use/live",)` in
     `shared_crew/teammate_access.py`, read by `is_owner_only_for_teammates`, refuses teammates
     with `owner_only`, with a pinning test;
  4. the body is capped at 4 KiB before it is parsed;
  5. a slot this dashboard does not own gets 404 `unknown_session`;
  6. Computer Use off gets 403 `computer_use_disabled`, and the setting off gets 403 `live_off`.
- Each route gets a `RouteAccess` label, `computer_use.live.visibility` and
  `computer_use.live.ack`, tier `UNSTABLE`.
- **Audience.** Every host-owner socket. Owner tokens minted through `/api/token/local` and Crew
  Tunnel viewers pass both routes, so they can start a stream and receive its frames, and the
  stream is no fence against them (Security considerations). App-scoped tokens and teammates
  never do: an App Kit credential's socket joins only the all-clients set, never
  `_owner_ws_clients`, and a teammate's socket carries `TEAMMATE_WS_FLAG`, so
  `socket_reads_as_owner` refuses it.
- **Network.** No new listener. Remote viewing goes through an SSH tunnel, with `-C` advised.
- **Audit.** One SEL record at start and one at stop: stream id, frames sent, duration and stop
  reason. Never pixels, app or title. It cannot name the viewer.
- **Card.** The live view is a card in the chat on macOS, Windows and Linux, in place of
  the floating panel (Amendment). While a stream is live it paints through the
  shared decode-and-paint module from part L: one bitmap, newest frame wins, no replay ring and no
  buffer of past frames. The live path is a new hook, `website/src/hooks/useComputerUseLive.ts`,
  beside `website/src/hooks/useComputerUseFrame.ts`. A hidden document or a closed panel posts
  `visible: false`. The card shows "Live" or the pause reason as plain text from the catalog.

### The setting

- `computer_use.live` is a new dataclass, `ComputerUseLiveConfig`, with `enabled` (default false)
  and `max_fps`, in `config/sections_computer_use.py` beside the class it nests on, read like
  `BrowserLiveConfig`. It nests on `ComputerUseConfig` after part C, and
  `config/section_builders.py` gains one line.
- `ComputerUseConfig`'s docstring gains one sentence: `live.enabled` is a display preference, not
  an enable. It grants no capability, frames reach only the owner's dashboard, and each frame is
  a window `computer_get_state` can already capture.
- It is never a governance scope, a capability row or a keystone key.
- An agent shell can write `config.json`, so "off by default" does not mean "nobody gets it
  without choosing". That is why behaviour waits for this RFC.

### Stage 2, only on a trigger

Acceptance of this RFC does not license Stage 2. Each item needs an amendment here first.

- **A capture child for Stage 1.** Trigger: any native fault in the stream path, or a stream wedge
  that part M's or part W's proof cannot clear without restarting the gateway.
- **A ScreenCaptureKit child on macOS.** Trigger: part M shows capture and encode dominate the tick,
  a maintainer asks for more than the duty cap allows, or `CGWindowListCreateImage` stops
  resolving. It needs a block-ABI spike that passes on Apple silicon and Intel. It replaces the
  timer and the capture, never the per-frame walk.
- **A Windows.Graphics.Capture child.** Trigger: part W measures a visible cost to the target, or a
  blank app class that matters. Windows 10 1903 or later, the capture border kept on. The per-frame
  walk stays.

## Migration plan

Each lettered part below is one change. The parts ship in three pull requests:

| Pull request | Parts | What it ships |
|---|---|---|
| A core Computer Use pull request | C | a config move, with no behaviour change |
| The stream pull request | L, M and W | the stream on macOS and Windows, with `computer_use.live.enabled` off |
| The in-chat pull request | X, and the Amendment's card and many streams | the card in the chat on all three systems, up to 3 streams, the Linux X11 source, with `computer_use.live.enabled` off |
| The defaults pull request, later | O | the setting on by default, and the `docs/decisions/` entry |

Each pull request updates the computer-use spec and the user guide when it changes what they say.
Each part is proved base then head at its pull request's head, on the same machine with the same
command: a managed Mac (macOS 26.7.3, arm64) and a Windows cloud host (Windows Server 2025, build
26100), as a non-admin user in its interactive console session. Each gateway has its own scratch
data home, never `--approval yolo`.

**Part C, refactor, in a core pull request.** `ComputerUseConfig` moves from
`config/integration_sections.py` (1,622 lines, past the 1,600-line split rule) to
`config/sections_computer_use.py`, re-exported at the old path. No field changes. Exit: on both
machines, the sha256 of `GET /api/computer-use/config` and the dataclass field list are equal on
base and head; an import pin test holds the old path.

**The stream pull request: parts L, M and W, setting off.** Entry: this RFC is `accepted` on main;
part C, the window-identity re-check and the Windows desktop-session refusal are on main; the
macOS desktop-session refusal and the screen-lock check are on main or ship in this pull request.
Exit, for the pull request as a whole:

- an unauthenticated loopback request and an app-scoped token are refused by both routes, and a
  teammate socket never receives a frame, on both machines;
- on Linux, every backend answers `live_frame` with `unsupported` and sends no binary frame
  (the stream pull request's exit; the in-chat pull request replaces it with part X's);
- the spec's live view section and Known limitations bullet are rewritten, the drift above is
  fixed, and this RFC is `partial`.

**Part L, refactor.** `encode_frame`, `decode_frame` and `frame_header` move from
`browser_harness/screencast.py` to a neutral top-level `live_frames.py`, re-exported at the old
path. On the frontend, `decodeBrowserFrame` (`website/src/hooks/useBrowserLive.frame.ts`) moves to
`website/src/live/liveFrame.ts` and takes the header `type` as a parameter, and the image decode
and the newest-wins paint pump move out of `website/src/pages/chat/BrowserLiveCardCanvas.tsx`
into `website/src/live/livePaint.ts`. The browser replay ring stays browser-only. Exit: on both
machines, the browser card's frames per second, decode failures and ack timeouts on an animated
`data:` page are within 10% of base; jscpd passes.

**Part M, macOS.** The proof host app holds Accessibility and Screen Recording, granted by the
machine's owner, and has answered the macOS 15 and later capture question. No step moves the
pointer. Exit:

- base gives 1 relay frame for one `get_state` plus 20 typing calls over 20 s; head with the
  setting on and a visible panel gives at least 2 fps during the actions and 1 fps after 2 s of
  an unchanged fingerprint, and caret-only frames are recorded;
- closing the panel, hiding the tab, 10 s after the last dispatch and the end of the turn each end
  the stream within 1 s with its reason, and the SEL stop records match;
- a page that inserts a password input 5 s after a permitted `get_state` pauses the stream with
  `secure_field` within one tick, and no frame captured after the insertion reaches the socket;
- a browser tab titled "Kiro Crew" gives `denied_app`; an Electron app at the default budget gives
  `walk_incomplete` and streams after a `get_state` with `max_tree_nodes` 4000;
- on a fresh gateway, a first dispatch that is a click gives `consent_pending`, and one
  `get_state` with a screenshot makes it live; a locked screen gives `screen_locked`;
- the cost is recorded: walk and capture ms per tick (nominal resolution off and on), achieved fps
  at each `max_fps`, gateway CPU each second, action and `get_state` latency with the stream on and
  off on the same target, bytes per second through an SSH tunnel, gaps between dispatches, and
  whether macOS shows a recording indicator.

**Part W, Windows.** Exit:

- at least 1 fps while typing in Notepad, with the achieved rate recorded against the duty cap;
- minimizing gives `minimized`; Windows Terminal gives `blank`; a background WinForms fixture that
  shows a password box 5 s after a permitted walk gives `secure_field`, and no later frame arrives;
- frame time, CPU and the model's action latency are recorded with the stream on and off;
- a fixture that blocks its UI thread for 10 s: record whether `PrintWindow` blocks. The gateway
  stays responsive and a dispatch to another app answers. If `PrintWindow` blocks, part W adds a
  `SendMessageTimeoutW(WM_NULL, SMTO_ABORTIFHUNG, 250 ms)` pre-check that gives `not_responding`.

**Part O, on by default, in the defaults pull request.** Entry: the stream pull request is on main
and a release has shipped it with the setting off; on both machines gateway CPU stays at most 10%
of one core at the default rate and action latency at most 20% higher with the stream on; a
maintainer restates the decision on the defaults pull request, which adds the `docs/decisions/`
entry that cites it. Exit: with a fresh data home and no `computer_use.live` key, base sends no
live frame, and head shows live frames when the panel is opened during a run; closing it ends
captures within 1 s, as the SEL stop record shows; the Settings copy and Known limitations name
the rate, the duty cap and the pause reasons; this RFC is `implemented`.

**Undo.** To stop streams now, turn `computer_use.live.enabled` off; the panel falls back to the
relay, which never left. To remove the feature, revert the stream pull request, which stores no
state; its routes, sinks, teammate row and backend method are additive. Part C stands alone in
its core pull request. Reversing the default after part O needs a superseding decisions entry
from a maintainer.

## Backward compatibility

- **Until part O,** nothing changes for anyone who leaves `computer_use.live.enabled` unset. The
  relay, its ingress and its event are unchanged.
- **With the setting on,** an open, visible owner panel makes the gateway walk and capture the
  driven window while a session drives, up to `max_fps`. The defaults pull request lists the
  reader who relied on "opening the panel cannot make the agent capture anything".
- **Teammates** keep relay frames as today. The new routes refuse them with `owner_only`, and the
  new sinks never reach their sockets.
- **Config.** `computer_use.live` is a new nested key. A build without it does not read it. The
  exhaustive field pin in `test_config_section_has_no_enabled_field`
  (`test/test_computer_use_api.py`) gains `live`, the deliberate edit its comment asks for, and
  still refuses a top-level `enabled`.
- **Spec.** The stream pull request rewrites the relay rule and the sparse-mirror limitation;
  this document records why. The Settings copy changes with them.

## Security considerations

### Which recorded reasons still bind

| Recorded reason (computer-use spec unless named) | Here |
|---|---|
| "It is a RELAY, not a capture": no timer, no second capture | Overridden, bounded by the floor on every frame and the start conditions |
| No way for the panel to ask for a frame | Overridden: a visible host-owner panel is a start condition |
| It can never show a window the model did not already read | Replaced: only the target, and each frame passes its own walk |
| The mirror is sparse, and the Settings copy must not imply otherwise | Overridden: the copy names the rate, the duty cap and the pause reasons |
| Three suppressions before anything leaves the process | Kept on every frame: the scope through the published target, the secure check through the walk, the channel through the gate |
| `frame_scope` is thread-local | Kept for the relay; the stream keys on the target published inside the scope |
| One definition of "holds a password field" | Kept: the same walk predicates |
| JPEG only, refused not relabelled | Kept |
| No window title on the wire | Kept |
| Owner sockets, never the all-clients set | Narrowed to host-owner sockets |
| The audit holds no pixels and no app | Kept: one record at start and one at stop |
| A decorative mirror cannot break "never raises" | Kept: the source never raises into a dispatch |
| Read-only | Kept |
| The whole-window floor (`computer_use/floors.py`) | Kept, on every frame |
| The overlay cursor is invisible to screenshots | Kept |
| Frames never written to disk ([browser spec](../system-specs/modules/browser.md)) | Kept: the card keeps no ring |
| A ctypes fault can terminate the gateway | Same class, called more often; Stage 2 names the trigger for a child |

### Audience

The stream reaches every host-owner socket. Two kinds of viewer pass that test without being the
person at the dashboard. Crew Tunnel proxies the dashboard to a remote browser with an owner token
it mints, and any app backend can mint an owner token through `/api/token/local` (basis
`spawned-app`), since the [token spec](../system-specs/modules/dashboard-token-auth.md) keeps that
mint open until an app-scoped token path exists. The relay already reaches both today, and either
can already ask the agent for a capture in chat. The stream adds one thing for them: posting
`visible: true` while a session drives starts a stream, so they can make the gateway capture, not
only receive. The stream is no fence against them, and this RFC does not refuse the mint.
App-scoped tokens and teammates can do neither: an App Kit credential's socket is never an owner
socket and the routes refuse its token, and a teammate's socket fails `socket_reads_as_owner` and
the routes refuse it with `owner_only`.

### Teammates and the 2026-11-01 decision

[A shared Crew gives each admitted person one role](../decisions/2026-11-01-shared-crews-give-each-person-one-role.md)
keeps equal rights for every admitted person while no `people_policy.json` exists. Those rights
already stop at a set of routes that `is_owner_only_for_teammates` keeps the machine owner's: the
Terminal, credentials that would outlive a teammate's access, a channel's connection writes and
turning remote access off, among others. The stream joins that set as one prefix row, because it
shows the host's live desktop and no role can scope it yet. No teammate loses anything they have:
the relay keeps reaching their sockets unchanged, and a teammate can still ask the agent for a
capture. [Only the Crew's owner signs the Crew in to Kiro or out of it](../decisions/2026-12-06-in-a-shared-crew-only-the-crews-owner-signs-the-crew-in-to-kiro-or-out-of-it.md)
held one more surface to the machine owner with the same `owner_only` refusal, and reads that as
consistent with the 2026-11-01 decision because it gives no person a role. When roles exist, a role may grant the
stream, and widening is one deleted row.

### Recorded residuals

Each is bounded. None is declared safe.

- On macOS 15.x the capture question can be asked again, and a stream capture can raise it or
  run while it shows. Condition h stops the stream after one such capture only if that capture
  waits longer than 1.5 s for the answer, which nothing has measured. If it returns at once,
  later ticks keep capturing while the question shows, until a start condition fails.
- Between a frame's walk and its capture the window may change. The model's own path has the same
  gap, and the identity re-check narrows it.
- Crew Tunnel viewers and app-backend owner tokens are part of the audience, and they can start a
  stream, not only receive its frames.
- The stream is not a fence against teammates, who still get relay frames and can ask for
  captures.
- Nothing on screen tells the person at the machine on Windows that someone watches. Whether macOS
  shows an indicator is measured in part M.
- For 10 s after the last dispatch the stream captures a window the person at the machine may be
  using.
- The gateway runs native calls more often while someone watches.
- Chromium-class windows at the default walk budget do not stream.

## Alternatives considered

- **Keep the relay.** No code, but still a slideshow of the model's screenshots, at about 8,256
  tokens a frame to watch. Rejected: it does not show the work.
- **A timer around the relay, posting base64 through the existing ingress.** The smallest diff, but
  each frame pays a thread, an authenticated POST, a third more bytes and a JSON parse, and two
  transports would serve one panel. It still needs this design's gate and floor. Rejected.
- **Poll the capture and bind it to the latest permitted walk, with a focus probe per frame.**
  Cheaper per frame on macOS, but a password field that appears between walks goes unchecked unless
  it has focus, and the Windows probe would need the system-wide focused element, which is wrong
  for a background window and turns the operator's own password focus into a pause. Rejected:
  its floor is weaker than the model's.
- **Action-paced frames only,** one capture after each mutating action's refresh walk. No idle
  cost, but one frame per action and nothing during a long one, with the same hub, routes and gate
  to build. Folded in: the end of each dispatch wakes the next tick early.
- **Stage 1 in a capture child.** Bounds a native fault to the stream, but adds a spawn row and
  supervision, and Stage 1 adds no crash-class native surface. Kept as a Stage 2 trigger.
- **Change-driven OS streams from day one** (ScreenCaptureKit, Windows.Graphics.Capture). Near-zero
  idle cost, but a hand-built block ABI on macOS, untestable here on macOS 14, 15 and Intel, and
  about a dozen WinRT and D3D11 interfaces on Windows. Kept as Stage 2 triggers.
- **Display or desktop capture.** Shows popups and the cursor, but copies other apps' pixels, breaks
  the no-`BitBlt` rule, and the secure floor walks only the target. Rejected.
- **H.264 through ffmpeg or `SCRecordingOutput`.** Small bandwidth, but a new binary dependency or
  macOS 15 only, whole display, and a file on disk. Rejected.
- **A hosted or link-bearer viewer.** The link becomes the credential, against deny-by-default
  routes and the loopback bind. Rejected.
- **Takeover in v1.** Viewer input is not a tool call, so it would skip the in-band refusals on
  `tools._dispatch`, and the person at the machine and the viewer would fight over the pointer.
  Deferred to its own RFC.

## Deferred

This RFC licenses none of these. Each waits for its trigger. The Linux X11 source left
this list for part X (Amendment).

- **Takeover:** its own RFC, on a maintainer request after part O.
- **A remote-executor stream:** only through [rfc-remote-computer-use](rfc-remote-computer-use.md)
  and its author.
- **A Wayland source:** only with a capture path that reads the driven window alone and
  asks the person nothing on each stream; until then Wayland is reported `unsupported`.
- **An indicator at the machine:** on a maintainer request, or if part M shows macOS gives none.
- **A marker of where the agent acts on the live view:** on a maintainer request after the stream
  pull request ships. It would carry a point in frame pixels and no label or title, to the same
  audience.
- **Recording the stream:** not planned.

## Open questions

Acceptance settles each proposed answer unless the maintainer says otherwise. A pull request waits
for the questions that block it.

1. **The audience** (blocks the stream pull request). Proposed: host-owner sockets, so owner tokens
   minted through `/api/token/local` and Crew Tunnel viewers can start a stream and receive its
   frames until an app-scoped token path exists, and app-scoped tokens and teammates can do
   neither.
2. **The idle and slow-call bounds** (block the stream pull request). Proposed:
   `LIVE_IDLE_STOP_SECS = 10` and `LIVE_SLOW_CALL_SECS = 1.5`.
3. **The duty cap and the default budget** (block part O). Proposed: `LIVE_TARGET_DUTY = 0.25`, and
   on by default only when gateway CPU stays at most 10% of one core and action latency at most
   20% higher, on both machines.
4. **The bandwidth line** (part M). Proposed: measured through an SSH tunnel to the proof Mac if
   Remote Login may be turned on there, otherwise recorded as derived only.
