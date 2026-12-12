import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
    linkWidths = new Float32Array()
    setLinkWidths(w: Float32Array) { this.linkWidths = w }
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
    /** The share of a growing line each draw saw (the patched shader reads it per draw). */
    growSeen: number[] = []
    seeGrow() { const k = this.config.kcGrow as { uniform?: (s: number) => number[] } | undefined; if (k?.uniform) this.growSeen.push(k.uniform(4)[2]) }
    renderOneFrame() { this.oneFrames++; this.seeGrow() }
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
      this.renders.push(duration); this.seeGrow()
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
    memoryStores: vi.fn(), memoryCopyJobStart: vi.fn(), memoryCopyJobs: vi.fn(), memoryCopyJobsOutgoing: vi.fn(), kirocrewAgents: vi.fn(),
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
import { topicColors } from '../pages/overview/memoryGraph/graphColors'
import { SELECTION_DIM_SHARE } from '../pages/overview/memoryGraph/SelectionDim'
import { CLICKED_LINK } from '../pages/overview/memoryGraph/clickFocus'
import { MANUAL_LIMIT } from '../pages/overview/useMemoryRecordEdit'
import { LINK_GROW_MS, type LinkGrowth } from '../pages/overview/memoryGraph/linkGrow'
import { cubicBezier } from 'framer-motion'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { installInitialResizeObserver } from './initialResizeObserver'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const node = (id: string, kind: 'episode' | 'fact' | 'lesson', x: number, y: number, links: [string, number][] = [], label = `${id} text`) => ({
  id, kind, x, y, cluster: 0, weight: 1, label, ref: `${id.padEnd(10, '0')}`.slice(0, 10),
  record: { kind: kind === 'lesson' ? 'directive' : kind, id }, links,
})
// aa links to dd (closer), bb and ee; bb and dd link back to it, ee does not (a one-way list);
// cc links to nothing; ff lists aa but aa does not list ff.
const NODES = [
  node('aa', 'fact', -50, 0, [['bb', 0.7], ['dd', 0.9], ['ee', 0.6]]),
  node('bb', 'lesson', 50, 0, [['aa', 0.7]]),
  node('cc', 'episode', 0, 40),
  node('dd', 'fact', 0, -40, [['aa', 0.9]], 'user.dd = dd value'),
  node('ee', 'fact', 30, 30, [], 'user.ee = ee value'),
  node('ff', 'fact', -30, 30, [['aa', 0.58]], 'user.ff = ff value'),
]
const CLUSTERS = [{ id: 0, x: 0, y: 0, r: 60, count: 6, label: 'topic' }]
const BOUNDS: [number, number, number, number] = [-60, -60, 60, 60]
const overview = () => ({ status: 'ready', layout: 'L1', clusters: CLUSTERS, totals: { fact: 4, lesson: 1, episode: 1 }, bounds: BOUNDS })
const recordOf = (ref: string) => {
  const n = NODES.find(x => x.ref === ref)!
  return { kind: n.record.kind, id: n.id, text: `${n.id} the whole memory`, revision: 'r1', source: 'manual' }
}
const STORE_ROW = (name: string) => ({ name, is_default: false, lineage: 'crew', exists: true, semantic_count: 1, episodic_count: 0, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, memory_version: 2, owner_member: name.replace('member-', '') })

function renderTab(jump = vi.fn()) {
  const client = graphClient()
  const tree = (value: typeof jump) => <QueryClientProvider client={client}><MemoryJumpContext.Provider value={value}><MemoryGraphTab store="member-a" /></MemoryJumpContext.Provider></QueryClientProvider>
  const view = render(tree(jump))
  /** The jump mock, and a render of the same tab again (a new context value, so it renders), which reads the mocked reduced-motion setting anew. */
  return Object.assign(jump, { rerender: () => view.rerender(tree(vi.fn((...args: unknown[]) => jump(...args)) as unknown as typeof jump)) })
}
const graph = () => cosmos.instances.at(-1)!
const LAZY_INIT = { timeout: 5000 }
async function drawn() {
  await waitFor(() => expect(graph().positions.length).toBe(NODES.length * 2), LAZY_INIT)
  return graph()
}
const indexOf = (id: string) => NODES.findIndex(n => n.id === id)
const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
  Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
  act(() => { target.dispatchEvent(event) })
}

