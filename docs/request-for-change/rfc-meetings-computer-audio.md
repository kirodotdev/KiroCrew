---
title: "Meetings: capture computer audio alongside the microphone"
status: draft
author: gbrunoo
created: 2026-11-09
last-audited: 2026-12-31
audited-at: 2aafa6c7
doc-pr: 33933
implementation-prs: []
tracking-issues: [2814]
supersedes: []
superseded-by: []
---

# RFC: Meetings: capture computer audio alongside the microphone

The Meetings app transcribes the microphone only, so in a headphone call the other
participants never reach the transcript, the notes, or the action items. Issue
[#2814](https://github.com/kirodotdev/KiroCrew/issues/2814) asks for an opt-in
"microphone + computer audio" source and leaves three questions to the
maintainers. This document proposes answers to those three questions, backed by
measurements made with a working implementation of the same capture outside the
Meetings app, and lays out a phased plan whose first phase changes the browser
audio graph only.

The three questions, and the answers this document argues for:

| # | Question from #2814 | Proposed answer |
|---|---|---|
| Q1 | Which platforms first? | Any Chromium browser that returns a system-audio track (Chrome/Edge 141+ on macOS 14.2+ and Windows, verified), then the desktop shell on Windows (loopback), then the desktop shell on macOS 14.2+ once Phase 0 has measured it. Until then the app tells a macOS shell user to open the dashboard in a browser. The 2026-11-09 version of this answer called the macOS shell out of scope; that was wrong, see [What changed since 2026-11-09](#what-changed-since-2026-11-09). |
| Q2 | Hide, disable, or show-then-report on unsupported platforms? | Show the option wherever `getDisplayMedia` exists, and report capability **after** the picker runs, because the only reliable signal is whether the returned stream has an audio track. Hide it only where `getDisplayMedia` is absent. Where the shell is known not to deliver audio (Linux, macOS before 14.2, and macOS until Phase 0 passes) show it disabled with the browser alternative inline. |
| Q3 | Per-start, non-persisted consent? | Yes. The source choice is made at every start, is never written to config or `localStorage`, and the recording state shows the active sources for the whole session. |

## Summary

Add a second, opt-in audio source to the Meetings transcription hook: the
computer's output, obtained with `getDisplayMedia({ audio: true, systemAudio:
"include" })`. Phase 1 mixes it with the microphone in the browser, ahead of the
existing worklet, so the `/api/ws/stt` protocol and the server are untouched.
The display video track that the API forces on us is stopped as soon as the
audio track is confirmed and is never read. No audio is written to disk. A
failed or cancelled picker, a stream without audio, and a share that ends
mid-meeting all move the meeting to `paused` with an actionable message; the
app never falls back to microphone-only after the user chose both sources.

Phase 3 (optional, independently abandonable) keeps the two sources apart so
every transcript line carries a `You` / `Others` label, which the current
single-socket protocol cannot express.

## Motivation

### Current state (core main @ `2aafa6c7`, Meetings app 0.1.8 @ `411b3492`)

Meetings left the core repository after this document was first written. It is
now the app
[KiroCrewCaptain/kirocrew-app-meetings](https://github.com/KiroCrewCaptain/kirocrew-app-meetings).
Paths below that start with `ui/` are in that repository; paths that start with
`website/` or `src/` are in core.

- The hook acquires the microphone and nothing else: `acquireMicStream()` in
  `ui/src/host/mic.ts`, called from `ui/src/hooks/useMeetingTranscription.ts`,
  which feeds one `MediaStreamSource` into the `pcm-worklet` `AudioWorkletNode`
  and opens core's `/api/ws/stt` socket itself.
- The worklet reads the first channel of its first input only:
  `process()` in `ui/pcm-worklet.js` (`const channel = inputs[0]?.[0]`). Any mix
  therefore has to happen *before* the worklet, in the Web Audio graph.
- The desktop shell answers every `getDisplayMedia` with video only:
  `createDisplayMediaHandler` in `website/electron/display-media.js`
  (`callback({ video: source })`), after the `isTrustedRequest` identity check. A renderer asking for audio
  gets a stream with zero audio tracks, with no error. The header comment of that
  module says the call site registers the handler with `useSystemPicker: true`, so
  on macOS 15+ the OS picker answers the request and this handler is the fallback.
- The Meetings manifest lists macOS, Linux and Windows (`platform.os` in the
  app's `app.json`).
- Two PRs picked answers without a ruling, and both were closed unmerged
  (#5738 on 2026-12-28, #7196 on 2026-12-29): #5738 persisted the mixed audio
  as `audio.wav` and degraded to microphone-only on a capture failure; #7196
  (stacked on #5738) gated loopback to Windows via `LOOPBACK_AUDIO_PLATFORMS`.
  Both conflicted with the premises of #2814 (no raw audio retained; no silent
  fallback). See the thread's 2026-09-02 and 2026-10-21 notes.

The split decides where the work lands: the browser path (Phases 1 and 3) is
app code only, and the one change left in core is the shell's loopback grant
(Phase 2).

### What was measured

A standalone Kiro Crew app built by the author on 2026-11-09 captures the
microphone and the computer audio as two separate tracks from the dashboard
page, so the platform behaviour below is observed, not read from documentation.
Measured on macOS 26.7, Google Chrome 156, Kiro Crew desktop shell of the same
day:

| Surface | `getDisplayMedia` result | System audio |
|---|---|---|
| Chrome 156, "Entire Screen" + "Share system audio" ticked | video + audio track | **yes** (transcribed) |
| Chrome 156, "Entire Screen", toggle left off | video only, no error | no |
| Chrome 156, Chrome Tab | video + tab audio | tab only |
| Kiro Crew desktop shell (Electron) | video only (`callback({ video: source })` in `display-media.js`) | no |
| Chrome, before granting *Screen & System Audio Recording* in macOS Privacy settings | `NotAllowedError` | no, until Chrome is restarted after the grant |

Two consequences for the design:

1. The browser gives no capability signal before the picker: the same call
   returns audio or not depending on a toggle the user ticks inside the picker.
   Capability has to be reported after the fact (answers Q2).
2. The desktop shell returns video only because its handler grants video only
   (`callback({ video: source })`), not because Electron lacks system-audio
   capture. Windows loopback is documented
   (`callback({ video, audio: "loopback" })`) and is in scope. For macOS,
   Electron documents two routes, neither measured in the shell yet; see the
   next section.

Chrome added the system-audio toggle on macOS in version 141 on macOS 14.2+
(where Apple added third-party system-audio capture); earlier Chrome on macOS
has no toggle, which is why the table above fixes the floor at 141.

### What changed since 2026-11-09

**Correction.** The first version of this document said that Electron on macOS
had no path to system audio, and that
[electron/electron#47490](https://github.com/electron/electron/issues/47490)
was open. Both statements were wrong on the day they were written. The issue
was closed as completed on 2026-08-11, with the maintainer note that
system-audio loopback works on macOS 14.2+ from Electron 39 through Core Audio
taps ([electron/electron#49717](https://github.com/electron/electron/pull/49717)).
The Q1 answer, the non-goals, the desktop shell section and Phase 0 are
revised accordingly.

**Meetings moved** to its own repository; see *Current state* above.

What Electron documents for macOS, next to what the shell ships. The shell
figures were read from the installed desktop build 0.17.0-6 on 2026-12-31:
Electron 44.9.1, with `NSAudioCaptureUsageDescription` present in its
`Info.plist`. Nothing in this table has been run in the shell itself; the
handler route was measured on the same Electron version, see *Measured on
2026-12-31* below.

| Route | Needs | In the shell today |
|---|---|---|
| Handler grant: `callback({ video, audio: "loopback" })` | Electron 39+, macOS 14.2+, the `NSAudioCaptureUsageDescription` key, and the user's *System Audio Recording* permission ([desktopCapturer, macOS 14.2 or higher](https://github.com/electron/electron/blob/main/docs/api/desktop-capturer.md#macos-versions-142-or-higher)) | Available on the shipped Electron. The handler only runs where the system picker does not: on macOS 14.2 to 14.x, or on macOS 15+ if the registration stops using the system picker for this request. |
| System picker: `useSystemPicker: true` | macOS 15+ and an Electron that carries [electron/electron#51243](https://github.com/electron/electron/pull/51243), where the stream includes system audio when the page asks for audio. The change is merged to the 46 branch and listed under 47.0 in Electron's breaking-changes document. | Not available on the shipped Electron 44.9.1: the picker returns video only. A probe after an Electron upgrade. |

Two details matter for the design:

- Electron's documentation for the 44 line still describes loopback as Windows
  only in `session.md`; its `desktop-capturer.md` and the `main` branch describe
  macOS 14.2+. The second is the current statement.
- With the usage key absent, Electron documents a dead audio stream with no
  error and no fallback to the older screen-recording path. What a *refused*
  permission looks like to the renderer (no track, an ended track, or a silent
  one) is not documented, so Phase 0 measures it: the "stream returned without
  an audio track" check of Q2 may not be enough in the shell.

### Measured on 2026-12-31

The handler route was run outside the shell: a bare Electron 44.9.1 window
(Chromium 152, macOS 26.7.5, arm64) loaded the author's standalone app from the
local dashboard and answered its `getDisplayMedia` call with a screen source
and `audio: "loopback"`.

| Case | What the page received |
|---|---|
| Screen recording allowed for the Electron app | One video track and one audio track (label `System audio`, `live`, not muted). The audio peak was between 0.45 and 0.55 in each of six consecutive 5-second windows while another application played speech, and the app transcribed that speech as `Others` (10 segments, next to 1 `You` segment). |
| Screen recording refused | `desktopCapturer.getSources` failed in the handler, the handler denied the request, and the page's call rejected with `AbortError: Invalid capture constraints`. |

So Electron 44.9.1 delivers system audio on macOS through the handler grant,
and a refused screen-recording permission is a rejection the page can see, not
a silent track. Still not measured: the same grant inside the shell's own
build, a refused system-audio permission, and the system-picker route.

## Goals

- Transcribe both local and remote participants of a call from a browser tab,
  with no virtual audio device and no extra daemon.
- Keep the STT protocol, the server, and the providers unchanged in Phase 1.
- Explicit, per-start consent; a persistent indicator of the active sources;
  explicit failure states that never silently degrade.
- No video processed, stored or transmitted; no raw audio retained.
- Localized and accessible controls, consistent with the Meetings UI.

## Non-goals

- System audio in the desktop shell on Linux, and on macOS before 14.2:
  Electron documents loopback for Windows and macOS 14.2+ only.
- Speaker diarization. Phase 3 gives per-source labels, not per-person ones.
- Recording audio to disk (#5738's `audio.wav`). Explicitly excluded by #2814.
- Changing `pcm-worklet.js` to take two inputs. Mixing in the graph is simpler
  and keeps the app's worklet the same as the one core uses for dictation.

## Design

### Source selection (Q3)

The transcript panel's start control gains a source choice, rendered before
capture starts and re-rendered at every start:

- **Microphone** (default, current behaviour).
- **Microphone + computer audio**.

The choice lives in component state of the start flow only. It is not a
config key, not a `localStorage` key, and not remembered across meetings or
restarts. Choosing the second option is the consent; there is no further
confirmation dialog, because the OS/browser picker that follows is itself a
consent step the user cannot skip.

### Capture graph (Phase 1)

```
getUserMedia(mic) ──► MediaStreamSource ─┐
                                         ├─► GainNode (sum) ─► pcm-worklet ─► /api/ws/stt (unchanged)
