---
title: Skydive-style realtime voice session
status: draft
author: tienbm92
created: 2026-12-19
last-audited: 2026-12-19
audited-at: 743a076cfe
revision: 3
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Skydive-style realtime voice session

- Status: draft. Nothing built; it changes no code. A maintainer's design sign-off
  is requested before Phase 0. Phase 0 is the only phase that promises a number
  rather than asking for one.
- Revision 2 (2026-12-19) folds in the review round and four owner decisions:
  consent for the whole feature lives in the Settings toggle, not in per-action
  prompts (§7, Security); a barge-in ducks the sound first and confirms against
  the transcript before it cuts (§3, §4); a spoken **Stop** word becomes a cut
  distinct from an interrupt (§3); and the session no longer dies when its slot
  loses focus (§1, §2). The investment decision moved from first-audio to
  first-action (Metrics, gates).
- Revision 3 (2026-12-19) folds in an independent architecture review against the code,
  plus one owner decision. The review's blockers: the turn reaction is driven by what the
  server *answers* (`steered` / `queued` + `queue_id`), not by a capability the browser
  reads — no such field exists client-side (§3, *Current state*, *Limits*); a spoken Stop
  takes the existing `stop_turn` path, which already rejects the approval cards that stop
  waits on and withdraws an open `ask_question`, so the rule is "voice never **approves**
  a governance card; Stop may **reject** one, as it does today" (§2, §3, §6, Security);
  and the eval harness cannot measure the browser-side metrics at all, so Phase 0 splits
  into a server measurement and a browser one (§*Method*, gates). The majors restate the
  phase order around a minimal send path, add the stop-word latency metric, the repeated
  Stop, the socket's real caps, the mic hand-off's actual reach, the three playback owners
  and what can be ducked, who owns the final transcript, and how the phases split into
  pull requests. Each reviewer point was re-checked against the code before it was written
  in; where a claim could not be confirmed it is labelled as such.
- Author: tienbm92
- Created: 2026-12-19
- Related: [`stt-streaming.md`](../system-specs/modules/stt-streaming.md),
  [`voice-streaming.md`](../system-specs/modules/voice-streaming.md),
  [`computer-use.md`](../system-specs/modules/computer-use.md),
  [`harness-parity.md`](../system-specs/modules/harness-parity.md),
  [`route-access.md`](../system-specs/modules/route-access.md),
  [rfc-computer-use-desktop-agent.md](rfc-computer-use-desktop-agent.md),
  [rfc-pluggable-speech-providers.md](rfc-pluggable-speech-providers.md),
  [rfc-chat-steering-context.md](rfc-chat-steering-context.md),
  [rfc-bot-hears-user-card-answers.md](rfc-bot-hears-user-card-answers.md),
  [decision: voice is not deprecated](../decisions/2026-11-24-voice-is-not-deprecated-and-voice-global-takes-on-or-off.md)

## Summary

Dictation today is push-to-talk: press, speak, release, and the transcript lands in
the composer. A spoken reply begins once the turn has produced text. The two halves
never overlap, and between them the person is silent and blind — they wait for a
recording to end, then wait for a turn, then read the screen.

A *voice session* holds one slot with one open microphone and one spoken channel for
as long as the person wants it, so the agent can be interrupted while it talks or
works, can begin on what it has heard so far, and narrates what it is doing in the
order it does it. That is the shape people mean by "Skydive-style": say one thing,
the agent starts on the machine, speaks while working, reacts to being cut in on, and
asks instead of guessing.

This RFC keeps the **text turn as the only thing that reaches the model**. It adds no
speech-to-speech lane, no model call of its own, and no new execution path: every spoken
utterance becomes either a user message or steer on an existing chat slot, or an answer to
an already-open question card. ("No second LLM" is about this RFC's own layer: the product
already ships an *optional* background judge for end-of-utterance, `stt.endpointing`, off by
default; a session adds none and inherits whatever the person already turned on — §2, §9.)
What is new is the layer that decides *who holds the floor* — duck or cut the sound, halt
the turn with a spoken stop word, steer it, queue behind it, or wait for an answer — and the
narration that speaks what the turn already reported.

Keeping the turn text-only is not a shortcut. The tool gate, the approval cards, the
redaction that runs before any text reaches a synthesiser, the SEL audit trail, the
transcript and the per-harness capability cards all sit on the text path
(`AGENTS.md`, [harness-parity](../system-specs/modules/harness-parity.md)). A voice
lane that reached a model directly would route around every one of them, and
`agent.provider` is fixed to `acp`
([oss-fork-boundaries](../system-specs/oss-fork-boundaries.md)).

## Motivation

### What the target experience is made of

Six behaviours, taken from the Skydive-class products and their open reimplementations
(read 2026-12-19, see *Prior art*):

1. **Barge-in.** Speech from the person while the agent talks or acts stops the sound
   immediately and reaches the turn within one beat.
2. **Start before the sentence ends.** Work begins on a stable partial transcript and is
   re-pointed if the final differs.
3. **Narration.** Each step is said out loud ("opening the file…", "done, three changes")
   rather than only drawn in a feed.
4. **One channel, summoned from anywhere.** A global shortcut and a small overlay, so the
   person never switches windows.
5. **A stop that is physical.** One press — a key, a chord, the button — ends sound, mic
   and work together. This design adds a spoken fourth (§3): hands on the task, one word
   halts the work without ending the session.
6. **Ask on conflict.** Ambiguous or contradictory data raises a question the person
   answers, in the same channel, rather than a guess.

### Current state (read at `d68f70ba58`)

Every row was grepped for both the definition and its callers; the claim column is what
main does today, not what a doc plans.

| Piece | On main | Where | What is missing |
|---|---|---|---|
| Streaming recognition | Yes. Browser streams 16 kHz mono Int16 PCM; server relays `ready` / `status` / `partial` / `final` / `endpoint` / `error`. | `src/kiro_crew/dashboard/stt_stream.py` (`api_ws_stt`), `website/src/hooks/useStreamingStt.ts` (`useStreamingStt`) | Bound to one recording per press. A session wants a socket that outlives an utterance, and the two caps are harder than they read: `_MAX_STREAM_DURATION_SECS` is 300 and `_enforce_deadline` closes on the clock — it stops reading, drains what it accepted and relays a trailing final if one lands, but it waits for no utterance boundary; and `_MAX_CONCURRENT_SESSIONS` is 3 counted **across the whole gateway** (one module-level `_active_sessions`, shared with dictation, other tabs and the meetings app), over which `api_ws_stt` raises 503 `too many concurrent STT sessions` (§7). |
| Energy VAD + semantic endpointing | Yes. Noise-floor-tracking VAD, and a background model that judges an utterance complete. | `src/kiro_crew/stt/vad.py` (`Endpointer.push`, `VadState`), `src/kiro_crew/dashboard/stt_stream.py` (`_Endpointer.note_final`, `_classify`) | The verdict only tells the composer it *may submit*. No consumer uses it as a turn-taking signal, and nothing is decided before it. Two bounds on it: the `endpoint` frame exists **only** with `stt.endpointing` on, which `sections_stt.py` declares default `False` and `_build_endpointer` refuses to build without it, and judging one costs a background model call of its own; the energy endpoint's grace is `stt.silence_ms` (700 by default, `DEFAULT_SILENCE_MS`), read from the **server** config where `AudioEndpointer(silence_ms=cfg.stt.silence_ms)` is constructed (§2, §8). |
| Speech onset signal | Computed, not surfaced, and **only on one engine**. The local session's audio read loop calls into the endpointer the moment VAD sees its first qualifying frame. | `src/kiro_crew/dashboard/stt_stream.py` (`_run_local_session` → `_note_received_speech` → `_Endpointer.note_speech`) | `note_speech` records state only; no frame reaches the client, so a server-driven barge-in cannot exist today. The helper, Apple and `codex` session paths (`_run_apple_session`, `_drive_helper_session`, `run_codex_session`, `_run_registered_session`) run no local VAD at all, so they have no onset to surface either: on those engines the browser's live input level (`useStreamingStt` `onLevel`) is the *only* onset source. The socket handler audits a `caller` (`request.remote or "dashboard"`), never a slot, so a server-side onset record cannot be attributed to a session (§1, §9). |
| Half-duplex guard | Yes, and deliberate: starting a recording stops playback so the recogniser does not capture synthesised speech. | `docs/system-specs/modules/voice-streaming.md` §"Interruption"; `website/src/hooks/websocket/voicePlayback.ts` (`stopVoice`, the `voice-stop` listener) | It fires on a *press*, a *send* and a manual read — never on *speech*. A person who talks without pressing interrupts nothing. |
| Spoken reply, streamed per sentence | Yes. Sentence-split chunks synthesis, and auto-speak reads a streaming reply as it arrives, redacting before audio. | `src/kiro_crew/voice_reply.py` (`streaming_voice_reply`, `split_sentences`), `src/kiro_crew/dashboard/chat_voice.py` (`api_voice_synthesize`), `voice-streaming.md` §"Dashboard auto-speak" | It speaks **reply text** only. No step, tool or progress line is ever spoken; `chat_voice.py` never reads tool events. |
| Cancel a synthesis | Yes, keyed by `(slot, request_id)`, with a record that rejects a late synthesis POST. | `src/kiro_crew/dashboard/chat_voice.py` (`api_voice_cancel`), `src/kiro_crew/dashboard/routes/sessions.py` | Nothing calls it because the person started talking. |
| Steer a running turn | Yes, and **the server decides, not the caller**. `api_chat` routes into `steer_into_running_turn` when the slot is live and answers `{"steered": true}`; when it cannot, it enqueues and answers `{"queued": true, "queue_id": …}`. The mid-turn delivery differs per harness behind that answer. | `src/kiro_crew/dashboard/chat_api/chat_send.py` (`api_chat`, `steer_into_running_turn`), `src/kiro_crew/acp/session_handle_steering.py` (`steer`), `src/kiro_crew/agent_sdk/backends_turns.py` (`ACP_BACKENDS_STEER`, `ACP_BACKENDS_STEERING_REQUEST`, `ACP_BACKENDS_STEER_CONCURRENT_PROMPT`), `src/kiro_crew/providers/acp.py` (`supports_steer`) | Only a keyboard send uses it. No voice path reaches it. Nothing in `website/src` exposes a steering capability to the page — `supports_steer` is server-side (`LLMProvider`, `AcpSessionProvider`) and greps empty in the frontend — so a voice client reads the **receipt**, not a flag (see *Limits the backend imposes*, §3). |
| Stop a turn | Yes: cooperative stop escalating to reset, with a queue the caller can preserve. **A second call while the first is still `soft_pending` escalates to a hard kill whatever the caller meant** (a button re-press is read as a new decision), unless the caller passes `escalate=False` as `turn_control.stop_target` does for a call that may be a retry; each stop opens a `stop_event` card and takes a `stop_report_hold`. | `src/kiro_crew/session_lifecycle_parts/turn_stop.py` (`stop_turn`, `cancel_current`), `src/kiro_crew/dashboard/chat_api/turn_stop.py` (`api_chat_slot_stop`, `api_chat_slot_interrupt`, `stop_slot_turn`, `_open_stop_event_card`), `src/kiro_crew/dashboard/stop_report_hold.py`, `src/kiro_crew/dashboard/session_control_parts/turn_control.py` (`stop_target`), `src/kiro_crew/dashboard/stop_retry.py` (`WINDOW_SECS`) | The escalation ladder is bounded by the harness's answer to cancel, not by Kiro; there is no measured figure for it. Nothing de-duplicates a stop that arrives twice in a second — a speech matcher will produce exactly that (§3). |
| Stop affordance | Yes: `idle` → `soft_pending` → `killing` with a re-enable escape after a fixed wait. A **single** `Escape` already stops read-aloud speech, from a capture-phase listener that deliberately does not swallow the key, and marks the event in `speechStopKey` so the composer's and page-wide Escape layers leave that press alone. | `website/src/hooks/useStopEscapeHatch.ts` (`KILLING_ESCAPE_MS`), `website/src/components/ChatInput.tsx`, `website/src/hooks/useKeyboardShortcuts.ts`, `website/src/utils/speechStopKey.ts` (`noteEscapeStoppedSpeech`), `website/src/hooks/websocket/voicePlayback.ts` (`stopVoice`) | No double-tap gesture, no global key; the composer must be reachable. `Esc Esc` cannot be a new listener beside that one — it has to be sequenced over it, or the first press silently spends itself stopping audio (§3, §7). |
| Queue while busy | Yes. Messages park and drain into the next turn, and **the one act the review asked for already exists**: `api_chat_slot_interrupt` with a `queue_id` stops the running turn with its queue preserved (`preserve_queue=True`) and dispatches that card next; the composer client is `api.interruptSlot`. | `src/kiro_crew/dashboard/chat_turn/queue_drain.py`, `queue_hold.py`, `src/kiro_crew/dashboard/chat_api/turn_stop.py` (`api_chat_slot_interrupt`), `website/src/api/client/chat.ts` (`interruptSlot`) | Voice has no path to it. A queued receipt is the signal that says the act is needed (§3), and nothing today turns a transcript into that call. |
| Ask the person a question | Yes. A blocking card whose tool call waits for the answer, and **a stop already settles it**: `_unblock_pending_waits` releases the wait as `withdrawn` alongside rejecting pending approvals. | `src/kiro_crew/mcp_tools/control.py` (`ask_question`), `src/kiro_crew/dashboard/handlers/ask_question.py`, `src/kiro_crew/dashboard/interaction_coordinator.py`, `src/kiro_crew/dashboard/chat_handlers.py` (`_unblock_pending_waits`, `_reject_pending_approvals`) | Answers arrive by click or keyboard. A transcript cannot settle a card; the closest precedent is a bot answering one from chat text ([rfc-bot-hears-user-card-answers.md](rfc-bot-hears-user-card-answers.md), `implemented`). The withdrawal is total — a session that wants a stop word to mean "cancel this answer, keep asking" needs the narrower rule of §2/§6, not this one. |
| Playback owners | Three, and none of them has a volume. Streaming PCM plays through `VoicePcmPlayer`, which builds `AudioBufferSourceNode`s on an `AudioContext` and stops them — no `GainNode` anywhere in it; a completed clip plays through an `<audio>` element held in `activeAudioRef`; and the browser-speech fallback speaks through `window.speechSynthesis`, which only pauses, resumes and cancels. | `website/src/lib/voicePlayback.ts` (`VoicePcmPlayer`), `website/src/hooks/websocket/voicePlayback.ts` (`activeAudioRef`, `stopVoice`), `website/src/lib/clientSpeech.ts` (`speakOnClient`, `pauseClientSpeech`, `resumeClientSpeech`) | **Nothing can be ducked today.** There is no gain, volume or attenuation call on any of the three paths, so §3's "duck first, cut later" is new capability, and it is achievable on the two routed paths (a `GainNode` for the player, `volume` for the element) but **not** on `speechSynthesis`, whose only soft stop is silence. That bounds what `barge_in` can promise (§3, §4, Migration Phase 1a). |
| Global shortcut, overlay, mic hand-off | Partly, for the desktop agent only, and the hand-off is **not general**: `desktop-agent:claim-mic` is answered only when the sender is the panel (`fromPanel` in `ipc.js`), every other dashboard document then hears `desktop-agent:stop-other-voice`, and `mic-owner.js`'s `status()` answers `"unknown"` for any platform but darwin (`ask()` reports `unavailable` there too). | `website/electron/runtime/desktop-agent/` (`index.js`, `hotkey.js`, `mic-owner.js`, `panel-window.js`, `run-stop.js`), `website/electron/runtime/desktop-agent/ipc.js` (`fromPanel`, `desktop-agent:claim-mic`, `desktop-agent:mic-status`), `website/electron/preload.js` (`claimMic`, `onStopOtherVoice`), `src/kiro_crew/dashboard/routes/system.py` (`/api/computer-use/desktop-agent/*`), `website/electron/global-hotkey.js` (`bindGlobalHotkey`), `website/electron/shell-shortcut-reservations.js` (`reserve`, `isReserved`) | It is a computer-use surface, not a chat session. No session shortcut exists for a normal chat; `website/electron/mochi/shortcuts.js` (`ACCELERATORS`) deliberately wires no voice chord. A chat-session renderer **cannot claim the mic today** — reaching that hand-off means a new IPC seam (a shell change), and plain web has no shell claim at all (§7, Security). |
| Speech plumbing to build on | Yes. Providers are pluggable per edition; `codex` already adapts a realtime voice transport for recognition. | `src/kiro_crew/speech_providers.py` (`registered_stt_names`, `streaming_stt_names`), `src/kiro_crew/stt/codex.py`, [rfc-pluggable-speech-providers.md](rfc-pluggable-speech-providers.md) | Nothing to add. A session must read these, not re-implement them. |
| Latency telemetry | Partial. `first_partial` and `first_audio` are recorded per session and per synthesis, as closed buckets. | `src/kiro_crew/metrics/voice.py` (`latency_bucket`, `stt_session_end`, `tts_request_end`) | Buckets, not samples: the product destination takes counters and gauges only (`src/kiro_crew/metrics/product_metrics.py`), so p50/p95 cannot come from telemetry. And `first_partial` is measured from socket open, not from the end of speech. |
| Full-duplex session | **No.** No module, symbol or test owns a voice session; `duplex` appears only in unrelated `multiprocessing` pipe calls. | — | The whole arbiter, the echo guard, and the session lifecycle. |
| Echo handling | **No.** No `echoCancellation`, `noiseSuppression` or `autoGainControl` constraint is requested anywhere in `website/src` or `website/electron`; the browser default applies and nothing asserts the agent's own speech is not transcribed. | — | A measured answer, and a guard that does not depend on one. |
| Speculative start | **No.** The endpoint verdict only permits a submit; the desktop agent RFC plans a planner start on a stable partial as its unbuilt Phase 3. | `stt_stream.py` (`_Endpointer`), [rfc-computer-use-desktop-agent.md](rfc-computer-use-desktop-agent.md) §"Phase 3" | — |

