import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'
import { select, zoom, zoomIdentity, type ZoomTransform } from 'd3'

import { silenceCosmosZoom } from '../pages/overview/memoryGraph/cosmosZoom'

const COSMOS = path.resolve(__dirname, '../../node_modules/@cosmos.gl/graph/dist/index.js')
const code = readFileSync(COSMOS, 'utf8')

/** cosmos.gl 3.6.0's d3-zoom filter, verbatim (pinned against the bundle below), with `enableZoom: false`. */
const COSMOS_FILTER = '(i) => !this.config.enableZoom && (i.type === "wheel" || i.type === "dblclick" || i.type === "touchend" || "touches" in i && i.touches.length > 1) ? !1 : (!i.ctrlKey || i.type === "wheel") && (i.button ?? 0) === 0'
const config = { enableZoom: false }
const cosmosFilter = (i: Event & { touches?: TouchList; button?: number; ctrlKey?: boolean }) =>
  !config.enableZoom && (i.type === 'wheel' || i.type === 'dblclick' || i.type === 'touchend' || ('touches' in i && (i.touches?.length ?? 0) > 1)) ? false : (!i.ctrlKey || i.type === 'wheel') && (i.button ?? 0) === 0

/** A canvas wired the way cosmos.gl wires it: d3-zoom's `zoom` event writes the drawn transform. */
function cosmosCanvas() {
  const canvas = document.createElement('canvas')
  document.body.appendChild(canvas)
  const drawn = { t: zoomIdentity as ZoomTransform, writes: 0 }
  const behavior = zoom<HTMLCanvasElement, undefined>().scaleExtent([1e-6, Infinity]).filter(cosmosFilter)
    .on('zoom', (e: { transform: ZoomTransform }) => { drawn.t = e.transform; drawn.writes++ })
  select(canvas).call(behavior)
  const graph = {
    zoomInstance: { behavior },
    // Like Graph.setViewTransform: the drawn transform only, never d3-zoom's own.
    setViewTransform: (v: { k: number; x: number; y: number }) => { drawn.t = zoomIdentity.translate(v.x, v.y).scale(v.k) },
  }
  return { canvas, drawn, graph }
}
function touch(canvas: HTMLElement, type: string, points: [number, number][], changed = points) {
  const list = (ps: [number, number][]) => ps.map(([x, y], i) => ({ identifier: i, clientX: x, clientY: y, pageX: x, pageY: y }))
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.defineProperties(event, { touches: { value: list(points) }, changedTouches: { value: list(changed) } })
  canvas.dispatchEvent(event)
}
const OURS = { k: 0.2545, x: 40, y: -30 }
function pan(canvas: HTMLElement, graph: { setViewTransform: (v: typeof OURS) => void }) {
  graph.setViewTransform(OURS)
  touch(canvas, 'touchstart', [[100, 100]])
  // The tab writes its own view each frame of the gesture too.
  for (const x of [110, 130, 160]) { touch(canvas, 'touchmove', [[x, 100]]); }
}

describe("cosmos.gl's own zoom on the memory graph", () => {
  it('pins the filter, the private handle and the view write this relies on', () => {
    expect(code).toContain(COSMOS_FILTER)
    expect(code).toContain('this.zoomInstance = new ')
    // setViewTransform applies the drawn transform and leaves d3-zoom's own state alone.
    expect(code).toMatch(/setViewTransform\(e, t\) \{[\s\S]{0,400}this\.zoomInstance\.applyEventTransform\(/)
  })

  it('without the fix, a one-finger touch pans from zoom 1 over the view the tab set', () => {
    const { canvas, drawn, graph } = cosmosCanvas()
    pan(canvas, graph)
    // The phone's reading: cosmosZoom 1.0000 while the tab's view is 0.2545.
    expect(drawn.writes).toBeGreaterThan(0)
    expect(drawn.t.k).toBe(1)
  })

  it('with the fix, touch and mouse leave the drawn transform equal to the tab view', () => {
    const { canvas, drawn, graph } = cosmosCanvas()
    silenceCosmosZoom(graph)
    pan(canvas, graph)
    touch(canvas, 'touchend', [], [[160, 100]])
    canvas.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: 50, clientY: 50, view: window }))
    window.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: 90, clientY: 80, view: window }))
    window.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 90, clientY: 80, view: window }))
    expect(drawn.writes).toBe(0)
    expect({ k: drawn.t.k, x: drawn.t.x, y: drawn.t.y }).toEqual(OURS)
  })

  it('leaves a graph without the handle alone', () => {
    expect(() => silenceCosmosZoom({})).not.toThrow()
  })
})
