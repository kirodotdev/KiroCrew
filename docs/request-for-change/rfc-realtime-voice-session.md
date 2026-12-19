---
title: Skydive-style realtime voice session
status: draft
author: tienbm92
created: 2026-12-19
last-audited: 2026-12-19
audited-at: d68f70ba58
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
speech-to-speech lane, no second LLM, and no new execution path: every spoken utterance
becomes either a user message or steer on an existing chat slot, or an answer to an
already-open question card. What is new is the layer that decides *who holds the floor*
— stop the sound, stop the turn, steer it, queue behind it, or wait for an answer — and
the narration that speaks what the turn already reported.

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
   and work together.
6. **Ask on conflict.** Ambiguous or contradictory data raises a question the person
   answers, in the same channel, rather than a guess.

### Current state (read at `d68f70ba58`)

Every row was grepped for both the definition and its callers; the claim column is what
main does today, not what a doc plans.

| Piece | On main | Where | What is missing |
|---|---|---|---|
| Streaming recognition | Yes. Browser streams 16 kHz mono Int16 PCM; server relays `ready` / `status` / `partial` / `final` / `endpoint` / `error`. | `src/kiro_crew/dashboard/stt_stream.py` (`api_ws_stt`), `website/src/hooks/useStreamingStt.ts` (`useStreamingStt`) | Bound to one recording per press. A session wants a socket that outlives an utterance; today `_MAX_STREAM_DURATION_SECS` and `_MAX_CONCURRENT_SESSIONS` end or refuse a long-lived one. |
| Energy VAD + semantic endpointing | Yes. Noise-floor-tracking VAD, and a background model that judges an utterance complete. | `src/kiro_crew/stt/vad.py` (`Endpointer.push`, `VadState`), `src/kiro_crew/dashboard/stt_stream.py` (`_Endpointer.note_final`, `_classify`) | The verdict only tells the composer it *may submit*. No consumer uses it as a turn-taking signal, and nothing is decided before it. |
| Speech onset signal | Computed, not surfaced. The audio read loop calls into the endpointer the moment VAD sees its first qualifying frame. | `src/kiro_crew/dashboard/stt_stream.py` (`_note_received_speech` → `_Endpointer.note_speech`) | `note_speech` records state only; no frame reaches the client, so a server-driven barge-in cannot exist today. The browser does have a live input level (`useStreamingStt` `onLevel`), enough for a local gate. |
| Half-duplex guard | Yes, and deliberate: starting a recording stops playback so the recogniser does not capture synthesised speech. | `docs/system-specs/modules/voice-streaming.md` §"Interruption"; `website/src/hooks/websocket/voicePlayback.ts` (`stopVoice`, the `voice-stop` listener) | It fires on a *press*, a *send* and a manual read — never on *speech*. A person who talks without pressing interrupts nothing. |
| Spoken reply, streamed per sentence | Yes. Sentence-split chunks synthesis, and auto-speak reads a streaming reply as it arrives, redacting before audio. | `src/kiro_crew/voice_reply.py` (`streaming_voice_reply`, `split_sentences`), `src/kiro_crew/dashboard/chat_voice.py` (`api_voice_synthesize`), `voice-streaming.md` §"Dashboard auto-speak" | It speaks **reply text** only. No step, tool or progress line is ever spoken; `chat_voice.py` never reads tool events. |
| Cancel a synthesis | Yes, keyed by `(slot, request_id)`, with a record that rejects a late synthesis POST. | `src/kiro_crew/dashboard/chat_voice.py` (`api_voice_cancel`), `src/kiro_crew/dashboard/routes/sessions.py` | Nothing calls it because the person started talking. |
| Steer a running turn | Yes. A send into a live turn is accepted and reported as steered, and the mid-turn delivery differs per harness. | `src/kiro_crew/dashboard/chat_api/chat_send.py` (`api_chat`), `src/kiro_crew/acp/session_handle_steering.py` (`steer`), `src/kiro_crew/agent_sdk/backends_turns.py` (`ACP_BACKENDS_STEER`, `ACP_BACKENDS_STEERING_REQUEST`, `ACP_BACKENDS_STEER_CONCURRENT_PROMPT`) | Only a keyboard send uses it. No voice path reaches it, and whether it steers at all depends on the harness (see *Limits the backend imposes*). |
| Stop a turn | Yes: cooperative stop escalating to reset, with a queue the caller can preserve. | `src/kiro_crew/session_lifecycle_parts/turn_stop.py` (`stop_turn`, `cancel_current`), `src/kiro_crew/dashboard/chat_api/turn_stop.py` (`api_chat_slot_stop`, `api_chat_slot_interrupt`, `stop_slot_turn`) | The escalation ladder is bounded by the harness's answer to cancel, not by Kiro; there is no measured figure for it. |
| Stop affordance | Yes: `idle` → `soft_pending` → `killing` with a re-enable escape after a fixed wait. | `website/src/hooks/useStopEscapeHatch.ts` (`KILLING_ESCAPE_MS`), `website/src/components/ChatInput.tsx` | No double-tap gesture, no global key; the composer must be reachable. |
| Queue while busy | Yes. Messages park and drain into the next turn; one can be promoted mid-turn. | `src/kiro_crew/dashboard/chat_turn/queue_drain.py`, `queue_hold.py`, `api_chat_slot_interrupt` | Voice has no way to say "drop what you were doing, do this instead" as one act. |
| Ask the person a question | Yes. A blocking card whose tool call waits for the answer. | `src/kiro_crew/mcp_tools/control.py` (`ask_question`), `src/kiro_crew/dashboard/handlers/ask_question.py`, `src/kiro_crew/dashboard/interaction_coordinator.py` | Answers arrive by click or keyboard. A transcript cannot settle a card; the closest precedent is a bot answering one from chat text ([rfc-bot-hears-user-card-answers.md](rfc-bot-hears-user-card-answers.md), `implemented`). |
| Global shortcut, overlay, mic hand-off | Partly, for the desktop agent only, on macOS: a shell owner with a reserved chord, a non-activating panel, one renderer holding the mic, and a stop that works when the panel cannot. | `website/electron/runtime/desktop-agent/` (`index.js`, `hotkey.js`, `mic-owner.js`, `panel-window.js`, `run-stop.js`), `src/kiro_crew/dashboard/routes/system.py` (`/api/computer-use/desktop-agent/*`), `website/electron/global-hotkey.js` (`bindGlobalHotkey`), `website/electron/shell-shortcut-reservations.js` (`reserve`, `isReserved`) | It is a computer-use surface, not a chat session. No session shortcut exists for a normal chat; `website/electron/mochi/shortcuts.js` (`ACCELERATORS`) deliberately wires no voice chord. |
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
- Barge-in whose *sound* stop is bounded by Kiro alone, and whose *turn* reaction uses the
  existing steer-or-stop ladder rather than a new one.
