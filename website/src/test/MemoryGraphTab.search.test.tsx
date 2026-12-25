import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ApiError } from '../api/apiError'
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
  const state = { failNext: false, deviceFails: false, slowDevice: false }
  class FakeGraph {
    config: Config
    positions = new Float32Array()
    colors = new Float32Array()
    renders: (number | undefined)[] = []
    ready: Promise<void>
    constructor(_el: HTMLElement, config: Config) {
      if (state.failNext) { state.failNext = false; throw new Error('no WebGL') }
      this.config = { ...config }; instances.push(this)
      this.ready = state.deviceFails ? Promise.reject(new Error('no WebGL device'))
        : state.slowDevice ? new Promise(resolve => { this.startDevice = () => { this.started = true; resolve() } })
        : Promise.resolve()
      this.started = !state.slowDevice
    }
    /** A slow device's WebGL comes up only when the test says so. */
    started = true
    startDevice = () => {}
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
      // The patched cosmos setter refuses activity before its device is up or for a different point count.
      if (!this.started || at.length !== this.positions.length / 2) return false
      this.imageIndices = at; this.imageSizes = strength; this.activityUploads++
      return true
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
  return { instances, FakeGraph, set failNext(v: boolean) { state.failNext = v }, set deviceFails(v: boolean) { state.deviceFails = v }, set slowDevice(v: boolean) { state.slowDevice = v } }
})
type FakeGraph = InstanceType<typeof cosmos.FakeGraph>
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))

vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn(),
    memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
  },
}))
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import MemoryGraphTab, { SEARCH_DEBOUNCE_MS, dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { OPEN_DELAY_MS } from '../components/InstantTip'
import { escapeOwnedElsewhere } from '../pages/overview/memoryGraph/useGraphFullScreen'
import { SEARCH_DIM_MS, SEARCH_EXIT_MS } from '../pages/overview/memoryGraph/graphSearchLight'
import { CONTROLS_BOX, MIN_CANVAS, SELECT_GIVE_UP_MS, SELECT_HINT_BOX, canvasFloor } from '../pages/overview/memoryGraph/graphTabConfig'
/** A mouse draws a box only with the select switch on: press it unless it is on already. */
const armBox = () => { const b = screen.getByRole('button', { name: 'Select an area' }); if (b.getAttribute('aria-pressed') !== 'true') fireEvent.click(b) }

const node = (id: string, kind: 'episode' | 'fact' | 'lesson', x: number, y: number, weight = 1) => ({
  id, kind, x, y, cluster: 0, weight, label: `${id} text`, ref: `${id.padEnd(10, '0')}`.slice(0, 10),
  record: { kind: kind === 'lesson' ? 'directive' : kind, id },
})
const NODES = [node('aa', 'fact', -50, 0), node('bb', 'lesson', 50, 0), node('cc', 'episode', 0, 40, 0.1)]
/** A box inside the topic's disc that holds no drawn memory: a box over no disc asks no count at all. */
const GAP = [330, MIN_CANVAS / 2 - 30, 390, MIN_CANVAS / 2 - 12] as const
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
const indexOf = (id: string) => NODES.findIndex(n => n.id === id)
const alphaOf = (g: FakeGraph, id: string) => g.colors[indexOf(id) * 4 + 3]
const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
  Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
  act(() => { target.dispatchEvent(event) })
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

// The search lights by rank in the patched point shader, by words or by meaning.
describe('a search lit on the memory graph', () => {
  it('lights what the server found by similarity, dims and greys the rest, and names only lit topics', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }, { id: 'cc', x: 0, y: 40, cluster: 0, score: 0.5 }], total: 2 } as never)
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'bb')
    const [r, gr, b] = g.colors.slice(indexOf('aa') * 4, indexOf('aa') * 4 + 3)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' }), { timeout: 3000 })
    // The point shader lights the hits: the best first, the next by its rank;
    // a mark that is no hit gets no arrival, and the shader dims it.
    await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
    expect(g.imageIndices[indexOf('aa')]).toBe(-1)
    expect(g.imageIndices[indexOf('cc')]).toBeGreaterThan(g.imageIndices[indexOf('bb')])
    // Glow by score (best 0.999, weakest 0), each plus 1: both are in the top ten and pulse.
    expect(g.imageSizes[indexOf('bb')]).toBeCloseTo(1.999)
    expect(g.imageSizes[indexOf('cc')]).toBeCloseTo(1)
    const search = (g.config.kcActivity as { search: number[] }).search
    expect(search[1]).toBe(1)
    // The marks' own colours stay as they were: nothing is repainted per frame on the CPU.
    expect(alphaOf(g, 'bb')).toBeCloseTo(solid)
    expect([...g.colors.slice(indexOf('aa') * 4, indexOf('aa') * 4 + 3)]).toEqual([r, gr, b])
    expect((await screen.findByTestId('memory-graph-lit')).textContent).toBe('2 found')
  })

  it('spreads the light on the shader clock, a new search interrupts it, and clearing returns every mark', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    const u = g.config.kcActivity as { clock: number[]; search: number[] }
    const solid = alphaOf(g, 'aa')
    g.colorHistory.length = 0
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await clock.frame(SEARCH_DEBOUNCE_MS)
    expect(api.memoryGraphSearch).toHaveBeenCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' })
    await clock.frame(16)
    const start = u.search[0]
    expect(u.search[1]).toBe(1)
    // The clock moves every frame of the spread; the marks' colours are never re-sent.
    const before = u.clock[0]
    await clock.frame(SEARCH_DIM_MS / 2)
    expect(u.clock[0]).toBeGreaterThan(before)
    // A new query mid-spread restarts it from how dim the graph already is.
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', x: 0, y: 40, cluster: 0, score: 1 }], total: 1 } as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'otter' } })
    await clock.frame(SEARCH_DEBOUNCE_MS)
    await clock.frame(16)
    expect(u.search[0]).toBeGreaterThan(start)
    expect(u.search[2]).toBeGreaterThan(0.5)
    expect(u.search[2]).toBeLessThan(1)
    expect(g.imageIndices[indexOf('bb')]).toBe(-1)
    expect(g.imageIndices[indexOf('cc')]).toBeGreaterThanOrEqual(0)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } })
    await clock.frame(SEARCH_DEBOUNCE_MS)
    await clock.frame(16)
    expect(u.search[3]).toBeGreaterThan(u.search[0])
    await clock.frame(SEARCH_EXIT_MS + 50)
    expect(u.search[1]).toBe(0)
    expect([...g.imageIndices].every(a => a === -1)).toBe(true)
    // The CPU never dims a mark: only a camera settle re-sends colours, as they were.
    expect(g.colorHistory.every(c => Math.abs(c[indexOf('aa') * 4 + 3] - solid) < 1e-6)).toBe(true)
    expect(screen.queryByTestId('memory-graph-lit')).toBeNull()
  })

  it('jumps straight to the lit set under reduced motion and follows a theme switch', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0), { timeout: 3000 })
    // Settled: the shader draws the end state, with no spread, pulse or fade.
    expect((g.config.kcActivity as { search: number[] }).search[1]).toBe(2)
    // A switch to light mode recolours the lit set too, though nothing ticks.
    const light = (g.config.kcActivity as { light: number[] }).light
    expect(light[3]).toBe(1)
    const white = { fillStyle: '', fillRect: () => {}, getImageData: () => ({ data: [255, 255, 255, 255] }) }
    const paint = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => white as never)
    onTestFinished(() => { paint.mockRestore(); document.documentElement.removeAttribute('data-theme') })
    document.documentElement.style.setProperty('--bg-elevated', '#ffffff')
    onTestFinished(() => { document.documentElement.style.removeProperty('--bg-elevated') })
    act(() => { document.documentElement.setAttribute('data-theme', 'light') })
    await waitFor(() => expect(light[3]).toBe(0))
    // The canvas clears to the new theme's surface: nothing sits under it to show through.
    expect(g.config.backgroundColor).toBe('#ffffff')
  })

  it('lights a search that answered while the canvas device was still starting', async () => {
    cosmos.slowDevice = true
    onTestFinished(() => { cosmos.slowDevice = false })
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    // Far past the frames the runner retries a refused upload.
    for (let step = 0; step < 20; step++) await clock.frame(100)
    expect(api.memoryGraphSearch).toHaveBeenCalled()
    expect(g.activityUploads).toBe(0)
    await act(async () => { g.startDevice() })
    await clock.frame(16)
    expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0)
  })

  it.each(['words', 'meaning'] as const)('carries the lit %s search through the box count and Memories hand-off', async mode => {
    motion.reduced = true
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0 }], total: 1 } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 1 } as never)
    const jump = renderTab()
    const g = await drawn()
    if (mode === 'meaning') fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    // The box's own chip, not the search's "found" chip.
    const status = (await screen.findByText(/selected/)).closest('[role="status"]') as HTMLElement
    const [, boxes] = vi.mocked(api.memoryGraphSelect).mock.calls[0]
    // The count is of what the canvas lights: the same words in the same mode.
    expect(api.memoryGraphSelect).toHaveBeenCalledWith('member-a', boxes, undefined, 'zebra', mode)
    fireEvent.click(within(status).getByRole('button', { name: 'Show in Memories' }))
    expect(jump).toHaveBeenCalledWith([], undefined, { boxes, layout: 'L1', count: 1, kinds: undefined, q: 'zebra', mode })
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'otter' } })
    expect(screen.queryByText(/selected/)).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it('drops a box selection when the search switches between words and meaning', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0 }], total: 1 } as never)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const jump = renderTab()
    const g = await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1))
    // The words count is still out when the mode changes: neither it nor the box survives.
    fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 5 }) })
    expect(screen.queryByText(/selected/)).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    expect(jump).not.toHaveBeenCalled()
  })

  it('searches by meaning with the Memories list switch, lit by score, and counts what the list counts', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', meaning: true, matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 0.8 }, { id: 'cc', x: 0, y: 40, cluster: 0, score: 0.5 }], total: 2 } as never)
    renderTab()
    const g = await drawn()
    fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    expect(screen.getByRole('radio', { name: /Meaning/ }).getAttribute('aria-checked')).toBe('true')
    expect(screen.getByRole('searchbox').getAttribute('placeholder')).toBe('Describe a topic')
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledWith('member-a', 'needle', { kinds: undefined, mode: 'meaning' }), { timeout: 3000 })
    expect((await screen.findByTestId('memory-graph-lit')).textContent).toBe('2 found')
    // Lit by score: the weaker match glows less.
    await waitFor(() => expect(g.imageSizes[indexOf('cc')]).toBeLessThan(g.imageSizes[indexOf('bb')]))
    // Back to words searches the same box again by words.
    fireEvent.click(screen.getByRole('radio', { name: /Words/ }))
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenLastCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' }))
  })

  it('says search by meaning is not available, as the list does, and offers words instead', async () => {
    vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(new ApiError(409, 'model not ready', JSON.stringify({ code: 'meaning_unavailable', error: 'model not ready' })))
    renderTab()
    await drawn()
    fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    const notice = await screen.findByTestId('memory-graph-meaning-unavailable', {}, { timeout: 3000 })
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
    fireEvent.click(within(notice).getByRole('button', { name: 'Search by words' }))
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenLastCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' }))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-meaning-unavailable')).toBeNull())
    expect(screen.getByRole('radio', { name: /Words/ }).getAttribute('aria-checked')).toBe('true')
  })

  it('closes the meaning notice from its own close button, leaving the mode as it was', async () => {
    vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(new ApiError(409, 'model not ready', JSON.stringify({ code: 'meaning_unavailable', error: 'model not ready' })))
    renderTab()
    await drawn()
    fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    const notice = await screen.findByTestId('memory-graph-meaning-unavailable', {}, { timeout: 3000 })
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-meaning-unavailable')).toBeNull())
    expect(screen.getByRole('radio', { name: /Meaning/ }).getAttribute('aria-checked')).toBe('true')
  })

  it('a box drawn while meaning is not ready shows the meaning notice, not a failed read', async () => {
    const notReady = () => new ApiError(409, 'model not ready', JSON.stringify({ code: 'meaning_unavailable', error: 'model not ready' }))
    vi.mocked(api.memoryGraphSearch).mockRejectedValue(notReady())
    vi.mocked(api.memoryGraphSelect).mockRejectedValueOnce(notReady())
    renderTab()
    await drawn()
    fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await screen.findByTestId('memory-graph-meaning-unavailable', {}, { timeout: 3000 })
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
    expect(screen.getByTestId('memory-graph-meaning-unavailable')).toBeTruthy()
    expect(screen.queryByText(/selected/)).toBeNull()
  })
})

