# Voice Streaming

## Overview

Dashboard text-to-speech has two providers: the host's built-in speech engine
and Amazon Polly. `voice_reply.DEFAULT_PROVIDER` selects the
built-in engine unless configuration selects a valid provider, because it is the
only one that needs nothing installed on macOS and Windows.
`chat_voice.api_voice_synthesize()` sends built-in-engine output as one WAV
chunk and streams Polly sentences as MP3. There is no local `piper` provider (`speech_providers.REMOVED_PROVIDERS`).
Every synthesis has a request identity so the browser can reject audio from a
stopped request.

## The built-in engine

`voice_reply.resolve_system_tts()` returns `(engine, binary)` for the host:
`say` on macOS, `sapi` (Windows PowerShell 5.1 driving `System.Speech`) on
Windows, and `espeak-ng` on other platforms, with the legacy `espeak` binary
accepted as a fallback under the same engine identity. Resolution goes through
`platform_compat.trusted_system_bin`, not `PATH`, so a shim in an
agent-writable directory cannot be handed LLM text. The answer is `None` on any
platform whose engine binary is missing; Linux is the common case — a stock
Ubuntu Desktop ships the espeak-ng library and data but not the CLI — and that is
reported as unavailable rather than papered over.

Windows answers `None` too when Windows PowerShell runs in Constrained Language
Mode, the mode an AppLocker or WDAC policy imposes: both SAPI scripts need
`Add-Type` and `New-Object`, which that mode refuses, so the engine would be
reported and then fail every call. `powershell_language_mode.full_language()`
asks PowerShell for `$ExecutionContext.SessionState.LanguageMode` once per process
(the headless desktop update's overnight check asks the same probe); a printed mode
other than `FullLanguage` means no engine, so the dashboard's synthesis answers
`voice_unavailable`. A manual Read aloud that allowed a client fallback is then
spoken by the webview's own engine when client speech is available; any other
request shows the failure notice. A probe that cannot run leaves the engine
reported. The probe is a process start, so it sits behind the same worker-thread
offload as the stats below.

Resolution is a handful of directory stats, and a stat is not bounded: a fixed
directory on a stalled network or fuse mount blocks, and one loop serves every
session plus its heartbeats. So EVERY async path that reaches it offloads to a
worker thread — `resolve_system_tts_async` for the two synthesis paths and the
endpoint, and `asyncio.to_thread` around `is_available` at the Slack caller,
which reaches the same stats (and, for Polly, a PATH search). The sync
`resolve_system_tts` and `is_available` remain for sync callers; an async caller
using them directly is the defect.

The same rule covers the two SPAWN-PREPARATION steps and the OUTPUT CHECK, all
three of which stat the filesystem for different reasons and are easy to miss
because they read as pure argv rewriting or a cheap size test: the sandbox probe
walks `PATH`, `cgroup_scope_argv` ensures the parent slice's limits through the
cgroup filesystem, and validating the produced audio stats `TMPDIR`, which an
operator can point at a network or FUSE mount. `sandboxed_spawn_argv_async`
carries the first off-loop itself; `cgroup_scope_argv` is wrapped in
`asyncio.to_thread` at both spawn sites, the synthesis path and the voice-listing
probe; and `_produced_audio` exists so the existence and size checks are one
function, offloaded in a single thread hop rather than two.

Two properties are load-bearing:

- **Every engine is sandboxed; Windows uses the first-party carve-out.**
  `_run_tts_subprocess` always calls `sandboxed_spawn_argv_async`, and no
  provider skips it — each parses text it did not author. That entry point is
  chosen over a bare `wrap_argv` because it returns BOTH layers, the OS-level
  wrap and a credential-scrubbed environment, and the child is spawned with that
  `env` (on Windows minus `PSModulePath`: the engine there is Windows PowerShell
  5.1, see `windows_powershell_env` in platform-compat.md). The distinction is
  load-bearing rather than stylistic: on a host with no
  sandbox backend the wrap is inert, so the env scrub is the only control that
  still applies, and a TTS child has no use for the gateway's credentials on any
  platform. macOS and Linux confine normally (`say` was
  verified to produce audio under seatbelt, and standard mode leaves the system
  data directories espeak-ng reads). Windows has no sandbox backend, so instead
  of skipping the wrap the SAPI spawn passes
  `first_party_fixed_argv=engine == SYSTEM_ENGINE_SAPI`. On a backend-less host
  that carve-out runs the spawn loudly warned and SEL-audited with
  `outcome="unconfined"`, and a governance `sandbox.min_level` floor still
  refuses it — controls a plain skip forfeited. It is inert wherever a
  backend exists, and inert wherever the no-backend policy already permits the
  spawn — a declared `sandbox_allow_unsandboxed_exec=true`, or the platform
  default on Windows.

  What earns the claim is that the Windows argv is derived entirely inside this
  package: a System32 `powershell.exe` from `trusted_system_bin`, four
  module-constant flags, and a base64 `-EncodedCommand` whose script interpolates
  only `mkstemp` paths and an integer from `_validate_rate`. Both values a user
  or a model supplies — the reply text and `system_voice` — are spilled to files
  the script reads at runtime. `say`/`espeak-ng` carry the configured voice on
  argv as `-v`, so they evaluate False and cannot claim it; that costs nothing,
  since both platforms have a backend. The call site is allowlisted in
  `test_spawn_audit.py::FIRST_PARTY_SPAWNS` with that reasoning, and
  `test_sapi_claims_the_first_party_carve_out` asserts on the REAL argv that
  neither the voice nor the text appears in it.
- **Text never reaches argv.** `say` and `espeak-ng` read it on stdin. SAPI
  reads it from a temp file whose path is interpolated into a base64
  `-EncodedCommand` payload, so no quoting decision is made about model output.
  On the SAPI path `system_voice` is spilled the same way, so nothing a user or
  a model supplied is on that command line at all. Every spill is unlinked in a
  `finally`.

Speed for this provider comes from the shared `rate` percentage:
`_system_wpm()` scales it against a 175 wpm baseline for `say`/`espeak-ng`, and
`_sapi_rate()` maps it onto SAPI's `-10..10`. `system_voice` is the engine's own
selector (a name for `say` and SAPI, a language code for `espeak-ng`); empty
means the OS default voice.

**A Chinese, Japanese or Korean text names its voice** (`voice_reply_language.py`). A voice of
another language does not fail on it: the English default of macOS reads Chinese as noise. Kana
make a text Japanese, and hangul Korean, whichever of the two is more frequent, when there is at least
one for four Chinese characters. Else Chinese characters make it Chinese, so a foreign word quoted in a
long Chinese reply changes nothing. Half-width letters count too. When the configured voice is not known to speak that language, a voice of the host that does
is named: first one of the system's own language and region (Cantonese in Hong Kong, and for any `yue` system: a spoken language in the tag goes before its region), then mainland Chinese
before the others, and the largest of each. That holds for the empty choice too, since
nothing tells which language the engine's default speaks. The system's language (`system_language()`: the first of
`AppleLanguages`, the Windows display language, or `LC_ALL`, `LC_MESSAGES` and `LANG`) only ranks; one that can not
be read ranks nothing. It is read with each listing. A chosen Japanese voice stays for a text of Chinese
characters with few kana or none, which can be Japanese; on a Japanese system one is picked for it, elsewhere never. With no such voice the choice stands. One of these letters weighs as much as
eight of any other alphabet, so an app's name in a Chinese sentence changes nothing, and neither does one Chinese
name in a longer English reply. A short one with such a name is read by the Chinese voice, which reads both. Every other text keeps the voice it has. Measured on 2026-12-30 on a Mac
in English, transcribed by the local recognizer with its default model: wrong characters in 10
Chinese sentences 100% with the default voice, 3.9% with the Chinese one.

`list_system_voices()` enumerates the engine's voices and
`_parse_system_voices()` normalizes the three listing formats. The SAPI listing
script sets PowerShell's output encoding to UTF-8 before it writes anything:
Windows PowerShell 5.1 otherwise writes piped output in the console's OEM code
page, and a voice name outside ASCII would then not select its voice again. The
pin switches the code page of the console the child runs in, so the listing gets a
hidden console of its own (`CREATE_NO_WINDOW`) rather than sharing the gateway's.
`chat_voice.api_voice_system_voices()` serves them at
`GET /api/voice/system-voices` as `{available, voices}`, and
reports `available: false` for a host with no engine without spawning a probe.

The endpoint has three outcomes, and the panel renders each differently, so the
probe must not collapse two of them. No engine is `available: false`, shown as
neutral status with a re-check. A working engine is `available: true` plus its
voices. A probe that FAILS — spawn error, timeout, or nonzero exit — raises
`SystemVoiceProbeError`, which the handler turns into a 502 carrying
`code: "system_voices_probe_failed"`; returning an empty list instead would be
served as `available: true` and rendered as a picker holding only the OS
default, which reads as "this host has one voice" rather than as a retryable
failure. `system_voices()` keeps one listing for an hour, for this endpoint and for each
synthesis, since it takes about 0.6 s. A failed probe is not kept, and for 5 minutes
after one a synthesis uses the voice it has without asking again, since a stalled one takes 15 s to
fail; Settings asks at once. When a voice picked
for a text fails, the voices are listed again, and another pick reads the same text.

## Resolving the configured provider

`voice_reply.resolve_configured_provider()` is the single reader of the raw
section's `provider`, shared by `slack.handler.load_voice_reply_config()` and
`voice_reply.synthesis_settings()` so the rules cannot drift between the Slack,
Telegram and dashboard paths. Three rules:

- A named, valid provider is kept.
- An invalid or non-string value warns and falls back to `DEFAULT_PROVIDER`,
  never to Polly: reaching a paid service because a key was misspelled is not a
  decision an operator made. The type is checked before the membership test,
  because `config.json` can hold a list or dict where a string belongs and
  `in VALID_PROVIDERS` would raise on those.
- A removed provider (`voice_reply.REMOVED_PROVIDERS`, today `piper`) resolves
  to `DEFAULT_PROVIDER`, and an unnamed provider on a section that still carries
  `piper_model` resolves like any absent provider (`default_provider()`, which
  is `DEFAULT_PROVIDER` on a standalone install), each with one warning per
  process naming the removal. The
  section's `piper_*` keys stay in `config.json` unread, so a downgrade still
  finds them, and no file on disk is touched.

### Registered providers

A composed edition can add TTS providers through the `speech` slot on `PlatformContext` (`SpeechProviderRegistry.tts_providers()`; see `platform-context.md`). The default registry adds none, so a standalone install has exactly `VALID_PROVIDERS`. The built-in sets (`VALID_PROVIDERS`, `REMOVED_PROVIDERS`, `DEFAULT_PROVIDER`) are defined in `speech_providers` and served by `voice_reply`, so boot validates a registry against them without loading the synthesis code. `voice_reply.valid_providers()` is the built-ins plus the registered names.

- **Collision rule.** A registered name may not be a built-in (`polly`, `system`) or a removed provider (`piper`), may not be blank and may not repeat. `speech_providers.validate_speech_registry` refuses any of these at boot with `PlatformCompositionError`, so an edition can add a provider but never replace one.
- **Default precedence.** A stored provider always wins. Only an absent, null or empty value takes `voice_reply.default_provider()`: the edition's `default_tts()` when it names a selectable provider, else `DEFAULT_PROVIDER`. An invalid stored value still falls back to `DEFAULT_PROVIDER`, never to the edition default, for the same reason it never falls back to Polly.

`GET /api/voice/config` serves the same `providers` list the STT config does (`stt-streaming.md` § "The capability `providers` list"): a built-in row is `{name, builtin: true}` with no probe, a registered row carries `name`, `label`, `builtin`, `available`, `reason`, `action`, `error`; built-ins first in `system`, `polly` order. The Settings picker (`VoicePanel`) renders its options from it and falls back to its own `PROVIDER_OPTIONS` when the list is absent. A registered provider shows none of the built-in field sets; when it cannot run, `SpeechProviderNotice` shows its `reason` under the picker: through `ErrorNotice`, with the agent hand-off, when `error` says its check timed out or raised, and otherwise as status text with any sign-in hint.

- **Voice choice.** `registered_voice_config()` puts the chosen voice in
  `voice_config["voice"]`, stored as `voice_reply.voice_id`. With no saved voice,
  it sends `Ruth`. A provider that does not list `Ruth` for the language
  speaks with its own default.
  The provider picks its own engine because `voice_reply.engine` belongs to Polly
  and can remain set after a provider switch. A provider may define an optional
  `async voices(voice_config)` answering a list of `ProviderVoice` and filters it
  by `voice_config["language_code"]` itself. `speech_providers.provider_voices()`
  bounds the call by `CHECK_TIMEOUT_SECS`. It merges repeated IDs and leaves out
  entries past the first 500 and IDs a list may not hold (empty, over 200
  characters, with characters that do not print, or with a space at either end). It
  logs how many, and the response carries the number as `omitted`: `VoicePanel` then
  says that not every voice is shown, and no longer that an unlisted saved voice should
  be replaced, since it may be one of those. `GET /api/voice/voices` serves the list as
  `{id, name, languageCode, gender}` to callers who may read the voice settings,
  with the `provider` and `language_code` it was listed for. `VoicePanel` refuses a
  list that names another pair than it shows, such as one another tab has just
  saved, and an unnamed list with voices (Polly's) when an added provider is
  selected. An answer that is not a
  list gives 502 `voice_list_failed`, the same response as a timeout or provider
  error, so a provider that cannot read its list raises; an empty list means no choice.
  `VoicePanel` shows a Voice picker when the provider lists at least one voice.
  It matches saved IDs exactly and keeps an unlisted saved voice selected and
  named under the picker. If a registered provider does not list `Ruth`, the picker offers it as
  "Provider default". No panel reads this list or Polly's while Settings is saving the voice settings
  or read, even if it was opened after the save started, and the picker of a registered
  provider takes no choice meanwhile. The panel keeps that provider's list for a minute
  and Polly's for an hour. A failed list offers Retry in place of the picker, which
  yields to the connection banner during an outage.
- **Refused voice.** A provider whose service refuses the chosen voice (not `Ruth` standing for no choice, above) raises an exception whose `code` is `voice_rejected`. The synthesis endpoint relays that code and `voiceFailureMessage()` gives it a notice that offers changing Voice or Provider. It is not in `_CLIENT_FALLBACK_CODES`: the browser speaking instead would hide that the choice did not take. A provider may still pick another voice up front for text in a script the chosen one cannot read; that is not a refusal. The gateway never does so for it: the voice named for a Chinese, Japanese or Korean text (above) is the built-in engine's alone. The channel path (`synthesize_speech()`) keeps its contract, `None` and a log line, so the reply arrives as text.

## Components

| Component | Code | Responsibility |
|---|---|---|
| Dashboard routes | `dashboard.routes.sessions.register()` | Registers synthesis, cancellation, configuration, both voice catalogues, and synthesis shutdown cleanup. |
| Voice endpoints | `dashboard.chat_voice.api_voice_config()`, `api_voice_synthesize()`, `api_voice_cancel()`, `api_voice_voices()`, and `api_voice_system_voices()` | Read and persist configuration, synthesize and interrupt dashboard speech, and return the Polly, added-provider and built-in-engine catalogues. |
| Provider implementation | `voice_reply.synthesize_speech()`, `streaming_voice_reply()`, and `stitch_mp3s()` | Redacts text, selects a provider, and joins completed Polly chunks. |
| Streaming playback | `website/src/hooks/websocket/voicePlayback.ts`, `website/src/lib/voicePlayback.ts` | Detects speech boundaries, coalesces pending requests, schedules PCM on one audio clock, and handles interruption. `website/src/hooks/useWebSocket.ts` composes it and routes the `voice_*` frames and the stream and turn boundaries to it. |
| Duplex provider | `website/src/lib/duplexVoice.ts` | In the desktop agent panel only: gives each sentence to the duplex voice provider first (computer-use.md, "A duplex voice provider") |
| Playback failures | `website/src/components/VoicePlaybackNotice.tsx` | Displays localized playback or provider failures and retains their machine code in the error report. |
| Settings | `website/src/pages/settings/VoicePanel.tsx` | Updates auto-speak, provider, and the selected provider's settings; fetches each provider's voice catalogue only while that provider is selected. |
| Slack reply | `slack.transport_dispatch.handle_message_transport()` (the default `messaging.use_transport` path, through `slack.transport_voice.speak_finished_turn()`) and the native `slack.handler.handle_message()`, both through `_reply_by_voice()` and `_safe_voice_reply()` (`slack/handler_runtime/voice.py`) | Starts a background provider-aware voice reply when thread, global, or voice-input settings allow it. |
| WhatsApp reply | `whatsapp.transport_dispatch.WhatsAppDispatcher._speak_reply()` | Answers an inbound voice note with a push-to-talk note after the text when `whatsapp.auto_reply_to_voice` is on. Polly only: it passes `ogg_opus=True` through `synthesize_and_deliver()`, so Polly writes Ogg/Opus (`.ogg`), the container a WhatsApp voice note plays; the built-in engine's WAV is skipped rather than sent. |

## Dashboard auto-speak

Speech follows the slot on screen, `storeFocusedSlot()`
(`website/src/lib/storeFocusedSlot.ts`, the same resolver the focus
announcement in `attention.ts` reads): a crewmate thread mounted on the
Crewmates page, else `chat.activeSlot`. The Crewmates page never moves
`chat.activeSlot`, so without the first source a crewmate's chat could neither
read a reply aloud nor auto-speak one. Below, "the active slot" means this slot.
Opening or leaving a crewmate thread is a focus change like a slot switch
(`attention.ts` resets playback through the same `onActiveSlotChange`).
A crewmate's pane mounts its own `VoicePlaybackNotice` for its slot, without
the Ask the agent hand-off because the pane holds an unsent draft; while it
reports blocked playback, the crewmate's replies reveal their action rows, as
the Sessions chat's do. At `chat_done` with no streaming row, the tail falls
back only to an assistant row of the turn that ended (`replyOfLastTurn` stops
at the turn's opener), so a turn that failed before any reply text reads
nothing aloud instead of an earlier reply. In a Sessions chat that row must
also be one the transcript draws (`isHiddenReplyAt`), so an invisible-only or
policy-block steering-only row cannot displace the visible reply above it; in a
crewmate thread it must be one the chat draws as speech (`isCrewmateSpeech`),
so a status row it hides, such as a compaction notice, is never read aloud.
A crewmate reply's More menu offers the same Read aloud as a Sessions reply
(`website/src/pages/chat/speakReply.ts`, wired by `ChatPaneTranscript` for a
crewmate pane only).

A view can have one chat's replies read aloud on its own switch, whatever the
Auto-speak setting says: `speakRepliesOf(slot)` (`website/src/lib/autoSpeakSlots.ts`)
registers the chat until the call it returns ends it, counted so a remount keeps it,
and `autoSpeaks` in `hooks/websocket/voicePlayback.ts` speaks a registered slot's
streamed sentences, segment tails and turn tail exactly as auto-speak does, the
after-dictation rule below not applied. A registration made with `clientFallback`
(`speaksRepliesWithFallback`) has a sentence the gateway cannot synthesize
(`voice_unavailable`) spoken by the webview's own engine, as a manual Read aloud is;
such a sentence queues after the client speech before it (`speakOnClient`'s
`queue`) instead of cutting it off, and a pending request only merges with one of the
same fallback. A registration made with `bySentence` (`speaksRepliesBySentence`) never
merges, and `enqueueVoiceSynthesis` cuts what it is handed where each sentence and
code fence ends (`voiceSentences`: never at a line break, a clause or a `?` inside a
word, so a table or a link stays whole; a numbered item begins one, and the stop after its number,
of up to three digits at the line's start, ends none, here or in any other view), so several sentences from one stream flush or one tail still go
one per request: each sentence is its own request, so what plays (`noteAudible`) is the sentence
that plays, for a view that compares it with what its microphone hears. The desktop agent panel registers its chat
while its Speak replies is on (computer-use.md, desktop agent "Config").

With `voice_reply.auto_speak_after_dictation` on (Settings > Voice, "Auto-speak
only replies to dictated messages", under Auto-speak), auto-speak reads a reply
aloud only when the turn it ends holds a message this tab sent from dictation:
the turn's opener or a steer into it. Each composer send that consumed dictated
provenance (`dictationProvenance.ts`, the record `stt.dictation_note` reads)
notes its `meta.sendId` in memory (`noteDictatedSend`), and `turnWasDictated()`
walks the slot's rows back to the opener looking for one among each user row's
send ids (`rowSendIds`, so a merged queue row counts every send). A steer of any
role stays inside the turn, and a crewmate send counts like any other send. A
send still waiting in the queue counts toward the turn it later opens; once its
row is written behind the running turn (`queuedEntryId`), it also decides the
rest of that running reply, because the live tab sees no turn end between the
two. Replies to typed messages, option clicks and app launches, and turns this
tab did not send (a schedule, a sub-agent result, an auto-nudge, another tab)
stay silent; after a reload the record is gone, so those replies stay silent
too. Read aloud, mute and the focused-slot rule are unchanged.

The socket's chat-stream buffer (`website/src/hooks/websocket/streamBuffers.ts`)
batches `chat_chunk` text and, after it updates the Redux streaming message,
hands the active slot to the playback owner
(`website/src/hooks/websocket/voicePlayback.ts`), which scans it for completed
sentence boundaries. It submits only text beyond `voiceProgressRef.spokenLen`
through `enqueueVoiceSynthesis()`. The progress record is keyed by slot and message
identity: this prevents an old segment or a background slot from replaying text
or resetting the active response.

`voiceBoundary()` recognizes Chinese sentence punctuation without requiring a
following space, Latin sentence endings, newlines, and clause boundaries in
long text. It avoids splitting inside code fences or inline code and does not
split the decimal point in a number. For a chat registered `bySentence` the live
flush asks it for sentence ends only (`voiceBoundary(text, consumed, true)`): a
stop, `!` or `?` before a space the text already holds, a CJK stop, a closed fence,
or the first line after a table's rows; never a line break, a clause, a stop inside
a table row or the end of text still arriving, so a link, a table and a sentence
split across two flushes still go as one request. `flushVoiceTail()` submits every nonempty
remaining tail at `chat_segment` and `chat_done`, including a short reply. It
marks the whole message consumed so a later completion event cannot retry it.

`enqueueVoiceSynthesis()` appends each request to `synthChainRef`. The first
eligible text starts immediately; while a request is synthesizing, subsequent
completed sentences merge into the next pending request up to a bounded text
size, except for a chat registered `bySentence` (above). This reduces model launches while retaining source order. An interruption
invalidates the chain's epoch, so an old promise cannot start its queued text
after a newer response starts.

Each `voice_chunk` carries `sentence`, the text that chunk voices with its markup
taken out: Polly's split sentence, an edition provider's own, and on the default
`system` engine's single-WAV path the request's `strip_markdown` form (`speakable`),
never the source text. The client records `sentence` as what plays (falling back to
the request's text when it is empty), so an echo check compares the microphone's
words with what was said aloud, a fenced snippet's "code block" included. Its `words`
are the same text with each whole number that stands alone in English words
(`spoken_match.in_words`: "1, Pull weeds." is "one, Pull weeds."; text with Chinese or
Japanese in it stays as it is). The client keeps them beside the sentence (`noteWords`) for
the part of that check that goes by letters (computer-use.md, "areMisheard").

For Polly, `api_voice_synthesize()` iterates
`voice_reply.streaming_voice_reply()`, broadcasts each `voice_chunk`, then
uses `stitch_mp3s()` to broadcast `voice_complete`. `stitch_mp3s()` hands
ffmpeg's concat demuxer a list file, so the command line stays one length for
any chunk count (Windows refuses one over 32,767 characters). When the stitch
fails (no ffmpeg, a non-zero exit, a timeout), every chunk has still been sent, so
`voice_complete` is broadcast without `audio` or `audioMime`, a WARNING is
logged, and the HTTP response is unchanged.
When a voice child (the stitch's ffmpeg, a built-in engine, the system voice
probe, the Polly `aws` call for synthesis or the voice list) is cancelled or
passes its timeout (30 s for the stitch and Polly synthesis, 15 s for the
voice list), it goes to `platform_compat.kill_and_reap()`: the child is killed
and waited for, up to `REAP_TIMEOUT_SECS` (10 s), in a shielded task, so a
repeat cancel cannot cut the wait short. On Windows the kill takes the child's
whole tree, so the CLI an `aws.cmd` launcher runs ends with it. Only then are
its temp files removed: Windows refuses to remove
a file the child still holds, which would leave the stitch's list file, its
output and the chunks in the temp folder. The cancel is raised afterwards; a
cancel that lands on the reap after a timeout is raised too, instead of the
timeout's result.
The built-in engine broadcasts its completed WAV. Only the explicit Polly
provider reaches the Polly branch; a future provider cannot silently reach a
paid AWS service. Both event types echo the synthesis `request_id`, and carry
`audioMime` with their audio. A `voice_complete` with audio also updates the Redux
`voiceAudio` field; `UseWebSocketCoverage.voice.test.tsx` covers that state update.

`VoicePcmPlayer` decodes WAV chunks in order and schedules their sources on one
`AudioContext` clock. Consecutive ready chunks abut on that clock instead of
paying a separate media-element load for each short chunk. If synthesis falls
behind playback, the next chunk starts at the current clock with a small
scheduling margin. MP3 and browsers without Web Audio use a sequential media
element queue. Polly therefore retains media-element clip-boundary gaps; the
continuous PCM clock applies to local WAV playback. Polly also shares the
newline/CJK sentence splitter, which splits at newlines and CJK punctuation as
well as Latin punctuation, so multiline or CJK replies produce more, smaller
requests. Text content and AWS
consent remain unchanged; this is not a claim of lower Polly cost or latency.
A playback generation prevents a decode that finishes after stop
from scheduling obsolete audio.

The API announces `voice-synthesis-start` synchronously. On a manual Read aloud
click this lets the hook unlock its audio context inside the user's gesture,
before the HTTP request or the first WebSocket audio frame. Sending a message
also unlocks the context when auto-speak is enabled. A suspended context's resume
wait is bounded; a playback failure cancels the affected speech stream and its
queued chunks in both the PCM and media-element paths. `VoicePlaybackNotice` displays the error,
including a distinct autoplay-blocked remedy: the browser blocked automatic
playback, and the user can start playback manually through More actions and
Read aloud, named with their current localized labels. This distinguishes the
browser's playback restriction from the manual action used to unlock audio.
Every nonblank completed reply offers
Read aloud in More actions, retaining its localized message context as an
accessible description while its visible label remains its accessible name.
While the blocked-playback notice is present, completed replies in the active
conversation reveal their existing action rows without requiring hover. This
includes an older reply that the user manually selected. Dismissal, synthesis
restart, slot changes and unmount clear the reveal state.
Where speech creates a new menu, Copy text moves into that
menu so the footer gains neither another action control nor another row.
Clipboard success stays visible in the open menu. A refused text copy closes
the menu and leaves an `ErrorNotice` with a manual text-copy remedy until
dismissal or a successful retry. Copy-link keeps its separate short failure label.
The notice avoids navigating away from an embedded composer's unsaved draft.
Other playback
failures name text-to-speech settings and group the existing guarded Settings
link with the error inside one visible container. That link uses
`highlight=voice.provider-2` to target the text-to-speech provider row's explicit
`settingId`, independent of the equally named dictation provider or their display
order. The primitive and generated registry carry the same UI identity. TTS is
persisted in a raw `voice_reply` JSON section outside the typed config schema, so
this row does not claim a schema-backed `configKey` or a `SettingRef` mapping.
If the settings query is still loading, the highlight waits for the exact
`data-setting-id` control to mount; it never substitutes a same-label row.
Navigation or unmount cancels that pending lookup. Actual schema-key links retain
their existing `key:` path and legacy unidentified label fallback, excluding
rows that carry a different config key or an explicit UI identity.
The local composition uses
the existing inline `ErrorNotice` variant; the shared component API is unchanged.
The notice retains a structured machine code for the
diagnostic handoff. It accepts events only while bound to
a conversation slot and only for that slot. An unbound slot (`null` or
`undefined`) renders no failure, ignores playback events, and clears any prior
conversation's failure before the slot is bound again. HTTP-only synthesis
failures use the same request-identity checks as WebSocket failures so they
cannot report against an already interrupted request.
`reportVoiceFailure()` records the localized error and code in the existing
error journal at the WebSocket playback owner before dispatching the UI event.
Thus failures are recorded even when ChatPage is unmounted. The notice consumes
the same report without creating a duplicate; it owns only page-local recovery.

## Admission

The dashboard admits at most two syntheses (`chat_voice._MAX_ACTIVE_SYNTHESES`).
Each browser already serializes its sentence requests; further requests receive
HTTP 429 with `voice_busy`, which is retryable after the outstanding work
finishes. Cancelled work keeps its slot until the request task has unwound.
`test/test_voice_streaming.py` covers request identity, cancellation before and
during synthesis, and malformed requests.

## Speaking speed

The playback bar's speed control (`components/VoiceSpeedControl.tsx`) lives in
the bar's second row, beside Read again (see "Playback bar, Pause and Resume").
It is a labelled radio group ("Speed") of the presets in
`lib/voiceSpeed.ts` (80%, 100%, 120%, 150%). Choosing one saves it with
`PUT /api/voice/config` as the `rate` percentage, the same `voice_reply.rate`
that Settings → Voice → Speed edits. The presets are a subset of the rates that
dropdown lists (`VOICE_RATE_OPTIONS`, shared by both), so Settings always shows
the rate chosen on the bar. Each option shows its rate as a locale-formatted
percentage, and the checked one is the saved rate; a rate set in Settings that is
not a preset leaves none checked. Tab reaches the checked option, the arrow keys,
Home and End move focus between options without saving, and Space or Enter
chooses, so passing over an option never writes it. The control shares the
`['voiceConfig']` query with the Settings page, so the two always agree and the
choice survives reloads. The options are disabled until the saved rate has
loaded. While a save is pending they stay focusable but carry `aria-disabled`
and `aria-busy` and ignore every choice, so the option just chosen keeps focus
and optimistic updates cannot overlap. Choosing the checked option saves
nothing. When Polly's neural engine is selected, the options are disabled and
a short line explains that speed is unavailable; Polly rejects the prosody tag
that applies a rate for its other engines. Load failures use a compact
`ErrorNotice` row under the group and offer Retry. A save failure restores the
previous rate and appears once in the composer dock, where it survives the
playback bar unmounting until it is dismissed or another save starts. Every
settlement invalidates and refetches `['voiceConfig']`, then broadcasts
the rate the gateway actually stored. The choice also broadcasts
`voice-config-changed` with only
`{ rate }`; the playback owner records it for the client-speech fallback and
ignores any such event that carries no `autoSpeak`, so a speed change never
stops the reading. Read again replays through the same synthesis path, so the
replayed sentences use the rate saved at that moment.

An open tab holds auto-speak, its after-dictation switch and the speech rate
from its last read (socket open, or the `voice-config-changed` event of its own
Settings). When the config watcher adopts a `voice_reply` change from any other
writer (the CLI, a hand edit, another tab), the gateway pushes a `refresh`
frame of kind `voice` after the live state is in force. Every tab re-reads
`voiceConfig` (the playback owner and the `['voiceConfig']` query behind
Settings > Voice), and one whose auto-speak went from on to off stops a reply
it is reading, as turning the switch off in that tab does. A change that leaves
auto-speak off, such as a speed change, never stops a Read aloud. A read that a
newer read or a local change has passed is dropped. A change the watcher defers (an
unparseable config.json) sends no frame.

The gateway applies the rate when it synthesizes, so pitch stays natural for
every provider that accepts a speaking rate, and reads the saved value on each
request. Polly's neural engine is the exception: it cannot accept the prosody
tag, so the bar disables the speed options instead of claiming a change that
would not happen. On every other path the new speed applies to sentences
synthesized after the choice. Audio already synthesized or
queued keeps its old speed, and a reply the built-in engine renders as one
file (a manual Read aloud) keeps it until the next reply. The Web Speech
fallback sets `utterance.rate` once when it starts, so it also applies from the
next reply. Because a choice can therefore change nothing audible right away,
a saved choice shows a one-line polite status under the group: "Applies to what
is read next. Press Read again to hear the whole reply at this speed." Read
again resynthesizes or respeaks the reply from its first sentence on every path,
so it plays at the new rate. The note is empty until the first saved choice,
clears while the next choice saves, stays empty after a failed save, and goes
away with the bar. Its live region is always mounted but takes no space while
empty, so the group never moves when it appears.

## Interruption

`ChatPage` dispatches `voice-stop` when it sends a message and before a manual
Read aloud request. This replaces a prior synthesis even during model loading,
before any audio has started. `useVoiceInput` also dispatches it when an actual
batch or streaming recording starts, before microphone acquisition, so the
recognizer does not capture ongoing synthesized speech. That covers every
surface built on the hook: the chat composer and the document comment boxes'
`CommentVoiceButton` (selection comment, image-box comment and thread reply;
`stt-streaming.md` § "Comment-box dictation"), so pressing a comment box's mic
stops a reply being read aloud. A start passed `duplex` skips that dispatch: the
desktop agent's hands-free session keeps the microphone open while a reply plays,
and stops the reply itself when the person talks over it (barge-in, through the
same `voice-stop`; computer-use.md, "The hands-free voice session"). Hover
prewarming does not interrupt playback. Clicking Read aloud while audio plays stops it, on
whichever reply it is clicked, so while `voicePlaying` is set the More menu
item reads "Stop reading" with a stop glyph (`SpeakMenuItem`). While audio
is still being prepared a click starts that reply instead, so the item keeps
reading "Read aloud" until playback begins. The item reads the store only
under a react-redux Provider, because the app SDK's `ChatEmbed` renders
`AssistantMessage` with no store.
The playback owner (`website/src/hooks/websocket/voicePlayback.ts`) maps the
event to `stopVoice()`, which stops scheduled PCM sources,
pauses an active media element, revokes queued blob URLs, invalidates pending
decodes and synthesis requests, and sets `voiceMutedRef`.

The playback owner also notes the text of each line it reads aloud
(`lib/spokenLines.ts` `noteSpoken`: every request `enqueueVoiceSynthesis` sends, and
on `voice_start` a request made elsewhere) as a line of the current reply, in the
renderer's memory only. A reply's first sentence is asked for only once the person is not in the
middle of a phrase of an open hands-free session, and its first audio plays only then too (`personPauses`, 8 s at most; computer-use.md,
"The hands-free voice session"). The desktop agent's self-echo guard reads only what
played (`noteAudible`, which every playback path notes, read through `linesSince`):
an utterance whose words are mostly lines that played is the reply's own sound, and a
line still queued is not.

A line is kept with the time the loudspeaker plays it, since the microphone hears it
then, and a wireless one can play it more than half a second after the player.
Until then it is like a line still queued: words said over the reply are not compared
with it.
`VoicePcmPlayer.latency` is that delay, the `outputLatency` and `baseLatency` of its
audio context. It counts for the media element and the webview's own speech too, which
sound in the same device. Those two can have waited for the loudspeaker when they say
that a line ended, as Chromium's element does, so it ends then, and a reply with it: the
answer to a question can begin at once. It is surely over (`ReadLine.over`) only after the
delay. A browser that does not know the delay says 0 or has no such property (Safari
before 18.4): the times are then the player's, and `over` is null.

Beside the lines, `spokenLines.ts` keeps the reply ledger: whether the current
reply was heard to its end, per reply rather than per stretch of audio, because a
reply plays as several stretches with gaps between them. `noteSpoken` adds a line to
the current reply, or starts a new one once the current one is complete; a cut one
goes on taking lines, so it stays cut to its end. `noteReplyStart` starts a new reply
where one does: a new turn (`resetForNewTurn`), a replay (`restartVoice`) and a
message read aloud by hand.
`noteReplyComplete` marks it complete when the turn's tail has gone to synthesis
(`chat_done`) or a whole message is read aloud (`voice_start` for a request made
elsewhere). `noteVoiceCut` marks it cut: every `silenceVoice` (Stop, a barge-in's
`stopSpeaking`, a new turn) calls it first, before stopping the PCM player reports
the end of playback, and so does a sentence that failed to synthesize when the client
fallback does not read it instead. A sentence the fallback reads is cut only when the
webview stops short of its end or loses a queued sentence before it (`speakOnClient`'s
`onCut`, heard just before its `onPlaying(false)`); one it reads to its end leaves the
reply to play to its end. All of these but a failed sentence also stop the line that plays
(`inLine`), so it was not heard whole.
`noteVoiceIdle` runs whenever nothing is queued, playing on the media element or the
PCM player, being spoken by client speech, or awaiting synthesis or audio
(`replyEndedIfDone`); a reply that is complete and not cut has then played to its
end, once, and `onReplyPlayed` tells its listeners the last of its lines the voice
read aloud (`noteAudible`) and when it ended: when that line stopped playing (the
newest stretch `noteAudible` closed), however much later `chat_done` marks the reply
complete. A reply none of whose lines played tells them nothing, so it opens no
window. The desktop agent's follow-up rule reads that (computer-use.md, "The
hands-free voice session").

While muted, `voice_chunk` frames are discarded and the `chat_segment`/
`chat_done` tail paths do not synthesize more text. A new assistant message
identity alone does not unmute: an interrupted turn stays interrupted across
tool-use segments. A new user, non-passive inject, or subagent turn, an explicit
manual synthesis start, or a slot-focus change establishes a new playback
context. Focus changes stop the departing slot's speech first. Disabling
auto-speak also stops current speech. Every accepted `voice_chunk`,
`voice_complete`, and `voice_error` must match a known `request_id` and the
active slot; clearing the known IDs makes late frames inert even after the
muted flag is reset for another response.

The playback bar's Read again button dispatches `voice-restart`. The playback
owner keeps the synthesis requests of the current playback context in the order
they were spoken (the merged sentence text of an auto-speak request, the whole
reply of a manual Read aloud with its client-fallback flag), and `stopVoice()`
empties that list, so Stop, a new turn, a new manual Read aloud and a slot
change each start a context with nothing to replay. Restart tears down output
and in-flight requests like Stop does, then unmutes, keeps the speech progress
so a reply still streaming under auto-speak continues after the replayed
sentences, and submits the saved requests again, each as its own request, in
order. A request cancelled by the restart keeps its old `request_id`, so its
late frames are inert. With nothing saved (before anything was spoken, after
Stop) the event does nothing.

The backend keys active synthesis by `(slot, request_id)` in an application-owned
registry. `POST /api/voice/cancel` cancels the matching handler, which closes its
provider stream and releases its child. A bounded, expiring cancellation record
also rejects a synthesis POST that arrives after its cancellation. Unknown IDs
cannot cancel another request in the same slot. `register_voice_lifecycle()`
cancels active work during dashboard shutdown, and the registry bounds concurrent
synthesis so simultaneous local requests cannot load unbounded models.

## Playback bar, Pause and Resume

In a Sessions chat, `VoicePlaybackBar` sits above the composer while
`voicePlaying` or `voicePreparing` is set. It shows "Preparing audio…" or
"Reading aloud" in two rows inside one glass pane. The first row holds the
status and two buttons: Pause reading / Resume reading, then Stop reading. The
second row, set off by a hairline and aligned to the end, holds the Speed radio
group (see "Speaking speed") and Read again, with the speed note and load error
under them. A save error sits immediately after the bar in the composer dock so
ending playback cannot hide it. A single-choice group is one control, not a row of actions, so no row
has more than two buttons. Stop dispatches `voice-stop`, Read again
dispatches `voice-restart` (see above). Pause dispatches `voice-pause`; the store flag
`voicePaused` then turns the same button into Resume reading, which dispatches
`voice-resume`, and the status text reads "Paused". The toggle is one element,
so keyboard focus stays on it. The bar is a container: while it is narrower than
680 px (a phone, or a narrow dock), the Pause / Resume and Stop labels hide
visually and remain the buttons' accessible names, so the status text always has
room, in every locale. Read again keeps its label; where the second row is too
narrow for it beside the Speed group, it wraps onto its own line under the group.

`voicePaused` is the single source of truth. The playback owner sets it first
and then holds every engine at its current position, so Resume continues from
there instead of from sentence 1:

- The PCM player suspends its `AudioContext`. Audio that arrives while paused is
  decoded and scheduled on the frozen clock, skips the autoplay-resume wait, and
  plays when Resume resumes the context.
- The media-element path pauses the active element. A queued chunk is not
  started while paused (`playNextVoiceChunk` returns early), and Resume plays the
  active element again or starts the next queued chunk. Each `play()` captures
  a play-attempt token. Pause, a newer play, and teardown invalidate that token,
  so an older rejected promise cannot report a failure or stop resumed playback.
  A rejection from the current attempt still reports the playback error.
- Client fallback speech pauses and resumes the Web Speech engine, and speech
  that starts while paused starts held. Stopping cancels the engine and releases
  a paused queue so the next utterance is heard.

Pause is ignored unless a reading is playing or preparing. Pausing during a gap
between sentences keeps the bar and the button visible. The reducers for
`setVoicePlaying` and `setVoicePreparing` clear `voicePaused` once both flags are
false, so Stop, a new turn, a failed request and the end of playback all leave
nothing held. Escape and the reply menu's Read aloud item keep meaning Stop.

Read again while paused ends the pause and speaks from the first sentence.
Restart's teardown (`silenceVoice`) stops the PCM sources, the media element and
the Web Speech queue, and its final `setVoicePlaying(false)` clears
`voicePaused`; the replayed requests then start on a running `AudioContext`
(`VoicePcmPlayer.unlock()` resumes a suspended one now that the flag is clear).

## Configuration and API

Configuration is stored under `voice_reply` in the Crew configuration file.
`slack.handler.load_voice_reply_config()` (defined in `slack/handler_runtime/voice.py`)
loads the live `_VoiceConfig`, which stays module state of `slack/handler.py`, at
boot, and the live config watcher re-applies it on every change under `voice_reply`
in config.json (`apply_voice_reply_change`, with config.local.json merged over it).
The watcher fingerprints both files, but for a section config.json has, the live
view keeps config.json's own value (`base_shadow`), so an edit to
config.local.json alone applies at restart; when config.json has no
`voice_reply` section, the overlay's section is carried as an unknown section
(`_extra_sections`) and its edit applies live (see [config](config.md)). A
`PUT /api/voice/config` validates the whole patch first, then persists it as a
locked delta read-modify-write (`run_config_write` → `update_config_locked`)
that sets only the named keys inside `voice_reply`, so voice settings owned by
other channels and every other section are kept. Only after the write lands is
the patch applied to the live `_vc`, so a failed write never leaves the gateway
running a value the file does not hold. A failed write answers non-2xx with a
`code`: 500 `config_corrupt` (config.json unreadable), 400
`config_write_refused`, or 500 `config_write_failed`; success is `{"ok": true}`.
A `provider` or `engine` the server does not know (or a non-string one) is left
unsaved while the rest of the patch applies, and the 200 then also carries
`warnings`: one `{field, code, message}` per such field, with code
`voice_provider_unknown` or `voice_engine_unknown`.

| Setting | Meaning |
|---|---|
| `provider` | Resolved by `voice_reply.resolve_configured_provider()` for every reader; invalid values and the removed `piper` fall back to `voice_reply.DEFAULT_PROVIDER`. |
| `enabled` | Enables global Slack voice replies. |
| `auto_speak` | Enables dashboard auto-speak; `api_voice_config()` exposes it as `autoSpeak`. |
| `auto_speak_after_dictation` | Limits dashboard auto-speak to a turn the user dictated (Dashboard auto-speak, above); exposed as `autoSpeakAfterDictation`, off by default. |
| `voice_id`, `engine`, `pitch` | Polly synthesis settings; `voice_id` is also the voice a registered provider receives (Voice choice, above). The dashboard synthesis endpoint accepts per-request overrides on the Polly and registered-provider paths, as body fields `voice` (not `voice_id`), `rate` and `pitch`, and on the Polly path also `engine`. |
| `rate` | Speech rate as a percentage. Shared by Polly and the built-in engine, which converts it to words per minute or to SAPI's `-10..10`. |
| `system_voice` | The built-in engine's own voice selector; empty means the OS default voice. A Chinese, Japanese or Korean text names one that speaks it (above). |
| `language_code` | BCP-47 tag for spoken replies (`en-US`, `zh-CN`), checked by `voice_reply.validated_language_code()`; empty means each provider's own default language. Handed to edition providers as `voice_config["language_code"]`; Polly and the built-in engine ignore it: Polly speaks the language of the selected voice, the built-in engine too, but for a Chinese, Japanese or Korean text (above). A malformed stored value reads as empty; the PUT refuses one with 400 `voice_language_invalid`. The GET also serves `language_codes`, the picker's choices: `""`, `speech_languages.COMMON_LANGUAGE_CODES` (the list the STT picker offers), then a stored code outside it. |
| `aws_profile`, `region` | Passed to the AWS CLI by the Polly provider. |

`dashboard.routes.sessions.register()` registers:

* `GET` and `PUT /api/voice/config`
* `POST /api/voice/synthesize`
* `POST /api/voice/cancel`
* `GET /api/voice/voices`
* `GET /api/voice/system-voices`

Synthesis accepts `text`, `slot`, and an optional `request_id`; older clients
receive a generated identity. `voice_chunk`, `voice_complete`, `voice_error`,
and synthesis HTTP results echo that ID. Cancellation requires `slot` and
`request_id`. The synthesis endpoint validates body types, text size, and ID
size before provider work. Provider failures produce `voice_error` and a non-2xx
response with a stable `code`; empty audio is a failure, not successful silence.
Text with nothing left to say after `strip_markdown()` (a lone `[OPTIONS: …]`
line, an emoji) reaches no provider: it gets one `voice_complete` with
`chunks: 0` and no audio, and a 200, so the auto-speak tail of a reply that
ends in follow-up buttons settles instead of reporting a failure.

For a registered provider `api_voice_voices()` answers its own list (Voice choice,
above), read afresh each time. For Polly it caches a successful catalogue in process, sorts it by
language code and name, and does not cache the empty result produced when the
AWS CLI is unavailable. For Polly it checks that Polly is the active provider and that
`aws_consent.refuse_and_log()` grants consent before it invokes
`aws polly describe-voices`. Those gates keep a direct API request from
silently using ambient AWS credentials for a provider the operator did not
select or authorize. Both gates run before the cache too, so a cached catalogue
is served only while Polly is the confirmed provider, and the cache is keyed by
the `(aws_profile, region)` it was read with: after either changes, the next
request reads the catalogue again. The handler reads that pair once, so the
consent check, the cache key and the `describe-voices` command always name the
same account and region even when a config PUT lands mid-request.

## Provider safety

`voice_reply.synthesize_speech()` redacts credentials, inside URLs too, before
provider selection. `text_to_ssml()` and `strip_markdown()` then produce
speakable text. `strip_markdown()` replaces fenced code, diff blocks, widgets,
tables, path-like inline code, and links with spoken placeholders or labels and
removes option markers, emoji, formatting markers, and diff hunk headers. The stop after a
list item's number becomes a comma: a voice reads `1.` as a sentence of its own, and the pause after
it ends a phrase for a microphone in the room, which then has the number alone. The
thresholds and pattern details remain in `voice_reply.strip_markdown()`. It redacts before
identifier underscores and runs of spaces become one space, and the finished text once more.
`text_to_ssml()` speaks at most `MAX_CHARS` (2,900) characters, cut after a
sentence end or a line, so a list whose items have no stop keeps every item that fits (with
neither in the second half of those characters, cut at the limit itself), and never returns
more than `POLLY_MAX_REQUEST_CHARS` (6,000), the
most Polly accepts in one request, tags included. A reply of short lines can pass
that once each line break becomes a break tag; it is then cut at the latest
earlier such end whose SSML fits.

`_synthesize_polly()` calls `aws_consent.refuse_and_log()` before resolving or
spawning the AWS CLI. It returns no audio when consent is absent, which lets its
callers retain their text response rather than spending through an unattended
path.

The dashboard's sentence stream, `streaming_voice_reply()`, is the one caller with
a person waiting, so it passes `raise_refusal=True`. When the gate refuses and
`aws_consent.is_granted()` reports no consent for this profile and region, the
first sentence raises `VoiceSynthesisError("voice_consent_required")` with fixed
text that names neither the account, the profile nor the region; the gate's log
line and audit entry keep the full reason. The synthesis endpoint answers 502 with
that code and broadcasts it on `voice_error`; `voiceFailureMessage()` maps it to a
localized notice that names the confirmation step, above the existing
Text-to-speech settings link. A refusal while the consent stands (the account could
not be re-checked, or the consent changed during the check) returns no audio for
that sentence, and the next sentence is checked again.


On the same `raise_refusal=True` path, the one Polly failure a user can fix —
the chosen voice or engine is not offered in the request's region, which AWS
rejects identically for every sentence — is matched from the CLI stderr
(`_classify_polly_failure`) and raises
`VoiceSynthesisError("voice_polly_rejected")`, whose notice names the
voice/engine/region fix. It is the only AWS failure turned into a raise, because
it is the only one whose fix is the one action the notice names and the only one
that repeats for every sentence. Every other nonzero exit — a sentence-scoped
SSML or parameter error, a credential or access error, a transport blip — keeps
the old `None`/skip-per-sentence behaviour, so the dashboard shows its generic
notice, which is the honest answer when the remedy is not "change the voice,
engine or region". A general AWS-error taxonomy is a separate change, not this
fix. The raise stops at the first sentence rather than being retried once per
sentence; the AWS message can echo the SSML, so the code's text is fixed and the
message stays in the log. The unattended callers keep the `None`/text-fallback
contract on every failure. `voiceFailureMessage()` maps the code to its own
localized notice. The client's own speech engine does not depend on the AWS
region, so `voice_polly_rejected` is a client-fallback code alongside
`voice_unavailable` (`_CLIENT_FALLBACK_CODES` in `chat_voice.py`): its error
payloads, the frame and the HTTP body, carry `speakable` and its `words`, as a `voice_chunk` does, and a manual Read
aloud that allowed the fallback
speaks the reply on the client instead of showing the notice.

A stream that ends with no audio is probed the way the built-in engine's
single-file path is: `voice_unavailable` only when `resolve_polly_cli()` finds no
AWS CLI, and otherwise `voice_synthesis_failed`. An access or credential error
that skipped every sentence therefore reaches the generic notice instead of being
masked by browser speech.

Every Polly `aws` child gets its environment through `sandbox.without_python_env`:
the catalogue's `describe-voices`, the consent gate's probes and synthesis.
aws-cli v1 is a Python program, so this keeps the gateway's `PYTHONPATH` /
`PYTHONHOME` from making it import the gateway's packages, with or without a
sandbox backend. Nothing else is dropped by it. The consent probes get it at
`cloud.aws.run_aws`. Synthesis and the consent probes also drop the gateway-owned
credentials the standard launcher keeps (`sandbox.scrub_agent_denied_env`);
`describe-voices` does not.

`_synthesize_polly()` runs its command through
`wrap_argv_async(..., _prepare=wrap_argv)`. `_synthesize_system()` instead delegates
to `_run_tts_subprocess()`, which uses `sandboxed_spawn_argv_async()` and the
credential-scrubbed child environment. Those chokepoints catch
`SandboxUnavailableError` separately from provider failures, log the sandbox
error kind and its own message, then **re-raise**. The distinction is load-bearing
because only the sandbox layer can distinguish a missing backend from transient
pressure or an existing outer sandbox, and therefore provides the applicable
remedy.

Re-raising rather than returning `None` is what lets that remedy reach a person.
A refusal collapsed into the generic "no audio" result is indistinguishable from
a broken engine, a rejected voice name or a muted device, so the one fact that
resolves it would live only in the gateway log. `synthesize_speech()` therefore
propagates the error rather than swallowing it, and each caller decides what its
surface can show:

- The dashboard synthesis endpoint relays `str(exc)` to the client and over
  `voice_error`, prefixed but never rewritten — the endpoint must not compose a
  remedy of its own, because only `exc.kind` distinguishes the three cases and
  advising `sandbox_allow_unsandboxed_exec` is actively wrong for two of them.
  The 502 body also carries `code` = `sandbox_<exc.kind>`, derived mechanically
  from the closed kind set so no mapping table can drift: relayed prose is
  untranslatable on its own, and the kind is what decides which remedy it states.
  Neither the 502 nor the `voice_error` broadcast carries the remedy to a person.
  The dashboard does handle `voice_error`, but it keys a generic failure off
  `code` and never renders `error`, and both auto-speak call sites discard the
  rejected request — so the handler also raises one notification-centre
  note carrying the remedy. That handler also drops any event without a
  `request_id`, so the broadcast carries the request identity rather than the slot
  alone; without it the event is discarded before reaching that surface.
  That note is throttled per sandbox KIND, never per
  request: the refusal is a host-level property with an identical remedy for every
  slot, and a key carrying caller-chosen data would grow for the process lifetime
  on a host that refuses every sentence. Three kinds means three entries, bounded
  by construction rather than by a size cap. The note is persisted and its `meta`
  is stored verbatim — the payload validator checks title, body, actions, url and
  ttl, never `meta` values — so what keeps caller junk out of it is the endpoint's
  own request validation, which refuses a non-string `slot` with a 400 before any
  synthesis runs. No downstream normalization is needed, and adding one would be
  unreachable.
  Both branches that reach this helper report through it, so they cannot drift.
  Those are the default `system` engine's single-WAV path and Polly's
  sentence-chunked one; Polly needs its own clause because without it the refusal
  would fall to the generic handler — a 500 with no note — and stay invisible on a
  Polly host, which is the defect itself rather than a cosmetic difference.
- `synthesize_and_deliver()` has no channel for prose, so it still reports "no
  audio" and catches the refusal explicitly so it cannot escape as an unhandled
  error on a voice reply. Every caller drops that signal — Slack's
  `_safe_voice_reply` discards the returned bool, and Telegram and WhatsApp only
  log it — so a refusal is silent on those surfaces; the gap is in those callers,
  not in this function.

## Slack voice replies

`slack.handler` accepts `!voice` thread commands (`_bang_voice`,
`slack/handler_runtime/commands.py`) for enabling and disabling a
thread, turning global replies on or off, and choosing a voice, engine, speed, or
pitch. `!voice global on` and `!voice global off` set `voice_reply.enabled` in
config.json (a bare `!voice global` toggles it; any other word gets a usage reply
and writes nothing) under the config write lock first and change the live flag only
after the write lands; a failed read or write of the file replies with a fixed line
that points to the gateway log, a refused value with its own text; when
config.local.json sets that key, the overlay's value stays live and the reply says
so. `!voice off` clears the thread's own setting and does not silence a thread while
`voice_reply.enabled` is `true`.
Both Slack turn paths call `_reply_by_voice()` (`slack/handler_runtime/voice.py`)
once the answer is out: the default transport path
(`transport_dispatch.handle_message_transport()`, `messaging.use_transport`) and
the native `handle_message()` (review-mode channels and
`messaging.use_transport=false`). It starts `_safe_voice_reply()` as a background
task when a thread or global setting enables replies, or when voice-input reply
settings allow a transcribed voice message to receive audio. The transport path
speaks `SlackRenderer.delivered_text`, the answer as Slack showed it (OPTIONS,
control tags and thinking removed, redacted), into the conversation the answer
was posted to, and skips an unfinished or cancelled turn; a failure there is
logged and never re-records the turn. `_route_message` hands the voice-memo
signal (`had_voice_input`) to whichever path it picks, and the busy-session
queues carry it to `_dispatch_queued`, so a queued voice memo is answered in kind
too. `_safe_voice_reply()` calls the provider-aware `voice_reply.voice_reply()`
path, so Slack replies follow the selected provider rather than assuming Polly.
