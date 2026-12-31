/** The session chat's history search and its own transcript: the search's
 *  query is marked in the transcript rows while the search is open, and a
 *  result's "Show in chat" scrolls the transcript to the hit and flashes it. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { installHighlightApiStub, registeredRanges } from './highlightApiStub'
import { SEARCH_HL_MATCH } from '../utils/domHighlight'
import type { ChatSlot } from '../types'

vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
const apiMocks: Record<string, ReturnType<typeof vi.fn>> = {}
const apiSpy = (name: string) => apiMocks[name] ??= vi.fn().mockResolvedValue({})
vi.mock('../api/client', () => ({
  api: new Proxy({}, { get: (_target, name: string) => apiSpy(name) }),
  fileReadUrl: (path: string) => `/api/file?path=${encodeURIComponent(path)}`,
  SEARCH_MIN_CHARS: 2,
}))

import ChatPage from '../pages/ChatPage'

installHighlightApiStub()
// The search and the side panel are lazy chunks: load them once up front, so the first test waits
// for the panel and not for a cold module graph.
beforeAll(async () => {
  await Promise.all([import('../components/chatHistorySearch/ChatHistorySearch'), import('../pages/chat/SidePanel')])
}, 60_000)

const slot: ChatSlot = { key: 'chat-1', title: 'chat-1', messages: 2, running: false, mode: '', created: '', last_ts: '' }
const MESSAGES = [
  { role: 'user', content: 'where is the plum report', cls: '', ts: '2026-11-20T07:00:00Z', meta: { mid: 'm-1' } },
  { role: 'user', content: 'and the pear numbers', cls: '', ts: '2026-11-20T07:05:00Z', meta: { mid: 'm-2' } },
]

/** The transcript's own painted matches, outside the search panel. */
const transcriptMarks = () => registeredRanges(SEARCH_HL_MATCH)
  .filter(r => !(r.startContainer.parentElement?.closest('[data-testid="chat-history-search-tab"]')))
  .map(r => r.toString())

async function renderChat() {
  apiSpy('chatSlots').mockResolvedValue([slot])
  apiSpy('chatSlotDetail').mockResolvedValue({ messages: MESSAGES, has_more: false, total: 2 })
  apiSpy('sessions').mockResolvedValue({ sessions: [], has_more: false })
  apiSpy('pendingQuestions').mockResolvedValue([])
  apiSpy('approvals').mockResolvedValue([])
  apiSpy('chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
  apiSpy('chatHistorySearch').mockResolvedValue({
    hits: [{ index: 0, role: 'user', ts: MESSAGES[0].ts, mid: 'm-1', snippet: 'where is the plum report' }],
    next_before: null, total: 2,
  })
  apiSpy('chatHistoryCounts').mockReturnValue(new Promise(() => {}))
  const base = createConnectedTestStore().getState()
  const store = createConnectedTestStore({
    dashboard: { ...base.dashboard, slots: [slot] },
    chat: { ...base.chat, activeSlot: 'chat-1' },
  })
  renderWithProviders(<ChatPage mode="" />, { store, route: '/chat?sid=chat-1' })
  await screen.findByText('where is the plum report')
  fireEvent.keyDown(document, { key: 'f', ctrlKey: true })
  // Wait for ChatSidePanels' lazy ChatHistorySearch chunk.
  return screen.findByRole('textbox', { name: 'Search this chat' }, { timeout: 5000 })
}

beforeEach(() => {
  for (const key of Object.keys(apiMocks)) delete apiMocks[key]
  apiSpy('dashboardConfig').mockResolvedValue({ tail_fork_enabled: false })
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-11-23T12:00:00Z'))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('ChatPage marks the history search in its transcript', () => {
  it('marks the query in the transcript rows, and drops the marks when the field is cleared and when the search closes', async () => {
    const input = await renderChat()
    expect(transcriptMarks()).toEqual([])
    fireEvent.change(input, { target: { value: 'plum' } })
    await waitFor(() => expect(transcriptMarks()).toEqual(['plum']))
    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    await waitFor(() => expect(transcriptMarks()).toEqual([]))
    fireEvent.change(input, { target: { value: 'numbers' } })
    await waitFor(() => expect(transcriptMarks()).toEqual(['numbers']))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Search this chat' })).not.toBeInTheDocument())
    expect(transcriptMarks()).toEqual([])
  })

  it("scrolls the transcript to a result's hit and flashes it, keeping the search open", async () => {
    const input = await renderChat()
    fireEvent.change(input, { target: { value: 'plum' } })
    await screen.findAllByRole('option')
    act(() => { fireEvent.click(screen.getByTestId('chat-history-show-in-chat')) })
    await waitFor(() => {
      const row = document.querySelector(`[data-jump-target="${MESSAGES[0].ts}"]`)
      expect(row).not.toBeNull()
      expect(row).toHaveTextContent('where is the plum report')
      expect(row?.className).toContain('animate-msg-highlight')
    })
    expect(screen.getByRole('textbox', { name: 'Search this chat' })).toBeInTheDocument()
  })
})
