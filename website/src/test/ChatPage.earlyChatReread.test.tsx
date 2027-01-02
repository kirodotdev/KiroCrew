/**
 * The open chat's page can be the one `index.html` asked for before this page had a socket
 * (`api/earlyChat`). A row written in between reached no frame of this tab, so the page asks
 * for that chat once more when its socket is open, and only then. What it shows is replaced
 * only when the chat has moved: a row the socket brought meanwhile is in no older answer.
 */
import { act, cleanup, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { takeEarlyChat, type EarlyChat } from '../api/earlyChat'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'

const { read, moved } = vi.hoisted(() => ({ read: vi.fn(), moved: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({ chatSlotDetail: read, chatSlotMoved: moved } as Record<string, unknown>, {
    get: (known, name: string) => (name in known ? known[name] : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))

import ChatPage from '../pages/ChatPage'

const slot = { key: 'chat-1', title: 'One', messages: 1, running: false, mode: '', created: '', last_ts: '' } as ChatSlot
const page = { messages: [{ role: 'user', content: 'hello', meta: { mid: 'm1' } }], has_more: false, total: 1 }

/** The chat page with chat-1 on screen, before its first socket opens. */
async function open() {
  const boot = createTestStore().getState()
  const store = createTestStore({
    dashboard: { ...boot.dashboard, slots: [slot], slotsLoaded: true } as RootState['dashboard'],
    chat: { ...boot.chat, activeSlot: 'chat-1' } as RootState['chat'],
  })
  await act(async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Provider store={store}>
          <ThemeProvider><MemoryRouter initialEntries={['/chat?sid=chat-1']}><ChatPage mode="" /></MemoryRouter></ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  // The parts of the page that load by themselves.
  await act(async () => { await vi.dynamicImportSettled() })
  return store
}
const takeEarly = () => {
  (window as Window & { __mcFirstChat?: EarlyChat }).__mcFirstChat = { key: 'chat-1', query: 'q', answer: Promise.resolve(new Response('{}')) }
  void takeEarlyChat('chat-1', 'q')
}

beforeEach(() => {
  read.mockReset().mockResolvedValue(page)
  moved.mockReset().mockResolvedValue(true)
})
afterEach(cleanup)

it('reads the chat once more when the socket opens and it has moved', async () => {
  takeEarly()
  const store = await open()
  const before = read.mock.calls.length
  await act(async () => { store.dispatch(sseConnected()) })
  expect(moved.mock.calls).toEqual([['chat-1', expect.any(AbortSignal)]])
  expect(read.mock.calls.slice(before).map(call => call[0])).toEqual(['chat-1'])
  await act(async () => { store.dispatch(sseDisconnected()); store.dispatch(sseConnected()) })
  expect(moved).toHaveBeenCalledTimes(1)
})

it.each([
  ['the chat has not moved', () => Promise.resolve(false)],
  ['nobody answers', () => Promise.reject(new TypeError('Failed to fetch'))],
])('leaves what is on screen when %s', async (_why, answer) => {
  moved.mockImplementation(answer)
  takeEarly()
  const store = await open()
  const before = read.mock.calls.length
  await act(async () => { store.dispatch(sseConnected()) })
  expect(moved).toHaveBeenCalledTimes(1)
  expect(read.mock.calls).toHaveLength(before)
})

it('asks again after a pause while the check fails, and stops once it is done', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    moved.mockImplementationOnce(() => Promise.reject(new TypeError('Failed to fetch')))
    takeEarly()
    const store = await open()
    const before = read.mock.calls.length
    await act(async () => { store.dispatch(sseConnected()) })
    expect(moved).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(moved).toHaveBeenCalledTimes(2)
    expect(read.mock.calls.slice(before).map(call => call[0])).toEqual(['chat-1'])
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(moved).toHaveBeenCalledTimes(2)
  } finally {
    vi.useRealTimers()
  }
})

it('does not ask again when the page came from the page\'s own request', async () => {
  const store = await open()
  await act(async () => { store.dispatch(sseConnected()) })
  expect(moved).not.toHaveBeenCalled()
})
