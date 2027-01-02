import { ArrowUp, ArrowUpLeft, ArrowUpRight, Keyboard, Loader2, Mic, MicOff, PenLine, X } from 'lucide-react'
import { offlineProps } from '../../utils/offline'
import { usePaneOnline } from '../../lib/offlineReading'
import { AnimatePresence } from 'framer-motion'
import VoiceStatusBar from '../VoiceStatusBar'
import VoiceDictationPanel from '../VoiceDictationPanel'
import { Btn } from '../ui'
import type { useTouchPushToTalk } from '../../hooks/useTouchPushToTalk'
import type { ComposerVoiceInputProps } from '../../chat-core/composer/Composer'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { isRelayedPane } from '../../lib/basePath'

/** A relayed pane is an opaque frame that cannot capture audio, so it shows no mic. */
const MIC_REFUSED = isRelayedPane()

/* The composer's voice controls: the capture status (hold-to-talk cancel
   cue, dictation panel or status bar), the hold target, and the mic. State
   comes from `chat-input/voice.ts`; these render it. */

type TouchPtt = ReturnType<typeof useTouchPushToTalk>
type VoiceInput = Partial<ComposerVoiceInputProps>
/** Stable no-op so an unwired embedder does not remount the picker each render. */
const noopSelectDevice = () => {}

/** Above the editor: the hold gesture's cancel cue while a press is live, then
 *  the dictation panel while recording, else the thin status bar. */