- Narration of what a turn is doing, drawn only from events the turn already emits.
- A spoken answer to an open question card, and never to an approval.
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

A gateway-side arbiter would need, in one place, the VAD, the slot binding, the open-card
state and the stop ladder. The STT socket has none of the slot half — it audits a `caller`,
never a slot (`stt_stream.py`, `_emit_end_audit`) — so binding it would mean a new
authorised route surface and a new `RouteAccess` row for a decision the page can already
make. Phase 1 therefore adds no route. If Phase 3 shows a decision that cannot be made in
the page, that phase carries its own route proposal and its own access label, per
[route-access.md](../system-specs/modules/route-access.md).

New browser owner: `website/src/hooks/voiceSession.ts`, composing the existing hooks, plus
a small pure core (`website/src/lib/voiceSessionMachine.ts`) so the state machine is unit
testable without audio, DOM or a socket.

### 2. States

Forward edges, one per line (`from  event  ->  to`):

```
off        one chord          ->  listening
listening  a stable partial   ->  thinking
thinking   a tool call        ->  acting
acting     a step line        ->  speaking
speaking   audio played out   ->  listening
thinking   the turn ends      ->  speaking
acting     the turn ends      ->  speaking
```

Interruption, from `thinking`, `acting` or `speaking`: qualified speech onset stops the
sound at once; the turn then takes whichever of these the backend can honour — a steer
(a steering harness), a stop-then-send (a queue-only harness), or a new turn (nothing is
running).

Side states, reachable from any of the above: `asking` while an `ask_question` card holds
the turn, `held` while the person's own keyboard or mouse is in use, and `off` from the
chord pressed again, `Esc Esc`, the Stop control, the slot losing focus, or
`voice_session.max_idle_secs`.

