/**
 * A decided approval takes down the OS banner that announced it.
 *
 * The desktop app posts a banner with the `Notification` constructor for a
 * chat's permission row (`chatStream`) and for a coordinator approval's bell
 * note (`useNativeNotification`). Once `approval_resolved` decides the request,
 * the banner names a prompt nobody waits on, so it is closed; a banner for
 * another request stays.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, cleanup } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { store as globalStore } from '../store'
import { useWebSocket } from '../hooks/useWebSocket'
import { useNativeNotification } from '../hooks/useNativeNotification'

vi.mock('../hooks/windowAway', () => ({ isWindowAway: vi.fn(() => true) }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: true, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: true, monitors: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
  },
}))

const sockets: MockWebSocket[] = []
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
  constructor() { sockets.push(this) }
  open() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }
  frame(type: string, data: unknown) {
    act(() => this.onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type, data }) })))
  }
}

const SLOT = 'chat-parked'

/** The runner's `permission` row as `_broadcast_chat_message` ships it. */
function permissionRow(slot: string, requestId: string, mid: string, extra: Record<string, unknown> = {}) {
  const cls = { request_id: requestId, tool_input: 'ls', tool_call_id: `tc-${requestId}`, ...extra }
  return {
    slot,
    role: 'permission',
    content: 'shell',
    ts: '2026-01-01T00:00:00Z',
    cls: JSON.stringify(cls),
    meta: { approval_id: requestId, tool_input: 'ls', tool_call_id: `tc-${requestId}`, mid, ...extra },
  }
}

const banners: Banner[] = []
class Banner extends EventTarget {
  static permission = 'granted'
  static requestPermission = vi.fn()
  close = vi.fn(() => { this.dispatchEvent(new Event('close')) })
  constructor(readonly title: string, readonly options?: NotificationOptions) {
    super()
    banners.push(this)
  }
}

describe('a decided approval closes its OS banner', () => {
  let testStore: ReturnType<typeof createTestStore>
  let queryClient: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    sockets.length = 0
    banners.length = 0
    testStore = createTestStore()
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.spyOn(globalStore, 'getState').mockImplementation(testStore.getState)
    vi.spyOn(globalStore, 'subscribe').mockImplementation(testStore.subscribe)
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.stubGlobal('Notification', Banner)
  })

  afterEach(async () => {
    await act(async () => cleanup())
    queryClient.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function connect() {
    const wrapper = ({ children }: { children: React.ReactNode }) => createElement(
      Provider, { store: testStore },
      createElement(QueryClientProvider, { client: queryClient }, children),
    )
    renderHook(() => { useWebSocket(); useNativeNotification('Kiro Crew', '') }, { wrapper })
    await act(async () => sockets[0].open())
    return sockets[0]
  }

  it('a chat permission row\'s banner closes when the runner resolves it', async () => {
    const ws = await connect()
    ws.frame('chat_message', permissionRow(SLOT, 'req-1', 'mid-1'))
    ws.frame('chat_message', permissionRow(SLOT, 'req-2', 'mid-2'))
    ws.frame('approval_resolved', { id: 'req-1', approved: true, slot: SLOT, origin: 'native', mid: 'mid-1' })
    expect(banners.map(b => b.close.mock.calls.length)).toEqual([1, 0])
  })

  it('a retired card\'s resolution leaves the banner of the request that reused its id', async () => {
    const ws = await connect()
    ws.frame('chat_message', permissionRow(SLOT, 'req-1', 'mid-1'))
    ws.frame('chat_message', permissionRow(SLOT, 'req-1', 'mid-2'))
    ws.frame('approval_resolved', { id: 'req-1', approved: false, slot: SLOT, mid: 'mid-1' })
    expect(banners[1].close).not.toHaveBeenCalled()
  })

  it('a coordinator approval\'s banner closes when the request is decided', async () => {
    const ws = await connect()
    ws.frame('approval', { id: 'ap-1', instance: 'inst-1', slot: SLOT, tool: 'shell', ts: 1767225600 })
    expect(banners).toHaveLength(1)
    ws.frame('approval_resolved', { id: 'ap-1', instance: 'inst-1', approved: false, origin: 'coordinator' })
    expect(banners[0].close).toHaveBeenCalledTimes(1)
  })

  it('a request that takes over the id closes the banner of the one it ended', async () => {
    const ws = await connect()
    ws.frame('approval', { id: 'ap-1', instance: 'inst-1', slot: SLOT, tool: 'shell', ts: 1767225600 })
    ws.frame('approval', { id: 'ap-1', instance: 'inst-2', slot: SLOT, tool: 'shell', ts: 1767225601 })
    expect(banners.map(b => b.close.mock.calls.length)).toEqual([1, 0])
  })
})
