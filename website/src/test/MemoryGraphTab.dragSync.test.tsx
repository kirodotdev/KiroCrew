import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { graphClient } from './graphTestClient'
import { afterAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

// A drag against a canvas that draws the way cosmos.gl does: a camera or a render
// asks for ONE animation frame, and the draw in that frame uses the camera in force
// then, after which the patched draw calls kcAfterDraw. A frame runs only when a
// test delivers it, and callbacks run in the order they were asked for.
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

type Camera = { k: number; x: number; y: number }
const cosmos = vi.hoisted(() => {
  const instances: FakeGraph[] = []
  class FakeGraph {
    config: Record<string, unknown>
    positions = new Float32Array()
    ready = Promise.resolve()
    constructor(_el: HTMLElement, config: Record<string, unknown>) { this.config = { ...config }; instances.push(this) }
    setPointPositions(p: Float32Array) { this.positions = p; this.requestRender() }
    setPointColors() {}
    setPointSizes() {}
    setPointShapes() {}
    setLinks() {}
    setLinkColors() {}
    setLinkWidths() {}
    setPointActivity() {}
    setPointImageIndices() {}
    setPointImageSizes() {}
    renderOneFrame() { this.drawFrame() }
    setConfigPartial(c: Record<string, unknown>) { Object.assign(this.config, c) }
    render() { this.requestRender() }
    /** The camera handed over last: cosmos.gl's store.transform, which the next draw reads. */
    view: Camera = { k: 0, x: 0, y: 0 }
    /** Every camera handed over, in order. */
    sets: Camera[] = []
    setViewTransform(t: Camera) { this.view = t; this.sets.push(t); this.requestRender() }
    /** As cosmos.gl's syncScreenSize does after a canvas resize: it moves its own camera. */
    recentre(dx: number) { this.view = { ...this.view, x: this.view.x + dx }; this.requestRender() }
    /** A held draw (a GPU read pending): no frame is drawn until it is released. */
    held = false
    release() { this.held = false; this.requestRender() }
    /** Every draw: the camera it used, then whatever the test reads right after kcAfterDraw. */
    draws: Camera[] = []
    onDraw: ((drawn: Camera) => void) | null = null
    raf = 0
    requestRender() { if (!this.raf && !this.held) this.raf = requestAnimationFrame(() => { this.raf = 0; this.drawFrame() }) }
    drawFrame() {
      const drawn = { ...this.view }
      this.draws.push(drawn)
      ;(this.config.kcAfterDraw as (() => void) | undefined)?.()
      this.onDraw?.(drawn)
    }
    zoomInstance = { behavior: { filter() {} } }
    destroy() { cancelAnimationFrame(this.raf) }
  }
  return { instances, FakeGraph }
})
type FakeGraph = InstanceType<typeof cosmos.FakeGraph>
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))
vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn(), memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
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
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const node = (id: string, kind: 'episode' | 'fact' | 'lesson', x: number, y: number) => ({
  id, kind, x, y, cluster: 0, weight: 1, label: `${id} text`, ref: `${id.padEnd(10, '0')}`.slice(0, 10),
  record: { kind: kind === 'lesson' ? 'directive' : kind, id },
})
const NODES = [node('aa', 'fact', -50, 0), node('bb', 'lesson', 50, 0), node('cc', 'episode', 0, 40)]
const OVERVIEW = {
  status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r: 60, count: 3, label: 'topic' }],
  totals: { fact: 1, lesson: 1, episode: 1 }, bounds: [-60, -60, 60, 60],
}
const LAZY_INIT = { timeout: 5000 }

beforeEach(() => {
  vi.clearAllMocks()
  cosmos.instances.length = 0
  motion.reduced = false
  vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
  vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 0 } as never)
  vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [], total: 0, has_more: false } as never)
  vi.mocked(api.memoryRecordHistory).mockResolvedValue({ entries: [], has_more: false, current_revision: 1 } as never)
})

/** The tab zoomed in one step on its three memories, which stay on screen, at rest with their names
 *  placed, and a clock the test owns. Zoomed in further, no memory is on screen and the topic gets no
 *  name: a topic name stands on one of its memories on screen. */
