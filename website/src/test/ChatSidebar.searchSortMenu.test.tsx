/**
 * The "Sort sessions by" rows while a search ranks the list: the rows are drawn
 * best match first, so the menu says so under the saved sort, which stays checked
 * (a cleared search returns to it). The fixture's server reply ranks the OLDER chat
 * first, so a list still in Newest order would draw the two the other way round.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

const { sessionsSearchMock } = vi.hoisted(() => ({
  sessionsSearchMock: vi.fn(() => Promise.resolve({
    sessions: [
      { key: 'k-old', title: 'Deploy notes from October', snippet: '…deploy…' },
      { key: 'k-new', title: 'Deploy check today', snippet: '…deploy…' },
    ],
  })),
}))

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...Object.fromEntries(
        ['sessions', 'chatSlots', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
          'deleteSession', 'agentDetail', 'spawnList', 'fetchHistory', 'renameSlot', 'forkSession', 'updateChatFolder',
        ].map(k => [k, vi.fn().mockResolvedValue({})]),
      ),
      chatFolders: vi.fn().mockResolvedValue([]),
      chatTags: vi.fn().mockResolvedValue([]),
      kirocrewConfig: vi.fn(async () => ({ dashboard: { session_sort: 'date-desc' } })),
      sessionsSearch: sessionsSearchMock,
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
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatSidebar from '../pages/ChatSidebar'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'

const slot = (key: string, title: string, lastTs: string): ChatSlot => ({
  key, title, messages: 3, running: false, mode: '', created: lastTs, last_ts: lastTs, last_message: 'deploy', folder_id: undefined,
} as ChatSlot)

const SLOTS = [
  slot('k-new', 'Deploy check today', '2026-12-01T09:00:00Z'),
  slot('k-old', 'Deploy notes from October', '2026-10-01T09:00:00Z'),
]

function renderSidebar() {
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: {}, connected: true, slots: SLOTS, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null, slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { ...defaults.chat, activeSlot: null, slotStatusDetail: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false } } })
  qc.setQueryData(['chat-folders'], [])
  qc.setQueryData(['tag-columns'], [])
  qc.setQueryData(['kirocrewConfig'], { dashboard: { session_sort: 'date-desc' } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar slots={SLOTS} activeSlot={null} unreadSlots={[]} history={[]} historyHasMore={false} defaultAgent="default" installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

const drawnKeys = () => [...document.querySelectorAll<HTMLElement>('[data-session-row]')].map(el => el.getAttribute('data-session-row'))
const search = (text: string) => fireEvent.change(screen.getByPlaceholderText(/search sessions/i), { target: { value: text } })
const openMenu = async () => {
  fireEvent.keyDown(screen.getByLabelText('Sort and filter sessions'), { key: 'Enter' })
  await screen.findByTestId('folder-order-custom')
}
const closeMenu = async () => {
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByTestId('folder-order-custom')).toBeNull())
}
const checkedSort = () => screen.getAllByRole('menuitemradio')
  .filter(r => r.getAttribute('aria-checked') === 'true' && !r.hasAttribute('data-testid'))
  .map(r => r.textContent?.trim())

beforeEach(() => {
  sessionsSearchMock.mockClear()
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
})

describe('the sort menu during a sidebar search', () => {
  it('says matches are listed best first, keeps the saved sort checked, and drops the note once the search is cleared', async () => {
    renderSidebar()
    await waitFor(() => expect(drawnKeys()).toEqual(['k-new', 'k-old']))

    // Negative control: no search, no note.
    await openMenu()
    expect(screen.queryByTestId('sort-search-ranked-note')).toBeNull()
    expect(checkedSort()).toEqual(['Newest'])
    await closeMenu()

    search('deploy')
    await waitFor(() => expect(screen.getByTestId('sidebar-search-count').textContent).toBe('2 matches, best first'))
    expect(drawnKeys()).toEqual(['k-old', 'k-new'])

    await openMenu()
    expect(screen.getByTestId('sort-search-ranked-note').textContent).toBe(
      'While you search, matches are listed best first. This sort applies again when you clear the search.',
    )
    expect(checkedSort()).toEqual(['Newest'])
    await closeMenu()

    search('')
    await waitFor(() => expect(drawnKeys()).toEqual(['k-new', 'k-old']))
    await openMenu()
    expect(screen.queryByTestId('sort-search-ranked-note')).toBeNull()
  })
})
