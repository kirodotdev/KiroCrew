/** A quiet cycle ends with a reply that draws nothing. A sub-agent that a person retries
 *  from there has its live card at that reply, whose row takes no room of its own. */
import { act, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { sseSubagentComputerUse } from '../store/chatSlice'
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

const slot: ChatSlot = { key: 'chat-1', title: 'chat-1', messages: 2, running: false, mode: '', created: '', last_ts: '' }
const QUIET = '1780000002'
const MESSAGES = [
  { role: 'user', content: 'watch the build', cls: '', ts: '1780000000', meta: { mid: 'm-1' } },
  { role: 'assistant', content: '\u200b', cls: '', ts: QUIET, meta: { mid: 'm-2', turn_stats: { credits: 1 } } },
]

beforeEach(() => {
  for (const key of Object.keys(apiMocks)) delete apiMocks[key]
  apiSpy('dashboardConfig').mockResolvedValue({ tail_fork_enabled: false })
  apiSpy('chatSlots').mockResolvedValue([slot])
  apiSpy('chatSlotDetail').mockResolvedValue({ messages: MESSAGES, has_more: false, total: 2 })
  apiSpy('sessions').mockResolvedValue({ sessions: [], has_more: false })
  apiSpy('pendingQuestions').mockResolvedValue([])
  apiSpy('approvals').mockResolvedValue([])
  apiSpy('chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
  apiSpy('computerUseLiveVisibility').mockResolvedValue({ ok: true, session_key: 'subagent:aa11', visible: true, heartbeat_s: 10 })
})
afterEach(() => { vi.unstubAllGlobals() })

it('shows the card of a sub-agent retried from a reply that draws nothing', async () => {
  const base = createConnectedTestStore().getState()
  const store = createConnectedTestStore({
    dashboard: { ...base.dashboard, slots: [slot] },
    chat: { ...base.chat, activeSlot: 'chat-1' },
  })
  renderWithProviders(<ChatPage mode="" />, { store, route: '/chat?sid=chat-1' })
  const asked = await screen.findByText('watch the build')
  const rows = () => Array.from(document.querySelectorAll('[data-display-index]'))
  // With no card the reply has no row at all.
  expect(rows()).toHaveLength(1)
  expect(rows()[0]).toContainElement(asked)
  act(() => {
    store.dispatch(sseSubagentComputerUse({ slot: 'chat-1', id: 'aa11', child_session: 'subagent:aa11', computer_use: { since: 1780000004, started: 1780000003, row: { mid: 'm-2', ts: QUIET } } }))
  })
  const card = await screen.findByTestId('computer-use-live-card')
  expect(rows()).toHaveLength(2)
  expect(rows()[1]).toContainElement(card)
  expect(rows()[1]).not.toHaveClass('py-1')
})
