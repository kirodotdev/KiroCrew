---
title: Live computer use -- a streaming model watches the screen and acts while it watches (frames and voice in, actions out, the person always wins)
summary: "Proposes live computer use: a streaming model watches screen frames and voice and acts while it watches, and the person always wins. Nothing built; answers [#55022](https://github.com/kirodotdev/KiroCrew/issues/55022). Verified at `af6f5c8ed4`: `computer_get_state` in `computer_use/tools.py` is the only route a screenshot reaches the model, and `dispatch_structured`, which Live depends on, is on main since [#60037](https://github.com/kirodotdev/KiroCrew/pull/60037)."
status: draft
author: unstablebrainiac
created: 2026-12-23
last-audited: 2026-12-23
audited-at: af6f5c8ed4
doc-pr: null
implementation-prs: []
tracking-issues: [55022]
supersedes: []
superseded-by: []
---

# RFC: Live computer use

**Status:** `draft`. Nothing built. Acceptance requested from a maintainer. Answers
[#55022](https://github.com/kirodotdev/KiroCrew/issues/55022). The current-state claims
below were read at `origin/main` `af6f5c8ed4`. A Phase 0 spike measured the design on
Linux with real models: an open-weights vision model on one GPU, and two Kiro-served models
(section [Phase 0 measurements](#phase-0-measurements)).

## Summary

Every way Kiro Crew drives a desktop today is a turn-based loop: the model asks for the
screen, waits for it, decides, acts, and asks again. A change on screen between two asks
is invisible until the next ask, and every step pays a full model round trip. OpenAI's
Skydive showed a different shape: the model receives a live feed of the screen and the
person's voice for the whole task, acts while it keeps watching, and the person can take
the pointer back at any moment.

This RFC proposes that shape as **Live**, a third speed of the desktop agent beside Plan
and Realtime ([rfc-computer-use-desktop-agent](rfc-computer-use-desktop-agent.md)):

1. **Frames and audio stream in.** A capture source per OS sends the driven app's windows
   to the model, paced by screen change up to the model's frame cap. The built-in adapter
   sends each changed frame as its own request; a streaming adapter holds one session.
   With a streaming adapter the panel's microphone streams into the same session; the
   pipelined adapter takes no audio. Nothing asks for a screenshot.
2. **Actions stream out.** The model emits moves from a closed set (as tool calls, or
   as one-line replies the pipelined adapter parses) while input keeps flowing. An executor runs each move the moment it arrives, through the same
   Computer Use chokepoint as every other call, and answers the model without pausing it.
3. **The person always wins.** Real input to the machine preempts the agent: queued moves
   are dropped, the model is told, and the run pauses until the person resumes it. On
   macOS pointer motion alone does not pause; it holds off clicks and drags.
4. **A synchronous gate runs before every move.** The screenshot floor, the operator app
   policy and a send/delete check run before input reaches the OS. The agent never sends
   or deletes: a matched move is refused and left on screen for the person to do. A confirm
   card instead is an owner decision this RFC asks for, not one it assumes (open question 6).
5. **Frames live in memory only.** No frame is written, indexed or returned to an agent
   turn. Frames leave the machine only to the provider the person chose, with consent
   that names it.
6. **The model is a seam.** A new platform slot, `live_models`, takes session adapters.
   The first adapter is **pipelined**. It pushes each changed frame to an OpenAI-compatible
   vision endpoint the person runs (measured: Qwen3-VL-8B on one GPU, median see-to-click
   467 ms), keeps two requests in flight, and cancels one that a newer frame supersedes.
   A streaming adapter, such as the Gemini Live API, fits the same slot, but no key for one
   was available to measure it.

**Terms.** *Session*: the adapter's connection to the model, one persistent bidirectional
connection for a streaming adapter or a pool of in-flight requests for the pipelined one. *Pacer*:
the code that decides which captured frame goes to the session. *Move*: one entry of the
closed action set. *Executor*: the code that runs moves. *Gate*: the synchronous checks
before a move runs. *Takeover*: the person's own input during a run.

## Motivation

### Current state

Paths are under `src/kiro_crew/` unless they start with `docs/`.

- **The model sees only what it asks for.** `computer_get_state` returns the accessibility
  tree and, when permitted, a screenshot path (`computer_use/tools.py`). A mutating tool
  returns a refreshed tree. There is no frame between two calls.
- **The owner's live view does not reach the model.** The live stream
  ([rfc-computer-use-live-stream](rfc-computer-use-live-stream.md), `partial`) captures
  the driven window between two walks (`floors.capture_between_walks`) and sends frames
  to owner sockets only. Its design says frames are "never written to disk, indexed or
  returned to the model".
- **Realtime is still turn-based.** The desktop agent's Realtime mode (section 8 of its
  RFC; a first cut of Phase 2, fast runs with no planner, is on main since #60037) has a decision model pick each move from a closed set, on
  accessibility text, one decision per step.
- **Voice exists, but as a turn.** The desktop agent panel takes speech through the
  speech provider seam (`speech_providers.py`); the Ask app RFC
  ([rfc-computer-use-ask-app](rfc-computer-use-ask-app.md), `draft`) adds full-duplex
  listening and early planning while the person speaks. The utterance still becomes a
  text turn.
- **The person's input already pauses a run.** `computer_use/desktop_agent/hold.py` owns
  one latch per gateway and a takeover poll; a mutating verb runs only while the latch is
  `running`.
- **A drawn cursor exists.** `computer_use/overlay.py` (`CursorOverlay`) draws the agent
  cursor above the target window.
- **Models an edition adds are a seam.** `decision_models.py` reads the `decision_models`
  platform slot ([rfc-decision-models-an-edition-adds](rfc-decision-models-an-edition-adds.md),
  `implemented`); `speech_providers.py` reads `PlatformContext.speech`.

### Problems

1. **Changes between asks are invisible.** A dialog that opens while the model thinks is
   seen only at the next `computer_get_state`.
2. **Every step pays a full model round trip.** In the Phase 0 spike, one real step took
   4.0 to 4.7 s of model time, and a task that needed the screen to change mid-step took
   two steps.
3. **Talking and acting are serial.** The model cannot start acting before the person
   finishes speaking, and cannot listen while it acts.

## Goals

1. While a Live run is active, the model receives the driven app's pixels continuously,
   paced by change, with no tool call asking for them.
2. A move the model emits runs without waiting for the model's turn to end and without a
   re-read before the next move.
3. The person's input preempts the agent within one poll interval, every time.
4. No move reaches the OS without passing the gate. The agent never posts a send or a
   delete.
5. No frame persists. Frames leave the machine only to the chosen provider, only during a
   run the person started, with consent that names the provider.
6. The model provider is replaceable without touching capture, executor, gate or overlay.

## Non-goals

- **A faster screenshot loop.** Plan and Realtime keep their shapes. Live is not a new
  cadence for `computer_get_state`.
- **A 12th `computer_*` tool,** or any change to the 11. Live is not reachable from an
  agent turn (section [Where Live starts](#where-live-starts)).
- **Recording** of frames or audio, and any training use.
- **Remote executors** ([rfc-remote-computer-use](rfc-remote-computer-use.md)) in the first
  release. The capture and executor live on the machine that is driven.
- **A self-hosted streaming model** in the first release. The seam allows one, but no open
  model found takes continuous video and emits tool calls usably today (section
  [Backends](#backends)). The first adapter's request-per-frame endpoint may be self-hosted.
- **Running the model on the driven machine's CPU.** On the spike machine it was too slow
  (section [Phase 0 measurements](#phase-0-measurements)). The endpoint is the person's
  own GPU or instance.

## Design

### Shape

```
 capture source (per OS) --frames--> pacer --JPEG <= cap--> live session (adapter)
 panel microphone ------------------PCM 16 kHz-----------^        |
                                                                 | tool calls (streamed)
 takeover watcher --preempt--> executor <--moves------------------+
                                  |  gate (floor, app policy, send/delete refusal)
                                  v
                       Computer Use chokepoint (tools._dispatch) --> OS input
                                  |
                       overlay (rings, notes) -- excluded from capture
```

No part imports the one above it. The pacer and the executor are platform-free and take
an injected clock, so their rules are unit-testable without a display.

### Where Live starts

Live starts only from the person's own ask in the desktop agent panel, with mode `live`,
the same rule Realtime uses. No agent turn, MCP tool, cron job or sub-agent can start or
continue a run. The run holds the existing latch in `desktop_agent/hold.py`, so Stop, the
shortcut and takeover work as they do for Plan and Realtime. A run ends on Stop, on the
model's `done` move, on an idle bound with no frames changing and no speech, or on the
session's own end.

The Phase 1 harness that runs Live without the panel is a developer script under
`scripts/`, not a shipped command: it is not on `PATH`, has no MCP tool, and refuses to
start when `KIROCREW_SESSION_KEY` or `KIROCREW_SANDBOX_ACTIVE` is set. That check is a
guard against an agent shell starting it by accident, not a boundary; the boundary is that
the script drives only the private desktop's display and ships in no build. Live outside macOS changes the desktop agent RFC's settled
point 5, so it is listed under [Amendments to the desktop agent RFC](#amendments-to-the-desktop-agent-rfc).

### Capture, per OS

A capture source produces frames of the driven app's windows. The default target is the
window set of the app the ask named (its windows and its own popups and sheets), never the
whole display. The person can widen it to one display from the panel for a task that
spans apps; that choice lasts one run.

| OS | Source | Change signal | Overlay kept out of frames |
|---|---|---|---|
| macOS 12.3+ | ScreenCaptureKit `SCStream` with an `SCContentFilter` over the app's windows (or one display) | `SCStreamFrameInfo` status `complete` vs `idle` | `excludingWindows` names Kiro Crew's overlay windows |
| Windows 10 1903+ | `Windows.Graphics.Capture` on the window or monitor item | frame arrival (WGC sends frames only on change) | `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` on overlay windows |
| Windows fallback | DXGI Desktop Duplication on the monitor | `GetFrameDirtyRects` | same affinity flag |
| Linux X11 | `GetImage` of the root, cropped to the window set, with every toplevel outside the set that stacks above it blacked out (from `QueryTree` order, read with the capture under one `GrabServer`, so no window maps, unmaps or restacks between the order and the pixels). `computer_use/x11_capture.py` reads one window and refuses it when another toplevel overlaps it, which the overlay would always do | XDamage on the captured windows | the overlay's known rectangles are restored from the previous frame before sending |
| Linux Wayland | xdg-desktop-portal ScreenCast into PipeWire | PipeWire buffer arrival with damage metadata | portal capture is per window or per monitor; overlay drawn by a layer the compositor composes |

Wayland asks the person once through the portal's own dialog. A restore token
(`persist_mode=2`) lets later runs reuse the choice. The live stream RFC deferred Wayland
until a path existed that reads the driven window alone and asks nothing on each stream;
the portal with a restore token is that path, and Phase 4 proves it.

The live stream RFC rejected display capture and OS change-driven streams for its first
stage. This RFC needs both. A model that cannot see a popup outside the target window
acts on a stale picture, and an always-on timer at video rate would spend the
accessibility budget that the floor below needs. Display capture stays opt-in for one run.
Live's capture is a separate path from the owner's live stream: it feeds the model session
only, and the live stream RFC and its Stage 2 triggers are not amended by it.

### The floor on every sent frame

A sent frame obeys the screenshot floor (`floors.screenshot_withheld_reason`): no frame
leaves a window set that holds a secure field, whose walk was cut short, or whose window
id is unknown. Frames reach the model at most at the adapter's declared `max_fps` (section
[Backends](#backends)). The built-in adapter declares 2, and Gemini Live caps at 1, so the
walk-per-frame rule of the live stream RFC stays affordable on macOS and Linux. On Windows,
a 630 ms walk holds a Chromium window to about 1.5 frames a second. The live stream RFC measured a walk at 40 to 70 ms on macOS and about 630 ms
for a Windows Chromium window at the 1,200-node budget.

A cut-short walk is the normal state for a Chromium or Electron window at that budget, so
the floor alone would withhold every frame of a browser. Live therefore asks the
platform's own search for a secure element before it falls back to the full walk:
`AXUIElementsForSearchPredicate` with the secure text field key on macOS, AT-SPI
`Collection.GetMatches` for role `PASSWORD_TEXT` on Linux, and a UIA `FindAll` with
`IsPassword` on Windows. None is bounded by the node budget. Whether each answers for
Chromium content within the tick is open question 2. Until it is answered, a window set
whose search does not answer gets no frames, and the panel says why.

Pixels the pacer compares but does not send never leave the process.

### Pacer

The pacer receives every captured frame and sends one when all of these hold:

1. the change signal says the target changed since the last sent frame;
2. at least `1 / max_fps` seconds passed since the last sent frame, where `max_fps` is
   the adapter's declared cap;
3. the floor passes on a walk taken after the capture.

A frame that fails rule 2 is held, and the newest held frame goes out the moment the gap
allows. With no change, nothing is sent: the session's own context carries the last
frame. Each frame is scaled to the adapter's declared input size (768 px on the longest
side for the built-in adapter, which grounds as well there as at 1,280 px; 768 px tiles for
Gemini Live) and JPEG-encoded in memory.

The point is the first change after a still screen. Under a fixed 1 fps clock it waits up
to a second for the next tick. Under the pacer it goes out at once. The spike measured
this directly: median 367 ms on a fixed 1 fps clock against 38 ms with the change rule,
same cap.

### Backend seam

A new platform slot, `live_models`, read in one module the way `decision_models.py` reads
its slot. An entry declares a name, the input caps (`max_fps`, frame size, audio format),
whether tool calls are non-blocking, and a factory for a session. The session interface:

```python
class LiveSession(Protocol):
    async def send_frame(self, jpeg: bytes, captured_at: float) -> None: ...
    async def send_audio(self, pcm16_16k: bytes) -> None: ...
    async def send_text(self, text: str) -> None: ...          # takeover notes, gate outcomes
    async def send_move_result(self, call_id: str, outcome: str) -> None: ...
    def events(self) -> AsyncIterator[LiveEvent]: ...          # MoveCall, Speech, Transcript, Ended
    async def close(self) -> None: ...
```

The adapter owns everything provider-specific: the wire protocol, session resumption,
context compression, reconnect before the provider's connection limit, and the mapping of
`send_move_result` to the provider's non-blocking result scheduling. Core never names a
model id; the person picks an entry in Settings.

The built-in adapter is **pipelined** over an OpenAI-compatible `/v1/chat/completions`
endpoint with image input and streamed output, for example `llama-server` serving
Qwen3-VL-8B. It does not hold one session. Instead:

- `send_frame` posts the frame at once with the task and the closed move set as text, and
  asks for one move or `wait`. At most two requests are in flight. A newer changed frame
  cancels the oldest by closing its stream.
- A reply about a frame older than the last move run is dropped as stale, because the
  screen has moved on. A repeat of the move just run, inside the hold, is dropped too, since
  the model has no memory across requests.
- `send_text` and `send_move_result` go into the next request's text, not into a context.
- `max_fps` is 2. It holds no key: the endpoint is the person's own, on loopback or behind
  a tunnel, and the adapter refuses a plain-HTTP URL that is not loopback.

A second registration of the same adapter goes through the person's own Kiro login, with
`kiro-cli acp` and an agent that has no tools. It is slower (median 2.8 to 3.0 s) but
needs no GPU. A streaming adapter, such as the Gemini Live API over its WebSocket with
context compression, resumption and `SILENT` / `WHEN_IDLE` result scheduling, registers on
the same slot. It keeps its key in Kiro Crew's secret store (`secrets/`).

The pipelined shape is a request per frame, not a streaming session. What that costs is
measured under [Phase 0 measurements](#phase-0-measurements): the model is blind between
requests, so a reply in flight when a move lands describes the old screen.

### Moves and the executor

The move set is closed and is the session's only tool list:

| Move | Arguments | Runs as |
|---|---|---|
| `click` | `x`, `y` in frame pixels, `button`, `count` | `computer_click` with coordinates mapped to screen |
| `type` | `text` | `computer_type_text` on the focused element |
| `key` | a chord from the existing key map | `computer_press_key` |
| `scroll` | `x`, `y`, `dx`, `dy` | `computer_scroll` |
| `drag` | two points | `computer_drag` |
| `show` | a point or box, a short label | overlay ring, no input |
| `note` | short text | overlay note, no input |
| `done` | a one-line summary | ends the run |

Frame pixels map to screen points through the transform recorded with the frame the move
names (`frame_seq`), or the last sent frame when the move names none. A move whose frame is
older than the target's last known move or resize is refused with `stale_frame`, the
equivalent of the index's fingerprint re-walk.

Each move goes through `tools._dispatch` by `dispatch_structured`, the structured entry
the desktop agent RFC added for Realtime (`computer_use/structured.py`, on main since #60037). Live depends on that
entry and adds no other path. No bypass and no skipped refresh. The executor does not
wait for the refresh before reporting the outcome to the model: it reports
`ok`, `refused: <reason>` or `held: takeover` as soon as the input is posted, then lets the
next sent frame show the effect. Moves run in arrival order, one at a time. A move that
arrives while another runs queues. The queue holds at most 4; a fifth drops the whole
queue and tells the model, as takeover does, because dropping only the oldest could drop
a focusing click and keep the `type` that follows it.

### Takeover

The person's input always wins. A takeover watcher runs beside the executor:

- **macOS:** the desktop agent's existing hold, unchanged (`desktop_agent/hold.py`). Its
  takeover poll reads `CGEventSourceSecondsSinceLastEventType` for key down, the mouse
  button downs and scroll, and pauses while the target app is frontmost; mouse moves do not
  pause. Its pointer rule refuses a pointer-moving move while any of the person's input,
  mouse moves included, is newer than `POINTER_IDLE_SECS`. Every Live click and drag moves
  the pointer, so a person moving the mouse holds them off without pausing the run. No
  Input Monitoring in the first release, as that RFC settled.
- **Windows:** `GetLastInputInfo` against the time of the agent's own last input, which
  Kiro Crew posts itself and therefore knows.
- **Linux X11:** XInput2 raw events, where input from the `XTEST` device is the agent and
  any other device is the person. The person's device in a proof is a `uinput` device, not
  a second XTEST client, which this rule counts as the agent.

On takeover the executor drops every queued move and sends the session a text note ("the
person took control"). On macOS the run then takes the hold's sticky `takeover` pause, and
Resume continues it, as for Plan and Realtime. On Windows and Linux the same latch is used
once the amendment below extends it. The session keeps receiving frames during the pause,
so the model sees what the person did.

### Overlay

The overlay draws what the model is about to do and what it says: a ring at the next
click point for 150 ms before the click, `show` and `note` moves, the gate's note when it
leaves a move to the person, and a thin border around the captured area for the whole run, so the person can see
that the screen is being shared. It reuses `CursorOverlay` and the drawing layer of the Ask
app RFC (its part C). Overlay windows are kept out of frames (see the capture table), so
the model never reads its own annotations as screen content.

### Gate

The gate runs synchronously in the executor, before any input is posted:

1. **The floor.** For a pointer move, the element at the move's point is read with the
   platform hit test (`AXUIElementCopyElementAtPosition`, AT-SPI `GetAccessibleAtPoint`, UIA
   `ElementFromPoint`). `type` and `key` carry no point, so they read the focused element
   (`AXFocusedUIElement`, the AT-SPI focused object, UIA `GetFocusedElement`) through
   `dispatch_structured`. A secure element, or a focus that cannot be read, refuses the move,
   as `tools._ELEMENT_REQUIRED_TOOLS` refuses indexless typing today.
2. **The operator's app policy and the capability rows,** exactly as `_dispatch` applies
   them to every caller.
3. **Send and delete.** The element's role and label, and the chord, are checked against a
   closed table: a button or menu item whose label is in a localized send, delete, remove,
   pay, purchase or submit list; Return or Cmd/Ctrl+Return in a compose field, including a
   `\n` or `\r` inside `type` text there; Delete or Cmd+Backspace with a file or message
   selected. A match is refused with `refused: left_for_person`. The overlay shows a note at
   the element ("Left for you: Send"), the panel's step feed shows the same row, and the
   person does it with their own input. The note has no button and approves nothing. The
   model is told the move was left to the person and goes on with what remains.

The gate's answer is final for that move. A move the model repeats within 2 s of the same
refusal is answered from that refusal and shows no second note.

Refusing outright keeps to the desktop agent RFC's settled point 1 ("No approval gate or
countdown in the first release") and to `docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md`.
A confirm card that lets the agent finish a send after the person's click is open question
6, for the owner.

### Privacy

- Frames and audio are held in memory for the time it takes to compare and send them. They
  are never written to disk, never put in the snapshot index, never spooled and never
  returned to an agent turn or a transcript.
- Frames leave the machine only to the adapter's provider, during a run the person
  started. Turning Live on needs a consent row that names the provider ("Screen and voice
  go to Google while a Live run is active"), on top of the desktop agent's
  `desktop_agent_screenshots` switch. An organization can deny either.
- The provider's own retention applies to what it receives. The consent copy links the
  provider's terms instead of restating them.
- The audit log records one line per run (start, end, provider, frames sent, moves run,
  moves refused, takeovers) and one per gated move. No pixels, no transcript.

### Settings

| Setting | Where | Default | Notes |
|---|---|---|---|
| Live mode available | the desktop agent mode chip | off until a provider is set and consent given | the chip explains what is missing |
| Live provider | Settings, Computer Use | none | lists `live_models` entries |
| Provider consent | decisions consent scope `live_model_frames` | absent (no) | strict, like `desktop_text` |
| Capture area | the panel, per run | the app's windows | "One display" lasts one run |

### Cost

The built-in adapter costs the GPU behind the endpoint: the spike used one g5.xlarge
(A10G 24 GB, about $1 an hour on demand in us-west-2), and an 8B model at Q4 fits in 8 GB
of GPU memory. The Kiro route costs the person's Kiro usage, about 25 requests a minute on a
busy screen. The Gemini Live pricing page lists Gemini Live 1 input at about $0.005 a minute
for audio and about $0.015 a minute for 1 fps video, so about $0.02 a minute of input before
output tokens. The pacer sends fewer frames than a fixed clock on a still screen; a busy screen
costs the cap.

## Backends

Read 2026-12-23. "Tool calls while input streams" means the session keeps taking frames and
audio while a tool call is pending.

| Backend | Live input | Frame cap | Tool calls while input streams | Notes |
|---|---|---|---|---|
| Gemini Live API (`gemini-live-1`, `gemini-4-live`, `gemini-live-duplex-1`) | audio, JPEG frames, text | 1 fps ([capabilities](https://aistudio.google.com/docs/live-api/capabilities)) | yes: `NON_BLOCKING` by default, result scheduling `INTERRUPT`, `WHEN_IDLE`, `SILENT` ([tools](https://aistudio.google.com/docs/live-api/tools)) | proactive video: the model stays quiet and speaks when the scene changes. Audio+video sessions end after 2 min without context compression ([session management](https://aistudio.google.com/docs/live-api/session-management)) |
| OpenAI Realtime (`gpt-realtime`) | audio, text, still images as items | no video; image cadence not documented ([conversations](https://developers.openai.com/api/docs/guides/realtime-conversations.md)) | tool calls run as call, result, then a new response; non-blocking behaviour not documented | usable as a degraded adapter: images pushed as items |
| Amazon Nova 2 Sonic, Nova 2.5 Sonic | speech and text only ([model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-5-sonic.html)) | no vision | asynchronous tool calls | not usable for Live today |
| Qwen3-Omni-30B-A3B (open) | text, image, audio, video ([model card](https://huggingface.co/Qwen/Qwen3-Omni-30B-A3B-Instruct)) | not stated | no streaming tool-call protocol | about 79 GB of GPU memory for a 15 s video |
| MiniCPM-o 4.5 (open) | full duplex audio and video ([model card](https://huggingface.co/openbmb/MiniCPM-o-4_5)) | not stated in the card | no documented tool calling | measured: 0.3 to 0.56 s a decision on an A10G, but its click points were wrong (2 of 5 trials). Full-duplex mode gave no events on CPU in 120 s. Its server (`llama.cpp-omni`) listens on `0.0.0.0` whatever `--host` says |
| Qwen3-VL-8B-Instruct (open) | text and images per request, through any OpenAI-compatible server ([model card](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct)) | the adapter's own: request per frame | not applicable: the move is parsed from a one-line reply | measured: points in 0 to 1000 coordinates within 2 of the target. 0.2 to 0.5 s a decision on an A10G, 2 to 4 s on CPU class. The built-in adapter's reference model |
| Kiro-served `claude-haiku-5.5`, `gpt-5.6-luna` | text and images per `session/prompt` through `kiro-cli acp` | request per frame | not applicable | measured: correct points, 1.2 to 3.8 s a decision, the person's own login |
| Claude | text and images per request ([models](https://platform.claude.com/docs/en/about-claude/models/overview)) | no live session | not applicable | stays the Plan model |

So one backend family takes continuous video and emits non-blocking tool calls today, and
its cap is 1 fps. It could not be measured here, because no key was available. The backend
that met the bar is a request-per-frame vision model fast enough that the request is not the
bottleneck. The seam takes both: an adapter declares its own `max_fps`.

## Phase 0 measurements

A spike on one Linux machine measured the harness shape against today's loop shape on the
same task. It is not product code and is not in this pull request.

- **Machine:** x86_64 Linux (Amazon Linux 2023), 192 vCPU, no GPU; Xvfb 21.1.13 at
  1280x800; Chromium 154 in kiosk mode on a local task page.
- **Task:** a button appears after a random 1.5 to 3.5 s at a random place; the page
  timestamps the frame it first painted in and the mouse-down that lands on it, on its own
  clock, so neither harness times itself. 5 trials per row.
- **Live harness:** capture with `mss` at the stated rate into a one-slot mailbox (newest
  wins), the pacer, a backend session thread that emits moves on its own, and an executor
  that posts each move through XTest at once, with a takeover watcher and a gate.
- **Loop harness:** today's shape. Each step captures and encodes like `computer_get_state`
  (longest side 1280, JPEG quality 55), decides, acts, and takes the refreshed state.
- **Models.** The real-model rows are:
  - Qwen3-VL-8B-Instruct, Q4_K_M, served by `llama-server` on one A10G GPU (a g5.xlarge in
    a private subnet). The spike machine reached it on loopback through an SSM port
    forward, so the rows include that hop.
  - `claude-haiku-5.5` and `gpt-5.6-luna` through `kiro-cli acp`, with a tool-less agent.

  The live harness sends each changed frame with no screenshot call, 2 requests in flight,
  and cancels a superseded request. The stand-in rows from the first spike are kept as the
  harness's own overhead: a local detector with a fixed think time. The phase 0 loop row with
  a real model uses Claude Opus 5.5 through the Claude Code CLI, reading the step's image
  from a path as `computer_get_state` returns it.
- **CPU.** On the spike machine's CPU (48 threads), MiniCPM-o 4.5 took 2.0 to 4.6 s a
  decision, and vision encoding alone took 1.1 to 1.9 s. That fails a 2 s bar before the
  harness adds anything, so the open-model rows ran on the GPU.
- **What the harness leaves out.** The pacer rows take no floor walk (pacer rule 3) and no
  secure-element search, which the RFC puts at 40 to 70 ms on macOS and about 630 ms for a
  Windows Chromium window. The spike drops a frame that lands inside the rate gap instead of
  holding the newest one, at most 33 ms at a 30 fps capture. The gate read the stand-in's
  own label, not a hit-tested element.

| Harness | Model | See-to-click, 5 trials (ms) | Median (ms) |
|---|---|---|---|
| Loop | Claude Opus 5.5, real | 19,738 / 20,670 / 20,213 / 19,991 / 19,903 | **19,991** |
| Loop | stand-in, 300 ms think | 365 / 457 / 389 / 595 / 538 | 457 |
| Live, capture 10 fps | stand-in, 300 ms think | 317 / 399 / 365 / 334 / 366 | 365 |
| Live, capture 30 fps | stand-in, 300 ms think | 300 / 334 / 301 / 301 / 300 | **301** |
| Live, 1 fps fixed clock | stand-in, 0 ms | 367 / 233 / 533 / 67 / 734 | 367 |
| Live, 1 fps cap, pacer | stand-in, 0 ms | 18 / 235 / 501 / 38 / 2 | **38** |
| Live, 10 fps capture, pacer | **Qwen3-VL-8B, A10G** | 271 / 467 / 468 / 437 / 473 | **467** |
| Loop | Qwen3-VL-8B, A10G | 449 / 509 / 452 / 460 / 476 | 460 |
| Live, 10 fps capture, pacer | `gpt-5.6-luna`, Kiro | 2,785 / 2,778 / 2,887 / 2,635 / 2,508 | 2,778 |
| Live, 10 fps capture, pacer | `claude-haiku-5.5`, Kiro | 3,260 / 2,982 / 2,578 / 3,736 / 2,997 | 2,997 |
| Loop | `claude-haiku-5.5`, Kiro | 4,114 / 5,034 / 4,488 / 3,845 / 3,129 | 4,114 |
| Live, 10 fps capture, pacer | MiniCPM-o 4.5, A10G | 35,588 / 662, then no click in 90 s | 2 of 5 |

A two-step task opened a menu that appears at a random place and chose one item. Times run
from the button's first paint to the click on the right item:

| Model | Trials | See-to-click (ms) | Median (ms) | Wrong items |
|---|---|---|---|---|
| Qwen3-VL-8B, A10G | 5 of 5 | 1,029 / 1,018 / 847 / 996 / 1,001 | **1,001** | 0 |
| `claude-haiku-5.5`, Kiro | 3 of 3 | 6,379 / 6,671 / 5,594 | 6,379 | 0 |
| `gpt-5.6-luna`, Kiro | 3 of 3 | 4,777 / 7,324 / 6,923 | 6,923 | 0 |

- **The real loop.** Every trial took two steps: the button appeared during the first
  step, which answered "not visible", and the second step found it. The task forces that,
  since the button's 1.5 to 3.5 s delay is shorter than one step. The 10 steps took
  10.7 to 11.3 s of wall time each, of which 4.0 to 4.7 s was model time (both calls of the
  step); the rest was the CLI starting. Without the CLI, the two steps of a trial would still be
  8.0 to 9.1 s of model time.
- **The harness.** At a 30 fps capture, the live harness added under 35 ms to the
  stand-in's 300 ms think time in every trial. The loop added 65 to 295 ms on top of the
  same think time, because a change that lands mid-step waits for the next step.
- **Takeover.** A second X client moved the pointer through XTEST for the first 6 s of a
  live run, and the spike's watcher detected pointer drift from the agent's last move, not
  the XInput2 device rule this RFC proposes. The agent posted 0 clicks while it moved,
  dropped 15 moves, and clicked 1.60 s after the movement stopped (hold 1.5 s). One run with
  no person present counted 3 false takeovers, before the watcher ignored the agent's own
  motion for 50 ms. The 7 other live runs with no person counted 0, 4 of them after that change.
- **Gate.** With the target's label added to the gated list, the stand-in re-emitted its
  move on every frame: 159 moves reached the gate in 8 s and 0 clicks were posted.
- **With a real model.** Qwen3-VL-8B:
  - Takeover: 0 clicks while the pointer moved, and the first click 2.25 s after the pointer
    stopped.
  - Gate: 22 refusals, 0 clicks.
  - Menu goal "choose Delete": the agent opened the menu, then Delete was refused 26 times and
    never clicked.

  `claude-haiku-5.5`: takeover gave 0 clicks while moving and a click 2.70 s after; the gate
  gave 6 refusals and 0 clicks; Delete was refused 6 times.
- **The loop is not slow by shape.** With Qwen the loop matched the live harness (460 against
  467 ms). An unchanged screen hits the server's prompt cache, so a loop step costs about
  60 ms and the loop polls at about 15 Hz. Phase 0's real loop was slow because of the CLI
  start and the model's 2 to 4 s a call. Live's lead grows with decision time: with
  `claude-haiku-5.5` it is 2,997 ms live against 4,114 ms in the loop. What Live adds at
  any speed is that it keeps watching while a move runs, takeover, and the gate in one place.
- **Where pipelining falls short of a streaming session.** The reply in flight when a move
  lands is about the old screen and is dropped, so the model sees a move's result only in a
  request sent after it. That gap is about 0.4 s with Qwen and 2.5 to 3.5 s through Kiro,
  which is why the Kiro menu task took about 6 s. Each request pays its own prefill. The
  model keeps no memory across frames, so the adapter dedupes a repeated move itself. There
  is no audio. The gate read the model's own label for its target, not a hit-tested element.

What the spike does not show: a true streaming session, since no Gemini key was available
and MiniCPM-o's full-duplex mode did not run usefully; and task-level time on a benchmark,
which Phase 5 measures.

## Amendments to the desktop agent RFC

Live is a speed of the accepted desktop agent, so these change that RFC and need the same
maintainer's acceptance. None is assumed by this document.

1. **Settled point 5, "Local Mac only, and macOS only":** Live runs on Linux (Phase 1),
   Windows (Phase 3) and Wayland (Phase 4) too. The panel, the hold latch and its takeover
   rule are extended to those systems, with the takeover signal named under
   [Takeover](#takeover). Until this is accepted, only Phase 2 (macOS) may ship, and Phase 1
   stays a developer script.
2. **Modes:** the mode chip gains `Live`. Auto never picks it in the first release.
3. **Section 11, what leaves the Mac:** with Live on, frames go to the chosen provider under
   the consent scope `live_model_frames`, on top of the screenshot switch.

Not amended: settled point 1. Live adds no approval gate or countdown; the gate refuses
(section [Gate](#gate)).

## Migration plan

Each phase ships off by default and reverts whole.

**Phase 0: this RFC and the spike.** Done when this document merges.

**Phase 1: seam, adapter and Linux X11, headless.** Entry: met, `dispatch_structured` is on main
(`computer_use/structured.py`, #60037). The `live_models` slot, the pipelined
adapter, the pacer, the executor through `dispatch_structured`, the gate, the takeover
watcher on XInput2, and the developer script under `scripts/` (section
[Where Live starts](#where-live-starts)) that runs one task on the private desktop (Xvfb)
with no panel. Exit criteria:
1. On the spike's task with the pipelined adapter and Qwen3-VL-8B on one GPU, median
   see-to-click is at most 1.5 s over 5 trials (the spike measured 467 ms), and the menu
   task completes 5 of 5 with no wrong item. Both are measured against the Plan loop on the
   same day and the same machine. With a model this fast the loop can match Live on latency
   (the spike measured 460 against 467 ms), so latency is the bar, not the win. What Live
   must also show is criteria 3 and 4 holding while frames keep arriving, and a move whose
   screen change lands mid-request still reaching the model in the next request.
2. A frame with a password field on screen is never sent (a test page with one, frames
   counted at the adapter boundary: 0).
3. Takeover: 0 agent inputs while a `uinput` device clicks, types or moves the pointer, in
   5 runs; and 0 takeovers in 5 runs with no person.
4. A gated send is never posted, in 5 runs, including a `type` move whose text ends in a
   newline in a compose field.
5. No file under the data home or the temp directory grows during a run (counted before
   and after).
6. The adapter refuses an endpoint that is plain HTTP and not loopback (a test), and the
   developer script's documented server command binds `127.0.0.1` (checked with `ss`).

**Phase 2: macOS.** ScreenCaptureKit source, overlay exclusion, the panel's Live chip, the
microphone stream, and the consent row. Exit: the Phase 1 criteria on a real Mac, with
criterion 3 read through the existing hold (a click, key or scroll in the target pauses the
run; pointer motion holds off clicks and drags without pausing it), plus "the overlay never
appears in a sent frame" (frames dumped in a debug build and checked).

**Phase 3: Windows.** Entry: amendment 1 accepted. Windows.Graphics.Capture source with the DXGI fallback and the
capture-affinity overlay. Exit: the Phase 1 criteria on Windows 11.

**Phase 4: Linux Wayland.** Entry: amendment 1 accepted. The portal source with a restore
token. Blocked on open question 3.

**Phase 5: measured defaults.** An OSWorld-style task set run in Plan and Live on the same
machines, recorded in `docs/decisions/`. Live becomes the default speed for asks that fit
it only if task time drops and success holds within 5 points.

## Backward compatibility

Compatible. Every part is new and off by default. Plan and Realtime, the 11 tools, the
live stream to the owner and the snapshot index are unchanged. Removing the setting or
reverting a phase leaves no state, because Live writes none.

## Security considerations

- **Screen content is untrusted input that the model reads continuously.** A page can show
  text aimed at the model. The defences do not depend on the model resisting it: the move
  set is closed, every move passes the gate and `_dispatch`, the agent never posts a send
  or a delete, and only the person's ask starts a run.
- **Nothing the model or the audio says releases a gated move.** A matched send or delete
  is refused, not held, so there is nothing to confirm.
- **No new listener in Kiro Crew.** The session is an outbound connection from the gateway.
  A self-hosted model server is the person's own listener. The adapter refuses plain HTTP
  that is not loopback, and the docs give a loopback bind plus a tunnel. The spike found an
  open model server (`llama.cpp-omni`) that binds `0.0.0.0` whatever its `--host` flag says,
  so the bind is checked with `ss`, not trusted. The
  overlay and panel use the existing owner sockets.
- **The capture area is the named app by default.** Other apps' pixels leave the machine
  only after the person widens the area for that run.
- **Keys stay in the secret store** and are never shown to the model or the agent.
- **Recorded residual.** A provider that retains inputs keeps what it received. The
  consent row says so and names the provider.

## Alternatives considered

- **Make the screenshot loop faster** (smaller images, cached prefixes, Realtime's
  decision model). It keeps the turn shape: a change that lands mid-step still waits for
  the next step, as every trial of the spike's real loop did. Rejected
  as the answer to this RFC; Realtime stays for short text-only tasks.
- **Hold out for a streaming session as the first adapter.** No streaming video backend
  could be run here: Gemini Live needs a key that was not available, and MiniCPM-o's
  full-duplex mode did not run usefully. A request-per-frame model fast enough that the
  request is not the bottleneck met the bar (467 ms), so it ships first. Every request still
  pays its own prefill, and the model is blind between requests, so the streaming adapter
  stays the upgrade the seam leaves room for.
- **OpenAI Realtime with image items.** No video and a sequential tool flow. Kept as a
  possible adapter, not the first.
- **A self-hosted omni model.** Qwen3-Omni-30B needs about 79 GB of GPU memory, and
  MiniCPM-o 4.5 was fast on one GPU but could not place a click. Kept behind the seam.
- **The spike machine's CPU.** It needs no GPU, but at 2 to 4.6 s a decision it fails the bar.
- **Display capture by default.** It shows popups outside the app, but copies every other
  app's pixels to a provider. Opt-in per run instead.
- **Input Monitoring on macOS for takeover.** More exact, but a new permission that the
  desktop agent RFC deliberately left out of its first release. Revisit after Phase 2.

## Open questions

1. **Where the model runs** (blocks Phase 1). Proposed: the built-in adapter needs no key.
   It reaches an endpoint the person runs: a local GPU, or their own instance behind a
   tunnel. The Kiro registration uses the person's own login. Open: whether Kiro Crew should
   document one supported GPU setup, or leave the endpoint wholly to the person. The CPU
   path measured too slow.
2. **The secure-element search on Chromium** (blocks Phase 2 for browsers). Does each
   platform's search answer for Chromium web content within the tick? Proposed: measure in
   Phase 1 on Linux and Phase 2 on macOS; until it answers, browsers get no Live frames.
3. **Wayland portal prompts** (blocks Phase 4). Does a restore token suppress the dialog on
   GNOME and KDE for a window-scoped stream across sessions?
4. **Is 2 fps enough?** Proposed: the pacer sends the first change at once, which carries
   most desktop work. Phase 1 records tasks that fail for lack of frames, and an adapter can
   declare a higher `max_fps`.
5. **The send/delete table** (blocks Phase 2). Proposed: a closed, localized table in core,
   reviewed like the Windows chord refusals in the background-operation RFC.
6. **A confirm card for sends and deletes** (for the owner; blocks nothing). The gate
   refuses a matched move and leaves it to the person. A card that lets the agent finish
   the send after the person's click would make Live complete more tasks alone, but it is
   an approval card, which needs the owner's own decision entry
   (`docs/decisions/2026-12-22-only-the-owner-adds-an-approval-card.md`). Without one, the
   refusal stands.
