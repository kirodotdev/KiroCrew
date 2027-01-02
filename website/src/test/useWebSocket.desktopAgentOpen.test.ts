/**
 * `desktop_agent_open` through the real socket hook: the frame reaches the
 * listener the desktop agent's panel registers, and nothing else.
 */
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { listenDesktopAgentOpen, useWebSocket } from '../hooks/useWebSocket'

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

  constructor() { WS_INSTANCES.push(this) }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  simulateMessage(data: object) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }
}

const REQUEST = { id: 'open-1', route: '/chat?sid=fix-login', expires_at: 5000 }

describe('useWebSocket desktop_agent_open', () => {
  let qc: QueryClient
  const heard = vi.fn()
  let stop: () => void = () => {}

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    stop = listenDesktopAgentOpen(heard)
  })

  afterEach(() => {
    stop()
    vi.unstubAllGlobals()
  })

  function deliver(frame: object) {
    const store = createTestStore()
    const wrapper = ({ children }: { children: React.ReactNode }) =>
      createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children))
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => { ws.simulateMessage(frame) })
  }

  it('hands the request in the frame data to the listener', () => {
    deliver({ type: 'desktop_agent_open', data: REQUEST })
    expect(heard).toHaveBeenCalledTimes(1)
    expect(heard).toHaveBeenCalledWith({ id: 'open-1', route: '/chat?sid=fix-login', expiresAt: 5000 })
  })

  it('takes no request from beside the type', () => {
    deliver({ type: 'desktop_agent_open', ...REQUEST })
    expect(heard).not.toHaveBeenCalled()
  })
})
