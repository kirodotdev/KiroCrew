/**
 * A Bot's open Dashboard page re-reads when the Bot's WORK BOARD moves, through the
 * real hook and a socket: the tab asks the gateway for that board's frames, and a
 * board frame re-reads the page once. A Bot with its own memory store has the thread
 * `member-<slug>.memory-<store>`. A root session's Overview, which reads the same
 * `work` fold, is the control.
 *
 * Counted: `fold_watch` slots sent, and reads of the page. The 60 s fallback poll is
 * the component's own `refetchInterval` and is not part of this observer.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { sseSlots } from '../store/dashboardSlice'
import { store } from '../store'
import { useWebSocket } from '../hooks/useWebSocket'
import { dashboardQueryKey, type DashboardTarget } from '../pages/members/CrewDynamicDashboard'
import { WS_INSTANCES, MockWebSocket } from './UseWebSocketCoverageTestUtils'

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error { status = 500 },
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
  },
}))

const CASES: Array<{ name: string; target: DashboardTarget; slot: string }> = [
  { name: 'a Bot page', target: { kind: 'member', slug: 'oncall', member: 'oncall' }, slot: 'member-oncall' },
  {
    name: 'a Bot page with its own memory store',
    target: { kind: 'member', slug: 'scout', member: 'scout' },
    slot: 'member-scout.memory-m1',
  },
  { name: 'a root session page (control)', target: { kind: 'session', slot: 'root' }, slot: 'root' },
]
const SLOTS = [
  { key: 'member-oncall', messages: 1, running: false },
  { key: 'member-scout.memory-m1', messages: 1, running: false },
  { key: 'root', messages: 1, running: false },
]

describe('an open Dashboard page and its work board', () => {
  let testStore: ReturnType<typeof createTestStore>
  let qc: QueryClient
  const stops: Array<() => void> = []

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    testStore = createTestStore()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    for (const stop of stops.splice(0)) stop()
    act(() => { store.dispatch(sseSlots([])) })
    vi.unstubAllGlobals()
  })

  function wrapper({ children }: { children: ReactNode }) {
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children))
  }

  async function open(target: DashboardTarget, { slotsFirst = true } = {}) {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    await act(async () => { ws.simulateOpen(); await new Promise(resolve => setTimeout(resolve, 0)) })
    if (slotsFirst) act(() => { store.dispatch(sseSlots(SLOTS)) })
    const read = vi.fn().mockResolvedValue({ rendered_html: '<p>board</p>' })
    const observer = new QueryObserver(qc, { queryKey: [...dashboardQueryKey(target), 'en', 'live'], queryFn: read })
    stops.push(observer.subscribe(() => {}))
    await vi.waitFor(() => { expect(observer.getCurrentResult().fetchStatus).toBe('idle') })
    expect(read).toHaveBeenCalledTimes(1)
    act(() => { ws.simulateMessage({ type: 'fold_hello', data: { v: 1, folds: ['work'], delta: ['work'] } }) })
    return { ws, read }
  }

  function lastWatch(ws: (typeof WS_INSTANCES)[number]): string[] | undefined {
    return ws.send.mock.calls
      .map(([raw]) => JSON.parse(String(raw)) as { type?: string; slots?: string[] })
      .filter((frame) => frame.type === 'fold_watch')
      .at(-1)?.slots
  }

  it.each(CASES)('$name: the tab asks for its board\'s frames', async ({ target, slot }) => {
    const { ws } = await open(target)
    expect(lastWatch(ws)).toEqual([slot])
  })

  it('a Bot page opened before the slot list asks for its board once the list arrives', async () => {
    const { ws } = await open(CASES[1].target, { slotsFirst: false })
    expect(lastWatch(ws)).toEqual([])
    act(() => { store.dispatch(sseSlots(SLOTS)) })
    expect(lastWatch(ws)).toEqual(['member-scout.memory-m1'])
  })

  it.each(CASES)('$name: a board frame re-reads it once', async ({ target, slot }) => {
    const { ws, read } = await open(target)
    act(() => {
      ws.simulateMessage({
        type: 'slot_fold',
        data: { v: 1, slot: `dashboard:${slot}`, fold: 'work', kind: 'snapshot_needed', revision: 4, base_revision: 0 },
      })
    })
    await vi.waitFor(() => { expect(read).toHaveBeenCalledTimes(2) })
  })
})
