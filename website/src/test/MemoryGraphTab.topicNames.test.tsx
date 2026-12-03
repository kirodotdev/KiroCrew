import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

// Install before importing Motion, which captures requestAnimationFrame once.
// The queue also owns frames scheduled before a test takes control.
const animationFrames = vi.hoisted(() => {
  const request = window.requestAnimationFrame.bind(window)
  const cancel = window.cancelAnimationFrame.bind(window)
  const pending = new Map<number, { cb: FrameRequestCallback; native?: number }>()
  let controlled = false, id = 0
  window.requestAnimationFrame = cb => {
    const key = ++id
    const entry: { cb: FrameRequestCallback; native?: number } = { cb }
    pending.set(key, entry)
    if (!controlled) entry.native = request(now => { pending.delete(key); cb(now) })
    return key
  }
  window.cancelAnimationFrame = key => {
    const entry = pending.get(key)
    if (entry?.native !== undefined) cancel(entry.native)
    pending.delete(key)
  }
  return {
    takeControl() {
      controlled = true
      for (const entry of pending.values()) if (entry.native !== undefined) cancel(entry.native)
    },
    step(now: number) {
      const callbacks = [...pending.values()]
      pending.clear()
      for (const { cb } of callbacks) cb(now)
    },
    restore() { window.requestAnimationFrame = request; window.cancelAnimationFrame = cancel },
    release() {
      controlled = false
      const callbacks = [...pending.values()]
      pending.clear()
      for (const { cb } of callbacks) window.requestAnimationFrame(cb)
    },
  }
})
afterAll(() => animationFrames.restore())

// cosmos.gl draws with WebGL, which the test DOM lacks: a stand-in records what
// the tab asks it to draw and lets a test fire its callbacks.
type Config = Record<string, unknown> & {
  onPointClick?: (i: number) => void
  onPointMouseOver?: (i: number) => void
}
const cosmos = vi.hoisted(() => {
  const instances: FakeGraph[] = []
  const state = { failNext: false, deviceFails: false }
  class FakeGraph {
    config: Config
    positions = new Float32Array()
    colors = new Float32Array()
    renders: (number | undefined)[] = []
    ready: Promise<void>
    constructor(_el: HTMLElement, config: Config) {
      if (state.failNext) { state.failNext = false; throw new Error('no WebGL') }
      this.config = { ...config }; instances.push(this)
      this.ready = state.deviceFails ? Promise.reject(new Error('no WebGL device')) : Promise.resolve()
    }
    drawnCounts: number[] = []
    positionHistory: Float32Array[] = []
    setPointPositions(p: Float32Array) { this.positions = p; this.drawnCounts.push(p.length / 2); this.positionHistory.push(p); this.staged = true }
    colorUploads = 0
    colorHistory: Float32Array[] = []
    sizes = new Float32Array()
    sizeUploads = 0
    setPointColors(c: Float32Array) { this.colors = c; this.colorUploads++; this.colorHistory.push(c); this.staged = true }
    setPointSizes(s: Float32Array) { this.sizes = s; this.sizeUploads++; this.staged = true }
    shapes = new Float32Array()
    setPointShapes(s: Float32Array) { this.shapes = s }
    links = new Float32Array()
    linkColors = new Float32Array()
    setLinks(l: Float32Array) { this.links = l }
    setLinkColors(c: Float32Array) { this.linkColors = c; this.staged = true }
    setLinkWidths() {}
    imageIndices = new Float32Array()
    imageSizes = new Float32Array()
    activityUploads = 0
    setPointActivity(at: Float32Array, strength: Float32Array) {
      // The patched cosmos setter refuses activity for a different point count.
      if (at.length !== this.positions.length / 2) return
      this.imageIndices = at; this.imageSizes = strength; this.activityUploads++
    }
    setPointImageIndices(a: Float32Array) { this.imageIndices = a }
    setPointImageSizes(a: Float32Array) { this.imageSizes = a }
    oneFrames = 0
    renderOneFrame() { this.oneFrames++ }
    setConfigPartial(c: Config) { Object.assign(this.config, c) }
    /** cosmos.gl draws after each change; the patched draw then calls kcAfterDraw. */
    drew() { (this.config.kcAfterDraw as (() => void) | undefined)?.() }
    /** As cosmos.gl does: a render with a duration starts a motion that ends on the first frame past it; a render with
     *  something staged ends one running; destroy() drops it with no signal. */
    motion: { at: number; ms: number } | null = null
    staged = false
    frame = 0
    end(interrupted: boolean) { this.motion = null; (this.config.onTransitionEnd as ((i: boolean) => void) | undefined)?.(interrupted) }
    step = () => { if (this.motion) { if (performance.now() - this.motion.at >= this.motion.ms) this.end(false); else this.frame = requestAnimationFrame(this.step) } }
    render(_alpha?: number, duration?: number) {
      this.renders.push(duration)
      if (this.motion && this.staged) this.end(true)
      if (duration && this.staged) { this.motion = { at: performance.now(), ms: duration }; (this.config.onTransitionStart as (() => void) | undefined)?.(); this.frame = requestAnimationFrame(this.step) }
      this.staged = false
      this.drew()
    }
    transforms = 0
    view = { k: 0, x: 0, y: 0 }
    ks: number[] = []
    setViewTransform(t: { k: number; x: number; y: number }) { this.transforms++; this.view = t; this.ks.push(t.k); this.drew() }
    /** cosmos.gl's own d3-zoom; `accept` is the filter the tab left on it. */
    zoomInstance = { behavior: { accept: null as null | (() => boolean), filter(f: () => boolean) { this.accept = f } } }
    destroy() { cancelAnimationFrame(this.frame); this.motion = null }
  }
  return { instances, FakeGraph, set failNext(v: boolean) { state.failNext = v }, set deviceFails(v: boolean) { state.deviceFails = v } }
})
type FakeGraph = InstanceType<typeof cosmos.FakeGraph>
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))

vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(),
    memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
    memoryEditPreview: vi.fn(), memoryEditApply: vi.fn(),
  },
}))
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

import { api } from '../api/client'
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'

const node = (id: string, kind: 'episode' | 'fact' | 'lesson', x: number, y: number, weight = 1) => ({
  id, kind, x, y, cluster: 0, weight, label: `${id} text`, ref: `${id.padEnd(10, '0')}`.slice(0, 10),
  record: { kind: kind === 'lesson' ? 'directive' : kind, id },
})
const NODES = [node('aa', 'fact', -50, 0), node('bb', 'lesson', 50, 0), node('cc', 'episode', 0, 40, 0.1)]
const overview = (count = 3) => ({
  status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r: 60, count, label: 'topic' }],
  // The kind totals hold the cluster's count, so a big cluster is a big store.
  totals: count === 3 ? { fact: 1, lesson: 1, episode: 1 } : { fact: count }, bounds: [-60, -60, 60, 60],
})

function renderTab(jump = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryJumpContext.Provider value={jump}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>)
  return jump
}
const graph = () => cosmos.instances.at(-1)!
/**
 * Ceiling for a wait that crosses the canvas's lazy boundary: the overview
 * query resolves, the canvas effect commits, `import('@cosmos.gl/graph')`
 * resolves (the mocked module, still a dynamic import), and the graph is built.
 * A loaded coverage worker can take longer than RTL's default second for that.
 */
const LAZY_INIT = { timeout: 5000 }
/** The canvas once the visible nodes are drawn. */
async function drawn(n = NODES.length) {
  await waitFor(() => expect(graph().positions.length).toBe(n * 2), LAZY_INIT)
  return graph()
}
/** Installed after the async draw barrier: timers and camera frames share one
 * clock, but a frame runs only when the test explicitly delivers it. */