| State | Mic | Sound | Turn |
|---|---|---|---|
| `off` | closed | none | none |
| `listening` | open, one socket | quiet | idle |
| `thinking` | open | optional acknowledgment | a turn is starting or running |
| `acting` | open | narration of steps | tool calls in flight |
| `speaking` | **open** | playing | running or done |
| `asking` | open | prompt played | blocked on `ask_question` |
| `held` | open | quiet | paused, on the person's own input |

`speaking` keeping the mic open is the whole difference from today, and it is why §4 and §7
exist. Entry is one chord; exit is the same chord, `Esc Esc`, the Stop button, the slot
losing focus, or `max_idle_secs`.

### 3. Barge-in

Two cuts with different owners and different guarantees:

1. **Sound stop, local, immediate.** On qualified onset while `speaking` — the input level
   above the running noise floor for a hangover window — call `stopVoice()` on the same
   path `voice-stop` already uses. No network, no model, no turn decision. This is the part
   this RFC can promise a tight threshold for.
2. **Turn reaction, chosen from what the backend can do.** Read the session's own capability
   rather than a name: `supports_steer` on the provider
   (`src/kiro_crew/providers/base.py`), whose membership is the sets in
   `src/kiro_crew/agent_sdk/backends_turns.py` and, for claude and codex, the handshake
   field `initialize._meta.steering.supported`
   (`src/kiro_crew/agent_sdk/backend_cards.py`, `ADVERTISED_FIELD_BY_LINE`).

| Capability | Reaction to a completed interruption |
|---|---|
| Harness takes a steer | Send the utterance as a steer through `POST /api/chat` and keep the turn running. |
| Harness queues only | Stop first (`stop_turn` with `preserve_queue=True`), then send, so the person is never talking to a wall. The overlay says "restarting", not "got it". |
| Harness unreachable / turn already done | Treat it as a new message. |

A mid-turn message on a queueing harness is already surfaced in the composer
(`steer_unadvertised_issue` in `src/kiro_crew/acp/client_turn_control.py`); the session must
say the same thing in speech rather than pretending the steer landed.

**Never auto-answer an approval from speech.** Approval cards, deny-override cards and
Approve-for-me are settled only by the person's own click or keyboard, whatever the session
state. `AGENTS.md` records that these grants follow the chat's mode and that a grant
reaching a path the decision does not name is a defect; a misheard syllable is not a path
any decision names. §6 covers the kind of card voice *may* answer.

### 4. Not hearing itself

A session that speaks and listens transcribes its own voice unless something stops it. Two
defences, both required:

- **Ask for cancellation explicitly and measure it.** Pass `echoCancellation` (and leave
  `noiseSuppression` on) in the capture constraints — nothing in `website/src` requests
  either today — and record, in Phase 0, whether the agent's own speech still arrives as a
  transcript on the machines that matter.
- **Lexical echo rejection.** The playback owner already knows, in order, the text of every
  request spoken in this playback context. Compare an incoming partial against that recent
  speech; a strong match during playback is the agent, is dropped, and does not count as an
  interruption. A person talking *over* it does not match and cuts through. This guard lives
  in the pure machine module so it can be tested with fixtures and no audio.

An echo rejection that is too eager makes the session deaf; too loose makes it argue with
itself. Phase 0 measures both error rates on a fixed set of recordings before any threshold
is frozen.

### 5. Starting before the sentence ends

Speculation is allowed **only for work with no side effects**, because the price of being
wrong is bounded that way:

- prewarm the recogniser (`POST /api/stt/prewarm`, already a route);
- polish the transcript (`stt.polish`);
- recall memory for the phrase so far;
- for a desktop-agent request, produce a *plan*, which is text and touches nothing.

The trigger is a partial that has been stable for a window the length of a clause, not a
timer. When the final arrives, either the speculation matches and the work is already done,
or it differs and the speculative result is discarded and re-pointed. No tool call, no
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
answer under two conditions: the utterance names one of the card's own options (exact match
after normalisation, or the option's number), and the answer is echoed back before it
commits ("Deleting the draft — say undo"). Anything else re-asks once and then leaves the card
open on screen, because the fallback for a voice session that cannot hear you is the thing a
voice session was meant to avoid. The card's own lifecycle, its expiry and its shared-crew
settlement are untouched; the voice answer arrives as the same answer the click would have
produced.

Conflict in the *data* — the person said Tuesday, the file says Thursday — is the model's
business, not the session's: the session's job is to make asking cheap and answering audible.

### 7. Kill switch, privacy and bounds