getDisplayMedia(system audio) ─► MediaStreamSource ─┘
```

- `getDisplayMedia` is called with `video: { frameRate: 1, width: 320, height: 180 }`
  (video is mandatory per the specification), `audio: { echoCancellation: false,
  noiseSuppression: false, autoGainControl: false }`, `systemAudio: "include"`,
  `selfBrowserSurface: "exclude"`, `surfaceSwitching: "exclude"`,
  `monitorTypeSurfaces: "include"`. The video track is stopped immediately after
  the audio track is confirmed present and is never attached to any node, canvas,
  or element.
- Microphone constraints keep `echoCancellation: true`: the mix would otherwise
  contain the remote voices twice when the user listens on speakers (once from
  the system track, once leaking into the microphone).
- Both sources connect to one `GainNode`; Web Audio sums them. A second
  `GainNode` per source allows a fixed -3 dB on each to avoid clipping on
  overlap. The worklet is unchanged.
- Nothing new is written to disk, the transcript JSONL stays the only artifact.

### Indicator and failure states

While capture is active, the compact caption and the transcript panel header
show the active sources, as text with an icon, not colour alone (for example
"Transcribing: microphone + computer audio"). The indicator stays for the
whole meeting.

| Event | Behaviour |
|---|---|
| Picker cancelled (`NotAllowedError` with a user-dismissal message) | meeting stays `idle` (if starting) or moves to `paused`; message "Computer audio was not shared"; actions: *Share again*, *Continue with microphone only* (explicit, logged as a new choice) |
| OS permission refused (`NotAllowedError`, "permission denied by system") | same, with the platform hint (macOS: *System Settings › Privacy & Security › Screen & System Audio Recording*, then restart the browser) |
| Stream returned without an audio track | video track stopped; same as cancelled, with "the share had no audio: choose Entire Screen and tick Share system audio" |
| Audio track `ended` mid-meeting (user clicked *Stop sharing*) | meeting moves to `paused`; message names the lost source; *Share again* resumes |
| `getDisplayMedia` absent | second option hidden |
| Shell known not to deliver audio (Linux, macOS before 14.2, and macOS until Phase 0 passes) | second option shown disabled, with "open the dashboard in Chrome or Edge" and the URL |

In no case does the app continue microphone-only after the user chose both
sources without the user choosing it again.

### Desktop shell (Q1: Windows first, macOS after Phase 0)

`website/electron/display-media.js` returns `callback({ video: source, audio:
"loopback" })` on Windows when the request asks for audio and passes
`isTrustedRequest`. On Linux the handler is unchanged (video only). The
renderer detects the shell (`navigator.userAgent` contains `Electron`) and the
OS from the user agent string, and applies the Q2 rule above.

On macOS the two routes of *What changed since 2026-11-09* trade different
things:

- **System picker after an Electron upgrade** (proposed default). The shell
  keeps `useSystemPicker: true`, so the person picks what to share in the OS
  picker, which is the second consent step this design relies on (Q3). It needs
  no change in `display-media.js` and waits for the Electron upgrade.
- **Handler grant on the shipped Electron.** Works without an upgrade, but on
  macOS 15+ the shell would have to answer this request with its own handler,
  which grants a whole screen with no OS picker. The consent would then rest on
  the in-app choice and the one-time *System Audio Recording* prompt. It
  is the natural route on macOS 14.2 to 14.x, where the handler already runs.

Phase 0 measures both before either is chosen.

### Phase 3: source provenance (optional)

Keep the two `MediaStreamSource`s on separate worklets and separate STT
sessions, label finals `You` (microphone) and `Others` (computer), and merge by
timestamp in the transcript. This is what the author's standalone app does and
it produces usable attribution without any diarization model. Costs: a second
provider session per meeting (billed for Transcribe; it counts against the
concurrent-session cap in `dashboard/stt_stream.py`), and a `source` field on the
`dispatch` payload. Independently abandonable; Phase 1 does not depend on it.

## Phases

### Phase 0: probe system audio in the desktop shell on macOS

Exit criteria: a written verdict (PR description plus a line in this RFC) on
three points, measured in a build of the shell on macOS 14.2+:

1. Handler grant: does `callback({ video, audio: "loopback" })` on the shipped
   Electron give the renderer an audio track that carries the sound of another
   application?
2. Refused permission: what does the renderer receive when the person refuses
   *System Audio Recording* (no track, an ended track, or a silent one)?
3. System picker: on an Electron that carries electron/electron#51243, does
   `useSystemPicker: true` on macOS 15+ return system audio when the page asks
   for audio?

Point 1 was answered yes on a bare Electron 44.9.1 on 2026-12-31 (see
*Measured on 2026-12-31*); it remains to repeat it in a build of the shell.
Points 1 and 2 are blocked on nothing; one afternoon. Point 3 waits for the
Electron upgrade, and its expected answer, from Electron's documentation, is
yes. Point 2 is unknown.

### Phase 1: browser capture, mixed before the worklet

Scope, all in the Meetings app repository: `ui/src/hooks/useMeetingTranscription.ts`
(second source, mix, failure handling), `ui/src/components/TranscriptPanel.tsx`
start control and indicator, the `ui/i18n` keys, vitest coverage of the state
machine in `ui/tests` (cancelled picker, no-audio stream, track ended). No
change in core: the socket, the server and the providers stay as they are.

Exit criteria:
- In Chrome or Edge 141+ on macOS 14.2+ or Windows, a meeting started with both
  sources transcribes speech played by another application.
- Choosing both sources and cancelling the picker leaves the meeting not
  transcribing, with the message visible; no microphone audio reaches the socket.
- Stopping the share mid-meeting moves the meeting to `paused` within 2 s.
- The choice is not present in config or `localStorage` after a restart.
- No file other than the existing per-meeting files is created.

### Phase 2: desktop shell loopback (core)

The only phase that changes core. Two steps, each its own PR:

- **Windows.** Scope: `display-media.js` audio grant on Windows behind
  `isTrustedRequest`; unit test in `website/electron/test/display-media.test.js`.
  Exit criteria: the desktop shell on Windows transcribes computer audio; the
  macOS and Linux shells are unchanged in behaviour (video only).
- **macOS 14.2+.** Blocked on Phase 0 and on the choice between the two routes
  of the *Desktop shell* section. Exit criteria: the desktop shell on macOS
  transcribes computer audio; a refused permission ends in the failure state of
  the table above, not in a silent transcript.

### Phase 3: source provenance (optional)

As described above. Blocked on a maintainer decision about the second provider
session.

## Migration and compatibility

No stored data changes. Meetings started with the microphone only behave as
today. The STT WebSocket protocol is unchanged in Phases 1 and 2.

## Security considerations

- Capturing other people's voices is the sensitive part. The consent is
  explicit, per start, and visible for the whole meeting; the browser or OS
  picker is a second consent the app cannot bypass.
- The display video track is a capability we do not want. It is stopped before
  any node sees it and never leaves the renderer. A test asserts that no
  `MediaStreamTrack` of kind `video` is connected to the audio graph.
- No raw audio is retained; redaction of transcripts at the `dispatch`
  boundary is unchanged.
- The shell change widens the display-media grant to include loopback audio,
  on Windows first and on macOS 14.2+ after Phase 0, still behind
  `isTrustedRequest`. Loopback is the whole machine's output, not one
  application's. On macOS the handler-grant route has no OS picker in front of
  it, which is why the system-picker route is the proposed default there.

## Alternatives considered

- **Virtual audio device (BlackHole, VB-Cable).** Works everywhere but requires
  a per-machine driver install and routing; rejected by #2814 as well.
- **Native helper spawned by the backend** (Core Audio process tap on macOS
  14.2+, WASAPI loopback on Windows). Larger surface (a signed native binary
  per platform, TCC prompt attributed to the app). Electron now exposes the
  same Core Audio tap through loopback, so this is only the fallback if both
  macOS routes fail in Phase 0.
- **Mixing inside the worklet with a second input** (#5738). Changes a worklet
  shared with dictation and needs #9246's resampler to handle two channels;
  summing in the graph is smaller.
- **Separate STT sessions from the start** (Phase 3 here). Better provenance,
  more cost; #2814 prefers the mixed stream first, and this document agrees.

## Open questions

1. Where is this decided, now that Meetings has its own repository? Phases 1
   and 3 are app code; only Phase 2 is core. Q3 (consent) covers both.
2. Phase 0: which macOS route does the shell take, the system picker after an
   Electron upgrade or the handler grant on the shipped Electron?
3. Phase 3: is a second provider session per meeting acceptable for Transcribe
   users, or should provenance be limited to local providers?
4. Should "Continue with microphone only" after a failed share be offered at
   all, or should the only way out be to start the meeting again? #2814 reads
   as the latter; the design above offers the explicit button because a second
   full start loses the typed broadcasts already made.

## Provenance

Measurements and the two-track reference implementation: gbrunoo, 2026-11-09,
macOS 26.7, Google Chrome 156.0.8078.81, Kiro Crew desktop shell of the same
date. Thread context: #2814 comments of 2026-09-02, 2026-09-25, 2026-10-21 and
2026-11-05 (operator bolichen97 asked for a design through this process).

Revision of 2026-12-31, after the #2814 comment of 2026-12-19 by inariku, who
pointed out the Meetings move and the closed Electron issue. Code citations
are against core `2aafa6c7` and the Meetings app `411b3492` (0.1.8). The
Electron facts are read from Electron's documentation and issue tracker, and
the shell's Electron version and usage key from the installed desktop build
0.17.0-6. The handler route was measured the same day on a bare Electron
44.9.1 (gbrunoo, macOS 26.7.5); nothing has been measured inside the shell's
own build yet (Phase 0).
