/**
 * `ChatPanel`'s `hide={['followUps']}` on the real chat page: the follow-up
 * chips and the composer's Tab suggestion of the first option are not mounted
 * under the panel's hide context, and both show without it. The reply that
 * carries the options is still drawn, so the app can read them itself. The same
 * real page also tells a panel's `onStatus` listener which messages it drew.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { store as appStore } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer, { addSlotOptimistic } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { ChatPanelAttachContext, type PanelFileIntake } from '../app-sdk/chatPanelAttachContext'
import { ChatPanelHideContext } from '../app-sdk/chatPanelHideContext'
import { ChatPanelTranscriptContext } from '../app-sdk/chatPanelTranscriptContext'
import type { ChatPanelHideKey } from '../app-sdk/chatEmbedHide'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))

const ASSISTANT = { role: 'assistant', content: 'Ready to proceed.\n\n[OPTIONS: Deploy | Roll back]', cls: '' }
const slotRow = {
  key: 'slot-a', messages: 1, running: false, mode: '',
  pending_approval: false, waiting_for_input: false, last_activity_ts: undefined, subagents_running: false,
}
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockImplementation(() => Promise.resolve([slotRow])),
    chatSlotDetail: vi.fn().mockImplementation(() => Promise.resolve({ messages: [ASSISTANT], running: false, has_more: false, total: 1 })),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
    suggestions: vi.fn().mockResolvedValue({ suggestions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({ quick_send: false, decisions_enabled: false }),
    getDecisionsConsent: vi.fn().mockResolvedValue({ permits: false }),
    chatFolders: vi.fn().mockResolvedValue([]),
    tagColumns: vi.fn().mockResolvedValue([]),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
// Split View's grid draws its own panes; the single-chat transcript is what is checked.
vi.mock('../components/SessionGridView', () => ({ default: () => <div data-testid="session-grid" /> }))
// Holds the virtualizer's restore gate up, as a reading-position restore does while
// the transcript waits hidden behind its skeleton.
const restoring = vi.hoisted(() => ({ on: false }))
vi.mock('../hooks/virtualizer/useVirtualChat', async (importOriginal) => {
  const real = await importOriginal<typeof import('../hooks/virtualizer/useVirtualChat')>()
  return {
    ...real,
    useVirtualChat: (...args: Parameters<typeof real.useVirtualChat>) => {
      const virt = real.useVirtualChat(...args)
      return restoring.on ? { ...virt, restoreGate: true } : virt
    },
  }
})
// The page's Split View setter, captured so a test can enter Split View.
const splitControl = vi.hoisted(() => ({ set: undefined as ((on: boolean) => void) | undefined }))
vi.mock('../pages/chat/page/activeSlotState', async (importOriginal) => {
  const real = await importOriginal<typeof import('../pages/chat/page/activeSlotState')>()
  return {
    ...real,
    useActiveSlotState: (...args: Parameters<typeof real.useActiveSlotState>) => {
      const state = real.useActiveSlotState(...args)
      splitControl.set = state.setSplitMode
      return state
    },
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'

const restoreApiDefaults = captureMockDefaults(api)

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true, slots: [slotRow],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages: [ASSISTANT],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false, followups: {},
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

let mounted: ReturnType<typeof makeStore>

async function renderChat(
  hide?: readonly ChatPanelHideKey[],
  report?: (messages: readonly unknown[] | null) => void,
  embedMode: 'chat' | undefined = 'chat',
  intake?: { current: PanelFileIntake | null },
) {
  const store = mounted = makeStore()
  vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const bare = <MemoryRouter><ChatPage embedded embedMode={embedMode} noUrlSync={embedMode ? true : undefined} /></MemoryRouter>
  const chat = intake ? <ChatPanelAttachContext.Provider value={intake}>{bare}</ChatPanelAttachContext.Provider> : bare
  const page = report ? <ChatPanelTranscriptContext.Provider value={report}>{chat}</ChatPanelTranscriptContext.Provider> : chat
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            {hide ? <ChatPanelHideContext.Provider value={hide}>{page}</ChatPanelHideContext.Provider> : page}
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByText(/Ready to proceed\./)).toBeTruthy())
  return screen.getByLabelText('Message input') as HTMLTextAreaElement
}

beforeEach(() => {
  restoreApiDefaults()
  sessionStorage.clear()
  localStorage.clear()
})

afterEach(() => vi.restoreAllMocks())

describe('ChatPanel hide on the full chat', { timeout: 20_000 }, () => {
  it('shows the chips and the Tab suggestion when nothing is hidden', async () => {
    const input = await renderChat()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Deploy' })).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Roll back' })).toBeTruthy()
    expect(input.placeholder).toContain('Deploy')
  })

  it('mounts no chips and no Tab suggestion with followUps hidden', async () => {
    const input = await renderChat(['followUps'])
    // The same composer render that would carry the suggestion has settled.
    await waitFor(() => expect(input.placeholder).not.toBe(''))
    expect(screen.queryByRole('button', { name: 'Deploy' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Roll back' })).toBeNull()
    expect(input.placeholder).not.toContain('Deploy')
  })

  it("uploads a file the panel's attachRef hands in and shows it as a chip, sending nothing", async () => {
    vi.mocked(api.uploadFiles).mockResolvedValue({ paths: ['/data/uploads/capture.png'] })
    const intake: { current: PanelFileIntake | null } = { current: null }
    await renderChat(undefined, undefined, 'chat', intake)
    await waitFor(() => expect(intake.current).not.toBeNull())
    const shot = new File(['x'], 'capture.png', { type: 'image/png' })
    await act(async () => { intake.current!([shot]) })
    expect(vi.mocked(api.uploadFiles).mock.calls.map(call => call[0])).toEqual([[shot]])
    await waitFor(() => expect(document.body.innerHTML).toContain('capture.png'))
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it("puts the panel's file into the session the person chose since the panel opened", async () => {
    const intake: { current: PanelFileIntake | null } = { current: null }
    await renderChat(undefined, undefined, undefined, intake)
    await waitFor(() => expect(intake.current).not.toBeNull())
    vi.mocked(api.uploadFiles).mockResolvedValue({ paths: ['/data/uploads/capture.png'] })
    const shot = new File(['x'], 'capture.png', { type: 'image/png' })
    await act(async () => {
      mounted.dispatch(addSlotOptimistic({ ...slotRow, key: 'slot-b' } as unknown as Parameters<typeof addSlotOptimistic>[0]))
      mounted.dispatch({ type: 'chat/setActiveSlot', payload: 'slot-b' })
    })
    await act(async () => { intake.current!([shot]) })
    await waitFor(() => expect(document.body.innerHTML).toContain('capture.png'))
  })

  it("tells the panel's onStatus the messages its rows were drawn from", async () => {
    const report = vi.fn()
    await renderChat(undefined, report)
    await waitFor(() => expect(report).toHaveBeenLastCalledWith([expect.objectContaining({ content: ASSISTANT.content })]))
  })

  it('reports no drawn rows while a restore hides the transcript', async () => {
    restoring.on = true
    try {
      const report = vi.fn()
      await renderChat(undefined, report)
      expect(screen.getByText(/Ready to proceed\./)).toBeTruthy()
      expect(report).toHaveBeenCalled()
      expect(report).toHaveBeenLastCalledWith(null)
      expect(report).not.toHaveBeenCalledWith(expect.any(Array))
    } finally {
      restoring.on = false
    }
  })

  it('reports no drawn rows once Split View replaces the single-chat transcript', async () => {
    const config = vi.mocked(api.dashboardConfig)
    config.mockResolvedValue({ quick_send: false, decisions_enabled: false, session_grid: true } as never)
    const report = vi.fn()
    // A panel without conversationOnly mounts the page with its own chrome, Split View included.
    await renderChat(undefined, report, undefined)
    await waitFor(() => expect(report).toHaveBeenLastCalledWith([expect.objectContaining({ content: ASSISTANT.content })]))
    await waitFor(() => expect(config).toHaveBeenCalled())
    // Entering Split View, as the title bar's Split control does.
    await act(async () => { splitControl.set?.(true) })
    expect(await screen.findByTestId('session-grid')).toBeTruthy()
    expect(report).toHaveBeenLastCalledWith(null)
  })
})
