/**
 * A Bot's chat (the Members page thread) draws no Background tasks bar: its
 * running tasks are rows of the Bot's Sessions list (`MateSessionsList`).
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import { api } from '../api/client'
import ChatPane from './ChatPane'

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
    backgroundTasks: vi.fn(),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

const SLOT = 'member-rtbot.memory-1'

const RUNNING = {
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, wake_paused_until: null,
  tasks: [{
    id: 'job-1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'sleep 900', status: 'running',
    stop_reason: null, started_at: '2026-12-20T19:00:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'job-1', can_cancel: true, can_read_output: true, updated_at: '',
  }],
} as unknown as Awaited<ReturnType<typeof api.backgroundTasks>>

afterEach(() => { cleanup(); localStorage.clear() })

describe('ChatPane background tasks in a Bot chat', () => {
  const renderPane = (crewmate?: { name: string }) => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
    })
    vi.mocked(api.backgroundTasks).mockResolvedValue(RUNNING)
    const store = configureStore({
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
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <Provider store={store}>
        <QueryClientProvider client={client}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey={SLOT} frameless crewmate={crewmate} historyKnown={false} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
  }

  it('draws no bar and no Stop above the composer while a job runs', async () => {
    renderPane({ name: 'rtbot' })
    await waitFor(() => expect(screen.getByTestId('composer-status-stack')).toBeInTheDocument())
    // The pane's reads settle first, so a bar that reads the job list would be up.
    for (let i = 0; i < 20; i++) await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('activity-dock')).toBeNull()
    expect(screen.queryByTestId('background-task-stop')).toBeNull()
  })
})
