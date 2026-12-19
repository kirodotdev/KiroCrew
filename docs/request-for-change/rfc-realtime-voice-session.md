---
title: Skydive-style realtime voice session
status: draft
author: tienbm92
created: 2026-12-19
last-audited: 2026-12-19
audited-at: 743a076cfe
revision: 2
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
— duck or cut the sound, halt the turn with a spoken stop word, steer it, queue behind it,
or wait for an answer — and the narration that speaks what the turn already reported.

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
- Consent lives in the switch: a session starts only with `voice_session.enabled` on, and
  nothing ever asks for a per-action key confirmation. That is an owner decision (2026-12-19);
  §7 and *Security* name what it accepts in exchange.
- Barge-in whose *sound* response is bounded by Kiro alone — a duck at once, a full cut only
  once the speech has proven to be the person and not the agent's own echo — and whose
  *turn* reaction uses the existing steer-or-stop ladder rather than a new one.
- A stop that can also be spoken: a short stop word ends sound and turn, sends nothing to
  the model, and leaves the session in `listening`. It is a different cut from an interrupt
  (§3), because wanting the agent to change course and wanting it to halt are different wants.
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
off        one chord          ->  listening        (only when voice_session.enabled — §7)
listening  a final/endpoint   ->  thinking
thinking   a tool call        ->  acting
acting     a step line        ->  speaking
speaking   audio played out   ->  listening
thinking   the turn ends      ->  speaking
acting     the turn ends      ->  speaking
```

`listening → thinking` fires on the **final or endpoint verdict**, not on a partial. A
stable partial starts read-only pre-work (§5), which is deliberately *not* a state: the
machine says the turn began only when the turn actually began, so a discarded speculation
never shows up as a state flip the person has to understand.

Interruption, from `thinking`, `acting` or `speaking`: qualified speech onset **ducks** the
sound at once and the cut is confirmed or reverted when the first disambiguating partial
arrives — the agent's own echo restores the volume and counts as nothing; the person's
voice stops the sound outright and the turn then takes whichever of these the backend can
honour: a steer (a steering harness), a stop-then-send (a queue-only harness), or a new
turn (nothing is running). §3 and §4 own the decision; the state machine only records that
`speaking` can duck without leaving `speaking`.

Stop, from any in-session state: a stop-word match, `Esc Esc`, the Stop control, or the
chord ends the sound and the turn through `stop_turn`, sends nothing to the model, and
lands in `listening` (or `off` for the chord and `Esc Esc`, which end the session — §3, §7).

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
  utterance reaches the running turn as steer (or stop-then-send, or a new message if
  nothing runs).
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
  `COMMON_LANGUAGE_CODES` set in `src/kiro_crew/speech_languages.py`.
- Matching is **exact on a short whole utterance** after normalisation (trim, casefold, strip
  punctuation) — never a substring and never inside a longer sentence. "stop the car
  analogy, tell me about the train instead" is an Interrupt; "stop." is a Stop. Maintenance
  of the per-language lists is Open question 9.
- The turn halt rides the existing ladder: `stop_turn`
  (`src/kiro_crew/session_lifecycle_parts/turn_stop.py`, with `cancel_current` in the same
  module) through `stop_slot_turn` (`src/kiro_crew/dashboard/chat_api/turn_stop.py`). No new
  route, no new control.
- **What was already done is not undone.** A Stop lands after real work: actions taken in
  the turn stand, and the session must *say and show* what completed before the halt
  ("already fixed two files before stopping"), built from the turn's own tool rows the way
  narration is (§6) — never a model call, never a silent half-done claim.
- Phase 1 carries unit tests for the cut itself: a matching stop word stops sound and turn
  and sends nothing; a non-matching partial never fires it; a stop word inside a longer
  sentence routes to Interrupt.

#### Interrupt: the sound cut, then the turn reaction

1. **Duck, local, immediate.** On qualified onset while the agent plays — the input level
   above the running noise floor for a hangover window — duck the playback volume on the
   same browser side `stopVoice()` lives on. No network, no model, no turn decision. This
   is the part this RFC promises a tight threshold for (metric L1a). A revision-1 draft cut
   the sound outright at onset; that made the agent regularly silence itself on its own
   echo and then sit quiet until the next sentence, so the cut now waits for §4's verdict
   while the duck buys headroom immediately.
2. **Confirm, then commit the cut.** When §4's verdict comes back *person*, escalate the
   duck to a full stop (`stopVoice()` on the path `voice-stop` already uses) and take the
   turn reaction; when it comes back *echo*, restore the volume and count nothing. Every
   verdict lands in one log, which is where metrics E (echo accepted as a cut) and the
   dropped-person-cut rate (a person misread as echo) are computed.
3. **Turn reaction, chosen from what the backend can do.** Read the session's own capability
   rather than a name: `supports_steer` on the provider
   (`src/kiro_crew/providers/base.py`), whose membership is the sets in
   `src/kiro_crew/agent_sdk/backends_turns.py` and, for claude and codex, the handshake
   field `initialize._meta.steering.supported`
   (`src/kiro_crew/agent_sdk/backend_cards.py`, `ADVERTISED_FIELD_BY_LINE`).

| Capability | Reaction to a confirmed interruption |
|---|---|
| Harness takes a steer | Send the utterance as a steer through `POST /api/chat` and keep the turn running. |
| Harness queues only | Run the stop as an ordered ladder, then send (below), so the person is never talking to a wall. The overlay says "restarting", not "got it". |
| Harness unreachable / turn already done | Treat it as a new message. |

**Ordering for the queue-only row (revision 2):** stop → *await the old turn's terminal
event or the reset the ladder escalates to* → only then send. A send that races a live
cancellation can land inside the turn being cancelled — consumed as steer by a dying turn,
or mis-ordered in the queue — so the utterance waits for the turn to be provably finished.
The wait is bounded by the ladder's own timeout (`stop_turn` in
`src/kiro_crew/session_lifecycle_parts/turn_stop.py`); if it fires, the session says so
out loud and parks the utterance as an ordinary queued message rather than silently
dropping it or pretending the steer landed. A mid-turn message on a queueing harness is
already surfaced in the composer (`steer_unadvertised_issue` in
`src/kiro_crew/acp/client_turn_control.py`); the session says the same thing in speech.

**Never auto-answer an approval from speech.** Approval cards, deny-override cards and
Approve-for-me are settled only by the person's own click or keyboard, whatever the session
state. `AGENTS.md` records that these grants follow the chat's mode and that a grant
reaching a path the decision does not name is a defect; a misheard syllable is not a path
any decision names. The owner's consent-at-Switch decision (D1, §7) was about *turns*;
whether it should also relax this rule for the governance cards is open — the rule stands
as written and the question is recorded (Open question 6). §6 covers the kind of card
voice *may* answer.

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
gateway even computes the cleaned form as `speakable`, but returns it to the client only on
failure payloads (`voice_error` / the `onVoiceFailed` and `tryClientFallback` path).
Matching echo against raw display text therefore compares the transcript to something that
was *not* what got said, and a long code-heavy reply is where the match is weakest —
exactly where false "person" verdicts would cut the agent off from itself. The durable fix,
in Phase 1: the existing synthesis path carries the `speakable` string it computed onto the
playback owner's request record (additive to the current frames, no new route), and the
matcher keeps a rolling window of the *spoken* form. Until then the matcher compares both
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
  can only start with it on (unit-pinned, Phase 1). There is deliberately **no per-action
  key confirmation and no `voice_session.act_without_confirm`-style setting**: the review
  round raised it and the owner ruled it out. What that trade accepts — TV and third-party
  speech reaching a governed loop whose grants are uncapped — is stated plainly in
  *Security* as an accepted risk with named conditions, mitigated without keys: the Settings
  row carries warning text, the mic indicator is always visible during a session (it ships
  with the session UI in Phase 1; Phase 5 extends it into the shell overlay), and
  `max_idle_secs` ends a forgotten one.
- **Four stops.** The entry chord again (as the desktop agent RFC does: a press during a run
  stops it), `Esc Esc` anywhere, the existing Stop control, and a spoken stop word (§3). Any
  one ends sound and turn within one frame for sound and within the stop ladder for the
  turn; the spoken word and the Stop control *keep the session listening*, the chord and
  `Esc Esc` end the session too. `voice-off` is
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
| `voice_session.barge_in` | bool | `true` | Speech ducks the sound and, once proven the person, stops it. Independent so a person who hates being cut off can keep dictation-style order. |
| `voice_session.narration` | `off` \| `brief` \| `steps` | `brief` | How much of the turn is spoken. |
| `voice_session.speculative` | bool | `true` | Read-only pre-work on a stable partial (§5). Bounded by design, so this only turns the wait down. |
| `voice_session.silence_ms` | int | inherits `stt.silence_ms` | Session-level endpoint grace; may be longer than push-to-talk because stopping is not marked by a key release. |
| `voice_session.stop_keywords` | list[str] | per-language defaults: `"stop"` (en), `"dừng"`, `"thôi"` (vi) | Exact phrases that mean Stop (§3), matched against `stt.language_code`'s language. Small by design; every added phrase raises the chance an ordinary sentence trips it. |
| `voice_session.duck_restore_ms` | int | proposed 600, Phase 0 measures | How long the duck holds waiting for a disambiguating partial before the volume comes back (§4). |
| `voice_session.max_idle_secs` | int | 120 | Ends a forgotten session. With the session no longer bound to the focused window (§1), this plus the always-visible mic indicator is what stops a session running unheard. |

No key takes a model, an endpoint, a URL or a provider name. Consent for a billed recogniser
stays where it is today. No key gates per-action confirmation: the owner's decision puts
consent in `voice_session.enabled` itself (§7), so the key set above adds no new consent
surface.

### 9. Wire changes

Additive, ignore-safe, and small:

- `{"type":"speech-start","noise_floor_db":N}` on the STT socket, emitted where the read loop
  already calls `note_speech`. A client that does not know it behaves exactly as today. It is
  needed for the *server-side* record of an interruption and for a client that would rather not
  run a second VAD; Phase 1 can ship with the local level gate alone, and this frame's existence
  is decided by Phase 0's measurement of both gates.
- One optional field on `partial` (`stable_ms`), so a client can gate speculation on the same
  reading the endpointer uses instead of inventing its own.
- The `speakable` string the synthesis path already computes (§4) rides back to the client on
  the existing frames for the current playback context, so the echo matcher keeps the spoken
  form rather than the display form. Additive and ignore-safe; a client that ignores it
  matches on the display text as before, with the bias described in §4.
- No new HTTP route in Phases 0–2. Turns, steers, stops and cancellation use `POST /api/chat`,
  `POST /api/chat/slots/{slot}/stop` and `POST /api/voice/cancel`.

## Measurement and acceptance thresholds

The owner's brief is precision over promise: this RFC does not claim ChatGPT Skydive-class
responsiveness, because nobody has measured Kiro Crew's floor yet. Phase 0 exists to get the
number, and every later gate is expressed against it.

### Metrics

| Id | Measures | From → to |
|---|---|---|
| **L1a duck** | qualified onset → duck applied to output | local, fully Kiro-owned, the §3 instant response |
| **L1b cut** | onset → last audio frame rendered, on a *confirmed* person cut | local; includes §4's verdict wait |
| **L2a ack** | end of the person's speech (endpoint decided) → first audible byte of *anything*, a canned acknowledgment included | includes recognition tail + turn start + synthesis |
| **L2b content** | end of speech → first audible byte of the turn's *own* text (acknowledgment excluded) | what "it heard me and is answering" actually costs |
| **L3 first action** | end of speech → the first tool call actually dispatched | **the number that decides whether the voice session is worth having** — a fast ack over a slow action is a talking delay, not a voice session (revision 2 moved the investment call here) |
| **T task** | end of speech → the turn's terminal event | task completion time |
| **A accuracy** | share of a fixed suite whose outcome is correct, ≥5 repeats per case | `pass^k`-style, all repeats must pass; Phase 0 reports it and proposes the later threshold (gate table) |
| **W wrong-act** | actions that had to be undone, or that the suite marks forbidden | per task and per 100 turns |
| **F false-start** | endpoint fired while the person kept talking, per hour | the eagerness cost of L2b |
| **D discard** | speculative pre-work retired by a differing final (§5), per speculation attempt | the honesty cost of §5 |
| **E echo** | agent's own speech accepted as an interruption. Reported **both** per hour and per 20 confirmed cuts; same event log, so one converts to the other by the cut rate (`E_per_hour = E_per20 × confirmed cuts per hour ÷ 20`) | the cost of §4 |
| **R recognition** | word error rate (normalised Levenshtein against the reference line) per language, plus the share of command turns where a recognition error changed the executed command | the floor every other voice number sits on (Method) |

Percentiles, not means: p50 and p95 of L1a–L3 and T per machine class, because a voice
session is judged on its worst beat. The dropped-person-cut rate (a real interruption
misread as echo — §4's other error) is reported next to E, per 20 confirmed cuts.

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
2. **Sub-turn timestamps.** `elapsed_secs` is one number per turn; L2a/L2b and L3 need the instant of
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
| 0 | p50 and p95 reported for L1a/L1b, L2a/L2b, L3 and T on the existing pipeline, on three machine classes, from ≥5 repeats of a committed ≥20-case list. | — (Phase 0 always reports, even on a loss.) |
| 0 | **Recognition report:** WER and command-error rate per language (vi, en) and per corpus layer, from the owner recordings (Method). | If WER on the recorded layer makes command phrases unreliable, the fix is recognition, not a session: stop here and invest in the recogniser. |
| 0 | **Accuracy report:** A measured on the current pipeline with a *proposed* Phase 3 threshold recorded in the same PR — the threshold is fixed after the reading, not before it (revision 2: the draft asked later gates for a number Phase 0 never produced). | — |
| 0 | **Investment decision (revision 2: moved from L2 to L3):** L3 p50 ≤ 2.5 s with the current pipeline — measured on the no-confirmation case above — or a named component that owns the excess. L2a/L2b are reported alongside but no longer decide it: an acknowledgment that arrives fast while the action stays slow is not a voice session. | If L3 p50 > 6 s with no component owning the excess, full-duplex is not reachable through a text turn on this backend: stop here, keep push-to-talk, and invest in the recognition tail instead. (Both figures proposed, re-based on Phase 0's own L3 distribution before Phase 1 opens.) |
| 1 | L1a p95 ≤ 150 ms and L1b p95 ≤ 250 ms. E ≤ 1 per 20 confirmed cuts (per-hour conversion reported), and a person-initiated cut dropped no more than 1 in 20. A session starts only with `voice_session.enabled` on (default off, unit-pinned); a stop-word match ends sound and turn and sends nothing, and a non-matching partial never fires it. | If the echo guard cannot get both rates under these numbers, ship `barge_in` as opt-in only and do not promote it. |
| 2 | A spoken answer settles an intended card ≥ 9 in 10 attempts, and settles zero approval cards in a test that offers them. The readback window commits on silence, cancels on a stop-word match, and a canned readback never equals or begins with a stop word of any shipped language (test-pinned — §6). | A rate below this means the card is better left to the keyboard: drop the phase. |
| 3 | A ≥ the threshold Phase 0 proposed, and no worse than a keyboard-started turn on the same machine; L3 p95 no worse than the same turn started by keyboard; W ≤ 2 per 100 turns; no forbidden action ever observed; after any Stop the session states what was already done; the queue-only harness takes the ordered stop → confirm-ended → send path with the utterance never landing in a cancelled turn. | Any repeat of a forbidden action in a run stops the phase until the cause is understood. |
| 4 | Speculation reduces L2b (and L3) p50 by ≥ 15% and never starts a side-effecting call; F ≤ 1 per hour; D ≤ 50%. | If the gain is under 15%, or most speculations are discarded, delete the speculation path — it is complexity that bought nothing. |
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
   harness actually stopping is the harness's; L1a/L1b are bounded, L3 is not, and the RFC's gates must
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

The phase *order* was re-checked against the revision-2 decisions and holds: the Settings
gate and the stop-word cut are pure-client pieces of the barge-in module, so they ride
Phase 1 rather than delaying it; the readback window belongs with card answering, Phase 2;
and the ordered stop ladder belongs with turn reaction, Phase 3, because Phase 1 cuts
sound only and needs no turn ordering at all.

| Phase | Change | Exit criteria |
|---|---|---|
| **0 — measure** | A voice suite of ≥20 committed cases plus the eval additions above (audio-in driver, sub-turn event log, local percentile report, transcript scorer). No behaviour change for any user. | `kirocrew eval --dir <voice suite> --repeat 5` runs on a Mac and a Linux box; the report carries p50/p95 for L1a/L1b, L2a/L2b, L3 and T; WER and command-error rate per language and per corpus layer; A with the proposed Phase 3 threshold; the committed doc table names the component that owns the largest slice of L3. The investment decision above is recorded in this RFC in the same PR, with at least one L3 case carrying a side-effecting task and no confirmation step. |
| **1 — barge-in (sound only)** | `voiceSession` owner: continuous capture behind the `voice_session.enabled` gate, local onset gate, **duck on onset**, echo verdict per §4 (with the spoken-form matching of §4), full `stopVoice()` on a confirmed person cut, restore on echo or `duck_restore_ms`, the spoken stop-word cut (§3), `Esc Esc`. | Unit tests on the pure machine module: onset → duck, echo → restore and no cut, person-over-echo → cut, no partial → restore, stop word → sound and turn end with nothing sent, stop word inside a longer sentence → Interrupt not Stop, and **no session start with `voice_session.enabled` off (the default)**. Each with fixture audio paths named in the test. L1a/L1b gate met on a real Mac. |
| **2 — spoken answers to questions** | A voice answer settles an open `ask_question` card by exact option match, inside the readback window of §6; stop-word cancels the pending commit; approvals stay out of reach. | Tests: a matching utterance settles after the window; a stop word in the window cancels and re-asks without settling; a near-miss re-asks once and leaves the card; the canned readback strings never equal or begin with a stop word of any shipped language, and a bare keyword arriving as a whole short utterance inside the window cancels the commit; an approval card is never settled by any utterance even when its text reads like an option; the card's expiry and shared-crew settlement are unchanged. |
| **3 — turn reaction + narration** | Choose steer vs stop-and-resend from the provider's declared capability, the queue-only row taking the ordered stop → confirm-ended → send ladder with the bounded wait of §3; after any Stop, speak what was already done; `brief` narration from existing turn events through the existing redaction. | Tests: each capability row takes its documented path; an utterance racing a cancelled turn goes to the queue and is reported, never swallowed; the ladder timeout parks the utterance audibly; after a Stop the completion line names the executed steps from the turn's own rows; narration text is built from frames with no model call; a credential pattern in a tool result never reaches synthesis. Gates for L3, A and W measured against a keyboard-started turn on the same machine. |
| **4 — speculation** | Start read-only pre-work on a stable partial; retire the whole artefact on a differing final (§5), counting D. | Tests assert no dispatch of any side-effecting tool before a final, and that a differing final merges nothing from the discarded artefact; the L2b/L3 gain meets the gate and D stays under its bound, or the code is removed. |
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
  the session. Proposed but not required, left to Phase 0's numbers and a maintainer's call:
  a minimum length or confidence floor before a voice-initiated utterance may carry a
  side-effecting command, and tagging each voice-initiated turn's SEL audit line with its
  origin so a reviewed action trail can tell spoken from typed. Asked, not added: whether a
  governance flag should exist that lets an admin forbid voice-initiated actions outright —
  this RFC adds no scope and no row (Open question 7, Non-goals).
- **Approvals are out of the audio path.** No utterance settles an approval, a deny-override,
  an Approve-for-me grant, or anything the YOLO/Trust decisions reserve for the owner's own
  action. Pinned by a test that offers a session an approval card and asserts it stays open.
  The consent-at-Switch decision covers spoken *turns*; whether governance cards should move
  with it is the owner's and the maintainers' to decide (Open question 6) — until they do,
  the rule and the test above stand unchanged.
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
2. Is a session bound to one tab, and what happens on a second tab — hand the mic over, or refuse
   the second? Revision 2 already settled what focus does *not* do: losing it never ends a session
   (§2), so this question is only about the second claimant.
3. Should the `speech-start` frame ship in Phase 1 (cheap, useful for the audit) or wait until a
   server-side consumer needs it?
4. What is the minimum honest acknowledgment in `brief` mode — a canned phrase, or the first
   sentence of the turn's own text as soon as it exists? The second is truer and slower. L2a and
   L2b (Metrics) are reported separately precisely so this can be answered on numbers.
5. Does `steps` narration count toward the turn's context and cost when it is fed back to the
   harness? It should not be fed back at all; confirm no path makes spoken narration an input.
6. Do governance cards stay out of voice's reach under the consent-at-Switch decision? The owner's
   ruling (2026-12-19) moved consent for *turns* to Settings; approval, deny-override and
   Approve-for-me are a separate mechanism whose rules `AGENTS.md` records, and this RFC keeps
   them click/keyboard-only (§3). Needs an explicit owner/maintainer call — the question was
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
   (§8); growth needs an owner or it will happen by accident.
