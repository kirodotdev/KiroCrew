import { useState, useRef, useCallback, useEffect, useMemo } from 'react'
import { api } from '../api/client'
import { settleInThisTest } from '../lib/moduleStateReset'
import { ApiError } from '../api/apiError'
import { downloadBlob } from '../utils/download'
import { streamingSupported, useStreamingStt } from './useStreamingStt'
import { acquireMicStream, activeDeviceId, humanizeMicError, createLevelMeter, createAudioSample, getPreferredMicId, setPreferredMicId, watchTrackHealth, micPermissionPrompting } from './mic'
import { beginTranscription, settleTranscription, subscribeTranscripts, failedCapture, discardFailedCapture, takeFailedCapture } from './voiceTranscriptInbox'
import type { ShownSpan } from './voiceTranscriptInbox'
import type { SttModelProgress } from '../lib/sttProviders'
import { i18nT } from '../i18n/t'
import { joinTranscript } from '../lib/dictationText'
import type { TranscriptParts } from '../lib/dictationText'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { dispatchMcNotification, DICTATION_STOPPED_KIND } from './notificationEvent'

function pickMimeType(): string {
  if (typeof MediaRecorder === 'undefined') return ''
  for (const mt of ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg']) {
    if (MediaRecorder.isTypeSupported(mt)) return mt
  }
  return ''
}

/** True if browser supports mic recording. */
export const voiceInputSupported =
  typeof navigator !== 'undefined' &&
  typeof navigator.mediaDevices !== 'undefined' &&
  typeof navigator.mediaDevices.getUserMedia === 'function' &&
  pickMimeType() !== ''

/** Release a pre-warmed mic if the user presses but doesn't start within this window. */
const WARM_IDLE_MS = 15000

/**
 * A startup that has not reached capture by then is cancelled with an error. A
 * `getUserMedia`, worklet load or `AudioContext.resume()` that never settles
 * (iOS WebKit) would otherwise hold the start latch, and the hold bar, forever.
 */
export const VOICE_START_DEADLINE_MS = 15000

/**
 * Shortest gap between two recogniser prewarm requests.
 *
 * The gateway keeps a loaded model resident for its own idle-eviction window
 * (ten minutes by default), so one request a minute is more than enough to keep
 * it hot, while a repeated press or a nervous hover costs nothing. Module scope
 * rather than a ref: residency is a property of the GATEWAY, not of a component
 * instance, so remounting the chat page must not re-issue the request.
 */
const MODEL_WARM_THROTTLE_MS = 60000
let lastModelWarmAt = 0
registerModuleStateReset(() => { lastModelWarmAt = 0 })

/**
 * Ask the gateway to load the speech model and run one throwaway decode.
 *
 * Fire-and-forget, and deliberately not awaited by any caller: the point is to
 * move a cost that is paid ONCE (a cold load compiles a GPU pipeline, measured at
 * 7.4 s, and the first decode after a load allocates its graph) out of the moment
 * the user stops speaking. A failure means only that the first utterance pays what
 * it would have paid anyway, so it must never block or fail capture.
 */
function warmModel(): void {
  const now = Date.now()
  if (now - lastModelWarmAt < MODEL_WARM_THROTTLE_MS) return
  lastModelWarmAt = now
  api.sttPrewarm().catch(() => { /* the first utterance pays the load instead */ })
}

/**
 * Whether posting the same audio again can succeed after `err`. A request that
 * never got an HTTP answer (offline, connection dropped) or met a server-side
 * failure (5xx, including the gateway's own "retry the upload") can; a 4xx
 * refused this audio or this caller, and the same bytes get the same answer.
 */
function retryableFailure(err: unknown): boolean {
  return !(err instanceof ApiError) || err.status >= 500
}

/**
 * Post one batch recording to the transcriber and settle its outcome through the
 * inbox. Module scope, not a hook callback, because a retry can be pressed in a
 * composer other than the one that recorded, and the request outlives both.
 *
 * A failure settles WITH its audio, so the notice can offer it back: the
 * gateway deletes its copy of the upload on every exit, which leaves the browser
 * holding the only one.
 */
async function transcribeCapture(blob: Blob, ext: string, sessionId: string | null): Promise<void> {
  // Announced to the inbox rather than tracked by one hook instance: whichever
  // instance is mounted shows the busy state for the slot that is waiting,
  // including one that mounts after the recording page is gone.
  const request = beginTranscription(sessionId)
  try {
    // Fenced: an answer a test reset made stale never arrives, so it logs and settles nothing.
    const res = await settleInThisTest(api.sttTranscribe(blob, ext))
    if (res.error) {
      // eslint-disable-next-line no-console -- surface STT failures for debugging
      console.error('[voice] STT error:', res.error)
      settleTranscription({ id: request.id, error: i18nT('hooks.useVoiceInput.transcription_failed', { error: res.error }), sessionId, capture: { blob, ext, retryable: true } })
    } else settleTranscription({ id: request.id, text: res.text, sessionId })
  } catch (err) {
    // eslint-disable-next-line no-console -- surface transcription failures for debugging
    console.error('[voice] transcription failed:', err)
    settleTranscription({ id: request.id, error: i18nT('hooks.useVoiceInput.transcription_request_failed'), sessionId, capture: { blob, ext, retryable: retryableFailure(err) } })
  }
}

/** Name for a saved recording: sortable, and free of characters a file system refuses. */
function recordingFileName(ext: string, now = new Date()): string {
  return `recording-${now.toISOString().slice(0, 19).replace(/[:T]/g, '-')}.${ext}`
}

/**
 * What the error notice can do with the audio of a failed transcription. Null
 * when there is none: no failure, a failure with nothing recorded, or audio the
 * user has already discarded or retried.
 */
export interface KeptRecording {
  /** False when the gateway refused the audio itself; the notice offers no Retry. */
  retryable: boolean
  /**
   * True while the microphone is held for another capture: Retry is shown but
   * cannot run, because only one transcription request runs at a time.
   */
  retryDisabled?: boolean
  retry: () => void
  save: () => void
  discard: () => void
}