// A finger pans, so a touch screen gets a switch that makes it draw the box.
describe('the touch select switch', () => {
  const finger = (type: string, target: EventTarget, x: number, y: number) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y })
    Object.assign(event, { pointerId: 7, pointerType: 'touch' })
    act(() => { target.dispatchEvent(event) })
  }
  const drag = (canvas: HTMLElement) => { finger('pointerdown', canvas, 10, 10); finger('pointermove', window, 200, 150); finger('pointerup', window, 200, 150) }
  const gap = (canvas: HTMLElement) => { finger('pointerdown', canvas, GAP[0], GAP[1]); finger('pointermove', window, GAP[2], GAP[3]); finger('pointerup', window, GAP[2], GAP[3]) }
  function touchScreen() {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(pointer: coarse)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    onTestFinished(() => { window.matchMedia = was })
  }

  it.each([false, true])('says "Drag to select an area" only while the switch is on (touch screen: %s)', async touchy => {
    {
      if (touchy) touchScreen()
      renderTab()
      await drawn()
      const hint = () => screen.queryByTestId('memory-graph-select-hint')
      const toggle = screen.getByRole('button', { name: 'Select an area' })
      // Off: a drag pans, nothing to say.
      expect(hint()).toBeNull()
      expect(toggle.getAttribute('aria-describedby')).toBeNull()
      // On: the hint, which takes no pointer and describes the switch (no live region).
      fireEvent.click(toggle)
      expect(hint()!.textContent).toBe('Drag to select an area')
      // With a mouse at the bottom left; on a touch screen right above the controls' row (which is 8 px in and
      // 42 px tall), so no word sits under a button and the line has the canvas's width.
      expect(hint()!.className.split(' ')).toEqual(expect.arrayContaining(['pointer-events-none', 'absolute',
        ...(touchy ? ['bottom-[58px]', 'right-2', 'max-w-[calc(100%-16px)]'] : ['bottom-3', 'left-3'])]))
      if (touchy) expect(hint()!.className).not.toMatch(/\b(bottom-3|left-3)\b/)
      expect(hint()!.getAttribute('aria-live')).toBeNull()
      expect(toggle.getAttribute('aria-describedby')).toBe(hint()!.id)
      // A second press turns it off, and Escape does.
      fireEvent.click(toggle)
      expect(hint()).toBeNull()
      fireEvent.click(toggle)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(hint()).toBeNull()
      // A box that took a memory turns the switch off, and the hint goes with it.
      fireEvent.click(toggle)
      const canvas = screen.getByTestId('memory-graph-canvas')
      if (touchy) { finger('pointerdown', canvas, 0, 0); finger('pointermove', window, 800, MIN_CANVAS); finger('pointerup', window, 800, MIN_CANVAS) }
      else {
        pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
        pointer('pointermove', window, { clientX: 800, clientY: MIN_CANVAS })
        pointer('pointerup', window, { clientX: 800, clientY: MIN_CANVAS })
      }
      expect(toggle.getAttribute('aria-pressed')).toBe('false')
      expect(hint()).toBeNull()
    }
  })

  it('is shown with a mouse too, at the usual size, above Fit in one group, and a mouse drag draws a box only while it is on', async () => {
    renderTab()
    await drawn()
    // With a mouse the controls keep their size: the switch and fit above a vertical zoom group.
    const fit = screen.getByRole('button', { name: 'Fit to view' })
    const zoomIn = screen.getByRole('button', { name: 'Zoom in' })
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    for (const b of [fit, zoomIn, toggle]) expect(b.className).not.toContain('h-11')
    // The switch shares Fit's group, above it, and the group keeps to two buttons.
    expect(toggle.parentElement).toBe(fit.parentElement)
    expect(toggle.compareDocumentPosition(fit) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(fit.parentElement!.querySelectorAll('button').length).toBeLessThanOrEqual(2)
    const canvas = screen.getByTestId('memory-graph-canvas')
    const mouseDrag = () => {
      pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 800, clientY: MIN_CANVAS })
      pointer('pointerup', window, { clientX: 800, clientY: MIN_CANVAS })
    }
    // Off: a plain drag pans, and counts nothing.
    mouseDrag()
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
    // On, drawn pressed: the same drag draws a box, which is counted; it took memories, so the switch goes off.
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    mouseDrag()
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    // A second press and Escape turn it off too.
    fireEvent.click(toggle); fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    fireEvent.click(toggle)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    // The canvas keeps its border's fade with a mouse.
    expect(screen.getByTestId('memory-graph-canvas').style.transition).toBe('')
    expect(zoomIn.parentElement).not.toBe(fit.parentElement)
    expect(zoomIn.parentElement).toBe(screen.getByRole('button', { name: 'Zoom out' }).parentElement)
    expect(zoomIn.parentElement!.className.split(' ')).toContain('flex-col')
    expect(fit.parentElement!.parentElement).toBe(zoomIn.parentElement!.parentElement)
  })

  it('lets one finger draw one box, then gives the finger back to panning', async () => {
    touchScreen()
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    renderTab()
    const g = await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    // Off: the finger pans and nothing is counted.
    const moved = g.transforms
    drag(canvas)
    expect(g.transforms).toBeGreaterThan(moved)
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()

    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    expect(canvas.className).toContain('border-accent')
    // Over the whole canvas, so the box takes drawn memories and the lift turns the switch off.
    finger('pointerdown', canvas, 0, 0)
    finger('pointermove', window, 800, MIN_CANVAS)
    expect(screen.getByTestId('memory-graph-box')).toBeTruthy()
    finger('pointerup', window, 800, MIN_CANVAS)
    await screen.findByText('2 selected')
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    // What the finger did not select is dimmed, as after a mouse box.
    expect(screen.getByTestId('memory-graph-selection-dim').children).toHaveLength(4)
    // Something is selected, and the switch is off again: the next finger pans under the count.
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    expect(canvas.className).not.toContain('border-accent')
    drag(canvas)
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(screen.getByText('2 selected')).toBeTruthy()

    // No empty canvas is needed to drop the selection: the count has its own close,
    // in its own region of the chip, so the actions' group keeps two buttons.
    const close = screen.getByRole('button', { name: 'Clear selection' })
    const actions = screen.getByTestId('memory-graph-selection-actions')
    expect(within(actions).getAllByRole('button').length).toBeLessThanOrEqual(2)
    expect(actions.contains(close)).toBe(false)
    expect(close.parentElement!.parentElement).toBe(actions.parentElement)
    expect(close.className).toContain('h-11 w-11')
    fireEvent.click(close)
    expect(screen.queryByText('2 selected')).toBeNull()
    expect(screen.queryByTestId('memory-graph-selection-dim')).toBeNull()
  })

  it('stays on after a box that holds nothing, so the finger can draw again', async () => {
    touchScreen()
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    gap(canvas)
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.queryByText(/selected/)).toBeNull()
    expect(screen.queryByTestId('memory-graph-selection-dim')).toBeNull()
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 3 } as never)
    gap(canvas)
    await screen.findByText('3 selected')
    // No reply writes the switch: a count the picture did not show leaves it on, with the selection standing.
    expect(screen.getByTestId('memory-graph-selection-dim').children).toHaveLength(4)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
  })

  it('stays on when pressed again while the box that turned it off is counted', async () => {
    touchScreen()
    let answer!: (r: unknown) => void
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    finger('pointerdown', canvas, 0, 0); finger('pointermove', window, 800, MIN_CANVAS); finger('pointerup', window, 800, MIN_CANVAS)
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    expect(await screen.findByText('3 selected')).toBeTruthy()
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
  })

  it('stays on when a box over empty canvas comes back with a count', async () => {
    touchScreen()
    let answer!: (r: unknown) => void
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    // A box in the disc between its memories: none is drawn there.
    gap(canvas)
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    expect(await screen.findByText('3 selected')).toBeTruthy()
    expect(screen.getByTestId('memory-graph-selection-dim').children).toHaveLength(4)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
  })

  it('stays on when the kept box is counted again', async () => {
    touchScreen()
    const at = (layout: string) => ({ status: 'ready', layout, nodes: NODES, cursor: null })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.0') as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    finger('pointerdown', canvas, 0, 0); finger('pointermove', window, 800, MIN_CANVAS); finger('pointerup', window, 800, MIN_CANVAS)
    await screen.findByText('2 selected')
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    fireEvent.click(toggle)
    // A write elsewhere placed a row: the same build, so the kept box is counted again.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.1') as never)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    await act(async () => { answer({ status: 'ready', layout: 'B1.1', count: 3 }) })
    await screen.findByText('3 selected')
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
  })

  it('puts the touch controls in one row of two groups of 40 px targets at the lower right, 8 px in', async () => {
    touchScreen()
    renderTab()
    await drawn()
    // The row is the controls' own box at the lower right, 8 px in; its groups are read from it.
    const row = screen.getByRole('button', { name: 'Fit to view' }).parentElement!.parentElement!
    for (const c of ['absolute', 'bottom-2', 'right-2', 'flex-row', 'gap-2']) expect(row.className.split(' ')).toContain(c)
    const groups = Array.from(row.children).filter(g => g.querySelector('button'))
    expect(groups.length).toBeGreaterThan(1)
    // Each group is a row of at most two buttons (the two-buttons-per-group rule) that touch:
    // a tap between two buttons of a group lands on one.
    for (const group of groups) {
      const classes = group.className.split(' ')
      for (const c of ['flex-row', 'gap-0', 'p-0']) expect(classes).toContain(c)
      expect(group.querySelectorAll('button').length).toBeLessThanOrEqual(2)
    }
    // 40 px a side with an 18 px glyph, every button in the row.
    const all = groups.flatMap(g => Array.from(g.querySelectorAll('button')))
    for (const button of all) {
      expect(button.className).toContain('h-10 w-10')
      expect(button.querySelector('svg')!.getAttribute('width')).toBe('18')
    }
    // The ruled order and pairs: select and fit together, then zoom out and zoom in together.
    const at = (name: string) => all.indexOf(screen.getByRole('button', { name }))
    const order = ['Select an area', 'Fit to view', 'Zoom out', 'Zoom in'].map(at)
    expect(order.every((i, k) => i >= 0 && (k === 0 || i > order[k - 1]))).toBe(true)
    const groupOf = (name: string) => groups.find(g => g.contains(screen.getByRole('button', { name })))
    expect(groupOf('Select an area')).toBe(groupOf('Fit to view'))
    expect(groupOf('Zoom out')).toBe(groupOf('Zoom in'))
    expect(groupOf('Fit to view')).not.toBe(groupOf('Zoom out'))
  })

  // On a real store the count takes a few tenths of a second. The switch must not wait for it.
  it('turns off at the lift when the box took a drawn memory, before the count is back', async () => {
    touchScreen()
    let answer!: (r: unknown) => void
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    // Over the whole canvas, so every drawn memory is inside.
    finger('pointerdown', canvas, 0, 0); finger('pointermove', window, 800, MIN_CANVAS); finger('pointerup', window, 800, MIN_CANVAS)
    // Nothing is awaited between the lift and these lines: the count has not answered.
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    expect(canvas.className).not.toContain('border-accent')
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    expect(await screen.findByText('3 selected')).toBeTruthy()
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
  })

  it('stays on at the lift over empty canvas, and a search counts only what it lit', async () => {
    touchScreen()
    // The camera goes to a search's hits at once, with no flight to scan a box through.
    motion.reduced = true
    // `bb` is a hit; the other hit is not among the drawn memories.
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({
      status: 'ready', layout: 'L1', total: 2,
      matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }, { id: 'zz', x: -50, y: 40, cluster: 0, score: 0.5 }],
    } as never)
    // The count never answers in this test: what is read is what the lift alone decided.
    vi.mocked(api.memoryGraphSelect).mockReturnValue(new Promise(() => {}) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    /** A full-height box from `x0` to `x1`; answers the layout box the tab asked the count for. */
    // The count is asked per disc the box meets (`[disc, x0, y0, x1, y1]`), and not at all when it meets none.
    const box = (x0: number, x1: number) => {
      const before = vi.mocked(api.memoryGraphSelect).mock.calls.length
      finger('pointerdown', canvas, x0, 0); finger('pointermove', window, x1, MIN_CANVAS); finger('pointerup', window, x1, MIN_CANVAS)
      const calls = vi.mocked(api.memoryGraphSelect).mock.calls
      return calls.length > before ? (calls.at(-1)![1] as number[][]) : []
    }
    const holds = (boxes: number[][], id: string) => { const n = NODES[indexOf(id)]; return boxes.some(b => n.x >= b[1] && n.x <= b[3] && n.y >= b[2] && n.y <= b[4]) }
    fireEvent.click(toggle)
    // A strip at the canvas's left edge: no memory is drawn there.
    const empty = box(0, 20)
    expect(NODES.some(n => holds(empty, n.id))).toBe(false)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    expect(canvas.className).toContain('border-accent')

    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    expect((await screen.findByTestId('memory-graph-lit', {}, { timeout: 3000 })).textContent).toBe('2 found')
    // Only hits the picture draws light, so the camera went to `bb` alone: fit the whole graph
    // again (the light stays), so `aa` and `cc` are on screen unlit.
    fireEvent.keyDown(canvas, { key: '0' })
    // Strip by strip across the canvas: only a strip that holds the hit ends the drawing.
    let unlitOnly = 0, lit = 0
    for (let x = 0; x < 800; x += 40) {
      if (toggle.getAttribute('aria-pressed') !== 'true') fireEvent.click(toggle)
      const asked = box(x, x + 40)
      const hit = holds(asked, 'bb')
      if (hit) lit++
      else if (holds(asked, 'aa') || holds(asked, 'cc')) unlitOnly++
      expect(toggle.getAttribute('aria-pressed')).toBe(hit ? 'false' : 'true')
    }
    expect(lit).toBeGreaterThan(0)
    expect(unlitOnly).toBeGreaterThan(0)
  })

  it('changes colour with no fade, so it reads off in the frame the finger lifts', async () => {
    touchScreen()
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    for (const pressed of ['false', 'true']) {
      expect(toggle.getAttribute('aria-pressed')).toBe(pressed)
      expect(toggle.className.split(' ')).toContain('transition-none')
      expect(toggle.className).not.toContain('transition-all')
      // The canvas border takes the accent while the switch is on; it does not fade either.
      expect(canvas.style.transition).toBe('none')
      fireEvent.click(toggle)
    }
  })

  it('turns off when pressed again, with no box drawn', async () => {
    touchScreen()
    renderTab()
    await drawn()
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    drag(screen.getByTestId('memory-graph-canvas'))
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
  })
})