beforeEach(() => {
  dropKeptTiles()
  vi.clearAllMocks()
  cosmos.instances.length = 0
  motion.reduced = true
  cosmos.deviceFails = false
  vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview() as never)
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
  vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
  vi.mocked(api.memoryRecords).mockImplementation(((_store: string, q: { filters: { ref: string[] } }) =>
    Promise.resolve({ entries: [recordOf(q.filters.ref[0])], total: 1, has_more: false })) as never)
  vi.mocked(api.memoryRecordHistory).mockResolvedValue({ entries: [], has_more: false, current_revision: 1 } as never)
  vi.mocked(api.memoryStores).mockResolvedValue({ stores: [STORE_ROW('member-a')], active: 'default' } as never)
  vi.mocked(api.memoryCopyJobs).mockResolvedValue({ jobs: [], epoch: '' } as never)
  vi.mocked(api.memoryCopyJobsOutgoing).mockResolvedValue({ store: 'member-a', targets: [] } as never)
  vi.mocked(api.kirocrewAgents).mockResolvedValue({ agents: [] } as never)
})

/** The resting topic colour, and the same taken toward the canvas's colour by the box selection's share.
 *  The test DOM resolves no theme colour, so the canvas is readGraphColors' dark fallback. */
const REST = topicColors(CLUSTERS, BOUNDS, true).dot.get(0)!
const BG = [0.12, 0.14, 0.19]
const DIM = REST.map((c, i) => c + (BG[i] - c) * SELECTION_DIM_SHARE)
const rgbOf = (g: FakeGraph, id: string) => Array.from(g.colors.slice(indexOf(id) * 4, indexOf(id) * 4 + 3))
const isRest = (g: FakeGraph, id: string) => rgbOf(g, id).every((c, i) => Math.abs(c - REST[i]) < 1e-4)
const isDim = (g: FakeGraph, id: string) => rgbOf(g, id).every((c, i) => Math.abs(c - DIM[i]) < 1e-4)
/** The drawn links as `a-b` index pairs, with their width and alpha. */
function linesOf(g: FakeGraph) {
  return Array.from({ length: g.links.length / 2 }, (_, i) => ({
    key: [g.links[i * 2], g.links[i * 2 + 1]].sort().join('-'), width: g.linkWidths[i], alpha: g.linkColors[i * 4 + 3],
  }))
}
const pair = (a: string, b: string) => [indexOf(a), indexOf(b)].sort().join('-')
async function open(g: FakeGraph, id: string) {
  act(() => g.config.onPointClick!(indexOf(id)))
  return screen.findByTestId('memory-record-detail')
}

