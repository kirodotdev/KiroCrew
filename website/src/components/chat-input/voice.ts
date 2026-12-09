import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useDictationPanelUsable } from '../VoiceDictationPanel'
import { useTouchPushToTalk } from '../../hooks/useTouchPushToTalk'
import { usePointerHoldToTalk } from '../../hooks/usePointerHoldToTalk'
import { bindingAriaKeyshortcuts, bindingLabel, type PttBinding } from '../../lib/pushToTalk'
import { useAppSelector } from '../../store'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { isTouchDevice } from '../../utils/isTouchDevice'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { i18nT } from '../../i18n/t'
import type { ComposerVoiceInputProps } from '../../chat-core/composer/Composer'
import type { ComposerControl, ComposerSelection, PlaceCaret } from '../composerControl'
import { anotherEscapeOwnerIsOpen } from './escapeOwners'
import { useEscapeLayerAfterHandlers } from '../../hooks/useEscapeLayerAfterHandlers'
import { slotRowByKey } from '../../store/slotIndex'

/* Dictation as the composer sees it. The Composer root's Voice atom
   (`chat-core/composer/useComposerVoice.ts`) owns capture, the one-mic mutex
   and the transcript splice; the composer reads its slice and owns what is
   on screen: the caret the splice lands at, the dictation panel, Escape to
   discard, and on touch the hold-to-talk mode that swaps the textarea for a
   press-and-hold target. */

type VoiceInput = Partial<ComposerVoiceInputProps>
/** No Voice atom mounted: every dictation value at its idle default. */
export const NO_VOICE: VoiceInput = {}
/**
 * Whether the composer is in hold-to-talk mode (`'1'`) — the WeChat-style swap
 * where the textarea is replaced by a hold target. Persisted because using voice
 * is a habit rather than a per-message choice: someone who dictates does it all
 * day, and resetting to the keyboard on every mount taxes exactly them.
 */
const VOICE_MODE_LS_KEY = 'mc-voice-mode'

/** Zero-arg stand-in for an absent voice control. Separate from
 *  `noopSelectDevice`, whose one parameter makes it unassignable to `() => void`. */
const noopVoiceControl = () => {}

/** The message box an event belongs to: the textarea or the rich editor's
 *  root, else null. A picker's `<input>` has no dictated text under it. */
const messageEditorOf = (target: EventTarget | null): HTMLElement | null =>
  target instanceof HTMLTextAreaElement ? target
    : target instanceof HTMLElement ? target.closest<HTMLElement>('[contenteditable="true"]')
      : null

/** The dictation bridge: the caret a transcript splices in at, the panel above
 *  the persistent desktop editor, focus while a transcript lands, Escape to
 *  discard, and the IME composition dictation waits out (`compositionRootRef`
 *  goes on the element holding both editors). */