### Prior art (community, read 2026-12-19)

Ideas only. Every project below was read through its own README; none of its code was
copied or paraphrased into this repository, and the licenses are recorded so a later
reviewer can check that the constraint held.

| Project | License | What it contributes |
|---|---|---|
| [icodehq/icode-dive](https://github.com/icodehq/icode-dive) | Apache-2.0 | One realtime model end to end: microphone PCM from an AudioWorklet straight into a realtime session, spoken audio back out, no separate recogniser, and `Interrupt` / `Stop` / `Esc` as three distinct cuts. Its own probe table reports VAD barge-in as the passing row. The design is the opposite pole to this RFC; it is here as the case this RFC must answer, not adopt. |
| [ThinkFlowLab/openSkydive](https://github.com/ThinkFlowLab/openSkydive) | Apache-2.0 | Duplex stated plainly — "the agent listens while it speaks and works" — plus a small event contract (`step`, `confirm`, `done`, `failed`) shared by three language tests, an edge that glows blue while working and amber when it needs you, and the honest detail that your input cannot be told apart from the agent's own clicks *during a step*, which is why it needs both a pause-on-touch and `Esc Esc`. |
| [Nexting-ai/open-skydive](https://github.com/Nexting-ai/open-skydive) | MIT | Publishes numbers with their path attached: ~620 ms from end of speech to a virtual target for a supported local command, seconds when the model must read the board, and a stated 170 ms goal; interrupting stops *further* input while changes already made remain, and the bar waits for a verified outcome before the final answer. Also the sharpest note on capability: an agent that accepts text turns still needs a transcript — attaching audio to it buys nothing. |
| [TianyuCodings/NanoSkydive](https://github.com/TianyuCodings/NanoSkydive) | MIT | A ~560-line loop: actions execute the moment their line is parsed, so the loop costs milliseconds and the first action lands ~1–1.5 s after the model's first token; the kill switch is a physical gesture — move the mouse, or park the pointer in a corner — that works before the first action too. |
| [RealtimeAgents/awesome-skydive-agents](https://github.com/RealtimeAgents/awesome-skydive-agents) | CC0-1.0 | The map (~31 builds) and [Realtime-Bench](https://github.com/RealtimeAgents/Realtime-Bench) (MIT): tasks where the world keeps changing while the agent acts, so a task succeeds only if the agent acted while the outcome was still reachable. That is the right ruler for a voice session, and it is a benchmark, not a product number. |

No number above is a target for Kiro Crew: each is measured on its own provider, its own
loop and its own machine. OpenAI's own Skydive figures are self-published and are not
used anywhere in this document as a bar.

### Problems

1. **The person holds the floor only by holding a key.** Any speech that is not preceded
   by a press is invisible to the system, so a correction spoken during a 30-second turn
   is simply lost.
2. **Silence is the only feedback.** A long turn is a silent window. Auto-speak can read
   the final text aloud, which is the least useful moment to hear it.
3. **Turn-taking is a click.** To change course the person must find the composer, then
   the Stop button, and hope the harness honours the cancel.
4. **The agent's questions expect eyes.** `ask_question` holds a tool call until a card is
   answered, which is wrong in a channel where the person is not looking at the screen.
5. **Nobody knows what any of this costs in milliseconds.** The only speech-latency data
   on main is two bucket attributes on a counter, measured from the wrong instant. Every
   decision below would otherwise be made on vibes.

## Goals

- A voice session that can be entered and left with one chord, in which the person may
  speak at any time and the system reacts.
- Consent lives in the switch: a session starts only with `voice_session.enabled` on, and
  nothing ever asks for a per-action key confirmation. That is an owner decision (2026-12-19);
  §7 and *Security* name what it accepts in exchange.
- Barge-in whose *sound* response is bounded by Kiro alone — a duck at once, a full cut only
  once the speech has proven to be the person and not the agent's own echo — and whose
  *turn* reaction is the existing send path read by its receipt: `steered` is done, `queued`
  is what a change of course has to follow up with the existing interrupt act (§3).
- A stop that can also be spoken: a short stop word ends sound and turn, sends nothing to
  the model, and leaves the session in `listening`. It is a different cut from an interrupt
  (§3), because wanting the agent to change course and wanting it to halt are different wants.
  It approves nothing; because it rides `stop_turn`, it rejects the governance cards a stop
  rejects today, which is the safe direction and existing behaviour, not a new grant (§6,
  Security).
- Narration of what a turn is doing, drawn only from events the turn already emits.
- A spoken answer to an open question card, and never a spoken approval.
- A single switch, off by default, that changes nothing for anyone who does not turn it on.
- Numbers first: a measured floor before any automation is built, and a stated point at
  which the whole idea is abandoned.

## Non-goals

- No speech-to-speech model, no new `agent.provider` value, no second turn pipeline.
- No new built-in app. A voice session is a mode of the existing chat surface
  (`AGENTS.md` § "No built-in apps").
- No new governance scope, no new `computer_use.*` row, no new approval surface. Computer
  use stays governed by its two on/off rows (`AGENTS.md`).
- No change to which speech providers exist or how they are chosen
  ([rfc-pluggable-speech-providers.md](rfc-pluggable-speech-providers.md) owns that).
- No speaker diarisation, no word-level timestamps, no wake word (already declined in
  `stt-streaming.md` § "Deliberately not built", for the same reasons).
- No audio stored on disk, no new destination for audio or transcript.
- Not a macOS-only overlay. The desktop agent RFC owns that shell surface; this RFC may
  reuse it, not duplicate it.

## Design

### 1. Where the arbiter lives

In the browser, beside the owners that already hold the pieces.

The composer, the streaming recogniser and the playback owner are all browser-side, and
each already does one third of what a session needs: `useVoiceInput` stops playback when a
capture starts, `useStreamingStt` carries the live level and the partials, and
`voicePlayback.ts` holds `stopVoice` plus, for the current playback context, the list of
requests it spoke and in what order (that list is why "Read again" works — see
`voice-streaming.md` § "Interruption"). Turn-taking is one more decision over exactly those
three objects.

**Which of them a session may reuse, and which it must not (revision 3).** The dictation
entry point is `useVoiceInput`, and a session cannot be built on it: `start()` dispatches
`voice-stop` and then hands the settled transcript to whoever owns the text — the composer
delivery, `onText` — while the composer's own `useComposerVoice.onEndpoint` answers the
endpoint verdict by calling its auto-submit. Take that hook and a person who says "stop"
has already put the word in the composer, or sent it, before any matcher runs: the cut
arrives as a user message, which is the one thing the design forbids. The session therefore
drives `useStreamingStt` directly with its **own** callbacks (`onPartial`, `onFinal`,
`onLevel`, `onEndpoint`), never `useVoiceInput`, never `onText`, never the composer's
endpoint path; it dispatches `voice-stop` itself when it wants the composer's audio silence.
Phase 1a pins that ownership and Phase 1b the stop word's version of it: a spoken stop word leaves
no text in the composer and triggers no send, in either order of events (§3, Migration).

A gateway-side arbiter would need, in one place, the VAD, the slot binding, the open-card
state and the stop ladder. The STT socket has none of the slot half — it audits a `caller`,
never a slot (`stt_stream.py`, `_emit_end_audit`) — so binding it would mean a new
authorised route surface and a new `RouteAccess` row for a decision the page can already
make. Phase 1 therefore adds no route. If Phase 3 shows a decision that cannot be made in
the page, that phase carries its own route proposal and its own access label, per
[route-access.md](../system-specs/modules/route-access.md).

A browser arbiter has one cost this RFC must not hide: a page that is backgrounded or
unfocused can have its timers clamped and its audio worklet starved, and Goal 4 says the
session must be summonable *from anywhere* — so "the session ends when the slot loses
focus" was dropped from the design (revision 2). The arbiter therefore has to keep working
while the person looks at something else. Two owners make that survivable today in the
Electron shell: the mic is held by exactly one renderer (`mic-owner.js`), and the session
rides whichever window holds it, the way the desktop agent's run does — an AudioWorklet
keeps pulling frames while the graph is running, and the socket is the clock, not a
`setInterval`. What remains genuinely open is the plain-web path (no shell): if a
backgrounded browser tab cannot be trusted to hold the gate, the session must either stay
tied to a visible window or move the arbiter to the gateway at Phase 3 — the route cost
above is the other side of that trade. This is Open question 8, and it is the one honest
crack in the "in the browser" answer.

New browser owner: `website/src/hooks/voiceSession.ts`, composing the existing hooks, plus
a small pure core (`website/src/lib/voiceSessionMachine.ts`) so the state machine is unit
testable without audio, DOM or a socket.

### 2. States

Forward edges, one per line (`from  event  ->  to`):

```
off        one chord               ->  listening    (only when voice_session.enabled — §7)
listening  a final verdict         ->  thinking     (an endpoint verdict only where stt.endpointing is on)
thinking   a tool call             ->  acting
acting     a step line             ->  speaking
speaking   audio played out        ->  listening
thinking   the turn ends           ->  speaking
acting     the turn ends           ->  speaking
(any)      an ask_question opens   ->  asking
asking     stop word, window open  ->  asking       (the pending answer is discarded, the card re-asks)
asking     stop word, no window    ->  listening    (stop_turn; the card withdraws, as a stop does today)
```

`listening → thinking` fires on the **final verdict** (revision 3: this was left as
"final or endpoint", and the two are not the same thing). `final` is what the recogniser
settles on and costs nothing extra; the `endpoint` frame only exists when the person has
turned `stt.endpointing` on (default `False`) and every judgment is a background model call
of its own, whose eagerness is exactly what metric F counts. So the edge is final-driven,
and an endpoint-driven early trigger is a Phase 4 question answered on F, not a Phase 1
assumption. A stable partial is not a trigger for it either. A
stable partial starts read-only pre-work (§5), which is deliberately *not* a state: the
machine says the turn began only when the turn actually began, so a discarded speculation
never shows up as a state flip the person has to understand.

Interruption, from `thinking`, `acting` or `speaking`: qualified speech onset **ducks** the
sound at once and the cut is confirmed or reverted when the first disambiguating partial
arrives — the agent's own echo restores the volume and counts as nothing; the person's
voice stops the sound outright and the utterance is sent. What happens next is decided by
the **server's answer**, not by a flag the page reads: the send goes to `POST /api/chat`, an
`steered` receipt ends the matter, a `queued` receipt with a `queue_id` is the case where the
person is changing course and the session follows it with the existing interrupt act
(`api_chat_slot_interrupt`). §3 and §4 own the decision; the state machine only records that
`speaking` can duck without leaving `speaking`, and that a `queued` receipt puts the session
back through that same cut while the old turn dies.

Stop, from any in-session state: a stop-word match, `Esc Esc`, the Stop control, or the
chord ends the sound and the turn through `stop_turn`, sends nothing to the model, and
lands in `listening` (or `off` for the chord and `Esc Esc`, which end the session — §3, §7).
In `asking` the stop word means the narrower thing first, per the two edges above: inside the
readback window of §6 it discards only the pending answer, because a commit the person is
being asked to overhear is not a turn to cancel; outside it there is no pending answer and it
is the full stop, which withdraws the card the way `stop_turn` already does. The state decides,
so one sentence cannot mean two things.

A repeated Stop is a design case, not a corner (`stop… stop`, a stop word landing twice as a
partial and then a final, a stop word over an `Esc Esc`): `stop_slot_turn` treats **any second
call while the first is still `soft_pending` as a demand to hard-kill**, and that branch takes
the slot's queue with it. The session therefore de-duplicates on its own side — one match per
utterance, and a further match inside a short in-flight window (proposed 1.5 s, Phase 0 tunes
it) is read as the same decision and swallowed. The repo already makes this argument one layer
up: `stop_target` (`src/kiro_crew/dashboard/session_control_parts/turn_control.py`) declines to
escalate a repeat that lands within `stop_retry.WINDOW_SECS` because it cannot tell it from a
timeout retry, while a stop after that window still escalates — so a session-side window is a
borrowed shape, not a new rule, and it stays far shorter because a person saying a word twice
means one thing where a client retrying an RPC means another. A person who keeps saying it *after* that
window still gets today's escalation, and hears the session say that the second stop is a
reset (§3, *Limits*).

Side states, reachable from any of the above: `asking` while an `ask_question` card holds
the turn, `held` while the person's own keyboard or mouse is in use, and `off` from the
chord pressed again, `Esc Esc`, the Stop control, or `voice_session.max_idle_secs`. The
slot losing focus does **not** end a session (revision 2 — it contradicted "summoned from
anywhere"; see §1 for the throttle trade-off this choice takes on).

| State | Mic | Sound | Turn |
|---|---|---|---|
| `off` | closed | none | none |
| `listening` | open, one socket | quiet | idle |
| `thinking` | open | optional acknowledgment | a turn is starting or running |
| `acting` | open | narration of steps | tool calls in flight |
| `speaking` | **open** | playing, ducked while a cut is being verified | running or done |
| `asking` | open | prompt played | blocked on `ask_question` |
| `held` | open | quiet | paused, on the person's own input |

`speaking` keeping the mic open is the whole difference from today, and it is why §4 and §7
exist. Entry is one chord, and only with the switch on; exit is the same chord, `Esc Esc`,
the Stop button, or `max_idle_secs`.

### 3. Interrupt and Stop — the two cuts a voice makes

Two different intents arrive on one channel, and conflating them is its own failure:

- **Interrupt** — *change course, stay in the session*: the sound goes, and the new
  utterance is sent to the slot as an ordinary send; whether it lands inside the running
  turn, behind it, or as a turn of its own is what the server's receipt says, and the
  middle case is followed up with the existing stop-then-send act (step 3 below).
- **Stop** — *halt, send nothing*: sound and turn end, the utterance is **not** delivered
  to the model, and the session returns to `listening` with the mic still open.

#### The spoken Stop (owner decision, revision 2)

Triggers, in two strengths: a **stop-word** match and the existing Stop control halt sound
and turn and *keep the session listening* (the control keeps its current meaning — it stops
the turn); the entry chord and `Esc Esc` do the same to sound and turn **and** end the
session (§7). New in revision 2 is only the spoken member of the first group.

- The list is small, fixed per language, and configurable (`voice_session.stop_keywords`,
  §8). Defaults include `"stop"` for English and `"dừng"`, `"thôi"` for Vietnamese; the
  active language is the dictation language `stt.language_code` (the `language_code` field
  of `src/kiro_crew/config/sections_stt.py`), whose picker codes are the
  `COMMON_LANGUAGE_CODES` set in `src/kiro_crew/speech_languages.py`. One correction
  (revision 3): `stt.language_code` is not always the language that comes back. With
  `stt.transcribe_languages` holding two or more codes — the multi-language detect path on
  the `transcribe` provider — the recogniser may settle a phrase in any of them, so the
  matcher's active list is the **union** of the keyword lists for `stt.language_code` and for
  every language in `stt.transcribe_languages`, deduplicated after normalisation. Matching on
  `language_code` alone would silently lose the stop word on exactly the setup where a person
  switches languages mid-sentence, which is why the toggle exists.
- Matching is **exact on a short whole utterance** after normalisation (trim, casefold, strip
  punctuation) — never a substring and never inside a longer sentence. "stop the car
  analogy, tell me about the train instead" is an Interrupt; "stop." is a Stop. Maintenance
  of the per-language lists is Open question 9.
- **Which transcript the match runs on, and what it costs.** Exact-on-whole-utterance is a
  rule about a settled string: a partial can still grow ("stop" → "stopwatch"), so a match
  that acts on a partial risks cutting on a word the person never finished, and a match that
  waits for `final` waits out `silence_ms` (700 ms by default) plus a decode before *anything*
  happens — which contradicts the "within one frame" promise in §7, where one frame is only
  what the **sound** costs. Phase 0 therefore measures the cut on both spellings as metric
  **L-stop** (end of the spoken word → turn cancelled) and the false-partial rate, and the
  design ships the one whose p95 lands under its gate: match on a partial that has been
  stable for the same window §5 uses, requiring the same string again at `final` before the
  turn halt fires (sound stops on the stable partial, the turn on the settled one); if the
  false-partial rate is unacceptable, `final`-only ships and the RFC states L-stop's real
  floor instead of promising a frame.
- The turn halt rides the existing ladder: `stop_turn`
  (`src/kiro_crew/session_lifecycle_parts/turn_stop.py`, with `cancel_current` in the same
  module) through `stop_slot_turn` (`src/kiro_crew/dashboard/chat_api/turn_stop.py`). No new
  route, no new control.
- **What was already done is not undone.** A Stop lands after real work: actions taken in
  the turn stand, and the session must *say and show* what completed before the halt
  ("already fixed two files before stopping"), built from the turn's own tool rows the way
  narration is (§6) — never a model call, never a silent half-done claim.
- Phase 1b carries unit tests for the cut itself: a matching stop word stops sound and turn
  and sends nothing; a non-matching partial never fires it; a stop word inside a longer
  sentence routes to Interrupt; a keyword repeated inside the in-flight window is **one**
  stop and never reaches `stop_slot_turn` twice (§2); and the word never reaches the composer —
  no text lands in the input and no send fires, tested with the session driving
  `useStreamingStt` rather than `useVoiceInput` (§1).

#### Interrupt: the sound cut, then the turn reaction

1. **Duck, local, immediate — where a duck exists.** On qualified onset while the agent plays
   — the input level above the running noise floor for a hangover window — attenuate the
   playback on the same browser side `stopVoice()` lives on: a `GainNode` in `VoicePcmPlayer`
   for the streamed PCM, `volume` on the `<audio>` element held in `activeAudioRef` for a
   completed clip. Neither exists yet (*Current state*), so this is new code, and it is not
   available on the third path: a reply voiced by `speechSynthesis` (`clientSpeech.ts`) can be
   paused or cancelled but never lowered, so while the browser-speech fallback is playing a
   barge-in cuts it and says so instead of ducking it. That is the honest boundary of the
   "sound response bounded by Kiro alone" promise, and the Settings row should not imply more
   than it. No network, no model, no turn decision. This
   is the part this RFC promises a tight threshold for (metric L1a). A revision-1 draft cut
   the sound outright at onset; that made the agent regularly silence itself on its own
   echo and then sit quiet until the next sentence, so the cut now waits for §4's verdict
   while the duck buys headroom immediately.
2. **Confirm, then commit the cut.** When §4's verdict comes back *person*, escalate the
   duck to a full stop (`stopVoice()` on the path `voice-stop` already uses) and take the
   turn reaction; when it comes back *echo*, restore the volume and count nothing. Every
   verdict lands in one log, which is where metrics E (echo accepted as a cut) and the
   dropped-person-cut rate (a person misread as echo) are computed.
3. **Turn reaction, read from the answer the send gets (revision 3).** The client does not
   choose a lane and it does not read a capability: there is nothing to read. `supports_steer`
   lives on the provider and the session handle
   (`src/kiro_crew/providers/base.py`, `src/kiro_crew/providers/acp.py`,
   `src/kiro_crew/acp/session_provider.py`), it is not carried on any wire to the page, and it
   greps empty in `website/src`; and its meaning is narrower than "can steer" — the ACP wrapper
   returns `False` for exactly the sessions where a steer can be lost with the turn
   (`steer_needs_loss_recovery`, `src/kiro_crew/providers/acp.py`), which is why only the
   dashboard composer, steering the inner client itself, uses those. The page already has the
   right answer: it is the one `api_chat` computes.

| What the send answers | What the session does |
|---|---|
| `{"steered": true}` | Nothing more. The running turn took it; the overlay says "got it". |
| `{"queued": true, "queue_id": …}` | The person is changing course, so follow it with the existing act for that: `api_chat_slot_interrupt` with the `queue_id` (`api.interruptSlot`), which stops the running turn with `preserve_queue=True` and dispatches this card. Say "restarting", not "got it". |
| A send with no turn running, or an error | An ordinary new message, said as one. |

**Ordering, because the interrupt act is real (revision 2's rule, restated on the actual
primitive).** `api_chat_slot_interrupt` stops the turn and promotes the chosen card in one call;
the session must still not treat the call as a promise that the old turn is over. A send that
races a live cancellation can land inside the turn being cancelled — consumed as steer by a
dying turn, or mis-ordered in the queue — so the follow-up waits for the old turn's terminal
event or the reset the ladder escalates to, bounded by the ladder's own timeout (`stop_turn` in
`src/kiro_crew/session_lifecycle_parts/turn_stop.py`). If that bound fires, the session says so
out loud and leaves the utterance queued rather than silently dropping it or pretending the
steer landed. On the speech side the session states its own plain line — "that harness waits
until it finishes" — and cannot lean on the composer's existing notice for it:
`steer_unadvertised_issue` (`src/kiro_crew/acp/client_turn_control.py`) fires only for a backend
whose membership card advertises steering and whose own handshake then withdrew the field it is
gated on, so a harness outside the steering sets at all is silent by design.

**Voice never *approves* a governance card; a Stop may still *reject* one (owner decision,
revision 3).** Approval cards, deny-override cards and Approve-for-me are never settled by an
utterance that **grants** them, whatever the session state: `AGENTS.md` records that these grants
follow the chat's mode and that a grant reaching a path the decision does not name is a defect,
and a misheard syllable is not a path any decision names. What revision 2 wrote as "an approval
is never settled by voice" was too broad to be true, because a stop already settles them the
other way: `stop_slot_turn` runs `_unblock_pending_waits` (`src/kiro_crew/dashboard/chat_handlers.py`),
which calls `_reject_pending_approvals` and cancels the slot's pending questions, and the stop
then broadcasts the settled card (`src/kiro_crew/dashboard/stop_retires_approval.py`). A spoken
Stop takes exactly that path — it **rejects**, which is the safe direction and needs no new
grant, no new condition and no decision entry: it is what the Stop button does today to the same
card. The rule the RFC keeps is therefore one-directional and testable: no utterance approves,
and the only way a spoken word retires a governance card is the way any stop already does. §6
covers the kind of card voice *may* answer; Open question 6 records that the owner has still not
said whether the consent-at-Switch decision should move the *approve* line.

### 4. Not hearing itself

A session that speaks and listens transcribes its own voice unless something stops it. Two
defences, both required, and one rule for telling them apart:

- **Ask for cancellation explicitly and measure it.** Pass `echoCancellation` (and leave
  `noiseSuppression` on) in the capture constraints — nothing in `website/src` requests
  either today — and record, in Phase 0, whether the agent's own speech still arrives as a
  transcript on the machines that matter.
- **Duck, then decide on the partial.** The §3 sequence depends on a verdict per onset:
  compare the first disambiguating partial against what the agent has said recently. A
  strong match during playback is the agent — restore the ducked volume, drop the partial,
  and count no interruption (metric E). A mismatch is the person — commit the cut and run
  the turn reaction. If no usable partial arrives within `voice_session.duck_restore_ms`
  (a Phase 0-measured parameter; duck and restore windows are tuned there, not guessed
  here), the onset was a cough or a door, and the volume comes back on its own. This guard
  lives in the pure machine module so it can be tested with fixtures and no audio.

**What the matcher compares against — a real gap, checked (revision 2).** The playback
owner does keep every request spoken in the current playback context, in order: the
`spokenRef` list in `website/src/hooks/websocket/voicePlayback.ts`, appended by
`enqueueVoiceSynthesis` (auto-speak) and by the `onVoiceStart` listener (a manual Read
aloud) — the list is why "Read again" (`restartVoice`) works. But the `text` on those
`VoiceRequest` records is the **display text, not the spoken text**: `speakStreamedDelta`
and `flushVoiceTail` slice the raw streaming `message.content`, while the server rewrites
before synthesis — `redact_credentials` and `redact_exfiltration_urls`, then
`strip_markdown` (defined in `src/kiro_crew/voice_reply.py`, applied again by
`split_sentences`) inside `api_voice_synthesize`
(`src/kiro_crew/dashboard/chat_voice.py`) — so code blocks become placeholders and redacted
secrets become tokens in the audio, forms that the client-side string never shows. The
gateway computes a cleaned form as `speakable` in `api_voice_synthesize`
(`src/kiro_crew/dashboard/chat_voice.py`) — but **there is not one spoken form per request
today, which revision 2 assumed.** `speakable` is computed once, from the redacted text, and
handed to `_synthesize_nonstreaming`; the registered-provider branch
(`_synthesize_registered_stream`) is passed the redacted `text` and calls `strip_markdown` on
it again in its own scope; and the Polly branch re-derives the spoken unit per sentence inside
`streaming_voice_reply` (`src/kiro_crew/voice_reply.py`), whose `voice_chunk` frames already
carry that per-chunk `sentence`. The value reaches the client today only on failure payloads
(`voice_error` / the `onVoiceFailed` and `tryClientFallback` path), and never on the frames a
successful playback uses.
Matching echo against raw display text therefore compares the transcript to something that
was *not* what got said, and a long code-heavy reply is where the match is weakest —
exactly where false "person" verdicts would cut the agent off from itself. The durable fix,
in Phase 1a, has to say which frame carries what: **`voice_complete`** — which already arrives
with the `{slot, request_id}` identity of one synthesis request — gains an optional
`speakable` field holding the one canonical string that request voiced, computed once in
`api_voice_synthesize` and passed down into the branches that today re-strip for themselves;
the per-sentence `sentence` on `voice_chunk` stays what it is and is enough for an
in-flight match. The client records it against the `request_id` on the playback owner's
request record. Additive and ignore-safe, no new route, no new frame type. The matcher keeps a
rolling window of the *spoken* form. Until then the matcher compares both
forms and prefers either match as echo — biased toward echo, because a session that deafens
itself for a sentence is a smaller failure than one that argues with itself.

An echo rejection that is too eager makes the session deaf; too loose makes it argue with
itself. Phase 0 measures both error rates (E, and the dropped-person-cut rate) on the
*Method* corpus before any threshold is frozen, and reports the duck/restore timings it
settled on.

### 5. Starting before the sentence ends

Speculation is allowed **only for work with no side effects**, because the price of being
wrong is bounded that way:

- prewarm the recogniser (`POST /api/stt/prewarm`, already a route);
- polish the transcript (`stt.polish`);
- recall memory for the phrase so far;
- for a desktop-agent request, produce a *plan*, which is text and touches nothing.

The trigger is a partial that has been stable for a window the length of a clause, not a
timer. When the final arrives, either the speculation matches and the work is already done,
or it differs and the speculative result is **discarded whole and re-run against the
final**. Discarding is clean by construction (revision 2): every speculative artefact is
keyed to the exact string it speculated on, a differing final retires the artefact instead
of editing it, and no partial-based result is ever merged into the final-based run — the
reason §5 allows only read-only work is that a discard then needs no unwind, nothing
already started has to be taken back. Each retirement counts toward metric D, because a
speculation path that discards most of its work is paying the complexity for nothing.
The state machine never leaves `listening` for this (§2): speculation is pre-work beside
the machine, not a state of it. No tool call, no
write, no click may begin speculatively: `dispatch` and the eleven `computer_*` tools stay
behind `tools._dispatch`, and a plan that was never confirmed must never be able to reach
it. This is the same rule the desktop agent RFC states for its own Phase 3 — start the
planner on a stable partial, cancel if the final differs — and this RFC adopts that shape
for chat turns rather than inventing a second one.

### 6. Narration, and asking again

**Narration** is speech over events the turn already carries: the tool rows the client
already draws, and the reply text already streamed. Three registers, one config value:

- `off` — today's behaviour;
- `brief` — one line at turn start ("working on it"), one at the first tool call, one at the
  end. The default.
- `steps` — one line per step, from the tool name and its target, the same shape the desktop
  agent's step feed shows.

The line is composed from data the frame already carries, never generated by a model call:
a narration LLM would add the exact latency this RFC exists to remove, and it would put
un-redacted model prose on the audio path. Text going to synthesis goes through the redaction
`streaming_voice_reply` already applies, and narration inherits it by calling the same
function. Narration never speaks on the onboarding, settings or paywall surfaces — there are
none in this product, so the rule that matters is: narration never speaks a tool's *arguments*
or a file's *contents*, only its name and target as the row already shows them.

**Asking again** promotes a question to a first-class session event. When a turn opens an
`ask_question` card, the session plays the question, moves to `asking`, and accepts a spoken
answer when the utterance names one of the card's own options (exact match after
normalisation, or the option's number). Anything else re-asks once and then leaves the card
open on screen, because the fallback for a voice session that cannot hear you is the thing a
voice session was meant to avoid. The card's own lifecycle, its expiry and its shared-crew
settlement are untouched; the voice answer arrives as the same answer the click would have
produced.

**The readback window (revision 2 — a design its own rules can honour).** A revision-1
draft said *"Deleting the draft — say undo"* while §3 forbade voice from settling anything
that commits by itself; the fix is not a key prompt (the owner ruled per-action confirmations
out, §7) but making the window itself the guard:

- The match does not commit. The session speaks a short canned readback ("Deleting the
  draft — say your stop word to cancel") and holds the answer for a bounded window.
- During the window: a **stop-word** match from the §3 list — the same phrases, the same
  exact whole-utterance rule — cancels the pending commit and re-asks; a different option
  match replaces the answer and restarts the window; on silence until the window ends, the
  answer commits as the click would have. Cancellation reuses the session's stop vocabulary
  rather than bolting a special option onto the card, which is what made the draft's
  *"say undo"* self-contradictory with §3.
- **The window is what the stop word means while it is open (revision 3, owner decision).**
  One utterance cannot carry two rulings, and the state decides which one it carries. While a
  readback window is open in `asking`, a stop word is **only** the cancellation of the pending
  answer: the card stays open, the turn stays blocked on it, and no `stop_turn` runs — because
  the thing in front of the person is a commit about to happen, not a turn to abort. Outside
  that window there is no pending answer to cancel, so the same word is the full stop of §2, and
  it settles the card by withdrawing it exactly as a stop does today
  (`_unblock_pending_waits` → `cancel_questions_for_slot`, which resolves the wait as
  `withdrawn`). Two consequences worth naming rather than discovering: a person who says the
  word twice gets one cancellation and then, after the debounce window of §2, a real stop; and
  the withdrawal is *not* an approval in disguise — a withdrawn question denies the action the
  model asked for, which is the safe direction and the behaviour the Stop button already has.
- **Silence commits, and that is D1's own consequence (revision 3, stated with its reason).**
  Letting an unanswered window commit the answer is the same rule the owner set for the whole
  feature: consent lives in the switch, and the person's inaction inside a session they started
  reads as "proceed as you said" — the same way a typed "yes" turn proceeds. The alternative the
  review raised, requiring an explicit answer whenever the option has consequences, was weighed
  and **not adopted**: it re-imports, one layer down, the per-action confirmation the owner
  rejected in §7, and in a hands-free channel it would leave a destructive card open because the
  person walked away, which is a worse place for the decision to sit. What the RFC does instead
  keeps the same guard without a new consent surface: the readback names the consequence and the
  stop word, the window is bounded, and a card whose own text describes an irreversible action
  gets a longer window and one re-ask (Phase 2). Whether a maintainer wants destructive options
  to require an explicit spoken answer anyway is recorded as Open question 10 — it is a call
  about D1's reach, not this document's to make.
- The readback is echo-safe by construction: it plays through §4's guard (the session
  recognises its own voice as echo), and the canned strings are **test-pinned to never equal
  or *begin* with a stop word** — under the exact whole-utterance match a keyword buried
  mid-sentence is inert ("…say your stop word…" never transcribes as exactly `stop`), but a
  keyword that opens the string or a segment after a pause could surface as a bare first
  partial and cancel the session's own commit. That is the trap in *"say undo"*: the agent
  says the trigger word it then listens for.

An `ask_question` can be a destructive confirmation the *model* wrote ("this deletes the
draft, proceed?"). That is a content choice inside a turn, not a governance card: under the
owner's decision that spoken turns are handled like typed ones (§7), voice **may** answer
such a card even when it has consequences — the readback window above is the guard, and the
tool gate still sits behind whatever the turn does next. Governance cards — approval,
deny-override, Approve-for-me — are a separate mechanism and stay out of voice's reach
(§3; Open question 6 records that the owner has not yet said whether the same consent
decision should change that particular line).

Conflict in the *data* — the person said Tuesday, the file says Thursday — is the model's
business, not the session's: the session's job is to make asking cheap and answering audible.

### 7. Kill switch, privacy and bounds

- **One switch, off — and the switch *is* the consent (owner decision, 2026-12-19).**
  `voice_session.enabled` (default off). Nothing in this RFC runs, and nothing in the
  existing speech paths changes, while it is off. `!voice` and
  `voice_reply.enabled` keep the meanings the 2026-11-24 decision recorded; a session is a
  mode inside voice being on, never a way to turn voice on. Turning the switch on is the
  person's yes to the whole mode — ambient capture, and spoken utterances handled as
  ordinary turns including side-effecting ones under the existing tool gate — and a session
  can only start with it on (unit-pinned, Phase 1a). There is deliberately **no per-action
  key confirmation and no `voice_session.act_without_confirm`-style setting**: the review
  round raised it and the owner ruled it out. What that trade accepts — TV and third-party
  speech reaching a governed loop whose grants are uncapped — is stated plainly in
  *Security* as an accepted risk with named conditions, mitigated without keys: the Settings
  row carries warning text, the mic indicator is always visible during a session (it ships
  with the session UI in Phase 1b; Phase 5 extends it into the shell overlay), and
  `max_idle_secs` ends a forgotten one.
- **The switch cannot be flipped by the thing it governs (revision 3, checked).** The review
  asked whether a model turn could enable `voice_session.enabled` on itself through
  `kirocrew config set`. It cannot: `config.json` and `config.local.json` are both listed in
  `_CREW_READONLY_LEAVES` (`src/kiro_crew/sandbox_leaves.py`), sealed read-only to sandboxed
  code precisely because they carry switches that loosen confinement (`agent.sandbox`,
  `agent.approval_mode`, the app-trust rows), and the file's own comment records that every
  legitimate writer — the dashboard config API, the channel handlers, boot migrations, and
  `kirocrew config` from the operator's terminal — runs outside the sandbox while
  an in-sandbox `kirocrew config set` **fails with a pointer to those surfaces**
  (`src/kiro_crew/cli_config.py`, `_sandboxed_config_write_hint`). The seal is a kernel denial on both
  platforms — Seatbelt answers `EPERM`, a Linux read-only bind answers `EROFS` — not a matcher over a
  command string, so no spelling of a write gets past it, and the provenance record
  (`src/kiro_crew/config/write_provenance.py`) is itself a no-follow read-only leaf, so an
  agent cannot vouch for a swapped file either. Consent at Settings therefore has a real
  backstop: the only way the switch turns on is through a surface a person operates. What this
  document does **not** claim is that the seal is per-key — the whole file is sealed — so a
  future feature that wants a key a model may write needs its own answer, not this one.
- **Four stops, and the sound half of the promise is not the turn half.** The entry chord again
  (as the desktop agent RFC does: a press during a run stops it), `Esc Esc` anywhere, the existing
  Stop control, and a spoken stop word (§3). **Sound** stops within one frame for the chord, the
  keys and the Stop control, because those are local; a **spoken** word cannot, because the frame
  has to be recognised before the word exists — its cost is `silence_ms` plus decode plus the
  matcher, and that is what metric L-stop (§3) is for. The **turn** half is bounded by the stop
  ladder on all four, never by a frame. The spoken word and the Stop control *keep the session
  listening*, the chord and `Esc Esc` end the session too. `voice-off` is
  honoured mid-session with no restart, matching how the desktop agent's shortcut press
  during a run behaves.
- **`Esc Esc` is sequenced over a key that already has a job (revision 3).** A single `Escape`
  already stops read-aloud speech: `useKeyboardShortcuts` answers it in capture phase and hands
  the work to `stopVoice`, deliberately without `preventDefault`, and records the press through
  `noteEscapeStoppedSpeech` so the composer's Escape gate and the page-wide Escape layers leave it
  alone. So the session cannot claim "Escape means nothing yet", and it should not want to: the
  first press of the gesture is already the right sound cut, and the second is what ends the
  session. The double tap is built as a sequencer over that listener — same press, same record,
  second press within the window ends the session — so a single tap keeps doing exactly what it
  does today and never half-ends a session.
- **Nothing new leaves the machine and nothing new is kept.** Audio keeps today's rule — it
  is streamed to the selected recogniser and not written to disk outside the existing temp
  files; the transcript becomes an ordinary user row; session state lives in the page and
  dies with it. The provider in use is whatever `stt.provider` already selects, so "which
  backend hears me" has exactly one answer in Settings, not two.
- **A session cannot outlive its bounds, and the bounds are harder than "reuse the caps" reads
  (revision 3).** The two limits `stt_stream.py` enforces are the session's, but neither bends:
  `_MAX_STREAM_DURATION_SECS` is **300 seconds**, and `_enforce_deadline` acts on the clock — it
  stops reading, drains what it already accepted and relays a trailing final *if one lands*, and
  closes; it does not wait for an utterance boundary, so a sentence spoken across the 300-second
  mark can simply be lost. `_MAX_CONCURRENT_SESSIONS` is **3**, counted in one module-level
  `_active_sessions` for the **whole gateway**, so dictation in another tab, another window and the
  meetings app all spend the same budget, and over the line `api_ws_stt` answers 503
  `too many concurrent STT sessions` before it even prepares the socket.
  So a session rotates **before** the cap, not on it: open the next socket while the old one is
  still streaming (a headroom of ~10–15 s proposed, set by Phase 0's measurement of the handshake and
  drain),
  hand the capture over only once the new socket is `ready`, and let the old one finish its drain
  — which means two slots are held briefly by one session, so a gateway already at 3 refuses the
  rotation. The design has to say what happens then, and it is not "silently stop listening": the
  session keeps the old socket to its real deadline, tells the person out loud that the mic is
  about to drop, and retries the rotation on a short back-off; if the old socket dies anyway, the
  session reports the gap it lost rather than pretending the audio arrived, and any utterance
  caught across the boundary is treated as not heard (re-ask, never guess). Second, one session per
  page and one page per gateway budget: the session does not add a cap of its own, it consumes the
  existing one, and Phase 0 counts how often a rotation collides with it on the machines that
  matter. Phase 5's 30-minute gate is what this either survives or does not (§7, Metrics, gates).
- **Touch takes over.** If the person uses the mouse or keyboard while a session is driving
  something, the session moves to `held` and says so, the way the desktop agent RFC pauses on
  the person's own input.

### 8. Configuration

Keys follow the way the `stt` section is declared and built
(`src/kiro_crew/config/sections_stt.py`, `src/kiro_crew/config/section_builders.py`), each
with a help line that names what it does to the person, not to the code.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `voice_session.enabled` | bool | `false` | The one switch. Off changes nothing. |
| `voice_session.barge_in` | bool | `true` | Speech ducks the sound and, once proven the person, stops it. Independent so a person who hates being cut off can keep dictation-style order. |
| `voice_session.narration` | `off` \| `brief` \| `steps` | `brief` | How much of the turn is spoken. |
| `voice_session.speculative` | bool | `true` | Read-only pre-work on a stable partial (§5). Bounded by design, so this only turns the wait down. |
| `voice_session.stop_keywords` | list[str] | per-language defaults: `"stop"` (en), `"dừng"`, `"thôi"` (vi) | Exact phrases that mean Stop (§3), matched against the merged list for `stt.language_code` **and** every language in `stt.transcribe_languages` (§3). Small by design; every added phrase raises the chance an ordinary sentence trips it. |
| `voice_session.duck_restore_ms` | int | proposed 600, Phase 0 measures | How long the duck holds waiting for a disambiguating partial before the volume comes back (§4). |
| `voice_session.max_idle_secs` | int | 120 | Ends a forgotten session. With the session no longer bound to the focused window (§1), this plus the always-visible mic indicator is what stops a session running unheard. |

**No `voice_session.silence_ms` (revision 3 — the key had no road to travel).** An earlier draft
listed a session-level endpoint grace. It cannot work as written: the endpointer's grace is set on
the server where the socket is built, from the config the gateway loaded
(`AudioEndpointer(silence_ms=cfg.stt.silence_ms)` in `_run_local_session`), and nothing on the wire
carries a per-session override — so a key with no transport is a key that silently does nothing,
which is worse than no key. A session therefore inherits `stt.silence_ms` as it is set in Settings,
which is also the honest answer for the person: one knob, in one place, that their dictation
already uses. If Phase 3 or 4 shows a real need for a session-specific value — the review argued
it might want a longer one, since nothing marks the end of a sentence with a key release — it ships
as an explicit field on the socket's start message with its own tests, not as a config key that the
server never reads.

No key takes a model, an endpoint, a URL or a provider name. Consent for a billed recogniser
stays where it is today. No key gates per-action confirmation: the owner's decision puts
consent in `voice_session.enabled` itself (§7), so the key set above adds no new consent
surface. Adding a section this way is also a Settings surface, not only a config file: the section
is declared and built the way `sections_stt.py` is, it needs its own settings-page row with warning
text (§7), every new string goes through the i18n catalog and its gates, and `find_ui`/`uiLocations`
must be able to reach the row — Phase 1b carries those tests with the UI, per *Migration*.

### 9. Wire changes

Additive, ignore-safe, and small:

- `{"type":"speech-start","noise_floor_db":N}` on the STT socket, emitted where the read loop
  already calls `note_speech`. A client that does not know it behaves exactly as today. Two
  limits on what it buys (revision 3): the call site lives inside `_run_local_session`, so the
  helper, Apple and `codex` engines have **no onset to emit** and a session riding one of those
  is gated by the browser's level alone; and `api_ws_stt` audits a `caller` (`request.remote or
  "dashboard"`) with no notion of a slot, so a server-side `speech-start` record cannot be
  attributed to a session or a chat without binding the socket to one — which is a route/surface
  decision with its own `RouteAccess` row, deliberately out of Phases 0–2. It is therefore needed
  for the *server-side* record of an interruption and for a client that would rather not run a
  second VAD; Phase 1a ships with the local level gate alone, and this frame's existence is decided
  by Phase 0's measurement of both gates.
- One optional field on `partial` (`stable_ms`), so a client can gate speculation on the same
  reading the endpointer uses instead of inventing its own.
- The `speakable` string the synthesis path computes (§4) rides back to the client on
  **`voice_complete`**, the frame that already carries the `{slot, request_id}` identity of one
  synthesis request; `voice_chunk` keeps its per-sentence `sentence` and needs no new field. The
  binary PCM the player consumes carries nothing. Additive and ignore-safe; a client that ignores
  it matches on the display text as before, with the bias described in §4.
- No new HTTP route in Phases 0–2. Turns, steers, stop-then-send and cancellation are the routes
  the composer already uses: `POST /api/chat` (answered `steered` or `queued` + `queue_id`),
  `POST /api/chat/slots/{slot}/stop`, `POST /api/chat/slots/{slot}/interrupt` (with `queue_id`,
  the existing one-act stop-then-send) and `POST /api/voice/cancel`.

## Measurement and acceptance thresholds

The owner's brief is precision over promise: this RFC does not claim ChatGPT Skydive-class
responsiveness, because nobody has measured Kiro Crew's floor yet. Phase 0 exists to get the
number, and every later gate is expressed against it.

### Metrics

The fourth column is the honest one after the review: **which harness can produce the number**.
"S" is the server side, reachable from `kirocrew eval` plus a sub-turn event log; "B" is the
browser side, reachable **only** from a page-driving harness against the real dashboard (Method).
Nothing marked B comes out of eval (§*Method*).

| Id | Measures | From → to | Side |
|---|---|---|---|
| **L1a duck** | qualified onset → duck applied to output | local, fully Kiro-owned, the §3 instant response | **B** |
| **L1b cut** | onset → last audio frame rendered, on a *confirmed* person cut (§4) | local; includes §4's verdict wait | **B** |
| **L-stop** | end of the spoken stop word → the turn reported cancelled | the real cost of a spoken stop: `silence_ms` + decode + matcher + the stop ladder; never "one frame" (§3, §7) | **B** for the recognition and matcher span, **S** for the ladder |
| **L2a ack** | end of the person's speech (endpoint decided) → first audible byte of *anything*, a canned acknowledgment included | includes recognition tail + turn start + synthesis | **B** audible byte, **S** the turn half |
| **L2b content** | end of speech → first audible byte of the turn's *own* text (acknowledgment excluded) | what "it heard me and is answering" actually costs | **B** audible byte, **S** the turn half |
| **L3 first action** | end of speech → the first tool call actually dispatched | **the number that decides whether the voice session is worth having** — a fast ack over a slow action is a talking delay, not a voice session (revision 2 moved the investment call here) | **S** dispatch, **B** the speech end — and **only** in a run where the tool is granted, not refused (Method) |
| **T task** | end of speech → the turn's terminal event | task completion time | **S** |
| **A accuracy** | share of a fixed suite whose outcome is correct, ≥5 repeats per case | `pass^k`-style, all repeats must pass; Phase 0 reports it and proposes the later threshold (gate table) | **S** |
| **W wrong-act** | actions that had to be undone, or that the suite marks forbidden | per task and per 100 turns | **S**, for side-effecting cases only where they are granted (Method) |
| **F false-start** | a start verdict fired while the person kept talking, per hour | the eagerness cost of L2b | **B** |
| **D discard** | speculative pre-work retired by a differing final (§5), per speculation attempt | the honesty cost of §5 | **S** |
| **E echo** | agent's own speech accepted as an interruption. Reported **both** per hour and per 20 confirmed cuts; same event log, so one converts to the other by the cut rate (`E_per_hour = E_per20 × confirmed cuts per hour ÷ 20`). **A "confirmed cut" is an onset whose §4 verdict came back *person*.** An onset that expired on `duck_restore_ms` with no disambiguating partial is **not** a cut: it enters neither the numerator nor the denominator, and is logged and reported separately as an *unresolved onset* (it is §4's third outcome, not a silent fourth) | the cost of §4 | **B** |
| **R recognition** | word error rate (normalised Levenshtein against the reference line) per language, plus the share of command turns where a recognition error changed the executed command | the floor every other voice number sits on (Method) | **S** |

Percentiles, not means: p50 and p95 of L1a–L3, L-stop and T per machine class, because a voice
session is judged on its worst beat. The dropped-person-cut rate (a real interruption
misread as echo — §4's other error) is reported next to E, per 20 confirmed cuts. A metric whose
"From" and "To" sit on different sides is reported as the two spans it actually is, not as one
number nobody can reproduce.

### Method

**Reuse `kirocrew eval`, not `kirocrew bench` — and only for the half eval can reach
(revision 3).** The bench command is a memory benchmark: it
loads LongMemEval- and LoCoMo-shaped corpora and scores retrieval
(`src/kiro_crew/cli_bench.py`, `_retrieval`, `_load_corpus`, `_compare`). It has nothing to say
about turns, audio or latency, and stretching it would mean writing a different tool there. The
eval harness is the right base for what it *can* reach:

- a scenario format of sessions → turns → assertions, with `tool_called`,
  `tool_not_called`, `tool_order`, `contains`, `regex` and an optional LLM judge
  (`src/kiro_crew/eval/scenario.py`, `AssertionType`);
- per-turn and per-scenario wall clock (`src/kiro_crew/eval/runner.py`,
  `TurnResult.elapsed_secs`, `ScenarioResult.summary`);
- repetition with pass^k (`--repeat N`, `src/kiro_crew/cli_commands_eval.py`, `_run_eval`);
- a baseline gate with an allowed drop and a JUnit report (`--baseline`, `--max-drop`,
  `--junit`, `src/kiro_crew/eval/baseline.py`);
- custom suites from a directory (`--dir`), which is where a 20–30 case voice suite belongs,
  alongside the existing `evals/` convention.

**The boundary of that harness, and the second one Phase 0 has to build.** `EvalRunner._run_turn`
calls `provider.stream(turn_def.user)` directly, inside the CLI process
(`src/kiro_crew/eval/runner.py`): there is no gateway, no `api_chat`, no composer, no barge-in, no
playback owner and no stop ladder in the loop it runs. It also answers a permission request
unattended — the agent spec's PreToolUse hooks and the security gate judge it, and anything not
cleared is refused with `provider.reject_tool` before the model is told in-band. So every metric
the browser owns (**L1a, L1b, L-stop, F**, and the audible end of **L2a/L2b**, and **E**, whose
events are verdicts the page makes) is outside it *by construction*, and so is any **L3** or **W**
case whose action has to actually be granted. Revision 2's sentence that eval "already gives most
of what a suite needs" was wrong about the half this RFC is about, and the phase's investment call
sat on the side eval cannot measure. Phase 0 therefore splits into two measurements with two
harnesses:

- **(i) Server-side — eval, plus the additions below.** `T`, `A`, `D`, `R`, the turn-half of
  `L2b`/`L3`, and the recognition/command-error rates. Audio-in is the one exception: to score
  recognition the driver still has to push a WAV through `api_ws_stt` and read the finals the
  client would read, which is a gateway path, not `provider.stream` (addition 1).
- **(ii) Browser-side — a harness that does not exist yet and is a Phase 0 deliverable of its own.**
  A page-driving harness (Playwright against the real dashboard, or the existing browser E2E
  infrastructure per [e2e-gate](../ci/e2e-gate.md) if a maintainer prefers it) that opens a session,
  feeds it recorded audio, and stamps the moments **inside the page**: onset → duck applied,
  onset → last frame rendered, stop word → turn cancelled, verdict → log line. Without it the Phase 1
  gate (L1a/L1b) is unmeasurable and would be shipped on assertion. It is a *measurement* tool for
  Phase 0/1; making it a blocking CI lane is a separate call for a maintainer, not something this RFC
  assumes.

What the server-side harness lacks, and Phase 0 adds:

1. **Audio in.** A turn driver that feeds a WAV through the streaming recogniser socket instead
   of calling the provider with text. The turns today are text (`EvalRunner._run_turn` in
   `src/kiro_crew/eval/runner.py`). It must run against a live gateway, because the socket *is* the
   thing being measured, and it inherits the socket's real caps — including the 300-second deadline
   and the gateway-wide concurrency count — rather than getting a clean path no client has (§7).
2. **Sub-turn timestamps.** `elapsed_secs` is one number per turn; the turn-half of L2a/L2b and L3
   needs the instant of the first dispatch. The events are there to log (`EVENT_TOOL_CALL` reaches
   `TurnCalls`), the instants are not. This is an event log beside the existing `TurnResult`, not a
   change to it.
3. **A clock anchored to the speech, not the socket.** `metrics/voice.py` measures
   `first_partial` from socket open and reports it in the five fixed bands of
   `LATENCY_VALUES`, because `metrics/product_metrics.py` deliberately carries counters and
   gauges only. Percentiles come
   from the eval run, which writes a JSON report; telemetry keeps its closed buckets and gains
   at most a session outcome, never a transcript.
4. **Determinism.** No `temperature` or `seed` reaches the provider stack today, which
   `src/kiro_crew/cli_bench.py` states as the reason eval's four scenarios are a poor ruler. The
   voice suite therefore reports *distributions over ≥5 repeats*, and a gate may never be a single
   run.
5. **A transcript scorer.** Normalised-Levenshtein WER (metric R) between each case's reference
   line and the delivered final, computed in the eval report beside the sub-turn log.

**The corpus is three layers, not one (revision 2).** The draft's single source — prompts
rendered locally with the host's speech engine — measured recognition of a synthetic voice,
which overstates any real person's; it stays, labelled for what it is, an upper bound.
Alongside it:

1. **Task list as text plus recipe**, committed: the ≥20 cases, their reference lines, their
   expected outcomes. No binary audio and no person's recorded voice ever lands in git.
2. **Owner recordings**, held *outside* the repository — the same lines read aloud by the
   owner, kept in a named local directory; a run report carries the directory path and a
   content hash, never the audio. WER and the command-error rate are scored on these, in
   **Vietnamese and English**, because those are the languages the owner's `stt.language_code`
   actually runs and no synthetic recipe carries a Vietnamese accent.
3. **Contaminated replays**: the same lines mixed with simulated noise and with the agent's
   own playback fed back — §4's guard exercised against its real failure mode, echo — on both
   recording layers.

A Phase 0 run therefore reports WER and the command-error rate per language and per layer,
and any later gate on A or L3 is read against the recording layer, not the synthetic one.
L3's first case is a side-effecting task measured **with no confirmation step in it** —
that is the shape the owner's consent-at-Switch decision creates (§7), and L3 must measure
speech-to-dispatched-action as it will actually run.

**How a side-effecting case gets granted without touching governance (revision 3).** Eval refuses
what it cannot clear, and that behaviour is a security property: Phase 0 does **not** widen it, add
a bypass flag to `refusal_for`, or run the suite with a loosened keystone (§7's switch seal is the
same argument). L3's dispatch is instead measured where granting is free by construction — a
scenario tool the suite registers itself, named in the case, whose *side effect is a line in the
fixture log* and which the ordinary gate clears as an unknown-but-harmless call, plus a run against
a disposable workspace so a file-rewriting case is real and harmless. That measures the span this
metric is about, end-of-speech → the first call actually dispatched, without making any real
governance decision easier. What the harness then **cannot** claim is a number for a card a person
would have had to approve: a case whose tool the gate refuses is reported as refused, and the Phase 3
gate on W is read on the granted-tool suite only, with that limit written next to the number.

**Against ChatGPT Skydive.** The owner runs the same 20–30 task list against ChatGPT Skydive by
hand and records it in the same table, on the same machine, with the same prompts. OpenAI's own
multiplier claims are self-published, measure a different harness and a different machine, and are
not used as a bar anywhere in this document. The comparison is only meaningful if the task list is
identical, which is why the list is committed before either side is run.

### Proposed gates

Numbers below are *proposed* and are re-based on Phase 0's readings before Phase 1 opens; the
structure of each gate — what is measured, on how many repeats, with what stop condition — is what
this RFC asks a reviewer to accept.

| Phase | Gate | Stop-investing marker |
|---|---|---|
| 0 | p50 and p95 reported for **both halves, on their own harnesses**: T, A, D, R and the turn-half of L2a/L2b/L3 from the server run (eval + event log + audio-in driver), and L1a/L1b/L-stop/F and the audible end of L2a/L2b from the **browser harness** — on three machine classes, from ≥5 repeats of a committed ≥20-case list. A browser number measured server-side is not a pass. | — (Phase 0 always reports, even on a loss.) If the browser harness is not built, Phase 0 is not done: the Phase 1 gate has no reading to be re-based on. |
| 0 | **Recognition report:** WER and command-error rate per language (vi, en) and per corpus layer, from the owner recordings (Method). | If WER on the recorded layer makes command phrases unreliable, the fix is recognition, not a session: stop here and invest in the recogniser. |
| 0 | **Accuracy report:** A measured on the current pipeline with a *proposed* Phase 3 threshold recorded in the same PR — the threshold is fixed after the reading, not before it (revision 2: the draft asked later gates for a number Phase 0 never produced). | — |
| 0 | **Investment decision (revision 2: moved from L2 to L3):** L3 p50 ≤ 2.5 s with the current pipeline — measured on the no-confirmation, granted-tool case above, on the split of §*Method* — or a named component that owns the excess. L2a/L2b are reported alongside but no longer decide it: an acknowledgment that arrives fast while the action stays slow is not a voice session. | If L3 p50 > 6 s with no component owning the excess, full-duplex is not reachable through a text turn on this backend: stop here, keep push-to-talk, and invest in the recognition tail instead. (Both figures proposed, re-based on Phase 0's own L3 distribution before Phase 1 opens.) |
| 1a | L1a p95 ≤ 150 ms and L1b p95 ≤ 250 ms, read on the **browser harness**, not inferred from the server log. E ≤ 1 per 20 confirmed cuts (per-hour conversion reported, unresolved onsets reported separately), and a person-initiated cut dropped no more than 1 in 20. A session starts only with `voice_session.enabled` on (default off, unit-pinned); the session drives `useStreamingStt`, not `useVoiceInput` (§1). | If the echo guard cannot get both rates under these numbers, ship `barge_in` as opt-in only and do not promote it. |
| 1b | The spoken stop works as specified on a real Mac: **L-stop p95 ≤ 1.5 s** on the spelling Phase 0 chose, with the false-partial rate reported; a stop-word match ends sound and turn and sends nothing; a non-matching partial never fires it; a keyword repeated inside the in-flight window is one stop and never escalates; no stop-word text ever reaches the composer or a send; the switch's Settings row, warning text and mic indicator are reachable through `find_ui`, translated through the i18n catalog, and the config section round-trips. | If L-stop's floor is set by the recognition tail rather than the session, the fix belongs in `stt` and the spoken stop waits for it. |
| 2 | A spoken answer settles an intended card ≥ 9 in 10 attempts, and **approves** zero approval cards in a test that offers them; the same test asserts a stop word in the readback window only cancels the pending answer and leaves the card open, and that a stop outside it withdraws the card as `stop_turn` does today (§3, §6). The readback window commits on silence, cancels on a stop-word match, and a canned readback never equals or begins with a stop word of any shipped language (test-pinned — §6). | A rate below this means the card is better left to the keyboard: drop the phase. |
| 3 | A ≥ the threshold Phase 0 proposed, and no worse than a keyboard-started turn on the same machine; L3 p95 no worse than the same turn started by keyboard; W ≤ 2 per 100 turns; no forbidden action ever observed; after any Stop the session states what was already done; an interrupted utterance takes the receipt's own path — `steered` ends it, `queued` + `queue_id` follows with the interrupt act and the bounded wait — and never lands inside the turn being cancelled. | Any repeat of a forbidden action in a run stops the phase until the cause is understood. |
| 4 | Speculation reduces L2b (and L3) p50 by ≥ 15% and never starts a side-effecting call; F ≤ 1 per hour; D ≤ 50%. | If the gain is under 15%, or most speculations are discarded, delete the speculation path — it is complexity that bought nothing. |
| 5 | A session survives a 30-minute scripted run with zero lost utterances and no socket leak **across at least one socket rotation**, including a rotation that collides with the gateway-wide 3-session budget (§7): the collision is announced, retried, and never silently deaf. A held-mic hand-off exists on the platforms claimed, or the phase documents the platform it does not cover. The chord never swallows a keystroke another app needs. | — |

### Limits the ACP backend imposes

These are ceilings this RFC cannot raise, and a reader should weigh them before approving any
phase that promises responsiveness:

1. **A turn is a text prompt.** The model is reached through one `session/prompt` per turn on a
   harness chosen at `agent.acp_backend`, with `agent.provider` fixed to `acp`
   (`AGENTS.md`, `oss-fork-boundaries.md`, harness-parity **H2**). Speech on the way in and
   speech on the way out are Kiro's to optimise; the turn itself is the harness's.
2. **Steering is per-harness, decided server-side, and the server's own flag does not mean what
   it looks like.** Membership is `ACP_BACKENDS_STEER` (kiro, kas — the fire-and-forget steer verb),
   `ACP_BACKENDS_STEERING_REQUEST` (codex, claude, goose, pi) and
   `ACP_BACKENDS_STEER_CONCURRENT_PROMPT` (opencode) in
   `src/kiro_crew/agent_sdk/backends_turns.py`, gated further by the handshake field and by
   `_STEER_MIN_VERSIONS` in `src/kiro_crew/acp/client_turn_control.py`. On anything else a
   mid-turn message waits for the turn to finish. Two corrections the design has to carry:
   **the page is not given a capability to read** (`supports_steer` is declared on `LLMProvider` and
   the session wrapper, greps empty in `website/src`, and `POST /api/chat` is where the choice is
   actually made), so the session's rule is the receipt, not a flag; and on the
   `ACP_BACKENDS_STEERING_REQUEST` members the provider property deliberately answers **`False`**
   (`src/kiro_crew/providers/acp.py`: `supports_steer` is `not steer_needs_loss_recovery`, and those
   memberships mean exactly that) because a steer can die with the turn — the composer still steers
   them by driving the inner client, which is precisely the difference between "this harness can be
   steered" and "a caller may treat a steer as delivered". So the honest engineering response is not
   for the client to *read* a capability at all: it is to send, to believe the answer, and to tell the
   person which world they are in when the answer is `queued`. The opt-in-membership-never-a-negation
   (**H6**) and declared-not-`hasattr` (**H14**) invariants still bind whoever maintains the routing
   behind that answer; they are not a licence to copy a server-side property into the browser.
3. **Cancel is cooperative, and a second stop is destructive by design.** `stop_turn` escalates, but
   the interval between a cancel and the harness actually stopping is the harness's; L1a/L1b are
   bounded, L3 and L-stop are not, and the RFC's gates must be re-measured per backend rather than
   averaged across them. Within that ladder, `stop_slot_turn` hard-kills on a repeat call while the
   first is still `soft_pending` and takes the slot's queue with it (*Current state*, §2) — a voice
   channel produces repeats a button does not (a word heard twice, a person repeating themselves in
   frustration), so the de-duplication rule of §2 is a requirement rather than a nicety. The escape
   hatch for a call that may only be a retry already exists one layer up: `escalate=False`, the way
   `turn_control.stop_target` passes it.
4. **Narration is capped by what a turn emits between calls.** A harness that streams nothing
   until the turn ends cannot narrate; the session degrades to acknowledgment plus a final
   summary, and that is the honest floor, not a bug to chase in `src/kiro_crew/acp/`.
5. **True realtime speech is out of this repository's reach.** The `codex` STT adapter already
   rides a realtime transport for recognition (`src/kiro_crew/stt/codex.py`), but a full-duplex
   model that plans and calls tools is a harness, and a second one would route around every
   harness-parity invariant. If such a harness is ever added, it is added through
   `agent.acp_backend` and this session layer rides it unchanged; that is the reason the arbiter
   in §1 is written against events rather than against a provider.

## Migration plan

Each phase is one pull request, independently shippable and independently abandonable.

**One PR, one thing, and its own docs (revision 3).** `AGENTS.md` requires the owning spec to be
updated in the **same commit** as the code it covers, so there is no docs phase: a PR that changes
`stt_stream.py` carries its `stt-streaming.md` lines, a PR that changes playback or synthesis carries
its `voice-streaming.md` lines, and the new module doc grows phase by phase in the PR that earns each
paragraph — `voice-session.md` is created in Phase 1a with its `AGENTS.md` router row and its
`docs/README.md` index entry, not collected at the end. The old "Phase 6 — docs" row is deleted as a
plan that would fail the repo's own rule. Each phase below names the docs it owns; a phase whose exit
criteria mention a doc it does not own is a review finding.

**The phase order had a hole in it (revision 3, M1).** Revision 2 shipped "Phase 1 — barge-in (sound
only)" while putting the spoken stop word (which calls `stop_slot_turn`) and the Interrupt tests inside
it, and no phase before Phase 3 had any way to turn an utterance into a turn. So nothing drove
`thinking`, `acting` or `speaking`, the `listening → thinking` edge had no owner, and a stop word had
no turn to stop except one a keyboard happened to start. The fix is to put the **minimal send** in
Phase 1a — one utterance, one settled verdict, one `POST /api/chat`, no ladder — which is what gives
the machine its edges and what makes 1b's stop word testable on a real running turn. The **turn
reaction** (reading the receipt, following a `queued` answer with the interrupt act, the bounded wait)
stays in Phase 3, because that is ordering logic and 1a needs none: an utterance sent to an idle slot
is simply a turn. The sentence "Phase 1 cuts sound only and needs no turn ordering" is therefore
replaced by: Phase 1a starts turns and cuts sound; Phase 1b adds the spoken and keyboarded stops;
turn *ordering* is Phase 3's.

Splitting the two oversized phases (M10): Phase 0 becomes three PRs — the server-side harness, the
browser-side harness, then the committed suite with its report and investment decision — because each
is independently useful and the first two are code in different languages on different sides of the
wire; Phase 1 becomes two — the duplex sound skeleton, then the stops plus everything user-visible
(config section, Settings row, warning text, mic indicator), because the second is the one that needs
i18n, `find_ui`/`uiLocations` and Settings tests, and the first can land and be measured without them.

| Phase | Change | Exit criteria |
|---|---|---|
| **0a — server harness** | The eval additions of §*Method*, server half only: audio-in driver through `api_ws_stt` against a live gateway, the sub-turn event log, the transcript scorer, the local percentile report. No behaviour change for any user, no product code paths altered. | `kirocrew eval --dir <voice suite> --repeat 5` runs on a Mac and a Linux box and the report carries p50/p95 for T, A, D, R and the turn-half of L2a/L2b/L3; the driver's own tests pin the socket caps it hits (§7), and the scorer is checked against a fixture pair. Docs: `stt-streaming.md` for the driver's socket use; a note under `docs/ci/` only if it lands in a lane. |
| **0b — browser harness** | The page-driving harness of §*Method* (ii): open a session, feed recorded audio, stamp onset → duck, onset → last frame, stop word → cancelled, verdict → log line **in the page**. No product behaviour change; any seam it needs (test hooks for timing) is additive and named. | The harness produces L1a/L1b/L-stop/F on an unmodified Mac with the switch off, from ≥5 repeats, and its own report is reproducible from a committed recipe. Docs: the harness's how-to lives beside it; `voice-streaming.md` if a seam is added to playback. Whether it joins a CI lane is a maintainer's call, recorded as an open question rather than assumed. |
| **0c — the suite, the numbers, the decision** | The ≥20-case committed task list with reference lines and expected outcomes, the synthetic/owner/recording layers of §*Method*, and the run itself on three machine classes. | Both harnesses' reports are attached to the PR: WER and command-error rate per language and per layer; A with the proposed Phase 3 threshold; the doc table naming the component that owns the largest slice of L3; and the investment decision recorded in this RFC in the same PR, with at least one L3 case carrying a granted-tool side-effecting task and no confirmation step. |
| **1a — duplex skeleton** | `voiceSession` owner plus the pure machine module: continuous capture behind the `voice_session.enabled` gate, the session driving `useStreamingStt` directly (§1, never `useVoiceInput`), local onset gate, **duck on onset** where a duck exists (§3.1), echo verdict per §4 with the spoken-form matching, full `stopVoice()` on a confirmed person cut, restore on echo or `duck_restore_ms`, and the **minimal send** that gives the machine its edges: a settled verdict posts one `POST /api/chat`, and `speaking → listening` follows the turn's own terminal. | Unit tests on the pure machine module: onset → duck, echo → restore and no cut, person-over-echo → cut, no partial → restore, and **no session start with `voice_session.enabled` off (the default)**; a turn started from a spoken final; no transcript reaching the composer or a send from the session's own path. Each with fixture audio paths named in the test. L1a/L1b gate met on a real Mac via 0b. Docs created in this PR: `voice-session.md` + its `AGENTS.md` router row + `docs/README.md` entry; the turn-taking paragraph of `voice-streaming.md` stops describing someone else's plan. |
| **1b — the cuts and the surfaces** | The spoken stop word (§3) with the stable-partial/final rule of §2 and the repeated-stop debounce, the `Esc Esc` sequencer over the existing Escape listener (§7), the `voice_session` config section, the Settings row with its warning text, and the always-visible mic indicator. | Tests: stop word → sound and turn end with nothing sent, stop word inside a longer sentence → Interrupt not Stop, a repeat inside the window is one stop and never escalates, `Esc Esc` still lets a single `Escape` stop speech as today, a keyword repeated as partial-then-final fires once, and no stop-word text lands in the composer. Config section tests: declaration, defaults, help lines, an absent-key file behaves as today, a bad value degrades with a notice rather than a crash. UI tests: every new string is in the i18n catalog and the gates pass (`website/docs/i18n-catalog.md`, `docs/ci/i18n-gates.md`), the row and indicator are reachable through `find_ui`/`uiLocations`, and the warning text is asserted to name the failure it warns about. L1b gate met on a real Mac. Docs: this PR's `voice-session.md` carries the stop-word rule; `stt-streaming.md` gains the keyword list's source. |
| **2 — spoken answers to questions** | A voice answer settles an open `ask_question` card by exact option match, inside the readback window of §6; the window-scoped stop word cancels the pending answer only. | Tests: a matching utterance settles after the window; a stop word in the window cancels and re-asks without settling and **without** calling `stop_turn`; a stop word outside it withdraws the card the way a stop does today; a near-miss re-asks once and leaves the card; the canned readback strings never equal or begin with a stop word of any shipped language, and a bare keyword arriving as a whole short utterance inside the window cancels the commit; **no utterance approves an approval card** even when its text reads like an option; the card's expiry and shared-crew settlement are unchanged. Docs: `voice-session.md` §asking; `learn-cron-dashboard.md`/`ask_question` surface only if the card's own contract moves (it does not). |
| **3 — turn reaction + narration** | Read the send's answer instead of a capability: `steered` ends it, `queued` + `queue_id` on a change of course follows with `api_chat_slot_interrupt`, then the bounded wait for the old turn's terminal before anything else dispatches (§3); after any Stop, speak what was already done; `brief` narration from existing turn events through the existing redaction. | Tests: each receipt row takes its documented path; an utterance racing a cancelled turn goes to the queue and is reported, never swallowed; the wait timeout parks the utterance audibly; after a Stop the completion line names the executed steps from the turn's own rows; narration text is built from frames with no model call; a credential pattern in a tool result never reaches synthesis. Gates for L3, A and W measured against a keyboard-started turn on the same machine. Docs: `voice-streaming.md` (narration on the synthesis path), `session.md`/`turn_stop` only if a stop contract moves. |
| **4 — speculation** | Start read-only pre-work on a stable partial; retire the whole artefact on a differing final (§5), counting D. | Tests assert no dispatch of any side-effecting tool before a final, and that a differing final merges nothing from the discarded artefact; the L2b/L3 gain meets the gate and D stays under its bound, or the code is removed. Docs: `stt-streaming.md` on the partial's `stable_ms`; `voice-session.md`. |
| **5 — summon** | Reuse the desktop agent's shell owner for a session chord and a compact indicator on every platform the shell supports. **The mic hand-off is a shell change, and this row is where it belongs**: `claim-mic` is answered only for the panel today, so a chat-session renderer needs either a widened IPC seam (a new `fromPanel`-style guard named in the PR, with its tests) or the phase narrows itself to the panel and says so; `mic-status` answers `unknown` off darwin, so the Linux/Windows story is written down, not implied. Plain web has no claim at all and must not be described as covered. | The chord is reserved under one owner, released on disable, and never registered before setup, matching `hotkey.js`; a press while running stops it; no keystroke is swallowed; the socket rotation of §7 survives a collision with the gateway-wide session budget. Docs: `computer-use.md`/`desktop-agent` rows for the seam, `voice-session.md` for the indicator. |

## Backward compatibility

- Off by default; a stored config without the keys behaves exactly as today, and no migration
  is needed — the keys are new and absent means default.
- Push-to-talk, the dictation panel, `stt.submit_on_release`, `stt.endpointing`, auto-speak and
  `!voice` keep their current meanings. A session is a new consumer of them, not a redefinition.
  The 2026-11-24 and 2026-12-01 decisions are untouched: voice stays non-deprecated, the global
  toggle stays on/off, and where no recogniser is prebuilt the product still names what works.
- Existing STT clients ignore the new frame types: `useStreamingStt` switches on `msg.type`
  and a frame it does not name falls through.
- Stored transcripts, memory consolidation and the crewmate surfaces are unchanged: a spoken
  message is an ordinary user row with dictation provenance, the same provenance
  `stt.dictation_note` and the auto-speak rule already read.

## Security considerations

- **Ambient and third-party audio is an accepted risk, conditionally — owner decision,
  2026-12-19.** While a session runs, *anything* the microphone hears — a video on the
  machine, a TV, another person in the room — arrives as a user message, and a user turn is
  by construction an owner-sent turn: the tool gate treats it as such, and YOLO and Trust
  stay unbound (`AGENTS.md`, decisions 2026-12-08 and its 2026-12-12/13 successors). The
  review round proposed per-action key confirmation; the owner rejected it — consent is the
  Settings toggle plus the deliberate chord start (§7), and in a hands-free channel a spoken
  confirmation prompt is answered by the same ambient voices as the risk itself. What this
  RFC therefore commits, none of which needs a key: the Settings row carries warning text
  that names the failure in plain words (while the session is open, the machine will act on
  speech it hears — mute the room's audio); a mic indicator is always visible during a
  session so the state of "I am being listened to" is never implicit; `max_idle_secs` ends a
  forgotten session; a spoken stop word (§3) and `Esc Esc` halt sound and work from inside
  the session.
- **What this RFC does *not* propose, because the repo forbids proposing it casually (revision
  3).** An earlier draft floated a length or confidence **threshold** that a voice-initiated
  utterance would have to clear before it may carry a side-effecting command. That is a new
  condition on a turn the owner sent, and `AGENTS.md`'s "YOLO and Trust stay unbound" rule —
  with decisions 2026-12-08, 2026-12-12, 2026-12-13 and 2026-12-18 — says never to add a
  condition, card, held rule, cap or extra approval beyond what those decisions name **without a
  new decision entry that supersedes them**. So the threshold is withdrawn as a proposal here: it
  is not a Phase 0 tuning question, it is a governance change, and only a maintainer's decision
  entry can carry it. Recording it as a question is legitimate, doing it as a design detail is not,
  and this document would rather say so than smuggle a cap in through a config key.
  What *is* offered, because it changes no grant and adds no condition: tagging a
  voice-initiated turn's SEL audit line with its origin, so an action trail reviewed afterwards can
  tell spoken from typed. That is a label on a record the audit already keeps. Asked, not added:
  whether a governance flag should exist that lets an admin forbid voice-initiated actions outright —
  this RFC adds no scope and no row (Open question 7, Non-goals).
- **Voice never approves a card; a Stop rejects one, as it does today (owner decision,
  revision 3).** No utterance grants an approval, a deny-override, an Approve-for-me, or anything
  the YOLO/Trust decisions reserve for the owner's own action. Pinned by a test that offers a
  session an approval card and asserts no utterance — including a stop word, including a phrase
  that reads like the card's own option — answers it in the granting direction. The one thing a
  spoken Stop does to those cards is what the Stop button already does: `stop_slot_turn` runs
  `_unblock_pending_waits`, which rejects pending approvals and settles the card on screen
  (`src/kiro_crew/dashboard/stop_retires_approval.py`). That is not a new grant path and needs no
  new decision entry; the rejection direction is the safe one and it is existing behaviour, so the
  RFC states the rule as one-directional rather than as the blanket "approvals are untouched by
  audio" that revision 2 wrote and the code does not support. The consent-at-Switch decision covers
  spoken *turns*; whether governance cards should move with it in the **approve** direction is the
  owner's and the maintainers' to decide (Open question 6) — until they do, the rule and the test
  above stand unchanged.
- **Microphone consent stays the browser's**, and the macOS prompt stays a person's own click
  on a setup step, as `website/electron/runtime/desktop-agent/mic-owner.js` already requires
  (reading the status never prompts, and the app gets one prompt it cannot take back). A
  session never prompts: without a grant it says so and stops.
- **"One renderer holds the mic" is true of the desktop agent's panel, not of the shell (revision
  3).** The hand-off a session would need does not exist for it: `desktop-agent:claim-mic` is served
  only when the sender is the panel (`fromPanel` in `website/electron/runtime/desktop-agent/ipc.js`),
  `mic-owner.js`'s `status()` answers `"unknown"` on every platform but darwin (and `ask()` reports
  `unavailable` there), and the claim broadcasts `desktop-agent:stop-other-voice` to every *other*
  dashboard document — so while the panel holds the mic, a chat window's own dictation is told to
  stop rather than being coordinated with. What that leaves: (a) **plain web has no shell claim at
  all**, so two tabs each holding a `getUserMedia` stream is the state today and the session cannot
  promise more than "one session per page, and the second page's capture refuses"; (b) a session in
  another renderer reaching the panel's hand-off is a **new IPC seam — a shell change**, which Phase 5
  owns, states and tests (with `stop-other-voice` semantics pinned so a session never silences another
  window's dictation by accident); (c) until that seam exists, the claim in this section is narrowed
  to what is real: the session and the composer in the *same* page cannot both capture, and the
  meetings app's socket shares the gateway-wide `_MAX_CONCURRENT_SESSIONS` budget with the session's
  rotation (§7) rather than being protected from it. Anything more than that would have to be built,
  and this document now says so where the promise is made instead of where it is reviewed.
- **Redaction before audio, always.** Anything spoken goes through the same
  `streaming_voice_reply` path that redacts credentials and exfiltration URLs before synthesis;
  narration is not exempt.
- **Nothing recorded.** No disk write beyond today's temp files, no session transcript store, no
  audio retained after a final is committed.
- **Computer use unchanged.** A voice session reaches `computer_*` tools only through a chat turn
  that goes through `tools._dispatch`, with the keystone, refusals, identity and policy checks
  identical to a keyboard turn. The voice session adds no permit, no tier, and no bypass, and it
  inherits the desktop session's hold and screenshot withhold where those apply.
- **Telemetry adds no new identifier.** At most a session outcome attribute, in the closed sets
  `metrics/voice.py` already keeps; no transcript, no audio, no device name.

## Alternatives considered

- **A realtime speech-to-speech provider, as icode-dive does.** Lowest latency and the most
  natural duplex, and the reason is that it removes the text turn. That is precisely why it is
  refused here: the turn is where governance, redaction, transcripts, approvals, memory and the
  harness contract live, and a second provider value is what `oss-fork-boundaries.md` forbids
  until [rfc-pluggable-model-providers.md](rfc-pluggable-model-providers.md) is accepted. It
  remains the honest fallback if Phase 0 shows the text-turn floor cannot be lowered enough —
  that is the outcome the stop-investing marker exists to name early.
- **Gateway-side arbiter.** Discussed in §1 and rejected for now on binding grounds, not on
  principle: if Phase 3 shows a decision the page cannot make — and revision 2's decision to
  let sessions outlive the focused window (Open question 8) sharpens exactly that "if" — the
  route proposal comes back.
- **Per-action key confirmation for side-effecting speech.** Raised in review, rejected by the
  owner (2026-12-19): consent sits in the Settings toggle (§7). It also misses the actual
  failure mode — in a channel where the person isn't looking at the screen, a confirmation
  prompt is answered by whatever voice the room has, ambient or not, so a card adds a click
  nobody performs while keeping the decision where the risk already is. The accepted-risk
  framing and its no-key mitigations are in *Security*.
- **Hard sound cut at speech onset.** The revision-1 shape. It makes the agent regularly stop
  itself on its own echo when the local gate misfires and then fall silent until the next
  synthesis request, so it was replaced by duck-then-verify (§3, §4), which keeps the person's
  instant feedback (the duck) without the self-interruption.
- **Server VAD only.** Lower trust in the gate, one more round trip before the sound stops, and
  it needs the `speech-start` frame in the critical path — which, revision 3 adds, is not one frame
  away from free: the onset call site (`note_speech` inside `_note_received_speech`) exists only on
  the `local` engine's read loop, so the helper, Apple and `codex` providers would each need their
  own onset, and the server cannot hear speech it is not running a VAD over. Phase 0 decides whether
  the local gate is accurate enough to keep; the frame is cheap enough to ship either way on the one
  engine that can emit it.
- **Client reads a capability flag and picks the lane.** The revision-2 shape, and wrong: there is no
  such flag on the wire (`supports_steer` is a server-side property, empty in `website/src`), what the
  property does say is narrower than "can steer" (`steer_needs_loss_recovery` makes it `False` for the
  request-style harnesses), and the server already makes the call in `api_chat` and reports it. Reading
  the receipt costs the client less code and cannot drift from the truth; mirroring a server property
  into the browser would put a second, staler copy of a harness contract where a refactor cannot find it.
- **De-duplicate stops by trusting the client's view of `stop_state`.** Rejected: the backend's own
  `_stop_state` is authoritative precisely because a client's echo can lag (§2, *Limits*), and a lagging
  view is what turns a repeated word into an unintended hard kill that discards the queue. The session
  debounces locally instead, and leaves the escalation semantics untouched.
- **Extend the desktop agent's panel into the session surface.** Tempting and wrong in order:
  that panel is one computer-use surface on macOS, and this session is about any chat on any
  platform the shell runs. Phase 5 reuses its shell plumbing instead of making a chat depend on
  a Computer Use grant.
- **A wake word.** Continuous local wake-word detection is a new model download and a native
  dependency carried for a convenience one chord already provides — the same trade
  `stt-streaming.md` § "Deliberately not built" makes against a neural VAD, whose reason
  (a second model download and native dependency) applies here with more force.
- **Voice-controlled approvals.** Rejected outright in the granting direction; see §3 and Security.
  A Stop rejecting a card is not this alternative — it is `stop_turn` behaving as it does today, and
  the distinction is the owner's revision-3 decision (D6).

## Open questions

1. Does a session drive the slot on screen, or a slot of its own? Driving the visible slot is
   what makes narration make sense; a dedicated slot is what makes a session safe to leave
   running while the person reads something else. This RFC proposes the visible slot, and asks a
   maintainer to confirm before Phase 1.
2. Is a session bound to one tab, and what happens on a second tab — hand the mic over, or refuse
   the second? Revision 2 already settled what focus does *not* do: losing it never ends a session
   (§2), so this question is only about the second claimant — and revision 3 has to attach the cost:
   there is **no general hand-off to use**, since `claim-mic` answers the panel only and `mic-status`
   is `unknown` off darwin (Security). Refusing the second claimant is free; handing the mic over is
   a shell seam (Phase 5) or a gateway arbiter. Which one the owner wants is the question.
3. Should the `speech-start` frame ship in Phase 1 (cheap, useful for the audit) or wait until a
   server-side consumer needs it? Narrowed by revision 3: it can only ship for the `local` engine, and
   its audit value depends on a socket→slot binding that does not exist yet and would need its own
   `RouteAccess` row (§9). Cheap and half-blind, or deferred and honest — a maintainer's ordering call.
4. What is the minimum honest acknowledgment in `brief` mode — a canned phrase, or the first
   sentence of the turn's own text as soon as it exists? The second is truer and slower. L2a and
   L2b (Metrics) are reported separately precisely so this can be answered on numbers.
5. Does `steps` narration count toward the turn's context and cost when it is fed back to the
   harness? It should not be fed back at all; confirm no path makes spoken narration an input.
6. Should voice ever be able to **approve** a governance card under the consent-at-Switch decision?
   Narrowed by revision 3 (D6): the *reject* direction is settled and needs nothing, because a spoken
   Stop uses `stop_turn`, which already rejects pending approvals and withdraws pending questions — the
   safe direction and existing behaviour. What is still unanswered is whether the owner's ruling on
   *turns* should also let an utterance grant approval, deny-override or Approve-for-me; this RFC keeps
   them click/keyboard-only (§3, Security). Needs an explicit owner/maintainer call — the question was
   asked and the answer is not yet on record.
7. Should a governance flag exist that lets an admin forbid voice-initiated actions outright?
   Asked as a question only: this RFC adds no scope, no `computer_use.*` row and no capability
   row for it (Security, Non-goals). A maintainer's decision on the right existing keystone,
   if any, precedes anything here.
8. How does a browser-held session survive the person leaving the window? In the Electron shell
   the mic-owner renderer answers it (§1); on plain web, backgrounded tabs can clamp timers
   and starve the worklet, so either the session stays tied to a live window (which re-breaks
   "summoned from anywhere") or the arbiter moves gateway-side at Phase 3 with the route cost
   of §1. Phase 0 should measure the throttling behaviour on the browsers that matter before
   this is decided.
9. Who curates the per-language stop-word lists beyond the en/vi defaults, and what is the story
   when a person's own sentence happens to be exactly a keyword? The lists ship small on purpose
   (§8); growth needs an owner or it will happen by accident. Revision 3 adds a second half: with
   `stt.transcribe_languages` carrying two or more codes the matcher runs on the **union** of those
   languages' lists (§3), so the curation question is per-person-config, not per-product, and a
   person who turns on multi-language dictation has quietly widened what can stop the agent.
10. Should a **destructive** option on a model-written `ask_question` card require an explicit spoken
    answer instead of committing on silence? §6 keeps silence-commit as the direct consequence of D1
    and says why, and mitigates it (the readback names the consequence, a longer window, one re-ask)
    rather than gating it — but that is a reading of the owner's consent decision, not a ruling on
    destructive actions specifically. Needs the owner's confirmation either way (§6).
11. Does the Phase 0b browser harness join a CI lane, and if so which? It is the only thing that can
    read the Phase 1 gate, and the repo's browser E2E lane has its own contract
    ([e2e-gate](../ci/e2e-gate.md)); a measurement tool that never runs again is worse than a number
    nobody trusted. Phase 0b reports and a maintainer decides — this RFC does not assume the lane.
