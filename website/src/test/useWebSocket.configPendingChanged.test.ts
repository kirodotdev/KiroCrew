/**
 * `config_pending_changed` (owner sockets only): a settings file edited outside
 * the dashboard went pending or was resolved. The frame must mark the shared
 * config-pending read stale so the Settings nav dot and the Security cards
 * refresh without polling. `bots_missing_changed` does the same for the card of
 * Bots that went missing.
 */
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { BOTS_MISSING_QUERY_KEY } from '../pages/settings/botsMissingQuery'
import { CONFIG_PENDING_QUERY_KEY } from '../pages/settings/configPendingQuery'

vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/apiError')>('../api/apiError')).ApiError,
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
  constructor() { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
}

describe('useWebSocket config_pending_changed and bots_missing_changed frames', () => {
  let qc: QueryClient
  beforeEach(() => {
    WS_INSTANCES.length = 0
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it.each([
    ['config_pending_changed', CONFIG_PENDING_QUERY_KEY],
    ['bots_missing_changed', BOTS_MISSING_QUERY_KEY],
  ] as const)('%s marks its read stale', (type, queryKey) => {
    const store = createTestStore()
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }: { children: React.ReactNode }) =>
        createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children)),
    })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // Seeded AFTER the open, so only the frame can invalidate it.
    qc.setQueryData(queryKey, {})
    expect(qc.getQueryState(queryKey)?.isInvalidated).toBe(false)
    act(() => { ws.simulateMessage({ type, data: {} }) })
    expect(qc.getQueryState(queryKey)?.isInvalidated).toBe(true)
  })
})