// A person must see which memories a box selected: the rest is dimmed while the selection stands.
describe('what a box did not select', () => {
  const dim = () => screen.queryByTestId('memory-graph-selection-dim')
  /** The four strips' edges: the selected area's sides on screen. */
  const edges = () => {
    const [above, below, left, right] = Array.from(dim()!.children) as HTMLElement[]
    return { top: parseFloat(above.style.height), bottom: parseFloat(below.style.top), left: parseFloat(left.style.width), right: parseFloat(right.style.left), sideTop: parseFloat(left.style.top), sideHeight: parseFloat(right.style.height) }
  }
  // A box that holds the drawn memory `aa`.
  const dragTo = (canvas: HTMLElement) => { armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 }); pointer('pointermove', window, { clientX: 300, clientY: 300 }) }
  const lift = () => pointer('pointerup', window, { clientX: 300, clientY: 300 })
  const wheel = (canvas: HTMLElement, init: WheelEventInit, ctrl = false) => {
    const event = new WheelEvent('wheel', { bubbles: true, cancelable: true, ...init })
    // jsdom's WheelEvent drops the pointer's place and the modifier keys from its init.
    Object.defineProperties(event, { clientX: { value: init.clientX ?? 0 }, clientY: { value: init.clientY ?? 0 }, ctrlKey: { value: ctrl } })
    act(() => { canvas.dispatchEvent(event) })
  }

  it('is dimmed from the lift until the selection goes, with no outline left and none while a box is drawn', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    expect(dim()).toBeNull()
    dragTo(canvas)
    // While the box is being drawn only the box shows.
    expect(screen.getByTestId('memory-graph-box')).toBeTruthy()
    expect(dim()).toBeNull()
    lift()
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1))
    // Still being counted: the outside is dimmed already, around the area the box covered.
    expect(edges()).toEqual({ top: 10, bottom: 300, left: 10, right: 300, sideTop: 10, sideHeight: 290 })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 2 }) })
    await screen.findByText('2 selected')
    expect(dim()!.children).toHaveLength(4)
    // The box's rectangle is not kept: nothing with a border stands on the canvas.
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    expect(dim()!.innerHTML).not.toContain('border')
    // A new box: the dim is away while it is drawn, and a box that selects nothing leaves none.
    dragTo(canvas)
    expect(dim()).toBeNull()
    lift()
    await waitFor(() => expect(screen.queryByText('2 selected')).toBeNull())
    expect(dim()).toBeNull()
  })

  it('is not shown while a box over empty canvas is counted, with a mouse or a finger', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    // A box in the disc between its memories: none is drawn there.
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: GAP[0], clientY: GAP[1] }); pointer('pointermove', window, { clientX: GAP[2], clientY: GAP[3] }); pointer('pointerup', window, { clientX: GAP[2], clientY: GAP[3] })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    expect(dim()).toBeNull()
    // A count the picture did not show: the selection stands, and the outside is dimmed then.
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    await screen.findByText('3 selected')
    expect(dim()!.children).toHaveLength(4)
  })

  // A second box: from its lift, the dim, the chip and the chip's actions name the new box, never the old pick.
  const secondBox = async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 2 } as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    dragTo(canvas); lift()
    await screen.findByText('2 selected')
    expect(screen.getByRole('button', { name: 'Show in Memories' })).toBeTruthy()
    expect(screen.getByRole('button', { name: /Copy to/ })).toBeTruthy()
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    return { canvas, answer: (v: unknown) => answer(v) }
  }
  const noActions = () => {
    expect(screen.queryByText('2 selected')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Show in Memories' })).toBeNull()
    expect(screen.queryByRole('button', { name: /Copy to/ })).toBeNull()
  }

  it('drops the old pick at a second box\'s lift: the chip counts with no actions, and the dim marks the new box', async () => {
    const { canvas, answer } = await secondBox()
    const first = edges()
    // Over the whole canvas, so every drawn memory is inside.
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 0, clientY: 0 }); pointer('pointermove', window, { clientX: 800, clientY: MIN_CANVAS }); pointer('pointerup', window, { clientX: 800, clientY: MIN_CANVAS })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2)
    noActions()
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    expect(dim()!.children).toHaveLength(4)
    expect(edges()).not.toEqual(first)
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    await screen.findByText('3 selected')
    expect(screen.getByRole('button', { name: 'Show in Memories' })).toBeTruthy()
    expect(dim()!.children).toHaveLength(4)
  })

  it('dims nothing while a second box over empty canvas is counted, and nothing after it counts 0', async () => {
    const { canvas, answer } = await secondBox()
    // A box in the disc between its memories: none is drawn there.
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: GAP[0], clientY: GAP[1] }); pointer('pointermove', window, { clientX: GAP[2], clientY: GAP[3] }); pointer('pointerup', window, { clientX: GAP[2], clientY: GAP[3] })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2)
    noActions()
    expect(dim()).toBeNull()
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 0 }) })
    expect(screen.queryByTestId('memory-graph-counting')).toBeNull()
    expect(screen.queryByText(/selected/)).toBeNull()
    expect(dim()).toBeNull()
  })

  it('leaves nothing selected when a second box\'s count gives up', async () => {
    const { canvas } = await secondBox()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    dragTo(canvas); lift()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByTestId('memory-graph-counting')).toBeTruthy()
    await act(async () => { await vi.advanceTimersByTimeAsync(SELECT_GIVE_UP_MS) })
    expect(screen.queryByTestId('memory-graph-counting')).toBeNull()
    noActions()
    expect(dim()).toBeNull()
  })

  it('keeps the pick, its actions and its dim while the same box is counted again over a swap', async () => {
    const at = (layout: string) => ({ status: 'ready', layout, nodes: NODES, cursor: null })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.0') as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    renderTab()
    await drawn()
    dragTo(screen.getByTestId('memory-graph-canvas')); lift()
    await screen.findByText('2 selected')
    // A write elsewhere placed a row: the same build, so the kept box is counted again.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.1') as never)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    // The recount is asked from an effect: wait for the render that shows it, which holds until `answer`.
    expect(await screen.findByTestId('memory-graph-counting', {}, LAZY_INIT)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Show in Memories' })).toBeTruthy()
    expect(dim()!.children).toHaveLength(4)
    await act(async () => { answer({ status: 'ready', layout: 'B1.1', count: 3 }) })
    await screen.findByText('3 selected')
    expect(dim()!.children).toHaveLength(4)
  })

  it('clears a kept box when a swap of the same build draws its discs at another shift', async () => {
    // Two topics side by side; the next picture grows the second until the two discs
    // would overlap, so the packing shifts both.
    const discs = (r1: number) => [{ id: 0, x: -30, y: 0, r: 20, count: 2, label: 'left' }, { id: 1, x: 30, y: 0, r: r1, count: 1, label: 'right' }]
    const rows = [node('aa', 'fact', -30, 0), { ...node('bb', 'lesson', 30, 0), cluster: 1 }, node('cc', 'episode', -30, 10, 0.1)]
    const at = (layout: string) => ({ status: 'ready', layout, nodes: rows, cursor: null })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', clusters: discs(20) } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.0') as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    renderTab()
    await drawn()
    dragTo(screen.getByTestId('memory-graph-canvas')); lift()
    await screen.findByText('2 selected')
    expect(dim()).toBeTruthy()
    // A write elsewhere grew the second topic: the same build, its discs moved apart.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1', clusters: discs(50) } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(at('B1.1') as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    // The dim drawn over the old places no longer lies over what the box selects: it goes, uncounted.
    await waitFor(() => expect(screen.queryByText('2 selected')).toBeNull(), LAZY_INIT)
    expect(dim()).toBeNull()
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
  })

  it('stays on the graph through a zoom and a pan', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    renderTab()
    const g = await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    dragTo(canvas); lift()
    await screen.findByText('2 selected')
    const at = edges(), k = g.view.k
    // A zoom around the canvas's corner: every edge moves away from it by the zoom's factor.
    wheel(canvas, { deltaY: -20, clientX: 0, clientY: 0 }, true)
    const by = g.view.k / k
    expect(by).toBeGreaterThan(1)
    const zoomed = edges()
    expect(Math.abs(zoomed.left - at.left * by)).toBeLessThanOrEqual(1)
    expect(Math.abs(zoomed.right - at.right * by)).toBeLessThanOrEqual(1)
    expect(Math.abs(zoomed.bottom - at.bottom * by)).toBeLessThanOrEqual(1)
    // A pan: the far edges move with the drawing, by what the camera moved.
    const x = g.view.x, y = g.view.y
    wheel(canvas, { deltaX: 30, deltaY: 20 })
    const dx = g.view.x - x, dy = g.view.y - y
    expect(Math.abs(dx) + Math.abs(dy)).toBeGreaterThan(0)
    const panned = edges()
    expect(Math.abs(panned.right - (zoomed.right + dx))).toBeLessThanOrEqual(1)
    expect(Math.abs(panned.bottom - (zoomed.bottom + dy))).toBeLessThanOrEqual(1)
    expect(screen.getByText('2 selected')).toBeTruthy()
  })

  it('goes with the count when the search changes', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    renderTab()
    await drawn()
    dragTo(screen.getByTestId('memory-graph-canvas')); lift()
    await screen.findByText('2 selected')
    expect(dim()).not.toBeNull()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await waitFor(() => expect(screen.queryByText('2 selected')).toBeNull())
    expect(dim()).toBeNull()
  })
})

