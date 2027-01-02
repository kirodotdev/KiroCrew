# Streaming speech-to-text

## Overview

Live speech-to-text for the dashboard composer. The browser streams 16 kHz mono Int16 PCM over a WebSocket and the server relays partial hypotheses, one or more final transcripts, and (when enabled) an auto-submit signal.

All selectable recognisers implement streaming (`stt_stream._STREAMING_PROVIDERS`): `local` processes audio in this process, `apple` processes it on-device, `transcribe` sends it to AWS Transcribe Streaming, and `codex` adapts Codex's experimental voice transport. The selectable value `off` is not a recogniser: it runs nothing.

| `stt.provider` | Where recognition runs | Cost | Precondition |
|---|---|---|---|
| `local` (default) | this process, whisper.cpp held loaded by [`kiro_crew.stt`](../../../src/kiro_crew/stt/__init__.py) | free | desktop builds include the runtime; select a model and click **Download now** |
| `apple` | the OS, on-device SpeechAnalyzer | free | macOS 26 or later, and a Swift toolchain to build the helper |
| `transcribe` | AWS Transcribe Streaming | billed per audio-second | the `voice` extra, and a recorded AWS consent |
| `codex` | OpenAI through Codex's ChatGPT-authenticated WebRTC transport | account-dependent usage and limits | Codex adapter (`@agentclientprotocol/codex-acp`, or `CODEX_PATH`) with voice access, ChatGPT login, and the `voice-codex` extra (`aiortc`) |
| `off` | nowhere | free | none. Every speech path answers `stt_disabled`, exactly as `stt.enabled = false` does; the live socket returns a `stt_streaming_disabled` error frame because `off` is not in `_STREAMING_PROVIDERS`. Also the value an unknown stored provider degrades to ([Legacy provider values](#legacy-provider-values)) |

The batch path at `POST /api/stt/transcribe` (`transcribe.transcribe_audio`)
serves whole files instead: a Slack voice memo, a channel voice note, an upload.
Both paths read one provider setting and apply the same redaction, and on `local`
both go through the same resident model, so a voice memo decodes on the weights a
dictation just warmed. `stt.hallucinations.filter_hallucinations` also runs on both
of `local`'s outputs (whisper emits caption boilerplate on near-silence, and an
emptied transcript is reported as nothing heard rather than written into an agent's
notes). It is the recogniser's own artefact, so it is not applied to `apple` or
`transcribe`.

aiohttp does not cancel a handler when its client leaves, so the batch endpoint
checks its uploader every `_CLIENT_GONE_POLL_SECS` while the decode runs and
cancels the decode when the connection is closing. The engine answers that
cancellation by aborting the native decode before the endpoint deletes the clip.

The batch endpoint's response contract: a decode that heard nothing
(`transcribe_audio` returns `""`) is `200 {"text": ""}`; a failed decode
(`transcribe_audio` returns `None`) or an unexpected error is `500` with
`code: "stt_transcription_failed"` (`handlers/core_stt_access.py:_CODE_STT_FAILED`). The
Meetings app's audio import, which calls `transcribe_audio` from its own repository,
folds both into one failure: any falsy transcript, including `""` and a segmented over-cap
import where a segment failed or was silent, is a `502` with
`code: "transcription_failed"`.

Compressed files are decoded by a minimal audio-only FFmpeg executable
(`scripts/build-ffmpeg.sh`, published once per bump by
`.github/workflows/build-ffmpeg-decoder.yml` as the release
`stt.decoder.DECODER_RELEASE`). The desktop build installs it into
`site-packages/kirocrew_ffmpeg/bin` through `python -m kiro_crew.stt.decoder
--install-into`, so the build and the runtime use one pin table. It is part of
the desktop voice runtime, not a desktop system prerequisite. The release gate resolves that exact packaged resource and
executes `ffmpeg -version`; a supported artifact cannot publish with only
dependency metadata or an ambient PATH copy satisfying the check. Source
environments do not read their own site-packages, because a project venv is
agent-writable executable storage; they resolve a system FFmpeg from the fixed
platform paths, and failing that the digest-verified decoder store below.

**macOS Intel ships no decoder, on purpose.** `macos-x86_64` has no pin in
`stt.decoder.ARTIFACTS`, the Intel half of the universal app installs no
decoder (`install_desktop_decoder` in `packaging/build-desktop.sh`),
and the store reports that platform `unsupported`. Every branch that means "a
desktop release owns its decoder" asks `stt.decoder.bundle_carries_decoder()` —
a bundled interpreter that is not the decoderless backend
(`DECODERLESS_BUNDLE_PLATFORM`) — rather than `is_bundled_interpreter()` alone:
the transcode resolver, `ffmpeg_source`, the doctor's remedy, the settings page's
prerequisite commands and `auto_fetch`. The exception is named, not looked up in
the pins: on Windows `platform.machine()` reports the physical CPU, so the x64
release on an ARM64 PC would key to an unpinned platform and skip the decoder it
carries. So an
Intel desktop release resolves exactly like a source install (fixed system paths,
e.g. Homebrew's), is told to install FFmpeg rather than to reinstall, and the
fail-closed rule below still holds on every platform whose release does ship one.

**The store is a third location, not a third rule.** A source or Toolbox install on
a distribution that packages no FFmpeg (Amazon Linux, RHEL without EPEL) has no
system decoder it can reach, so without the store batch voice would stay broken.
`stt.decoder` closes that: it downloads the platform's
pinned executable from `DECODER_RELEASE` as itself (no archive), bounded by the
pinned size and checked against the pinned sha256 — the SAME
`transcribe._PACKAGED_FFMPEG_ARTIFACTS` pin the resolver authenticates — and
renames it atomically into `<data home>/models/ffmpeg/`. Both digest tables are one table, derived in
`stt.decoder`: two copies would fail as a decoder that downloads successfully and
is then refused at exec, with nothing to say which copy was wrong.

Resolution order is bundled site-packages → the trusted system directories → the
store. The store adds no directory to `transcribe._ffmpeg_candidate_dirs`, and that
distinction is the whole point: that list is searched by NAME, so an entry there is
a claim that a path is trustworthy, while the store is reached only as a pinned
FILENAME whose bytes match its pinned digest, re-verified on every open and kept
bound to the descriptor that is spawned. A store file that fails is ignored and
logged. The directory is user-writable and vouches for nothing; it is also inside
the `models/` tree the agent's file and shell gates already write-protect.
Platforms with no pinned artifact (macOS Intel, 32-bit ARM Linux, Windows on ARM, win32) report
`unsupported` and start no download.

That gate reports **two independent verdicts** and the build treats them
differently (`transcribe.PackagedDecoderProbe`). Whether the resolved bytes
**authenticate** is a property of the artifact, holds on every host, and failing
it stops the build. Whether they then **execute** is a property of the build
machine: an image lacking an OS library the executable load-time imports makes
the loader refuse it before its entry point runs, while the identical bytes run
correctly for a user. Windows Server Core is the case that forced the
distinction — it carries no Video for Windows components, so it could not load
the earlier full Windows ffmpeg, which imported `AVICAP32.dll`, and every
CodeBuild Windows image is built on it. The audio-only build imports only core
system DLLs, but the split stays because it is the right rule. So an authenticated payload that will not run **warns and ships**;
only an unauthenticated one fails. Collapsing the two reported a build-host
limitation as a corrupt artifact and withheld a correct release over it.

That executable ships **uncompressed** inside the macOS bundle, and must keep
doing so: the Apple notary service decompresses archive members and scans what is
inside them, so a decoder sealed as a compressed payload is rejected as an
unsigned nested executable and fails the entire macOS release. Shipping it plain
means the app signer rewrites its Mach-O signature, so its released bytes cannot
match the pinned digest. The runtime therefore accepts the macOS decoder
on **either** cryptographic anchor: the pinned digest (a local or
unsigned build, and the pre-signing release gate above) or a valid Developer ID
signature from the release team, evaluated by `codesign` against the exact
private snapshot staged for execution. Neither anchor is a path or a
filesystem-permission claim, and a payload satisfying neither is refused.
`packaging/signing/generate-manifest.py` additionally fails the sign when any
compressed member of the bundle contains a Mach-O, so this class of defect
surfaces at sign time rather than as an opaque notarization `Invalid`.

The batch path's import path is `kiro_crew.transcribe`: availability, the config
read, the two provider-independent guards, `transcribe_audio`'s dispatch, the
duration probe and the over-cap segmentation, plus the decoder's discovery and
reporting surface (`ensure_ffmpeg_in_path`, `_find_ffmpeg`, `ffmpeg_source` and its
codes, `find_brew`). It is a mirror facade
(`kiro_crew._facade_mirror`) over three owners, so every name they define still
reads and patches as `transcribe.<name>`, and they log as `kiro_crew.transcribe`. An
exception class an owner defines (`VocabularyListError`) reports `kiro_crew.transcribe`
as its module, so a traceback names the import path callers use.
New work goes to the owner of its responsibility:

| Owner | Owns |
|---|---|
| `transcribe_ffmpeg` | the decoder's execution path: resolving the executable to run (bundled image, fixed system directories, store), the authenticated private snapshot it runs from, the spawn (with an empty stdin unless the caller names one), the exit description, the reap and the temporary-output cleanup |
| `transcribe_aws` | the `transcribe` provider: its client-library availability, the profile credential resolver, the streaming transcription and the custom-vocabulary listing |
| `transcribe_local` | the on-device providers: the `local` recogniser's WAV read, transcode and language, and the `apple` lane |

The `local` recogniser's WAV read (`transcribe_local._pcm_from_wav`) reads a 16 kHz
int16 file of any channel count in slices of `_WAV_SLICE_BYTES` (8 MiB) of raw int16,
folds a multichannel one to mono, and writes each slice into one float32 buffer of
the result's length, no longer than the bytes from the data's start to the end of
both the file and its RIFF chunk can fill. The frames per slice shrink as the
channel count grows, so beyond the result one slice's
memory stays bounded whatever the channel count. Tests patch that constant down to
kilobytes to cross a slice boundary without holding tens of MiB on an xdist worker.

Legacy provider values and the loader behavior for persisted values are in
[Legacy provider values](#legacy-provider-values).

## Retention

For `codex`, audio goes to OpenAI and the account's retention rules apply. The
connection requests an ephemeral Codex thread, keeps live audio in memory, and
does not copy Codex credentials or use an API-key fallback. Its settings notice
states the hosted-audio boundary and account-dependent usage. Installing Codex
alone does not prove voice entitlement: the local availability probe checks the
binary and optional media dependency; starting dictation checks the actual voice
connection. Codex selects the spoken language automatically, so its settings hide
the language picker rather than offering an ineffective preference.

Neither the gateway nor the user's AWS account keeps dictation audio, and
**Settings -> Voice** says where the audio goes in the one line of the provider
row (`pages/settings/SttRetentionNote.tsx`); the detail is in the user guide
(`src/kiro_crew/docs/configuration.md`, "Where your audio goes").

- **Gateway.** The live socket never writes PCM to disk. The batch endpoint
  streams an upload to a temp file that its `finally` unlinks on every exit path.
  The temp name takes the upload's suffix stripped to ASCII letters and digits,
  or `.webm` when nothing is left (`messaging.attachments.safe_suffix`); on
  Windows a colon there would name an NTFS stream that the unlink misses. A remuxed temp is unlinked the same way (`transcribe_aws._transcribe_aws`).
  A decoder temp the OS refuses to remove (on Windows, a scanner or indexer
  holding it) is left with a warning naming it, and the caller still gets its
  transcript, or None after a real failure (`transcribe_ffmpeg._unlink_if_exists`).
- **Browser.** The only audio copy is the failed batch capture
  `hooks/voiceTranscriptInbox.ts` holds in memory, until the tab unloads. A
  composer offers it for Retry or Save. A comment box offers neither: a failed
  comment capture is discarded once its box shows the error, and one whose box
  closed first stays held, unreachable, until the tab unloads or the next
  recording starts ([Comment-box dictation](#comment-box-dictation)).
- **`transcribe`.** Both paths call `StartStreamTranscription`. Nothing calls
  `StartTranscriptionJob` or writes to S3, so the user's account gets no
  transcription job, audio file or transcript, and the Transcribe console's job
  list stays empty. AWS itself may keep voice inputs to improve its services,
  outside the user's account; an AWS Organizations AI services opt-out policy
  stops that and deletes what was kept for it. The note links that policy's
  documentation.
- **Text.** The transcript becomes composer text and is kept with the message
  like typed input.


## Codex voice adapter and offline testing

`stt/codex.py` implements the existing helper-session contract and
`dashboard/stt_adapted_stream.py` uses `_drive_helper_session`. The existing origin
check, duration/concurrency caps, partial/final redaction, audit pair, semantic
endpointing, and microphone recovery apply. The default stays `local`.
A Codex session's `error` event keeps its own code when that code is in
`stt.codex.SESSION_ERROR_CODES`, the seven `stt_codex_*` codes the dashboard has
text for. `run_codex_session` passes them to `_drive_helper_session` as
`relayed_codes`. A registered provider keeps the shorter
`stt_stream.RELAYED_SESSION_ERROR_CODES` list and
`stt_provider_unavailable` ("A provider that cannot run now").
Recorded clips use the same connection, are limited to 300 seconds, and fail
loudly over that cap. The shared decoder takes an optional shorter bound without
loading the local recognizer. WebRTC input is paced 16 kHz mono PCM16 in 20 ms
frames; its encoder handles the RTP rate conversion. Pending input is bounded to
90 seconds. Stop drains it, allows four seconds of RTP silence, sends
`{"type":"session.close"}` on the data channel, and waits up to fifteen seconds
for `session.closed` with reason `client_request` (Codex 0.163.0), also accepting
the documented Live spelling `close_requested`. Late input ASR is still read
until that confirmation, even when no user `turn.done` arrives. Silence alone
does not establish completion. A failed finalization
emits an error and preserves the partial draft rather than claiming success.

The transport is **experimental**. The verified wire contract is Codex CLI
`0.163.0`. The initialization user-agent must identify a release at least that
new; older, prerelease and unknown builds are refused before opening a thread,
so an old server cannot silently ignore the handoff-control flag.
`codex_rpc.codex_version` reads the version with exact token handling, not a
regex. It takes the first whitespace token, requires the literal
`kiro_crew_dictation/` prefix, and requires exactly three ASCII digit groups.
Anything else is no version. Normal Codex
app-server thread APIs do not constitute a stable
transcription API. The ChatGPT voice route uses WebRTC and realtime `v3` with
`outputModality: "audio"`. Text-only output needs realtime v2, while the observed
ChatGPT route accepts v1 or v3. The adapter discards incoming assistant media;
it never plays it or uses an assistant answer as a transcript.

`stt/codex_rpc.py` owns a dedicated stdio app-server with fixed argv, an empty
temporary cwd, an empty MCP-server override and no shell tool. Codex itself owns
authentication. Dictation does no binary search of its own: it runs the `codex`
the Codex model provider's adapter runs, resolved by
`acp.client_spawn_env.resolve_codex_cli`. That is `CODEX_PATH` when it is set,
made absolute against the gateway's cwd (a `.js`/`.mjs`/`.cjs` script runs with
node; a native file must be executable; an unusable one is reported as
`stt_codex_missing` with the reason, never skipped), else the `@openai/codex/bin/codex.js` script that
`@agentclientprotocol/codex-acp` depends on, found from the adapter entry's real
path the way Node resolves the adapter's import and run with the adapter's node.
An adapter that is found but whose Codex dependency cannot be located from it (a
Volta or asdf launcher shim, a native adapter) reports `stt_codex_cli_unresolved`,
which asks for `CODEX_PATH` instead of an adapter install.
The adapter itself comes from the provider's ladder (`CODEX_ACP_BIN`, a
project-local copy, mise, then `PATH`). A user-writable install is accepted, as it
is for the provider. Like the provider's adapter, the child runs inside Crew's
operating-system sandbox, through `sandbox.sandboxed_spawn_argv_async` with
resource limits and the provider's credential mask
(`tool_gate.adapter_hidden_credential_dirs` for codex). Its
tier is the operator's `agent.sandbox` when that is `cc` or `strict`, and
`standard` otherwise, so it is never looser than the agent's.
`~/.codex` is Codex's own store and is not masked, so Codex's own login keeps working.
Codex refuses to run without real operating-system confinement even when the operator permits unsandboxed execution, which makes it unavailable on Windows.
The decision is the provider's own predicate, `sandbox.credential_mask_applies(mode)`, which `enforce_sandbox_floor` also uses. It is read at the child's tier. Settings reads it to report `stt_codex_sandbox_unavailable`, and `CodexRpc.start` reads it again before the spawn and refuses with the same code. It is False with no backend and inside a Crew sandbox, where the nested passthrough would drop the credential mask.
The environment allowlist excludes API keys and
unrelated cloud credentials, and no sandbox policy or credential mask is widened. Every server-originated
request is rejected. Only the following calls are allowed:

```json
{"id":1,"method":"initialize","params":{"clientInfo":{"name":"kiro_crew_dictation","version":"1"},"capabilities":{"experimentalApi":true}}}
{"method":"initialized"}
{"id":2,"method":"account/read","params":{}}
{"id":3,"method":"thread/start","params":{"ephemeral":true,"cwd":"<temporary directory>","sandbox":"read-only","approvalPolicy":"untrusted","baseInstructions":"Dictation transport only. Never execute tasks or use tools."}}
{"id":4,"method":"thread/realtime/start","params":{"threadId":"voice-fixture-thread","version":"v3","outputModality":"audio","includeStartupContext":false,"clientManagedHandoffs":true,"flushTranscriptTailOnSessionEnd":false,"prompt":"Listen for dictation. Do not answer or perform tasks. The client handles all work.","transport":{"type":"webrtc","sdp":"<offer>"}}}
{"id":5,"method":"thread/realtime/stop","params":{"threadId":"voice-fixture-thread"}}
```

`clientManagedHandoffs: true` leaves work dispatch to explicit client append
calls. The adapter never sends those calls, `turn/start`, or any task RPC. Tail
forwarding into a Codex task is explicitly off. Instructions to remain silent
are not an execution control. Assistant and delegation events are ignored.

The RPC reader consumes `thread/realtime/sdp` to apply an answer and treats
`thread/realtime/error`, unexpected `thread/realtime/closed`, process exit,
malformed JSON, and queue overflow as failures. The WebRTC `oai-events` channel
must deliver `session.started` before the microphone is ready. Only
`input_transcript.added.item.text` contributes speech text; item IDs deduplicate
it and fragments are concatenated exactly, preserving spaces and repeated words.
A `turn.done` with `turn.role: "user"` commits the pending ASR fragments while
recording; graceful session closure commits any remaining fragments. Neither
the parallel RPC transcript notifications nor `turn.transcript` is appended,
because that would duplicate speech.

Offline tests do **not** need a voice-capable Codex, an account or WebRTC wheels:

```bash
python -m pytest -n0 test/test_codex_stt.py
```

`test/fixtures/codex_voice.json` contains synthetic, sanitized response and
notification shapes. `FakePeer` in the tests supplies an SDP answer, connection
state and a data channel. Patch `codex_media.create_peer` and `remote_answer`
at the media boundary, `CodexRpc.call`/`start` at the process boundary, and
`availability` for local prerequisites. The fake emits `session.started`, input
ASR fragments, a user turn, assistant output and an attempted delegation; only
the user ASR becomes a final transcript. Separate pipe-level tests exercise
initialize/account responses, API-key-login refusal, credential scrubbing,
approval denial, process failure and cleanup. Do not invent an
`audio/transcriptions` RPC or substitute API-key voice as the mock: neither is
the integration being tested. A real smoke test uses synthetic speech and
existing Codex login; physical microphones and other OSes require separate checks.

Finalization mocks must send `session.closed` only after the client sends
`session.close`, and may deliver trailing input ASR before it. A missing final
event is an error, including for a recording with no transcript. A user turn is
not a substitute for this confirmation. This follows the [Live lifecycle](https://developers.openai.com/api/docs/guides/live-conversations#usage-and-graceful-close)
and was checked against Codex's WebRTC transport; it does not replace the Codex
authentication route with the API-key Live creation endpoint.

Source installs add the `voice-codex` extra. POSIX desktop packaging installs it
separately from the local recognizer, because sealed application bundles cannot
install missing media packages later. If that install fails, the build logs it and
the bundle ships without Codex dictation, which Settings reports as
`stt_codex_extra_missing`. The Windows bundle omits it: Windows has no
agent sandbox, so Codex dictation is unavailable there.
The native media imports stay lazy until Codex is selected.

## Architecture

```
mic -> AudioWorklet (16 kHz mono Int16 PCM) -> WebSocket /api/ws/stt
    -> provider session (local | apple | transcribe)
    -> status / partial / final / endpoint frames
    -> composer (partial tail replaced in place)
```

### Components

The microphone selector represents devices with an empty ID through System
default only. Identifiable devices remain separately selectable; anonymous
enumeration results cannot create a duplicate default option. The default
option is named: where the resolver can read the backing device it reads
`System default (<device>)` (`components.micSourceMenu.system_default_named`
in the composer's `MicSourceMenu`, `pages.settings.sttSettings.system_default_named`
in the Settings picker), both folding Chromium's `default` pseudo-device through
`selectableMicrophones`/`defaultMicName` in `website/src/hooks/mic.ts`. Beside the
Settings picker a **Test** button (`website/src/components/MicTestStrip.tsx`)
opens the selected input, or the system default, and shows its live level in the
picker's row through
an `AnalyserNode` only -- no recorder, upload or transcription -- releasing
capture on Stop, on a device change, and on unmount.

Every capture, the test strip's included, asks `getUserMedia` for
`echoCancellation`, `noiseSuppression` and `autoGainControl`
(`CAPTURE_PROCESSING` in `hooks/mic.ts`), with `deviceId: { exact }` added for a
chosen device. These are Chromium's defaults, made explicit so the desktop agent's
full-duplex session can rely on them: a reply played in the same renderer is the
echo canceller's reference. A start passed `duplex` (`useVoiceInput.start`,
`useComposerVoice.startVoice`) does not dispatch `voice-stop`, so a reply being
read aloud keeps playing while the microphone is open; every other start still
stops it. A duplex start also opens its stream with `?endpoint=vad` and skips AI
Cleanup ([The model-free endpoint](#the-model-free-endpoint)), and its capture can
carry many utterances: `cut()` (`useStreamingStt`, `useVoiceInput`,
`useComposerVoice.cutUtterance`) starts the next utterance's transcript at the
field's end on the same stream. A duplex stream also follows its composer to a new
chat (`useVoiceInput`'s `follows`, while it starts, records or drains): the chat
change neither stops it nor resets its span, and the words heard from then on, and
its capture, are the new chat's. The desktop agent's field is one field whichever
chat it asks, and its first ask with no chat, or after New chat, makes one. Every
other capture still ends when its chat changes (pinned by
`useComposerVoice.duplexFollows.test.tsx`). Only the desktop agent's hands-free
session starts that way (computer-use.md, "The hands-free voice session").

The capture worklet keeps resampling phase across render blocks and applies a
63-tap low-pass filter before downsampling, preventing high-frequency input from
aliasing into speech. Precomputed fractional-phase kernels preserve non-integer
ratios such as 44.1 kHz to 16 kHz without sample-position jitter. It emits 100 ms
PCM batches. On release, microphone tracks
stop immediately and the hook enters `draining`; the worklet receives `flush`,
drains the filter history and remaining short PCM frame, then acknowledges with
`flushed`. Only after
that acknowledgement (or the bounded flush timeout) does the client send the
WebSocket `stop`, so the tail precedes finalization. Disconnect recovery preserves
the most recent partial alongside committed utterances. Transcript joins avoid
inserting spaces between CJK characters while keeping Latin word separation.
The shared `website/src/lib/dictationText.ts` rules also apply when dictation
replaces a selection, inserts at the caret, or appends to a background draft.
Authored whitespace is preserved and an empty hypothesis leaves the draft intact.
Meeting captions use the same joining rule and count the actual separator in
their 240-character window. A long caption keeps a bounded recent tail without
splitting a surrogate pair or dropping an unspaced CJK prefix just because a
later Latin word contains a space. Durable meeting transcript storage is unchanged.
Manual release and an automatic capture stop share the composer's stop protection:
they freeze the release caret and disarm semantic submission while results drain.
Late final corrections preserve text the user types after capture has stopped.
Every actual capture end, including a fatal server frame, fires the composer's
once-only capture-stop protection before deferred socket-close transcript delivery.
During an open IME composition, that protection waits for the composition to commit
before it snapshots the composer and replays held words. Explicit cancel and unmount
remain discard-only and do not fire it, with one exception: a chat composer that
unmounts while its stopped capture is still draining (the user opened another
page after Stop) keeps the socket, whose microphone is already released, and its
final transcript settles through `hooks/voiceTranscriptInbox.ts` like a batch one
(`useStreamingStt`'s `keepDrainOnUnmount`, `useVoiceInput`'s `handOffStream`). A
final that arrives after the user opened another chat in the same composer goes
to the chat it was dictated in. Either way it replaces the live words that chat's
draft already holds, at the offset the stream wrote them, while the draft is still
exactly what the stream left; once anything changed it, it is appended and
nothing is removed. A comment box passes no
`handOffStream`, so its drain still ends with the box.

Speech-to-text opens the microphone first and its socket after it. A session that brings a
socket of its own (`useStreamingStt`'s `start({ socket })`, the voice that talks by itself)
signs in before its `ready`, which takes longer than a microphone takes to open, so there
the socket opens first and the microphone beside it. It gets nothing before there is sound:
the gateway sends its provider quiet until then. It closes when the microphone is refused,
when the start is cancelled or no longer `wanted`, and when a newer start begins, and a
socket that ends while the microphone opens lets that microphone go. The panel says
**Connecting** until the gateway listens and the microphone is on. Pinned by
`useStreamingStt.socketFirst.test.tsx` and `useLiveConversation.test.tsx`.

Audio start-up has two failure messages, one per step. A rejected
`audioWorklet.addModule` load of `/pcm-worklet.js` reports that dictation could
not finish loading and points at the connection; a rejected
`AudioContext.resume()`, which happens after the module loaded, reports that the
browser could not start audio and offers dictating again or reloading the page.
Either one releases the microphone and ends the start. A stream the audio graph
refuses (a microphone that opened with no audio track, which
`createMediaStreamSource` rejects with `InvalidStateError`) ends the start the same
way, with the microphone's own message (`humanizeMicError`), and the start still
resolves to `false`, so no caller sees a rejection. A device switch makes the new
device's source before it takes the old one off, so a refused stream fails the switch
and the capture goes on with the old device.

| Component | File | Role |
|---|---|---|
| WS endpoint | `src/kiro_crew/dashboard/stt_stream.py` | One provider session per connection and the session cap; a facade over `stt_stream_wire.py` (the limits, error codes, redaction and the SEL audit pair every session shares), `stt_stream_endpointer.py` (the semantic endpointer and the model-free `_VadEndpointer`) and `stt_stream_local.py` (the `local` session and its model fetch) |
| Local recogniser | `src/kiro_crew/stt/engine.py` | One resident whisper.cpp context, serialised decodes, idle eviction |
| Native preflight | `src/kiro_crew/stt/preflight.py` | Decides before the first native call whether this build can run on this CPU, and the load fuse that stops a crash loop |
| Local session | `src/kiro_crew/stt/session.py` | Turns a PCM stream into partials and a final |
| Endpointing VAD | `src/kiro_crew/stt/vad.py` | Adaptive-RMS speech detection and end-of-utterance |
| Chinese script | `src/kiro_crew/stt/chinese_script.py` | Simplified characters for Chinese that the recogniser wrote in Traditional ones |
| Model catalog | `src/kiro_crew/stt/models.py` | The offered models, their sizes, and the sha256-pinned download |
| Apple helper | `src/kiro_crew/apple_speech/` | Swift `AppleTranscribe.swift` plus its Python driver |
| Config fields | `src/kiro_crew/config/sections_stt.py` | `SttConfig`, and the degradation rules for a stored provider or model |
| Worklet | `website/public/pcm-worklet.js` | Float32-to-16 kHz mono Int16 PCM downsampler |
| Streaming hook | `website/src/hooks/useStreamingStt.ts` | Opens the WS, wires the worklet, emits partial and final |
| Voice hook | `website/src/hooks/useVoiceInput.ts` | Owns mic and device selection, and picks streaming or batch for the NEXT utterance. `stop`, `cancel` and `recording` route on the transport of the utterance in flight (`ownTransportRef ?? startupTransport`), never on the preference, so flipping the mode mid-utterance cannot send a commit or discard down the other transport. While a streaming session drains after the mode was switched off, `drainCancellable` exposes the "Discard dictation" control, which cancels the session and rolls the dictated region out of the composer (`cancelVoiceRollback.test.tsx`) |
| Composer wiring | `website/src/chat-core/composer/useComposerVoice.ts` | The `Composer` root's Voice atom: splices the live region into the input box, holds the one-mic mutex (`setMicOwner`, `readMicOwner`, `subscribeMic`, exported so the comment boxes' mic takes the same lock) and the frozen-prefix snapshot; `ComposerDockView.tsx`, `ChatPane.tsx` and `CrewChatWindow.tsx` mount the root and supply only host options. A crew window's transcript that settles after the window closed goes to that session's crew draft (`deliverCrewWindowTranscript`, `composerHost.crewWindowTranscript.test.tsx`), and its send ends live dictation first (`CrewChatWindow.test.tsx`) |
| Recording UI | `website/src/components/VoiceDictationPanel.tsx`, `VoiceStatusBar.tsx` | The animated panel, which keeps the live text visible above the hold target during touch dictation, and the thin bar it falls back to |
| Composer dictation | `website/src/components/chat-input/voice.ts` | The composer's side of the Voice atom: the caret a transcript splices in at, the dictation-panel gate, Escape to discard, and on touch the hold-to-talk mode and the labels its controls carry |
| Message-box hold | `website/src/hooks/usePointerHoldToTalk.ts` | Opt-in (`PttConfig.pointerHold`, off by default; its own `pointerHoldMs`): a primary-button press with no modifier held on the composer's text box past `pointerHoldMs` starts dictation through the push-to-talk session core, and letting go finishes. A quick click still places the caret, a drag before the cutoff stays a drag-select, and the capture opens only at the cutoff. Set on Settings > Voice (`SttPointerHoldSettings.tsx`) |
| Composer voice controls | `website/src/components/chat-input/VoiceControls.tsx` | Renders that state: the hold gesture's cancel cue, the dictation panel or status bar, the hold target, and the mic |
| Comment dictation | `website/src/components/CommentVoiceButton.tsx` | The mic in the document comment boxes: press to record, press again to stop, and the words are added to the box's draft. Props `onText(text)`, `onError(message \| null)`, `disabled`, `className`. See [Comment-box dictation](#comment-box-dictation) |
| Settings UI | `website/src/pages/settings/SttSettings.tsx` | Enable, provider, model, language, and the streaming knobs |

On desktop the ordinary composer editor stays mounted and displays both provisional
and committed recognition text with its normal typography; the panel adds capture
status and the waveform without creating a second transcript. While the active
transport is streaming, the editor stays editable: typing, paste, cut and drop work
while words arrive, and Enter sends (see [Frozen-prefix behaviour](#frozen-prefix-behaviour)). During touch hold-to-talk the hold target replaces
that editor, so the panel renders an `aria-hidden` copy of the current composer value
in a bounded region that follows the newest words. Scrolling that copy upward pauses
following until it returns to the bottom. After capture, the cancellable drain notice
stays unmounted for 0.8 seconds so ordinary short drains do not flash; a longer drain
mounts the notice and its Discard action together. The notice names the stage from
the dictation's own transcript: "Getting ready to transcribe" until a partial with
words has arrived for it (during capture or after Stop), then "Transcribing". That
latch is `useComposerVoice`'s `transcriptStarted`, set in `onPartial` and reset when
the next capture starts, so typing in the composer never changes the stage. Beside
it a `RecordingElapsed` clock counts up from the moment the notice appears; the
drain has no progress figure to report, so elapsed time is what shows the wait is
moving.

### Comment-box dictation

The document comment boxes are a second dictation surface beside the chat
composer. `CommentVoiceButton` renders the mic in three boxes:

| Box | Host | Keyed by |
|---|---|---|
| Selection comment | `ComposerBox` in `components/SelectionToolbar.tsx` | `voiceTarget`, the toolbar's `composerOpenSeq`, bumped on every open |
| Image-box comment | `components/ImageCommentComposer.tsx`, which renders `ComposerBox` | its own mount: no `voiceTarget` |
| Thread reply | `components/CommentThreadPopover.tsx` | the thread's `rootId` |

A new key is a new button, so a dictation started for one passage or thread
never lands in the box after it moved to another.

- **Words are added, never sent.** `onText` splices the transcript into the
  draft with `spliceDictationText`; the person still presses the box's own
  button to post. The selection box drops a transcript that settles while its
  post is in flight, and the button is disabled for that time.
- **Its own session.** Each mount dictates as `comment-voice:<useId()>` through
  `useVoiceInput` directly, with `ownsSession` matching only that id and
  `acceptsUnowned: false`, so its text reaches only its own box and never a chat
  draft.
- **One mic.** A press takes the composer's lock (`setMicOwner`); the button is
  disabled and labelled "Microphone in use elsewhere" while another owner holds it or another
  transcription is in flight. The lock is let go once this button's capture and
  transcription are over, and on unmount.
- **Hidden when it cannot work.** No button outside a `QueryClient`, while
  `GET /api/config/stt` loads, or when voice is off, unavailable or unsupported.
  A failed settings read hides it and reports once through `onError`.
- **Closing discards.** Unmounting or re-keying the box cancels a dictation that
  is starting, recording or still streaming its final.
- **No transcript polish.** `stt.polish` lives in `useComposerVoice`, which the
  button does not use, so comment dictation always lands unpolished.
- **Failures stay in the box.** `onError` hands the host the message, shown with
  `ErrorNotice` beside the box, with no Retry, no Save and no agent hand-off
  (the hand-off navigates to Chat and would discard the unsaved comment).
  Pressing the mic again is the retry. Showing the error also calls `clearError`,
  which lets the held failed capture go.

A module-level `subscribeTranscripts` sink in `CommentVoiceButton.tsx` owns
every `comment-voice:` session, so a transcript that settles after its button
unmounted is dropped instead of handed to Chat. It sets
`TranscriptSink.exclusive` (`hooks/voiceTranscriptInbox.ts`): a failure of a
session an exclusive sink owns reaches only that session's owners, and its held
audio is replayed only to a newly subscribing owner, so a chat composer never
shows a Retry notice for a comment. A failed comment capture whose button is
gone has no owner left to discard it: the inbox holds it until the tab unloads
or the next recording starts capturing. Tests: `CommentVoiceButton.test.tsx`,
`SelectionToolbar.voice.test.tsx`, `CommentThreadPopover.voice.test.tsx` and
`hooks/voiceTranscriptInbox.test.ts`.

## WebSocket protocol

Client to server:

- The start option `?endpoint=vad` on the socket's URL: end each utterance with no model (see [The model-free endpoint](#the-model-free-endpoint)). A duplex capture (`useStreamingStt.start({ endpoint: 'vad' })`, sent by the desktop agent's hands-free session) asks for it; no other client does.
- Binary frames: raw 16 kHz mono, little-endian Int16 PCM; `test/test_stt_stream.py` and `test/test_stt_stream_local_session.py` pin the transport format and frame limits.
- Text frame `{"type":"stop"}`: the user released the mic. The server finishes
  the utterance and closes, so trailing finals still arrive.

Server to client, JSON. `stt.session.SttEvent.kind` supplies the local provider's `partial` and `final` frame types; `dashboard.stt_stream` owns the complete wire contract:

- `{"type":"ready"}`: the session is live and the client may send audio. Capture begins before this arrives, so `useStreamingStt` buffers PCM locally and flushes it in order after readiness. Reaching 60 seconds of buffered PCM stops capture and drains the retained audio after readiness instead of discarding the recording's beginning; the worklet's short flushed tail is retained too. Local sessions additionally advertise `final_timeout_ms`, the browser's stop-to-close allowance: `stt.timeout_secs` plus the native abort grace and a wire grace. Readiness keeps its own client timeout, and which one it is depends on whether anything has announced work: a socket that has said nothing gets 60 seconds, while a `downloading` or `preparing` frame switches the wait to the preparation budget that frame carries in `prepare_timeout_ms`, and every later announcing frame restarts it, so the wait is bounded by SILENCE rather than by the total length of a cold load. A frame without a usable figure leaves a local 300-second fallback in place. For older servers without a valid stop-to-close allowance, the client uses 315 seconds. Every provider also advertises `max_duration_ms`, the wall-clock life of this connection (`_MAX_STREAM_DURATION_SECS`, derived at send time so a changed cap cannot leave a stale figure), except a registered provider whose backend owns the session limit, which gets no core cap and so no figure (see [Registered providers](#registered-providers)), so a client that outlives one connection -- the Meetings app -- can rotate to a fresh socket before the cap instead of discovering it by being ended.
- `{"type":"status","stage":...,"downloaded_bytes":N,"total_bytes":N,"code":...,"prepare_timeout_ms":N}`
  where `stage` is `downloading`, `preparing` or `ready`, and `prepare_timeout_ms` is the preparation budget the readiness wait switches to. A first-ever local session has to
  fetch weights before it can recognise anything, and a silent transfer is
  indistinguishable from a hang, so the transport emits the notice itself *before*
  starting the fetch and `LocalSession.prepare()`'s own copy of it is dropped on
  return: re-sending it with a zero byte count would walk a progress reading
  backwards. Live byte progress is polled from `GET /api/stt/status` rather than
  pushed. `preparing` covers the sibling case where the weights are already on disk
  but not yet resident, so `prepare()` must load them (and re-hash them against the
  pin) before the first `ready`: that load emits no `downloading` status and is
  otherwise silent to the client, so the transport announces it with a single
  `preparing` frame (zero byte counts, empty `code`) before starting the load. The
  pre-check (`pending_load()`) is advisory: a model resident when it ran can be
  evicted before the load, so while `prepare()` runs without a transfer of its own
  model the transport asks again and, when a load is now pending, sends that single
  `preparing` frame late rather than leaving the wait on the short budget. The
  store's shown status follows whichever transfer runs, so another model's (a picker
  fetch through `POST /api/stt/prepare`) is never relayed as this session's bytes:
  the session is loading its own model or queued behind that transfer, so each poll
  sends a `preparing` frame in their place, at the same 2 s cadence. The load that
  follows the session's own transfer is announced again, so the line leaves the last
  byte count. A
  session with nothing to report -- neither a download nor a load, because the model
  is already resident -- emits no status frame at all and goes straight to `ready`.
- `{"type":"partial","text":"..."}`: an in-progress hypothesis that replaces the
  previous one.
- `{"type":"final","text":"..."}`: the committed transcript for the utterance. An empty final explicitly retracts the previous partial, including a hypothesis removed by hallucination filtering or redaction. It contributes no text to semantic endpointing. The client clears that live hypothesis so disconnect recovery cannot restore it.
- `{"type":"stop","code":...}`: `local` only. The recogniser is slower than the
  speaker and the server is about to run out of room for audio. The client ends its
  capture, says why from `code` (`_CODE_MAX_DURATION`), and sends its own `stop`.
- `{"type":"endpoint","complete":true}`: the utterance ended. On a stream opened
  with `?endpoint=vad`, silence alone ended it, whatever `stt.endpointing` says;
  on any other stream the semantic endpointer judged it a finished request, so the
  composer may submit without a keypress, and only when `stt.endpointing` is on.
  `"next_began":true` is added when the next utterance had already begun as the
  frame went, and `"began_at_ms"` where the recogniser told where in the stream the
  sound of the words begins (both below); every other frame carries no such key.

### The model-free endpoint

The semantic endpointer sends each finished phrase to a background session-LLM
turn (`run_bg_oneliner`, `sel_source="stt_endpointing"`). That is fine for the
person's own dictation, which they chose to send, and wrong for a capture that hears
the room: the desktop agent's hands-free session ends each phrase with no model in the way. So a stream opened with
`?endpoint=vad` (`stt_stream_endpointer.ENDPOINT_QUERY`, `ENDPOINT_VAD`) gets
`_VadEndpointer` from `_build_endpointer` before `stt.endpointing` is read, on every
streaming path (`local`, `apple`, `transcribe`, a registered provider, and the
adapted streams), and never the semantic `_Endpointer`. It calls no model:

- On `local`, the recogniser finalises an utterance only after `stt.silence_ms` of
  silence, so its final (`note_audio_final`) ends the utterance in wire order: the
  relay sends the final, then `after_audio_final` sends its frame, before any newer
  transcript. That holds while the decoder is still behind speech heard since:
  that speech followed the silence and is the next utterance's, so holding the
  frame for it would make the client take both as one, and the first would wait for the second. Speech past
  that final's audio already confirmed (`can_submit` false) means the next
  utterance began before the frame went, so the frame says `next_began`: the
  client cannot date that utterance by when the frame arrived. A final the
  recogniser's length ceiling forced (`DEFAULT_MAX_UTTERANCE_MS`; `SttEvent.cut`,
  from `vad.Endpointer.capped`) is not silence: the person may still be talking, so
  its words are kept and its frame waits until the audio is quiet, as read by the
  `note_audio` detector the next item describes, which `local` also feeds every
  chunk it receives, and until `can_submit` says the decoder has caught up with
  every confirmed speech frame (the acknowledgement the semantic path uses below,
  where submitting while later speech is undecoded would cut a request short). A
  final silence ended waits on neither. The frame also says at which millisecond of the
  stream the sound of its words begins (`began_at_ms`), from the first final it ends
  that kept any (`SttEvent.audio_start_sample`): at the detected speech when all ahead of it is quiet,
  also where that quiet is short and decoded with it. It can be a minute back: speech the detector
  does not hear (under 12 dB over the room) is kept, and all of its words come once a
  louder voice is heard. With too little ahead of the speech to tell the two apart, the place is not
  known and the frame has no such key. It is a place and not a time, since the client knows when each part
  of the stream came from its microphone: no slow decode and no late frame moves it. No other
  recogniser tells such a place, so its frame has no such key.
- On every other path a recogniser's final can land at a short pause, so the frame
  waits `stt.silence_ms` after it, and a partial in that time cancels it. That
  timing alone can end an utterance mid-request: a final can land in a hesitation
  and the partial for the words after it later than `stt.silence_ms`. So the helper
  driver (`apple`, a registered provider, Codex) and `transcribe` hand each audio
  chunk they receive to `note_audio`, whose own `stt.vad.Endpointer` (the one the
  `local` path runs, built with no length ceiling, so the end it reads is always
  silence) holds the frame while that audio holds speech. Once the audio
  has been quiet for `stt.silence_ms`, the frame a final owes goes after
  `stt.silence_ms` more with no new transcript, so recognition can catch up, and
  speech with no words after the final (a cough) still ends the utterance. That
  later wait supersedes the final's own, so the frame never goes before it. Audio
  that never held speech leaves the recogniser timing as it was.
- On every path a nonempty partial holds the frame until its final lands, because
  that final can still correct or extend the words the frame would submit: the
  audio going quiet while a continuation's final is late sends nothing. The final
  starts the `stt.silence_ms` wait again, and so does an empty final that retracts
  the partial. Every driver sends that empty final to the client, which clears the
  retracted partial, before the frame it lets through.
- Every utterance that showed words, in a partial or a final, ends with exactly one
  frame once the audio is quiet, whether or not its final kept any. One place pays
  it (`_pay`, through the `_owed` mark a nonempty partial or final sets), for the
  local final, a provider's final and the quiet after either alike. The client
  reads the frame as the utterance's end: one whose final took its only words back
  sends nothing there, and the next utterance begins at its own sound rather than
  at the retracted partial. An utterance with no words owes no frame.
- One stream carries many utterances: each frame spends what was owed, so silence
  after it sends nothing more.

The client never runs AI Cleanup on a duplex capture either
([Tidying a finished transcript](#tidying-a-finished-transcript)), so on such a
stream the speech recognizer is the only thing the words reach before they are sent. Tests: `test_stt_endpointing.py` (the vad tests: two utterances on
one stream with `stt.endpointing` on and off and zero judgments, a local final that lands after the next onset still ending its own utterance first with `next_began`, no mark once the decoder has caught up, the decoder hold for a cut final,
the silence wait, a request spoken across the `local` length ceiling and the builder), `test_stt_vad_endpoint_audio.py` (the hold while
the audio holds speech or a partial waits for its final, through the helper driver
and `transcribe` too, each sending an empty final ahead of the frame, the one frame
an utterance whose final took its words back still ends with, on each of the three
ends and through the helper driver, the audio both hand over, speech past two
minutes, and a local final its ceiling forced or silence ended) and `test_speech_provider_dispatch.py`
(`test_a_vad_stream_ends_each_utterance_with_no_model`, the registered path).
- `{"type":"error","message":"...","code":"..."}`: a setup failure, a refusal,
  the cap, or a `transcribe` result stream that Amazon Transcribe ended before the
  client stopped (`_CODE_SESSION_FAILED`; the read loop would otherwise keep
  forwarding audio to a dead stream while the dashboard shows it is listening, so
  this frame goes out and the socket closes). The cap is a server-initiated `stop` on all three providers: the
  deadline ends the read loop without closing, the session finishes the
  utterance in flight and relays its `final` to the still-open socket, then this
  frame goes out with `_CODE_MAX_DURATION`, then the socket closes. How the read
  loop ends differs: on `local` the deadline cancels the reader outright, which
  is safe because that reader only queues frames and never awaits a write to the
  recogniser; on `apple` and `transcribe` the reader runs over `_receive_until`,
  which observes the cap only between frames, so a frame being forwarded to the
  helper or the event stream is never cut half-way, and the grace below bounds a
  reader stuck inside one. On `local` the cap frame is the promise that nothing the server
  accepted was discarded: a drain that fails under the cap (its deadline, a
  failed decode, a raise) sends that failure's own code in its place. On `apple`
  and `transcribe` a failure during the cap's drain is reported by the relay or
  logged, and the cap frame may still follow. A session with no pending audio
  sends the cap frame straight away. A cap that lands after the client's `stop`
  was read changes nothing, because that stop already owns the teardown. A reader
  stuck inside the frame it is forwarding (a helper that stopped reading its
  stdin) is cancelled after `_CAP_READER_GRACE_SECS`, so a wedged recogniser
  cannot hold the session, and its slot, past the cap. The
  English `message` is advisory and the `code` is the contract, because
  the dashboard renders localised text and cannot key off a sentence. Codes the
  `stt` package already owns travel through unchanged rather than being remapped;
  the transport adds its own for the conditions only it can see:
  `_CODE_MAX_DURATION`, `_CODE_SESSION_FAILED`, `_CODE_CONSENT_REQUIRED`,
  `_CODE_VOCABULARY_REJECTED` and `_CODE_AWS_ACCESS_DENIED`. Only the FIRST fatal
  claimant sends a frame
  (`_claim_fatal`): otherwise the duration cap and a concurrent failure each emit
  one in the window before the other's close lands, and the client shows two
  contradictory errors for a single failure. `useStreamingStt` resolves the code
  through `sttProviders.streamErrorMessage`, which prefers a stream-specific
  catalog key, falls back to the availability vocabulary the settings panel
  already renders, and only then to `message`.

Partials and finals both pass `security.redact_credentials` and
`security.redact_exfiltration_urls` before emit. A partial is ephemeral and never
persisted, but it is written into the browser DOM, which makes it an external
surface: a spoken credential must not flash unredacted.

## Activation

The endpoint answers with a typed WebSocket error frame (code `stt_streaming_disabled`)
unless all three hold — completing the upgrade first so the browser receives a
machine-readable code rather than a bare 503 that only surfaces as `'connection'`:

1. `stt.enabled`
2. `stt.streaming`
3. `stt.provider` is in `stt_stream.streaming_providers()` (the built-in `_STREAMING_PROVIDERS` plus any edition provider that declared `streaming`)

The third is positive membership in a named tuple, never an inequality or a
negation against one provider. Adding a name to that tuple grants it the
endpointer, the caps and the `stt_stream_*` audit identity in one step, so the
grant has to be an explicit edit to the set rather than a side effect of not
matching some other provider. `handlers/core_stt_settings.py` serves the same tuple to the
settings page as `streaming_providers`, so the UI gates its streaming controls on
that capability instead of on a hardcoded name.

After the three gates, each provider has its own precondition and failure frame:

- **local**: the recogniser must import (`stt.engine.probe`) and the configured
  model must be on disk. Supported desktop releases bundle the recogniser and
  fail their build if it is missing; macOS Intel is the unsupported exception.
  On a platform with no prebuilt recogniser (the macOS Intel desktop release
  included), the `stt_no_wheel_for_platform` sentence names another provider
  (Transcribe) or turning voice off first, and the source build only for a pip
  install.
  The model remains an explicit one-click download, and first dictation can join
  the same transfer. Turning voice on in Settings starts it too, and the Status
  badge there reads "ready" only with the selected catalog model on disk.
  Source/PyPI installs can still add the `voice` extra without a gateway restart.
  What cannot be fixed by waiting arrives as an `error` frame
  carrying `stt_extra_missing`, `stt_no_wheel_for_platform`, `stt_import_failed`,
  `stt_custom_model_unusable` (the user's own model file was refused or did not load),
  or one of the preflight's `stt_unsupported_cpu`, `stt_load_crashed` and
  `stt_native_probe_crashed` ([Native preflight and the load fuse](#native-preflight-and-the-load-fuse)).
  The detail of `stt_extra_missing` and `stt_no_wheel_for_platform`, which
  `kirocrew doctor` prints as its fix, names the gateway's own interpreter
  (`extras.pip_install_command`, `<python> -m pip install ...`), so it installs
  where the gateway imports the recogniser. Where that command cannot run
  (`extras.pip_install_channel_available` is false), it keeps the bare
  `pip install ...` of `extras.install_hint`.
- **apple**: `apple_speech.availability()` decides, and separates "this macOS
  cannot run it" from "the Swift toolchain is missing", because only the second
  has a fix. Past that, `StreamTranscribe.swift` checks the locale against the
  installed models of the module it builds: `DictationTranscriber` (the default)
  and `SpeechTranscriber` keep separate inventories, and a host often has a
  dictation model for en-US only. With no dictation model but a speech model, the
  helper streams with `SpeechTranscriber`; with neither, it fails before `ready`
  with an error naming the missing model. A start failure is logged at WARNING as
  well as sent to the client.
- **transcribe**: `amazon_transcribe` must be importable, and
  `aws_consent.authorize(SERVICE_TRANSCRIBE, profile, region)` must grant. AWS
  authorizes the stream only when it opens, and the consent gate's
  `sts:GetCallerIdentity` probe needs no permission, so the gate passes
  credentials that may not stream. Their `AccessDeniedException` arrives as
  `_CODE_AWS_ACCESS_DENIED`, because every retry is refused the same way. A
  refused custom vocabulary has its own code too
  ([Custom vocabulary](#custom-vocabulary-transcribe-only)), and so does
  mixed-language detection on an SDK too old for it
  ([Mixed-language detection](#mixed-language-detection)); any
  other start failure is `_CODE_SESSION_FAILED`. A stream on a named
  `stt.transcribe_profile` keeps the credentials it opened with:
  `_ProfileCredentialResolver` resolves once, because the SDK asks again for every
  audio event and each event's signature chains from the opening request's, so a
  key the profile refreshed mid-stream would be refused. With no profile set, the
  SDK's own default-chain resolver signs the stream.

### The AWS consent gate is an authorization, not a preference

Transcribe bills per second of audio, so the socket is refused before the client
is constructed and before any audio is read, and the refusal is reported over the
same `error` frame as every other setup failure so the audit pair stays balanced.
The grant is recorded per profile, per region and per resolved account in
`aws_service_consent.json` under the data home. The leaf is on the file tools'
read and write floor (`security._CREW_SECRET_LEAVES`) and is a `READONLY` leaf of
the OS sandbox (`sandbox._CREW_READONLY_LEAVES`), not a hidden one: a first-class
harness's sandboxed shell can read the record and cannot write it through that
mount, and the credential mask keeps it from an enforced harness's child
(`sandbox._CREW_CHILD_WITHHELD_LEAVES`). The store has no endorsed copy
(`loosening_provenance.PROTECTED_LEAVES` does not list it), and a shell command
is not path-matched, so where no Kiro Crew sandbox wraps the shell (native
Windows for a harness that runs unconfined there, KAS, the default, among them,
and `agent.sandbox` `off`) the shell can write the file, and `is_granted` and
`authorize` accept a row that names the profile, the region and the account the
profile resolves to. There the tool approval of the writing command is what
stands before the grant. The authenticated dashboard is the only writer: there is
deliberately no CLI verb, because a terminal command that records a grant on
request is a grant an automated caller can take.

Moving that check later, adding a CLI verb that records a grant, or reporting the
refusal over some other channel each break one of those three properties.

### The forward proxy (`transcribe` only)

The SDK's awscrt connection reads no proxy variable, so both Transcribe paths,
the live socket and `transcribe._transcribe_aws`, call
`transcribe._use_configured_proxy` right after building the client. It asks
`http_proxy.resolve_proxy` (off the loop) for the streaming endpoint of the
configured region, and opens that client's connections as a CONNECT tunnel through
the answer: a bare `host:port` reads as `http://`, userinfo becomes Basic proxy
auth, and an `https://` proxy also gets TLS, verified with the client's own trust.
A host in `NO_PROXY` and no configured proxy leave the client dialing directly.
A configured SOCKS or other unsupported scheme fails closed through the streaming
path's existing safe error contract; it never routes the audio around that proxy.
`.netrc` is never read, and the credential lookups the SDK's default chain makes itself are not routed. `test/test_transcribe_proxy.py`
pins each value and both paths.

### A body that waits (`transcribe` only)

`awscrt` asks a request that stays open for more to send without a pause, on its network thread, and
the SDK's own body answers "nothing yet" at once. A live stream took a whole processor core that way,
and each step of the event loop waited for that thread. So the live socket calls
`transcribe.use_waiting_body` after the proxy: that one client's requests get `transcribe.waiting_body`,
which waits up to 10 ms when it has nothing to send and stops waiting as sound comes in. The SDK's
classes stay as they are. Amazon Nova Sonic sends through the same body. A voice note
(`transcribe._transcribe_aws`) does not need it: all its sound is there at once, and then the body
ends. An SDK that writes its requests another way works as before, with a warning in the log.
Pinned by `test/test_transcribe_waiting_body.py`.

### Custom vocabulary (`transcribe` only)

`stt.transcribe_vocabulary` names a custom vocabulary the operator already created
in Amazon Transcribe (empty: none). Both Transcribe paths pass it as
`VocabularyName`: the live socket and `transcribe._transcribe_aws`, so a voice memo
hears the same names dictation does. Kiro Crew never creates, uploads or edits a
vocabulary.

- **One name rule for both writers.** `config.sections.transcribe_vocabulary_name`
  is AWS's own constraint (1-200 of `[0-9A-Za-z._-]`, case-sensitive, surrounding
  whitespace dropped). `PUT /api/config/stt` stores only a name it accepts, and the
  loader degrades anything else to none with a one-time warning: the name rides on
  every request as a header, so an unusable one could only fail them all.
- **A refusal has its own code, narrowly.** A vocabulary that is missing, not yet
  `READY`, or in a language other than the request's `LanguageCode` makes
  `start_stream_transcription` itself raise `BadRequestException`, before any audio
  is sent, with a message naming the vocabulary. When a vocabulary is configured
  and the service's message names it, the frame carries
  `stt_transcribe_vocabulary_rejected`, whose fix is in Settings rather than a
  retry. An authorization refusal keeps `stt_aws_access_denied` and every other
  start failure keeps `stt_session_failed`. The batch path keeps
  its `None` failure contract.
- **The panel warns before the first dictation.** The Voice panel compares the
  chosen vocabulary against the list read from AWS and its language against
  `effective_language_code`, and says that dictation will fail when the vocabulary
  is not ready or is for another language. With mixed-language detection on it
  judges each path: the vocabulary's language must be among the candidates (the
  live stream) and must be `effective_language_code` (a voice message).
- **`GET /api/stt/vocabularies` lists what the picker offers.** Read from live
  config, refused to an app token, and gated twice before any AWS call: `transcribe`
  must be the provider and `aws_consent.refuse_and_log` must grant, otherwise it
  answers `listed: false` with an empty list, and the panel judges only a listed
  answer. It pages `ListVocabularies` through boto3 with the stream's credential
  resolution (named profile, else the default chain) under bounded timeouts and a
  page cap, and answers `listed: true` echoing the profile and region it read so a
  list about a target the user has since changed decides nothing; `truncated` says
  whether that cap left another page unread, so the picker does not infer absence
  from an incomplete list. A failure answers 502 with `stt_vocabularies_access_denied`
  (plus the IAM `permission` to grant) or
  `stt_vocabularies_list_failed`, never the service's text, which names the caller's
  ARN on a denial.
- **The picker never changes the setting by itself.** It offers `READY`
  vocabularies plus the stored name when the list lacks it, is disabled and says it
  is loading while the list is still being read with the stored value still shown,
  and warns when the stored name is not ready in the configured region.

### Mixed-language detection

`stt.transcribe_languages` lists the languages speakers switch between in one
recording (empty: off). With `TRANSCRIBE_LANGUAGES_MIN` (two) or more,
`SttConfig.transcribe_language_identification` returns them and the live socket
opens the stream with `IdentifyMultipleLanguages` and `LanguageOptions`, so
Amazon Transcribe transcribes each part in the language it identifies. With
fewer, the stream is opened exactly like the single-language one, on
`effective_language_code`.

Of the built-ins only `transcribe` identifies languages. An edition STT provider
that sets the optional `identifies_languages = True` (exactly `True`) gets the
same picker; it reads the candidates from
`SttConfig.transcribe_language_identification` itself, and the bullets below on
the stream, the SDK and the voice memo describe the `transcribe` provider only.
`GET /api/config/stt` serves `language_identification_providers`, the built-in
`transcribe` followed by each such edition provider
(`speech_providers.language_identifying_stt_names`).

- **No `LanguageCode` beside identification.** Amazon Transcribe fails a stream
  that names both, so `stt_stream._transcribe_language_kwargs` passes
  `language_code=None` (the SDK then sends no header). A configured vocabulary
  travels as `VocabularyNames`, the parameter identification accepts, instead of
  `VocabularyName`. Its refusals speak of "vocabularies", so
  `_vocabulary_rejected` matches the stem and the vocabulary-refusal code still
  applies.
- **One rule for both writers.** `config.sections.transcribe_language_options`
  accepts a list of at most `TRANSCRIBE_LANGUAGES_MAX` (five, the most AWS
  recommends) locale codes with no language twice, because a stream carries one
  dialect per language. `PUT /api/config/stt` stores only a list it accepts, and
  the loader degrades anything else to empty with a one-time warning. A
  one-language list is valid: it is a selection in progress, and the stream keeps
  the single-language path until a second language joins it.
- **The live socket only.** Amazon Transcribe identifies several languages only in
  a PCM stream, so `transcribe._transcribe_aws` (an Ogg/Opus voice memo, and
  dictation with streaming off) keeps `effective_language_code`.
- **An outdated SDK is named, not guessed at.** The parameters exist from
  `amazon-transcribe` 0.6.3, which the `voice-aws` extra pins as its floor. An
  older install would raise `TypeError` at stream start, so the socket reads the
  client method's signature first (`_client_identifies_languages`) and, when it
  lacks them, refuses before any audio is read with
  `stt_transcribe_sdk_outdated` and logs the install command.
- **The panel offers the picker beside Language** for every provider in
  `language_identification_providers`, or for `transcribe` alone when an older
  gateway serves no list. Its help text names no provider. Its candidates are the
  served `language_codes` (which include `vi-VN`, and any stored code the
  common list lacks, so a value set in config.json stays selectable), each named
  in the app language beside its code, as the Language picker's options are; the
  closed box lists the names, and with one picked it says one more is needed.
  Ticked ones are sorted first when the
  list opens and then stay in place, so no row moves while it is being ticked;
  every row is locked while a save is in flight, so a second tick cannot be
  built from the list before the first one landed.
  Ticking a second dialect of a picked language swaps it in; at the maximum the
  other languages are locked and one line at the top of the list says why; with
  one picked the row says the language above is still in force, and with two or
  more a line under Language says it now applies only to voice messages and to
  dictation with Streaming off. `GET /api/config/stt` serves `transcribe_languages_min` and
  `transcribe_languages_max` from the constants the validator uses.

## The local provider's pipeline

whisper.cpp is not a streaming recogniser: it decodes a buffer. Live text is
therefore produced by decoding repeatedly as audio arrives, and the interesting
question is *what* to re-decode.

**Chinese is written in Simplified characters.** Whisper has one language for Chinese and no setting
for its script: it wrote 31 of 40 sentences of mainland voices in Traditional characters, which the person
then sees in the field and which no comparison with a Simplified text matches. When a decode ran in
Chinese (`whisper_full_lang_id`), `chinese_script.for_the_person` hands each segment, partial and final, to
the system: `CFStringTransform` with `Hant-Hans` on macOS, `LCMapStringEx` with `LCMAP_SIMPLIFIED_CHINESE` on
Windows. The recogniser is not touched, so the words are the ones it heard.

That call expects a Traditional text and misspells words that are the same in both scripts (俱乐部 becomes
具乐部). So of the answer only the characters are taken that a Simplified text does not use: those that
GB2312 lacks, and the few it has for Traditional text (`_ALSO_TRADITIONAL`, such as 後 and 於). The call of
Windows leaves some of those few, so there they come from a table (`_ON_WINDOWS`). 著 and 甚 depend on the
word, which only macOS reads, so on Windows they stay. A segment that GB2312 can hold is handed over only for
a character that no Simplified text uses (`_ONLY_TRADITIONAL`). 乾 and 於 are not among those: the names 乾隆
and 於先生 are the same in both scripts. GB2312 also lacks characters that are ordinary in a Simplified text:
the long and the short dash, the dot in 马克·吐温, 啰, 〇, 镕. The system leaves them as they are, so a segment
without one of `_ONLY_TRADITIONAL` is written over only when the answer changes a character that GB2312 lacks.

The text also stays as it is on Linux, which has nothing for it in the system; when `stt.language_code`,
`dashboard.language`, `dashboard.preferred_language` or a language of the system is Traditional Chinese; and
when a call fails, a setting or the list of languages can not be read, or the answer has another number of
characters. The languages of the system are all of `AppleLanguages` on macOS, and on Windows the display
language, the preferred languages and the region's format (`voice_reply_language.system_languages`). They are
read once for a decode. A text that starts the decode (`initial_prompt`) is not used:
it changed the words too.

**Endpointing.** `stt.vad.Endpointer` consumes the same PCM as the recogniser and tracks an adaptive noise floor rather than a fixed dBFS threshold. A frame must clear `SPEECH_MARGIN_DB`, speech must persist for `MIN_SPEECH_FRAMES`, and quiet for `stt.silence_ms` ends an utterance; `DEFAULT_MAX_UTTERANCE_MS` bounds a session that never becomes quiet, and `capped` says that ceiling, not silence, ended it. `max_utterance_ms=None` builds a detector with no ceiling, for a caller that only reads whether the audio holds speech and keeps no buffer to bound. `test/test_stt_vad.py` pins the frame, threshold, and endpointing behavior. The floor falls quickly and rises slowly so sustained speech does not raise it enough to terminate the speaker mid-sentence.

**Partials.** The detector that decides when the utterance ended also decides
where to cut it. On a pause too short to end the utterance, the audio so far is
decoded once and its text is *committed*, and the phrase buffer resets. A partial
is then the committed text plus a decode of the current phrase, so its cost
tracks the current phrase rather than the whole recording. Decoding the entire
utterance on every partial makes each update grow with the recording and can fall behind the speaker. Committed text never regresses under the speaker: only a decode of everything said so far takes its place ("The final begins in the pause", below). Cadence is `stt.partial_interval_ms`, pinned by `test/test_stt_session.py`.

A phrase boundary requires `PHRASE_SILENCE_MS` of consecutive quiet; an individual
quiet analysis frame inside a syllable does not discard the model's phrase context.
The partial interval starts when inference completes, so CPU inference taking
longer than that interval cannot trigger another decode immediately on return.
Half a sentence can be a phrase that whisper repeats to itself, and it then decodes that
several times over. So live text of an utterance that is over in what was received is taken
back (`LocalSession.note_end`, from the VAD at receipt below), and the final does not wait
for it.

**Backpressure.** The local transport receives PCM and `stop` independently of
inference, in a byte- and frame-bounded inbox. Its limits admit the browser's
entire readiness burst with headroom for live audio during catch-up. While audio is queued, or after
`stop` has been received, `LocalSession.feed(allow_partial=False)` drains every
sample through endpointing and the final buffer without cosmetic partial or
phrase-commit decodes. This prevents a slow model from repeatedly transcribing
stale frames while the speaker's latest audio waits unread. A stop preserves
the entire queued tail for final recognition and signals the session's abort
predicate to stop an in-flight cosmetic decode. Phrase commits are cosmetic too;
the final never honors that predicate. A backlog over `_STOP_LOCAL_BUFFER_BYTES`
asks the client once to stop (`{"type":"stop"}`), and the queued speech is then
drained as after its own `stop`. Overflow, from a client that goes on, reports a
coded error; audio is never silently dropped to meet the memory budget. The receiver and
deadline tasks are joined on teardown.

When an endpointer runs (semantic endpointing enabled, or a stream opened with
`?endpoint=vad`), a second cheap VAD runs synchronously at
receipt, before queued inference can wait. Newly confirmed speech invalidates
pending judgments even when backpressure suppresses partial decodes. Each local
final carries an internal cumulative PCM sample position (never sent on the wire);
classification and COMPLETE delivery require that position to cover all confirmed
speech received so far. A coalesced chunk's older final cannot acknowledge its
next live utterance, and phrase commits, decode padding, or an audio cap cannot
advance that acknowledgement. The VAD tracks actual confirmed speech separately
from its duration ceiling: ongoing silence neither invalidates a judgment nor
keeps auto-submit waiting forever. An empty final acknowledges its audio too;
when it resolves newer speech that invalidated a judgment, the endpointer may
reclassify previously committed text. It never revives the stale verdict or
classifies an empty transcript.

Receipt of `stop` also starts one total `stt.timeout_secs` drain budget. It covers
the current partial, queued PCM, shared-engine contention, and all remaining final
decodes; multiple utterances do not each restart that budget. The existing
timeout's configuration help also describes this post-recording budget.
Expiry cancels the session task and native decode, allows at most
`DECODE_ABORT_GRACE_SECS` for native
cleanup, then sends `stt_decode_failed` and closes while preserving text already
delivered. Local `ready.final_timeout_ms` adds that cleanup grace and
`_LOCAL_FINAL_WIRE_GRACE_SECS` so the browser can receive this outcome before its own
fallback closes. A configured 300-second decode budget therefore advertises
320 seconds. The independent maximum session-duration cap can end the session
earlier. Transport cancellation abandons remaining audio instead of starting
another final decode during cleanup.

**Language.** Local recognition defaults to `auto`, allowing the multilingual
model to detect the spoken language. `SttConfig.language_code` keeps that stored
preference through provider changes and unrelated configuration saves, including
theme changes. Apple and Transcribe require an explicit locale, so their batch and
streaming calls and the STT settings response use `effective_language_code`, which
resolves `auto` to `en-US` for them. Switching back to local restores
automatic detection. Explicit choices such as `en-US` and `zh-CN` remain unchanged
in both storage and recognition. The picker offers `auto` for the local provider
("Detect language automatically") and for a registered one ("Auto"): what an unset
language means there is that provider's to decide, so the response serves the stored
`auto` rather than a locale nobody chose (`core_stt_settings._offers_auto`).

**The final.** One decode of the entire buffer but a long quiet ahead of the speech, so
the text that reaches the message box has the full context the model would have had if it had never been
streamed, followed by `filter_hallucinations`. Partials are fast and approximate
on purpose; the final is the accurate one.

**The final begins in the pause.** The detector waits `stt.silence_ms` before it calls an
utterance over, and most pauses that get past a phrase's are that end. So while an
endpointer runs (semantic endpointing, or `?endpoint=vad`), a pause of `PHRASE_SILENCE_MS`
commits a phrase of `MIN_COMMIT_SECS` as before, so live text does not wait, and one of
`EARLY_SILENCE_MS` starts the final's decode of the whole utterance
(`LocalSession._decode_early`). Its text takes the place of the committed one. When the
utterance ends, or `stop` comes, with nothing said since, that text is the final: it is there
when both the wait and the decode are over, where a decode begun at the end came after the
wait. So it gains the time of a decode that fits into the pause, and little where a decode
takes longer than that.

A voice that falls at the end of a sentence goes under the detector's margin before it is
done, and a decode that misses that end gives another last word. So the decode starts later
than a phrase is committed, and only where the loud part of the speech stands
`EARLY_RISE_DB` above the room (`LocalSession._stands_out`): in a room that is nearly as loud
as the voice the final is decoded at the end, as without all this.

Nothing was said since when `Endpointer.speech_end_sample`, the place of the newest speech
frame, has not moved, and the quiet behind that decode holds no soft word the detector
missed (`_rises`, as ahead of the speech; the whole pause tells what the room is, and a word
of which the decode heard only the start is missed too).
Otherwise the final is decoded as before. That the decode heard no words is an answer too
(`""`), and is not asked again: whisper makes some up for a cough. Only one that failed or was
taken back gives none (`None`). It is taken back as soon as the speaker goes on. The transport tells
the session how far the received speech goes (`LocalSession.note_speech`, from the VAD at
receipt above), and both places are compared as places in the stream, because receipt runs
ahead of the decoder and the next utterance leaves a slow decode of this one alone. A
`stop` does not abort it, since the final needs its text; a final or the decode of another
session does. There is one try for each pause, and none while audio is queued or for an
utterance over `MAX_EARLY_DECODE_SECS` without the quiet ahead of it, which would take several
windows of the recogniser in each pause. Where no endpointer runs (plain dictation, a meeting) nothing tells the
session what is received, and its decodes are as before.
`test/test_stt_session_early_decode.py` pins this.

**Quiet ahead of the speech.** An utterance's buffer starts where the last one ended, so
in a session that stays open it can begin with a minute of a quiet room. With `auto`,
whisper picks the language from the start of the buffer (after a sized preview it hears
about the first 10 s of it, `PREVIEW_AUDIO_CTX_FLOOR`), and it invents words for quiet:
a Chinese or English sentence said 20 s into the buffer came out in another language or
made up. So once the detector hears speech, each long stretch of quiet before it
(`Endpointer.speech_start_sample`) is left out of the final and of
the utterance's first phrase, which live text decodes (`stt.session._long_quiet`). One that is shorter than
`MIN_LEADING_QUIET_SECS` stays, so a dictation after a pause is decoded as
recorded. A lost word is worse than a wrong language, so what may be one is no quiet: the
frames that are either evidence of speech described below (`_rises`), with
the room measured on that part alone and exact zeros counted as quiet. So a soft first word
is kept whatever is louder after it, also between the zeros of a noise gate, with
`LEAD_IN_SECS` on both sides of it, as before the speech. A knock, or the noise suppression of a browser,
which lets more of a plain room through as the microphone opens and now and then after that, looks the
same: it stays, and the quiet on both sides of it does not. Nothing is
left out when the detector heard no speech, or in the batch path. Audio positions
(`audio_end_sample`) count every sample, the quiet included.
`test/test_stt_session_leading_quiet.py` pins this. The accepted residual is a room with such a sound
every few seconds, or a microphone that gives exact zeros for a tenth of the quiet: that is
decoded too, and the language can still come out wrong. A voice that
never rises `SUSTAINED_RISE_DB` above the room counts as quiet, as it does below.

Room tone left after a pause clears the digital-silence floor, so it is decoded, and
whisper turns it into a lone "you" or "Thank you". So a later utterance (one after a
final in the same session) whose detector never latched speech, and whose whole final
is one of those fillers (`stt.session._SILENCE_FILLERS`), yields an empty final. The
rule needs all three conditions. A short word after a noise-gated pause can also fail
to latch the detector, so any other text is kept; a filler the detector heard spoken,
or one in a session's first utterance, is kept too. The accepted residual is a lone
filler really said after a noise-gated pause. `test/test_stt_session.py` pins each
condition.

A recording with nothing said in it at all, quiet-room noise near -60 dBFS for many
seconds, clears the same floor, and whisper turns it into an invented sentence of any
length, so no text rule can catch it. So before the final decode of any utterance,
the first too, whose detector never latched speech, `stt.session._holds_speech`
judges the audio itself: its quiet floor is the 10th percentile of the energies of
every frame but exact zeros, so a microphone warming up does not stand in for the room,
and the faint background of a low-gain one, below `ABSOLUTE_SILENCE_DB`, still does.
The recording holds speech when `MIN_SPEECH_EVIDENCE_FRAMES` frames clear that floor,
held no lower than `ABSOLUTE_SILENCE_DB`, by `SPEECH_MARGIN_DB`, or as many in a row are
above `ABSOLUTE_SILENCE_DB` and clear the floor itself by the lower `SUSTAINED_RISE_DB`.
The second rule keeps a quiet word that never reaches the detector's margin; steady
noise does not stay that far above its own floor. Under `MIN_DECODE_SECS` of nonzero
frames may be nothing but a word between noise-gated zeros, which would be its own
floor, so there the first rule uses the percentile of every frame. If neither rule
holds, the final is empty and no decode runs. The floor is the whole recording's, not
the streaming detector's, so a word too short to latch the detector, or one whose first
frame seeded its floor, still has frames above it. One click is a single frame and does
not count. A recording under `MIN_DECODE_SECS` is always decoded, since too few frames
tell a floor from a word. The accepted residual is speech with no quieter frame in
it at all, such as a hum that starts with the recording and is held to its end, and
a word that rises less than `SUSTAINED_RISE_DB` above the room. Noise that swells,
such as deep rumble, can still pass and be decoded.

Both batch and final recognition retry an empty decode only when the resident
model key changed. Silence does not pay for the same inference twice; all-zero
batch recordings skip model loading and inference entirely.

Cancelling a decode sets its native abort callback and holds the decode lock for
at most `_ABORT_GRACE_SECS` while the worker settles. A worker that ignores abort
loses its resident context before the lock is released, so another request cannot
enter the same native state concurrently. This also applies to cancellation during
timeout cleanup. Cancelling an asyncio task alone cannot terminate a native thread.
Until a retired worker finishes, model preparation refuses a retry rather than
allocating a second set of weights alongside the stuck context. Prewarming a model
that has already completed inference also skips the throwaway silence decode;
eviction clears that warm state so the next load can warm again.
The cold throwaway decode is superseding, so a real audio request invalidates
prewarm work already in flight and can proceed as soon as native abort completes.
This priority applies to prewarm only; final transcripts remain non-superseding.

**A failed decode is not silence, and the engine no longer says it is.** whisper.cpp
reports a failure through `whisper_full`'s return code and pywhispercpp discards it:
`Model._transcribe` calls the binding as a bare statement, then reads
`whisper_full_n_segments`, which is 0 after a failed encode — so `transcribe` answers
the empty list for a failure and the empty list for a quiet room, with the difference
visible only in whisper.cpp's own stderr (`whisper_full_with_state: failed to encode`).
`stt.engine` therefore reads that status itself, from the same extension module the
library calls, and `WhisperEngine.decode` RAISES `engine.DecodeFailed` carrying
`stt_decode_failed` for a native failure, an exception out of the call, or a decode
that outran `DEFAULT_TIMEOUT_SECS`. It returns `None` for the three non-events a
caller already handles: no resident model, a request that was superseded or taken back, and
an `expect` mismatch. So `""` means nothing was heard and nothing else.

`LocalSession` splits the two failure classes by what the user keeps. A FINAL decode
failure becomes an `error` event carrying that code, which the transport relays as an
`error` frame before closing; a partial or a phrase-commit failure is logged and
skipped, because the next partial is moments away and one bad decode must not end a
session the speaker is still talking into. A final failure must retain its error
code: treating it as an empty transcript would retract the partial and discard
the utterance with nothing on screen to explain the failure.
`transcribe_pcm` reports the same code through the `Availability` it already returns,
so the batch path names the reason rather than reporting a memo it could not hear.

The detector, not the client, normally ends an UTTERANCE: `feed()` returns the
final, drops that utterance's audio and committed text, and installs a fresh
`Endpointer` for the next one.

**The chunk that ends an utterance is split, not filed whole.** A client chunk can contain both the silence that ends one utterance and speech that starts the next. `Endpointer.push` stops at the frame that closed the utterance and returns
everything after it as `VadUpdate.pending`; `feed()` buffers only the head, finalises,
and then seeds the re-armed buffer and detector with that tail. A large frame can
contain multiple endpoints; the session repeats this split until all have been
finalised, preserving every sample in either a final or the live tail. Filing the chunk whole
attributed resumed speech to the utterance that just closed, where it sits behind a
hangover of silence and contributes nothing, and clipped that word's onset off the
utterance it belongs to. `pending` is empty unless `ended`, because otherwise it would
be the sub-frame carry `push` retains internally and a caller re-feeding it would
duplicate audio. It does **not** end the session, and
`LocalSession.ended` is not set — only a client `stop`, a close, or the session
audio ceiling does that. A session spans many utterances here exactly as it does on
`apple` and `transcribe`, and `useStreamingStt` accumulates finals rather than treating the first as the end. Ending the socket on a recognizer utterance would make continuous transcription stop after the first pause.

An utterance finishing is also a different event from the `endpoint` frame (a
judgment about whether the finished text is a complete request). The transport
skips `finish()` entirely on a session with no deliverable transcript, whose client
went away, or whose socket is closed. That is not tidiness: `finish()` is a decode
of the whole tail, real work on the shared model that a live session behind this one
would queue behind. It is gated on `LocalSession.has_pending_audio` rather than on
"a final was already sent", because over a multi-utterance session both are true at
once and reading the latter discarded whatever was said after the last detected
pause. The endpointer is closed AFTER the final, because the final is the one
segment its judgment is about.

**Residency.** The model is loaded once and reused, removing repeated model-load
cost. Decode latency still depends on the chosen model, hardware, competing work,
and the acceleration actually compiled into the installed runtime. Having a GPU
does not establish that the recognizer uses it; a CPU-only runtime can make a large
model much slower than real time even after warming. Streaming cadence is a limit
on cosmetic work, not a real-time performance guarantee. `stt.idle_evict_secs`
releases weights after a quiet spell to bound resident memory. The idle sweep does
not know about live sessions; a session's next cosmetic decode that finds NOTHING
resident starts loading them again in the background (`LocalSession._reload_if_released`,
`restore_only`: never over another caller's model, never fetching a missing file), and
cosmetic decodes skip until it lands. A failed one waits for the next utterance. Decodes run on
`executors.stt_executor()` and hold `WhisperEngine._decode_lock`: `whisper_full`
mutates the context, so two concurrent decodes on one context corrupt each other,
and a superseded partial aborts rather than queueing.

**Boot prewarm.** `dashboard.server._stt_startup_prewarm` loads and warms the model
in the background a few seconds after boot, on a host that has dictated recently (see
below), so the first dictation of a gateway's life does not pay the cold start. Triggering only on the browser's pointer-down is
too late: the digest verification and the native load sit in front of the first
utterance's own decode, so a user who says a short phrase and stops is still waiting
on them after they have finished speaking. It is registered beside the idle sweep and
cancelled with it at shutdown.

It removes the hash and the load, NOT the decode, which happens either way. Measured
on a 32-core aarch64 CPU build (11 s clip, time from "ready to decode" to "transcript
in hand"): `base` 1.36 s -> 0.66 s, `small` 4.39 s -> 2.44 s, `large-v3-turbo`
15.47 s -> 13.59 s. The saving is dominated by the digest check, which scales with
model size and page-cache state -- the same 1.6 GB model hashed in 1.14 s warm and
5.48 s cold -- so several seconds is the upper bound on a cold host. The first
decode's graph allocation is negligible on a CPU build (30-40 ms, the gap between the
first and second decode after a load). On macOS it is not: a reviewer measured
`ggml_metal_library_init` at 6.364 s on a host whose Metal library cache was cold, and
0.018 s on every run after, because the OS caches the compiled library. Boot prewarm
covers that once-per-machine cost, which makes it worth more on a Mac than the aarch64
figures suggest rather than less.

It runs only on a host that dictates. whisper.cpp reads the weights into one
anonymous native buffer rather than mmapping them, so a boot warm of `large-v3-turbo`
held ~1.6 GB for `idle_evict_secs` on every launch, the largest single mapping in the
gateway's startup peak, whether or not anyone spoke. A model file on disk only proves
a download once happened. So every real decode (any kind but the prewarm's own
throwaway, `KIND_PREWARM`) touches the empty marker `models/whisper/.last-decode`,
at most once an hour per process: `stt.models.claim_usage_stamp` decides on the loop
with no I/O and `write_usage_marker` runs in a worker thread as a detached task the
decode does not await, so a stalled filesystem can neither freeze the loop nor hold a
finished transcript past the final's deadline. The boot
prewarm requires `stt.models.used_within(_STT_BOOT_PREWARM_RECENT_USE_SECS)` (14 days)
after the presence gate. The window is a recency test, not "ever decoded", so a host
that tried dictation once and stopped does not pay the block on every boot for good;
the hourly throttle keeps the marker's mtime current without a write per partial. The
cost is a cold first dictation after a quiet spell, and on every host's first boot after
upgrading, when no marker exists yet: that dictation pays the load via the pointer-down
prewarm, as every host did before the boot warm existed, and its decode writes the
marker so the next boot warms again. A models directory the gateway cannot write never
gets a marker, so that host never boot-warms; stamping is best-effort and never raises.

**A fixture is evidence too, and a wrong one is worse than none.** The capture
harness answered `/api/stt/status` with `size_mb` where the payload's field is
`size_bytes`, so `fmtBytes` saw `undefined` and rendered its non-finite answer: every
screenshot showed the model picker as `base (—)`. A reviewer's blind reader read that
as "something failed to fill in" and was right about the picture and wrong about the
product, which is the worst shape a review can take -- a real defect reported against
code that does not have it, and a fixture that could have hidden a real one just as
easily. Fixture keys are payload keys; the field name is the contract.

**The badge has four states and this repository's hosts only produce one.** `cpu` is
what every published bundle links, so `metal`, `cuda`, `coreml` (encoder-only) and
`unknown` are reachable only by mocking the status payload, and the harness takes the
state from an environment variable for exactly that. The accelerated stills also carry
a second fact worth seeing: the slow-model warning under the picker DISAPPEARS on an
accelerated build, because `large-v3-turbo` is not slow there.

**UI evidence is attached, never committed by anyone who can attach.** `gh pr edit
--attach` rewrites a local path into a permanent `user-attachments` URL, which is what
`docs/ci/ci-and-reviews.md` prescribes and what the review lanes read. Two wrong
answers were tried first and are worth naming: force-adding the files into
`temp-screenshots/` puts binaries in this repository's history forever past a
`.gitignore` rule that exists to prevent exactly that -- the force-add is reserved for
a fork contributor whom GitHub's upload endpoint refuses, never for this repository's
own agents (kirocrew-prepare-pr's `references/rationale.md` records the exception and its
merge-time cost) -- and hosting them on a side branch leaves the evidence outside the
PR with no tie to its head, which the design lane rejects as unevaluable. For an
author with write access the attachment path is the only one that satisfies both.

Four restraints, each with a test, because a task on every boot has more ways to do
harm than good:

- It NEVER downloads. Only an already-present model is warmed (`is_present` is
  checked first), so a gateway cannot spend a user's bandwidth on 1.6 GB because it
  restarted. The first-run download stays an explicit `POST /api/stt/prepare`.
- It does not run when `stt.enabled` is false or the provider is not `local`, and in
  those cases it does not even IMPORT the recognizer -- that import pulls numpy and
  the native binding, measured at 169 ms.
- It does not block boot and does not run on the event loop: the delay plus
  `asyncio.to_thread` for the import, exactly as the idle sweep does it.
- It does not run when memory is short: `subagent._gateway_available_memory_gb` must report at
  least twice the model's size, and a reading that could not be taken is treated as
  "do not speculate". Even when the model fits, the boot prewarm skips loading
  if available memory is at or below the tight line from `resource_status.resolve_memory_lines`.
  When the tight line is disabled, the critical line applies instead. These lines
  include percentage scaling for default thresholds. Disabling both lines leaves
  the model-size and unreadable-memory checks in place.

  `large-v3-turbo` measured 1861 MB resident on a reviewer's Mac,
  and a desktop install restarts the gateway with the app -- so without this an 8 GB
  machine pays that per launch for `idle_evict_secs` whether or not its owner dictates.
  The pointer-down prewarm still covers the case.

  The reading is cgroup-CLAMPED rather than the host's `MemAvailable`, which is the
  one that matters in a container: `/proc/meminfo` reports the HOST there, so a 1.6 GB
  model clears a host-wide check and is then OOM-killed against the cgroup limit, and
  because this step runs on every boot that is a crash loop no config change escapes.
  `subagent._gateway_available_memory_gb` takes the minimum of the host reading and the
  tightest visible headroom of this process's whole cgroup ancestry on every platform
  (the model loads in-process, so a pod unit's `MemoryMax` counts), so it answers the
  question this gate is asking without a second implementation.
- It cannot fail the gateway. Every reason it gives up -- no model, no recognizer, a
  load that timed out -- is a state the gateway is expected to run in, so its
  done-callback consumes the exception rather than re-raising the way the sweep's
  deliberately does.

**"Cannot fail the gateway" has one exception the Python side cannot catch, and the
preflight below exists for it.** `SIGILL` inside the native load is a process signal,
not an exception: it ends the gateway from whichever thread it lands on. Before the
preflight, a `pywhispercpp` build compiled with AVX-512 on a Broadwell Xeon that has
none died on every boot's prewarm, the supervisor restarted it, and the loop ran every
15-25 s until the operator changed `stt.provider` from outside the process. The prewarm asks `probe` like
every other caller, and `probe` refuses before anything is loaded.

### Native preflight and the load fuse

`src/kiro_crew/stt/preflight.py`, consulted by `stt.engine.probe` BEFORE the in-process
`import pywhispercpp.model` (that import dlopens the extension and runs its static
initialisers, which on an incompatible build can be the first thing that faults) and
therefore by every surface that asks whether local recognition can run
(the boot prewarm, a live session's `ensure_loaded`, `GET /api/stt/status`,
`kirocrew doctor`). It imports neither numpy nor the binding.

| Mechanism | What it checks | Refusal code |
|---|---|---|
| Subprocess probe | A child interpreter (`sys.executable -I -S -c <constant> <extension path>` -- `-S` because `-I` alone still imports `site`, which executes every `.pth` in the venv's site-packages inside a child that is unsandboxed on purpose, and the child loads by explicit path so it never needed `site`; cwd pinned to the interpreter prefix, environment reduced to a fixed allow-list, and the child zeroes its own `RLIMIT_CORE` before the load so its expected death writes no core file) loads the exact `_pywhispercpp` file the parent's `binary_identity()` resolved -- by path, because `-I` hides a user-site install from the child and the two processes must judge the same binary -- and runs its `whisper_print_system_info()`, the one call that both runs `ggml_cpu_init` (the first native code an incompatible build faults in) and reports the instruction sets the build was compiled for. A child killed by `SIGILL` (or Windows `STATUS_ILLEGAL_INSTRUCTION`) is a refusal; a surviving child's feature list is compared with the host's `/proc/cpuinfo` flags (Linux only; x86-64 through `embeddings._linux_x86_64_cpu_flags` and AArch64 through `embeddings._linux_aarch64_cpu_features` (the `Features` reader the Linux arm64 dotprod lib choice also uses), one cpuinfo parser per architecture; unknown elsewhere -- including 32-bit ARM, whose kernel spells `neon` where AArch64 spells `asimd` -- and an unknown host is never refused on) so a build that declares `AVX512` is refused on a host without `avx512f` even if the probe executed no such instruction. Cached per installed binary (path, size, mtime), so a reinstall is probed afresh and nothing is probed twice | `stt_unsupported_cpu`; any other fatal signal `stt_native_probe_crashed` |
| Load marker | `_build_model_fused`, on the WORKER THREAD, writes `<models dir>/.load-in-progress.json` (via `atomic_write`, so no predictable temp name a sandboxed agent could pre-plant as a symlink; a per-process random token, the pid for a human, model path, binary identity) immediately before `_build_model` and clears it in a `finally` around it -- the marker is filesystem I/O and the loop neither writes nor clears it -- so every outcome in which the call RETURNED -- success, a Python exception, a load that outlived its timeout -- clears it, including a shutdown that has already closed the event loop (a loop done-callback would not run then, and a routine restart mid-prewarm would trip the fuse). Identity is the token, not the pid: the marker outlives the process on the models directory and a replacement container in a fresh PID namespace lands on the same low pid. A marker from another process naming the binary installed now means the last load never returned, and `probe` refuses. A marker naming a binary that is gone, or one that cannot be read, is ignored and LEFT IN PLACE: the inspector only reads, because the path is shared and an unlink here could erase another process's live fuse mid-load; the next arm's `atomic_write` replaces it whole. The read itself is bounded (`_read_marker_bounded`: `O_NOFOLLOW|O_NONBLOCK`, `fstat` must show a regular file of at most `_MARKER_MAX_BYTES` = 4 KiB, judged before a byte is read), because the name is fixed in a directory a sandboxed agent can write and the read runs on every availability check -- a planted symlink, FIFO or multi-GB file is ignored like garbage | `stt_load_crashed` |

The subprocess probe answers a deterministic property of the (binary, CPU) pair and
costs one interpreter start per binary. An import failure, a timeout, or a child that could not be started at all (interpreter gone, fork refused) is
INCONCLUSIVE, not a refusal: the engine's own import step reports the loader's message,
which is more use than anything the child could add, and a slow host is not a broken
one. The feature-to-flag table is closed: a build feature the table does not name is
reported but never refused on, because a wrong entry there would refuse a working host.

The fuse is a fuse, not a retry policy. It trips once and stays tripped until the
binary changes or the marker is removed by hand, and the refusal names the file. The
alternative -- consuming the marker on the boot that reads it -- turns a crash loop into
an alternating one. A gateway killed from outside mid-load (`SIGKILL`, power loss)
trips it too; that is the false positive, and it is accepted because a load takes
0.1-7 s and the message says exactly what to do.

The fuse must arm or the load does not run. `write_load_marker` raises `LoadMarkerError`
(an `OSError`; the code is `stt_import_failed`, for the user's own model file too) when
the models directory will not take the marker (read-only, full), and the raise happens
BEFORE the native call, so `ensure_loaded` reports it as a failed load naming the path
and the gateway stays up with speech unavailable. The alternative -- a best-effort
marker that lets the load proceed unguarded -- would mean a load that kills the
process leaves nothing behind and the next boot repeats it, which is exactly the loop
the fuse exists to break; a directory that cannot take a small file cannot take the
model download either, so the cost falls only on a host that already could not use
speech.

`WhisperEngine.capabilities()` reads the build only through the same verdict, never in
the gateway process: reading the build is itself a native call, and it holds the GIL
until it returns, so a stall there (Metal device init on macOS) would freeze every
thread past every timeout. The acceleration block is parsed from the child's copy of
the feature string; a refused host, or a child that timed out or exited with an error,
leaves that copy empty and reads `unknown`.

**Deliberately not a worker process.** Running the recogniser in its own process would
also survive a fault mid-decode, but it means shipping PCM frames, partial results and
abort signals over IPC for every utterance and holding the model's memory in a second
process. The fault this exists for is deterministic per (binary, CPU) pair and
therefore answerable before the first load; the redesign is out of proportion to it.
The three codes join the engine's availability vocabulary (`stt.engine` re-exports
them) and the browser's `UNAVAILABLE_CODE_KEY` has a sentence for each.

It also passes `stt.idle_evict_secs`, `stt.timeout_secs` and `stt.threads` when it
first reaches `shared_engine`, because that function is a process singleton whose bounds are set by
its first caller; booting without them would leave the module defaults in force.

**The section label is the backend name.** Easy to get backwards, and getting it
backwards inverts the answer on two of the three shipped platforms. Upstream builds
`whisper_print_system_info()` by walking the ggml backend registry and printing each
registry's NAME as a section label, then that registry's own features as `KEY = VALUE`
pairs. So `VITISAI`, `COREML` and `OPENVINO` are the only genuine backend flags; CUDA,
Vulkan, Metal, ROCm, SYCL and BLAS appear only as labels, and CUDA's own flags are
`ARCHS` / `USE_GRAPHS`. There is no `CUDA = 1` token in any build's output.

The first version of `stt/capabilities.py` flattened the labels away as noise, which
made `detect()` report every Mac (`MTL :`) and every CUDA or Vulkan build as CPU-only
-- the exact failure this module exists to prevent, in the unsafe direction, on the
platforms where acceleration matters most. Two reviewers caught it on real hardware,
one measuring `large-v3-turbo` at RTF 0.070 over Metal on a machine the panel was
warning could not keep up with speech. The fixtures were the reason the suite stayed
green: they synthesized `CUDA = 1` and `METAL = 1` tokens inside the `CPU :` section, a
shape no build emits, so they pinned the assumption rather than the format. Every
fixture is now a verbatim capture, and one test asserts those tokens are ABSENT so a
future fixture cannot drift back.

Apple is the reason label matching is a table of accepted spellings: its Metal registry
shortens to `MTL`, and its BLAS appears as the CPU-registry feature `ACCELERATE` rather
than a `BLAS :` section.

A caveat the module cannot fix: this string is COMPILE-TIME information. Which backend a
load actually uses is stated only by the loader's own `using <name> backend` lines,
reachable through `whisper_log_set` during a load. What is reported is therefore "what
was linked", not "what ran".

**Which acceleration is actually present.** `stt.capabilities` answers this by
parsing `whisper_print_system_info()`, which is produced BY the compiled artifact
and lists the backends linked into it. Nothing else is evidence:
`whisper_context_default_params()` returns `use_gpu=True` and `flash_attn=True` on
a CPU-only wheel (measured on the packaged `pywhispercpp` for linux-aarch64), so
those fields report the request rather than the grant. The published wheels are
described upstream as CPU-only builds, with CUDA, Vulkan, CoreML and OpenBLAS each
requiring a different source build, so "has a GPU, uses the GPU" is a common false
inference rather than an edge case. A build that cannot be interrogated reports
`unknown` and `accelerated: false`: the module never guesses, because a guess here
tells a user to stop expecting a speedup they are not getting.

**There is deliberately no `stt.local_backend` key.** No load path could honour one:
the build links the backend it links, so a key naming `cuda` on a CPU-only build
would change nothing except a status line about itself. `detect()` and the badge
report the backend the build actually links instead.

Installing acceleration is a packaging problem (the published wheel links none), and
a config key cannot solve it. If backend selection ever becomes real it needs a
loader that acts on it, which is a different change.

**Decode cost is a fixed floor plus a small marginal term.** whisper.cpp pads every
decode into a fixed analysis window, so the cost of a decode is dominated by a
constant rather than by the length of the audio. Measured with `base` on a 32-core
aarch64 CPU build: 0.5 s of audio in 0.82 s, 2 s in 0.86 s, 8 s in 1.29 s, 11 s in
1.65 s -- about 0.78 s fixed plus 0.08 s per audio-second. Two consequences that
matter for anyone tuning this path:

- The real-time factor of one model on one host spans 1.64 to 0.15 depending only
  on how much audio it was handed, so RTF is a reporting figure and cannot be used
  as a multiplier to project a decode's cost. The previous decode's absolute wall
  time is the honest predictor.
- `stt.partial_interval_ms`'s 400 ms default is below that floor, so on a CPU build
  the cadence is bounded by inference rather than by the setting. The interval is
  measured from the END of a decode, which bounds the queue but not the share of the
  machine cosmetic work takes.

**Display-only decodes encode a sized window.** The floor is the encoder working
through all 1500 frames (30 s) of its window whatever the audio's length.
`WhisperEngine.decode(sized_window=True)` sets whisper.cpp's `audio_ctx` to
`engine.preview_audio_ctx()` frames for that one call, and restores the shared params
before the next. That is the clip plus a 2 s margin at 50 frames per second, rounded
up to 64, and never under `PREVIEW_AUDIO_CTX_FLOOR` (512).
- The session asks for it on its partials and phrase commits, and never on a final.
  A sized window can change punctuation or an unsettled word, which a preview the
  final replaces can afford and the text the user keeps cannot. One path keeps a
  preview: when the socket closes before the final arrives, `useStreamingStt`
  delivers the last partial as recovered text, so that text was decoded with a
  sized window. It was an approximate preview at the full window too.
- The floor is measured, not assumed. With `base`, a window under 448 frames sent
  some 1 s clips into whisper.cpp's temperature fallback: 2.5 s against 0.36 s at the
  full window. A window shorter than the clip truncates it. At the floor, across
  four voices and every phrase length from 1 s to 8 s on a 16-thread x86-64 CPU
  build, the sized decodes spent 2.5x less CPU and wall time than the full window.
- Per second of speech the saving is smaller, because the partial interval starts
  when a decode ends: a faster decode buys more previews, not only idle time. A
  54 s talk streamed through `LocalSession` in real time on that build ran 81
  decodes at a 242 ms median and 6.8 cores on average, against 64 decodes at
  507 ms and 9.4 cores at the full window.
- Because `MAX_PHRASE_SECS` is 8 s, every partial lands on the floor in practice.
- The first sized decode after a full one costs about a full decode, because
  whisper.cpp re-reserves the encoder graph for the new width.
- `WhisperEngine._note_window_cost` keeps the most recent full-window decode as a
  reference. It stops sizing for the rest of the loaded model's life after
  `PREVIEW_WINDOW_MAX_STRIKES` (3) sized decodes IN A ROW took more than
  `PREVIEW_WINDOW_SLOWDOWN` (2x) that reference, and logs it. The threshold is
  the failure, not noise: a looping sized decode took 7-21x the full window,
  while load moves a preview by tens of percent. The prewarm, a second of
  silence, can be the first reference, so a session with no final yet still has
  one. An aborted decode records nothing, because its early
  unwind would understate the reference. It identifies the loaded model by a
  WEAK reference: a context is freed when its last strong reference goes, so a
  strong one would keep evicted or replaced weights resident.
- The `Model.transcribe` fallback path always decodes at the full window, because
  pywhispercpp stores any parameter passed there on the params object for good. So
  does a binding whose params carry no `audio_ctx`: setting it there would fail
  every preview, and the breaker only reacts to slow decodes.

**The Voice panel's shape follows from that.** Two duration pickers were retired from
Settings -> Voice as a consequence of the paragraph above, not as a matter of taste:
`stt.partial_interval_ms` asked a user to choose a cadence the recogniser cannot
honour on any CPU build, and `stt.silence_ms` asked them to tell 700 ms from 750 ms by
feel. Both keys are still read from `config.json`, so an operator who has measured
their own pauses loses nothing; only the pickers are gone, because a dial nobody can
aim is worse than no dial. What a user actually reaches for when dictation cuts them
off is `stt.endpointing`, which is the behaviour those milliseconds were tuning.

The panel now keeps six decisions on its surface (enabled, microphone, provider,
model, language, transcript polish) and puts everything else behind a disclosure,
with the key binding behind a second one inside it. The acceleration rides on the
Status row rather than in a section of its own, and the decode-thread count and the
last decode's cost sit in the tip beside it: they answer "why is it slow", which is a
question a user goes looking for, so they do not need permanent space.
`test/SttSettings.surface.test.tsx` pins that shape, because a regression here does
not throw -- it quietly puts a knob back on the surface.

**Where the streaming time actually goes.** Measured streaming an 11 s clip in real
time through the full session on the same host: with `base`, 7 partials costing
4.1 s and 5 phrase commits costing 2.9 s, against a 1.65 s final -- cosmetic and
phrase-commit inference together are roughly 4x the cost of the text the user keeps.
With `large-v3-turbo` the same clip costs 40 s of partials and 68 s of phrase
commits, and the session finishes ~138 s behind real time. Phrase commits, whose
text is RETAINED and which are therefore not cosmetic, are the larger share in both
cases. Any future attempt to reduce streaming cost should start there rather than at
the partial cadence.

`stt.engine`'s docstring carries the two properties that make this safe inside
the gateway process: whisper.cpp releases the GIL for the duration of a decode,
and it writes nothing to stdout with `print_progress=False` and
`print_realtime=False`. The second matters because the MCP servers import this
module and their stdout *is* their protocol. Neither argument may be removed.
stderr is not quiet, so no test may assert it empty.

`redirect_whispercpp_logs_to` stays at its `False` default. Its binding governs stderr rather than the log callback, and `None` redirects process-wide fd 2 during model loading, silencing unrelated threads while leaving stdout behavior unchanged.

## Muting a dictation

A recording can be muted and unmuted without ending it, from the button on the
recording strip or the dictation panel, or with the rebindable
`toggle-dictation-mute` chord (Alt+Shift+Q, Control+Shift+M on macOS). The macOS
chord has no Option in it because the default push-to-talk key there is a bare
right Option, and pressing that during a recording stops it. The chord
broadcasts `dictation-mute-toggle` (`website/src/lib/dictationMute.ts`), and only
the composer that owns the live recording acts on it.

Push-to-talk can also be set to a lone modifier the mute chord uses (either Alt
or Right Shift with the default Alt+Shift+Q; Right Control or Right Shift with
the macOS default). The chord then begins with the push-to-talk key going down
by itself, which during a recording is the stop. For those bindings only,
`usePushToTalk` waits for the key's release before stopping: released alone it
stops the recording, joined by another key it is a chord and the recording
carries on. `pttKeyCouldStartMuteChord` reads the chord as the user has it
bound, so a rebind moves the rule with it. Every other binding still stops on
the press.

The key opens capture when it goes down, before the press is known to be
dictation. A capture that fails while its press is still undecided holds back
its error and its stopped sound (`holdReports` on `useVoiceInput`'s `start`).
A press that becomes a hold, or a tap that turns dictation on, reports them
(`VoiceControls.confirm`); a press discarded first (another key joins it, as
Option+Left Arrow does; a hold-only tap; focus loss) drops them with its capture.

The microphone stays open while muted. Releasing it would mean re-acquiring the
device on unmute, which is slow and can prompt for permission again.

- **Streaming.** The track is disabled and every frame read while muted goes out
  as zeros of the same length (`useStreamingStt.setMuted`). Frames keep flowing
  because Amazon Transcribe ends a stream that has had no audio for 15 seconds.
  Zeroing on the page, not only disabling the track, means a frame still holding
  sound from before the press, or a browser that ignores `enabled`, sends nothing.
  An `endpoint` frame is ignored while muted, so the silence cannot be judged a
  finished request and sent.
- **Batch.** The `MediaRecorder` pauses, so the muted stretch is left out of the
  file instead of reaching the transcriber as silence. A paused recorder is still
  a live microphone, so stop and cancel treat any state but `inactive` as one.

A mute that cannot be confirmed (no audio track, or the recorder refusing to
pause) stops the recording instead. The timer keeps counting, the level meter
reads zero, and a screen lock while muted still stops the recording as a draft.
A device switched to mid-dictation starts muted if the old one was. The mute ends
with the recording.

## Sending on a deliberate stop

`stt.submit_on_release`, off by default, sends the message when the person
deliberately stops dictating. It is a browser-side behaviour: the gateway only
stores the flag and serves it with the STT config, so a change applies to the
next recording without a restart. It is independent of `stt.endpointing` and
works on every provider, streaming or batch.

A stop may carry the `StopIntent` `'finish'` (`website/src/lib/pttSession.ts`),
and only a `'finish'` stop can send. The push-to-talk key's release, a press
that ends a running capture (the key, the mic, or the hold bar pressed to end a
capture started elsewhere), the hold bar's release, the release of a
message-box hold at the spot it was held on, and a mic click are
`'finish'`. Keeping a draft is a stop with no intent: Shift still down at the
key's release, pressed during a hold, or added to the press that stops a
running capture (setting on only), and Shift-click on the mic. Shift is ignored
for a binding that already uses it. On the touch hold bar, sliding sideways
past `DRAFT_THRESHOLD_PX` arms keep-as-draft and sliding up still arms cancel,
which wins when both are crossed. Both are armed until the release and read
from the release position. The hard cap, blur, a hidden page, `pointercancel`,
an orphaned startup and unmount also stop with no intent, and Esc, slide-up
cancel and a message-box hold that moves `CANCEL_MOVE_PX` or gets a
`pointercancel` discard, so none of them send.

With the setting off, a plain hold-bar release only transcribes. With
`stt.slide_to_send` also on (off by default, so the single slide-up-to-cancel
stays unless the person opts in), the bar's up zone splits: sliding up and
also right by `SEND_SIDE_PX` arms send, and any other upward slide still arms
cancel. `stt.slide_to_send` has no effect while `stt.submit_on_release` is on. Its release stops with the
`StopIntent` `'send'`, which sends whatever the setting says. Like a
`'finish'` under the setting, it goes through the host's auto-submit and so
takes the composer's default busy decision: it steers a running turn where
Send would, and the cue and bar say "steer" then. Only a hold can send; a tap
that ends in the zone still discards.

`useComposerVoice` arms one pending release at a `'send'` stop, or a `'finish'`
stop under the setting, over a live
capture that no send has already ended. It sends once, through the host's
auto-submit, after capture, drain, transcription and any polish have settled.
It keeps the draft instead when the transcript is empty or failed, when the
person typed in the composer at any point in the capture or its drain (an
edit a later partial took over included), when the chat changed or the
transcript was delivered off screen, or when a new capture started. Any send, including an endpoint verdict before the
release, clears the pending release, and endpoint verdicts are already ignored
after a manual stop, so the two routes cannot both send.

## Tidying a finished transcript

`stt.polish` (default **false**) hands a FINISHED transcript to a fast model for
punctuation and capitalisation -- never words, and never where they divide. It is off by default because it is the one part of the local
provider that sends anything off the machine: the TEXT leaves, the audio never does.
The switch is the consent, so `POST /api/stt/polish` refuses with 403
`stt_polish_disabled` when it is off rather than quietly passing the transcript
through -- a setting that is honoured only sometimes is a decoration.
Polish runs only in the chat composer (`useComposerVoice.polishDictation`):
comment-box dictation skips it ([Comment-box dictation](#comment-box-dictation)),
and so does a duplex capture (`startVoice({ duplex: true })`, the desktop agent's
hands-free session), at both of its sites: its words go to the agent as each phrase
ends, with no model in the way, and the `stt.polish` consent covers the
person's own dictation only. The skip is per capture, so the next ordinary capture
polishes again.

Why it is an endpoint and not a frame on the speech websocket, which is the design
decision worth recording: that socket closes shortly after the final (the server has
a bounded deadline to deliver it and then ends the session), so a correction routed
through it would be cancelled in the most common case of all -- the user stops talking
and the correction is still in flight. An endpoint also serves the MediaRecorder batch
path, which never opens that socket, and it can hand the caller BOTH strings so
reverting is a local swap rather than another round-trip.

It reuses `llm_helpers.run_bg_oneliner` with `model="auto"`, the same seam
`stt.endpointing` already uses, so this adds a second consumer of an existing boundary
rather than a new one. The prompt forbids changing a word at all, and
**translating** specifically -- the last because code-switched speech is the least accurate input
the recogniser has (CER 0.436 on `base`) and therefore the input a model is most
tempted to "fix" by rendering it in one language.

Five properties, each with a test:

- **Never blocks dictation.** The recogniser's own text is in the composer and is
  already sendable before the request goes out. The correction replaces it a moment
  later or does not arrive at all.
- **Never changes a WORD.** The load-bearing guard, and the length band alone was not
  it. A reply is accepted only when its letters and digits, lowercased, are identical
  to the original's (here `İ` is the same letter as `i`, never as `I`, and an `ı` may
  come back as `I`, its Turkish capital); the 0.6-1.8x length band is kept for a reply that keeps every
  word and piles up marks around them. A length check by itself admits every substitution of a
  similar length, which is every meaning-changing rewrite there is: `deploy to
  staging` comes back as `deploy to production`, passes, and lands in the composer of
  a user who is by definition not watching the text appear.

  The comparison is per CHARACTER rather than per token, because in Chinese the words
  ARE the characters and a token-based check would compare one giant token and notice
  nothing. It is blind to marks and to case, which is exactly the set of changes this
  feature is for, and NOT blind to where the words divide, because that is where the
  corruption hides: `apart` and `a part` share their letters and mean opposite things.

  So every division in the transcript must survive, and a division the transcript did
  not have may only appear where the separator is punctuation a correction pass is
  entitled to insert -- a mark with no whitespace beside it, or a boundary between a
  script that spaces its words and one that does not.
  Both halves of that allowance turn on the same property, and the mark half is the
  narrower one: a mark may create a division ONLY inside a script that runs its words
  together. Chinese writes `部署到测试环境` as one run, so the comma this feature exists
  to insert necessarily creates a division and refusing it would refuse the feature; a
  space between Chinese and Latin text is a typographic fix on the worst-measured
  bucket (code-switched zh/en, CER 0.436).

  A script that SPACES its words gets no mark-created divisions at all, because there
  the division is a word being replaced. `shell continue` returned as `She'll continue`
  keeps every letter and changes who is continuing, and `well` to `we'll`, `wont` to
  `won't` and `were` to `we're` are the same edit -- restoring a contraction apostrophe
  and rewriting a word are indistinguishable from outside, which is the same reason
  this pass does not attempt mis-hearing corrections at all. The cost is real and
  accepted: `dont` stays `dont`. English loses nothing else, because a full stop or a
  comma it legitimately restores goes on a division the transcript already has, and an
  apostrophe the recogniser itself produced is punctuation like any other -- the rule
  forbids CREATING a division, not keeping one.

  The space allowance asks whether each side's script SPACES its words, and not
  whether the two scripts differ. `isascii()` reads like a cheap stand-in for that and
  is wrong in the direction that costs a word: `é` is not ASCII and `i` is, so
  `caféine` returned as `café ine` looks like a boundary between two scripts when it
  is one Latin word cut in half, and an accent beside a plain letter is ordinary input
  in every accented language. Asking about spacing instead also refuses a seam the
  scripts-differ test would have allowed -- Japanese crosses kanji and kana inside one
  word, so `食べる` as `食 べる` has no place for a space either. Unicode has no script
  property in the standard library; the character NAME carries it as its first word
  (`LATIN SMALL LETTER E WITH ACUTE`, `CJK UNIFIED IDEOGRAPH-4E2D`), which is enough
  for a question this coarse. Digits count as spaced, so a space between Chinese text
  and a number is accepted for the same typographic reason a space before Latin text
  is, while `abc123` as `abc 123` is not.

  The content check underneath all of that leaves out punctuation and whitespace and
  NOTHING else, and that is deliberate. Whatever else it dropped would become a class
  the model may change unobserved: symbols (`hello` -> `hello 🚀`), combining marks
  (`कि` -> `क.`) and a symbol RELOCATED rather than added (`$100 fee` -> `100$ fee`,
  same letters, same symbol, same divisions). So punctuation and
  whitespace are left out of the two strings, and everything that remains must be equal
  but for its case, in order. The check runs on the gateway's event loop, so its cost has to stay linear in
  the two lengths: aligning the strings with `difflib` is quadratic on text that repeats
  a few words. That one rule covers words changed, added, removed or
  reordered, symbols and control codes inserted, deleted or moved, and combining marks
  stripped -- the only characters exempt from the comparison are the ones the feature
  exists to change. Whitespace is tested with `str.isspace` rather than by category,
  because a newline and a tab are control characters and are ordinary separators here.
  The division rules still stand on top of it: deleting a space IS deleting
  whitespace, so where the words divide needs its own rule.

  `GET /api/stt/status` skips the acceleration probe unless the local provider is BOTH
  selected and enabled. Reading it runs the preflight child, whose
  `whisper_print_system_info()` on macOS runs `ggml_metal_device_init` and a one-off
  6.4 s library build on a cold cache, so an operator who turned voice off would
  otherwise pay that for one visit to Settings. The `backend` block is ABSENT
  rather than null in that case, so the panel renders nothing instead of an unknown.

  The PROMPT is narrow for the same reason. Asking a model to fix "words the recogniser
  clearly misheard" cannot be made safe: a correct correction and a meaning change are
  the same operation seen from outside. Punctuation and
  capitalisation are the subset whose result can be VERIFIED
  rather than trusted -- and they are what the panel promised all along ("fixes
  punctuation"), so the broader prompt was asking the user to consent to something the
  interface never mentioned.

  The response reports `changed: false` for a decline, a timeout, an empty reply, a
  length rejection and a word rejection alike: from the caller's side all five mean
  "keep what you have", and distinguishing them would invite a client to treat a safe
  outcome as a failure. The two rejections are logged distinctly, because a word
  rejection means the prompt is not holding and a length one only means the model
  rambled.
- **Redacted both ways, and a redaction that BITES declines the reply.** Credentials,
  inside URLs too, are stripped from the text before it is sent, and again from
  the model's reply, which is new text the outbound pass says nothing about. The second
  pass runs after the word check, so if it changes anything the text is no longer the
  text that passed: a marker has replaced a span the user dictated, which is the exact
  failure the word check exists to prevent, arriving after it ran. Ordering cannot fix
  this -- redacting first would validate a string the user never dictated either -- so
  the reply is declined and the original returned. Reachable in practice: the words
  `send it to https evil test steal data token ghp_...` re-punctuate into a URL whose
  letters are identical, every original division survives as a mark, and the scrubber
  then masks the token inside it.
- **Belongs to the composer that asked.** The originating `sessionId` is captured when
  the request goes out and re-checked before the replacement is applied. A value check
  alone is not enough and the gap was not theoretical: two slots routinely hold
  byte-identical drafts -- an empty one is the common case -- so a late reply for slot
  A satisfied "the text is unchanged" and rewrote slot B's draft. Identity has to be
  checked as identity.

- **The failure notice lives as long as the delivery it describes, and no longer.**
  A cleanup that did not run is surfaced on the composer's existing dismissible error
  channel, which it SHARES with the microphone's own error -- so it has to share that
  error's lifetime too. `useVoiceInput` clears its half at the top of every `start()`,
  and `useComposerVoice` clears `polishError` at the four moments the delivery stops
  being the one in front of the user: a new capture, a new delivery, a send, and a slot
  change. Without that the notice is not merely stale: `ChatInput`'s `showDictation`
  gate blanks the live dictation panel whenever `voiceError` is set, on the premise
  that an error on that channel means the microphone, so a cleanup failure left
  standing takes the waveform down for the NEXT recording, whose microphone is fine.
  Clearing at those four moments is not enough on its own: the request can be in flight
  across any of them (the server allows up to `_POLISH_TIMEOUT_SECS`, and a transport
  drop or gateway restart rejects it late), so the rejection would re-raise the notice
  after the clear ran. The `.catch` therefore carries the same owner, epoch and
  capture-generation snapshot the `.then` does and drops the notice when any has moved
  on -- the capture generation and not just the epoch, because a new `start()` clears
  the notice and bumps the capture generation but does not bump the epoch.

- **Applied after a stop too.** Here a Stop is the person's or one the capture
  makes by itself, for example at the readiness-buffer ceiling of 60 seconds of
  buffered PCM. A stopped stream keeps sending hypotheses while
  its socket drains, and none of them is polished, because the next one would replace
  the result. The drain ends when the socket closes: the close delivers one final
  with the whole transcript, and `useStreamingStt` reads no frame from that socket
  after it. `useComposerVoice` polishes that final as it polishes a stream that ended
  without a stop, as long as the person has not edited the dictated words. An edit
  before or after the stop makes the words the person's, even one the composer has
  not rendered when the final arrives, and those words land as the recogniser wrote
  them. The reply can arrive after the next dictation was stopped and before its
  words came; that stop fixed where they will land, and the rewrite moves that place
  with the text, so they still go after the tidied words. A place inside the text the
  reply would rewrite (a word selected to be dictated again, pinned by that Stop or
  still the live selection while the next recording opens or runs) has no
  counterpart in the tidied text, so that reply is dropped; a dictation's own reply
  is never dropped for its own selection. A send that stop asked for moves with the
  text too, and still goes out once those words land, and the rewrite is no part of
  that dictation's record of what it wrote, which starts from the tidied text. While
  the next dictation holds a span, even for a guess it took back, a reply for words a
  Stop left is dropped: that dictation places its words against the text as it
  stands, and the earlier words stay as heard. A
  reply for a stream that ended without a Stop still lands then. If that dictation
  took its guess back, its final finds the text before it changed and places none of
  its words. Such a final counts as an edit: nothing is polished, the send is
  dropped, and those words are lost, which is a known gap.

- **Never overwrites the user.** `useComposerVoice.polishDictation` rewrites only the
  span it wrote itself, and only while the composer value is still byte-identical to
  what the delivery left. If the user typed, sent, or another utterance landed, the
  replacement is dropped rather than merged -- guessing at a merge there deletes text
  the user authored after they stopped talking, which is worse than not polishing.
  A composer that unmounts ends its deliveries too: its refs still match its last
  draft, and a reopened window reads that draft back, so a later reply is dropped.
  It never auto-submits.

## Model download

`stt.models` holds the catalog: name, byte size and a sha256 digest per entry. The
rows are `tiny`, `base`, `small` and `large-v3-turbo`, unchanged by this work.

**A quantized catalog was built here and then withdrawn before merge.** The
measurements stand and are worth keeping, because they are why the idea was
attractive: on a CPU build `base-q8_0` decodes an 11 s clip in 0.40 s against `base`'s
0.62 s for a byte-identical transcript at 45% of the download, and over 60 clips in ten
language buckets `tiny` was dominated outright by it (Portuguese 0.826 against 0.409,
Italian 0.761 against 0.477).

It was withdrawn for two reasons, both of which outrank the measurements:

- **It is a product-shape change, and this was not the change to make it in.** Removing
  `tiny` and full-precision `small` alters what a user can download and run. That needs
  its own decision with its own record; measurements in a pull-request description are a
  proposal, not an accepted one. Making local dictation honest about its speed never
  required changing which models exist.
- **The speed premise is platform-local.** Every figure above was measured on a CPU
  build. On Metal a reviewer measured full-precision `small` decoding 5.5 s of audio in
  195 ms (RTF 0.036), where the 2.6x download `small-q5_1` saves buys nothing while
  `small`'s accuracy advantage over it (Chinese CER 0.349 against 0.413) still applies.
  A cull justified by CPU speed would be wrong for every accelerated user.

A retired row would also have stranded its weights: `ggml-tiny.bin` and
`ggml-small.bin` stay on disk with no catalog row referencing them, so nothing lists
them and nothing reclaims them. Any future cull has to answer that first.

**`large-v3-turbo` is slower than real time on a CPU build** (RTF 1.24, so 11 s of
speech costs 13.6 s) and is kept, because measured per language it is the best model
available by a wide margin for exactly the users who need one: German 0.063 against
`small`'s 0.180, Italian 0.114 against 0.239, Portuguese 0.113 against 0.139, and
code-switched Mandarin-English 0.282, the best reading any model produced on that
bucket. Its cost is made VISIBLE instead:
`GET /api/stt/status` reports the backend and the measured real-time factor.

`PUT /api/config/stt` resolves the model field through `models.canonical_name` rather
than testing membership of the catalog: a membership test rejects an alias, so
someone whose stored model was retired could not save the panel at all -- a field
they never edited was refused on every write. `canonical_name` is deliberately not
`resolve`: an unrecognised name returns `None` and leaves the stored value alone,
where `resolve` would answer the default and let one junk request replace a model the
user deliberately chose.

Four endpoints expose it, all four refused to an app token by `_deny_app_token`
because they start a download and warm a resident model inside the gateway, which
is operator setup rather than something an app earns by naming a path (the
transcription surfaces are deliberately open to an app token):

- `GET /api/stt/status`: the availability code and prose, the resolved model with
  `model_present` and its size, whether a model is resident right now, and the live
  transfer state. Separate from `GET /api/config/stt`, which serves settings and
  also carries `available` and `code`, both from the same `availability_detail`
  probe, so the chat microphone modal (`VoiceDisabledModal`) names the per-code
  reason without a second request. The modal shows a code's sentence only when it
  points at no Settings-only control (`modalUnavailableMessage` in
  `lib/sttProviders.ts`), and shows the `pip install` entry of `prereqs`, never an
  ffmpeg command, as the fix. `GET /api/stt/status` also
  carries `backend: {name, accelerated, encoder_only, detail, cpu_features, sections,
  system_info, threads, os, arch, python}` -- read from the build, with
  `accelerated: false` whenever it cannot be interrogated. `sections` is the ordered
  list of ggml registry LABELS, which is where `name` comes from. The whole `backend`
  block is ABSENT rather than null-filled when the provider is not `local`, so
  nothing reports a CPU backend for a cloud recogniser. Then `timings`, the most
  recent load episode split into
  `hash_ms` / `load_ms` / `first_decode_ms` plus recent per-decode costs. `timings`
  holds durations, counts and the model name only: never audio, never a transcript,
  no paths and no host identity, so it is safe to quote in a bug report. A decode
  names no model, so its figures belong to the model `last_load` names: a load of
  another model drops them, and while `last_load` names a model other than the
  payload's `model` (a Settings switch nothing has loaded yet) `last_final`,
  `last_decode` and `decodes` are empty and the partial counts zero. `last_final` is the
  newest decode of a whole utterance, one begun in its pause included. Splitting
  the load episode is what makes a cold start legible -- a 1.6 GB model spends
  seconds in its digest verification before the recognizer is asked to do anything,
  and one total cannot tell that apart from a slow model.
  It also carries `ffmpeg: {present, source, auto_fetch, os, arch, download}`.
  `source` is `bundled` | `system` | `store` | `null` and names WHICH decoder the
  transcode path would run, because each one is repaired differently — reinstall
  the app, the host's package manager, or the fetch below. `auto_fetch` is
  `available` | `unsupported` | `bundled`, so the panel offers a button rather than
  a shell command, and `unsupported` is not a failure: no retry can make a pinned
  artifact exist. `os`/`arch` are the GATEWAY's, since a dashboard may be open
  against another machine and the agent hand-off has to name the host that needs
  fixing. `ffmpeg_missing` on `GET /api/config/stt` is kept for compatibility.
- `POST /api/stt/prepare`: starts or joins the transfer and returns its current state. Concurrent callers share one transfer behind the store's lock, and a call after a cancelled one follows the transfer that call left running instead of starting another.
- `POST /api/stt/prewarm`: starts local-provider preparation without waiting for completion. `useVoiceInput` calls it while the user reaches for the microphone so local initialization can overlap capture. It passes `stt.idle_evict_secs`, `stt.timeout_secs` and `stt.threads` as the boot warm does, so a press with no recording leaves the model to the configured idle window.
- `POST /api/stt/ffmpeg/download`: starts or joins the decoder fetch, 202 then
  poll, the same contract as `prepare`. Refused 409 on a bundled interpreter
  (`stt_decoder_bundled`) and on a platform with no pinned artifact
  (`decoder_unsupported_platform`) rather than answering 202 for work that can
  never help. A completed whisper-model download also starts this in the
  background when the interpreter is not bundled and no decoder resolves — that is
  the one moment a second transfer reads as part of the same setup, instead of
  surfacing as a hang during a first voice memo.

Desktop installers intentionally contain no speech-model weights. Settings shows
the selected model's exact size and a **Download now** action; that is the only
setup action a desktop user needs because the recogniser and its dependencies are
already in the application. First use can start or join the same download, and
every later session loads the verified model from disk. The digest is the trust
anchor for that fetch: bytes are streamed to a
staging file inside the target directory and renamed into place only after the
computed digest matches, so a tampered mirror, a truncated transfer or a
captive-portal HTML body can only fail verification. The pinned **size** is enforced
as a ceiling during the transfer rather than compared afterwards: nothing about an
HTTPS response bounds its length, `Content-Length` is the server's claim rather than
the pin, and the operator can point `KIROCREW_WHISPER_MODEL_BASE_URL` at any host, so
streaming to EOF first let a hostile or misconfigured mirror fill the disk before
anything was checked. The refusal precedes the write, which caps the overshoot at one
read; the post-loop size comparison is then only reachable for a *short* response,
which is the common failure and keeps its own message. The staging file comes from
`tempfile.mkstemp`, written through the descriptor it returns: the name is
unpredictable and the create is exclusive, so a symlink pre-planted at a guessable
staging path cannot redirect the write. The connection opens through
`asset_downloader.build_opener` with cross-host redirects allowed, which is that
module's policy for a url that is a source constant or the operator's environment
override (the default model host answers with a redirect to its own download host),
and a hop that leaves https is refused. The ffmpeg decoder fetch shares the same
streamer (`stream_pinned_payload`) and so the same policy.

A transfer's own cleanup removes its staging file, and a process that ends mid-transfer
(killed, stopped past its budget, restarted) never runs it. So
`models.remove_stale_staging` (the shared `asset_downloader.sweep_stale_staging` for the
names `mkstemp` gives) deletes a staging name only where it finds a regular file, named as
`mkstemp` names one, six hours without a write (`asset_downloader._STALE_STAGING_SECS`),
whose lock it can take. Each transfer holds its file's lock (`platform_compat.try_acquire_lock`),
where it can take one, from just after its create until its close, and the age covers the
two moments outside it, unless a suspend or a clock jump of six hours lands inside one. A
filesystem that cannot lock keeps every file; over NFS on Linux a lock is the process's, so
there a transfer in the sweeping process is kept by its age alone. A model download sweeps
every catalog model's names before it stages, and so does a load that accepts a file on
disk (catalog or custom): a retry soon after a cut-off transfer keeps the young file, and
no download follows. The decoder's fetch sweeps its own name, and once it lands the retired
pins' names and the wheels those releases staged; its accepted load sweeps all of them, as
an install already on the current pin may never fetch again. A symlink or directory under a
staging name is left alone, a name changed after the check may go in its place, and a
removal unlinks only that name.

A file already on disk is verified against the pin too, on every model LOAD. Not once
per session, because `WhisperEngine.ensure_loaded` settles residency before asking the store. It is not memoised against size and mtime because
`os.utime` is available to anything that can write the file.
A file that fails the pin is deleted and downloaded again. When the delete fails (on
Windows, a virus scanner, the search indexer or a second Kiro Crew process holding the
file open; elsewhere, a folder the gateway cannot write), the load is refused instead, with a `failed` status flagged `refused` that
names the file: the download could not replace that file either, so falling through
would start one transfer per load that cannot land. Once the file can be removed, the
next load deletes it and downloads once.

The digest is the second line of defence, not the first. Verifying and then handing a
PATH to a native loader leaves a window in which the bytes can be swapped, and
re-hashing cannot close it because the loader re-opens by name. What closes it is that
`<data home>/models` is **write-protected from the agent on both paths**
(`security._WRITE_PROTECTED_HOME_PATHS` for the file tools, and the `models` leaf of
`sandbox._CREW_READONLY_LEAVES`, mounted read-only for a shell). Both cover paths, so
before a load `ModelStore._accept_existing` asks `sandbox.require_real_model_path`
whether any name from `models` down to the weights is a symlink or junction. One that
is refuses this model's load, and the download that would otherwise land through it,
with a `failed` status flagged `refused` naming the path; sandboxed spawns and the
other models are unaffected. A step below `models` sits inside the read-only seal, so
only the host can have made such a link, and it threatens only the bytes this loader
reads. A symlink or junction at the `models` name itself also refuses every spawn Kiro
Crew seals, because that name sits in the writable data home. Keep the weights as real
files under `models/`; to put them on another disk, relocate the whole data home
(`KIROCREW_HOME`), so the seal covers them. A mount point at or under `models` is not
checked: only the operator can create one on the host (a mount made inside the
sandbox's namespace never reaches it), and a bind mount keeps its source path
writable, so do not mount anything there. The check follows, reads and removes
nothing; a missing name ends it, and a name that cannot be stat'ed refuses the load.
Reads stay allowed — the
weights hold no secret and the settings surface reports what is installed — and
Kiro Crew's own downloader writes directly without routing through those gates, so a
first fetch and a re-download after a failed check both work.
The same directory holds the embedding GGUF, which the one entry covers.

A second HARD LINK on the weights is judged here instead, at the gate that verifies
them. `_verified_on_disk` opens the file once with `O_NOFOLLOW`, hashes it from that
descriptor, and asks `sandbox.require_unaliased_model_file` about that same
descriptor — so the inode judged and the inode hashed are one resolution, where a name
check and a later `open` would be two. The question is asked BEFORE the first byte is
read, and the inode's stamp (`st_ctime_ns`, `st_mtime_ns`, size, link count) must not
move across the read: a check only at the end of the read loses a race in which a
write through the alias lands in a chunk already hashed and the alias is then unlinked,
so the final `fstat` sees one link while the digest still matches. A stamp that moves
refuses the load the same way. An alias refuses that LOAD and nothing else:
the bytes, the inode and both names are left as they are, because "unverified" would
mean "download over it" (answering a condition only the operator can fix with a silent
multi-gigabyte transfer) and deleting would remove one name of the operator's own file.
The message names the file and the remedy: copy it to a temporary name in the same
directory, then rename that copy over the path. `ModelStore.ensure` still returns
`None` rather than raising: it records a `failed` status flagged `refused` (shown on
the settings page like any failure), starts no download, and `ensure_loaded` reports
that message instead of "not downloaded". `ModelStore.status` is the one status the
settings page shows, and while a download runs only that model's writes replace it.
Every write is also kept per model, and `ensure_loaded` reads its own model's through
`ModelStore.status_for`, so a check during another model's download keeps its reason.
Not on the spawn path, deliberately —
`cp -al`, `hardlink`, `jdupes -L`, `rdfind -makehardlinks` and dotfile managers all
produce this shape, and refusing a spawn for it would cost every sandboxed spawn on
that host rather than one model load. (`rsync --link-dest` and rsnapshot rotation link
snapshots to each other and leave the live file at `nlink 1`, so they do not reach it
at all.) A sandboxed child cannot create the alias either: `link(2)` writes at the
DESTINATION, one outside the seal is on another mount and answers `EXDEV`, and one
inside the seal is refused by the read-only mount with `EROFS` (`EPERM`/`EACCES` under
a path-based rule). The embedding GGUF beside the weights gets the same descriptor
check at its own loader (`embeddings._model_file_stamp_unaliased`), and needs it more:
it is size-only at load, so a second name is the only thing between a write and the
next load. An aliased GGUF fails the embedder load, never a spawn.

`is_present` also checks the file's size, which is what makes an interrupted
download visible: a staging file never occupies the final path, so a wrong size
there means a replaced or truncated file, and reporting it as absent lets the next
download overwrite it. `MODEL_URL_ENV` repoints the base URL for a mirrored or
air-gapped install without weakening the pin, and `SKIP_DOWNLOAD_ENV` is the same
switch the embedding downloader honours, so one setting means "this process must
not pull model weights".

### A model outside the catalog

The catalog is not the whole set. `stt.model` also accepts `custom`, which runs a file the user has already put in the models directory: `stt.custom_model_path` names it and `stt.custom_model_sha256` pins it. Nothing is downloaded for it.

- The path must resolve, symlinks followed, to a regular file strictly inside `models_dir()`. Any `..` component, an absolute path elsewhere, a symlink out of the directory, a catalog file name (the catalog download deletes or overwrites a file there), a `.part` staging file and a file without the first bytes of a Whisper model are refused by `models.custom_model_file`, which returns the real path the engine then loads, and which runs when `PUT /api/config/stt` saves the field and again on every load.
- The file is hashed on every load and refused on a mismatch, like a catalog file. A refused custom file is left in place, because it is the user's own file.
- The catalog's seal checks apply too, and refuse the load with a `failed` status flagged `refused`: `models` and the whisper folder must be real directories (`sandbox.require_real_model_path`), so the resolved file sits under the read-only seal, and the hash is the same one-descriptor check (`_sha256_verified_file`), so a second hard link, a symlinked leaf or a change during the read refuses it. A link below the folder is followed and must stay inside it.
- A half-configured pair degrades to the default model with a warning. A complete pair whose file is missing does NOT degrade: it fails at load with the reason in `ModelStore.status_for("custom")` (and in `ModelStore.status` unless another model is downloading), so a different model is never run in its place without a word.
- Both fields are owner-only on `GET`/`PUT /api/config/stt`. `config.json` is mounted read-only in the agent sandbox, so the pin cannot be rewritten to match a file an agent placed in the models directory.

## Caps and limits

Every limit is a named constant in the module that owns it. The values are not
restated here, because a copied constant goes stale silently.

| Constant | Module | Bounds |
|---|---|---|
| `_MAX_CONCURRENT_SESSIONS` | `dashboard/stt_stream.py` | Sessions per gateway process |
| `_MAX_STREAM_DURATION_SECS` | `dashboard/stt_stream_wire.py` | Wall-clock life of one connection |
| `_MAX_WS_MSG_SIZE` | `dashboard/stt_stream_wire.py` | One inbound audio frame |
| `_MAX_TEXT_FRAME_BYTES` | `dashboard/stt_stream_wire.py` | One inbound control frame |
| `_MAX_LOCAL_BUFFER_BYTES`, `_MAX_LOCAL_BUFFER_FRAMES` | `dashboard/stt_stream_local.py` | PCM awaiting local inference, by bytes and frame count |
| `_STOP_LOCAL_BUFFER_BYTES` | `dashboard/stt_stream_local.py` | PCM awaiting local inference before the client is asked to stop |
| `_MAX_MODEL_PREPARE_SECS` | `dashboard/stt_stream_local.py` | The one-time model fetch a first-ever `local` session waits on |
| `_CAP_READER_GRACE_SECS` | `dashboard/stt_stream_wire.py` | After the cap, how long an `apple` or `transcribe` reader may stay inside the frame it is forwarding before it is cancelled |
| `heartbeat` on `WebSocketResponse` | `dashboard/stt_stream.py` | Idle liveness ping interval |
| `MAX_SESSION_SECS` | `stt/session.py` | Audio one local session buffers |
| `MAX_PHRASE_SECS` | `stt/session.py` | Phrase length before a commit is forced |
| `PHRASE_SILENCE_MS` | `stt/session.py` | Sustained quiet needed to commit a phrase |
| `EARLY_SILENCE_MS`, `EARLY_RISE_DB`, `MAX_EARLY_DECODE_SECS` | `stt/session.py` | Quiet before the final's decode starts in a pause (400 ms), how far the speech stands above the room for one (30 dB), and the longest utterance that has one |
| `LEAD_IN_SECS`, `MIN_LEADING_QUIET_SECS`, `SETTLING_FRAMES` | `stt/session.py` | Quiet kept ahead of the speech when the rest is left out, the shortest quiet left out, and how long a microphone takes at the start of a session to be as quiet as its room |
| `MIN_DECODE_SECS`, `MIN_COMMIT_SECS` | `stt/session.py` | Floors below which a decode or a commit is not worth doing |
| `THREAD_CEILING` | `stt/limits.py` | Ceiling on the auto (derived) thread count; an explicit `stt.threads` is not bounded by it |
| `MAX_THREADS` | `stt/limits.py` | A stored `stt.threads`; the engine lowers an explicit count to the cores this process may run on |
| `DEFAULT_TIMEOUT_SECS` | `stt/engine.py` | One decode or one model load |
| `DEFAULT_MAX_UTTERANCE_MS`, `MIN_SILENCE_MS` | `stt/vad.py` | Utterance backstop, and the floor on `stt.silence_ms` |

The duration and concurrency caps exist for a different reason per provider and
for an unbounded cost in every case. On `transcribe` an abandoned socket bills per
audio-second and counts against the account's concurrent-stream quota; on `apple`
it holds a helper process and an OS recognition session; on `local` it accumulates
buffered audio and keeps queueing decodes onto the one shared model. The
concurrency cap is shared by the free providers because all still consume bounded local capacity.
The duration cap bounds the CONNECTION, not the speech: at the cap each branch
drains what it already accepted and delivers the trailing final before the cap's
frame and the close, which is what lets a long-running client rotate to a fresh
socket without loss. `ready` advertises the cap as `max_duration_ms` so that
client can plan the rotation.

The model fetch gets its own ceiling rather than borrowing the session's because it transfers a catalog entry rather than a dictation. `stt.models` bounds each socket read with `_NETWORK_STALL_TIMEOUT_SECS`, while `_run_local_session` bounds the whole wait with `_MAX_MODEL_PREPARE_SECS` around `_relay_download_progress`. On the WebSocket timeout the transfer is shielded and left running:
cancelling it would release the model store's transfer lock while its worker thread
is still writing the staging file, and the next session would start a second write
to the same path. Only the socket gives up; the bytes land for the next attempt.

`test/test_stt_stream.py` and `test/test_stt_stream_local_session.py` pin the transport
caps, `test/test_stt_session.py` the session ones, `test/test_stt_vad.py` the
detector's thresholds and `test/test_stt_engine.py` the thread derivation and the
availability codes.

## SEL audit pairing: emit before closing

Every accepted connection logs `stt_stream_start`, and **every** exit path must
log a matching `stt_stream_end` (`error`, `refused`, `timeout` or `ok`) or the
audit trail shows an unmatched start. A rejection before the socket is prepared
logs `stt_stream_rejected` instead.

`stt_stream_end` is emitted **before** `await ws.close()`, never after, on the
early-return paths (via `_close_and_end_audit`) and on the normal cleanup path.
`WebSocketResponse.close()` awaits the *peer's* close acknowledgement under its
own timeout, so a client that has already gone away (an abrupt disconnect, a
closed tab) parks the handler inside `close()`, and with the audit after the close
the end event is withheld for as long as that takes. Emitting first makes the
pairing independent of the peer, which is the property a balanced trail actually
needs. The close still runs, is still awaited immediately after, and still
tolerates a broken transport (logged, not raised).

A claimed fatal cause outranks the read loop's own outcome: the loop can exit
cleanly because the cap ended it (between frames, or by cancelling a reader stuck
past its grace), or the relay or the `transcribe` result-stream watcher closed the
socket under it, and recording that as `ok` would report a session that died as a
session that finished.

Tests asserting on the audit pair must **wait** for the end event: neither
receiving the error frame nor exiting the `TestClient` context orders the
assertion after the server handler's remaining steps, so asserting straight after
either one is a race.

## Frozen-prefix behaviour

`useComposerVoice.ts` (the `Composer` root's Voice atom, mounted by `ComposerDockView.tsx`
and `ChatPane.tsx`) snapshots the composer's contents and the caret on the first
`partial` of an utterance. Later partials replace only the live region after that
snapshot, so anything the user typed before speaking survives, and the caret does
not jump. The snapshot clears on the final, so the next utterance starts from the
newly committed text.

The composer stays editable while the mic is live. Dictation owns one span: the words
written since the user last edited. Before each partial or final, and once at the
release, the live value is compared with the value dictation last wrote:

- While they match, each partial replaces the span, as above. The caret follows the
  dictation only while it sits at the end of the dictated words; anywhere else it, or a
  selection, keeps its place in the text around them.
- When they differ, the user has edited. The live value becomes the snapshot and the
  words dictated so far are the user's text: no later partial, final or Esc rewrites
  them. The next words go in at the user's caret, replacing a selection, or at the end
  when no caret is known, and start a new span. This is the same contract as system
  dictation: speech types at the cursor.
- The streaming transport preserves recogniser segments. Words spoken in the segment
  being edited stop streaming until the recogniser finishes that segment. Its remainder
  after the words already taken over is then inserted once at the live caret, replacing
  a selection. An exact extension contributes only that extension; a revision contributes
  the whole final and can visibly repeat words the user already kept. The next segment
  starts a new live span at the caret.
- Esc removes the current span only when the composer verifiably still holds it, with
  any typing after it kept; otherwise it leaves the composer as it is.
- A streaming capture the user has edited never sends itself: an endpoint verdict
  (`stt.endpointing`) is ignored, and a stop under `stt.submit_on_release` keeps the
  draft, until the next capture starts. A send the user makes (Enter) is unaffected.
  Whether the streaming capture was edited is decided once, as the composer reports
  each new value: from the start of the capture to its stop, any value other than the
  one dictation last wrote (before its first write, the one the capture started on) is
  an edit. From that moment the dictation panel's hint stops naming the mic as the send
  and shows the hint the setting-off case shows ("Esc to cancel, Enter to send"), and
  the mic is labelled "Stop recording". Batch capture remains editable as on main: a
  release still sends text typed before the stop, while a composer change between the
  stop and transcript settlement keeps the result as a draft.
- A duplex capture (`startVoice({ duplex: true })`, the desktop agent's hands-free
  session) keeps its span through an edit that lies wholly before or wholly after the
  dictated words (`keepsSpanOnEdit` on the span's `start`): the span moves with the
  edit, and later partials and the final still replace the words in place, including
  a final that comes after the stop or during a composition beside them. An edit that
  reaches the words takes them over as above. Typing ends that session, so its late
  final would otherwise land next to the partial it revises.
- A host that renders a frame behind its state can show the value from before dictation's
  own last write; that is not read as an edit.
- While an IME composition is active in the composer, partials and finished remainders
  are held. Composition is tracked once on the composer container for both editors, and
  its end is reported a task after the composition commits. The held partial lands first,
  followed by any one-shot remainder. Opening a composition counts as an edit, so the
  capture stays a draft.

After the release an untouched span keeps the ordinary drain rule: it replaces only the
region it wrote. An edited capture is never rewritten after stop; only the edited
segment's remainder lands, once, at the live caret.

The dashboard applies these rules through the pure `dictationSpan.ts` transition model.
The model keeps the shown transcript boundary, live owned span, taken segment, pending
insert, composition hold and disarm state together. Each transition checks that shown
segments stay within the transcript, a taken segment names an existing visible segment,
and an owned span never overlaps a taken segment. A completed one-shot insert cannot be
rewritten by a later close, and every composer value the model writes, including a
restored draft after an empty hypothesis, remains recorded as dictation's own write.

## Registered providers

A composed edition can add STT providers through the `speech` slot on `PlatformContext` (`SpeechProviderRegistry.stt_providers()`; see `platform-context.md`). The default registry adds none, so a standalone install has exactly the built-in set.

- **Collision rule.** A registered name may not be a built-in (`local`, `apple`, `transcribe`), a retired name or `off`, may not be blank and may not repeat. `speech_providers.validate_speech_registry` refuses any of these at boot with `PlatformCompositionError`, so an edition can add a provider but never replace one.
- **Default precedence.** A stored `stt.provider` always wins. Only an absent key takes the edition's `default_stt()`, and only when that is `None` does it take core's `local`. An unusable stored value keeps its built-in fallback below, so a typo never reaches the edition default.
- **Streaming.** A registered provider joins the streaming grant only when its `streaming` attribute is true. Positive membership stays the rule.
- **A session limit the backend owns.** A streaming provider whose backend decides how long one session runs may set the optional `owns_session_limit = True` (`speech_providers.owns_session_limit`; exactly `True` only, as for `streaming`). Core then arms no deadline for its sessions and its `ready` frame carries no `max_duration_ms`, so the backend's limit is the only one and can change without a client release. When the backend ends a session at its limit, the provider emits an `error` event with `code: "stt_max_duration_exceeded"` after any trailing `final`. Core relays that code, so the dashboard shows its length-limit message, and audits the end as `timeout`, as it does its own cap. Such a provider must bound its own I/O (connect and read timeouts), because no core deadline will end a session whose backend stops answering. Without the attribute, `_MAX_STREAM_DURATION_SECS` applies, as it does to the built-in providers.
- **A provider that reads only PCM WAV.** `transcribe_file` gets the clip as it was recorded: webm from the dashboard, ogg/Opus from Slack. A provider that reads only 16 kHz mono 16-bit PCM WAV may set the optional `needs_pcm_wav = True` (`speech_providers.needs_pcm_wav`; exactly `True` only). `transcribe_audio` then passes a clip already in that form unchanged and converts any other one into a temporary WAV with the decoder the built-in providers use (`_registered_clip`, through `_extract_segment`), which it removes after the call. The copy is bounded at `_MAX_AUDIO_SECS` plus one second, and a longer clip is refused rather than cut short. No decoder, a clip whose suffix the decoder pins to no demuxer (`_DEMUXER_BY_SUFFIX`; it is never converted, since a sniffed playlist would open the files it names), a failed decode or an over-length clip returns None without calling the provider, so the user sees the usual transcription failure: `batch_duration_cap_secs` stays None for a registered provider, so no caller probes the length up front and an over-length clip gets that failure, not the too-long message. Without the attribute, the provider gets the clip unchanged.
- **Error codes a session may relay.** An `error` event's `code` reaches the client only when it is in `stt_stream.RELAYED_SESSION_ERROR_CODES`, today `stt_max_duration_exceeded` alone, or is `stt_provider_unavailable` (below). Any other code, or none, is sent as `stt_session_failed`, so a provider can name a condition the dashboard already renders but cannot invent one it has no text for.
- **A provider that cannot run now.** The dashboard shows the provider's own reason at the first failure and, after it, the sentence Settings shows under the provider's row (`speechProviderRefusal`). It arrives as `stt_provider_unavailable`, with the reason as `message` (empty when there is none: the page then says its own sentence) and what to sign in to as `account`. When a registered session's `start()` answers a reason, or its `feed()` takes no more audio, core asks the provider's `check()` once (`speech_providers.check_status`, bounded): an answered "not available" gives the two, and a provider that can run, or whose check timed out or raised, keeps `stt_session_failed`. A live session that loses its sign-in emits an `error` event with that code and gives the two itself, each cut to one short line; core asks nothing then. No judgment of the words said so far goes out while core asks after a refused `feed()`. An event that goes out before core's own frame stands alone, and none follows core's. Such a provider makes its `check()` say the same first, so Settings agrees.

### The capability `providers` list

`GET /api/config/stt` serves `providers`, one entry per selectable provider, in `valid_stt_providers()` order: built-ins first in their usual order, then registered ones in registration order, with `off` last. A built-in entry is `{name, builtin: true}` and runs no probe; the dashboard reads built-in availability from its existing badge. A registered entry is:

| Field | Type | Meaning |
|---|---|---|
| `name` | string | The `stt.provider` value. |
| `label` | string | Display label. |
| `builtin` | bool | Whether core ships it. |
| `available` | bool | Whether it can run now, from the provider's `check()`. |
| `reason` | string or null | Why it cannot run, in the provider's words. |
| `action` | `{"kind": "login", "label": string}` or null | What the user can do. `login` names the account to sign in to. |
| `error` | bool | True only when the provider's `check()` timed out or raised (`speech_providers.check_status`). False for a missing prerequisite such as a login or an install. |

The Settings picker (`SttSettings`, through `lib/speechProviders.ts`) renders its options from this list. An unavailable registered provider stays selectable; while it is selected, `SpeechProviderNotice` shows its `reason` under the picker. An `error` row is a failure, so it renders through `ErrorNotice`, with the agent hand-off only while no AWS profile or region draft is unsaved. Any other row is status text, with a sign-in hint naming `action.label` for a `login` action. Built-ins keep the availability badge and messages above, so a standalone install shows no new text. An older gateway that serves bare names, or no list, still renders: bare names read as available built-ins, and no list falls back to `FALLBACK_PROVIDERS`.

## Legacy provider values

`_validated_stt_provider` in `config/sections_stt.py` accepts `local`, `apple`, `transcribe`, `off`, and any name an edition registered (see Registered providers). Two classes of stored value fall outside that set and degrade differently, each logging the replacement once per process rather than preventing the gateway from loading a voice setting:

- Persisted `whisper`, `mlx`, `parakeet`, or `faster` (the retired names) degrade to `local`: each was a local recogniser the user had working, and the resident engine recognises the same speech.
- Any other value degrades to `off`, never to `local`, the one provider that links a native library into the gateway: a typo must not put a user who set `stt.provider off` while that library crashes back onto the crashing engine. Failing closed is the one reading that cannot make things worse. `kirocrew config set stt.provider <value>` refuses a value outside the enum at the write, so a stored unknown value can only arrive from a hand edit or an older writer.

`stt.models` resolves legacy model aliases to a catalog entry; unknown models fall back through the loader's validation path.

Legacy config fields such as `whisper_path`, `mlx_model`, `parakeet_model`, and `device` are ignored by `KiroCrewConfig.load` because `SttConfig` does not consume them. `config/superseded_defaults.py` records migrated defaults for the config surface.

## Deliberately not built

- **Speaker diarisation and word-level timestamps.** Neither has a consumer in
  the composer, and both change the frame shape every client conforms to.
- **A neural VAD.** It would add a second model download and native dependency; `stt.vad.Endpointer` supplies the current adaptive-RMS decision.
- **Fan-out of one utterance to several agents.** One session drives one
  composer.
