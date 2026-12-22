/** The chat page's own pick while the gateway still restores chats after a start: it
 *  waits for the chat this window remembers, makes no new chat, and calls no linked
 *  chat missing. Same child stubs and preload as ChatPage.crewAutoOpen. */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'
import { sseSlotListHolds, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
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
function makeStore(slots: ChatSlot[]) {
  const activeSlot = null
  return createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots, slotsLoaded: slots.length > 0, slotsListPartial: true, slotsHoldChannels: true, slotsRestoring: [1, 3], approvalMode: 'normal',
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
})


type Store = ReturnType<typeof makeStore>
const active = (store: Store) => store.getState().chat.activeSlot
/** Let the page's effects, its lazy parts and the requests they start run. */
const settle = () => {
  let polls = 0
  return waitFor(() => { if (++polls < 4) throw new Error('settling') })
}
const push = (store: Store, slots: ChatSlot[], restoring: [number, number] | null, partial = true) => act(() => {
  store.dispatch(sseSlotListHolds({ heldKeys: [], holdChannels: partial }))
  store.dispatch(sseSlotsPartial(partial))
  store.dispatch(sseSlotsRestoring(restoring))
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

  it('opens another chat once the open tabs are through without it', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-2-200')
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store)
    await settle()
    push(store, [slot('chat-1-100')], null)
    await waitFor(() => expect(active(store)).toBe('chat-1-100'))
  })

  it('makes no new chat until the list is complete', async () => {
    const store = makeStore([])
    renderChatPage(store)
    await settle()
    act(() => { store.dispatch({ type: 'dashboard/fetchSlots/fulfilled', payload: [], meta: { requestId: 'r1' } }) })
    await settle()
    expect(api.createChatSlot).not.toHaveBeenCalled()

    push(store, [], null, false)
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))
  })

  it('opens the chat an address names once it is back', async () => {
    const wanted = { ...slot('chat-2-200'), title: 'Alpha plan' }
    const store = makeStore([slot('chat-1-100')])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    push(store, [slot('chat-1-100'), wanted], [2, 3])
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })
})
