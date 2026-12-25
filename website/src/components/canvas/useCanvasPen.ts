/**
 * The pen: drawing a freehand stroke, and selecting, moving, restyling and
 * deleting one. A stroke is selected on its own, as a line is, never together
 * with shapes; selecting a shape or a line lets it go.
 */
import { useEffect, useState, type MutableRefObject } from 'react'

import { newId, type Canvas, type Pt, type Stroke } from './canvasModel'
import { canHoldStrokes, roundPt, shiftedStroke } from './canvasStrokes'

/** Screen px the pointer moves before it adds a point: closer points add nothing the smoothing would show. */
const MIN_STEP = 2
/** Screen px a press on a stroke travels before it moves the stroke rather than only selecting it. */
const MOVE_SLOP = 3

type PenDrag =
  | { kind: 'draw'; points: Pt[] }
  | { kind: 'move'; id: string; start: Pt; snapshot: Canvas; moved: boolean }

export function useCanvasPen({ canvas, canvasRef, viewRef, toWorld, onChange, commit, othersSelected, readOnly, epoch }: {
  canvas: Canvas
  canvasRef: MutableRefObject<Canvas>
  viewRef: MutableRefObject<{ zoom: number }>
  toWorld: (clientX: number, clientY: number) => Pt
  onChange: (next: Canvas) => void
  commit: (next: Canvas, before?: Canvas) => void
  /** Whether a shape or a line is selected, which ends a stroke's selection. */
  othersSelected: boolean
  readOnly: boolean
  epoch: number
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [drag, setDrag] = useState<PenDrag | null>(null)
  if (selectedId && (othersSelected || readOnly)) setSelectedId(null)
  const selected = selectedId ? canvas.strokes?.find(s => s.id === selectedId) : undefined

  // A canvas replaced from outside ends a gesture that holds a copy of the old one.
  useEffect(() => { setDrag(null) }, [epoch])

  useEffect(() => {
    if (!drag) return
    const move = (e: PointerEvent) => {
      const p = toWorld(e.clientX, e.clientY)
      if (drag.kind === 'draw') {
        const last = drag.points[drag.points.length - 1]
        if (Math.hypot(p.x - last.x, p.y - last.y) * viewRef.current.zoom < MIN_STEP) return
        setDrag({ kind: 'draw', points: [...drag.points, roundPt(p)] })
        return
      }
      const dx = Math.round(p.x - drag.start.x)
      const dy = Math.round(p.y - drag.start.y)
      if (!drag.moved && Math.hypot(dx, dy) * viewRef.current.zoom < MOVE_SLOP) return
      drag.moved = true
      const from = drag.snapshot.strokes?.find(s => s.id === drag.id)
      const b = canvasRef.current
      if (from) onChange({ ...b, strokes: (b.strokes ?? []).map(s => (s.id === drag.id ? shiftedStroke(from, dx, dy) : s)) })
    }
    const up = () => {
      const b = canvasRef.current
      // A press that never travelled draws nothing, as a click with the line tool does.
      if (drag.kind === 'draw' && drag.points.length > 1) commit({ ...b, strokes: [...(b.strokes ?? []), { id: newId('p'), points: drag.points }] })
      else if (drag.kind === 'move' && drag.moved) commit(b, drag.snapshot)
      setDrag(null)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    return () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up) }
  }, [drag, toWorld, viewRef, canvasRef, onChange, commit])

  /**
   * A press on the canvas at *at*: with the pen it starts a stroke anywhere; with
   * the select tool, on a stroke, it selects that stroke and may move it. True when
   * the pen took the press; any other press lets the selected stroke go.
   */
  const press = (target: Element, at: Pt, tool: string, doc: Canvas): boolean => {
    const id = tool === 'select' ? target.closest<SVGElement>('[data-stroke-id]')?.dataset.strokeId : undefined
    setSelectedId(id ?? null)
    const draw = tool === 'pen' && canHoldStrokes(doc)
    if (draw) setDrag({ kind: 'draw', points: [roundPt(at)] })
    else if (id) setDrag({ kind: 'move', id, start: at, snapshot: doc, moved: false })
    return draw || !!id
  }

  /** A change to the selected stroke's look, as one undo step. */
  const restyle = (patch: Partial<Pick<Stroke, 'color' | 'weight'>>) => {
    const b = canvasRef.current
    if (selectedId) commit({ ...b, strokes: (b.strokes ?? []).map(s => (s.id === selectedId ? { ...s, ...patch } : s)) })
  }

  /** Deletes the selected stroke; false when none is selected. */
  const remove = (): boolean => {
    if (!selected) return false
    const b = canvasRef.current
    commit({ ...b, strokes: (b.strokes ?? []).filter(s => s.id !== selected.id) })
    setSelectedId(null)
    return true
  }

  return {
    selected,
    /** The points of the stroke being drawn, or null. */
    drawing: drag?.kind === 'draw' ? drag.points : null,
    dragging: drag !== null,
    press, restyle, remove,
    deselect: () => setSelectedId(null),
  }
}
