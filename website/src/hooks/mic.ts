import { safeSetItem } from '../utils/safeStorage'
import { i18nT } from '../i18n/t'
import { closeContext } from '../lib/audioContext'

// Shared microphone helpers for voice input.
//
// Centralizes the bits both capture paths (batch `useVoiceInput` and streaming
// `useStreamingStt`) need: a persisted preferred input device, getUserMedia
// constraints honoring it, human-readable error mapping, a live input-level
// meter, and device enumeration for the settings picker.

const MIC_DEVICE_KEY = 'mc-mic-device-id'

/** Preferred input deviceId. Empty string means "system default". */
export function getPreferredMicId(): string {
  try {
    return localStorage.getItem(MIC_DEVICE_KEY) || ''
  } catch {
    return ''
  }
}

export function setPreferredMicId(id: string): void {
  try {
    if (id) safeSetItem(MIC_DEVICE_KEY, id)
    else localStorage.removeItem(MIC_DEVICE_KEY)
  } catch {
    /* localStorage unavailable — fall back to default device */
  }
}

/**
 * True when a getUserMedia rejection means "this specific device could not be
 * opened", as opposed to "the user or OS refused the microphone".
 *
 * Session start falls back to the system default on these; a permission denial
 * is never laundered into a second attempt. Must stay in step with
 * {@link humanizeMicError}, which classifies the same names — they drifted once
 * (AbortError missing here while humanizeMicError already grouped it with
 * NotReadableError), which made a saved device that merely failed to OPEN
 * unstartable instead of degrading to the default. `mic.acquire.test.ts` pins
 * the two together behaviourally, which is the guard that actually holds; a
 * shared table would not, and a module-level one is a new ALL-CAPS string table
 * the i18n strict gate rejects at zero tolerance.
 *
 * A switch rather than a Set for that last reason: the same shape
 * `humanizeMicError` below already uses.
 */
function isDeviceUnavailable(name: string): boolean {
  switch (name) {
    case 'OverconstrainedError': // constraints unsatisfiable — device gone
    case 'NotFoundError':        // no such device
    case 'NotReadableError':     // held by another app
    case 'AbortError':           // driver / hardware failure while opening
      return true
    default:
      return false
  }
}

/** The processing every capture asks for: the reply the speakers play is taken
 *  out of what the microphone hears, and so is steady noise. */
export const CAPTURE_PROCESSING = { echoCancellation: true, noiseSuppression: true, autoGainControl: true } as const

/**
 * Acquire the microphone stream, honoring the device choice with `exact`
 * semantics so a chosen device is either truly opened or the failure is
 * visible — `ideal` was tried first and silently handed back the previous
 * device, which made the picker a lie (the dropdown moved, the audio didn't).
 *
 * Two calling modes:
 *
 * - `acquireMicStream()` — session start. Requests the SAVED preference with
 *   `exact`; when that device is gone (unplugged: OverconstrainedError /
 *   NotFoundError) or cannot be opened (held by another app, or a driver /
 *   hardware failure: NotReadableError / AbortError), falls back to the
 *   system default so voice input still works. That fallback set is exactly
 *   the one `humanizeMicError` treats as "not a permission problem" — keeping
 *   the two in step is what stops a saved device that merely failed to OPEN
 *   from making voice input unstartable until the user clears the preference.
 *   The fallback is no longer silent in effect: callers report the live
 *   track's device (see {@link activeDeviceId}) and the picker renders THAT,
 *   so a fallback shows up as the checkmark staying off the saved device.
 * - `acquireMicStream(deviceId)` — an EXPLICIT user pick (device switch).
 *   `exact`, no fallback: if the pick cannot be honored the caller keeps the
 *   old stream and surfaces the error, instead of pretending the switch
 *   happened. `''` means "system default".
 *
 * Permission errors (NotAllowedError/SecurityError) always propagate — a
 * denial must never be retried into a different constraint.
 *
 * Every capture asks for the echo canceller, noise suppression and automatic
 * gain ({@link CAPTURE_PROCESSING}) by name. They are the browser's defaults,
 * so dictation hears what it always heard; naming them keeps them on for the
 * desktop agent's hands-free session, which listens while a reply plays.
 */
