/**
 * A write to another session's row (running flips, a new last message) must
 * run the open chat's page body once, not twice. Two effects that run after
 * every such write set state to the value it already holds (the tab-set prune
 * and the popout's closed-elsewhere notice); React cannot drop a same-value
 * update made right after the component's own render, so each one costs a
 * second full ChatPage body that renders nothing new.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, act, cleanup, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { sseSlotPatch } from '../store/dashboardSlice'

vi.mock('../components/TypewriterText', async () => {
  const React = await import('react')
  return { default: ({ text }: { text: string }) => React.createElement('span', null, text) }
})
vi.mock('../pages/chat', () => ({
  ChatFooter: () => null,
  McpInfoButton: () => null,
  UserMessage: () => null,
  AssistantMessage: () => null,
}))
vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../hooks/virtualizer/useVirtualChat', () => ({
  useVirtualChat: () => ({
    virtualItems: [], isAtBottom: true, getFollow: () => true, scrollToBottom: vi.fn(), mountIndex: vi.fn(), measureRef: () => () => {},
    farmIsMeasured: () => true,
    farmRecord: () => true,
    topSentinelRef: { current: null }, bottomSentinelRef: { current: null },
    offsetBefore: 0, offsetAfter: 0,
  }),
}))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/DiffPanel', () => ({ default: () => null }))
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
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, text: () => Promise.resolve(''), json: () => Promise.resolve({}) }) as never

import ChatPageImpl from '../pages/ChatPage'

let bodies = 0
// Counts each run of the real page body; the page's hooks run inside it.
function CountedChatPage(props: { mode: string }) {
  bodies += 1
  return ChatPageImpl(props)
}

const T0 = Date.parse('2026-12-08T00:00:00Z')
const SESSIONS = 20
const WRITES = 10
const slots = Array.from({ length: SESSIONS }, (_, i) => ({
  key: `chat-${i}`, title: `Session ${i}`, messages: 4, running: i === 1, mode: '',
  created: new Date(T0 - 3_600_000).toISOString(),
  last_ts: new Date(T0 - 60_000 * (i + 1)).toISOString(),
  last_turn_ts: new Date(T0 - 60_000 * (i + 1)).toISOString(),
}))

afterEach(() => { cleanup() })

describe('ChatPage: one body per write to another session row', () => {
  it('runs the open chat once per other-session row write', async () => {
    apiMocks.chatSlots = vi.fn().mockResolvedValue(slots)
    apiMocks.chatSlotDetail = vi.fn().mockResolvedValue({ messages: [], has_more: false, total: 0 })
    const store = createTestStore({
      dashboard: { status: { platform: 'darwin' }, connected: true, slots, slotsLoaded: true, approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
        subagentRunning: {}, subagentDetails: {}, subagentText: {}, sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear' } as never,
      chat: { activeSlot: 'chat-0', messages: [], slotRunning: false, slotStopping: false, slotState: 'idle', slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0, pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools', slotActivity: {}, slotHistory: [] } as never,
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}><Provider store={store}><ThemeProvider>
        <MemoryRouter initialEntries={['/chat/chat-0']}><Routes>
          <Route path="/chat/:slug?" element={<CountedChatPage mode="" />} />
        </Routes></MemoryRouter>
      </ThemeProvider></Provider></QueryClientProvider>,
    )
    // Let the open's own reads settle before counting.
    await waitFor(() => expect(bodies).toBeGreaterThan(0))
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    await act(async () => {})
    await act(async () => {})
    // Idle before counting: a flush with no write renders nothing.
    const settled = bodies
    await act(async () => {})
    expect(bodies).toBe(settled)

    const before = bodies
    for (let f = 0; f < WRITES; f++) {
      await act(async () => {
        store.dispatch(sseSlotPatch({ slots: [{ key: 'chat-1', running: f % 2 === 0, last_message: `m${f}` }] } as never))
      })
    }
    expect(bodies - before).toBe(WRITES)
  }, 60_000)
})
