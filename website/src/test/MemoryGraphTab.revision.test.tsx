import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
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
import { useGraphPicture } from '../pages/overview/memoryGraph/useGraphPicture'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
import { i18nT } from '../i18n/t'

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

describe('the memory graph reads its store only for a refresh', () => {
  it('reads nothing when the overview moves to a new revision or the page invalidates its queries', async () => {
    const client = graphClient({ staleTime: Infinity })
    onTestFinished(() => client.clear())
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R1' } as never)
    const tab = render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
    onTestFinished(() => tab.unmount())
    await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), revision: 'R2' } as never)
    // Awaited whole: every query the invalidation refetches has answered.
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('starts one read on Refresh, asks the server to reconcile, keeps the picture until it is in, and starts no second one while it runs', async () => {
    renderTab()
    const g = await drawn()
    let answer: (v: unknown) => void = () => {}
    const moved = NODES.map(n => ({ ...n, x: n.x + 5 }))
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    const refresh = screen.getByTestId('memory-graph-refresh')
    fireEvent.click(refresh)
    fireEvent.click(refresh)
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2))
    expect(reconciles()).toEqual([false, true])
    // The bar shows beside the age line, and the old picture stays drawn.
    expect(screen.getByRole('progressbar')).toBeTruthy()
    expect([...g.positions]).toEqual(NODES.flatMap(n => [n.x, n.y]))
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: moved, cursor: null }) })
    await waitFor(() => expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
  })

  it('draws what a later read brings after an empty picture took the canvas away, not the old dots', async () => {
    renderTab()
    const g = await drawn()
    // Every memory was forgotten elsewhere: the Refresh brings an empty picture and the canvas goes.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(0), clusters: [], totals: {} } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [], cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await screen.findByText(i18nT('pages.overview.memoryGraphTab.no_memory_data_to_visualize_add_preferences_proj'), {}, LAZY_INIT)
    expect(g.positions.length).toBeGreaterThan(0)
    // New memories, and a Refresh: the new canvas draws them alone.
    const fresh = [node('dd', 'fact', 10, 10), node('ee', 'lesson', -10, -10)]
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(2), totals: { fact: 1, lesson: 1 } } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: fresh, cursor: null } as never)
    fireEvent.click(await screen.findByTestId('memory-graph-refresh'))
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
    await waitFor(() => expect([...graph().positions].sort()).toEqual(fresh.flatMap(n => [n.x, n.y]).sort()), LAZY_INIT)
  })

  it('groups the age and Refresh as one control row; a read shows in the age slot with a thin bar inside the row', async () => {
    renderTab()
    await drawn()
    const refresh = screen.getByTestId('memory-graph-refresh')
    const row = refresh.closest('[role="group"]')!
    expect(row).toBe(screen.getByTestId('memory-graph-age'))
    const slot = within(row as HTMLElement).getByTestId('memory-graph-age-text')
    expect(slot.textContent).toMatch(/^Updated /)
    // A held read: its words take the age's own slot, and the bar it names runs inside that slot.
    let land!: () => void
    const held = new Promise<void>(resolve => { land = resolve })
    vi.mocked(api.memoryGraphNodes).mockImplementationOnce((async () => { await held; return { status: 'ready', layout: 'L1', nodes: NODES, cursor: null } }) as never)
    fireEvent.click(refresh)
    const bar = await within(row as HTMLElement).findByRole('progressbar', {}, LAZY_INIT)
    expect(document.getElementById(bar.getAttribute('aria-labelledby')!)).toBe(slot)
    expect(slot.textContent).not.toMatch(/^Updated /)
    // Nothing stacks under the row: the bar is 2 px, laid on the slot's bottom edge.
    const now = within(row as HTMLElement).getByRole('progressbar')
    expect(slot.parentElement!.contains(now)).toBe(true)
    expect(now.closest('.absolute')!.className.split(' ')).toEqual(expect.arrayContaining(['bottom-0', '[&_[role=progressbar]]:h-0.5']))
    expect(within(row as HTMLElement).queryByTestId('memory-graph-build')).toBeNull()
    // The row holds the slot, the stage's live region and Refresh: no line under it.
    expect(row.children).toHaveLength(3)
    await act(async () => { land() })
    await waitFor(() => expect(slot.textContent).toMatch(/^Updated /), LAZY_INIT)
    expect(within(row as HTMLElement).queryByRole('progressbar')).toBeNull()
  })


  it('keeps the drawn picture and says so when a background read fails, and Retry reads it again', async () => {
    renderTab()
    const g = await drawn()
    vi.mocked(api.memoryGraphNodes).mockRejectedValueOnce(new Error('offline'))
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    const notice = await screen.findByTestId('memory-graph-load-error')
    expect([...g.positions]).toEqual(NODES.flatMap(n => [n.x, n.y]))
    // Retry's read is held: the notice stays through it, beside the bar under Refresh.
    let land!: () => void
    const held = new Promise<void>(resolve => { land = resolve })
    vi.mocked(api.memoryGraphNodes).mockImplementationOnce((async () => { await held; return { status: 'ready', layout: 'L1', nodes: NODES, cursor: null } }) as never)
    const overviews = vi.mocked(api.memoryGraphOverview).mock.calls.length
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3))
    // Retry asks the server to catch the layout up, as Refresh does: a failed catch-up
    // is tried again now, not after its back-off.
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.slice(overviews)[0]).toEqual(['member-a', { reconcile: true }])
    expect(screen.getByTestId('memory-graph-load-error')).toBe(notice)
    expect(within(screen.getByTestId('memory-graph-age')).getByRole('progressbar')).toBeTruthy()
    await act(async () => { land() })
    await waitFor(() => expect(screen.queryByTestId('memory-graph-load-error')).toBeNull())
  })

  it('reads a tapped dot that no view has read yet at its place first; one gone since leaves the picture and opens nothing', async () => {
    // A store of more than a page: the picture comes from dots pages, with no titles.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const dots = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight }))
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: dots, cursor: null } as never)
    // The view's title read never answers; the tap's read at bb's place finds nothing there.
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => (box[0] <= 50 && box[2] >= 50 && box[2] - box[0] < 1
      ? Promise.resolve({ status: 'ready', layout: 'L1', nodes: [], cursor: null })
      : new Promise(() => {}))) as never)
    renderTab()
    const g = await drawn()
    const at = [...g.positions].findIndex((v, i) => i % 2 === 0 && v === 50) / 2
    act(() => g.config.onPointClick!(at))
    await waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)
    expect([...g.positions]).toEqual([NODES[0], NODES[2]].flatMap(n => [n.x, n.y]))
    expect(screen.queryByTestId('memory-record-detail')).toBeNull()
    expect(api.memoryRecords).not.toHaveBeenCalled()
  })

  /** A store of more than a page drawn at L1, then a Refresh that swaps in a newer
   *  placement of the same build (L1.1) moving bb from x=50 to x=55. The view's title
   *  reads never answer, so the drawn marks hold their old places after the swap. */
  const moveBb = async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const dots = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight }))
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: dots, cursor: null } as never)
    const tight = (box: number[], x: number) => box[0] <= x && box[2] >= x && box[2] - box[0] < 1
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => tight(box, 55)
      ? Promise.resolve({ status: 'ready', layout: 'L1.1', nodes: [{ ...NODES[1], x: 55 }], cursor: null })
      : tight(box, 50) ? Promise.resolve({ status: 'ready', layout: 'L1.1', nodes: [], cursor: null }) : new Promise(() => {})) as never)
    renderTab()
    const g = await drawn()
    const at = [...g.positions].findIndex((v, i) => i % 2 === 0 && v === 50) / 2
    const pages = vi.mocked(api.memoryGraphDots).mock.calls.length
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(5000), layout: 'L1.1' } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1.1', nodes: dots.map(d => d.id === 'bb' ? { ...d, x: 55 } : d), cursor: null } as never)
    const refresh = screen.getByTestId('memory-graph-refresh')
    fireEvent.click(refresh)
    // The swap is in when the Refresh's read of the dots has ended.
    await waitFor(() => expect(vi.mocked(api.memoryGraphDots).mock.calls.length).toBeGreaterThan(pages), LAZY_INIT)
    await waitFor(() => expect(refresh.getAttribute('aria-disabled')).toBeNull(), LAZY_INIT)
    // The drawn marks still hold bb where it was.
    expect(g.positions[at * 2]).toBe(50)
    const reads = () => vi.mocked(api.memoryGraphNodes).mock.calls.map(c => c[1] as number[]).filter(b => b[2] - b[0] < 1)
    return { g, at, reads }
  }

  it('a tap on a dot that a swap moved reads it at its place in the current picture: it stays and opens', async () => {
    const { g, at, reads } = await moveBb()
    act(() => g.config.onPointClick!(at))
    await screen.findByTestId('memory-record-detail', {}, LAZY_INIT)
    expect(reads().every(b => b[0] <= 55 && b[2] >= 55)).toBe(true)
    expect(g.positions.length).toBe(NODES.length * 2)
  })

  it('a hover on a dot that a swap moved reads its title at its place in the current picture', async () => {
    const { g, at, reads } = await moveBb()
    act(() => g.config.onPointMouseOver!(at, [0, 0] as never, undefined as never))
    await waitFor(() => expect(reads().length).toBe(1), LAZY_INIT)
    expect(reads()[0][0]).toBeLessThanOrEqual(55)
    expect(reads()[0][2]).toBeGreaterThanOrEqual(55)
  })

  it('keeps the drawn picture while a Refresh waits on a layout build, then swaps the build in', async () => {
    renderTab()
    const g = await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building', progress: 0.4 } as never)
    const rebuilt = NODES.map(n => ({ ...n, y: n.y - 7 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: rebuilt, cursor: null } as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2))
    // The canvas is not dropped for the build: the old picture stays usable.
    expect(g.destroyed).toBeFalsy()
    expect(screen.getByTestId('memory-graph-canvas')).toBeTruthy()
    await waitFor(() => expect([...g.positions]).toEqual(rebuilt.flatMap(n => [n.x, n.y])), { timeout: 4000 })
    expect(cosmos.instances).toHaveLength(1)
  })

  it('gives the age and Refresh their own line on a phone, so a read in the slot never wraps the row', async () => {
    const was = window.matchMedia
    window.matchMedia = ((q: string) => ({ matches: q === '(max-width: 767px)', media: q, addEventListener() {}, removeEventListener() {} })) as never
    try {
      renderTab()
      await drawn()
      const title = screen.getByTestId('memory-graph-age').closest('h3')!
      expect((title.firstElementChild as HTMLElement).className.split(' ')).toContain('basis-full')
    } finally { window.matchMedia = was }
  })

  it('names one stage at a time in the age slot, with its count, while a Refresh meets a build, then the memories read', async () => {
    renderTab()
    await drawn()
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building', progress: 0.4, phase: 'link', rows: 3, done: 1, total: 3 } as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const live = screen.getByTestId('memory-graph-age-live')
    const heard: string[] = []
    const ear = new MutationObserver(() => { if (live.textContent) heard.push(live.textContent) })
    ear.observe(live, { childList: true, characterData: true, subtree: true })
    try {
      fireEvent.click(screen.getByTestId('memory-graph-refresh'))
      const slot = screen.getByTestId('memory-graph-age-text')
      const link = i18nT('pages.overview.memoryGraphTab.build_phase_link')
      const read = i18nT('pages.overview.memoryGraphTab.build_phase_read')
      await waitFor(() => expect(slot.textContent).toBe(`${link} ${i18nT('pages.overview.memoryGraphTab.build_count', { done: '1', total: '3' })}`), LAZY_INIT)
      expect(screen.getByTestId('memory-graph-age-count').textContent).toBe(i18nT('pages.overview.memoryGraphTab.build_count', { done: '1', total: '3' }))
      // A screen too narrow for the row: the group shrinks to it, the stage's name
      // is cut, and the count and Refresh stay whole.
      const classes = (testId: string) => screen.getByTestId(testId).className.split(' ')
      expect(classes('memory-graph-age')).toEqual(expect.arrayContaining(['min-w-0', 'max-w-full']))
      expect(classes('memory-graph-age-text')).toContain('min-w-0')
      expect(screen.getByTestId('memory-graph-age-text').parentElement!.className.split(' ')).toContain('min-w-0')
      expect(classes('memory-graph-age-stage')).toEqual(expect.arrayContaining(['min-w-0', 'truncate']))
      expect(classes('memory-graph-age-count')).toContain('shrink-0')
      expect(classes('memory-graph-refresh')).toContain('shrink-0')
      // The build is in and the tiles are read: the slot names that one stage, the bar stays.
      await waitFor(() => expect(slot.textContent!.startsWith(read)).toBe(true), { timeout: 4000 })
      expect(within(screen.getByTestId('memory-graph-age')).getByRole('progressbar')).toBeTruthy()
      // A screen reader hears each stage's name once, never a count.
      expect(heard).toEqual([link, read])
    } finally { ear.disconnect() }
  })

  it('shows an empty track under Refresh before the read has a number, not a sweep', async () => {
    renderTab()
    await drawn()
    vi.mocked(api.memoryGraphOverview).mockReturnValue(new Promise(() => {}) as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    const bar = within(screen.getByTestId('memory-graph-age')).getByRole('progressbar')
    expect(bar.hasAttribute('aria-valuenow')).toBe(false)
    expect(bar.hasAttribute('data-sweeping')).toBe(false)
  })
})

