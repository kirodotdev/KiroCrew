/** A chat read after a reconnect that ends at its deadline is asked again, one at a time. */
import { createElement, type ReactNode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api/client'
import { slotMessagesQueryKey } from '../../api/slotMessagesQuery'
import { store } from '../../store'
import { clearSlotState, OLDER_PAGE_DEADLINE_MS, refreshSlot, setActiveSlot, setSlotRunning, warmSlotCache } from '../../store/chatSlice'
import { sseConnected } from '../../store/dashboardSlice'
import { ROW_STALL_MS, ROW_STALL_TICK_MS, useWebSocket } from '../useWebSocket'
import { LATE_READ_FIRST_PAUSE_MS, LATE_READ_MAX_PAUSE_MS, readAfterReconnect, stopReconnectReads } from './paneResync'

vi.mock('../../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn(),
  },
}))

const page = (content: string) => ({
  messages: [{ role: 'assistant', content, ts: '2026-11-13T12:00:00+00:00', meta: { mid: content } }],
  running: false, has_more: false, total: 1, queue: [],
})
/** Answers never: the read ends at its deadline. */
const stall = (_slot: string, _limit?: number, _before?: number, signal?: AbortSignal) =>
  new Promise<never>((_, reject) => { signal?.addEventListener('abort', () => reject(signal.reason)) })
const detail = vi.mocked(api.chatSlotDetail)
const asked = (slot: string) => detail.mock.calls.filter(call => call[0] === slot).length
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

let detach: () => void = () => {}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  detail.mockReset().mockImplementation(stall as never)
  store.dispatch(setActiveSlot('open'))
  store.dispatch(sseConnected())
})
afterEach(() => {
  detach()
  detach = () => {}
  for (const slot of ['open', 'pane']) store.dispatch(clearSlotState(slot))
  store.dispatch(setActiveSlot(null))
  queryClient.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const watchPane = () => {
  const observer = new QueryObserver(queryClient, { queryKey: slotMessagesQueryKey('pane', 50), queryFn: () => null, enabled: false })
  return observer.subscribe(() => {})
}

interface Socket { readyState: number; onopen?: (e: Event) => void; onclose?: (e: CloseEvent) => void; onmessage?: (e: MessageEvent) => void }
const connectPage = () => {
  const sockets: Socket[] = []
  vi.stubGlobal('WebSocket', class {
    static OPEN = 1
    static CONNECTING = 0
    readyState = 0
    send = vi.fn()
    close = vi.fn()
    constructor() { sockets.push(this) }
  })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(Provider, { store, children: createElement(QueryClientProvider, { client: queryClient }, children) })
  detach = renderHook(() => useWebSocket(), { wrapper }).unmount
  return sockets
}

it('a row probe that never ends still brings the reconnect that gets what the socket missed', async () => {
  const sockets = connectPage()
  store.dispatch(setSlotRunning(true))
  await pass(ROW_STALL_MS + ROW_STALL_TICK_MS * 2)
  expect([asked('open'), sockets.length]).toEqual([1, 1])
  detail.mockResolvedValue(page('missed') as never)
  await pass(ROW_STALL_MS + ROW_STALL_TICK_MS * 2)
  expect(store.getState().chat.messages.map(m => m.content)).toContain('missed')
  expect(sockets.length).toBe(2)
})

it.each([
  ['the open chat', 'open'],
  ['a pane on screen', 'pane'],
])('a reconnect whose read of %s never ends still gets the chat up to date', async (_which, slot) => {
  const leave = watchPane()
  const sockets = connectPage()
  const open = (n: number) => act(async () => {
    sockets[n].readyState = 1
    sockets[n].onopen?.(new Event('open'))
    sockets[n].onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type: 'slots', data: [{ key: 'open' }, { key: 'pane' }] }) }))
  })
  await open(0)
  await act(async () => { sockets[0].readyState = 3; sockets[0].onclose?.(new CloseEvent('close')) })
  await pass(2_000)
  const before = asked(slot)
  await open(1)
  expect(asked(slot)).toBe(before + 1)
  detail.mockResolvedValue(page('what was missed') as never)
  await pass(OLDER_PAGE_DEADLINE_MS + LATE_READ_FIRST_PAUSE_MS)
  expect(asked(slot)).toBe(before + 2)
  const { messages, slotMessages } = store.getState().chat
  expect((slot === 'open' ? messages : slotMessages[slot]).map(m => m.content)).toContain('what was missed')
  leave()
})

describe('the later read', () => {
  const reconnected = (slot = 'open') => void readAfterReconnect(store.dispatch, queryClient, slot)
  beforeEach(() => { detach = stopReconnectReads })

  it.each([
    ['the chat is closed', () => { store.dispatch(setActiveSlot('other')) }],
    ['the socket is down', stopReconnectReads],
  ])('is not sent once %s', async (_why, happens) => {
    reconnected()
    await pass(OLDER_PAGE_DEADLINE_MS)
    happens()
    await pass(LATE_READ_MAX_PAUSE_MS * 3)
    expect(asked('open')).toBe(1)
  })

  it('waits longer each time, and ends with the first answer', async () => {
    reconnected()
    await pass(OLDER_PAGE_DEADLINE_MS + LATE_READ_FIRST_PAUSE_MS)
    await pass(OLDER_PAGE_DEADLINE_MS + LATE_READ_FIRST_PAUSE_MS * 2 - 1)
    expect(asked('open')).toBe(2)
    detail.mockResolvedValue(page('fresh') as never)
    await pass(1)
    expect(asked('open')).toBe(3)
    await pass(LATE_READ_MAX_PAUSE_MS * 3)
    expect(asked('open')).toBe(3)
  })

  it('is one for a chat that several reconnects read', async () => {
    for (let i = 0; i < 3; i++) reconnected()
    await pass(OLDER_PAGE_DEADLINE_MS + LATE_READ_FIRST_PAUSE_MS)
    expect(asked('open')).toBe(4)
  })

  it('ends with a refusal', async () => {
    reconnected()
    await pass(OLDER_PAGE_DEADLINE_MS)
    detail.mockRejectedValue(new Error('HTTP 404'))
    await pass(LATE_READ_MAX_PAUSE_MS * 3)
    expect(asked('open')).toBe(2)
  })

  it('is for a reconnect alone: a read that did not ask for a deadline waits for its answer', async () => {
    void store.dispatch(refreshSlot('open'))
    void store.dispatch(warmSlotCache('pane'))
    await pass(OLDER_PAGE_DEADLINE_MS + LATE_READ_MAX_PAUSE_MS * 3)
    expect(detail.mock.calls.map(call => [call[0], call[3]])).toEqual([['open', undefined], ['pane', undefined]])
  })
})
