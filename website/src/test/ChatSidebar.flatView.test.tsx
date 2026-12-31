/**
 * Sidebar flat view ("explode chats out of folders") — a view-only toggle
 * that renders every visible session (foldered + unfoldered) in one lane
 * sorted by last activity, for temporal work across many folders.
 *
 * Locks the contract:
 *  (1) The toggle button flips between folder tree and the flat lane.
 *  (2) The flat lane contains foldered AND unfoldered sessions, ordered by
 *      the user's active sort (default: recency desc), respecting pin
 *      priority, filters, and search — same as the tree view.
 *  (3) Foldered rows name their folder in the meta line (flat view only), unless
 *      a tag on the row already spells the folder's name.
 *  (4) The choice persists to localStorage and is restored on mount.
 *  (5) Toggling back restores the folder tree (view-only — no data change).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, within, act, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { OPEN_DELAY_MS } from '../components/InstantTip'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { safeSetItem } from '../utils/safeStorage'
import type { ChatFolder, ChatSlot, ChatTag } from '../types'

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
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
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
// Legacy single-lane list (no tag columns) keeps the rows flat + easy to query.
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false, ...mocks.chatConfig }),
  saveChatConfig: vi.fn(),
}))

const FOLDERS: ChatFolder[] = [
  { id: 'f1', name: 'Alpha', order: 0 },
  { id: 'f2', name: 'Beta', order: 1 },
]

// Mutable so individual tests can render with zero folders.
const mocks = vi.hoisted(() => ({ folders: [] as unknown[], config: undefined as unknown, chatConfig: {} as Record<string, unknown> }))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, p: string) => {
      if (p === 'chatFolders') return vi.fn().mockImplementation(() => Promise.resolve(mocks.folders))
      if (p === 'kirocrewConfig') return vi.fn().mockImplementation(() => Promise.resolve(mocks.config ?? []))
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

// Sessions spread across folders + one unfoldered, with distinct recency.
// modified is epoch seconds; higher = more recent.
const SLOTS: ChatSlot[] = [
  { key: 'k-old-alpha', title: 'Old in Alpha', messages: 1, running: false, folder_id: 'f1', modified: 1000 },
  { key: 'k-new-beta', title: 'Newest in Beta', messages: 1, running: false, folder_id: 'f2', modified: 3000 },
  { key: 'k-mid-root', title: 'Middle unfoldered', messages: 1, running: false, modified: 2000, pinned: true },
] as unknown as ChatSlot[]

function renderSidebar(slots: ChatSlot[] = SLOTS, folders: ChatFolder[] = FOLDERS, open: { activeSlot: string | null; unread: string[] } = { activeSlot: null, unread: [] }, tags: ChatTag[] = []) {
  mocks.folders = folders
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  qc.setQueryData(['chat-tags'], tags)
  // The session sort is read from the gateway config (dashboard.session_sort).
  if (mocks.config !== undefined) qc.setQueryData(['kirocrewConfig'], mocks.config)
  const tree = (o: typeof open) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={o.activeSlot} unreadSlots={o.unread}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const view = render(tree(open))
  /** Open another chat or change the unread keys, as the chat page does. */
  const reopen = (o: typeof open) => view.rerender(tree(o))
  return { ...view, reopen }
}

// Fixtures here carry fixed old timestamps; keep the stale-session collapse
// off so every row stays queryable (its own behavior is pinned in
// ChatSidebar.staleCollapse.test.tsx).
beforeEach(() => {
  localStorage.clear()
  mocks.config = undefined
  mocks.chatConfig = {}
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
})
afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
})

/** Pin the clock for date-bucket tests (issue #2919). Fakes ONLY `Date` so
 *  real timers keep driving RTL and promises, and pins the instant to LOCAL
 *  midday — the farthest point from both midnight edges in any timezone — so
 *  a `daysAgo(n)` fixture lands in its intended calendar bucket regardless of
 *  timezone or time of day (a raw `now - offset` slides across local midnight
 *  when the suite runs just after 00:00, which put the 60s-ago row under a
 *  "Yesterday" header). Mid-January avoids DST transitions in the lookback. */
function pinClock() {
  vi.useFakeTimers({ toFake: ['Date'] })
  const pin = new Date(2026, 0, 15, 12, 0, 0) // local midday, not 12:00Z
  vi.setSystemTime(pin)
  return (daysAgo: number) => new Date(pin.getTime() - daysAgo * 86400_000).toISOString()
}

