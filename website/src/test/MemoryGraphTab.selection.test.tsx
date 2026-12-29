import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import tabSource from '../pages/overview/MemoryGraphTab.tsx?raw'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, beforeEach, describe, expect, it, vi } from 'vitest'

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
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'
import { MemoryJumpContext } from '../pages/overview/memoryPage/memoryJump'
/** A mouse draws a box only with the select switch on: press it unless it is on already. */
const armBox = () => { const b = screen.getByRole('button', { name: 'Select an area' }); if (b.getAttribute('aria-pressed') !== 'true') fireEvent.click(b) }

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
const pointer = (type: string, target: EventTarget, init: Record<string, unknown>) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
  Object.assign(event, { pointerId: 1, pointerType: 'mouse' })
  act(() => { target.dispatchEvent(event) })
}

beforeEach(() => {
  vi.clearAllMocks()
  cosmos.instances.length = 0
  motion.reduced = false
  cosmos.deviceFails = false
  vi.mocked(api.memoryGraphOverview).mockResolvedValue(overview() as never)
  vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: NODES, cursor: null } as never)
  vi.mocked(api.memoryGraphSearch).mockResolvedValue({ status: 'ready', layout: 'L1', matches: [], total: 0 } as never)
  // A count a test queued with ...Once and left unread goes with it.
  vi.mocked(api.memoryGraphSelect).mockReset()
  vi.mocked(api.memoryGraphSelect).mockResolvedValue({ status: 'ready', layout: 'L1', count: 0 } as never)
  vi.mocked(api.memoryRecords).mockResolvedValue({ entries: [RECORD], total: 1, has_more: false } as never)
  vi.mocked(api.memoryRecordHistory).mockResolvedValue({ entries: [], has_more: false, current_revision: 1 } as never)
  vi.mocked(api.memoryStores).mockResolvedValue({ stores: [STORE_ROW('member-a'), STORE_ROW('member-juniper')], active: 'default' } as never)
  const job = (over: object) => ({ job_id: 'f'.repeat(32), source_store: 'member-a', target_store: 'member-juniper', phase: 'running', state: 'copying', actions: ['undo'], reason: null, blocked: null, pair_busy: false, store_epoch: '', run: 1, seq: 1, revision: 1, version: 2, span: 4324, percent: 0, cutoff: false, checked: 0, copied: 0, existing: 0, kept_own: 0, deleted: 0, failed: 0, undo: { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 0 }, ...over })
  vi.mocked(api.memoryCopyJobStart).mockResolvedValue({ store: 'member-juniper', stale: false, job: job({}) } as never)
  vi.mocked(api.memoryCopyJobs).mockResolvedValue({ jobs: [], epoch: '' } as never)
  vi.mocked(api.memoryCopyJobsOutgoing).mockResolvedValue({ store: 'member-a', targets: [] } as never)
  vi.mocked(api.kirocrewAgents).mockResolvedValue({ agents: [] } as never)
})
const STORE_ROW = (name: string) => ({ name, is_default: false, lineage: 'crew', exists: true, semantic_count: 1, episodic_count: 0, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, memory_version: 2, owner_member: name.replace('member-', '') })
const RECORD = { kind: 'directive', id: 'bb', text: 'bb the whole lesson', revision: 'r1', source: 'manual' }

