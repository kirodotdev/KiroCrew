/** While the gateway still restores chats after a start, no list of the sidebar may
 *  read as empty: it shows placeholder rows and one line with the restored count. */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { i18nT } from '../i18n/t'
import { fetchSlots, sseConnected, sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
import type { ChatSlot, ChatTag, TagColumn } from '../types'
import type { RootState } from '../store'

// Render motion elements as plain DOM, surfacing layoutId as data-layout-id so
// the test can assert id uniqueness. Strips framer-only props to avoid React
// unknown-attribute warnings.
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef<HTMLElement, Record<string, unknown> & { children?: React.ReactNode }>(
      (props, ref) => {
        const clean: Record<string, unknown> = {}
        for (const k of Object.keys(props)) {
          if (k === 'children') continue
          if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
          if (FRAMER_PROPS.has(k)) continue
          clean[k] = props[k]
        }
        return React.createElement(tag, { ...clean, ref }, props.children)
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
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
const view = vi.hoisted(() => ({ board: false }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: view.board, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({}, { get: () => vi.fn().mockResolvedValue([]) }),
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
import { useAppSelector } from '../store'

const TAG = '11111111-1111-1111-1111-111111111111'
const TAGS: ChatTag[] = [{ id: TAG, name: 'Blocked', color: '#e11', order: 0, status: true }]
const COLUMNS: TagColumn[] = [{ id: 'col-a', name: 'Blocked', tag_ids: [TAG], mode: 'any', order: 0 }]
const FIRST = { key: 'chat-1-a', title: 'First chat back', messages: 1, running: false, tags: [TAG], created: '', last_ts: '' } as unknown as ChatSlot

function Sidebar() {
  const slots = useAppSelector(s => s.dashboard.slots)
  return <ChatSidebar slots={slots} activeSlot={null} unreadSlots={[]} history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]} />
}

function renderRestoring() {
  const base = createTestStore().getState().dashboard
  const store = createTestStore({
    dashboard: { ...base, connected: true, slotsListPartial: true, slotsHoldChannels: true, slotsRestoring: [0, 0] } as RootState['dashboard'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['chat-folders'], [])
  qc.setQueryData(['chat-tags'], TAGS)
  qc.setQueryData(['tag-columns'], view.board ? COLUMNS : [])
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider><MemoryRouter><Sidebar /></MemoryRouter></ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

const emptyText = () => screen.queryByText(i18nT('pages.chatSidebar.no_sessions'))

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
})

describe('the sidebar while chats are being restored', () => {
  it.each([
    ['folder list', 'tree', false],
    ['flat list', 'flat', false],
    ['board', 'tree', true],
  ])('%s: loading, then the first chat with the count, then the plain list', (_name, lane, board) => {
    view.board = board
    localStorage.setItem('mc-sidebar-lane', lane)
    const store = renderRestoring()

    expect(screen.getByTestId('slot-list-loading').textContent).toContain(i18nT('pages.chatPage.loading'))
    expect(screen.queryByTestId('slot-list-loading-count')).toBeNull()
    expect(screen.getAllByTestId('slot-list-skeleton')).toHaveLength(1)
    expect(emptyText()).toBeNull()

    act(() => {
      store.dispatch(sseSlotsRestoring([1, 150]))
      store.dispatch(sseSlots([FIRST]))
    })
    expect(screen.getByText('First chat back')).toBeTruthy()
    expect(screen.queryByTestId('slot-list-skeleton')).toBeNull()
    expect(screen.getByTestId('slot-list-loading-count').textContent).toBe('1 of 150')
    // A half-filled list has no final number and no end yet.
    if (board) expect(screen.getByTestId('column-count-col-a').textContent).toBe('')
    expect(screen.queryByTestId(/^older-sessions-hint-/)).toBeNull()

    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlotsRestoring(null))
      store.dispatch(sseSlots([FIRST]))
    })
    expect(screen.queryByTestId('slot-list-loading')).toBeNull()
    expect(screen.getByText('First chat back')).toBeTruthy()
    if (board) expect(screen.getByTestId('column-count-col-a').textContent).toBe('1')
    else expect(screen.getByTestId(/^older-sessions-hint-/)).toBeTruthy()
  })

  it('shows no loading line once the restore is through, though the list stays partial', () => {
    const store = renderRestoring()
    act(() => {
      // The first channel pass could not list every channel chat.
      store.dispatch(sseSlotsRestoring(null))
      store.dispatch(sseSlots([FIRST]))
    })
    expect(store.getState().dashboard.slotsListPartial).toBe(true)
    expect(screen.queryByTestId('slot-list-loading')).toBeNull()
  })

  it('an empty list read over HTTP reads as loading until the socket sends its own', () => {
    view.board = true
    const store = renderRestoring()
    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlotsRestoring(null))
      store.dispatch(sseConnected())
      store.dispatch(fetchSlots.fulfilled([], 'r1'))
    })
    expect(screen.getByTestId('slot-list-loading')).toBeTruthy()
    expect(emptyText()).toBeNull()
    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlots([]))
    })
    expect(screen.queryByTestId('slot-list-loading')).toBeNull()
    expect(emptyText()).toBeTruthy()
  })

  it('a normal page load shows its rows at once, with no loading line over them', () => {
    view.board = false
    const store = renderRestoring()
    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlotsRestoring(null))
      store.dispatch(sseConnected())
    })
    act(() => { store.dispatch(fetchSlots.fulfilled([FIRST], 'r1')) })
    expect(screen.getByText('First chat back')).toBeTruthy()
    expect(screen.queryByTestId('slot-list-loading')).toBeNull()
    expect(screen.queryByTestId('slot-list-skeleton')).toBeNull()
    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlots([FIRST]))
    })
    expect(screen.getByText('First chat back')).toBeTruthy()
    expect(screen.queryByTestId('slot-list-loading')).toBeNull()
  })

  it('a board column with no chats says so once the list is complete', () => {
    view.board = true
    const store = renderRestoring()
    expect(emptyText()).toBeNull()
    act(() => {
      store.dispatch(sseSlotsPartial(false))
      store.dispatch(sseSlots([{ ...FIRST, tags: [] }]))
    })
    expect(emptyText()).toBeTruthy()
  })
})
