import { CheckCircle2, Download, Loader2, MicOff, MoreHorizontal, RotateCcw, X } from 'lucide-react'
import { useEffect, useId, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'

import ErrorNotice from './ErrorNotice'

import MicSourceMenu from './MicSourceMenu'
import RecordingElapsed from './RecordingElapsed'
import VoiceMuteButton from './VoiceMuteButton'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from './ui/dropdown-menu'

import { i18nT } from '../i18n/t'
import { formatElapsedClock } from '../lib/elapsedClock'
import { downloadLabel } from '../lib/sttProviders'
import type { SttModelProgress } from '../lib/sttProviders'
import type { KeptRecording } from '../hooks/useVoiceInput'
import { useReducedMotion } from '../hooks/useReducedMotion'

/** Seconds a silent drain must last before its notice appears. */
const DRAIN_NOTICE_DELAY_S = 0.8
interface Props {
  /** True while actively capturing audio. */
  recording: boolean
  /** Live input level in [0, 1] for the meter. */
  level: number
  /** The recording is muted: the mic is open, nothing is sent, the timer runs. */
  muted?: boolean
  /** Mute or unmute the recording. The control is shown only when this is set. */
  onToggleMute?: () => void
  /** Active capture device label (e.g. "MacBook Pro Microphone"). */
  deviceLabel?: string
  /** deviceId of the track actually capturing — see MicSourceMenu.activeDeviceId. */
  deviceId?: string
  /** Human-readable mic error, or null when none. */
  error?: string | null
  /** Dismiss the error. */
  onDismissError?: () => void
  /**
   * The audio of the transcription `error` reports, still held in the tab. The
   * notice then offers Retry (when the failure can clear on its own), Save
   * recording and Discard, and Discard takes the place of the plain dismiss.
   */
  keptRecording?: KeptRecording | null
  /** Change the capture device. Receives a deviceId, or '' for system default. */
  onSelectDevice: (deviceId: string) => void
  /** True when a switch applies immediately rather than to the next recording. */
  deviceSwitchIsLive?: boolean
  /** What the speech model this session waits on is doing: fetching, or loading. */
  download?: SttModelProgress | null
  /**
   * True while a released utterance sits in the STREAMING drain: capture is over,
   * the socket is held open, and `onCancelDrain` discards the whole session.
   *
   * Streaming only, and that restriction is the affordance's honesty. A batch
   * transcription's audio is already handed to the transcriber over HTTP, so a
   * discard there cannot stop the transcript from landing; a control offered for
   * it would change the strip and leave the work running. The caller passes this
   * true only where the discard really ends the session.
   */
  draining?: boolean
  /** Discard the drained utterance. Rendered as a pressable control, so the exit
   *  is reachable by a finger and not only by a key. */
  onCancelDrain?: () => void
  /**
   * A visible, non-error status line shown while idle — the reason the mic is
   * blocked ("Microphone in use elsewhere"), or that a held dictation just
   * landed. Visible text, not a tooltip: a lone pane has nothing else to explain
   * a greyed mic, and touch has no hover (UX review, #9787).
   */
  /** `action.label` is a substring of `text` rendered as a button (the chat
   *  that holds the mic); the rest of the text stays plain. */
  notice?: { text: string; tone: 'muted' | 'ok'; action?: { label: string; onClick: () => void } } | null
  /** The dictation has produced words (during capture or after Stop), so the
   *  drain is transcription under way and the strip stops saying it is getting
   *  ready. Set by the transcript itself, never by typing in the composer. */
  transcribing?: boolean
}

/**
 * Thin status strip at the top of the chat input. Shows a dismissible error
 * when the mic fails to start, otherwise a live recording indicator (pulsing
 * dot + input-level meter + active microphone name) while capturing. Once
 * capture ends it shows what the speech model is doing while the retained
 * audio waits on it. Renders nothing when idle, error-free and with no model
 * work outstanding.
 */
/** The notice text with `action.label` rendered as a button, when the label
 *  occurs in the text (it is interpolated into it, so word order per locale
 *  is preserved). Falls back to plain text when it does not. */
/** Quotation marks (and the no-break space French puts inside « ») that the
 *  locales wrap around an interpolated chat name. */
const QUOTE_GLUE = '\u201c\u201d\u201e\u00ab\u00bb\u300c\u300d\u2018\u2019\u201a\u2039\u203a\u00a0'

function renderNoticeText(notice: NonNullable<Props['notice']>) {
  const action = notice.action
  if (!action) return notice.text
  const at = notice.text.indexOf(action.label)
  if (at < 0) return notice.text
  // The quotation marks around the name travel INSIDE the button, so a wrap
  // cannot strand an opening quote at the end of the line above (French keeps
  // a no-break space inside « »; it rides along too).
  let start = at
  let end = at + action.label.length
  while (start > 0 && QUOTE_GLUE.includes(notice.text[start - 1])) start--
  while (end < notice.text.length && QUOTE_GLUE.includes(notice.text[end])) end++
  return (
    <>
      {notice.text.slice(0, start)}
      <button
        type="button"
        onClick={action.onClick}
        className="inline bg-transparent border-none p-0 m-0 text-inherit text-left underline underline-offset-2 hover:text-text cursor-pointer"
      >
        {/* Word joiners: no line break may fall between a quote and the name. */}
        {notice.text.slice(start, at) + (start < at ? '\u2060' : '') + action.label + (end > at + action.label.length ? '\u2060' : '') + notice.text.slice(at + action.label.length, end)}
      </button>
      {notice.text.slice(end)}
    </>
  )
}

/** How long the drain has waited, counting from its start. Without it a wait of a
 *  minute and a stuck one look the same; `role="timer"` keeps the per-second
 *  change out of the strip's status announcements. */
function DrainElapsed({ since }: { since: number }) {
  const [seconds, setSeconds] = useState(() => Math.floor((performance.now() - since) / 1000))
  useEffect(() => {
    const tick = () => setSeconds(Math.floor((performance.now() - since) / 1000))
    const id = window.setInterval(tick, 250)
    return () => window.clearInterval(id)
  }, [since])
  return (
    <span role="timer" data-testid="voice-drain-elapsed" className="shrink-0 tabular-nums">
      {formatElapsedClock(seconds)}
    </span>
  )
}

function DelayedDrainNotice({ active, children }: { active: boolean; children: (since: number) => ReactNode }) {
  const reduceMotion = useReducedMotion()
  // When the drain began, once its notice is ready to show; null until then.
  const [since, setSince] = useState<number | null>(() => (active && reduceMotion ? performance.now() : null))

  useEffect(() => {
    if (!active) {
      setSince(null)
      return
    }
    const start = performance.now()
    if (reduceMotion) {
      setSince((prev) => prev ?? start)
      return
    }
    const timer = setTimeout(() => setSince((prev) => prev ?? start), DRAIN_NOTICE_DELAY_S * 1000)
    return () => clearTimeout(timer)
  }, [active, reduceMotion])

  return (
    <AnimatePresence initial={false}>
      {active && since !== null && (
        <motion.div
          key="draining"
          initial={false}
          animate={{ height: 'auto', opacity: 1 }}
          exit={reduceMotion ? undefined : { height: 0, opacity: 0 }}
          transition={reduceMotion ? { duration: 0 } : { duration: 0.2, ease: 'easeOut' }}
          className="overflow-hidden"
        >
          {children(since)}
        </motion.div>
      )}
    </AnimatePresence>
  )
}

export default function VoiceStatusBar({ recording, level, muted = false, onToggleMute, deviceLabel, deviceId, error, onDismissError, keptRecording, onSelectDevice, deviceSwitchIsLive, download, draining, onCancelDrain, notice, transcribing = false }: Props) {
  /* Addresses the one visible sentence that says what a discard costs, so the
     discard button can point at it. Above the early returns because it is a
     hook, and generated rather than fixed because two panes can each mount a
     strip and a duplicate id would aim both buttons at the first one. */
  const consequenceId = useId()
  const errorId = useId()
  if (error) {
    const kept = keptRecording ?? null
    /* Same footprint as the drain's discard: these are the only exits for the
       recording on a device without a keyboard, so each is a fingertip-sized
       target, labelled in text or, for the overflow trigger, by its name. */
    const keptButton = 'shrink-0 inline-flex items-center gap-1 min-h-[28px] px-2 py-1 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent disabled:opacity-50 disabled:pointer-events-none'
    return (
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1.5 text-[12px] bg-danger-subtle border-b border-danger-subtle">
        {/* Through ErrorNotice, not a hand-written alert (AUTOSDE
            errors-use-error-notice). No `askAgent` hand-off here: the composer
            this bar sits on holds an unsaved draft, and the hand-off navigates
            away from it — a mic error is fixed in the browser/OS permission
            prompt, not by the agent. With a kept recording, Discard is the
            dismissal: the plain ✕ would close the notice without saying that
            the recording goes with it. */}
        <ErrorNotice
          id={errorId}
          variant="inline"
          className="flex-1 min-w-0"
          message={error}
          onDismiss={kept ? undefined : onDismissError}
          testId="voice-status-error"
        />
        {kept && (
          /* Two controls at most (AUTOSDE max-two-buttons-per-row). With Retry
             on offer it leads, since it is what recovers the words, and Save
             and Discard share one overflow menu; without it, Save and Discard
             are the row. */
          <span className="flex items-center gap-1" data-testid="voice-kept-recording">
            {kept.retryable ? (
              <>
                <button type="button" data-testid="voice-kept-retry" onClick={kept.retry} disabled={kept.retryDisabled} aria-describedby={errorId} className={keptButton}>
                  <RotateCcw size={12} aria-hidden="true" />
                  {i18nT('components.voiceStatusBar.retry_transcription')}
                </button>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <button
                      type="button"
                      data-testid="voice-kept-more"
                      aria-label={i18nT('components.voiceStatusBar.recording_actions')}
                      title={i18nT('components.voiceStatusBar.recording_actions')}
                      aria-describedby={errorId}
                      className={keptButton}
                    >
                      <MoreHorizontal size={14} aria-hidden="true" />
                    </button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="min-w-[180px]">
                    <DropdownMenuItem data-testid="voice-kept-save" onSelect={kept.save}>
                      <Download size={13} className="shrink-0 text-muted" aria-hidden="true" />
                      <span>{i18nT('components.voiceStatusBar.save_recording')}</span>
                    </DropdownMenuItem>
                    <DropdownMenuItem data-testid="voice-kept-discard" onSelect={kept.discard}>
                      <X size={13} className="shrink-0 text-muted" aria-hidden="true" />
                      <span>{i18nT('components.voiceStatusBar.discard_recording')}</span>
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </>
            ) : (
              <>
                <button type="button" data-testid="voice-kept-save" onClick={kept.save} aria-describedby={errorId} className={keptButton}>
                  <Download size={12} aria-hidden="true" />
                  {i18nT('components.voiceStatusBar.save_recording')}
                </button>
                <button type="button" data-testid="voice-kept-discard" onClick={kept.discard} aria-describedby={errorId} className={keptButton}>
                  <X size={12} aria-hidden="true" />
                  {i18nT('components.voiceStatusBar.discard_recording')}
                </button>
              </>
            )}
          </span>
        )}
      </div>
    )
  }

  if (!recording) {
    // Capture ends the moment the key is released, but the model this session
    // waits on may still be fetching or loading, and the retained audio is
    // held for it. That wait is the longest thing the user experiences here,
    // so the line explaining it outlives the recorder rather than vanishing
    // with it and leaving a composer that simply does nothing.
    //
    // `drainCancel` is null unless the session is genuinely discardable, which
    // keeps the control and the mechanism in step: the strip offers an exit
    // exactly when pressing it ends the session, and offers none when the wait
    // cannot be ended. A control that changed the strip without stopping the
    // work would read as a stop that had happened.
    const drainCancel = draining && onCancelDrain ? onCancelDrain : null
    /* The reassurance names the exit only where the exit is on screen. Alone,
       "your dictation is kept" beside a Discard button reads as a contradiction —
       a reader told their words are safe will not press a control that sounds like
       losing them — so the two become one sentence that offers the choice. Where
       no control is rendered the plain line stays, because a sentence inviting a
       press the strip does not show is the same mismatch in the other direction. */
    const keptLine = drainCancel
      ? 'components.voiceStatusBar.dictation_kept_or_discard'
      : 'components.voiceStatusBar.dictation_kept_for_model'
    const cancelButton = drainCancel
      ? (
        <button
          type="button"
          data-testid="voice-drain-cancel"
          onClick={drainCancel}
          aria-label={i18nT('components.voiceStatusBar.discard_dictation')}
          /* The name says what the control does; this says what pressing it
             costs, which is the question a reader has to answer before pressing
             and cannot answer from "Discard dictation" alone. Carried as a
             description rather than folded into the name so the accessible name
             still matches the visible label, and pointed at the visible sentence
             so a reader who can see the strip and one who hears it are told the
             same thing once. A confirm step would answer it too, and would make
             a wait the control exists to cut short take longer. */
          aria-describedby={consequenceId}
          /* A real target, not a 12px glyph: this row is the only exit on a
             device with no Escape key, so it is sized for a fingertip and keeps
             its label rather than relying on an icon the user must decode. */
          className="shrink-0 inline-flex items-center gap-1 self-start min-h-[28px] px-2 py-1 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent"
        >
          <X size={12} aria-hidden="true" />
          {i18nT('components.voiceStatusBar.discard_dictation')}
        </button>
      )
      : null
    /* What the press costs and what it spares, in one line, rendered only where
       the control is. Both halves are load-bearing and both are true of
       `cancelVoice`: no final is committed and the dictated region is taken back
       out of the draft, so the spoken words are gone for good; the text the user
       typed themselves is restored verbatim, and where the region cannot be
       verified exactly the composer is left untouched rather than trimmed. The
       reassuring half is the half that gets the button pressed. */
    const consequenceLine = drainCancel
      ? <span className="block" id={consequenceId}>{i18nT('components.voiceStatusBar.discard_dictation_consequence')}</span>
      : null
    if (download) {
      return (
        <div
          role="status"
          data-testid="voice-status-download"
          className="flex items-start gap-2 px-3 py-1.5 text-[12px] leading-snug border-b border-border bg-chrome/50 text-muted"
        >
          <Loader2 size={13} className="shrink-0 mt-0.5 animate-spin" aria-hidden="true" />
          <span className="flex-1 min-w-0 break-words">
            {downloadLabel(download)}
            {/* Only after release, and only here. The words are already recorded
                and the composer is empty, so without this the wait is
                indistinguishable from having lost the sentence, and the sensible
                response to that is to give up and retype it. The recording strip
                has no room for it and does not need it: the mic is still live
                there, so nothing looks lost yet.

                Its OWN line, not appended to the stage text: the download
                variant ends on a byte figure with no terminal punctuation, so
                side by side the two read as a single sentence — "(612MB of
                1.5GB) Your dictation is kept". Separating them here rather than
                adding a full stop to that string, which the settings panel also
                shows on its own in thirteen catalogs. Not dimmed either: this is
                the sentence that stops the user retyping a dictation that is
                still on its way. */}
            <span className="block">{i18nT(keptLine)}</span>
            {/* Only alongside a real download figure, where it is a fact: the
                fetch is a shared, caller-independent job on the gateway, so
                closing this session's socket cannot call it back and the bytes
                already paid for are not paid for twice. Without it the reader has
                to guess whether leaving also abandons a gigabyte, and the guess
                is what stops them pressing. Withheld from the silent strip, which
                has no announced stage to be truthful about. */}
            {drainCancel ? <span className="block">{i18nT('components.voiceStatusBar.download_continues_after_discard')}</span> : null}
            {consequenceLine}
          </span>
          {cancelButton}
        </div>
      )
    }
    if (notice && !drainCancel) {
      return (
        <div
          role="status"
          data-testid="voice-status-notice"
          className={`flex items-start gap-2 px-3 py-1.5 text-[12px] leading-snug border-b border-border bg-chrome/50 ${notice.tone === 'ok' ? 'text-ok' : 'text-muted'}`}
        >
          {notice.tone === 'ok' ? <CheckCircle2 size={13} className="shrink-0 mt-0.5" aria-hidden="true" /> : <MicOff size={13} className="shrink-0 mt-0.5" aria-hidden="true" />}
          {/* Wraps rather than truncates: the chat name is the row's only action,
              and a `truncate` span clipped the whole button behind "…" at pane
              width whenever the auto-generated title did not fit. */}
          <span className="flex-1 min-w-0 break-words">{renderNoticeText(notice)}</span>
        </div>
      )
    }
    // The drain before the backend has announced a stage. There is no figure
    // to report and no stage to name, so the line says only the true thing —
    // something is being waited on and the words are safe — and the exit sits
    // beside it. Without this the strip renders nothing at all, and a composer
    // that accepts no dictation while showing no reason is the shape a user
    // reads as broken. It appears only after a short delay, since most drains
    // end within a fraction of a second, and folds away when the final lands.
    // Once the dictation has produced words the getting-ready stage is over, so
    // the line says transcription is under way; the clock shows the wait moving.
    return (
      <DelayedDrainNotice active={!!drainCancel}>
        {(since) => (
          <div
            role="status"
            data-testid="voice-status-draining"
            className="flex items-start gap-2 px-3 py-1.5 text-[12px] leading-snug border-b border-border bg-chrome/50 text-muted"
          >
            <Loader2 size={13} className="shrink-0 mt-0.5 animate-spin" aria-hidden="true" />
            <span className="flex-1 min-w-0 break-words">
              {i18nT(transcribing ? 'components.voiceStatusBar.transcribing_dictation' : 'components.voiceStatusBar.waiting_for_speech_model')}
              {' '}
              <DrainElapsed since={since} />
              <span className="block">{i18nT(keptLine)}</span>
              {consequenceLine}
            </span>
            {cancelButton}
          </div>
        )}
      </DelayedDrainNotice>
    )
  }

  const pct = Math.round(Math.min(1, Math.max(0, level)) * 100)
  return (
    <div
      aria-live="polite"
      // Neutral while muted: the red strip means "this is being recorded", and
      // a muted strip that stays red reads as still recording at a glance.
      // It wraps: every child but the device picker keeps its width, so in a
      // narrow composer a single row pushes the picker past the clipped edge.
      className={`flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1.5 text-[12px] border-b ${muted ? 'text-muted bg-chrome/50 border-border' : 'text-danger-text bg-danger-subtle border-danger-subtle'}`}
    >
      {/* pulsing live dot; still while muted, since nothing is being sent */}
      <span className="relative flex h-2 w-2 shrink-0" aria-hidden="true">
        {!muted && <span className="absolute inline-flex h-full w-full rounded-full bg-danger opacity-60 animate-ping" />}
        <span className={`relative inline-flex h-2 w-2 rounded-full ${muted ? 'bg-muted' : 'bg-danger'}`} />
      </span>
      <span className="font-medium shrink-0">{i18nT(muted ? 'components.voiceStatusBar.muted' : 'components.voiceStatusBar.recording')}</span>
      {/* Mounted with this row, which exists only while capturing, so it starts
          at 0:00 with each recording. It keeps counting while muted: the
          recording is still open. */}
      <RecordingElapsed />
      {onToggleMute && <VoiceMuteButton muted={muted} onToggle={onToggleMute} className={muted ? 'text-text hover:bg-bg-hover' : 'text-danger opacity-80 hover:opacity-100'} />}
      {/* live input-level meter */}
      <span
        className={`w-20 shrink-0 h-1.5 rounded-full overflow-hidden ${muted ? 'bg-border' : 'bg-danger-subtle'}`}
        aria-hidden="true"
      >
        <span
          className="block h-full bg-danger rounded-full transition-[width] duration-75 ease-out"
          style={{ width: `${pct}%` }}
        />
      </span>
      <MicSourceMenu
        deviceLabel={deviceLabel}
        activeDeviceId={deviceId}
        onSelect={onSelectDevice}
        recording
        liveSwitch={deviceSwitchIsLive}
        triggerClass={muted ? 'text-muted hover:text-text' : 'text-danger opacity-80 hover:opacity-100'}
      />
      {/* Placed AFTER the device picker and allowed to truncate: a first-run
          download is the most important thing on this strip, but it must not
          push the controls that end the recording off the row. */}
      {download && (
        <span className="ml-auto min-w-0 truncate text-muted font-normal">
          {downloadLabel(download)}
        </span>
      )}
    </div>
  )
}
