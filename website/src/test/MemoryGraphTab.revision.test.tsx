import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
    setPointPositions(p: Float32Array) { this.positions = p; this.drawnCounts.push(p.length / 2); this.positionHistory.push(p) }
    colorUploads = 0
    colorHistory: Float32Array[] = []
    sizes = new Float32Array()
    sizeUploads = 0
    setPointColors(c: Float32Array) { this.colors = c; this.colorUploads++; this.colorHistory.push(c) }
    setPointSizes(s: Float32Array) { this.sizes = s; this.sizeUploads++ }
    shapes = new Float32Array()
    setPointShapes(s: Float32Array) { this.shapes = s }
    links = new Float32Array()
    linkColors = new Float32Array()
    setLinks(l: Float32Array) { this.links = l }
    setLinkColors(c: Float32Array) { this.linkColors = c }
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
    render(_alpha?: number, duration?: number) { this.renders.push(duration); this.drew() }
    transforms = 0
    view = { k: 0, x: 0, y: 0 }
    ks: number[] = []
    setViewTransform(t: { k: number; x: number; y: number }) { this.transforms++; this.view = t; this.ks.push(t.k); this.drew() }
    /** cosmos.gl's own d3-zoom; `accept` is the filter the tab left on it. */
    zoomInstance = { behavior: { accept: null as null | (() => boolean), filter(f: () => boolean) { this.accept = f } } }
    destroy() {}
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
import { i18nT } from '../i18n/t'
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { NodeCache, gridStep, tilesFor } from '../pages/overview/memoryGraph/nodeCache'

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
/** For each overview read, whether it asked the server to reconcile first. */
const reconciles = () => vi.mocked(api.memoryGraphOverview).mock.calls.map(c => (c[1] as { reconcile?: boolean } | undefined)?.reconcile === true)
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
  vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [RECORD], total: 1, has_more: false } as never)
  vi.mocked(api.memoryRecordHistory).mockResolvedValue({ entries: [], has_more: false, current_revision: 1 } as never)
})
const RECORD = { kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }
/** Zoom in with the + key `times` times, at once (reduced motion). */
async function zoomIn(g: FakeGraph, times: number) {
  const canvas = screen.getByTestId('memory-graph-canvas')
  for (let i = 0; i < times; i++) {
    const k = g.view.k
    fireEvent.keyDown(canvas, { key: '+' })
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k))
  }
}