describe('the box selection: one clear, one writer', () => {
  it('drops a pending box count when search words change', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  it.each(['page', 'canvas'])('Escape on the %s drops a pending box count', async target => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 450, clientY: 300 })
    pointer('pointerup', window, { clientX: 450, clientY: 300 })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(target === 'page' ? document.body : canvas, { key: 'Escape' })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
  })

  /** A box drawn over a disc and let go: its count is asked. */
  const drawBox = (from = 10) => {
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: from, clientY: from })
    pointer('pointermove', window, { clientX: from + 440, clientY: from + 290 })
    pointer('pointerup', window, { clientX: from + 440, clientY: from + 290 })
  }
  // Every gesture that clears or replaces the selection: a count asked before it
  // and answered after it does not bring the selection back.
  const CLEARS: Record<string, () => void> = {
    'Escape on the page': () => { fireEvent.keyDown(document.body, { key: 'Escape' }) },
    'Escape on the canvas': () => { fireEvent.keyDown(screen.getByTestId('memory-graph-canvas'), { key: 'Escape' }) },
    'a click on empty canvas': () => {
      const canvas = screen.getByTestId('memory-graph-canvas')
      armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 400, clientY: 300 })
      pointer('pointerup', window, { clientX: 400, clientY: 300 })
    },
    'a change of kind': () => { fireEvent.click(screen.getByRole('radio', { name: /^Facts/ })) },
    'new search words': () => { fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zebra' } }) },
  }
  it.each(Object.keys(CLEARS))('after %s, a late count does not bring the selection back', async clear => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    renderTab()
    await drawn()
    drawBox()
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    act(() => { CLEARS[clear]() })
    await act(async () => { answer({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByText(/99 selected/)).toBeNull()
  })

  it('Escape mid-drag with nothing selected drops the box and turns the switch off, so the next drag pans', async () => {
    renderTab()
    await drawn()
    const canvas = screen.getByTestId('memory-graph-canvas')
    const toggle = screen.getByRole('button', { name: 'Select an area' })
    // The box layer arms after the switch's: Escape must still reach the switch first.
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 20, clientY: 20 })
    pointer('pointermove', window, { clientX: 460, clientY: 310 })
    expect(screen.getByTestId('memory-graph-box')).toBeTruthy()
    act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(toggle.getAttribute('aria-pressed')).toBe('false')
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    pointer('pointerup', window, { clientX: 460, clientY: 310 })
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
    // Selection mode is over: a fresh drag draws no box.
    pointer('pointerdown', canvas, { button: 0, clientX: 30, clientY: 30 })
    pointer('pointermove', window, { clientX: 300, clientY: 200 })
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    pointer('pointerup', window, { clientX: 300, clientY: 200 })
    expect(api.memoryGraphSelect).not.toHaveBeenCalled()
  })

  it('Escape that turns the switch off mid-drag drops the box, so its lift keeps the selection', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 7 } as never)
    renderTab()
    await drawn()
    drawBox()
    expect(await screen.findByText(/7 selected/)).toBeTruthy()
    const canvas = screen.getByTestId('memory-graph-canvas')
    armBox(); pointer('pointerdown', canvas, { button: 0, clientX: 20, clientY: 20 })
    pointer('pointermove', window, { clientX: 460, clientY: 310 })
    expect(screen.getByTestId('memory-graph-box')).toBeTruthy()
    act(() => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(screen.getByRole('button', { name: 'Select an area' }).getAttribute('aria-pressed')).toBe('false')
    expect(screen.queryByTestId('memory-graph-box')).toBeNull()
    pointer('pointerup', window, { clientX: 460, clientY: 310 })
    expect(api.memoryGraphSelect).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/7 selected/)).toBeTruthy()
  })

  it('a new box drops the count of the one before it', async () => {
    let first: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { first = r }) as never)
    renderTab()
    await drawn()
    drawBox()
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 5 } as never)
    drawBox(20)
    expect(await screen.findByText(/5 selected/)).toBeTruthy()
    await act(async () => { first({ status: 'ready', layout: 'L1', count: 99 }) })
    expect(screen.queryByText(/99 selected/)).toBeNull()
    expect(screen.getByText(/5 selected/)).toBeTruthy()
  })

  it('keeps Copy to off while a newer box is counted, and Copy to clears the selection it copies', async () => {
    vi.mocked(api.memoryGraphSelect).mockResolvedValueOnce({ status: 'ready', layout: 'L1', count: 7 } as never)
    renderTab()
    await drawn()
    drawBox()
    const status = (await screen.findByText(/7 selected/)).closest('[role="status"]') as HTMLElement
    let late: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphSelect).mockReturnValueOnce(new Promise(r => { late = r }) as never)
    drawBox(20)
    // The newer box dropped the old selection at its lift: while it is counted no Copy to
    // is on the page, so nothing can act on a count that is not in.
    expect(status.isConnected).toBe(false)
    expect(screen.queryByRole('button', { name: /^Copy to…/ })).toBeNull()
    await act(async () => { late({ status: 'ready', layout: 'L1', count: 5 }) })
    const now = (await screen.findByText(/5 selected/)).closest('[role="status"]') as HTMLElement
    fireEvent.pointerDown(within(now).getByRole('button', { name: /^Copy to…/ }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    fireEvent.click(await within(menu).findByRole('menuitem', { name: /juniper/ }))
    await waitFor(() => expect(api.memoryCopyJobStart).toHaveBeenCalled())
    // Copy to cleared the selection through the one clear: nothing is selected after it.
    await waitFor(() => expect(screen.queryByText(/5 selected/)).toBeNull())
  })

  it('closes the opened detail on a page event only through its one closer', () => {
    // A close written past `dropOpened` would skip the keep-while-editing rule and lose a typed draft.
    const closes = tabSource.split('\n').filter(line => /setOpened\((null|o =>)/.test(line)).map(line => line.trim())
    expect(closes).toEqual([
      'setOpened(o => (o && !editingRef.current && drops(o) ? null : o))',
      "useEscapeLayer(opened !== null, e => { if (escapeOwnedElsewhere(e, fullRef.current)) return 'yield'; setOpened(null) })",
      'onClose={() => { editingRef.current = false; setOpened(null) }} onEditing={open => { editingRef.current = open }}',
    ])
  })

  it('writes the selection only through its one writer and its one clear', () => {
    // A reply that set the selection elsewhere would skip the generation check.
    const writes = tabSource.split('\n').filter(line => line.includes('setPicked('))
    expect(writes.map(line => line.trim())).toEqual(['setPicked(pick)', 'setSelectPending(false); setPicked(null); setBox(null)'])
    expect(tabSource).toMatch(/const takeSelection = useCallback\(\(gen: number, pick: GraphPick \| null\) => \{\n    if \(!countIsCurrent\(gen\)\) return false\n    setSelectPending\(false\)\n    setPicked\(pick\)/)
    // One place compares a count's generation; the writer and the newer-placement wait ask it.
    expect(tabSource.match(/[!=]==\s*selectGen\.current|selectGen\.current\s*[!=]==/g)).toEqual(['=== selectGen.current'])
    expect(tabSource).toContain('const countIsCurrent = useCallback((gen: number) => gen === selectGen.current, [])')
    expect(tabSource).toMatch(/const clearSelection = useCallback\(\(\) => \{\n    cancelGesture.current\?\.\(\)\n    selectGen.current\+\+\n    setSelectPending\(false\); setPicked\(null\); setBox\(null\)/)
  })
})
