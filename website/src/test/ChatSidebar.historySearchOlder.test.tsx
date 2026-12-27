/**
 * Test: the Older Sessions search searches older sessions past the scan window.
 *
 * When `/api/sessions/search` says its window cut the search short, the pane shows
 * a button under the note. Each press asks for the next older window
 * (`window=N`) and appends its matches below a divider naming the range, until
 * every session was searched. A new query starts over at the newest window.
 *
 * Mock scaffolding mirrors ChatSidebar.historySearchScan.test.tsx.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { stubAppConfirm } from './appConfirmStub'
import { ERROR_HANDOFF_KEY, attachReport } from '../utils/errorReport'

const { sessionsSearchMock, clearSessionsMock } = vi.hoisted(() => ({
  sessionsSearchMock: vi.fn(),
  clearSessionsMock: vi.fn(),
}))

// Mock API client (sidebar fires fetch calls on mount). importOriginal keeps
// non-`api` exports (e.g. SEARCH_MIN_CHARS used by the search debounce) real.
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...Object.fromEntries(
        [
          'sessions', 'chatSlots', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot',
          'resumeChatSlot', 'deleteSession', 'agentDetail', 'spawnList', 'fetchHistory',
          'renameSlot', 'forkSession',
        ].map(k => [k, vi.fn().mockResolvedValue({})]),
      ),
      sessions: vi.fn().mockResolvedValue([]),
      chatFolders: vi.fn().mockResolvedValue([]),
      clearSessions: clearSessionsMock,
      sessionsSearch: sessionsSearchMock,
    },
  }
})

// Browser API stubs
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
import { api } from '../api/client'
import type { ChatFolder, ChatSlot, ChatHistoryItem } from '../types'
import type { RootState } from '../store'

const slot = (key: string, title?: string, folder_id?: string): ChatSlot => ({
  key, title: title ?? key, folder_id, messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
} as ChatSlot)

const histItem = (key: string, title: string): ChatHistoryItem => ({
  key, title, last_ts: '2026-01-01T00:00:00Z',
} as unknown as ChatHistoryItem)

function renderSidebar(
  slots: ChatSlot[] = [slot('s1', 'Session 1')],
  hasMore = false,
  folders?: ChatFolder[],
) {
  const history = [histItem('h1', 'Placeholder history row')]
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' },
      connected: true,
      slots,
      approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 's1',
      messages: [], slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined,
      history, historyHasMore: hasMore, historyOffset: history.length,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false } },
  })
  if (folders) qc.setQueryData(['chat-folders'], folders)
  const tree = (shown: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={shown}
              activeSlot={'s1'}
              unreadSlots={[]}
              history={history}
              historyHasMore={hasMore}
              defaultAgent={'default'}
              installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const { rerender } = render(tree(slots))
  /** Re-renders with other open tabs, which searches the newest window again. */
  const showSlots = (next: ChatSlot[]) => rerender(tree(next))
  return { qc, showSlots }
}

async function search(query: string) {
  fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
  fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: query } })
  await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith(query))
}

const row = (n: number, title: string) => ({ key: `dashboard_chat-${n}`, title, modified: 3_000_000 - n })

/** The newest window holds chat-1; window 1 holds chat-2 and chat-1 again; window 2 holds chat-3. */
function answerByWindow() {
  sessionsSearchMock.mockImplementation((q: string, _limit?: number, _folder?: string, window = 0) => {
    if (q !== 'platypus') return Promise.resolve({ sessions: [], scan: { start: 0, searched: 2000, total: 4500 } })
    if (window === 0) return Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } })
    if (window === 1) return Promise.resolve({ sessions: [row(2, 'Older platypus'), row(1, 'Newest platypus')], scan: { start: 2000, searched: 4000, total: 4500 } })
    return Promise.resolve({ sessions: [row(3, 'Oldest platypus')], scan: { start: 4000, searched: 4500, total: 4500 } })
  })
}