interface Opts {
  streaming?: boolean
  onPartial?: (text: string, sessionId: string | null, parts: TranscriptParts) => void
  /** Fired when streaming endpointing judges the utterance complete, with
   *  whether the next utterance had already begun and when this one's sound began,
   *  where the recognizer told that. */
  onEndpoint?: (nextBegan: boolean, beganAt?: number) => void
  /** Streaming capture stopped; final corrections may still arrive while typing. */
  onCaptureStop?: () => void
  /** Id of the session/slot that currently owns the mic. Snapshotted the
   *  instant a recording starts so the resulting transcript can be attributed
   *  to the slot that initiated it — even if the user switches sessions before
   *  the (async) transcription finishes. */
  sessionId?: string | null
  /**
   * True when this instance's composer is the one on screen for a session, so a
   * batch transcript that settles through the inbox is delivered to THIS `onText`
   * alone rather than to every mounted instance. Composers co-mount (session
   * grid, Crew Members DMs); without a claim each would receive the text and
   * apply its own routing to it. Omit on a host that cannot show any session's
   * composer — it then only receives unclaimed transcripts.
   */
  ownsSession?: (sessionId: string | null) => boolean
  /**
   * True when `onText` can take a batch transcript for a session this instance
   * does NOT currently show (it routes it somewhere durable). When false the
   * inbox never hands this instance unowned text — it keeps the text until an
   * owner appears instead of letting it drop. Explicit: the one production
   * caller (`useComposerVoice`) passes it alongside `ownsSession`; an instance
   * that says nothing accepts nothing unowned.
   */
  acceptsUnowned?: boolean
  /**
   * This instance is unmounting while its streaming transcript is still on its
   * way. Return the live words the composer already shows of it (`span`, if
   * any) and the transcript segment they start at (`from`): the final then
   * settles through the inbox, replacing `span`, wherever its session's
   * composer is by then. Null, or no callback, lets the transcript go with the page.
   */
  handOffStream?: () => { span?: ShownSpan; from: number } | null
}

/** Which capture path produced a transcript. The caller's disarm flags are all
 *  streaming-only concepts, so a batch transcript must be recognisable as such
 *  rather than inferred from whichever mode happens to be selected when it
 *  arrives — the two differ once a transcription outlives the page that
 *  started it. */
export type TranscriptOrigin = 'batch' | 'stream'

export interface TranscriptDelivery {
  (text: string, sessionId: string | null, origin: 'stream', parts: TranscriptParts): void
  /** `replaces`: live words of a handed-over stream that `text` replaces (see `handOffStream`); null when none could be pinned down. */
  (text: string, sessionId: string | null, origin: 'batch', parts?: undefined, replaces?: ShownSpan | null): void
}