export async function acquireMicStream(exactId?: string): Promise<MediaStream> {
  const explicit = exactId !== undefined
  const id = explicit ? exactId : getPreferredMicId()
  if (!id) return navigator.mediaDevices.getUserMedia({ audio: { ...CAPTURE_PROCESSING } })
  try {
    return await navigator.mediaDevices.getUserMedia({ audio: { ...CAPTURE_PROCESSING, deviceId: { exact: id } } })
  } catch (e) {
    if (explicit) throw e
    if (isDeviceUnavailable((e as { name?: string } | null)?.name || '')) {
      return navigator.mediaDevices.getUserMedia({ audio: { ...CAPTURE_PROCESSING } })
    }
    throw e
  }
}

/**
 * Ask the desktop shell to offer an OS-level recovery route for a mic denial.
 *
 * In a browser the toast is the whole story — the user re-grants via the
 * omnibox. In the packaged app it is a dead end: macOS's mic prompt is one-shot,
 * so once denied the OS never asks again and page JS cannot open System
 * Settings. The shell re-checks the real OS status and shows the Privacy pane
 * only if macOS is the one refusing. No-op in a plain browser, and best-effort
 * everywhere — telling the user why must never be what throws.
 */
export function reportMicDenied(): void {
  try {
    ;(window as { electronAPI?: { reportMicDenied?: () => void } }).electronAPI?.reportMicDenied?.()
  } catch {
    /* no shell bridge (browser), or IPC unavailable */
  }
}

/** True when a getUserMedia rejection means "the user/OS refused", not "no device". */
function isPermissionDenial(e: unknown): boolean {
  const name = (e as { name?: string } | null)?.name || ''
  return name === 'NotAllowedError' || name === 'SecurityError'
}

/**
 * Report a mic failure to the shell when — and only when — it was a denial.
 *
 * For capture paths that do NOT route through `humanizeMicError` (they show no
 * message, or their own), so a denial still gets its OS-level recovery route.
 */
export function reportIfMicDenied(e: unknown): void {
  if (isPermissionDenial(e)) reportMicDenied()
}

/**
 * The deviceId a live stream is ACTUALLY capturing from, or `''` when unknown.
 *
 * This is the only trustworthy answer to "which mic am I recording?": the
 * session-start path in {@link acquireMicStream} still falls back to the
 * default device when the saved one is gone or busy, so a stream acquired
 * while asking for device B may well be on device A. Comparing
 * this against {@link getPreferredMicId} is what detects both a stale saved id
 * and a pre-warmed stream that predates the user's choice.
 */
export function activeDeviceId(stream: MediaStream | null | undefined): string {
  const track = stream?.getAudioTracks()[0]
  if (!track) return ''
  try {
    return track.getSettings().deviceId || ''
  } catch {
    return ''
  }
}

/** True when *stream* is live but not capturing from the user's saved choice. */
export function isDeviceStale(stream: MediaStream | null | undefined): boolean {
  const want = getPreferredMicId()
  if (!want) return false // "system default" is whatever the OS says right now
  const got = activeDeviceId(stream)
  // An unknown id (permission-scoped redaction) is not evidence of a mismatch;
  // treating it as stale would re-acquire the mic on every check.
  return !!got && got !== want
}

/** Map a getUserMedia rejection to a short, human-readable message. */
export function humanizeMicError(e: unknown): string {
  const name = (e as { name?: string } | null)?.name || ''
  switch (name) {
    case 'NotAllowedError':
    case 'SecurityError':
      // The chokepoint most mic capture paths funnel their failure through, so
      // the recovery hand-off lives here rather than in each hook. Paths that
      // don't produce a message call reportIfMicDenied() directly.
      reportMicDenied()
      return i18nT('hooks.mic.microphone_permission_denied_allow_mic_access_in')
    case 'NotFoundError':
    case 'OverconstrainedError':
      return i18nT('hooks.mic.no_microphone_found_connect_one_or_pick_a_differ')
    case 'NotReadableError':
    case 'AbortError':
      // Same pair as isDeviceUnavailable above — if you add a name to one,
      // add it to the other, or a device that failed to open stops degrading
      // to the default. mic.acquire.test.ts fails if they diverge.
      return i18nT('hooks.mic.microphone_is_unavailable_another_app_may_be_usi')
    default:
      return i18nT('hooks.mic.could_not_start_the_microphone')
  }
}

/**
 * How long a capture track may stay muted before it counts as withheld. WebKit
 * mutes a fresh track for a moment before audio flows, so an immediate report
 * would be a false alarm on every press.
 */
export const TRACK_MUTE_GRACE_MS = 1500

