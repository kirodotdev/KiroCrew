/**
 * The mark a live run shows at the top center of the desktop agent's panel, and
 * the Stop both it and the opened island carry.
 *
 * The whole capsule opens the island: a press anywhere on it, its ghost, its
 * word, its caption or the room between them, opens it on the release, when the
 * press began on the capsule (`useCapsulePress`), wherever the release lands.
 * Not on `click`: the browser drops a click when what is under the pointer
 * changed between the press and the release (a caption that came, went or
 * grew, a word that changed), and the capsule changes as the run goes. Stop,
 * Resume and the Send control for kept words take their own presses; a press on the capsule
 * only ever opens it.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, type PointerEvent as ReactPointerEvent } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Play, Square } from 'lucide-react'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import { markWordKey, type GhostMood } from './desktopAgentIsland'
import { MarkGhost, TakeHeard } from './DesktopAgentGhost'
import type { IslandViewState } from './useIslandView'

/** A press that a control inside the capsule takes for itself: it never opens the island. */
const ownPress = (e: ReactPointerEvent) => e.stopPropagation()

/** Stop: the danger color, and one stop request per press. Its name is what a
 *  press does; the status line says Stopping. */
export function StopButton({ panel, small = false }: { panel: DesktopAgentPanel; small?: boolean }) {
  return (
    <Btn
      danger
      onPointerDown={ownPress}
      onClick={e => { e.stopPropagation(); void panel.stop() }}
      aria-label={i18nT('desktopAgent.panel.stop')}
      className={`${small ? 'size-6 rounded-full' : 'size-8 rounded-lg'} shrink-0 justify-center p-0`}
      data-testid="desktop-agent-stop"
    >
      <Square size={small ? 9 : 12} fill="currentColor" aria-hidden="true" />
    </Btn>
  )
}

/** A press the capsule takes: on the capsule, or on the still copy of it the
 *  surface shows while the capsule changes face (`DesktopAgentSurface`'s
 *  `coverPress`). */
export interface CapsulePress {
  onPointerDown: (e: ReactPointerEvent<Element>) => void
}

/** Opens on the release of a primary press that began on the capsule, wherever
 *  the release lands: the document hears it, so it still opens when the caption
 *  under the pointer left, or the capsule changed to another face, before the
 *  release. A cancelled press opens nothing, and a newer press replaces one
 *  still held. */
export function useCapsulePress(open: () => void): CapsulePress {
  const opener = useRef(open)
  useLayoutEffect(() => { opener.current = open }, [open])
  /** Ends the press still held, or null. */
  const held = useRef<(() => void) | null>(null)
  useEffect(() => () => { held.current?.() }, [])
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

/** One row with the ghost (the keyboard's way to open the island), the run's
 *  state word and Stop (and Resume while paused), and under it a caption with
 *  the newest step's words or, once the run ends, its reply. */
export function Mark({ panel, view, mood, still, press }: { panel: DesktopAgentPanel; view: IslandViewState; mood: GhostMood; still: boolean; press: CapsulePress }) {
  const { live, run } = panel
  const word = i18nT(markWordKey(mood, live, view.ending))
  return (
    // The ghost is the capsule's keyboard twin; the capsule takes the pointer's presses.
    <div
      className="flex cursor-pointer flex-col"
      onPointerDown={press.onPointerDown}
      data-testid="desktop-agent-mark-face"
      data-ending={view.ending ?? ''}
      data-fading={view.fading ? 'true' : 'false'}
    >
      <div className={`flex h-13.5 items-center gap-1.5 pl-2.5 ${live ? 'pr-3.5' : 'pr-4'}`}>
        {panel.handsFree.holding ? <TakeHeard words={panel.handsFree.heard ?? ''} round={panel.handsFree.pulse} onTake={() => { panel.handsFree.takeHeard() }} /> : <MarkGhost onOpen={view.expand} />}
        <div className="flex items-center gap-1" data-testid="desktop-agent-chip">
          {/* The status line says the word. */}
          <div aria-hidden="true" className="py-0.5 pr-1 text-[13px] font-medium text-text" data-testid="desktop-agent-chip-word">
            {word}
          </div>
          {live && run === 'paused' && (
            <IconButton
              aria-label={i18nT('desktopAgent.panel.resume')}
              onPointerDown={ownPress}
              onClick={e => { e.stopPropagation(); void panel.resume() }}
              className="inline-flex size-6 shrink-0 items-center justify-center rounded-full p-0"
              data-testid="desktop-agent-resume"
            >
              <Play size={11} fill="currentColor" aria-hidden="true" />
            </IconButton>
          )}
          {live && <StopButton panel={panel} small />}
        </div>
      </div>
      <div aria-live="polite">
        <AnimatePresence initial={false}>
          {view.caption && (
            <motion.div
              key="caption"
              initial={still ? false : { opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={still ? { opacity: 0, transition: { duration: 0 } } : { opacity: 0 }}
              transition={{ duration: 0.2 }}
            >
              {/* The box's room is outside the clamp, so no part of a third line shows in it. */}
              <div className="-mt-1 max-w-[min(20rem,var(--da-room-w,20rem))] px-4 pb-3">
                <div className="line-clamp-2 text-[13px] leading-snug text-text" data-testid="desktop-agent-caption">
                  {view.caption}
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  )
}
