/**
 * What the desktop agent's voice shows: while no run is live, in the request's
 * row beside the orb (`FieldRow`, which keeps the field through all of them),
 * and on a run's face and a card in a row of its own (`VoiceBar`).
 * What each row holds is `faceRuling`'s.
 *
 * - Listening: five level bars that follow the microphone, dots in a quiet
 *   room, until words come; the words heard are the field's.
 * - Kept words: Not sent and the one button that sends them (`TakeHeard`), in
 *   a full-width row under the others on every face (`KeptRow`).
 * - Reading aloud: Stop reading, a small waveform and the words Reading
 *   aloud, then the chevron that says the orb opens the run the reply
 *   answers.
 * - Voice failed: a short word, Retry, which listens again as the shortcut
 *   does, and Type instead; the error itself is the error line under the row,
 *   an `ErrorNotice` (the page's notes).
 *
 * The status line says Listening or Reading aloud; the words heard are not
 * announced, as they change every few hundred milliseconds.
 */
import type { ReactNode, Ref } from 'react'
import { AudioLines } from 'lucide-react'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { OpenCue, TakeHeard } from './DesktopAgentGhost'
import { SlotGlyph, VoiceStop } from './DesktopAgentSlot'
import { buttonIn, type FaceLine, type FaceRow } from './faceRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import { actAs } from './desktopAgentActs'
import { carryAs } from './useFocusCarry'

/** Each bar's height in pt at full voice; every bar is a 3 pt dot in silence. */
const BAR_PEAKS = [6, 10, 14, 10, 6] as const
const BAR_REST = 3

/** The microphone's level as five bars. Decorative: the status line says
 *  Listening. */
export function LevelBars({ level }: { level: number }) {
  const lvl = Math.min(1, Math.max(0, level))
  return (
    <span aria-hidden="true" className="inline-flex h-3.5 shrink-0 items-center gap-0.5" data-testid="desktop-agent-bars">
      {BAR_PEAKS.map((peak, i) => (
        <i key={i} className="block w-0.75 rounded-full bg-accent transition-[height] duration-75" style={{ height: `${BAR_REST + (peak - BAR_REST) * lvl}px` }} />
      ))}
    </span>
  )
}

/** The room between a row's words and its far end, with the level bars at its
 *  end while they fit whole. It asks the row for no width (its inline size is
 *  contained, and it stands in the gap before it and in
 *  half of the one after), and bars it has no room for wrap to a line it does not show:
 *  so the bars go before the row grows. */
export function BarsRoom({ children }: { children: ReactNode }) {
  return (
    <span className="-mr-1 -ml-2 flex h-3.5 min-w-0 flex-1 flex-wrap justify-end overflow-hidden [contain:inline-size] before:h-3.5 before:w-2.25 *:mr-1" data-testid="desktop-agent-bars-room">
      {children}
    </span>
  )
}

/** Words on their way, in plain sight, at the end of the row that shows. The status line says it
 *  too. As wide as Send and the switch, whose place it takes beside the field. */
export function SendingWord() {
  return <span aria-hidden="true" className="min-w-14.5 shrink-0 px-0.5 text-center text-[13px] leading-4.5 font-medium whitespace-nowrap text-accent" data-testid="desktop-agent-sending">{i18nT('pages.chat.elicitationCard.sending')}</span>
}

/** What a listening face shows in the field's place: the reply being read
 *  aloud. Null when the words heard, which are the field's, show there. */
export function VoiceWords({ line }: { line: FaceLine }) {
  if (line === 'speaking') {
    return (
      <>
        <AudioLines size={14} className="shrink-0 text-accent" aria-hidden="true" />
        <span aria-hidden="true" className="min-w-0 max-w-59 truncate text-[13px] text-text-strong" data-testid="desktop-agent-speaking-words">
          {i18nT('desktopAgent.panel.status_speaking')}
        </span>
        <OpenCue />
      </>
    )
  }
  return null
}

