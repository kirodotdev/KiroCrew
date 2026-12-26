/** What the page's socket does for the short session list (`store/shortList.ts`): it asks
 *  for the list a page that loaded too early got no answer for, keeps the first few chats
 *  back until then, and in the look preview puts the demo session in the list. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import { useWebSocket } from '../hooks/useWebSocket'
import type { AppStore } from '../store'
import { PARTIAL_LIST_HOLD_MS, showShortList } from '../store/shortList'
import { LOOK_PREVIEW_SLOT_KEY } from '../utils/lookPreviewFixtures'
import { createTestStore } from './helpers'

/** The page's store: a new one for each test, as each is a page of its own. */
const page = vi.hoisted(() => ({ store: null as unknown as AppStore, preview: false }))
vi.mock('../store', async (importOriginal) => ({ ...await importOriginal<typeof import('../store')>(), get store() { return page.store } }))
vi.mock('../utils/lookPreview', async (importOriginal) => ({ ...await importOriginal<typeof import('../utils/lookPreview')>(), isLookPreviewFrame: () => page.preview }))
vi.mock('../api/client', () => {
  const never = () => new Promise(() => {})
  return { api: { chatSlots: vi.fn(never), chatShortList: vi.fn(never), voiceConfig: vi.fn(never), approvals: vi.fn(never), notifications: vi.fn(never), chatSlotDetail: vi.fn(never) } }
})

let socket: { readyState: number; onopen?: (e: Event) => void; onmessage?: (e: MessageEvent) => void } | null = null
class Socket {
  static OPEN = 1
  readyState = 0
  send = vi.fn()
  close = vi.fn()
  constructor() { socket = this } // eslint-disable-line @typescript-eslint/no-this-alias
}
const opens = () => act(() => { socket!.readyState = Socket.OPEN; socket!.onopen?.(new Event('open')) })
const says = (frame: object) => act(() => { socket!.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) })) })
const listed = () => page.store.getState().dashboard.slots.map(s => s.key)

let queryClient: QueryClient
beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('requestAnimationFrame', (paint: FrameRequestCallback) => setTimeout(() => paint(0), 0))
  page.store = createTestStore() as AppStore
  queryClient = new QueryClient()
  vi.clearAllMocks()
})
afterEach(() => {
  page.preview = false
  socket = null
  vi.useRealTimers()
  vi.unstubAllGlobals()
})
const mount = () => renderHook(() => useWebSocket(), {
  wrapper: ({ children }: { children: ReactNode }) =>
    createElement(Provider, { store: page.store }, createElement(QueryClientProvider, { client: queryClient }, children)),
})

const restoring = { slotsPartial: true, slotsHoldChannels: true, slotsRestoring: [1, 3] }

describe('the short list and the socket', () => {
  it('asks for it again on the first open, and shows no chat alone before it is there', async () => {
    ;(window as Window & { __mcShortList?: Promise<Response> }).__mcShortList = Promise.reject(new TypeError('Failed to fetch'))
    const { unmount } = mount()
    showShortList(page.store.dispatch, queryClient)
    await act(() => vi.advanceTimersByTimeAsync(1))
    expect(api.chatShortList).not.toHaveBeenCalled()
    opens()
    expect(api.chatShortList).toHaveBeenCalledTimes(1)

    says({ type: 'slots', data: [], ...restoring })
    says({ type: 'slots', data: [{ key: 'chat-1', title: 'one' }], ...restoring })
    says({ type: 'slot_patch', data: { slots: [{ key: 'chat-2', title: 'two' }] } })
    expect(listed()).toEqual([])
    // Nor does a read of the full list, which names no more chats than the socket does.
    expect(api.chatSlots).not.toHaveBeenCalled()

    act(() => { vi.advanceTimersByTime(PARTIAL_LIST_HOLD_MS) })
    expect(listed()).toEqual(['chat-1'])
    unmount()
  })

  it('lists the demo session in the look preview, whatever the gateway sends', () => {
    page.preview = true
    const { unmount } = mount()
    opens()
    says({ type: 'slots', data: [{ key: 'chat-1', title: 'mine' }] })
    expect(listed()).toEqual([LOOK_PREVIEW_SLOT_KEY])
    unmount()
  })
})
