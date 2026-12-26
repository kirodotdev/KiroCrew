/**
 * The pen strokes in the canvas's world SVG, over the shapes and under the lines,
 * plus the stroke being drawn. A stroke is grabbed by a wide transparent path, as
 * a line is, so a thin one stays easy to pick.
 */
import { CONN_INK, type Pt, type Stroke } from './canvasModel'
import { strokeColor, strokePath, strokeWidth } from './canvasStrokes'

export default function StrokeLayer({ strokes, selected, drawing, zoom, interactive }: {
  strokes: Stroke[]
  selected?: string
  drawing: Pt[] | null
  zoom: number
  /** Whether a press on a stroke picks it: only with the select tool, never read-only. */
  interactive: boolean
}) {
  return (
    <>
      {strokes.map(s => {
        const d = strokePath(s.points)
        const w = strokeWidth(s)
        return (
          <g key={s.id} data-stroke-id={s.id} data-testid="canvas-stroke">
            <path d={d} fill="none" stroke="transparent" strokeWidth={Math.max(w, 14 / zoom)} strokeLinecap="round" strokeLinejoin="round"
              style={{ pointerEvents: interactive ? 'stroke' : 'none', cursor: 'pointer' }} />
            {selected === s.id && <path d={d} fill="none" stroke="var(--accent)" strokeOpacity={0.25} strokeWidth={w + 6} strokeLinecap="round" strokeLinejoin="round" style={{ pointerEvents: 'none' }} />}
            <path d={d} fill="none" stroke={strokeColor(s)} strokeWidth={w} strokeLinecap="round" strokeLinejoin="round" style={{ pointerEvents: 'none' }} />
          </g>
        )
      })}
      {drawing && (
        <path d={strokePath(drawing)} data-testid="canvas-stroke-draft" fill="none" stroke={CONN_INK} strokeWidth={strokeWidth({})}
          strokeLinecap="round" strokeLinejoin="round" style={{ pointerEvents: 'none' }} />
      )}
    </>
  )
}
