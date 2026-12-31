/**
 * A chat page that MOUNTS on `/chat/<segment>` with no `?sid=` reads the
 * segment: a session key or short name is that `?sid=` link, written into the
 * address; any other segment is read by the page's own first pick, as a listed
 * key, else a title slug the page may open, else the usual pick with a notice.
 *
 * Same child stubs and preload as ChatPage.crewAutoOpen.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'
import { sseSlots } from '../store/dashboardSlice'
import { switchSlot } from '../store/chatSlice'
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
     'chatSlotsUnrestored', 'sessionsNamed', 'sessionMeta', 'setSlotColor', 'sharedCrewCapabilities', 'sharedCrewMode'].map(k => [k, vi.fn().mockResolvedValue(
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

const slot = (key: string, title = key, extra: Partial<ChatSlot> = {}): ChatSlot =>
  ({ key, title, messages: 0, running: false, mode: '', created: '', last_ts: '', ...extra })

function makeStore(slots: ChatSlot[], slotsLoaded = slots.length > 0) {
  return createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots, slotsLoaded, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    },
    chat: {
      activeSlot: null, messages: [], slotCursorKey: null, slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'logs', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false, slotRun: {},
    },
  } as unknown as Partial<RootState>)
}

let address = ''
function AddressProbe() {
  const loc = useLocation()
  address = loc.pathname + loc.search
  return null
}

function renderChatPage(store: ReturnType<typeof createTestStore>, route: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <Routes><Route path="/chat/:slug?" element={<><ChatPage /><AddressProbe /></>} /></Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

type Mock = ReturnType<typeof vi.fn>
const mocked = api as unknown as Record<'sharedCrewCapabilities' | 'sharedCrewMode' | 'createChatSlot' | 'sessionsNamed' | 'sessionMeta', Mock>
const never = () => new Promise(() => {})
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve() })
const active = (store: ReturnType<typeof createTestStore>) => store.getState().chat.activeSlot
const notice = () => screen.queryByTestId('sid-error')?.textContent ?? ''
const sid = () => new URLSearchParams(address.split('?')[1] ?? '').get('sid')

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
  safeReload.on = false
  localStorage.clear()
  address = ''
  mocked.sharedCrewCapabilities.mockResolvedValue({})
  mocked.sharedCrewMode.mockResolvedValue({})
  mocked.sessionsNamed.mockResolvedValue({})
  mocked.sessionMeta.mockResolvedValue({})
  mocked.createChatSlot.mockReset().mockResolvedValue({})
})

// The list's first row is where a page with no address and no memory lands.
const NEWEST = slot('chat-3-300', 'Gamma draft')
const ALPHA = slot('chat-2-200', 'Alpha plan')
const BETA = slot('chat-1-100', 'Beta notes')

describe('a key-shaped /chat/<segment> is a ?sid= link', () => {
  it('opens a listed key, names it in ?sid=, and a later switch rewrites ?sid=', async () => {
    const store = makeStore([NEWEST, ALPHA, BETA])
    renderChatPage(store, '/chat/chat-2-200')
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
    await waitFor(() => expect(sid()).toBe('chat-2-200'))
    await act(async () => { await store.dispatch(switchSlot({ key: 'chat-1-100', gesture: true })) })
    await waitFor(() => expect(sid()).toBe('chat-1-100'))
  })

  it('takes the deadline path for an unlisted key and opens nothing under the notice', async () => {
    vi.useFakeTimers()
    mocked.sessionMeta.mockRejectedValue(new Error('404'))
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/chat-9-900')
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(notice()).toMatch(/session "chat-9-900" not found/i)
    expect(sid()).toBe('chat-9-900')
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(active(store)).toBeNull()
  })

  it('offers Resume for an unlisted key with a transcript, as ?sid= does', async () => {
    vi.useFakeTimers()
    mocked.sessionMeta.mockResolvedValue({ key: 'chat-9-900', title: 'Old work' })
    const store = makeStore([NEWEST])
    renderChatPage(store, '/chat/chat-9-900')
    await act(async () => { await vi.advanceTimersByTimeAsync(5100) })
    expect(screen.getByRole('button', { name: /resume/i })).toBeTruthy()
    expect(active(store)).toBeNull()
  })

  it('opens a listed stub key chat-1 by its exact key', async () => {
    mocked.sessionsNamed.mockImplementation(never)
    const store = makeStore([NEWEST, slot('chat-1')])
    renderChatPage(store, '/chat/chat-1')
    await waitFor(() => expect(active(store)).toBe('chat-1'))
  })

  it('says no session is named chat-7 and opens nothing, as ?sid=chat-7 does', async () => {
    mocked.sessionsNamed.mockResolvedValue({ sessions: [] })
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/chat-7')
    await waitFor(() => expect(notice()).toMatch(/no session is named chat-7/i))
    await settle()
    expect(active(store)).toBeNull()
    expect(mocked.createChatSlot).not.toHaveBeenCalled()
  })
})

describe('any other /chat/<segment> is read by the first pick', () => {
  it('opens a listed stub key outside the minted grammar, with no notice', async () => {
    const store = makeStore([NEWEST, slot('chat-checklist', 'Checklist')])
    renderChatPage(store, '/chat/chat-checklist')
    await waitFor(() => expect(active(store)).toBe('chat-checklist'))
    await waitFor(() => expect(sid()).toBe('chat-checklist'))
    expect(notice()).toBe('')
  })

  it('opens the session a title slug names, over the remembered chat', async () => {
    localStorage.setItem('mc-active-slot-chat', 'chat-3-300')
    const store = makeStore([NEWEST, ALPHA, BETA])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
    await waitFor(() => expect(sid()).toBe('chat-2-200'))
    expect(notice()).toBe('')
  })

  it('reads the slug of the segment, so another case opens it too', async () => {
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/Alpha-Plan')
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('says not found for an unmatched segment, lands as bare /chat, and withdraws the notice on a later frame', async () => {
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/no-such-title')
    await waitFor(() => expect(active(store)).toBe('chat-3-300'))
    await waitFor(() => expect(notice()).toMatch(/session "no-such-title" not found/i))
    act(() => { store.dispatch(sseSlots([NEWEST, ALPHA, slot('chat-4-400', 'No such title')])) })
    await waitFor(() => expect(notice()).toBe(''))
    expect(active(store)).toBe('chat-3-300')
  })

  it('shows nothing before the list lands, then decides on the first landed list', async () => {
    const store = makeStore([], false)
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    expect(notice()).toBe('')
    act(() => { store.dispatch(sseSlots([NEWEST, ALPHA])) })
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
    expect(notice()).toBe('')
  })

  it('opens nothing on a crash-recovery reload', async () => {
    safeReload.on = true
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/alpha-plan')
    await settle()
    expect(active(store)).toBeNull()
    expect(mocked.createChatSlot).not.toHaveBeenCalled()
  })
})

describe('an address that already says what to open ignores the segment', () => {
  it('lets ?sid= win over the path', async () => {
    const store = makeStore([NEWEST, ALPHA, BETA])
    renderChatPage(store, '/chat/alpha-plan?sid=chat-1-100')
    await waitFor(() => expect(active(store)).toBe('chat-1-100'))
  })

  it('makes one new chat for ?new=1', async () => {
    mocked.createChatSlot.mockResolvedValueOnce(slot('chat-5-500'))
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/alpha-plan?new=1')
    await waitFor(() => expect(active(store)).toBe('chat-5-500'))
    expect(mocked.createChatSlot).toHaveBeenCalledTimes(1)
  })

  it('leaves the hub crew address to the crew window', async () => {
    const store = makeStore([NEWEST, ALPHA])
    renderChatPage(store, '/chat/alpha-plan?crew=x&crewSid=y')
    await settle()
    expect(active(store)).not.toBe('chat-2-200')
    expect(notice()).toBe('')
  })
})

const ME = 'p_me'
const person = (id: string) => ({ id, kind: 'human', display: { name: id, login: '', captured_at: null } })
const by = (row: ChatSlot, id: string) =>
  ({ ...row, attribution: { schema_version: 1, availability: 'recorded', creator: person(id), created_at: 1 } }) as ChatSlot
function sharedCrew() {
  mocked.sharedCrewCapabilities.mockResolvedValue({ attribution: 'available', shared_crew_preview: false })
  mocked.sharedCrewMode.mockResolvedValue({ mode: 'network', viewer: person(ME), viewer_ids: [ME] })
}

describe('a title slug on a Shared Crew', () => {
  it('names the other person\'s session it did not open and lands on the viewer\'s own', async () => {
    sharedCrew()
    const store = makeStore([by(ALPHA, 'p_other'), by(NEWEST, ME)])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-3-300'))
    await waitFor(() => expect(notice()).toMatch(/"Alpha plan" was started by another person/))
  })

  it('keeps the not-found notice while the reads are pending, when a frame lists only another person\'s session of that title', async () => {
    let answer: (mode: unknown) => void = () => {}
    mocked.sharedCrewCapabilities.mockResolvedValue({ attribution: 'available', shared_crew_preview: false })
    mocked.sharedCrewMode.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const store = makeStore([by(NEWEST, ME)])
    renderChatPage(store, '/chat/no-such-title')
    await waitFor(() => expect(notice()).toMatch(/session "no-such-title" not found/i))
    act(() => { store.dispatch(sseSlots([by(NEWEST, ME), by(slot('chat-4-400', 'No such title'), 'p_other')])) })
    await settle()
    expect(notice()).toMatch(/session "no-such-title" not found/i)
    await act(async () => { answer({ mode: 'network', viewer: person(ME), viewer_ids: [ME] }) })
    await waitFor(() => expect(active(store)).toBe('chat-3-300'))
    expect(notice()).toMatch(/session "no-such-title" not found/i)
  })

  it('opens the viewer\'s own older session of that title', async () => {
    sharedCrew()
    const store = makeStore([by(ALPHA, 'p_other'), by(NEWEST, ME), by(slot('chat-0-50', 'Alpha plan'), ME)])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-0-50'))
    expect(notice()).toBe('')
  })

  it('opens the viewer\'s own Bot thread only when no ordinary session has the title', async () => {
    sharedCrew()
    const bot = by(slot('chat-6-600', 'Alpha plan', { mate_root: 'chat-6-600' }), ME)
    const store = makeStore([bot, by(NEWEST, ME)])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-6-600'))
  })

  it('prefers an ordinary session of the title over a newer Bot thread', async () => {
    sharedCrew()
    const bot = by(slot('chat-6-600', 'Alpha plan', { mate_root: 'chat-6-600' }), ME)
    const store = makeStore([bot, by(NEWEST, ME), by(ALPHA, ME)])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-2-200'))
  })

  it('opens the viewer\'s Slack-list-hidden session when a teammate\'s ordinary one shares the slug', async () => {
    sharedCrew()
    const hidden = by(slot('chat-7-700', 'Alpha plan', { slack_list_hidden: true }), ME)
    const store = makeStore([by(ALPHA, 'p_other'), hidden, by(NEWEST, ME)])
    renderChatPage(store, '/chat/alpha-plan')
    await waitFor(() => expect(active(store)).toBe('chat-7-700'))
    expect(notice()).toBe('')
  })

  it('opens another person\'s session its key names', async () => {
    sharedCrew()
    const store = makeStore([by(NEWEST, ME), by(slot('cos-quick-chat', 'Quick'), 'p_other')])
    renderChatPage(store, '/chat/cos-quick-chat')
    await waitFor(() => expect(active(store)).toBe('cos-quick-chat'))
  })
})
