import { afterEach, describe, it, expect, vi } from 'vitest'
import type { ReactNode } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

/* A Split View pane draws a project-changed capability card with the same fix
 * the single-chat page offers: switch THIS pane's chat to the bot's project, or
 * open THIS pane's project picker when the row names none. The pane withholds
 * it where the page would: on an embedded or popout host and on a chat that
 * does not run on this machine. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
const chatSlotDetail = vi.hoisted(() => vi.fn())
const chatSlotProject = vi.hoisted(() => vi.fn(async (_slot: string, path: string) => ({ project: path })))
const chatSlotEnvironment = vi.hoisted(() => vi.fn(async () => ({ profile: null })))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail,
    chatSlotProject,
    chatSlotEnvironment,
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    crewWorkers: vi.fn().mockResolvedValue({ root: 'root-1', workers: [] }),
    projectGit: vi.fn().mockResolvedValue({ path: '/work/demo', repo: false }),
    projectAwsProfile: vi.fn().mockResolvedValue({ path: '/work/demo', profile: null, boundDir: null, profiles: [], status: null }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../components/ProjectPicker', () => ({
  default: ({ open }: { open: boolean }) => (open ? <div data-testid="project-picker" /> : null),
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'

const refusal = (project?: string) => ({
  role: 'error', content: 'project_identity_changed: x', ts: '2026-01-01T00:00:01Z',
  meta: { code: 'project_identity_changed', member: 'reviewer', ...(project ? { project } : {}) },
})

function renderPane(slot: Record<string, unknown>, project: string | undefined, noSignIn = false) {
  chatSlotDetail.mockResolvedValue({ messages: [{ role: 'user', content: 'hi', ts: '2026-01-01T00:00:00Z' }, refusal(project)], running: false, has_more: false, total: 2 })
  const base = chatReducer(undefined, { type: '@@init' })
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      chat: { ...base, activeSlot: 'main', messages: [] } as RootState['chat'],
      dashboard: {
        status: null, connected: true, slotsLoaded: true, unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
        slots: [
          { key: 'main', messages: 0, running: false, project: '/work/main' },
          { key: 'p1', messages: 2, running: false, title: 'Pane', project: '/work/demo', ...slot },
        ],
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  render(
    <Provider store={store}><QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ThemeProvider><MemoryRouter>
      <ChatPane slotKey="p1" noSignIn={noSignIn} />
    </MemoryRouter></ThemeProvider></QueryClientProvider></Provider>,
  )
}

describe("a Split View pane's project-changed card", () => {
  afterEach(() => { vi.clearAllMocks() })

  it("switches the pane's own chat to the project the row names", async () => {
    renderPane({}, '/work/bot')
    fireEvent.click(await screen.findByTestId('error-card-switch-project'))
    await waitFor(() => expect(chatSlotProject).toHaveBeenCalledWith('p1', '/work/bot'))
  })

  it("opens the pane's own project picker when the row names no project", async () => {
    renderPane({}, undefined)
    fireEvent.click(await screen.findByTestId('error-card-switch-project'))
    expect(screen.getByTestId('project-picker')).toBeInTheDocument()
  })

  it('offers no switch on a remote chat', async () => {
    renderPane({ executor: 'remote' }, '/work/bot')
    expect(await screen.findByTestId('error-card')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-switch-project')).toBeNull()
  })

  it('offers no switch where the host withholds it (embedded or popout)', async () => {
    renderPane({}, '/work/bot', true)
    expect(await screen.findByTestId('error-card')).toBeInTheDocument()
    // Let the pane's runs-here read settle first, so a missing host check would show.
    await waitFor(() => expect(chatSlotEnvironment).toHaveBeenCalled())
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByTestId('error-card-switch-project')).toBeNull()
  })
})
