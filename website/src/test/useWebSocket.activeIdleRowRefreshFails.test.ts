/** The idle `slots` row that ends the open chat's turn dispatches its completion
 *  read, and the `chat_done` that follows skips its own (`takeIdleRowRefresh`).
 *  When that read fails, the turn still gets one more read, as a pane that is
 *  not the open chat does (`settleIdleRowRefresh`). Real hook, mocked
 *  `api.chatSlotDetail`; counts reads, never time. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import { api } from '../api/client'
import { setActiveSlot, clearSlotState } from '../store/chatSlice'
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
const detail = vi.mocked(api.chatSlotDetail)
const readsOf = (slot: string) => detail.mock.calls.filter(c => c[0] === slot).length
const row = (over: Record<string, unknown>) =>
  ({ key: ACTIVE, title: 'Open chat', agent: 'kirocrew', messages: 1, last_message: 'run the build', turn_gen: GEN, turn: 1, ...over })
/** The server transcript once the turn ended: the reply the socket lost. */
const finishedPage = {
  messages: [
    { role: 'user', content: 'run the build', ts: '1', meta: { mid: 'm-user' } },
    { role: 'assistant', content: 'Build passed: 412 tests, 0 failures.', ts: '2', meta: { mid: 'm-reply' } },
  ],
  running: false, has_more: false, total: 2, queue: [], turn: 1, turn_gen: GEN,
}
const settle = async () => { for (let i = 0; i < 50; i++) await Promise.resolve() } // a settled read's handlers run; no clock
const shown = () => globalStore.getState().chat.messages.map(m => m.content ?? '').join(' | ')

describe('the open chat after its idle-row completion read fails', () => {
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
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(null))
    queryClient.clear()
  })

  /** Open the socket on a running turn of the open chat whose last frames are lost. */
  async function mountRunning() {
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: globalStore }, createElement(QueryClientProvider, { client: queryClient }, children))
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(ACTIVE))
    act(() => { ws.simulateMessage({ type: 'slots', data: [row({ running: true })] }) })
    // The turn streams its first words; the rest of the reply never reaches this socket.
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: 'Running the build' } }) })
    act(() => { runFrames() })
    await act(async () => { await Promise.resolve() })
    expect(globalStore.getState().chat.slotRunning).toBe(true)
    expect(shown()).toContain('Running the build')
    detail.mockClear()
    return ws
  }

  const idleRow = (ws: MockWebSocket) => act(() => { ws.simulateMessage({ type: 'slots', data: [row({ running: false, messages: 2, last_message: 'Build passed' })] }) })
  const done = (ws: MockWebSocket) => act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE, turn: 1, turn_gen: GEN } }) })
  /** The next read fails when the test calls the returned function. */
  const failNextRead = () => {
    let fail: (e: Error) => void = () => {}
    detail.mockReturnValueOnce(new Promise((_resolve, reject) => { fail = reject }))
    return () => act(async () => { fail(new Error('gateway busy')); await settle() })
  }

  it('reads again when the idle row read fails before the chat_done arrives', async () => {
    const ws = await mountRunning()
    const fail = failNextRead()
    detail.mockResolvedValue(finishedPage)
    idleRow(ws)
    expect(readsOf(ACTIVE)).toBe(1)
    await fail()
    done(ws)
    await act(async () => { await settle() })
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsOf(ACTIVE)).toBe(2)
  })

  it('reads again when the chat_done skipped its read and the idle row read then fails', async () => {
    const ws = await mountRunning()
    const fail = failNextRead()
    detail.mockResolvedValue(finishedPage)
    idleRow(ws)
    done(ws)
    // The `chat_done` took the idle row's record and skipped its own read.
    expect(readsOf(ACTIVE)).toBe(1)
    await fail()
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsOf(ACTIVE)).toBe(2)
  })

  it('reads once more and no further when that read fails too', async () => {
    const ws = await mountRunning()
    const fail = failNextRead()
    detail.mockRejectedValue(new Error('gateway busy'))
    idleRow(ws)
    done(ws)
    await fail()
    expect(readsOf(ACTIVE)).toBe(2)
    expect(shown()).toContain('Running the build')
  })

  it('reads once when the idle row read succeeds', async () => {
    const ws = await mountRunning()
    detail.mockResolvedValue(finishedPage)
    idleRow(ws)
    done(ws)
    await act(async () => { await settle() })
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsOf(ACTIVE)).toBe(1)
  })

  it('reads once from chat_done when the idle row carries no turn identity (an older gateway)', async () => {
    const ws = await mountRunning()
    const fail = failNextRead()
    detail.mockResolvedValue(finishedPage)
    act(() => { ws.simulateMessage({ type: 'slots', data: [row({ running: false, messages: 2, last_message: 'Build passed', turn: undefined, turn_gen: undefined })] }) })
    await fail()
    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    await act(async () => { await settle() })
    expect(shown()).toContain('Build passed: 412 tests')
    expect(readsOf(ACTIVE)).toBe(2)
  })
})
