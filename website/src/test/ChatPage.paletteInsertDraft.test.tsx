import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setActiveSlot } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { installSoftNavigate, __resetNavSeamForTests } from '../utils/errorReport'
import { __resetSteerTakeBacksForTests } from '../hooks/useSteerRetract'
import { __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { usePaletteActions } from '../components/commandPalette/paletteActions'
import { api } from '../api/client'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 }),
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
    retractSteer: vi.fn().mockResolvedValue({ ok: true, pending: true }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'new-slot', title: 'new-slot', messages: 0, running: false }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
    knowledgeSearch: vi.fn().mockResolvedValue({ query: 'Notes', results: [], total_tokens: 0, max_tokens: 0 }),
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

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'

function makeStore(activeSlot: string, keys: string[]) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slots: keys.map(key => ({ key, messages: 1, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false, slotRun: {},
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

/** The real palette hook, as the Prompts and Skills tabs use it on Enter. */
function PaletteInsert({ token }: { token: string }) {
  const { insertToken } = usePaletteActions()
  return <button type="button" onClick={() => insertToken(token)}>palette insert</button>
}

async function renderPage(store: ReturnType<typeof makeStore>, token: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /><PaletteInsert token={token} /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy(), { timeout: 5_000 })
}

const input = () => screen.getByLabelText('Message input') as HTMLTextAreaElement
const storedDrafts = () => JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}') as Record<string, string>
const press = async () => { await act(async () => { fireEvent.click(screen.getByText('palette insert')) }) }
const send = async () => { await act(async () => { fireEvent.keyDown(input(), { key: 'Enter' }) }) }

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.clear()
  __resetNavSeamForTests()
  __resetSteerTakeBacksForTests()
  resetDrafts()
  installSoftNavigate(() => {})
})

afterEach(() => {
  __resetNavSeamForTests()
  vi.restoreAllMocks()
})

describe('command palette insert into the open chat', { timeout: 15_000 }, () => {
  it('keeps the text already typed in the composer', async () => {
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '$review-skill')
    fireEvent.change(input(), { target: { value: 'please check the failing test in' } })
    await press()
    await waitFor(() => expect(input().value).toContain('$review-skill'), { timeout: 5_000 })
    expect(input().value).toBe('please check the failing test in\n\n$review-skill')
    await waitFor(() => expect(storedDrafts()['slot-a']).toBe('please check the failing test in\n\n$review-skill'), { timeout: 5_000 })
  })

  it('keeps a long typed draft (200 KB)', async () => {
    const long = 'x'.repeat(200_000)
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '$review-skill')
    fireEvent.change(input(), { target: { value: long } })
    await press()
    await waitFor(() => expect(input().value).toContain('$review-skill'), { timeout: 5_000 })
    expect(input().value).toBe(`${long}\n\n$review-skill`)
  })

  it('puts the token in an empty composer as before', async () => {
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '$review-skill')
    await press()
    await waitFor(() => expect(input().value).toBe('$review-skill'), { timeout: 5_000 })
  })

  it('leaves another chat\'s draft alone', async () => {
    const store = makeStore('slot-a', ['slot-a', 'slot-b'])
    await renderPage(store, '$review-skill')
    fireEvent.change(input(), { target: { value: 'draft A' } })
    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    fireEvent.change(input(), { target: { value: 'draft B' } })
    await press()
    await waitFor(() => expect(input().value).toContain('$review-skill'), { timeout: 5_000 })
    expect(input().value).toBe('draft B\n\n$review-skill')
    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    expect(input().value).toBe('draft A')
    await waitFor(() => expect(storedDrafts()['slot-a']).toBe('draft A'), { timeout: 5_000 })
  })

  it('puts a prompt in front of the typed text, so the sent message still starts with it', async () => {
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '@my-prompt')
    fireEvent.change(input(), { target: { value: 'summarize this' } })
    await press()
    await waitFor(() => expect(input().value).toBe('@my-prompt\n\nsummarize this'), { timeout: 5_000 })
    await send()
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1), { timeout: 5_000 })
    expect(vi.mocked(api.sendChat).mock.calls[0][0]).toBe('@my-prompt\n\nsummarize this')
  })

  it('puts a knowledge row in front of the typed text, searches its title and keeps the text', async () => {
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '@knowledge Notes')
    fireEvent.change(input(), { target: { value: 'summarize this\nand that' } })
    await press()
    await waitFor(() => expect(input().value).toBe('@knowledge Notes\n\nsummarize this\nand that'), { timeout: 5_000 })
    await send()
    await waitFor(() => expect(api.knowledgeSearch).toHaveBeenCalledWith('Notes', 'slot-a'), { timeout: 5_000 })
    expect(api.sendChat).not.toHaveBeenCalled()
    expect(input().value).toBe('summarize this\nand that')
  })

  it('inserts twice without losing the first token or the draft', async () => {
    const store = makeStore('slot-a', ['slot-a'])
    await renderPage(store, '$review-skill')
    fireEvent.change(input(), { target: { value: 'notes' } })
    await press()
    await press()
    await waitFor(() => expect(input().value).toBe('notes\n\n$review-skill\n\n$review-skill'), { timeout: 5_000 })
  })
})
