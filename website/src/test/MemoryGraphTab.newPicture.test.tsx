import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { graphClient } from './graphTestClient'
import { afterAll, afterEach, beforeEach, describe, expect, it, onTestFailed, onTestFinished, vi } from 'vitest'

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
  /** `frameless`: the canvas takes draws but paints no frame yet (its device still starting). */
  const state = { failNext: false, deviceFails: false, frameless: false }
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
    drew() { if (!state.frameless) (this.config.kcAfterDraw as (() => void) | undefined)?.() }
    render(_alpha?: number, duration?: number) { this.renders.push(duration); this.drew() }
    transforms = 0
    view = { k: 0, x: 0, y: 0 }
    ks: number[] = []
    setViewTransform(t: { k: number; x: number; y: number }) { this.transforms++; this.view = t; this.ks.push(t.k); this.drew() }
    /** cosmos.gl's own d3-zoom; `accept` is the filter the tab left on it. */
    zoomInstance = { behavior: { accept: null as null | (() => boolean), filter(f: () => boolean) { this.accept = f } } }
    destroy() {}
  }
  return { instances, FakeGraph, set failNext(v: boolean) { state.failNext = v }, set deviceFails(v: boolean) { state.deviceFails = v }, set frameless(v: boolean) { state.frameless = v } }
})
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
/** `off`: the one lookup of live memories says no memory is live (a reader that
 *  bypasses it would still act). */
const liveSwitch = vi.hoisted(() => ({ off: false }))
vi.mock('../pages/overview/memoryGraph/liveMarks', async importOriginal => {
  const real = await importOriginal<typeof import('../pages/overview/memoryGraph/liveMarks')>()
  return { liveMark: ((p, item) => (liveSwitch.off ? undefined : real.liveMark(p, item))) as typeof real.liveMark }
})

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'
import { fakeIndexedDb } from './fakeIndexedDb'
import { __resetPictureStoreForTests } from '../pages/overview/memoryGraph/pictureStore'

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { i18nT } from '../i18n/t'
/** A mouse draws a box only with the select switch on: press it unless it is on already. */
const armBox = () => { const b = screen.getByRole('button', { name: 'Select an area' }); if (b.getAttribute('aria-pressed') !== 'true') fireEvent.click(b) }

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
/** The canvas once the visible nodes are drawn and the tab shows them: the select switch
 *  mounts with the tab's own drawn state, which can commit after the positions land. */
async function drawn(n = NODES.length) {
  await waitFor(() => expect(graph().positions.length).toBe(n * 2), LAZY_INIT)
  await screen.findByRole('button', { name: 'Select an area' }, LAZY_INIT)
  return graph()
}