async function atRest() {
  const client = graphClient()
  render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
  await waitFor(() => expect(cosmos.instances.at(-1)?.positions.length).toBe(NODES.length * 2), LAZY_INIT)
  const g = cosmos.instances.at(-1)!
  const canvas = screen.getByTestId('memory-graph-canvas')
  for (let i = 0; i < 1; i++) {
    const k = g.view.k
    fireEvent.keyDown(canvas, { key: '+' })
    await waitFor(() => expect(g.view.k).toBeGreaterThan(k))
  }
  const layer = screen.getByTestId('memory-graph-labels')
  const names = () => ([...layer.children] as HTMLElement[]).filter(el => el.style.filter !== 'opacity(0)')
  // The last zoom's settle places the names, on the real clock, before the test takes it.
  await waitFor(() => expect(names().length).toBeGreaterThan(0), LAZY_INIT)
  const start = performance.now()
  animationFrames.takeControl()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  // A whole-millisecond start keeps every frame time exact, so a PAINT_MS step between frames is never 99.999 ms.
  vi.advanceTimersByTime(Math.ceil(start) + 1000)
  onTestFinished(() => { vi.useRealTimers(); animationFrames.release(); client.clear() })
  const frame = async () => { await act(async () => { vi.advanceTimersByTime(16); animationFrames.step(performance.now()) }) }
  const settle = async () => { await act(async () => { vi.advanceTimersByTime(125); animationFrames.step(performance.now()) }) }
  // The zoom's flight ends and the names are placed before a finger lands.
  for (let i = 0; i < 60; i++) await frame()
  await settle()
  for (let i = 0; i < 10; i++) await frame()
  expect(names().length).toBeGreaterThan(0)
  return { g, canvas, frame, settle, names, rest: { ...g.view } }
}
const finger = (type: string, target: EventTarget, x: number, y: number) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y })
  Object.assign(event, { pointerId: 7, pointerType: 'touch' })
  act(() => { target.dispatchEvent(event) })
}
const shift = (el: HTMLElement) => el.style.translate.split(' ').map(v => parseFloat(v) || 0)
/** Each shown name's shift right after a draw, against the shift of the camera that draw used. */
function watch(g: FakeGraph, names: () => HTMLElement[], rest: Camera) {
  // A settle keeps the names already shown, so a name at rest can still ride the camera it was
  // placed under: each name's shift is counted from its own shift at rest.
  const atRest = new Map(names().map(el => [el, shift(el)]))
  const seen: { drawn: Camera; off: number[]; raw: number[]; el: HTMLElement }[] = []
  g.onDraw = drawn => {
    for (const el of names()) {
      const [x, y] = shift(el), [x0, y0] = atRest.get(el) ?? [0, 0]
      seen.push({ drawn, el, raw: [x, y], off: [x - x0 - (drawn.x - rest.x), y - y0 - (drawn.y - rest.y)] })
    }
  }
  return seen
}

