/**
 * The desktop agent's one-row faces around the orb: the icon the panel is
 * while nobody attends to it (`RestOrb`), a run's faces (`Mark`) and the opened run's head row
 * (`IslandHead`): column A the orb, column B the slot, column C the words.
 * Stop comes first in the DOM and the orb last, so Stop is the first tab
 * stop; the orb sits at the face's top left by position.
 *
 * What each row says and holds is `faceRuling`'s: a run's row holds Stop and
 * the orb, or while the microphone is on or a reply is read Stop and the
 * voice's own stop, where the ghost is no button and the face itself opens the
 * run. A pause and an ending give the voice a row under it (`VoiceBar`), and
 * words the session kept have a row of their own under that (`KeptRow`).
 *
 * - Live: Stop in the slot for the whole span. The words are the newest
 *   step's, the request on its way until the send is
 *   answered, `Paused · {step}` (Paused alone when the whole step does not
 *   fit) with Resume at the far end, or Stopping. The
 *   face's width follows its words: the surface grows as they fade in and
 *   shrinks as they fade out (`DesktopAgentSurface`). With the voice's stop in it the row
 *   is 300 pt wide: the level bars, then that stop at the far end. When it
 *   is short of room the bars go first, then it grows, up to 340 pt.
 * - Every face here whose orb opens the run, live or ended, shows a small
 *   chevron after its words that says a press opens it (`OpenCue`); the opened
 *   run's head row shows it pointing up, and is the orb's
 *   own button from end to end, which closes the run.
 * - An ending: the outcome's glyph in the slot, and its words: the reply (up
 *   to three lines), Done, Stopped, or Not done with the step that failed (up
 *   to three lines too), which ends its row
 *   with the button that hides the panel (`HideButton`). An error shown at the end (the run's own, or a
 *   capture's) is the face's error line under them, an `ErrorNotice`, never
 *   the words.
 *
 * The whole face opens the run: a press anywhere on it, the words or the
 * room between them, opens it on the release, when the press began on the
 * face (`useCapsulePress`), wherever the release lands. Not on `click`: the
 * browser drops a click when what is under the pointer changed between the
 * press and the release (a caption that came, went or grew, a word that
 * changed), and the face changes as the run goes. Stop, Resume, Stop
 * listening and the Send control for kept words take their own presses.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { Play } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { OrbSlot } from './orbRuling'
import { OpenCue, OrbButton } from './DesktopAgentGhost'
import { ownPress, SlotGlyph, StopButton, VoiceStop } from './DesktopAgentSlot'
import { BarsRoom, KeptRow, LevelBars, SendingWord, VoiceBar, VoiceWayOut } from './DesktopAgentVoiceRow'
import { NewButton } from './DesktopAgentFieldRow'
import { HideButton, HideTipLine } from './DesktopAgentHide'
import { buttonIn, faceRuling, faceState, type FaceLine } from './faceRuling'
import { actAs } from './desktopAgentActs'
import { carryAs } from './useFocusCarry'
import { markWordKey } from './desktopAgentIsland'
import { endingStays, type IslandViewState } from './useIslandView'

/** A press the face takes. */
export interface CapsulePress {
  onPointerDown: (e: ReactPointerEvent<Element>) => void
}

/** Opens on the release of a primary press that began on the face, wherever
 *  the release lands: the document hears it, so it still opens when the
 *  caption under the pointer left, or the face changed to another, before the
 *  release. A cancelled press opens nothing, a newer press replaces one still
 *  held, and one still held as the panel leaves view (*inView*) is let go. */
