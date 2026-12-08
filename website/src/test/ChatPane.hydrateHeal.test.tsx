import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, waitFor, act } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { warmSlotCache } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* A pane whose first history read failed shows the history notice with a Retry. A page that
 * lands by another read, the reconnect or return catch-up that warms every mounted pane, answers
 * it: the notice goes, as the chat page's own load notice does when a load of the chat lands. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
// The pane's `hydrated` latch, as the unread landing reads it.
const landingHydrated = vi.hoisted(() => ({ last: false }))
vi.mock('../components/chat/useUnreadLanding', async (importActual) => {
  const actual = await importActual<typeof import('../components/chat/useUnreadLanding')>()
  return {
    ...actual,
    useUnreadLanding: (opts: Parameters<typeof actual.useUnreadLanding>[0]) => {
      landingHydrated.last = opts.hydrated
      return actual.useUnreadLanding(opts)
    },
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { api } from '../api/client'

const SLOT = 'pane-heal-1'

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}
type Store = ReturnType<typeof makeStore>

function Pane({ store, qc }: { store: Store; qc: QueryClient }) {
  return (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane slotKey={SLOT} />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>
  )
}

const detail = api.chatSlotDetail as ReturnType<typeof vi.fn>

beforeEach(() => {
  vi.clearAllMocks()
  landingHydrated.last = false
  // A reset drops a one-shot rejection a test left queued.
  detail.mockReset()
  detail.mockResolvedValue({
    messages: [{ role: 'assistant', content: 'hello', cls: 'msg msg-a', ts: '2026-01-01T00:00:00Z', meta: { mid: 'm1' } }],
    running: false, has_more: true, total: 120, next_before: 119,
  })
})

describe('a pane whose first history read failed', () => {
  it('drops the history notice once the reconnect catch-up has loaded the transcript', async () => {
    const store = makeStore()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    detail.mockRejectedValueOnce(Object.assign(new Error('HTTP 503'), { status: 503 }))
    const view = render(<Pane store={store} qc={qc} />)
    await waitFor(() => expect(view.getByTestId('chat-pane-hydrate-error')).toBeTruthy())
    expect(landingHydrated.last).toBe(false)

    // The reconnect's catch-up warms every mounted pane (reconnectCatchUp.ts).
    await act(async () => { await store.dispatch(warmSlotCache(SLOT)) })
    await waitFor(() => expect(view.getByText('hello')).toBeTruthy())
    expect(view.queryByTestId('chat-pane-hydrate-error')).toBeNull()
    // The landed page also sets the hydrated latch the unread landing waits on.
    await waitFor(() => expect(landingHydrated.last).toBe(true))
  })

  it('keeps the notice, and its Retry, while no page has landed', async () => {
    const store = makeStore()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    detail.mockRejectedValueOnce(Object.assign(new Error('HTTP 503'), { status: 503 }))
    const view = render(<Pane store={store} qc={qc} />)
    await waitFor(() => expect(view.getByTestId('chat-pane-hydrate-error')).toBeTruthy())
    expect(view.queryByText('hello')).toBeNull()
    expect(landingHydrated.last).toBe(false)

    await act(async () => { view.getByText('Retry').click() })
    await waitFor(() => expect(view.getByText('hello')).toBeTruthy())
    expect(view.queryByTestId('chat-pane-hydrate-error')).toBeNull()
  })
})
