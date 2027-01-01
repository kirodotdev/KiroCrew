/**
 * Voice dictation for ONE composer — chat-core P3-b (composer layer).
 *
 * Everything a host needs to give its `ChatInput` a working microphone: the STT
 * config read, the `useVoiceInput` engine, caret-anchored transcript splicing,
 * the disarm flags that keep a late partial/final out of a composer the user
 * already sent or cancelled, the slot-switch teardown, and the "voice needs
 * setting up" modal state. Extracted verbatim from `ChatPage` so a second host
 * (`ChatPane`: split panes, Crew Members DMs) mounts the same behaviour instead
 * of a copy.
 *
 * What stays with the host, injected through `ComposerVoiceHost`:
 *   - the composer's text (`inputRef` + `setInput`);
 *   - whether its composer is the one on screen for a session
 *     (`isComposerFor`) — ChatPage has one composer over many slots and answers
 *     with its draft-settlement refs, a pane's composer IS its slot's;
 *   - what to do with a batch transcript for a session whose composer is not on
 *     screen (`deliverOffScreen`) — ChatPage appends it to that slot's persisted
 *     draft; a host without a draft store omits it and the text is dropped, the
 *     legacy off-screen streaming behaviour;
 *   - the endpointer's auto-submit (`onAutoSubmit`);
 *   - whether to own the global push-to-talk key binding (`pushToTalk`) —
 *     exactly one host per document, or a keystroke opens N microphones.
 *
 * ONE MIC. The engine is per instance, so a second instance would happily open a
 * second capture. A module-level owner slot makes capture exclusive across every
 * mounted composer: `startVoice` refuses while another instance holds it, and
 * `micBusyElsewhere` lets the host render its controls as busy — the same
 * treatment `voiceTranscribeActive` already gives a transcription in flight
 * (which is global through the inbox, see voiceTranscriptInbox).
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { i18nT } from '../../i18n/t'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { isRelayedPane } from '../../lib/basePath'
import { providerLabel } from '../../lib/sttProviders'
import { parseSpeechProviders, speechProviderNotice } from '../../lib/speechProviders'
import {
  joinTranscript, mapSelectionThroughWrite, spliceDictationText,
} from '../../lib/dictationText'
import type { DictationCaret, DictationSplice, TranscriptParts } from '../../lib/dictationText'
import { useDuplexListens } from '../../lib/duplexVoice'
import {
  initialDictationSpanState,
  step as stepDictationSpan,
} from '../../lib/dictationSpan'
import type {
  DictationSpanEvent,
  DictationSpanInput,
  DictationSpanResult,
} from '../../lib/dictationSpan'
import {
  useVoiceInput,
  voiceInputSupported,
  type TranscriptDelivery,
  type TranscriptOrigin,
} from '../../hooks/useVoiceInput'
import { usePushToTalk } from '../../hooks/usePushToTalk'
import { DICTATION_MUTE_TOGGLE_EVENT } from '../../lib/dictationMute'
import type { StopIntent } from '../../lib/pttSession'
import { deliveringHeld, redeliverPending } from '../../hooks/voiceTranscriptInbox'
import type { ShownSpan } from '../../hooks/voiceTranscriptInbox'
import { haptic } from '../../lib/haptic'
import { clearDictated, isDictated, markDictated } from './dictationProvenance'
import type { OwnDraft } from './ownDraft'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** How long the "dictation added" cue stays after a held transcript lands. */
const HELD_LANDED_MS = 4000

/**
 * `base` with `span`, the live words a stream left in it, replaced by the final
 * `text`. Only while `base` is still exactly the value the stream wrote: once
 * anything else changed the draft, `text` is appended after the draft and
 * nothing in it is removed.
 */
function replaceShown(base: string, span: ShownSpan | null | undefined, text: string): DictationSplice {
  if (!span?.shown || base !== span.written) return spliceDictationText(base, text, null)
  const end = span.at + text.length
  return { value: base.slice(0, span.at) + text + base.slice(span.at + span.shown.length), caret: end, replacementEnd: end }
}

// ---------------------------------------------------------------------------
// Global capture owner — one microphone across every mounted composer.
// ---------------------------------------------------------------------------
let micOwner: string | null = null
/** The owner's chat session, so a blocked composer can NAME the chat that
 *  holds the mic (a lone DM thread shows nothing else that is capturing). */
let micOwnerSession: string | null = null
const micSubs = new Set<() => void>()
/** Exported so a non-composer mic (the comment boxes' dictation button) takes
 *  the same one-at-a-time lock instead of capturing beside a composer. */
export function setMicOwner(next: string | null, session: string | null = null): void {
  if (micOwner === next && micOwnerSession === session) return
  micOwner = next
  micOwnerSession = next === null ? null : session
  for (const fn of micSubs) fn()
}
export function subscribeMic(fn: () => void): () => void {
  micSubs.add(fn)
  return () => { micSubs.delete(fn) }
}
export const readMicOwner = () => micOwner
const readMicOwnerSession = () => micOwnerSession
/** Test seam. */
export function _resetMicOwner(): void { setMicOwner(null) }
registerModuleStateReset(_resetMicOwner)

/** Dictation's unbroken run of writes into the composer: the value it last
 *  wrote, what the composer held before the first of them (null when anyone
 *  else wrote the composer between two of them), and the words that last write
 *  carried, as the recognizer gave them: a stream's transcript since the
 *  capture or the last cut, a batch transcript, or its polished text. They are
 *  never read off the composer, where dictation writes at its caret and can
 *  sit ahead of words typed earlier. It starts with each capture and each
 *  utterance cut, and ends at a send. */
export interface DictationWriteRun {
  value: string
  from: string | null
  words: string
  /** A model rewrote some of the words, so they are not all the person's. */
  polished?: boolean
}

export interface ComposerVoiceHost {
  /** Slot whose composer this instance drives; snapshotted by the engine at record-start. */
  sessionId: string | null
  /** Live composer text, fresh every render. */
  inputRef: React.MutableRefObject<string>
  setInput: (value: string) => void
  /** Where the words are noted as the person's own, for a composer that sends them so. */
  own?: OwnDraft
  /**
   * Is THIS host's composer the one on screen for `target`? Defaults to
   * `target === sessionId`, which is exact for a per-slot composer. ChatPage
   * overrides it with its draft-settlement predicate (see its call site).
   */
  isComposerFor?: (target: string | null) => boolean
  /**
   * A BATCH transcript for a session whose composer is not on screen. `append`
   * builds the new text from that session's current draft. Omit to drop.
   * Returns the voice key of the draft that received the text when that is
   * not `target` (a crew window's rewind box parks its words in the session's
   * draft), so the dictation record marks the draft that holds them.
   */
  deliverOffScreen?: (target: string, append: (base: string) => string) => string | void
  /** Streaming semantic endpointing judged the utterance complete: submit.
   *  *nextBegan*: the endpoint came once the next utterance had begun. *beganAt*:
   *  when this one's sound began, where the recognizer told that. */
  onAutoSubmit?: (nextBegan?: boolean, beganAt?: number) => void
  /** Own the document-wide push-to-talk key binding. Default false. */
  pushToTalk?: boolean
  /** No new capture may start (someone else holds this chat's typing lock).
   *  A capture already underway can still stop, cancel and deliver. */
  startBlocked?: boolean
  /** Host-owned caret refs (a host that also reads them, e.g. to splice a picked
   *  file token at the caret). Omit and the hook creates its own. */
  caretRef?: React.MutableRefObject<{ start: number; end: number } | null>
  pendingCaretRef?: React.MutableRefObject<number | { start: number; end: number } | null>
  /** Which composer's dictation record the words go into
   *  (`dictationProvenance`). A host whose composer keeps a draft of its own for
   *  a session another composer also shows (a split pane) names its scope, so
   *  words dictated here never mark a message typed there. Omit for the main
   *  chat composer. */
  dictationScope?: string
}

export type SttConfig = { streaming?: boolean; streaming_providers?: string[]; enabled?: boolean; dictation_panel?: boolean; dictation_note?: boolean; available?: boolean; provider?: string; polish?: boolean; submit_on_release?: boolean; slide_to_send?: boolean; code?: string; prereqs?: string[]; providers?: unknown[] }

/**
 * Whether dictation streams. The saved preference alone is not enough: a
 * provider that cannot stream (an edition's batch-only provider) would be sent
 * to /api/ws/stt and refused. Stream only when the served capability list names
 * the selected provider; a gateway that serves no list keeps the preference.
 */