export function useCapsulePress(open: () => void, inView = true): CapsulePress {
  const opener = useRef(open)
  useLayoutEffect(() => { opener.current = open }, [open])
  /** Ends the press still held, or null. */
  const held = useRef<(() => void) | null>(null)
  useEffect(() => () => { held.current?.() }, [])
  useLayoutEffect(() => { if (!inView) held.current?.() }, [inView])
  return useMemo(() => ({
    onPointerDown: (e: ReactPointerEvent<Element>) => {
      held.current?.()
      held.current = null
      if (e.button !== 0) return
      const id = e.pointerId
      const listening = new AbortController()
      const end = (ev: PointerEvent) => {
        if (ev.pointerId !== id) return
        listening.abort()
        if (ev.type === 'pointerup') opener.current()
      }
      const options = { capture: true, signal: listening.signal }
      const doc = e.currentTarget.ownerDocument
      doc.addEventListener('pointerup', end, options)
      doc.addEventListener('pointercancel', end, options)
      const stop = () => listening.abort()
      listening.signal.addEventListener('abort', () => { if (held.current === stop) held.current = null })
      held.current = stop
    },
  }), [])
}

/** Takes the orb of a face, or the element that stands for the face where the
 *  orb is no button. */
export type OrbRef = (el: HTMLElement | null) => void

/** The key that opens the run from its one-row face (`DesktopAgentPage`), a
 *  key's name in the DOM, which `aria-keyshortcuts` spells the same way. */
export const OPEN_RUN = { key: 'ArrowDown' } as const

/** The icon: the ghost alone, in every state, while nobody attends to the
 *  panel. A press, Space or Enter opens the face of the state, never the
 *  microphone. *revealed*: the person attends and nothing runs, so the button
 *  that hides the panel shows in the slot. The face grows right for it, so the
 *  ghost and its press stay where they are. *closes* false: no button, during a
 *  run, and on an older app whose window keeps its center, where the face would
 *  grow both ways and bring the button under a pointer that rests on the
 *  ghost. */
export function RestOrb({ panel, revealed, closes = true, label, note, act = 'ask', onOpen, orbRef }: { panel: DesktopAgentPanel; revealed: boolean; closes?: boolean; label: string; note?: string; act?: 'ask' | 'open'; onOpen: () => void; orbRef?: OrbRef }) {
  return (
    <div className="relative" data-testid="desktop-agent-rest" data-revealed={revealed ? 'true' : 'false'}>
      <OrbButton label={label} note={note} onPress={onOpen} act={act} orbRef={orbRef} testId="desktop-agent-orb" />
      <div className={`flex h-9 items-center ${revealed ? 'pr-1.5 pl-10' : 'w-9'}`} data-testid="desktop-agent-rest-row">
        {closes && <HideButton panel={panel} unseen={!revealed} />}
      </div>
      {revealed && <HideTipLine panel={panel} widens />}
    </div>
  )
}

/** The words of a live face, in column C, as *line* rules them (`faceRuling`).
 *  *status*: the run's status words; *step*: its newest step's. */
function LiveWords({ panel, line, status, step }: { panel: DesktopAgentPanel; line: FaceLine; status: string; step: string }) {
  switch (line) {
    case 'stopping':
      return <span aria-hidden="true" className="min-w-0 truncate text-[13px] font-medium text-text-strong" data-testid="desktop-agent-chip-word">{i18nT('desktopAgent.panel.status_stopping')}</span>
    case 'paused':
      return <PausedWords key={step} step={step} />
    // The words on their way stay beside Stop until the send is answered; then
    // they leave as the surface shrinks to what stays (`DesktopAgentSurface`).
    case 'sending':
      return <span aria-hidden="true" className="min-w-0 truncate text-[13px] text-muted" data-testid="desktop-agent-chip-word">{panel.sendingWords}</span>
    // The newest step, or the status words before the first. The page says both
    // to a screen reader (`DesktopAgentPage`).
    case 'step':
      return <span aria-hidden="true" className="min-w-0 truncate text-[13px] text-text" data-testid="desktop-agent-chip-word">{step || status}</span>
    default:
      return null
  }
}

