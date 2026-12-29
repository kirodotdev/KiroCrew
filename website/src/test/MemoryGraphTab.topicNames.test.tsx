import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { graphClient } from './graphTestClient'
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
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn(),
    memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
    memoryEditPreview: vi.fn(), memoryEditApply: vi.fn(),
  },
}))
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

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
  const client = graphClient()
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
  // A whole-millisecond start keeps every frame time exact, so a PAINT_MS step between frames is never 99.999 ms.
  vi.advanceTimersByTime(Math.ceil(start) + 1000)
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
  dropKeptTiles()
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
const opacityOf = (el: Element) => Number((el as HTMLElement).style.opacity || 1)
/**
 * Runs 30 frames after the names changed. `old` is the element of the name before
 * the change. With motion, some frame shows `old` fading out (lower than the frame
 * before, still above 0, in the layer) while another element fades in (higher than
 * the frame before, below 1): a cross-fade, not an incoming fade alone. Under
 * reduced motion the first frame already shows the end state: `old` gone, the
 * others whole. `onScreenDeparture: false` is for an `old` the edge guard already
 * hid, so only the incoming fade can show.
 */
async function crossFade(clock: ReturnType<typeof cameraClock>, old: HTMLElement, reduced: boolean, onScreenDeparture = true) {
  const layer = screen.getByTestId('memory-graph-labels')
  let last = new Map<Element, number>([...layer.children].map(el => [el, opacityOf(el)]))
  let both = false, incoming = false
  for (let i = 0; i < 30; i++) {
    await clock.frame(16)
    const now = new Map<Element, number>([...layer.children].map(el => [el, opacityOf(el)]))
    if (reduced) {
      expect(now.get(old) ?? 0).toBe(0)
      // The replacement is there from the first frame: an empty layer is not the end state.
      expect([...now.keys()].some(el => el !== old)).toBe(true)
      expect([...now].every(([el, o]) => el === old || o === 1)).toBe(true)
    }
    const rising = [...now].some(([el, o]) => el !== old && o < 1 && o > (last.get(el) ?? 0))
    // A departure past the canvas edge cannot be seen, whatever its opacity does.
    const s = standsAt(old)
    const falling = now.has(old) && s.x >= 0 && s.x <= W && s.y >= 0 && s.y <= H && now.get(old)! > 0 && now.get(old)! < (last.get(old) ?? 1)
    if (rising) incoming = true
    if (rising && falling) both = true
    last = now
  }
  expect(incoming).toBe(!reduced)
  expect(both).toBe(!reduced && onScreenDeparture)
}