describe('the stored picture fix pass', () => {
  /** A store of more than a page: the picture comes from dots pages, with no titles;
   *  a read at one dot's place (a tap, a hover) answers `atDot`, any view read never. */
  function farView(atDot: (box: number[]) => Promise<unknown> | undefined) {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const dots = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight }))
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: dots, cursor: null } as never)
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => (box[2] - box[0] < 1 ? atDot(box) : undefined) ?? new Promise(() => {})) as never)
  }
  const indexOf = (g: { positions: Float32Array }, x: number) => [...g.positions].findIndex((v, i) => i % 2 === 0 && v === x) / 2
  const opened = () => vi.mocked(api.memoryRecords).mock.calls.map(c => (c[1] as { filters: { ref: string[] } }).filters.ref[0])

  describe('a tapped dot that a newer placement of the same build moved', () => {
    const moved = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x: id === NODES[1].id ? 55 : x, y, cluster, weight }))
    /** The second picture read: the same build at its next placement, `bb` moved to x 55. */
    const nextPlacement = () => {
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(5000), layout: 'L1.1' } as never)
      vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1.1', nodes: moved, cursor: null } as never)
    }
    const at = (box: number[], x: number) => box[0] <= x && box[2] >= x

    it('reads the picture again and opens it with the same tap at its new place', async () => {
      farView(box => (at(box, 50) ? Promise.resolve({ status: 'ready', layout: 'L1.1', nodes: [], cursor: null })
        : at(box, 55) ? Promise.resolve({ status: 'ready', layout: 'L1.1', nodes: [{ ...NODES[1], x: 55 }], cursor: null }) : undefined))
      renderTab()
      const g = await drawn()
      nextPlacement()
      act(() => g.config.onPointClick!(indexOf(g, 50)))
      await waitFor(() => expect(opened()).toEqual([NODES[1].ref]), LAZY_INIT)
      // One picture read for the tap, and the retry was at the new place.
      expect(vi.mocked(api.memoryGraphNodes).mock.calls.some(([, b]) => at(b as number[], 55))).toBe(true)
    })

    it('tries a tap once only: a retry that misses again reads nothing more and opens nothing', async () => {
      // The retry is answered at a placement newer still: missed again, and no second read.
      farView(box => (at(box, 50) ? Promise.resolve({ status: 'ready', layout: 'L1.1', nodes: [], cursor: null })
        : at(box, 55) ? Promise.resolve({ status: 'ready', layout: 'L1.2', nodes: [], cursor: null }) : undefined))
      renderTab()
      const g = await drawn()
      nextPlacement()
      const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
      act(() => g.config.onPointClick!(indexOf(g, 50)))
      await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.some(([, b]) => at(b as number[], 55))).toBe(true), LAZY_INIT)
      await act(async () => {})
      await act(async () => {})
      expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(reads + 1)
      expect(api.memoryRecords).not.toHaveBeenCalled()
      expect(g.positions.length).toBe(6)
    })
  })

  it.each([
    ['a tap on a dot with no record yet', (g: Awaited<ReturnType<typeof drawn>>) => g.config.onPointClick!(indexOf(g, 50))],
    ['a hover on a dot with no title yet', (g: Awaited<ReturnType<typeof drawn>>) => g.config.onPointMouseOver!(indexOf(g, 50))],
    ['the titles read for a zoomed view', (_g: Awaited<ReturnType<typeof drawn>>) => {}],
  ] as const)('%s answered by a newer build shows Refresh as the primary action', async (_site, act_) => {
    farView(() => Promise.resolve({ status: 'ready', layout: 'L2', nodes: [], cursor: null }))
    // Every read of the nodes route, the view's titles included, names the newer build.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: [], cursor: null } as never)
    renderTab()
    const g = await drawn()
    act(() => act_(g))
    await waitFor(() => expect(screen.getByTestId('memory-graph-refresh').className).toContain('bg-accent'), LAZY_INIT)
  })

  it('uses a zoomed view\'s titles read from two placements of the drawn build, and Refresh is not due', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(5000), layout: 'B1.0' } as never)
    const dots = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight }))
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: dots, cursor: null } as never)
    // The view's titles come in two pages: a memory was placed elsewhere between them.
    vi.mocked(api.memoryGraphNodes).mockImplementation((async (_s: string, _b: number[], o: { cursor?: string | null }) => o.cursor
      ? { status: 'ready', layout: 'B1.1', nodes: NODES.slice(1), cursor: null }
      : { status: 'ready', layout: 'B1.0', nodes: NODES.slice(0, 1), cursor: 'next' }) as never)
    renderTab()
    const g = await drawn()
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThanOrEqual(2), LAZY_INIT)
    await act(async () => {})
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    // The second page's title is read: a hover names it with no read of its own.
    act(() => g.config.onPointMouseOver!(indexOf(g, 50)))
    expect(screen.getByTestId('memory-graph-hover').textContent).toContain('bb text')
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
    expect(screen.getByTestId('memory-graph-refresh').className).not.toContain('bg-accent')
  })

  it('S5: of two taps, only the latest opens, whichever answers first', async () => {
    let first: (v: unknown) => void = () => {}
    farView(box => box[0] < 0
      ? new Promise(r => { first = r })
      : Promise.resolve({ status: 'ready', layout: 'L1', nodes: [NODES[1]], cursor: null }))
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf(g, -50)))
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    await waitFor(() => expect(opened()).toContain(NODES[1].ref))
    await act(async () => { first({ status: 'ready', layout: 'L1', nodes: [NODES[0]], cursor: null }) })
    await act(async () => { await Promise.resolve() })
    expect(new Set(opened())).toEqual(new Set([NODES[1].ref]))
  })

  it('S5: a tap answered while the layout builds, or at another layout, leaves the dot', async () => {
    let n = 0
    farView(() => Promise.resolve(n++ === 0 ? { status: 'building', nodes: [], cursor: null } : { status: 'ready', layout: 'L2', nodes: [], cursor: null }))
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    await waitFor(() => expect(n).toBe(1))
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    await waitFor(() => expect(n).toBe(2))
    await act(async () => { await Promise.resolve() })
    expect(g.positions.length).toBe(6)
    expect(api.memoryRecords).not.toHaveBeenCalled()
  })

  it.each([
    ['a tap', (g: { config: { onPointClick?: (i: number) => void; onPointMouseOver?: (i: number) => void } }, i: number) => g.config.onPointClick!(i)],
    ['a hover', (g: { config: { onPointClick?: (i: number) => void; onPointMouseOver?: (i: number) => void } }, i: number) => g.config.onPointMouseOver!(i)],
  ] as const)('%s answered at a rebuilt layout makes Refresh due and takes nothing from the answer', async (_what, act1) => {
    // The layout was rebuilt under the drawn picture: the answer's ids are another build's.
    farView(() => Promise.resolve({ status: 'ready', layout: 'L9.1', nodes: [{ ...NODES[1], id: 'other-build-id', label: 'other build' }], cursor: null }))
    renderTab()
    const g = await drawn()
    const reads = vi.mocked(api.memoryGraphDots).mock.calls.length
    act(() => act1(g, indexOf(g, 50)))
    // Only Refresh brings that build's picture: it is offered, and nothing is read by itself.
    await waitFor(() => expect(screen.getByTestId('memory-graph-refresh').dataset.due).toBe('true'), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphDots).mock.calls.length).toBe(reads)
    expect(api.memoryRecords).not.toHaveBeenCalled()
    expect(document.body.textContent).not.toContain('other build')
  })

  it('S5: a memory opened again shows no text until the read made for this open confirms it', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    await screen.findByTestId('memory-record-detail')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.modal.close') }))
    await waitFor(() => expect(screen.queryByTestId('memory-record-detail')).toBeNull())
    vi.mocked(api.memoryRecords).mockReturnValue(new Promise(() => {}) as never)
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    await waitFor(() => expect(api.memoryRecords).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('memory-record-detail')).toBeNull()
  })

  it('S9: a hover on a dot no view read a title for reads that dot and names it', async () => {
    farView(() => Promise.resolve({ status: 'ready', layout: 'L1', nodes: [NODES[1]], cursor: null }))
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(indexOf(g, 50)))
    const hover = await screen.findByTestId('memory-graph-hover')
    expect(hover.textContent).toContain('bb text')
  })

  it('an open detail names the topic its memory is in now, after a re-read of the same build placed it in another (#48640)', async () => {
    const two = (layout: string) => ({ ...overview(), layout, clusters: [{ id: 0, x: 0, y: 0, r: 60, count: 2, label: 'first' }, { id: 1, x: 500, y: 0, r: 20, count: 1, label: 'second' }] })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(two('L1') as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(indexOf(g, 50)))
    const panel = await screen.findByTestId('memory-record-detail', {}, LAZY_INIT)
    expect(within(panel).getByText(/^first · /)).toBeTruthy()
    // Its embedding arrived: the next placement of the same build puts it in the other topic.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(two('L1.1') as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1.1', nodes: NODES.map(n => (n.x === 50 ? { ...n, cluster: 1 } : n)), cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(within(screen.getByTestId('memory-record-detail')).getByText(/^second · /)).toBeTruthy(), LAZY_INIT)
  })

  it('S8: a swap reads the active search again for its lights and leaves the camera where it is', async () => {
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'aa', x: -50, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    // Reduced motion: a camera move is one step, so the flight is one transform.
    motion.reduced = true
    renderTab()
    const g = await drawn()
    const fitted = { ...g.view }
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'aa' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(1), LAZY_INIT)
    // The new query flies to what lit up.
    await waitFor(() => expect(g.view).not.toEqual(fitted), LAZY_INIT)
    const camera = { ...g.view }
    const settled = g.ks.length
    const moved = NODES.map(n => ({ ...n, x: n.x + 5 }))
    // The same build, one placement on: every reply names the new layout.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1.1', nodes: moved, cursor: null } as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L1.1' } as never)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1.1', matches: [{ id: 'aa', x: -45, y: 0, cluster: 0, score: 1 }], total: 1 } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(2), LAZY_INIT)
    await waitFor(() => expect([...g.positions]).toEqual(moved.flatMap(n => [n.x, n.y])), LAZY_INIT)
    // Every camera handed to the canvas since is the one the flight left.
    expect(new Set(g.ks.slice(settled))).toEqual(new Set([camera.k]))
    expect(g.view).toEqual(camera)
  })

  it('S14: the age, Refresh and the controls show with the first frame of dots, not over an empty canvas, and hold their place until then', async () => {
    // The canvas takes the dots but paints no frame yet.
    cosmos.frameless = true
    onTestFinished(() => { cosmos.frameless = false })
    renderTab()
    const g = await drawn()
    expect(screen.getByTestId('memory-graph-controls').className).toContain('invisible')
    // The age and Refresh keep their place, unseen, so the title row does not move when they show.
    expect(screen.getByTestId('memory-graph-age').parentElement!.className).toContain('invisible')
    expect(screen.queryByRole('button', { name: i18nT('components.canvas.zoom_in') })).toBeNull()
    // Its first frame with the dots.
    cosmos.frameless = false
    act(() => g.drew())
    expect(screen.getByTestId('memory-graph-age').parentElement!.className).not.toContain('invisible')
    expect(screen.getByTestId('memory-graph-controls').className).not.toContain('invisible')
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

  it("paints a store's own picture at once on a return, and never another store's", async () => {
    const client = graphClient({ staleTime: Infinity })
    onTestFinished(() => client.clear())
    const tab = (store: string) => <QueryClientProvider client={client}><MemoryGraphTab store={store} /></QueryClientProvider>
    const a = render(tab('member-a'))
    await drawn()
    a.unmount()
    // Store b's read never answers: nothing of a's is drawn for it, not for one frame.
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    const b = render(tab('member-b'))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenLastCalledWith('member-b', expect.anything(), expect.anything()))
    expect(screen.queryByTestId('memory-graph-canvas')).toBeNull()
    expect(cosmos.instances).toHaveLength(1)
    b.unmount()
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    const again = render(tab('member-a'))
    onTestFinished(() => again.unmount())
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), LAZY_INIT)
    await waitFor(() => expect(cosmos.instances[1].positions.length).toBe(6), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBe(reads)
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
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
  }
  /** The status that offers the hand-off to the Memories tab, once a box is selected. */
  const handOff = () => waitFor(() => {
    const found = screen.getAllByRole('status').map(s => within(s).queryByRole('button', { name: /Show in Memories/ })).find(Boolean)
    expect(found).toBeTruthy()
    return found!
  })

  it('selects a box counted after a write elsewhere at the newer placement, with no second drag and no other read', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    const jump = renderTab()
    await drawn()
    dragBox()
    fireEvent.click(await handOff())
    expect(jump).toHaveBeenLastCalledWith([], undefined, expect.objectContaining({ layout: 'B1.0', count: 2 }))
    // A bot writes a memory: the server places it; the drawn picture is still the last one.
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B1.1', count: 3 } as never)
    const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
    dragBox()
    // One count of the box, taken at the layout the server counted under: the same build.
    fireEvent.click(await handOff())
    expect(jump).toHaveBeenLastCalledWith([], undefined, expect.objectContaining({ layout: 'B1.1', count: 3 }))
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(reads)
  })

  it('keeps a box still being counted through a swap of the same build, and takes its count', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    dragBox()
    expect(await screen.findByTestId('memory-graph-counting')).toBeTruthy()
    // The catch-up ends while the box is counted: a new picture of the same build is swapped in.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1', revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', nodes: NODES, cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
    await act(async () => { answer({ status: 'ready', layout: 'B1.1', count: 2 }) })
    expect(await handOff()).toBeTruthy()
  })

  it('clears a box counted on another build, reads nothing, and offers Refresh', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    renderTab()
    await drawn()
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B2.0', count: 3 } as never)
    const reads = vi.mocked(api.memoryGraphOverview).mock.calls.length
    dragBox()
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1), LAZY_INIT)
    await waitFor(() => expect(screen.queryByTestId('memory-graph-box')).toBeNull(), LAZY_INIT)
    // The build moved: nothing is selected, nothing is read, and Refresh is due.
    await waitFor(() => expect(screen.getByTestId('memory-graph-refresh').dataset.due).toBe('true'), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.length).toBe(reads)
    expect(screen.queryAllByRole('status').map(s => within(s).queryByRole('button')).find(Boolean)).toBeFalsy()
  })

  it('takes no box released after a new picture rendered and before the page swaps it in', async () => {
    // Fires once, in the commit that renders the next picture: layout effects run
    // before the tab's passive swap effect, so neither motion flag is set yet.
    const gate = { armed: false, fire: () => {} }
    function ReleaseOnNewPicture() {
      const pic = useGraphPicture('member-a')
      const seen = useRef<unknown>(null)
      useLayoutEffect(() => {
        const was = seen.current
        seen.current = pic.picture
        if (gate.armed && was && pic.picture !== was) { gate.armed = false; gate.fire() }
      })
      return null
    }
    const client = graphClient()
    render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /><ReleaseOnNewPicture /></QueryClientProvider>)
    await drawn()
    // The same layout read again with its marks moved: the next picture is another one.
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES.map(n => ({ ...n, x: n.x + 10 })), cursor: null } as never)
    const up = new MouseEvent('pointerup', { bubbles: true, cancelable: true, clientX: 450, clientY: 300 })
    Object.assign(up, { pointerId: 1, pointerType: 'mouse' })
    let released = false
    gate.fire = () => { released = true; window.dispatchEvent(up) }
    pointer('pointerdown', screen.getByTestId('memory-graph-canvas'), { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    gate.armed = true
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(released).toBe(true), LAZY_INIT)
    await act(async () => {})
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
  })

  it('a kept box counted again on another build after a swap shows Refresh as the primary action', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.0', revision: 'R1' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.0', nodes: NODES, cursor: null } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B1.0', count: 2 } as never)
    renderTab()
    await drawn()
    dragBox()
    await handOff()
    const refresh = screen.getByTestId('memory-graph-refresh')
    expect(refresh.className).not.toContain('bg-accent')
    // A Refresh brings the next placement of the build; the kept box's count names a newer build.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'B1.1', revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'B1.1', nodes: NODES, cursor: null } as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'B2.0', count: 5 } as never)
    fireEvent.click(refresh)
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    await waitFor(() => expect(screen.getByTestId('memory-graph-refresh').className).toContain('bg-accent'), LAZY_INIT)
    expect(screen.queryAllByRole('status').map(s => within(s).queryByRole('button')).find(Boolean)).toBeFalsy()
  })
})