/** A paused run's words: Paused, then the newest step only when the whole
 *  step fits on the line beside it. The step, with its dot, is one box that
 *  does not break, so with no room for all of it it starts a line of its
 *  own; read before the paint, that step is left out, and the words, and the
 *  face, are as wide as Paused. Keyed by the step, so each step is tried
 *  afresh. The chevron opens the run, where the step is in full. */
function PausedWords({ step }: { step: string }) {
  const pausedRef = useRef<HTMLSpanElement>(null)
  const stepRef = useRef<HTMLSpanElement>(null)
  const [fits, setFits] = useState(true)
  useLayoutEffect(() => {
    const word = pausedRef.current?.getBoundingClientRect()
    const box = stepRef.current?.getBoundingClientRect()
    if (word && box && box.top > word.top + word.height / 2) setFits(false)
  }, [])
  return (
    <span aria-hidden="true" className="h-4.5 min-w-0 overflow-hidden text-[13px] leading-4.5 whitespace-normal" data-testid="desktop-agent-chip-word">
      <span ref={pausedRef} className="font-medium text-warn-text">{i18nT('desktopAgent.panel.status_paused')}</span>
      {step && fits && <> <span ref={stepRef} className="inline-block whitespace-nowrap text-muted" data-testid="desktop-agent-paused-step">·&nbsp;{step}</span></>}
    </span>
  )
}

/** The words of an ending, in column C: the reply, or how it ended. */
function EndingWords({ view }: { view: IslandViewState }) {
  const { ending, caption } = view
  if (ending === 'done') {
    if (caption) return <div className="line-clamp-3 text-[13px] leading-[18px] text-text" data-testid="desktop-agent-caption">{caption}</div>
    return <span aria-hidden="true" className="text-[13px] font-medium text-text-strong" data-testid="desktop-agent-chip-word">{i18nT('desktopAgent.panel.status_done')}</span>
  }
  if (ending === 'stopped') return <span aria-hidden="true" className="text-[13px] text-text" data-testid="desktop-agent-chip-word">{i18nT('desktopAgent.panel.status_stopped')}</span>
  const word = <span aria-hidden="true" className={`font-medium ${ending === 'needs-you' ? 'text-text-strong' : 'text-danger-text'}`} data-testid="desktop-agent-chip-word">{i18nT(markWordKey('stopped', false, ending))}</span>
  if (!caption) return <span className="text-[13px]">{word}</span>
  // The reason reads in full, up to three lines, as a reply does. A step left to
  // the person is what they have to do, so it reads whole; one past all measure
  // scrolls in the opened run.
  return (
    <div className={`text-[13px] leading-[18px] ${ending === 'needs-you' ? 'max-h-54 overflow-hidden' : 'line-clamp-3'}`}>
      {word}
      <span className="text-muted" data-testid="desktop-agent-caption">{` · ${caption}`}</span>
    </div>
  )
}

export interface MarkProps {
  panel: DesktopAgentPanel
  view: IslandViewState
  onOpen: () => void
  /** The glyph column B shows where no stop stands (`orbSlot`). */
  slot: OrbSlot
  /** The run's status words. */
  status: string
  /** The words of the run's newest step, or empty. */
  step: string
  /** A Stop is on the way to the live run, this panel's or one the State
   *  reports. */
  stopping: boolean
  press: CapsulePress
  /** The error shown now, or '': the run's failure, else a capture's. An
   *  ended face shows it as its error line. */
  alert?: string
  /** Something to know at the end that is no failure. */
  note?: ReactNode
  orbRef?: OrbRef
}