export function sttCanStream(cfg: SttConfig | undefined): boolean {
  return !!cfg?.streaming && (
    !Array.isArray(cfg?.streaming_providers)
    || (typeof cfg?.provider === 'string' && cfg.streaming_providers.includes(cfg.provider))
  )
}

/**
 * A deliberate send waiting for its transcript to settle before it goes: a
 * `StopIntent` 'send', or a 'finish' under `stt.submit_on_release`.
 *
 * Armed at the stop, consumed exactly once by the settle effect, and dropped by
 * everything that ends the dictation's claim on the composer: a new capture, a
 * cancel, a send from any route, a slot change, and a transcript delivered off
 * screen.
 */
interface ReleaseSubmit {
  /** The slot the capture was stopped in. The send goes nowhere else. */
  session: string | null
  /** `startGenRef` at the stop, so a later capture's settle cannot use it. */
  capture: number
  origin: TranscriptOrigin
  /**
   * The composer value this dictation last wrote, or the value at the stop
   * before it wrote anything. Any other value at settle time means the person
   * edited, and an edited draft is theirs to send.
   */
  expected: string
  /** This dictation put words in the composer. Nothing written, nothing sent:
   *  otherwise a silent recording would send text typed before it. */
  delivered: boolean
  /** The transport reported busy since the stop. A batch transcript arrives
   *  only after the recorder's async stop, so "idle" right after the stop is
   *  not settled yet. */
  sawBusy: boolean
  edited: boolean
  /** The notice on screen at the stop. Only a NEW one says this capture
   *  failed; an older notice (a kept recording from before) says nothing about it. */
  errorAtStop: string | null
}