describe('topic names in the memories view', () => {
  it('names in a dense view only the topics with a memory on screen, each on a drawn memory of its own', async () => {
    // alpha: 320 memories left of its centre; beta: its centre on screen, none of its memories in the picture; gamma: two memories beside its centre.
    // g1 alone has a short title that would fit, and comes first so a title pass would see it:
    // a dense view still names topics only.
    const alpha = Array.from({ length: 320 }, (_, i) => mem(`a${i}`, 0, -60 + (i % 20), -8 + Math.floor(i / 20)))
    const nodes = [{ ...mem('g1', 2, 60, -25), label: 'Short' }, ...alpha, mem('g0', 2, 50, -20)]
    serve(nodes, [topic(0, -50, 0, 'alpha', 320, 15), topic(1, 40, 30, 'beta'), topic(2, 55, -22, 'gamma', 2, 8)])
    renderTab()
    const g = await drawn(nodes.length)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const shown = names()
    expect(screen.getByTestId('memory-graph-labels').children).toHaveLength(2)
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

  it.each([[300, 'Short'], [301, 'alpha']])('names memories by their titles with %i on screen and topics from one more', async (count, shown) => {
    // One topic's memories in a block, all on screen; only the first has a title that fits.
    const block = Array.from({ length: count }, (_, i) => mem(`a${i}`, 0, -60 + (i % 20), -8 + Math.floor(i / 20)))
    const nodes = [{ ...block[0], label: 'Short' }, ...block.slice(1)]
    serve(nodes, [topic(0, 0, 0, 'alpha', count)])
    renderTab()
    await drawn(nodes.length)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    expect(names().map(el => el.textContent)).toEqual([shown])
  })

  it('keeps a name on its memory while its home is off screen, and moves it once to the home when the home pans in', async () => {
    // The home 'near' (the memory nearest the centre) is just past the right edge at the fitted
    // camera; a pan to the left brings it in beside 'old'. Before, the name stayed on 'old' for good.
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
    expect(names().map(el => under(g, el, nodes))).toEqual([['near']])
  })

  it('keeps that memory through a settle that held the names with none of the topic on screen', async () => {
    // The home 'home' stays past the right edge throughout, so the name keeps the memory it last stood on.
    const nodes = [mem('old', 0, 100, 0), mem('near', 0, 138, 0), mem('home', 0, 200, 0)]
    serve(nodes, [topic(0, 200, 0, 'topic', 3)])
    renderTab()
    const g = await drawn(3)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    expect(names().map(el => under(g, el, nodes))).toEqual([['old']])
    // Carry them all off the right edge: the settle names nothing and holds the old name.
    await pan(clock, 200, 0)
    expect(nodes.every(n => onScreen(g, n).x > W)).toBe(true)
    await pan(clock, -240, 0)
    // Back to where 'old' and the nearer 'near' are on screen, the home still past the edge.
    expect(nodes.slice(0, 2).every(n => { const p = onScreen(g, n); return p.x > 0 && p.x < W - 20 })).toBe(true)
    expect(onScreen(g, nodes[2]).x).toBeGreaterThan(W)
    expect(names().map(el => under(g, el, nodes))).toEqual([['old']])
  })

  it('moves a name at most once, onto its home, through a pan in small steps across the frame edge', async () => {
    // The centre is on screen near the right edge. 'mid' comes in before the home and is
    // nearer the centre than 'left', so standing on the nearest memory on screen would hop twice.
    const nodes = [mem('left', 0, 80, 0), mem('mid', 0, 138, 30), mem('home', 0, 142, 0)]
    serve(nodes, [topic(0, 120, 0, 'topic', 3)])
    renderTab()
    const g = await drawn(3)
    const clock = cameraClock()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    expect(onScreen(g, { x: 120, y: 0 }).x).toBeLessThan(W)
    expect(onScreen(g, nodes[2]).x).toBeGreaterThan(W)
    // The memory each name stands nearest: the frame clamp can slide a name off its memory's point.
    const nearestTo = () => names().map(el => { const s = standsAt(el); return nodes.reduce((a, b) => Math.hypot(onScreen(g, a).x - s.x, onScreen(g, a).y - s.y) <= Math.hypot(onScreen(g, b).x - s.x, onScreen(g, b).y - s.y) ? a : b).id }).join()
    const stood = [nearestTo()]
    let midFirst = false
    for (let i = 0; i < 60 && onScreen(g, nodes[2]).x > W - 80; i++) {
      await pan(clock, -4, 0)
      if (onScreen(g, nodes[1]).x < W && onScreen(g, nodes[2]).x > W) midFirst = true
      stood.push(nearestTo())
    }
    expect(midFirst).toBe(true)
    const moves = stood.filter((s, i) => i > 0 && s !== stood[i - 1])
    expect(moves).toEqual(['home'])
  })

  it('stands a lit topic name on one of the topic\'s lit memories, not on its nearest memory', async () => {
    // The camera fits the two hits, so 'near', unlit and nearest the centre, stays on screen between them.
    const nodes = [mem('near', 0, 0, 5), mem('lit', 0, -40, 0), mem('other', 0, 50, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60)])
    const hit = (n: Row) => ({ id: n.id, x: n.x, y: n.y, cluster: 0, score: 1 })
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [hit(nodes[1]), hit(nodes[2])], total: 2 } as never)
    renderTab()
    const g = await drawn(3)
    await waitFor(() => expect(names().map(el => under(g, el, nodes))).toEqual([['near']]), LAZY_INIT)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(names().map(el => under(g, el, nodes))).toEqual([['lit']]), { timeout: 3000 })
    const p = onScreen(g, nodes[0])
    expect(p.x > 0 && p.x < W && p.y > 0 && p.y < H).toBe(true)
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
    expect(names()).toHaveLength(1)
    expect(names()[0]).toBe(first)
    expect(under(g, first, nodes)).toEqual(['aa'])
    // A long one carries it off: the name stands on the other memory, in a new element.
    // The old place is off screen, hidden by the edge guard: only the incoming fade shows.
    finger('pointerdown', screen.getByTestId('memory-graph-canvas'), 400, 210)
    for (let i = 1; i <= 6; i++) { finger('pointermove', window, 400 - (130 * i) / 6, 210); await clock.frame(16) }
    finger('pointerup', window, 270, 210)
    await clock.settle()
    await crossFade(clock, first, reduced, false)
    expect(onScreen(g, nodes[0]).x).toBeLessThan(0)
    expect(names()).toHaveLength(1)
    const [moved] = names()
    expect(moved).not.toBe(first)
    expect(under(g, moved, nodes)).toEqual(['dd'])
  })

  it('names no topic before its first memory lands, then names it on one of its memories', async () => {
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 50, 0), mem('cc', 0, 0, 40)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60)])
    let release = () => {}
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { release = () => r({ status: 'ready', layout: 'L1', nodes, cursor: null }) })) as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalled(), LAZY_INIT)
    // No canvas and no name stand in for memories not read yet.
    expect(screen.queryByTestId('memory-graph-canvas')).toBeNull()
    await act(async () => { release() })
    await waitFor(() => expect(cosmos.instances.at(-1)?.positions.length).toBe(6), LAZY_INIT)
    const g = graph()
    const clock = cameraClock()
    for (let i = 0; i < 30 && names().length === 0; i++) await clock.frame(16)
    expect(g.positions.length).toBe(6)
    expect(names()).toHaveLength(1)
    expect(under(g, names()[0], nodes)).toEqual(['cc'])
  })

  it('stands each topic name on a drawn memory of that topic when no title fits, and carries it with that memory on a small pan', async () => {
    // Topic 0's memories lie around its centre, none on it; topic 1's centre is on screen, none of its memories in the picture.
    // The discs are apart in the build's frame, so the page draws them where they are.
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 50, 0), mem('cc', 0, 0, 40)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 60), topic(1, 80, -40, 'far', 1, 10)])
    renderTab()
    const g = await drawn(3)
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

  describe('the keyboard reaches a topic by its name', () => {
    const focusRow = () => document.querySelector('p[aria-live="polite"]')?.textContent ?? ''
    const focusedName = () => names().find(el => el.dataset.focused)?.textContent ?? null
    const key = (k: string) => fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: k })
    /** The drawn index of a memory, found by its place. */
    const indexOfId = (g: FakeGraph, id: string) => {
      const n = nodes.find(m => m.id === id)!
      for (let i = 0; 2 * i < g.positions.length; i++) if (g.positions[2 * i] === n.x && g.positions[2 * i + 1] === n.y) return i
      return -1
    }
    // Two topics side by side, each named over its memories; one memory of the right one lies low.
    const nodes = [mem('aa', 0, -60, 0), mem('bb', 0, -40, 0), mem('cc', 1, 50, 0), mem('dd', 1, 50, -45)]
    async function shown() {
      serve(nodes, [topic(0, -50, 0, 'left', 2, 20), topic(1, 50, 0, 'right', 2, 20)])
      renderTab()
      const g = await drawn(4)
      const clock = cameraClock()
      for (let i = 0; i < 30; i++) await clock.frame(16)
      await clock.settle()
      expect(names().map(el => el.textContent).sort()).toEqual(['left', 'right'])
      screen.getByTestId('memory-graph-canvas').focus()
      return { g, clock }
    }

    it('walks the topic names on screen before the dots, rings the focused one and says it', async () => {
      const { g } = await shown()
      key('ArrowLeft')
      // The first press lands on a name, not a dot.
      expect(focusedName()).not.toBeNull()
      expect(g.config.focusedPointIndex).toBeUndefined()
      key('ArrowLeft')
      expect(focusedName()).toBe('left')
      expect(focusRow()).toMatch(/^left · 2\b/)
      key('ArrowRight')
      expect(focusedName()).toBe('right')
      expect(names().find(el => el.dataset.focused)!.className).toContain('ring-accent')
    })

    it('flies into the focused topic with Enter, as a press on its name does', async () => {
      const { g, clock } = await shown()
      key('ArrowLeft'); key('ArrowLeft')
      expect(focusedName()).toBe('left')
      const k = g.view.k
      key('Enter')
      for (let i = 0; i < 40; i++) await clock.frame(16)
      expect(g.view.k).toBeGreaterThan(k)
      expect(screen.queryByTestId('memory-record-detail')).toBeNull()
    })

    it('walks dot to dot from a focused dot, as before', async () => {
      const { g } = await shown()
      key('ArrowLeft'); key('ArrowRight')
      expect(focusedName()).toBe('right')
      // No name lies below the right one: the walk goes on to the dot under it.
      key('ArrowDown')
      expect(indexOfId(g, 'dd')).toBeGreaterThanOrEqual(0)
      expect(g.config.focusedPointIndex).toBe(indexOfId(g, 'dd'))
      expect(focusedName()).toBeNull()
      // From a dot, the arrows go to the next dot, not back to a name.
      key('ArrowUp')
      expect(g.config.focusedPointIndex).toBe(indexOfId(g, 'cc'))
      expect(focusedName()).toBeNull()
    })
  })

  it('a name a pan hid past the canvas edge takes no press; the press goes to what is under it', async () => {
    const nodes = [mem('aa', 0, -4, 0), mem('bb', 0, 4, 0), mem('cc', 0, 0, 4), mem('dd', 0, 0, 0), mem('ee', 1, 24, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 4, 6), topic(1, 24, 0, 'other', 1, 6)])
    renderTab()
    const g = await drawn(5)
    await zoomIn(g, 3)
    const clock = cameraClock()
    for (let i = 0; i < 60; i++) await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const shown = names()
    finger('pointerdown', screen.getByTestId('memory-graph-canvas'), 300, 200)
    // Pan left until a name is cut by the edge but still partly on the canvas.
    const cut = () => shown.find(el => {
      const [dx] = el.style.translate.split(' ').map(parseFloat)
      return el.style.filter === 'opacity(0)' && parseFloat(el.style.left) + dx + parseFloat(el.style.width) > 2
    })
    for (let i = 1; i <= 40 && !cut(); i++) { finger('pointermove', window, 300 - 10 * i, 200); await clock.frame(16) }
    const hidden = cut()!
    expect(hidden).toBeTruthy()
    // A point of the hidden name that is still on the canvas.
    const [dx, dy] = hidden.style.translate.split(' ').map(parseFloat)
    const x = Math.max(1, parseFloat(hidden.style.left) + dx + 1), y = Math.max(1, parseFloat(hidden.style.top) + dy + 1)
    const canvas = screen.getByTestId('memory-graph-canvas').getBoundingClientRect()
    const k = g.view.k
    act(() => (g.config.onBackgroundClick as (e: MouseEvent) => void)(new MouseEvent('click', { clientX: canvas.left + x, clientY: canvas.top + y })))
    for (let i = 0; i < 20; i++) await clock.frame(16)
    expect(g.view.k).toBe(k)
    finger('pointerup', window, -150, 200)
  })

  it('a name a pan hid past the canvas edge takes no keyboard focus either', async () => {
    const nodes = [mem('aa', 0, -4, 0), mem('bb', 0, 4, 0), mem('cc', 0, 0, 4), mem('dd', 0, 0, 0), mem('ee', 1, 24, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 4, 6), topic(1, 24, 0, 'other', 1, 6)])
    renderTab()
    const g = await drawn(5)
    await zoomIn(g, 3)
    const clock = cameraClock()
    for (let i = 0; i < 60; i++) await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const shown = names()
    const canvas = screen.getByTestId('memory-graph-canvas')
    finger('pointerdown', canvas, 300, 200)
    const cut = () => shown.find(el => {
      const [dx] = el.style.translate.split(' ').map(parseFloat)
      return el.style.filter === 'opacity(0)' && parseFloat(el.style.left) + dx + parseFloat(el.style.width) > 2
    })
    for (let i = 1; i <= 40 && !cut(); i++) { finger('pointermove', window, 300 - 10 * i, 200); await clock.frame(16) }
    const hidden = cut()!
    expect(hidden).toBeTruthy()
    canvas.focus()
    for (const k of ['ArrowLeft', 'ArrowLeft', 'ArrowRight', 'ArrowRight', 'ArrowUp', 'ArrowDown']) {
      fireEvent.keyDown(canvas, { key: k })
      expect(hidden.dataset.focused).toBeUndefined()
    }
    finger('pointerup', window, -150, 200)
  })

  it('hides a name a pan carries past the canvas edge, and only that one, so no name shows cut', async () => {
    // Zoomed in, 'topic' is named on 'dd' mid-canvas and 'other' on 'ee' to its right; the
    // two discs are apart in the build's frame, so the page draws them where they are.
    const nodes = [mem('aa', 0, -4, 0), mem('bb', 0, 4, 0), mem('cc', 0, 0, 4), mem('dd', 0, 0, 0), mem('ee', 1, 24, 0)]
    serve(nodes, [topic(0, 0, 0, 'topic', 4, 6), topic(1, 24, 0, 'other', 1, 6)])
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

  it('flies into a topic from its name to a view that holds every memory drawn in its disc, past the radius the server gave', async () => {
    motion.reduced = true
    // The server gave the topic a radius of 10; its memories are drawn out to 55.
    const nodes = [mem('aa', 0, -50, 0), mem('bb', 0, 55, 0), mem('cc', 0, 0, 40)]
    serve(nodes, [topic(0, 0, 0, 'topic', 3, 10)])
    renderTab()
    const g = await drawn(3)
    const name = await waitFor(() => { const [el] = names(); expect(el).toBeTruthy(); return el })
    const k0 = g.view.k
    const tap = new MouseEvent('click', { clientX: parseFloat(name.style.left) + 2, clientY: parseFloat(name.style.top) + 2 })
    act(() => (g.config.onBackgroundClick as (e: MouseEvent) => void)(tap))
    await waitFor(() => expect(g.view.k).not.toBe(k0))
    for (const n of nodes) {
      const p = onScreen(g, n)
      expect(p.x >= 0 && p.x <= W && p.y >= 0 && p.y <= H, `${n.id} at ${p.x},${p.y}`).toBe(true)
    }
  })
})
