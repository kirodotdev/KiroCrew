import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import type { GraphBbox } from '../../../api/client/memory'
import { toScreen, type Size, type View } from './graphView'

/** What the tab tells the dim: the area a box selected, and each camera move. */
export type DimSink = { mark: (area: GraphBbox) => void; place: (view: View, size: Size) => void }
export const NO_DIM: DimSink = { mark: () => {}, place: () => {} }

/** How far what is not selected goes toward the canvas's own colour. The box
 *  selection lays it as a veil; a clicked memory paints it into the marks and
 *  links outside its kept set (clickFocus), so both dims look the same. */
export const SELECTION_DIM_SHARE = 0.55
const VEIL = 'absolute'
const VEIL_STYLE = { backgroundColor: `color-mix(in srgb, var(--bg-elevated) ${Math.round(SELECTION_DIM_SHARE * 100)}%, transparent)` }

/**
 * While a box selection stands, everything outside the selected area is dimmed,
 * so the memories that are selected are the ones still in full colour. Four
 * strips of the canvas's colour lie around the area (above, below, left,
 * right); no outline is drawn. The area is kept in the layout's coordinates and
 * the strips are placed again at each camera move, so they stay on the graph
 * through a pan or a zoom. The same for a mouse box and a touch box; nothing
 * fades in or out.
 */
export function SelectionDim({ sink, on, view, size }: {
  sink: React.MutableRefObject<DimSink>
  /** A selection stands (counted or being counted) and no new box is being drawn. */
  on: boolean
  view: React.MutableRefObject<View>
  size: React.MutableRefObject<Size>
}) {
  const [area, setArea] = useState<GraphBbox | null>(null)
  const areaRef = useRef(area)
  areaRef.current = area
  const strips = useRef<(HTMLDivElement | null)[]>([])
  const place = useCallback((v: View, s: Size) => {
    const a = areaRef.current, [above, below, left, right] = strips.current
    if (!a || !above || !below || !left || !right) return
    const p = toScreen(v, s, { x: a[0], y: a[1] }), q = toScreen(v, s, { x: a[2], y: a[3] })
    // Whole pixels, so the strips meet with no line between them.
    const x0 = Math.round(Math.min(p.x, q.x)), x1 = Math.round(Math.max(p.x, q.x)), y0 = Math.round(Math.min(p.y, q.y)), y1 = Math.round(Math.max(p.y, q.y))
    const px = (n: number) => `${Math.max(0, n)}px`
    above.style.height = px(y0)
    below.style.top = `${y1}px`
    for (const side of [left, right]) { side.style.top = `${y0}px`; side.style.height = px(y1 - y0) }
    left.style.width = px(x0)
    right.style.left = `${x1}px`
  }, [])
  useLayoutEffect(() => { sink.current = { mark: setArea, place }; return () => { sink.current = NO_DIM } }, [sink, place])
  useLayoutEffect(() => { place(view.current, size.current) })
  if (!on || !area) return null
  return <div data-testid="memory-graph-selection-dim">
    <div ref={el => { strips.current[0] = el }} className={`${VEIL} inset-x-0 top-0`} style={VEIL_STYLE} />
    <div ref={el => { strips.current[1] = el }} className={`${VEIL} inset-x-0 bottom-0`} style={VEIL_STYLE} />
    <div ref={el => { strips.current[2] = el }} className={`${VEIL} left-0`} style={VEIL_STYLE} />
    <div ref={el => { strips.current[3] = el }} className={`${VEIL} right-0`} style={VEIL_STYLE} />
  </div>
}