describe('chat sidebar — flat view (explode chats out of folders)', () => {
  it('is off by default: folder tree renders, no flat lane', () => {
    const { queryByTestId, getByText } = renderSidebar()
    expect(queryByTestId('flat-view-lane')).toBeNull()
    // Folder headers from the tree
    expect(getByText('Alpha')).toBeTruthy()
    expect(getByText('Beta')).toBeTruthy()
  })

  it('leaves the pointer on the named button, not on its animated icon, in every lane', () => {
    const { getByTestId } = renderSidebar()
    const toggle = getByTestId('flat-view-toggle')
    for (let press = 0; press < 2; press++) {
      expect(toggle.getAttribute('aria-label')).toBeTruthy()
      expect(getByTestId('flat-view-toggle-icon').className).toContain('pointer-events-none')
      fireEvent.click(toggle)
    }
  })

  it('shows what the next press does as a hint on hover and on keyboard focus, with no native tooltip', () => {
    // `Date` too: the hint reads the clock for its touch-replay window.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    const { getByTestId } = renderSidebar()
    const toggle = getByTestId('flat-view-toggle')
    const name = toggle.getAttribute('aria-label') ?? ''
    expect(name).not.toBe('')
    expect(toggle).not.toHaveAttribute('title')

    fireEvent.pointerEnter(toggle, { pointerType: 'mouse' })
    fireEvent.mouseEnter(toggle)
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent(name)
    fireEvent.mouseLeave(toggle)
    expect(screen.queryByRole('tooltip')).toBeNull()

    // A real focus, so the button matches `:focus-visible` as a tab stop does.
    act(() => { toggle.focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent(name)
    act(() => { toggle.blur() })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('paints no hint on a touch tap, and the tap still switches the lane', () => {
    // `Date` too: the hint reads the clock for its touch-replay window.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    const { getByTestId } = renderSidebar()
    const toggle = getByTestId('flat-view-toggle')
    fireEvent.pointerEnter(toggle, { pointerType: 'touch' })
    fireEvent.pointerDown(toggle, { pointerType: 'touch' })
    fireEvent.pointerUp(toggle, { pointerType: 'touch' })
    // What a touch browser replays for the tap.
    fireEvent.mouseEnter(toggle)
    fireEvent.focus(toggle)
    fireEvent.click(toggle)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(getByTestId('flat-view-lane')).toBeTruthy()
  })

  it('toggling on shows one lane with ALL sessions (foldered + unfoldered) in the tree\'s sort order', () => {
    const { getByTestId } = renderSidebar()
    fireEvent.click(getByTestId('flat-view-toggle'))
    const lane = getByTestId('flat-view-lane')
    const rows = Array.from(lane.querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))
    // The flat view removes ONLY the folder hierarchy — ordering is exactly
    // what the tree uses: pinned first, then the active sort (default
    // date-desc). The pinned unfoldered session leads despite being older.
    expect(rows).toEqual(['k-mid-root', 'k-new-beta', 'k-old-alpha'])
  })

  it('names each filed row\'s folder in its meta line, and nothing on an unfiled row', () => {
    // The flat view drops the folder headers, so a filed row says where it lives
    // beside its agent: `agent · <glyph> Folder`.
    const { getByTestId } = renderSidebar()
    fireEvent.click(getByTestId('flat-view-toggle'))
    const lane = getByTestId('flat-view-lane')
    const rowOf = (key: string) => lane.querySelector(`[data-slot-key="${key}"]`) as HTMLElement
    const beta = within(rowOf('k-new-beta')).getByTestId('slot-folder-k-new-beta')
    expect(beta.textContent).toContain('Beta')
    expect(beta.getAttribute('title')).toBe('In folder Beta')
    expect(within(rowOf('k-old-alpha')).getByTestId('slot-folder-k-old-alpha').textContent).toContain('Alpha')
    expect(within(rowOf('k-mid-root')).queryByTestId('slot-folder-k-mid-root')).toBeNull()
  })

  it('shows the folder\'s own name and puts the full nested path in the hover title', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const folders: ChatFolder[] = [
      { id: 'w', name: 'Work', order: 0 },
      { id: 'o', name: 'Kiro Crew Ops', order: 0, parent_id: 'w' },
    ]
    const slots = [{ key: 'k-nested', title: 'Nested one', messages: 1, running: false, folder_id: 'o', modified: 1000 }] as unknown as ChatSlot[]
    const { getByTestId } = renderSidebar(slots, folders)
    const label = getByTestId('slot-folder-k-nested')
    expect(label.textContent).toContain('Kiro Crew Ops')
    expect(label.textContent).not.toContain('Work')
    expect(label.getAttribute('title')).toBe('In folder Work › Kiro Crew Ops')
  })

  it('leaves the folder out when one of the row\'s tags already spells its name', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const tags = [{ id: 't1', name: 'alpha', color: '#00f', order: 0 }] as unknown as ChatTag[]
    const slots = [
      { key: 'k-dup', title: 'Tagged like its folder', messages: 1, running: false, folder_id: 'f1', modified: 2000, tags: ['t1'] },
      { key: 'k-other', title: 'Other folder', messages: 1, running: false, folder_id: 'f2', modified: 1000, tags: ['t1'] },
    ] as unknown as ChatSlot[]
    const { getByTestId, getAllByTestId, queryByTestId } = renderSidebar(slots, FOLDERS, undefined, tags)
    expect(getAllByTestId('slot-tag-t1')).toHaveLength(2)
    expect(queryByTestId('slot-folder-k-dup')).toBeNull()
    expect(getByTestId('slot-folder-k-other').textContent).toContain('Beta')
  })

  it('keeps a nested folder\'s label when a tag has its name, so same-named folders stay apart', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const folders: ChatFolder[] = [
      { id: 'w', name: 'Work', order: 0 }, { id: 'p', name: 'Personal', order: 1 },
      { id: 'wd', name: 'Drafts', order: 0, parent_id: 'w' }, { id: 'pd', name: 'Drafts', order: 0, parent_id: 'p' },
    ]
    const tags = [{ id: 't1', name: 'Drafts', color: '#00f', order: 0 }] as unknown as ChatTag[]
    const slots = [
      { key: 'k-wd', title: 'Work draft', messages: 1, running: false, folder_id: 'wd', modified: 2000, tags: ['t1'] },
      { key: 'k-pd', title: 'Personal draft', messages: 1, running: false, folder_id: 'pd', modified: 1000, tags: ['t1'] },
    ] as unknown as ChatSlot[]
    const { getByTestId } = renderSidebar(slots, folders, undefined, tags)
    expect(getByTestId('slot-folder-k-wd').getAttribute('title')).toBe('In folder Work › Drafts')
    expect(getByTestId('slot-folder-k-pd').getAttribute('title')).toBe('In folder Personal › Drafts')
  })

  it('names no folder while "Show Folder Name on Session Cards" is off, and keeps the agent', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.chatConfig = { showFolderNameOnCards: false }
    const { container, getAllByTestId } = renderSidebar()
    expect(container.querySelector('[data-testid^="slot-folder-"]')).toBeNull()
    expect(getAllByTestId('session-row-agent').length).toBeGreaterThan(0)
  })

  it('names the folder with the agent name hidden, as a separate switch', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.chatConfig = { showAgentNameOnCards: false }
    const { getByTestId, queryAllByTestId } = renderSidebar()
    expect(queryAllByTestId('session-row-agent')).toHaveLength(0)
    expect(getByTestId('slot-folder-k-new-beta').textContent).toContain('Beta')
  })

  it('applies the folder switch to rows already on screen, without a reload', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const { queryByTestId } = renderSidebar()
    expect(queryByTestId('slot-folder-k-new-beta')).not.toBeNull()
    act(() => { mocks.chatConfig = { showFolderNameOnCards: false }; window.dispatchEvent(new Event('mc-config-changed')) })
    expect(queryByTestId('slot-folder-k-new-beta')).toBeNull()
    act(() => { mocks.chatConfig = {}; window.dispatchEvent(new Event('mc-config-changed')) })
    expect(queryByTestId('slot-folder-k-new-beta')).not.toBeNull()
  })

  it('still names the folder when a row carries a tag whose stored name is not text', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const tags = [{ id: 't1', name: 7, color: '#00f', order: 0 }] as unknown as ChatTag[]
    const slots = [
      { key: 'k-odd', title: 'Odd tag', messages: 1, running: false, folder_id: 'f2', modified: 1000, tags: ['t1'] },
    ] as unknown as ChatSlot[]
    const { getByTestId } = renderSidebar(slots, FOLDERS, undefined, tags)
    expect(getByTestId('slot-folder-k-odd').textContent).toContain('Beta')
  })

  it('names no folder on any row in the folder tree, where the header already says it', () => {
    const { container } = renderSidebar()
    expect(container.querySelector('[data-testid^="slot-folder-"]')).toBeNull()
  })

  it('respects active session filters inside the flat lane', () => {
    // Pre-arm the "In progress" filter (read from localStorage at mount).
    safeSetItem('mc-session-running-only', '1')
    safeSetItem('mc-sidebar-flat-view', '1')
    const slots = [
      { key: 'k-running', title: 'Running one', messages: 1, running: true, folder_id: 'f1', modified: 1000 },
      { key: 'k-idle', title: 'Idle one', messages: 1, running: false, folder_id: 'f2', modified: 3000 },
    ]
    const { getByTestId } = renderSidebar(slots)
    const lane = getByTestId('flat-view-lane')
    const rows = Array.from(lane.querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))
    expect(rows).toEqual(['k-running'])
  })

  it('hides the toggle when there are no folders (list is already flat)', () => {
    const slots = [{ key: 'k-a', title: 'A', messages: 1, running: false, modified: 1000 }]
    const { queryByTestId } = renderSidebar(slots, [])
    expect(queryByTestId('flat-view-toggle')).toBeNull()
  })

  it('falls back to the tree when flat view is persisted but all folders are gone', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const slots = [{ key: 'k-a', title: 'A', messages: 1, running: false, modified: 1000 }]
    const { queryByTestId, getByText } = renderSidebar(slots, [])
    expect(queryByTestId('flat-view-lane')).toBeNull()
    expect(getByText('A')).toBeTruthy()  // normal tree/ungrouped rendering
  })

  it('renders date segment headers on date sorts; pinned rows stay above without a header', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    const iso = pinClock()
    const slots = [
      { key: 'k-pin', title: 'Pinned old', messages: 1, running: false, last_ts: iso(40), pinned: true },
      { key: 'k-today', title: 'Fresh one', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-week', title: 'Three days ago', messages: 1, running: false, folder_id: 'f2', last_ts: iso(3) },
    ]
    const { getByTestId } = renderSidebar(slots)
    const lane = getByTestId('flat-view-lane')
    // Document-order walk over headers + rows: pinned row leads with NO
    // header above it, then Today / Last 7 Days buckets.
    const seq = Array.from(lane.querySelectorAll('[data-testid="date-segment-header"], [data-slot-key]'))
      .map(el => el.getAttribute('data-slot-key') ?? `H:${el.textContent}`)
    expect(seq).toEqual(['k-pin', 'H:Today', 'k-today', 'H:Last 7 Days', 'k-week'])
  })

  it('under "In progress, then newest" draws the running rows first with no header, then the dated rest', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.config = { dashboard: { session_sort: 'active-then-date' } }
    const iso = pinClock()
    const slots = [
      { key: 'k-today', title: 'Fresh one', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-run', title: 'Long turn', messages: 1, running: true, folder_id: 'f2', last_ts: iso(3) },
    ]
    const lane = renderSidebar(slots).getByTestId('flat-view-lane')
    const seq = Array.from(lane.querySelectorAll('[data-testid="date-segment-header"], [data-slot-key]'))
      .map(el => el.getAttribute('data-slot-key') ?? `H:${el.textContent}`)
    expect(seq).toEqual(['k-run', 'H:Today', 'k-today'])
  })

  it('under "Unread, then newest" draws the unread rows first with no header and holds an opened one until another opens', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.config = { dashboard: { session_sort: 'unread-then-date' } }
    const iso = pinClock()
    const slots = [
      { key: 'k-today', title: 'Fresh one', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-old', title: 'Old reply', messages: 1, running: false, folder_id: 'f2', last_ts: iso(3) },
      { key: 'k-older', title: 'Older read', messages: 1, running: false, last_ts: iso(5) },
    ]
    const view = renderSidebar(slots, FOLDERS, { activeSlot: null, unread: ['k-old'] })
    const seq = () => Array.from(view.getByTestId('flat-view-lane').querySelectorAll('[data-testid="date-segment-header"], [data-slot-key]'))
      .map(el => el.getAttribute('data-slot-key') ?? `H:${el.textContent}`)
    expect(seq()).toEqual(['k-old', 'H:Today', 'k-today', 'H:Last 7 Days', 'k-older'])
    // Opening it marks it read: it stays where it is while it is the open chat.
    expect(view.container.querySelector('[data-held-unread]')).toBeNull()
    view.reopen({ activeSlot: 'k-old', unread: [] })
    expect(seq()).toEqual(['k-old', 'H:Today', 'k-today', 'H:Last 7 Days', 'k-older'])
    // The held row says why it has not moved: a hollow ring with a name, on that row only.
    const held = () => Array.from(view.container.querySelectorAll('[data-held-unread]'))
    expect(held()).toHaveLength(1)
    expect(held()[0].closest('[data-slot-key]')?.getAttribute('data-slot-key')).toBe('k-old')
    expect(held()[0].getAttribute('role')).toBe('img')
    expect(held()[0].getAttribute('aria-label')).toBe('Stays here until you open another chat')
    // Opening another chat lets it settle into its date place, and the ring goes.
    view.reopen({ activeSlot: 'k-today', unread: [] })
    expect(seq()).toEqual(['H:Today', 'k-today', 'H:Last 7 Days', 'k-old', 'k-older'])
    expect(held()).toHaveLength(0)
    // A background chat turning unread moves up.
    view.reopen({ activeSlot: 'k-today', unread: ['k-older'] })
    expect(seq()).toEqual(['k-older', 'H:Today', 'k-today', 'H:Last 7 Days', 'k-old'])
  })

  it('under "Unread, then newest" does not re-sort while the pointer is over the list', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.config = { dashboard: { session_sort: 'unread-then-date' } }
    const iso = pinClock()
    const slots = [
      { key: 'k-today', title: 'Fresh one', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-older', title: 'Older read', messages: 1, running: false, last_ts: iso(5) },
    ]
    const view = renderSidebar(slots, FOLDERS)
    const order = () => Array.from(view.getByTestId('flat-view-lane').querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))
    const region = view.getByRole('region', { name: 'Sessions' })
    fireEvent.pointerEnter(region)
    view.reopen({ activeSlot: null, unread: ['k-older'] })
    expect(order()).toEqual(['k-today', 'k-older'])
    fireEvent.pointerLeave(region)
    expect(order()).toEqual(['k-older', 'k-today'])
  })

  it('under "Unread, then newest" drops the ring from a row the pointer alone holds after another chat opens', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.config = { dashboard: { session_sort: 'unread-then-date' } }
    const iso = pinClock()
    const slots = [
      { key: 'k-today', title: 'Fresh one', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-old', title: 'Old reply', messages: 1, running: false, folder_id: 'f2', last_ts: iso(3) },
    ]
    const view = renderSidebar(slots, FOLDERS, { activeSlot: null, unread: ['k-old'] })
    const order = () => Array.from(view.getByTestId('flat-view-lane').querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))
    const ringed = () => Array.from(view.container.querySelectorAll('[data-held-unread]')).map(el => el.closest('[data-slot-key]')?.getAttribute('data-slot-key'))
    view.reopen({ activeSlot: 'k-old', unread: [] })
    expect(ringed()).toEqual(['k-old'])
    const region = view.getByRole('region', { name: 'Sessions' })
    fireEvent.pointerEnter(region)
    view.reopen({ activeSlot: 'k-today', unread: [] })
    // Still first under the pointer, but opening another chat is not what it waits for now.
    expect(order()).toEqual(['k-old', 'k-today'])
    expect(ringed()).toEqual([])
    fireEvent.pointerLeave(region)
    expect(order()).toEqual(['k-today', 'k-old'])
  })

  it('hides date segment headers on non-date sorts', () => {
    safeSetItem('mc-sidebar-flat-view', '1')
    mocks.config = { dashboard: { session_sort: 'name-asc' } }
    const iso = pinClock()
    const slots = [
      { key: 'k-b', title: 'Bravo', messages: 1, running: false, folder_id: 'f1', last_ts: iso(0) },
      { key: 'k-a', title: 'Alpha row', messages: 1, running: false, folder_id: 'f2', last_ts: iso(3) },
    ]
    const { getByTestId } = renderSidebar(slots)
    const lane = getByTestId('flat-view-lane')
    // A→Z order applies and no segment headers render.
    const rows = Array.from(lane.querySelectorAll('[data-slot-key]')).map(el => el.getAttribute('data-slot-key'))
    expect(rows).toEqual(['k-a', 'k-b'])
    expect(lane.querySelectorAll('[data-testid="date-segment-header"]').length).toBe(0)
  })

  it('persists the choice to localStorage and restores it on mount', () => {
    const first = renderSidebar()
    fireEvent.click(first.getByTestId('flat-view-toggle'))
    expect(localStorage.getItem('mc-sidebar-flat-view')).toBe('1')
    first.unmount()
    // Fresh mount picks the persisted flat view straight away.
    const second = renderSidebar()
    expect(second.getByTestId('flat-view-lane')).toBeTruthy()
  })

  it('toggling back off restores the folder tree', () => {
    const { getByTestId, queryByTestId, getByText } = renderSidebar()
    const toggle = getByTestId('flat-view-toggle')
    fireEvent.click(toggle)
    expect(getByTestId('flat-view-lane')).toBeTruthy()
    fireEvent.click(toggle)
    expect(queryByTestId('flat-view-lane')).toBeNull()
    expect(getByText('Alpha')).toBeTruthy()
    expect(localStorage.getItem('mc-sidebar-flat-view')).toBe('0')
  })
})
