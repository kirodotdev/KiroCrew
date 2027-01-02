/**
 * "Close all" on a sleeping-sessions row: the button sits beside each
 * container's expander, opens a dialog listing that container's sleeping
 * sessions without open workers, and closes them all on confirm; Cancel
 * closes none.
 * Which sleeping rows it may close is pinned through `sleepingCloseTargets`.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

// Render framer-motion elements as plain DOM (jsdom can't run projection).
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown> & { children?: unknown }, ref: unknown) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as never)
    })
  // One component per tag: a fresh type on every read would remount the subtree.
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: unknown }) => React.createElement(React.Fragment, null, children as never),
    LayoutGroup: ({ children }: { children?: unknown }) => React.createElement(React.Fragment, null, children as never),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))

const deleteChatSlotMock = vi.hoisted(() => vi.fn())
const viewerIdsMock = vi.hoisted(() => vi.fn((): string[] => []))
// Whether this page is an embedded pane that reads offline; a top-level page is not.
const readsOfflineMock = vi.hoisted(() => vi.fn(() => false))

vi.mock('../hooks/sharedCrew/cachedViewer', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/sharedCrew/cachedViewer')>(),
  cachedViewerIds: viewerIdsMock,
}))

vi.mock('../lib/offlineReading', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/offlineReading')>(),
  readsOffline: readsOfflineMock,
  readsOfflineNow: (d: { connected: boolean; firstSocketPending: boolean }) => readsOfflineMock() && !d.connected && !d.firstSocketPending,
}))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'deleteChatSlot') return deleteChatSlotMock
      return vi.fn().mockResolvedValue([])
    },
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
import { queryClient } from '../api/queryClient'
import { backgroundTasksKey } from '../pages/chat/backgroundTasks/backgroundTasksData'
import { sleepingCloseTargets } from '../pages/chat-sidebar/CloseSleepingDialog'
import { i18nT } from '../i18n/t'
import { sseDisconnected } from '../store/dashboardSlice'
import type { Slot } from '../pages/chat-sidebar/types'

const PIN = new Date('2026-12-01T12:00:00Z')
const hoursAgo = (h: number) => new Date(PIN.getTime() - h * 3600_000).toISOString()

type FixtureSlot = Record<string, unknown>

function renderSidebar(slots: FixtureSlot[], { folders = [] as FixtureSlot[] } = {}) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as never,
    chat: { activeSlot: null, slotStatusDetail: {} } as never,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots as never} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { ...view, store }
}

const slot = (key: string, title: string, ageHours: number, extra: Record<string, unknown> = {}) => ({
  key, title, running: false, messages: 2,
  created: hoursAgo(ageHours + 1), last_turn_ts: hoursAgo(ageHours), ...extra,
})

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(PIN)
  localStorage.clear()
  deleteChatSlotMock.mockResolvedValue(undefined)
  viewerIdsMock.mockReturnValue([])
  readsOfflineMock.mockReturnValue(false)
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('chat sidebar — close all sleeping sessions', () => {
  it('lists the sleeping sessions of the root row and closes exactly those on confirm', async () => {
    const { getByTestId, findByTestId, store } = renderSidebar([
      slot('fresh', 'fresh session', 2),
      slot('old-1', 'old session one', 10 * 24),
      slot('old-2', 'old session two', 12 * 24),
    ])
    const button = getByTestId('stale-close-all-root')
    expect(button).toHaveAccessibleName('Close all outside folders')
    fireEvent.click(button)
    const dialog = await findByTestId('stale-close-all-dialog')
    const rows = within(dialog).getAllByTestId('stale-close-all-row').map(r => r.textContent)
    expect(rows).toEqual(['old session one', 'old session two'])
    expect(within(document.body).getByRole('dialog', { name: 'Close 2 sleeping sessions' })).toBeInTheDocument()
    // The confirm says the count, unlike the folder menu's "Close all sessions".
    expect(getByTestId('stale-close-all-confirm')).toHaveAccessibleName('Close 2 sleeping sessions')
    expect(within(dialog).queryByTestId('stale-close-all-busy')).toBeNull()

    fireEvent.click(getByTestId('stale-close-all-confirm'))
    expect(deleteChatSlotMock.mock.calls.map(c => c[0]).sort()).toEqual(['old-1', 'old-2'])
    // The rows leave the list at once, as a row ✕ does; the fresh one stays.
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['fresh'])
  })

  it('leaves a sleeping session with open workers open and says how many stay', async () => {
    const { getByTestId, findByTestId, store } = renderSidebar([
      slot('worker', 'fresh worker', 2, { crew_root: 'old-1' }),
      slot('old-1', 'old conductor', 10 * 24),
      slot('old-2', 'old quiet one', 12 * 24),
    ])
    fireEvent.click(getByTestId('stale-close-all-root'))
    const dialog = await findByTestId('stale-close-all-dialog')
    expect(within(dialog).getAllByTestId('stale-close-all-row').map(r => r.textContent)).toEqual(['old quiet one'])
    expect(within(dialog).getByTestId('stale-close-all-kept')).toHaveTextContent(i18nT('pages.chatSidebar.stale_close_all_kept', { count: 1 }))
    expect(getByTestId('stale-close-all-confirm')).toHaveAccessibleName('Close 1 sleeping session')

    fireEvent.click(getByTestId('stale-close-all-confirm'))
    expect(deleteChatSlotMock.mock.calls.map(c => c[0])).toEqual(['old-2'])
    expect(store.getState().dashboard.slots.map(s => s.key).sort()).toEqual(['old-1', 'worker'])
  })

  it('draws no Close all when every sleeping session there has open workers', () => {
    const { queryByTestId, getByTestId } = renderSidebar([
      slot('worker', 'fresh worker', 2, { crew_root: 'old-1' }),
      slot('old-1', 'old conductor', 10 * 24),
    ])
    expect(getByTestId('stale-expander-root')).toBeInTheDocument()
    expect(queryByTestId('stale-close-all-root')).toBeNull()
  })

  it('refuses Close all and its confirm in a pane whose link is down, as the row ✕ is refused', async () => {
    readsOfflineMock.mockReturnValue(true)
    const { getByTestId, findByTestId, queryByTestId, getByText, store } = renderSidebar([
      slot('old-1', 'old session one', 10 * 24),
    ])
    fireEvent.click(getByTestId('stale-close-all-root'))
    const dialog = await findByTestId('stale-close-all-dialog')
    act(() => { store.dispatch(sseDisconnected(null)) })
    const confirm = getByTestId('stale-close-all-confirm')
    expect(confirm).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(confirm)
    expect(deleteChatSlotMock).not.toHaveBeenCalled()
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['old-1'])
    expect(dialog).toBeInTheDocument()

    fireEvent.click(getByText('Cancel'))
    expect(getByTestId('stale-close-all-root')).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(getByTestId('stale-close-all-root'))
    expect(queryByTestId('stale-close-all-dialog')).toBeNull()
  })

  it('returns keyboard focus to the expander when Escape closes the dialog', async () => {
    const { getByTestId, findByTestId, queryByTestId } = renderSidebar([
      slot('old-1', 'old session one', 10 * 24),
    ])
    // The Close all button shows only while the row is hovered or holds focus,
    // so focus goes back to the expander, which is always drawn.
    const button = getByTestId('stale-close-all-root')
    button.focus()
    fireEvent.click(button)
    await findByTestId('stale-close-all-dialog')
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
    expect(queryByTestId('stale-close-all-dialog')).toBeNull()
    expect(document.activeElement).toBe(getByTestId('stale-expander-root'))
  })

  it('says who started a listed chat when it is another person, as the row ✕ does', async () => {
    viewerIdsMock.mockReturnValue(['relay:ana'])
    const startedBy = (id: string, name: string) => ({
      attribution: { creator: { id, kind: 'human', display: { name, login: '' } }, availability: 'recorded', created_at: 1 },
    })
    const { getByTestId, findByTestId } = renderSidebar([
      slot('old-1', 'sam chat', 10 * 24, startedBy('relay:sam', 'Sam')),
      slot('old-2', 'own chat', 12 * 24, startedBy('relay:ana', 'Ana')),
    ])
    fireEvent.click(getByTestId('stale-close-all-root'))
    const dialog = await findByTestId('stale-close-all-dialog')
    const rows = within(dialog).getAllByTestId('stale-close-all-row')
    expect(within(rows[0]).getByTestId('stale-close-all-busy')).toHaveTextContent('Sam started this chat. Closing it closes it for everyone in this Crew.')
    expect(within(rows[1]).queryByTestId('stale-close-all-busy')).toBeNull()
  })

  it("names a listed chat's running background tasks, as its row ✕ does", async () => {
    queryClient.setQueryData(backgroundTasksKey('old-1'), {
      slot: 'old-1', enabled: true,
      tasks: [{ id: 't0', backend: 'kas', status: 'running' }, { id: 't1', backend: 'kas', status: 'completed' }],
    })
    try {
      const { getByTestId, findByTestId } = renderSidebar([
        slot('old-1', 'chat with a task', 10 * 24),
        slot('old-2', 'chat without one', 12 * 24),
      ])
      fireEvent.click(getByTestId('stale-close-all-root'))
      const dialog = await findByTestId('stale-close-all-dialog')
      const rows = within(dialog).getAllByTestId('stale-close-all-row')
      expect(within(rows[0]).getByTestId('stale-close-all-busy')).toHaveTextContent('It has 1 background task running. Closing stops it.')
      expect(within(rows[1]).queryByTestId('stale-close-all-busy')).toBeNull()
    } finally {
      queryClient.removeQueries({ queryKey: backgroundTasksKey('old-1') })
    }
  })

  it('Cancel closes nothing', async () => {
    const { getByTestId, findByTestId, queryByTestId, getByText } = renderSidebar([
      slot('old-1', 'old session one', 10 * 24),
    ])
    fireEvent.click(getByTestId('stale-close-all-root'))
    await findByTestId('stale-close-all-dialog')
    fireEvent.click(getByText('Cancel'))
    expect(queryByTestId('stale-close-all-dialog')).toBeNull()
    expect(deleteChatSlotMock).not.toHaveBeenCalled()
  })

  it("gives each folder its own button, which lists only that folder's sleeping sessions", async () => {
    const folders = [{ id: 'f1', name: 'Work', order: 0, collapsed: false }]
    const { getByTestId, findByTestId } = renderSidebar([
      slot('a', 'old a', 10 * 24, { folder_id: 'f1' }),
      slot('b', 'old b', 12 * 24, { folder_id: 'f1' }),
      slot('c', 'root old', 9 * 24),
    ], { folders })
    const button = getByTestId('stale-close-all-f1')
    expect(button).toHaveAccessibleName('Close all Work folder')
    fireEvent.click(button)
    const dialog = await findByTestId('stale-close-all-dialog')
    expect(within(dialog).getAllByTestId('stale-close-all-row').map(r => r.textContent)).toEqual(['old a', 'old b'])
    fireEvent.click(getByTestId('stale-close-all-confirm'))
    expect(deleteChatSlotMock.mock.calls.map(c => c[0]).sort()).toEqual(['a', 'b'])
  })
})

describe('sleepingCloseTargets', () => {
  const base = (key: string, extra: Partial<Slot> = {}) => ({ key, running: false, ...extra }) as Slot

  it("keeps only rows whose own ✕ this machine shows", () => {
    const rows = [
      base('local'),
      base('peer', { peer_id: 'laptop' } as Partial<Slot>),
      base('adopted', { executor: 'remote', instance_id: 'crew-1' } as Partial<Slot>),
      base('member', { mode: 'member', agent: 'helper' } as Partial<Slot>),
    ]
    expect(sleepingCloseTargets(rows).map(s => s.key)).toEqual(['local'])
  })
})