export function VoiceCaptureStatus({ voiceHoldMode, touchPtt, draftZone = false, editedDuringCapture = false, sendZone = false, sendSteers = false, showDictation, value, voiceDeviceLabel, voiceDeviceId, onSelectVoiceDevice, voiceDeviceSwitchIsLive, voiceIsStreaming, voiceDownload, voiceRecording, voiceLevel, voiceError, voiceKeptRecording, onClearVoiceError, voiceDrainCancellable, cancelVoiceDrain, voiceTranscriptStarted = false, onVoiceToggle, micHeldElsewhere, micHeldElsewhereLabel, micHeldElsewhereAction, voiceHeldLanded, voiceMuted = false, onVoiceToggleMute }: {
  voiceHoldMode: boolean
  touchPtt: TouchPtt
  /** The hold gesture offers its sideways keep-as-draft zone (`stt.submit_on_release`). */
  draftZone?: boolean
  /** The user edited during this capture, so finishing it keeps a draft. */
  editedDuringCapture?: boolean
  /** The hold gesture offers its up-right send zone (`stt.slide_to_send`). */
  sendZone?: boolean
  /** The send zone's send would steer the running turn, so it says "steer". */
  sendSteers?: boolean
  showDictation: NonNullable<VoiceInput['voiceSampleRef']> | null
  value: string
  voiceDeviceLabel: string
  voiceDeviceId: string
  onSelectVoiceDevice: VoiceInput['onSelectVoiceDevice']
  voiceDeviceSwitchIsLive: boolean
  voiceIsStreaming: boolean
  voiceDownload: VoiceInput['voiceDownload']
  voiceRecording: boolean
  voiceLevel: number
  voiceError: VoiceInput['voiceError']
  voiceKeptRecording: VoiceInput['voiceKeptRecording']
  onClearVoiceError: VoiceInput['onClearVoiceError']
  voiceDrainCancellable: boolean
  cancelVoiceDrain?: () => void
  /** This composer's dictation has produced words, so its drain is transcribing. */
  voiceTranscriptStarted?: boolean
  onVoiceToggle: VoiceInput['onVoiceToggle']
  micHeldElsewhere: boolean
  micHeldElsewhereLabel: string
  micHeldElsewhereAction?: { label: string; onClick: () => void }
  voiceHeldLanded: boolean
  voiceMuted?: boolean
  onVoiceToggleMute?: () => void
}) {
  return (
    <>
      {/* Cancel cue for the hold gesture. Rendered above the dictation panel so
          the drop zone is genuinely UP from the thumb, and only while a press is
          live — a permanent hint would be noise in a composer used mostly for
          typing. `aria-live` announces the arm/disarm flip, which is the only
          feedback a screen-reader user gets for a gesture with no focus change. */}
      {voiceHoldMode && touchPtt.phase === 'holding' && sendZone && (
        /* With the send zone on, up splits in two: up-left cancels,
           up-right sends. Two halves, each lit while the finger is in its
           zone, so the cue is a map of where to go and not just a sentence.
           One live region for both, so the arm/disarm flip is announced once.
           Only once the press is a hold: before that a release is a tap,
           which discards, so "Up-right to send" would be a false promise. */
        <div data-testid="hold-cancel-cue" aria-live="polite" className="flex text-[11.5px] font-medium">
          <div
            data-testid="hold-cue-cancel"
            className={`flex flex-1 items-center justify-center gap-1.5 py-1.5 transition-colors ${
              touchPtt.armedCancel ? 'bg-danger text-danger-fg' : 'text-muted border-b border-dashed border-border-strong'
            }`}
          >
            {touchPtt.armedCancel
              ? <><X size={12} className="shrink-0" />{i18nT('components.chatInput.release_to_cancel')}</>
              : <><ArrowUpLeft size={12} className="shrink-0" />{i18nT('components.chatInput.up_left_to_cancel')}</>}
          </div>
          <div
            data-testid="hold-cue-send"
            className={`flex flex-1 items-center justify-center gap-1.5 py-1.5 transition-colors ${
              touchPtt.armedSend ? 'bg-accent text-accent-fg' : 'text-muted border-b border-l border-dashed border-border-strong'
            }`}
          >
            {touchPtt.armedSend
              ? i18nT(sendSteers ? 'components.chatInput.release_to_steer' : 'components.chatInput.release_to_send')
              : i18nT(sendSteers ? 'components.chatInput.up_right_to_steer' : 'components.chatInput.up_right_to_send')}
            <ArrowUpRight size={12} className="shrink-0" />
          </div>
        </div>
      )}
      {voiceHoldMode && touchPtt.phase !== 'idle' && !sendZone && (
        <div
          data-testid="hold-cancel-cue"
          aria-live="polite"
          className={`flex items-center justify-center gap-1.5 py-1.5 text-[11.5px] font-medium transition-colors ${
            touchPtt.armedCancel
              ? 'bg-danger text-danger-fg'
              : touchPtt.armedDraft
                ? 'bg-accent-subtle text-accent'
                : 'text-muted border-b border-dashed border-border-strong'
          }`}
        >
          {touchPtt.armedCancel ? (
            <><X size={12} className="shrink-0" />{i18nT('components.chatInput.release_to_cancel')}</>
          ) : touchPtt.armedDraft ? (
            /* Keep-draft is not a discard, so it never borrows the danger
               colour or the X: the words stay, unsent. */
            <><PenLine size={12} className="shrink-0" />{i18nT('components.chatInput.release_to_keep_draft')}</>
          ) : draftZone ? (
            /* Both ways out, named once the press is live: release now sends,
               so the person needs to know how not to. */
            <><ArrowUp size={12} className="shrink-0" />{i18nT('components.chatInput.slide_up_to_cancel_sideways_to_keep_draft')}</>
          ) : (
            <><ArrowUp size={12} className="shrink-0" />{i18nT('components.chatInput.slide_up_to_cancel')}</>
          )}
        </div>
      )}


      <AnimatePresence initial={false} mode="wait">
      {showDictation ? (
        /* `gestureDriven` carries the settling term because ownership ends at
           the release while this panel outlives it: `showDictation` is gated
           on `voiceRecording`, which stays true through the streaming drain.
           `bar === 'settling'` can only name the gesture's OWN drain (the
           hook records `draining` solely on its own commit path), so the
           keyboard hint stays suppressed for exactly the drain the finger
           just committed — and stays SHOWN for a keyboard-binding capture,
           where Esc/Enter genuinely work. */
        <VoiceDictationPanel key="dictation" sampleRef={showDictation} transcript={voiceHoldMode ? value : undefined} deviceLabel={voiceDeviceLabel} deviceId={voiceDeviceId} onSelectDevice={onSelectVoiceDevice || noopSelectDevice} deviceSwitchIsLive={voiceDeviceSwitchIsLive} streaming={voiceIsStreaming} gestureDriven={voiceHoldMode || touchPtt.bar === 'settling'} submitOnRelease={draftZone} edited={editedDuringCapture} download={voiceDownload} muted={voiceMuted} onToggleMute={onVoiceToggleMute} />
      ) : (
        <VoiceStatusBar
          key="status"
          recording={voiceRecording} level={voiceLevel} muted={voiceMuted} onToggleMute={onVoiceToggleMute} deviceLabel={voiceDeviceLabel} deviceId={voiceDeviceId} error={voiceError} keptRecording={voiceKeptRecording} onDismissError={onClearVoiceError} onSelectDevice={onSelectVoiceDevice || noopSelectDevice} deviceSwitchIsLive={voiceDeviceSwitchIsLive} download={voiceDownload}
          /* The released utterance's own window. Gated on the transport of the
             request IN FLIGHT, which is what `voiceDrainCancellable` reads: a
             streaming drain is held against an open socket and the discard
             closes it, while a batch transcription is already in the
             transcriber's hands over HTTP and the strip offers it no exit
             rather than an exit that leaves the work running.

             The flag is ownership-gated at its source, so a composer offers
             the discard for its OWN drain and never for a session another chat holds. */
          draining={voiceDrainCancellable}
          onCancelDrain={cancelVoiceDrain}
          transcribing={voiceTranscriptStarted}
          /* Visible reasons, not tooltips: why the mic is blocked, or that a
             held dictation just arrived. Only while the mic is offered at all.
             Shown in hold mode too: one message, one shape, and the name
             button (the way to the capturing chat) stays reachable there —
             the disabled hold bar keeps its plain label. */
          notice={onVoiceToggle && micHeldElsewhere
            ? { text: micHeldElsewhereLabel, tone: 'muted', action: micHeldElsewhereAction }
            : voiceHeldLanded
              ? { text: i18nT('components.chatInput.dictation_added'), tone: 'ok' }
              : null}
        />
      )}
      </AnimatePresence>
    </>
  )
}

