/**
 * A close of the dashboard socket is what shows "Gateway offline -
 * reconnecting". Each close of the live socket writes one `[pane] ws-close`
 * console line with its code, reason, `wasClean`, the classified kind and how
 * long it was open; the desktop app copies `[pane]` lines into
 * gateway-launch.log.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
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
  static CLOSED = 3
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

  simulateClose(code: number, reason = '', wasClean = false) {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.(new CloseEvent('close', { code, reason, wasClean }))
  }
}

describe('useWebSocket close line', () => {
  let testStore: ReturnType<typeof createTestStore>
  let info: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    vi.useFakeTimers()
    testStore = createTestStore()
    vi.stubGlobal('WebSocket', MockWebSocket)
    info = vi.spyOn(console, 'info').mockImplementation(() => {})
  })

  afterEach(() => {
    info.mockRestore()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children),
    )
  }

  const closeLines = () => info.mock.calls.map((call) => String(call[0])).filter((line) => line.startsWith('[pane] ws-close'))

  it('writes one line for each close, with the age of a socket that opened', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    act(() => { WS_INSTANCES[0].simulateOpen() })
    act(() => { vi.advanceTimersByTime(12_000) })
    act(() => { WS_INSTANCES[0].simulateClose(1006) })

    expect(closeLines()).toEqual(['[pane] ws-close code=1006 wasClean=false kind=offline age=12.0s'])

    // The first reconnect waits the 1 s backoff less a random part of it.
    act(() => { vi.advanceTimersByTime(1_000) })
    expect(WS_INSTANCES).toHaveLength(2)
    act(() => { WS_INSTANCES[1].simulateClose(4410, 'remote control off', true) })

    expect(closeLines()).toEqual([
      '[pane] ws-close code=1006 wasClean=false kind=offline age=12.0s',
      '[pane] ws-close code=4410 reason="remote control off" wasClean=true kind=remote_off age=not-opened',
    ])
    unmount()
  })
})