describe('a forget drops every graph answer started before it and asks again (one counter per store)', () => {
  /** A store of more than a page (dots with no titles). `view` answers the view's
   *  title read; a read at one dot's place answers that dot's row, at `layout`
   *  (the build the overview names, as the server answers). */
  function store(view: () => Promise<unknown>, layout = 'L1') {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview(5000) as never)
    const dots = NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight }))
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: dots, cursor: null } as never)
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) => {
      if (box[2] - box[0] >= 1) return view()
      const row = NODES.find(n => n.x >= box[0] && n.x <= box[2] && n.y >= box[1] && n.y <= box[3])
      return Promise.resolve({ status: 'ready', layout, nodes: row ? [row] : [], cursor: null })
    }) as never)
  }
  const at = (g: { positions: Float32Array }, x: number) => [...g.positions].findIndex((v, i) => i % 2 === 0 && v === x) / 2
  const readsAt = (x: number) => vi.mocked(api.memoryGraphNodes).mock.calls.filter(c => { const b = c[1] as number[]; return b[2] - b[0] < 1 && b[0] <= x && b[2] >= x }).length
  const viewReads = () => vi.mocked(api.memoryGraphNodes).mock.calls.filter(c => { const b = c[1] as number[]; return b[2] - b[0] >= 1 }).length
  /** Open cc (at 0, 40) with its record read held; `forgetCc` answers it with no row:
   *  the detail finds cc gone, and the graph forgets it on this page. */
  async function openCc(g: { positions: Float32Array; config: { onPointClick?: (i: number) => void } }) {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryRecords).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    act(() => g.config.onPointClick!(at(g, 0)))
    await waitFor(() => expect(api.memoryRecords).toHaveBeenCalled())
    const before = g.positions.length
    return async () => {
      await act(async () => { answer({ entries: [], total: 0, has_more: false }) })
      // The forget has landed: cc is off the canvas.
      await waitFor(() => expect(g.positions.length).toBe(before - 2), LAZY_INIT)
      // And what the page works out from it (useForgetDerived) runs one render later.
      await act(async () => {})
    }
  }

  it('closes an opened detail when a rebuild named every memory anew, so no edit or forget reaches the old id', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview() as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    expect(await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)).toBeTruthy()
    // Refresh adopts a rebuilt layout: every memory has a new graph id, the same record.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES.map(n => ({ ...n, id: `${n.id}-2` })), cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
  })

  it('drops a hover and a keyboard focus when a rebuild named every memory anew', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview() as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(at(g, 50)))
    expect(await screen.findByTestId('memory-graph-hover', {}, LAZY_INIT)).toBeTruthy()
    const canvas = screen.getByTestId('memory-graph-canvas')
    canvas.focus()
    fireEvent.keyDown(canvas, { key: 'ArrowRight' })
    await waitFor(() => expect(g.config.focusedPointIndex).toBeGreaterThanOrEqual(0), LAZY_INIT)
    // Refresh adopts a rebuilt layout: the same records under new graph ids.
    const reads = vi.mocked(api.memoryGraphNodes).mock.calls.length
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(), layout: 'L2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L2', nodes: NODES.map(n => ({ ...n, id: `${n.id}-2` })), cursor: null } as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(vi.mocked(api.memoryGraphNodes).mock.calls.length).toBeGreaterThan(reads), LAZY_INIT)
    await waitFor(() => expect(within(screen.getByTestId('memory-graph-age')).queryByRole('progressbar')).toBeNull(), LAZY_INIT)
    // Neither still names a mark of the old build.
    await waitFor(() => expect(screen.queryByTestId('memory-graph-hover')).toBeNull(), LAZY_INIT)
    await waitFor(() => expect(g.config.focusedPointIndex ?? -1).toBe(-1), LAZY_INIT)
    // No mark of the new picture is taken as hovered: a drag over the canvas draws a box.
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L2', count: 1 } as never)
    const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
      const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
      Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
      act(() => { target.dispatchEvent(event) })
    }
    pointer('pointerdown', canvas, { button: 0, clientX: 330, clientY: 160 })
    pointer('pointermove', window, { clientX: 470, clientY: 260 })
    pointer('pointerup', window, { clientX: 470, clientY: 260 })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalled(), LAZY_INIT)
  })

  it("path 4, a view's titles: read before the forget, they are not taken and the view is read again", async () => {
    const held: ((v: unknown) => void)[] = []
    store(() => new Promise(r => { held.push(r) }))
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    await waitFor(() => expect(viewReads()).toBe(1), LAZY_INIT)
    await forgetCc()
    // The answer from before the forget carries aa under its old title.
    await act(async () => { held[0]({ status: 'ready', layout: 'L1', nodes: [{ ...NODES[0], label: 'aa old title' }, NODES[1]], cursor: null }) })
    await waitFor(() => expect(viewReads()).toBe(2), LAZY_INIT)
    act(() => g.config.onPointMouseOver!(at(g, -50)))
    await waitFor(() => expect(screen.getByTestId('memory-graph-hover').textContent).toContain('aa text'), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-hover').textContent).not.toContain('aa old title')
  })

  it("path 5, a hovered dot's title: read before the forget, it is not taken and is read again", async () => {
    store(() => new Promise(() => {}))
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    let answer: (v: unknown) => void = () => {}
    const plain = vi.mocked(api.memoryGraphNodes).getMockImplementation()!
    vi.mocked(api.memoryGraphNodes).mockImplementationOnce((() => new Promise(r => { answer = r })) as never)
    act(() => g.config.onPointMouseOver!(at(g, -50)))
    await waitFor(() => expect(readsAt(-50)).toBe(1))
    await forgetCc()
    vi.mocked(api.memoryGraphNodes).mockImplementation(plain)
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: [NODES[0]], cursor: null }) })
    await waitFor(() => expect(readsAt(-50)).toBe(2), LAZY_INIT)
  })

  it("path 6, a tapped dot's read: answered after a forget made while it ran, it is read again before it opens", async () => {
    store(() => new Promise(() => {}))
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    let answer: (v: unknown) => void = () => {}
    const plain = vi.mocked(api.memoryGraphNodes).getMockImplementation()!
    vi.mocked(api.memoryGraphNodes).mockImplementationOnce((() => new Promise(r => { answer = r })) as never)
    act(() => g.config.onPointClick!(at(g, -50)))
    await waitFor(() => expect(readsAt(-50)).toBe(1))
    await forgetCc()
    vi.mocked(api.memoryGraphNodes).mockImplementation(plain)
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: [NODES[0]], cursor: null }) })
    await waitFor(() => expect(readsAt(-50)).toBe(2), LAZY_INIT)
  })

  it("path 7, an edited dot's re-read: answered after a forget, it is not taken and is read again", async () => {
    // A small store: titles come with the picture, and bb opens at once.
    const changed = { ...RECORD, text: 'Updated lesson', revision: 'r2' }
    vi.mocked(api.memoryEditPreview).mockResolvedValue({
      preview_id: 'p', expires_at: '2026-12-31T12:00:00Z', matched_count: 1, changed_count: 1, unchanged_count: 0,
      entries: [{ before: RECORD, after: changed, operation: 'set' }], preview_offset: 0, preview_limit: 25, preview_has_more: false, warnings: [],
    } as never)
    renderTab()
    const g = await drawn()
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryEditApply).mockImplementation(async () => {
      // The re-read of bb's row waits. From now on bb reads as edited and aa as gone.
      vi.mocked(api.memoryGraphNodes).mockImplementationOnce((() => new Promise(r => { answer = r })) as never)
      vi.mocked(api.memoryRecords).mockImplementation((async (_s: string, q: { filters: { ref: string[] } }) => (q.filters.ref[0] === NODES[1].ref
        ? { entries: [changed], total: 1, has_more: false } : { entries: [], total: 0, has_more: false })) as never)
      return { changed_count: 1 } as never
    })
    act(() => g.config.onPointClick!(at(g, 50)))
    const panel = await screen.findByTestId('memory-record-detail')
    fireEvent.click(within(panel).getByRole('button', { name: 'Edit', exact: true }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: changed.text } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Preview changes', exact: true }))
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Apply changes (1)', exact: true }))
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2), LAZY_INIT)
    // While it waits, aa is opened and found gone: the graph forgets it on this page.
    act(() => g.config.onPointClick!(at(g, -50)))
    await waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [{ ...NODES[1], label: changed.text }], cursor: null } as never)
    await act(async () => { answer({ status: 'ready', layout: 'L1', nodes: [{ ...NODES[1], label: changed.text }], cursor: null }) })
    await waitFor(() => expect(api.memoryGraphNodes).toHaveBeenCalledTimes(3), LAZY_INIT)
  })

  it('path 8, a search: answered after a forget made while it ran, it is asked again', async () => {
    store(() => new Promise(() => {}))
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSearch).mockReturnValueOnce(new Promise(r => { answer = r }) as never).mockReturnValue(new Promise(() => {}) as never)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'cc' } })
    await waitFor(() => expect(api.memoryGraphSearch).toHaveBeenCalledTimes(1), LAZY_INIT)
    await forgetCc()
    // It still counts cc, the memory just forgotten: it is not shown, and the search is asked again.
    await act(async () => { answer({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', x: 0, y: 40, cluster: 0, score: 1 }], total: 1 }) })
    await waitFor(() => expect(vi.mocked(api.memoryGraphSearch).mock.calls.length).toBeGreaterThanOrEqual(2), LAZY_INIT)
    expect(screen.queryByText(i18nT('memoryPage.graph_found', { count: 1, formatted: '1' }))).toBeNull()
  })

  const dragBox = () => {
    const canvas = screen.getByTestId('memory-graph-canvas')
    const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
      const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
      Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
      act(() => { target.dispatchEvent(event) })
    }
    // Over the middle of the canvas, where the store's one disc is drawn: a box asks by disc.
    pointer('pointerdown', canvas, { button: 0, clientX: 330, clientY: 160 })
    pointer('pointermove', window, { clientX: 470, clientY: 260 })
    pointer('pointerup', window, { clientX: 470, clientY: 260 })
  }
  const selected = (n: number) => i18nT('memoryPage.graph_selected', { count: n, formatted: String(n) })

  it('path 9, a drawn box\'s count: answered after a forget made while it ran, it is counted again', async () => {
    store(() => new Promise(() => {}))
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      .mockReturnValue(new Promise(() => {}) as never)
    dragBox()
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1), LAZY_INIT)
    await forgetCc()
    // It still counts cc, the memory just forgotten: the count is not shown, and the box is counted again.
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 3 }) })
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    expect(screen.queryByText(selected(3))).toBeNull()
  })

  it('path 9, a kept box counted again over a swap: answered after a forget, it is counted again', async () => {
    // A failing run names every count it asked, in order.
    // eslint-disable-next-line no-console -- the failing run's own record of its calls
    onTestFailed(() => { console.log('path 9 select calls:', JSON.stringify(vi.mocked(api.memoryGraphSelect).mock.calls)) })
    const dots = (layout: string) => ({ status: 'ready', layout, nodes: NODES.map(({ id, kind, x, y, cluster, weight }) => ({ id, kind, x, y, cluster, weight })), cursor: null })
    store(() => new Promise(() => {}), 'B1.0')
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(5000), layout: 'B1.0' } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue(dots('B1.0') as never)
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'B1.0', count: 3 } as never)
    renderTab()
    const g = await drawn()
    dragBox()
    expect(await screen.findByText(selected(3), {}, LAZY_INIT)).toBeTruthy()
    const forgetCc = await openCc(g)
    // A write elsewhere placed a row: the same build, so the box is counted again after the swap.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(5000), layout: 'B1.1' } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue(dots('B1.1') as never)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      .mockReturnValue(new Promise(() => {}) as never)
    fireEvent.click(screen.getByTestId('memory-graph-refresh'))
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    await forgetCc()
    // The forget counts the kept box again, one render after the dot left: wait for that
    // count, so the answer below is the one asked before the forget.
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(3), LAZY_INIT)
    await act(async () => { answer({ status: 'ready', layout: 'B1.1', count: 3 }) })
    // That answer is dropped: the count asked after the forget stands, and nothing asks again.
    await act(async () => {})
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(3)
  })

  /** A store whose view reads answer with every title: names and hovers show text. */
  const titled = () => store(() => Promise.resolve({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }))

  it('derived 1, a kept box: a forget counts it again', async () => {
    titled()
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 3 } as never)
    renderTab()
    const g = await drawn()
    dragBox()
    expect(await screen.findByText(selected(3), {}, LAZY_INIT)).toBeTruthy()
    const forgetCc = await openCc(g)
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    await forgetCc()
    // The box is counted again: what Show in Memories and Copy to take is the new count.
    expect(await screen.findByText(selected(2), {}, LAZY_INIT)).toBeTruthy()
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2)
  })

  it.each(['Escape', 'a change of kind'])('derived 1b, a kept box: after %s, its late recount does not bring the selection back', async clear => {
    titled()
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 3 } as never)
    renderTab()
    const g = await drawn()
    dragBox()
    expect(await screen.findByText(selected(3), {}, LAZY_INIT)).toBeTruthy()
    const forgetCc = await openCc(g)
    let late: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { late = r }) as never)
    await forgetCc()
    await waitFor(() => expect(api.memoryGraphSelect).toHaveBeenCalledTimes(2), LAZY_INIT)
    act(() => {
      if (clear === 'Escape') fireEvent.keyDown(document.body, { key: 'Escape' })
      else fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
    })
    await act(async () => { late({ status: 'ready', layout: 'L1', count: 2 }) })
    expect(screen.queryByText(selected(2))).toBeNull()
  })

  it("derived 2, a lit search's set and count: a forget asks the search again", async () => {
    titled()
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'cc', x: 0, y: 40, cluster: 0, score: 1 }, { id: 'aa', x: -50, y: 0, cluster: 0, score: 0.5 }], total: 2 } as never)
    renderTab()
    const g = await drawn()
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'text' } })
    expect((await screen.findByTestId('memory-graph-lit', {}, LAZY_INIT)).textContent).toBe('2 found')
    const forgetCc = await openCc(g)
    vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [{ id: 'aa', x: -50, y: 0, cluster: 0, score: 0.5 }], total: 1 } as never)
    await forgetCc()
    await waitFor(() => expect(screen.getByTestId('memory-graph-lit').textContent).toBe('1 found'), LAZY_INIT)
  })

  it('derived 3, a hover name and a keyboard focus on a dot: a forget drops them', async () => {
    titled()
    renderTab()
    const g = await drawn()
    const forgetCc = await openCc(g)
    act(() => g.config.onPointMouseOver!(at(g, 0)))
    expect((await screen.findByTestId('memory-graph-hover', {}, LAZY_INIT)).textContent).toContain('cc text')
    fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: 'ArrowRight' })
    await forgetCc()
    // A forget drops the hover and the focus one render after the dot left.
    await waitFor(() => expect(screen.queryByTestId('memory-graph-hover')).toBeNull(), LAZY_INIT)
    expect(screen.getByTestId('memory-graph-canvas').getAttribute('aria-activedescendant') ?? '').toBe('')
    // No name of the forgotten memory is left anywhere on the page once its name
    // has faded out (the standard motion, MOTION_MS).
    await waitFor(() => expect(document.body.textContent).not.toContain('cc text'))
  })

  it('derived 4, the names on the canvas: a forget places them again from the picture', async () => {
    titled()
    renderTab()
    const g = await drawn()
    await waitFor(() => expect(screen.getByTestId('memory-graph-labels').textContent).toContain('cc'), LAZY_INIT)
    const forgetCc = await openCc(g)
    await forgetCc()
    await waitFor(() => expect(screen.getByTestId('memory-graph-labels').textContent).not.toContain('cc'), LAZY_INIT)
  })

  it("a kept box whose recount fails says so, and Retry counts it again", async () => {
    store(() => Promise.resolve({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }))
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 3 } as never)
    renderTab()
    const g = await drawn()
    dragBox()
    expect(await screen.findByText(selected(3), {}, LAZY_INIT)).toBeTruthy()
    const forgetCc = await openCc(g)
    vi.mocked(api.memoryGraphSelect).mockRejectedValueOnce(new Error('count refused'))
    await forgetCc()
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    expect(notice.textContent).toContain('count refused')
    vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 2 } as never)
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    expect(await screen.findByText(selected(2), {}, LAZY_INIT)).toBeTruthy()
  })

  it('a failed Refresh over an empty picture says so, beside the empty text', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(0), totals: {} } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [], cursor: null } as never)
    renderTab()
    const refresh = await screen.findByTestId('memory-graph-refresh', {}, LAZY_INIT)
    vi.mocked(api.memoryGraphOverview).mockRejectedValue(new Error('refresh refused'))
    fireEvent.click(refresh)
    const notice = await screen.findByTestId('memory-graph-load-error', {}, LAZY_INIT)
    expect(notice.textContent).toContain('refresh refused')
    expect(screen.getByText(/No memory data/i)).toBeTruthy()
  })

  it("a failed read of a hovered dot's title says so, and Retry reads it again", async () => {
    store(() => new Promise(() => {}))
    const plain = vi.mocked(api.memoryGraphNodes).getMockImplementation()!
    let fail = true
    vi.mocked(api.memoryGraphNodes).mockImplementation(((s: string, box: number[], o: unknown) =>
      box[2] - box[0] < 1 && fail ? Promise.reject(new Error('title refused')) : plain(s as never, box as never, o as never)) as never)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointMouseOver!(at(g, -50)))
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    expect(notice.textContent).toContain('title refused')
    fail = false
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(readsAt(-50)).toBe(2), LAZY_INIT)
  })

  it("reads a view's titles once: a camera move after they landed reads none again, with no render between", async () => {
    // Reduced motion: each zoom is one step, so each lands at once.
    motion.reduced = true
    store(() => Promise.resolve({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }))
    renderTab()
    const g = await drawn()
    await waitFor(() => expect(viewReads()).toBe(1), LAZY_INIT)
    await act(async () => {})
    // Camera moves inside the view the titles were read for.
    const canvas = screen.getByTestId('memory-graph-canvas')
    for (let i = 0; i < 3; i++) {
      const k = g.view.k
      fireEvent.keyDown(canvas, { key: '+' })
      await waitFor(() => expect(g.view.k).toBeGreaterThan(k), LAZY_INIT)
    }
    await act(async () => {})
    expect(viewReads()).toBe(1)
  })

  it("a failed detail read says so, with Retry, and Retry reads the view's titles again", async () => {
    let fail = true
    store(() => fail ? Promise.reject(new Error('titles refused')) : Promise.resolve({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null }))
    renderTab()
    await drawn()
    const notice = await screen.findByTestId('memory-graph-read-error', {}, LAZY_INIT)
    expect(notice.textContent).toContain('titles refused')
    fail = false
    const before = viewReads()
    fireEvent.click(within(notice).getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(viewReads()).toBeGreaterThan(before), LAZY_INIT)
    await waitFor(() => expect(screen.queryByTestId('memory-graph-read-error')).toBeNull(), LAZY_INIT)
  })
})

