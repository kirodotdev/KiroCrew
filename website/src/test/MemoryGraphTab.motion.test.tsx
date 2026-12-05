import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

// The graph's position motions (memories opening out of their topic, a re-read
// morph) against every draw and every change of the shown set the tab makes while
// they run. Frames run only when a test delivers them.
const frames = vi.hoisted(() => {
  const request = window.requestAnimationFrame.bind(window), cancel = window.cancelAnimationFrame.bind(window)
  const pending = new Map<number, FrameRequestCallback>()
  let id = 0
  window.requestAnimationFrame = cb => { pending.set(++id, cb); return id }
  window.cancelAnimationFrame = key => { pending.delete(key) }
  return {
    step(now: number) { const cbs = [...pending.values()]; pending.clear(); for (const cb of cbs) cb(now) },
    restore() { window.requestAnimationFrame = request; window.cancelAnimationFrame = cancel },
  }
})
afterAll(() => frames.restore())

/**
 * cosmos.gl's Transition (dist/index.js: render() at 11832-11834, Transition.start
 * at 872, step at 892, abort at 916): render(_, d > 0) with positions staged starts a
 * d-ms motion from the places on screen, which ends on the first frame past d with a
 * signal; any render while it runs and something is staged ends it where it is (a
 * duration of 0 clears the cycle; a longer one starts a new cycle without the
 * positions). `dropEnd` ends a motion on its first frame with no signal, as abort() does.
 * Shortcuts: setLinks, setLinkWidths and setPointShapes stage nothing, and a render with
 * a duration but no positions staged starts no cycle.
 */
const cosmos = vi.hoisted(() => {
  const instances: FakeGraph[] = []
  const state = { dropEnd: false }
  class FakeGraph {
    config: Record<string, unknown>
    positions = new Float32Array()
    drawn = new Float32Array()
    staged = new Set<string>()
    motion: { from: Float32Array; to: Float32Array; at: number; ms: number } | null = null
    /** Renders that ended a running motion before its time. */
    cuts = 0
    /** When the last motion of MOTION_MS or MORPH_MS started, and the first time after it that every mark was at its place. */
    startedAt = 0
    placedAt = Infinity
    renders: { at: number; ms: number }[] = []
    /** The canvas's activity buffers, as last handed over. */
    activity = new Float32Array()
    view = { k: 0, x: 0, y: 0 }
    ready = Promise.resolve()
    zoomInstance = { behavior: { filter() {} } }
    destroyed = false
    constructor(_el: HTMLElement, config: Record<string, unknown>) { this.config = { ...config }; instances.push(this) }
    /** Position uploads, renders that committed something staged, and the lengths of the motions started. */
    uploads: number[][] = []
    commits = 0
    starts: number[] = []
    setPointPositions(p: Float32Array) { this.positions = p; this.staged.add('positions'); this.uploads.push([...p]) }
    setPointColors() { this.staged.add('colors') }
    /** When sizes were last handed over (a copy: the tab reuses its buffer), and when the camera last moved. */
    sizedAt = 0
    sizes = new Float32Array()
    viewedAt = 0
    setPointSizes(s: Float32Array) { this.staged.add('sizes'); this.sizedAt = performance.now(); this.sizes = Float32Array.from(s) }
    setPointShapes() {}
    setLinks() {}
    setLinkWidths() {}
    setLinkColors() { this.staged.add('links') }
    setPointActivity(at: Float32Array) { this.activity = at }
    renderOneFrame() {}
    /** When the zoom's dot size (pointSizeScale) was last handed over. */
    scaledAt = 0
    setConfigPartial(c: Record<string, unknown>) { Object.assign(this.config, c); if ('pointSizeScale' in c) this.scaledAt = performance.now() }
    setViewTransform(t: { k: number; x: number; y: number }) { if (t.k !== this.view.k || t.x !== this.view.x || t.y !== this.view.y) this.viewedAt = performance.now(); this.view = t }
    destroy() { this.destroyed = true; this.motion = null }
    private signal(name: string, ...args: unknown[]) { (this.config[name] as ((...a: unknown[]) => void) | undefined)?.(...args) }
    private placed(now: number) {
      const m = this.motion!, p = Math.min(1, (now - m.at) / m.ms)
      return m.from.length === m.to.length ? m.to.map((v, i) => m.from[i] + (v - m.from[i]) * p) : m.to
    }
    private see(now: number) { if (this.placedAt === Infinity && this.drawn.length === this.positions.length && this.drawn.every((v, i) => v === this.positions[i])) this.placedAt = now }
    private tick = () => {
      if (!this.motion) return
      const now = performance.now()
      if (state.dropEnd) { this.drawn = this.placed(now); this.motion = null; return }
      this.drawn = this.placed(now)
      this.see(now)
      if (now - this.motion.at >= this.motion.ms) { this.motion = null; this.signal('onTransitionEnd', false) }
      else requestAnimationFrame(this.tick)
    }
    render(_alpha?: number, duration = 0) {
      const now = performance.now()
      this.renders.push({ at: now, ms: duration })
      if (!this.staged.size) return
      this.commits++
      if (this.motion) { this.drawn = this.placed(now); this.motion = null; this.cuts++; this.signal('onTransitionEnd', true) }
      if (duration > 0 && this.staged.has('positions')) {
        this.motion = { from: this.drawn, to: this.positions, at: now, ms: duration }
        this.startedAt = now; this.placedAt = Infinity; this.starts.push(duration)
        this.signal('onTransitionStart')
        requestAnimationFrame(this.tick)
      } else if (this.staged.has('positions')) { this.drawn = this.positions; this.see(now) }
      this.staged.clear()
    }
  }
  return { instances, FakeGraph, state }
})
type FakeGraph = InstanceType<typeof cosmos.FakeGraph>
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))
vi.mock('../api/client', () => ({ api: {
  memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
  memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
} }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => false }))

