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
import { resetApiMocks } from './resetApiMocks'

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { resetApiMocks(api) })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import MemoryGraphTab, { SEARCH_DEBOUNCE_MS, dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { SEARCH_DIM_MS, SEARCH_EXIT_MS } from '../pages/overview/memoryGraph/graphSearchLight'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)
beforeEach(() => { restoreApi() })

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
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    // The box's own chip, not the search's "found" chip.
    const status = (await screen.findByText(/selected/)).closest('[role="status"]') as HTMLElement
    const [, bbox] = vi.mocked(api.memoryGraphSelect).mock.calls[0]
    // The count is of what the canvas lights: the same words in the same mode.
    expect(api.memoryGraphSelect).toHaveBeenCalledWith('member-a', bbox, undefined, 'zebra', mode)
    fireEvent.click(within(status).getByRole('button', { name: 'Show in Memories' }))
    expect(jump).toHaveBeenCalledWith([], undefined, { bbox: bbox.join(','), layout: 'L1', count: 1, kinds: undefined, q: 'zebra', mode })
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
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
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
    await waitFor(() => expect(alphaOf(g, 'cc')).toBeLessThan(alphaOf(g, 'bb')))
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
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
    expect(screen.getByTestId('memory-graph-meaning-unavailable')).toBeTruthy()
    expect(screen.queryByText(/selected/)).toBeNull()
  })
})