/**
 * The hold target. A real <button>, not the textarea: a long press on a
 * text field opens iOS's selection loupe and swallows the pointermoves the
 * cancel gesture is measured from, so "hold the input box" cannot be built
 * on the input box. `touch-action:none` stops the page claiming the drag as
 * a scroll, and the two -webkit rules stop the long-press callout.
 * `flex-1` mirrors the textarea so a manually-resized composer does not
 * fight the persisted height.
 */
export function HoldToTalkBar({ manualHeight, setHoldTarget, touchPtt, disabled, micBlocked, optimizing, voiceSettling, holdBarLabel }: {
  manualHeight: number | null
  setHoldTarget: (el: HTMLButtonElement | null) => void
  touchPtt: TouchPtt
  disabled: boolean
  micBlocked: boolean
  optimizing: boolean
  voiceSettling: boolean
  holdBarLabel: string
}) {
  const paneOnline = usePaneOnline()
  return (
    <div className={`flex px-2.5 pt-2 pb-0.5 ${manualHeight !== null ? 'flex-1 min-h-0' : ''}`}>
      <Btn
        type="button"
        ref={setHoldTarget}
        data-testid="hold-to-talk"
        style={{ touchAction: 'none', WebkitUserSelect: 'none', WebkitTouchCallout: 'none' }}
        // `flex-1` inside a flex row, NOT `flex` on its own: a <button> sizes
        // to fit-content even as a block-level flex container (UA form-control
        // sizing), so a bare display swap leaves a small pill where the whole
        // point is a target a thumb can hit without aiming.
        // `primary` while holding, not just accent classes: Btn's default
        // variant carries `hover:bg-bg-hover`, and a finger (or a mouse) on
        // the bar IS a hover, so the accent fill was overridden the moment
        // it mattered and a live capture read as a switched-off button
        // (UX review, light theme). The primary variant's hover stays accent.
        primary={touchPtt.bar === 'holding'}
        className={`flex-1 min-h-[44px] justify-center rounded-xl font-semibold select-none ${
          touchPtt.bar === 'armed-cancel'
            ? 'border-dashed border-danger bg-danger-subtle text-danger-text'
            : touchPtt.bar === 'armed-draft' || touchPtt.bar === 'armed-send'
              ? 'border-dashed border-accent bg-accent-subtle text-accent'
              : touchPtt.bar === 'holding'
                ? ''
                : 'border-border-strong bg-card text-text-strong'
        }`}
        disabled={disabled || micBlocked || optimizing || voiceSettling}
        aria-label={holdBarLabel}
        {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.use_voice')))}
      >
        <Mic size={15} className="shrink-0" />
        {holdBarLabel}
      </Btn>
    </div>
  )
}

/** The mic: a record toggle, or on touch the switch between the keyboard and
 *  hold-to-talk (see `micIsModeSwitch` in `chat-input/voice.ts`). */
export function MicButton({ voiceHoldMode, voiceRecording, micIsModeSwitch, transcribeInFlight, micHeldElsewhere, micBlocked, toggleVoiceMode, onVoiceToggle, onVoicePrewarm, disabled, optimizing, micLabel, micKeyShortcuts }: {
  voiceHoldMode: boolean
  voiceRecording: boolean
  micIsModeSwitch: boolean
  transcribeInFlight: boolean
  micHeldElsewhere: boolean
  micBlocked: boolean
  toggleVoiceMode: () => void
  onVoiceToggle: NonNullable<VoiceInput['onVoiceToggle']>
  onVoicePrewarm: VoiceInput['onVoicePrewarm']
  disabled: boolean
  optimizing: boolean
  micLabel: string
  /** The push-to-talk key as an `aria-keyshortcuts` value; absent when no key applies. */
  micKeyShortcuts?: string
}) {
  const paneOnline = usePaneOnline()
  if (MIC_REFUSED) return null
  return (
    <button
      type="button"
      // In hold mode the switch carries a visible label: its `title` is
      // hover-only and hold mode is a touch surface, so a bare icon read
      // as "no idea what it toggles".
      className={`${voiceHoldMode ? 'px-2.5 gap-1.5 text-[12px] font-medium' : 'w-8'} h-8 rounded-lg flex items-center justify-center cursor-pointer transition-all border-none ${
        // The recording tint belongs to the RECORD button. As a mode
        // switch (hold mode) this button hands the keyboard back; a red
        // pulse on it read as an alarm on an unexplained control.
        voiceRecording && !micIsModeSwitch ? 'bg-danger-subtle text-danger-text animate-pulse' : (!micIsModeSwitch && transcribeInFlight) ? 'bg-accent-subtle text-accent' : voiceHoldMode ? 'bg-accent-subtle text-accent' : 'text-muted hover:text-text hover:bg-bg-hover bg-transparent'
      } disabled:opacity-30`}
      // The mic does whichever voice thing is AVAILABLE right now, which is
      // what keeps it from becoming a dead control. On an empty composer
      // that is the mode switch. With a draft, hold mode is suspended
      // anyway (a hold bar cannot show text you need to read and edit),
      // so the mic reverts to the job it had before this feature: tap to
      // dictate, transcript spliced in at the caret.
      //
      // Without that second branch the switch was disabled on every draft,
      // on every coarse-pointer device — including for someone who never
      // opened hold mode — and since the mic is the only voice entry point
      // on touch, dictating onto existing text became impossible. Speak,
      // glance, speak again is how a long message actually gets composed
      // on a phone, so losing it is not a cost of the new mode; it would
      // have been an unconditional regression in the old one.
      onClick={micIsModeSwitch ? toggleVoiceMode : onVoiceToggle}
      // Prewarm only when the press will actually record. On the switch it
      // would acquire the mic for a press that changes layout, and in hold
      // mode the gesture's own pointerdown opens capture earlier anyway.
      onPointerDown={micIsModeSwitch ? undefined : onVoicePrewarm}
      /* A foreign transcription blocks STARTING a capture, so it gates the
         mic only while the mic is the record button. As a MODE SWITCH the
         click starts nothing — it hands the keyboard back — and disabling
         it there strands the user in voice mode, unable to type or send
         until unrelated work in another session finishes. */
      /* Enabled mid-capture too. A press the hold bar owns is discarded
         when its target unmounts (`useTouchPushToTalk.abandon`), so the
         switch cancels the capture and hands the keyboard back — the
         greyed control beside an identical enabled one in a sibling pane
         read as "no idea why it's off" (UX review on #9787). A box that locks
         mid-capture keeps it too: it is the only way to end the recording. */
      disabled={(disabled && !voiceRecording) || optimizing || (micIsModeSwitch ? false : micBlocked)}
      aria-label={micLabel}
      aria-keyshortcuts={micKeyShortcuts}
      title={micLabel}
      /* Offline, only STARTING a capture is refused: the mode switch hands the
         keyboard back and a running capture still stops, neither needing the
         gateway. The capture start itself is refused in the voice engine. */
      {...(paneOnline || micIsModeSwitch || voiceRecording ? {} : offlineProps(false, i18nT('utils.offline.use_voice')))}
      {...uiLocation('composer.voice')}
    >
      {!micIsModeSwitch && transcribeInFlight ? <Loader2 size={18} className="animate-spin" /> : !micIsModeSwitch && micHeldElsewhere ? <MicOff size={18} /> : voiceHoldMode ? <><Keyboard size={18} /><span className="leading-none">{i18nT('components.chatInput.type_label')}</span></> : <Mic size={18} />}
    </button>
  )
}
