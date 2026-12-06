/**
 * The memory graph while the server catches its layout up, and while the first
 * open reads the memories: each wait shows a real stage with real counts in the
 * strings the build already uses, and nothing on an open page moves when a
 * catch-up ends; Refresh waits for it and swaps once.
 *
 * No IndexedDB here: the browser's store answers nothing, so the first read runs.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', () => ({ api: { memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn() } }))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'
import { ApiError } from '../api/apiError'
import { REFRESH_WAIT_MS, namesFor, readPicture } from '../pages/overview/memoryGraph/graphPicture'
import { __resetGraphPicturesForTests, useGraphPicture } from '../pages/overview/memoryGraph/useGraphPicture'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const gid = (i: number) => `m${i.toString(16).padStart(16, '0')}`
const A = gid(1), B = gid(2)
const NODE = (id: string, x: number) => ({ id, kind: 'fact', x, y: 0, cluster: 0, weight: 1, label: `${id} text`, ref: id, record: { kind: 'fact', id } })
const OVERVIEW = { status: 'ready', layout: 'B1.0', revision: 'R1', clusters: [{ id: 0, x: 0, y: 0, r: 1, count: 2, label: 'topic' }], totals: { fact: 2 }, bounds: [-1, -1, 1, 1] }
const page = (nodes: unknown[], cursor: string | null = null) => ({ status: 'ready', layout: 'B1.0', nodes, cursor })
/** Longer than the one-second polls these waits make. */
const SLOW = { timeout: 5000 }

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

const stage = (r: { current: ReturnType<typeof useGraphPicture> }) => r.current.steps?.stages.map(s => `${s.label} | ${s.count ?? ''}`)

// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => {
  __resetGraphPicturesForTests()
  vi.clearAllMocks()
})
// A test whose awaits run on fake timers never leaves them to the next one.
afterEach(() => { vi.useRealTimers() })

