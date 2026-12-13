/**
 * The chat page's own pick (a first visit with no remembered chat, or after the
 * open chat closed) never lands on a Crew Mode crew member: it is its
 * conductor's to show (`autoOpenRows` in `lib/crewMode.ts`). A crew member the
 * person opens on purpose stays open. On a Shared Crew its fallback to the
 * first chat also skips a session another person started (`sharedCrewLanding`).
 *
 * Same child stubs and preload as ChatPage.sidGesture; kept apart from
 * ChatPage.sid so that file stays under the line cap.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { fetchSlots, sseSlots } from '../store/dashboardSlice'
import { api } from '../api/client'

const safeReload = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/safeReload', () => ({ isSafeReload: () => safeReload.on, captureSafeReload: () => safeReload.on }))

vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null, UserMessage: () => null, CronAckBar: () => null, NotificationItem: () => null, PinnedPrompt: () => null }))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../api/client', () => ({
  api: Object.fromEntries(
    ['sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
     'deleteSession', 'agentDetail', 'approveChatSlot', 'chatSlotAgent', 'chatSlotModel',
     'chatSlotWorkspace', 'models', 'planFromChat', 'renameSlot',
     'resolveApproval', 'screenshot', 'slackChannels', 'slackLink', 'spawnList',
     'stopChatSlot', 'uploadFiles', 'voiceSynthesize', 'workspaces', 'chatSlots',
     'notifications', 'status', 'generateTitle', 'kirocrewConfig', 'agentResolvedModel',
     'chatSlotsUnrestored', 'sessionsNamed', 'setSlotColor', 'sharedCrewCapabilities', 'sharedCrewMode'].map(k => [k, vi.fn().mockResolvedValue(
      k === 'chatSlotDetail' ? { messages: [], has_more: false, total: 0 } : {}
    )])
  ),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
import ChatPage from '../pages/ChatPage'

const slot = (key: string): ChatSlot => ({ key, title: key, messages: 0, running: false, mode: '', created: '', last_ts: '' })

/** The same preload as ChatPage.sid, on *activeSlot*. */
function makeStore(activeSlot: string | null, slots: ChatSlot[], slotsLoaded = slots.length > 0) {
  return createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots, slotsLoaded, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    },
    chat: {
      activeSlot, messages: [], slotCursorKey: null, slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'logs', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false, slotRun: {},
    },
  } as unknown as Partial<RootState>)
}

function renderChatPage(store: ReturnType<typeof createTestStore>, route = '/chat') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <Routes><Route path="/chat/:slug?" element={<ChatPage />} /></Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.clearAllMocks()
  safeReload.on = false
  localStorage.clear()
  const shared = api as unknown as Record<'sharedCrewCapabilities' | 'sharedCrewMode', ReturnType<typeof vi.fn>>
  shared.sharedCrewCapabilities.mockResolvedValue({})
  shared.sharedCrewMode.mockResolvedValue({})
})


describe('ChatPage opens no Crew Mode crew member on its own', () => {
  it('picks the conductor, not the crew member listed first', async () => {
    const member = { ...slot('chat-9-900'), crew_root: 'chat-8-800' } as ChatSlot
    const root = { ...slot('chat-8-800'), crew_mode_root: true } as ChatSlot
    const store = makeStore(null, [member, root])
    renderChatPage(store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-8-800'))
  })

  it('waits for the edition lock before its first pick, then picks the conductor', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    const member = { ...slot('chat-9-900'), crew_root: 'chat-8-800' } as ChatSlot
    const root = { ...slot('chat-8-800'), crew_mode_root: true } as ChatSlot
    const store = makeStore(null, [member, root])
    renderChatPage(store)
    // Settle the page's first render, then confirm it picked nothing yet.
    await waitFor(() => expect(store.getState().dashboard.slotsLoaded).toBe(true))
    expect(store.getState().chat.activeSlot).toBeNull()
    act(() => { __setFeaturePreviewLockKnownForTests(true) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-8-800'))
  })
})

const ME = 'p_me'
const person = (id: string) => ({ id, kind: 'human', display: { name: id, login: '', captured_at: null } })
const startedBy = (key: string, id: string) =>
  ({ ...slot(key), attribution: { schema_version: 1, availability: 'recorded', creator: person(id), created_at: 1 } }) as ChatSlot
const mocked = api as unknown as Record<'sharedCrewCapabilities' | 'sharedCrewMode' | 'createChatSlot', ReturnType<typeof vi.fn>>
/** A Crew whose attribution is usable with the Shared Crew preview off, and
 *  whose mode read answers *mode* (a promise, so a test can hold it). */
function crew(mode: () => Promise<unknown>) {
  mocked.sharedCrewCapabilities.mockResolvedValue({ attribution: 'available', shared_crew_preview: false })
  mocked.sharedCrewMode.mockImplementation(mode)
}
const network = { mode: 'network', viewer: person(ME), viewer_ids: [ME] }
function held() {
  let answer!: (v: unknown) => void
  return { promise: new Promise(resolve => { answer = resolve }), answer }
}
/** Let the page's queries and effects run out. */
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })

describe('ChatPage on a Shared Crew opens no session another person started on its own', () => {
  it('skips the other person\'s newest once the mode answers, with the preview off', async () => {
    const mode = held()
    crew(() => mode.promise)
    const store = makeStore(null, [startedBy('chat-x', 'p_other'), startedBy('chat-y', ME)])
    renderChatPage(store)
    await settle()
    expect(store.getState().chat.activeSlot).toBeNull()
    await waitFor(() => expect(mocked.sharedCrewMode).toHaveBeenCalled())
    expect(store.getState().chat.activeSlot).toBeNull()
    await act(async () => { mode.answer(network) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-y'))
  })

  it('lands on the first chat as before in a personal Crew', async () => {
    crew(async () => ({ ...network, mode: 'personal' }))
    const store = makeStore(null, [startedBy('chat-x', 'p_other'), startedBy('chat-y', ME)])
    renderChatPage(store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-x'))
  })

  it('picks at once as before when the mode read fails', async () => {
    crew(async () => { throw new Error('mode unavailable') })
    const store = makeStore(null, [startedBy('chat-x', 'p_other'), startedBy('chat-y', ME)])
    renderChatPage(store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-x'))
  })

  it('creates one chat when only other people\'s sessions are listed, then shows the empty state', async () => {
    crew(async () => network)
    mocked.createChatSlot.mockResolvedValueOnce(slot('chat-new'))
    const others = [startedBy('chat-x', 'p_other'), startedBy('chat-z', 'p_third')]
    const store = makeStore(null, others)
    renderChatPage(store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new'))
    expect(mocked.createChatSlot).toHaveBeenCalledTimes(1)
    // The new chat leaves the list with no `removed` patch: a later pick on
    // this page finds nothing it may open and creates no second chat.
    // A list reply that omits a just-created chat is what ends its carry-over.
    ;(api.chatSlots as ReturnType<typeof vi.fn>).mockResolvedValueOnce(others)
    act(() => { store.dispatch(sseSlots(others)) })
    await act(async () => { await store.dispatch(fetchSlots()) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBeNull())
    await settle()
    expect(store.getState().chat.activeSlot).toBeNull()
    expect(mocked.createChatSlot).toHaveBeenCalledTimes(1)
  })

  it('opens nothing on a crash-recovery reload', async () => {
    safeReload.on = true
    crew(async () => network)
    const store = makeStore(null, [startedBy('chat-x', 'p_other'), startedBy('chat-y', ME)])
    renderChatPage(store)
    await waitFor(() => expect(store.getState().dashboard.slotsLoaded).toBe(true))
    await settle()
    expect(store.getState().chat.activeSlot).toBeNull()
    expect(mocked.createChatSlot).not.toHaveBeenCalled()
  })

  it('restores a stored chat another person started without waiting for the mode', async () => {
    crew(() => held().promise)
    localStorage.setItem('mc-active-slot-chat', 'chat-x')
    const store = makeStore(null, [startedBy('chat-x', 'p_other'), startedBy('chat-y', ME)])
    renderChatPage(store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-x'))
  })

  it('opens the hub\'s hinted chat another person started without waiting for the mode', async () => {
    crew(() => held().promise)
    const store = makeStore(null, [startedBy('chat-y', ME), startedBy('chat-x', 'p_other')])
    renderChatPage(store, '/chat?lastSid=chat-x')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-x'))
  })
})