describe('a clicked memory keeps its connected memories bright and dims the rest', () => {
  it('dims every memory it has no line to, as the box selection does, and lights only its own lines', async () => {
    renderTab()
    const g = await drawn()
    expect(NODES.every(n => isRest(g, n.id))).toBe(true)
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    expect(isRest(g, 'aa') && isRest(g, 'bb') && isRest(g, 'dd') && isRest(g, 'ee')).toBe(true)
    // ff lists aa, aa does not list ff: ff dims and has no lit line, as the card leaves it out.
    expect(isDim(g, 'ff')).toBe(true)
    // Its own lines are drawn even at the fit view, which draws no memory's lines of its own:
    // opaque and wider than a resting line, one to each kept memory, ee's one-way line too. No other line is lit.
    const lines = linesOf(g)
    const own = lines.filter(l => [pair('aa', 'bb'), pair('aa', 'dd'), pair('aa', 'ee')].includes(l.key))
    expect(own).toHaveLength(3)
    expect(lines.some(l => l.key === pair('aa', 'ff'))).toBe(false)
    expect(own.every(l => l.width === CLICKED_LINK.width && l.alpha === CLICKED_LINK.alpha)).toBe(true)
    expect(lines.filter(l => !own.includes(l)).every(l => l.width === 1)).toBe(true)
  })

  it.each([
    ['Escape', () => { fireEvent.keyDown(document.body, { key: 'Escape' }) }],
    ['the card\'s close button', () => { fireEvent.click(within(screen.getByTestId('memory-record-detail')).getByRole('button', { name: 'Close' })) }],
    ['a press on empty canvas', () => { (graph().config.onBackgroundClick as (e: MouseEvent) => void)(new MouseEvent('click', { clientX: 2, clientY: 2 })) }],
  ])('ends with %s: every memory and line is back as it was', async (_name, end) => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    act(() => { end() })
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    await waitFor(() => expect(NODES.every(n => isRest(g, n.id))).toBe(true))
    expect(linesOf(g).every(l => l.width === 1)).toBe(true)
  })

  it('moves to another memory clicked, and a memory with no line keeps only itself and shows no list', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    await open(g, 'cc')
    await waitFor(() => expect(isDim(g, 'aa')).toBe(true))
    expect(isRest(g, 'cc') && isDim(g, 'bb') && isDim(g, 'dd') && isDim(g, 'ee')).toBe(true)
    expect(linesOf(g).every(l => l.width === 1)).toBe(true)
    expect(screen.queryByTestId('memory-graph-connected')).toBeNull()
  })

  it('lists the connected memories strongest first, and a press on one opens it and moves the dim and the view', async () => {
    renderTab()
    const g = await drawn()
    const card = await open(g, 'aa')
    const list = await within(card).findByTestId('memory-graph-connected')
    // A fact reads as its value; the closer memory comes first.
    expect(within(screen.getByTestId('memory-graph-connected-list')).getAllByRole('button').map(b => b.textContent)).toEqual(['dd value', 'bb text', 'ee value'])
    // Zoomed in, so the view has somewhere to go (the fit view already shows every memory).
    for (let i = 0; i < 3; i++) { const k = g.view.k; fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: '+' }); await waitFor(() => expect(g.view.k).toBeGreaterThan(k)) }
    const before = { ...g.view }
    fireEvent.click(within(list).getByRole('button', { name: 'bb text' }))
    await waitFor(() => expect(within(screen.getByTestId('memory-record-detail')).getByText('bb the whole memory')).toBeTruthy())
    await waitFor(() => expect(isDim(g, 'dd')).toBe(true))
    expect(isRest(g, 'bb') && isRest(g, 'aa') && isDim(g, 'cc')).toBe(true)
    // The keyboard focus that the pressed row had moves into the new card.
    await waitFor(() => expect(screen.getByTestId('memory-graph-detail').contains(document.activeElement)).toBe(true))
    expect(linesOf(g).find(l => l.key === pair('aa', 'bb'))?.width).toBe(CLICKED_LINK.width)
    expect(linesOf(g).find(l => l.key === pair('aa', 'dd'))?.width ?? 1).toBe(1)
    expect(g.view).not.toEqual(before)
  })

  it('shows one dim at a time: a box selection or a lit search standing, the click does not dim', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    const b = screen.getByRole('button', { name: 'Select an area' }); fireEvent.click(b)
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    await screen.findByText(/2 selected/)
    await waitFor(() => expect(isRest(g, 'cc')).toBe(true))
    // The card and its lines stay.
    expect(screen.getByTestId('memory-record-detail')).toBeTruthy()
    expect(linesOf(g).find(l => l.key === pair('aa', 'dd'))?.width).toBe(CLICKED_LINK.width)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByText(/2 selected/)).toBeNull())
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', score: 1 }], total: 1 } as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'cc' } })
    await waitFor(() => expect(isRest(g, 'cc')).toBe(true), { timeout: 3000 })
  })

  it.each([
    ['the card\'s close button', () => { fireEvent.click(within(screen.getByTestId('memory-record-detail')).getByRole('button', { name: 'Close' })) }],
    ['a press on empty canvas', () => { (graph().config.onBackgroundClick as (e: MouseEvent) => void)(new MouseEvent('click', { clientX: 2, clientY: 2 })) }],
  ])('under a lit search, keeps a clicked memory the search did not hit and those it links to undimmed, until %s', async (_name, end) => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'cc' } })
    // The hit gets its arrival; every other mark is no hit (-1), which the search dims.
    await waitFor(() => expect(g.imageIndices[indexOf('cc')]).toBeGreaterThanOrEqual(0), { timeout: 3000 })
    const hit = g.imageIndices[indexOf('cc')]
    await open(g, 'aa')
    // aa and the three it links to are packed as kept (graphSearchLight's KEPT_NO_HIT, -2), which the search does not dim; ff and the hit stay as they were.
    await waitFor(() => expect(['aa', 'bb', 'dd', 'ee'].map(id => g.imageIndices[indexOf(id)])).toEqual([-2, -2, -2, -2]))
    expect(g.imageIndices[indexOf('ff')]).toBe(-1)
    expect(g.imageIndices[indexOf('cc')]).toBe(hit)
    act(() => { end() })
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    await waitFor(() => expect(['aa', 'bb', 'dd', 'ee', 'ff'].every(id => g.imageIndices[indexOf(id)] === -1)).toBe(true))
    expect(g.imageIndices[indexOf('cc')]).toBe(hit)
  })

  it('keeps the click\'s look while the pointer still rests on the clicked memory', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    act(() => { (g.config.onPointMouseOver as (i: number) => void)(indexOf('aa')) })
    const own = linesOf(g).filter(l => l.key === pair('aa', 'dd'))
    expect(own[0]?.alpha).toBe(CLICKED_LINK.alpha)
  })

  it('changes no line while the pointer is on another memory, and keeps the dots as they were', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    const lines = Array.from(g.linkColors), dots = Array.from(g.colors)
    act(() => { (g.config.onPointMouseOver as (i: number) => void)(indexOf('cc')) })
    expect(Array.from(g.linkColors)).toEqual(lines)
    expect(Array.from(g.colors)).toEqual(dots)
    expect(linesOf(g).find(l => l.key === pair('aa', 'dd'))?.alpha).toBe(CLICKED_LINK.alpha)
    act(() => { (g.config.onPointMouseOut as () => void)() })
    expect(Array.from(g.linkColors)).toEqual(lines)
  })

  it('changes no line while the keyboard focus is on another memory', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    const lines = Array.from(g.linkColors)
    const canvas = screen.getByTestId('memory-graph-canvas')
    // The walk starts on the nearest mark; step on until it rests on a memory other than the clicked one.
    for (let i = 0; i < NODES.length && [undefined, indexOf('aa')].includes(g.config.focusedPointIndex as number | undefined); i++) fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect([undefined, indexOf('aa')]).not.toContain(g.config.focusedPointIndex))
    expect(Array.from(g.linkColors)).toEqual(lines)
  })

  it.each([
    ['the edit box is open', async () => { fireEvent.click(within(screen.getByTestId('memory-record-detail')).getByRole('button', { name: 'Edit' })); await screen.findByRole('dialog') }],
    ['the select switch is on', async () => { fireEvent.click(screen.getByRole('button', { name: 'Select an area' })) }],
    ['a pan has just ended', async () => {
      const canvas = screen.getByTestId('memory-graph-canvas')
      pointer('pointerdown', canvas, { button: 0, clientX: 100, clientY: 100 })
      pointer('pointermove', window, { clientX: 160, clientY: 130 })
      pointer('pointerup', window, { clientX: 160, clientY: 130 })
    }],
    ['a box drawn with the select switch has just been lifted over memories', async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Select an area' }))
      const canvas = screen.getByTestId('memory-graph-canvas')
      pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 450, clientY: 300 })
      pointer('pointerup', window, { clientX: 450, clientY: 300 })
      await screen.findByText(/2 selected/)
    }],
  ])('keeps the card on a press on empty canvas while %s', async (_name, arm) => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await arm()
    act(() => { (g.config.onBackgroundClick as (e: MouseEvent) => void)(new MouseEvent('click', { clientX: 2, clientY: 2 })) })
    expect(screen.getByTestId('memory-record-detail')).toBeTruthy()
  })

  it('fades the wide card\'s cut bottom edge while more of it sits below, and not at its end', async () => {
    installInitialResizeObserver()
    // jsdom does no layout: the card's box is 400 px over 1,000 px of content, scrolled as `scrolled` says.
    let scrolled = 0
    const isCard = (el: Element) => (el as HTMLElement).dataset?.testid === 'memory-graph-detail'
    const real = { clientHeight: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight')!, scrollHeight: Object.getOwnPropertyDescriptor(Element.prototype, 'scrollHeight')!, scrollTop: Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')! }
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get() { return isCard(this) ? 400 : real.clientHeight.get!.call(this) } })
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get() { return isCard(this) ? 1000 : real.scrollHeight.get!.call(this) } })
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', { configurable: true, get() { return isCard(this) ? scrolled : real.scrollTop.get!.call(this) }, set() {} })
    onTestFinished(() => {
      for (const name of ['clientHeight', 'scrollHeight', 'scrollTop'] as const) delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
      vi.unstubAllGlobals()
    })
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    const card = await screen.findByTestId('memory-graph-detail')
    await waitFor(() => expect(card.className.includes(MORE_BELOW_MASK)).toBe(true))
    scrolled = 600
    act(() => { card.dispatchEvent(new Event('scroll')) })
    await waitFor(() => expect(card.className.includes(MORE_BELOW_MASK)).toBe(false))
  })

  it('still lights a recalled memory it dimmed', async () => {
    motion.reduced = false
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    act(() => { window.dispatchEvent(new CustomEvent('mc:memory-activity', { detail: { store: 'member-a', kind: 'recall', ids: ['cc'], ts: 1 } })) })
    // The light is uploaded for the dimmed mark; the shader lights it from its dimmed colour.
    await waitFor(() => expect(g.imageIndices[indexOf('cc')]).toBeGreaterThanOrEqual(0))
  })
})