describe('the graph while it waits', () => {
  it('a first open reads the memories with their count: memories read of the store total', async () => {
    let second!: (v: unknown) => void
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes)
      .mockResolvedValueOnce(page([NODE(A, 0)], 'c1') as never)
      .mockReturnValueOnce(new Promise(r => { second = r }) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(stage(result)).toEqual(['Reading memories | 1 of 2']))
    expect(result.current.refreshing).toBe(true)
    await act(async () => { second(page([NODE(B, 0.5)])) })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(result.current.steps).toBeNull()
  })

  it('a catch-up over the drawn picture shows its counts beside the age, and its end moves nothing', async () => {
    const catching = { ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], label: null }], catchup: { done: 10, total: 40 } }
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockResolvedValueOnce({ ...catching, catchup: { done: 30, total: 40 } } as never)
      .mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    // The first read took the file as it was: it did not wait for the catch-up.
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    const drawn = result.current.picture
    expect(result.current.refreshing).toBe(false)
    expect(stage(result)).toEqual(['Laying out 40 memories | 10 of 40'])
    // The phone's title row has room for no word: the two numbers alone.
    expect(result.current.steps?.stages[0].brief).toBe('10 / 40')
    expect(result.current.bar).toBe(0.25)
    await waitFor(() => expect(stage(result)).toEqual(['Laying out 40 memories | 30 of 40']), SLOW)
    await waitFor(() => expect(result.current.steps).toBeNull(), SLOW)
    // Nothing moved and nothing was read again: the same picture, now with its names.
    expect(result.current.picture).toBe(drawn)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
    expect(result.current.overview?.clusters?.[0].label).toBe('topic')
    expect(result.current.bar).toBeNull()
  })

  it('a progress poll that names a newer build makes Refresh due', async () => {
    const catching = { ...OVERVIEW, catchup: { done: 10, total: 40 } }
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockResolvedValue({ ...OVERVIEW, layout: 'B2.0' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    expect(result.current.due).toBe(false)
    await waitFor(() => expect(result.current.due).toBe(true), SLOW)
  })

  it.each([undefined, 'changed', 'B1.7'])('a reply naming %s does not make Refresh due', async layout => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    act(() => result.current.noteLayout(layout))
    expect(result.current.due).toBe(false)
    act(() => result.current.noteLayout('B2.0'))
    expect(result.current.due).toBe(true)
  })

  it('a failed progress poll is asked again, so the count does not stay after the work ended', async () => {
    const catching = { ...OVERVIEW, catchup: { done: 10, total: 40 } }
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockRejectedValueOnce(new Error('network') as never)
      .mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(stage(result)).toEqual(['Laying out 40 memories | 10 of 40']))
    await waitFor(() => expect(result.current.steps).toBeNull(), SLOW)
    // Each progress poll asks the server for no catch-up of its own.
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.slice(1).every(c => c[1]?.poll === true)).toBe(true)
  })

  it('drops a progress poll asked before a forget, names and all, and polls again', async () => {
    const catching = { ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], label: null }], catchup: { done: 10, total: 40 } }
    let answer!: (v: unknown) => void
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockReturnValueOnce(new Promise(r => { answer = r }) as never)
      .mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(2), SLOW)
    act(() => result.current.forget(A))
    // The poll was asked before the forget: its topic name may be the forgotten words.
    await act(async () => { answer({ ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], label: `${A} text` }] }) })
    expect(result.current.overview?.clusters?.[0].label).not.toBe(`${A} text`)
    expect(stage(result)).toEqual(['Laying out 40 memories | 10 of 40'])
    // Asked again, the poll takes the names that answer carries.
    await waitFor(() => expect(result.current.overview?.clusters?.[0].label).toBe('topic'), SLOW)
    expect(vi.mocked(api.memoryGraphOverview).mock.calls[2][1]?.poll).toBe(true)
  })

  it('drops a progress poll asked before a gone check the server cannot answer: its names land on no picture', async () => {
    const catching = { ...OVERVIEW, gone_at: 'G1', clusters: [{ ...OVERVIEW.clusters[0], label: null }], catchup: { done: 10, total: 40 } }
    let answer!: (v: unknown) => void
    let polls = 0
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { goneSince?: string; poll?: boolean }) => {
      if (o?.goneSince) return Promise.resolve({ ...catching, gone: null })
      if (o?.poll) { polls++; return polls === 1 ? new Promise(r => { answer = r }) : new Promise(() => {}) }
      return Promise.resolve(catching)
    }) as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    await waitFor(() => expect(polls).toBe(1), SLOW)
    await act(async () => { expect(await result.current.checkGone()).toBeNull() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    await act(async () => { answer({ ...OVERVIEW, gone_at: 'G1', clusters: [{ ...OVERVIEW.clusters[0], label: 'words from before the check' }] }) })
    expect(result.current.overview?.clusters?.[0].label).not.toBe('words from before the check')
  })

  it('Refresh waits for the catch-up with its counts and swaps once when it is done', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    const drawn = result.current.picture
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce({ ...OVERVIEW, catchup: { done: 1, total: 4 } } as never)
      .mockResolvedValueOnce({ ...OVERVIEW, catchup: { done: 3, total: 4 } } as never)
      .mockResolvedValue({ ...OVERVIEW, revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0.25), NODE(B, 0.75)]) as never)
    act(() => result.current.refresh({ reconcile: true }))
    await waitFor(() => expect(stage(result)).toEqual(['Laying out 4 memories | 1 of 4']))
    expect(result.current.refreshing).toBe(true)
    expect(result.current.picture).toBe(drawn)
    await waitFor(() => expect(stage(result)).toEqual(['Laying out 4 memories | 3 of 4']), SLOW)
    expect(result.current.picture).toBe(drawn)
    await waitFor(() => expect(result.current.picture).not.toBe(drawn), SLOW)
    // One read of the dots after the catch-up, one swap.
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(2)
    expect(Array.from(result.current.picture!.xs)).toEqual([0.25, 0.75])
    expect(vi.mocked(api.memoryGraphOverview).mock.calls[1]).toEqual(['s', { reconcile: true }])
  })

  it('Refresh asks a lost catch-up poll again and swaps once, with no failure shown', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    const drawn = result.current.picture
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce({ ...OVERVIEW, catchup: { done: 1, total: 4 } } as never)
      .mockRejectedValueOnce(new Error('network') as never)
      .mockResolvedValue({ ...OVERVIEW, revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0.25), NODE(B, 0.75)]) as never)
    act(() => result.current.refresh({ reconcile: true }))
    await waitFor(() => expect(result.current.picture).not.toBe(drawn), SLOW)
    expect(result.current.error).toBeNull()
    expect(Array.from(result.current.picture!.xs)).toEqual([0.25, 0.75])
    // The lost poll and the one after it both asked for no pass of their own.
    expect(vi.mocked(api.memoryGraphOverview).mock.calls.slice(2).every(c => c[1]?.poll === true)).toBe(true)
  })

  it('Refresh takes a 503 on its catch-up poll as the answer, not a lost one', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    const drawn = result.current.picture
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce({ ...OVERVIEW, catchup: { done: 1, total: 4 } } as never)
      .mockRejectedValue(new ApiError(503, 'not served') as never)
    act(() => result.current.refresh({ reconcile: true }))
    await waitFor(() => expect(result.current.error).toBeInstanceOf(ApiError), SLOW)
    // One ask for the catch-up, one poll that answered 503: no poll after it.
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(3)
    expect(result.current.picture).toBe(drawn)
  })

  it('a background catch-up that failed keeps the picture with no notice, and is asked again quietly, three times a minute apart', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, catchup: { failed: true } } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    for (let i = 0; i < 50 && !result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    const drawn = result.current.picture
    expect(drawn?.ids).toEqual([A, B])
    expect(result.current.error).toBeNull()
    const asks = () => vi.mocked(api.memoryGraphOverview).mock.calls.length
    const first = asks()
    for (let n = 1; n <= 4; n++) await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(asks()).toBe(first + 3)
    expect(result.current.error).toBeNull()
    expect(result.current.picture).toBe(drawn)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('a Refresh that meets a failed catch-up keeps the picture and shows the failure', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture?.ids).toEqual([A, B]))
    const drawn = result.current.picture
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, catchup: { failed: true } } as never)
    act(() => result.current.refresh({ reconcile: true }))
    await waitFor(() => expect(result.current.error).not.toBeNull())
    expect(result.current.picture).toBe(drawn)
    expect(api.memoryGraphNodes).toHaveBeenCalledTimes(1)
  })

  it('Refresh waits for the pass that covers it, by number, even while no catch-up is reported', async () => {
    // Another reader's pass ended just before; the one that covers Refresh is next.
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce({ ...OVERVIEW, pass_asked: 3, pass_done: 2 } as never)
      .mockResolvedValueOnce({ ...OVERVIEW, pass_done: 2 } as never)
      .mockResolvedValueOnce({ ...OVERVIEW, pass_done: 2, catchup: { done: 0, total: null } } as never)
      .mockResolvedValue({ ...OVERVIEW, pass_done: 4, revision: 'R2' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const waits: number[] = []
    const read = await readPicture('s', { reconcile: true, wait: async ms => { waits.push(ms) } })
    // Three polls past the forced ask, then the read of the dots.
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(4)
    expect(vi.mocked(api.memoryGraphOverview).mock.invocationCallOrder[3])
      .toBeLessThan(vi.mocked(api.memoryGraphNodes).mock.invocationCallOrder[0])
    expect(read.overview.revision).toBe('R2')
    expect(waits).toEqual([1000, 1000, 1000])
  })

  it('Refresh stops waiting at its one bound, says so in the console, and reads the layout as it is', async () => {
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce({ ...OVERVIEW, pass_asked: 7, pass_done: 6 } as never)
      .mockResolvedValue({ ...OVERVIEW, pass_done: 6, catchup: { done: 1, total: 4 } } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    let clock = 0
    const read = await readPicture('s', {
      reconcile: true, now: () => clock, wait: async ms => { clock += ms },
    })
    expect(clock).toBe(REFRESH_WAIT_MS)
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1 + REFRESH_WAIT_MS / 1000)
    expect(warn).toHaveBeenCalledTimes(1)
    expect(read.picture.ids).toEqual([A, B])
    expect(read.gaveUp).toBe(true)
    warn.mockRestore()
  })

  it('a Refresh that gave up waiting swaps the picture but keeps its age; one that was covered sets it', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      let clock = 1000
      vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
      const { result } = renderHook(() => useGraphPicture('s', { now: () => clock }), { wrapper: wrapper() })
      for (let i = 0; i < 50 && !result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(result.current.picture?.savedAt).toBe(1000)
      const swapped = async (from: unknown) => {
        for (let i = 0; i < 80 && result.current.picture === from; i++) {
          clock += 1000
          await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
        }
      }
      // The pass that covers it never ends: the read stops at its bound.
      vi.mocked(api.memoryGraphOverview)
        .mockResolvedValueOnce({ ...OVERVIEW, pass_asked: 7, pass_done: 6 } as never)
        .mockResolvedValue({ ...OVERVIEW, pass_done: 6, catchup: { done: 1, total: 4 } } as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0.25), NODE(B, 0.75)]) as never)
      let drawn = result.current.picture
      act(() => result.current.refresh({ reconcile: true }))
      await swapped(drawn)
      expect(Array.from(result.current.picture!.xs)).toEqual([0.25, 0.75])
      expect(result.current.picture?.savedAt).toBe(1000)
      // A Refresh whose pass ended: the age is when it was read.
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, pass_asked: 8, pass_done: 8 } as never)
      drawn = result.current.picture
      const at = clock
      act(() => result.current.refresh({ reconcile: true }))
      await swapped(drawn)
      expect(result.current.picture!.savedAt).toBeGreaterThanOrEqual(at)
    } finally {
      warn.mockRestore()
      vi.useRealTimers()
    }
  })

  it('after a timed read that gave up waiting, the next 10-minute re-read still comes, timed from when that read ended', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      let clock = 1000
      vi.mocked(api.memoryGraphOverview).mockResolvedValue(OVERVIEW as never)
      vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
      // One clock for every render, as the tab has (Date.now).
      const now = () => clock
      const { result } = renderHook(() => useGraphPicture('s', { now, every: 600_000 }), { wrapper: wrapper() })
      for (let i = 0; i < 50 && !result.current.picture; i++) await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      // The timed read comes due; the pass that covers it never ends, so it stops at
      // its bound and keeps the drawn picture's age.
      vi.mocked(api.memoryGraphOverview)
        .mockResolvedValueOnce({ ...OVERVIEW, pass_asked: 7, pass_done: 6 } as never)
        .mockResolvedValue({ ...OVERVIEW, pass_done: 6, catchup: { done: 1, total: 4 } } as never)
      const drawn = result.current.picture
      clock = 1000 + 600_001
      await act(async () => { await vi.advanceTimersByTimeAsync(600_001) })
      for (let i = 0; i < 80 && result.current.picture === drawn; i++) {
        clock += 1000
        await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
      }
      expect(result.current.picture).not.toBe(drawn)
      expect(result.current.picture?.savedAt).toBe(1000)
      const ended = clock
      const reconciles = () => vi.mocked(api.memoryGraphOverview).mock.calls.filter(c => (c[1] as { reconcile?: boolean } | undefined)?.reconcile).length
      const before = reconciles()
      vi.mocked(api.memoryGraphOverview).mockResolvedValue({ ...OVERVIEW, pass_asked: 9, pass_done: 9 } as never)
      // Ten minutes after that read ended (not after the age it kept): the timed read starts.
      clock = ended + 600_001
      await act(async () => { await vi.advanceTimersByTimeAsync(600_001) })
      expect(reconciles()).toBe(before + 1)
    } finally {
      warn.mockRestore()
      vi.useRealTimers()
    }
  })

  it('a progress poll answered 503 is not asked again', async () => {
    const catching = { ...OVERVIEW, catchup: { done: 10, total: 40 } }
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockRejectedValue(new ApiError(503, 'not served') as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.error).toBeInstanceOf(ApiError), SLOW)
    const asked = vi.mocked(api.memoryGraphOverview).mock.calls.length
    // Past two of the one-second polls, on a clock the test moves.
    vi.useFakeTimers()
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(2500) })
    } finally {
      vi.useRealTimers()
    }
    expect(api.memoryGraphOverview).toHaveBeenCalledTimes(asked)
    expect(result.current.steps).toBeNull()
  }, 8000)

  it('a progress poll the server refuses stops, and the picture goes', async () => {
    const catching = { ...OVERVIEW, catchup: { done: 10, total: 40 } }
    const refusal = new ApiError(403, 'owner authorization required', '{"code":"owner_only"}')
    vi.mocked(api.memoryGraphOverview)
      .mockResolvedValueOnce(catching as never)
      .mockRejectedValue(refusal as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.error).toBe(refusal), SLOW)
    expect(result.current.picture).toBeNull()
    expect(result.current.steps).toBeNull()
  }, 8000)

  it('a refused progress poll also ends a Refresh read in flight: its late answer draws nothing', async () => {
    const catching = { ...OVERVIEW, catchup: { done: 10, total: 40 } }
    const refusal = new ApiError(403, 'owner authorization required', '{"code":"owner_only"}')
    vi.mocked(api.memoryGraphNodes).mockResolvedValueOnce(page([NODE(A, 0), NODE(B, 0.5)]) as never)
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce(catching as never)
    const { result } = renderHook(() => useGraphPicture('s'), { wrapper: wrapper() })
    await waitFor(() => expect(result.current.picture).not.toBeNull(), SLOW)
    // A Refresh whose tiles were answered before the refusal is still in flight.
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.memoryGraphNodes).mockReturnValue(new Promise(r => { answer = r }) as never)
    vi.mocked(api.memoryGraphOverview).mockImplementation(((_s: string, o?: { poll?: boolean }) => o?.poll ? Promise.reject(refusal) : Promise.resolve(OVERVIEW)) as never)
    act(() => { result.current.refresh() })
    await waitFor(() => expect(result.current.error).toBe(refusal), SLOW)
    await act(async () => { answer(page([NODE(A, 0), NODE(B, 0.5)])) })
    expect(result.current.picture).toBeNull()
    expect(result.current.error).toBe(refusal)
  }, 8000)

  it('an answer that names no topic is no topic named', () => {
    const p = { layout: 'B1.0' } as never
    expect(namesFor(p, { ...OVERVIEW, clusters: [{ ...OVERVIEW.clusters[0], label: null }] } as never)).toEqual(new Map())
    expect(namesFor(p, OVERVIEW as never)).toEqual(new Map([[0, 'topic']]))
  })
})