import { api } from '../api/client'
import MemoryGraphTab, { MORPH_MS, MOTION_GRACE_MS, MOTION_MS, dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { MEMORY_ACTIVITY_EVENT } from '../pages/overview/memoryGraph/graphActivityRunner'
import { KIND_SIZE } from '../pages/overview/memoryGraph/graphColors'
import { dotPxAt, viewInk, zoomFromFit } from '../pages/overview/memoryGraph/graphView'

const node = (id: string, x: number, y: number, kind = 'fact') =>
  ({ id, kind, x, y, cluster: 0, weight: 1, label: `${id} text`, ref: `${id}-ref`, record: { kind: kind === 'lesson' ? 'directive' : kind, id } })
const NODES = [node('aa', -50, 0), node('bb', 50, 0, 'lesson'), node('cc', 0, 40)]
/** A motion's last mark reaches its place within its length plus a few late frames. */
const LATE_MS = 100
const OVERVIEW = { status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r: 60, count: 75000, label: 't' }], totals: { fact: 74999, lesson: 1 }, bounds: [-60, -60, 60, 60] }

/**
 * A store of 75,000 rows (three of them answered), drawn as memories at every zoom:
 * opened, then zoomed in four steps and back out again, unless `whole` stops at the
 * first picture.
 */
