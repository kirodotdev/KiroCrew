/**
 * A split pane's model chip, for a chat with no model of its own before its first turn, names the
 * model its agent resolves to, as the composer chip of the same chat does.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    chatSlotSelectionCapabilities: vi.fn().mockResolvedValue({ known: false }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: {} }),
    models: vi.fn().mockResolvedValue([{ model_name: 'auto' }, { model_name: 'claude-fable-5.1' }, { model_name: 'claude-opus-5-5' }]),
    agentResolvedModel: vi.fn().mockResolvedValue({ model: 'claude-fable-5.1', pinned: true, agent_model: true }),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }, { name: 'helper' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { api } from '../api/client'

function renderPane(slot: Record<string, unknown>) {
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: 'member-helper', messages: 0, running: false, mode: '', agent: 'helper', model: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined, ...slot }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane slotKey="member-helper" />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('ChatPane model chip — a chat with no model of its own', () => {
  afterEach(() => { vi.mocked(api.agentResolvedModel).mockClear() })

  it('names the model its agent resolves to before the first turn, not auto', async () => {
    renderPane({})
    // The agent pins its own model, so the chip marks it as the agent's (`modelChipMarker`).
    expect(await screen.findByTitle(/runs on the model its agent sets \(claude-fable-5\.1\)/, {}, { timeout: 5000 })).toBeInTheDocument()
    expect(vi.mocked(api.agentResolvedModel)).toHaveBeenCalledWith('helper', undefined, undefined)
  })

  it('keeps naming the model an engine promotion moved its session onto', async () => {
    renderPane({ served_model: 'claude-opus-5-5', engine_promoted_model: 'claude-opus-5-5' })
    expect(await screen.findByTitle(/^Model: claude-opus-5-5(?: ·|$)/, {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('asks nothing for a chat that holds its own model', async () => {
    renderPane({ model: 'claude-opus-5-5' })
    expect(await screen.findByTitle(/^Model: claude-opus-5-5(?: ·|$)/, {}, { timeout: 5000 })).toBeInTheDocument()
    expect(vi.mocked(api.agentResolvedModel)).not.toHaveBeenCalledWith('helper', undefined, undefined)
  })
})