function cameraClock() {
  const start = performance.now()
  animationFrames.takeControl()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  vi.advanceTimersByTime(start + 1000)
  onTestFinished(() => { vi.useRealTimers(); animationFrames.release() })
  act(() => animationFrames.step(performance.now()))
  return {
    async frame(ms: number) {
      await act(async () => {
        vi.advanceTimersByTime(ms)
        animationFrames.step(performance.now())
      })
    },
    async settle() { await act(async () => { vi.advanceTimersByTime(125); animationFrames.step(performance.now()) }) },
  }
}
beforeEach(() => {
  vi.clearAllMocks()
  cosmos.instances.length = 0
  motion.reduced = false
  cosmos.deviceFails = false
  vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview() as never)
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
  vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 0 } as never)
})
/** Zoom in with the + key `times` times. */
async function zoomIn(g: FakeGraph, times: number) {
  const canvas = screen.getByTestId('memory-graph-canvas')
  for (let i = 0; i < times; i++) {
    const k = g.view.k
    fireEvent.keyDown(canvas, { key: '+' })
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k))
  }
}
const finger = (type: string, target: EventTarget, x: number, y: number) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y })
  Object.assign(event, { pointerId: 7, pointerType: 'touch' })
  act(() => { target.dispatchEvent(event) })
}
/** Drag one finger by (dx, dy) in six moves, lift it, and let the settle and its fades run. */
async function pan(clock: ReturnType<typeof cameraClock>, dx: number, dy: number) {
  finger('pointerdown', screen.getByTestId('memory-graph-canvas'), 400, 210)
  for (let i = 1; i <= 6; i++) { finger('pointermove', window, 400 + (dx * i) / 6, 210 + (dy * i) / 6); await clock.frame(16) }
  finger('pointerup', window, 400 + dx, 210 + dy)
  await clock.settle()
  for (let i = 0; i < 30; i++) await clock.frame(16)
}
/** Long enough that no memory title fits, so the memories view names its topics. */
const LONG = 'word '.repeat(80)
type Row = ReturnType<typeof node>
const mem = (id: string, cluster: number, x: number, y: number): Row => ({ ...node(id, 'episode', x, y), cluster, label: LONG })
function serve(nodes: Row[], clusters: { id: number; x: number; y: number; r: number; count: number; label: string }[]) {
  vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(nodes.length), clusters } as never)
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes, cursor: null } as never)
}
// The canvas size the tab falls back to in jsdom, and cosmos.gl's layout origin.
const W = 800, H = 420, O = 2048
/** A layout point on screen under the canvas's camera now. */
const onScreen = (g: FakeGraph, p: { x: number; y: number }) => {
  const { k, x, y } = g.view
  const cx = (W / 2 - x + k * O - (k * W) / 2) / k, cy = (y - H / 2 + k * O + (k * H) / 2) / k
  return { x: W / 2 + (p.x - cx) * k, y: H / 2 - (p.y - cy) * k }
}
/** The names that show now (not fading out, not hidden at the edge). */
const names = () => ([...screen.getByTestId('memory-graph-labels').children] as HTMLElement[])
  .filter(el => Number(el.style.opacity || 1) > 0.99 && el.style.filter !== 'opacity(0)')
/** The point a name stands on: its box centre, moved with the camera since it was placed. */
const standsAt = (el: HTMLElement) => {
  const [dx, dy] = (el.style.translate || '0 0').split(' ').map(parseFloat)
  return { x: parseFloat(el.style.left) + parseFloat(el.style.width) / 2 + (dx || 0), y: parseFloat(el.style.top) + parseFloat(el.style.height) / 2 + (dy || 0) }
}
/** The memories a name stands on (within half a pixel). */
const under = (g: FakeGraph, el: HTMLElement, nodes: Row[]) => nodes.filter(n => {
  const p = onScreen(g, n), s = standsAt(el)
  return Math.hypot(p.x - s.x, p.y - s.y) < 0.5
}).map(n => n.id)