async function open(whole = false) {
  vi.mocked(api.memoryGraphOverview).mockResolvedValue((whole ? { ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], count: 3 }], totals: { fact: 2, lesson: 1 } } : OVERVIEW) as never)
  // One clock from before the first render: every timer the tab arms, every Date React
  // Query stamps on a read and every performance.now() is fake, and every time is an
  // integer. Microtasks, nextTick and setImmediate stay real: the mocked reads resolve
  // as promises and React's act yields through setImmediate, so neither runs a timer.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'] })
  // The date starts at a fixed day, so no test reads the day it runs on.
  vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
  // The tab's last swap and last move start at 0: begin a second later, so no throttle reads them as just now.
  vi.advanceTimersByTime(1000)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  onTestFinished(() => { vi.useRealTimers(); client.clear() })
  const tree = (store: string) => <QueryClientProvider client={client}><MemoryGraphTab store={store} /></QueryClientProvider>
  const view = render(tree('s'))
  const frame = async (ms = 16) => { await act(async () => { vi.advanceTimersByTime(ms); frames.step(performance.now()) }) }
  /** Time passes with no frame delivered: a hidden tab. */
  const wait = async (ms: number) => { await act(async () => { await vi.dynamicImportSettled(); vi.advanceTimersByTime(ms) }) }
  // The overview query, the dynamic graph import, the tile read and the timed swap: the
  // three memories (six coordinates) are drawn.
  for (let i = 0; i < 100 && cosmos.instances.at(-1)?.positions.length !== 6; i++) await wait(16)
  expect(cosmos.instances.at(-1)?.positions.length).toBe(6)
  const g = cosmos.instances.at(-1)!
  const press = async (name: string) => { fireEvent.click(screen.getByRole('button', { name })); for (let i = 0; i < 30; i++) await frame() }
  const canvas = screen.getByTestId('memory-graph-canvas')
  const fingers = (type: string, target: EventTarget, spread: number) => {
    for (const [id, x] of [[7, 400 - spread], [8, 400 + spread]]) {
      const e = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: 210 })
      Object.assign(e, { pointerId: id, pointerType: 'touch' })
      act(() => { target.dispatchEvent(e) })
    }
  }
  /** A two-finger pinch from one spread to another, one frame per step. */
  const pinch = async (from: number, to: number) => {
    fingers('pointerdown', canvas, from)
    for (let i = 1; i <= 8; i++) { fingers('pointermove', window, from + (to - from) * i / 8); await frame() }
    fingers('pointerup', window, to)
  }
  const result = { g, frame, wait, pinch, press, client, rerender: (store: string) => view.rerender(tree(store)) }
  if (whole) return result
  for (let n = 0; n < 4; n++) await press('Zoom in')
  for (let n = 0; n < 4; n++) await press('Zoom out')
  for (let i = 0; i < 20; i++) await frame(50)
  // No stage swaps on the way: the memories stay drawn.
  expect(g.drawn.length).toBe(6)
  return result
}

/** Two + presses, flown to their end: the camera moves, and no motion of the marks starts. */
async function flyIn(g: FakeGraph, frame: (ms?: number) => Promise<void>) {
  g.cuts = 0
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
  for (let i = 0; i < Math.ceil(MOTION_MS / 16) + 4; i++) await frame()
  expect(g.motion).toBeNull()
}
/** A re-read that moves every memory 8 to the right: frames until its morph starts. */
async function morph(g: FakeGraph, frame: (ms?: number) => Promise<void>, client: QueryClient) {
  const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
  await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
  await started(g, frame, MORPH_MS)
  return moved
}
async function started(g: FakeGraph, frame: (ms?: number) => Promise<void>, ms: number, during?: () => void) {
  for (let i = 0; i < 60 && !g.renders.some(r => r.ms === ms && r.at >= g.startedAt && g.motion); i++) await frame()
  expect(g.motion?.ms).toBe(ms)
  during?.()
}
/** Frames to the end of the bound of the motion running now, at most the frames that bound takes. */
async function finish(g: FakeGraph, frame: (ms?: number) => Promise<void>, ms = MOTION_MS) {
  const end = g.startedAt + ms + LATE_MS
  for (let i = 0; i < Math.ceil((ms + LATE_MS) / 16) + 1 && performance.now() < end; i++) await frame()
  expect(performance.now()).toBeGreaterThanOrEqual(end)
}
/** The zoom's dot size and ink at the canvas's zoom now, on the tab's 800 x 420 canvas (jsdom lays nothing out), for
 *  a store whose one topic holds `count` memories. The tab hands them over as pointSizeScale and, in this stand-in
 *  with no shader patch, pointOpacity; each memory's own size is its kind's factor. */
const zoomScale = (g: FakeGraph, count: number) => {
  const px = dotPxAt(zoomFromFit({ cx: 0, cy: 0, k: g.view.k }, { width: 800, height: 420 }, OVERVIEW.bounds as [number, number, number, number]))
  return [px, viewInk([{ r: OVERVIEW.clusters[0].r, count }], px, g.view.k)]
}
const scaleOf = (g: FakeGraph) => [g.config.pointSizeScale, g.config.pointOpacity]
const kindSizes = (nodes: typeof NODES) => [...Float32Array.from(nodes, n => KIND_SIZE[n.kind as 'fact' | 'lesson'])]
const at = (g: FakeGraph, id: string) => {
  const n = NODES.find(x => x.id === id)!
  for (let i = 0; i < g.drawn.length / 2; i++) if (g.drawn[i * 2] === n.x && g.drawn[i * 2 + 1] === n.y) return i
  return -1
}