export function useDictationControls({ composerControl, placeCaret, value, autoFocusKey, anyPickerOpenRef, voiceCaretRef, voicePendingCaretRef, voiceDictationPanel, voiceRecording, voiceDrainCancellable, voiceError, voiceSampleRef, voiceTranscribing, onVoiceCancel, onVoiceToggle, onVoiceCompositionCheck, onVoiceUserInput, onVoiceValue, onVoiceComposing }: {
  composerControl: () => ComposerControl | null
  placeCaret: PlaceCaret
  value: string
  autoFocusKey?: string | null
  /** Any of the composer's trigger pickers is open: they own Escape. */
  anyPickerOpenRef: React.RefObject<boolean>
  voiceCaretRef: VoiceInput['voiceCaretRef']
  voicePendingCaretRef: VoiceInput['voicePendingCaretRef']
  voiceDictationPanel: boolean
  voiceRecording: boolean
  /** A released streaming utterance is still queued behind the recogniser and
   *  can be called off. True exactly through the post-release drain, when
   *  `voiceRecording` is already false — the window this control exists for. */
  voiceDrainCancellable: boolean
  voiceError: VoiceInput['voiceError']
  voiceSampleRef: VoiceInput['voiceSampleRef']
  voiceTranscribing: boolean
  onVoiceCancel: VoiceInput['onVoiceCancel']
  onVoiceToggle: VoiceInput['onVoiceToggle']
  onVoiceCompositionCheck: VoiceInput['onVoiceCompositionCheck']
  onVoiceUserInput: VoiceInput['onVoiceUserInput']
  onVoiceValue: VoiceInput['onVoiceValue']
  onVoiceComposing: VoiceInput['onVoiceComposing']
}) {
  /** True while a pointer hold is down (`holdCaret`). */
  const caretHeldRef = useRef(false)
  /**
   * Take the live selection as dictation's caret. While a pointer hold is down
   * the browser keeps drag-selecting under the held button, and a range here
   * would have the transcript replace the drifted-over draft, so only a
   * collapsed caret is taken. Dictation's own caret restore writes directly.
   */
  const takeLiveCaret = useCallback((selection: ComposerSelection | null | undefined) => {
    if (!selection || !voiceCaretRef) return
    if (caretHeldRef.current && selection.start !== selection.end) return
    voiceCaretRef.current = selection
  }, [voiceCaretRef])
  const publishLexicalSelection = useCallback((selection: ComposerSelection) => {
    takeLiveCaret(selection)
  }, [takeLiveCaret])
  // Publish the live caret so ChatPage's dictation handler can splice a
  // transcript in at the cursor instead of appending. Written on every caret
  // move (typing, click, selection); the value persists through blur (clicking
  // the mic button), which is exactly when a batch transcript needs it.
  const recordCaret = useCallback(() => {
    takeLiveCaret(composerControl()?.getSelection())
  }, [composerControl, takeLiveCaret])
  /**
   * The pointer hold's side of the caret: `true` once it has collapsed the
   * selection to where the words go (publish that caret, and take only carets
   * until the hold ends), `false` when the hold is over. The rich editor reads
   * its selection from its own state, which catches up with the collapsed DOM
   * selection on the next `selectionchange`; until then the read is the old
   * range and is refused, and the editor's own publish brings the caret.
   */
  const holdCaret = useCallback((holding: boolean) => {
    caretHeldRef.current = holding
    if (holding) recordCaret()
  }, [recordCaret])
  // Restore the caret after a dictation transcript lands in `value`. The update
  // arrives via the parent (onChange → ChatPage setInput → value prop), so the
  // parent can't set the DOM selection itself. It is set in this commit, before
  // the browser handles the next keystroke: the textarea already holds `value`,
  // and Lexical's controlled-value layout effect, a descendant, has applied it.
  // Cheap on ordinary edits — it no-ops unless a dictation splice armed a
  // pending caret. While the lazy rich editor has not mounted, `placeCaret`
  // holds the selection and lands it on whichever editor mounts. The control is
  // read through a ref so an engine switch (the rich editor's chunk failing
  // over to the textarea) does not re-run this effect and cancel a held caret.
  const composerControlRef = useRef(composerControl)
  composerControlRef.current = composerControl
  useLayoutEffect(() => {
    const pendingRef = voicePendingCaretRef
    const pending = pendingRef?.current
    if (!pendingRef || pending == null) {
      // No dictation restore pending: keep voiceCaretRef in sync with the live
      // selection, but ONLY once it has been established by a real interaction.
      // Guard on an already-non-null ref so an untouched textarea holding an
      // existing draft doesn't publish offset 0 here (which would make the next
      // batch transcript prepend at 0 instead of using the append fallback that
      // a null ref provides).
      if (voiceCaretRef?.current) takeLiveCaret(composerControlRef.current()?.getSelection())
      return
    }
    pendingRef.current = null
    const start = Math.min(typeof pending === 'number' ? pending : pending.start, value.length)
    const end = Math.min(typeof pending === 'number' ? pending : pending.end, value.length)
    const control = composerControlRef.current()
    if (control) {
      control.setSelection(start, end)
      if (voiceCaretRef) voiceCaretRef.current = { start, end }
      return
    }
    // Cancelled if the slot switches (autoFocusKey) or value changes again
    // before the editor mounts, so this slot's caret never lands on another
    // slot's composer.
    return placeCaret(start, end, { onPlaced: () => { if (voiceCaretRef) voiceCaretRef.current = { start, end } } })
  }, [value, voicePendingCaretRef, voiceCaretRef, autoFocusKey, placeCaret, takeLiveCaret])
  // The composer's IME composition, reported to dictation, which holds its
  // writes while one is open: a write then would replace the text under the
  // IME. One tracker on the composer container serves both editors. The end is
  // reported a task after `compositionend` or after the final `input` that
  // follows it (Safari, Firefox), once the committed text has rendered.
  const onComposingRef = useRef(onVoiceComposing)
  onComposingRef.current = onVoiceComposing
  const onCompositionCheckRef = useRef(onVoiceCompositionCheck)
  onCompositionCheckRef.current = onVoiceCompositionCheck
  const onUserInputRef = useRef(onVoiceUserInput)
  onUserInputRef.current = onVoiceUserInput
  const [compositionRoot, setCompositionRoot] = useState<HTMLElement | null>(null)
  useEffect(() => {
    if (!compositionRoot) return
    let target: HTMLElement | null = null
    let release: ReturnType<typeof setTimeout> | undefined
    const end = () => {
      if (!target) return
      clearTimeout(release)
      release = setTimeout(() => {
        target = null
        release = undefined
        onCompositionCheckRef.current?.(null)
        onComposingRef.current?.(false)
      }, 0)
    }
    const onStart = (e: Event) => {
      const editor = messageEditorOf(e.target)
      if (!editor) return
      clearTimeout(release)
      release = undefined
      if (!target) onComposingRef.current?.(true)
      target = editor
      onCompositionCheckRef.current?.(
        () => editor.isConnected && editor.contains(document.activeElement),
      )
    }
    const onUserInput = (e: Event) => {
      if (messageEditorOf(e.target)) onUserInputRef.current?.()
    }
    const onInput = (e: Event) => {
      onUserInput(e)
      if (release !== undefined) end()
    }
    const onFocusOut = (e: Event) => { if (e.target === target) end() }
    const onFocusIn = (e: Event) => { if (target && !(e.target instanceof Node && target.contains(e.target))) end() }
    const listeners: [string, (e: Event) => void][] = [
      ['compositionstart', onStart], ['compositionend', end],
      ['beforeinput', onUserInput], ['input', onInput], ['paste', onUserInput], ['cut', onUserInput], ['drop', onUserInput],
      ['focusout', onFocusOut], ['focusin', onFocusIn],
    ]
    for (const [type, fn] of listeners) compositionRoot.addEventListener(type, fn, true)
    return () => {
      for (const [type, fn] of listeners) compositionRoot.removeEventListener(type, fn, true)
      clearTimeout(release)
      onCompositionCheckRef.current?.(null)
      if (target) onComposingRef.current?.(false)
    }
  }, [compositionRoot])
  // Dictation-panel gate. Two independent conditions must hold: the setting
  // is on and the OS is not asking for reduced motion (the hook covers
  // both). A mic error always falls through to
  // VoiceStatusBar, which owns the dismissible error affordance — the panel
  // has no way to surface it. Resolves to the sample ref (not a boolean) so
  // the non-optional prop narrows without a cast.
  const dictationUsable = useDictationPanelUsable(voiceDictationPanel && voiceRecording)
  const showDictation =
    dictationUsable && voiceRecording && !voiceError && voiceSampleRef ? voiceSampleRef : null
  // Every committed value, whatever changed it, so dictation can tell the
  // user's edits from its own writes the moment they land.
  useLayoutEffect(() => { onVoiceValue?.(value) }, [value, onVoiceValue])
  // Focus the composer while the panel is up or a batch transcript is landing,
  // so the user can type straight away while the words arrive.
  useEffect(() => {
    if (showDictation || voiceTranscribing) composerControl()?.focus()
  }, [showDictation, voiceTranscribing, composerControl])

  // Discarding a drain from the strip's own button removes the element the press
  // happened on: the discard clears `draining`, so `voiceDrainCancellable` goes
  // false and the strip unmounts with the focused button inside it. The effect
  // above cannot catch that -- a streaming drain has already cleared `recording`
  // (so `showDictation` is null) and `voiceTranscribing` is the batch flag -- and
  // focus would land on the document body, leaving the composer deaf to the very
  // keyboard and touch users this control was added for. Hand focus back as part
  // of the discard rather than on an effect edge, so it is the same press.
  //
  // Stays `undefined` when there is no discard to run, because the strip reads
  // the handler's presence as one of the two terms deciding whether to offer the
  // control at all: wrapping unconditionally would put a button on screen whose
  // only effect is to move focus.
  const cancelVoiceDrain = useMemo(
    () => onVoiceCancel
      ? () => {
        onVoiceCancel()
        composerControl()?.focus()
      }
      : undefined,
    [onVoiceCancel, composerControl],
  )

  // Escape CANCELS dictation (discards the audio), from ANYWHERE. Deliberately a
  // document-level listener rather than the textarea's onKeyDown: starting a
  // recording means clicking the mic button, so focus sits on that button and a
  // textarea-scoped handler never fires — the panel would advertise "Esc to
  // cancel" and do nothing. This DISCARDS: nothing is transcribed or inserted,
  // so an abandoned dictation is thrown away. Clicking the mic remains the
  // commit path (stop + transcribe).
  //
  // It also covers the post-release DRAIN, not just a live recording: a streaming
  // release reports capture over (`voiceRecording` false) while the utterance
  // stays queued behind a cold model, so keyed on `voiceRecording` alone this
  // listener unbinds at the release and the composer locks with no keyboard way
  // out (#13500). `voiceDrainCancellable` is that drain window. Through it the
  // only action is the discard: the `onVoiceToggle` fallback (stop + discard a
  // live recording) is withheld once capture has ended, since toggling there
  // would open a fresh recording — so a drain with no `onVoiceCancel` binds
  // nothing rather than the wrong action.
  //
  // It answers through the Escape stack (issue #25202) as a layer that acts
  // only after the key handlers on the press's way have run
  // (useEscapeLayerAfterHandlers), the place its old document bubble listener
  // had: an open menu/popover/selector (this composer has many) consumes its
  // own Escape first, and Radix and friends call preventDefault() when they
  // do, which leaves the dictation alone. The layer sits just above the
  // composer's own layer, so a docked panel or session view that closes on an
  // Escape after the composer (composer - 1) is never asked about the press
  // that discards a dictation.
  //
  // It yields, so no layer under it acts, while an IME composition is open or
  // one of the composer's hand-rolled pickers is (they close on Escape WITHOUT
  // preventing default, so `defaultPrevented` cannot see them).
  //
  // The `anotherEscapeOwnerIsOpen()` probe is the precedence rule: Escape
  // belongs to the TOPMOST dismissible surface, and the composer is not it
  // while another surface owns Escape. Shared with the stop-key gate
  // (escapeOwners.ts) so the two cannot drift: it covers role="dialog"
  // surfaces (Modal, CommandPalette, SnipOverlay — minus the read-only
  // live-desktop opt-out) AND the non-dialog document-level owners (the
  // embedded file preview, the message-search bar). Then the press is not
  // ours: the layer passes it on to the layers under it.
  //
  // stopPropagation() once the key is OURS: document bubbles on to `window`,
  // and those window handlers do not check defaultPrevented, so a snip started
  // during recording would otherwise be cancelled by the same keypress that
  // stopped the recording.
  //
  // A drain is discarded through `onVoiceCancel` alone; a live recording may
  // also fall back to `onVoiceToggle`, which stops-and-discards it.
  const cancelDictation = onVoiceCancel || (voiceRecording ? onVoiceToggle : undefined)
  useEscapeLayerAfterHandlers((voiceRecording || voiceDrainCancellable) && !!cancelDictation, e => {
    if (e.isComposing || e.keyCode === 229 || anyPickerOpenRef.current) return 'yield'
    if (anotherEscapeOwnerIsOpen()) return 'pass'
    return 'act'
  }, e => {
    e.stopPropagation()
    cancelDictation?.()
  })

  return { publishLexicalSelection, recordCaret, holdCaret, showDictation, cancelVoiceDrain, compositionRootRef: setCompositionRoot }
}

