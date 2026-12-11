/**
 * The sort menu while a search ranks the list. The rows are in the server's
 * order, best first, while the saved sort ("Newest") stays the checked row: it
 * is still the saved setting and still orders the rows the server did not rank.
 * So the menu says what is in effect: a caption under "Sort sessions by" that
 * names the search order and that the sort applies again when the search is
 * cleared. The caption is shown only while the server's ranking is in use, and
 * each sort row names it as its description then, so a screen reader reading
 * the focused row hears it too.
 *
 * The fixture ranks the OLDER chat first, as the server does when its title
 * carries the word (a title hit outweighs the recency boost), so the drawn order
 * and the checked sort visibly disagree.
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

const CAPTION = 'sidebar-search-sort-caption'
const search = (text: string) => fireEvent.change(screen.getByPlaceholderText(/search sessions/i), { target: { value: text } })
const drawnKeys = () => [...document.querySelectorAll<HTMLElement>('[data-session-row]')].map(el => el.getAttribute('data-session-row'))
const openSortMenu = async () => {
  fireEvent.keyDown(screen.getByLabelText('Sort and filter sessions'), { key: 'Enter' })
  await screen.findByTestId('folder-order-custom')
}
const closeSortMenu = async () => {
  fireEvent.keyDown(document.querySelector('[role="menu"]')!, { key: 'Escape' })
  await waitFor(() => expect(document.querySelector('[role="menu"]')).toBeNull())
}
const newestRow = () => screen.getAllByRole('menuitemradio').find(r => (r.textContent ?? '').includes('Newest'))!
const checkedSortRow = () => newestRow().getAttribute('aria-checked')

beforeEach(() => {
  sessionsSearchMock.mockClear()
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
})

describe('the sort menu while a search ranks the list', () => {
  it('shows no caption before any search', async () => {
    renderSidebar()
    await waitFor(() => expect(drawnKeys()).toEqual(['k-new', 'k-old']))
    await openSortMenu()
    expect(screen.queryByTestId(CAPTION)).toBeNull()
    expect(checkedSortRow()).toBe('true')
    expect(newestRow().hasAttribute('aria-describedby')).toBe(false)
  })

  it('says the matches are listed best first, keeps the saved sort checked, and drops the caption when the search clears', async () => {
    renderSidebar()
    await waitFor(() => expect(drawnKeys()).toEqual(['k-new', 'k-old']))

    search('deploy')
    await waitFor(() => expect(screen.getByTestId('sidebar-search-count').textContent).toBe('2 matches, best first'))
    expect(drawnKeys()).toEqual(['k-old', 'k-new'])

    await openSortMenu()
    expect(screen.getByTestId(CAPTION).textContent).toBe(
      'While you search, matches are listed best first. The sort you chose applies again when you clear the search.',
    )
    expect(checkedSortRow()).toBe('true')
    expect(newestRow().getAttribute('aria-describedby')).toBe(screen.getByTestId(CAPTION).id)
    expect(drawnKeys()).toEqual(['k-old', 'k-new'])
    await closeSortMenu()

    search('')
    await waitFor(() => expect(drawnKeys()).toEqual(['k-new', 'k-old']))
    await openSortMenu()
    expect(screen.queryByTestId(CAPTION)).toBeNull()
    expect(checkedSortRow()).toBe('true')
    expect(newestRow().hasAttribute('aria-describedby')).toBe(false)
  })
})