beforeEach(() => {
  dropKeptTiles()
  vi.clearAllMocks()
  cosmos.instances.length = 0
  cosmos.state.dropEnd = false
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
  vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [], total: 0, has_more: false } as never)
  vi.mocked(api.memoryRecordHistory).mockResolvedValue({ entries: [], has_more: false, current_revision: 1 } as never)
})

describe('a position motion while the view still moves', () => {
  it('keeps a motion through a hover, and draws the hover itself after the motion ends', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    // A re-read morph with the view still: the hover is the one draw that waits for it.
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    g.cuts = 0
    const before = g.renders.length
    act(() => { (g.config.onPointMouseOver as (i: number) => void)(0) })
    await finish(g, frame, MORPH_MS)
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect(g.cuts).toBe(0)
    const drawn = g.renders.slice(before)
    expect(drawn.length).toBeGreaterThan(0)
    expect(drawn.every(r => r.ms === 0 && r.at >= g.startedAt + MORPH_MS)).toBe(true)
  })

  it('keeps a re-read morph through a repaint, and ends it at its places', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    g.cuts = 0
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    await finish(g, frame, MORPH_MS)
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect(g.placedAt - g.startedAt).toBeLessThanOrEqual(MORPH_MS + LATE_MS)
    expect(g.cuts).toBe(0)
  })

  it.each(['store', 'ready'])('lets the next graph draw after a %s change during a motion', async change => {
    const { g, frame, client, rerender } = await open()
    await morph(g, frame, client)
    if (change === 'store') rerender('other')
    else {
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'building' } as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
      for (let i = 0; i < 5 && !g.destroyed; i++) await frame()
      expect(g.destroyed).toBe(true)
      vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
      await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    }
    for (let i = 0; i < 20 && cosmos.instances.at(-1) === g; i++) await frame()
    const next = cosmos.instances.at(-1)!
    expect(next).not.toBe(g)
    for (let i = 0; i < 20 && next.renders.length === 0; i++) await frame()
    // Its first picture is drawn, and a zoom repaints it.
    for (let i = 0; i < 40 && next.drawn.length !== 6; i++) await frame(50)
    expect(next.drawn.length).toBe(6)
    const renders = next.renders.length
    fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }))
    // A zoom frame renders nothing (it sizes and inks by uniform): the settle after the flight draws.
    for (let i = 0; i < 30; i++) await frame()
    expect(next.renders.length).toBeGreaterThan(renders)
  })

  it.each(['the end signal is dropped', 'frames stop'])('puts every memory at its place by the deadline when %s, and draws again', async how => {
    const { g, frame, wait, client } = await open()
    const moved = await morph(g, frame, client)
    cosmos.state.dropEnd = how === 'the end signal is dropped'
    const deadline = g.startedAt + MORPH_MS + MOTION_GRACE_MS
    if (how === 'frames stop') await wait(deadline - performance.now() + 20)
    else for (let i = 0; i < 120 && performance.now() < deadline + 20; i++) await frame()
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect(g.placedAt).toBeLessThanOrEqual(deadline)
    cosmos.state.dropEnd = false
    const renders = g.renders.length
    fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }))
    // A zoom frame renders nothing (it sizes and inks by uniform): the settle after the flight draws.
    for (let i = 0; i < 30; i++) await frame()
    expect(g.renders.slice(renders).some(r => r.ms === 0)).toBe(true)
  })

  it('names and opens the memory under the pointer while a kind change waits for the motion', async () => {
    const { g, frame, client } = await open()
    await morph(g, frame, client)
    // Facts only: bb leaves the set. The canvas still holds it until the motion ends.
    fireEvent.click(screen.getByRole('radio', { name: /^Facts/ }))
    await frame()
    expect(g.motion).not.toBeNull()
    act(() => { (g.config.onPointMouseOver as (i: number) => void)(1) })
    expect(screen.getByTestId('memory-graph-hover').textContent).toContain('bb text')
    act(() => { (g.config.onPointClick as (i: number) => void)(1) })
    for (let i = 0; i < 3; i++) await act(async () => { await Promise.resolve() })
    expect(api.memoryRecords).toHaveBeenCalled()
    expect(vi.mocked(api.memoryRecords).mock.calls.at(-1)![1]).toMatchObject({ filters: { ref: ['bb-ref'] } })
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // The change runs whole once the motion ends.
    expect(g.positions.length).toBe(4)
    expect(at(g, 'bb')).toBe(-1)
  })

  it('keeps a recall light on its memory while a forget waits for a morph, then moves it with its memory', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    window.dispatchEvent(new CustomEvent(MEMORY_ACTIVITY_EVENT, { detail: { store: 's', kind: 'write', ids: ['cc'], ts: 1 } }))
    for (let i = 0; i < 3; i++) await frame()
    const lit = () => [...g.activity].flatMap((v, i) => (v >= 0 ? [i] : []))
    expect(lit()).toEqual([2])
    // A re-read moves every memory: a morph.
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    const firstRead = Date.now()
    await started(g, frame, MORPH_MS)
    // While it runs, aa is forgotten: the next re-read leaves bb and cc where they are. Its
    // overview reply is the same as the first's, read at a later time, so the overview effect runs again.
    expect(Date.now()).toBeGreaterThan(firstRead)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved.slice(1), cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    for (let i = 0; i < 10; i++) await frame()
    // Until the morph ends the canvas holds three marks, and the light stays on cc's, the third.
    expect(g.motion?.ms).toBe(MORPH_MS)
    expect(g.activity.length).toBe(g.drawn.length / 2)
    expect(lit()).toEqual([2])
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // Then the forget is drawn whole, and the light follows cc to its new index, the second.
    expect([...g.drawn]).toEqual(moved.slice(1).flatMap(n => [n.x, n.y]))
    expect(g.activity.length).toBe(2)
    expect(lit()).toEqual([1])
  })

  // The hold the timer belongs to is released before its morph starts, and a motion starts
  // only once a hold is released, so the timer of a hold still waiting finds no motion.
  it('does nothing when a released hold\'s timer fires during a morph', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    window.dispatchEvent(new CustomEvent(MEMORY_ACTIVITY_EVENT, { detail: { store: 's', kind: 'write', ids: ['cc'], ts: 1 } }))
    for (let i = 0; i < 3; i++) await frame()
    const lit = () => [...g.activity].flatMap((v, i) => (v >= 0 ? [i] : []))
    expect(lit()).toEqual([2])
    const timers = vi.spyOn(window, 'setTimeout')
    onTestFinished(() => timers.mockRestore())
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    // The re-read's tiles came back, so its hold is released; its morph runs.
    await started(g, frame, MORPH_MS)
    // The hold-end timer: HOLD_MAX_MS (15 s) plus 50 ms.
    const holdEnd = timers.mock.calls.find(([, ms]) => ms === 15_050)?.[0] as (() => void) | undefined
    expect(holdEnd).toBeTypeOf('function')
    const uploads = g.uploads.length, commits = g.commits
    act(() => { holdEnd!() })
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // No positions and no set are committed, during the morph or after it.
    expect(g.uploads.length).toBe(uploads)
    expect(g.commits).toBe(commits)
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect(lit()).toEqual([2])
  })

  it('sizes and inks the memories for a zoom out that waits on a new pick during a motion', async () => {
    const { g, frame, client, press } = await open(true)
    for (let n = 0; n < 4; n++) await press('Zoom in')
    for (let i = 0; i < 20; i++) await frame(50)
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    // While the morph runs, a pan carries the view out of the box the memories were picked
    // for, so every frame of the zoom out that follows asks for a new pick that waits.
    const canvas = screen.getByTestId('memory-graph-canvas')
    for (let i = 0; i < 4; i++) { act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: 400, clientX: 400, clientY: 210 })) }); await frame() }
    const before = scaleOf(g)
    fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }))
    for (let i = 0; i < 30; i++) await frame()
    // The pick still waits for the morph, and the dot size and ink already follow the camera:
    // a pick that waits drew nothing, so its zoom frames are sized and inked like any other.
    expect(g.motion?.ms).toBe(MORPH_MS)
    expect(scaleOf(g)).toEqual(zoomScale(g, 3))
    expect(g.scaledAt).toBeGreaterThanOrEqual(g.viewedAt)
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // The morph ran whole, and the memories end sized and inked for the settled zoom.
    expect(g.cuts).toBe(0)
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect([...g.sizes]).toEqual(kindSizes(moved))
    expect(scaleOf(g)).toEqual(zoomScale(g, 3))
    expect(before).not.toEqual(zoomScale(g, 3))
  })

  it('sizes and inks every frame of a zoom whose camera pick keeps the same memories', async () => {
    const { g, frame, press } = await open(true)
    for (let n = 0; n < 4; n++) await press('Zoom in')
    for (let i = 0; i < 20; i++) await frame(50)
    expect(g.motion).toBeNull()
    // Each zoom out grows the view past the box the memories were picked for, so its frames
    // ask for a new pick. No motion runs; the pick finds the same three memories and draws
    // nothing (no new places are handed over), so the frame itself is sized and inked.
    const before = scaleOf(g), uploads = g.uploads.length
    let zoomFrames = 0
    for (let n = 0; n < 4; n++) {
      fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }))
      for (let i = 0; i < 30; i++) {
        const k = g.view.k
        await frame()
        if (g.view.k !== k) { zoomFrames++; expect(scaleOf(g)).toEqual(zoomScale(g, 3)) }
      }
    }
    expect(zoomFrames).toBeGreaterThan(4)
    expect(g.uploads.length).toBe(uploads)
    expect(scaleOf(g)).not.toEqual(before)
  })

  it('keeps a waiting tile swap over a later camera pick of the same memories, and uploads their places at the release', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    const reply = { status: 'ready', layout: 'L1', nodes: moved, cursor: null }
    // The re-read's tiles answer at once, except the margin's far corner, out of view: it
    // answers during the morph, when the test lets it, and brings the same memories.
    const late: (() => void)[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation(((_s: string, box: number[]) =>
      box[0] >= 60 && box[1] >= 60 ? new Promise(r => { late.push(() => r(reply)) }) : Promise.resolve(reply)) as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    expect(late.length).toBeGreaterThan(0)
    // Their swap waits for the morph; then a zoom settles and its camera pick waits too.
    // The tile swap is the stronger change.
    await act(async () => { for (const r of late) r() })
    for (let i = 0; i < 25; i++) await frame()
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    for (let i = 0; i < 20; i++) await frame()
    expect(g.motion?.ms).toBe(MORPH_MS)
    const uploads = g.uploads.length
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // The same memories stay drawn, and the tile swap uploads their places again (a camera
    // pick of the same memories would keep the canvas's positions).
    const places = moved.flatMap(n => [n.x, n.y])
    expect([...g.drawn]).toEqual(places)
    expect(g.uploads.slice(uploads)).toEqual([places])
  })

  it('sizes and inks the memories for a zoom that settled during a motion', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    const moved = NODES.map(n => ({ ...n, x: n.x + 8 }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    // Two steps in, well past the drawn set, settled while the morph still runs.
    const before = scaleOf(g)
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    for (let i = 0; i < 30; i++) await frame()
    // The zoom settled while the morph runs: the dot size and ink are the settled zoom's already.
    expect(g.motion?.ms).toBe(MORPH_MS)
    expect(scaleOf(g)).toEqual(zoomScale(g, OVERVIEW.clusters[0].count))
    expect(g.scaledAt).toBeGreaterThanOrEqual(g.viewedAt)
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 10; i++) await frame()
    // The morph ran whole, and the memories end sized and inked for the settled zoom.
    expect(g.cuts).toBe(0)
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect([...g.sizes]).toEqual(kindSizes(moved))
    expect(scaleOf(g)).toEqual(zoomScale(g, OVERVIEW.clusters[0].count))
    expect(before).not.toEqual(zoomScale(g, OVERVIEW.clusters[0].count))
  })
})