/** Hold-to-talk: on a touch device the mic switches the composer between the
 *  keyboard and a press-and-hold target, and every label on those controls
 *  says what the next press actually does. */
export function useHoldToTalk({ onVoiceStart, onVoiceStop, onVoiceCancel, voiceCaptureActive, voiceRecording, voiceTranscribeActive, voiceTranscribing, voiceDownload, voiceSubmitOnRelease = false, voiceEditedDuringCapture = false, voiceSlideToSend = false, voiceSendSteers = false, voicePttBinding = null, voiceBusyElsewhere, voiceBusyElsewhereSession, composerHasDraft, disabled, typingLocked = false, optimizing, placeholder, holdCaret }: {
  onVoiceStart: VoiceInput['onVoiceStart']
  onVoiceStop: VoiceInput['onVoiceStop']
  onVoiceCancel: VoiceInput['onVoiceCancel']
  voiceCaptureActive: VoiceInput['voiceCaptureActive']
  voiceRecording: boolean
  voiceTranscribeActive: VoiceInput['voiceTranscribeActive']
  voiceTranscribing: boolean
  voiceDownload: VoiceInput['voiceDownload']
  /** `stt.submit_on_release`: a deliberate finish sends, so the labels say so
   *  and the hold bar offers its sideways keep-as-draft zone. */
  voiceSubmitOnRelease?: boolean
  /** The user edited during this capture, so a mic click keeps a draft. */
  voiceEditedDuringCapture?: boolean
  /** `stt.slide_to_send`: the hold bar offers its up-right send zone. Opt-in,
   *  because with it off sliding up any way cancels, as it always has. */
  voiceSlideToSend?: boolean
  /** A send from this composer right now would steer the running turn (the
   *  default Send's busy decision), so the hold bar's send zone says "steer".
   *  False under Auto (decision model): Jev may queue it instead, so it says "send". */
  voiceSendSteers?: boolean
  /** The push-to-talk key the mic names, or null where pressing it would not
   *  record into this composer (see `pttBinding` in `useComposerVoice`). */
  voicePttBinding?: PttBinding | null
  voiceBusyElsewhere: boolean
  voiceBusyElsewhereSession: VoiceInput['voiceBusyElsewhereSession']
  /** The composer holds text or files a send would carry (session refs excluded). */
  composerHasDraft: boolean
  disabled: boolean
  /** The composer reads but takes no input (a running turn, a memory-mode
   *  move). A transcript could not land, so the pointer hold does not arm. */
  typingLocked?: boolean
  optimizing: boolean
  placeholder: string
  /** `useDictationControls`' `holdCaret`, driven by the pointer hold. */
  holdCaret?: (holding: boolean) => void
}) {
  /**
   * Hold-to-talk mode: the textarea is swapped for a press-and-hold target and
   * the mic button becomes the switch between the two.
   *
   * TOUCH ONLY, and that means the POINTER CLASS — not the width. Desktop already
   * has keyboard push-to-talk (`usePushToTalk`), so a pointer-hold mode there
   * would be a second way to do one thing, and this gesture exists precisely
   * because a thumb has no Esc key to discard with. A narrowed desktop window is
   * still a mouse: including `isMobile` here handed it the mode switch and took
   * away click-to-record, which is the opposite of an addition. `directFilePicker`
   * in the composer pairs the two predicates because a native file dialog genuinely is a
   * width call; this one is not, so it gates on the pointer alone.
   *
   * Resolved inline rather than through a second coarse-pointer subscription: the
   * pointer class does not change under a mounted composer.
   */
  const voiceModeAvailable = !!onVoiceStart && !!onVoiceStop && !!onVoiceCancel && isTouchDevice()
  const [voiceModePref, setVoiceModePref] = useState(() => safeGetItem(VOICE_MODE_LS_KEY) === '1')
  /**
   * A draft SUSPENDS hold mode instead of exiting it, so the preference survives.
   *
   * This is the state every finished dictation lands in: the transcript arrives
   * in `value`, and reading, fixing and sending it are all things a hold target
   * cannot do. Suspending hands the textarea back for exactly as long as there is
   * something in it, then returns the hold bar without the user re-choosing it.
   *
   * When a capture the touch gesture OWNS is in flight, the draft check is
   * overridden — the mechanics and the reason live with `voiceHoldMode` below.
   */
  /** "Is capture in flight at all" — see the `voiceCaptureActive` prop doc. Falls
   *  back to the gated flag so the prop stays optional for other callers. */
  const captureInFlight = voiceCaptureActive ?? voiceRecording
  /** "Is a transcription in flight at all" — see the `voiceTranscribeActive` prop
   *  doc. Falls back to the gated flag so the prop stays optional. */
  const transcribeInFlight = voiceTranscribeActive ?? voiceTranscribing
  /** Whether the composer may say "Transcribing". False while the speech model is
   *  still fetching or loading: the status strip directly above already names that
   *  stage, and a placeholder asserting transcription under a line that reads
   *  "Downloading the speech model: 40%" tells the user two different things about
   *  the same wait. The strip is the single source of truth for it, so the
   *  placeholder falls through to its default instead. */
  const transcribingIsHonest = transcribeInFlight && !voiceDownload
  /** Another composer holds the microphone. Blocks STARTING here exactly like a
   *  foreign transcription does, but it is not transcription — nothing of this
   *  composer's is in flight — so it gets its own label and icon, never the
   *  "Transcribing" spinner (UX review on #9787). */
  const micHeldElsewhere = voiceBusyElsewhere && !transcribeInFlight
  const micBlocked = transcribeInFlight || voiceBusyElsewhere
  // Name the chat that holds the mic when the slot list knows it. In a lone DM
  // thread nothing else on screen shows which chat is capturing, so without a
  // name the user cannot go and end it.
  // An untitled chat (its stored title can be the raw slot key) is named
  // "Untitled session", so the label and the jump action never show the key.
  const micOwnerTitle = useAppSelector(s => {
    const owner = voiceBusyElsewhereSession ? slotRowByKey(s.dashboard.slots, voiceBusyElsewhereSession) : undefined
    return owner ? sessionDisplayTitle(owner) : null
  })
  const micHeldElsewhereLabel = micOwnerTitle
    ? i18nT('components.chatInput.mic_in_use_in', { chat: micOwnerTitle })
    : i18nT('components.chatInput.mic_in_use_elsewhere')
  /** State, not a ref: the hold target mounts only once hold mode is on, and the
   *  gesture hook can only bind its listeners when that arrival is observable.
   *  Declared above `touchPtt` because the hook binds to it. */
  const [holdTarget, setHoldTarget] = useState<HTMLButtonElement | null>(null)
  /** The up-right send zone: opted into, and only where letting go keeps a
   *  draft. With `stt.submit_on_release` on, letting go already sends. */
  const sendZone = voiceSlideToSend && !voiceSubmitOnRelease
  const touchVoice = useMemo(
    () => ({
      recording: captureInFlight,
      start: onVoiceStart ?? noopVoiceControl,
      stop: onVoiceStop ?? noopVoiceControl,
      cancel: onVoiceCancel ?? noopVoiceControl,
    }),
    [captureInFlight, onVoiceStart, onVoiceStop, onVoiceCancel],
  )
  /*
   * `disabled` deliberately omits `!voiceHoldMode`, and that omission is what
   * lets `voiceHoldMode` read the hook's ownership below without a cycle. The
   * term is implied rather than lost: the hook binds only to `holdTarget`, the
   * only writer of `holdTarget` is the hold bar's ref, and the bar renders under
   * `voiceHoldMode &&` — so outside hold mode the hook has no element, no
   * listeners, and nothing left to disable. Leaving hold mode unmounts the bar,
   * which clears the target and runs the hook's own abandon path.
   */
  const touchPtt = useTouchPushToTalk(touchVoice, {
    target: holdTarget,
    disabled: disabled || micBlocked || optimizing,
    draftZone: voiceSubmitOnRelease,
    sendZone,
  })
  /**
   * Press-and-hold on the message box itself, for mouse and trackpad
   * (`usePointerHoldToTalk`; opt-in through `PttConfig.pointerHold`). Bound to
   * the text COLUMN rather than the textarea, so the one binding covers the plain
   * textarea and the rich editor alike; the hook itself only arms on a press that
   * lands in the editor. State, not a ref, for the same reason as `holdTarget`.
   * Same stop/cancel controls as `touchVoice`, so a release runs the same finish
   * path the key and the hold bar do (submit-on-release included). The start is
   * SILENT, as the keyboard binding's is: a slow click that only meant to place
   * the cursor must not open the voice setup dialog when STT is off or not yet
   * loaded, and the setting that turns this gesture off is hidden while STT is off.
   * Locked out while the composer only reads: the transcript would have nowhere
   * to land.
   */
  const pointerVoice = useMemo(
    () => ({
      ...touchVoice,
      start: onVoiceStart ? () => onVoiceStart({ silent: true }) : noopVoiceControl,
    }),
    [touchVoice, onVoiceStart],
  )
  const [pointerHoldTarget, setPointerHoldTarget] = useState<HTMLElement | null>(null)
  const pointerPtt = usePointerHoldToTalk(pointerVoice, {
    target: pointerHoldTarget,
    disabled: disabled || typingLocked || micBlocked || optimizing,
    onCaretHeld: holdCaret,
  })
  /*
   * A draft suspends hold mode, EXCEPT while the touch gesture's own capture is
   * still running — otherwise a transcript landing in the composer would unmount
   * the bar from under the finger that is still holding it.
   *
   * `touchPtt.owns` is what distinguishes the gesture's capture from any other,
   * and it has to be asked: `captureInFlight` alone also matches capture opened
   * elsewhere — the mic-as-record-button, or the keyboard push-to-talk binding
   * on a coarse-pointer device that also has a hardware keyboard. The previous
   * proxy, `holdTarget !== null`, could not tell those apart either: the bar is
   * mounted for EVERY capture that happens while hold mode is on, so a keyboard
   * dictation whose streaming partial landed in the composer kept hold mode
   * alive and rendered a disabled `settling` bar beside a disabled mode switch —
   * two dead touch controls describing a capture neither of them owned (#5753).
   * Ownership comes from the hook's own state machine instead, recorded at the
   * pointerdown that opens capture and relinquished when the gesture resolves.
   *
   * Relinquished AT THE RELEASE, deliberately: a draft the gesture itself
   * streamed in drops hold mode the moment the finger lifts, and the mic — a
   * record toggle again once hold mode drops — is the live stop control for
   * whatever drain remains. The old proxy instead held the surface as a
   * disabled `settling` bar until capture fully ended: a window where nothing
   * on screen was pressable. (What is VISIBLE through that drain depends on the
   * dictation panel: its own gate reads `voiceRecording`, so when enabled — the
   * default — it stays up and the textarea returns when capture ends; the
   * panel's `gestureDriven` carries the settling term for the same window, see
   * the render site.)
   */
  const voiceHoldMode = voiceModeAvailable && voiceModePref
    && (!composerHasDraft || (captureInFlight && touchPtt.owns))
  /**
   * True when the mic press changes MODE rather than starting a recording.
   *
   * ONE predicate for the label, the icon, the action and the disabled state. It
   * is written as a single value because deriving them separately is how a control
   * comes to say one thing and do another: with `!composerHasDraft` alone, a
   * streaming partial landing mid-capture made the label read "Switch to keyboard"
   * (which keys off `voiceHoldMode`, still true because capture overrides the
   * draft) while the click ran `onVoiceToggle` and stopped the recording.
   *
   * `voiceHoldMode ||` is the fix and it is not redundant: hold mode being ON is
   * itself proof there is a mode to switch out of, draft or no draft. The
   * `!composerHasDraft` half covers the other direction — an empty composer with
   * the preference off, where the switch is how voice gets turned on.
   */
  const micIsModeSwitch = voiceModeAvailable && (voiceHoldMode || !composerHasDraft)
  /**
   * Capture is winding DOWN: the gesture is over but the transport has not let go.
   *
   * Streaming `stop()` keeps `recording` true until its socket is cleaned up, and
   * `transcribeInFlight` is still false through that drain — so the bar fell back to
   * "Hold to talk" while enabled, and the next press hit the hook's
   * existing-recording branch and STOPPED the phantom session instead of opening a
   * new one. The user's next utterance was simply not captured.
   *
   * Derived from `touchPtt.bar` and used only for the label and the button's
   * `disabled` — deliberately NOT fed back into the hook's own `disabled`, which
   * would be circular. It does not need to be: a disabled <button> dispatches no
   * pointer events, so the gesture cannot start from a bar that is switched off.
   */
  const voiceSettling = voiceHoldMode && touchPtt.bar === 'settling'
  /**
   * The textarea is PARKED: still mounted, but clipped out of layout by the
   * `sr-only` box the hold bar puts it in.
   *
   * Anything that measures the textarea has to ask this first — see `applyHeight`
   * for what a 1px-wide measurement did to the composer's height. It also has to
   * be a dep of those effects, so the height is recomputed on the way BACK: the
   * value that was streamed in while parked is exactly the value whose height was
   * never measurable.
   */
  const textareaParked = voiceHoldMode
  const toggleVoiceMode = useCallback(() => {
    setVoiceModePref(prev => {
      const next = !prev
      safeSetItem(VOICE_MODE_LS_KEY, next ? '1' : '0')
      return next
    })
  }, [])
  /**
   * One label for the mic button, which is two different controls depending on
   * the device: a mode SWITCH on touch, the record toggle everywhere else.
   *
   * The draft case is spelled out rather than left as a bare greyed button —
   * "why can I not press this" is otherwise unanswerable, and the answer (there
   * is unsent text in the composer) is something the user can act on.
   */
  // Branches on `micIsModeSwitch` FIRST, so the label can only ever describe the
  // job the click actually performs. Reading `voiceHoldMode` first was what let the
  // two diverge — and a transcription elsewhere must not relabel a control whose
  // only job here is handing the keyboard back.
  // Named at render, so a language switch renames it like every other label.
  const pttKey = voicePttBinding
    ? { name: bindingLabel(voicePttBinding), ariaKeyshortcuts: bindingAriaKeyshortcuts(voicePttBinding) }
    : null
  const micLabel = micIsModeSwitch
    ? voiceHoldMode
      ? i18nT('components.chatInput.switch_to_keyboard')
      : i18nT('components.chatInput.switch_to_voice')
    : transcribeInFlight
      ? i18nT('components.chatInput.transcribing')
      : micHeldElsewhere
        ? micHeldElsewhereLabel
      // Not a switch: it records. Same two labels the desktop mic has always had.
      : voiceRecording
        // With submit-on-release the click sends, so the label says so and
        // names the Shift-click way out. On touch the label is read by a screen
        // reader only; Shift does not exist there, and the hold bar's draft
        // zone is the touch equivalent. Once the user edited the capture, the
        // click keeps a draft, so the label no longer promises a send.
        ? voiceSubmitOnRelease && !voiceEditedDuringCapture
          ? i18nT('components.chatInput.stop_and_send')
          : i18nT('components.chatInput.stop_recording')
        // Idle, it names the push-to-talk key too: the key does the same job,
        // and nothing else in the composer says so.
        : pttKey
          ? i18nT('components.chatInput.voice_input_with_key', { name: pttKey.name })
          : i18nT('components.chatInput.voice_input')
  // The key starts and stops the same recording, so it is announced whenever
  // the mic records. As a mode switch the mic records nothing, so it is not.
  const micKeyShortcuts = !micIsModeSwitch && pttKey ? pttKey.ariaKeyshortcuts : undefined
  /**
   * What the hold bar says, which must describe what the NEXT press or release
   * ACTUALLY does. Two of these were wrong for the same reason — the WeChat
   * gesture this copies sends on release, and the labels borrowed its promises
   * without borrowing its behaviour:
   *
   * - By default releasing does NOT send. `stopVoice` sets `sttEndpointDisarmedRef`
   *   on purpose, so a manual stop cannot become an unrequested send; the
   *   transcript arrives as a composer draft. A user trusting "Release to send"
   *   would release, pocket the phone, and never notice the message was still
   *   sitting there — a silent failure on a chat surface's core action. It says
   *   `Release to transcribe`, which is what release does. Only with
   *   `stt.submit_on_release` on does release send, and only then does the bar
   *   say `Release to send`; sliding sideways then reads `Release to keep as draft`.
   *   With it off and `stt.slide_to_send` on, sliding up and right reads
   *   `Release to send`. When the send
   *   would steer a running turn, the cue strip above already says
   *   `Release to steer`, so the bar instead says what a steer does: `The agent
   *   reads this before its next step`.
   * - While transcribing, the bar is disabled and used to still read "Hold to
   *   talk", so the dead control explained nothing.
   */
  const holdBarLabel = transcribeInFlight
    ? i18nT('components.chatInput.transcribing')
    : touchPtt.bar === 'settling'
      // NOT "Transcribing": the drain has not handed anything to the transcriber
      // yet. Saying so would claim work that has not started — the same overclaim
      // this bar has already been corrected for twice.
      ? i18nT('components.chatInput.finishing')
      : touchPtt.bar === 'armed-cancel'
        ? i18nT('components.chatInput.release_to_cancel')
        : touchPtt.bar === 'armed-draft'
          ? i18nT('components.chatInput.release_to_keep_draft')
          : touchPtt.bar === 'armed-send'
            ? voiceSendSteers
              ? i18nT('components.chatInput.steer_reads_it_before_next_step')
              : i18nT('components.chatInput.release_to_send')
          : touchPtt.bar === 'holding'
            ? voiceSubmitOnRelease
              ? i18nT('components.chatInput.release_to_send')
              : i18nT('components.chatInput.release_to_transcribe')
            : touchPtt.bar === 'tap-too-short'
              ? i18nT('components.chatInput.keep_holding_to_record')
              : i18nT('components.chatInput.hold_to_talk')
  /**
   * Discovery hint for the mic switch, shown only where the switch exists and
   * only while it is reachable.
   *
   * Deliberately ranked BELOW `continuePlaceholder` and below a caller-supplied
   * `placeholder`: the resume hint is about a broken turn and outranks a feature
   * tour, and a caller that named its own placeholder means it.
   *
   * It names where the mic LEADS, not an action to perform. Two earlier wordings
   * were both wrong for the same reason — a two-step affordance does not fit in one
   * line, and compressing it produced a promise the tap does not keep:
   *
   * - "hold to talk" named a gesture with no target in keyboard mode (the textarea
   *   cannot be one, since a long press there opens the iOS selection loupe).
   * - "tap the mic to talk" was worse: the tap runs `toggleVoiceMode` and starts no
   *   capture, so anyone who tapped and spoke was not recorded at all.
   *
   * So it promises only what the tap delivers — voice becomes available — and the
   * hold bar that appears teaches the gesture where the gesture actually exists.
   */
  const voiceModePlaceholder = voiceModeAvailable && !voiceHoldMode && !composerHasDraft && !placeholder
    ? i18nT('components.chatInput.send_a_message_or_tap_the_mic_for_voice')
    : ''

  return {
    transcribeInFlight, transcribingIsHonest, micHeldElsewhere, micBlocked, micOwnerTitle, micHeldElsewhereLabel,
    setHoldTarget, touchPtt, voiceHoldMode, micIsModeSwitch, voiceSettling, textareaParked, toggleVoiceMode, micLabel, micKeyShortcuts, holdBarLabel,
    voiceModePlaceholder, sendZone, setPointerHoldTarget, pointerPtt,
  }
}
