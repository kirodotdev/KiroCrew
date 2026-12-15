/**
 * A Gateway refusal of a kept draft reaches the page through the socket's own
 * frame router, not only through a direct `applySharedCrewFrame` call.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import instancesReducer from '../store/instancesSlice'
import { store as globalStore } from '../store'
import { useWebSocket } from '../hooks/useWebSocket'
import { keepDraft, keptDraftRefused, onKeptDraftRefused, releaseKeptDrafts } from '../hooks/sharedCrew/sharedCrewSocket'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
    credentialRedaction: vi.fn().mockResolvedValue({ enabled: false, changed_at: '', locked_by_policy: false }),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
  },
}))

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  static instances: MockWebSocket[] = []
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor(public url: string) { MockWebSocket.instances.push(this) }
  open() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  frame(frame: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) })) }
}

const holder = {}
let testStore: ReturnType<typeof makeStore>

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
    middleware: getDefault => getDefault({ serializableCheck: false, immutableCheck: false }),
  })
}

beforeEach(() => {
  MockWebSocket.instances.length = 0
  sessionStorage.clear()
  localStorage.clear()
  testStore = makeStore()
  vi.stubGlobal('WebSocket', MockWebSocket)
  vi.spyOn(globalStore, 'getState').mockImplementation(() => testStore.getState())
  vi.spyOn(globalStore, 'subscribe').mockImplementation(listener => testStore.subscribe(listener))
})

afterEach(() => {
  onKeptDraftRefused(holder, null)
  releaseKeptDrafts(holder)
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('kept-draft refusal over the socket', () => {
  it('a refusal frame on the socket marks the held session refused and tells its holder', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }) => createElement(Provider, { store: testStore },
        createElement(QueryClientProvider, { client: qc }, children)),
    })
    const ws = MockWebSocket.instances[0]
    await act(async () => { ws.open() })
    const told = vi.fn()
    onKeptDraftRefused(holder, told)
    keepDraft(holder, 'slot-a', true)
    const sent = ws.send.mock.calls.map(([raw]) => JSON.parse(raw as string))
    expect(sent).toContainEqual({ type: 'shared_crew.kept_draft', session_key: 'slot-a', draft: 'open' })

    const refused = { type: 'shared_crew.kept_draft_refused', session_key: 'slot-a', reason: 'registry_full' }
    act(() => { ws.frame({ type: refused.type, data: refused }) })
    expect(keptDraftRefused('slot-a')).toBe(true)
    expect(told).toHaveBeenCalledWith('slot-a')
  })
})
