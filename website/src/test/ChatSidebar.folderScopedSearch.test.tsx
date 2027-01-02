/**
 * "Search in this folder" scopes the sidebar's session search to one folder and
 * the folders nested under it.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { setWarm } from '../store/instancesSlice'
import { requestFolderReveal } from '../store/chatSlice'

vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ sessionsSearch: vi.fn(), instancesSearchSessions: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import type { RootState } from '../store'
import type { ChatFolder, ChatHistoryItem, ChatSlot } from '../types'

const folders: ChatFolder[] = [
  { id: 'alpha', name: 'Alpha', order: 0, collapsed: false },
  { id: 'alpha-sub', name: 'Alpha notes', order: 0, parent_id: 'alpha', collapsed: false },
  { id: 'beta', name: 'Beta', order: 1, collapsed: false },
]
const slots: ChatSlot[] = [
  { key: 'chat-1-100', title: 'walrus plan', running: false, messages: 2, folder_id: 'alpha' },
  { key: 'chat-2-200', title: 'walrus notes', running: false, messages: 2, folder_id: 'alpha-sub' },
  { key: 'chat-3-300', title: 'walrus elsewhere', running: false, messages: 2, folder_id: 'beta' },
]

const closed = (key: string, title: string, folder_id?: string): ChatHistoryItem => ({
  key, title, folder_id, last_ts: '2026-01-01T00:00:00Z',
} as unknown as ChatHistoryItem)

function renderSidebar({ history = [], warm = false }: { history?: ChatHistoryItem[]; warm?: boolean } = {}) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {}, workflowRuns: {} } as unknown as RootState['chat'],
  })
  if (warm) store.dispatch(setWarm({ id: 'inst-a', conn: { port: 45123, token: 't' } }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  const tree = (tabs: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={tabs} activeSlot={null} unreadSlots={[]}
              history={history} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const { rerender } = render(tree(slots))
  return { qc, store, rerenderWith: (tabs: ChatSlot[]) => rerender(tree(tabs)) }
}

const sidebarField = () => document.getElementById('chat-sidebar-search-input') as HTMLInputElement

function scopeToAlpha() {
  act(() => { fireEvent.keyDown(screen.getByTestId('folder-menu-alpha'), { key: 'Enter' }) })
  act(() => { fireEvent.click(screen.getByTestId('folder-search-in-alpha')) })
}

function openOlderSessions(): HTMLInputElement {
  fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
  return document.querySelector('#history-pane input') as HTMLInputElement
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
  // Every slot matches on the server; the scope must do the narrowing.
  mocks.sessionsSearch.mockResolvedValue({
    sessions: slots.map(s => ({ key: `dashboard_${s.key}`, title: s.title, folder_id: s.folder_id })),
  })
  mocks.instancesSearchSessions.mockResolvedValue({ sessions: [] })
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('Search in this folder', () => {
  it('shows a chip naming the folder and focuses the search field', async () => {
    renderSidebar()
    scopeToAlpha()
    expect(screen.getByTestId('search-scope-chip').textContent).toContain('In: Alpha')
    await waitFor(() => expect(document.activeElement).toBe(sidebarField()))
  })

  it('sends the folder id and keeps only rows filed in the folder subtree', async () => {
    renderSidebar()
    scopeToAlpha()
    fireEvent.change(sidebarField(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    await waitFor(() => expect(screen.queryByText('walrus elsewhere')).toBeNull())
    expect(screen.getByText('walrus plan')).toBeTruthy()
    expect(screen.getByText('walrus notes')).toBeTruthy()
  })

  it('clearing the chip searches every folder again', async () => {
    renderSidebar()
    scopeToAlpha()
    fireEvent.change(sidebarField(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    await waitFor(() => expect(screen.queryByText('walrus elsewhere')).toBeNull())
    mocks.sessionsSearch.mockClear()
    act(() => { fireEvent.click(screen.getByTestId('search-scope-chip')) })
    expect(screen.queryByTestId('search-scope-chip')).toBeNull()
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus'))
    expect(mocks.sessionsSearch).not.toHaveBeenCalledWith('walrus', undefined, 'alpha')
    await screen.findByText('walrus elsewhere')
  })

  it('names the folder in the field placeholder and ties the chip to the field', () => {
    renderSidebar()
    scopeToAlpha()
    expect(sidebarField().placeholder).toBe('Search in Alpha…')
    const chipRow = document.getElementById(sidebarField().getAttribute('aria-describedby') ?? '')
    expect(chipRow?.textContent).toContain('In: Alpha')
  })

  it('says the scoped folder had no match', async () => {
    mocks.sessionsSearch.mockResolvedValue({ sessions: [] })
    renderSidebar()
    scopeToAlpha()
    fireEvent.change(sidebarField(), { target: { value: 'zebra' } })
    await screen.findByText('No sessions in Alpha match')
  })

  it('drops the chip once the scoped folder is gone', async () => {
    const { qc } = renderSidebar()
    scopeToAlpha()
    expect(screen.getByTestId('search-scope-chip')).toBeTruthy()
    act(() => { qc.setQueryData(['chat-folders'], folders.filter(f => f.id === 'beta')) })
    await waitFor(() => expect(screen.queryByTestId('search-scope-chip')).toBeNull())
    fireEvent.change(sidebarField(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus'))
    expect(mocks.sessionsSearch).not.toHaveBeenCalledWith('walrus', undefined, 'alpha')
  })
})

describe('Search in this folder, in Older Sessions', () => {
  const history = [
    closed('dashboard_closed-a', 'walrus closed in alpha', 'alpha'),
    closed('dashboard_closed-b', 'walrus closed in beta', 'beta'),
  ]

  it('searches the folder\'s older window, and a scope change drops it', async () => {
    mocks.sessionsSearch.mockImplementation((_q: string, _limit?: number, folderId?: string, window = 0) => Promise.resolve(
      window === 0
        ? { sessions: [], scan: { start: 0, searched: 2000, total: 4500 } }
        : { sessions: [{ key: 'dashboard_old-a', title: 'walrus in an older window', folder_id: folderId }], scan: { start: 2000, searched: 4000, total: 4500 } },
    ))
    renderSidebar({ history })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    fireEvent.click(await screen.findByTestId('search-older-button'))
    await screen.findByText('walrus in an older window')
    expect(mocks.sessionsSearch).toHaveBeenLastCalledWith('walrus', undefined, 'alpha', 1)
    expect(screen.getAllByTestId('search-older-window-divider').length).toBeGreaterThan(0)
    act(() => { fireEvent.click(screen.getByTestId('history-search-scope-chip')) })
    await waitFor(() => expect(screen.queryByTestId('search-older-window-divider')).toBeNull())
    expect(screen.queryByText('walrus in an older window')).toBeNull()
  })

  it('keeps the closed sessions of the folder subtree and shows the chip', async () => {
    mocks.sessionsSearch.mockResolvedValue({
      sessions: [{ key: 'dashboard_old-a', title: 'walrus from long ago', folder_id: 'alpha-sub' }],
    })
    renderSidebar({ history })
    scopeToAlpha()
    const field = openOlderSessions()
    expect(field.placeholder).toBe('Search in Alpha…')
    expect(screen.getByTestId('history-search-scope-chip').textContent).toContain('In: Alpha')
    fireEvent.change(field, { target: { value: 'walrus' } })
    await screen.findByText('walrus from long ago')
    expect(screen.getByText('walrus closed in alpha')).toBeTruthy()
    expect(screen.queryByText('walrus closed in beta')).toBeNull()
    expect(mocks.sessionsSearch).toHaveBeenCalledTimes(1)
    expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha')
  })

  it('keeps a short query to the folder subtree too', () => {
    renderSidebar({ history })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'w' } })
    expect(screen.getByText('walrus closed in alpha')).toBeTruthy()
    expect(screen.queryByText('walrus closed in beta')).toBeNull()
    expect(mocks.sessionsSearch).not.toHaveBeenCalled()
  })

  it('does not federate a scoped search to connected crews', async () => {
    renderSidebar({ history, warm: true })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    expect(mocks.instancesSearchSessions).not.toHaveBeenCalled()
    act(() => { fireEvent.click(screen.getByTestId('history-search-scope-chip')) })
    await waitFor(() => expect(mocks.instancesSearchSessions).toHaveBeenCalledWith('walrus'))
  })

  it('drops the unscoped rows as soon as a scope is chosen', async () => {
    mocks.sessionsSearch.mockImplementation((_q: string, _limit?: number, folderId?: string) => (
      folderId === 'alpha'
        ? new Promise(() => {})
        : Promise.resolve({ sessions: [{ key: 'dashboard_any', title: 'walrus from anywhere' }] })
    ))
    renderSidebar({ history })
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await screen.findByText('walrus from anywhere')
    scopeToAlpha()
    await waitFor(() => expect(screen.queryByText('walrus from anywhere')).toBeNull())
    expect(screen.getByText('walrus closed in alpha')).toBeTruthy()
  })

  it('discards a reply that arrives after the scope changed', async () => {
    let answerScoped: (value: unknown) => void = () => {}
    mocks.sessionsSearch.mockImplementation((_q: string, _limit?: number, folderId?: string) => (
      folderId === 'alpha'
        ? new Promise(resolve => { answerScoped = resolve })
        : Promise.resolve({ sessions: [{ key: 'dashboard_any', title: 'walrus from anywhere' }] })
    ))
    renderSidebar({ history })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    act(() => { fireEvent.click(screen.getByTestId('history-search-scope-chip')) })
    await screen.findByText('walrus from anywhere')
    await act(async () => { answerScoped({ sessions: [{ key: 'dashboard_late', title: 'walrus late alpha reply' }] }) })
    expect(screen.getByText('walrus from anywhere')).toBeTruthy()
    expect(screen.queryByText('walrus late alpha reply')).toBeNull()
  })

  it('searches again when an open tab moves into the scoped folder', async () => {
    const { rerenderWith } = renderSidebar()
    scopeToAlpha()
    fireEvent.change(sidebarField(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    const calls = mocks.sessionsSearch.mock.calls.length
    rerenderWith(slots.map(s => (s.key === 'chat-3-300' ? { ...s, folder_id: 'alpha' } : s)))
    await waitFor(() => expect(mocks.sessionsSearch.mock.calls.length).toBeGreaterThan(calls))
    expect(mocks.sessionsSearch).toHaveBeenLastCalledWith('walrus', undefined, 'alpha')
  })

  it('searches again when a folder moves into and out of the scoped subtree', async () => {
    const { qc } = renderSidebar()
    scopeToAlpha()
    fireEvent.change(sidebarField(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    const callsBeforeMoveIn = mocks.sessionsSearch.mock.calls.length
    act(() => {
      qc.setQueryData<ChatFolder[]>(['chat-folders'], current =>
        current?.map(folder => (folder.id === 'beta' ? { ...folder, parent_id: 'alpha' } : folder)))
    })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledTimes(callsBeforeMoveIn + 1))
    const callsBeforeMoveOut = mocks.sessionsSearch.mock.calls.length
    act(() => {
      qc.setQueryData<ChatFolder[]>(['chat-folders'], current =>
        current?.map(folder => (folder.id === 'beta' ? { ...folder, parent_id: undefined } : folder)))
    })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledTimes(callsBeforeMoveOut + 1))
    expect(mocks.sessionsSearch).toHaveBeenLastCalledWith('walrus', undefined, 'alpha')
  })

  it('searches Older Sessions again when a folder moves into and out of the scoped subtree', async () => {
    const { qc } = renderSidebar({ history })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledWith('walrus', undefined, 'alpha'))
    const callsBeforeMoveIn = mocks.sessionsSearch.mock.calls.length
    act(() => {
      qc.setQueryData<ChatFolder[]>(['chat-folders'], current =>
        current?.map(folder => (folder.id === 'beta' ? { ...folder, parent_id: 'alpha' } : folder)))
    })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledTimes(callsBeforeMoveIn + 1))
    const callsBeforeMoveOut = mocks.sessionsSearch.mock.calls.length
    act(() => {
      qc.setQueryData<ChatFolder[]>(['chat-folders'], current =>
        current?.map(folder => (folder.id === 'beta' ? { ...folder, parent_id: undefined } : folder)))
    })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledTimes(callsBeforeMoveOut + 1))
    expect(mocks.sessionsSearch).toHaveBeenLastCalledWith('walrus', undefined, 'alpha')
  })

  it('runs a trailing scoped search when the folder subtree changes during a request', async () => {
    let resolveSearch: (value: { sessions: never[] }) => void = () => {}
    const pendingSearch = new Promise<{ sessions: never[] }>(resolve => { resolveSearch = resolve })
    mocks.sessionsSearch.mockReturnValue(pendingSearch)
    const { qc } = renderSidebar({ history })
    scopeToAlpha()
    fireEvent.change(openOlderSessions(), { target: { value: 'walrus' } })
    await waitFor(() => expect(mocks.sessionsSearch).toHaveBeenCalledTimes(1))

    vi.useFakeTimers()
    act(() => {
      qc.setQueryData<ChatFolder[]>(['chat-folders'], current =>
        current?.map(folder => (folder.id === 'beta' ? { ...folder, parent_id: 'alpha' } : folder)))
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    await act(async () => { resolveSearch({ sessions: [] }); await pendingSearch })

    expect(mocks.sessionsSearch).toHaveBeenCalledTimes(2)
    expect(mocks.sessionsSearch).toHaveBeenLastCalledWith('walrus', undefined, 'alpha')
  })
})

describe('Search in this folder, before anything is typed', () => {
  const history = [
    closed('dashboard_closed-a', 'walrus closed in alpha', 'alpha'),
    closed('dashboard_closed-b', 'walrus closed in beta', 'beta'),
  ]

  it('hides the folders and sessions outside the scope from the list', () => {
    renderSidebar()
    scopeToAlpha()
    expect(screen.queryByTestId('folder-menu-beta')).toBeNull()
    expect(screen.queryByText('walrus elsewhere')).toBeNull()
    expect(screen.getByText('walrus plan')).toBeTruthy()
    expect(screen.getByText('walrus notes')).toBeTruthy()
  })

  it('hides the closed sessions filed outside the scope from Older Sessions', () => {
    renderSidebar({ history })
    scopeToAlpha()
    openOlderSessions()
    expect(screen.getByText('walrus closed in alpha')).toBeTruthy()
    expect(screen.queryByText('walrus closed in beta')).toBeNull()
  })

  it('shows every folder and closed session again once the chip is cleared', () => {
    renderSidebar({ history })
    scopeToAlpha()
    openOlderSessions()
    expect(screen.queryByText('walrus closed in beta')).toBeNull()
    act(() => { fireEvent.click(screen.getByTestId('history-search-scope-chip')) })
    expect(screen.getByTestId('folder-menu-beta')).toBeTruthy()
    expect(screen.getByText('walrus elsewhere')).toBeTruthy()
    expect(screen.getByText('walrus closed in beta')).toBeTruthy()
  })

  it('drops the scope when a folder outside it is revealed, so the folder is drawn', async () => {
    const proto = HTMLElement.prototype as HTMLElement & { scrollIntoView?: (o?: unknown) => void }
    const had = proto.scrollIntoView
    const scroll = vi.fn()
    proto.scrollIntoView = scroll
    onTestFinished(() => { if (had) proto.scrollIntoView = had; else delete proto.scrollIntoView })
    const { store } = renderSidebar()
    scopeToAlpha()
    expect(screen.queryByTestId('folder-menu-beta')).toBeNull()
    act(() => { store.dispatch(requestFolderReveal('beta')) })
    await waitFor(() => expect(screen.getByTestId('folder-menu-beta')).toBeTruthy())
    expect(screen.queryByTestId('search-scope-chip')).toBeNull()
    await waitFor(() => expect(scroll).toHaveBeenCalled())
  })

  it('withdraws Delete all, which deletes every closed session, while a scope is set', () => {
    renderSidebar({ history })
    openOlderSessions()
    expect(screen.getByRole('button', { name: /^delete all$/i })).toBeTruthy()
    scopeToAlpha()
    expect(screen.queryByRole('button', { name: /^delete all$/i })).toBeNull()
    act(() => { fireEvent.click(screen.getByTestId('history-search-scope-chip')) })
    expect(screen.getByRole('button', { name: /^delete all$/i })).toBeTruthy()
  })
})
