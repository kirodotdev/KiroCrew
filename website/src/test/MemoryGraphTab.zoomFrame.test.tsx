import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { graphClient } from './graphTestClient'
import { afterAll, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'

// What one frame of a zoom sends to cosmos.gl, with and without this repo's
// shader patch. A small stand-in for cosmos.gl records the calls; frames run
// only when a test delivers them.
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

const cosmos = vi.hoisted(() => {
  const instances: FakeGraph[] = []
  const state = { patched: true }
  class FakeGraph {
    config: Record<string, unknown>
    calls: string[] = []
    renders: (number | undefined)[] = []
    positions = new Float32Array()
    view = { k: 0, x: 0, y: 0 }
    ready = Promise.resolve()
    zoomInstance = { behavior: { filter() {} } }
    setLinkColorsNow?: (c: Float32Array) => boolean
    constructor(_el: HTMLElement, config: Record<string, unknown>) {
      this.config = { ...config }; instances.push(this)
      if (state.patched) this.setLinkColorsNow = () => { this.calls.push('linksNow'); return true }
    }
    setPointPositions(p: Float32Array) { this.positions = p }
    setPointColors() { this.calls.push('colors') }
    setPointSizes() { this.calls.push('sizes') }
    setPointShapes() {}
    setLinks() {}
    setLinkWidths() {}
    setLinkColors() { this.calls.push('links') }
    setPointActivity() { return true }
    renderOneFrame() {}
    setConfigPartial(c: Record<string, unknown>) { Object.assign(this.config, c); if ('pointSizeScale' in c) this.calls.push('scale') }
    render(_a?: number, duration?: number) {
      this.renders.push(duration); this.calls.push(`render ${duration}`)
      // The patched draw's hook: the tab shows its controls after the first frame of dots.
      ;(this.config.kcAfterDraw as (() => void) | undefined)?.()
    }
    setViewTransform(t: { k: number; x: number; y: number }) { this.view = t }
    destroy() {}
  }
  return { instances, FakeGraph, state }
})
type FakeGraph = InstanceType<typeof cosmos.FakeGraph>
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))
vi.mock('../api/client', () => ({ api: { memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn(), memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn() } }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => false }))
// jsdom reads every theme as dark; a test that needs the light canvas sets this.
const theme = vi.hoisted(() => ({ dark: true }))
vi.mock('../pages/overview/memoryGraph/graphColors', async importOriginal => {
  const real = await importOriginal<typeof import('../pages/overview/memoryGraph/graphColors')>()
  return { ...real, readGraphColors: () => ({ ...real.readGraphColors(), dark: theme.dark }) }
})

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { DARK_PEAK_INK, dotPxAt, viewInk, zoomFromFit } from '../pages/overview/memoryGraph/graphView'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const BOUNDS = [-60, -60, 60, 60]
const node = (id: string, kind: 'fact' | 'lesson' | 'episode', x: number, y: number) =>
  ({ id, kind, x, y, cluster: 0, weight: 1, label: id, ref: id, record: { kind: kind === 'lesson' ? 'directive' : kind, id } })
const NODES = [node('aa', 'fact', -50, 0), node('bb', 'lesson', 50, 0), node('cc', 'episode', 0, 40)]
const overview = (count: number, r = 60) => ({ status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r, count, label: 'topic' }], totals: { fact: count }, bounds: BOUNDS })
/** The dot size and ink at camera scale `k` on the test canvas (800 by 420). */
const scaleAt = (k: number, r: number, count: number) => {
  const zoom = zoomFromFit({ cx: 0, cy: 0, k }, { width: 800, height: 420 }, BOUNDS as never)
  const px = dotPxAt(zoom)
  return { px, ink: viewInk([{ r, count }], px, k, k / zoom) }
}
const inkOf = (g: FakeGraph) => (g.config.kcActivity as { ink: number }).ink

/** Draws the tab, waits for exactly `marks` marks, then takes the clock. */
async function open(count: number, r: number, marks: number, clusters?: object[]) {
  vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...overview(count, r), ...(clusters && { clusters }) } as never)
  render(<QueryClientProvider client={graphClient()}><MemoryGraphTab store="s" /></QueryClientProvider>)
  // The overview query, the dynamic graph import, the tile read and the timed swap all land first.
  await waitFor(() => expect(cosmos.instances.at(-1)?.positions.length).toBe(marks * 2), { timeout: 5000 })
  const g = cosmos.instances.at(-1)!
  const start = performance.now()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] })
  // A whole-millisecond start keeps every frame time exact, so a PAINT_MS step between frames is never 99.999 ms.
  vi.advanceTimersByTime(Math.ceil(start) + 1000)
  onTestFinished(() => { vi.useRealTimers() })
  const frame = async (ms = 16) => { await act(async () => { vi.advanceTimersByTime(ms); frames.step(performance.now()) }) }
  for (let i = 0; i < 20; i++) await frame()
  return { g, frame, press: (name: string) => fireEvent.click(screen.getByRole('button', { name })), canvas: screen.getByTestId('memory-graph-canvas') }
}

beforeEach(() => {
  dropKeptTiles()
  vi.clearAllMocks()
  cosmos.instances.length = 0
  cosmos.state.patched = true
  theme.dark = true
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
})