- **One switch, off.** `voice_session.enabled` (default off). Nothing in this RFC runs, and
  nothing in the existing speech paths changes, while it is off. `!voice` and
  `voice_reply.enabled` keep the meanings the 2026-11-24 decision recorded; a session is a
  mode inside voice being on, never a way to turn voice on.
- **Three stops.** The entry chord again (as the desktop agent RFC does: a press during a run
  stops it), `Esc Esc` anywhere, and the existing Stop control. Any one ends sound, mic and
  turn within one frame for sound and within the stop ladder for the turn. `voice-off` is
  honoured mid-session with no restart, matching how the desktop agent's shortcut press
  during a run behaves.
- **Nothing new leaves the machine and nothing new is kept.** Audio keeps today's rule — it
  is streamed to the selected recogniser and not written to disk outside the existing temp
  files; the transcript becomes an ordinary user row; session state lives in the page and
  dies with it. The provider in use is whatever `stt.provider` already selects, so "which
  backend hears me" has exactly one answer in Settings, not two.
- **A session cannot outlive its bounds.** Reuse the socket caps as the session's: on
  `_MAX_STREAM_DURATION_SECS`, rotate to a fresh socket at an utterance boundary rather than
  dropping audio, and refuse a second concurrent session inside the same gateway, respecting
  `_MAX_CONCURRENT_SESSIONS`.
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
| `voice_session.barge_in` | bool | `true` | Speech stops the sound. Independent so a person who hates being cut off can keep dictation-style order. |
| `voice_session.narration` | `off` \| `brief` \| `steps` | `brief` | How much of the turn is spoken. |
| `voice_session.speculative` | bool | `true` | Read-only pre-work on a stable partial (§5). Bounded by design, so this only turns the wait down. |
| `voice_session.silence_ms` | int | inherits `stt.silence_ms` | Session-level endpoint grace; may be longer than push-to-talk because stopping is not marked by a key release. |
| `voice_session.max_idle_secs` | int | 120 | Ends a forgotten session. |

No key takes a model, an endpoint, a URL or a provider name. Consent for a billed recogniser
stays where it is today.

### 9. Wire changes

Additive, ignore-safe, and small:

- `{"type":"speech-start","noise_floor_db":N}` on the STT socket, emitted where the read loop
  already calls `note_speech`. A client that does not know it behaves exactly as today. It is
  needed for the *server-side* record of an interruption and for a client that would rather not
  run a second VAD; Phase 1 can ship with the local level gate alone, and this frame's existence
  is decided by Phase 0's measurement of both gates.
- One optional field on `partial` (`stable_ms`), so a client can gate speculation on the same
  reading the endpointer uses instead of inventing its own.
- No new HTTP route in Phases 0–2. Turns, steers, stops and cancellation use `POST /api/chat`,
  `POST /api/chat/slots/{slot}/stop` and `POST /api/voice/cancel`.

## Measurement and acceptance thresholds

The owner's brief is precision over promise: this RFC does not claim ChatGPT Skydive-class
responsiveness, because nobody has measured Kiro Crew's floor yet. Phase 0 exists to get the
number, and every later gate is expressed against it.

### Metrics

| Id | Measures | From → to |
|---|---|---|
| **L1 sound-cut** | start of the interruption → last audio frame rendered | local, fully Kiro-owned |
| **L2 first reply** | end of the person's speech (endpoint decided) → first audible byte of *anything* (acknowledgment, narration, or the first sentence) | includes recognition tail + turn start + synthesis |
| **L3 first action** | end of speech → the first tool call actually dispatched | the number that decides whether the voice session is worth having |
| **T task** | end of speech → the turn's terminal event | task completion time |
| **A accuracy** | share of a fixed suite whose outcome is correct, ≥5 repeats per case | `pass^k`-style, all repeats must pass |
| **W wrong-act** | actions that had to be undone, or that the suite marks forbidden | per task and per 100 turns |
| **F false-start** | endpoint fired while the person kept talking, per hour | the eagerness cost of L2 |
| **E echo** | agent's own speech accepted as an interruption, per hour | the cost of §4 |

Percentiles, not means: p50 and p95 of L1–L3 per machine class, because a voice session is
judged on its worst beat.

### Method

**Reuse `kirocrew eval`, not `kirocrew bench`.** The bench command is a memory benchmark: it
loads LongMemEval- and LoCoMo-shaped corpora and scores retrieval
(`src/kiro_crew/cli_bench.py`, `_retrieval`, `_load_corpus`, `_compare`). It has nothing to say
about turns, audio or latency, and stretching it would mean writing a different tool there. The
eval harness is the right base and already gives most of what a suite needs:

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

