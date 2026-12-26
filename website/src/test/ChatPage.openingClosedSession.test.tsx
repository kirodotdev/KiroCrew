/**
 * A closed chat picked from Older Sessions answers the click before the gateway has
 * rebuilt it: the pane is headed with its title over the skeleton every open shows.
 *
 * The chat being left is still the open one to the store, so nothing in the pane, by
 * pointer, key or voice, may act on it meanwhile, and it comes back when the resume does
 * not take the view.
 *
 * Renders the REAL ChatPage, with the child stubs of ChatPage.waitsForPendingOpen.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { resumeFromHistory, switchSlot } from '../store/chatSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

type PreloadState = {
  dashboard?: Partial<RootState['dashboard']>
  chat?: Partial<RootState['chat']>
}

vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: () => <textarea data-testid="composer" data-composer-input="" aria-label="composer" /> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: ({ text }: { text: string }) => <span>{text}</span> }))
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
/** What the composer hands dictation: where its text goes, and what an endpoint does. */
const voice = vi.hoisted(() => ({ host: null as null | { setInput: (text: string) => void; onAutoSubmit: () => void } }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../chat-core/composer/useComposerVoice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return {
    ...actual,
    useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => {
      voice.host = { setInput: host.setInput, onAutoSubmit: () => host.onAutoSubmit?.() }
      return actual.useComposerVoice(host)
    },
  }
})
vi.mock('../api/client', () => ({
  api: Object.fromEntries(
    ['sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
     'deleteSession', 'agentDetail', 'approveChatSlot', 'chatSlotAgent', 'chatSlotModel',
     'chatSlotWorkspace', 'models', 'planFromChat', 'renameSlot',
     'resolveApproval', 'screenshot', 'slackChannels', 'slackLink', 'spawnList',
     'stopChatSlot', 'uploadFiles', 'voiceSynthesize', 'workspaces', 'chatSlots',
     'notifications', 'status', 'generateTitle', 'kirocrewConfig', 'agentResolvedModel',
     'chatSlotsUnrestored', 'sessionsNamed', 'setSlotColor', 'sendChat'].map(k => [k, vi.fn().mockResolvedValue(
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
import { PENDING_OPEN_LEASE_MS } from '../store/chatSlice'
import { api } from '../api/client'

const slot = (key: string, title?: string): ChatSlot => ({
  key, title: title ?? key, messages: 0, running: false, mode: '', created: '', last_ts: '',
})
const OLDEST = 'chat-1-100'
const ORIGIN = 'chat-3-300'
const CLOSED = 'chat-9-900'
const listed = [slot(OLDEST, 'Oldest'), slot('chat-2-200', 'Second'), slot(ORIGIN, 'Origin')]

function renderChatPage(activeSlot: string | null = ORIGIN) {
  const preload: PreloadState = {
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: listed, slotsLoaded: true, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    },
    chat: {
      activeSlot, messages: [{ role: 'user', content: 'in the open chat', ts: '1', cls: '' }], slotCursorKey: null, slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'logs', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false, slotRun: {},
    },
  }
  const store = createTestStore(preload as Partial<RootState>)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <Routes>
              <Route path="/chat/:slug?" element={<ChatPage />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

/** A resume of the closed chat, answered when the test says so. */
function deferredResume() {
  let land!: (v: unknown) => void
  let refuse!: (e: unknown) => void
  vi.mocked(api.resumeChatSlot).mockReturnValue(new Promise((resolve, reject) => { land = resolve; refuse = reject }) as never)
  return {
    land: () => land({ ok: true, key: CLOSED, mode: '', surface: '', messages: [], has_more: false, total: 0 }),
    refuse: () => refuse(new Error('gone')),
  }
}
const pick = { key: `dashboard_${CLOSED}`, title: 'Closed plan' }
const header = (title: string) => screen.queryAllByText(title).length > 0
const opening = () => screen.queryByTestId('session-opening') !== null
/** Whether nothing in the pane can be reached: `inert` holds the pointer, the keys and the taps. */
const paneHeld = () => screen.getByTestId('composer').closest('[inert]') !== null

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }))
  vi.mocked(api.sendChat).mockResolvedValue(new Response(JSON.stringify({ ok: true })) as never)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('a closed chat the user picked', () => {
  it('heads the pane from the click, and nothing there acts on the chat being left', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    await waitFor(() => expect(header('Origin')).toBe(true))
    expect([opening(), paneHeld()]).toEqual([false, false])

    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    expect([header('Closed plan'), header('Origin'), opening(), paneHeld()]).toEqual([true, false, true, true])
    // The chat being left keeps the view in the store until the answer.
    expect(store.getState().chat.activeSlot).toBe(ORIGIN)
    const menus = screen.getAllByRole('button', { hidden: true }).filter(b => b.getAttribute('aria-haspopup'))
    expect(menus.length).toBeGreaterThan(0)
    expect(menus.filter(menu => !menu.closest('[inert]'))).toEqual([])

    await act(async () => { resume.land(); await resumed })
    expect(store.getState().chat.activeSlot).toBe(CLOSED)
    expect([header('Closed plan'), opening(), paneHeld()]).toEqual([true, false, false])
  })

  it('gives the caret back to the message box it took it from', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    const box = screen.getByTestId('composer')
    box.focus()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    // A browser takes the caret out of an inert box; happy-dom leaves it.
    act(() => box.blur())
    await act(async () => { resume.land(); await resumed })
    expect(document.activeElement).toBe(screen.getByTestId('composer'))
  })

  it('sends nothing dictation ends on meanwhile', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    act(() => voice.host!.setInput('for the new chat'))
    await act(async () => { voice.host!.onAutoSubmit() })
    expect(api.sendChat).not.toHaveBeenCalled()
    // The same end of speech sends once the chat is open.
    await act(async () => { resume.land(); await resumed })
    act(() => voice.host!.setInput('for the new chat'))
    await act(async () => { voice.host!.onAutoSubmit() })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.sendChat).mock.calls[0].slice(0, 2)).toEqual(['for the new chat', CLOSED])
  })

  it('gives the open chat its pane back when the resume is refused', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    expect(opening()).toBe(true)

    await act(async () => { resume.refuse(); await resumed })
    expect([header('Origin'), opening(), paneHeld()]).toEqual([true, false, false])
    expect(store.getState().chat.unresumableResume).toMatchObject({ title: 'Closed plan', reason: 'failed' })
  })

  it('steps aside for the chat the user opens meanwhile', async () => {
    deferredResume()
    const store = renderChatPage()
    act(() => { void store.dispatch(resumeFromHistory(pick)) })
    expect(opening()).toBe(true)
    await act(async () => { await store.dispatch(switchSlot({ key: OLDEST, gesture: true })) })
    expect([header('Oldest'), opening()]).toEqual([true, false])
  })

  it('shows on a pane with no chat open', () => {
    deferredResume()
    const store = renderChatPage(null)
    act(() => { void store.dispatch(resumeFromHistory(pick)) })
    // Whatever the page would open by itself waits for the pick, as it does for a new chat.
    expect([header('Closed plan'), opening()]).toEqual([true, true])
  })

  it('does not hold the pane for a request that never answers', () => {
    vi.useFakeTimers()
    deferredResume()
    const store = renderChatPage()
    act(() => { void store.dispatch(resumeFromHistory(pick)) })
    act(() => { vi.advanceTimersByTime(PENDING_OPEN_LEASE_MS - 1) })
    expect(opening()).toBe(true)
    act(() => { vi.advanceTimersByTime(1) })
    expect([header('Origin'), opening(), paneHeld()]).toEqual([true, false, false])
  })
})
