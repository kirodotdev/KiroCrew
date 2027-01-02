/**
 * An event an app publishes on its backend reaches `useAppEvents` on that app's own pages.
 *
 * The gateway sends it to every dashboard socket as one `app_event` frame that names the
 * publisher. The frame router hands it to `utils/appEvents.ts`.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import instancesReducer from '../store/instancesSlice'
import { queryClient } from '../api/queryClient'
import { useWebSocket } from '../hooks/useWebSocket'
import { subscribeAppEvent } from '../utils/appEvents'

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
    // The shipped default (OFF, never flipped): the reconnect heal purges nothing.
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

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
    middleware: getDefault => getDefault({ serializableCheck: false, immutableCheck: false }),
  })
}

const all = ['*']
/** What the shell's read of the app list puts into the cache. */
const listed = (...rows: object[]) => queryClient.setQueryData(['apps'], rows)
const mochi = (over: object = {}) => ({ name: 'mochi', enabled: true, manifest: { permissions: { events: ['mochi:move', 'mochi:mood'] } }, ...over })
const published = (app: unknown, event: unknown, data: unknown) => ({ type: 'app_event', data: { app, event, data } })

beforeEach(() => {
  MockWebSocket.instances.length = 0
  vi.stubGlobal('WebSocket', MockWebSocket)
})

afterEach(() => {
  queryClient.removeQueries({ queryKey: ['apps'] })
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountOpen() {
  const store = makeStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  renderHook(() => useWebSocket(), {
    wrapper: ({ children }) => createElement(Provider, { store, children: createElement(QueryClientProvider, { client: qc }, children) }),
  })
  const ws = MockWebSocket.instances[0]
  await act(async () => { ws.open() })
  return ws
}

describe("an app's own events", () => {
  it('reach every listener of that app until it unsubscribes', async () => {
    const ws = await mountOpen()
    const first = vi.fn()
    const second = vi.fn()
    const off = subscribeAppEvent('mochi', 'mochi:move', first, all)
    subscribeAppEvent('mochi', 'mochi:move', second, all)
    act(() => { ws.frame(published('mochi', 'mochi:move', { x: 4 })) })
    expect(first.mock.calls).toEqual([[{ x: 4 }]])
    expect(second.mock.calls).toEqual([[{ x: 4 }]])
    off()
    act(() => { ws.frame(published('mochi', 'mochi:move', { x: 5 })) })
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).toHaveBeenLastCalledWith({ x: 5 })
  })

  it('reach no other app, whatever it listens to', async () => {
    const ws = await mountOpen()
    const other = vi.fn()
    subscribeAppEvent('other', 'mochi:move', other, all)
    subscribeAppEvent('other', 'slots', other, all)
    act(() => {
      ws.frame(published('mochi', 'mochi:move', { x: 4 }))
      ws.frame(published('mochi', 'slots', { rows: 1 }))
      ws.frame(published(undefined, 'mochi:move', {}))
    })
    expect(other).not.toHaveBeenCalled()
  })

  it('follow the app list, not what the page knew when it opened', async () => {
    const ws = await mountOpen()
    const cb = vi.fn()
    // Opened before the owner approved the event.
    subscribeAppEvent('mochi', 'mochi:move', cb, [])
    const frame = (n: number) => act(() => { ws.frame(published('mochi', 'mochi:move', n)) })
    listed(mochi({ approvedGrants: { events: ['mochi:mood'] } }))
    frame(1)
    listed(mochi({ approvedGrants: { events: ['mochi:mood', 'mochi:move'] } }))
    frame(2)
    listed(mochi({ enabled: false }))
    frame(3)
    listed(mochi({ approvedGrants: {} }))
    frame(4)
    listed()
    frame(5)
    listed(mochi())
    frame(6)
    expect(cb.mock.calls).toEqual([[2], [6]])
  })

  it.each([
    ['an approval', { approvedGrants: { events: [] } }, {}, [2]],
    ['a turn off', {}, { enabled: false }, [1]],
  ])('follow %s that the socket missed while it was down', async (_what, before, after, heard) => {
    const ws = await mountOpen()
    const cb = vi.fn()
    subscribeAppEvent('mochi', 'mochi:move', cb, [])
    listed(mochi(before))
    // The shell or the desktop window reads the list on this event.
    const reread = vi.fn(() => { listed(mochi(after)) })
    window.addEventListener('mc:apps-changed', reread)
    onTestFinished(() => window.removeEventListener('mc:apps-changed', reread))
    act(() => { ws.frame(published('mochi', 'mochi:move', 1)) })
    expect(reread).not.toHaveBeenCalled()

    act(() => { ws.close(); ws.onclose?.(new CloseEvent('close', { code: 1006 })) })
    await waitFor(() => expect(MockWebSocket.instances).toHaveLength(2), { timeout: 10_000 })
    const next = MockWebSocket.instances[1]
    await act(async () => { next.open() })
    expect(reread).toHaveBeenCalledTimes(1)
    act(() => { next.frame(published('mochi', 'mochi:move', 2)) })
    expect(cb.mock.calls.map(c => c[0])).toEqual(heard)
  })

  it("carry no signal that holds another app's data", async () => {
    await mountOpen()
    const badge = vi.fn()
    const slots = vi.fn()
    subscribeAppEvent('mochi', 'badge', badge, all)
    subscribeAppEvent('mochi', 'slots', slots, [])
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app:badge', { detail: { appName: 'other', count: 3 } }))
      window.dispatchEvent(new CustomEvent('mc:app:slots', { detail: null }))
    })
    expect(badge).not.toHaveBeenCalled()
    expect(slots).toHaveBeenCalledTimes(1)
  })

  it('reach the next listener when one throws', async () => {
    const ws = await mountOpen()
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    const next = vi.fn()
    subscribeAppEvent('mochi', 'mochi:mood', () => { throw new Error('broken') }, all)
    subscribeAppEvent('mochi', 'mochi:mood', next, all)
    act(() => { ws.frame(published('mochi', 'mochi:mood', { mood: 'happy' })) })
    expect(next).toHaveBeenCalledTimes(1)
    expect(error.mock.calls[0].slice(1, 3)).toEqual(['mochi', 'mochi:mood'])
  })
})
