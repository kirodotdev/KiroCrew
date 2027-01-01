/**
 * The controls and glyphs at the start of a row on the desktop agent's panel: the
 * one stop for what is live (`faceRuling.ts`), or the glyph that says
 * how something ended (`orbSlot` in `orbRuling.ts`).
 *
 * - Stop: a button with an edge, a small danger square and the word Stop,
 *   for the whole live span, a send still on its way included, and most of
 *   all beside the voice's stop, which leaves the run going. No glyph has an edge, so Stop never reads as a state light.
 *   It is the only stop drawn as a square. Once a Stop is on its way it is
 *   busy: a small spinner takes the square's place, and the button keeps its
 *   box.
 * - Stop listening and Stop reading: the listening color, a recorder's stop
 *   (a square in a circle) and the name beside it, so each reads as a stop
 *   and never as a state. Stop reading ends only the reply, so the listening
 *   goes on. In a conversation that is Stop talking, with a speaker in place
 *   of the recorder's stop: the two take turns in one place there.
 * - A glyph (`SlotGlyph`): a check, a warning triangle, a quiet square or a slashed
 *   microphone, a tinted circle with no edge. Decorative: the words beside it
 *   say the same. The slashed microphone is for a voice that failed or a
 *   session that ended; no control draws it.
 *
 * The run's Pause and Resume (`PauseControl`) take the slot's 28 pt circle,
 * with a quiet edge, on the run's head row.
 *
 * Each control's press is its own, so a face's press does not open the run
 * under it, and each carries its name as the native tooltip, drawn outside
 * the panel's small window.
 */
import { useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { AlertTriangle, Bell, Check, CircleStop, Loader2, MicOff, Pause, Play, Square, Volume2, type LucideIcon } from 'lucide-react'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { OrbSlot } from './orbRuling'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import { actAs } from './desktopAgentActs'
import { carryAs } from './useFocusCarry'

/** A press that a control inside a face takes for itself. */
const ownPress = (e: ReactPointerEvent) => e.stopPropagation()

/** The slot's 28 pt circle. */
const SLOT_BOX = 'relative inline-flex size-7 shrink-0 items-center justify-center rounded-full'

/** Stop: one stop request per press. Its name is what a press does; the
 *  status line says Stopping, and the button is *busy* until the run answers.
 *  The danger-edged button, 28 pt tall, with the word Stop beside the square
 *  in every row. The word is the button's own name, so it is not read twice.
 *  The second click of a double click that began before the button was there, on the
 *  run's line for one, is no press of it. *queued*: no run goes on, and it stops
 *  the requests that wait. */
export function StopButton({ panel, busy, queued = false }: { panel: DesktopAgentPanel; busy: boolean; queued?: boolean }) {
  const label = i18nT(queued ? 'desktopAgent.panel.stop_queued' : 'desktopAgent.panel.stop')
  const pressed = useRef(false)
  return (
    <Btn
      danger
      type="button"
      aria-label={label}
      title={label}
      aria-busy={busy || undefined}
      onPointerDown={ownPress}
      onClick={e => {
        e.stopPropagation()
        if (e.detail === 2 && !pressed.current) return
        pressed.current = true
        void panel.stop()
      }}
      className="h-7 shrink-0 justify-center gap-1 rounded-full py-0 pr-3 pl-2.5 text-[13px] font-medium *:pointer-events-none"
      {...actAs('stop')}
      data-desktop-agent-slot="stop"
      data-stop-busy={busy ? 'true' : 'false'}
      data-testid="desktop-agent-stop"
    >
      {busy ? <Loader2 size={14} className="animate-spin text-danger motion-reduce:animate-none" aria-hidden="true" /> : <Square size={9} fill="currentColor" aria-hidden="true" />}
      <span aria-hidden="true" className="whitespace-nowrap" data-testid="desktop-agent-stop-word">{label}</span>
    </Btn>
  )
}

/** Stop listening, or Stop reading while a reply is read aloud: a
 *  recorder's stop with its name beside it, in the listening color, never
 *  the run's bare square. Stop reading ends only the reply. The name is the
 *  button's own, so it is not read twice. Its keys go to the voice's stop on
 *  the next face, or to the input switch in its place. Each of the two is a
 *  button of its own, so a press begun on one, by the pointer or a held key,
 *  never does the other's as the reply ends. */
export function VoiceStop({ panel }: { panel: DesktopAgentPanel }) {
  const { speaking } = panel
  const talks = speaking && !!panel.handsFree.talk
  const label = i18nT(talks ? 'desktopAgent.talk.stop_talking' : speaking ? 'desktopAgent.panel.stop_voice' : 'desktopAgent.panel.stop_listening')
  const Icon = talks ? Volume2 : CircleStop
  return (
    <IconButton
      key={speaking ? 'stop-reading' : 'stop-listening'}
      aria-label={label}
      title={label}
      onPointerDown={ownPress}
      onClick={e => { e.stopPropagation(); (speaking ? panel.stopReply : panel.stopListening)() }}
      {...carryAs('switch')}
      {...actAs(speaking ? 'stop-reading' : 'stop-listening')}
      className="relative inline-flex h-7 shrink-0 items-center gap-1 rounded-full bg-accent-subtle py-0 pr-2.5 pl-1.5 text-accent hover:bg-accent-subtle hover:text-accent"
      data-desktop-agent-slot={speaking ? 'stop-reading' : 'stop-listening'}
      data-testid="desktop-agent-stop-listening"
    >
      <Icon size={14} strokeWidth={2.25} aria-hidden="true" data-desktop-agent-glyph={talks ? 'speaker' : 'circle-stop'} />
      <span aria-hidden="true" className="text-[13px] font-medium whitespace-nowrap" data-testid="desktop-agent-stop-name">{label}</span>
    </IconButton>
  )
}

/** Pause for a running run, Resume for a paused one, or nothing once a Stop
 *  is on its way, or while the run waits for the person and goes on by itself:
 *  two buttons, as in `VoiceStop`. */
export function PauseControl({ panel }: { panel: DesktopAgentPanel }) {
  if (!panel.live || panel.stopping) return null
  const pauses = panel.run === 'running'
  if (pauses ? panel.state?.run.waits_in : panel.run !== 'paused') return null
  const label = i18nT(pauses ? 'desktopAgent.panel.pause' : 'desktopAgent.panel.resume')
  const Icon = pauses ? Pause : Play
  return (
    <IconButton
      key={pauses ? 'pause' : 'resume'}
      aria-label={label}
      title={label}
      onPointerDown={ownPress}
      onClick={e => { e.stopPropagation(); void (pauses ? panel.pause() : panel.resume()) }}
      className={`${SLOT_BOX} p-0 text-muted ring-1 ring-border-strong ring-inset hover:bg-bg-hover hover:text-text`}
      {...carryAs('slot')}
      {...actAs(pauses ? 'pause' : 'resume')}
      data-testid={pauses ? 'desktop-agent-pause' : 'desktop-agent-resume'}
    >
      <Icon size={12} aria-hidden="true" />
    </IconButton>
  )
}

/** Each glyph the slot shows, and its tint. */
export const SLOT_GLYPHS: Readonly<Partial<Record<OrbSlot, { icon: LucideIcon; tone: string }>>> = Object.freeze({
  done: { icon: Check, tone: 'bg-ok-subtle text-ok-text' },
  // What waits on the person: the ring of a card that does, and a bell.
  'needs-you': { icon: Bell, tone: 'bg-accent-subtle text-accent' },
  // The warning triangle the menu bar's not-done face draws: a cross
  // in a disc reads as a close button.
  notdone: { icon: AlertTriangle, tone: 'bg-danger-subtle text-danger-text' },
  stopped: { icon: Square, tone: 'bg-bg-accent text-muted' },
  'voice-failed': { icon: MicOff, tone: 'bg-danger-subtle text-danger-text' },
  'listening-stopped': { icon: MicOff, tone: 'bg-bg-accent text-muted' },
})

/** The slot's glyph for *slot*, or nothing for a slot that holds a control
 *  or nothing at all. */
export function SlotGlyph({ slot }: { slot: OrbSlot }) {
  const glyph = SLOT_GLYPHS[slot]
  if (!glyph) return null
  const Icon = glyph.icon
  const square = slot === 'stopped'
  return (
    <span aria-hidden="true" className={`pointer-events-none ${SLOT_BOX} ${glyph.tone}`} data-desktop-agent-slot={slot} data-testid="desktop-agent-slot">
      <Icon size={square ? 9 : 13} strokeWidth={2.25} fill={square ? 'currentColor' : 'none'} />
    </span>
  )
}