describe('a memory forgotten anywhere leaves the drawn graph at the next gone check', () => {
  /** The overview: `gone` only for a check (asked with `goneSince`). */
  function serveGone(gone: () => string[] | null) {
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string }) =>
      Promise.resolve(o?.goneSince ? { ...overview(), revision: 'R1', gone_at: 'G2', gone: gone() } : { ...overview(), revision: 'R1', gone_at: 'G1' })) as never)
  }
  const shown = (state: 'hidden' | 'visible') => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
    document.dispatchEvent(new Event('visibilitychange'))
  }
  afterEach(() => { Reflect.deleteProperty(document, 'visibilityState') })

  it('checks as soon as the picture is drawn, from its token, and the dot leaves with no picture read', async () => {
    serveGone(() => ['bb'])
    renderTab()
    await waitFor(() => expect(cosmos.instances.length).toBeGreaterThan(0), LAZY_INIT)
    await waitFor(() => expect(graph().positions.length).toBe(4), LAZY_INIT)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.some(c => (c[1] as { goneSince?: string } | undefined)?.goneSince === 'G1')).toBe(true)
    // One picture read (its overview asks no token); the check read no picture.
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => !(c[1] as { goneSince?: string } | undefined)?.goneSince)).toHaveLength(1)
  })

  it('closes an opened detail of a memory named gone at a later check', async () => {
    let gone: string[] = []
    serveGone(() => gone)
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    await screen.findByTestId('memory-graph-detail')
    gone = ['bb']
    // The page shown again checks at once (pollWhileVisible).
    act(() => { shown('hidden') })
    act(() => { shown('visible') })
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
    await waitFor(() => expect(g.positions.length).toBe(4), LAZY_INIT)
  })
})

