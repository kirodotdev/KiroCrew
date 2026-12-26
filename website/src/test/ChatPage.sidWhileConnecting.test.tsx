/**
 * A chat named by `?sid=` opens with the socket, and with the list of a gateway that is still
 * loading itself: that one gives its list and its chats long before it takes the socket. With
 * no gateway there it waits, since the read would never settle.
 */
import { act, cleanup, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { beginFirstScreen, noteSocketSettled } from '../lib/firstScreen'
import { applyShortList } from '../store/dashboard/shortList'
import { sseConnected } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'

const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({ chatSlotDetail: read } as Record<string, unknown>, {
    get: (known, name: string) => (name in known ? known[name] : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))

import ChatPage from '../pages/ChatPage'

const row = (key: string) => ({ key, title: key, messages: 1, running: false, mode: '', created: '', last_ts: '' }) as ChatSlot
const page = { messages: [{ role: 'user', content: 'hello', meta: { mid: 'm1' } }], has_more: false, total: 1 }

/** The chat page at chat-2's address, with no socket and no list yet. The list it asked for
 *  comes with *headers*. */
async function open({ firstSocketPending = true, headers = {} as Record<string, string> } = {}) {
  ;(window as Window & { __mcShortList?: Promise<Response> }).__mcShortList = Promise.resolve(new Response('{}', { headers }))
  window.history.replaceState(null, '', '/chat/two?sid=chat-2')
  beginFirstScreen()
  const boot = createTestStore().getState()
  const store = createTestStore({
    dashboard: { ...boot.dashboard, connected: false, firstSocketPending } as RootState['dashboard'],
  })
  await act(async () => {
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Provider store={store}>
          <ThemeProvider><MemoryRouter initialEntries={['/chat/two?sid=chat-2']}><ChatPage mode="" /></MemoryRouter></ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  // The parts of the page that load by themselves.
  await act(async () => { await vi.dynamicImportSettled() })
  return store
}
const list = applyShortList({ rows: [row('chat-1'), row('chat-2')], partial: false })
const opened = (store: Awaited<ReturnType<typeof open>>) => act(async () => {
  await vi.waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-2'))
})
const asked = () => read.mock.calls.map(call => call[0])

beforeEach(() => { read.mockReset().mockResolvedValue(page) })
afterEach(() => {
  cleanup()
  noteSocketSettled()
  window.history.replaceState(null, '', '/')
})

it('opens with the list of a gateway that is starting', async () => {
  const store = await open({ headers: { 'X-Crew-Start': '1' } })
  expect(asked()).toEqual([])
  await act(async () => { store.dispatch(list) })
  await opened(store)
  expect(asked()).toEqual(['chat-2'])
})

it.each([
  ['is up and about to take the socket', { firstSocketPending: true }],
  ['is gone', { firstSocketPending: false }],
])('waits for the socket of a gateway that %s', async (_which, page) => {
  const store = await open(page)
  await act(async () => { store.dispatch(list) })
  expect([store.getState().chat.activeSlot, asked()]).toEqual([null, []])
  await act(async () => { store.dispatch(sseConnected()) })
  await opened(store)
})