beforeEach(() => {
  liveSwitch.off = false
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

describe('the one new-picture path: a dropped picture, or one of another build, leaves no holder of an old id', () => {
  const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
    Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
    act(() => { target.dispatchEvent(event) })
  }
  const dragBox = () => {
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
  }
  const selected = (n: number) => i18nT('memoryPage.graph_selected', { count: n, formatted: String(n) })
  const found = (n: number) => i18nT('memoryPage.graph_found', { count: n, formatted: String(n) })
  const shown = (state: 'hidden' | 'visible') => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    document.dispatchEvent(new Event('visibilitychange'))
  }
  afterEach(() => { Reflect.deleteProperty(document, 'visibilityState') })
  /** Every plain overview names token G1; a gone check answers what `check` gives. */
  let check: () => Promise<unknown> = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
  beforeEach(() => {
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? check() : Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1' })) as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'aa', x: -50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
  })
  /** A gone check the server cannot answer, and the same on the fresh read it started:
   *  the picture goes, with the load error and its Retry, which is returned (not pressed). */
  async function dropAfterTwoChecks() {
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: null })
    act(() => { shown('hidden') }); act(() => { shown('visible') })
    return screen.findByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }, LAZY_INIT)
  }
  /** The picture goes, then is read again: a dropped picture's Retry, or a Refresh of a rebuilt layout. */
  const PATHS = {
    'Retry after a dropped picture': async () => {
      fireEvent.click(await dropAfterTwoChecks())
    },
    'a rebuild': async () => {
      vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
        Promise.resolve({ ...overview(), layout: 'L2', revision: 'R2', gone_at: 'G2', ...(o?.goneSince ? { gone: null } : {}) })) as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES.map(n => ({ ...n, id: `${n.id}-2` })), cursor: null } as never)
      fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    },
  } as const

  it('a hover on a stored copy before its first check answers shows its title once the check answers, with no second move', async () => {
    const original = globalThis.indexedDB
    const idb = fakeIndexedDb()
    ;(globalThis as { indexedDB?: unknown }).indexedDB = idb.factory
    __resetPictureStoreForTests()
    onTestFinished(() => { (globalThis as { indexedDB?: unknown }).indexedDB = original; __resetPictureStoreForTests() })
    // The browser keeps only opaque graph ids ("m" and sixteen hex digits).
    const opaque = NODES.map((n, i) => ({ ...n, id: `m${(i + 1).toString(16).padStart(16, '0')}` }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: opaque, cursor: null } as never)
    // A first open reads and keeps the picture; a reload draws that kept copy.
    const first = render(<QueryClientProvider client={graphClient()}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    await drawn()
    await waitFor(() => expect(idb.data.size).toBeGreaterThan(1))
    first.unmount()
    dropKeptTiles()
    cosmos.instances.length = 0
    let answer: (v: unknown) => void = () => {}
    check = () => new Promise(r => { answer = r })
    // A whole-store read the reload starts of its own, if any, is held, so the drawn copy
    // stays the kept one; a read at one dot (its title) answers.
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => (box[2] - box[0] < 100
      ? Promise.resolve({ status: 'ready', layout: 'L1', nodes: opaque, cursor: null })
      : new Promise(() => {}))) as never)
    renderTab()
    const g = await drawn()
    const at = [...g.positions].findIndex((v, i) => i % 2 === 0 && v === 50) / 2
    act(() => g.config.onPointMouseOver!(at))
    expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
    await act(async () => { answer({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] }) })
    expect((await screen.findByTestId('memory-graph-hover')).textContent).toContain('bb text')
  })

  it('topic names on a stored copy placed before its first check show once the check answers, with no move, and the keyboard reaches them', async () => {
    const original = globalThis.indexedDB
    const idb = fakeIndexedDb()
    ;(globalThis as { indexedDB?: unknown }).indexedDB = idb.factory
    __resetPictureStoreForTests()
    onTestFinished(() => { (globalThis as { indexedDB?: unknown }).indexedDB = original; __resetPictureStoreForTests() })
    // Dense enough that the view names its topic, not its memories.
    const many = Array.from({ length: 400 }, (_, i) => ({ ...node(`m${(i + 1).toString(16).padStart(16, '0')}`, 'fact', -50 + (i % 20) * 5, -50 + Math.floor(i / 20) * 5), label: '' }))
    const dense = { ...overview(400), revision: 'R1', gone_at: 'G1' }
    check = () => Promise.resolve({ ...dense, gone: [] })
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) => (o?.goneSince ? check() : Promise.resolve(dense))) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: many, cursor: null } as never)
    const first = render(<QueryClientProvider client={graphClient()}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    await drawn(many.length)
    await waitFor(() => expect(idb.data.size).toBeGreaterThan(1))
    first.unmount()
    dropKeptTiles()
    cosmos.instances.length = 0
    let answer: (v: unknown) => void = () => {}
    check = () => new Promise(r => { answer = r })
    // Nothing the reload reads answers: what is drawn is the kept copy.
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(() => {})) as never)
    renderTab()
    const g = await drawn(many.length)
    const topicName = () => screen.queryAllByText(/^topic/).length
    // Placed while the copy is unchecked: every mark is filtered out, so no name shows.
    await act(async () => { g.drew() })
    expect(topicName()).toBe(0)
    await act(async () => { answer({ ...dense, gone: [] }) })
    // The check answered: the names are placed again with no camera move.
    await waitFor(() => expect(topicName()).toBeGreaterThan(0), LAZY_INIT)
    // And the keyboard reaches the topic name, which is announced.
    fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: 'ArrowRight' })
    await waitFor(() => expect([...document.querySelectorAll('[aria-live="polite"]')].some(e => /^topic/.test(e.textContent ?? ''))).toBe(true), LAZY_INIT)
  })

  it('a gone check the server cannot answer keeps the canvas drawn and usable, and the fresh read swaps in place', async () => {
    renderTab()
    const g = await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const controls = screen.getByTestId('memory-graph-controls')
    const land = holdReads()
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: null })
    act(() => { shown('hidden') }); act(() => { shown('visible') })
    // The fresh read starts, unseen: nothing is cleared, no bar, the controls and search stay on.
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-canvas')).toBe(canvas)
    expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeNull()
    expect(screen.queryByTestId('memory-graph-rereading')).toBeNull()
    expect(screen.queryByTestId('memory-graph-loading-status')).toBeNull()
    expect(screen.getByTestId('memory-graph-controls')).toBe(controls)
    expect((screen.getByRole('searchbox') as HTMLInputElement).disabled).toBe(false)
    // The fresh picture's own check answers; it lands on the same canvas and camera.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES)
    await waitFor(() => expect(graph()).toBe(g), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-canvas')).toBe(canvas)
    expect(screen.queryByTestId('memory-graph-load-error')).toBeNull()
  })

  it.each(Object.keys(PATHS))('after %s: the box selection and its count go', async path => {
    renderTab()
    await drawn()
    dragBox()
    expect(await screen.findByText(selected(2), {}, LAZY_INIT)).toBeTruthy()
    await PATHS[path as keyof typeof PATHS]()
    await waitFor(() => expect(screen.queryByText(selected(2))).toBeNull(), LAZY_INIT)
  })

  /** Opens bb's detail, opens its edit box and types into it: the box. */
  async function typeInEdit(g: { positions: Float32Array; config: { onPointClick?: (i: number) => void } }) {
    act(() => g.config.onPointClick!(1))
    const panel = await screen.findByTestId('memory-record-detail', {}, LAZY_INIT)
    fireEvent.click(within(panel).getByRole('button', { name: 'Edit', exact: true }))
    const box = within(await screen.findByRole('dialog')).getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'typed, not saved' } })
    return box
  }
  /** Every tile read from now on waits; `land` answers them all with `nodes`. */
  function holdReads() {
    let land: (nodes: typeof NODES) => void = () => {}
    const read = new Promise(r => { land = nodes => r({ status: 'ready', layout: 'L1', nodes, cursor: null }) })
    vi.mocked(api.memoryGraphNodes).mockReturnValue(read as never)
    return (nodes: typeof NODES) => act(async () => { land(nodes) })
  }

  it('a re-read keeps the opened detail, its edit box and the typed text mounted when the fresh picture holds the memory', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    const retry = await dropAfterTwoChecks()
    const land = holdReads()
    fireEvent.click(retry)
    await screen.findByTestId('memory-graph-loading-status', {}, LAZY_INIT)
    // The fresh picture's own check answers.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
    expect(box.value).toBe('typed, not saved')
    await land(NODES)
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeTruthy(), LAZY_INIT)
    expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
    expect(box.value).toBe('typed, not saved')
  })

  it('a re-read keeps an opened detail with no edit box open when the fresh picture holds the memory', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    const panel = await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)
    const retry = await dropAfterTwoChecks()
    const land = holdReads()
    fireEvent.click(retry)
    await screen.findByTestId('memory-graph-loading-status', {}, LAZY_INIT)
    // The fresh picture's own check answers.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES)
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeTruthy(), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-detail')).toBe(panel)
  })

  it('the opened detail and its typed text are the same element in every state the page goes through', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    const same = () => {
      expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
      expect(box.value).toBe('typed, not saved')
    }
    // `gone: null`, and the fresh read fails: the picture stays drawn, with the load error over it.
    vi.mocked(api.memoryGraphNodes).mockRejectedValue(new Error('offline'))
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: null })
    act(() => { shown('hidden') }); act(() => { shown('visible') })
    await screen.findByTestId('memory-graph-load-error', {}, LAZY_INIT)
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
    same()
    const retry = await screen.findByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }, LAZY_INIT)
    same()
    // Retry reads an empty store: the empty state.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? check() : Promise.resolve({ ...overview(), totals: {}, clusters: [], revision: 'R2', gone_at: 'G1' })) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [], cursor: null } as never)
    fireEvent.click(retry)
    await screen.findByText(i18nT('pages.overview.memoryGraphTab.no_memory_data_to_visualize_add_preferences_proj'), {}, LAZY_INIT)
    same()
    // A read that brings the memories back: the graph again.
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      o?.goneSince ? check() : Promise.resolve({ ...overview(), revision: 'R3', gone_at: 'G1' })) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeTruthy(), LAZY_INIT)
    same()
  })

  it('a gone check naming the memory being edited keeps the detail and its typed text', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    // Forgotten elsewhere while it is edited: the check names it.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G2', gone: [NODES[1].id] })
    await act(async () => { shown('hidden'); shown('visible') })
    await waitFor(() => expect(vi.mocked(api.memoryGraphOverview).mock.calls.some(c => (c[1] as { goneSince?: string } | undefined)?.goneSince)).toBe(true))
    await act(async () => {})
    expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
    expect(box.value).toBe('typed, not saved')
  })

  it('a failed gone check keeps the picture and the typed text: nothing is read again, no notice', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    check = () => Promise.reject(new TypeError('Failed to fetch'))
    await act(async () => { shown('hidden'); shown('visible') })
    await waitFor(() => expect(vi.mocked(api.memoryGraphOverview).mock.calls.some(c => (c[1] as { goneSince?: string } | undefined)?.goneSince)).toBe(true))
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
    expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeNull()
    expect(screen.queryByTestId('memory-graph-load-error')).toBeNull()
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
    expect(box.value).toBe('typed, not saved')
  })

  it('a gone check that cannot answer, then a fresh read without the opened memory, closes its detail in place', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    expect(await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)).toBeTruthy()
    const land = holdReads()
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: null })
    act(() => { shown('hidden') }); act(() => { shown('visible') })
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads), LAZY_INIT)
    // Kept while the fresh read runs: nothing says yet whether the memory left.
    expect(screen.getByTestId('memory-graph-detail')).toBeTruthy()
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES.filter((_n, i) => i !== 1))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
  })

  it('a re-read whose fresh picture no longer holds the opened memory closes its detail when nothing was typed', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    expect(await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)).toBeTruthy()
    const retry = await dropAfterTwoChecks()
    const land = holdReads()
    fireEvent.click(retry)
    await screen.findByTestId('memory-graph-loading-status', {}, LAZY_INIT)
    // The fresh picture's own check answers.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES.filter((_n, i) => i !== 1))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
  })

  it('a re-read whose fresh picture no longer holds the opened memory keeps its edit box and the typed text', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    const retry = await dropAfterTwoChecks()
    const land = holdReads()
    fireEvent.click(retry)
    await screen.findByTestId('memory-graph-loading-status', {}, LAZY_INIT)
    // The fresh picture's own check answers.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES.filter((_n, i) => i !== 1))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeTruthy(), LAZY_INIT)
    expect(within(screen.getByRole('dialog')).getByRole('textbox')).toBe(box)
    expect(box.value).toBe('typed, not saved')
  })

  it.each(['a rebuild'])('after %s: an opened detail closes', async path => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    expect(await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)).toBeTruthy()
    await PATHS[path as keyof typeof PATHS]()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
  })

  it.each(Object.keys(PATHS))('after %s: the search hits of the old picture go, and the search is asked again', async path => {
    // A failing run names every search, overview and dots read it made, in order.
    // eslint-disable-next-line no-console -- the failing run's own record of its calls
    onTestFailed(() => { console.log(`search-again (${path}) calls:`, JSON.stringify({ search: vi.mocked(api.memoryGraphSearch).mock.calls, overview: vi.mocked(api.memoryGraphOverview).mock.calls, dots: vi.mocked(api.memoryGraphDots).mock.calls.length })) })
    renderTab()
    await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'aa' } })
    expect(await screen.findByText(found(1), {}, LAZY_INIT)).toBeTruthy()
    vi.mocked(api.memoryGraphSearch).mockReturnValue(new Promise(() => {}) as never)
    const asks = vi.mocked(api.memoryGraphSearch).mock.calls.length
    await PATHS[path as keyof typeof PATHS]()
    // The server answers the fresh picture's own check: it stays, and the search is
    // asked against it. A server that again cannot answer would drop it too, ending in
    // the load error, and the search would be asked only if a render fell in between.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    if (path === 'a rebuild') {
      vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
        Promise.resolve({ ...overview(), layout: 'L2', revision: 'R2', gone_at: 'G2', ...(o?.goneSince ? { gone: [] } : {}) })) as never)
    }
    await waitFor(() => expect(screen.queryByText(found(1))).toBeNull(), LAZY_INIT)
    await waitFor(() => expect(vi.mocked(api.memoryGraphSearch).mock.calls.length).toBeGreaterThan(asks), LAZY_INIT)
  })
})

