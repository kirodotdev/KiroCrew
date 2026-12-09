/**
 * An embed shape in world space: a live view of an artifact or a Bot's Dashboard.
 * Like an image, the shape holds only a pointer (`file`); the host page that owns
 * the canvas says what the pointer shows, through `render`, so the editor knows
 * nothing about artifacts or dashboards.
 *
 * Until it is entered, a cover lies over the view: a press selects and moves the
 * card as it would any shape, and nothing inside takes it. A double-click enters
 * it (the editor sets `entered`), and the view then takes the pointer and the wheel;
 * Escape or a press outside leaves.
 */
import { Plug } from 'lucide-react'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import type { Shape } from './canvasModel'

/** What a host draws for an embed's pointer. `live` is false when the card is drawn
 *  too small to read, so a host can skip its live frame. */
export type EmbedRenderer = (file: string, opts: { live: boolean }) => ReactNode

/** Below this zoom a live view is too small to read, and only the card is drawn. */
export const EMBED_LIVE_ZOOM = 0.3

export default function CanvasEmbed({ shape: s, render, entered, zoom }: {
  shape: Shape
  render?: EmbedRenderer
  entered: boolean
  zoom: number
}) {
  const { t } = useTranslation()
  const box = { position: 'absolute' as const, left: s.x, top: s.y, width: s.w, height: s.h }
  const body = render?.(s.file ?? '', { live: zoom >= EMBED_LIVE_ZOOM })
  return (
    <div data-shape-id={s.id} data-testid="canvas-shape" data-kind="embed" style={box}
      // Entered, the view is the canvas's own UI: presses inside it are not board gestures.
      {...(entered ? { 'data-canvas-ui': true } : {})}
      onWheel={entered ? e => e.stopPropagation() : undefined}
      className={`overflow-hidden rounded-xl border bg-card text-card-fg ${entered ? 'border-accent ring-2 ring-accent' : 'border-border'}`}>
      {body ?? (
        <div data-testid="canvas-embed-unavailable" className="flex h-full w-full flex-col items-center justify-center gap-1 p-3 text-center text-muted">
          <Plug size={20} aria-hidden />
          <span className="max-w-full truncate text-xs font-medium text-text">{s.file}</span>
          <span className="text-xs">{t('components.canvas.embed_unavailable')}</span>
        </div>
      )}
      {!entered && <div data-testid="canvas-embed-cover" className="absolute inset-0" aria-hidden />}
    </div>
  )
}