describe('the memory graph reads its memories again only when the store changed', () => {
  it('keeps the cached nodes and the drawn marks when the overview comes back at the same revision', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      const view = { ...g.view }
      g.positionHistory.length = 0
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await act(async () => {})
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2)
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
      expect(g.positionHistory).toEqual([])
      expect(g.view).toEqual(view)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it.each([['a new revision', 'R1', 'R2'], ['no revision (an older gateway)', undefined, undefined]])('reads the nodes again when the overview comes back with %s', async (_what, first, revision) => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: first } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await drawn()
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('asks again for a tile that failed when the overview comes back at the same revision, and for nothing else', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockRejectedValueOnce(new Error('offline'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1), LAZY_INIT)
      await act(async () => {})
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await drawn()
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
      expect(vi.mocked(api.memoryGraphNodes).mock.calls[1][1]).toEqual(vi.mocked(api.memoryGraphNodes).mock.calls[0][1])
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await act(async () => {})
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(3)
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('keeps the cache at the same revision for ten minutes, then reconciles first and reads the nodes again', async () => {
    let answer: (v: unknown) => void = () => {}
    const held = new Promise(r => { answer = r })
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, opts?: { reconcile?: boolean }) =>
      opts?.reconcile ? held : Promise.resolve({ ...overview(), revision: 'R1' })) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await drawn()
      // From here the tab's one clock (`performance.now`) and its timers are fake:
      // no real time counts toward the window.
      const clock = cameraClock()
      const poll = async () => {
        await act(async () => { void client.invalidateQueries({ queryKey: ['memory-graph'] }) })
        await clock.frame(0)
        await clock.frame(0)
      }
      await clock.frame(9 * 60_000)
      await poll()
      expect(reconciles()).toEqual([false, false])
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
      await clock.frame(60_000)
      await poll()
      // The window is over: the overview is asked again with `reconcile`, and no
      // tile is read while that answer is still on its way.
      expect(reconciles()).toEqual([false, false, false, true])
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
      await act(async () => { answer({ ...overview(), revision: 'R1' }); await held })
      await clock.frame(0)
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
      // The re-read starts the window again.
      await clock.frame(5 * 60_000)
      await poll()
      expect(reconciles()).toEqual([false, false, false, true, false])
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('reconciles first on Refresh, and reads the nodes only under that answer', async () => {
    let answer: (v: unknown) => void = () => {}
    const held = new Promise(r => { answer = r })
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, opts?: { reconcile?: boolean }) =>
      opts?.reconcile ? held : Promise.resolve({ ...overview(), revision: 'R1' })) as never)
    renderTab()
    await drawn()
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(reconciles()).toEqual([false, true]), LAZY_INIT)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
    await act(async () => { answer({ ...overview(), revision: 'R1' }); await held })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
  })

  it('reads the nodes again on every answer from an older gateway, which sends no revision', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await drawn()
      for (const n of [2, 3]) {
        await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
        await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(n), LAZY_INIT)
        await drawn()
      }
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it.each([false, true])('clears the tile read notice once the retry brings the tile, unless a search failed since (%s)', async searchFailed => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockRejectedValueOnce(new Error('offline'))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await screen.findByText('offline', {}, LAZY_INIT)
      if (searchFailed) {
        vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(new Error('search down'))
        fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
        await screen.findByText('search down', {}, { timeout: 3000 })
      }
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
      // `drawn` follows the swap that the tile's arrival scheduled after it ran the notice rule.
      await drawn()
      if (searchFailed) expect(screen.getByText('search down')).toBeTruthy()
      else expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('asks the server to reconcile only on Refresh, never on a plain poll', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryJumpContext.Provider value={vi.fn()}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>)
    try {
      await drawn()
      for (let i = 0; i < 3; i++) await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      expect(reconciles()).toEqual([false, false, false, false])
      fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      expect(reconciles()).toEqual([false, false, false, false, true, false])
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  /** A large store zoomed in, so only the tiles near the view are read; tiles whose
   *  box starts at x = 60 fail. Returns the canvas. */
  async function zoomedLargeStore(client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })) {
    motion.reduced = true
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(250000), revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => (box[0] === 60
      ? Promise.reject(new Error('offline'))
      : Promise.resolve({ status: 'ready', layout: 'L1', nodes: [], cursor: null }))) as never)
    render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => client.clear())
    await waitFor(() => expect(cosmos.instances.length).toBe(1), LAZY_INIT)
    await zoomIn(graph(), 4)
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalled(), LAZY_INIT)
    const canvas = screen.getByTestId('memory-graph-canvas')
    // Pan right to the edge, where the failing tiles come into view.
    act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: 60 * graph().view.k })) })
    await screen.findByText('offline', {}, LAZY_INIT)
    return canvas
  }
  /** Make a search fail, and wait for its notice. */
  async function failSearch() {
    vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(new Error('search down'))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await screen.findByText('search down', {}, { timeout: 3000 })
  }

  it.each([false, true])('drops the tile notice on a pan back to cached tiles, unless a search failed since (%s)', async searchFailed => {
    const canvas = await zoomedLargeStore()
    if (searchFailed) await failSearch()
    const calls = vi.mocked(api.memoryGraphNodes).mock.calls.length
    const moved = graph().transforms
    act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: -60 * graph().view.k })) })
    // The frame that moved the camera also asked for tiles and ran the notice rule.
    await waitFor(() => expect(graph().transforms).toBeGreaterThan(moved))
    // Everything back in view was cached: only the failed tiles were asked for again.
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.slice(calls).every(([, box]) => (box as number[])[0] === 60)).toBe(true)
    if (searchFailed) expect(screen.getByText('search down')).toBeTruthy()
    else await waitFor(() => expect(screen.queryByTestId('memory-graph-read-error')).toBeNull())
  })

  it('keeps the tile notice on a zoom out while the failed tile is still in view', async () => {
    const canvas = await zoomedLargeStore()
    const moved = graph().transforms
    fireEvent.keyDown(canvas, { key: '0' })
    await waitFor(() => expect(graph().transforms).toBeGreaterThan(moved))
    await act(async () => {})
    // Zoomed out, memories are still what the view draws: a tile in view is still missing.
    expect(screen.getByTestId('memory-graph-read-error')).toBeTruthy()
  })

  it.each([false, true])('drops the tile notice on a pan while a retry is in flight, unless a search failed since (%s)', async searchFailed => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const canvas = await zoomedLargeStore(client)
    if (searchFailed) await failSearch()
    // The retry of the failed tiles hangs, so its pass stays running.
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => (box[0] === 60
      ? new Promise(() => {})
      : Promise.resolve({ status: 'ready', layout: 'L1', nodes: [], cursor: null }))) as never)
    const calls = vi.mocked(api.memoryGraphNodes).mock.calls.length
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(calls), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-read-error')).toBeTruthy()
    const moved = graph().transforms
    act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: -60 * graph().view.k })) })
    await waitFor(() => expect(graph().transforms).toBeGreaterThan(moved))
    if (searchFailed) expect(screen.getByText('search down')).toBeTruthy()
    else await waitFor(() => expect(screen.queryByTestId('memory-graph-read-error')).toBeNull())
  })

  it.each([false, true])('drops the tile notice when a lane of the failed pass ends after the retry, unless a search failed since (%s)', async searchFailed => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(3000), revision: 'R1' } as never)
    let calls = 0
    let release: (v: unknown) => void = () => {}
    const page = { status: 'ready', layout: 'L1', nodes: [], cursor: null }
    const lane = new Promise(r => { release = r })
    const retried = Promise.resolve(page)
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => {
      calls++
      if (calls === 1) return Promise.reject(new Error('offline'))
      if (calls === 2) return lane
      return retried
    }) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await screen.findByText('offline', {}, LAZY_INIT)
      if (searchFailed) await failSearch()
      const before = calls
      // The retry at the same revision reads the failed tile; the held one is still in flight.
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(calls).toBe(before + 1), LAZY_INIT)
      // The retried tile's page has arrived (its reader resumes before this await does).
      await act(async () => { await retried })
      if (searchFailed) expect(screen.getByTestId('memory-graph-read-error')).toBeTruthy()
      else expect(screen.queryByTestId('memory-graph-read-error')).toBeNull() // the held lane never failed
      await act(async () => { release(page); await lane })
      if (searchFailed) expect(screen.getByText('search down')).toBeTruthy()
      else await waitFor(() => expect(screen.queryByTestId('memory-graph-read-error')).toBeNull())
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('keeps drawn dots and their failed refresh notice until Retry reads the tile', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    renderTab()
    const g = await drawn()
    const before = g.positions.slice()
    const reads = vi.mocked(api.memoryGraphNodes)
    let release!: () => void
    const held = new Promise<void>(resolve => { release = resolve })
    reads.mockRejectedValueOnce(new Error('offline')).mockImplementationOnce(async () => {
      await held
      return { status: 'ready', layout: 'L1', nodes: NODES.slice(1), cursor: null } as never
    })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.refresh') }))
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    expect(g.positions).toEqual(before)
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    expect(reads.mock.calls.map(c => c[1])).toEqual(Array(3).fill(reads.mock.calls[0][1]))
    expect(screen.getByTestId('memory-graph-read-error')).toBe(notice)
    expect(g.positions).toEqual(before)
    await act(async () => { release() })
    await drawn(NODES.length - 1)
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
  })

  it('does not show an off-screen refresh failure while a drawn tile in view awaits its read', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(3000), revision: 'R1' } as never)
    renderTab()
    await drawn()
    await zoomIn(graph(), 4)
    const page = { status: 'ready', layout: 'L1', nodes: NODES, cursor: null }
    let release!: () => void, reject!: (e: Error) => void
    const visible = new Promise<void>(resolve => { release = resolve })
    const outside = new Promise<void>((_, fail) => { reject = fail })
    const reads = vi.mocked(api.memoryGraphNodes)
    reads.mockClear().mockImplementation(async (_s, box) => {
      if (box[0] === 0 && box[1] === 0) await visible
      if (box[0] === 60) await outside
      return page as never
    })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.refresh') }))
    await waitFor(() => expect(reads.mock.calls.some(([, b]) => b[0] === 60)).toBe(true), LAZY_INIT)
    expect(reads.mock.calls.some(([, b]) => b[0] === 0 && b[1] === 0)).toBe(true)
    await act(async () => { reject(new Error('offline')) })
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
    await act(async () => { release() })
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
  })

  it('drops an old filter\'s tiles once the last needed tile lands after a Retry', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(3000), revision: 'R1' } as never)
    const reads = vi.mocked(api.memoryGraphNodes)
    reads.mockImplementation(async (_s, _box, o) => ({ status: 'ready', layout: 'L1', nodes: o?.kinds ? [NODES[0]] : NODES, cursor: null }) as never)
    renderTab()
    const g = await drawn()
    await zoomIn(g, 4)
    // The Facts filter leaves its own tiles cached when All is picked again.
    fireEvent.click(screen.getByRole('radio', { name: /Facts/ }))
    await waitFor(() => expect(reads.mock.calls.some(c => c[2]?.kinds?.[0] === 'fact')).toBe(true), LAZY_INIT)
    await drawn(1)
    fireEvent.click(screen.getByRole('radio', { name: /^All/ }))
    await drawn()
    // "aa" is forgotten elsewhere. On Refresh the view's tile fails while the other is out.
    const gone = NODES.slice(1)
    let release!: () => void
    const held = new Promise<void>(resolve => { release = resolve })
    let failed = false
    reads.mockClear().mockImplementation(async (_s, box) => {
      if (box[0] === -30 && box[1] === -30) await held
      else if (box[0] === 0 && box[1] === 0 && !failed) { failed = true; throw new Error('offline') }
      return { status: 'ready', layout: 'L1', nodes: gone, cursor: null } as never
    })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.refresh') }))
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-read-error')).toBeNull(), LAZY_INIT)
    // The last needed tile lands after both passes ended: the old Facts tiles go with it.
    await act(async () => { release() })
    await drawn(gone.length)
  })

  it('reads the nodes again on Refresh at an unchanged revision', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    renderTab()
    await drawn()
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
    await drawn()
  })

  /** Deliver frames until `done` holds, at most `max` of them. */
  async function framesUntil(clock: ReturnType<typeof cameraClock>, done: () => boolean, ms = 0, max = 20) {
    for (let i = 0; i < max && !done(); i++) await clock.frame(ms)
    expect(done()).toBe(true)
  }

  // The relayout's answer either names the new build (L2), or names the build the
  // tab already holds, after a tile read that straddled an adopted rebuild ('changed').
  it.each([['L2', 'L2'], ['changed', 'L1']])('reads the memories again after a relayout at an unchanged revision (tile reply %s), and the next poll reads nothing', async (tileLayout, answerLayout) => {
    let answer = { ...overview(), revision: 'R1' }
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    let releaseTile: (v: unknown) => void = () => {}
    const heldTile = new Promise(r => { releaseTile = r })
    vi.mocked(api.memoryGraphNodes)
      .mockRejectedValueOnce(new Error('offline'))
      .mockReturnValueOnce(heldTile as never)
      .mockResolvedValue({ status: 'ready', layout: answerLayout, nodes: NODES, cursor: null } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await screen.findByText('offline', {}, LAZY_INIT)
      const clock = cameraClock()
      const poll = async () => {
        await act(async () => { void client.invalidateQueries({ queryKey: ['memory-graph'] }) })
        await clock.frame(0)
        await clock.frame(0)
      }
      // Nine minutes on, a same-revision poll asks again for the failed tile.
      await clock.frame(9 * 60_000)
      await poll()
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
      // That tile answers from another build: the tab relayouts.
      answer = { ...overview(), layout: answerLayout, revision: 'R1' }
      await act(async () => { releaseTile({ status: 'ready', layout: tileLayout, nodes: NODES, cursor: null }); await heldTile })
      await framesUntil(clock, () => vi.mocked(api.memoryGraphNodes).mock.calls.length >= 3)
      await framesUntil(clock, () => graph().positions.length === NODES.length * 2)
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3)
      expect(reconciles()).toEqual([false, false, false])
      // Two minutes later, eleven after the first read: the relayout's read counts
      // as the last full read, so the poll keeps everything and asks for no reconcile.
      await clock.frame(2 * 60_000)
      await poll()
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3)
      expect(reconciles()).toEqual([false, false, false, false])
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('keeps every tile drawn through a write and a same-revision poll while one tile is still out, with no hold', async () => {
    motion.reduced = true
    let answer = { ...overview(3000), revision: 'R1' }
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    const inBox = (box: number[]) => NODES.filter(n => n.x >= box[0] && n.x < box[2] && n.y >= box[1] && n.y < box[3])
    let hold = false
    let releaseTile: (v: unknown) => void = () => {}
    const heldTile = new Promise(r => { releaseTile = r })
    let heldBox: number[] | null = null
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => {
      if (hold && heldBox === null && inBox(box).some(n => n.id === 'aa')) { heldBox = box; return heldTile }
      return Promise.resolve({ status: 'ready', layout: 'L1', nodes: inBox(box), cursor: null })
    }) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      const firstRead = vi.mocked(api.memoryGraphNodes).mock.calls.length
      const clock = cameraClock()
      const timers = vi.spyOn(window, 'setTimeout')
      const poll = async () => {
        await act(async () => { void client.invalidateQueries({ queryKey: ['memory-graph'] }) })
        await clock.frame(0)
        await clock.frame(0)
      }
      const holdTimers = () => timers.mock.calls.filter(c => c[1] === 15_050).length
      // A write: R1 -> R2 under one build re-reads every tile; the tile holding 'aa' stays out.
      hold = true
      answer = { ...overview(3000), revision: 'R2' }
      const before = [...g.positions]
      await poll()
      expect(heldBox).not.toBeNull()
      const secondRead = vi.mocked(api.memoryGraphNodes).mock.calls.length
      expect(secondRead).toBe(2 * firstRead)
      expect(holdTimers()).toBe(0)
      // A same-revision poll five seconds later: nothing read again, nothing cleared.
      await clock.frame(5_000)
      await poll()
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(3)
      expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(secondRead)
      expect(holdTimers()).toBe(0)
      expect([...g.positions]).toEqual(before)
      // The tile that was out answers and is drawn once, in place.
      g.positionHistory.length = 0
      await act(async () => { releaseTile({ status: 'ready', layout: 'L1', nodes: inBox(heldBox!), cursor: null }); await heldTile })
      await framesUntil(clock, () => g.positionHistory.length > 0, 100)
      await clock.frame(1_000)
      expect(g.positionHistory).toHaveLength(1)
      expect([...g.positions].length).toBe(NODES.length * 2)
      expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(secondRead)
      expect(holdTimers()).toBe(0)
    } finally {
      tab.unmount()
      client.clear()
    }
  })
  // A store gaining vectors places rows one by one: the layout moves from `B.1` to
  // `B.2` (one build, `<built_at>.<placements>`), often faster than its tiles are read.
  it('keeps every memory drawn while a placement re-reads its tiles, however long the reads take', async () => {
    motion.reduced = true
    let answer = { ...overview(), layout: 'B.1', revision: 'R1' }
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B.1', nodes: NODES, cursor: null } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      const clock = cameraClock()
      // Every read from now on stays out.
      vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(() => {})) as never)
      answer = { ...overview(), layout: 'B.2', revision: 'R2' }
      await act(async () => { void client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await framesUntil(clock, () => vi.mocked(api.memoryGraphNodes).mock.calls.length === 2)
      g.drawnCounts.length = 0
      await clock.frame(20_000)
      expect(g.positions.length).toBe(NODES.length * 2)
      expect(g.drawnCounts).toEqual([])
      // A zoom picks the drawn set again from the cache: every memory is still in it.
      fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: '+' })
      fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: '+' })
      for (let i = 0; i < 4; i++) await clock.frame(250)
      expect(g.positions.length).toBe(NODES.length * 2)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('takes a tile read under a later placement of the same build, and re-reads nothing for it', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B.1', revision: 'R1' } as never)
    const moved = NODES.map(n => (n.id === 'cc' ? { ...n, x: 10, y: -30 } : n))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B.2', nodes: moved, cursor: null } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      await act(async () => {})
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1)
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
      const i = 2 * NODES.findIndex(n => n.id === 'cc')
      expect([g.positions[i], g.positions[i + 1]]).toEqual([10, -30])
    } finally {
      tab.unmount()
      client.clear()
    }
  })
})