describe('a re-read that holds the last picture', () => {
  it('sizes and inks the memories for a zoom that settles while the hold waits for a tile', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    // A write: the store is read again, and every tile's reply waits.
    const held: unknown[] = []
    vi.mocked(api.memoryGraphNodes).mockImplementation((() => new Promise(r => { held.push(r) })) as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    for (let i = 0; i < 5; i++) await frame()
    expect(held.length).toBeGreaterThan(0)
    // Two pinch steps in, one frame apart (inside one repaint's throttle), past twice the
    // drawn set's zoom; the view settles while the hold still keeps the picture.
    const canvas = screen.getByTestId('memory-graph-canvas')
    const before = scaleOf(g), uploads = g.uploads.length
    for (let i = 0; i < 2; i++) {
      const e = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -100 })
      // jsdom's WheelEvent constructor drops these: without them the pinch pans, or zooms about no point.
      for (const [key, value] of [['ctrlKey', true], ['clientX', 400], ['clientY', 210]] as const) Object.defineProperty(e, key, { value })
      act(() => { canvas.dispatchEvent(e) }); await frame()
    }
    for (let i = 0; i < 10; i++) await frame(50)
    // The held memories stay, sized and inked for the settled zoom, after the camera's last move.
    expect(g.uploads.length).toBe(uploads)
    expect([...g.sizes]).toEqual(kindSizes(NODES))
    expect(scaleOf(g)).toEqual(zoomScale(g, OVERVIEW.clusters[0].count))
    expect(g.scaledAt).toBeGreaterThanOrEqual(g.viewedAt)
    expect(before).not.toEqual(zoomScale(g, OVERVIEW.clusters[0].count))
  })
})

