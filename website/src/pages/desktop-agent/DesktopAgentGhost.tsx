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
 * - on the opened island, a button that closes it back to the mark.
 */
import { motion } from 'framer-motion'
import { GHOST_POSE_URLS } from '../../components/GhostPoses'
import { IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { GHOST_POSE, type GhostMood } from './desktopAgentIsland'

/** The pose art for *mood*. Decorative: the status line says the same in words. */
function GhostArt({ mood, still, float }: { mood: GhostMood; still: boolean; float: boolean }) {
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
  if (!float || still) return art
  return <span className="inline-flex animate-float motion-reduce:animate-none" data-testid="desktop-agent-ghost-float">{art}</span>
}

/** The ghost's spot on every face: the leading 32 px box of the first row,
 *  10 px in from the left and centered in the row's 54 px. */
const GHOST_SPOT = 'size-8 shrink-0'

/** The ghost on the surface, over each face's control in its spot. Clicks go
 *  through it to that control. */
export function SurfaceGhost({ mood, still, float }: { mood: GhostMood; still: boolean; float: boolean }) {
  return (
    <span aria-hidden="true" className={`pointer-events-none absolute top-2.75 left-2.5 z-10 inline-flex items-center justify-center ${GHOST_SPOT}`} data-testid="desktop-agent-ghost-spot">
      <GhostArt mood={mood} still={still} float={float} />
    </span>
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