describe('Select all on a clicked memory\'s card', () => {
  const pressSelectAll = async () => {
    const list = await within(screen.getByTestId('memory-record-detail')).findByTestId('memory-graph-connected')
    fireEvent.click(within(list).getByRole('button', { name: 'Select all' }))
  }

  it('selects the memory and every memory it links to, with the chip\'s count, and no count request', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    // aa and the three it links to: bb, dd, ee.
    expect(await screen.findByText(/4 selected/)).toBeTruthy()
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
    // Its memories keep their colour; the rest stays dim, through the canvas, with no veil.
    expect(isRest(g, 'aa') && isRest(g, 'bb') && isRest(g, 'dd') && isRest(g, 'ee')).toBe(true)
    expect(isDim(g, 'cc') && isDim(g, 'ff')).toBe(true)
    expect(screen.queryByTestId('memory-graph-selection-dim')).toBeNull()
    // The opened memory is in the pick with every memory it reaches: its lines stay lit.
    expect(linesOf(g).find(l => l.key === pair('aa', 'dd'))?.width).toBe(CLICKED_LINK.width)
  })

  it('changes no line while the pointer is on a memory outside it, the card closed', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    await screen.findByText(/4 selected/)
    fireEvent.click(within(screen.getByTestId('memory-record-detail')).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    // Zoomed in, so the view draws memories' own lines and not only the topics'.
    for (let i = 0; i < 3; i++) { const k = g.view.k; fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: '+' }); await waitFor(() => expect(g.view.k).toBeGreaterThan(k)) }
    await waitFor(() => expect(linesOf(g).some(l => l.key === pair('aa', 'bb'))).toBe(true))
    const lines = Array.from(g.linkColors)
    act(() => { (g.config.onPointMouseOver as (i: number) => void)(indexOf('cc')) })
    expect(Array.from(g.linkColors)).toEqual(lines)
  })

  it('stays when the card closes or another memory opens, and clears as a box does', async () => {
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    await screen.findByText(/4 selected/)
    fireEvent.click(within(screen.getByTestId('memory-record-detail')).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    expect(screen.getByText(/4 selected/)).toBeTruthy()
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    // Another memory opened: the selection and its colours hold; the click does not dim on top.
    await open(g, 'cc')
    expect(screen.getByText(/4 selected/)).toBeTruthy()
    await waitFor(() => expect(isRest(g, 'aa') && isDim(g, 'ff')).toBe(true))
    // A memory opened outside the pick lights no line of its own: only the pick shapes the canvas.
    await open(g, 'ff')
    await waitFor(() => expect(isDim(g, 'ff')).toBe(true))
    expect(linesOf(g).some(l => l.width === CLICKED_LINK.width && l.alpha === 1)).toBe(false)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByText(/4 selected/)).toBeNull())
  })

  it('Show in Memories lists exactly its records, by ref and with no box', async () => {
    const jump = renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    const chip = (await screen.findByText(/4 selected/)).closest('[role="status"]') as HTMLElement
    fireEvent.click(within(chip).getByRole('button', { name: 'Show in Memories' }))
    const refOf = (id: string) => NODES.find(n => n.id === id)!.ref
    expect([...(jump.mock.calls[0][0] as string[])].sort()).toEqual(['aa', 'bb', 'dd', 'ee'].map(refOf).sort())
    expect(jump.mock.calls[0][2]).toBeUndefined()
  })

  it('Copy to sends its records as picks, with no query', async () => {
    vi.mocked(api.memoryStores).mockResolvedValue({ stores: [STORE_ROW('member-a'), STORE_ROW('member-juniper')], active: 'default' } as never)
    vi.mocked(api.memoryCopyJobStart).mockReturnValue(new Promise(() => {}) as never)
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    const chip = (await screen.findByText(/4 selected/)).closest('[role="status"]') as HTMLElement
    fireEvent.pointerDown(within(chip).getByRole('button', { name: /^Copy to…/ }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await within(await screen.findByRole('menu')).findByRole('menuitem', { name: /juniper/ }))
    await waitFor(() => expect(api.memoryCopyJobStart).toHaveBeenCalled())
    const what = vi.mocked(api.memoryCopyJobStart).mock.calls[0][4]
    expect(what).not.toHaveProperty('selection')
    expect(('items' in what ? what.items : []).map(item => item.id).sort()).toEqual(['aa', 'bb', 'dd', 'ee'])
  })

  it('loses a forgotten memory and keeps the rest selected', async () => {
    vi.mocked(api.memoryEditPreview).mockResolvedValue({
      preview_id: 'forget-bb', expires_at: '2026-12-31T12:00:00Z', matched_count: 1, changed_count: 1, unchanged_count: 0,
      entries: [{ before: recordOf(NODES[1].ref), after: null, operation: 'forget' }], preview_offset: 0, preview_limit: 25, preview_has_more: false, warnings: [],
    } as never)
    vi.mocked(api.memoryEditApply).mockImplementation(async () => {
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES.filter(n => n.id !== 'bb'), cursor: null } as never)
      return { changed_count: 1 } as never
    })
    const jump = renderTab()
    const g = await drawn()
    await open(g, 'aa')
    await pressSelectAll()
    await screen.findByText(/4 selected/)
    const card = await open(g, 'bb')
    fireEvent.click(within(card).getByRole('button', { name: 'Forget', exact: true }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview changes', exact: true }))
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Forget selected memories: 1', exact: true }))
    const chip = (await screen.findByText(/3 selected/, undefined, LAZY_INIT)).closest('[role="status"]') as HTMLElement
    fireEvent.click(within(chip).getByRole('button', { name: 'Show in Memories' }))
    const refOf = (id: string) => NODES.find(n => n.id === id)!.ref
    expect([...(jump.mock.calls[0][0] as string[])].sort()).toEqual(['aa', 'dd', 'ee'].map(refOf).sort())
  })

  it('on a phone, closes the sheet and leaves the selection', async () => {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(max-width: 767px)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    try {
      renderTab()
      const g = await drawn()
      act(() => g.config.onPointClick!(indexOf('aa')))
      // A phone's full card is a sheet, opened from the small card's Details.
      fireEvent.click(within(await screen.findByTestId('memory-graph-peek')).getByRole('button', { name: /Details/ }))
      const sheet = await screen.findByRole('dialog')
      fireEvent.click(within(await within(sheet).findByTestId('memory-graph-connected')).getByRole('button', { name: 'Select all' }))
      expect(await screen.findByText(/4 selected/)).toBeTruthy()
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    } finally { window.matchMedia = was }
  })

  it('is not offered while a search is lit: one dim shows at a time', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', score: 1 }], total: 1 } as never)
    renderTab()
    const g = await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'cc' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalled(), { timeout: 3000 })
    await act(async () => {})
    await open(g, 'aa')
    const list = await within(screen.getByTestId('memory-record-detail')).findByTestId('memory-graph-connected')
    await waitFor(() => expect(within(list).getAllByRole('button').length).toBeGreaterThan(2))
    expect(within(list).queryByRole('button', { name: 'Select all' })).toBeNull()
  })

  it('is not offered while a listed memory has no record read yet', async () => {
    const unread = { ...NODES[1], ref: '', record: { kind: 'directive' as const, id: '' } }
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [NODES[0], unread, ...NODES.slice(2)], cursor: null } as never)
    renderTab()
    const g = await drawn()
    await open(g, 'aa')
    const list = await within(screen.getByTestId('memory-record-detail')).findByTestId('memory-graph-connected')
    // Listed (it has a title), so only the record check withholds the button.
    await waitFor(() => expect(within(list).getByRole('button', { name: /bb text/ })).toBeTruthy())
    await act(async () => {})
    expect(within(list).queryByRole('button', { name: 'Select all' })).toBeNull()
  })

  // The server takes MANUAL_LIMIT picks in one copy and refs in one list filter, the opened
  // memory among them: a hub whose set would pass that gets no button at all.
  it.each([[MANUAL_LIMIT, true], [MANUAL_LIMIT + 1, false]])('with %i memories in all, offers it: %s', async (size, offered) => {
    const spokes = Array.from({ length: size - 1 }, (_, i) => node(`s${String(i).padStart(4, '0')}`, 'fact', -55 + (i % 100) * 1.1, -55 + Math.floor(i / 100) * 10))
    const hub = node('hub', 'fact', 0, 58, spokes.map((s, i) => [s.id, 0.9 - i / 1e4] as [string, number]))
    const many = [hub, ...spokes]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: many, cursor: null } as never)
    vi.mocked(api.memoryRecords).mockImplementation(((_store: string, q: { filters: { ref: string[] } }) => {
      const n = many.find(x => x.ref === q.filters.ref[0])!
      return Promise.resolve({ entries: [{ kind: 'fact', id: n.id, text: `${n.id} the whole memory`, revision: 'r1', source: 'manual' }], total: 1, has_more: false })
    }) as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), clusters: [{ ...CLUSTERS[0], count: many.length }], totals: { fact: many.length, lesson: 0, episode: 0 } } as never)
    renderTab()
    await waitFor(() => expect(graph().positions.length).toBe(many.length * 2), LAZY_INIT)
    act(() => graph().config.onPointClick!(0))
    const list = await within(await screen.findByTestId('memory-record-detail')).findByTestId('memory-graph-connected')
    expect(!!within(list).queryByRole('button', { name: 'Select all' })).toBe(offered)
  })
})