describe('the names through a re-read morph', () => {
  it('takes the names of moving memories down for the move and places them where it ends; the others stay', async () => {
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    const layer = screen.getByTestId('memory-graph-labels')
    // A name the last placement dropped may still be leaving (jsdom never ends its fade); it is hidden.
    const shown = () => ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)')
    const name = (text: string) => shown().find(el => el.textContent === text)
    // A fact is named by its record id; cc stands below the view at this zoom, unnamed.
    expect(shown().map(el => el.textContent).sort()).toEqual(['aa', 'bb text'])
    const aa = name('aa')!, aaAt = [aa.style.left, aa.style.top, aa.style.translate], bbLeft = parseFloat(name('bb text')!.style.left)
    // A re-read moves bb toward the middle, where its name still fits; aa keeps its place.
    const moved = NODES.map(n => (n.id === 'bb' ? { ...n, x: n.x - 8 } : n))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    // Every frame of the move: only aa is named, by the same name in the same place.
    for (let i = 0; i < Math.floor(MORPH_MS / 16) - 2; i++) {
      expect(shown()).toHaveLength(1)
      expect(shown()[0]).toBe(aa)
      expect([aa.style.left, aa.style.top, aa.style.translate]).toEqual(aaAt)
      await frame()
    }
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 5; i++) await frame()
    expect([...g.drawn]).toEqual(moved.flatMap(n => [n.x, n.y]))
    expect(shown().map(el => el.textContent).sort()).toEqual(['aa', 'bb text'])
    expect(name('aa')).toBe(aa)
    expect(parseFloat(name('bb text')!.style.left)).toBeLessThan(bbLeft)
  })
  it('gives a name it took down its place back where a fresh pick would name a heavier neighbour', async () => {
    // aa and dd stand on one spot, so only one of them is named: aa, the heavier.
    const pair = [{ ...node('aa', -50, 0), weight: 2 }, node('bb', 50, 0, 'lesson'), { ...node('dd', -50, 0.5), weight: 1 }]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: pair, cursor: null } as never)
    const { g, frame, client } = await open()
    await flyIn(g, frame)
    await finish(g, frame)
    for (let i = 0; i < 20; i++) await frame(50)
    const layer = screen.getByTestId('memory-graph-labels')
    const shown = () => ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)').map(el => el.textContent).sort()
    expect(shown()).toEqual(['aa', 'bb text'])
    // A re-read moves aa a little and makes dd the heavier; dd keeps its place.
    const moved = [{ ...pair[0], x: -49.5, weight: 1 }, pair[1], { ...pair[2], weight: 2 }]
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: moved, cursor: null } as never)
    await act(async () => { await client.invalidateQueries({ queryKey: ['memory-graph'] }) })
    await started(g, frame, MORPH_MS)
    expect(shown()).toEqual(['bb text'])
    await finish(g, frame, MORPH_MS)
    for (let i = 0; i < 5; i++) await frame()
    // The name on screen before the move keeps its priority, as a name on screen does.
    expect(shown()).toEqual(['aa', 'bb text'])
  })
})