describe('one lookup of live memories: a mark whose memory left the picture is draw-only', () => {
  const xOf: Record<string, number> = { aa: -50, bb: 50, cc: 0 }
  const shown = (state: 'hidden' | 'visible') => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    document.dispatchEvent(new Event('visibilitychange'))
  }
  afterEach(() => { Reflect.deleteProperty(document, 'visibilityState') })
  /** The overview names token G1; a gone check names what `gone` holds. */
  let gone: string[] = []
  /** The keyboard put its focus on bb's mark. */
  let focusedBb = false
  beforeEach(() => {
    gone = []
    focusedBb = false
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', ...(o?.goneSince ? { gone } : {}) })) as never)
  })
  const indexOf = (g: FakeGraph, id: string) => [...g.positions].findIndex((v, i) => i % 2 === 0 && v === xOf[id]) / 2
  /** Forget bb elsewhere and let the page's next gone check take it out. */
  async function forgetBbElsewhere() {
    gone = ['bb']
    await act(async () => { shown('hidden'); shown('visible') })
    await act(async () => {})
  }
  /** Text a person can see: names hidden with `opacity(0)` (on their way out) are not. */
  const visibleText = () => [...document.body.querySelectorAll('*')].filter(e => e.children.length === 0 && !e.closest('[style*="opacity(0)"]')).map(e => e.textContent).join(' ')
  /** The detail asked the server for bb's record. */
  const openedBb = () => vi.mocked(api.memoryRecords).mock.calls.some(c => JSON.stringify(c).includes('"bb"'))
  const focusRow = () => document.querySelector('p[aria-live="polite"]')?.textContent ?? ''
  type Reader = (g: FakeGraph, bb: number) => void
  const READERS: Record<string, { act: Reader; acted: () => boolean }> = {
    'the hover title': {
      act: (g, bb) => act(() => g.config.onPointMouseOver!(bb)),
      acted: () => !!screen.queryByTestId('memory-graph-hover')?.textContent?.includes('bb text'),
    },
    'a tap': {
      act: (g, bb) => act(() => g.config.onPointClick!(bb)),
      acted: () => openedBb(),
    },
    'the keyboard focus row and Enter': {
      act: (g, bb) => {
        const canvas = screen.getByTestId('memory-graph-canvas')
        for (const key of ['ArrowRight', 'ArrowLeft', 'ArrowUp', 'ArrowDown', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'ArrowLeft']) {
          fireEvent.keyDown(canvas, { key })
          if (g.config.focusedPointIndex === bb) focusedBb = true
        }
        fireEvent.keyDown(canvas, { key: 'Enter' })
      },
      acted: () => focusedBb || focusRow().includes('bb text') || openedBb(),
    },
    'the names on the canvas': {
      act: () => {},
      acted: () => visibleText().includes('bb text'),
    },
  }

  it.each(Object.keys(READERS))('during a motion, before the redraw: %s does not act on the gone memory', async name => {
    renderTab()
    const g = await drawn()
    const bb = indexOf(g, 'bb')
    // A motion holds the drawn marks until it ends (cosmos.gl says when one starts).
    act(() => (g.config.onTransitionStart as () => void)())
    await forgetBbElsewhere()
    // Still drawn: the redraw waits for the motion.
    expect(g.positions.length).toBe(6)
    vi.mocked(api.memoryRecords).mockClear()
    READERS[name].act(g, bb)
    await act(async () => {})
    expect(READERS[name].acted()).toBe(false)
    act(() => (g.config.onTransitionEnd as () => void)())
  })

  it.each(Object.keys(READERS))('at rest: %s does not act on the gone memory, whatever mark is pressed', async name => {
    motion.reduced = true
    renderTab()
    const g = await drawn()
    await forgetBbElsewhere()
    await waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)
    vi.mocked(api.memoryRecords).mockClear()
    for (let i = 0; i < 3; i++) READERS[name].act(g, i)
    await act(async () => {})
    expect(visibleText().includes('bb text')).toBe(false)
    expect(openedBb()).toBe(false)
  })

  it('every reader goes through the one lookup: with it saying no memory is live, none acts', async () => {
    // Drawing does not ask it: every dot is still drawn.
    liveSwitch.off = true
    renderTab()
    const g = await drawn()
    // No memory is named on the canvas.
    expect(screen.getByTestId('memory-graph-labels').textContent).not.toMatch(/(aa|bb|cc) text/)
    vi.mocked(api.memoryRecords).mockClear()
    for (const r of Object.values(READERS)) for (let i = 0; i < 3; i++) r.act(g, i)
    await act(async () => {})
    expect(screen.queryByTestId('memory-graph-hover')).toBeNull()
    expect(api.memoryRecords).not.toHaveBeenCalled()
    expect(screen.queryByTestId('memory-graph-detail')).toBeNull()
    // The keyboard finds no mark to focus.
    expect(g.config.focusedPointIndex ?? -1).toBe(-1)
    expect(focusRow()).toBe('')
    // A focus taken while memories were live: its row and Enter ask the lookup too.
    liveSwitch.off = false
    const canvas = screen.getByTestId('memory-graph-canvas')
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect(focusRow()).not.toBe(''), LAZY_INIT)
    liveSwitch.off = true
    fireEvent.keyDown(canvas, { key: 'Enter' })
    await act(async () => {})
    expect(api.memoryRecords).not.toHaveBeenCalled()
  })
})