/**
 * Watch a capture stream's audio track for the browser ending it or keeping it
 * muted past {@link TRACK_MUTE_GRACE_MS}. Either one means no audio is arriving
 * while the level reads 0, which otherwise looks exactly like a silent speaker.
 *
 * Calls `onFailure` at most once, with the message to show. Returns the detach
 * function; every teardown path must call it so a stale stream never reports
 * into a newer capture. A track that cannot be listened to is not watched.
 */
export function watchTrackHealth(stream: MediaStream, onFailure: (message: string) => void): () => void {
  const track = stream.getAudioTracks()[0]
  if (typeof track?.addEventListener !== 'function') return () => {}
  let muteTimer: ReturnType<typeof setTimeout> | null = null
  const clearMuteTimer = () => {
    if (muteTimer !== null) clearTimeout(muteTimer)
    muteTimer = null
  }
  const detach = () => {
    clearMuteTimer()
    track.removeEventListener('mute', onMute)
    track.removeEventListener('unmute', clearMuteTimer)
    track.removeEventListener('ended', onEnded)
  }
  const fail = (message: string) => {
    detach()
    onFailure(message)
  }
  function onMute() {
    clearMuteTimer()
    muteTimer = setTimeout(() => fail(i18nT('hooks.mic.browser_muted_the_microphone')), TRACK_MUTE_GRACE_MS)
  }
  function onEnded() {
    fail(i18nT('hooks.mic.microphone_disconnected_by_browser'))
  }
  track.addEventListener('mute', onMute)
  track.addEventListener('unmute', clearMuteTimer)
  track.addEventListener('ended', onEnded)
  if (track.muted) onMute()
  return detach
}

/**
 * Whether the browser's microphone permission is still unanswered. A startup
 * waiting on that prompt is the person deciding, not a stuck start. A browser
 * that cannot say (no Permissions API, or no `microphone` name) reads `false`.
 */
export async function micPermissionPrompting(): Promise<boolean> {
  try {
    const status = await navigator.permissions?.query({ name: 'microphone' })
    return status?.state === 'prompt'
  } catch {
    return false
  }
}

/**
 * Per-frame audio features for visualizer consumers.
 *
 * Distinct from the `onLevel` callback below on purpose. `onLevel` feeds React
 * state and a CSS-width bar, so it is throttled to ~15fps and quantized to 25
 * steps to bound re-renders. This struct is instead written IN PLACE every
 * animation frame into a caller-owned ref, so a render loop can read it without
 * causing a React re-render.
 */
export interface AudioSample {
  /** Envelope-smoothed RMS in [0, 1]. */
  level: number
  /** Decaying transient spike in [0, 1], for onset-driven accents. */
  onset: number
}

export function createAudioSample(): AudioSample {
  return { level: 0, onset: 0 }
}

/** Envelope time constants. Fast attack, slow release: without the asymmetry
 * every consonant reads as a strobe rather than as speech. */
const ATTACK_SECS = 0.05
const RELEASE_SECS = 0.25
const ONSET_DECAY_SECS = 0.11

/**
 * Attach a live RMS level meter to a stream. Calls `onLevel` with a value in
 * [0, 1], throttled to ~15fps and only when the (quantized) level changes, so
 * it bounds re-renders of the consuming component during recording. Returns a
 * stop function that tears down the RAF loop + AudioContext and emits 0.
 *
 * When `sampleRef` is supplied, the same analyser additionally writes richer
 * per-frame features into it (see {@link AudioSample}) with no throttling and
 * no React involvement. One AudioContext, one analyser, two consumers.
 */