/** The voice's row under a run's row or a card: its stop, then the level
 *  bars. *row* is the face's (`faceRuling`). */
export function VoiceBar({ panel, row }: { panel: DesktopAgentPanel; row: FaceRow }) {
  return (
    <div className="flex h-9 shrink-0 items-center gap-2 pr-3.5 pl-10" data-testid="desktop-agent-voice-bar">
      {buttonIn(row, 'voice-stop') && <VoiceStop panel={panel} />}
      {row.bars && <LevelBars level={panel.handsFree.level} />}
    </div>
  )
}

/** The row of the words the session kept, the last of every face that shows
 *  them, there only while they are kept. It takes the widest face, so a
 *  sentence of 60 characters reads in full, on two lines, or on up to four in
 *  full-width ones. */
export function KeptRow({ panel }: { panel: DesktopAgentPanel }) {
  const { handsFree } = panel
  const { heard } = handsFree
  return (
    <div className="w-85 max-w-full shrink-0 px-2.5 pb-2.5" data-testid="desktop-agent-kept-row">
      {/* Its own for each sentence kept: a press begun on one never sends the next. */}
      <TakeHeard key={handsFree.heardUntil} words={heard ?? ''} until={handsFree.heardUntil} onTake={() => { handsFree.takeHeard(heard) }} />
    </div>
  )
}

/** The two actions' look: a quiet capsule. */
const FAILED_ACTION = 'h-6 shrink-0 rounded-full border-border-strong px-2.5 py-0 text-[12px] text-text hover:bg-transparent'

/** The way out of a voice that failed: Retry, or Open settings when another try
 *  would fail the same way (`voiceNeedsSettings`). */
export function VoiceWayOut({ panel }: { panel: DesktopAgentPanel }) {
  const settings = panel.voiceNeedsSettings
  return (
    <Btn
      type="button"
      onPointerDown={e => e.stopPropagation()}
      onClick={settings ? panel.openVoiceSettings : panel.startInput}
      className={FAILED_ACTION}
      {...carryAs('voice')}
      {...actAs(settings ? 'voice-settings' : 'retry')}
      data-testid={settings ? 'desktop-agent-voice-download' : 'desktop-agent-voice-retry'}
    >
      {i18nT(settings ? 'components.voiceDisabledModal.open_settings' : 'pages.settings.computerUsePanel.retry')}
    </Btn>
  )
}

/** The voice failed: a short word and the face's two actions. Retry listens
 *  again, as the shortcut does in voice mode (`startInput`), so the error
 *  line's "try again" has its control, or, when another try would fail the
 *  same way (no speech model downloaded, or the provider cannot run until the
 *  person signs in or sets it up), Open settings, which
 *  shows Settings > Voice in the main window; Type instead switches to typing. The
 *  ghost is no button here: it would be Type instead again. The word is a
 *  state's; the error line under the row says it aloud. Retry's keys go to Stop listening once
 *  the listening face takes its place (`useFocusCarry`). *orbRef*: Type
 *  instead stands in for the face's orb. */
export function VoiceFailedWords({ panel, orbRef }: { panel: DesktopAgentPanel; orbRef?: Ref<HTMLButtonElement> }) {
  return (
    <>
      <SlotGlyph slot="voice-failed" />
      <span aria-hidden="true" className="text-[13px] font-medium text-text-strong" data-testid="desktop-agent-voice-failed-word">{i18nT('desktopAgent.panel.voice_failed')}</span>
      <span className="ml-1 inline-flex shrink-0 gap-2">
        <VoiceWayOut panel={panel} />
        <Btn
          ref={orbRef}
          type="button"
          onPointerDown={e => e.stopPropagation()}
          onClick={panel.toggleMode}
          className={FAILED_ACTION}
          {...actAs('type')}
          data-testid="desktop-agent-type-instead"
        >
          {i18nT('components.chatInput.type_label')}
        </Btn>
      </span>
    </>
  )
}