describe('names and marks during a drag', () => {
  it('places every name from the camera its draw used, in every frame of a one-finger pan', async () => {
    const { g, canvas, frame, names, rest } = await atRest()
    const seen = watch(g, names, rest)
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 8; i++) { finger('pointermove', window, 300 - 9 * i, 200 + 4 * i); await frame() }
    finger('pointerup', window, 228, 232)
    expect(seen.length).toBeGreaterThan(0)
    for (const s of seen) { expect(s.off[0]).toBeCloseTo(0, 5); expect(s.off[1]).toBeCloseTo(0, 5) }
    expect(Math.hypot(g.draws.at(-1)!.x - rest.x, g.draws.at(-1)!.y - rest.y)).toBeGreaterThan(40)
  })

  it('draws each move in the frame it arrives, not one frame later', async () => {
    const { g, canvas, frame } = await atRest()
    finger('pointerdown', canvas, 300, 200)
    const start = { ...g.draws.at(-1)! }
    for (let i = 1; i <= 6; i++) {
      finger('pointermove', window, 300 - 10 * i, 200)
      const before = g.draws.length
      await frame()
      // The frame of a move draws once, with the marks moved as far as the finger.
      expect(g.draws.length).toBe(before + 1)
      expect(g.draws.at(-1)!.x).toBeCloseTo(start.x - 10 * i, 5)
      expect(g.draws.at(-1)!.y).toBeCloseTo(start.y, 5)
      expect(g.draws.at(-1)!.k).toBe(start.k)
    }
    finger('pointerup', window, 240, 200)
  })

  it('keeps a name on the drawn camera when the view jumps between a move and its draw', async () => {
    motion.reduced = true
    const { g, canvas, frame, names, rest } = await atRest()
    finger('pointerdown', canvas, 300, 200)
    finger('pointermove', window, 280, 200)
    // The move asked for a draw; a reduced-motion zoom jumps the view before it runs.
    const panned = { ...g.view }
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    const seen = watch(g, names, rest)
    await frame()
    finger('pointerup', window, 280, 200)
    // That frame drew the panned camera, while the tab's view already held the zoom.
    expect(g.draws).toContainEqual(panned)
    const first = seen.filter(s => s.drawn.k === rest.k)
    expect(first.length).toBeGreaterThan(0)
    for (const s of first) { expect(s.off[0]).toBeCloseTo(0, 5); expect(s.off[1]).toBeCloseTo(0, 5) }
  })

  it('draws a wheel zoom in the frame it arrives, with the names on it', async () => {
    const { g, canvas, frame, names, rest } = await atRest()
    const seen = watch(g, names, rest)
    for (let i = 0; i < 4; i++) {
      const before = g.draws.length, k = g.draws.at(-1)!.k
      // A pinch on a trackpad arrives as a wheel with the Ctrl key held (jsdom's WheelEvent
      // drops the mouse fields from its init, so they are set on the event).
      const e = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: 20 })
      for (const [key, value] of [['ctrlKey', true], ['clientX', 300], ['clientY', 200]] as const) Object.defineProperty(e, key, { value })
      act(() => { canvas.dispatchEvent(e) })
      await frame()
      expect(g.draws.length).toBe(before + 1)
      expect(g.draws.at(-1)!.k).toBeLessThan(k)
    }
    // After each zoom's draw a memory's title keeps its screen gap from where that draw puts
    // the memory: cosmos.gl's transform x = w/2 - k*cx + k*2048 - k*w/2 (y likewise, flipped)
    // on the 800 x 420 canvas jsdom gives the tab.
    expect(new Set(seen.map(r => r.drawn.k)).size).toBe(4)
    const mark = (r: typeof seen[number]) => {
      const n = NODES.find(m => r.el.textContent!.startsWith(m.id))!
      const { k, x, y } = r.drawn, cx = (400 + k * 2048 - k * 400 - x) / k, cy = (y - 210 + k * 2048 + k * 210) / k
      return [400 + (n.x - cx) * k, 210 - (n.y - cy) * k]
    }
    const titles = seen.filter(r => NODES.some(m => r.el.textContent!.startsWith(m.id)))
    expect(titles.length).toBeGreaterThan(4)
    const gap = new Map<HTMLElement, number[]>()
    for (const r of titles) {
      const [mx, my] = mark(r), at = [parseFloat(r.el.style.left) + r.raw[0] - mx, parseFloat(r.el.style.top) + r.raw[1] - my]
      const was = gap.get(r.el) ?? at
      gap.set(r.el, was)
      expect(at[0]).toBeCloseTo(was[0], 3)
      expect(at[1]).toBeCloseTo(was[1], 3)
    }
  })

  it('keeps a name placed while the canvas holds its draw on the picture the canvas shows', async () => {
    const { g, canvas, frame, settle, names } = await atRest()
    const shown = { ...g.draws.at(-1)! }
    g.held = true
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 4; i++) { finger('pointermove', window, 300 - 15 * i, 200); await frame() }
    finger('pointerup', window, 240, 200)
    await frame()
    await settle()
    for (let i = 0; i < 6; i++) await frame()
    // The canvas still shows the camera before the pan; the hand asked for one 60 px on.
    expect(g.draws.at(-1)).toEqual(shown)
    expect(g.view.x - shown.x).toBeCloseTo(-60, 5)
    const placed = names()
    expect(placed.length).toBeGreaterThan(0)
    for (const el of placed) expect(shift(el)[0]).toBeCloseTo(shown.x - g.view.x, 5)
    g.release()
    await frame()
    for (const el of names()) expect(shift(el)[0]).toBeCloseTo(0, 5)
  })

  it('hands the same camera over again, so it puts back a camera cosmos.gl moved itself', async () => {
    const { g, canvas, frame } = await atRest()
    finger('pointerdown', canvas, 300, 200)
    finger('pointermove', window, 280, 200)
    const asked = { ...g.view }
    await frame()
    // The move went over at the input, and the frame's own view sync hands it again.
    expect(g.sets.filter(c => c.x === asked.x && c.y === asked.y && c.k === asked.k).length).toBeGreaterThanOrEqual(2)
    g.recentre(12)
    finger('pointerup', window, 280, 200)
    for (let i = 0; i < 3; i++) await frame()
    expect(g.view).toEqual(asked)
    expect(g.draws.at(-1)).toEqual(asked)
  })

  it('guard: the settle still places the names on their marks after a pan, at rest', async () => {
    const { g, canvas, frame, settle, names } = await atRest()
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 4; i++) { finger('pointermove', window, 300 - 20 * i, 200); await frame() }
    finger('pointerup', window, 220, 200)
    await frame()
    await settle()
    for (let i = 0; i < 10; i++) await frame()
    const placed = names()
    expect(placed.length).toBeGreaterThan(0)
    for (const el of placed) for (const v of shift(el)) expect(v).toBeCloseTo(0, 5)
    // At rest the canvas shows the camera the hand left.
    expect(g.draws.at(-1)).toEqual(g.view)
  })
})
