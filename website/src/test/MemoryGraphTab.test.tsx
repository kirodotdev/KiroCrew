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
import MemoryGraphTab, { MOTION_MS, SEARCH_DEBOUNCE_MS, dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { ActivityRunner } from '../pages/overview/memoryGraph/graphActivityRunner'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { DIM_ALPHA } from '../pages/overview/memoryGraph/graphLight'
import { fmtNumber } from '../i18n/format'
import { NodeCache, PAGE_ROWS } from '../pages/overview/memoryGraph/nodeCache'

/** A store larger than the 50,000 rows the canvas once drew as discs. */
const BIG = 100_000

const node = (id: string, kind: 'episode' | 'fact' | 'lesson', x: number, y: number, weight = 1) => ({
  id, kind, x, y, cluster: 0, weight, label: `${id} text`, ref: `${id.padEnd(10, '0')}`.slice(0, 10),
  record: { kind: kind === 'lesson' ? 'directive' : kind, id },
})
const NODES = [node('aa', 'fact', -50, 0), node('bb', 'lesson', 50, 0), node('cc', 'episode', 0, 40, 0.1)]
/** Too many memories on screen to title each: the view names its topic instead. */
const CROWD = Array.from({ length: 400 }, (_, i) => node(`m${i}`, 'fact', (i % 20) * 4 - 40, Math.floor(i / 20) * 4 - 40))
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

describe('the memory graph over every memory', () => {
  it('draws the server positions of the nodes in view, for the named store', async () => {
    renderTab()
    const g = await drawn()
    expect(vi.mocked(api.memoryGraphNodes).mock.calls[0][0]).toBe('member-a')
    expect([...g.positions]).toEqual(NODES.flatMap(n => [n.x, n.y]))
    expect(g.config.enableSimulation).toBe(false)
  })

  it("leaves the camera to the tab: cosmos.gl's own zoom starts no gesture", async () => {
    renderTab()
    const g = await drawn()
    expect(g.config.enableZoom).toBe(false)
    expect(g.zoomInstance.behavior.accept?.()).toBe(false)
  })

  it('refetches the overview when the memory-graph query family is invalidated', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await drawn()
      expect(api.memoryGraphOverview).toHaveBeenCalledExactlyOnceWith('member-a')
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES, cursor: null } as never)

      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })

      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2)
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
      await drawn()
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('keeps the last picture while a new layout is read, then moves every mark from where it was', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      const before = [...g.positions]
      const moved = NODES.map(n => ({ ...n, x: n.x + 10, y: n.y - 5 }))
      let answer: (v: unknown) => void = () => {}
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
      vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
      g.positionHistory.length = 0
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
      // Nothing of the old picture goes while the new tiles are on their way.
      expect(g.positionHistory.every(p => p.length === before.length)).toBe(true)
      expect([...g.positions]).toEqual(before)
      g.renders.length = 0
      await act(async () => { answer({ status: 'ready', layout: 'L2', nodes: moved, cursor: null }) })
      await waitFor(() => expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
      // The marks start where they were drawn and move to their new places.
      const starts = g.positionHistory.at(-2)!
      expect([...starts]).toEqual(before)
      expect(g.renders).toContain(900)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('does not count a box drawn over the held picture on the new layout', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await drawn()
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
      vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
      vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L2', count: 9 } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
      const canvas = screen.getByTestId('memory-graph-canvas')
      pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 200, clientY: 150 })
      pointer('pointerup', window, { clientX: 200, clientY: 150 })
      // The box was drawn over L1's marks, so L2 cannot count it.
      await act(async () => {})
      expect(api.memoryGraphSelect).not.toHaveBeenCalled()
      expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('reads the view on the next overview after a relayout whose overview read failed', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    // The first tile names a newer build, so the tab relayouts; that overview read fails.
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(overview() as never).mockRejectedValueOnce(new Error('offline'))
    vi.mocked(api.memoryGraphNodes).mockResolvedValueOnce({ status: 'ready', layout: 'L2', nodes: NODES, cursor: null } as never)
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2), LAZY_INIT)
      await act(async () => { await Promise.resolve() })
      const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
      // A Memories-tab write: the same build, so only the effect reads the view again.
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      // The failed relayout left nothing pending: this overview reads the view again.
      await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads), LAZY_INIT)
      await drawn()
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('draws the moved memories when a search reply relayouts a store over the far budget', async () => {
    motion.reduced = true
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(2 * BIG) as never)
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      // A store this big draws its memories at the far view too, never a disc.
      const g = await drawn()
      const clock = cameraClock()
      for (let i = 0; i < 8; i++) await clock.settle()
      expect([...g.positions]).toEqual(NODES.flatMap(n => [n.x, n.y]))
      // The search answers from a newer build whose memories moved.
      const moved = NODES.map(n => ({ ...n, x: n.x + 3, y: n.y + 2 }))
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(2 * BIG), layout: 'L2' } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: moved, cursor: null } as never)
      vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L2', matches: [], total: 0 } as never)
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
      await clock.frame(SEARCH_DEBOUNCE_MS)
      for (let i = 0; i < 6; i++) await clock.frame(250)
      expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2)
      expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y]))
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it.each(['forget', 'edit'] as const)('refreshes cached nodes after a Memories tab %s with the same layout revision', async action => {
    const cached = vi.spyOn(NodeCache.prototype, 'all')
    onTestFinished(() => cached.mockRestore())
    motion.reduced = true
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      await zoomIn(g, 2)
      const view = { ...g.view }
      const nextNodes = action === 'forget' ? [NODES[0], NODES[2]] : NODES.map(n => n.id === 'bb' ? { ...n, label: 'Updated lesson' } : n)
      // A text edit leaves the entire overview unchanged, not just its layout.
      vi.mocked(api.memoryGraphOverview).mockResolvedValue((action === 'forget' ? { ...overview(), totals: { fact: 1, episode: 1 }, clusters: [{ ...overview().clusters[0], count: 2 }], bounds: [-60, -60, 60, 45] } : overview()) as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: nextNodes, cursor: null } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect(cached.mock.results.at(-1)?.value).toEqual(nextNodes), LAZY_INIT)
      await waitFor(() => expect([...g.positions]).toEqual(nextNodes.flatMap(n => [n.x, n.y])), LAZY_INIT)
      if (action === 'edit') {
        act(() => g.config.onPointMouseOver!(indexOf('bb')))
        expect(screen.getByTestId('memory-graph-hover').firstElementChild!.textContent).toBe('Updated lesson')
      }
      expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
      expect(graph()).toBe(g)
      expect(g.view).toEqual(view)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('names a fact on the canvas by its key over two lines, never cut, and keeps the whole label for hover', async () => {
    const long = { ...node('dd', 'fact', 0, -40), label: 'pref.kirocrew.cli_help_probe_is_policy_blocked = true', record: { kind: 'fact', id: 'pref.kirocrew.cli_help_probe_is_policy_blocked' } }
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [...NODES, long], cursor: null } as never)
    renderTab()
    await drawn(NODES.length + 1)
    const name = (await screen.findByText(/^cli help probe/, {}, LAZY_INIT)).parentElement!
    // Whole words over two lines: the full title, no ellipsis.
    expect(name.children.length).toBe(2)
    expect([...name.children].map(c => c.textContent).join(' ')).toBe('cli help probe is policy blocked')
    expect(name.className).not.toContain('truncate')
    expect(screen.queryByText(/pref\.kirocrew\.cli_help/)).toBeNull()
  })

  it('draws a thin link between related memories, once, faint at the overview and lit on hover', async () => {
    const linked = [
      { ...NODES[0], links: [['bb', 0.9]] }, { ...NODES[1], links: [['aa', 0.9], ['zz', 0.9]] }, NODES[2],
    ]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: linked, cursor: null } as never)
    motion.reduced = true
    renderTab()
    const g = await drawn()
    // With the whole store in view a memory's own links wait for the first level.
    expect([...g.links]).toEqual([])
    await zoomIn(g, 3)
    // bb's link to zz, a memory not drawn, is left out; aa-bb is drawn once.
    await waitFor(() => expect([...g.links]).toEqual([indexOf('aa'), indexOf('bb')]))
    expect(g.config.curvedLinks).toBe(true)
    const overview = g.linkColors[3]
    expect(overview).toBeGreaterThan(0)
    expect(overview).toBeLessThan(0.2)
    act(() => g.config.onPointMouseOver!(indexOf('aa')))
    expect(g.linkColors[3]).toBeGreaterThan(overview)
  })

  it('keeps the link between two topics drawn, under the memory links, as the view zooms in', async () => {
    const two = [
      { ...node('a1', 'fact', -40, 0), cluster: 0, links: [['b1', 0.9], ['a2', 0.95]] }, { ...node('a2', 'fact', -36, 4), cluster: 0, links: [['a1', 0.95]] },
      { ...node('b1', 'fact', 40, 0), cluster: 1, links: [['a1', 0.9], ['b2', 0.95]] }, { ...node('b2', 'fact', 36, 4), cluster: 1, links: [['b1', 0.95]] },
    ]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), totals: { fact: 4 },
      clusters: [{ id: 0, x: -38, y: 2, r: 30, count: 2, label: 'left' }, { id: 1, x: 38, y: 2, r: 30, count: 2, label: 'right' }],
      bounds: [-60, -60, 60, 60] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: two, cursor: null } as never)
    motion.reduced = true
    renderTab()
    const g = await drawn(4)
    const at = (id: string) => two.findIndex(n => n.id === id)
    const indexOf = at
    const pairs = () => Array.from({ length: g.links.length / 2 }, (_, i) => [g.links[i * 2], g.links[i * 2 + 1]].sort().join('-'))
    const hub = [indexOf('a1'), indexOf('b1')].sort().join('-')
    expect(pairs()).toContain(hub)
    // A cluster link stays when the memories' own links take over, and stays fainter than them.
    for (let step = 0; step < 4; step++) await zoomIn(g, 1)
    await waitFor(() => expect(pairs()).toContain([indexOf('a1'), indexOf('a2')].sort().join('-')))
    expect(pairs()).toContain(hub)
    const alphaOf = (key: string) => g.linkColors[pairs().indexOf(key) * 4 + 3]
    expect(alphaOf(hub)).toBeGreaterThan(0)
    expect(alphaOf(hub)).toBeLessThan(alphaOf([indexOf('a1'), indexOf('a2')].sort().join('-')))
    // cosmos.gl keeps a trace of a link longer on screen than its range.
    expect(g.config.linkVisibilityMinTransparency).toBeGreaterThan(0)
  })

  it('dims a topic link between two misses while a search is lit, as it dims the other links', async () => {
    const two = [
      { ...node('a1', 'fact', -40, 0), cluster: 0, links: [['b1', 0.9], ['a2', 0.95]] }, { ...node('a2', 'fact', -36, 4), cluster: 0, links: [['a1', 0.95]] },
      { ...node('b1', 'fact', 40, 0), cluster: 1, links: [['a1', 0.9], ['b2', 0.95]] }, { ...node('b2', 'fact', 36, 4), cluster: 1, links: [['b1', 0.95]] },
    ]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), totals: { fact: 4 },
      clusters: [{ id: 0, x: -38, y: 2, r: 30, count: 2, label: 'left' }, { id: 1, x: 38, y: 2, r: 30, count: 2, label: 'right' }],
      bounds: [-60, -60, 60, 60] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: two, cursor: null } as never)
    // Two far hits not drawn here keep the camera on the whole store, so only the light changes.
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', total: 3,
      matches: [{ id: 'a2', x: -36, y: 4 }, { id: 'far1', x: -60, y: -60 }, { id: 'far2', x: 60, y: 60 }] } as never)
    motion.reduced = true
    renderTab()
    const g = await drawn(4)
    const indexOf = (id: string) => two.findIndex(n => n.id === id)
    const pairs = () => Array.from({ length: g.links.length / 2 }, (_, i) => [g.links[i * 2], g.links[i * 2 + 1]].sort().join('-'))
    const hub = [indexOf('a1'), indexOf('b1')].sort().join('-')
    expect(pairs()).toContain(hub)
    const alphaOf = (key: string) => g.linkColors[pairs().indexOf(key) * 4 + 3]
    const before = alphaOf(hub)
    expect(before).toBeGreaterThan(0)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    // Neither end of the topic link is a hit, so it fades with the rest.
    await waitFor(() => expect(alphaOf(hub)).toBeLessThan(before))
  })

  it('opens a tapped memory on the Graph tab in the Memories detail view, and closing keeps the view', async () => {
    motion.reduced = true
    const jump = renderTab()
    const g = await drawn()
    await zoomIn(g, 2)
    const before = { ...g.view }
    act(() => g.config.onPointClick!(indexOf('bb')))
    const panel = await screen.findByTestId('memory-record-detail')
    expect(within(panel).getByText('bb the whole lesson')).toBeTruthy()
    expect(within(panel).getByRole('button', { name: 'Edit' })).toBeTruthy()
    expect(vi.mocked(api.memoryRecords).mock.calls[0][0]).toBe('member-a')
    expect(vi.mocked(api.memoryRecords).mock.calls[0][1]).toEqual({ q: '', kind: 'all', filters: { ref: [NODES[1].ref] } })
    expect(jump).not.toHaveBeenCalled()
    // The graph is still drawn behind it, and closing returns to the same view.
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
    fireEvent.click(within(panel).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    expect(g.view).toEqual(before)
  })

  it('opens the pressed memory when the shown set changes between the press and the click (#46192)', async () => {
    motion.reduced = true
    // cc is a fact here, so the Facts filter leaves aa and cc and moves cc to bb's index.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [NODES[0], NODES[1], { ...NODES[2], kind: 'fact' }], cursor: null } as never)
    renderTab()
    const g = await drawn()
    await zoomIn(g, 2)
    // The press: cosmos.gl picks bb (index 1) and keeps that index for the click.
    pointer('pointerdown', screen.getByTestId('memory-graph-canvas'), { button: 0, clientX: 10, clientY: 10 })
    act(() => g.config.onPointMouseOver!(indexOf('bb')))
    // Before the click, a kind filter drops bb: index 1 now holds cc.
    fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
    await waitFor(() => expect([...g.positions]).toEqual([NODES[0], NODES[2]].flatMap(n => [n.x, n.y])))
    act(() => g.config.onPointClick!(indexOf('bb')))
    await waitFor(() => expect(api.memoryRecords).toHaveBeenCalled())
    expect(vi.mocked(api.memoryRecords).mock.calls.at(-1)![1]).toEqual({ q: '', kind: 'all', filters: { ref: [NODES[1].ref] } })
  })

  it.each(['forget', 'edit'] as const)('refreshes cached nodes after a detail %s with the same layout revision', async action => {
    const cached = vi.spyOn(NodeCache.prototype, 'all')
    onTestFinished(() => cached.mockRestore())
    motion.reduced = true
    // Keep the edited memory on screen at the zoom this test preserves.
    const linked = [{ ...NODES[0], links: [['bb', 0.9]] }, { ...NODES[1], x: 10, links: [['aa', 0.9]] }, NODES[2]]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: linked, cursor: null } as never)
    const changed = { ...RECORD, text: 'Updated lesson', revision: 'r2' }
    vi.mocked(api.memoryEditPreview).mockResolvedValue({
      preview_id: 'detail-preview', expires_at: '2026-12-31T12:00:00Z',
      matched_count: 1, changed_count: 1, unchanged_count: 0,
      entries: [{ before: RECORD, after: action === 'forget' ? null : changed, operation: action === 'forget' ? 'forget' : 'set' }],
      preview_offset: 0, preview_limit: 25, preview_has_more: false, warnings: [],
    } as never)
    const nextNodes = action === 'forget' ? [NODES[0], NODES[2]] : linked.map(n => n.id === 'bb' ? { ...n, label: changed.text } : n)
    vi.mocked(api.memoryEditApply).mockImplementation(async () => {
      vi.mocked(api.memoryRecords).mockResolvedValue({ entries: action === 'forget' ? [] : [changed], total: action === 'forget' ? 0 : 1, has_more: false } as never)
      vi.mocked(api.memoryGraphOverview).mockResolvedValue((action === 'forget' ? { ...overview(), totals: { fact: 1, episode: 1 }, clusters: [{ ...overview().clusters[0], count: 2 }] } : overview()) as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: nextNodes, cursor: null } as never)
      return { changed_count: 1 } as never
    })
    renderTab()
    const g = await drawn()
    await zoomIn(g, 3)
    await waitFor(() => expect([...g.links]).toEqual([0, 1]))
    const view = { ...g.view }
    act(() => g.config.onPointClick!(indexOf('bb')))
    const panel = await screen.findByTestId('memory-record-detail')
    fireEvent.click(within(panel).getByRole('button', { name: action === 'forget' ? 'Forget' : 'Edit', exact: true }))
    const dialog = await screen.findByRole('dialog')
    if (action === 'edit') fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: changed.text } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview changes', exact: true }))
    fireEvent.click(await within(dialog).findByRole('button', { name: action === 'forget' ? 'Forget selected memories: 1' : 'Apply changes (1)', exact: true }))
    await waitFor(() => expect(api.memoryEditApply).toHaveBeenCalledExactlyOnceWith('member-a', 'detail-preview'))
    await waitFor(() => expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBeGreaterThan(1))
    await waitFor(() => expect(cached.mock.results.at(-1)?.value).toEqual(nextNodes), LAZY_INIT)
    if (action === 'forget') {
      await waitFor(() => expect([...g.positions]).toEqual(nextNodes.flatMap(n => [n.x, n.y])), LAZY_INIT)
      expect([...g.links]).toEqual([])
      await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    } else {
      act(() => g.config.onPointMouseOver!(indexOf('bb')))
      expect(screen.getByTestId('memory-graph-hover').firstElementChild!.textContent).toBe(changed.text)
    }
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    expect(g.view).toEqual(view)
  })

  it.each([true, false])('takes a forgotten memory off the canvas when the forget succeeds, before any read (succeeds: %s)', async succeeds => {
    motion.reduced = true
    const linked = [{ ...NODES[0], links: [['bb', 0.9]] }, { ...NODES[1], x: 10, links: [['aa', 0.9]] }, NODES[2]]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: linked, cursor: null } as never)
    vi.mocked(api.memoryEditPreview).mockResolvedValue({
      preview_id: 'detail-preview', expires_at: '2026-12-31T12:00:00Z',
      matched_count: 1, changed_count: 1, unchanged_count: 0,
      entries: [{ before: RECORD, after: null, operation: 'forget' }],
      preview_offset: 0, preview_limit: 25, preview_has_more: false, warnings: [],
    } as never)
    vi.mocked(api.memoryEditApply).mockImplementation(async () => {
      // The re-read the forget asks for never answers: only the forget itself can move the canvas.
      vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(() => {}) as never)
      vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
      if (!succeeds) throw Object.assign(new Error('conflict'), { status: 500 })
      return { changed_count: 1 } as never
    })
    renderTab()
    const g = await drawn()
    await zoomIn(g, 3)
    await waitFor(() => expect([...g.links]).toEqual([0, 1]))
    act(() => g.config.onPointClick!(indexOf('bb')))
    const panel = await screen.findByTestId('memory-record-detail')
    fireEvent.click(within(panel).getByRole('button', { name: 'Forget', exact: true }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview changes', exact: true }))
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Forget selected memories: 1', exact: true }))
    await waitFor(() => expect(api.memoryEditApply).toHaveBeenCalledTimes(1))
    await act(async () => {})
    if (succeeds) {
      // Its dot, its links and its name are gone in the frame the answer lands.
      expect([...g.positions]).toEqual([NODES[0], NODES[2]].flatMap(n => [n.x, n.y]))
      expect([...g.links]).toEqual([])
      await waitFor(() => expect(screen.queryByText('bb text')).toBeNull())
    } else {
      expect([...g.positions]).toEqual(linked.flatMap(n => [n.x, n.y]))
    }
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('shows a failed re-read beside the cached detail after a successful edit', async () => {
    const changed = { ...RECORD, text: 'Updated lesson', revision: 'r2' }
    vi.mocked(api.memoryEditPreview).mockResolvedValue({
      preview_id: 'reread-preview', expires_at: '2026-12-31T12:00:00Z',
      matched_count: 1, changed_count: 1, unchanged_count: 0,
      entries: [{ before: RECORD, after: changed, operation: 'set' }],
      preview_offset: 0, preview_limit: 25, preview_has_more: false, warnings: [],
    } as never)
    vi.mocked(api.memoryEditApply).mockImplementation(async () => {
      vi.mocked(api.memoryRecords).mockRejectedValue(Object.assign(new Error('Memory re-read refused'), { status: 403 }))
      return { changed_count: 1 } as never
    })
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf('bb')))
    const panel = await screen.findByTestId('memory-record-detail')
    fireEvent.click(within(panel).getByRole('button', { name: 'Edit', exact: true }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: changed.text } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview changes', exact: true }))
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Apply changes (1)', exact: true }))

    const detail = screen.getByTestId('memory-graph-detail')
    expect(await within(detail).findByRole('status')).toHaveTextContent('Updated records: 1')
    const error = await within(detail).findByRole('alert')
    expect(error).toHaveTextContent('Memory re-read refused')
    expect(within(error).getByRole('button', { name: 'Ask the agent' })).toBeTruthy()
    expect(within(detail).getByText(RECORD.text)).toBeTruthy()
    expect(api.memoryEditApply).toHaveBeenCalledExactlyOnceWith('member-a', 'reread-preview')
  })

  it('offers the agent hand-off when reading a tapped memory fails', async () => {
    vi.mocked(api.memoryRecords).mockRejectedValue(Object.assign(new Error('Memory read refused'), { status: 403 }))
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf('bb')))
    const panel = await screen.findByTestId('memory-graph-detail')
    expect(within(panel).getByText('Memory read refused')).toBeTruthy()
    expect(within(panel).getByRole('button', { name: 'Ask the agent' })).toBeTruthy()
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
  })

  it('tells a mouse user to hold Space to pan', async () => {
    renderTab()
    await drawn()
    expect(screen.getByTestId('memory-graph-pan-hint').textContent).toBe('Hold Space to pan')
  })

  it('shows no Space hint on a touch screen, which has no Space key', async () => {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(pointer: coarse)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    try {
      renderTab()
      await drawn()
      expect(screen.queryByTestId('memory-graph-pan-hint')).toBeNull()
    } finally { window.matchMedia = was }
  })

  it('joins neighbouring topics, not memories, with the whole store in view', async () => {
    const two = [node('a1', 'fact', -10, 0), node('a2', 'fact', -14, 2), { ...node('b1', 'fact', 10, 0), cluster: 1 }, { ...node('b2', 'fact', 14, 2), cluster: 1 }]
    two[1] = { ...two[1], links: [['b2', 0.9], ['a1', 0.8]] } as never
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), totals: { fact: 4 }, clusters: [{ id: 0, x: -10, y: 0, r: 8, count: 2, label: 'a' }, { id: 1, x: 10, y: 0, r: 8, count: 2, label: 'b' }], bounds: [-20, -20, 20, 20] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: two, cursor: null } as never)
    renderTab()
    const g = await drawn(4)
    // One link, between the memories at the two topics' centres (a1 and b1).
    await waitFor(() => expect([...g.links]).toEqual([0, 2]))
  })

  it('fades an experience by its recall weight and keeps facts and lessons solid', async () => {
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'aa')
    expect(solid).toBeGreaterThan(0.5)
    expect(alphaOf(g, 'bb')).toBe(solid)
    expect(alphaOf(g, 'cc')).toBeLessThan(solid)
    expect(alphaOf(g, 'cc')).toBeGreaterThan(0.1)
  })

  it('draws every memory it read at once on a return to the tab, and reads each tile again in place', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    const tree = <QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>
    const first = render(tree)
    await drawn()
    first.unmount()
    // On the return every read hangs: the kept memories are drawn all the same.
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    const again = render(tree)
    try {
      await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
      await drawn()
      // And they are read again, as stale.
      await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads))
    } finally {
      again.unmount()
      client.clear()
    }
  })

  it('draws each topic whole as a dim round under its dots before any tile lands, then the memories where they are', async () => {
    const arcs: number[][] = []
    const ctx = { setTransform() {}, clearRect() {}, beginPath() {}, fill() {}, arc(...a: number[]) { arcs.push(a) }, globalAlpha: 1, fillStyle: '' }
    const real = HTMLCanvasElement.prototype.getContext
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, kind: string) {
      return this.dataset.testid === 'memory-graph-underlay' && kind === '2d' ? ctx : null
    } as never
    onTestFinished(() => { HTMLCanvasElement.prototype.getContext = real })
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalled(), LAZY_INIT)
    const g = graph()
    // No mark stands in for the memories, but the one topic's round is drawn whole, dim.
    expect(g.positions.length).toBe(0)
    expect(arcs.length).toBeGreaterThan(0)
    expect(arcs.at(-1)!.slice(3)).toEqual([0, 2 * Math.PI])
    expect(ctx.globalAlpha).toBeLessThan(0.5)
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }) })
    await drawn()
    // No opening motion: every memory starts at its own place.
    expect(g.positionHistory.every(p => p.length === 0 || [...p].every((v, i) => v === g.positions[i]))).toBe(true)
    expect(g.renders.every(d => !d)).toBe(true)
  })

  it('lights what the server found by similarity, dims and greys the rest, and names only lit topics', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }, { id: 'cc', x: 0, y: 40, cluster: 0, score: 0.5 }], total: 2 } as never)
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'bb')
    const [r, gr, b] = g.colors.slice(indexOf('aa') * 4, indexOf('aa') * 4 + 3)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' }), { timeout: 3000 })
    await waitFor(() => expect(alphaOf(g, 'aa')).toBeCloseTo(DIM_ALPHA))
    // The best hit is brightest; the weaker one still stands out from the dimmed.
    expect(alphaOf(g, 'bb')).toBeGreaterThanOrEqual(solid)
    expect(alphaOf(g, 'cc')).toBeLessThan(alphaOf(g, 'bb'))
    expect(alphaOf(g, 'cc')).toBeGreaterThan(DIM_ALPHA)
    // A dimmed mark loses its colour: its channels move toward one grey.
    const dim = g.colors.slice(indexOf('aa') * 4, indexOf('aa') * 4 + 3)
    expect(Math.max(...dim) - Math.min(...dim)).toBeLessThan(Math.max(r, gr, b) - Math.min(r, gr, b))
    expect((await screen.findByTestId('memory-graph-lit')).textContent).toBe('2 found')
  })

  it('names only the topics holding hits while a set is lit, each with its hit count', async () => {
    const two = { ...overview(), clusters: [{ id: 0, x: 50, y: 0, r: 20, count: 50, label: 'alpha' }, { id: 1, x: 50, y: 25, r: 20, count: 350, label: 'beta' }] }
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(two as never)
    const left = (i: number) => i < 50
    const many = Array.from({ length: 400 }, (_, i) => ({ ...node(`n${i}`, 'fact', (left(i) ? -55 : 45) + (i % 20) * 0.5, -5 + Math.floor(i / 20) * 0.5), cluster: left(i) ? 0 : 1 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: many, cursor: null } as never)
    const hits = (ids: typeof many, cluster?: number) => ({ status: 'ready', layout: 'L1', matches: ids.map(n => ({ id: n.id, x: n.x, y: n.y, cluster: cluster ?? n.cluster, score: 1 })), total: ids.length })
    vi.mocked(api.memoryGraphSearch).mockResolvedValue(hits(many) as never)
    renderTab()
    await drawn(400)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    expect(await screen.findByText('alpha · 50', {}, { timeout: 3000 })).toBeTruthy()
    expect(screen.getByText('beta · 350')).toBeTruthy()
    // beta's memories are lit but counted to alpha, beside ten of alpha's own:
    // beta holds no hit and loses its name; alpha's stands on one of its memories.
    vi.mocked(api.memoryGraphSearch).mockResolvedValue(hits(many.filter((_, i) => !left(i) || i < 10), 0) as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'other' } })
    expect(await screen.findByText('alpha · 360', {}, { timeout: 3000 })).toBeTruthy()
    // beta's name fades out over its own exit (MOTION_MS of real time), which can
    // still be running when alpha's new count lands: wait for it to leave.
    await waitFor(() => expect(screen.queryByText(/^beta/)).toBeNull(), { timeout: 3000 })
  })

  it('fades into the lit set and back out when the search is cleared, in steps', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'aa')
    const clock = cameraClock()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await clock.frame(SEARCH_DEBOUNCE_MS)
    expect(api.memoryGraphSearch).toHaveBeenCalledWith('member-a', 'needle', { kinds: undefined, mode: 'words' })
    expect(alphaOf(g, 'aa')).toBeCloseTo(solid)
    await clock.frame(MOTION_MS / 2)
    expect(alphaOf(g, 'aa')).toBeCloseTo(solid + (DIM_ALPHA - solid) * 0.875)
    await clock.frame(MOTION_MS / 2)
    expect(alphaOf(g, 'aa')).toBeCloseTo(DIM_ALPHA)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } })
    await clock.frame(SEARCH_DEBOUNCE_MS)
    expect(alphaOf(g, 'aa')).toBeCloseTo(DIM_ALPHA)
    await clock.frame(MOTION_MS / 2)
    expect(alphaOf(g, 'aa')).toBeCloseTo(DIM_ALPHA + (solid - DIM_ALPHA) * 0.875)
    await clock.frame(MOTION_MS / 2)
    expect(alphaOf(g, 'aa')).toBeCloseTo(solid)
    expect(screen.queryByTestId('memory-graph-lit')).toBeNull()
  })

  const read = (detail: Record<string, unknown>) => act(() => { window.dispatchEvent(new CustomEvent('mc:memory-activity', { detail })) })

  it('lights a memory this store recalled, as it happens, and draws nothing while idle', async () => {
    renderTab()
    const g = await drawn()
    const uniforms = (g.config.kcActivity as { clock: number[]; light: number[] })
    // The runner is on, and an idle graph asks for no frame of its own.
    expect(uniforms.light[2]).toBeGreaterThan(0)
    expect(uniforms.clock[2]).toBe(0)
    expect(g.oneFrames).toBe(0)
    read({ store: 'other-store', kind: 'recall', ids: ['bb'], ts: 1 })
    read({ store: 'member-a', kind: 'recall', ids: ['bb', 'not-drawn'], ts: 1 })
    await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
    // The hit at full strength; the frame for another store lit nothing of its own.
    expect(Math.abs(g.imageSizes[indexOf('bb')]) % 1).toBeGreaterThan(0.9)
  })

  it.each(['L1', 'L2'])('after a re-read that moves and reorders the marks (build %s), a recall light stays on its memory only within one build', async layout => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      read({ store: 'member-a', kind: 'recall', ids: ['bb'], ts: 1 })
      await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
      // Every mark moved and in another order: a write elsewhere (L1), or a new build (L2).
      const order = ['bb', ...NODES.map(n => n.id).filter(id => id !== 'bb')]
      const moved = order.map(id => NODES.find(n => n.id === id)!).map(n => ({ ...n, x: n.x + 10, y: n.y - 5 }))
      expect(order.indexOf('bb')).not.toBe(indexOf('bb'))
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout, nodes: moved, cursor: null } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      await waitFor(() => expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
      const strength = (i: number) => (g.imageIndices[i] >= 0 ? Math.abs(g.imageSizes[i]) % 1 : 0)
      const lit = moved.map((n, i) => ({ id: n.id, s: strength(i) })).filter(x => x.s > 0).sort((x, y) => y.s - x.s)
      if (layout === 'L1') {
        // The same build: the strongest light follows bb; its cluster carries only the spread.
        expect(lit[0].id).toBe('bb')
        expect(lit[0].s).toBeGreaterThan(0.9)
      } else {
        // Another build: what was lit belonged to the old marks, so nothing is.
        expect(lit).toEqual([])
      }
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('keeps a recall light when the timer of a hold already released runs out', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    const timers = vi.spyOn(window, 'setTimeout')
    try {
      const g = await drawn()
      const moved = NODES.map(n => ({ ...n, x: n.x + 10, y: n.y - 5 }))
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      // The re-read tiles came back, so the hold is already released.
      await waitFor(() => expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
      const holdEnd = timers.mock.calls.find(([, ms]) => ms === 15_050)?.[0] as (() => void) | undefined
      expect(holdEnd).toBeDefined()
      read({ store: 'member-a', kind: 'recall', ids: ['bb'], ts: 1 })
      await waitFor(() => expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0))
      act(() => { holdEnd!() })
      expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0)
    } finally {
      timers.mockRestore()
      tab.unmount()
      client.clear()
    }
  })

  it('lights no read under reduced motion', async () => {
    motion.reduced = true
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    const uniforms = (g.config.kcActivity as { clock: number[]; light: number[] })
    expect(uniforms.clock[2]).toBe(0)
    expect(uniforms.light[2]).toBe(0)
    read({ store: 'member-a', kind: 'recall', ids: ['bb'], ts: 1 })
    await clock.frame(50)
    expect(g.imageIndices.length).toBe(0)
  })

  it('stops while the tab is hidden and drops what was read then', async () => {
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    onTestFinished(() => visibility.mockRestore())
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    const uniforms = (g.config.kcActivity as { light: number[] })
    expect(uniforms.light[2]).toBe(0)
    read({ store: 'member-a', kind: 'recall', ids: ['bb'], ts: 1 })
    await clock.frame(50)
    expect(g.imageIndices.length).toBe(0)
    visibility.mockReturnValue('visible')
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(uniforms.light[2]).toBeGreaterThan(0)
    await clock.frame(50)
    expect(g.imageIndices.length).toBe(0)
    visibility.mockRestore()
  })

  it('stops while the graph is off screen (scrolled away or its tab hidden) and starts again on it', async () => {
    const observers: IntersectionObserverCallback[] = []
    class FakeObserver { constructor(cb: IntersectionObserverCallback) { observers.push(cb) } observe() {} disconnect() {} }
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    onTestFinished(() => { vi.unstubAllGlobals() })
    renderTab()
    const g = await drawn()
    const uniforms = (g.config.kcActivity as { light: number[] })
    expect(uniforms.light[2]).toBeGreaterThan(0)
    const seen = (on: boolean) => act(() => { for (const cb of observers) cb([{ isIntersecting: on } as IntersectionObserverEntry], {} as IntersectionObserver) })
    seen(false)
    expect(uniforms.light[2]).toBe(0)
    read({ store: 'member-a', kind: 'recall', ids: ['bb'], ts: 1 })
    expect(g.imageIndices.length).toBe(0)
    seen(true)
    expect(uniforms.light[2]).toBeGreaterThan(0)
  })

  it('hands the canvas only the clusters around the view, with links and lights on the right memories', async () => {
    const at = (id: string, x: number, cluster: number, links?: [string, number][]) => ({ ...node(id, 'fact', x, 0), cluster, links })
    const store = [at('l1', -1000, 0), at('l2', -996, 0), at('m1', -3, 1, [['m2', 0.9], ['r1', 0.95]]), at('m2', 3, 1), at('r1', 1000, 2), at('r2', 996, 2)]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), totals: { fact: 6 },
      clusters: [{ id: 0, x: -998, y: 0, r: 6, count: 2, label: 'l' }, { id: 1, x: 0, y: 0, r: 6, count: 2, label: 'm' }, { id: 2, x: 998, y: 0, r: 6, count: 2, label: 'r' }],
      bounds: [-1010, -10, 1010, 10] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: store, cursor: null } as never)
    renderTab()
    const g = await drawn(6)
    const xs = () => Array.from({ length: g.positions.length / 2 }, (_, i) => g.positions[i * 2])
    // Zoomed in on the middle topic: the outer two leave the canvas once it settles.
    await zoomIn(g, 4)
    await waitFor(() => expect(xs()).toEqual([-3, 3]), { timeout: 3000 })
    // Its own link joins its two drawn memories; the link to an undrawn one is gone.
    await waitFor(() => expect([...g.links]).toEqual([0, 1]))
    read({ store: 'member-a', kind: 'recall', ids: ['m2'], ts: 1 })
    await waitFor(() => expect(g.imageIndices[1]).toBeGreaterThanOrEqual(0))
    expect(g.imageIndices).toHaveLength(2)
    // Zoomed back out past the drawn set: every topic is handed over again.
    const canvas = screen.getByTestId('memory-graph-canvas')
    fireEvent.keyDown(canvas, { key: '0' })
    await waitFor(() => expect(xs()).toHaveLength(6), { timeout: 3000 })
  })

  it.each([false, true])('keeps recall lights through a camera repick (changed subset: %s)', async changed => {
    const store = [-1000, -996, -3, 3, 996, 1000].map((x, i) => ({ ...node(`m${i}`, 'fact', x, 0), cluster: Math.floor(i / 2) }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), totals: { fact: 6 },
      clusters: [-998, 0, 998].map((x, id) => ({ id, x, y: 0, r: changed ? 6 : 1200, count: 2, label: `topic${id}` })),
      bounds: [-1010, -10, 1010, 10] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: store, cursor: null } as never)
    renderTab()
    const g = await drawn(6), clock = cameraClock()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const xs = () => Array.from({ length: g.positions.length / 2 }, (_, i) => g.positions[i * 2])
    for (let i = 0; i < 4; i++) {
      fireEvent.keyDown(canvas, { key: '+' })
      await clock.frame(MOTION_MS)
      await clock.settle()
    }
    expect(xs()).toEqual(changed ? [-3, 3] : store.map(n => n.x))
    read({ store: 'member-a', kind: 'recall', ids: ['m3'], ts: 1 })
    await clock.frame(16)
    const oldIndex = xs().indexOf(3)
    const at = g.imageIndices[oldIndex], hold = g.imageSizes[oldIndex]
    expect(at).toBeGreaterThanOrEqual(0)
    const uploads = g.drawnCounts.length, activityUploads = g.activityUploads, colours = g.colorUploads
    const all = vi.spyOn(NodeCache.prototype, 'all')
    onTestFinished(() => all.mockRestore())
    const pan = async (x: number) => {
      act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: x * g.view.k })) })
      await clock.frame(16)
      await clock.settle()
    }
    // Leave the previous pick's box. The middle memory stays drawn, at a new index if the left topic joins.
    await pan(-500)
    expect(all).toHaveBeenCalledTimes(1)
    expect(xs()).toEqual(changed ? [-1000, -996, -3, 3] : store.map(n => n.x))
    const nextIndex = xs().indexOf(3)
    expect(g.imageIndices[nextIndex]).toBe(at)
    expect(g.imageSizes[nextIndex]).toBe(hold)
    expect(g.drawnCounts.length).toBe(uploads + (changed ? 1 : 0))
    expect(g.activityUploads).toBe(activityUploads + (changed ? 1 : 0))
    expect(g.colorUploads).toBe(colours + (changed ? 1 : 0))
    if (changed) expect([...g.imageIndices].slice(0, 2)).toEqual([-1, -1])
    // Even an all-kept pick records its box: a nearby pan needs no further pick or upload.
    await pan(20)
    expect(all).toHaveBeenCalledTimes(1)
    expect(g.imageIndices[nextIndex]).toBe(at)
    expect(g.drawnCounts.length).toBe(uploads + (changed ? 1 : 0))
    expect(g.activityUploads).toBe(activityUploads + (changed ? 1 : 0))
  })

  it.each([false, true])('keeps recall lights and queued hits when a same-layout tile arrives (queued: %s)', async queued => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const near = [node('n1', 'fact', 5, 5), node('n2', 'lesson', 10, 8)]
    let finishTile!: (v: unknown) => void
    vi.mocked(api.memoryGraphNodes).mockImplementation((_s, bbox) => {
      if (bbox[0] === 0 && bbox[1] === 0) return Promise.resolve({ status: 'ready', layout: 'L1', nodes: near, cursor: null }) as never
      if (bbox[0] === -30 && bbox[1] === 0) return new Promise(r => { finishTile = r }) as never
      return new Promise(() => {}) as never
    })
    renderTab()
    await waitFor(() => expect(finishTile).toBeTypeOf('function'), LAZY_INIT)
    const g = graph(), clock = cameraClock()
    const canvas = screen.getByTestId('memory-graph-canvas')
    for (let i = 0; i < 4; i++) {
      fireEvent.keyDown(canvas, { key: '+' })
      await clock.frame(MOTION_MS)
      await clock.settle()
    }
    expect([...g.positions]).toEqual(near.flatMap(n => [n.x, n.y]))
    read({ store: 'member-a', kind: 'recall', ids: ['n2'], ts: 1 })
    await clock.frame(16)
    const at = g.imageIndices[1], hold = g.imageSizes[1]
    expect(at).toBeGreaterThanOrEqual(0)
    const later = node('n3', 'fact', -5, 5)
    if (queued) read({ store: 'member-a', kind: 'recall', ids: ['n3'], ts: 2 })
    await act(async () => { finishTile({ status: 'ready', layout: 'L1', nodes: [later], cursor: null }) })
    // Deliver the swap timer without a frame: the second recall is still queued.
    act(() => { vi.advanceTimersByTime(250) })
    expect([...g.positions]).toEqual([...near, later].flatMap(n => [n.x, n.y]))
    expect(g.imageIndices).toHaveLength(3)
    expect(g.imageIndices[1]).toBe(at)
    expect(g.imageSizes[1]).toBe(hold)
    expect(g.imageIndices[2]).toBe(-1)
    await clock.frame(16)
    if (queued) expect(g.imageIndices[2]).toBeGreaterThanOrEqual(0)
    else expect(g.imageIndices[1]).toBe(at)
  })

  it.each(['kind', 'relayout'])('resets recall activity after a %s change', async change => {
    const reset = vi.spyOn(ActivityRunner.prototype, 'reset')
    onTestFinished(() => reset.mockRestore())
    renderTab()
    const g = await drawn(), clock = cameraClock()
    read({ store: 'member-a', kind: 'recall', ids: ['aa'], ts: 1 })
    await clock.frame(16)
    expect(g.imageIndices[0]).toBeGreaterThanOrEqual(0)
    reset.mockClear()
    if (change === 'kind') {
      fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
    } else {
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES, cursor: null } as never)
      vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L2', count: 1 } as never)
      const canvas = screen.getByTestId('memory-graph-canvas')
      pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 200, clientY: 150 })
      pointer('pointerup', window, { clientX: 200, clientY: 150 })
    }
    await clock.frame(250)
    await clock.frame(250)
    // A relayout reads its tiles once React commits the new overview, one step later.
    await clock.frame(250)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    expect([...g.positions]).toEqual((change === 'kind' ? [NODES[0]] : NODES).flatMap(n => [n.x, n.y]))
    expect(reset).toHaveBeenCalled()
  })

  it('lights a read memory by its id on a store over the far budget, at the far view', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({
      ...overview(2 * BIG),
      clusters: [
        { id: 7, x: -30, y: 0, r: 20, count: BIG, label: 'left' },
        { id: 0, x: 30, y: 0, r: 20, count: BIG, label: 'right' },
      ],
    } as never)
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    read({ store: 'other-store', kind: 'session_start', ids: ['aa'], ts: 1 })
    read({ store: 'member-a', kind: 'session_start', ids: ['bb'], ts: 1 })
    await clock.frame(50)
    // Only this store's memory lights, on its own dot.
    expect(g.imageIndices[indexOf('bb')]).toBeGreaterThanOrEqual(0)
    expect(g.imageIndices[indexOf('aa')]).toBe(-1)
  })

  it('jumps straight to the lit set under reduced motion', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'aa')
    g.colorHistory.length = 0
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect(alphaOf(g, 'aa')).toBeCloseTo(DIM_ALPHA), { timeout: 3000 })
    expect(g.colorHistory.map(c => c[indexOf('aa') * 4 + 3]).every(a => Math.abs(a - solid) < 1e-6 || Math.abs(a - DIM_ALPHA) < 1e-6)).toBe(true)
  })

  it('counts a box selection on the server and hands the box itself to the Memories tab', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 4321 } as never)
    const jump = renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalled())
    const [store, bbox] = vi.mocked(api.memoryGraphSelect).mock.calls[0]
    expect(store).toBe('member-a')
    expect(bbox[0]).toBeLessThan(bbox[2])
    const status = await screen.findByRole('status')
    fireEvent.click(within(status).getByRole('button'))
    expect(jump).toHaveBeenCalledWith([], undefined, { bbox: bbox.join(','), layout: 'L1', count: 4321, kinds: undefined })
  })

  it.each(['words', 'meaning'] as const)('carries the lit %s search through the box count and Memories hand-off', async mode => {
    motion.reduced = true
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'bb', x: 50, y: 0 }], total: 1 } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 1 } as never)
    const jump = renderTab()
    const g = await drawn()
    if (mode === 'meaning') fireEvent.click(screen.getByRole('radio', { name: /Meaning/ }))
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await waitFor(() => expect(alphaOf(g, 'aa')).toBeLessThan(0.2))
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    // The box's own chip, not the search's "found" chip.
    const status = (await screen.findByText(/selected/)).closest('[role="status"]') as HTMLElement
    const [, bbox] = vi.mocked(api.memoryGraphSelect).mock.calls[0]
    // The count is of what the canvas lights: the same words in the same mode.
    expect(api.memoryGraphSelect).toHaveBeenCalledWith('member-a', bbox, undefined, 'zebra', mode)
    fireEvent.click(within(status).getByRole('button'))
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
    await waitFor(() => expect(alphaOf(g, 'aa')).toBeLessThan(0.2))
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

  it('drops a pending box count when search words change', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it('clears a box selection on Escape anywhere on the page', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 7 } as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    expect(await screen.findByRole('status')).toBeTruthy()
    act(() => { document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })) })
    await waitFor(() => expect(screen.queryByRole('status')).toBeNull())
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it.each(['page', 'canvas'])('Escape on the %s cancels a drag before pointer-up', async target => {
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    expect(screen.getByTestId('memory-graph-box')).toBeTruthy()
    fireEvent.keyDown(target === 'page' ? document.body : canvas, { key: 'Escape' })
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it.each(['page', 'canvas'])('Escape on the %s drops a pending box count', async target => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(target === 'page' ? document.body : canvas, { key: 'Escape' })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it('moves keyboard focus between nodes with the arrows and opens one with Enter', async () => {
    const jump = renderTab()
    const g = await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    canvas.focus()
    fireEvent.keyDown(canvas, { key: 'ArrowLeft' })
    await waitFor(() => expect(g.config.focusedPointIndex).toBeDefined())
    const first = g.config.focusedPointIndex as number
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect(g.config.focusedPointIndex).not.toBe(first))
    fireEvent.keyDown(canvas, { key: 'Enter' })
    const focused = NODES[g.config.focusedPointIndex as number]
    await screen.findByTestId('memory-record-detail')
    expect(vi.mocked(api.memoryRecords).mock.calls[0][1]).toEqual({ q: '', kind: 'all', filters: { ref: [focused.ref] } })
    expect(jump).not.toHaveBeenCalled()
  })

  it('names a topic over its memories at the far view of a store over the far budget', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(250000) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: CROWD, cursor: null } as never)
    renderTab()
    await drawn(CROWD.length)
    // The topic is named over its memories, in its colour, by name alone, on
    // lines of whole words, never cut.
    const name = (await screen.findByText('topic')).parentElement!
    expect(name.style.color).not.toBe('')
    expect(name.className).not.toContain('truncate')
    expect(name.className).toContain('font-semibold')
  })

  it('reads and draws a small selected kind at the overview of a large store', async () => {
    const large = { ...overview(100100), totals: { fact: 100000, lesson: 100 } }
    const lessons = Array.from({ length: 100 }, (_, i) => node(`lesson${i}`, 'lesson', i - 50, 0))
    const FACTS_AND_EXPERIENCES = NODES.filter(n => n.kind !== 'lesson')
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(large as never)
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, _b: unknown, o: { kinds?: string[] }) => Promise.resolve(
      { status: 'ready', layout: 'L1', nodes: o.kinds ? lessons : FACTS_AND_EXPERIENCES, cursor: null })) as never)
    renderTab()
    const g = await drawn(2)
    const view = { ...g.view }

    fireEvent.click(screen.getByRole('radio', { name: /Lessons/ }))

    await drawn(100)
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.at(-1)).toEqual(['member-a', large.bounds, { kinds: ['lesson'], cursor: null }])
    expect([...g.positions]).toEqual(lessons.flatMap(n => [n.x, n.y]))
    expect([...g.shapes]).toEqual(Array(100).fill(1))
    expect(g.view).toEqual(view)
  })

  it('waits for the first layout build, then draws', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building' } as never)
    renderTab()
    await drawn()
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('keeps search and filters when the canvas cannot start', async () => {
    cosmos.failNext = true
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    renderTab()
    expect(await screen.findByRole('searchbox')).toBeTruthy()
    expect(screen.getAllByRole('radio').length).toBeGreaterThan(0)
    await waitFor(() => expect(warn).toHaveBeenCalled(), LAZY_INIT)
    expect(await screen.findByTestId('memory-graph-canvas-error', {}, LAZY_INIT)).toBeTruthy()
    warn.mockRestore()
  })

  it('shows a failed read with a retry instead of an empty graph', async () => {
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(new Error('down'))
    renderTab()
    expect(await screen.findByTestId('memory-graph-load-error')).toBeTruthy()
    expect(cosmos.instances.length).toBe(0)
  })

  it('reads every page of a tile before drawing it', async () => {
    vi.mocked(api.memoryGraphNodes)
      .mockResolvedValueOnce({ status: 'ready', layout: 'L1', nodes: NODES.slice(0, 2), cursor: 'next' } as never)
      .mockResolvedValueOnce({ status: 'ready', layout: 'L1', nodes: NODES.slice(2), cursor: null } as never)
    renderTab()
    const g = await drawn()
    expect(vi.mocked(api.memoryGraphNodes).mock.calls[1][2]).toMatchObject({ cursor: 'next' })
    expect([...g.positions]).toEqual(NODES.flatMap(n => [n.x, n.y]))
  })

  it('reads a tile past the drawing budget and caches only its exhausted cursor', async () => {
    const cached = vi.spyOn(NodeCache.prototype, 'add')
    let finish: (value: unknown) => void = () => {}
    const last = new Promise(resolve => { finish = resolve })
    const pageCount = Math.ceil(50_000 / PAGE_ROWS)
    // Repeated ids keep the draw small while exercising full-sized API pages.
    vi.mocked(api.memoryGraphNodes).mockImplementation((_store, _box, opts) => {
      const page = Number(opts?.cursor || 0)
      if (page === pageCount) return last as never
      return Promise.resolve({ status: 'ready', layout: 'L1', nodes: Array(PAGE_ROWS).fill(NODES[0]), cursor: String(page + 1) }) as never
    })
    try {
      renderTab()
      await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(pageCount + 1), LAZY_INIT)
      expect(cached).not.toHaveBeenCalled()
      await act(async () => { finish({ status: 'ready', layout: 'L1', nodes: [NODES[1]], cursor: null }) })
      await waitFor(() => expect(cached).toHaveBeenCalledTimes(1))
      expect(cached.mock.calls[0][1]).toHaveLength(pageCount * PAGE_ROWS + 1)
      expect(cached.mock.calls[0][1].at(-1)).toEqual(NODES[1])
      await drawn(2)
    } finally {
      finish({ status: 'ready', layout: 'L1', nodes: [], cursor: null })
      cached.mockRestore()
    }
  })

  it('stacks Fit above a separate vertical zoom group', async () => {
    renderTab()
    await drawn()
    const fit = screen.getByRole('button', { name: 'Fit to view' })
    const plus = screen.getByRole('button', { name: 'Zoom in' })
    const minus = screen.getByRole('button', { name: 'Zoom out' })
    const fitGroup = fit.parentElement!, zoomGroup = plus.parentElement!
    expect(fitGroup).not.toBe(zoomGroup)
    expect(minus.parentElement).toBe(zoomGroup)
    expect(zoomGroup.classList.contains('flex-col')).toBe(true)
    const controls = fitGroup.parentElement!
    expect(controls).toBe(zoomGroup.parentElement)
    expect(controls.classList.contains('flex-col')).toBe(true)
    expect(controls.classList.contains('gap-2')).toBe(true)
    expect([...controls.children]).toEqual([fitGroup, zoomGroup])
  })

  it('reports a failed node read and reads it again on Retry', async () => {
    vi.mocked(api.memoryGraphNodes).mockRejectedValueOnce(new Error('nodes down'))
    renderTab()
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await drawn()
    expect(screen.queryByTestId('memory-graph-read-error')).toBeNull()
  })

  it('reports a failed search instead of dimming every memory', async () => {
    vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(new Error('search down'))
    renderTab()
    const g = await drawn()
    const solid = alphaOf(g, 'aa')
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    const notice = await screen.findByTestId('memory-graph-read-error', {}, { timeout: 3000 })
    expect(alphaOf(g, 'aa')).toBe(solid)
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(2))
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
    vi.mocked(api.memoryGraphSearch).mockRejectedValueOnce(Object.assign(new Error('model not ready'), { status: 409 }))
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

  it('a box drawn while meaning is not ready shows the meaning notice, not a failed read', async () => {
    const notReady = () => Object.assign(new Error('model not ready'), { status: 409 })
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

  it('reports a failed box count and counts it again on Retry', async () => {
    vi.mocked(api.memoryGraphSelect).mockRejectedValueOnce(new Error('select down')).mockResolvedValue({ status: 'ready', layout: 'L1', count: 7 } as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    const notice = await screen.findByTestId('memory-graph-read-error')
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.memoryGraphSelect).mock.calls[1][1]).toEqual(vi.mocked(api.memoryGraphSelect).mock.calls[0][1])
  })

  it('does not retry a failed box count after its drawn layout was replaced', async () => {
    vi.mocked(api.memoryGraphSelect).mockRejectedValueOnce(new Error('select down')).mockResolvedValue({ status: 'ready', layout: 'L2', count: 99 } as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    const notice = await screen.findByTestId('memory-graph-read-error')
    const moved = NODES.map(n => ({ ...n, x: n.x + 5 }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: moved, cursor: null } as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L2', matches: [], total: 0 } as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needle' } })
    await waitFor(() => expect([...graph().positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
    await act(async () => { fireEvent.click(within(notice).getByRole('button', { name: /Retry/ })) })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/selected/)).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it('reads the nodes in view again on Refresh, even when the overview is the same', async () => {
    renderTab()
    await drawn()
    const before = vi.mocked(api.memoryGraphNodes).mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(before), { timeout: 3000 })
    await drawn()
  })

  it('stores a node reply under the filter it was asked for, not the one picked since', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes)
      .mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      .mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [NODES[0]], cursor: null } as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1), LAZY_INIT)
    fireEvent.click(screen.getByRole('radio', { name: /Facts/ }))
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }) })
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.at(-1)?.[2]).toMatchObject({ kinds: ['fact'] }), LAZY_INIT)
    await drawn(1)
  })

  it('drops a box count that comes back after the filter changed', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('radio', { name: /Facts/ }))
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByText(/99/)).toBeNull()
  })

  it('shows a failed box count as a blocking error', async () => {
    vi.mocked(api.memoryGraphSelect).mockRejectedValueOnce(new Error('select down'))
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    const notice = await screen.findByTestId('memory-graph-read-error')
    expect(notice.getAttribute('role') ?? notice.querySelector('[role]')?.getAttribute('role')).toBe('alert')
  })

  it('draws each kind as its own shape and keys the kind pills with it', async () => {
    renderTab()
    const g = await drawn()
    expect([...g.shapes]).toEqual([0, 1, 2])
    for (const tab of ['fact', 'directive', 'episode']) expect(screen.getByTestId(`kind-mark-${tab}`).querySelector('svg')).toBeTruthy()
  })

  it('colours memories by their topic, not by their kind', async () => {
    renderTab()
    const g = await drawn()
    const rgb = (id: string) => [...g.colors.slice(indexOf(id) * 4, indexOf(id) * 4 + 3)]
    expect(rgb('aa')).toEqual(rgb('bb'))
    expect(rgb('aa')).toEqual(rgb('cc'))
  })

  it('says the canvas could not start when the WebGL device fails after it is built, and keeps search', async () => {
    cosmos.deviceFails = true
    renderTab()
    expect(await screen.findByTestId('memory-graph-canvas-error', {}, LAZY_INIT)).toBeTruthy()
    expect(screen.getByRole('searchbox')).toBeTruthy()
  })

  it('keeps every drawn memory through a Refresh that brings a much larger store, and reads every page of it', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, _b: unknown, o: { cursor?: string | null }) => Promise.resolve(o.cursor
      ? { status: 'ready', layout: 'L1', nodes: [node('dd', 'fact', 2, 2)], cursor: null }
      : { status: 'ready', layout: 'L1', nodes: NODES, cursor: 'next' })) as never)
    renderTab()
    // A small store is read whole: its tile's second page too.
    const g = await drawn(NODES.length + 1)
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(250000), revision: 'R2' } as never)
    g.drawnCounts.length = 0
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads), LAZY_INIT)
    await act(async () => {})
    // The store the Refresh brought is read whole too, every page of each tile.
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.slice(reads).some(([, , o]) => o?.cursor === 'next')).toBe(true)
    // Nothing drawn went away while it was read again.
    expect(g.drawnCounts.every(n => n === NODES.length + 1)).toBe(true)
  })

  it('keeps the drawn graph when a Refresh fails, and Retry brings it back', async () => {
    renderTab()
    const g = await drawn()
    vi.mocked(api.memoryGraphOverview).mockRejectedValueOnce(new Error('overview down'))
    fireEvent.click(screen.getByRole('button', { name: /Refresh/ }))
    const notice = await screen.findByTestId('memory-graph-load-error', {}, { timeout: 3000 })
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-load-error')).toBeNull(), { timeout: 3000 })
    // The same renderer still draws, attached to the canvas on the page.
    expect(cosmos.instances.at(-1)).toBe(g)
    expect(screen.getByTestId('memory-graph-canvas').isConnected).toBe(true)
  })

  it('reads everything again when a reply comes from a newer build of the layout', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', nodes: NODES, cursor: null, layout: 'L1' } as never)
    renderTab()
    await drawn()
    const moved = NODES.map(n => ({ ...n, x: n.x + 5 }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', nodes: moved, cursor: null, layout: 'L2' } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', count: 77, layout: 'L2' } as never)
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 200, clientY: 150 })
    pointer('pointerup', window, { clientX: 200, clientY: 150 })
    await waitFor(() => expect([...graph().positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
    expect(screen.queryByText(/77/)).toBeNull()
  })

  it('reads the tiles in the middle of the view first, and draws the first one that arrives at the fit view', async () => {
    motion.reduced = true
    // A store read whole in 16 tiles; only the one at the top right of the middle answers.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const near = [node('n1', 'fact', 5, 5), node('n2', 'lesson', 10, 8)]
    vi.mocked(api.memoryGraphNodes).mockImplementation((_s, bbox) => (bbox[0] === 0 && bbox[1] === 0
      ? Promise.resolve({ status: 'ready', layout: 'L1', nodes: near, cursor: null })
      : new Promise(() => {})) as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(4), LAZY_INIT)
    // The four tiles that meet at the middle of the view went out first.
    for (const [, bbox] of vi.mocked(api.memoryGraphNodes).mock.calls.slice(0, 4)) {
      expect(bbox[0] <= 0 && bbox[2] >= 0 && bbox[1] <= 0 && bbox[3] >= 0).toBe(true)
    }
    // Nothing waits for the other fifteen tiles: the one that arrived is drawn.
    await waitFor(() => expect([...graph().positions]).toEqual([5, 5, 10, 8]))
  })

  it('resizes and recolours the marks together during a zoom, and once more when it settles', async () => {
    motion.reduced = true
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    const colours = g.colorUploads, sizes = g.sizeUploads, k0 = g.view.k
    fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: '-' })
    await clock.frame(16)
    expect(g.view.k).toBeLessThan(k0)
    expect(g.sizeUploads).toBeGreaterThan(sizes)
    expect(g.colorUploads).toBe(colours + 1)
    await clock.settle()
    expect(g.colorUploads).toBe(colours + 2)
  })

  it('keeps every drawn memory on the canvas through a pan and a zoom, reading nothing again', async () => {
    renderTab()
    const g = await drawn()
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    const draws = g.drawnCounts.length
    const canvas = screen.getByTestId('memory-graph-canvas')
    const wheel = (init: WheelEventInit) => act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 50, clientY: 50, ...init })) })
    for (let i = 0; i < 6; i++) {
      const before = g.transforms
      wheel({ deltaX: 30, deltaY: 10 })
      await waitFor(() => expect(g.transforms).toBeGreaterThan(before))
    }
    for (let i = 0; i < 3; i++) {
      const before = g.transforms
      wheel({ deltaY: -40, ctrlKey: true })
      await waitFor(() => expect(g.transforms).toBeGreaterThan(before))
    }
    // Nothing redrew with fewer points, and no tile was read a second time.
    expect(g.drawnCounts.slice(draws).every(n => n === NODES.length)).toBe(true)
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    expect(g.positions.length).toBe(NODES.length * 2)
  })

  it('animates a button zoom through the frames between, ending where it was going', async () => {
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    const k0 = g.view.k
    g.ks.length = 0
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    await clock.frame(50)
    expect(g.view.k).toBeGreaterThan(k0)
    expect(g.view.k).toBeLessThan(k0 * 1.6)
    await clock.frame(50)
    const between = [...g.ks]
    expect(between).toHaveLength(2)
    expect([...between].sort((a, b) => a - b)).toEqual(between)
    await clock.frame(150)
    expect(g.view.k).toBeCloseTo(k0 * 1.6, 5)
    await clock.settle()
  })

  it.each([
    { reduced: false, titlesFit: false, topicX: 0 }, { reduced: true, titlesFit: false, topicX: 0 },
    { reduced: false, titlesFit: true, topicX: 0 }, { reduced: true, titlesFit: true, topicX: 0 },
    { reduced: false, titlesFit: false, topicX: 130 },
  ])('keeps labels on every frame of button zooms and after settling (reduced $reduced, titles fit $titlesFit, topic x $topicX)', async ({ reduced, titlesFit, topicX }) => {
    motion.reduced = reduced
    // Cross the dense/sparse boundary: the initial 400 dots name their topic.
    // Short titles replace it; titles too long to fit still need the topic.
    const nodes = Array.from({ length: 400 }, (_, i) => ({ ...node(`e${i}`, 'episode', topicX + (i % 20) * 6 - 57, Math.floor(i / 20) * 6 - 57), label: titlesFit ? `Memory ${i}` : 'A memory whose entire first clause is much too long to fit over two short lines on this canvas' }))
    const summary = overview(400)
    if (topicX) { summary.clusters[0].x = topicX; summary.bounds = [-190, -60, 190, 60] }
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(summary as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes, cursor: null } as never)
    renderTab()
    const g = await drawn(400)
    const layer = screen.getByTestId('memory-graph-labels')
    await waitFor(() => expect(layer.children.length).toBeGreaterThan(0))
    const clock = cameraClock()
    // The topic's name moves from its centre to one of its memories as they arrive: let that fade end.
    for (let frame = 0; frame < 30; frame++) await clock.frame(16)
    const present = () => {
      expect(layer.children.length).toBeGreaterThan(0)
      expect([...layer.children].some(el => Number((el as HTMLElement).style.opacity || 1) > 0)).toBe(true)
    }
    for (const direction of ['Zoom in', 'Zoom out']) {
      const k = g.view.k
      const old = [...layer.children]
      fireEvent.click(screen.getByRole('button', { name: direction }))
      present()
      for (let frame = 0; frame < 25; frame++) {
        await clock.frame(10)
        present()
        // The old set is held, not put into an exit animation at the first frame.
        if (!reduced || frame < 12) expect([...layer.children]).toEqual(old)
      }
      expect(g.view.k).toBeCloseTo(direction === 'Zoom in' ? k * 1.6 : k / 1.6, 5)
      // Deliver every frame through the settle and the label crossfade too.
      for (let frame = 0; frame < 40; frame++) {
        await clock.frame(10)
        present()
        if (titlesFit && frame === 15) {
          const incoming = [...layer.children].filter(el => !old.includes(el)) as HTMLElement[]
          expect(incoming.length).toBeGreaterThan(0)
          const opacity = Number(incoming[0].style.opacity)
          if (reduced) expect(opacity).toBe(1)
          else { expect(opacity).toBeGreaterThan(0); expect(opacity).toBeLessThan(1) }
        }
      }
      if (titlesFit) expect([...layer.children]).not.toEqual(old)
      present()
    }
  })

  it('names the topic when a sparse view has no whole title that fits', async () => {
    const nodes = NODES.map(n => ({ ...n, kind: 'episode', label: 'word '.repeat(80) }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes, cursor: null } as never)
    renderTab()
    await drawn()
    const clock = cameraClock()
    for (let frame = 0; frame < 5; frame++) await clock.frame(100)
    expect(screen.getByTestId('memory-graph-labels').textContent).toBe('topic')
  })

  it('wraps hover labels inside the canvas and omits incomplete or oversized text', async () => {
    const nodes = [
      { ...node('edge', 'episode', 125, 0), label: 'After the ACP repair the graph is readable again after zooming' },
      { ...node('cut', 'episode', 0, 0), label: 'After the ACP repai…' },
      { ...node('long', 'episode', 0, 0), label: 'word '.repeat(80) },
    ]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes, cursor: null } as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(0))
    const hover = screen.getByTestId('memory-graph-hover')
    // The title over two lines, then the topic's line.
    const lines = [...hover.children].map(c => c.textContent)
    expect(lines.slice(0, 2).join(' ')).toBe(nodes[0].label)
    expect(lines).toHaveLength(3)
    expect(parseFloat(hover.style.left) + parseFloat(hover.style.width)).toBeLessThanOrEqual(800)
    expect(parseFloat(hover.style.top) + parseFloat(hover.style.height)).toBeLessThanOrEqual(420)
    expect(parseFloat(hover.style.left)).toBeGreaterThanOrEqual(0)
    expect(parseFloat(hover.style.top)).toBeGreaterThanOrEqual(0)
    for (const el of [hover, ...hover.querySelectorAll('span')]) {
      expect(el.className).not.toMatch(/truncate|line-clamp|text-ellipsis/)
      expect(getComputedStyle(el).textOverflow).not.toBe('ellipsis')
      expect(el.textContent).not.toContain('…')
    }
    for (const index of [1, 2]) {
      act(() => g.config.onPointMouseOver!(index))
      expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
    }
  })

  it('zooms in, out and back to the whole store from its buttons and keys', async () => {
    motion.reduced = true
    renderTab()
    const g = await drawn()
    const k0 = g.view.k
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k0))
    const kIn = g.view.k
    fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }))
    await waitFor(() => expect(g.view.k).toBeLessThan(kIn))
    const canvas = screen.getByTestId('memory-graph-canvas')
    fireEvent.keyDown(canvas, { key: '+' })
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k0))
    fireEvent.click(screen.getByRole('button', { name: 'Fit to view' }))
    await waitFor(() => expect(g.view.k).toBeCloseTo(k0, 5))
  })

  /** A memory with a title too long to fit at the topic's centre: zoomed in past the others, the topic is named on it. */
  const underTopic = () => vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [...NODES, { ...node('dd', 'episode', 0, 0), label: 'word '.repeat(80) }], cursor: null } as never)
  const finger = (type: string, target: EventTarget, x: number, y: number) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y })
    Object.assign(event, { pointerId: 7, pointerType: 'touch' })
    act(() => { target.dispatchEvent(event) })
  }

  it('keeps each name on its place in every frame of a one-finger pan, and keeps the same names', async () => {
    underTopic()
    renderTab()
    const g = await drawn(4)
    await zoomIn(g, 3)
    const layer = screen.getByTestId('memory-graph-labels')
    await waitFor(() => expect(layer.children.length).toBeGreaterThan(0), LAZY_INIT)
    const clock = cameraClock()
    // The zoom's flight ends and its names are placed before the finger lands.
    for (let i = 0; i < 60; i++) await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    const names = [...layer.children] as HTMLElement[]
    expect(names.length).toBeGreaterThan(0)
    const start = { ...g.view }
    const canvas = screen.getByTestId('memory-graph-canvas')
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 8; i++) {
      finger('pointermove', window, 300 - 9 * i, 200 + 4 * i)
      await clock.frame(16)
      // Shorter than a settle apart, as a phone sends them: nothing is re-chosen.
      expect([...layer.children]).toEqual(names)
      for (const el of names) {
        const [x, y] = el.style.translate.split(' ').map(parseFloat)
        expect(x).toBeCloseTo(g.view.x - start.x, 5)
        expect(y).toBeCloseTo(g.view.y - start.y, 5)
      }
    }
    expect(Math.hypot(g.view.x - start.x, g.view.y - start.y)).toBeGreaterThan(40)
    finger('pointerup', window, 228, 232)
  })

  it.each(['kind', 'relayout'] as const)('keeps a one-finger pan going through a %s that drops the selection', async change => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    try {
      const g = await drawn()
      const clock = cameraClock()
      const canvas = screen.getByTestId('memory-graph-canvas')
      finger('pointerdown', canvas, 300, 200)
      finger('pointermove', window, 290, 200)
      await clock.frame(16)
      // Something that clears the selection lands while the finger is still down.
      if (change === 'kind') fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
      else {
        vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
        vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES, cursor: null } as never)
        await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      }
      await clock.frame(16)
      const before = g.view.x
      for (let i = 1; i <= 5; i++) { finger('pointermove', window, 290 - 10 * i, 200); await clock.frame(16) }
      // The pan is the user's own move: the view still follows the finger.
      expect(g.view.x).toBeLessThan(before - 20)
      finger('pointerup', window, 240, 200)
    } finally {
      tab.unmount()
      client.clear()
    }
  })

  it('holds every name on its mark while a finger rests mid-pan, and places them again once it lifts', async () => {
    underTopic()
    renderTab()
    const g = await drawn(4)
    await zoomIn(g, 3)
    const layer = screen.getByTestId('memory-graph-labels')
    await waitFor(() => expect(layer.children.length).toBeGreaterThan(0), LAZY_INIT)
    const clock = cameraClock()
    for (let i = 0; i < 60; i++) await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    const names = [...layer.children] as HTMLElement[]
    const start = { ...g.view }
    const canvas = screen.getByTestId('memory-graph-canvas')
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 4; i++) { finger('pointermove', window, 300 - 30 * i, 200); await clock.frame(16) }
    // The finger rests far longer than a settle: nothing is placed again.
    for (let i = 0; i < 40; i++) await clock.frame(16)
    await clock.settle()
    expect([...layer.children]).toEqual(names)
    for (const el of names) {
      const [x, y] = el.style.translate.split(' ').map(parseFloat)
      expect(x).toBeCloseTo(g.view.x - start.x, 5)
      expect(y).toBeCloseTo(g.view.y - start.y, 5)
    }
    finger('pointerup', window, 180, 200)
    await clock.frame(16)
    await clock.settle()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    // Placed again from where they are: every name that shows sits on its new place.
    const placed = ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)')
    expect(placed.length).toBeGreaterThan(0)
    for (const el of placed) for (const v of el.style.translate.split(' ').map(parseFloat)) expect(v).toBeCloseTo(0, 5)
  })

  it('shows only the names of the latest placement after a zoom, each where it was placed', async () => {
    renderTab()
    const g = await drawn()
    const layer = screen.getByTestId('memory-graph-labels')
    await waitFor(() => expect(layer.children.length).toBeGreaterThan(0), LAZY_INIT)
    const clock = cameraClock()
    const canvas = screen.getByTestId('memory-graph-canvas')
    for (let step = 0; step < 3; step++) {
      const k = g.view.k
      fireEvent.keyDown(canvas, { key: '+' })
      for (let i = 0; i < 60; i++) await clock.frame(16)
      expect(g.view.k).toBeGreaterThan(k)
      await clock.settle()
      for (let i = 0; i < 10; i++) await clock.frame(16)
      // A name the placement dropped may still be leaving (jsdom never ends its fade);
      // it is hidden, and every name that shows sits where it was just placed.
      expect(layer.children.length).toBeGreaterThan(0)
      const shown = ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)')
      for (const el of shown) for (const v of el.style.translate.split(' ').map(parseFloat)) expect(v).toBeCloseTo(0, 5)
    }
  })

  it('keeps a memory title beside its mark, not its own middle, while a zoom flies', async () => {
    const nodes = Array.from({ length: 400 }, (_, i) => ({ ...node(`e${i}`, 'episode', (i % 20) * 6 - 57, Math.floor(i / 20) * 6 - 57), label: `Memory ${i}` }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(400) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes, cursor: null } as never)
    renderTab()
    const g = await drawn(400)
    const layer = screen.getByTestId('memory-graph-labels')
    const clock = cameraClock()
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    for (let i = 0; i < 40; i++) await clock.frame(10)
    await clock.settle()
    for (let i = 0; i < 40; i++) await clock.frame(10)
    const titles = ([...layer.children] as HTMLElement[]).filter(el => el.className.includes('items-start'))
    expect(titles.length).toBeGreaterThan(0)
    const start = { ...g.view }
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    let checked = 0
    for (let i = 0; i < 30; i++) {
      await clock.frame(16)
      const s = g.view.k / start.k
      if (Math.abs(s - 1) < 0.05 || !titles.every(el => el.isConnected)) continue
      for (const el of titles) {
        // The point a name rides maps by the camera's own scale: p' - p = (s - 1) p + x1 - s x0.
        const [tx] = el.style.translate.split(' ').map(parseFloat)
        const rides = (tx + s * start.x - g.view.x) / (s - 1)
        const left = parseFloat(el.style.left), right = left + parseFloat(el.style.width)
        expect(rides < left || rides > right).toBe(true)
      }
      checked++
    }
    expect(checked).toBeGreaterThan(0)
  })

  it('names no memory under a finger, and still names one under a mouse', async () => {
    renderTab()
    const g = await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    finger('pointerdown', canvas, 300, 200)
    act(() => g.config.onPointMouseOver!(0))
    expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
    finger('pointerup', window, 300, 200)
    pointer('pointermove', canvas, { clientX: 300, clientY: 200 })
    act(() => g.config.onPointMouseOver!(0))
    expect(screen.getByTestId('memory-graph-hover')).toBeTruthy()
  })

  it('keeps every topic name whose cluster stays in view through a pan and its settle', async () => {
    // A 6 x 4 grid of big clusters: the overview names a few of them.
    const clusters = Array.from({ length: 24 }, (_, i) => ({ id: i, x: (i % 6) * 40 - 100, y: Math.floor(i / 6) * 40 - 60, r: 18, count: 20000, label: `Topic ${String.fromCharCode(65 + i)}` }))
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(480000), clusters, bounds: [-120, -80, 120, 80] } as never)
    // Fifteen memories around each topic's centre: too many on screen to title, so topics are named.
    const many = clusters.flatMap(c => Array.from({ length: 15 }, (_, j) => ({ ...node(`t${c.id}m${j}`, 'fact', c.x + (j % 5) * 3 - 6, c.y + Math.floor(j / 5) * 3 - 3), cluster: c.id })))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: many, cursor: null } as never)
    renderTab()
    const g = await drawn(many.length)
    const layer = screen.getByTestId('memory-graph-labels')
    await waitFor(() => expect(layer.children.length).toBeGreaterThan(2), LAZY_INIT)
    const clock = cameraClock()
    // Past the names' fade-in.
    for (let i = 0; i < 30; i++) await clock.frame(16)
    const names = () => [...layer.children].filter(el => Number((el as HTMLElement).style.opacity || 1) > 0.99).map(el => el.textContent!)
    let before = names()
    const canvas = screen.getByTestId('memory-graph-canvas')
    for (const [dx, dy] of [[-37, 13], [29, -21], [-23, -17]]) {
      const at = { ...g.view }
      finger('pointerdown', canvas, 400, 210)
      for (let i = 1; i <= 6; i++) { finger('pointermove', window, 400 + dx * i / 6, 210 + dy * i / 6); await clock.frame(16) }
      finger('pointerup', window, 400 + dx, 210 + dy)
      await clock.settle()
      for (let i = 0; i < 30; i++) await clock.frame(16)
      expect(Math.hypot(g.view.x - at.x, g.view.y - at.y)).toBeGreaterThan(10)
      // Each name shown before is still shown while its cluster is on screen.
      const shown = names()
      // The camera back from cosmos.gl's transform (MemoryGraphTab's applyView), centred on its 4096 space.
      const w = 800, h = 420, o = 2048, { k, x, y } = g.view
      const cx = (w / 2 - x + k * o - (k * w) / 2) / k, cy = (y - h / 2 + k * o + (k * h) / 2) / k
      let kept = 0
      for (const name of before) {
        const c = clusters.find(c => c.label === name)!
        const sx = w / 2 + (c.x - cx) * k, sy = h / 2 - (c.y - cy) * k
        if (sx < 60 || sx > w - 60 || sy < 40 || sy > h - 40) continue
        expect(shown).toContain(name)
        kept++
      }
      expect(kept).toBeGreaterThan(0)
      before = shown
    }
  })

  it('inks the marks as it sizes them through a zoom, so the look does not jump when it stops', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), clusters: [{ id: 0, x: 0, y: 0, r: 0.3, count: 3, label: 'topic' }] } as never)
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    // The facts' ink share: the most solid mark drawn.
    const ink = () => Math.max(...[...g.colors].filter((_, i) => i % 4 === 3))
    const start = ink(), uploads = g.colorUploads, k = g.view.k
    // Three button zooms, frames PAINT_MS apart, each past the camera's ease, and
    // all shorter than a settle apart: one zoom that has not stopped.
    for (let z = 0; z < 3; z++) {
      fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
      for (let i = 0; i < 3; i++) await clock.frame(100)
    }
    expect(g.view.k).toBeCloseTo(k * 1.6 ** 3, 3)
    // Mid-move the colours already follow the zoom, not only the sizes.
    expect(g.colorUploads).toBeGreaterThan(uploads)
    const during = ink()
    expect(during).toBeGreaterThan(start)
    await clock.settle()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    expect(ink()).toBeCloseTo(during, 5)
  })

  it('keeps memories drawn through a whole pinch, in and out, across the far budget', async () => {
    // Above the far budget with the whole store in view, under it zoomed in.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(75000) as never)
    renderTab()
    const g = await drawn()
    const clock = cameraClock()
    for (let i = 0; i < 10; i++) await clock.frame(16)
    const canvas = screen.getByTestId('memory-graph-canvas')
    const two = (type: string, target: EventTarget, spread: number) => {
      for (const [id, x] of [[7, 400 - spread], [8, 400 + spread]]) {
        const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: 210 })
        Object.assign(event, { pointerId: id, pointerType: 'touch' })
        act(() => { target.dispatchEvent(event) })
      }
    }
    const pinch = async (from: number, to: number) => {
      two('pointerdown', canvas, from)
      for (let i = 1; i <= 8; i++) {
        two('pointermove', window, from + (to - from) * i / 8)
        await clock.frame(16)
        // No stage swaps under the fingers: the memories stay memories.
        expect(g.positions.length).toBe(NODES.length * 2)
      }
      two('pointerup', window, to)
    }
    const k0 = g.view.k
    await pinch(20, 100)
    expect(g.view.k).toBeGreaterThan(k0 * 4)
    await clock.settle()
    for (let i = 0; i < 20; i++) await clock.frame(50)
    expect(g.positions.length).toBe(NODES.length * 2)
    await pinch(100, 20)
    expect(g.view.k).toBeLessThan(k0 * 1.5)
    await clock.settle()
    for (let i = 0; i < 20; i++) await clock.frame(16)
    expect(g.positions.length).toBe(NODES.length * 2)
  })

  it('flies into a topic from a tap on its name, and opens a memory from a tap on its dot', async () => {
    motion.reduced = true
    // The topic fills a third of the store's width, so flying into it zooms in.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(250000), bounds: [-180, -180, 180, 180] } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: CROWD, cursor: null } as never)
    renderTab()
    const g = await drawn(CROWD.length)
    const name = (await screen.findByText('topic')).parentElement as HTMLElement
    const k0 = g.view.k
    // A tap on the name over its dots, wherever the name stands.
    const box = { x: parseFloat(name.style.left) + 2, y: parseFloat(name.style.top) + 2 }
    const canvas = screen.getByTestId('memory-graph-canvas')
    const tap = new MouseEvent('click', { clientX: canvas.getBoundingClientRect().left + box.x, clientY: canvas.getBoundingClientRect().top + box.y })
    act(() => (g.config.onPointClick as (i: number, at: unknown, e: MouseEvent) => void)(1, [0, 0], tap))
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k0))
    expect(screen.queryByTestId('memory-record-detail')).toBeNull()
    // Off the name, the same tap opens the memory, which names its topic and count.
    const away = new MouseEvent('click', { clientX: -500, clientY: -500 })
    act(() => (g.config.onPointClick as (i: number, at: unknown, e: MouseEvent) => void)(1, [0, 0], away))
    const panel = await screen.findByTestId('memory-record-detail')
    expect(within(panel).getByText(/^topic · /).textContent).toContain(fmtNumber(250000))
  })

  it('names a memory, its topic and the topic count on hover', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(indexOf('bb')))
    const lines = [...screen.getByTestId('memory-graph-hover').children].map(c => c.textContent)
    expect(lines[0]).toBe('bb text')
    expect(lines.at(-1)).toMatch(/^topic · 3\b/)
  })

  it('draws a crowded cluster light with the whole store in view and more solid zoomed in', async () => {
    motion.reduced = true
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), clusters: [{ id: 0, x: 0, y: 0, r: 0.3, count: 3, label: 'topic' }] } as never)
    renderTab()
    const g = await drawn()
    const crowded = alphaOf(g, 'aa')
    expect(crowded).toBeLessThan(0.5)
    for (let i = 0; i < 5; i++) fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    await waitFor(() => expect(alphaOf(g, 'aa')).toBeGreaterThan(crowded))
  })
})