/** A run's one-row face, live or ended. */
export function Mark({ panel, view, onOpen, slot, status, step, stopping, press, alert = '', note = null, orbRef }: MarkProps) {
  const { live } = panel
  // Stopped gives way to the words on their way. Another ending stays: it may not be read yet.
  const waits = panel.wordsWait && view.ending === 'stopped'
  const ending = live || waits ? null : view.ending
  const { run, voice, kept, hide } = faceRuling(faceState('mark', panel, { notDone: endingStays(ending), stopping }))
  const line = run?.line ?? 'none'
  // A reply, or a not done ending's reason, takes up to three lines.
  const wraps = (ending === 'done' || endingStays(ending)) && Boolean(view.caption)
  const resume = buttonIn(run, 'resume')
  // The voice's stop in the run's own row. Both stops keep their words; what
  // gives way is the level bars, then the row grows to the widest face.
  const inline = buttonIn(run, 'voice-stop')
  // With no room for the orb as a button, a press on the face or `OPEN_RUN`
  // opens the run.
  const orbless = !buttonIn(run, 'orb')
  const words = live || waits ? <LiveWords panel={panel} line={line} status={status} step={step} /> : <EndingWords view={view} />
  const face = useRef<HTMLDivElement | null>(null)
  const setFace = useCallback((el: HTMLDivElement | null) => { face.current = el }, [])
  // The keys a control of an orbless face lets go land on the face itself,
  // where no key but the face's own does anything.
  useLayoutEffect(() => {
    if (!orbless) return
    orbRef?.(face.current)
    return () => orbRef?.(null)
  }, [orbless, orbRef])
  // The chevron's place says that the words are on their way.
  const sending = panel.wordsWait
  const row = wraps
    ? `relative py-2.25 pl-18 ${sending ? 'flex items-start gap-2 pr-2.5' : hide ? 'pr-13.5' : 'pr-7'}`
    : `flex h-9 items-center gap-2 pl-10 ${hide ? 'pr-9.5' : resume || inline ? 'pr-1.5' : 'pr-2.5'}`
  return (
    // The handlers here only press what the face's own key or its orb presses,
    // and follow what holds an ending.
    <div
      className={`relative flex cursor-pointer flex-col ${kept ? 'w-85' : inline ? 'min-w-75 max-w-85' : 'max-w-85'}`}
      ref={setFace}
      role={orbless ? 'group' : undefined}
      tabIndex={orbless ? -1 : undefined}
      aria-label={orbless ? status : undefined}
      aria-keyshortcuts={orbless ? OPEN_RUN.key : undefined}
      data-desktop-agent-orbless={orbless ? '' : undefined}
      onPointerDown={press.onPointerDown}
      data-testid="desktop-agent-mark-face"
      data-ending={view.ending ?? ''}
    >
      <div className={row} data-testid="desktop-agent-chip">
        {wraps ? <span className="absolute top-1.5 left-10"><SlotGlyph slot={slot} /></span> : buttonIn(run, 'stop') ? <StopButton panel={panel} busy={stopping} shortcuts={orbless ? OPEN_RUN.key : undefined} /> : <SlotGlyph slot={slot} />}
        {/* The words come and go under the pointer, so it is on the face, which
            stays, and never on them. Between two stops they give way to both:
            they shrink first, and with less than 24 pt for them, room for no
            word, they wrap to a line the row does not show. The status line,
            the opened run and the face's own name say them still. The chevron
            gives way last, whole or not at all, in the same way. Each box
            stands in the gap before it, so an empty one leaves no gap. */}
        <span className={`pointer-events-none ${inline && line !== 'none' ? '-ml-2 flex h-5 min-w-0 shrink-[999] flex-wrap overflow-hidden before:h-5 before:w-2.25 *:max-w-max *:grow *:basis-6' : 'contents'}`}>{words}</span>
        {/* The orb opens the run: said here by a chevron after the words,
            at their first line when they wrap. */}
        {inline ? <span className="pointer-events-none -ml-2 flex h-3 w-5.5 min-w-0 shrink flex-wrap overflow-hidden before:h-3 before:w-2.25"><OpenCue /></span> : sending ? <SendingWord /> : <OpenCue className={wraps ? `absolute top-3 ${hide ? 'right-9.5' : 'right-3'}` : ''} />}
        {resume && <span className="min-w-0 flex-1" />}
        {inline && <BarsRoom>{run?.bars && <LevelBars level={panel.handsFree.level} />}</BarsRoom>}
        {resume && (
          <Btn
            type="button"
            onPointerDown={ownPress}
            onClick={e => { e.stopPropagation(); void panel.resume() }}
            className="h-6 shrink-0 gap-1 rounded-full border-none bg-accent-subtle px-2.5 py-0 text-[12px] font-medium text-accent hover:bg-accent-subtle"
            {...carryAs('slot')}
            {...actAs('resume')}
            data-testid="desktop-agent-resume"
          >
            <Play size={10} fill="currentColor" aria-hidden="true" />
            {i18nT('desktopAgent.panel.resume')}
          </Btn>
        )}
        {inline && <VoiceStop panel={panel} />}
      </div>
      {voice && <VoiceBar panel={panel} row={voice} />}
      {/* No hand-off: the request field's unsent words (`panel.text`), and
          the hand-off would load the chat page over this window, as for the
          panel's other notices. Up to three lines, as the reply over it,
          the whole text its tooltip; the opened run shows it in full too. */}
      {ending && alert && (
        <div className="flex flex-col items-start gap-1.5 pr-3 pb-2 pl-18">
          <ErrorNotice variant="inline" message={alert} messageClassName="line-clamp-3" messageTooltip={alert} testId="desktop-agent-ending-error" />
          {panel.voiceNeedsSettings && alert === panel.voiceError && <VoiceWayOut panel={panel} />}
        </div>
      )}
      {ending && note && <div className="pr-3 pb-2 pl-18 text-[12px] text-muted" role="status" data-testid="desktop-agent-ending-note">{note}</div>}
      {kept && <KeptRow panel={panel} />}
      {hide && <HideTipLine panel={panel} />}
      {!orbless && <OrbButton label={i18nT('desktopAgent.panel.steps')} onPress={onOpen} act="open" expanded={false} orbRef={orbRef} testId="desktop-agent-mark" />}
      {/* At the first row's end by position, and after the orb in the order. */}
      {hide && <span className="absolute top-1.5 right-1.5"><HideButton panel={panel} /></span>}
    </div>
  )
}