describe('a clicked memory\'s lines grow out of it', () => {
  // The patched line shader reads kcGrow.uniform(texture size) each draw: the clicked point's texel and the share drawn.
  const SIZE = 4
  const uniformOf = (g: FakeGraph) => (g.config.kcGrow as LinkGrowth).uniform(SIZE)
  /** Texel x, texel y and share; the fourth component (the first own line) has its own test. */
  const grow = (g: FakeGraph) => uniformOf(g).slice(0, 3)
  const texel = (id: string) => [indexOf(id) % SIZE, Math.floor(indexOf(id) / SIZE)]
  // The phone sidebar's reveal, written out here so a change to either side shows.
  const SIDEBAR = cubicBezier(0.32, 0.72, 0, 1)
  async function openGrowing() {
    motion.reduced = false
    renderTab()
    const g = await drawn()
    animationFrames.takeControl()
    onTestFinished(() => animationFrames.release())
    act(() => g.config.onPointClick!(indexOf('aa')))
    await screen.findByTestId('memory-record-detail')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    return g
  }

  it('starts at no length, follows the sidebar\'s curve, ends whole, and then asks for no frame', async () => {
    const g = await openGrowing()
    expect(grow(g)).toEqual([...texel('aa'), 0])
    act(() => animationFrames.step(1000))
    expect(grow(g)[2]).toBe(0)
    act(() => animationFrames.step(1000 + LINK_GROW_MS / 4))
    expect(grow(g)[2]).toBeCloseTo(SIDEBAR(0.25), 6)
    // Each frame of the growth is drawn.
    const drawnBefore = g.oneFrames
    act(() => animationFrames.step(1000 + LINK_GROW_MS / 2))
    expect(g.oneFrames).toBeGreaterThan(drawnBefore)
    expect(grow(g)[2]).toBeCloseTo(SIDEBAR(0.5), 6)
    expect(grow(g).slice(0, 2)).toEqual(texel('aa'))
    act(() => animationFrames.step(1000 + LINK_GROW_MS))
    // Whole: no line matches the growth any more, and the picture is the static one.
    expect(grow(g)).toEqual([-1, -1, 1])
    const frames = g.oneFrames
    for (let i = 1; i <= 5; i++) act(() => animationFrames.step(1000 + LINK_GROW_MS + i * 16))
    expect(g.oneFrames).toBe(frames)
  })

  it('draws the lines whole at once with reduced motion, and asks for no frame', async () => {
    renderTab()
    const g = await drawn()
    animationFrames.takeControl()
    onTestFinished(() => animationFrames.release())
    act(() => g.config.onPointClick!(indexOf('aa')))
    await screen.findByTestId('memory-record-detail')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    expect(grow(g)).toEqual([-1, -1, 1])
    const frames = g.oneFrames
    for (let i = 1; i <= 5; i++) act(() => animationFrames.step(1000 + i * 16))
    expect(g.oneFrames).toBe(frames)
  })

  it('never draws the clicked memory\'s lines whole before they grow', async () => {
    motion.reduced = false
    renderTab()
    const g = await drawn()
    animationFrames.takeControl()
    onTestFinished(() => animationFrames.release())
    const before = g.growSeen.length
    act(() => g.config.onPointClick!(indexOf('aa')))
    await screen.findByTestId('memory-record-detail')
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    // Every draw from the click on, the one that first shows its lines included, sees the growth at its start.
    const sinceClick = g.growSeen.slice(before)
    expect(sinceClick.length).toBeGreaterThan(0)
    expect(sinceClick).toEqual(sinceClick.map(() => 0))
  })

  it('tells the shader where its own lines start in the drawn links', async () => {
    const g = await openGrowing()
    const firstOwn = uniformOf(g)[3]
    const own = [pair('aa', 'bb'), pair('aa', 'dd'), pair('aa', 'ee')]
    expect(linesOf(g).slice(firstOwn).map(l => l.key).sort()).toEqual([...own].sort())
  })

  it('grows again from the new memory when another is clicked mid-growth', async () => {
    const g = await openGrowing()
    act(() => animationFrames.step(1000))
    act(() => animationFrames.step(1000 + LINK_GROW_MS / 2))
    act(() => g.config.onPointClick!(indexOf('bb')))
    await waitFor(() => expect(isDim(g, 'dd')).toBe(true))
    expect(grow(g)).toEqual([...texel('bb'), 0])
    act(() => animationFrames.step(2000))
    act(() => animationFrames.step(2000 + LINK_GROW_MS / 2))
    expect(grow(g)[2]).toBeCloseTo(SIDEBAR(0.5), 6)
    expect(grow(g).slice(0, 2)).toEqual(texel('bb'))
  })

  it('draws the lines whole at once when reduced motion is turned on mid-growth', async () => {
    motion.reduced = false
    const tab = renderTab()
    const g = await drawn()
    animationFrames.takeControl()
    onTestFinished(() => animationFrames.release())
    act(() => g.config.onPointClick!(indexOf('aa')))
    await screen.findByTestId('memory-record-detail')
    act(() => animationFrames.step(1000))
    act(() => animationFrames.step(1000 + LINK_GROW_MS / 4))
    expect(grow(g)[2]).toBeGreaterThan(0)
    expect(grow(g)[2]).toBeLessThan(1)
    motion.reduced = true
    act(() => { tab.rerender() })
    expect(grow(g)).toEqual([-1, -1, 1])
    const frames = g.oneFrames
    for (let i = 1; i <= 5; i++) act(() => animationFrames.step(1000 + LINK_GROW_MS / 4 + i * 16))
    expect(g.oneFrames).toBe(frames)
  })

  it('leaves nothing growing when the card closes', async () => {
    const g = await openGrowing()
    act(() => animationFrames.step(1000))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    expect(grow(g)).toEqual([-1, -1, 1])
    const frames = g.oneFrames
    for (let i = 1; i <= 5; i++) act(() => animationFrames.step(1000 + i * 16))
    expect(g.oneFrames).toBe(frames)
  })
})

