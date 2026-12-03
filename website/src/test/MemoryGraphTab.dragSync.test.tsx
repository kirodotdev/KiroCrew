import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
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
    setViewTransform(t: Camera) { this.view = t; this.requestRender() }
    /** Every draw: the camera it used, then whatever the test reads right after kcAfterDraw. */
    draws: Camera[] = []
    onDraw: ((drawn: Camera) => void) | null = null
    raf = 0
    requestRender() { if (!this.raf) this.raf = requestAnimationFrame(() => { this.raf = 0; this.drawFrame() }) }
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

/** The tab zoomed in on its three memories, at rest with their names placed, and a clock the test owns. */
async function atRest() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
  await waitFor(() => expect(cosmos.instances.at(-1)?.positions.length).toBe(NODES.length * 2), LAZY_INIT)
  const g = cosmos.instances.at(-1)!
  const canvas = screen.getByTestId('memory-graph-canvas')
  for (let i = 0; i < 3; i++) {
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
const shift = (el: HTMLElement) => el.style.translate.split(' ').map(v => parseFloat(v) || 0)
/** Each shown name's shift right after a draw, against the shift of the camera that draw used. */
function watch(g: FakeGraph, names: () => HTMLElement[], rest: Camera) {
  const seen: { drawn: Camera; off: number[] }[] = []
  g.onDraw = drawn => { for (const el of names()) { const [x, y] = shift(el); seen.push({ drawn, off: [x - (drawn.x - rest.x), y - (drawn.y - rest.y)] }) } }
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
    for (let i = 1; i <= 6; i++) {
      finger('pointermove', window, 300 - 10 * i, 200)
      const asked = { ...g.view }
      const before = g.draws.length
      await frame()
      // The frame after a move draws once, with the camera that move asked for.
      expect(g.draws.length).toBe(before + 1)
      expect(g.draws.at(-1)).toEqual(asked)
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

  it('places the names again on their marks once the finger lifts and the view settles', async () => {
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