// A phone held sideways shows less than the canvas's usual least height.
describe('the canvas on a short screen', () => {
  const tall = async (inView: number) => {
    const was = window.innerHeight
    Object.defineProperty(window, 'innerHeight', { value: inView, configurable: true })
    onTestFinished(() => { Object.defineProperty(window, 'innerHeight', { value: was, configurable: true }) })
    renderTab()
    await drawn()
    return screen.getByTestId('memory-graph-canvas').style.height
  }

  it('fits in view, so the count at its top and the controls at its bottom show together', async () => {
    expect(await tall(390)).toBe('358px')
  })

  it('is never shorter than the controls need', async () => {
    expect(await tall(200)).toBe('240px')
  })

  it('keeps its usual least height where that fits', async () => {
    expect(canvasFloor(900)).toBe(MIN_CANVAS)
    expect(canvasFloor(452)).toBe(MIN_CANVAS)
    expect(canvasFloor(451)).toBe(419)
    // A page that reports no height (not laid out) keeps the usual one.
    expect(canvasFloor(0)).toBe(MIN_CANVAS)
    expect(CONTROLS_BOX({ width: 400, height: 240 }, true).height).toBeLessThanOrEqual(240)
  })

  it('keeps labels off the touch controls corner: two groups of two 40 px buttons and their borders, 8 px in and 8 px apart', () => {
    const box = CONTROLS_BOX({ width: 390, height: 240 }, true)
    const across = 8 + 2 * (2 * 40 + 2) + 8, down = 8 + 40 + 2
    expect(box.x).toBeLessThanOrEqual(390 - across)
    expect(box.y).toBeLessThanOrEqual(240 - down)
    // A row, not a column: it covers less than a third of the height a 44 px column did.
    expect(box.height).toBeLessThan((12 + 4 * 44 + 2) / 3)
    expect(box.x + box.width).toBeGreaterThanOrEqual(390)
    expect(box.y + box.height).toBeGreaterThanOrEqual(240)
    // The hint's box on a touch screen sits right above the row's box, never over it.
    const hint = SELECT_HINT_BOX({ width: 390, height: 240 }, true)
    expect(hint.y + hint.height).toBeLessThanOrEqual(box.y)
    expect(hint.y).toBeLessThanOrEqual(240 - 58 - 29)
    expect(hint.x + hint.width).toBeGreaterThanOrEqual(390 - 8)
  })
})