What it lacks, and Phase 0 adds:

1. **Audio in.** A turn driver that feeds a WAV through the streaming recogniser socket instead
   of calling the provider with text. The turns today are text (`EvalRunner._run_turn` in
   `src/kiro_crew/eval/runner.py`).
2. **Sub-turn timestamps.** `elapsed_secs` is one number per turn; L2 and L3 need the instant of
   the first dispatch and the first byte of audio. This is an event log beside the existing
   `TurnResult`, not a change to it.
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

The corpus stays text plus a generation recipe in the repository — a checked-in list of prompts
rendered locally with the host's own speech engine — so no binary audio lands in git and no
recorded voice of a person is committed.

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
| 0 | p50 and p95 reported for L1–L3 and T on the existing pipeline, on three machine classes, from ≥5 repeats of a committed ≥20-case list. | — (Phase 0 always reports, even on a loss.) |
| 0 | **Investment decision:** L2 p50 ≤ 1.5 s with the current pipeline, or a named component that owns the excess. | If L2 p50 > 3 s with nothing automated, full-duplex is not reachable through a text turn on this backend: stop here, keep push-to-talk, and invest in the recognition tail instead. |
| 1 | L1 p95 ≤ 250 ms. E ≤ 1 per 20 interruptions, and a person-initiated cut dropped no more than 1 in 20. | If the echo guard cannot get both rates under these numbers, ship `barge_in` as opt-in only and do not promote it. |
| 2 | A spoken answer settles an intended card ≥ 9 in 10 attempts, and settles zero approval cards in a test that offers them. | A rate below this means the card is better left to the keyboard: drop the phase. |
| 3 | L3 p95 no worse than the same turn started by keyboard; W ≤ 2 per 100 turns; no forbidden action ever observed. | Any repeat of a forbidden action in a run stops the phase until the cause is understood. |
| 4 | Speculation reduces L2 p50 by ≥ 15% and never starts a side-effecting call; F ≤ 1 per hour. | If the gain is under 15%, delete the speculation path — it is complexity that bought nothing. |
| 5 | A session survives a 30-minute scripted run with zero lost utterances and no socket leak, and the chord never swallows a keystroke another app needs. | — |

### Limits the ACP backend imposes

These are ceilings this RFC cannot raise, and a reader should weigh them before approving any
phase that promises responsiveness:

1. **A turn is a text prompt.** The model is reached through one `session/prompt` per turn on a
   harness chosen at `agent.acp_backend`, with `agent.provider` fixed to `acp`
   (`AGENTS.md`, `oss-fork-boundaries.md`, harness-parity **H2**). Speech on the way in and
   speech on the way out are Kiro's to optimise; the turn itself is the harness's.
2. **Steering is per-harness, not per-Kiro.** Membership is `ACP_BACKENDS_STEER` (kiro, kas),
   `ACP_BACKENDS_STEERING_REQUEST` (codex, claude, goose, pi) and
   `ACP_BACKENDS_STEER_CONCURRENT_PROMPT` (opencode) in
   `src/kiro_crew/agent_sdk/backends_turns.py`, gated further by the handshake field and by
   `_STEER_MIN_VERSIONS` in `src/kiro_crew/acp/client_turn_control.py`. On anything else a
   mid-turn message waits for the turn to finish. The correct engineering response is to *read*
   the capability — opt-in membership, never a negation, per **H6**, and declared on
   `LLMProvider` rather than probed with `hasattr`, per **H14** — and to tell the person which
   world they are in.
3. **Cancel is cooperative.** `stop_turn` escalates, but the interval between a cancel and the
   harness actually stopping is the harness's; L1 is bounded, L3 is not, and the RFC's gates must
   be re-measured per backend rather than averaged across them.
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

