import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

// The topic rounds under the dots, against a canvas that draws the way cosmos.gl does
// (the harness of MemoryGraphTab.dragSync.test.tsx): a camera or a render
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
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))
vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
  },
}))
const motion = vi.hoisted(() => ({ reduced: false }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => motion.reduced }))

import { api } from '../api/client'
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'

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
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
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
  vi.advanceTimersByTime(start + 1000)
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

describe('the topic rounds during a drag', () => {
  /** The 2D canvas under the WebGL one: where each round is drawn, in order. */
  function recordArcs() {
    const arcs: number[][] = []
    const ctx = { setTransform() {}, clearRect() {}, beginPath() {}, fill() {}, arc(...a: number[]) { arcs.push(a) }, globalAlpha: 1, fillStyle: '' }
    const real = HTMLCanvasElement.prototype.getContext
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, kind: string) {
      return this.dataset.testid === 'memory-graph-underlay' && kind === '2d' ? ctx : null
    } as never
    onTestFinished(() => { HTMLCanvasElement.prototype.getContext = real })
    return arcs
  }

  it('draws each round from the camera its draw used, in every frame of a one-finger pan', async () => {
    const arcs = recordArcs()
    const { g, canvas, frame, rest } = await atRest()
    const restArc = arcs.at(-1)!
    const seen: { drawn: Camera; at: number[] }[] = []
    g.onDraw = drawn => seen.push({ drawn, at: arcs.at(-1)! })
    finger('pointerdown', canvas, 300, 200)
    for (let i = 1; i <= 8; i++) { finger('pointermove', window, 300 - 9 * i, 200 + 4 * i); await frame() }
    finger('pointerup', window, 228, 232)
    expect(seen.length).toBeGreaterThan(0)
    // The topic's round moved exactly as far as the camera of the draw it went with.
    for (const s of seen) {
      expect(s.at[0] - restArc[0]).toBeCloseTo(s.drawn.x - rest.x, 5)
      expect(s.at[1] - restArc[1]).toBeCloseTo(s.drawn.y - rest.y, 5)
    }
    expect(Math.hypot(seen.at(-1)!.drawn.x - rest.x, seen.at(-1)!.drawn.y - rest.y)).toBeGreaterThan(40)
  })

  it('keeps a round on the drawn camera when the view jumps between a move and its draw', async () => {
    motion.reduced = true
    const arcs = recordArcs()
    const { g, canvas, frame } = await atRest()
    const before = { ...g.view }, beforeArc = arcs.at(-1)!
    const seen: { drawn: Camera; at: number[] }[] = []
    g.onDraw = drawn => seen.push({ drawn, at: arcs.at(-1)! })
    finger('pointerdown', canvas, 300, 200)
    finger('pointermove', window, 280, 200)
    const panned = { ...g.view }
    fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
    await frame()
    finger('pointerup', window, 280, 200)
    const first = seen.filter(s => s.drawn.k === panned.k && s.drawn.x === panned.x)
    expect(first.length).toBeGreaterThan(0)
    for (const s of first) {
      expect(s.at[0] - beforeArc[0]).toBeCloseTo(panned.x - before.x, 5)
      // Its size is the drawn zoom's, not the zoom the view already jumped to.
      expect(s.at[2]).toBeCloseTo(beforeArc[2], 5)
    }
  })
})
