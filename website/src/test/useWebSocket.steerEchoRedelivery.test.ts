/**
 * A steer echo the reconnect re-read already holds must not draw a second bubble.
 *
 * The gateway holds every frame of a new socket until its connect snapshot is
 * queued (`ws_snapshot_hold.py`), while the tab's reconnect re-read
 * (`refreshSlot`, sent at open) is served at once. A steer appended in that
 * window is in the re-read's page AND arrives afterwards as `steer_push`. The
 * gateway leaves the client to reconcile such a held change against its read.
 * An echo that carries a `sendId` is recognised (the row already holds that id);
 * a steer with no `sendId` (a Bot's `session_send` steer into its worker, a
 * channel's or an app's) carries only the row's `mid`, so that `mid` is the
 * one identity the reconcile can recognise it by.
 *
 * Drives the real `useWebSocket` reconnect path (`forceReconnect`), the real
 * `refreshSlot` with a mocked slot-detail read, and the real `steer_push`
 * handler; counts the user rows on screen.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import { setActiveSlot, clearSlotState, replaceMessages } from '../store/chatSlice'
import { api } from '../api/client'

const SLOT = 'slot-1'
const STEER_TS = '2026-12-16T10:00:05.000Z'
const STEER_TEXT = 'Also cover the error paths'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockReturnValue(new Promise(() => {})),  // never resolves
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
  constructor() { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
}

const prompt = { role: 'user', content: 'Build the parser', cls: 'msg msg-u', ts: '2026-12-16T10:00:00.000Z', meta: { mid: 'm-prompt' } }
const answerSoFar = { role: 'assistant', content: 'Reading the grammar first.', cls: 'msg msg-a', ts: '2026-12-16T10:00:03.000Z', meta: { mid: 'm-seg-1' } }

/** The steer row as the slot-detail read returns it once it is persisted. */
const persistedSteer = (meta: Record<string, unknown>) => ({
  role: 'user', content: STEER_TEXT, cls: 'msg msg-u', ts: STEER_TS,
  meta: { steer: true, steerState: 'written', mid: 'm-steer-1', ...meta },
})

/** The held `steer_push` frame for the same row (`chat_delivery.py`'s push_payload). */
const steerPush = (extra: Record<string, unknown>) => ({
  type: 'steer_push',
  data: { slot: SLOT, content: STEER_TEXT, ts: STEER_TS, steerState: 'written', mid: 'm-steer-1', ...extra },
})

const steerRows = () => globalStore.getState().chat.messages.filter(m => m.role === 'user' && m.content === STEER_TEXT)

describe('a steer echo held behind the reconnect snapshot', () => {
  let queryClient: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.stubGlobal('requestAnimationFrame', () => 1)
    vi.stubGlobal('cancelAnimationFrame', () => {})
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(null))
  })

  async function reconnectWithReread(steerMeta: Record<string, unknown>) {
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, { store: globalStore },
        createElement(QueryClientProvider, { client: queryClient }, children))
    }
    const hook = renderHook(() => useWebSocket(), { wrapper })
    act(() => { WS_INSTANCES[0].simulateOpen() })
    // The open chat mid-turn, before the drop.
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(SLOT))
    globalStore.dispatch(replaceMessages([prompt, answerSoFar] as never))
    // The re-read the reconnect sends: served while the new socket's frames are
    // held, it already holds the steer appended meanwhile.
    const page = [prompt, answerSoFar, persistedSteer(steerMeta)]
    vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: page, running: true, has_more: false, total: page.length, queue: [] } as never)
    act(() => { hook.result.current.forceReconnect() })
    await vi.waitFor(() => expect(WS_INSTANCES.length).toBe(2), { timeout: 30_000 })
    act(() => { WS_INSTANCES[1].simulateOpen() })
    await vi.waitFor(() => expect(steerRows().length).toBe(1), { timeout: 30_000 })
    return WS_INSTANCES[1]
  }

  it('a sendId-less steer (a Bot steering its worker) is drawn once', async () => {
    const ws = await reconnectWithReread({})
    // The held frame, released behind the snapshot.
    act(() => { ws.simulateMessage(steerPush({})) })
    expect(steerRows()).toHaveLength(1)
    // The row keeps the server's state and id.
    expect(steerRows()[0].meta?.mid).toBe('m-steer-1')
  })

  it('a sendId-less steer delivered twice is drawn once', async () => {
    const ws = await reconnectWithReread({})
    act(() => { ws.simulateMessage(steerPush({})) })
    act(() => { ws.simulateMessage(steerPush({})) })
    expect(steerRows()).toHaveLength(1)
  })

  it('the turn taking the steer moves every steer row on screen off "written"', async () => {
    const ws = await reconnectWithReread({})
    act(() => { ws.simulateMessage(steerPush({})) })
    // The gateway's state patch for the row, keyed on its `mid`.
    act(() => { ws.simulateMessage({ type: 'chat_message_update', data: { slot: SLOT, ts: STEER_TS, mid: 'm-steer-1', meta: { steerState: 'consumed' } } }) })
    expect(steerRows().map(m => m.meta?.steerState)).toEqual(['consumed'])
  })

  it('an id-bearing steer (another tab of this person) is drawn once, as on the pin', async () => {
    const ws = await reconnectWithReread({ sendId: 'send-abc' })
    act(() => { ws.simulateMessage(steerPush({ sendId: 'send-abc' })) })
    expect(steerRows()).toHaveLength(1)
  })

  it('a new sendId-less steer the re-read does not hold is still drawn', async () => {
    const ws = await reconnectWithReread({})
    act(() => { ws.simulateMessage({ type: 'steer_push', data: { slot: SLOT, content: STEER_TEXT, ts: '2026-12-16T10:00:09.000Z', steerState: 'written', mid: 'm-steer-2' } }) })
    expect(steerRows()).toHaveLength(2)
  })

  it('a mid-less echo still inserts, as on the pin (no identity to match)', async () => {
    const ws = await reconnectWithReread({})
    act(() => { ws.simulateMessage({ type: 'steer_push', data: { slot: SLOT, content: STEER_TEXT, ts: STEER_TS } }) })
    expect(steerRows()).toHaveLength(2)
  })
})
