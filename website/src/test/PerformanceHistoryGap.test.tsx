import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen } from '@testing-library/react'
import { createRef, type MutableRefObject } from 'react'
import { focusManager } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import PerformanceTab from '../pages/system/PerformanceTab'
import type { PlaneState } from '../pages/SystemPage'

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as typeof ResizeObserver

const STATIC = {
  mem_used_gb: 8, mem_total_gb: 16, mem_free_gb: 8, disk_total_gb: 500, disk_free_gb: 250, net_rx_kbs: 10,
  net_tx_kbs: 5, hostname: 'test', os: 'linux', python: '3.12', cwd: '/tmp', arch: 'x86_64', cpu_count: 8,
  load_1m: 1, load_5m: 1, load_15m: 1, proc_cpu_pct: 1, proc_mem_mb: 200, thread_count: 10, ip: '127.0.0.1',
  mcp_total: 2,
}

/** The CPU reading the gateway gives on the next poll, and how long it takes to answer. */
let cpu = 0
let answerMs = 0
/** When each poll asked. */
const asked: number[] = []

vi.mock('../api/client', () => ({
  api: {
    system: () => {
      asked.push(Date.now())
      const body = { ...STATIC, cpu_pct: cpu }
      return answerMs > 0 ? new Promise(resolve => setTimeout(() => resolve(body), answerMs)) : Promise.resolve(body)
    },
  },
}))

type Sample = { at: number; cpu: number }

function Plane({ open, planeStateRef }: { open: boolean; planeStateRef: MutableRefObject<PlaneState> }) {
  return open ? <PerformanceTab planeStateRef={planeStateRef} /> : null
}

function newRef() {
  const ref = createRef<PlaneState>() as MutableRefObject<PlaneState>
  ref.current = {}
  return ref
}

async function tick(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
}

/** Mount with a plane state this test owns, and let the first poll land. */
async function mount(ref: MutableRefObject<PlaneState>) {
  // As the dashboard's own client (api/queryClient.ts): coming back to the tab
  // brings no focus refetch, so the next interval tick takes the sample.
  const view = renderWithProviders(<Plane open planeStateRef={ref} />, { queryDefaults: { staleTime: Infinity } })
  await tick(10)
  return view
}

/** Flip back to the plane: the interval restarts from the remount. */
async function reopen(view: Awaited<ReturnType<typeof mount>>, ref: MutableRefObject<PlaneState>) {
  view.rerender(<Plane open planeStateRef={ref} />)
  await tick(10)
}

/** Let `n` more polls land, one per 2 s refetch interval. */
async function polls(n: number) {
  for (let i = 0; i < n; i++) await tick(2000)
}

/** Hide the tab so that the next poll comes `ms` after the last one. */
async function gapOf(ms: number) {
  const last = asked[asked.length - 1]
  act(() => { focusManager.setFocused(false) })
  await tick(ms - 1000)
  act(() => { focusManager.setFocused(true) })
  await tick(1000)
  expect(asked[asked.length - 1] - last).toBe(ms)
}

const samples = (ref: MutableRefObject<PlaneState>) => (ref.current.performance?.history ?? []) as Sample[]

