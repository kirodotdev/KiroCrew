/**
 * A `/chat?sid=<short name>` link (`?sid=chat-7`) is resolved by one lookup
 * (`api.sessionsNamed`). A pick the person starts while that lookup runs owns
 * the pane: a resume or a fork has not landed when the lookup answers, and the
 * late answer must neither resume nor switch to the match, nor speak for it.
 *
 * Same child stubs as ChatPage.sid; kept apart from it so that file stays under
 * the line cap.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import {
  captureForkOrigin, forkMayOpen, forkOpenSettled, forkOpenStarted, listForkedSlot, resumeFromHistory, switchSlot,
} from '../store/chatSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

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
     'chatSlotsUnrestored', 'sessionsNamed', 'setSlotColor'].map(k => [k, vi.fn().mockResolvedValue(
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
import { api } from '../api/client'

const LINKED_ROW = 'dashboard_chat-7-50'
const PICKED_ROW = 'dashboard_chat-4-40'
const PICKED = 'chat-4-40'
const FORK = 'chat-8-80'
const slot = (key: string, title = key): ChatSlot => ({ key, title, messages: 0, running: false, mode: '', created: '', last_ts: '' })
const roster = [slot('chat-1-100', 'Debug video playback'), slot('chat-2-200', 'Fix login bug')]
const closedMatch = { sessions: [{ key: LINKED_ROW, title: 'Old work' }] }
const resumed = (key: string) => ({ ok: true, key, mode: '', messages: [] })
type Named = Awaited<ReturnType<typeof api.sessionsNamed>>

/** A promise the test settles by hand. */
function held<T>() {
  let settle!: (value: T) => void
  const promise = new Promise<T>(resolve => { settle = resolve })
  return { promise, settle }
}

let currentUrl = ''
function UrlCapture() {
  const loc = useLocation()
  currentUrl = loc.pathname + loc.search
  return null
}

/** The same preload as ChatPage.sid. `requestBurst` counts the resumes and
 *  forks started before this visit: Redux outlives the page. */
function renderChatPage(route: string, { activeSlot = null, requestBurst = 0 }: { activeSlot?: string | null; requestBurst?: number }) {
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: roster, slotsLoaded: true, approvalMode: 'normal',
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
      slotMessages: {}, slotLoading: false, slotRun: {}, requestBurst,
    },
  } as unknown as Partial<RootState>)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <Routes><Route path="/chat/:slug?" element={<ChatPage />} /></Routes>
            <UrlCapture />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

/** Opens the link with its lookup held, once the page has asked. */
async function openLink(route: string, opts: { activeSlot?: string | null; requestBurst?: number } = {}) {
  const lookup = held<Named>()
  vi.mocked(api.sessionsNamed).mockReturnValueOnce(lookup.promise)
  const store = renderChatPage(route, opts)
  await waitFor(() => expect(api.sessionsNamed).toHaveBeenCalledTimes(1))
  return { store, lookup }
}

/** An Older Sessions row click (`HistoryPane`); its resume answers on `land`. */
function resumeFromOlderSessions(store: ReturnType<typeof createTestStore>) {
  const answer = held<unknown>()
  vi.mocked(api.resumeChatSlot).mockReturnValueOnce(answer.promise as never)
  act(() => { void store.dispatch(resumeFromHistory({ key: PICKED_ROW, title: 'Picked' })) })
  return () => act(async () => { answer.settle(resumed(PICKED)) })
}

const detailCalls = () => vi.mocked(api.chatSlotDetail).mock.calls.map(c => c[0] as string)

beforeEach(() => {
  currentUrl = ''
  vi.mocked(api.sessionsNamed).mockReset()
  // The link's own resume answers at once; a test holds the person's.
  vi.mocked(api.resumeChatSlot).mockReset().mockImplementation(async (key: string) => resumed(key.replace(/^dashboard_/, '')))
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('a pick started while a short-name link is looked up', () => {
  it('keeps a session resumed from Older Sessions, and resumes no match', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-7')
    const land = resumeFromOlderSessions(store)

    await act(async () => { lookup.settle(closedMatch) })
    await land()

    expect(api.resumeChatSlot).toHaveBeenCalledTimes(1)
    expect(api.resumeChatSlot).toHaveBeenCalledWith(PICKED_ROW, 'Picked')
    expect(store.getState().chat.activeSlot).toBe(PICKED)
    await waitFor(() => expect(currentUrl).toContain(`sid=${PICKED}`))
    expect(screen.queryByTestId('sid-error')).toBeNull()
  })

  it('keeps a fork, which then opens its child', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-7', { activeSlot: 'chat-1-100' })
    // How every fork path starts, reading its origin after the start.
    act(() => { store.dispatch(forkOpenStarted()) })
    const origin = captureForkOrigin(store.getState())

    await act(async () => { lookup.settle(closedMatch) })
    expect(api.resumeChatSlot).not.toHaveBeenCalled()

    expect(forkMayOpen(store.getState(), origin)).toBe(true)
    await act(async () => {
      store.dispatch(listForkedSlot({ key: FORK, title: 'Fork' }))
      await store.dispatch(switchSlot({ key: FORK, requestSeq: origin.seq }))
      store.dispatch(forkOpenSettled())
    })
    expect(store.getState().chat.activeSlot).toBe(FORK)
    await waitFor(() => expect(currentUrl).toContain(`sid=${FORK}`))
  })

  it('keeps a tab switched to', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-7', { activeSlot: 'chat-1-100' })
    // A tab-strip select (`selectSessionTab`).
    await act(async () => { await store.dispatch(switchSlot({ key: 'chat-2-200', announceOnMissing: true, gesture: true })) })

    await act(async () => { lookup.settle(closedMatch) })

    expect(api.resumeChatSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe('chat-2-200')
    await waitFor(() => expect(currentUrl).toContain('sid=chat-2-200'))
  })

  it('does not switch to an open session the short name names', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-2')
    const land = resumeFromOlderSessions(store)

    await act(async () => { lookup.settle({ sessions: [{ key: 'dashboard_chat-2-200', title: 'Fix login bug' }] }) })
    await land()

    expect(detailCalls()).not.toContain('chat-2-200')
    expect(store.getState().chat.activeSlot).toBe(PICKED)
    await waitFor(() => expect(currentUrl).toContain(`sid=${PICKED}`))
  })

  it('says nothing about a short name no session has', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-7')
    const land = resumeFromOlderSessions(store)

    await act(async () => { lookup.settle({ sessions: [{ key: 'dashboard_chat-70-700', title: 'Other' }] }) })
    await land()

    expect(store.getState().chat.activeSlot).toBe(PICKED)
    expect(screen.queryByTestId('sid-error')).toBeNull()
  })

  it('leaves the link to resume its match when the lookup answers first', async () => {
    const { store, lookup } = await openLink('/chat?sid=chat-7', { requestBurst: 3 })

    await act(async () => { lookup.settle(closedMatch) })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-7-50'))
    expect(api.resumeChatSlot).toHaveBeenCalledWith(LINKED_ROW, 'Old work')
    await waitFor(() => expect(currentUrl).toContain('sid=chat-7-50'))
  })
})
