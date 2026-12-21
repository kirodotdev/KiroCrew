/**
 * The Kiro ghost on the desktop agent's panel. Its pose is the panel's state at
 * a glance (`desktopAgentIsland.ts`); a new pose settles in with a short fade
 * and scale, and at work on the mark the ghost floats gently. Neither moves
 * under reduced motion.
 *
 * The art is one element on the panel's surface (`SurfaceGhost`), at the same
 * spot on every face, so it stays put while the surface changes around it.
 * Each face puts its own control in that spot, under the art:
 *
 * - on the input pill, room only;
 * - on the mark, a button that opens the island;
 * - on the opened island, a button that closes it back to the mark;
 * - on any face, for a short time after the hands-free session heard words it
 *   judged not meant for the agent, one button that takes them (`TakeHeard`):
 *   the ghost's spot and, beside it, Send and the kept words, quoted. The
 *   ghost gives one short pulse as that time begins.
 */
import { useEffect } from 'react'
import { motion, useAnimationControls } from 'framer-motion'
import { GHOST_POSE_URLS } from '../../components/GhostPoses'
import { Btn, IconButton } from '../../components/ui'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { i18nT } from '../../i18n/t'
import { GHOST_POSE, type GhostMood } from './desktopAgentIsland'
import { FOLLOW_UP_MS } from './handsFree'

/** The pose art for *mood*. Decorative: the status line says the same in words. */
function GhostArt({ mood, still, float, pulse }: { mood: GhostMood; still: boolean; float: boolean; pulse: number }) {
  const art = (
    <motion.img
      key={mood}
      src={GHOST_POSE_URLS[GHOST_POSE[mood]]}
      alt=""
      aria-hidden="true"
      draggable={false}
      className="size-7 select-none"
      data-testid="desktop-agent-ghost"
      data-mood={mood}
      initial={still ? false : { opacity: 0, scale: 0.85 }}
      animate={{ opacity: 1, scale: 1 }}
      transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
    />
  )
  // The float is the run's working indicator, so it lasts as long as the work.
  const floating = !float || still ? art : <span className="inline-flex animate-float motion-reduce:animate-none" data-testid="desktop-agent-ghost-float">{art}</span>
  return <GhostPulse pulse={pulse} still={still}>{floating}</GhostPulse>
}

/** One short pulse each time *pulse* counts up: a swell, or a dim under
 *  reduced motion. The art inside stays mounted. */
function GhostPulse({ pulse, still, children }: { pulse: number; still: boolean; children: React.ReactNode }) {
  const controls = useAnimationControls()
  useEffect(() => {
    if (!pulse) return
    void controls.start(still ? { opacity: [1, 0.4, 1] } : { scale: [1, 1.25, 1] }, { duration: 0.45, ease: 'easeInOut' })
  }, [pulse, still, controls])
  return (
    <motion.span className="inline-flex" animate={controls} data-testid="desktop-agent-ghost-pulse" data-pulse={pulse}>
      {children}
    </motion.span>
  )
}

/** The ghost's spot on every face: the leading 32 px box of the first row,
 *  10 px in from the left and centered in the row's 54 px. */
const GHOST_SPOT = 'size-8 shrink-0'

/** The take button's room for the ghost: 4 px more than the spot on each side,
 *  centered on it, so the art, a 28 px square, sits inside the button's rounded
 *  end. The negative margins keep the spot's 32 px in the layout, so the row
 *  around it neither grows nor shifts. */
const TAKE_SPOT = 'size-10 shrink-0'
const TAKE_ROOM = '-my-1 -ml-1 h-10'

/** The ghost on the surface, over each face's control in its spot. Clicks go
 *  through it to that control. *pulse* counts the pulses asked for; 0 is none. */
export function SurfaceGhost({ mood, still, float, pulse = 0 }: { mood: GhostMood; still: boolean; float: boolean; pulse?: number }) {
  return (
    <span aria-hidden="true" className={`pointer-events-none absolute top-2.75 left-2.5 z-10 inline-flex items-center justify-center ${GHOST_SPOT}`} data-testid="desktop-agent-ghost-spot">
      <GhostArt mood={mood} still={still} float={float} pulse={pulse} />
    </span>
  )
}

/** While words the session judged not meant for the agent are kept, the one
 *  control that takes them as meant for it, in the ghost's spot: the ghost's
 *  room, under its art and around it, a Not sent chip, and Send with the kept
 *  words, quoted, which are its name, so the press sends words the person can
 *  read. A line along its foot runs down over the `FOLLOW_UP_MS` the words
 *  are kept, starting again with each *round* (a new hold), and is left out
 *  under reduced motion. A long quote is cut short on screen and kept whole
 *  in the name and the native tooltip. Its press is its own, so the mark's
 *  capsule does not open under it. It takes the place of the face's own ghost
 *  control, and on the pill, of Send (`FieldRow`), so no row gains a control
 *  while it shows. */
export function TakeHeard({ words, round, onTake }: { words: string; round: number; onTake: () => void }) {
  const still = useReducedMotion()
  const name = i18nT('desktopAgent.panel.take_heard_words', { words })
  return (
    <Btn
      type="button"
      title={name}
      aria-label={name}
      onPointerDown={e => e.stopPropagation()}
      onClick={e => { e.stopPropagation(); onTake() }}
      className={`${TAKE_ROOM} relative min-w-0 shrink-0 gap-1 overflow-hidden whitespace-nowrap rounded-full border-transparent bg-accent/10 py-0 pr-3.5 pl-0 text-[12px] font-medium text-accent hover:border-transparent hover:bg-accent/15`}
      data-testid="desktop-agent-take-heard"
    >
      <span aria-hidden="true" className={TAKE_SPOT} />
      <span aria-hidden="true" className="shrink-0 rounded-full bg-bg-elevated px-1.5 text-[10px] leading-4 text-muted" data-testid="desktop-agent-take-heard-held">
        {i18nT('desktopAgent.panel.not_sent')}
      </span>
      <motion.span
        className="max-w-44 truncate"
        initial={still ? false : { opacity: 0, x: -4 }}
        animate={{ opacity: 1, x: 0 }}
        transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
        data-testid="desktop-agent-take-heard-words"
      >
        {name}
      </motion.span>
      {!still && (
        <motion.span
          key={round}
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-5 bottom-0.5 h-0.5 origin-left rounded-full bg-accent/40"
          initial={{ scaleX: 1 }}
          animate={{ scaleX: 0 }}
          transition={{ duration: FOLLOW_UP_MS / 1_000, ease: 'linear' }}
          data-testid="desktop-agent-take-heard-expiry"
        />
      )}
    </Btn>
  )
}

/** The input pill's spot for the ghost. */
export function PillGhost() {
  return <span aria-hidden="true" className={GHOST_SPOT} />
}

/** The mark's ghost: opens the island. */
export function MarkGhost({ onOpen }: { onOpen: () => void }) {
  return (
    <IconButton
      aria-label={i18nT('desktopAgent.panel.steps')}
      aria-expanded={false}
      onClick={onOpen}
      className={`inline-flex items-center justify-center rounded-full p-0 ${GHOST_SPOT}`}
      data-testid="desktop-agent-mark"
    />
  )
}

/** The opened island's ghost: closes it back to the mark. */
export function IslandGhost({ onClose }: { onClose: () => void }) {
  return (
    <IconButton
      aria-label={i18nT('desktopAgent.panel.steps')}
      aria-expanded={true}
      onClick={onClose}
      className={`inline-flex items-center justify-center rounded-lg p-0 ${GHOST_SPOT}`}
      data-testid="desktop-agent-collapse"
    />
  )
}