describe('a memory removed elsewhere leaves the graph after the re-read pass, whatever tiles were cached before', () => {
  /** The store as the server answers it now; reads return the rows in the box and filter. */
  let rows = NODES
  const inBox = (box: number[]) => (r: { x: number; y: number }) => r.x >= box[0] && r.x < box[2] && r.y >= box[1] && r.y < box[3]
  const KIND: Record<string, string> = { fact: 'fact', lesson: 'lesson', episode: 'episode' }
  function serve() {
    rows = NODES
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[], o: { kinds?: string[] }) => Promise.resolve({
      status: 'ready', layout: 'L1', cursor: null,
      nodes: rows.filter(inBox(box)).filter(r => !o?.kinds || o.kinds.includes(KIND[r.kind])),
    })) as never)
  }
  async function open(first: Record<string, unknown>) {
    let answer = first
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => { tab.unmount(); client.clear() })
    const g = await drawn()
    /** The store changed: the overview answers `next`. */
    const change = async (next: Record<string, unknown>) => {
      answer = next
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    }
    return { g, change }
  }
  const gone = (g: FakeGraph) => waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)

  it('after another kind filter was used', async () => {
    serve()
    const { g, change } = await open({ ...overview(), revision: 'R1' })
    fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
    await waitFor(() => expect(g.positions.length).toBe(2), LAZY_INIT)
    fireEvent.click(screen.getByRole('radio', { name: /^All/ }))
    await waitFor(() => expect(g.positions.length).toBe(6), LAZY_INIT)
    rows = NODES.filter(n => n.id !== 'bb')
    await change({ ...overview(), revision: 'R2' })
    await gone(g)
  })

  it('after the layout bounds moved under one build, keeping the picture until the pass ends and the cache at the needed tiles', async () => {
    serve()
    const big = (bounds: number[], revision: string) => ({ ...overview(5000), bounds, revision })
    const { g, change } = await open(big([-60, -60, 60, 60], 'R1'))
    const contexts = vi.spyOn(NodeCache.prototype, 'add')
    onTestFinished(() => contexts.mockRestore())
    // The new bounds' tiles answer only when the test lets them: the old picture stays meanwhile.
    const held: (() => void)[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => new Promise(r => { held.push(() => r({ status: 'ready', layout: 'L1', cursor: null, nodes: rows.filter(inBox(box)) })) })) as never)
    rows = NODES.filter(n => n.id !== 'bb')
    await change(big([-60, -60, 66, 60], 'R2'))
    await waitFor(() => expect(held.length).toBeGreaterThan(0), LAZY_INIT)
    expect(g.positions.length).toBe(6)
    serve(); rows = NODES.filter(n => n.id !== 'bb')
    await act(async () => { for (const r of held) r() })
    await gone(g)
    // More bounds moves: the cache holds only the tiles the last bounds need.
    for (const [i, x] of [70, 75, 81].entries()) {
      await change(big([-60, -60, x, 60], `R${3 + i}`))
      await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.some(([, box]) => (box as number[])[2] > x - 1)).toBe(true), LAZY_INIT)
    }
    const cache = contexts.mock.contexts.at(-1) as NodeCache
    const bounds: [number, number, number, number] = [-60, -60, 81, 60]
    await waitFor(() => expect(cache.tileCount).toBe(tilesFor(bounds, gridStep(bounds)).length), LAZY_INIT)
    expect(g.positions.length).toBe(4)
  })

  it('after the bounds shrank away from the camera under one build: every tile is read again', async () => {
    serve()
    const big = (bounds: number[], revision: string) => ({ ...overview(5000), bounds, revision })
    const { g, change } = await open(big([-60, -60, 60, 60], 'R1'))
    // Every memory the camera shows was forgotten elsewhere; the store's rest lies
    // far outside the view, so the camera no longer meets the new bounds.
    rows = [node('dd', 'fact', 1030, 1030)]
    await change(big([1000, 1000, 1060, 1060], 'R2'))
    await waitFor(() => expect(g.positions.length).toBe(2), LAZY_INIT)
    expect([...g.positions]).toEqual([1030, 1030])
  })

  it('after a store total crossed one page', async () => {
    serve()
    const { g, change } = await open({ ...overview(), revision: 'R1' })
    rows = NODES.filter(n => n.id !== 'bb')
    // Read whole as one page before; read by grid tiles now.
    await change({ ...overview(5000), revision: 'R2' })
    await gone(g)
  })
})

