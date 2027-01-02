/** The chat page's own pick while the gateway still restores chats after a start: it
 *  waits for the chat this window remembers, makes no new chat, and calls no linked
 *  chat missing. Same child stubs and preload as ChatPage.crewAutoOpen. */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'
import { fetchSlots, sseConnected, sseSlotListHolds, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
import { switchSlot } from '../store/chatSlice'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { noteFeaturePreviewLockKnown } from '../utils/editionLocks'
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
function makeStore(slots: ChatSlot[], dashboard: Partial<RootState['dashboard']> = {}) {
  const activeSlot = null
  return createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots, slotsLoaded: slots.length > 0, slotsListPartial: true, slotsHoldChannels: true, slotsRestoring: [1, 3], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      ...dashboard,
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

let qc: QueryClient

function renderChatPage(store: ReturnType<typeof createTestStore>, route = '/chat') {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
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

// The page's first pick waits for the Feature Previews lock; this gateway has told it.
beforeEach(() => {
  noteFeaturePreviewLockKnown()
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({} as never)
  vi.mocked(api.sharedCrewMode).mockResolvedValue({} as never)
})

afterEach(() => {
  vi.clearAllMocks()
  safeReload.on = false
  localStorage.clear()
})


type Store = ReturnType<typeof makeStore>
const active = (store: Store) => store.getState().chat.activeSlot
/** Wait, under `act`, for what the page's own pick waits on besides the list: the
 *  Feature Previews lock (known, `beforeEach`) and the Shared Crew capabilities read. */
const settle = () => waitFor(() => {
  expect(qc.getQueryState(sharedCrewKeys.capabilities)?.status).toBe('success')
})
/** Whether the page started a new chat: the request, or the create still on its way. */
const created = (store: Store) =>
  vi.mocked(api.createChatSlot).mock.calls.length > 0 || store.getState().chat.creatingSlot === true
/** A `slots` frame as the WebSocket hook applies it; *restoring* is its count. */
const push = (store: Store, slots: ChatSlot[], restoring: [number, number] | null | undefined, partial = true, holdChannels = partial) => act(() => {
  store.dispatch(sseSlotListHolds({ heldKeys: [], holdChannels }))
  store.dispatch(sseSlotsPartial(partial))
  store.dispatch(sseSlotsRestoring(restoring ?? null))
  store.dispatch(sseSlots(slots))
})

describe('ChatPage while chats are being restored', () => {
  it('waits for the remembered chat instead of opening another one', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-2-200')
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store)
    await settle()
    expect(active(store)).toBeNull()

    push(store, [slot('chat-1-100'), slot('chat-2-200')], [2, 3])
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
    push(store, [slot('chat-3-300'), slot('chat-1-100'), slot('chat-2-200')], null, false)
    await settle()
    expect(active(store)).toBe('chat-2-200')
  })

  it('waits for the remembered chat when the HTTP list lands before the first socket opens', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-2-200')
    const store = makeStore([slot('chat-1-100')],
      { connected: false, firstSocketPending: true, slotsListPartial: false, slotsHoldChannels: false, slotsRestoring: null })
    renderChatPage(store)
    await settle()
    expect(active(store)).toBeNull()
    act(() => { store.dispatch(sseConnected()) })
    push(store, [slot('chat-1-100'), slot('chat-2-200')], [2, 3])
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('opens another chat once the open tabs are through without it', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-2-200')
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store)
    await settle()
    push(store, [slot('chat-1-100')], null)
    await waitFor(() => expect(active(store)).toBe('chat-1-100'))
  })

  it('opens another chat at once when the remembered one is listed but may not open by itself', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-2-200')
    const store = makeStore([slot('chat-1-100'), { ...slot('chat-2-200'), slack_list_hidden: true }])
    renderChatPage(store)
    await waitFor(() => expect(active(store)).toBe('chat-1-100'))
  })

  it('makes no new chat until the list is complete', async () => {
    const store = makeStore([])
    renderChatPage(store)
    await settle()
    act(() => { store.dispatch(fetchSlots.fulfilled([], 'r1')) })
    await settle()
    expect(created(store)).toBe(false)

    push(store, [], null, false)
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('opens the chat an address names once it is back', async () => {
    const wanted = { ...slot('chat-2-200'), title: 'Alpha plan' }
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    push(store, [slot('chat-1-100'), wanted], null, false)
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('holds an address by title until every chat is back, then picks as on a full list', async () => {
    // A Bot's session of the same title comes back first; the ordinary chat ranks above it.
    const bot = { ...slot('chat-1-100'), title: 'Alpha plan', mate_root: 'member-a' } as ChatSlot
    const wanted = { ...slot('chat-2-200'), title: 'Alpha plan' }
    const store = makeStore([bot])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    push(store, [bot, wanted], [2, 3])
    await settle()
    expect(active(store)).toBeNull()
    push(store, [bot, wanted], null, false)
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('leaves a held address behind once the person opens another chat', async () => {
    const wanted = { ...slot('chat-2-200'), title: 'Alpha plan' }
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    await act(async () => { await store.dispatch(switchSlot('chat-1-100')) })
    push(store, [slot('chat-1-100'), wanted], null, false)
    await settle()
    expect(active(store)).toBe('chat-1-100')
  })

  it('keeps an address on a Shared Crew while only another person\'s chat of that title is back', async () => {
    const person = (id: string) => ({ id, kind: 'human', display: { name: id, login: '', captured_at: null } })
    const by = (key: string, title: string, id: string) => ({
      ...slot(key), title,
      attribution: { schema_version: 1, availability: 'recorded', creator: person(id), created_at: 1 },
    }) as ChatSlot
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ attribution: 'available', shared_crew_preview: false } as never)
    vi.mocked(api.sharedCrewMode).mockResolvedValue({ mode: 'network', viewer: person('p_me'), viewer_ids: ['p_me'] } as never)
    const theirs = by('chat-1-100', 'Alpha plan', 'p_other')
    const mine = by('chat-2-200', 'Alpha plan', 'p_me')
    // The page must not land on this one while the linked chat may still come.
    const another = by('chat-3-300', 'Beta', 'p_me')
    const store = makeStore([theirs, another])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    await waitFor(() => expect(api.sharedCrewMode).toHaveBeenCalled())
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    expect(active(store)).toBeNull()
    expect(created(store)).toBe(false)
    push(store, [theirs, another, mine], null, false)
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('makes a new chat once the restore is through, though a chat that could not be read keeps the list partial', async () => {
    const store = makeStore([])
    renderChatPage(store)
    await settle()
    act(() => { store.dispatch(fetchSlots.fulfilled([], 'r1')) })
    // The first channel pass could not list every channel chat: the list stays partial
    // and holds every channel chat, but nothing more is on its way.
    push(store, [], undefined, true, true)
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('makes no new chat from an HTTP list read before the socket sent its own', async () => {
    const store = makeStore([])
    renderChatPage(store)
    await settle()
    act(() => {
      store.dispatch(sseConnected())
      store.dispatch(fetchSlots.fulfilled([], 'r1'))
    })
    await settle()
    expect(store.getState().dashboard.slotsLoaded).toBe(true)
    expect(created(store)).toBe(false)

    push(store, [], [0, 0])
    await settle()
    expect(created(store)).toBe(false)
    push(store, [], undefined, false)
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('keeps an address while the gateway has not read its open tabs yet', async () => {
    const wanted = { ...slot('chat-2-200'), title: 'Alpha plan' }
    const store = makeStore([slot('chat-1-100')])
    // Before the open-tab registry is read the gateway names the restore with no count.
    push(store, [slot('chat-1-100')], [0, 0])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    push(store, [slot('chat-1-100'), wanted], null, false)
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('waits for the chat a hub pane names before opening the remembered one', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-1-100')
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store, '/chat?lastSid=chat-2-200')
    await settle()
    expect(active(store)).toBeNull()
    push(store, [slot('chat-1-100'), slot('chat-2-200')], [2, 3])
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })
})