export function useVoiceInput(
  onText: TranscriptDelivery,
  opts: Opts = {},
) {
  const [recording, setRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  // The slot that owns the current voice session — set when a recording
  // actually starts (not optimistically on click) and held through its
  // transcription, then cleared when the session ends. Recording/transcribing
  // UI is scoped to this slot so a session's busy state never shows in another
  // session. Sessions are exclusive (one shared mic, and the caller blocks a
  // new start while one is in flight), so a single owner is sufficient — no
  // per-session map or request token is needed. Null when idle.
  const [sessionOwner, setSessionOwner] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The stream's code for *error* ('' without one): the message is text in the
  // language it failed in, so a caller that acts on the cause reads this.
  const [errorCode, setErrorCode] = useState('')
  // The failed request whose audio the inbox still holds, read from the inbox
  // when it settled, with the message that reports it. The audio itself stays
  // in the inbox: this names which held capture the notice is about. Kept apart
  // from `error` so a microphone failure on the next start does not cost the
  // user the recording; the returned `error` shows that failure first and this
  // notice again once it is dismissed.
  const [kept, setKept] = useState<{ id: number; retryable: boolean; message: string } | null>(null)
  const keptRef = useRef(kept)
  keptRef.current = kept
  const errorRef = useRef(error)
  errorRef.current = error
  // What a capture started with `holdReports` has failed with so far: its error
  // and whether it stopped on its own. Null while failures are reported at once.
  const heldRef = useRef<{ error: string | null; code: string; stopped: boolean } | null>(null)
  const [level, setLevel] = useState(0)
  const [deviceLabel, setDeviceLabel] = useState('')
  // The deviceId the live track is ACTUALLY capturing from (may be '' when
  // permission-scoped redaction hides it). This — not the saved preference —
  // is what the source picker renders its checkmark from, so the UI reports
  // the device that is really recording rather than the user's intent.
  const [deviceId, setDeviceId] = useState('')
  // Latest partial hypothesis. Cleared on final/stop so a stale partial cannot
  // be mistaken for the current in-flight recognition result.
  const [partial, setPartial] = useState('')
  // What the recogniser is doing while the live session waits for it: the
  // one-time model download, or the load that follows it. Surfaced to the
  // recording chrome because otherwise the wait is indistinguishable from a hung
  // microphone.
  const [download, setDownload] = useState<SttModelProgress | null>(null)
  // Unthrottled per-frame audio features, written in place by the level meter
  // and sampled by the waveform loop. A ref (not state) on purpose: this
  // updates ~60x/sec and must never trigger a React render.
  const sampleRef = useRef(createAudioSample())
  const mediaRef = useRef<MediaRecorder | null>(null)
  // Mute for a batch recording. The recorder pauses, so the muted stretch is
  // left out of the file instead of sent as silence the transcriber may turn
  // into words.
  const [batchMuted, setBatchMuted] = useState(false)
  const chunksRef = useRef<Blob[]>([])
  /**
   * Re-entrancy latch for the async startup window: a second click during
   * `start()` must not open a second stream or reassign ownership.
   *
   * `startGenRef` scopes it. Releasing the latch is not enough on its own,
   * because the startup that OWNED it is still in flight and its `finally`
   * would clear a newer startup's latch on the way out. Every `start()` takes a
   * generation; the release only fires while that generation is still current.
   */
  const startingRef = useRef(false)
  const startGenRef = useRef(0)
  // The current stream was started `duplex`; read by `follows`.
  const duplexRef = useRef(false)
  // Set by cancel() to tell the pending MediaRecorder.onstop to DROP its audio
  // instead of transcribing it — how Esc discards a batch dictation. A ref (not
  // state) because onstop reads it synchronously at fire time, after cancel()
  // has already returned.
  const discardRef = useRef(false)
  // Monotonic per-recording token. Bumped when a new batch recorder is created;
  // each recorder's onstop closes over its own value. If a newer recording has
  // bumped it by the time an onstop fires (user cancelled then immediately
  // restarted, and the async onstop is late), that onstop is SUPERSEDED and must
  // not touch the shared meter/chunks/ownership — they belong to the new session.
  const recordingEpochRef = useRef(0)
  const levelStopRef = useRef<(() => void) | null>(null)
  // Pre-warm: a mic stream acquired on pointer-down (before the click toggles
  // recording) so capture can begin instantly. getUserMedia + the first audio
  // frame have noticeable latency on macOS; warming during the press closes
  // that gap so the user's opening words aren't lost to a silent warmup window
  // (which Whisper otherwise hallucinates into a canned phrase like "Thank you.").
  const warmRef = useRef<MediaStream | null>(null)
  const warmPromiseRef = useRef<Promise<MediaStream> | null>(null)
  // The saved preference AS IT WAS when `warmRef` was acquired. Comparing this
  // against the current preference is what detects "this stream predates the user's
  // choice" without mistaking an unavoidable device fallback for staleness.
  const warmWantRef = useRef<string | null>(null)
  const warmTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Dismisses the notice on screen. A microphone error is shown ahead of a kept
  // recording, so it goes first; dismissing the kept recording's own notice is
  // the last way back to that audio, so it lets the audio go as well rather
  // than leaving it held with nothing to reach it.
  const clearError = useCallback(() => {
    if (errorRef.current) { setError(null); return }
    const k = keptRef.current
    if (k) discardFailedCapture(k.id)
    keptRef.current = null
    setKept(null)
  }, [])

  // Live active-session id, mirrored every render so start() can snapshot the
  // slot that owns a recording at the exact moment capture begins.
  const sessionIdRef = useRef<string | null>(opts.sessionId ?? null)
  const sessionBefore = sessionIdRef.current
  sessionIdRef.current = opts.sessionId ?? null
  // The session captured when the CURRENT streaming run started, so its
  // partials + final are attributed to the originating slot. (The batch path
  // snapshots a plain local in start() instead — see below.)
  const streamSessionRef = useRef<string | null>(null)

  const streamEnabled = !!opts.streaming && streamingSupported
  // A stream taken over at unmount (see `handOffStream`): its outcome settles
  // through the inbox as this request, since the composer it was writing to is gone.
  const handedOffRef = useRef<{ id: number; sessionId: string | null; span?: ShownSpan; from: number; error?: string } | null>(null)
  const settleHandedOff = useCallback((parts: TranscriptParts) => {
    const handed = handedOffRef.current
    if (!handed) return
    handedOffRef.current = null
    const text = joinTranscript([...parts.parts].slice(handed.from))
    // A decode that failed after some words still delivers them, with its error.
    settleTranscription({ id: handed.id, text: text || undefined, error: handed.error, sessionId: handed.sessionId, replaces: handed.span ?? null })
  }, [])
  const handOffRef = useRef(opts.handOffStream)
  handOffRef.current = opts.handOffStream
  const streamKeepDrain = useCallback(() => {
    const shown = handOffRef.current?.()
    if (!shown) return false
    const sessionId = streamSessionRef.current
    handedOffRef.current = { id: beginTranscription(sessionId).id, sessionId, ...shown }
    return true
  }, [])
  const streamOnError = useCallback((msg: string, code = '') => {
    if (handedOffRef.current) handedOffRef.current.error = msg
    else if (heldRef.current) Object.assign(heldRef.current, { error: msg, code })
    else { setError(msg); setErrorCode(code) }
  }, [])
  const streamOnStopped = useCallback(() => {
    if (heldRef.current) heldRef.current.stopped = true
    else dispatchMcNotification(DICTATION_STOPPED_KIND)
  }, [])
  const optsPartial = opts.onPartial
  const streamOnPartial = useCallback(
    (text: string, parts: TranscriptParts, closed?: boolean) => {
      // Only a socket closing with nothing transcribed ends a handed-over stream
      // here; the other partials have no composer left to show in.
      if (handedOffRef.current) { if (closed) settleHandedOff(parts); return }
      setPartial(text)
      optsPartial?.(text, streamSessionRef.current, parts)
    },
    [optsPartial, settleHandedOff],
  )
  const streamOnFinal = useCallback(
    (text: string, parts: TranscriptParts) => {
      if (handedOffRef.current) { settleHandedOff(parts); return }
      setPartial('')
      if (text) onText(text, streamSessionRef.current, 'stream', parts)
    },
    [onText, settleHandedOff],
  )
  const optsEndpoint = opts.onEndpoint
  const streamOnEndpoint = useCallback(
    (nextBegan: boolean, beganAt?: number) => { optsEndpoint?.(nextBegan, beganAt) },
    [optsEndpoint],
  )
  const streamOnDevice = useCallback(
    (label: string, id: string) => { setDeviceLabel(label); setDeviceId(id) },
    [],
  )
  // Destructure individual members so downstream useCallback deps track
  // stable references (start/stop/recording) instead of the hook's
  // always-new return object literal, preventing memoization churn.
  const { recording: streamRecording, draining: streamDraining, muted: streamMuted, setMuted: streamSetMuted, start: streamStart, stop: streamStop, switchDevice: streamSwitchDevice, cancel: streamCancel, cut: streamCut } = useStreamingStt({
    onPartial: streamOnPartial,
    onFinal: streamOnFinal,
    onCaptureStop: opts.onCaptureStop,
    onError: streamOnError,
    onLevel: setLevel,
    onDevice: streamOnDevice,
    onEndpoint: streamOnEndpoint,
    onDownload: setDownload,
    sampleRef,
    keepDrainOnUnmount: streamKeepDrain,
    onStopped: streamOnStopped,
  })

  // Stop any in-flight streaming session when the user toggles streaming off
  // mid-session. Without this, the WebSocket + Transcribe session leak until
  // unmount — Transcribe bills for the whole idle window. Must live here (not
  // ChatPage) because this hook owns the socket: it reads the socket's own
  // `streamRecording` and calls the socket's own stop, so the session closes on
  // the setting change itself rather than waiting for a caller to observe it.
  useEffect(() => {
    if (!streamEnabled && streamRecording) streamStop()
  }, [streamEnabled, streamRecording, streamStop])

  /**
   * Which transport THIS hook's own utterance is in flight on, or null when it
   * has none.
   *
   * `streamEnabled` cannot answer this. It is the saved preference, so it
   * describes the transport the NEXT utterance will take; flip it while one
   * utterance is open and it names a transport nothing in flight is using. A
   * discard routed off it then lands on the wrong path — closing a socket that
   * was never opened, or skipping the flag that drops a blob still on its way to
   * the transcriber — and the press changes the UI while the utterance survives.
   *
   * Only first-hand signals count: this hook's own socket
   * (`streamRecording`/`streamDraining`) and its own recorder (`recording`).
   * `transcribing` is deliberately NOT read here, because the inbox raises it for
   * whatever request is on display, including one another composer started —
   * routing a discard off someone else's request is how a press aimed at a
   * startup of ours would go to the wrong mechanism.
   */
  const ownTransport: TranscriptOrigin | null =
    streamRecording || streamDraining ? 'stream' : recording ? 'batch' : null
  // Read inside `cancel()`, which fires from a keystroke or a press rather than
  // from a render, so it must see the transport as of that moment.
  const ownTransportRef = useRef(ownTransport)
  ownTransportRef.current = ownTransport
  /**
   * The transport a startup still in flight OPENED with.
   *
   * `ownTransport` cannot see a startup: between the awaits in `start()` there is
   * no socket and no recorder yet, so it reads null, and falling back to the
   * preference there is wrong for the one case that matters — the preference
   * changing inside that same window. The startup then gets discarded down the
   * other transport's path, which for a stream means its socket is never closed.
   *
   * Written before `startingRef` is raised and only ever read while it is still
   * raised, so a value left over from a settled startup can never be consulted
   * and there is nothing to clear.
   */
  const startupTransportRef = useRef<TranscriptOrigin | null>(null)
  /**
   * Whether this hook's stream follows its host from one session to the next: a
   * duplex one (the desktop agent's hands-free session), starting, recording or
   * draining. Its host keeps one field whichever chat it asks, so the chat its
   * first ask makes takes the stream over instead of ending it: the words heard
   * from then on are that chat's, and so is the capture. Any other capture
   * belongs to the session it started in.
   */
  const follows = duplexRef.current
    && (ownTransport === 'stream' || (startingRef.current && startupTransportRef.current === 'stream'))
  if (follows && sessionBefore !== sessionIdRef.current) {
    streamSessionRef.current = sessionIdRef.current
    // A startup takes its owner when it opens, from `streamSessionRef`.
    if (ownTransport === 'stream') setSessionOwner(sessionIdRef.current)
  }

  const stopStream = useCallback(() => {
    if (warmTimerRef.current) { clearTimeout(warmTimerRef.current); warmTimerRef.current = null }
    levelStopRef.current?.()
    levelStopRef.current = null
    setPartial('')
    if (warmRef.current) { warmRef.current.getTracks().forEach(t => t.stop()); warmRef.current = null }
    warmPromiseRef.current = null
    if (mediaRef.current) {
      mediaRef.current.stream.getTracks().forEach(t => t.stop())
      if (mediaRef.current.state !== 'inactive') mediaRef.current.stop()
      mediaRef.current = null
    }
  }, [])

  // Cleanup on unmount — stop mic stream
  useEffect(() => () => { stopStream() }, [stopStream])

  // Latest delivery callback, so a transcription that settles after this
  // instance mounted (including one started by an earlier one) reaches the
  // current consumer rather than a captured stale closure.
  const onTextRef = useRef(onText)
  onTextRef.current = onText
  // Live capture in THIS instance. A transcription reported through the inbox
  // may belong to an earlier instance, and its bookkeeping must never blank the
  // busy state of a recording running here. The batch recorder's own state is
  // read directly (not a mirror) because the two can change in the same tick.
  const streamRecordingRef = useRef(false)
  streamRecordingRef.current = streamRecording
  const capturing = useCallback(
    () => (!!mediaRef.current && mediaRef.current.state !== 'inactive') || streamRecordingRef.current,
    [],
  )
  // The inbox request this instance currently displays as busy, if any.
  const shownRef = useRef<number | null>(null)
  // Latest ownership predicate, read at settle time (not subscribe time) so a
  // host whose on-screen composer changes — a slot switch, entering split mode —
  // answers for the composer it shows NOW.
  const ownsRef = useRef(opts.ownsSession)
  ownsRef.current = opts.ownsSession
  // Explicit flag, no inferred default: every production caller states both
  // `ownsSession` and `acceptsUnowned`, so a legacy "no predicate means take
  // everything" rule would have had no caller and one more branch to reason about.
  const acceptsUnownedRef = useRef(opts.acceptsUnowned ?? false)
  acceptsUnownedRef.current = opts.acceptsUnowned ?? false

  // A batch transcription outlives the component that started it (see
  // voiceTranscriptInbox): leaving Chat unmounts this hook while `/api/stt` is
  // still in flight, so its progress and result are routed through the inbox
  // instead of into a dead closure. Every mounted instance shows the busy state
  // (the mic is one shared device, so every composer's controls must read the
  // same "in flight" fact); the TEXT is delivered once, to the instance whose
  // composer owns the session, and a result that settled with none mounted is
  // drained here on the next mount.
  useEffect(() => subscribeTranscripts({
    begin: request => {
      if (capturing()) return
      shownRef.current = request.id
      setTranscribing(true)
      setSessionOwner(request.sessionId)
    },
    settle: (result, deliver) => {
      // Only the request actually on display releases the busy state, and only
      // while nothing is capturing here: a transcription that settles after this
      // instance started its own session must not blank that session's mic UI.
      if (shownRef.current === result.id) {
        shownRef.current = null
        if (!capturing()) { setTranscribing(false); setSessionOwner(null) }
      }
      if (!deliver) return
      if (result.text) {
        if (result.replaces === undefined) onTextRef.current(result.text, result.sessionId, 'batch')
        else onTextRef.current(result.text, result.sessionId, 'batch', undefined, result.replaces)
        if (result.error) { setError(result.error); setErrorCode('') }
      } else if (result.error) {
        // A failure whose audio the inbox holds is shown through `kept`, which
        // lasts as long as the audio does; any other failure is a plain error.
        const capture = failedCapture(result.id)
        if (capture) {
          const next = { id: result.id, retryable: capture.retryable, message: result.error }
          keptRef.current = next
          setKept(next)
        } else { setError(result.error); setErrorCode('') }
      }
    },
    // The notice was about that audio; with the audio gone it has nothing left
    // to offer, and a retry in flight shows as busy instead.
    release: id => {
      if (keptRef.current?.id !== id) return
      keptRef.current = null
      setKept(null)
    },
    owns: sessionId => ownsRef.current?.(sessionId) === true,
    get acceptsUnowned() { return acceptsUnownedRef.current },
  }), [capturing])

  // Acquire (or reuse) a live mic stream and attach the level meter + device
  // label exactly once. A single in-flight getUserMedia is shared so a
  // pointer-down prewarm and the click-driven start() never double-acquire —
  // start() reuses the same promise the press already kicked off.
  const acquireWarm = useCallback(async (): Promise<MediaStream> => {
    const live = warmRef.current
    if (live && live.getAudioTracks()[0]?.readyState === 'live') {
      // A pre-warmed stream is bound to the device it was acquired with. If the
      // user changed their input since the press, reusing it records from the OLD
      // mic — the setting appears to have no effect until the WARM_IDLE_MS timer
      // happens to drop the stream.
      //
      // The test is "was this acquired under a DIFFERENT preference", not "is the
      // track on the preferred device". Those differ when the `ideal` constraint
      // silently fell back because the chosen mic was busy: the track is then
      // permanently not-the-preference, so a track-based test would discard a
      // working stream and re-acquire on EVERY press, getting the same fallback
      // device back each time. Re-acquiring cannot fix a busy device; the menu
      // already surfaces it (`saved_device_unavailable`, and the label reads the
      // live track), and re-picking the entry is the user's explicit retry.
      if (warmWantRef.current === getPreferredMicId()) return live
      live.getTracks().forEach(t => t.stop())
      warmRef.current = null
      levelStopRef.current?.()
      levelStopRef.current = null
    }
    if (warmPromiseRef.current) return warmPromiseRef.current
    const want = getPreferredMicId()
    const p = acquireMicStream()
    warmPromiseRef.current = p
    try {
      const stream = await p
      // If releaseWarm()/stopStream() nulled (or replaced) the promise ref
      // while we were awaiting -- idle timeout, stop, or unmount -- this
      // acquisition was cancelled. Stop the now-orphaned stream instead of
      // leaking a live mic + level meter that nothing will clean up.
      if (warmPromiseRef.current !== p) {
        stream.getTracks().forEach(t => t.stop())
        throw new Error('mic acquisition cancelled')
      }
      setDeviceLabel(stream.getAudioTracks()[0]?.label || '')
      setDeviceId(activeDeviceId(stream))
      levelStopRef.current = createLevelMeter(stream, setLevel, sampleRef)
      warmWantRef.current = want
      warmRef.current = stream
      return stream
    } finally {
      // Only clear if it's still our promise; a concurrent acquire may have
      // installed a newer one we must not wipe.
      if (warmPromiseRef.current === p) warmPromiseRef.current = null
    }
  }, [])

  // Tear down a pre-warmed (not-yet-recording) stream. No-op once the stream
  // has been handed off to an active recorder (warmRef cleared in start()), so
  // the idle timer can never kill a live recording.
  const releaseWarm = useCallback(() => {
    if (warmTimerRef.current) { clearTimeout(warmTimerRef.current); warmTimerRef.current = null }
    warmPromiseRef.current = null
    if (!warmRef.current) return
    levelStopRef.current?.()
    levelStopRef.current = null
    warmRef.current.getTracks().forEach(t => t.stop())
    warmRef.current = null
    setLevel(0)
    setDeviceLabel(''); setDeviceId('')
  }, [])

  // Pre-warm on pointer-down so the click that follows starts capture instantly.
  //
  // TWO warmups with different owners. The recogniser is warmed for BOTH capture
  // paths, because the model load and its first graph allocation are paid by
  // whichever path speaks first and they are the same cost either way. The
  // microphone is warmed only on the batch path (getUserMedia + the first audio
  // frame have noticeable latency there); the streaming path acquires the mic
  // inside its own start() and warming here would open a second stream.
  //
  // Auto-releases the MIC if recording doesn't start within WARM_IDLE_MS so a
  // press-without-record doesn't hold it open. The model needs no such release:
  // the gateway evicts it on its own idle timer.
  const prewarm = useCallback(() => {
    warmModel()
    if (streamEnabled || !voiceInputSupported || startingRef.current || mediaRef.current) return
    acquireWarm().catch(() => { /* error is surfaced on the actual start() */ })
    if (warmTimerRef.current) clearTimeout(warmTimerRef.current)
    warmTimerRef.current = setTimeout(releaseWarm, WARM_IDLE_MS)
  }, [streamEnabled, acquireWarm, releaseWarm])

  /**
   * Start a capture. `holdReports` keeps its failure (the error and the stopped
   * sound) back until `releaseReports()`, and `cancel()` drops it: for a key
   * press opened before anyone knows whether it is dictation or a shortcut.
   * `duplex` leaves a reply being read aloud playing: the desktop agent's
   * hands-free session listens while it speaks, and its echo canceller and
   * self-echo guard keep the reply out of what it hears. A duplex stream also
   * asks the server to end each utterance on silence, with no model. `wanted`
   * is asked after each wait of the start, before anything more is built (a
   * stream's waits are the microphone, its audio module and the context's
   * resume, `useStreamingStt.start`; a batch start waits for the microphone
   * alone): false releases what the start opened and starts nothing, on either
   * transport.
   */
  const startCapture = useCallback(async (opts?: { holdReports?: boolean; duplex?: boolean; wanted?: () => boolean }) => {
    setError(null)
    if (streamEnabled) {
      // Re-entrancy guard for the async startup window (mirrors the batch path
      // below): a second slot's click during streamStart() must not open a
      // second stream or reassign ownership. Capture the session at click time
      // for partial/final attribution, and assign sessionOwner only AFTER the
      // stream actually starts — so a mid-startup slot switch can't misattribute
      // this stream to the slot now on screen.
      if (startingRef.current) return
      heldRef.current = opts?.holdReports ? { error: null, code: '', stopped: false } : null
      startupTransportRef.current = 'stream'
      startingRef.current = true
      // Stop spoken replies before capture can feed them back into dictation.
      if (!opts?.duplex) window.dispatchEvent(new CustomEvent('voice-stop'))
      const gen = ++startGenRef.current
      duplexRef.current = !!opts?.duplex
      streamSessionRef.current = sessionIdRef.current
      try {
        const streamOpts = { ...(opts?.duplex ? { endpoint: 'vad' as const } : {}), ...(opts?.wanted ? { wanted: opts.wanted } : {}) }
        const started = await streamStart(Object.keys(streamOpts).length ? streamOpts : undefined)
        if (started === false) return
        // Aborted by a slot switch during startup — stop the stream rather than
        // capture invisibly for a slot that is no longer on screen. A stream that
        // `follows` its host moved to the new slot with it.
        if (streamSessionRef.current !== sessionIdRef.current) { streamStop(); return }
        // Cancelled mid-startup: `cancel()` already released the latch and
        // `useStreamingStt.start()` bailed without building a socket, so there is
        // no session to own. Claiming ownership here would advertise a stream
        // that does not exist.
        if (gen !== startGenRef.current) return
        // Capturing again ends the offer for the last failed recording. Only
        // now, not on the press: a start that fails or is cancelled leaves the
        // user with no new audio, so the kept one must still be reachable.
        discardFailedCapture()
        setSessionOwner(streamSessionRef.current)
      } finally {
        // Only if still ours: a cancel (or a later start) has already moved the
        // generation on, and clearing here would unlatch THAT startup.
        if (gen === startGenRef.current) startingRef.current = false
      }
      return
    }
    if (!voiceInputSupported || startingRef.current) return
    heldRef.current = opts?.holdReports ? { error: null, code: '', stopped: false } : null
    startupTransportRef.current = 'batch'
    startingRef.current = true
    if (!opts?.duplex) window.dispatchEvent(new CustomEvent('voice-stop'))
    const gen = ++startGenRef.current
    // Attribute this recording's transcript to the slot that owns the mic RIGHT
    // NOW. Captured as a local (not the ref) so a second recording started in
    // another slot before this one's async transcription returns can't reassign
    // the attribution out from under it.
    const sessionAtStart = sessionIdRef.current
    if (warmTimerRef.current) { clearTimeout(warmTimerRef.current); warmTimerRef.current = null }
    let stream: MediaStream | null = null
    try {
      // Reuse the pre-warmed stream (acquired on pointer-down) so recording
      // starts instantly; otherwise acquire now. acquireWarm sets up the level
      // meter + device label exactly once.
      stream = await acquireWarm()
      // A newer start or a cancel took over while the microphone was acquired (a
      // timed-out start whose grant came late): bow out before touching the warm
      // stream, the chunks or the recording epoch, which may belong to the retry.
      if (gen !== startGenRef.current) return
      warmRef.current = null // ownership transfers to the recorder; releaseWarm now no-ops
      // The user switched slots while the mic was being acquired. Abort instead
      // of starting a recording the now-active slot can neither see nor stop —
      // it would capture invisibly until the user returned to the originating
      // slot. (sessionAtStart is this recording's slot; sessionIdRef.current is
      // the live active slot.) A start its asker no longer wants is released the
      // same way.
      if (sessionAtStart !== sessionIdRef.current || opts?.wanted?.() === false) {
        stream.getTracks().forEach(t => t.stop())
        levelStopRef.current?.()
        levelStopRef.current = null
        setLevel(0)
        setDeviceLabel(''); setDeviceId('')
        if (gen === startGenRef.current) startingRef.current = false
        return
      }
      const mimeType = pickMimeType()
      const mr = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
      chunksRef.current = []
      // This recording's token; a stale prior discard flag must not carry over.
      discardRef.current = false
      const myEpoch = ++recordingEpochRef.current
      mr.ondataavailable = e => { if (e.data.size) chunksRef.current.push(e.data) }
      // A track the browser ends or keeps muted stops the recording with the
      // reason; what was captured before still goes to the transcriber. onstop
      // detaches it, and the guard ignores it for a recorder that is not live.
      // A capture holding its reports keeps the reason until it is released.
      const unwatchTrack = watchTrackHealth(stream, message => {
        if (mediaRef.current !== mr) return
        if (heldRef.current) Object.assign(heldRef.current, { error: message, code: '' })
        else { setError(message); setErrorCode('') }
        stopRef.current()
      })
      mr.onstop = async () => {
        unwatchTrack()
        // Superseded by a newer recording — stop only THIS recorder's own tracks
        // and bow out. Touching the shared meter/level/chunks/ownership here would
        // clobber the new session (cancel-then-immediate-restart race).
        if (recordingEpochRef.current !== myEpoch) {
          stream?.getTracks().forEach(t => t.stop())
          return
        }
        levelStopRef.current?.()
        levelStopRef.current = null
        setLevel(0)
        setBatchMuted(false)
        setDeviceLabel(''); setDeviceId('')
        stream?.getTracks().forEach(t => t.stop())
        // Cancelled (Esc): capture is already torn down above; drop the audio
        // without transcribing so an abandoned dictation never lands in the
        // composer. Clicking the mic remains the commit path.
        if (discardRef.current) { discardRef.current = false; chunksRef.current = []; setSessionOwner(null); return }
        const ext = mimeType.includes('mp4') ? 'mp4' : mimeType.includes('ogg') ? 'ogg' : 'webm'
        const blob = new Blob(chunksRef.current, { type: mimeType || 'audio/webm' })
        if (blob.size < 100) { setSessionOwner(null); return }
        await transcribeCapture(blob, ext, sessionAtStart)
        // The session ends when the transcription settles, and releasing
        // `transcribing`/`sessionOwner` is the subscriber's job — this recorder's
        // own hook instance while it is still mounted, or the next one to mount.
        // Releasing it a second time here would bypass that subscriber's guard
        // and blank the mic UI of a session started since.
      }
      mr.start()
      mediaRef.current = mr
      setBatchMuted(false)
      // Capture is running, so the last failed recording's offer ends here
      // (see the streaming path above for why not earlier).
      discardFailedCapture()
      setRecording(true)
      // Ownership is assigned HERE — when capture actually begins — not
      // optimistically on click. If the user switched slots during the
      // getUserMedia await, sessionAtStart still points at the slot that
      // initiated this recording, so its audio/transcript can never be
      // misattributed to the slot now on screen.
      setSessionOwner(sessionAtStart)
    } catch (e) {
      // Release whatever THIS startup acquired, always — an orphaned track is a
      // live microphone.
      stream?.getTracks().forEach(t => t.stop())
      // Everything else is SHARED state, so only the still-current startup may
      // touch it. A startup abandoned by `cancel()` lands here too (`acquireWarm`
      // throws 'mic acquisition cancelled' once its promise ref has moved on),
      // and without this guard it would tear down the replacement session the
      // user just started: nulling the warm promise it is awaiting, clearing its
      // ownership, and surfacing a mic error for a recording that is running fine.
      if (gen !== startGenRef.current) return
      if (warmTimerRef.current) { clearTimeout(warmTimerRef.current); warmTimerRef.current = null }
      levelStopRef.current?.()
      levelStopRef.current = null
      setLevel(0)
      setDeviceLabel(''); setDeviceId('')
      stream?.getTracks().forEach(t => t.stop())
      warmRef.current = null
      warmPromiseRef.current = null
      setSessionOwner(null)
      if (heldRef.current) Object.assign(heldRef.current, { error: humanizeMicError(e), code: '' })
      else { setError(humanizeMicError(e)); setErrorCode('') }
    }
    if (gen === startGenRef.current) startingRef.current = false
  }, [streamEnabled, streamStart, streamStop, acquireWarm])

  /**
   * End the current utterance of a live stream and start the next on the same
   * socket. False when no stream of this hook's is recording, so the caller
   * knows nothing was cut.
   */
  const cut = useCallback((): boolean => {
    if (ownTransportRef.current !== 'stream' || !streamRecording) return false
    streamCut()
    setPartial('')
    return true
  }, [streamCut, streamRecording])

  /** Report what a `holdReports` capture held back, and stop holding: it was dictation. */
  const releaseReports = useCallback(() => {
    const held = heldRef.current
    heldRef.current = null
    if (held?.stopped) dispatchMcNotification(DICTATION_STOPPED_KIND)
    if (held?.error) { setError(held.error); setErrorCode(held.code) }
  }, [])

  // `stop` and `cancel` are declared below and read through refs so the
  // capture path and the deadline can reach them.
  const stopRef = useRef<() => void>(() => {})
  const cancelRef = useRef<() => void>(() => {})

  /**
   * Start capture, bounded by {@link VOICE_START_DEADLINE_MS}: a startup still
   * pending then, and not waiting on the microphone permission prompt, is
   * cancelled with an error, and the returned promise settles,
   * so neither this hook's latch nor a caller awaiting it stays held.
   */
  const start = useCallback((opts?: { holdReports?: boolean; duplex?: boolean; wanted?: () => boolean }) => {
    const genBefore = startGenRef.current
    const run = startCapture(opts)
    // Refused by the latch or unsupported: no startup of ours to bound.
    if (startGenRef.current === genBefore) return run
    const gen = startGenRef.current
    let timer: ReturnType<typeof setTimeout> | undefined
    const deadline = new Promise<void>(resolve => {
      const expire = async () => {
        const live = () => gen === startGenRef.current && startingRef.current
        // An open permission prompt restarts the window instead of failing a
        // grant the person is still deciding on.
        if (live() && await micPermissionPrompting()) {
          timer = setTimeout(expire, VOICE_START_DEADLINE_MS)
          return
        }
        if (live()) {
          cancelRef.current()
          setError(i18nT('hooks.useVoiceInput.microphone_start_timed_out'))
          setErrorCode('')
        }
        resolve()
      }
      timer = setTimeout(expire, VOICE_START_DEADLINE_MS)
    })
    return Promise.race([run, deadline]).finally(() => clearTimeout(timer))
  }, [startCapture])

  const stop = useCallback(() => {
    // Routed on the utterance in flight, never on the preference: the preference
    // names the transport the NEXT utterance will take, so a flip mid-utterance
    // sends the commit to the other transport's mechanism — closing a socket that
    // was never opened while the live recorder keeps capturing, and the press
    // clears the UI while the microphone stays hot. A startup counts as in flight
    // and is consulted second, because between the awaits in `start()` there is no
    // socket and no recorder for the live read to see. Only with neither does the
    // preference decide, and there the press has no capture to end.
    const startupTransport = startingRef.current ? startupTransportRef.current : null
    const transport = ownTransportRef.current ?? startupTransport
    if (transport ? transport === 'stream' : streamEnabled) { streamStop(); return }
    setPartial('')
    levelStopRef.current?.()
    levelStopRef.current = null
    if (mediaRef.current && mediaRef.current.state !== 'inactive') {
      mediaRef.current.stop()
      mediaRef.current = null
    }
    setRecording(false)
  }, [streamEnabled, streamStop])
  stopRef.current = stop

  // Cancel (discard) — end capture WITHOUT transcribing. Esc routes here so a
  // mistaken or abandoned dictation is thrown away instead of committed; the
  // mic button stays the commit (stop + transcribe) path. Batch: flag the
  // pending onstop to drop its blob before it reaches the transcriber. Streaming:
  // stop the socket and clear the live hypothesis — the caller additionally
  // disarms the draining final and restores the pre-dictation composer text.
  const cancel = useCallback(() => {
    // A discarded capture's held-back failure goes with it.
    heldRef.current = null
    if (warmTimerRef.current) { clearTimeout(warmTimerRef.current); warmTimerRef.current = null }
    // Read BEFORE the latch is released below: a startup still in flight is the
    // request this discard is ending, and its transport is the only honest answer
    // for a window in which no socket or recorder exists yet.
    const startupTransport = startingRef.current ? startupTransportRef.current : null
    // Abandon any startup still in flight and RELEASE the re-entrancy latch, so a
    // replacement press can start a new session immediately instead of being
    // swallowed. Without this, cancelling while `getUserMedia` is still awaiting
    // the permission dialog left the latch held for as long as that dialog stayed
    // open — nothing settles that await, so `start()` returned early and the next
    // press recorded nothing at all. Bumping the generation is what makes the
    // release safe: the abandoned startup's own teardown can no longer clear the
    // latch a newer start may already hold, and it will not claim ownership of a
    // stream `useStreamingStt` has already bailed on.
    startGenRef.current++
    startingRef.current = false
    setPartial('')
    // Routed on the utterance in flight, never on the preference: a preference
    // flipped mid-utterance would otherwise send the discard down the other
    // transport's path, where it closes a socket that was never opened and
    // leaves the blob it should have dropped on its way to the transcriber.
    // A startup counts as in flight and is consulted second, because between the
    // awaits in `start()` there is no socket and no recorder for the live read to
    // see. Only with neither does the preference decide, and there the press is
    // releasing a warm mic, which exists on the batch path alone.
    const transport = ownTransportRef.current ?? startupTransport
    if (transport ? transport === 'stream' : streamEnabled) { streamCancel(); setSessionOwner(null); return }
    if (mediaRef.current && mediaRef.current.state !== 'inactive') {
      // onstop drops the blob (see discardRef) and tears down the meter + stream.
      discardRef.current = true
      mediaRef.current.stop()
      mediaRef.current = null
    } else {
      // Pressed before capture began (prewarm only) — release the warm mic.
      releaseWarm()
    }
    setRecording(false)
    setSessionOwner(null)
  }, [streamEnabled, streamCancel, releaseWarm])
  cancelRef.current = cancel

  // Drop a stale owner once streaming is the transport and no session of any kind
  // is in flight here. `streamEnabled` is the saved preference, not a first-hand
  // signal, so it cannot stand in for "this hook owns a stream": it is equally
  // true of a live BATCH capture while the preference says streaming. Flipping
  // the preference to streaming under such a capture would otherwise fire this
  // and null the owner of a recording that is still running — so the first-hand
  // recorder flag has to be false too, for the same reason `stop()`, `cancel()`
  // and `isRecording` route on the transport in flight rather than on the
  // preference. Only then is there genuinely nothing to own. An inbox request on
  // display here (a stream handed over by an earlier instance, still draining)
  // keeps its owner until it settles.
  useEffect(() => {
    if (streamEnabled && !streamRecording && !streamDraining && !recording && !startingRef.current && shownRef.current === null) setSessionOwner(null)
  }, [streamEnabled, streamRecording, streamDraining, recording])

  /**
   * Whether THIS hook's own capture is live.
   *
   * Routed on the transport in flight rather than on the preference, for the same
   * reason `stop()` and `cancel()` are: with the preference flipped mid-utterance
   * the flag belonging to the other transport is idle, so this reads false while
   * the microphone is still capturing — and every control gated on it, up to and
   * including `toggle`'s choice of stop over start, stops reaching the capture.
   *
   * Draining is not capture: a stream that has stopped recording reads false here
   * and surfaces through `transcribing` instead.
   */
  const isRecording = ownTransport === 'stream' ? streamRecording : ownTransport === 'batch' ? recording : false
  const toggle = useCallback(() => { if (isRecording) stop(); else start() }, [isRecording, start, stop])
  const muted = ownTransport === 'stream' ? streamMuted : ownTransport === 'batch' ? batchMuted : false
  /**
   * Mute or unmute the capture in flight. Returns whether it is now in the
   * requested state; false when nothing is capturing.
   *
   * Batch pauses the recorder and disables the track, so the meter reads zero
   * and the file has a gap rather than silence. Either step failing stops the
   * recording: a mute that cannot be confirmed must not keep recording.
   */
  const setMuted = useCallback((next: boolean): boolean => {
    if (ownTransportRef.current === 'stream') return streamSetMuted(next)
    const mr = mediaRef.current
    if (!mr || mr.state === 'inactive') return false
    const tracks = mr.stream.getAudioTracks()
    try {
      if (next && tracks.length === 0) throw new Error('no audio track')
      if (next && mr.state === 'recording') mr.pause()
      if (!next && mr.state === 'paused') mr.resume()
    } catch {
      stop()
      return false
    }
    tracks.forEach(t => { t.enabled = !next })
    setBatchMuted(next)
    if (next) setLevel(0)
    return true
  }, [streamSetMuted, stop])
  /**
   * Change the capture device from the in-chat picker.
   *
   * Two behaviors, deliberately different and surfaced to the user by
   * `deviceSwitchIsLive`:
   *
   * - **Streaming session live** — hot-swap the source node; the WebSocket and
   *   everything already transcribed survive (see `useStreamingStt.switchDevice`).
   * - **Otherwise** — persist the preference and drop any pre-warmed stream so
   *   the next press acquires the new device. `MediaRecorder` cannot change its
   *   source mid-recording, and splicing two blobs (or restarting and discarding
   *   what was said) is worse than applying it to the next utterance.
   */
  const switchDevice = useCallback(async (deviceId: string) => {
    if (streamEnabled && streamRecording) { await streamSwitchDevice(deviceId); return }
    setPreferredMicId(deviceId)
    // Invalidate the pre-warm so the next press honors the new choice; without
    // this the stale-device check would do it, but only after re-entering start().
    //
    // The in-flight promise must go too, not just the settled stream: acquireWarm
    // returns `warmPromiseRef.current` BEFORE any staleness check, so a getUserMedia
    // still resolving from the old device would be handed back whole — the next
    // recording captures the previous mic and only the one after is correct. That is
    // the very defect class this picker exists to remove, just in a ~50-200ms window
    // (longer on a first permission grant). Nulling the ref is how releaseWarm() and
    // stopStream() already cancel an in-flight acquisition: the awaiting branch sees
    // `warmPromiseRef.current !== p`, stops the orphaned stream, and rejects.
    warmPromiseRef.current = null
    if (warmRef.current) {
      warmRef.current.getTracks().forEach(t => t.stop())
      warmRef.current = null
      levelStopRef.current?.()
      levelStopRef.current = null
      setLevel(0)
      setDeviceLabel(''); setDeviceId('')
    }
  }, [streamEnabled, streamRecording, streamSwitchDevice])

  /** True when `switchDevice` takes effect immediately rather than next recording. */
  const deviceSwitchIsLive = streamEnabled && streamRecording

  /**
   * Can the utterance in flight still be called off?
   *
   * Answered from the ACTIVE transport, so a preference flipped mid-request
   * cannot make it lie. Streaming is the one transport whose drain can be ended:
   * the audio is held against a socket this hook owns, so `cancel()` closes it
   * and the final never arrives. Batch has no drain to end — capture is over and
   * the blob is already POSTed, so `cancel()` reaches nothing on the wire and the
   * transcript lands anyway. A batch dictation is discardable only while its
   * capture still runs, which is a different window from this one.
   *
   * So `streamDraining` IS the whole answer, and reading it here rather than in
   * the UI keeps the rule beside `cancel()`, whose routing decides whether a
   * press does anything at all.
   */
  const drainCancellable = !!streamDraining

  // The kept recording's three exits. Each acts on the request its notice is
  // about (`kept.id`), so a press that races a newer failure cannot act on audio
  // the user has not been shown.
  const retryKept = useCallback(() => {
    const k = keptRef.current
    // Not while this instance is starting or running a capture: the retry would
    // run beside that recording's upload (the composer extends this to every
    // composer through its shared microphone owner).
    if (!k?.retryable || capturing() || startingRef.current) return
    // Taking the capture releases it, which clears this notice on every
    // composer showing it; the attempt's own busy state and outcome follow
    // through the inbox like any recording's.
    const taken = takeFailedCapture(k.id)
    if (taken) void transcribeCapture(taken.capture.blob, taken.capture.ext, taken.sessionId)
  }, [capturing])
  const saveKept = useCallback(() => {
    const k = keptRef.current
    const capture = k ? failedCapture(k.id) : null
    // Kept after saving: the copy on disk does not make a retry any less useful.
    if (capture) downloadBlob(capture.blob, recordingFileName(capture.ext))
  }, [])
  const discardKept = useCallback(() => {
    const k = keptRef.current
    if (k) discardFailedCapture(k.id)
    keptRef.current = null
    setKept(null)
  }, [])
  const keptRecording = useMemo<KeptRecording | null>(
    () => kept ? { retryable: kept.retryable, retry: retryKept, save: saveKept, discard: discardKept } : null,
    [kept, retryKept, saveKept, discardKept],
  )
  // One notice at a time: a microphone failure is about what the user is doing
  // now, so it shows first, and the kept recording's notice, with its actions,
  // returns when it is dismissed.
  const shownError = error ?? kept?.message ?? null
  const shownKept = error ? null : keptRecording

  return { recording: isRecording, muted, setMuted, transcribing: transcribing || !!streamDraining, transport: ownTransport, drainCancellable, sessionOwner, follows, streamEnabled, toggle, start, stop, cancel, cut, releaseReports, prewarm, error: shownError, errorCode: error ? errorCode : '', keptRecording: shownKept, level, deviceLabel, deviceId, clearError, partial, download, sampleRef, switchDevice, deviceSwitchIsLive }
}