/** A trace as drawn: the top edge of its stroke band, one vertex per sample. */
function drawn(stroke: Element | null | undefined) {
  if (!stroke) return null
  const clip = (stroke as HTMLElement).style.clipPath
  return [...clip.matchAll(/(-?[\d.]+)% calc\((-?[\d.]+)% - /g)].map(m => ({ x: Number(m[1]), value: 100 - Number(m[2]) }))
}
const largeGraph = () => drawn(screen.queryByRole('img')?.children[1])
const cpuRailLine = () => drawn(screen.getByRole('radio', { name: /^CPU/ }).querySelector('[aria-hidden="true"] > div'))
const caption = () => screen.getByRole('img').getAttribute('aria-label')

describe('Performance graphs after time with no samples', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-01T09:00:00Z'))
    cpu = 0
    answerMs = 0
    asked.length = 0
  })
  afterEach(() => {
    focusManager.setFocused(undefined)
    vi.useRealTimers()
  })

  it('starts every graph from fresh samples after a gap of the window or more', async () => {
    const ref = newRef()
    cpu = 90
    await mount(ref)
    await polls(29)

    // react-query does not poll a hidden tab. A poll 58 s after the last one
    // goes on the buffer as on main; one 60 s after it starts a new one, and
    // nothing from before the gap is drawn beside the fresh reading.
    cpu = 7
    await gapOf(58_000)
    expect(samples(ref)).toHaveLength(30)
    expect(samples(ref)[29].cpu).toBe(7)
    cpu = 5
    await gapOf(60_000)
    expect(samples(ref).map(p => p.cpu)).toEqual([5])
    expect(screen.getByText('Collecting samples…')).toBeTruthy()
    expect(cpuRailLine()).toBeNull()

    await polls(1)
    expect(largeGraph()!.map(p => p.value)).toEqual([5, 5])
    expect(caption()).toBe('Full scale 100% · last 4s')
    expect(cpuRailLine()!.map(p => p.value)).toEqual([5, 5])
  })

  it('keeps every graph as on main after a gap shorter than the window', async () => {
    const ref = newRef()
    cpu = 10
    await mount(ref)
    for (let k = 1; k < 30; k++) { cpu = 10 + k; await polls(1) }

    act(() => { focusManager.setFocused(false) })
    await tick(20_000)
    cpu = 90
    act(() => { focusManager.setFocused(true) })
    await polls(1)

    // The new sample lands 22 s after the one before it: the buffer goes on as
    // on main, CPU 10 leaves it and 11..39 are drawn one interval apart.
    const kept = [...Array.from({ length: 29 }, (_, i) => 11 + i), 90]
    for (const line of [largeGraph()!, cpuRailLine()!]) {
      expect(line.map(p => p.value)).toEqual(kept)
      line.forEach((p, i) => expect(p.x).toBeCloseTo((i / 29) * 100, 1))
    }
    expect(caption()).toBe('Full scale 100% · last 60s')
  })

  it('keeps the samples across a plane flip shorter than the window, not a longer one', async () => {
    const ref = newRef()
    cpu = 30
    const view = await mount(ref)
    await polls(4)
    const before = samples(ref)

    view.rerender(<Plane open={false} planeStateRef={ref} />)
    await tick(20_000)
    await reopen(view, ref)
    await polls(1)
    expect(samples(ref).slice(0, 5)).toEqual(before)
    expect(samples(ref)).toHaveLength(6)
    expect(screen.queryByText('Collecting samples…')).toBeNull()

    view.rerender(<Plane open={false} planeStateRef={ref} />)
    await tick(2 * 60_000)
    await reopen(view, ref)
    await polls(1)
    expect(samples(ref)).toHaveLength(1)
    expect(screen.getByText('Collecting samples…')).toBeTruthy()
  })

  it('keeps a trace on screen when the clock steps back', async () => {
    const ref = newRef()
    cpu = 40
    await mount(ref)
    await polls(4)

    // Set back 3 s: the sample stamped after the new one goes, the rest stay.
    vi.setSystemTime(Date.now() - 3000)
    cpu = 50
    await polls(1)
    expect(largeGraph()!.map(p => p.value)).toEqual([40, 40, 40, 40, 50])
    expect(cpuRailLine()!.map(p => p.value)).toEqual([40, 40, 40, 40, 50])

    // Set back an hour: every buffered sample now reads as taken in the future,
    // and none of them may be drawn as the last minute. The next poll draws.
    vi.setSystemTime(Date.now() - 60 * 60_000)
    cpu = 60
    await polls(1)
    expect(samples(ref).map(p => p.cpu)).toEqual([60])
    await polls(1)
    expect(largeGraph()).toEqual([{ x: 0, value: 60 }, { x: 100, value: 60 }])
    expect(cpuRailLine()!.map(p => p.value)).toEqual([60, 60])
    expect(caption()).toBe('Full scale 100% · last 4s')
  })

  it('draws an unbroken run as on main', async () => {
    const ref = newRef()
    cpu = 0
    await mount(ref)
    for (let k = 1; k <= 30; k++) { cpu = k; await polls(1) }

    // 31 samples 2 s apart: the oldest leaves the 30-sample buffer as before.
    const values = Array.from({ length: 30 }, (_, i) => i + 1)
    for (const line of [largeGraph()!, cpuRailLine()!]) {
      expect(line.map(p => p.value)).toEqual(values)
      line.forEach((p, i) => expect(p.x).toBeCloseTo((i / 29) * 100, 1))
    }
    expect(caption()).toBe('Full scale 100% · last 60s')
  })

  it('keeps all 30 samples when each answer takes 300 ms', async () => {
    const ref = newRef()
    answerMs = 300
    cpu = 0
    await mount(ref)
    await tick(300)
    // react-query starts the next 2 s interval when an answer lands, so the
    // samples come 2.3 s apart and 30 of them span more than 60 s.
    for (let k = 1; k <= 30; k++) { cpu = k; await tick(2300) }

    const values = Array.from({ length: 30 }, (_, i) => i + 1)
    expect(samples(ref).map(p => p.cpu)).toEqual(values)
    for (const line of [largeGraph()!, cpuRailLine()!]) {
      expect(line.map(p => p.value)).toEqual(values)
      line.forEach((p, i) => expect(p.x).toBeCloseTo((i / 29) * 100, 1))
    }
    expect(caption()).toBe('Full scale 100% · last 60s')
  })
})