describe('ChatSidebar – history search of older windows', () => {
  beforeEach(() => {
  vi.mocked(api.deleteSession).mockReset().mockResolvedValue({})
    sessionsSearchMock.mockReset()
    clearSessionsMock.mockReset().mockResolvedValue({ ok: true })
    localStorage.clear()
  })

  it('appends each older window below a divider until every session was searched', async () => {
    answerByWindow()
    renderSidebar()
    await search('platypus')
    await screen.findByText('Newest platypus')
    const button = await screen.findByTestId('search-older-button')
    expect(button).toHaveTextContent('Search the next 2,000 older sessions')

    fireEvent.click(button)
    await screen.findByText('Older platypus')
    expect(sessionsSearchMock).toHaveBeenLastCalledWith('platypus', undefined, undefined, 1)
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual(['Sessions 2,001 to 4,000'])
    // The newest window's session is not listed again.
    expect(screen.getAllByText('Newest platypus')).toHaveLength(1)
    expect(screen.getByTestId('history-search-scan-note')).toHaveTextContent(
      'Searched the 4,000 most recent of 4,500 sessions; older sessions were not searched.',
    )
    expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 500 older sessions')

    fireEvent.click(screen.getByTestId('search-older-button'))
    await screen.findByText('Oldest platypus')
    expect(sessionsSearchMock).toHaveBeenLastCalledWith('platypus', undefined, undefined, 2)
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual([
      'Sessions 2,001 to 4,000', 'Sessions 4,001 to 4,500',
    ])
    expect(screen.queryByTestId('search-older-button')).toBeNull()
    expect(screen.queryByTestId('history-search-scan-note')).toBeNull()
    expect(screen.getByTestId('search-older-all-searched')).toHaveTextContent('Every session was searched')
  })

  it('removes a deleted local result from an appended window', async () => {
    stubAppConfirm(true)
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    const title = await screen.findByText('Older platypus')
    const olderRow = title.closest('[role="button"]')
    expect(olderRow).not.toBeNull()
    fireEvent.click(within(olderRow!).getByLabelText('Delete history session'))
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
  })

  it('drops appended windows after clearing closed sessions', async () => {
    stubAppConfirm(true)
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')

    fireEvent.click(screen.getByRole('button', { name: /^delete all$/i }))
    await waitFor(() => expect(clearSessionsMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
  })

  // The gateway deletes first and saves the channel link's release after it, so its
  // 503 for that save still follows a delete that happened.
  it('removes deleted results from appended windows when only a channel link release is unsaved', async () => {
    stubAppConfirm(true)
    const unsaved = (result: object) => Object.assign(new Error('unavailable'), {
      status: 503, body: JSON.stringify({ ok: false, code: 'channel_link_release_unsaved', ...result }),
    })
    vi.mocked(api.deleteSession).mockRejectedValueOnce(unsaved({ deleted: true }))
    clearSessionsMock.mockRejectedValueOnce(unsaved({ cleared: 1, failed: 0, undeletable: [] }))
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus'), row(3, 'Oldest platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    const olderRow = (await screen.findByText('Older platypus')).closest('[role="button"]') as HTMLElement
    fireEvent.click(within(olderRow).getByLabelText('Delete history session'))
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.getByText('Oldest platypus')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /^delete all$/i }))
    await waitFor(() => expect(screen.queryByText('Oldest platypus')).toBeNull())
  })

  it('drops appended windows when the selected folder subtree changes', async () => {
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
    const folders: ChatFolder[] = [
      { id: 'alpha', name: 'Alpha', order: 0, collapsed: false },
      { id: 'child', name: 'Child', order: 0, parent_id: 'alpha', collapsed: false },
    ]
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [{ ...row(2, 'Older platypus'), folder_id: 'child' }], scan: { start: 2000, searched: 4000, total: 4500 } }))
    const { qc } = renderSidebar([slot('s1', 'Session 1', 'alpha')], false, folders)
    await screen.findByTestId('folder-menu-alpha')
    act(() => { fireEvent.keyDown(screen.getByTestId('folder-menu-alpha'), { key: 'Enter' }) })
    act(() => { fireEvent.click(screen.getByTestId('folder-search-in-alpha')) })
    fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
    fireEvent.change(document.querySelector('#history-pane input') as HTMLInputElement, { target: { value: 'platypus' } })
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith('platypus', undefined, 'alpha'))
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')

    act(() => {
      qc.setQueryData(['chat-folders'], [folders[0], { ...folders[1], parent_id: null }])
    })
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
  })

  it('keeps a peer row and a local row that share a key, one per window', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [{ ...row(9, 'Peer platypus'), instance_id: 'peer-1', instance_name: 'Peer' }], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(9, 'Local platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    await screen.findByText('Peer platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    expect(await screen.findByText('Local platypus')).toBeTruthy()
    expect(screen.getByText('Peer platypus')).toBeTruthy()
  })

  it('labels each divider from the range the reply says it read', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 3500, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual(['Sessions 2,001 to 3,500'])
    expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 1,000 older sessions')
  })

  it.each([
    ['no start', { searched: 2000, total: 4500 }],
    ['start 0', { start: 0, searched: 2000, total: 4500 }],
  ])('does not append a reply for another window, as from a gateway that ignores window (%s)', async (_label, scan) => {
    sessionsSearchMock.mockResolvedValue({ sessions: [row(1, 'Newest platypus')], scan })
    renderSidebar()
    await search('platypus')
    const newestCalls = () => sessionsSearchMock.mock.calls.filter(c => (c[3] ?? 0) === 0).length
    const before = newestCalls()
    fireEvent.click(await screen.findByTestId('search-older-button'))
    const failure = await screen.findByTestId('search-older-failed')
    expect(failure).toHaveTextContent('Searching older sessions failed. Try again.')
    expect(sessionsSearchMock).toHaveBeenLastCalledWith('platypus', undefined, undefined, 1)
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    // The newest window is not searched again, so the failure does not loop.
    expect(newestCalls()).toBe(before)
  })

  it('restarts at the new size when an older reply shows the scan window was resized', async () => {
    let size = 2000
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        return Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: size, total: 6000 } })
      }
      // The gateway's scan window is now 2,500 sessions.
      size = 2500
      return Promise.resolve({ sessions: [row(2, 'Older platypus')], scan: { start: 2500, searched: 5000, total: 6000 } })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    // The refreshed newest window offers the next window at the new size.
    await waitFor(() => expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 2,500 older sessions'))
    expect(screen.queryByText('Older platypus')).toBeNull()
    expect(screen.queryByTestId('search-older-failed')).toBeNull()

    fireEvent.click(screen.getByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    expect(sessionsSearchMock).toHaveBeenLastCalledWith('platypus', undefined, undefined, 1)
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual(['Sessions 2,501 to 5,000'])
    expect(screen.queryByTestId('search-older-failed')).toBeNull()
  })

  it('refreshes the newest window when a grown scan window starts past the store', async () => {
    let newestCalls = 0
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        newestCalls += 1
        return Promise.resolve(newestCalls === 1
          ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 3000 } }
          : { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 3000, total: 3000 } })
      }
      return Promise.resolve({ sessions: [], scan: { start: 4000, searched: 3000, total: 3000 } })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await waitFor(() => expect(newestCalls).toBe(2))
    expect(screen.queryByTestId('search-older-failed')).toBeNull()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    expect(screen.queryByTestId('search-older-button')).toBeNull()
  })

  it('refreshes the newest window when a later reply reports a smaller total', async () => {
    let newestCalls = 0
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        newestCalls += 1
        const total = newestCalls === 1 ? 4500 : 4200
        return Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total } })
      }
      return Promise.resolve({
        sessions: [row(2, 'Moved platypus')],
        scan: { start: 2000, searched: 4000, total: 4200 },
      })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await waitFor(() => expect(newestCalls).toBe(2))
    expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 2,000 older sessions')
    expect(screen.queryByText('Moved platypus')).toBeNull()
    expect(screen.queryByTestId('search-older-all-searched')).toBeNull()
    expect(screen.queryByTestId('search-older-failed')).toBeNull()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
  })

  it('restarts the walk when a newest refresh reports fewer sessions after a window was appended', async () => {
    let newestTotal = 4500
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) return Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: newestTotal } })
      if (window === 1) return Promise.resolve({ sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } })
      return Promise.resolve({ sessions: [row(3, 'Shifted platypus')], scan: { start: 4000, searched: 4200, total: 4200 } })
    })
    const { showSlots } = renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    // 300 sessions are deleted, then a tab title change searches the newest window again.
    newestTotal = 4200
    const calls = sessionsSearchMock.mock.calls.length
    showSlots([slot('s1', 'Session 1 renamed')])
    await waitFor(() => expect(sessionsSearchMock.mock.calls.length).toBeGreaterThan(calls))
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 2,000 older sessions')
    expect(screen.queryByTestId('search-older-all-searched')).toBeNull()
  })

  it('drops appended windows when a newest refresh covers the whole store', async () => {
    let newestTitle = 'Newest platypus'
    let newestCalls = 0
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        newestCalls += 1
        return Promise.resolve(newestCalls === 1
          ? { sessions: [row(1, newestTitle)], scan: { start: 0, searched: 2000, total: 4500 } }
          : { sessions: [row(1, newestTitle)] })
      }
      return Promise.resolve({
        sessions: [row(2, 'Deleted platypus')],
        scan: { start: 2000, searched: 4000, total: 4500 },
      })
    })
    const { showSlots } = renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Deleted platypus')

    newestTitle = 'Newest platypus, renamed'
    showSlots([slot('s1', 'Session 1 renamed')])
    await screen.findByText('Newest platypus, renamed')
    await waitFor(() => expect(screen.queryByText('Deleted platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    expect(screen.queryByTestId('search-older-button')).toBeNull()
    expect(screen.queryByTestId('search-older-all-searched')).toBeNull()
    expect(screen.queryByTestId('search-older-failed')).toBeNull()
  })

  it('drops the appended windows when a newest refresh reports more sessions', async () => {
    let newestTotal = 4500
    let newestTitle = 'Newest platypus'
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, newestTitle)], scan: { start: 0, searched: 2000, total: newestTotal } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    const { showSlots } = renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    // A new chat is written, then a tab title change searches the newest window again.
    newestTotal = 4600
    newestTitle = 'Newest platypus, written to'
    showSlots([slot('s1', 'Session 1 renamed')])
    await screen.findByText('Newest platypus, written to')
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    expect(screen.getByTestId('search-older-button')).toHaveTextContent('Search the next 2,000 older sessions')
  })

  it.each([
    ['the same total, as when a session is continued', 4500, 2000],
    ['another scan window size and the same total', 4500, 2500],
  ])('drops the appended windows when a newest refresh reports %s', async (_label, total, searched) => {
    let newest = { title: 'Newest platypus', searched: 2000 }
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, newest.title)], scan: { start: 0, searched: newest.searched, total } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: newest.searched, searched: 4500, total } }))
    const { showSlots } = renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')

    newest = { title: 'Newest platypus, written to', searched }
    showSlots([slot('s1', 'Session 1 renamed')])
    await screen.findByText('Newest platypus, written to')
    await waitFor(() => expect(screen.queryByText('Older platypus')).toBeNull())
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()

    // The next press starts the walk again at window 1.
    fireEvent.click(screen.getByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    expect(sessionsSearchMock).toHaveBeenLastCalledWith('platypus', undefined, undefined, 1)
  })

  it('keeps the appended windows across a re-render that does not search the newest window again', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    const { showSlots } = renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    const calls = sessionsSearchMock.mock.calls.length

    // Same titles in a new array: the sidebar re-renders with the same newest reply.
    showSlots([slot('s1', 'Session 1')])
    expect(screen.getByText('Older platypus')).toBeTruthy()
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual(['Sessions 2,001 to 4,000'])
    expect(sessionsSearchMock.mock.calls.length).toBe(calls)
  })

  it('leaves focus where the reader moved it while the last window was searched', async () => {
    let answerLast: (v: unknown) => void = () => {}
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => (window === 0
      ? Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 3000 } })
      : new Promise(resolve => { answerLast = resolve })))
    renderSidebar()
    await search('platypus')
    const button = await screen.findByTestId('search-older-button')
    button.focus()
    fireEvent.click(button)
    const input = screen.getByPlaceholderText(/search older sessions/i)
    input.focus()
    await act(async () => { answerLast({ sessions: [], scan: { start: 2000, searched: 3000, total: 3000 } }) })
    expect(await screen.findByTestId('search-older-all-searched')).toBeTruthy()
    expect(input).toHaveFocus()
  })

  it('moves focus to the done line when the pressed button still held it', async () => {
    let answerLast: (v: unknown) => void = () => {}
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => (window === 0
      ? Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 3000 } })
      : new Promise(resolve => { answerLast = resolve })))
    renderSidebar()
    await search('platypus')
    const button = await screen.findByTestId('search-older-button')
    button.focus()
    fireEvent.click(button)
    expect(button).toHaveFocus()
    await act(async () => { answerLast({ sessions: [], scan: { start: 2000, searched: 3000, total: 3000 } }) })
    expect(await screen.findByTestId('search-older-all-searched')).toHaveFocus()
  })

  it('refreshes the newest window when an older reply reports that the store is empty', async () => {
    let newestCalls = 0
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        newestCalls += 1
        return Promise.resolve(newestCalls === 1
          ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
          : { sessions: [] })
      }
      return Promise.resolve({ sessions: [], scan: { start: 2000, searched: 0, total: 0 } })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await waitFor(() => expect(newestCalls).toBe(2))
    expect(screen.queryByTestId('search-older-failed')).toBeNull()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    expect(screen.queryByTestId('search-older-button')).toBeNull()
  })

  it('restarts when the store shrinks to exactly the window asked for', async () => {
    // Window 1 starts at 2,000 and exactly 2,000 sessions remain.
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [], scan: { start: 2000, searched: 2000, total: 2000 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await waitFor(() => expect(screen.getByTestId('search-older-button')).not.toHaveAttribute('aria-disabled'))
    expect(screen.queryByTestId('search-older-all-searched')).toBeNull()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
  })

  it('drops an older window that answers after the query changed', async () => {
    let answerLate: (v: unknown) => void = () => {}
    sessionsSearchMock.mockImplementation((q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 1) return new Promise(resolve => { answerLate = resolve })
      return Promise.resolve({ sessions: q === 'platypus' ? [row(1, 'Newest platypus')] : [], scan: { start: 0, searched: 2000, total: 4500 } })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: 'wombat' } })
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith('wombat'))
    await act(async () => {
      answerLate({ sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } })
    })
    expect(screen.queryByText('Older platypus')).toBeNull()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
    // The new query's button is offered once the dropped request has settled.
    expect(await screen.findByTestId('search-older-button')).not.toHaveAttribute('aria-disabled')
  })

  it('keeps the button busy until a request dropped by a new query settles', async () => {
    let answerLate: (v: unknown) => void = () => {}
    sessionsSearchMock.mockImplementation((q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 1 && q === 'platypus') return new Promise(resolve => { answerLate = resolve })
      return Promise.resolve({ sessions: [], scan: { start: 0, searched: 2000, total: 4500 } })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: 'wombat' } })
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith('wombat'))
    const button = await screen.findByTestId('search-older-button')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(button)
    expect(sessionsSearchMock).not.toHaveBeenCalledWith('wombat', undefined, undefined, 1)
    await act(async () => { answerLate({ sessions: [], scan: { start: 2000, searched: 4000, total: 4500 } }) })
    await waitFor(() => expect(screen.getByTestId('search-older-button')).not.toHaveAttribute('aria-disabled'))
  })

  it('hides the button until the newest window answers the current query', async () => {
    let answerNewest: (v: unknown) => void = () => {}
    sessionsSearchMock.mockImplementation((q: string) => (q === 'platypus'
      ? Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } })
      : new Promise(resolve => { answerNewest = resolve })))
    renderSidebar()
    await search('platypus')
    await screen.findByTestId('search-older-button')
    fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: 'wombat' } })
    // The previous query's result is still on screen, but its counts do not answer this query.
    expect(screen.queryByTestId('search-older-button')).toBeNull()
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith('wombat'))
    expect(screen.queryByTestId('search-older-button')).toBeNull()
    await act(async () => { answerNewest({ sessions: [], scan: { start: 0, searched: 2000, total: 3000 } }) })
    expect(await screen.findByTestId('search-older-button')).toHaveTextContent('Search the next 1,000 older sessions')
  })

  it('says an older window matched nothing', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByTestId('search-older-window-divider')
    expect(screen.getByTestId('search-older-window-divider')).toHaveTextContent('Sessions 2,001 to 4,000')
    expect(screen.getByText('No sessions match')).toBeTruthy()
  })

  it('does not say no match when an older window only repeats a visible result', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(1, 'Newest platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByTestId('search-older-window-divider')
    expect(screen.getAllByText('Newest platypus')).toHaveLength(1)
    expect(screen.queryByText('No sessions match')).toBeNull()
  })

  it('does not say no match when a later window only repeats an earlier window result', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => {
      if (window === 0) {
        return Promise.resolve({
          sessions: [row(1, 'Newest platypus')],
          scan: { start: 0, searched: 2000, total: 4500 },
        })
      }
      return Promise.resolve({
        sessions: [row(2, 'Older platypus')],
        scan: window === 1
          ? { start: 2000, searched: 4000, total: 4500 }
          : { start: 4000, searched: 4500, total: 4500 },
      })
    })
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    fireEvent.click(screen.getByTestId('search-older-button'))
    await waitFor(() => expect(screen.getAllByTestId('search-older-window-divider')).toHaveLength(2))
    expect(screen.getAllByText('Older platypus')).toHaveLength(1)
    expect(screen.queryByText('No sessions match')).toBeNull()
  })

  it('names the newest range above its empty line when an older window matched', async () => {
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => Promise.resolve(window === 0
      ? { sessions: [], scan: { start: 0, searched: 2000, total: 4500 } }
      : { sessions: [row(2, 'Older platypus')], scan: { start: 2000, searched: 4000, total: 4500 } }))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')
    expect(screen.getAllByTestId('search-older-window-divider').map(d => d.textContent)).toEqual([
      'Sessions 1 to 2,000', 'Sessions 2,001 to 4,000',
    ])
    expect(screen.getByText('No sessions match')).toBeTruthy()
  })

  it('shows Load more during an active search when more history exists', async () => {
    answerByWindow()
    renderSidebar([slot('s1', 'Session 1')], true)
    await search('platypus')
    expect(await screen.findByTestId('search-older-button')).toBeTruthy()
    expect(await screen.findByText('Load more…')).toBeTruthy()
  })

  it('starts over at the newest window on a new query', async () => {
    answerByWindow()
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('Older platypus')

    fireEvent.change(screen.getByPlaceholderText(/search older sessions/i), { target: { value: 'wombat' } })
    await waitFor(() => expect(sessionsSearchMock).toHaveBeenCalledWith('wombat'))
    await waitFor(() => expect(screen.queryByTestId('search-older-window-divider')).toBeNull())
    expect(screen.queryByText('Older platypus')).toBeNull()
    expect(await screen.findByTestId('search-older-button')).toHaveTextContent('Search the next 2,000 older sessions')
  })

  it('keeps the button after a rejected window and hands the request failure to the agent', async () => {
    const failure = attachReport(new Error('The older-window request returned a database error'), {
      id: 'older-window-failure',
      at: 0,
      source: 'api',
      message: 'The older-window request returned a database error',
      status: 500,
      endpoint: '/api/sessions/search',
      route: '/chat',
      detail: 'The older-window request returned a database error',
    })
    sessionsSearchMock.mockImplementation((_q: string, _limit?: number, _folder?: string, window = 0) => (window === 0
      ? Promise.resolve({ sessions: [row(1, 'Newest platypus')], scan: { start: 0, searched: 2000, total: 4500 } })
      : Promise.reject(failure)))
    renderSidebar()
    await search('platypus')
    fireEvent.click(await screen.findByTestId('search-older-button'))
    const notice = await screen.findByTestId('search-older-failed')
    expect(notice).toHaveTextContent('Searching older sessions failed. Try again.')
    expect(notice).toHaveTextContent('The older-window request returned a database error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    const staged = sessionStorage.getItem(ERROR_HANDOFF_KEY) ?? ''
    expect(staged).toContain('The older-window request returned a database error')
    expect(staged).toContain('/api/sessions/search -> HTTP 500')
    expect(screen.getByTestId('search-older-button')).toBeEnabled()
    expect(screen.queryByTestId('search-older-window-divider')).toBeNull()
  })

  it('shows no button when the newest window reached every session', async () => {
    sessionsSearchMock.mockResolvedValue({ sessions: [row(1, 'Newest platypus')] })
    renderSidebar()
    await search('platypus')
    await screen.findByText('Newest platypus')
    expect(screen.queryByTestId('search-older-button')).toBeNull()
  })
})
