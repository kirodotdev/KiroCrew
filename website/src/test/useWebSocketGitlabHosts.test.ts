/**
 * Regression: the WS `slots` frame carries the gateway's GitLab-hosts allowlist
 * generation, and the client uses it to invalidate its cached ['dashboardConfig']
 * query instead of polling.
 *
 * The trap this pins: the generation is PROCESS-local to the gateway. After a
 * restart it can hand out a number equal to the one this client last saw even
 * though the allowlist on disk changed — so comparing "changed?" across a
 * reconnect silently skips the refetch and the client keeps a stale allowlist
 * (self-hosted MR links stop being recognized). Each connection must therefore
 * treat its FIRST generation frame as unknown and refetch, then compare
 * normally within that connection.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()

  constructor() {
    WS_INSTANCES.push(this)
  }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  simulateMessage(data: object) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }
}

describe('useWebSocket GitLab allowlist invalidation', () => {
  let testStore: ReturnType<typeof createTestStore>
  let invalidated: unknown[][]
  let qc: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    invalidated = []
    testStore = createTestStore({})
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const realInvalidate = qc.invalidateQueries.bind(qc)
    qc.invalidateQueries = ((filters?: { queryKey?: unknown[] }) => {
      if (filters?.queryKey) invalidated.push(filters.queryKey)
      return realInvalidate(filters as never)
    }) as typeof qc.invalidateQueries
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children),
    )
  }

  const configInvalidations = () =>
    invalidated.filter(key => Array.isArray(key) && key[0] === 'dashboardConfig').length

  it('invalidates on the first generation frame of a connection', () => {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => { ws.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 3 }) })
    expect(configInvalidations()).toBe(1)

    // Same generation within the connection: no further refetch.
    act(() => { ws.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 3 }) })
    expect(configInvalidations()).toBe(1)

    // A real change within the connection does refetch.
    act(() => { ws.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 4 }) })
    expect(configInvalidations()).toBe(2)
  })

  it('invalidates after a reconnect even when the generation is unchanged', () => {
    vi.useFakeTimers()
    renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => { ws1.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 3 }) })
    expect(configInvalidations()).toBe(1)

    // Gateway restarts: same generation number, possibly a different allowlist.
    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    act(() => { vi.advanceTimersByTime(2000) })
    const ws2 = WS_INSTANCES[1]
    act(() => { ws2.simulateOpen() })
    act(() => { ws2.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 3 }) })

    expect(configInvalidations()).toBe(2)
  })

  // The governance ceiling rides the same frame with the same contract: the
  // config endpoint derives `social_share_enabled` from the ceiling, and a
  // centrally pushed policy swaps the ceiling mid-session, so the cached answer
  // must be dropped the moment the frame reports a new generation.
  it('invalidates on a governance-ceiling generation change within a connection', () => {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })
    expect(configInvalidations()).toBe(1)
    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })
    expect(configInvalidations()).toBe(1)
    // The fleet pushed a new ceiling: refetch, so a withdrawn Share entry disappears.
    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 2 }) })
    expect(configInvalidations()).toBe(2)
  })

  // The decision-model picker and the Decisions card read the ceiling through their
  // own queries; the provider read is kept forever, so without this a model the
  // administrator just allowed would stay greyed until a reload.
  it('re-reads the decision-model answers on a governance-ceiling generation change', () => {
    const decisionsInvalidations = (name: string) =>
      invalidated.filter(key => Array.isArray(key) && key[0] === name).length
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })
    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })
    expect(decisionsInvalidations('decisionsProvider')).toBe(1)
    expect(decisionsInvalidations('decisionsConsent')).toBe(1)
    act(() => { ws.simulateMessage({ type: 'slots', data: [], governanceGeneration: 2 }) })
    expect(decisionsInvalidations('decisionsProvider')).toBe(2)
    expect(decisionsInvalidations('decisionsConsent')).toBe(2)
  })

  it('treats the first governance generation of a reconnect as unknown', () => {
    vi.useFakeTimers()
    renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => { ws1.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })
    expect(configInvalidations()).toBe(1)

    // Gateway restarts with a new policy file: the counter restarts too, so an
    // equal number after a reconnect must still refetch.
    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    act(() => { vi.advanceTimersByTime(2000) })
    const ws2 = WS_INSTANCES[1]
    act(() => { ws2.simulateOpen() })
    act(() => { ws2.simulateMessage({ type: 'slots', data: [], governanceGeneration: 1 }) })

    expect(configInvalidations()).toBe(2)
  })

  // A `decisions` frame sent while the socket was down reached nobody. The first frame of
  // every connection carries the generation (`ws.py`, `slots_frame.py`), and it is taken as
  // unknown, so an open Decisions card reads both answers again whatever its number is.
  it('shows a Decisions consent another window changed while the socket was down', async () => {
    vi.useFakeTimers()
    let enabled = false
    const consent = vi.fn(async () => ({ enabled }))
    const provider = vi.fn(async () => ({ active: 'jev' }))
    renderHook(() => useWebSocket(), { wrapper })
    const seen: unknown[] = []
    const stop = [
      new QueryObserver(qc, { queryKey: ['decisionsConsent'], queryFn: consent, staleTime: Infinity }).subscribe(r => { seen.push(r.data) }),
      new QueryObserver(qc, { queryKey: ['decisionsProvider'], queryFn: provider, staleTime: Infinity }).subscribe(() => {}),
    ]
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => { ws1.simulateMessage({ type: 'slots', data: [], governanceGeneration: 7 }) })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(seen.at(-1)).toEqual({ enabled: false })
    const reads = [consent.mock.calls.length, provider.mock.calls.length]

    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    enabled = true
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const ws2 = WS_INSTANCES[1]
    act(() => { ws2.simulateOpen() })
    act(() => { ws2.simulateMessage({ type: 'slots', data: [], governanceGeneration: 7 }) })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(seen.at(-1)).toEqual({ enabled: true })
    expect([consent.mock.calls.length, provider.mock.calls.length]).toEqual(reads.map(n => n + 1))
    stop.forEach(end => end())
  })

  // Both generation arms, and the folder seed plus its generation, can ask for
  // the same key on one frame. Each invalidate cancels the refetch the previous
  // one started and sends another GET, so the frame must invalidate each key once.
  it('invalidates each key once when several arms of one frame ask for it', () => {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({
        type: 'slots', data: [], folders: [],
        foldersGeneration: 1, gitlabHostsGeneration: 3, governanceGeneration: 1,
      })
    })
    expect(configInvalidations()).toBe(1)
    expect(invalidated.filter(key => Array.isArray(key) && key[0] === 'chat-folders').length).toBe(1)
  })

  it('puts one refetch of GET /api/dashboard/config on the wire for such a frame', async () => {
    const dashboardConfig = vi.fn().mockResolvedValue({})
    renderHook(() => useWebSocket(), { wrapper })
    await act(async () => { await qc.fetchQuery({ queryKey: ['dashboardConfig'], queryFn: dashboardConfig }) })
    // An observer keeps the query active, as the shell's readers do.
    const unsubscribe = new QueryObserver(qc, {
      queryKey: ['dashboardConfig'], queryFn: dashboardConfig, staleTime: Infinity,
    }).subscribe(() => {})
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => { ws.simulateMessage({ type: 'slots', data: [], gitlabHostsGeneration: 3, governanceGeneration: 1 }) })
    await act(async () => { await Promise.resolve() })
    expect(dashboardConfig).toHaveBeenCalledTimes(2)
    unsubscribe()
  })
})
