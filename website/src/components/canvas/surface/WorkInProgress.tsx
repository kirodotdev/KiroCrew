/**
 * What a Work board draws for the work going on on it, over the canvas:
 *
 * - a ring round each shape an agent set a status on (`{ shape: <id> }`): pulsing
 *   while it is being worked on, green once done, red when it failed, with the state
 *   in a chip at its top-right corner;
 * - one caption for the work going on now: the agent's mark beside the spot it is
 *   working on, with what it is doing in its own words. It is one element that moves
 *   from spot to spot as the work moves on, never a new one per spot.
 *
 * Placed from the editor's view, so it pans and zooms with the canvas and stays the
 * same size on screen. Motion stops for a person who asked for less of it.
 */

import { motion, useReducedMotion } from 'framer-motion'
import { useTranslation } from 'react-i18next'
import type { SurfaceRecord, SurfaceStatus } from '../../../api/client/surfaces'
import { KiroGhostMark } from '../../KiroGhostMark'
import type { OverlayView } from '../CanvasEditor'
import type { Shape } from '../canvasModel'
import { FLOAT_SHADOW } from '../canvasPaint'
import { statusByShape, workingNow } from './surfaceModel'

/** A ring's colour for each state; an unknown one is muted. */
const RING: Record<string, string> = {
  running: 'var(--accent)',
  waiting: 'var(--warn)',
  blocked: 'var(--danger)',
  done: 'var(--ok)',
  failed: 'var(--danger)',
}
const KNOWN = new Set(Object.keys(RING))
/** How far outside its shape a ring sits, in screen pixels. */
const RING_GAP = 6

function Ring({ box, status }: { box: { x: number; y: number; w: number; h: number }; status: SurfaceStatus }) {
  const { t } = useTranslation()
  const still = useReducedMotion()
  const colour = RING[status.state] ?? 'var(--muted)'
  const live = status.state === 'running' && !still
  const label = KNOWN.has(status.state) ? t(`components.canvasSurface.state_${status.state}`) : status.state
  return (
    <div data-testid="work-ring" data-state={status.state} className="absolute"
      style={{ left: box.x - RING_GAP, top: box.y - RING_GAP, width: box.w + RING_GAP * 2, height: box.h + RING_GAP * 2 }}>
      <motion.div className="absolute inset-0 rounded-md"
        style={{ border: `2px solid ${colour}`, boxShadow: `0 0 14px 2px color-mix(in srgb, ${colour} 40%, transparent)` }}
        animate={live ? { opacity: [1, 0.35, 1] } : { opacity: 1 }}
        transition={live ? { duration: 1.6, repeat: Infinity, ease: 'easeInOut' } : { duration: 0.2 }} />
      <span className="absolute flex h-5 items-center gap-1 rounded-full bg-bg-elevated px-2 text-[11px] font-medium text-text"
        style={{ right: -4, top: -12, boxShadow: FLOAT_SHADOW }}>
        <span aria-hidden className="h-1.5 w-1.5 rounded-full" style={{ background: colour }} />
        {label}
      </span>
    </div>
  )
}

export default function WorkInProgress({ record, shapes, view }: { record: SurfaceRecord; shapes: readonly Shape[]; view: OverlayView }) {
  const still = useReducedMotion()
  const byId = new Map(shapes.map(s => [s.id, s]))
  const rings = [...statusByShape(record)].flatMap(([id, st]) => {
    const s = byId.get(id)
    return s ? [{ id, st, box: view.place(s) }] : []
  })
  const now = workingNow(record, shapes)
  const spot = now ? byId.get(now.id) : undefined
  const at = spot ? view.place(spot) : null
  return (
    <>
      {rings.map(r => <Ring key={r.id} box={r.box} status={r.st} />)}
      {now && at && (
        <motion.div data-testid="work-caption" data-spot={now.id} role="status" aria-live="polite"
          className="absolute flex max-w-[300px] items-start gap-1.5"
          initial={false}
          animate={{ x: at.x + at.w + 10, y: at.y + at.h - 4 }}
          transition={still ? { duration: 0 } : { type: 'spring', stiffness: 260, damping: 30 }}
          style={{ left: 0, top: 0 }}>
          <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-bg-elevated" style={{ boxShadow: FLOAT_SHADOW }}>
            <KiroGhostMark size={14} />
          </span>
          {now.status.label && (
            <span className="rounded-lg rounded-tl-sm bg-accent px-2.5 py-1 text-[12px] leading-snug text-accent-fg" style={{ boxShadow: FLOAT_SHADOW }}>
              {now.status.label}
            </span>
          )}
        </motion.div>
      )}
    </>
  )
}
