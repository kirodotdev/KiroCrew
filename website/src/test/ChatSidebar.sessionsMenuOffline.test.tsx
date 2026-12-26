/**
 * In an embedded pane that goes offline, a Sessions menu left open closes, so
 * none of its gateway rows (board lanes, PR status) can queue a write that
 * would run on reconnect.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { render, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { act } from '@testing-library/react'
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
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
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

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: mocks.board, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({
  board: false,
  chatFolders: vi.fn(),
  collapseAllChatFolders: vi.fn(),
  updateChatFolder: vi.fn(),
}))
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
import type { ChatFolder, ChatSlot } from '../types'

const BOARD_COLUMNS = [{ id: 'col-idle', name: '', tag_ids: [], mode: 'any', order: 0, source: 'state', state_key: 'idle' }]

function renderSidebar(slots: ChatSlot[], folders: ChatFolder[]) {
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
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  if (mocks.board) qc.setQueryData(['tag-columns'], BOARD_COLUMNS)
  return { store, ...render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  ) }
}

afterEach(() => { vi.clearAllMocks(); localStorage.clear(); mocks.board = false })

describe('chat sidebar Sessions menu offline', () => {
  it('closes a Sessions menu left open when the pane goes offline', async () => {
    const folders = [{ id: 'work', name: 'work', collapsed: false, order: 0 }]
    mocks.chatFolders.mockResolvedValue(folders)
    const slots = [{ key: 'chat-1-100', title: 'in work', running: false, messages: 2, folder_id: 'work' }] as ChatSlot[]
    const { container, findByTestId, queryByTestId, store } = renderSidebar(slots, folders)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(container.querySelector('[data-ui-location="sessions.list-menu"]')!, { key: 'Enter' })
    expect(await findByTestId('collapse-all-folders')).toBeTruthy()
    act(() => { store.dispatch(sseDisconnected()) })
    await waitFor(() => expect(queryByTestId('collapse-all-folders')).toBeNull())
  })

  it('closes a Sort and filter menu left open when the pane goes offline', async () => {
    const folders = [{ id: 'work', name: 'work', collapsed: false, order: 0 }]
    mocks.chatFolders.mockResolvedValue(folders)
    const slots = [{ key: 'chat-1-100', title: 'in work', running: false, messages: 2, folder_id: 'work' }] as ChatSlot[]
    const { findByTestId, queryByTestId, getByLabelText, store } = renderSidebar(slots, folders)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(getByLabelText('Sort and filter sessions'), { key: 'Enter' })
    expect(await findByTestId('folder-order-name')).toBeTruthy()
    act(() => { store.dispatch(sseDisconnected()) })
    await waitFor(() => expect(queryByTestId('folder-order-name')).toBeNull())
  })

  it("refuses the board notice's Show while the pane is offline", async () => {
    // The notice opens Sort and filter on its folder list, and the menu's sort
    // rows write a setting: an open now would let a pick queue for reconnect.
    mocks.board = true
    const folders = [{ id: 'gone', name: 'gone', collapsed: false, order: 0 }, { id: 'work', name: 'work', collapsed: false, order: 1 }]
    mocks.chatFolders.mockResolvedValue(folders)
    localStorage.setItem('mc-flat-hidden-folders', JSON.stringify(['gone']))
    const slots = [{ key: 'chat-1-100', title: 'in gone', running: false, messages: 2, folder_id: 'gone' }] as ChatSlot[]
    const { findByTestId, queryByTestId, store } = renderSidebar(slots, folders)
    act(() => { store.dispatch(sseDisconnected()) })
    fireEvent.click(await findByTestId('board-hidden-folders'))
    expect(queryByTestId('folder-filter-show-all')).toBeNull()
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(await findByTestId('board-hidden-folders'))
    expect(await findByTestId('folder-filter-show-all')).toBeTruthy()
  })
})