describe('a phone shows a tapped memory in a small card above the canvas', () => {
  const asPhone = () => {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(max-width: 767px)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    onTestFinished(() => { window.matchMedia = was })
  }
  const peek = () => screen.findByTestId('memory-graph-peek')
  const controls = () => screen.getByTestId('memory-graph-controls')
  const tap = (g: FakeGraph, id: string) => act(() => g.config.onPointClick!(indexOf(id)))

  it('shows its kind and text in the controls\' box, with no sheet over the canvas, and its lines lit', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    const card = await peek()
    expect(await within(card).findByText('aa the whole memory')).toBeTruthy()
    expect(within(card).getByText('Fact')).toBeTruthy()
    expect(card.parentElement).toBe(controls().parentElement)
    expect(controls().className).toContain('invisible')
    expect(screen.queryByRole('dialog')).toBeNull()
    await waitFor(() => expect(isDim(g, 'cc')).toBe(true))
    expect(isRest(g, 'bb') && isRest(g, 'dd')).toBe(true)
  })

  it('shows the graph\'s own title at once while the record has not answered', async () => {
    asPhone()
    vi.mocked(api.memoryRecords).mockImplementation((() => new Promise(() => {})) as never)
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    const card = await peek()
    expect(within(card).getByText('aa text')).toBeTruthy()
    expect(card.getAttribute('aria-busy')).toBe('true')
  })

  it('opens the full sheet only from Details, and closing the sheet goes back to the small card', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    const card = await peek()
    await within(card).findByText('aa the whole memory')
    expect(screen.queryByRole('dialog')).toBeNull()
    // Pressed as a person does: the button has the focus when it opens the sheet.
    const details = within(card).getByRole('button', { name: /Details/ })
    act(() => details.focus())
    fireEvent.click(details)
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByRole('button', { name: 'Edit' })).toBeTruthy()
    fireEvent.click(within(sheet).getAllByRole('button', { name: 'Close' })[0])
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(await within(await peek()).findByText('aa the whole memory')).toBeTruthy()
    // The sheet's close gives the focus back to the Details that opened it.
    await waitFor(() => expect(document.activeElement).toBe(within(screen.getByTestId('memory-graph-peek')).getByRole('button', { name: /Details/ })))
  })

  it('goes back to the small card on Escape in the sheet, and a second Escape ends the open', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    fireEvent.click(within(await peek()).getByRole('button', { name: /Details/ }))
    await screen.findByRole('dialog')
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByTestId('memory-graph-peek')).toBeTruthy()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('memory-graph-peek')).toBeNull())
  })

  it('opens a memory pressed in the sheet\'s list in the sheet too', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    fireEvent.click(within(await peek()).getByRole('button', { name: /Details/ }))
    const list = await within(await screen.findByRole('dialog')).findByTestId('memory-graph-connected')
    fireEvent.click(await within(list).findByRole('button', { name: /dd/ }))
    expect(await within(await screen.findByRole('dialog')).findByText('dd the whole memory')).toBeTruthy()
  })

  it('closes from its own close button, and the search and controls come back as they were', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    fireEvent.change(within(controls()).getByRole('searchbox'), { target: { value: 'zzz' } })
    tap(g, 'aa')
    const card = await peek()
    fireEvent.click(within(card).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-peek')).toBeNull())
    expect(controls().className).not.toContain('invisible')
    expect((within(controls()).getByRole('searchbox') as HTMLInputElement).value).toBe('zzz')
  })

  it('changes in place on a tap on another memory: one card at a time', async () => {
    asPhone()
    renderTab()
    const g = await drawn()
    tap(g, 'aa')
    await within(await peek()).findByText('aa the whole memory')
    tap(g, 'bb')
    await waitFor(() => expect(within(screen.getByTestId('memory-graph-peek')).getByText('bb the whole memory')).toBeTruthy())
    expect(screen.getAllByTestId('memory-graph-peek')).toHaveLength(1)
  })
})