export function createLevelMeter(
  stream: MediaStream,
  onLevel: (v: number) => void,
  sampleRef?: { current: AudioSample },
): () => void {
  let stopped = false
  let raf = 0
  let lastEmit = 0
  let lastQuantized = -1
  let lastFrame = 0
  let prevRms = 0
  let ctx: AudioContext | null = null
  try {
    ctx = new AudioContext()
    const source = ctx.createMediaStreamSource(stream)
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 512
    source.connect(analyser)
    // Worklet/analyser output is never routed to destination — no echo.
    const buf = new Uint8Array(analyser.frequencyBinCount)
    const tick = (t: number) => {
      if (stopped) return
      analyser.getByteTimeDomainData(buf)
      let sum = 0
      for (let i = 0; i < buf.length; i++) {
        const v = (buf[i] - 128) / 128
        sum += v * v
      }
      // Light gain so ordinary speech visibly moves the meter.
      const rms = Math.min(1, Math.sqrt(sum / buf.length) * 2.2)
      const q = Math.round(rms * 25) / 25
      if (t - lastEmit > 66 && q !== lastQuantized) {
        lastQuantized = q
        lastEmit = t
        onLevel(q)
      }
      if (sampleRef) {
        // Clamp dt so a backgrounded tab (or the very first frame, where
        // lastFrame is 0) can't jump the envelope by a huge step on resume.
        const dt = lastFrame ? Math.min(0.05, Math.max(0, (t - lastFrame) / 1000)) : 0
        lastFrame = t
        const s = sampleRef.current
        const tau = rms > s.level ? ATTACK_SECS : RELEASE_SECS
        s.level += (rms - s.level) * (1 - Math.exp(-dt / tau))
        s.onset = Math.max(
          s.onset * Math.exp(-dt / ONSET_DECAY_SECS),
          Math.min(1, Math.max(0, rms - prevRms) * 5.5),
        )
        prevRms = rms
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
  } catch {
    /* AudioContext unavailable — recording still works, just no meter */
  }
  return () => {
    stopped = true
    if (raf) cancelAnimationFrame(raf)
    closeContext(ctx)
    if (sampleRef) {
      sampleRef.current.level = 0
      sampleRef.current.onset = 0
    }
    onLevel(0)
  }
}

/**
 * The deviceId Chromium (and so Electron) gives its "follow the OS default"
 * pseudo-device. Safari and Firefox list no such entry.
 */
export const DEFAULT_PSEUDO_DEVICE_ID = 'default'

/** Chromium's label for the pseudo-device: "Default - <real device name>". */
const DEFAULT_LABEL_PREFIX = /^default\s*[-\u2013\u2014:]\s*/i

/**
 * A device label with Chromium's "Default - " prefix removed, so a track opened
 * on the system default is named the same way the picker names it.
 */
export function stripDefaultPrefix(label: string): string {
  const trimmed = label.trim()
  return DEFAULT_LABEL_PREFIX.test(trimmed) ? trimmed.replace(DEFAULT_LABEL_PREFIX, '').trim() : trimmed
}

/**
 * Name of the microphone the system default currently resolves to, or `''`
 * when the browser does not say.
 *
 * Chromium labels its `default` entry "Default - <name>" and gives it the real
 * device's groupId, so the prefix is stripped, or else the sibling sharing that
 * groupId supplies the name. A label with neither shape (Chromium's fake capture
 * device reads "Fake Default Audio Input") is used as is. Safari and Firefox
 * have no `default` entry, and labels are blank before mic permission, so both
 * answer `''` and the caller shows plain "System default".
 */
export function defaultMicName(devices: MediaDeviceInfo[]): string {
  const pseudo = devices.find(d => d.deviceId === DEFAULT_PSEUDO_DEVICE_ID)
  const label = pseudo?.label.trim() ?? ''
  if (!pseudo || !label) return ''
  if (DEFAULT_LABEL_PREFIX.test(label)) return stripDefaultPrefix(label)
  const sibling = pseudo.groupId
    ? devices.find(d => d !== pseudo && d.groupId === pseudo.groupId && d.label.trim())
    : undefined
  return sibling ? sibling.label.trim() : label
}

/**
 * The devices a picker offers as their own rows, beside its "System default" row.
 *
 * Chromium's `default` pseudo-device follows the OS default, which is the same
 * choice as "System default", so it names that row (see `defaultMicName`)
 * instead of being a second one. Before mic permission a device can have an
 * empty deviceId, which is also what "System default" saves, so it cannot be
 * picked separately either. Both pickers, Settings and the composer's
 * `MicSourceMenu`, read their rows from here.
 */
export function selectableMicrophones(devices: MediaDeviceInfo[]): MediaDeviceInfo[] {
  return devices.filter(d => d.deviceId !== '' && d.deviceId !== DEFAULT_PSEUDO_DEVICE_ID)
}

/**
 * List audio input devices. Device labels are only populated after the page
 * has been granted microphone access at least once; before that, labels are
 * empty strings (callers should show a fallback name or a grant affordance).
 */
export async function listMicrophones(): Promise<MediaDeviceInfo[]> {
  try {
    if (!navigator.mediaDevices?.enumerateDevices) return []
    const devices = await navigator.mediaDevices.enumerateDevices()
    return devices.filter(d => d.kind === 'audioinput')
  } catch {
    return []
  }
}
