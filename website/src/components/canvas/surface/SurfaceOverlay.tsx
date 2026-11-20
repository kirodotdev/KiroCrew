/**
 * What a surface draws over its canvas, placed from the editor's view so it pans
 * and zooms with the canvas and stays the same size on screen:
 *
 * - a pin at each open thread's point, as FigJam draws a comment; it opens the thread;
 * - above each section's top-right corner, clear of its title tag: a lock when
 *   agents may not change the section, and the status an agent set on it.
 */

import { Lock } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { SurfaceRecord } from '../../../api/client/surfaces'
import type { OverlayView } from '../CanvasEditor'
import type { Shape } from '../canvasModel'
import { FLOAT_SHADOW } from '../canvasPaint'
import { isProtected, statusBySection, threadPins } from './surfaceModel'

/** The dot colour for each known state; an unknown one is muted. */
const STATE_COLOUR: Record<string, string> = {
  running: 'var(--accent)',
  waiting: 'var(--warn)',
  blocked: 'var(--danger)',
  done: 'var(--ok)',
  failed: 'var(--danger)',
}

const KNOWN_STATES = new Set(Object.keys(STATE_COLOUR))

/** A pin's size on screen; its point is the bottom-left tip. */
const PIN = 28

interface Props {
  record: SurfaceRecord
  shapes: readonly Shape[]
  view: OverlayView
  /** The thread that is open beside the canvas, drawn as picked. */
  openThread?: string | null
  onOpenThread: (threadId: string, conversation: string) => void
}

export default function SurfaceOverlay({ record, shapes, view, openThread, onOpenThread }: Props) {
  const { t } = useTranslation()
  const status = statusBySection(record)
  return (
    <>
      {shapes.filter(s => s.kind === 'section').map(s => {
        const st = status.get(s.id)
        const locked = isProtected(record, s.id)
        if (!st && !locked) return null
        const b = view.place(s)
        const stateLabel = st && KNOWN_STATES.has(st.state) ? t(`components.canvasSurface.state_${st.state}`) : st?.state
        return (
          <div key={s.id} data-testid="surface-section-row" data-section-id={s.id}
            className="absolute flex items-center gap-1.5"
            style={{ left: b.x + b.w, top: b.y - 6, transform: 'translate(-100%, -100%)' }}>
            {locked && (
              <span data-testid="surface-lock" title={t('components.canvasSurface.protected_hint')} aria-label={t('components.canvasSurface.protected_hint')}
                className="flex h-6 w-6 items-center justify-center rounded-full bg-bg-elevated text-text" style={{ boxShadow: FLOAT_SHADOW }}>
                <Lock size={12} />
              </span>
            )}
            {st && (
              <span data-testid="surface-status" data-state={st.state}
                className="flex h-6 max-w-[240px] items-center gap-1.5 rounded-full bg-bg-elevated px-2.5 text-[11px] text-text" style={{ boxShadow: FLOAT_SHADOW }}>
                <span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={{ background: STATE_COLOUR[st.state] ?? 'var(--muted)' }} />
                <span className="font-medium">{stateLabel}</span>
                {st.label && <span className="truncate text-muted">{st.label}</span>}
              </span>
            )}
          </div>
        )
      })}
      {threadPins(record).map(({ thread, at }, i) => {
        const p = view.point(at)
        const picked = thread.id === openThread
        return (
          <button key={thread.id} type="button" data-testid="surface-thread-pin" data-thread-id={thread.id} data-canvas-ui
            className={`pointer-events-auto absolute flex items-center justify-center text-[12px] font-semibold ${picked ? 'bg-accent text-accent-fg' : 'bg-bg-elevated text-text'}`}
            style={{
              left: p.x, top: p.y - PIN, width: PIN, height: PIN,
              borderRadius: `${PIN / 2}px ${PIN / 2}px ${PIN / 2}px 2px`,
              border: '2px solid var(--accent)', boxShadow: FLOAT_SHADOW,
            }}
            title={t('components.canvasSurface.open_thread')}
            aria-label={t('components.canvasSurface.open_thread')}
            onPointerDown={e => e.stopPropagation()}
            onClick={() => onOpenThread(thread.id, thread.conversation)}>
            {i + 1}
          </button>
        )
      })}
    </>
  )
}
