/**
 * `desktop_agent_state` through the real socket hook: the frame replaces the
 * desktop agent's cached State, so the panel and the Settings card follow a run
 * without polling.
 */
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { DESKTOP_AGENT_STATE_QUERY_KEY, DUPLEX_VOICE_CHOICE_QUERY_KEY } from '../api/desktopAgentStateQuery'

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

const STATE = {
  available: true,
  reason: '',
  screenshots: true,
  speak_replies: false,
  preview: true,
  slot: 'desktop-1',
  session_key: 'session-1',
  run: { state: 'paused', reason: 'takeover', target_app: 'Notes' },
}

describe('useWebSocket desktop_agent_state', () => {
  let qc: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => { vi.unstubAllGlobals() })

  function deliver(frame: object) {
    const store = createTestStore()
    const wrapper = ({ children }: { children: React.ReactNode }) =>
      createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children))
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => { ws.simulateMessage(frame) })
  }

  it('caches the State the frame carries as its data, the envelope every owner frame uses', () => {
    deliver({ type: 'desktop_agent_state', data: STATE })
    expect(qc.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toEqual(STATE)
  })

  it('reads the voice provider\'s choice again with every frame, also when none is in use before and after', () => {
    const store = createTestStore()
    const wrapper = ({ children }: { children: React.ReactNode }) =>
      createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children))
    renderHook(() => useWebSocket(), { wrapper })
    act(() => { WS_INSTANCES[0].simulateOpen() })
    const stale = () => qc.getQueryState(DUPLEX_VOICE_CHOICE_QUERY_KEY)?.isInvalidated
    const frame = (duplex_voice: string) => {
      qc.setQueryData(DUPLEX_VOICE_CHOICE_QUERY_KEY, {})
      act(() => { WS_INSTANCES[0].simulateMessage({ type: 'desktop_agent_state', data: { ...STATE, duplex_voice } }) })
    }
    frame('acme')
    expect(stale()).toBe(true)
    frame('')
    expect(stale()).toBe(true)
    frame('')
    expect(stale()).toBe(true)
  })

  it('takes no State from beside the type', () => {
    deliver({ type: 'desktop_agent_state', state: STATE })
    expect(qc.getQueryData(DESKTOP_AGENT_STATE_QUERY_KEY)).toBeUndefined()
  })
})