export function useComposerVoice(host: ComposerVoiceHost) {
  const { sessionId, inputRef, setInput: hostSetInput, own } = host
  /** Dictation's run of writes into the composer this utterance
   *  (`DictationWriteRun`). Every dictation write goes through `setInput`
   *  below with the recognizer's *words* it carries, so a composer holding any
   *  other value than the run's last one was written by someone else since. */
  const writeRunRef = useRef<DictationWriteRun | null>(null)
  // `thisRun` false: the write tidies an earlier utterance's words, so it is not
  // this utterance's, and the next write of this one starts from what it left.
  const setInput = useCallback((value: string, words: string, polished = false, thisRun = true) => {
    const before = inputRef.current ?? ''
    const run = writeRunRef.current
    if (thisRun) writeRunRef.current = { value, from: run === null ? before : run.value === before ? run.from : null, words, polished: polished || run?.polished }
    else if (run?.value === before) writeRunRef.current = { ...run, value, from: run.from === before ? value : null }
    if (polished) own?.drop()
    else own?.edit(before, value)
    hostSetInput(value)
  }, [hostSetInput, inputRef, own])
  const lastWrite = useCallback(() => writeRunRef.current, [])
  const instanceId = useId()
  /**
   * Which composer CONTENT this is, as an identity rather than as a string.
   *
   * The byte-identical check below is necessary and not sufficient, because the same
   * text can occur twice: dictate, send while the polish is still in flight, retype
   * the same words, and the late reply finds a value equal to what it was told to
   * rewrite -- in a draft the user authored by hand. Comparing text cannot separate
   * "still the transcript I polished" from "a different draft that happens to read
   * the same", so the events that end a delivery's life are counted instead.
   *
   * Advanced on a SEND, on a SLOT CHANGE and on UNMOUNT, the events after which any
   * earlier delivery is stale, and on each new delivery, so two dictations in flight cannot
   * cross. An ordinary edit needs no bump: it changes the value, which the byte check
   * already rejects -- and an edit that returns to exactly the transcript is the
   * transcript, so tidying it is correct rather than corrupting.
   */
  const composerEpochRef = useRef(0)
  /**
   * A cleanup failure the user can see and dismiss.
   *
   * Kept SEPARATE from `useVoiceInput`'s own `error` and merged only at the
   * boundary, so a feature-local failure does not need a setter on a hook several
   * composers share. Both travel the same dismissible channel, which is what makes
   * this safe to surface: the transcript is already in the composer, so the notice
   * reports a correction that did not happen rather than words that were lost.
   *
   * Sharing that channel means sharing its LIFETIME, which is why this is declared
   * beside the epoch rather than beside the request that raises it. `useVoiceInput`
   * clears its own error at the top of every `start()`, so the composer's error has
   * only ever described the capture on screen -- and `ChatInput` relies on exactly
   * that: its `showDictation` gate blanks the live dictation panel whenever
   * `voiceError` is set, on the premise that an error there means the microphone.
   * A notice about a cleanup that did not run says nothing about the microphone, so
   * it is cleared at each of the four moments the delivery it describes stops being
   * the one in front of the user: a new capture, a new delivery, a send, and a slot
   * change -- the epoch's own list, plus the capture start the engine already uses.
   */
  const [polishError, setPolishError] = useState<string | null>(null)
  const sessionIdRef = useRef(sessionId)
  // A slot change is also the end of a delivery's life. Bumped here rather than in an
  // effect so it lands BEFORE any reply can be applied in the new slot's render.
  if (sessionIdRef.current !== sessionId) {
    composerEpochRef.current += 1
    // Setting state during the render that observed the prop change is React's own
    // pattern for it, and is what keeps the notice from arriving in a slot that
    // never dictated. Re-entrant only once: the ref below falsifies the condition.
    setPolishError(null)
  }
  sessionIdRef.current = sessionId
  const isComposerForRef = useRef(host.isComposerFor); isComposerForRef.current = host.isComposerFor
  const deliverOffScreenRef = useRef(host.deliverOffScreen); deliverOffScreenRef.current = host.deliverOffScreen
  const dictationScopeRef = useRef(host.dictationScope); dictationScopeRef.current = host.dictationScope
  const onAutoSubmitRef = useRef(host.onAutoSubmit); onAutoSubmitRef.current = host.onAutoSubmit
  const isComposerFor = useCallback((target: string | null) =>
    isComposerForRef.current ? isComposerForRef.current(target) : target === sessionIdRef.current, [])

  const { data: sttCfg, isError: sttCfgFailed, refetch: refetchSttCfg } = useQuery({
    queryKey: ['sttConfig'],
    queryFn: () => api.sttConfig() as Promise<SttConfig>,
  })
  // The desktop agent panel's duplex provider listens in speech-to-text's place, so a
  // session over it needs neither that recognizer nor its streaming; true nowhere else.
  // The provider `off` is no missing recognizer: it turns voice input off.
  const duplexListens = useDuplexListens() && sttCfg?.provider !== 'off'
  const sttStreaming = sttCanStream(sttCfg) || duplexListens
  const sttEnabled = !!sttCfg?.enabled
  // Whether a finished transcript is handed to a fast model for punctuation and
  // spacing. Read here rather than inside the replacement so the request is never
  // even attempted with the switch off (the server refuses it with 403 anyway —
  // the switch is the consent — but asking would be a pointless round-trip and a
  // pointless 403 in the log).
  const sttPolish = !!sttCfg?.polish
  // Read through a ref inside the delivery callback: `applyVoiceText` is memoized
  // and a live config value in its deps would rebuild it (and every hook that
  // depends on it) on each config refetch, for a flag only read at delivery time.
  const sttPolishRef = useRef(sttPolish)
  sttPolishRef.current = sttPolish
  // The current capture is a `duplex` one: the desktop agent's hands-free
  // session, whose words go to the agent as each phrase ends.
  // Nothing it delivers is polished, whatever the switch says, and typing
  // beside its words leaves them the recognizer's to rewrite. Set at each
  // start; a capture's delivery always lands before the next start is allowed.
  const rawCaptureRef = useRef(false)
  // Read at the stop, so a change in Settings applies to the next recording
  // without a reload; the config query refetches on its own.
  const submitOnRelease = !!sttCfg?.submit_on_release
  const submitOnReleaseRef = useRef(submitOnRelease)
  submitOnReleaseRef.current = submitOnRelease
  // The hold bar's up-right send zone; read by the bar, not by the stop.
  const slideToSend = !!sttCfg?.slide_to_send
  const releaseSubmitRef = useRef<ReleaseSubmit | null>(null)
  // Polish requests in flight. A release waits for them, so it sends the
  // cleaned-up text rather than racing the rewrite.
  const polishPendingRef = useRef(0)
  // Re-runs the settle effect when something it waits on changes outside
  // render: a polish reply, or a delivery that wrote nothing new.
  const [releaseTick, setReleaseTick] = useState(0)
  /**
   * Record a write this dictation is about to make to the composer, for the
   * armed release. A composer that no longer holds what the dictation last
   * wrote has been edited by hand, and that cancels the send.
   */
  const noteVoiceWrite = useCallback((next: string, text: string) => {
    const r = releaseSubmitRef.current
    if (!r) return
    if ((inputRef.current ?? '') !== r.expected) r.edited = true
    r.expected = next
    // The dictation's OWN words, not the write. An empty partial retracts the
    // hypothesis and puts the pre-dictation draft back, which is a write but
    // dictated nothing; counting it would send text the person typed earlier.
    r.delivered = text.trim() !== ''
  }, [inputRef])
  // The backend probes for the provider's binary and reports `available`.
  // Default true so a not-yet-loaded config doesn't flash the modal; the
  // separate sttConfigLoaded guard already covers the pre-load case.
  const sttAvailable = sttCfg?.available !== false || duplexListens
  // The LOCALISED provider name, not the wire id: the modal puts it in a
  // sentence, and a bare id reads as a typo there ("local is not installed").
  const sttProvider = providerLabel(sttCfg?.provider || '')
  // Default true so the panel is the standard recording surface; the backend
  // sends an explicit boolean, so `undefined` here means "config not loaded yet"
  // rather than "off", and a pre-load recording would otherwise flash the bar.
  const sttDictationPanel = sttCfg?.dictation_panel !== false
  // Treat "config not loaded yet" as disabled so the guard never lets a
  // recording start before STT is confirmed on. Stable boolean so toggleVoice's
  // deps don't churn on every sttCfg object identity from a refetch.
  const sttConfigLoaded = !!sttCfg
  // Opened when the user clicks the mic while STT is disabled — points them at
  // the setting that turns it on instead of starting a recording that would
  // never be transcribed.
  const [voiceSetupOpen, setVoiceSetupOpen] = useState(false)
  // A transcript that the inbox HELD (its composer was off screen when it
  // settled) lands later with nothing else happening on screen. Flag its arrival
  // for a moment so the composer can say "dictation added" — otherwise a user
  // who assumed the utterance was lost re-dictates and finds it doubled.
  const [heldLanded, setHeldLanded] = useState(false)
  // The current dictation has produced words, during capture or after Stop, so
  // its wait is transcription under way rather than the model getting ready.
  // Latched until the next capture starts; typing in the composer never sets it.
  const [transcriptStarted, setTranscriptStarted] = useState(false)
  // The session the redelivery effect below last ran for, so it redelivers on a
  // session change and not on mount.
  const redeliveredForRef = useRef(sessionId)
  const landedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (landedTimerRef.current) clearTimeout(landedTimerRef.current) }, [])
  // A composer that unmounts keeps refs that still match its last draft, and a
  // reopened window reads that draft back: no reply may land after this.
  useEffect(() => () => { composerEpochRef.current += 1 }, [])
  // Live composer caret, kept current by ChatInput (onSelect / click / typing).
  const ownCaretRef = useRef<{ start: number; end: number } | null>(null)
  const voiceCaretRef = host.caretRef ?? ownCaretRef
  // Caret ChatInput restores after a dictation-driven value update.
  const ownPendingCaretRef = useRef<number | { start: number; end: number } | null>(null)
  const voicePendingCaretRef = host.pendingCaretRef ?? ownPendingCaretRef
  // All streaming span bookkeeping is advanced by the pure transition below.
  const spanRef = useRef(initialDictationSpanState())
  /**
   * What the live span had written into its chat's composer, read off the span
   * before it is reset or the composer goes away: `span` is where the live words
   * sit in the value it wrote (absent when that cannot be pinned down) and
   * `from` the transcript segment they start at. Null while the span may not
   * deliver (sent, cancelled), so the final is dropped as before.
   */
  const liveStreamShown = useCallback((): { span?: ShownSpan; from: number } | null => {
    const span = spanRef.current
    if (span.disarmed) return null
    const owned = span.owned
    const shown = owned ? joinTranscript([...span.parts.parts].slice(span.shown)) : ''
    const at = owned ? owned.write.caret - shown.length : -1
    const pinned = owned && shown && at >= 0 && owned.value.slice(at, owned.write.caret) === shown
    return { span: pinned ? { shown, written: owned.value, at } : undefined, from: span.shown }
  }, [])
  // A stream still capturing or draining when its chat was left; its final
  // lands in that chat's draft (see `applyVoiceText`).
  const detachedStreamRef = useRef<{ session: string; span?: ShownSpan; from: number } | null>(null)
  const handOffStream = useCallback(() => detachedStreamRef.current ?? liveStreamShown(), [liveStreamShown])
  const startingRef = useRef(false)
  // The hook's effective streaming mode, which can differ from the saved mode
  // when this browser cannot open the streaming transport.
  const streamEnabledRef = useRef(false)
  const captureStreamingRef = useRef(false)
  const composerComposingRef = useRef(false)
  const composerCompositionActiveRef = useRef<(() => boolean) | null>(null)
  const streamingCapture = useCallback(() => {
    const live = voiceRef.current
    if (live.transport === 'stream') return true
    if (live.transport === 'batch') return false
    return captureStreamingRef.current
  }, [])

  const spanInput = useCallback((): DictationSpanInput => ({
    value: inputRef.current ?? '',
    caret: voiceCaretRef.current,
    session: sessionIdRef.current,
    marked: isDictated(sessionIdRef.current, dictationScopeRef.current),
  }), [inputRef, voiceCaretRef])

  const dispatchSpan = useCallback((event: DictationSpanEvent): DictationSpanResult => {
    const input = spanInput()
    const result = stepDictationSpan(spanRef.current, event, input)
    spanRef.current = result.state
    if (result.edited && !userEditedRef.current) {
      userEditedRef.current = true
      setEditedDuringCapture(true)
    }
    const write = result.write
    if (write) {
      noteVoiceWrite(write.value, write.text)
      const valueChanged = write.value !== input.value
      // The stream's whole transcript since the capture or the last cut, not
      // this write's span alone, which starts over after a final or words
      // typed over; a rollback leaves none.
      if (valueChanged) setInput(write.value, joinTranscript([...result.state.parts.parts]))
      if (valueChanged && write.caret !== null) {
        voicePendingCaretRef.current = write.caret
        if (!result.state.stopped) {
          voiceCaretRef.current = typeof write.caret === 'number'
            ? { start: write.caret, end: write.caret }
            : write.caret
        }
      }
    }
    if (result.mark === 'set') markDictated(sessionIdRef.current, dictationScopeRef.current)
    else if (result.mark === 'clear') clearDictated(sessionIdRef.current, dictationScopeRef.current)
    if (releaseSubmitRef.current && (write || event.type === 'compositionEnd')) {
      setReleaseTick(t => t + 1)
    }
    return result
  }, [noteVoiceWrite, setInput, spanInput, voiceCaretRef, voicePendingCaretRef])

  useLayoutEffect(() => {
    if (streamingCapture()) dispatchSpan({ type: 'observe' })
  })

  // Batch delivery still uses the live caret. Streaming delivery goes through
  // dispatchSpan and never performs more than one composer write per event.
  const spliceDictation = useCallback((base: string, text: string): DictationSplice =>
    spliceDictationText(base, text, voiceCaretRef.current), [voiceCaretRef])
  /**
   * Replace a just-delivered transcript with a tidied version of itself, a moment
   * after the fact.
   *
   * Asynchronous by construction: the recogniser's own text is already in the
   * composer and already sendable before this is called, so the model round-trip
   * never stands between the user and their words. If it fails, times out, or the
   * model declines, the composer simply keeps what it has.
   *
   * Only ever rewrites the span it wrote itself, and only while that span is still
   * exactly as it left it. `written` is the whole composer value at the moment of
   * delivery; if the live value has moved on at all -- the user typed, sent,
   * switched slot, or another utterance landed -- the replacement is dropped rather
   * than reconciled. Guessing at a merge here would delete text the user authored
   * after they stopped talking, which is worse than not polishing at all.
   *
   * Deliberately does NOT auto-submit or reopen the live span: this is a
   * correction to a finished transcript, not a new dictation.
   */
  const polishDictation = useCallback((raw: string, written: string, end: number, afterStop = false) => {
    const start = end - raw.length
    // The span invariant, checked rather than assumed: `spliceDictationText` owns
    // where the transcript landed, and if its separator handling ever changes this
    // offset arithmetic would silently rewrite the wrong characters. A mismatch
    // means skip, never "rewrite anyway".
    if (start < 0 || written.slice(start, end) !== raw) return
    // WHICH composer this belongs to, captured before the request goes out. The value
    // check below is not sufficient on its own: two slots can hold byte-identical
    // drafts -- an empty one is the common case, and a repeated phrase the obvious
    // other -- so a late reply for slot A passed it and rewrote slot B. Identity has
    // to be checked as identity.
    const owner = sessionIdRef.current
    const epoch = composerEpochRef.current
    // The capture generation too. `startVoice()` clears `polishError` and bumps
    // `startGenRef` for the NEXT recording but does NOT bump `composerEpochRef`,
    // so the owner/epoch pair alone cannot tell a reply for the finished capture
    // from one the new capture would own. A late rejection (the server allows up
    // to `_POLISH_TIMEOUT_SECS`, and a transport drop or gateway restart rejects
    // after the clear ran) must not re-blank the waveform of a working mic.
    const capture = startGenRef.current
    polishPendingRef.current += 1
    void api.sttPolish(raw)
      .then(res => {
        if (!res?.changed || !res.text || res.text === raw) return
        // Same composer, same CONTENT LIFETIME, and same text -- in that order, each
        // rejecting something the next cannot see.
        if (sessionIdRef.current !== owner) return
        if (composerEpochRef.current !== epoch) return
        // Byte-identical or nothing. See the doc comment: this is the whole
        // protection for text the user typed after the transcript landed.
        if (inputRef.current !== written) return
        // Words a Stop left stay as heard while a later capture holds a span: its
        // words are placed against this text.
        if (afterStop && startGenRef.current !== capture && spanRef.current.owned) return
        // A later capture's words will land at a place inside the text this would
        // rewrite (pinned by its Stop, or the live selection while it opens or
        // records), and that place has no counterpart in the tidied text.
        const pin = startGenRef.current !== capture ? spanRef.current.stopCaret ?? (startingRef.current || voiceRef.current.recording ? voiceCaretRef.current : null) : null
        if (pin && [pin.start, pin.end].some(p => p > start && p < end)) return
        const next = written.slice(0, start) + res.text + written.slice(end)
        if (next === written) return
        // A reply for an earlier capture rewrites text that capture left in the
        // composer. A release a later capture armed over exactly that text moves
        // with it and still sends only once its own capture's words land; any
        // other release is dropped and the draft kept.
        const release = releaseSubmitRef.current
        if (startGenRef.current === capture) noteVoiceWrite(next, res.text)
        else if (release?.expected === written) release.expected = next
        else releaseSubmitRef.current = null
        const polishedEnd = start + res.text.length
        const throughPolish = (selection: DictationCaret | null) => mapSelectionThroughWrite(
          selection,
          start,
          { caret: end, replacementEnd: end },
          { caret: polishedEnd, replacementEnd: polishedEnd },
        )
        const span = spanRef.current
        spanRef.current = {
          ...span,
          preWrite: span.preWrite ?? written,
          lastWritten: next,
          uncommittedWrites: [...span.uncommittedWrites, next],
          // A later capture stopped before its words came has pinned where
          // they will land, and this write moves that place too.
          stopCaret: span.stopCaret && throughPolish(span.stopCaret),
        }
        const mapped = throughPolish(voiceCaretRef.current)
        const caretTarget = mapped.start === mapped.end ? mapped.start : mapped
        setInput(next, res.text, true, startGenRef.current === capture)
        voicePendingCaretRef.current = caretTarget
        voiceCaretRef.current = mapped
      })
      // Surfaced, not swallowed. The earlier reasoning -- "the transcript is already
      // there, so a failed polish is a non-event" -- is wrong about whose
      // expectation is in play: the user turned this on, so silence tells them it
      // worked. A dismissible notice is the honest signal, and because the words are
      // already delivered it costs them nothing to ignore.
      .catch(() => {
        // Same guards the `.then` applies, for the same reason: a rejection that
        // settles after a new capture, a send, or a slot change describes a
        // delivery no longer in front of the user. Without this, that late
        // failure re-shows the notice -- and in the new-capture case blanks the
        // waveform of a microphone that is working, the exact bug this fix is for.
        if (sessionIdRef.current !== owner) return
        if (composerEpochRef.current !== epoch) return
        if (startGenRef.current !== capture) return
        setPolishError(i18nT('hooks.useVoiceInput.polish_failed'))
      })
      // Either way the cleanup is over, so an armed release may now send what
      // the composer holds.
      .finally(() => {
        polishPendingRef.current -= 1
        setReleaseTick(t => t + 1)
      })
  }, [inputRef, setInput, voiceCaretRef, voicePendingCaretRef, noteVoiceWrite])
  // Deliver a finished transcript to the slot that INITIATED the recording,
  // using the session id useVoiceInput snapshotted at record-start (falling back
  // to this host's session for the ordinary same-slot case). Same-slot splices
  // into the live composer; a background slot is handed to the host's
  // `deliverOffScreen` (ChatPage: appended to its persisted draft — recoverable,
  // shown on return — instead of leaking into the active session or being
  // dropped).
  const applyVoiceText: TranscriptDelivery = useCallback((
    rawText: string,
    transcriptSession: string | null,
    rawOrigin: TranscriptOrigin,
    parts?: TranscriptParts,
    batchReplaces?: ShownSpan | null,
  ) => {
    const target = transcriptSession ?? sessionIdRef.current
    let text = rawText
    let origin = rawOrigin
    // Defined (a span or null) only for a stream final delivered as a batch one.
    let replaces = origin === 'batch' ? batchReplaces : undefined
    // A stream whose chat was left before its final arrived: the span model was
    // reset with the switch, so the final lands like a batch transcript, in
    // place of the live text that chat's draft kept.
    const detached = detachedStreamRef.current
    if (origin === 'stream' && parts && detached?.session === target) {
      detachedStreamRef.current = null
      text = joinTranscript([...parts.parts].slice(detached.from))
      if (!text) return
      replaces = detached.span ?? null
      origin = 'batch'
    }
    const append = (base: string) => replaceShown(base, replaces, text).value
    const onScreen = isComposerFor(target)
    if (!onScreen) {
      releaseSubmitRef.current = null
      if (!target || origin === 'stream') return
      const deliver = deliverOffScreenRef.current
      if (!deliver) return
      const landed = deliver(target, append)
      markDictated(typeof landed === 'string' ? landed : target, dictationScopeRef.current)
      return
    }

    if (origin === 'stream') {
      if (!parts) return
      const before = spanRef.current
      const result = dispatchSpan({ type: 'final', parts, session: transcriptSession })
      const write = result.write
      // The utterance's span while its words are still the dictation's own: an
      // edit seen before this final drops it, and one this final sees first
      // sets `edited`. A final that placed none of its words counts as an edit
      // too. A Stop needs no case of its own, because its final comes once the
      // socket drains, with the whole transcript.
      const owned = result.edited || (!write && result.dictatedEnd === undefined) ? null : before.owned
      const fresh = owned
        ? joinTranscript([...parts.parts].slice(before.shown))
        : write?.text ?? ''
      if (!write && !fresh) return
      const written = write?.value ?? inputRef.current ?? ''
      if (!write) noteVoiceWrite(written, fresh)
      composerEpochRef.current += 1
      setPolishError(null)
      if (sttPolishRef.current && !rawCaptureRef.current && fresh && owned) {
        const end = result.dictatedEnd ?? owned.write.caret
        polishDictation(fresh, written, end, before.stopped)
      }
      if (releaseSubmitRef.current) setReleaseTick(t => t + 1)
      return
    }

    const base = inputRef.current ?? ''
    // A stream final never lands at a selection made after its words were shown.
    const spliced = replaces === undefined ? spliceDictation(base, text) : replaceShown(base, replaces, text)
    const held = deliveringHeld()
    if (held) releaseSubmitRef.current = null
    noteVoiceWrite(spliced.value, text)
    if (spliced.value !== base) {
      setInput(spliced.value, text)
      markDictated(target, dictationScopeRef.current)
      voicePendingCaretRef.current = spliced.caret
      if (held) {
        setHeldLanded(true)
        if (landedTimerRef.current) clearTimeout(landedTimerRef.current)
        landedTimerRef.current = setTimeout(() => setHeldLanded(false), HELD_LANDED_MS)
      }
    }
    composerEpochRef.current += 1
    setPolishError(null)
    if (sttPolishRef.current && !rawCaptureRef.current && text) polishDictation(text, spliced.value, spliced.caret)
    if (releaseSubmitRef.current) setReleaseTick(t => t + 1)
  }, [dispatchSpan, isComposerFor, inputRef, setInput, spliceDictation, voicePendingCaretRef, polishDictation, noteVoiceWrite])

  // Capture can end from a manual release or from the readiness-buffer ceiling.
  // Both release the composer for typing while the same socket still sends finals.
  const protectStoppedDictation = useCallback(() => {
    if (!streamingCapture() || spanRef.current.stopped) return
    dispatchSpan({ type: 'stop' })
  }, [dispatchSpan, streamingCapture])

  const onPartial = useCallback((
    text: string,
    partialSession: string | null,
    parts: TranscriptParts,
  ) => {
    if (!streamingCapture()) return
    if (partialSession && partialSession !== sessionIdRef.current) return
    if (text.trim()) setTranscriptStarted(true)
    dispatchSpan({ type: 'partial', parts, session: partialSession })
  }, [dispatchSpan, streamingCapture])

  // Semantic endpointing submits only an untouched, fully landed capture.
  const onEndpoint = useCallback((nextBegan: boolean, beganAt?: number) => {
    const span = spanRef.current
    if (
      span.disarmed || span.appendDisarmed || span.stopped || span.composing
      || span.held || span.pending || userEditedRef.current
    ) return
    onAutoSubmitRef.current?.(nextBegan, beganAt)
  }, [])

  // The composer reports one composition state for both editors. Dictation
  // advances the held delivery once, after the composition has committed.
  const setVoiceCompositionCheck = useCallback((check: (() => boolean) | null) => {
    composerCompositionActiveRef.current = check
  }, [])
  const setVoiceComposing = useCallback((composing: boolean) => {
    composerComposingRef.current = composing
    if (!composing) composerCompositionActiveRef.current = null
    const transport = voiceRef.current.transport
    if (transport === 'batch'
      || (transport === null && startingRef.current && !streamEnabledRef.current)) return
    const span = spanRef.current
    if (!streamingCapture() && !span.composing && !span.held && !span.pending) return
    dispatchSpan({ type: composing ? 'compositionStart' : 'compositionEnd' })
    if (!composing && spanRef.current.held && !spanRef.current.held.final) {
      dispatchSpan({ type: 'replay' })
    }
  }, [dispatchSpan, streamingCapture])
  const voice = useVoiceInput(
    applyVoiceText,
    {
      streaming: sttStreaming,
      sessionId,
      onCaptureStop: protectStoppedDictation,
      onPartial,
      onEndpoint,
      ownsSession: isComposerFor,
      acceptsUnowned: !!host.deliverOffScreen,
      handOffStream,
    }
  )
  // Keep a ref to the latest `voice` so effects that intentionally omit
  // `voice` from their deps always invoke the current instance — otherwise
  // they'd capture a stale `toggle`/`recording` whenever `voice` identity
  // changes (e.g. when `sttStreaming` flips).
  const voiceRef = useRef(voice)
  useEffect(() => { voiceRef.current = voice }, [voice])
  // Keep streamEnabledRef in sync with the hook's EFFECTIVE streaming mode (see
  // its declaration above). The host's send / the slot-switch effect /
  // toggleVoice read it to decide whether a draining final should be disarmed —
  // which must reflect what the hook actually runs, not the raw config.
  useEffect(() => { streamEnabledRef.current = voice.streamEnabled }, [voice.streamEnabled])

  // ---- one mic across instances ------------------------------------------
  const micOwnerNow = useSyncExternalStore(subscribeMic, readMicOwner, readMicOwner)
  const micOwnerSessionNow = useSyncExternalStore(subscribeMic, readMicOwnerSession, readMicOwnerSession)
  const micBusyElsewhere = micOwnerNow !== null && micOwnerNow !== instanceId
  const micBusyElsewhereSession = micBusyElsewhere ? micOwnerSessionNow : null
  /* The kept recording's Retry is a transcription request, so it obeys the same
     one-at-a-time rule as a start. While any composer holds the mic (starting,
     capturing, or waiting on its own transcription), a retry would run beside
     that recording's upload, and whichever failed last would take the held
     audio slot from the other. Disabled on screen, and checked again at press
     time, because the owner slot can change between a render and a click. */
  const voiceKept = voice.keptRecording
  const keptRecording = useMemo(() => voiceKept ? {
    ...voiceKept,
    retryDisabled: micOwnerNow !== null,
    retry: () => { if (micOwner === null) voiceKept.retry() },
  } : null, [voiceKept, micOwnerNow])
  // Whether the user edited the composer during this capture. Decided as the
  // composer reports each new value: any value other than the one dictation last
  // wrote (before its first write, the one the capture started on) is theirs.
  // Sticky until the next capture starts, so finishing the capture, an endpoint
  // verdict and the copy that says what finishing will do all read one answer.
  // A host that renders a frame behind can still report the value from before
  // dictation's latest write, which is not an edit.
  const userEditedRef = useRef(false)
  const [editedDuringCapture, setEditedDuringCapture] = useState(false)
  const noteUserInput = useCallback(() => {
    if (!streamingCapture()) return
    dispatchSpan({ type: 'userInput' })
  }, [dispatchSpan, streamingCapture])
  const noteComposerValue = useCallback((value: string) => {
    if (!streamingCapture()) return
    const span = spanRef.current
    if (userEditedRef.current || span.disarmed || span.stopped) return
    if (!voiceRef.current.recording && !startingRef.current) return
    if (span.userInputPending) {
      dispatchSpan({ type: 'observe' })
      return
    }
    if (
      value === span.lastWritten || value === span.preWrite
      || span.uncommittedWrites.includes(value)
    ) {
      dispatchSpan({ type: 'observe' })
      return
    }
    userEditedRef.current = true
    setEditedDuringCapture(true)
  }, [dispatchSpan, streamingCapture])
  const startBlockedRef = useRef(false)
  startBlockedRef.current = !!host.startBlocked
  const startGenRef = useRef(0)
  // Release when THIS instance's capture and transcription are both over. Runs
  // every render on purpose: a start that fails (permission denied) never flips
  // `recording`, so a deps-keyed effect would not fire and the owner slot would
  // stay taken with nothing recording.
  useEffect(() => {
    if (micOwner === instanceId && !startingRef.current && !voice.recording && !voice.transcribing) setMicOwner(null)
  })
  // Whether the capture that is starting or running was asked for by a HAND
  // (the mic button) rather than a key. Set per start, read when the engine
  // reports the mic open and when the session is stopped. The keyboard path
  // is never tapped: a bare modifier keydown opens capture speculatively and a
  // chord (⌥e → é) cancels it a beat later, so a tap there would announce
  // recordings that never happen on every modifier press.
  const tapThisSessionRef = useRef(false)
  const wasRecordingRef = useRef(false)
  // The open tap rides the engine's own `recording` flip, not the start call:
  // a denied or revoked microphone fails inside `voice.start()` and never
  // flips it, so a tap placed before the call would promise a mic that never
  // opened. Nothing on screen has changed yet when the finger lifts off the
  // button, which is why the hand is told at all.
  useEffect(() => {
    const opened = voice.recording && !wasRecordingRef.current
    wasRecordingRef.current = voice.recording
    if (opened && micOwner === instanceId && tapThisSessionRef.current) haptic('medium')
  }, [voice.recording, instanceId])
  useEffect(() => () => { if (micOwner === instanceId) setMicOwner(null) }, [instanceId])

  /**
   * Start voice capture, with the gating and state resets every entry point
   * needs. Extracted from `toggleVoice` so the push-to-talk key driver
   * (`usePushToTalk`) goes through the SAME preamble — calling `voice.start()`
   * raw would skip the disarm reset and the frozen-snapshot clear, and a
   * key-started dictation would then be rebuilt from stale pre-dictation text.
   *
   * RETURNS the start promise. Load-bearing, not incidental: `usePushToTalk`
   * chains on it to stop a session whose async startup only finished after the
   * key was already released. Swallowing it here leaves that guard unreachable
   * and the microphone open with nothing holding it.
   *
   * `silent` suppresses the "voice needs setting up" modal. The key binding is a
   * PASSIVE trigger — a bare modifier is also an ordinary typing modifier — so a
   * keystroke that used to type a character must never throw an unsolicited
   * dialog. Clicking the mic button is a deliberate request and still explains
   * itself.
   *
   * `holdReports` passes through to `voice.start`: the key opens capture before
   * it knows whether the press is dictation, so its failure waits for that.
   * So does `duplex`: a reply being read aloud keeps playing. So does `wanted`,
   * asked after each wait of the start: false releases what it opened and
   * records nothing.
   */
  const startVoice = useCallback((opts?: { silent?: boolean; holdReports?: boolean; duplex?: boolean; wanted?: () => boolean }): Promise<void> | void => {
    // A typing-locked composer takes no dictation: the transcript would edit a
    // read-only draft. The mic button and the push-to-talk key both come here.
    if (startBlockedRef.current) return
    // A relayed pane is an opaque frame, which no permission lets capture audio:
    // the recording could only fail, so it is never started (ChatInput hides the
    // mic there too).
    if (isRelayedPane()) return
    // Starting a recording while server-side STT is disabled would capture
    // audio that never gets transcribed. Point the user at the enable setting
    // instead — unless this came from the keyboard (see `silent`).
    if (!sttConfigLoaded || !sttEnabled || !sttAvailable) {
      if (opts?.silent) return
      // The cached answer can be from page load: the query never goes stale on
      // its own, and signing in (here or in a terminal) does not refresh it. Ask
      // again, and explain only if voice still cannot run. A press that finds it
      // ready now changes the button, so the next press records.
      void refetchSttCfg().then(({ data }) => {
        if (!data?.enabled || data.available === false) setVoiceSetupOpen(true)
      })
      return
    }
    // Exclusive sessions: the mic is a single shared device, so refuse to
    // START a new recording while another session's transcription is still
    // in flight (voice.transcribing) or another composer holds the capture.
    // This is what keeps voice single-session — no two recordings/
    // transcriptions ever overlap — so the busy state needs only a single
    // owner and can never be misattributed.
    if (voice.transcribing) return
    if (micOwner !== null && micOwner !== instanceId) return
    // Same-instance re-entry while a start is in flight: the engine has its own
    // latch and would no-op, but a no-op here must not touch ours either.
    if (startingRef.current) return
    // A previous capture still owns a finished remainder waiting for the IME.
    if (streamEnabledRef.current && !spanRef.current.disarmed && spanRef.current.pending) return
    captureStreamingRef.current = streamEnabledRef.current
    rawCaptureRef.current = !!opts?.duplex
    startingRef.current = true
    // Nothing is draining past this point, so a left chat's stream has ended.
    detachedStreamRef.current = null
    const streaming = streamingCapture()
    if (streaming) dispatchSpan({ type: 'start', keepsSpanOnEdit: rawCaptureRef.current })
    // A release still waiting on the previous capture ends here: its words are
    // already in the composer, and this capture is about to add to them.
    releaseSubmitRef.current = null
    setTranscriptStarted(false)
    userEditedRef.current = false
    setEditedDuringCapture(false)
    writeRunRef.current = null
    if (streaming && composerComposingRef.current) {
      const compositionActive = composerCompositionActiveRef.current?.() ?? true
      if (compositionActive) dispatchSpan({ type: 'compositionStart' })
      else {
        composerComposingRef.current = false
        composerCompositionActiveRef.current = null
      }
    }
    tapThisSessionRef.current = !opts?.silent
    // Paired with `voice.start()`'s own `setError(null)` below: the two halves of the
    // composer's error reach the user as one value, so a capture that clears one and
    // not the other leaves the dictation panel blanked for a microphone that works.
    setPolishError(null)
    setMicOwner(instanceId, sessionIdRef.current)
    const gen = ++startGenRef.current
    const startOpts = { ...(opts?.holdReports ? { holdReports: true } : {}), ...(opts?.duplex ? { duplex: true } : {}), ...(opts?.wanted ? { wanted: opts.wanted } : {}) }
    const started = voice.start(Object.keys(startOpts).length ? startOpts : undefined)
    // The release effect re-checks once the engine has reported the outcome.
    // Only THIS start's settle clears the latch it set.
    return Promise.resolve(started).finally(() => { if (gen === startGenRef.current) startingRef.current = false })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [voice.transcribing, voice.start, sttEnabled, sttConfigLoaded, sttAvailable, instanceId, refetchSttCfg])

  /** Stop voice capture. Always allowed — only starting is gated. */
  const stopCapture = voice.stop
  /**
   * Stop capture. `intent` says whether the person chose to finish (see
   * `StopIntent`); a 'send', or a 'finish' with `stt.submit_on_release` on,
   * arms the send that the settle effect below fires once the transcript is
   * complete.
   *
   * Armed only over a capture that is really running and that no send has
   * already ended. A semantic endpoint can send mid-hold, and the finger that
   * lets go afterwards must not send a second time.
   */
  const stopVoice = useCallback((intent?: StopIntent) => {
    releaseSubmitRef.current = null
    // The release below keeps the composer value as it stands now, so whether
    // that value is an edit is decided for the same value.
    noteComposerValue(inputRef.current ?? '')
    const live = voiceRef.current
    const sends = intent === 'send' || (intent === 'finish' && submitOnReleaseRef.current)
    const span = spanRef.current
    const streaming = live.transport === 'stream'
      || (live.transport === null && streamEnabledRef.current)
    if (sends && live.recording && (!streaming || !span.disarmed)) {
      releaseSubmitRef.current = {
        session: sessionIdRef.current,
        capture: startGenRef.current,
        origin: live.transport ?? (streamEnabledRef.current ? 'stream' : 'batch'),
        expected: inputRef.current ?? '',
        // A streaming partial already in the composer is this dictation's text,
        // but only while it still has words: an empty partial retracted it.
        delivered: streaming && (span.owned !== null || span.shown > 0)
          && joinTranscript([...span.parts.parts]).trim() !== '',
        sawBusy: false,
        edited: streaming && userEditedRef.current,
        errorAtStop: live.error,
      }
    }
    protectStoppedDictation()
    // The stop is the finger's own act, so it is felt at once, not on settle.
    if (tapThisSessionRef.current) haptic('medium')
    stopCapture()
  }, [noteComposerValue, protectStoppedDictation, stopCapture, inputRef])

  /**
   * The mic button's click. A click carries `shiftKey`, so Shift-click stops
   * and keeps a draft; any other caller (the Escape fallback calls this with
   * no argument) gets a stop that never sends.
   */
  const toggleVoice = useCallback((e?: { shiftKey?: boolean }) => {
    if (voice.recording) stopVoice(e && !e.shiftKey ? 'finish' : undefined)
    else startVoice()
    // Depends on the individual member actually read (`voice.recording`), not the
    // whole `voice` object — `[voice]` would recreate this callback every render
    // and re-render every child that receives `toggleVoice`. No suppression is
    // needed here because the split into startVoice/stopVoice left this list
    // genuinely exhaustive.
  }, [voice.recording, startVoice, stopVoice])
  /**
   * The desktop app reports that the OS session locked, or that its desktop
   * agent panel started listening (the microphone is the panel's now). A
   * recording this composer owns stops as a draft: no intent, so it never sends,
   * even with `stt.submit_on_release` on. The person did not choose to send it.
   * Only the owning composer stops it, since every mounted composer hears the
   * same message. Absent in a browser, where nothing sends either.
   */
  useEffect(() => {
    const host = typeof window !== 'undefined' ? window : undefined
    const stopOwned = () => {
      const live = voiceRef.current
      if (live.recording && live.sessionOwner === sessionIdRef.current) stopVoice()
    }
    const subscriptions = [host?.electronAPI?.onSessionLocked, host?.desktopAgentAPI?.onStopOtherVoice]
      .map(subscribe => subscribe?.(stopOwned))
    return () => { for (const unsubscribe of subscriptions) unsubscribe?.() }
  }, [stopVoice])
  /**
   * Mute or unmute the recording this composer owns. The microphone stays open
   * and the timer keeps running; only what is sent changes. Inert without a
   * live recording of this composer's own, which is also what keeps the
   * shortcut from acting for a chat that is not capturing.
   */
  const toggleVoiceMute = useCallback(() => {
    const live = voiceRef.current
    if (!live.recording || live.sessionOwner !== sessionIdRef.current) return
    live.setMuted(!live.muted)
  }, [])
  useEffect(() => {
    window.addEventListener(DICTATION_MUTE_TOGGLE_EVENT, toggleVoiceMute)
    return () => window.removeEventListener(DICTATION_MUTE_TOGGLE_EVENT, toggleVoiceMute)
  }, [toggleVoiceMute])
  // Esc ends the stream and removes only the current verifiable span.
  const cancelVoice = useCallback(() => {
    releaseSubmitRef.current = null
    if (voiceRef.current.transport === 'stream' || streamEnabledRef.current) {
      dispatchSpan({ type: 'esc' })
    }
    voiceRef.current.cancel()
  }, [dispatchSpan])

  // Push-to-talk / tap-to-toggle keyboard binding (default: hold right ⌥ on
  // macOS, ⌥⇧Space elsewhere). Routed through startVoice/stopVoice rather than
  // voice.start/stop so a key-driven dictation gets the same gating and
  // snapshot resets as the mic button, and `cancelVoice` — NOT the hook's raw
  // cancel — for the discard. Since capture now opens on the keydown, a fast
  // partial can reach the composer before the press is revealed as a chord or a
  // sub-threshold tap, and the raw cancel would strand that text; `cancelVoice`
  // runs the streaming rollback that removes the dictated region (and no-ops
  // when nothing verifiably removable was written). No `prewarm`: the driver
  // opens capture on the keydown itself, so there is no warm-up step to
  // schedule. Only the host that owns the binding (`pushToTalk`) is armed: N
  // composers each listening would open N captures on one keystroke.
  //
  // A press made while an earlier dictation is still being transcribed opens no
  // capture of its own: `startVoice` refuses it. Discarded before it is confirmed
  // as dictation (a shortcut such as ⌥←, a hold-only tap, focus loss), it has
  // nothing of its own to cancel, and `cancelVoice` would end that earlier
  // transcription instead. A press `confirm`ed as a hold or a latching tap keeps
  // its cancel.
  const pttPressRefusedRef = useRef(false)
  const { config: pttConfig } = usePushToTalk(
    {
      recording: voice.recording,
      // silent: a bare modifier is also an ordinary typing modifier, so a
      // keystroke must never raise the voice-setup modal on its own. Nor may a
      // press that turns out to be a shortcut (⌥← jumps a word) report its
      // capture failing: the failure is held until `confirm` says it was dictation.
      start: () => {
        const started = startVoice({ silent: true, holdReports: true })
        pttPressRefusedRef.current = started === undefined && voice.transcribing
        return started
      },
      stop: stopVoice,
      cancel: () => {
        if (pttPressRefusedRef.current) { pttPressRefusedRef.current = false; return }
        cancelVoice()
      },
      confirm: () => { pttPressRefusedRef.current = false; voice.releaseReports() },
    },
    { disabled: !voiceInputSupported || !host.pushToTalk, shiftDraftStop: submitOnRelease },
  )
  // The key the mic may name: only on the composer the key is armed for, only
  // while the key trigger is on, and only when a press would record. A keyboard
  // start is silent, so with STT not ready the key does nothing and names
  // nothing; a live recording keeps the name, since the key still stops it.
  const sttReady = sttConfigLoaded && sttEnabled && sttAvailable
  const pttBinding =
    voiceInputSupported && host.pushToTalk && pttConfig.enabled
      && (sttReady
        || (voice.sessionOwner === sessionId && voice.recording))
      ? pttConfig.binding
      : null
  // Stop any in-flight recording and clear the streaming prefix when the host's
  // session changes. The mic is a single shared device, so a recording can't
  // follow the user to another session; a BATCH transcript is still delivered
  // to the originating slot via applyVoiceText's session-scoped routing (which
  // prevents cross-slot leakage precisely — no blanket disarm needed here).
  // Resetting the model disarms delayed stream delivery. Batch delivery is
  // routed by its captured session and does not read the streaming model.
  // A stream that `follows` its host (useVoiceInput) is the one exception: its
  // host keeps the same field in the new session, so its span, caret and
  // capture carry on there.
  useEffect(() => {
    const left = redeliveredForRef.current
    const follows = voiceRef.current.follows
    if (follows) {
      if (micOwner === instanceId) setMicOwner(instanceId, sessionId)
    } else {
      // The first switch away records it; the span is disarmed from then on.
      if (left !== sessionId && left && streamingCapture() && !detachedStreamRef.current) {
        const shown = liveStreamShown()
        detachedStreamRef.current = shown ? { session: left, ...shown } : null
      }
      if (streamingCapture()) dispatchSpan({ type: 'reset' })
      // Drop the previous slot's caret so dictating in a freshly switched-to slot
      // (without touching its composer) appends to that slot's draft instead of
      // inserting at the old slot's offset.
      voiceCaretRef.current = null
    }
    // Leaving the chat ends a waiting release: the send must never land in the
    // chat switched to, and coming back finds the transcript as a draft.
    releaseSubmitRef.current = null
    if (!follows && voiceRef.current.recording) voiceRef.current.toggle()
    // A batch transcript that settled while no composer showed its session is
    // held by the inbox; this composer may be that session's now. Not on mount:
    // subscribing hands it over after the host's own mount effects (its draft
    // restore), and delivered here, before them, the restore overwrites it.
    if (redeliveredForRef.current !== sessionId) redeliverPending()
    redeliveredForRef.current = sessionId
    // Ref-driven delivery changes identity with a host render; only a session
    // or caret-ref change resets the session model.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, voiceCaretRef])
  // True when the current voice session (owned by the slot where recording
  // actually started — see useVoiceInput's sessionOwner) is the slot on screen.
  // Gates the recording/transcribing UI so a session transcribing in the
  // background never shows a busy/locked mic in the session the user switched to.
  const voiceOwned = voice.sessionOwner === sessionId

  /**
   * Send an armed release once its transcript has settled.
   *
   * Settled means capture is over, nothing is transcribing or draining, no
   * composition close or delivery is pending, and no polish is in flight. It
   * runs after the commit that settled it, so the host's send reads the final
   * composer value rather than the one from before the last write.
   *
   * Consumed before any check, so it fires at most once. Each check below then
   * keeps the text as a draft rather than sending: a later capture, another
   * chat, a failed transcription, an edit by hand, nothing dictated, or a
   * blank composer.
   */
  const voiceError = voice.error
  const sessionOwnerNow = voice.sessionOwner
  useEffect(() => {
    const r = releaseSubmitRef.current
    if (!r) return
    if (voice.recording || voice.transcribing) { r.sawBusy = true; return }
    const span = spanRef.current
    if (r.origin === 'stream' && (span.composing || span.held || span.pending)) return
    if (polishPendingRef.current > 0) return
    // A batch transcript arrives only after the recorder's async stop, so idle
    // right after the stop is not settled yet. The engine keeps `sessionOwner`
    // until that stop resolves; once it clears with nothing transcribed (a
    // recording too short to send), the release ends with nothing to send.
    if (r.origin === 'batch' && !r.delivered && !r.sawBusy && sessionOwnerNow !== null) return
    releaseSubmitRef.current = null
    if (r.capture !== startGenRef.current) return
    if (sessionIdRef.current !== r.session) return
    if (voiceError && voiceError !== r.errorAtStop) return
    if (!r.delivered || r.edited || userEditedRef.current) return
    const now = inputRef.current ?? ''
    if (now !== r.expected || !now.trim()) return
    onAutoSubmitRef.current?.()
  }, [voice.recording, voice.transcribing, voiceError, sessionOwnerNow, releaseTick, inputRef])

  /**
   * Sending while STREAMING dictation still owns a capture, drain or held
   * composition delivery ends that ownership. The panel advertises "Enter to
   * send", so this path is reachable by design. Disarm first so neither a live
   * partial nor a held delivery can repopulate the composer after the send, then
   * stop capture when it is still running.
   *
   * STREAMING ONLY, deliberately. In batch mode the transcription arrives
   * exactly once, from `MediaRecorder.onstop` AFTER capture ends, and it
   * arrives through `onText`, which does not read the streaming span model.
   *
   * The host calls this at the top of its send, before it reads the composer.
   */
  const disarmForSend = useCallback(() => {
    // Unconditional, and BEFORE the recording branch: a send ends the life of every
    // delivery already in the composer, including one whose capture finished long ago
    // and whose polish is still in flight.
    composerEpochRef.current += 1
    // The composer is empty after this, so a notice about what used to be in it has
    // nothing left to point at.
    setPolishError(null)
    // Whatever sent (Enter, the send button, an endpoint verdict, or the
    // release itself), nothing is left for a waiting release to send. This is
    // what makes the release and the endpoint route send at most once between them.
    releaseSubmitRef.current = null
    // The composer's words are the send's now, not dictation's.
    writeRunRef.current = null
    const live = voiceRef.current
    const span = spanRef.current
    const streaming = live.transport === 'stream' || span.held !== null
      || span.pending !== null || (live.recording && streamEnabledRef.current)
    if (streaming) {
      dispatchSpan({ type: 'send' })
      if (live.recording) live.toggle()
    }
  }, [dispatchSpan])

  /**
   * End one utterance of a running duplex stream and begin the next on the same
   * socket: the hands-free session's cut at each endpoint. The host has already
   * put the field back to what it held, and the next words land after it. Nothing
   * is sent and the capture keeps running, so speech that starts during the cut
   * is kept. False when no stream of this composer's is recording.
   */
  const cutUtterance = useCallback((): boolean => {
    const live = voiceRef.current
    if (live.transport !== 'stream' || !live.recording) return false
    if (!live.cut()) return false
    composerEpochRef.current += 1
    setPolishError(null)
    releaseSubmitRef.current = null
    voiceCaretRef.current = null
    dispatchSpan({ type: 'start', keepsSpanOnEdit: rawCaptureRef.current })
    setTranscriptStarted(false)
    userEditedRef.current = false
    setEditedDuringCapture(false)
    writeRunRef.current = null
    return true
  }, [dispatchSpan, voiceCaretRef])

  /** Clears both halves, so one dismissal means what the user thinks it means.
   *  Depends on the stable `voice.clearError`, not on `voice`: useVoiceInput
   *  returns a fresh object every render, and this callback is the composer's
   *  only inputProps key that would otherwise change on every stream tick. */
  const voiceClearError = voice.clearError
  const clearVoiceError = useCallback(() => {
    setPolishError(null)
    voiceClearError()
  }, [voiceClearError])

  /** Whether a release waits for its transcript, to send it. */
  const sendWaits = useCallback(() => releaseSubmitRef.current !== null, [])

  return {
    voice,
    voiceOwned,
    sendWaits,
    /** A cleanup pass that failed, merged into the capture's error at the boundary. */
    polishError,
    clearVoiceError,
    voiceCaretRef,
    voicePendingCaretRef,
    startVoice,
    stopVoice,
    toggleVoice,
    toggleVoiceMute,
    cancelVoice,
    disarmForSend,
    cutUtterance,
    setVoiceComposing,
    setVoiceCompositionCheck,
    micBusyElsewhere,
    /** The engine's kept recording, with Retry held to the one-mic rule. */
    keptRecording,
    micBusyElsewhereSession,
    /** True for a moment after a HELD transcript landed in this composer. */
    heldLanded,
    /** The current dictation has produced words (see `transcriptStarted`). */
    transcriptStarted,
    /** The push-to-talk key the mic may name, or null (see `pttBinding`). */
    pttBinding,
    /** STT is loaded, on and able to run, so a press of the mic would record. */
    sttReady,
    /** The speech settings were read, or could not be. */
    sttKnown: sttConfigLoaded || sttCfgFailed,
    /** `VoiceDisabledModal` state; the host renders the modal and routes its settings link. */
    setup: {
      open: voiceSetupOpen,
      setOpen: setVoiceSetupOpen,
      reason: (sttEnabled && !sttAvailable ? 'unavailable' : 'disabled') as 'unavailable' | 'disabled',
      provider: sttProvider,
      /** Backend availability code, so the modal shows the same per-code reason
       *  Settings → Voice does instead of the generic provider-named sentence. */
      code: sttCfg?.code || '',
      /** The selected edition provider's own row when it cannot run, picked the
       *  way Settings → Voice picks it, so the modal shows that provider's reason
       *  instead of calling an installed provider "not installed". */
      providerNotice: speechProviderNotice(parseSpeechProviders(sttCfg?.providers), sttCfg?.provider || ''),
      /** The pip command the backend computed for a missing voice extra, shown
       *  verbatim so the user can self-serve the fix. ONLY the actionable pip
       *  entry qualifies: `prereqs` can also carry an ffmpeg install command,
       *  and surfacing that under the "install voice support" lead-in would tell
       *  the user to run something that cannot fix a missing wheel / failed
       *  import / absent model. No pip entry → empty string, and the modal hides
       *  the command block. */
      installCommand: sttCfg?.prereqs?.find(cmd => cmd.includes('pip install')) || '',
    },
    sttDictationPanel,
    /** `stt.submit_on_release`: a deliberate finish sends. Drives the copy that
     *  says what letting go will do, and the hold bar's draft zone. */
    submitOnRelease,
    /** The user edited the composer during this capture, so finishing it
     *  keeps a draft rather than sending. */
    editedDuringCapture,
    /** Dictation's run of writes this utterance, or null (`DictationWriteRun`). */
    lastWrite,
    noteUserInput,
    /** The composer reports each new value here while dictation may be live. */
    noteComposerValue,
    /** `stt.slide_to_send`: the hold bar offers its up-right send zone. */
    slideToSend,
  }
}

export type ComposerVoice = ReturnType<typeof useComposerVoice>

/**
 * The `ChatInput` voice props, built from a `useComposerVoice` result. Both
 * hosts spread this so the prop set cannot drift between them again — the
 * drift this slice exists to close.
 */
export function composerVoiceInputProps(cv: ComposerVoice) {
  const { voice, voiceOwned, polishError, clearVoiceError } = cv
  return {
    voiceRecording: voiceOwned && voice.recording,
    /* The owned recording is muted: the mic is open but nothing is sent. */
    voiceMuted: voiceOwned && voice.recording && voice.muted,
    onVoiceToggleMute: cv.toggleVoiceMute,
    /* The composer's IME composition state: partials wait out a composition. */
    onVoiceComposing: cv.setVoiceComposing,
    onVoiceCompositionCheck: cv.setVoiceCompositionCheck,
    voiceTranscribing: voiceOwned && voice.transcribing,
    /* Whether the utterance in flight can still be called off, read from its own
       transport rather than from the streaming setting — the setting describes
       the next utterance, so it cannot carry a live obligation. Ownership-gated
       like the rest: a composer answers for its own dictation only. */
    voiceDrainCancellable: voiceOwned && voice.drainCancellable,
    /* Ungated: `startVoice` refuses on `voice.transcribing` outright, so the
       voice controls have to read the same global fact. */
    voiceTranscribeActive: voice.transcribing,
    /* Another composer holds the capture. Distinct from transcribing: the mic
       is blocked, but nothing of this composer's is being transcribed, so
       ChatInput must not show a "Transcribing" spinner for it. */
    voiceBusyElsewhere: cv.micBusyElsewhere,
    /* Which chat holds it, when known — the host names it in the blocked copy. */
    voiceBusyElsewhereSession: cv.micBusyElsewhereSession,
    /* A held dictation just landed here: the composer shows a brief cue. */
    voiceHeldLanded: cv.heldLanded,
    /* This composer's dictation has produced words: its drain is transcribing. */
    voiceTranscriptStarted: voiceOwned && cv.transcriptStarted,
    /* The push-to-talk key the mic may name; null where pressing it would not
       record here. */
    voicePttBinding: cv.pttBinding,
    // The capture's own error wins: a microphone that never recorded outranks a
    // cleanup pass that did not run.
    voiceError: voice.error ?? polishError,
    /* Retry, Save and Discard for the audio of a failed transcription. Ungated,
       like the error it belongs to: every composer showing the notice offers
       them, and a retried transcript still lands in the session that spoke. */
    voiceKeptRecording: cv.keptRecording,
    voiceLevel: voiceOwned ? voice.level : 0,
    voiceDeviceLabel: voiceOwned ? voice.deviceLabel : '',
    voiceDeviceId: voiceOwned ? voice.deviceId : '',
    onSelectVoiceDevice: voice.switchDevice,
    voiceDeviceSwitchIsLive: voiceOwned && voice.deviceSwitchIsLive,
    onClearVoiceError: clearVoiceError,
    voiceDictationPanel: cv.sttDictationPanel,
    voiceSubmitOnRelease: cv.submitOnRelease,
    voiceEditedDuringCapture: voiceOwned && voice.recording && cv.editedDuringCapture,
    onVoiceUserInput: cv.noteUserInput,
    /* The composer's value as it changes: decides whether the user edited this capture. */
    onVoiceValue: cv.noteComposerValue,
    voiceSlideToSend: cv.slideToSend,
    /** Transport of this composer's recording in flight. The saved streaming
     *  setting describes only the next recording. */
    voiceTransport: voiceOwned ? voice.transport : null,
    voiceSampleRef: voice.sampleRef,
    voiceDownload: voiceOwned ? voice.download : null,
    voiceCaretRef: cv.voiceCaretRef,
    voicePendingCaretRef: cv.voicePendingCaretRef,
    onVoiceToggle: voiceInputSupported ? cv.toggleVoice : undefined,
    onVoiceCancel: voiceInputSupported ? cv.cancelVoice : undefined,
    /* Only when a click would record: with STT off or unable to run the click
       opens the setup dialog, and a warm-up would hold the mic for nothing. */
    onVoicePrewarm: voiceInputSupported && cv.sttReady && !cv.micBusyElsewhere ? voice.prewarm : undefined,
    onVoiceStart: voiceInputSupported ? cv.startVoice : undefined,
    onVoiceStop: voiceInputSupported ? cv.stopVoice : undefined,
    voiceCaptureActive: voice.recording,
  }
}