// The graph's card covers the page area on a press, and Escape or the same control leaves.
describe('full screen', () => {
  const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
  const card = () => screen.getByTestId('memory-graph-full')

  it('covers the page area from a control at the end of the title row, and keeps the same canvas', async () => {
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const enter = screen.getByRole('button', { name: 'Full screen' })
    // The title row's last item, not among the graph's own controls, and the same bordered button as Refresh.
    expect(enter.parentElement!.contains(screen.getByRole('button', { name: 'Fit to view' }))).toBe(false)
    expect(enter.parentElement!.lastElementChild).toBe(enter)
    const refresh = screen.getByTestId('memory-graph-refresh')
    for (const c of ['border', 'rounded-md', 'py-1']) { expect(enter.classList).toContain(c); expect(refresh.classList).toContain(c) }
    expect(card().getAttribute('role')).toBeNull()
    // Its icon carries no `lucide-inline`: a grouped card's title hides those.
    expect(enter.querySelector('svg')!.classList.contains('lucide-inline')).toBe(false)
    Object.defineProperty(card(), 'offsetHeight', { configurable: true, value: 640 })
    act(() => enter.focus())
    press('Full screen')
    expect(card().getAttribute('role')).toBe('region')
    expect(card().style.position).toBe('fixed')
    // Its room stays in the page under it, so the page does not scroll when it leaves.
    expect((card().parentElement as HTMLElement).style.height).toBe('640px')
    // The same canvas element: the graph is not drawn again.
    expect(screen.getByTestId('memory-graph-canvas')).toBe(canvas)
    // The same button, now Exit full screen, keeps focus.
    expect(screen.getByRole('button', { name: 'Exit full screen' })).toBe(enter)
    expect(document.activeElement).toBe(enter)
    press('Exit full screen')
    expect(card().style.position).toBe('')
    expect(card().getAttribute('role')).toBeNull()
    expect(screen.getByRole('button', { name: 'Full screen' })).toBeTruthy()
  })

  it('takes the page area\'s box, not the window\'s', async () => {
    const main = document.createElement('main')
    main.id = 'main-content'
    main.getBoundingClientRect = () => ({ top: 48, left: 72, width: 900, height: 700, right: 972, bottom: 748, x: 72, y: 48, toJSON() {} })
    document.body.appendChild(main)
    onTestFinished(() => main.remove())
    renderTab()
    await drawn()
    press('Full screen')
    const { top, left, width, height } = card().style
    expect([top, left, width, height]).toEqual(['48px', '72px', '900px', '700px'])
  })

  it('leaves on Escape only after what is open inside it', async () => {
    renderTab()
    await drawn()
    // The switch is turned on first, so full screen is the newer of the two layers.
    press('Select an area')
    press('Full screen')
    // The first Escape turns the select switch off; full screen stays.
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByRole('button', { name: 'Select an area' }).getAttribute('aria-pressed')).toBe('false')
    expect(card().getAttribute('role')).toBe('region')
    // An Escape that a typed search box or an IME answers is theirs.
    const search = screen.getByRole('searchbox')
    fireEvent.change(search, { target: { value: 'notes' } })
    fireEvent.keyDown(search, { key: 'Escape' })
    expect(card().getAttribute('role')).toBe('region')
    // That Escape emptied it (Firefox does not on its own), so the next one is full screen's.
    expect((search as HTMLInputElement).value).toBe('')
    // An IME's Escape (keyCode 229, with or without isComposing) leaves the typed words alone.
    fireEvent.change(search, { target: { value: 'notes' } })
    fireEvent.keyDown(search, { key: 'Escape', keyCode: 229 })
    expect((search as HTMLInputElement).value).toBe('notes')
    fireEvent.change(search, { target: { value: '' } })
    fireEvent.change(search, { target: { value: '' } })
    fireEvent.keyDown(search, { key: 'Escape', isComposing: true })
    expect(card().getAttribute('role')).toBe('region')
    // A memory focused on the canvas is dropped first, by the canvas's own Escape.
    const canvas = screen.getByTestId('memory-graph-canvas')
    act(() => canvas.focus())
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect(screen.getByText(/aa text|bb text|cc text/, { selector: '.sr-only' })).toBeTruthy())
    fireEvent.keyDown(canvas, { key: 'Escape' })
    expect(card().getAttribute('role')).toBe('region')
    // The last Escape is pressed on the Exit button: focus goes on to the new Full screen button.
    act(() => screen.getByRole('button', { name: 'Exit full screen' }).focus())
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(card().getAttribute('role')).toBeNull()
    expect(card().style.position).toBe('')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Full screen' }))
  })

  it.each([
    ['the command bar or a Modal', () => { const d = document.createElement('div'); d.setAttribute('role', 'dialog'); const i = document.createElement('input'); d.append(i); return { root: d, target: i } }],
    ['an open dialog while focus is on the page', () => { const d = document.createElement('div'); d.setAttribute('role', 'dialog'); return { root: d, target: document.body } }],
    ['an open menu', () => { const d = document.createElement('div'); d.setAttribute('role', 'menu'); const b = document.createElement('button'); d.append(b); return { root: d, target: b } }],
    ['a textarea outside the card', () => { const t = document.createElement('textarea'); return { root: t, target: t } }],
    ['an empty input outside the card', () => { const t = document.createElement('input'); return { root: t, target: t } }],
    ['a contenteditable outside the card', () => { const t = document.createElement('div'); t.contentEditable = 'true'; return { root: t, target: t } }],
  ])('leaves an Escape from %s to it, and stays on', async (_name, make) => {
    renderTab()
    await drawn()
    press('Full screen')
    const { root, target } = make()
    document.body.appendChild(root)
    onTestFinished(() => root.remove())
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    act(() => { target.dispatchEvent(ev) })
    expect(ev.defaultPrevented).toBe(false)
    expect(card().style.position).toBe('fixed')
    root.remove()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(card().style.position).toBe('')
  })

  it('leaves an Escape from a dialog opened inside the card to that dialog', async () => {
    renderTab()
    await drawn()
    press('Full screen')
    const d = document.createElement('div'); d.setAttribute('role', 'dialog'); const i = document.createElement('input'); d.append(i)
    card().append(d)
    onTestFinished(() => d.remove())
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    act(() => { i.dispatchEvent(ev) })
    expect(ev.defaultPrevented).toBe(false)
    expect(card().style.position).toBe('fixed')
  })

  it('leaves a held Escape\'s repeats alone', async () => {
    renderTab()
    await drawn()
    press('Full screen')
    fireEvent.keyDown(document, { key: 'Escape', repeat: true })
    expect(card().style.position).toBe('fixed')
  })

  it('makes the page under it inert, and gives it back as it was', async () => {
    const main = document.createElement('main')
    const header = document.createElement('h1'); header.append(document.createElement('button'))
    const already = document.createElement('div'); already.inert = true
    const host = document.createElement('div')
    main.append(header, already, host)
    document.body.appendChild(main)
    onTestFinished(() => main.remove())
    const client = graphClient()
    render(<QueryClientProvider client={client}><MemoryJumpContext.Provider value={vi.fn()}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>, { container: host })
    await drawn()
    press('Full screen')
    expect(header.inert).toBe(true)
    expect(card().closest('[inert]')).toBeNull()
    // A control that mounts beside the card later (a connection banner's Retry) is inert too.
    const late = document.createElement('div')
    act(() => { main.insertBefore(late, host) })
    await waitFor(() => expect(late.inert).toBe(true))
    press('Exit full screen')
    expect(header.inert).toBe(false)
    expect(late.inert).toBe(false)
    expect(already.inert).toBe(true)
  })

  it('on a touch screen shows no hover hint', async () => {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(pointer: coarse)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    onTestFinished(() => { window.matchMedia = was })
    renderTab()
    await drawn()
    const enter = screen.getByRole('button', { name: 'Full screen' })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    fireEvent.pointerEnter(enter); fireEvent.mouseEnter(enter)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS * 5) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('with a mouse names itself in a hint that opens below it', async () => {
    renderTab()
    await drawn()
    const enter = screen.getByRole('button', { name: 'Full screen' })
    fireEvent.pointerEnter(enter); fireEvent.mouseEnter(enter)
    const tip = await screen.findByRole('tooltip')
    expect(tip.textContent).toBe('Full screen')
    // A click drops the hint: the card moves, and a hint left in place would point at nothing.
    fireEvent.click(enter, { detail: 1 })
    expect(card().style.position).toBe('fixed')
    expect(screen.queryByRole('tooltip')).toBeNull()
    // So does Escape, with the hint open again on Exit full screen.
    fireEvent.pointerEnter(enter); fireEvent.mouseLeave(enter); fireEvent.mouseEnter(enter)
    await screen.findByRole('tooltip')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(card().style.position).toBe('')
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('ends when a tab switch hides the graph, so the page it leaves for is usable', async () => {
    const main = document.createElement('main')
    const list = document.createElement('div')
    const panel = document.createElement('div')
    main.append(list, panel)
    document.body.appendChild(main)
    onTestFinished(() => main.remove())
    const client = graphClient()
    render(<QueryClientProvider client={client}><MemoryJumpContext.Provider value={vi.fn()}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>, { container: panel })
    await drawn()
    press('Full screen')
    expect(list.inert).toBe(true)
    act(() => { panel.hidden = true })
    await waitFor(() => expect(list.inert).toBe(false))
    expect(card().style.position).toBe('')
  })

  it('keeps the canvas height it had while the graph is hidden, and fits it again when it shows', async () => {
    // A resize observer this test can fire: jsdom's stub never does.
    const fired: (() => void)[] = []
    const Was = window.ResizeObserver
    window.ResizeObserver = class { constructor(cb: () => void) { fired.push(cb) } observe() {} unobserve() {} disconnect() {} } as never
    onTestFinished(() => { window.ResizeObserver = Was })
    const main = document.createElement('main')
    const panel = document.createElement('div')
    main.append(panel)
    document.body.appendChild(main)
    onTestFinished(() => main.remove())
    const client = graphClient()
    render(<QueryClientProvider client={client}><MemoryJumpContext.Provider value={vi.fn()}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>, { container: panel })
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    // Shown, the graph's area starts 200 px down; hidden, it has no box (top 0).
    const area = canvas.parentElement!
    let top = 200
    area.getBoundingClientRect = () => ({ top: panel.hidden ? 0 : top, left: 0, right: 800, bottom: 0, width: 800, height: 0, x: 0, y: 0, toJSON() {} })
    act(() => { window.dispatchEvent(new Event('resize')) })
    const shownHeight = canvas.style.height
    press('Full screen')
    // Show in Memories hides the panel: full screen ends and the graph is not measured while hidden.
    act(() => { panel.hidden = true })
    await waitFor(() => expect(card().style.position).toBe(''))
    expect(canvas.style.height).toBe(shownHeight)
    // Shown again, with the page laid out 100 px higher than before: it is fitted to the new place.
    top = 100
    Object.defineProperty(canvas, 'clientWidth', { configurable: true, value: 800 })
    act(() => { panel.hidden = false; for (const cb of fired) cb() })
    expect(parseInt(canvas.style.height)).toBe(parseInt(shownHeight) + 100)
  })
})

// Every key the graph acts on skips an IME's key and an Escape another surface owns (table in the PR body).
describe('graph keys and other Escape owners', () => {
  const outsideDialog = () => { const d = document.createElement('div'); d.setAttribute('role', 'dialog'); const i = document.createElement('input'); d.append(i); document.body.append(d); onTestFinished(() => d.remove()); return i }
  const esc = (target: EventTarget, init: KeyboardEventInit = {}) => { const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, ...init }); act(() => { target.dispatchEvent(ev) }); return ev }

  it.each([
    ['a dialog', (card: HTMLElement) => { void card; return { e: { target: outsideDialog() } } }],
    ['an open dialog while focus is on the page', (card: HTMLElement) => { void card; outsideDialog(); return { e: { target: document.body } } }],
    ['an open menu', (card: HTMLElement) => { void card; const m = document.createElement('div'); m.setAttribute('role', 'menu'); document.body.append(m); onTestFinished(() => m.remove()); return { e: { target: m } } }],
    ['a textarea outside the card', (card: HTMLElement) => { void card; const t = document.createElement('textarea'); document.body.append(t); onTestFinished(() => t.remove()); return { e: { target: t } } }],
    ['an IME (isComposing)', (card: HTMLElement) => ({ e: { target: card, isComposing: true } })],
    ['an IME (keyCode 229)', (card: HTMLElement) => ({ e: { target: card, keyCode: 229 } })],
    ['a held key', (card: HTMLElement) => ({ e: { target: card, repeat: true } })],
  ])('escapeOwnedElsewhere yields an Escape from %s', (_n, make) => {
    const card = document.createElement('div'); document.body.append(card); onTestFinished(() => card.remove())
    const { e } = make(card)
    const ev = { key: 'Escape', isComposing: false, keyCode: 27, repeat: false, composedPath: () => [e.target], ...e } as unknown as KeyboardEvent
    expect(escapeOwnedElsewhere(ev, card)).toBe(true)
  })

  it('escapeOwnedElsewhere keeps a plain Escape inside the card, an input there included', () => {
    const card = document.createElement('div'); const i = document.createElement('input'); card.append(i); document.body.append(card); onTestFinished(() => card.remove())
    for (const target of [card, i]) expect(escapeOwnedElsewhere({ key: 'Escape', isComposing: false, keyCode: 27, repeat: false, target, composedPath: () => [target] } as unknown as KeyboardEvent, card)).toBe(false)
  })

  it('the select switch leaves an Escape from a dialog or an IME, and takes its own', async () => {
    renderTab()
    await drawn()
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    fireEvent.click(toggle)
    expect(esc(outsideDialog()).defaultPrevented).toBe(false)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    document.querySelectorAll('[role="dialog"]').forEach(d => d.remove())
    expect(esc(document.body, { keyCode: 229 }).defaultPrevented).toBe(false)
    expect(toggle.getAttribute('aria-pressed')).toBe('true')
    expect(esc(document.body).defaultPrevented).toBe(true)
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
  })

  it('the canvas keys (arrows, Enter, +, -, 0) do nothing while an IME composes', async () => {
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const live = () => canvas.parentElement!.querySelector('[aria-live="polite"]')!.textContent
    act(() => canvas.focus())
    for (const key of ['ArrowRight', 'Enter', '+', '-', '0']) {
      const ev = new KeyboardEvent('keydown', { key, keyCode: 229, bubbles: true, cancelable: true })
      act(() => { canvas.dispatchEvent(ev) })
      expect(ev.defaultPrevented).toBe(false)
    }
    expect(live()).toBe('')
    // Without the IME the same arrow moves.
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect(live()).not.toBe(''))
  })
})
