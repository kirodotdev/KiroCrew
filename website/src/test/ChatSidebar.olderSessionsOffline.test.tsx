/**
 * In an embedded pane that goes offline with Older Sessions open, collapsing
 * the pane stays available (it is local), while Clear and a row's Delete are
 * held, a delete confirmed after the link dropped sends nothing, and the
 * other sessions' rows stay at full strength to read.
 * Scaffolding mirrors ChatSidebar.olderSessionsTip.test.tsx.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { i18nT } from '../i18n/t'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

const { sessionsMock, clearSessions, deleteSession, confirm } = vi.hoisted(() => ({
  sessionsMock: vi.fn(),
  clearSessions: vi.fn().mockResolvedValue({}),
  deleteSession: vi.fn().mockResolvedValue({}),
  confirm: vi.fn(),
}))

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../lib/appConfirm', () => ({ askAppConfirm: confirm }))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...Object.fromEntries(
        ['chatSlots', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot', 'agentDetail',
          'spawnList', 'renameSlot', 'forkSession', 'sessionsSearch'].map(k => [k, vi.fn().mockResolvedValue({})]),
      ),
      chatFolders: vi.fn().mockResolvedValue([]),
      sessions: sessionsMock,
      clearSessions,
      deleteSession,
    },
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import { OfflineWatcher } from '../components/OfflineReading'
import type { ChatSlot, ChatHistoryItem } from '../types'
import type { RootState } from '../store'

const item = { key: 'h1', title: 'A closed conversation', last_ts: '2026-01-01T00:00:00Z' } as unknown as ChatHistoryItem

function renderSidebar() {
  const slot = (key: string, title: string) => ({ key, title, messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' } as ChatSlot)
  const slots = [slot('s1', 'Session 1'), slot('s2', 'Session 2')]
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots,
      approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 's1', messages: [], slotStatusDetail: {}, history: [item], historyHasMore: false, historyOffset: 1,
      subagents: {}, toolLog: [], slotActivity: {}, slotHistory: [], slotMessages: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <OfflineWatcher />
            <ChatSidebar slots={slots} activeSlot="s1" unreadSlots={[]} history={[item]} historyHasMore={false}
              defaultAgent="default" installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

const disclosure = () => screen.getByRole('button', { name: /^older sessions$/i })

async function openThenDrop() {
  const store = renderSidebar()
  act(() => { store.dispatch(sseConnected()) })
  fireEvent.keyDown(disclosure(), { key: 'Enter' })
  const clear = await waitFor(() => screen.getByRole('button', { name: i18nT('pages.chatSidebar.clear') }))
  act(() => { store.dispatch(sseDisconnected()) })
  return { store, clear }
}

describe('Older Sessions offline', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // A test sets the confirm's answer, so each test starts from none.
    confirm.mockReset()
    localStorage.clear()
    sessionsMock.mockResolvedValue({ sessions: [item], has_more: false })
  })

  it('collapses an open pane and holds Clear and Delete', async () => {
    const { clear } = await openThenDrop()
    const del = screen.getByRole('button', { name: i18nT('pages.chatSidebar.delete_history_session') })
    expect(clear.getAttribute('aria-disabled')).toBe('true')
    expect(del.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(clear)
    fireEvent.click(del)
    expect(confirm).not.toHaveBeenCalled()
    expect(disclosure().hasAttribute('aria-disabled')).toBe(false)
    fireEvent.keyDown(disclosure(), { key: 'Enter' })
    expect(disclosure().getAttribute('aria-expanded')).toBe('false')
    // Closed and offline, opening it again is the held read.
    expect(disclosure().getAttribute('aria-disabled')).toBe('true')
  })

  it('sends no delete confirmed after the link dropped', async () => {
    const store = renderSidebar()
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(disclosure(), { key: 'Enter' })
    const clear = await waitFor(() => screen.getByRole('button', { name: i18nT('pages.chatSidebar.clear') }))
    confirm.mockImplementation(async () => { store.dispatch(sseDisconnected()); return true })
    await act(async () => { fireEvent.click(clear) })
    act(() => { store.dispatch(sseConnected()) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('pages.chatSidebar.delete_history_session') })) })
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(clearSessions).not.toHaveBeenCalled()
    expect(deleteSession).not.toHaveBeenCalled()
  })

  it('keeps an inactive session row readable while offline', () => {
    // Rows this old fold under a stale group otherwise.
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
    const store = renderSidebar()
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const row = screen.getByText('Session 2').closest('[data-slot-key]')!.querySelector('.session-row')!
    expect(row.getAttribute('aria-disabled')).toBe('true')
    expect(row).not.toHaveClass('opacity-50')
  })
})