describe('the one new-picture path: a dropped picture, or one of another build, leaves no holder of an old id', () => {
  const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
    Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
    act(() => { target.dispatchEvent(event) })
  }
  const dragBox = () => {
    const canvas = screen.getByTestId('memory-graph-canvas')
    pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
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
  /** The picture goes: a gone check that could not answer, or a Refresh of a rebuilt layout. */
  const PATHS = {
    'a gone check the server cannot answer': async () => {
      check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: null })
      act(() => { shown('hidden') }); act(() => { shown('visible') })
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

  it('while a dropped picture is read again, the controls stay in place and off, and only the canvas is cleared', async () => {
    renderTab()
    await drawn()
    const controls = screen.getByTestId('memory-graph-controls')
    // The card the graph is drawn in: the same element through the re-read, so it does not mount (and rise) again.
    const card = controls.closest('.animate-rise')
    expect(card).toBeTruthy()
    // The title row: one element, the card's first child, before and through the re-read.
    const titleRow = screen.getByTestId('memory-graph-age').closest('h3')!
    const refreshBefore = screen.getByTestId('memory-graph-refresh')
    expect(titleRow.parentElement!.firstElementChild).toBe(titleRow)
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(() => {}) as never)
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeNull(), LAZY_INIT)
    const kept = screen.getByTestId('memory-graph-controls')
    expect(kept.tagName).toBe('FIELDSET')
    expect((kept as HTMLFieldSetElement).disabled).toBe(true)
    expect(controls.className.includes('invisible')).toBe(false)
    expect((screen.getByRole('searchbox') as HTMLInputElement).disabled).toBe(true)
    expect(screen.getByTestId('memory-graph-canvas-cleared')).toBeTruthy()
    expect(kept.closest('.animate-rise')).toBe(card)
    // Refresh keeps its place in the title row, off while the read runs: the same row and
    // button, with the dropped picture's age held unseen in its place.
    expect((screen.getByTestId('memory-graph-refresh') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByTestId('memory-graph-refresh')).toBe(refreshBefore)
    expect(screen.getByTestId('memory-graph-age').closest('h3')).toBe(titleRow)
    expect(titleRow.parentElement!.firstElementChild).toBe(titleRow)
    expect(screen.getByTestId('memory-graph-age').querySelector('.invisible')?.textContent).toBeTruthy()
    // The step shows inside the cleared canvas once the tiles are read (it enters after 300 ms, in CSS).
    const step = await within(screen.getByTestId('memory-graph-rereading')).findByTestId('memory-graph-build', {}, LAZY_INIT)
    expect(step.querySelector('[data-state="current"]')!.getAttribute('data-phase')).toBe('read')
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
    const land = holdReads()
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeTruthy(), LAZY_INIT)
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
    const land = holdReads()
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeTruthy(), LAZY_INIT)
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
    // Dropped after `gone: null`, and the fresh read fails: re-reading, then the failed state.
    vi.mocked(api.memoryGraphNodes).mockRejectedValue(new Error('offline'))
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas')).toBeNull(), LAZY_INIT)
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

  it('a re-read whose fresh picture no longer holds the opened memory closes its detail when nothing was typed', async () => {
    renderTab()
    const g = await drawn()
    act(() => g.config.onPointClick!(1))
    expect(await screen.findByTestId('memory-graph-detail', {}, LAZY_INIT)).toBeTruthy()
    const land = holdReads()
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeTruthy(), LAZY_INIT)
    // The fresh picture's own check answers.
    check = () => Promise.resolve({ ...overview(), revision: 'R1', gone_at: 'G1', gone: [] })
    await land(NODES.filter((_n, i) => i !== 1))
    await waitFor(() => expect(screen.queryByTestId('memory-graph-detail')).toBeNull(), LAZY_INIT)
  })

  it('a re-read whose fresh picture no longer holds the opened memory keeps its edit box and the typed text', async () => {
    renderTab()
    const g = await drawn()
    const box = await typeInEdit(g)
    const land = holdReads()
    await PATHS['a gone check the server cannot answer']()
    await waitFor(() => expect(screen.queryByTestId('memory-graph-canvas-cleared')).toBeTruthy(), LAZY_INIT)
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
