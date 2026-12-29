/**
 * useWebSocket's two "Learn when to ping from my answers" frames:
 * `notification_feedback` {ts, feedback} presses the stored answer on that one
 * note in every view, and `notification_bot_rules` {} re-reads the learned
 * rules, so a rule made, replaced or undone in another view reaches this one.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { addNotification } from '../store/notificationsSlice'
import { NOTIFICATION_BOT_RULES_KEY } from '../api/noteFeedback'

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

describe('useWebSocket note feedback frames', () => {
  let queryClient: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function connect() {
    const store = createTestStore()
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, { store },
        createElement(QueryClientProvider, { client: queryClient }, children))
    }
    act(() => {
      store.dispatch(addNotification({ kind: 'agent', title: 'A', body: 'b', ts: 'n1', learn_bot: 'helper', channel: 'system.monitor' }))
      store.dispatch(addNotification({ kind: 'agent', title: 'B', body: 'b', ts: 'n2', learn_bot: 'helper', channel: 'system.monitor' }))
    })
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    return { store, ws }
  }

  it('notification_feedback presses the answer on that note only', () => {
    const { store, ws } = connect()
    act(() => { ws.simulateMessage({ type: 'notification_feedback', data: { ts: 'n2', feedback: 'later' } }) })
    const [n1, n2] = store.getState().notifications.items
    expect(n2.feedback).toBe('later')
    expect(n1.feedback).toBeUndefined()
    act(() => { ws.simulateMessage({ type: 'notification_feedback', data: { ts: 'n2', feedback: 'not_needed' } }) })
    expect(store.getState().notifications.items[1].feedback).toBe('not_needed')
  })

  it('notification_feedback with a value that is not an answer, or an unknown ts, changes nothing', () => {
    const { store, ws } = connect()
    const before = store.getState().notifications.items
    act(() => {
      ws.simulateMessage({ type: 'notification_feedback', data: { ts: 'n1', feedback: 'loud' } })
      ws.simulateMessage({ type: 'notification_feedback', data: { ts: 'gone', feedback: 'later' } })
      ws.simulateMessage({ type: 'notification_feedback', data: null })
    })
    expect(store.getState().notifications.items).toBe(before)
  })

  it('notification_bot_rules schedules one read after an in-flight rules read settles', async () => {
    const { ws } = connect()
    let release = (_value: { version: string }) => {}
    const read = vi.fn()
      .mockReturnValueOnce(new Promise(resolve => { release = resolve }))
      .mockResolvedValue({ version: 'fresh' })
    const observer = new QueryObserver(queryClient, {
      queryKey: NOTIFICATION_BOT_RULES_KEY,
      queryFn: read,
      staleTime: Infinity,
    })
    const unsubscribe = observer.subscribe(() => {})
    try {
      expect(read).toHaveBeenCalledTimes(1)
      act(() => { ws.simulateMessage({ type: 'notification_bot_rules', data: {} }) })
      release({ version: 'stale' })
      await vi.waitFor(() => expect(queryClient.getQueryData(NOTIFICATION_BOT_RULES_KEY)).toEqual({ version: 'fresh' }))
      expect(read).toHaveBeenCalledTimes(2)
    } finally {
      unsubscribe()
    }
  })
})
