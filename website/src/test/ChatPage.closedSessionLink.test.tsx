/**
 * A `/chat?sid=<full key>` link to a CLOSED session, opened while the chat page
 * shows another session (`shell/nav/openInAppPath.ts`). The page's own moves
 * that follow the link's switch (it drops the session its list lacks, then its
 * auto-select switches back) are not a pick the person made, so the link still
 * looks the session up and resumes it, as a closed-session chip does.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, act } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('../pages/chat', () => ({
  ChatFooter: () => null,
  McpInfoButton: () => null,
  UserMessage: () => null,
  AssistantMessage: () => null,
}))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../hooks/virtualizer/useVirtualChat', () => ({
  useVirtualChat: (opts: { items?: unknown[]; getKey?: (it: unknown, i: number) => string }) => {
    const items = opts.items ?? []
    return {
      virtualItems: items.map((data, index) => ({
        key: opts.getKey ? opts.getKey(data, index) : String(index),
        index,
        mounted: true,
        data,
        farmIsMeasured: () => true,
        farmRecord: () => true,
      })),
      isAtBottom: true,
      getFollow: () => true,
      scrollToBottom: vi.fn(),
      mountIndex: vi.fn(),
      retainRange: vi.fn(),
      measureRef: () => () => {},
      topSentinelRef: { current: null },
      bottomSentinelRef: { current: null },
      offsetBefore: 0,
      offsetAfter: 0,
    }
  },
}))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: ({ children }: { children?: ReactNode }) => children }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: ({ children }: { children?: ReactNode }) => children }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ contentWidth: 'compact' }),
  CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } },
}))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))

const apiMocks: Record<string, ReturnType<typeof vi.fn>> = {}
vi.mock('../api/client', () => ({
  api: new Proxy({}, {
    get: (_t, prop: string) => {
      if (!(prop in apiMocks)) {
        apiMocks[prop] = vi.fn().mockResolvedValue(
          prop === 'chatSlotDetail' ? { messages: [], has_more: false, total: 0 }
            : prop === 'pendingQuestions' || prop === 'approvals' ? [] : {},
        )
      }
      return apiMocks[prop]
    },
  }),
  fileReadUrl: (p: string) => `/api/file?path=${encodeURIComponent(p)}`,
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
import { useOpenInAppPath } from '../shell/nav/openInAppPath'
import { switchSlot } from '../store/chatSlice'

const CLOSED = 'chat-9-1785000000'
const SLOT_A = { key: 'chat-1-1785000000', title: 'one', messages: 1, running: false, mode: '', created: '', last_ts: '' }
const SLOT_B = { key: 'chat-2-1785000000', title: 'two', messages: 1, running: false, mode: '', created: '', last_ts: '' }

let open: (path: string) => void = () => {}
function LinkOpener() {
  open = useOpenInAppPath()
  return null
}

function renderAt(at: string) {
  const slots = [SLOT_A, SLOT_B]
  apiMocks.chatSlots = vi.fn().mockResolvedValue(slots)
  apiMocks.chatSlotDetail = vi.fn().mockImplementation((key: string) => key === CLOSED
    ? Promise.reject(Object.assign(new Error('HTTP 404'), { status: 404 }))
    : Promise.resolve({ messages: [], has_more: false, total: 0 }))
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slotsLoaded: true,
      slots, approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0,
      unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as never,
    chat: {
      activeSlot: SLOT_A.key,
      messages: [], slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools', slotActivity: {}, slotHistory: [],
      slotMessages: {},
    } as never,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[at]}>
            <Routes>
              <Route path="/chat/:slug?" element={<><ChatPage mode="" /><LinkOpener /></>} />
              <Route path="/schedule" element={<LinkOpener />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

describe('a closed-session link on the chat page', () => {
  beforeEach(() => {
    for (const k of Object.keys(apiMocks)) delete apiMocks[k]
  })

  it.each([
    // The desktop app's navigation hook calls the same opener with the page mounted.
    ['the chat page', `/chat/${SLOT_A.key}`],
    ['another page', '/schedule'],
  ])('opened from %s resumes the closed session past the page\'s own drop and auto-select', async (_from, at) => {
    const store = renderAt(at)
    let answer!: (row: { key: string; title: string }) => void
    apiMocks.sessionMeta = vi.fn().mockReturnValue(new Promise(resolve => { answer = resolve }))
    apiMocks.resumeChatSlot = vi.fn().mockResolvedValue({ ok: true, key: CLOSED, mode: '', messages: [], has_more: false, total: 0 })

    await act(async () => { open(`/chat?sid=${CLOSED}`) })
    // The page dropped the unlisted session and its auto-select put A back.
    await vi.waitFor(() => expect(store.getState().chat.activeSlot).toBe(SLOT_A.key))
    expect(store.getState().chat.activeSlotAutoMoves).toBeGreaterThan(0)
    await vi.waitFor(() => expect(apiMocks.sessionMeta).toHaveBeenCalledWith(CLOSED))

    await act(async () => { answer({ key: CLOSED, title: 'Old run' }) })
    expect(apiMocks.resumeChatSlot).toHaveBeenCalledWith(CLOSED, 'Old run')
    await vi.waitFor(() => expect(store.getState().chat.activeSlot).toBe(CLOSED))
    expect(store.getState().chat.switchSlotGone).toBeNull()
  })

  it('keeps the session on screen when a popout forwards it while the lookup runs', async () => {
    const store = renderAt(`/chat/${SLOT_A.key}`)
    let answer!: (row: { key: string; title: string }) => void
    apiMocks.sessionMeta = vi.fn().mockReturnValue(new Promise(resolve => { answer = resolve }))
    apiMocks.resumeChatSlot = vi.fn().mockResolvedValue({ ok: true, key: CLOSED, mode: '', messages: [], has_more: false, total: 0 })

    await act(async () => { open(`/chat?sid=${CLOSED}`) })
    await vi.waitFor(() => expect(store.getState().chat.activeSlot).toBe(SLOT_A.key))
    await vi.waitFor(() => expect(apiMocks.sessionMeta).toHaveBeenCalledWith(CLOSED))
    // What `shell/appShell.tsx` dispatches for a session link clicked in a popout.
    await act(async () => { await store.dispatch(switchSlot({ key: SLOT_A.key, announceOnMissing: true, pick: true })) })

    await act(async () => { answer({ key: CLOSED, title: 'Old run' }) })
    expect(apiMocks.resumeChatSlot).not.toHaveBeenCalled()
    expect(store.getState().chat.activeSlot).toBe(SLOT_A.key)
  })
})