describe('a memory the overview names as gone leaves every reader at once, whatever the tile reads do', () => {
  /** An overview at `revision` whose `gone` names what left since the last one. */
  const at = (revision: string, gone?: string[] | null, more: Record<string, unknown> = {}) =>
    ({ ...overview(), revision, gone_at: `T${revision}`, ...(gone === undefined ? {} : { gone }), ...more })
  async function open(first: Record<string, unknown>) {
    let answer = first
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => { tab.unmount(); client.clear() })
    const g = await drawn()
    const change = async (next: Record<string, unknown>) => {
      answer = next
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    }
    return { g, change }
  }
  /** Every later tile read waits for the test, so no re-read pass ever ends. */
  function holdReads() {
    const held: ((rows: typeof NODES) => void)[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { held.push(rows => r({ status: 'ready', layout: 'L1', cursor: null, nodes: rows })) })) as never)
    return held
  }
  const drawnIds = (g: FakeGraph) => g.positions.length / 2

  it('sends the token it holds, and drops a gone memory while revisions come faster than any pass (8f38b309)', async () => {
    const { g, change } = await open(at('R1'))
    const held = holdReads()
    await change(at('R2', []))
    // R2 is taken: its tiles are being read again, and that pass never ends.
    await waitFor(() => expect(held.length).toBeGreaterThan(0), LAZY_INIT)
    await change(at('R3', ['bb']))
    await waitFor(() => expect(drawnIds(g)).toBe(2), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)?.[1]).toEqual({ goneSince: 'TR2' })
  })

  it('drops a gone memory whose re-read tile failed (552e3d68)', async () => {
    const { g, change } = await open(at('R1'))
    vi.mocked(api.memoryGraphNodes).mockRejectedValue(new Error('down'))
    await change(at('R2', ['bb']))
    await waitFor(() => expect(drawnIds(g)).toBe(2), LAZY_INIT)
  })

  it('drops a gone memory when the bounds shrank away from the camera and no new tile came back (7350ebbb)', async () => {
    const { g, change } = await open(at('R1'))
    holdReads()
    await change(at('R2', ['bb'], { bounds: [1000, 1000, 1060, 1060] }))
    await waitFor(() => expect(drawnIds(g)).toBe(2), LAZY_INIT)
  })

  it('keeps it out when a tile read begun before the overview named it lands after', async () => {
    const { g, change } = await open(at('R1'))
    const held = holdReads()
    await change(at('R2', []))
    await waitFor(() => expect(held.length).toBeGreaterThan(0), LAZY_INIT)
    await change(at('R3', ['bb']))
    await waitFor(() => expect(drawnIds(g)).toBe(2), LAZY_INIT)
    await act(async () => { for (const r of held) r(NODES) })
    await act(async () => {})
    expect(drawnIds(g)).toBe(2)
  })

  it('lights no search hit of it when the search was asked before the overview named it', async () => {
    const { g, change } = await open(at('R1'))
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSearch).mockImplementationOnce((() => new Promise(r => { answer = r })) as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', x: 0, y: 40, cluster: 0, score: 1 }], total: 1 } as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(1), LAZY_INIT)
    await change(at('R2', ['bb']))
    await waitFor(() => expect(drawnIds(g)).toBe(2), LAZY_INIT)
    // The held answer still names the forgotten memory: it is asked again, not lit.
    await act(async () => { answer({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }, { id: 'cc', x: 0, y: 40, cluster: 0, score: 0.5 }], total: 2 }) })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(2), LAZY_INIT)
    expect((await screen.findByTestId('memory-graph-lit')).textContent).toBe('1 found')
  })

  it('forgets a gone list in one pass over the node cache', async () => {
    const { g, change } = await open(at('R1'))
    const one = vi.spyOn(NodeCache.prototype, 'forget')
    const all = vi.spyOn(NodeCache.prototype, 'forgetAll')
    onTestFinished(() => { one.mockRestore(); all.mockRestore() })
    await change(at('R2', ['aa', 'bb']))
    await waitFor(() => expect(drawnIds(g)).toBe(1), LAZY_INIT)
    expect(all.mock.calls.map(c => c[0])).toEqual([['aa', 'bb']])
    expect(one).not.toHaveBeenCalled()
  })

  it('closes its opened detail and drops its hover title', async () => {
    const { g, change } = await open(at('R1'))
    act(() => g.config.onPointMouseOver!(1))
    expect(screen.getByTestId('memory-graph-hover')).toBeTruthy()
    act(() => g.config.onPointClick!(1))
    await screen.findByTestId('memory-graph-detail')
    await change(at('R2', ['bb']))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
    expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
  })

  it('drops the whole picture and reads it again when the server cannot say what left', async () => {
    const { g, change } = await open(at('R1'))
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    holdReads()
    await change(at('R2', null))
    await waitFor(() => expect(drawnIds(g)).toBe(0), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads)
  })

  it.each([0, Infinity])('a kept picture acts on nothing until this mount\'s first overview, and asks with the kept token (staleTime %s)', async staleTime => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(at('R1') as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime } } })
    onTestFinished(() => client.clear())
    const a = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    await drawn()
    a.unmount()
    // Back on the tab: the kept tiles are drawn at once; the overview read it starts waits.
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => new Promise(r => { answer = r })) as never)
    const again = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => again.unmount())
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
    const g = cosmos.instances[1]
    await waitFor(() => expect(g.positions.length).toBe(6), LAZY_INIT)
    await waitFor(() => expect(vi.mocked(api.memoryGraphOverview).mock.calls.at(-1)?.[1]).toEqual({ goneSince: 'TR1' }), LAZY_INIT)
    act(() => g.config.onPointMouseOver!(1))
    act(() => g.config.onPointClick!(1))
    // Nor does the keyboard: no arrow focuses a dot of it, so no title is announced.
    const canvas = screen.getByTestId('memory-graph-canvas')
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await act(async () => {})
    expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
    expect(screen.queryByTestId('memory-graph-detail')).toBeNull()
    expect(canvas.getAttribute('aria-activedescendant') ?? '').toBe('')
    expect(g.config.focusedPointIndex ?? -1).toBe(-1)
    await act(async () => { answer(at('R1', ['bb'])) })
    await waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)
  })
})

