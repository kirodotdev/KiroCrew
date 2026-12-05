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
    memoryStores: vi.fn(), memoryCopyJobStart: vi.fn(), memoryCopyJobs: vi.fn(), memoryCopyJobsOutgoing: vi.fn(), kirocrewAgents: vi.fn(),
  },
}))
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

import { api } from '../api/client'
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { fmtNumber } from '../i18n/format'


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

/** The copy the gateway finished, as the outgoing list reads it back. */
let copiedJob: object = {}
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
  vi.mocked(api.memoryStores).mockResolvedValue({ stores: [STORE_ROW('member-a'), STORE_ROW('member-juniper')], active: 'default' } as never)
  const job = (over: object) => ({ job_id: 'f'.repeat(32), source_store: 'member-a', target_store: 'member-juniper', phase: 'running', state: 'copying', actions: ['undo'], reason: null, blocked: null, pair_busy: false, store_epoch: '', run: 1, seq: 1, revision: 1, version: 2, span: 4324, percent: 0, cutoff: false, checked: 0, copied: 0, existing: 0, kept_own: 0, deleted: 0, failed: 0, undo: { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 0 }, ...over })
  vi.mocked(api.memoryCopyJobStart).mockResolvedValue({ store: 'member-juniper', stale: false, job: job({}) } as never)
  vi.mocked(api.memoryCopyJobs).mockResolvedValue({ jobs: [], epoch: '' } as never)
  vi.mocked(api.memoryCopyJobsOutgoing).mockResolvedValue({ store: 'member-a', targets: [] } as never)
  copiedJob = job({ phase: 'done', state: 'done', actions: ['undo'], version: 3, revision: 2, percent: 100, checked: 4324, copied: 4321, existing: 3, undo: { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 4321 } })
  vi.mocked(api.kirocrewAgents).mockResolvedValue({ agents: [] } as never)
})
const STORE_ROW = (name: string) => ({ name, is_default: false, lineage: 'crew', exists: true, semantic_count: 1, episodic_count: 0, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, memory_version: 2, owner_member: name.replace('member-', '') })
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

describe('the memory graph names and motion', () => {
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