const topic = (id: number, x: number, y: number, label: string, count = 1, r = 20) => ({ id, x, y, r, count, label })
/** Runs 30 frames: a name fades part way in some frame, or under reduced motion in none. */
async function fades(clock: ReturnType<typeof cameraClock>, reduced: boolean) {
  let partWay = false
  for (let i = 0; i < 30; i++) {
    await clock.frame(16)
    for (const el of screen.getByTestId('memory-graph-labels').children) if (!['', '0', '1'].includes((el as HTMLElement).style.opacity)) partWay = true
  }
  expect(partWay).toBe(!reduced)
}

describe('topic names in the memories view', () => {
  it('names in a dense view only the topics with a memory on screen, each on a drawn memory of its own', async () => {
    // alpha: 320 memories left of its centre; beta: its centre on screen, its one memory far off; gamma: two memories beside its centre.
    const alpha = Array.from({ length: 320 }, (_, i) => mem(`a${i}`, 0, -60 + (i % 20), -8 + Math.floor(i / 20)))
    const nodes = [...alpha, mem('b0', 1, 3000, 0), mem('g0', 2, 50, -20), mem('g1', 2, 60, -25)]
    serve(nodes, [topic(0, 0, 0, 'alpha', 320), topic(1, 40, 30, 'beta'), topic(2, 80, -40, 'gamma', 2)])
    renderTab()
    const g = await drawn(nodes.length)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const shown = names()
    expect(shown.map(el => el.textContent).sort()).toEqual(['alpha', 'gamma'])
    const cluster = new Map(nodes.map(n => [n.id, n.cluster]))
    for (const el of shown) {
      const on = under(g, el, nodes)
      expect(on).toHaveLength(1)
      expect(cluster.get(on[0])).toBe(el.textContent === 'alpha' ? 0 : 2)
    }
  })

  it('stands a topic name on its memory nearest the centre', async () => {
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 55, 0), mem('cc', 0, 0, 40)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60)])
    renderTab()
    const g = await drawn(3)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    expect(names().map(el => under(g, el, nodes))).toEqual([['cc']])
  })

  it('keeps a name on the memory it stands on when a nearer memory of its topic comes on screen', async () => {
    // At the fitted camera 'near' is just past the right edge; a pan to the left brings it in beside 'old'.
    const nodes = [mem('old', 0, 100, 0), mem('near', 0, 138, 0)]
    serve(nodes, [topic(0, 120, 0, 'topic', 2)])
    renderTab()
    const g = await drawn(2)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    expect(onScreen(g, nodes[1]).x).toBeGreaterThan(W)
    expect(names().map(el => under(g, el, nodes))).toEqual([['old']])
    await pan(clock, -40, 0)
    expect(onScreen(g, nodes[1]).x).toBeLessThan(W - 20)
    expect(names().map(el => under(g, el, nodes))).toEqual([['old']])
  })

  it.each([false, true])('moves a name whose memory leaves the screen to another one as a new element, and keeps its element otherwise (reduced %s)', async reduced => {
    motion.reduced = reduced
    const nodes = [mem('aa', 0, -100, 0), mem('dd', 0, -40, 0)]
    serve(nodes, [topic(0, -80, 0, 'topic', 2)])
    renderTab()
    const g = await drawn(2)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const [first] = names()
    expect(under(g, first, nodes)).toEqual(['aa'])
    // A small pan keeps the memory on screen: the same element, still on it.
    await pan(clock, 15, 0)
    expect(names()).toEqual([first])
    expect(under(g, first, nodes)).toEqual(['aa'])
    // A long one carries it off: the name stands on the other memory, in a new element.
    finger('pointerdown', screen.getByTestId('memory-graph-canvas'), 400, 210)
    for (let i = 1; i <= 6; i++) { finger('pointermove', window, 400 - (130 * i) / 6, 210); await clock.frame(16) }
    finger('pointerup', window, 270, 210)
    await clock.settle()
    await fades(clock, reduced)
    expect(onScreen(g, nodes[0]).x).toBeLessThan(0)
    const [moved] = names()
    expect(moved).not.toBe(first)
    expect(under(g, moved, nodes)).toEqual(['dd'])
  })

  it.each([false, true])('names a topic on a new element when the clusters view opens into its memories (reduced %s)', async reduced => {
    motion.reduced = reduced
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 50, 0), mem('cc', 0, 0, 40)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60)])
    // The memories arrive only once the clusters view and its name are on screen.
    let release = () => {}
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { release = () => r({ status: 'ready', layout: 'L1', nodes, cursor: null }) })) as never)
    renderTab()
    await waitFor(() => expect(names()).toHaveLength(1), LAZY_INIT)
    const [atCentre] = names()
    expect(graph().positions.length).toBe(2)
    release()
    const g = await drawn(3)
    const clock = cameraClock()
    await fades(clock, reduced)
    const [onMemory] = names()
    expect(onMemory).not.toBe(atCentre)
    expect(under(g, onMemory, nodes)).toEqual(['cc'])
  })

  it('stands each topic name on a drawn memory of that topic when no title fits, and keeps it there on a small pan', async () => {
    // Topic 0's memories lie around its centre, none on it; topic 1's centre is on screen, its one memory far off.
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 50, 0), mem('cc', 0, 0, 40), mem('dd', 1, 3000, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60), topic(1, 40, -40, 'far', 1, 10)])
    renderTab()
    const g = await drawn(4)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const before = names()
    expect(before.map(el => under(g, el, nodes))).toEqual([['cc']])
    const first = onScreen(g, nodes[2])
    await pan(clock, 18, 12)
    // The same memory, moved with the pan.
    expect(names().map(el => under(g, el, nodes))).toEqual([['cc']])
    const after = onScreen(g, nodes[2])
    expect([after.x - first.x, after.y - first.y].map(Math.round)).toEqual([18, 12])
  })

  it('hides a name a pan carries past the canvas edge, and only that one, so no name shows cut', async () => {
    // Zoomed in, 'topic' is named on 'dd' mid-canvas and 'other' on 'ee' to its right.
    const nodes = [...NODES.map(n => ({ ...n })), mem('dd', 0, 0, 0), mem('ee', 1, 24, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 4, 60), topic(1, 24, 0, 'other', 1, 10)])
    renderTab()
    const g = await drawn(5)
    await zoomIn(g, 3)
    const layer = screen.getByTestId('memory-graph-labels')
    const clock = cameraClock()
    for (let i = 0; i < 60; i++) await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const shown = names()
    expect(shown.map(el => el.textContent).sort()).toEqual(['other', 'topic'])
    const crosses = (el: HTMLElement) => {
      const [dx, dy] = el.style.translate.split(' ').map(parseFloat)
      const x = parseFloat(el.style.left) + dx, y = parseFloat(el.style.top) + dy
      return x < 0 || y < 0 || x + parseFloat(el.style.width) > W || y + parseFloat(el.style.height) > H
    }
    const all = [...layer.children]
    finger('pointerdown', screen.getByTestId('memory-graph-canvas'), 300, 200)
    for (let i = 1; i <= 18; i++) { finger('pointermove', window, 300 - 25 * i, 200); await clock.frame(16) }
    expect([...layer.children]).toEqual(all)
    // One name crosses the edge and hides; the other stays in and shows.
    expect(shown.map(crosses).sort()).toEqual([false, true])
    for (const el of shown) expect(el.style.filter === 'opacity(0)').toBe(crosses(el))
    finger('pointerup', window, -150, 200)
    await clock.settle()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    // After the settle no name that shows is cut by the edge, and each that shows sits where it was placed.
    const placed = ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)')
    expect(placed.length).toBeGreaterThan(0)
    expect(placed.some(crosses)).toBe(false)
    for (const el of placed) for (const v of el.style.translate.split(' ').map(parseFloat)) expect(v).toBeCloseTo(0, 5)
  })
})