describe('small fixes of the dots-only review', () => {
  it('names a topic with no name by its count alone on hover', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), clusters: [{ ...overview().clusters[0], label: null }] } as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(1))
    const lines = [...screen.getByTestId('memory-graph-hover').children].map(c => c.textContent)
    expect(lines[0]).toBe('bb text')
    expect(lines.at(-1)).toMatch(/^3\b/)
  })

  it("drops another store's kept tiles when a tab for a different store mounts", async () => {
    // With a revision, a return of the same store would draw its kept tiles.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    onTestFinished(() => client.clear())
    const tab = (store: string) => <QueryClientProvider client={client}><MemoryGraphTab store={store} /></QueryClientProvider>
    const a = render(tab('member-a'))
    await drawn()
    a.unmount()
    // Store b's tab mounts: a's kept tiles go. A second tab for a then has nothing kept to draw.
    const b = render(tab('member-b'))
    onTestFinished(() => b.unmount())
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const again = render(tab('member-a'))
    onTestFinished(() => again.unmount())
    await waitFor(() => expect(cosmos.instances).toHaveLength(3), LAZY_INIT)
    await act(async () => {})
    expect(cosmos.instances[2].positions.length).toBe(0)
  })

  it.each([
    ['the same build', 'B1.1', 3],
    ['another build', 'B2.0', 0],
  ])('decides on kept tiles at the first overview when the overview was dropped while away: %s', async (_, layout, kept) => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    const first = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const a = render(<QueryClientProvider client={first}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    await drawn()
    a.unmount()
    // The overview query is gone (garbage-collected while the page was away).
    first.clear()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout, revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const second = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    onTestFinished(() => second.clear())
    const again = render(<QueryClientProvider client={second}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => again.unmount())
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
    // The tiles are read again either way; only another build drops what was kept.
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalled(), LAZY_INIT)
    await act(async () => {})
    expect(cosmos.instances[1].positions.length).toBe(kept * 2)
  })

  it('reads the overview again when a search answers under a newer placement of the same build', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    renderTab()
    await drawn()
    // A bot wrote a memory: the search reconciles and answers under the newer placement.
    const added = node('dd', 'fact', 10, 10)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'B1.1', matches: [{ id: 'dd', x: 10, y: 10 }], total: 1 } as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(4), layout: 'B1.1', revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', nodes: [...NODES, added], cursor: null } as never)
    const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'dd' } })
    // The hit gets its dot: the overview is read again and the tiles with it.
    await waitFor(() => expect(graph().positions.length).toBe(8), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(reads + 1)
  })

  it('leaves the camera where it is when the same search answers under a newer placement of the same build', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'B1.0', matches: [{ id: 'aa', x: -50, y: 0 }], total: 1 } as never)
    // Reduced motion: a camera move is one step, so the flight is one transform.
    motion.reduced = true
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => { tab.unmount(); client.clear() })
    const g = await drawn()
    const fitted = { ...g.view }
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'aa' } })
    // The new query flies to what lit up.
    await waitFor(() => expect(g.view).not.toEqual(fitted), LAZY_INIT)
    const camera = { ...g.view }
    const settled = g.ks.length
    // A bot wrote a memory: the next overview poll names a newer placement of the same build.
    const added = node('dd', 'fact', 10, 10)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(4), layout: 'B1.1', revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', nodes: [...NODES, added], cursor: null } as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'B1.1', matches: [{ id: 'aa', x: -50, y: 0 }, { id: 'dd', x: 10, y: 10 }], total: 2 } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    // The same query is read again for its lights.
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(2), LAZY_INIT)
    expect((await screen.findByTestId('memory-graph-lit')).textContent).toBe('2 found')
    await waitFor(() => expect(graph().positions.length).toBe(8), LAZY_INIT)
    // Every camera handed to the canvas since is the one the flight left.
    expect(new Set(g.ks.slice(settled))).toEqual(new Set([camera.k]))
    expect(g.view).toEqual(camera)
  })

  it('starts no new pass after the tab unmounted', async () => {
    motion.reduced = true
    const held: (() => void)[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { held.push(() => r({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null })) })) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    await waitFor(() => expect(held.length).toBe(1), LAZY_INIT)
    // A view change while the pass runs asks for another pass.
    await zoomIn(graph(), 1)
    view.unmount()
    const calls = vi.mocked(api.memoryGraphNodes).mock.calls.length
    await act(async () => { for (const r of held) r() })
    // The pass ends in promise jobs, and its `finally` asks for the next pass at
    // once: flushing those jobs is the moment a new read would have been made.
    for (let i = 0; i < 10; i++) await act(async () => {})
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(calls)
    client.clear()
  })
})

