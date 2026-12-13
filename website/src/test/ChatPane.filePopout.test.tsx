import type { ReactNode } from 'react'
import { render, screen, act } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* A file link's "Pop out to window" in a pane opens the file for THAT pane's
 * chat: the transcript the link sits in, as its "Open in side panel" does in a
 * split pane. The host names the chat its side panel shows, which in split view
 * is another pane's, and the window's reads and saves are judged for the chat
 * it names. A page with no side-panel host leaves the pane with none. */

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
    chatSlotAgent: vi.fn().mockResolvedValue(undefined),
  },
  SEARCH_MIN_CHARS: 2,
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }], defaultAgent: 'default' }) }))
// The transcript's renderer stands in for a file link's menu: it shows the
// chat a pop-out would name, or that there is none.
vi.mock('../components/MarkdownRenderer', async () => {
  const { useFilePopout } = await import('../components/filePopoutContext')
  return {
    default: function MarkdownStub() {
      const popout = useFilePopout('/repo/notes.md')
      return <span data-testid="popout-chat">{popout ? `pops out for ${popout.chat}` : 'no pop-out'}</span>
    },
  }
})
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { FilePopoutHost } from '../components/FilePopoutHost'
import { api } from '../api/client'

const MESSAGES = [
  { role: 'assistant', content: 'see `/repo/notes.md`', cls: '', ts: '2026-09-08T08:00:00Z' },
]

function makeStore(slotKey: string) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: slotKey, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

async function renderPane(slotKey: string, hostSlot: string | null | undefined) {
  ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockResolvedValue({ messages: MESSAGES, running: false, has_more: false, total: MESSAGES.length })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = makeStore(slotKey)
  await act(async () => {
    render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              {hostSlot === undefined
                ? <ChatPane slotKey={slotKey} onFileOpen={vi.fn()} />
                : (
                  <FilePopoutHost slot={hostSlot}>
                    <ChatPane slotKey={slotKey} onFileOpen={vi.fn()} />
                  </FilePopoutHost>
                )}
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
  })
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ChatPane file pop-out', () => {
  it('pops a file out for the pane\'s own chat, not the one the host shows', async () => {
    await renderPane('pane-popout-1', 'host-chat')
    expect((await screen.findByTestId('popout-chat')).textContent).toBe('pops out for pane-popout-1')
  })

  it('offers no pop-out when no side-panel host is above', async () => {
    await renderPane('pane-popout-2', undefined)
    expect((await screen.findByTestId('popout-chat')).textContent).toBe('no pop-out')
  })
})
