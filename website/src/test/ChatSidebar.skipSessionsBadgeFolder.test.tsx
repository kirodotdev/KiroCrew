import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, waitFor, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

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
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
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

const mocks = vi.hoisted(() => ({
  chatFolders: vi.fn(),
  updateChatFolder: vi.fn(),
}))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => {
      if (prop in target) return target[prop]
      if (prop === 'chatTags') return vi.fn().mockResolvedValue([
        { id: 't1', name: 'Alpha', color: '#ff0000', order: 0 },
      ])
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
import type { RootState } from '../store'
import type { ChatFolder, ChatSlot } from '../types'

const FOLDERS: ChatFolder[] = [
  { id: 'quietF', name: 'cron', collapsed: false, order: 0, skip_sessions_badge: true },
  { id: 'subF', name: 'watchers', collapsed: false, order: 0, parent_id: 'quietF' },
  { id: 'plainF', name: 'research', collapsed: false, order: 1 },
]
const SLOTS = [
  { key: 'chat-1-100', title: 'cron session', running: false, messages: 2, folder_id: 'quietF' },
  { key: 'chat-2-200', title: 'watcher session', running: false, messages: 2, folder_id: 'subF' },
  { key: 'chat-3-300', title: 'research session', running: false, messages: 2, folder_id: 'plainF' },
] as unknown as ChatSlot[]

function renderSidebar(slots: ChatSlot[] = SLOTS, folders: ChatFolder[] = FOLDERS, unread: string[] = []) {
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: unread, updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      ...defaults.chat,
      activeSlot: null, slotStatusDetail: {}, revealRequest: null, revealNonce: 0,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={unread}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

function openFolderMenu(folderId: string) {
  fireEvent.keyDown(screen.getByTestId(`folder-menu-${folderId}`), { key: 'Enter' })
  expect(screen.getByTestId(`folder-settings-${folderId}`)).toBeTruthy()
}

beforeEach(() => {
  localStorage.clear()
  mocks.chatFolders.mockReset().mockResolvedValue([])
  mocks.updateChatFolder.mockReset().mockResolvedValue({})
})
afterEach(() => vi.clearAllMocks())

describe('the Sessions badge item in the folder menu', () => {
  it('offers the opt-out on a plain folder and PATCHes skip_sessions_badge: true', async () => {
    renderSidebar(SLOTS, FOLDERS)
    openFolderMenu('plainF')
    const item = screen.getByTestId('folder-skip-badge-plainF')
    expect(item.textContent).toContain("Don't count in Sessions badge")
    expect(item.getAttribute('title')).toContain('Sessions badge')
    fireEvent.click(item)
    await waitFor(() => expect(mocks.updateChatFolder).toHaveBeenCalledWith('plainF', { skip_sessions_badge: true }))
  })

  it('offers to count again on a flagged folder and PATCHes skip_sessions_badge: false', async () => {
    renderSidebar(SLOTS, FOLDERS)
    openFolderMenu('quietF')
    const item = screen.getByTestId('folder-skip-badge-quietF')
    expect(item.textContent).toContain('Count in Sessions badge again')
    fireEvent.click(item)
    await waitFor(() => expect(mocks.updateChatFolder).toHaveBeenCalledWith('quietF', { skip_sessions_badge: false }))
  })

  it('disables the item under a flagged ancestor and names it', () => {
    renderSidebar(SLOTS, FOLDERS)
    openFolderMenu('subF')
    const item = screen.getByTestId('folder-skip-badge-subF')
    expect(item.getAttribute('data-disabled')).not.toBeNull()
    expect(screen.getByTestId('folder-skip-badge-reason-subF').textContent).toBe('Left out of Sessions badge by cron')
    fireEvent.click(item)
    expect(mocks.updateChatFolder).not.toHaveBeenCalled()
  })
})

describe('a flagged folder keeps its unread markers', () => {
  it('shows the collapsed folder dot and the session dot for a stamped unread session', () => {
    const stamped = SLOTS.map(s => s.folder_id === 'plainF' ? s : { ...s, sessions_badge_skipped: true })
    const collapsed = FOLDERS.map(f => f.id === 'quietF' ? { ...f, collapsed: true } : f)
    const quiet = renderSidebar(stamped, collapsed, [])
    expect(screen.queryAllByLabelText('Agent finished — your turn')).toHaveLength(0)
    quiet.unmount()
    const folderDot = renderSidebar(stamped, collapsed, ['chat-2-200'])
    expect(screen.getAllByLabelText('Agent finished — your turn').length).toBeGreaterThan(0)
    folderDot.unmount()
    renderSidebar(stamped, FOLDERS, ['chat-2-200'])
    expect(screen.getAllByLabelText('Agent finished — your turn').length).toBeGreaterThan(0)
  })
})