describe('the fixes of the first CI round', () => {
  const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
    Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
    act(() => { target.dispatchEvent(event) })
  }
  const dragBox = () => {
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
  }
  /** The status that offers the hand-off to the Memories tab, once a box is selected. */
  const handOff = () => waitFor(() => {
    const found = screen.getAllByRole('status').map(s => within(s).queryByRole('button', { name: /Show in Memories/ })).find(Boolean)
    expect(found).toBeTruthy()
    return found!
  })

  it('selects a box counted after a write elsewhere, once the overview is read again', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    const jump = renderTab()
    await drawn()
    dragBox()
    fireEvent.click(await handOff())
    expect(jump).toHaveBeenLastCalledWith([], undefined, expect.objectContaining({ layout: 'B1.0', count: 2 }))
    // A bot writes a memory: the server places it, the page's overview is still the last one.
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B1.1', count: 3 } as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1', revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', nodes: NODES, cursor: null } as never)
    const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
    dragBox()
    // One more overview read, one more count of the same box, and it is selected.
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(3), LAZY_INIT)
    fireEvent.click(await handOff())
    expect(jump).toHaveBeenLastCalledWith([], undefined, expect.objectContaining({ layout: 'B1.1', count: 3 }))
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(reads + 1)
    const boxes = vi.mocked(api.memoryGraphSelect).mock.calls.map(c => c[1])
    expect(boxes).toHaveLength(3)
    expect(boxes[2]).toEqual(boxes[1])
  })

  it('counts a box once more at most: a second newer placement clears it', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    renderTab()
    await drawn()
    // The server is always one placement ahead of every overview the page reads.
    let placed = 1
    vi.mocked(api.memoryGraphSelect).mockImplementation((() => Promise.resolve({ status: 'ready', layout: `B1.${placed++}`, count: 3 })) as never)
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve({ ...overview(), layout: `B1.${placed - 1}`, revision: `R${placed}` })) as never)
    dragBox()
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    await waitFor(() => expect(screen.queryByTestId('memory-graph-box')).toBeNull(), LAZY_INIT)
    for (let i = 0; i < 10; i++) await act(async () => {})
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2)
  })

  it('says the graph is loading while its first read runs, and not on a re-read with memories drawn', async () => {
    let answer = { ...overview(), revision: 'R1' }
    vi.mocked(api.memoryGraphOverview).mockImplementation((() => Promise.resolve(answer)) as never)
    const held: (() => void)[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { held.push(() => r({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null })) })) as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => { tab.unmount(); client.clear() })
    await waitFor(() => expect(held).toHaveLength(1), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-reading')).toBeTruthy()
    await act(async () => { for (const r of held.splice(0)) r() })
    await drawn()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-reading')).toBeNull())
    // The store changed: its tiles are read again with every memory still drawn.
    answer = { ...overview(), revision: 'R2' }
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await waitFor(() => expect(held).toHaveLength(1), LAZY_INIT)
    expect(screen.queryByTestId('memory-graph-reading')).toBeNull()
    expect(graph().positions.length).toBe(6)
  })
})