describe('one frame of a zoom', () => {
  it.each([true, false])('inks the dots for the canvas the theme draws on (dark %s)', async dark => {
    theme.dark = dark
    // Piled 2.5 deep at the fit; three steps in, the dots stand apart, where the two canvases differ.
    const r = Math.sqrt(0.3)
    const { g, frame, press } = await open(3, r, 3)
    for (let n = 0; n < 3; n++) { press('Zoom in'); for (let i = 0; i < 20; i++) await frame() }
    const zoom = zoomFromFit({ cx: 0, cy: 0, k: g.view.k }, { width: 800, height: 420 }, BOUNDS as never)
    const px = dotPxAt(zoom), fitK = g.view.k / zoom
    expect(zoom).toBeGreaterThan(3)
    expect(inkOf(g)).toBe(viewInk([{ r, count: 3 }], px, g.view.k, fitK, dark))
    expect(inkOf(g)).not.toBe(viewInk([{ r, count: 3 }], px, g.view.k, fitK, !dark))
  })

  it('inks from every topic of the overview, so a pan that changes the topics in view leaves the ink alone', async () => {
    // Three topics at the store's edges; the left one has more memories for its round than the others.
    // Rounds wide enough that the fit view's ink sits over the floor for the shared ink and on it for the left topic alone.
    const TOPICS = [{ id: 0, x: -50, y: 0, r: Math.sqrt(0.08), count: 3, label: 'a' }, { id: 1, x: 50, y: 0, r: Math.sqrt(0.08), count: 1, label: 'b' }, { id: 2, x: 0, y: 40, r: Math.sqrt(0.08), count: 1, label: 'c' }]
    // Each dot on its own topic's centre (dd in none), so no disc reaches past its round.
    const dots = [...NODES, node('dd', 'fact', 0, -40)].map((n, i) => ({ ...n, cluster: [0, 1, 2, 9][i] }))
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: dots, cursor: null } as never)
    const { g, frame, press, canvas } = await open(3, 60, 4, TOPICS)
    for (let n = 0; n < 4; n++) { press('Zoom in'); for (let i = 0; i < 20; i++) await frame() }
    const ink = inkOf(g), k = g.view.k
    // Panned from the middle to the left topic, which alone would ink the view lighter.
    for (let i = 0; i < 6; i++) { act(() => { canvas.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaX: -60, clientX: 400, clientY: 210 })) }); await frame() }
    expect(g.view.k).toBe(k)
    expect(g.view.x).not.toBe(0)
    expect(inkOf(g)).toBe(ink)
    press('Zoom in')
    for (let i = 0; i < 20; i++) {
      await frame()
      const zoom = zoomFromFit({ cx: 0, cy: 0, k: g.view.k }, { width: 800, height: 420 }, BOUNDS as never)
      const px = dotPxAt(zoom)
      expect(inkOf(g)).toBe(viewInk(TOPICS, px, g.view.k, g.view.k / zoom))
      expect(inkOf(g)).toBeLessThan(DARK_PEAK_INK)
      expect(inkOf(g)).toBeGreaterThan(0.18)
      expect(inkOf(g)).not.toBe(viewInk([TOPICS[0]], px, g.view.k, g.view.k / zoom))
    }
  })

  it('sends the links one colour buffer and renders nothing, over memories', async () => {
    const { g, frame, press } = await open(3, Math.sqrt(0.75), 3)
    press('Zoom in')
    for (let i = 0; i < 15; i++) {
      const k = g.view.k
      g.calls.length = 0
      await frame()
      if (g.view.k === k) continue
      expect(g.calls).toEqual(['scale', 'linksNow'])
      expect([g.config.pointSizeScale, inkOf(g), g.config.pointOpacity]).toEqual([...Object.values(scaleAt(g.view.k, Math.sqrt(0.75), 3)), 1])
    }
  })

  it('leaves the config alone on a frame whose dot size and ink do not change', async () => {
    // Out past the whole store in view the dots stay at their smallest, and a sparse topic at full ink.
    const { g, frame, press } = await open(3, 600, 3)
    g.calls.length = 0
    press('Zoom out')
    for (let i = 0; i < 15; i++) await frame()
    expect(g.calls.filter(c => c === 'scale' || c.startsWith('render'))).toEqual([])
    expect(g.calls).toContain('linksNow')
  })

  it('inks through pointOpacity and renders nothing on a zoom frame without the patch; the settle paints the links', async () => {
    cosmos.state.patched = false
    const { g, frame, press } = await open(3, Math.sqrt(0.75), 3)
    press('Zoom in')
    let moved = 0
    for (let i = 0; i < 15; i++) {
      const k = g.view.k
      g.calls.length = 0
      await frame()
      if (g.view.k === k) continue
      moved++
      // The links are staged for the settle; nothing renders while the camera moves.
      expect(g.calls.filter(c => c.startsWith('render') || c === 'colors')).toEqual([])
      expect(g.calls).toContain('links')
      expect(g.config.pointOpacity).toBe(scaleAt(g.view.k, Math.sqrt(0.75), 3).ink)
    }
    expect(moved).toBeGreaterThan(5)
    g.calls.length = 0
    for (let i = 0; i < 10; i++) await frame(50)
    expect(g.calls).toContain('render 0')
  })
})