export interface IslandHeadProps {
  panel: DesktopAgentPanel
  view: IslandViewState
  slot: OrbSlot
  status: string
  /** The status line says *status* too. */
  said: boolean
  stopping: boolean
  /** Pause or Resume (`PauseControl`). */
  control: ReactNode
  orbRef?: OrbRef
}

/** The opened run's head row: Stop or how the run ended in the slot, the
 *  status words, Pause or Resume, or New once the run is over, and the
 *  chevron pointing up; the orb (Steps, open) closes it, and is the whole row
 *  under those controls. The status line says the status words. */
export function IslandHead({ panel, view, slot, status, said, stopping, control, orbRef }: IslandHeadProps) {
  const { live } = panel
  const { run, kept } = faceRuling(faceState('opened', panel, { stopping }))
  return (
    <>
    <div className="relative isolate flex h-9 shrink-0 items-center gap-2 pr-3 pl-10" data-testid="desktop-agent-run-row">
      {buttonIn(run, 'stop') ? <StopButton panel={panel} busy={stopping} /> : <SlotGlyph slot={slot} />}
      {/* The status line says the same words, but not while it says Listening. */}
      <span className="pointer-events-none min-w-0 flex-1 truncate text-[13px] text-muted" aria-hidden={said || live || undefined} data-testid="desktop-agent-now">{status}</span>
      {(buttonIn(run, 'pause') || buttonIn(run, 'resume')) && control}
      {buttonIn(run, 'new') && <NewButton onNew={panel.startNew} />}
      <OpenCue open />
      <OrbButton label={i18nT('desktopAgent.panel.steps')} onPress={view.collapse} act="close" expanded wide orbRef={orbRef} testId="desktop-agent-collapse" />
    </div>
    {kept && <KeptRow panel={panel} />}
    </>
  )
}
