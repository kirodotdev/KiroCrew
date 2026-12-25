/** A reply that a read of the open chat lands after its `slots` row (the turn-end
 *  read, the read of a whole turn this window never saw, the held-depth re-read)
 *  is relayed as read when no `chat_done` relays it, or the gateway keeps the read
 *  from before the reply. A `chat_done` that arrives before that read lands
 *  stays the one read relayed. Real hook, mocked socket and
 *  `api.chatSlotDetail`; counts the `slot_read` frames sent, never time. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import { api } from '../api/client'
import { setActiveSlot, clearSlotState } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import { flushSlotRead } from '../lib/slotReadRelay'
import { WS_INSTANCES, MockWebSocket } from './UseWebSocketCoverageTestUtils'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockReturnValue(new Promise(() => {})), voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]), notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn(),
  },
}))

/** Animation frames run only when the test says so (the chunk buffer flushes on one). */
const rafQueue: FrameRequestCallback[] = []
const runFrames = () => { for (const cb of rafQueue.splice(0)) cb(0) }
const ACTIVE = 'chat-open'
const GEN = 'gen-1'
const ASKED_TS = '2026-12-17T00:00:00+00:00'
const REPLY_TS = '2026-12-17T00:01:00+00:00'
const detail = vi.mocked(api.chatSlotDetail)
const row = (over: Record<string, unknown>) =>
  ({ key: ACTIVE, title: 'Open chat', agent: 'kirocrew', messages: 1, last_message: 'run the build', turn_gen: GEN, turn: 1, ...over })
/** The row once the reply is written. */
const answeredRow = (over: Record<string, unknown> = {}) =>
  row({ running: false, messages: 2, last_message: 'Build passed', last_ts: REPLY_TS, ...over })
/** The server transcript once the turn ended: the reply the socket lost. */
const finishedPage = (turn = 1) => ({
  messages: [
    { role: 'user', content: 'run the build', ts: ASKED_TS, meta: { mid: 'm-user' } },
    { role: 'assistant', content: 'Build passed: 412 tests, 0 failures.', ts: REPLY_TS, meta: { mid: 'm-reply' } },
  ],
  running: false, has_more: false, total: 2, queue: [], turn, turn_gen: GEN,
})
const settle = async () => { for (let i = 0; i < 50; i++) await Promise.resolve() } // a settled read's handlers run; no clock
const shown = () => globalStore.getState().chat.messages.map(m => m.content ?? '').join(' | ')
/** The `read_ts` of each `slot_read` sent for the open chat, the relay's trailing send included. */
const readsSent = (ws: MockWebSocket): Array<string | undefined> => {
  flushSlotRead()
  return ws.send.mock.calls
    .map(([frame]) => JSON.parse(String(frame)) as { type?: string; slot?: string; read_ts?: string })
    .filter(frame => frame.type === 'slot_read' && frame.slot === ACTIVE)
    .map(frame => frame.read_ts)
}

describe('a reply a read of the open chat lands with no chat_done behind it', () => {
  let queryClient: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    detail.mockReset().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] } as never)
    WS_INSTANCES.length = 0
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    rafQueue.length = 0
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafQueue.push(cb); return rafQueue.length })
    vi.stubGlobal('cancelAnimationFrame', () => {})
    window.history.pushState({}, '', '/chat')
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(null))
    globalStore.dispatch(sseSlots([]))
    queryClient.clear()
    window.history.pushState({}, '', '/')
  })

  /** Open the socket on the open chat, list it with `first`, and forget what was sent and read so far. */
  async function mount(first: Record<string, unknown>) {
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: globalStore }, createElement(QueryClientProvider, { client: queryClient }, children))
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(ACTIVE))
    act(() => { ws.simulateMessage({ type: 'slots', data: [row(first)] }) })
    return ws
  }

  const forget = async (ws: MockWebSocket) => {
    await act(async () => { await settle() })
    flushSlotRead()
    ws.send.mockClear()
    detail.mockClear()
  }

  /** A running turn of the open chat whose last frames are lost. */
  async function mountRunning() {
    const ws = await mount({ running: true })
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: 'Running the build' } }) })
    act(() => { runFrames() })
    await forget(ws)
    expect(globalStore.getState().chat.slotRunning).toBe(true)
    expect(shown()).toContain('Running the build')
    return ws
  }

  /** The open chat idle after turn 1, holding no reply. */
  async function mountIdle() {
    const ws = await mount({ running: false })
    await forget(ws)
    expect(globalStore.getState().chat.slotRunning).toBe(false)
    return ws
  }

  const listed = (ws: MockWebSocket, rowNow: Record<string, unknown>) =>
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowNow] }) })
  const done = (ws: MockWebSocket) =>
    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE, turn: 1, turn_gen: GEN } }) })

  it('the turn-end read relays the reply as read when the chat_done is lost', async () => {
    const ws = await mountRunning()
    detail.mockResolvedValue(finishedPage() as never)
    listed(ws, answeredRow())
    await act(async () => { await settle() })
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsSent(ws)).toEqual([REPLY_TS])
  })

  it('a chat_done that arrives before the read lands is the one read relayed', async () => {
    const ws = await mountRunning()
    detail.mockResolvedValue(finishedPage() as never)
    listed(ws, answeredRow())
    done(ws)
    await act(async () => { await settle() })
    expect(shown()).toContain('Build passed: 412 tests')
    expect(detail).toHaveBeenCalledTimes(1)
    expect(readsSent(ws)).toEqual([REPLY_TS])
  })

  it('the read of a whole turn this window never saw running relays its reply as read', async () => {
    const ws = await mountIdle()
    detail.mockResolvedValue(finishedPage(2) as never)
    listed(ws, answeredRow({ turn: 2 }))
    await act(async () => { await settle() })
    expect(detail).toHaveBeenCalledTimes(1)
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsSent(ws)).toEqual([REPLY_TS])
  })

  it('the held-depth re-read relays the reply it lands as read', async () => {
    const ws = await mountIdle()
    detail.mockResolvedValue(finishedPage() as never)
    listed(ws, answeredRow({ queue_held_depth: 1 }))
    await act(async () => { await settle() })
    expect(detail).toHaveBeenCalledTimes(1)
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsSent(ws)).toEqual([REPLY_TS])
  })
})
