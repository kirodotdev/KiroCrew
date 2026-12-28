/**
 * A folder menu's "Recently closed" submenu lists the sessions filed in that
 * folder that no tab holds, read from the server when the submenu opens, and a
 * row reopens its session through History's resume.
 *
 * Load-bearing assertions:
 *   (1) opening the submenu asks `api.sessions` for 5 rows with exclude_open,
 *       user_only and the folder's id, and lists what it returns in that order;
 *   (2) a row dispatches `resumeFromHistory` for its own key;
 *   (3) a folder whose cached `history_count` is 0 still offers a live item: no
 *       close refreshes that count, so the read on open decides;
 *   (4) an empty result shows "No recently closed sessions" as a disabled row
 *       inside the submenu;
 *   (5) a Bot-managed folder's menu carries no such item.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatFolder } from '../types'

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

const cfg = vi.hoisted(() => ({ value: { tagColumnsEnabled: false, confirmCloseSession: false } as Record<string, unknown> }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ sessions: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

// The resume thunk is replaced by a plain action so the test reads which key a
// row dispatched, without running the History resume route.
const resume = vi.hoisted(() => ({ calls: [] as { key: string; title: string }[] }))
vi.mock('../store/chatSlice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../store/chatSlice')>()
  return {
    ...actual,
    resumeFromHistory: (arg: { key: string; title: string }) => {
      resume.calls.push(arg)
      return { type: 'test/resumeFromHistory', payload: arg }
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

const FOLDER_ID = 'f-alpha'
const alpha: ChatFolder = { id: FOLDER_ID, name: 'Alpha', order: 0, collapsed: true, history_count: 3 }

function renderSidebar(folders: ChatFolder[], slots: RootState['dashboard']['slots'] = []) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, refetchOnMount: false, refetchOnWindowFocus: false, refetchOnReconnect: false },
      mutations: { retry: false },
    },
  })
  qc.setQueryData(['chat-folders'], folders)
  render(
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
  )
  return store
}

function openFolderMenu(folderId = FOLDER_ID) {
  act(() => { fireEvent.keyDown(screen.getByTestId(`folder-menu-${folderId}`), { key: 'Enter' }) })
}

function openRecentlyClosed() {
  openFolderMenu()
  const trigger = screen.getByTestId(`folder-recently-closed-${FOLDER_ID}`)
  act(() => { fireEvent.keyDown(trigger, { key: 'ArrowRight' }) })
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
  resume.calls = []
  mocks.sessions.mockResolvedValue({
    sessions: [
      { key: 'dashboard_a7', title: 'Alpha 7', messages: 2, modified: 1_700_000_000, closed_at: 1_700_000_700 },
      { key: 'dashboard_a6', title: 'Alpha 6', messages: 2, modified: 1_700_000_900, closed_at: 1_700_000_600 },
    ],
    total: 2,
    has_more: false,
  })
})
afterEach(() => { vi.clearAllMocks() })

describe('a folder menu lists its recently closed sessions', () => {
  it('asks for the folder\'s five newest closes when the submenu opens and lists them in order', async () => {
    renderSidebar([alpha])
    openFolderMenu()
    // Rendering the menu reads nothing; opening the submenu does.
    expect(mocks.sessions).not.toHaveBeenCalled()
    act(() => { fireEvent.keyDown(screen.getByTestId(`folder-recently-closed-${FOLDER_ID}`), { key: 'ArrowRight' }) })
    const list = await screen.findByTestId(`folder-recently-closed-${FOLDER_ID}-list`)
    await within(list).findByText('Alpha 7')
    expect(mocks.sessions).toHaveBeenCalledWith(5, 0, false, true, true, FOLDER_ID)
    const titles = within(list).getAllByTestId(`folder-recently-closed-${FOLDER_ID}-row`).map(r => r.getAttribute('title'))
    expect(titles).toEqual(['Alpha 7', 'Alpha 6'])
  })

  it('a row reopens its own session through the History resume', async () => {
    renderSidebar([alpha])
    openRecentlyClosed()
    const list = await screen.findByTestId(`folder-recently-closed-${FOLDER_ID}-list`)
    const row = await within(list).findByText('Alpha 6')
    act(() => { fireEvent.click(row) })
    expect(resume.calls).toEqual([{ key: 'dashboard_a6', title: 'Alpha 6' }])
  })

  it('a folder whose cached count is 0 still reads its list when the submenu opens', async () => {
    renderSidebar([{ ...alpha, history_count: 0 }])
    openFolderMenu()
    const item = screen.getByTestId(`folder-recently-closed-${FOLDER_ID}`)
    expect(item.getAttribute('aria-disabled')).not.toBe('true')
    act(() => { fireEvent.keyDown(item, { key: 'ArrowRight' }) })
    const list = await screen.findByTestId(`folder-recently-closed-${FOLDER_ID}-list`)
    await within(list).findByText('Alpha 7')
    expect(mocks.sessions).toHaveBeenCalledWith(5, 0, false, true, true, FOLDER_ID)
  })

  it('an empty result shows a disabled row inside the submenu', async () => {
    mocks.sessions.mockResolvedValue({ sessions: [], total: 0, has_more: false })
    renderSidebar([alpha])
    openRecentlyClosed()
    const none = await screen.findByTestId(`folder-recently-closed-${FOLDER_ID}-none`)
    expect(none.getAttribute('aria-disabled')).toBe('true')
    expect(none.textContent).toBe('No recently closed sessions')
    expect(screen.getByTestId(`folder-recently-closed-${FOLDER_ID}`).getAttribute('aria-disabled')).not.toBe('true')
  })

  it('a Bot-managed folder offers no Recently closed item', async () => {
    const home: ChatFolder = { id: 'f-home', name: 'Radar', order: 0, mate_home: true, owner_app: 'member:radar' }
    const child: ChatFolder = { id: 'f-home-child', name: 'Radar inbox', order: 0, parent_id: 'f-home' }
    const listedInHome = [{ key: 'own-1', folder_id: 'f-home', title: 'Old chat', agent: '' }] as unknown as RootState['dashboard']['slots']
    renderSidebar([home, child, alpha], listedInHome)
    openFolderMenu('f-home-child')
    const menu = await screen.findByRole('menu')
    expect(within(menu).getByRole('menuitem').textContent).toMatch(/delete/i)
    expect(screen.queryByTestId('folder-recently-closed-f-home-child')).toBeNull()
    act(() => { fireEvent.keyDown(menu, { key: 'Escape' }) })
    // Control: an ordinary folder in the same sidebar does carry it.
    openFolderMenu()
    expect(screen.getByTestId(`folder-recently-closed-${FOLDER_ID}`)).toBeTruthy()
  })
})