| Phase | Change | Exit criteria |
|---|---|---|
| **0 — measure** | A voice suite of ≥20 committed cases plus the eval additions above (audio-in driver, sub-turn event log, local percentile report). No behaviour change for any user. | `kirocrew eval --dir <voice suite> --repeat 5` runs on a Mac and a Linux box; the report carries p50/p95 for L1–L3 and T; the committed doc table names the component that owns the largest slice of L2. The investment decision above is recorded in this RFC in the same PR. |
| **1 — barge-in (sound only)** | `voiceSession` owner: continuous capture, local onset gate, `stopVoice()` on onset, lexical echo rejection, `Esc Esc`. | Unit tests on the pure machine module: onset → stop, echo → drop, person-over-echo → stop, each with fixture audio paths named in the test. L1 gate met on a real Mac. |
| **2 — spoken answers to questions** | A voice answer settles an open `ask_question` card by exact option match, with an audible echo before commit; approvals stay out of reach. | Tests: a matching utterance settles; a near-miss re-asks once and leaves the card; an approval card is never settled by any utterance; the card's expiry and shared-crew settlement are unchanged. |
| **3 — turn reaction + narration** | Choose steer vs stop-and-resend from the provider's declared capability; `brief` narration from existing turn events through the existing redaction. | Tests: each capability row takes its documented path; narration text is built from frames with no model call; a credential pattern in a tool result never reaches synthesis. Gates for L3 and W measured against a keyboard-started turn on the same machine. |
| **4 — speculation** | Start read-only pre-work on a stable partial; discard on a differing final. | Tests assert no dispatch of any side-effecting tool before a final; the L2 gain meets the gate or the code is removed. |
| **5 — summon** | Reuse the desktop agent's shell owner for a session chord and a compact indicator on every platform the shell supports, or document why it stays macOS-only. | The chord is reserved under one owner, released on disable, and never registered before setup, matching `hotkey.js`; a press while running stops it; no keystroke is swallowed. |
| **6 — docs** | A new `docs/system-specs/modules/voice-session.md`, an `AGENTS.md` router row, and cross-links from `stt-streaming.md` and `voice-streaming.md`. | The router table reaches the new doc; the two speech docs no longer describe turn-taking as someone else's; `./scripts/docs-lint.sh` clean. |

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

- **Approvals are out of the audio path.** No utterance settles an approval, a deny-override,
  an Approve-for-me grant, or anything the YOLO/Trust decisions reserve for the owner's own
  action. Pinned by a test that offers a session an approval card and asserts it stays open.
- **Microphone consent stays the browser's**, and the macOS prompt stays a person's own click
  on a setup step, as `website/electron/runtime/desktop-agent/mic-owner.js` already requires
  (reading the status never prompts, and the app gets one prompt it cannot take back). A
  session never prompts: without a grant it says so and stops.
- **One renderer holds the mic.** A session claims it through the same hand-off the desktop
  agent uses, so a session and a composer recording cannot both run, and the meetings app's
  socket cannot be starved past `_MAX_CONCURRENT_SESSIONS`.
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
  principle: if Phase 3 shows a decision the page cannot make, the route proposal comes back.
- **Server VAD only.** Lower trust in the gate, one more round trip before the sound stops, and
  it needs the `speech-start` frame in the critical path. Phase 0 decides whether the local gate
  is accurate enough to keep; the frame is cheap enough to ship either way.
- **Extend the desktop agent's panel into the session surface.** Tempting and wrong in order:
  that panel is one computer-use surface on macOS, and this session is about any chat on any
  platform the shell runs. Phase 5 reuses its shell plumbing instead of making a chat depend on
  a Computer Use grant.
- **A wake word.** Continuous local wake-word detection is a new model download and a native
  dependency carried for a convenience one chord already provides — the same trade
  `stt-streaming.md` § "Deliberately not built" makes against a neural VAD, whose reason
  (a second model download and native dependency) applies here with more force.
- **Voice-controlled approvals.** Rejected outright; see §3 and Security.

## Open questions

1. Does a session drive the slot on screen, or a slot of its own? Driving the visible slot is
   what makes narration make sense; a dedicated slot is what makes a session safe to leave
   running while the person reads something else. This RFC proposes the visible slot, and asks a
   maintainer to confirm before Phase 1.
2. Is a session bound to one tab, and what happens on a second tab — follow the focus, or refuse
   the second? The playback owner already resets on a focus change, which suggests following it.
3. Should the `speech-start` frame ship in Phase 1 (cheap, useful for the audit) or wait until a
   server-side consumer needs it?
4. What is the minimum honest acknowledgment in `brief` mode — a canned phrase, or the first
   sentence of the turn's own text as soon as it exists? The second is truer and slower.
5. Does `steps` narration count toward the turn's context and cost when it is fed back to the
   harness? It should not be fed back at all; confirm no path makes spoken narration an input.
