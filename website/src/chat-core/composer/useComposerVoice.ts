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
import { useCallback, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { i18nT } from '../../i18n/t'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { providerLabel } from '../../lib/sttProviders'
import { parseSpeechProviders, speechProviderNotice } from '../../lib/speechProviders'
import { dictationSeparator, spliceDictationText } from '../../lib/dictationText'
import { useVoiceInput, voiceInputSupported, type TranscriptOrigin } from '../../hooks/useVoiceInput'
import { usePushToTalk } from '../../hooks/usePushToTalk'
import { DICTATION_MUTE_TOGGLE_EVENT } from '../../lib/dictationMute'
import type { StopIntent } from '../../lib/pttSession'
import { deliveringHeld, redeliverPending } from '../../hooks/voiceTranscriptInbox'
import { haptic } from '../../lib/haptic'
import { clearDictated, isDictated, markDictated } from './dictationProvenance'

/** How long the "dictation added" cue stays after a held transcript lands. */
const HELD_LANDED_MS = 4000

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

export interface ComposerVoiceHost {
  /** Slot whose composer this instance drives; snapshotted by the engine at record-start. */
  sessionId: string | null
  /** Live composer text, fresh every render. */
  inputRef: React.MutableRefObject<string>
  setInput: (value: string) => void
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
  /** Streaming semantic endpointing judged the utterance complete: submit. */
  onAutoSubmit?: () => void
  /** Own the document-wide push-to-talk key binding. Default false. */
  pushToTalk?: boolean
  /** No new capture may start (someone else holds this chat's typing lock).
   *  A capture already underway can still stop, cancel and deliver. */
  startBlocked?: boolean
  /** Host-owned caret refs (a host that also reads them, e.g. to splice a picked
   *  file token at the caret). Omit and the hook creates its own. */
  caretRef?: React.MutableRefObject<{ start: number; end: number } | null>
  pendingCaretRef?: React.MutableRefObject<number | null>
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
  const { sessionId, inputRef, setInput } = host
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
   * Advanced on a SEND and on a SLOT CHANGE, the two events after which any earlier
   * delivery is stale, and on each new delivery, so two dictations in flight cannot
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

  const { data: sttCfg, refetch: refetchSttCfg } = useQuery({
    queryKey: ['sttConfig'],
    queryFn: () => api.sttConfig() as Promise<SttConfig>,
  })
  const sttStreaming = sttCanStream(sttCfg)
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
  // The latest streaming hypothesis, so a stop can tell "a partial with words
  // is in the composer" from "a partial was retracted to nothing".
  const lastPartialTextRef = useRef('')
  // Whether the composer was marked dictated when the current streaming
  // hypothesis began (taken with the pre-dictation snapshot in onPartial), so a
  // hypothesis that retracts to nothing takes back only the mark it set.
  const markedBeforeHypothesisRef = useRef(false)
  // The backend probes for the provider's binary and reports `available`.
  // Default true so a not-yet-loaded config doesn't flash the modal; the
  // separate sttConfigLoaded guard already covers the pre-load case.
  const sttAvailable = sttCfg?.available !== false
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
  const frozenInputRef = useRef<string | null>(null)
  // Caret snapshot taken alongside frozenInputRef, so a streaming partial (and
  // the final that replaces it) keeps inserting at the same spot. The batch
  // path leaves both null and reads the LIVE composer caret instead.
  const frozenCaretRef = useRef<{ start: number; end: number } | null>(null)
  // Live composer caret, kept current by ChatInput (onSelect / click / typing).
  // Dictation splices the transcript in HERE instead of always appending at end.
  const ownCaretRef = useRef<{ start: number; end: number } | null>(null)
  const voiceCaretRef = host.caretRef ?? ownCaretRef
  // Caret offset ChatInput should restore after a dictation-driven value update
  // lands (set by the splice below, consumed + cleared inside ChatInput).
  const ownPendingCaretRef = useRef<number | null>(null)
  const voicePendingCaretRef = host.pendingCaretRef ?? ownPendingCaretRef
  // Drops late-arriving partials/finals for the CURRENT slot after a send.
  // `stop()` is async (up to 5s for backend close) — without this guard, a
  // delayed onFinal would repopulate the composer with text the user already
  // sent. Cross-SLOT safety is handled separately by session-scoped routing
  // (see applyVoiceText + voice.sessionOwner).
  const sttDisarmedRef = useRef(false)
  // Narrower sibling of `sttDisarmedRef`, for a MANUAL STOP of a streaming
  // recording that already put a hypothesis in the composer.
  //
  // One flag was doing two jobs, and a manual stop only wants one of them.
  // `applyVoiceText` APPENDS (`base + ' ' + text`), so the close-time final
  // landing on a composer that already holds the hypothesis duplicates the
  // utterance ("hello hello") — that has to stay suppressed. But `onPartial`
  // REPLACES the region at the frozen boundary, and the hook re-emits
  // `finals.join(' ')` through it on every `final` message while `stop()`
  // deliberately leaves the socket draining. Suppressing that too meant every
  // segment Transcribe stabilised AFTER the release was dropped, so the user
  // was left holding the last UNSTABLE hypothesis. On a push-to-talk hold that
  // is the common case, not a corner: the hold is short, so the tail of the
  // utterance is exactly the part still unstable at release.
  //
  // So: this flag suppresses the append only, and leaves the drain's own
  // corrections free to keep replacing the region until the socket closes.
  // Cancel, send and slot-switch still want EVERYTHING suppressed and keep
  // using `sttDisarmedRef` — the user discarded, already sent, or left.
  const sttAppendDisarmedRef = useRef(false)
  // The composer content UP TO the end of the region onPartial last inserted,
  // plus the whole value it wrote. Dictation splices at the caret, so it can sit
  // mid-draft with an existing tail after it — and typing after the release
  // lands at the restored caret, i.e. between the two. Anchoring on the PREFIX
  // (not the whole value) is what lets a drain-time update replace the corrected
  // region and keep everything after it verbatim; anchoring on the whole value
  // would fail its own startsWith check mid-draft and drop the correction.
  // The full value distinguishes "the user typed" from "nothing changed", which
  // decides whether the caret may be moved.
  const lastDictationAnchorRef = useRef<string | null>(null)
  const lastDictationValueRef = useRef<string | null>(null)
  // Sticky for the whole post-stop drain: once the user has typed, the caret is
  // theirs until dictation restarts. Recomputing "did they edit?" per update is
  // not enough — after the first correction carries the suffix across, the
  // composer matches what we wrote again, so a second correction would decide
  // nothing was edited and yank the caret back in front of the typed text.
  const postStopEditedRef = useRef(false)
  // Suppresses ONLY the auto-submit route, and unlike the append flag it is set
  // by EVERY manual stop of a streaming recording — including a cold-stream stop
  // where no partial landed. "Stop capturing" is never "send": without this, a
  // short press against a cold stream leaves the endpointer armed, and a
  // trailing final's endpoint verdict submits the turn the user never asked to
  // send. The append flag cannot carry this, because with no partial landed the
  // close-time final is the only copy of the utterance and must still land.
  const sttEndpointDisarmedRef = useRef(false)
  // A frozen caret is a position in the composer as it stood at the release. Once
  // the user edits after that, it can go stale in two ways, and both corrupt the
  // splice: a RANGE (dictating over a selection replaces it) whose selection they
  // have since typed over, and an OFFSET whose meaning shifts when they edit text
  // BEFORE it. Rebase it onto the current text instead of trusting or discarding
  // it wholesale — discarding it would put the transcript after text they wrote
  // later, trusting it would cut into text they wrote earlier.
  const rebaseFrozenCaret = useCallback(() => {
    if (!sttEndpointDisarmedRef.current) return
    const frozen = frozenCaretRef.current
    const released = lastDictationValueRef.current
    const cur = inputRef.current ?? ''
    // Untouched composer: a selection here is still a legitimate replacement
    // target, which is what dictating over a selection is supposed to do.
    if (!frozen || released === null || cur === released) return
    // Bound the edit to the region between the longest common prefix and suffix.
    let lcp = 0
    while (lcp < released.length && lcp < cur.length && released[lcp] === cur[lcp]) lcp++
    let lcs = 0
    while (
      lcs < released.length - lcp && lcs < cur.length - lcp &&
      released[released.length - 1 - lcs] === cur[cur.length - 1 - lcs]
    ) lcs++
    const start = frozen.start
    let next: number
    if (start <= lcp) next = start                                    // edit is after it
    else if (start >= released.length - lcs) next = start + (cur.length - released.length)
    else next = voiceCaretRef.current?.start ?? start                 // edit straddles it
    next = Math.max(0, Math.min(next, cur.length))
    frozenCaretRef.current = { start: next, end: next }
  }, [inputRef, voiceCaretRef])
  // The hook's EFFECTIVE streaming mode: streaming is only truly active when the
  // config asks for it AND the browser supports it (AudioWorklet/WS). Mirrored
  // from voice.streamEnabled (set by the effect below, once `voice` exists) so
  // the disarm + cross-slot-routing decisions gate on what the hook ACTUALLY
  // runs, not the raw config. Keying those on the config alone would, in a
  // browser without AudioWorklet, treat a batch-fallback session as streaming
  // and disarm/drop its (only) transcript.
  const streamEnabledRef = useRef(false)
  // Splice a dictation transcript into `base` at the caret (frozen snapshot
  // when streaming, else the live caret), returning the new value and the caret
  // offset to restore. Falls back to appending when no caret is known (e.g. the
  // composer was never focused).
  const spliceDictation = useCallback((base: string, text: string): { value: string; caret: number } =>
    spliceDictationText(base, text, frozenCaretRef.current ?? voiceCaretRef.current), [voiceCaretRef])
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
   * Deliberately does NOT auto-submit and does NOT touch `lastDictationAnchorRef`:
   * this is a correction to a finished transcript, not a new dictation, and the
   * live-region bookkeeping belongs to the capture that produced it.
   */
  const polishDictation = useCallback((raw: string, written: string, end: number) => {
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
        const next = written.slice(0, start) + res.text + written.slice(end)
        if (next === written) return
        // A reply for an earlier capture rewrites text that capture left in the
        // composer. A release armed since belongs to a later capture and did not
        // dictate this, so it must not send it: drop it and keep the draft.
        if (startGenRef.current !== capture) releaseSubmitRef.current = null
        else noteVoiceWrite(next, res.text)
        setInput(next)
        voicePendingCaretRef.current = start + res.text.length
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
  }, [inputRef, setInput, voicePendingCaretRef, noteVoiceWrite])
  // Deliver a finished transcript to the slot that INITIATED the recording,
  // using the session id useVoiceInput snapshotted at record-start (falling back
  // to this host's session for the ordinary same-slot case). Same-slot splices
  // into the live composer; a background slot is handed to the host's
  // `deliverOffScreen` (ChatPage: appended to its persisted draft — recoverable,
  // shown on return — instead of leaking into the active session or being
  // dropped).
  const applyVoiceText = useCallback((text: string, transcriptSession: string | null, origin: TranscriptOrigin) => {
    // Disarmed after a send (streaming) — the transcript was already sent, so
    // drop it for EVERY route. Checked FIRST (before the cross-slot branch) so a
    // late final can't slip the already-sent text back into the originating
    // slot's draft.
    //
    // `sttAppendDisarmedRef` covers the narrower case: a manual stop whose
    // hypothesis is already in the composer. This route APPENDS, so letting the
    // close-time final through there would duplicate the utterance.
    //
    // Both are STREAMING-only states — every site that arms them is gated on
    // streaming — so they are keyed on where the text came from, not on the mode
    // selected right now. A batch transcription can outlive the page that started
    // it and land after streaming was switched on, and its onstop transcript is
    // always the only copy: suppressing it would delete what the user said.
    if (origin === 'stream' && (sttDisarmedRef.current || sttAppendDisarmedRef.current)) return
    const target = transcriptSession ?? sessionIdRef.current
    const append = (base: string) => base + dictationSeparator(base, text) + text
    // Splice into the LIVE composer only when the host says its composer is the
    // one on screen for the target. Otherwise route to the host's off-screen
    // delivery.
    const onScreen = isComposerFor(target)
    if (!onScreen) {
      // Off-screen (or not-yet-settled) delivery is BATCH ONLY. Streaming splices
      // its live hypothesis into `input`, which is flushed into the draft on
      // switch, so a cross-slot append would double it — a streaming final that
      // lands off its slot is dropped (pre-existing behaviour). Batch has no
      // partial, so appending to the slot's draft is unambiguous. Keyed on the
      // text's origin rather than the live streaming setting, which is a proxy
      // that goes wrong for a batch transcript arriving after the mode changed.
      // A release never sends into a chat that is not on screen: the person
      // finds the transcript there as a draft instead.
      releaseSubmitRef.current = null
      if (!target || origin === 'stream') return
      const deliver = deliverOffScreenRef.current
      if (!deliver) return
      const landed = deliver(target, append)
      // The parked draft now holds spoken words, so its next send is dictated.
      markDictated(typeof landed === 'string' ? landed : target, dictationScopeRef.current)
      return
    }
    // Foreground: streaming seeds frozenInputRef/frozenCaretRef in onPartial
    // (the pre-dictation snapshot); the batch path never fires onPartial so both
    // are null — fall back to the live composer text + caret so the transcript
    // inserts at the cursor instead of overwriting (or blindly appending to)
    // what the user typed.
    rebaseFrozenCaret()
    const spliced = spliceDictation(frozenInputRef.current ?? inputRef.current ?? '', text)
    // Only arm the caret restore when the value actually changes. If a streaming
    // final equals the last partial, setInput is a no-op and the restore effect
    // (keyed on `value`) never fires — leaving a stale pending caret that would
    // hijack the user's NEXT edit.
    // A batch transcript is spliced into whatever the composer holds now, so
    // text typed while it was transcribing is already in `inputRef` here and
    // reads as an edit, which keeps the result a draft.
    // A HELD transcript is an earlier capture's, delivered late on a return or
    // a slot switch: it was never this release's dictation, so it ends the release.
    const held = deliveringHeld()
    if (held) releaseSubmitRef.current = null
    noteVoiceWrite(spliced.value, text)
    if (spliced.value !== inputRef.current) {
      setInput(spliced.value)
      markDictated(target, dictationScopeRef.current)
      voicePendingCaretRef.current = spliced.caret
      if (held) {
        setHeldLanded(true)
        if (landedTimerRef.current) clearTimeout(landedTimerRef.current)
        landedTimerRef.current = setTimeout(() => setHeldLanded(false), HELD_LANDED_MS)
      }
    }
    frozenInputRef.current = null
    lastDictationAnchorRef.current = null
    lastDictationValueRef.current = null
    postStopEditedRef.current = false
    frozenCaretRef.current = null
    // After the write, never before it: the transcript must be in the composer and
    // sendable first. Covers both origins, because both streaming finals and batch
    // results reach the composer through this one branch.
    // A NEW delivery ends the previous one's lifetime, so two dictations in flight
    // cannot have the later one's reply land on the earlier one's span.
    composerEpochRef.current += 1
    // And with it the notice describing that delivery's cleanup: this delivery is
    // about to get its own answer, and a stale failure would sit on top of it.
    setPolishError(null)
    if (sttPolishRef.current) polishDictation(text, spliced.value, spliced.caret)
    if (releaseSubmitRef.current) setReleaseTick(t => t + 1)
  }, [isComposerFor, spliceDictation, rebaseFrozenCaret, inputRef, setInput, voicePendingCaretRef, polishDictation, noteVoiceWrite])
  // Capture can end from a manual release or from the readiness-buffer ceiling.
  // Both release the composer for typing while the same socket still sends finals.
  const protectStoppedDictation = useCallback(() => {
    if (!streamEnabledRef.current || sttEndpointDisarmedRef.current) return
    sttEndpointDisarmedRef.current = true
    if (frozenInputRef.current !== null) {
      // Partials already own the region; close-time delivery would duplicate it.
      sttAppendDisarmedRef.current = true
    } else {
      // Freeze the release caret, but keep the live draft for a cold stream's first
      // result so typing before that result is preserved at its authored position.
      frozenCaretRef.current = voiceCaretRef.current
      lastDictationValueRef.current = inputRef.current
    }
  }, [inputRef, voiceCaretRef])
  const onPartial = useCallback((text: string, partialSession: string | null) => {
    // Streaming partials only fire while the originating slot is on screen
    // (switching slots stops the stream), so a partial attributed to any
    // other slot is a late straggler — drop it rather than smear a
    // half-word into the wrong session.
    if (partialSession && partialSession !== sessionIdRef.current) return
    // Deliberately NOT gated on `sttAppendDisarmedRef`: after a manual stop
    // the socket is still draining, and this is the route that carries the
    // stabilised text. It REPLACES the region at the frozen boundary rather
    // than appending, so letting it keep firing cannot duplicate anything —
    // it is what turns the last unstable hypothesis into the real transcript.
    if (sttDisarmedRef.current) return
    if (text.trim()) setTranscriptStarted(true)
    // Snapshot the pre-dictation text AND caret on the first partial
    // (before setInput, so the updater stays pure — no ref mutation inside a
    // function React may invoke twice) so every later partial and the final
    // insert at the same spot, replacing the growing hypothesis.
    if (frozenInputRef.current === null) {
      frozenInputRef.current = inputRef.current
      markedBeforeHypothesisRef.current = isDictated(sessionIdRef.current, dictationScopeRef.current)
      // Do not clobber a caret a cold-stream stop already froze: that one is
      // the release-time insertion point, and the live caret is now wherever
      // the user has typed since.
      frozenCaretRef.current = frozenCaretRef.current ?? voiceCaretRef.current
    }
    rebaseFrozenCaret()
    const spliced = spliceDictation(frozenInputRef.current ?? '', text)
    // Everything up to and including the dictated insertion. What follows it
    // in the composer (an existing tail, and anything typed after release) is
    // carried across untouched rather than rebuilt from the snapshot.
    const anchor = spliced.value.slice(0, spliced.caret)
    let next = spliced.value
    // Where the caret should end up. Defaults to the end of the dictated
    // region (the ordinary "we own the composer" case); the post-stop branch
    // overrides it when the text is the user's to steer.
    let caretTarget: number | null = spliced.caret
    if (sttEndpointDisarmedRef.current) {
      // POST-STOP DRAIN. The user has let go, so as far as they are concerned
      // dictation is over and they may already be typing — at the restored
      // caret, which for mid-draft dictation sits in the MIDDLE of the text.
      // Rebuilding from the frozen snapshot would delete that typing, so
      // verify our own prefix is still intact and splice the correction in
      // ahead of whatever now follows it. If the prefix cannot be verified
      // the user edited inside the dictated region; leave the composer alone
      // rather than guess — same policy as cancelVoice, for the same reason:
      // a heuristic here deletes user-authored text.
      //
      // Gated on the ENDPOINT flag, not the append flag: a cold-stream stop
      // deliberately leaves the append armed (the close-time final is the
      // only copy of the utterance), so keying off it would skip this branch
      // in exactly the case where it is still needed.
      //
      // During recording this does not apply: the region is being actively
      // rewritten and that behaviour is unchanged.
      const prev = lastDictationAnchorRef.current
      const cur = inputRef.current ?? ''
      // The composer now holds a copy of the utterance, which is the exact
      // condition the append flag encodes — so close the close-time route
      // here rather than at stop time. stopVoice could not decide this: with
      // frozenInputRef still null it had to leave the append armed, because
      // back then the close-time final really was the only copy. Once a drain
      // partial has landed that is no longer true, and letting the final
      // through would re-splice from the snapshot and delete whatever the
      // user typed after the release.
      sttAppendDisarmedRef.current = true
      // Checked OUTSIDE the anchor guard: on a cold stream the first drain
      // partial has no anchor yet, but the user may already have typed since
      // the release, and their caret must still be left alone.
      if (cur !== lastDictationValueRef.current) postStopEditedRef.current = true
      // A null anchor means no partial has landed yet — the cold-stream stop.
      // This IS the first write: there is nothing to preserve and nothing to
      // verify, and returning here would drop the utterance. Fall through to
      // the plain write, which establishes the anchor for the next update.
      // The typed text is inside the snapshot (taken from the LIVE composer)
      // and the insertion point is the caret stopVoice froze at the release,
      // so the transcript lands where the user was speaking rather than after
      // what they wrote afterwards.
      if (prev !== null) {
        if (!cur.startsWith(prev)) return
        next = anchor + cur.slice(prev.length)
        if (postStopEditedRef.current) {
          // Their caret is in their own text, so it must not be dragged to the
          // end of the dictation — but NOT arming it is not "leaving it
          // alone" either: React replaces the textarea value and the browser
          // resets the DOM caret to the end. Re-arm it at the same LOGICAL
          // spot, shifted by how much the region ahead of it grew or shrank.
          const live = voiceCaretRef.current
          caretTarget = live && live.start >= prev.length
            ? live.start + (anchor.length - prev.length)
            : null
        }
      } else if (postStopEditedRef.current) {
        // Cold-stream first write with typing already done: there is no old
        // anchor to measure a shift against, and the value commit leaves the
        // caret at the end — which is past their text, a sane place to be.
        caretTarget = null
      }
    }
    lastPartialTextRef.current = text
    if (next !== inputRef.current) {
      noteVoiceWrite(next, text)
      setInput(next)
      // A hypothesis that retracts to nothing puts the earlier draft back and
      // dictates no words, so it takes back only a mark this hypothesis set.
      if (text.trim()) markDictated(sessionIdRef.current, dictationScopeRef.current)
      else if (!markedBeforeHypothesisRef.current) clearDictated(sessionIdRef.current, dictationScopeRef.current)
      if (caretTarget !== null) voicePendingCaretRef.current = caretTarget
    }
    lastDictationAnchorRef.current = anchor
    lastDictationValueRef.current = next
  }, [spliceDictation, rebaseFrozenCaret, inputRef, setInput, voiceCaretRef, voicePendingCaretRef, noteVoiceWrite])
  // Semantic endpointing (stt.endpointing) judged the utterance complete:
  // auto-submit. The composer already holds the streamed transcript via
  // onPartial, and the host's send reads its composer + stops the live capture
  // itself (via `disarmForSend`), so this is the same path as pressing Enter
  // mid-dictation — just triggered by the backend verdict.
  const onEndpoint = useCallback(() => {
    // A manual stop is the user saying "stop capturing", so a backend
    // endpoint verdict arriving during the drain must not turn that into an
    // unrequested send. The endpoint flag is what covers a COLD-stream stop,
    // where no partial landed and the append flag is deliberately left unset
    // so the close-time final can still deliver the utterance.
    if (sttDisarmedRef.current || sttAppendDisarmedRef.current || sttEndpointDisarmedRef.current) return
    onAutoSubmitRef.current?.()
  }, [])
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
  // Latch across the async start: the engine flips `recording` only once the
  // stream is live, and a second composer's click inside that window must
  // already see the mic as taken. Generation-scoped: only the start that set
  // the latch may clear it, so a same-instance re-entry (a double-click during
  // startup) cannot release ownership while the first start is still pending
  // and let another composer capture concurrently.
  const startingRef = useRef(false)
  const startBlockedRef = useRef(false)
  startBlockedRef.current = !!host.startBlocked
  const startGenRef = useRef(0)
  // See `startVoice`: the dictation mark as it stood when the capture began.
  const markedBeforeCaptureRef = useRef(false)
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
   */
  const startVoice = useCallback((opts?: { silent?: boolean }): Promise<void> | void => {
    // A typing-locked composer takes no dictation: the transcript would edit a
    // read-only draft. The mic button and the push-to-talk key both come here.
    if (startBlockedRef.current) return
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
    sttDisarmedRef.current = false
    sttAppendDisarmedRef.current = false
    sttEndpointDisarmedRef.current = false
    // A release still waiting on the previous capture ends here: its words are
    // already in the composer, and this capture is about to add to them.
    releaseSubmitRef.current = null
    lastPartialTextRef.current = ''
    setTranscriptStarted(false)
    // Reset stale snapshot from a prior session that ended without
    // finals — otherwise onPartial sees a non-null ref, skips
    // re-snapshotting, and text typed between sessions is dropped.
    frozenInputRef.current = null
    lastDictationAnchorRef.current = null
    lastDictationValueRef.current = null
    postStopEditedRef.current = false
    frozenCaretRef.current = null
    tapThisSessionRef.current = !opts?.silent
    // Whether this composer already held dictated words before this capture, so
    // a discard that takes this capture's words back out can also take back the
    // mark it set, and only that one.
    markedBeforeCaptureRef.current = isDictated(sessionIdRef.current, dictationScopeRef.current)
    // Paired with `voice.start()`'s own `setError(null)` below: the two halves of the
    // composer's error reach the user as one value, so a capture that clears one and
    // not the other leaves the dictation panel blanked for a microphone that works.
    setPolishError(null)
    setMicOwner(instanceId, sessionIdRef.current)
    startingRef.current = true
    const gen = ++startGenRef.current
    const started = voice.start()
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
    const live = voiceRef.current
    const sends = intent === 'send' || (intent === 'finish' && submitOnReleaseRef.current)
    if (sends && live.recording && !sttDisarmedRef.current) {
      releaseSubmitRef.current = {
        session: sessionIdRef.current,
        capture: startGenRef.current,
        origin: live.transport ?? (streamEnabledRef.current ? 'stream' : 'batch'),
        expected: inputRef.current ?? '',
        // A streaming partial already in the composer is this dictation's text,
        // but only while it still has words: an empty partial retracted it.
        delivered: frozenInputRef.current !== null && lastPartialTextRef.current.trim() !== '',
        sawBusy: false,
        // Typing after the last partial and before the stop is an edit too:
        // the composer no longer holds what the dictation wrote.
        edited: frozenInputRef.current !== null && lastDictationValueRef.current !== null
          && (inputRef.current ?? '') !== lastDictationValueRef.current,
        errorAtStop: live.error,
      }
    }
    protectStoppedDictation()
    // The stop is the finger's own act, so it is felt at once, not on settle.
    if (tapThisSessionRef.current) haptic('medium')
    stopCapture()
  }, [protectStoppedDictation, stopCapture, inputRef])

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
   * The desktop app reports that the OS session locked. A recording this
   * composer owns stops as a draft: no intent, so it never sends, even with
   * `stt.submit_on_release` on. The person was not there to choose to send it.
   * Only the owning composer stops it, since every mounted composer hears the
   * same message. Absent in a browser, where nothing can see a screen lock.
   */
  useEffect(() => {
    const subscribe = typeof window !== 'undefined' ? window.electronAPI?.onSessionLocked : undefined
    if (!subscribe) return
    return subscribe(() => {
      const live = voiceRef.current
      if (live.recording && live.sessionOwner === sessionIdRef.current) stopVoice()
    })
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
  // Cancel (discard) the in-progress dictation — Esc. Batch simply drops the
  // pending audio (the hook's onstop skips transcription), so nothing lands in
  // the composer. Streaming additionally disarms the draining final AND removes
  // the live dictated region from the composer at the frozenInputRef boundary:
  // the region is recomputed with the same `spliceDictation` call onPartial used
  // (so it matches a mid-draft caret splice, not just an append), and we drop
  // exactly that region — preserving the pre-dictation text verbatim (including
  // its own trailing whitespace) AND any suffix typed after the dictation. When
  // the region can't be verified (the user replaced/edited it), leave the
  // composer unchanged rather than restoring the snapshot and losing that edit.
  // Uses voiceRef.current (not `voice`) so this prop stays referentially stable
  // and does not re-render the composer every render — matching toggleVoice.
  const cancelVoice = useCallback(() => {
    // A discard is never a send, including over a release already waiting on
    // its drain (the strip's discard and Esc both reach the drain).
    releaseSubmitRef.current = null
    // Which utterance this discard is ending is answered by the SESSION in
    // flight, `voice.transport`, and only then by the saved mode. The mode
    // describes the utterance the user will start next, and the two come apart
    // exactly where it costs the most: turning streaming off mid-capture is
    // converted by the engine's own effect into a drain, so the socket is still
    // the live session while the mode already reads batch. Gated on the mode
    // alone, this discard closed that socket and left the words it had promised
    // to take back sitting in the draft.
    //
    // The mode is kept as the second term rather than replaced, because a final
    // can still be in transit in the instant after the engine clears its own
    // flags, and then the mode is the only signal left that one is coming. Both
    // terms only ever WIDEN what is disarmed, which costs nothing: a batch
    // transcript is exempt from `sttDisarmedRef` by design, and the removal below
    // verifies its own ground before touching a character.
    if (voiceRef.current.transport === 'stream' || streamEnabledRef.current) {
      sttDisarmedRef.current = true
      // Remove the dictated region at the frozenInputRef boundary, preserving
      // the pre-dictation text EXACTLY (including its own trailing whitespace)
      // and any suffix the user typed after the dictation. onPartial rebuilt the
      // composer as `frozen [+ ' ' separator] + partial`, so reconstruct that
      // exact region and drop only it — never a blanket trailing-space strip.
      const cur = inputRef.current ?? ''
      const frozen = frozenInputRef.current
      const p = voiceRef.current.partial
      if (frozen !== null && p) {
        // Reconstruct the composer value through the SAME pure function that
        // wrote it. onPartial splices at the snapshotted caret, so for a
        // mid-draft caret the value is `before + lead + partial + trail + after`
        // — NOT `frozen + separator + partial`. Re-deriving the region with an
        // append-only formula failed `startsWith` for every mid-draft dictation
        // and fell through to the leave-unchanged branch, stranding the partial
        // in the draft. spliceDictation reads the same frozen caret, so this
        // reproduces the write exactly for both the append and mid-caret shapes.
        const region = spliceDictation(frozen, p)
        const written = region.value
        if (cur.startsWith(written)) {
          // The composer still begins with exactly the region onPartial wrote.
          // Restore the pre-dictation text verbatim and keep any suffix the user
          // typed after it -- re-deriving that one seam, because the separator the
          // write put between the draft and the dictated words is inside the
          // region being dropped. A draft that ended in whitespace keeps it and
          // the rule adds nothing; one that did not would otherwise have the
          // typed run abut its last word.
          const typedSuffix = cur.slice(written.length)
          setInput(frozen + dictationSeparator(frozen, typedSuffix) + typedSuffix)
          if (!markedBeforeCaptureRef.current) clearDictated(sessionIdRef.current, dictationScopeRef.current)
        } else {
          // MID-DRAFT, which is the ordinary shape rather than an edge: the
          // restored caret sits at the END of the dictated region, so typing
          // during the drain lands BETWEEN that region and the tail which
          // follows it. The composer then reads `head + typed + tail`, and the
          // whole-value prefix check above cannot match it. Verify the two ends
          // independently instead — the dictated region is still the prefix, the
          // pre-existing tail is still the suffix — which identifies the typed
          // run exactly and licenses rebuilding the pre-dictation text with only
          // that run put back where they typed it.
          //
          // `head` is the anchor onPartial maintains, i.e. the region actually in
          // the composer. `tail` has to come from this reconstruction and NOT
          // from `lastDictationValueRef`: a drain-time correction folds the typed
          // run into that value, so a tail read from there swallows the run,
          // computes it as empty, and deletes the user's own words.
          const head = lastDictationAnchorRef.current ?? written.slice(0, region.caret)
          const tail = written.slice(region.caret)
          const caret = frozenCaretRef.current ?? voiceCaretRef.current
          // The insertion point `spliceDictationText` derives its own `before`
          // from, read the same way so the two agree by construction.
          const at = caret ? Math.min(caret.start, frozen.length) : frozen.length
          // Where the replaced span ENDED in the pre-dictation draft. Dictating
          // over a selection stands in place of `frozen[at..resumeAt)`, so the
          // rollback owes two things that are easy to confuse: give that span
          // back, and resume the typed run AFTER it, because the caret the user
          // typed at was restored to the end of what replaced it. Rebuilding at
          // `at` does the first and gets the second backwards, moving their typing
          // in front of their own selected words. Identical to `at` for a
          // collapsed caret, which is every case that has no selection.
          const resumeAt = caret
            ? Math.max(at, Math.min(caret.end, frozen.length))
            : frozen.length
          if (
            cur.length >= head.length + tail.length &&
            cur.startsWith(head) && cur.endsWith(tail) &&
            // The span invariant, checked rather than assumed: the region's own
            // prefix has to BE the pre-dictation text up to that insertion point.
            // A caret that has moved on since the write fails here and the
            // composer is left alone, rather than edited at the wrong offset.
            head.slice(0, at) === frozen.slice(0, at)
          ) {
            const typed = cur.slice(head.length, cur.length - tail.length)
            // Both seams are re-derived through `dictationSeparator`, the rule
            // `spliceDictationText` itself applies. The separators it wrote live
            // INSIDE `head` and `tail`, which are the two pieces being dropped,
            // so splicing `typed` in raw hands back a draft with its words glued
            // at the junction ("Hi team, " + "plus" + "see you").
            //
            // Not `spliceDictation(frozen, typed)`, which would apply the rule
            // but drop the selection again: it takes its `after` from the caret's
            // END on a draft that still HAS the selected span, so that span is
            // deleted a second time by a rollback whose job is to restore it.
            // Here the split point carries the span and only the separator rule
            // is borrowed. An empty `typed` needs no branch -- the rule answers ''
            // at both seams, leaving exactly `frozen`.
            const before = frozen.slice(0, resumeAt)
            const after = frozen.slice(resumeAt)
            const lead = dictationSeparator(before, typed)
            setInput(
              before + lead + typed + dictationSeparator(typed, after) + after,
            )
            // Arm the caret at the end of what the USER typed, not at the end of
            // the value. Leaving it unarmed is not "leaving it alone": React
            // replaces the textarea value and the browser resets the DOM caret to
            // the end, which after the discard hands focus back would drop them
            // behind the draft's restored tail instead of where they were typing.
            // The same compensation the delivery path above already makes.
            voicePendingCaretRef.current = before.length + lead.length + typed.length
            if (!markedBeforeCaptureRef.current) clearDictated(sessionIdRef.current, dictationScopeRef.current)
          }
          // else: the dictated region can't be verified exactly — the user edited
          // or replaced it (e.g. deleted the separator, or typed their own text
          // that merely ends in the same word as the partial). Leave the composer
          // UNCHANGED: a suffix-match heuristic here would delete user-authored
          // text ("say hello" -> "say"). The disarm above still drops the draining
          // final, so no dictation is committed; at worst the visible partial
          // lingers for the user to clear.
        }
      }
      // (frozen===null, or no current partial: nothing verifiably removable —
      // leave the composer as-is rather than risk clobbering user text.)
      // Clear BOTH halves of the snapshot: they are written together in
      // onPartial and a surviving caret would aim the next session's first
      // splice at a position from the discarded one.
      frozenInputRef.current = null
      lastDictationAnchorRef.current = null
      lastDictationValueRef.current = null
      postStopEditedRef.current = false
      frozenCaretRef.current = null
    }
    voiceRef.current.cancel()
  }, [spliceDictation, inputRef, setInput, voiceCaretRef, voicePendingCaretRef])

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
  const { config: pttConfig } = usePushToTalk(
    {
      recording: voice.recording,
      // silent: a bare modifier is also an ordinary typing modifier, so a
      // keystroke must never raise the voice-setup modal on its own.
      start: () => startVoice({ silent: true }),
      stop: stopVoice,
      cancel: cancelVoice,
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
  // Clearing frozenInputRef here means a streaming final that lands after a
  // switch-and-return rebases on the LIVE input, so edits made after returning
  // are preserved rather than clobbered by a stale snapshot.
  useEffect(() => {
    frozenInputRef.current = null
    lastDictationAnchorRef.current = null
    lastDictationValueRef.current = null
    postStopEditedRef.current = false
    frozenCaretRef.current = null
    // Drop the previous slot's caret so dictating in a freshly switched-to slot
    // (without touching its composer) appends to that slot's draft instead of
    // inserting at the old slot's offset.
    voiceCaretRef.current = null
    // Streaming ONLY: disarm so a delayed streaming final arriving after this
    // switch is dropped instead of appended. Its live partial was already
    // flushed into the outgoing slot's draft, so appending the full final on
    // return would duplicate the dictated text ("hello hello"). Batch is NOT
    // disarmed — its single final is routed to the originating slot's draft by
    // applyVoiceText. (Cross-slot streaming delivery is a follow-up; streaming
    // is opt-in and off by default.)
    if (streamEnabledRef.current) sttDisarmedRef.current = true
    // Leaving the chat ends a waiting release: the send must never land in the
    // chat switched to, and coming back finds the transcript as a draft.
    releaseSubmitRef.current = null
    if (voiceRef.current.recording) voiceRef.current.toggle()
    // A batch transcript that settled while no composer showed its session is
    // held by the inbox; this composer may be that session's now. Not on mount:
    // subscribing hands it over after the host's own mount effects (its draft
    // restore), and delivered here, before them, the restore overwrites it.
    if (redeliveredForRef.current !== sessionId) redeliverPending()
    redeliveredForRef.current = sessionId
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
   * polish is in flight, and (batch) the transcriber has answered. It runs
   * after the commit that settled it, so the host's send reads the final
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
    if (!r.delivered || r.edited) return
    const now = inputRef.current ?? ''
    if (now !== r.expected || !now.trim()) return
    onAutoSubmitRef.current?.()
  }, [voice.recording, voice.transcribing, voiceError, sessionOwnerNow, releaseTick, inputRef])

  /**
   * Sending while STREAMING dictation is live ends the dictation. The panel
   * advertises "Enter to send", so this path is reachable by design — and
   * without it, streaming STT keeps running past the send: `onPartial`
   * re-derives the composer value from `frozenInputRef`, which was snapshotted
   * BEFORE the send cleared it, so the next partial repopulates the composer
   * with text the user already sent. Disarm FIRST so any partial/final already
   * in flight is dropped, then stop capture (stop() is async — up to 5s for
   * the backend close).
   *
   * STREAMING ONLY, deliberately. In batch mode the transcription arrives
   * exactly once, from `MediaRecorder.onstop` AFTER capture ends, and it
   * arrives through `onText` — which honours `sttDisarmedRef`. Disarming here
   * would throw away the entire recording, which is the opposite of the bug
   * being fixed. Batch therefore keeps its pre-existing behaviour untouched:
   * capture continues, and the transcript lands when the user stops.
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
    if (voiceRef.current.recording && streamEnabledRef.current) {
      sttDisarmedRef.current = true
      frozenInputRef.current = null
      lastDictationAnchorRef.current = null
      lastDictationValueRef.current = null
      postStopEditedRef.current = false
      voiceRef.current.toggle()
    }
  }, [])

  /** Clears both halves, so one dismissal means what the user thinks it means.
   *  Depends on the stable `voice.clearError`, not on `voice`: useVoiceInput
   *  returns a fresh object every render, and this callback is the composer's
   *  only inputProps key that would otherwise change on every stream tick. */
  const voiceClearError = voice.clearError
  const clearVoiceError = useCallback(() => {
    setPolishError(null)
    voiceClearError()
  }, [voiceClearError])

  return {
    voice,
    voiceOwned,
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
