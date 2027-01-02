/**
 * Chat sidebar row memo boundary:
 * each session row is a memo() component that subscribes to its OWN slot's
 * live signals (status line, goal loop, queued sub-agents, workflow runs)
 * slot-scoped. The contract this file pins has two halves, and each half
 * kills a distinct regression:
 *
 *  1. A slotStatusDetail write for ONE slot re-renders only that slot's row —
 *     and that row's visible status text updates. Hoisting the subscription
 *     back to the sidebar shell fails this either way: as a whole-map shell
 *     read it re-renders every row (render counts explode); as a shell read
 *     behind the memo with an unchanged view it re-renders none (the status
 *     text never appears).
 *  2. A shell re-render with unchanged row views re-renders NO rows. Removing
 *     the memo() wrapper fails this: every shell render re-executes all 200+
 *     row bodies, which is the whole-sidebar jank the boundary exists to stop.
 *
 * Render counts are unobservable from the DOM, so they are counted at the
 * row's own boundary: every SessionRow body renders exactly one row-target
 * `DndDroppable` (`pinned-session` on a pinned row, `manual-session` on any
 * other), and a test-side wrapper around that real component records
 * each render by slot key. The wrapper re-renders only when the row body hands
 * it a new element, so its count is the row's body count. (A React `<Profiler>`
 * inside the row cannot stand in: dnd-kit's context re-runs the droppable's
 * render prop on every shell render, which a Profiler reports as a commit even
 * while the row body bails out.)
 */
import React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { ThemeProvider } from '../hooks/useTheme'

// Render framer-motion elements as plain DOM (jsdom can't run projection).
// UNLIKE the sibling sidebar tests' copy of this mock, the made components are
// cached per tag: a Proxy `get` that mints a fresh forwardRef per access gives
// `motion.div` a new element TYPE on every render, which remounts the whole
// subtree under any mocked motion ancestor — remounts execute row bodies
// without ever consulting memo's props comparator, so an uncached mock makes
// the render-count assertions here meaningless.
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  type MockProps = Record<string, unknown> & { children?: React.ReactNode }
  const make = (tag: string) =>
    React.forwardRef((props: MockProps, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children)
    })
  const cache = new Map<string, unknown>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!cache.has(tag)) cache.set(tag, make(tag))
      return cache.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: MockProps) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: MockProps) => React.createElement(React.Fragment, null, children),
  }
})

// Count row-menu renders through the real components: the displacement test
// below pins that a moved row does not rebuild its menus.
const menuRenders = { dropdown: 0, contextContent: 0, contextRoot: 0 }
// Radix's own Root, below the shared wrapper: it re-renders whenever its
// children change, which is what a rebuilt trigger element would cause.
vi.mock('@radix-ui/react-context-menu', async (orig) => {
  const React = await import('react')
  const real = await orig<typeof import('@radix-ui/react-context-menu')>()
  const Root = (props: React.ComponentProps<typeof real.Root>) => {
    menuRenders.contextRoot++
    return React.createElement(real.Root, props)
  }
  return { ...real, Root }
})
vi.mock('../components/ui/dropdown-menu', async (orig) => {
  const React = await import('react')
  const real = await orig<typeof import('../components/ui/dropdown-menu')>()
  const DropdownMenu = (props: React.ComponentProps<typeof real.DropdownMenu>) => {
    menuRenders.dropdown++
    return React.createElement(real.DropdownMenu, props)
  }
  return { ...real, DropdownMenu }
})
vi.mock('../components/ui/context-menu', async (orig) => {
  const React = await import('react')
  const real = await orig<typeof import('../components/ui/context-menu')>()
  const ContextMenuContent = React.forwardRef((props: React.ComponentProps<typeof real.ContextMenuContent>, ref) => {
    menuRenders.contextContent++
    return React.createElement(real.ContextMenuContent, { ...props, ref } as React.ComponentProps<typeof real.ContextMenuContent>)
  })
  return { ...real, ContextMenuContent }
})
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
// Legacy single-lane list (no tag columns) keeps the rows flat + easy to query.
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: () => vi.fn().mockResolvedValue([]),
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

// Per-row body renders, by slot key (see the file doc). Hoisted so the mock
// factory below can write it.
const { counts } = vi.hoisted(() => ({ counts: {} as Record<string, number> }))
vi.mock('../components/dnd', async (orig) => {
  const React = await import('react')
  const real = await orig<typeof import('../components/dnd')>()
  const DndDroppable = (props: React.ComponentProps<typeof real.DndDroppable>) => {
    // A row's own target: `pinned-session` on a pinned row, `manual-session` on
    // every other row, so each row body renders exactly one of the two.
    if (props.data?.type === 'pinned-session' || props.data?.type === 'manual-session') {
      const key = String(props.data.key)
      counts[key] = (counts[key] || 0) + 1
    }
    return React.createElement(real.DndDroppable, props)
  }
  return { ...real, DndDroppable }
})

// Sidebar body renders: `useStaleCollapse` runs once per body render and nowhere
// else, so its call count is the body's render count.
const { bodyRenders } = vi.hoisted(() => ({ bodyRenders: { n: 0 } }))
vi.mock('../pages/chat-sidebar/stale', async (orig) => {
  const real = await orig<typeof import('../pages/chat-sidebar/stale')>()
  const useStaleCollapse: typeof real.useStaleCollapse = (args) => {
    bodyRenders.n++
    return real.useStaleCollapse(args)
  }
  return { ...real, useStaleCollapse }
})

import ChatSidebar, { SIDEBAR_DISPLACEMENT_WINDOW } from '../pages/ChatSidebar'
import { setSlotStatusDetail } from '../store/chatSlice'
import { sseDisconnected } from '../store/dashboardSlice'

const slot = (key: string, over: Record<string, unknown> = {}) => ({
  key, title: `Session ${key}`, running: false, ...over,
})

// Hoisted so a shell re-render hands rows the SAME references — the boundary
// under test compares props, and a fresh [] per render would be a test bug,
// not a memo bug (ChatPage memoizes these on the real surface).
const EMPTY_UNREAD: string[] = []
const EMPTY_HISTORY: never[] = []
const EMPTY_AGENTS: never[] = []

function renderSidebar() {
  const slots = [slot('k-a'), slot('k-b', { running: true }), slot('k-c')]
  // Partial slice fixtures — the reducers backfill everything else on the
  // first dispatch, so the casts narrow through unknown instead of `any`.
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      subagentQueued: {}, goalLoops: {}, workflowRuns: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  const sidebar = (historyHasMore: boolean) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={EMPTY_UNREAD}
              history={EMPTY_HISTORY} historyHasMore={historyHasMore} defaultAgent="" installedAgents={EMPTY_AGENTS}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const view = render(sidebar(false))
  return { store, view, sidebar }
}

/** Split harness: `wrap` mounts the providers ONCE; `sidebarBelowProviders`
 *  is the provider-free sidebar element a stateful child can re-render
 *  without touching the provider tree (the production shape). */
function renderSidebarParts() {
  const slots = [slot('k-a'), slot('k-b', { running: true }), slot('k-c')]
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      subagentQueued: {}, goalLoops: {}, workflowRuns: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  const sidebarBelowProviders = (historyHasMore: boolean) => (
    <ChatSidebar
      slots={slots} activeSlot={null} unreadSlots={EMPTY_UNREAD}
      history={EMPTY_HISTORY} historyHasMore={historyHasMore} defaultAgent="" installedAgents={EMPTY_AGENTS}
    />
  )
  const wrap = (children: React.ReactElement) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>{children}</MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  return { store, sidebarBelowProviders, wrap }
}

/** Like renderSidebarParts, but the row set is the caller's and the returned
 *  element takes the CURRENT slot array, so a harness can insert a row below
 *  the providers (the production shape for a slots-frame arrival). */
function renderSidebarWithSlots(slots: ReturnType<typeof slot>[], folders: { id: string; name: string; order: number }[] = []) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      subagentQueued: {}, goalLoops: {}, workflowRuns: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryDefaults(['chat-folders'], { staleTime: Infinity })
  qc.setQueryData(['chat-folders'], folders)
  const sidebarWithSlots = (rows: ReturnType<typeof slot>[]) => (
    <ChatSidebar
      slots={rows} activeSlot={null} unreadSlots={EMPTY_UNREAD}
      history={EMPTY_HISTORY} historyHasMore={false} defaultAgent="" installedAgents={EMPTY_AGENTS}
    />
  )
  const wrap = (children: React.ReactElement) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>{children}</MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  return { store, qc, sidebarWithSlots, wrap }
}

beforeEach(() => {
  localStorage.clear()
  for (const k of Object.keys(counts)) delete counts[k]
})
afterEach(() => {
  vi.clearAllMocks()
})

describe('chat sidebar — session row memo boundary', () => {
  it('a one-slot slotStatusDetail write re-renders that row only, and its status text updates', () => {
    const { store, view } = renderSidebar()
    // Mount renders every row at least once; the boundary claim is about
    // what happens AFTER, so start counting from a settled tree.
    expect(counts['k-a']).toBeGreaterThan(0)
    for (const k of Object.keys(counts)) delete counts[k]

    act(() => {
      // A server-supplied status (a `thinking` phase whose label is not the
      // fixed literal) passes its label through verbatim (toolStatusLabel), so
      // the assertion is independent of the simplifiedToolNames preference.
      store.dispatch(setSlotStatusDetail({
        slot: 'k-b', kind: 'thinking', label: 'Poking the build', ts: 1,
      }))
    })

    // The subscription lives inside the row: the running row shows the new
    // status line (kills "memo swallowed the update")…
    expect(view.getByText('Poking the build')).toBeTruthy()
    // …and only that row's body re-executed (kills "subscription re-hoisted
    // to the shell", which re-renders every row per event).
    expect(counts['k-b']).toBeGreaterThan(0)
    expect(counts['k-a']).toBeUndefined()
    expect(counts['k-c']).toBeUndefined()
  })

  it('a shell re-render with unchanged row views re-renders no rows', () => {
    // The prop change must originate BELOW the providers: view.rerender()
    // re-renders the whole wrapper tree, and ThemeProvider mints a fresh
    // context value per render — a context update bypasses memo entirely and
    // re-runs every row, which is a test-harness artifact, not the production
    // shape (a sidebar shell re-render never re-renders the app-root
    // providers). A stateful harness component between the providers and the
    // sidebar reproduces the real case.
    const setters: Array<(v: boolean) => void> = []
    function Harness({ sidebar }: { sidebar: (h: boolean) => React.ReactElement }) {
      const [hasMore, setHasMore] = React.useState(false)
      setters.push(setHasMore)
      return sidebar(hasMore)
    }
    const { sidebarBelowProviders, wrap } = renderSidebarParts()
    render(wrap(<Harness sidebar={sidebarBelowProviders} />))
    for (const k of Object.keys(counts)) delete counts[k]

    // historyHasMore only affects the Older Sessions pane — no row prop moves.
    // The shell re-renders (its props changed); every row must bail out.
    act(() => { setters[setters.length - 1](true) })

    expect(counts).toEqual({})
  })

  // A top insertion shifts every row's paint position by one. A displaced row is
  // measured for its layout spring by the lane's order pulse (one member of the
  // rows' LayoutGroup), so it does not re-render: only the new row mounts, plus
  // a row whose divider neighbour changed. New Chat costs the same at any
  // session count.
  it('a top insertion re-renders only the new row and the row it now sits above', () => {
    const N = SIDEBAR_DISPLACEMENT_WINDOW + 40
    const initial = Array.from({ length: N }, (_, i) => slot(`r-${String(i).padStart(3, '0')}`))
    const setters: Array<(v: typeof initial) => void> = []
    function Harness({ sidebar }: { sidebar: (s: typeof initial) => React.ReactElement }) {
      const [rows, setRows] = React.useState(initial)
      setters.push(setRows)
      return sidebar(rows)
    }
    const { sidebarWithSlots, wrap } = renderSidebarWithSlots(initial)
    render(wrap(<Harness sidebar={sidebarWithSlots} />))
    expect(Object.keys(counts)).toHaveLength(N)
    for (const k of Object.keys(counts)) delete counts[k]

    act(() => { setters[setters.length - 1]([slot('r-new'), ...initial]) })

    const rerendered = Object.keys(counts).sort()
    // The new row mounts…
    expect(rerendered).toContain('r-new')
    // …the row that crossed out of the projection window re-renders (it loses
    // its layout projection)…
    expect(counts[`r-${String(SIDEBAR_DISPLACEMENT_WINDOW - 1).padStart(3, '0')}`]).toBeGreaterThan(0)
    // …and no other displaced row renders: nothing it shows moved. At most the
    // first old row also renders, for a divider that now has a row above it.
    const others = rerendered.filter(k => k !== 'r-new' && k !== 'r-000' && k !== `r-${String(SIDEBAR_DISPLACEMENT_WINDOW - 1).padStart(3, '0')}`)
    expect(others).toEqual([])
  })

  it('draws the order pulse inside the rows\' layout group', () => {
    const initial = Array.from({ length: 4 }, (_, i) => slot(`p-${i}`))
    const { sidebarWithSlots, wrap } = renderSidebarWithSlots(initial)
    render(wrap(sidebarWithSlots(initial)))
    expect(document.querySelectorAll('[data-row-order-pulse]')).toHaveLength(1)
  })

  // A displaced row does not re-render at all, so neither do its menus; a row
  // that does re-render (here the one now under the new row, for its divider)
  // still skips its memoized ⋯ dropdown and context-menu content. Only the new
  // row builds a menu.
  it('an insertion builds only the new row\'s menus', () => {
    const N = 20
    const initial = Array.from({ length: N }, (_, i) => slot(`m-${String(i).padStart(2, '0')}`))
    const setters: Array<(v: typeof initial) => void> = []
    function Harness({ sidebar }: { sidebar: (s: typeof initial) => React.ReactElement }) {
      const [rows, setRows] = React.useState(initial)
      setters.push(setRows)
      return sidebar(rows)
    }
    const { sidebarWithSlots, wrap } = renderSidebarWithSlots(initial)
    render(wrap(<Harness sidebar={sidebarWithSlots} />))
    for (const k of Object.keys(counts)) delete counts[k]
    menuRenders.dropdown = 0
    menuRenders.contextContent = 0
    menuRenders.contextRoot = 0

    act(() => { setters[setters.length - 1]([slot('m-new'), ...initial]) })

    // Every existing row moved down one slot; at most the first re-rendered...
    expect(initial.slice(1).filter(row => counts[row.key])).toEqual([])
    // ...and only the NEW row built a context menu, and the dropdowns built are
    // the new row's plus whatever the sidebar shell owns -- nowhere near one per
    // displaced row.
    expect(menuRenders.contextContent).toBe(1)
    // The row's trigger element is new on every render; the context menu tree
    // around it still renders only for the new row.
    expect(menuRenders.contextRoot).toBe(1)
    expect(menuRenders.dropdown).toBeLessThan(N / 2)
  })
})

describe('selectSidebarWorkflowActive — hostile session keys', () => {
  it('a "__proto__" session key becomes an own property, never Object.prototype', async () => {
    const { selectSidebarWorkflowActive } = await import('../store/chatSlice')
    const state = {
      chat: {
        workflowRuns: {
          r1: { run_id: 'r1', status: 'running', sessionKey: '__proto__', name: 'evil', phase: 'x' },
        },
      },
      dashboard: { slots: [] },
    } as never
    const active = selectSidebarWorkflowActive(state)
    // The entry exists as an OWN property of the accumulator…
    expect(Object.prototype.hasOwnProperty.call(active, '__proto__')).toBe(true)
    expect((active as Record<string, { count: number }>)['__proto__'].count).toBe(1)
    // …and the global prototype was not touched.
    expect(({} as { count?: number }).count).toBeUndefined()
  })
})

/**
 * Agent default session colour, across the row memo boundary.
 *
 * The fallback is resolved at RENDER time inside SessionRow: a slot with no
 * colour of its own inherits its agent's `session_color`. Pinning it here
 * (rather than only in the sidebar's other suites) is what keeps the row
 * extraction honest — the resolution has to live INSIDE the memoized row, so a
 * future refactor that moves the row body again cannot quietly drop it.
 *
 * Note on the re-tint case: `installedAgents` is an ARRAY member of the one row
 * shell every view holds, so a new array identity re-renders every row, not
 * just the affected one. That is the existing contract, so this
 * pins the CORRECTNESS claim (the tint updates) and deliberately does not
 * assert single-row isolation, which would require passing a pre-resolved
 * per-row primitive instead.
 */
const AGENT_TINT = '#123456'
const AGENT_TINT_EDITED = '#654321'
const SESSION_TINT = '#abcdef'

const painterAgents = (sessionColor?: string) => [
  { name: 'painter', source: 'kirocrew', ...(sessionColor ? { session_color: sessionColor } : {}) },
]

function renderWithAgents(initial: ReturnType<typeof painterAgents>) {
  const slots = [
    slot('k-inherit', { agent: 'painter' }),
    slot('k-own', { agent: 'painter', color_hex: SESSION_TINT }),
    slot('k-noagent'),
  ]
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      subagentQueued: {}, goalLoops: {}, workflowRuns: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  const sidebar = (ags: ReturnType<typeof painterAgents>) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={EMPTY_UNREAD}
              history={EMPTY_HISTORY} historyHasMore={false} defaultAgent="" installedAgents={ags}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const view = render(sidebar(initial))
  return { view, sidebar }
}

function rowFor(key: string): HTMLElement {
  const rows = Array.from(document.querySelectorAll('.session-row')) as HTMLElement[]
  const hit = rows.find((r) => r.textContent?.includes(`Session ${key}`))
  if (!hit) throw new Error(`no .session-row for ${key} (saw ${rows.length} rows)`)
  return hit
}
const tintOf = (el: HTMLElement) => el.style.getPropertyValue('--session-color').trim()

describe('chat sidebar — agent default session colour', () => {
  it('a session with no colour of its own inherits its agent default', () => {
    renderWithAgents(painterAgents(AGENT_TINT))
    const row = rowFor('k-inherit')
    expect(tintOf(row)).toBe(AGENT_TINT)
    expect(row.className).toContain('session-colored')
  })

  it('an explicit per-session colour still beats the agent default', () => {
    renderWithAgents(painterAgents(AGENT_TINT))
    expect(tintOf(rowFor('k-own'))).toBe(SESSION_TINT)
  })

  it('a session with no agent is left untinted', () => {
    renderWithAgents(painterAgents(AGENT_TINT))
    const row = rowFor('k-noagent')
    expect(tintOf(row)).toBe('')
    expect(row.className).not.toContain('session-colored')
  })

  it('a malformed agent colour is ignored rather than emitted as a CSS value', () => {
    renderWithAgents(painterAgents('not-a-hex'))
    expect(tintOf(rowFor('k-inherit'))).toBe('')
  })

  it('editing the agent colour re-tints its sessions and leaves explicit ones alone', () => {
    const { view, sidebar } = renderWithAgents(painterAgents(AGENT_TINT))
    expect(tintOf(rowFor('k-inherit'))).toBe(AGENT_TINT)
    for (const k of Object.keys(counts)) delete counts[k]

    act(() => { view.rerender(sidebar(painterAgents(AGENT_TINT_EDITED))) })

    // The inheriting row re-executed and now paints the edited colour…
    expect(counts['k-inherit']).toBeGreaterThan(0)
    expect(tintOf(rowFor('k-inherit'))).toBe(AGENT_TINT_EDITED)
    // …while a session carrying its own colour is unmoved by the agent edit.
    expect(tintOf(rowFor('k-own'))).toBe(SESSION_TINT)
  })
})

/**
 * The page rebuilds its source-reveal handler whenever that handler's own
 * inputs move. Rows only call it, so a new identity must not reach the row
 * actions object, which every row's memo compares by reference.
 */
describe('chat sidebar — onOpenSource identity', () => {
  it('a new onOpenSource identity re-renders no rows', () => {
    const slots = [slot('k-a'), slot('k-b'), slot('k-c')]
    const { wrap } = renderSidebarWithSlots(slots)
    let setOpen: ((f: () => boolean) => void) | undefined
    function Harness() {
      const [openSource, setOpenSource] = React.useState<() => boolean>(() => () => true)
      setOpen = (f) => setOpenSource(() => f)
      return (
        <ChatSidebar
          slots={slots} activeSlot={null} unreadSlots={EMPTY_UNREAD}
          history={EMPTY_HISTORY} historyHasMore={false} defaultAgent="" installedAgents={EMPTY_AGENTS}
          onOpenSource={openSource}
        />
      )
    }
    render(wrap(<Harness />))
    expect(counts['k-a']).toBeGreaterThan(0)
    for (const k of Object.keys(counts)) delete counts[k]

    act(() => { setOpen!(() => false) })

    expect(counts).toEqual({})
  })
})

/**
 * `canStageSessionRef` turns true when the first chat opens, in the same task
 * that renders the transcript. It gates one item of a row menu, which reads it
 * from context while open, so the flip must not reach the row actions object.
 */
describe('chat sidebar — canStageSessionRef flip', () => {
  it('turning canStageSessionRef on re-renders no rows', () => {
    const slots = [slot('k-a'), slot('k-b'), slot('k-c')]
    const { wrap } = renderSidebarWithSlots(slots)
    let setCanStage: ((v: boolean) => void) | undefined
    function Harness() {
      const [canStage, set] = React.useState(false)
      setCanStage = set
      return (
        <ChatSidebar
          slots={slots} activeSlot={null} unreadSlots={EMPTY_UNREAD}
          history={EMPTY_HISTORY} historyHasMore={false} defaultAgent="" installedAgents={EMPTY_AGENTS}
          onDropSessionRef={NOOP_DROP_SESSION_REF} canStageSessionRef={canStage}
        />
      )
    }
    render(wrap(<Harness />))
    expect(counts['k-a']).toBeGreaterThan(0)
    for (const k of Object.keys(counts)) delete counts[k]

    act(() => { setCanStage!(true) })

    expect(counts).toEqual({})
  })
})
const NOOP_DROP_SESSION_REF = () => {}

/**
 * A chat switch moves the highlight between two rows. The sidebar keeps the open
 * session and the unread keys in its row-status store, so the switch re-renders
 * those two rows and not the sidebar body, even though the chat page hands a new
 * unread array on every switch.
 */
describe('chat sidebar — open-session switch', () => {
  const UNREAD_B = ['k-b']
  function renderSwitchable() {
    const slots = ['k-a', 'k-b', 'k-c', 'k-d', 'k-e'].map(k => slot(k))
    const { wrap } = renderSidebarWithSlots(slots)
    let setOpen: ((key: string) => void) | undefined
    let setUnread: ((keys: string[]) => void) | undefined
    function Harness() {
      const [open, set] = React.useState('k-a')
      const [unread, setU] = React.useState(UNREAD_B)
      setOpen = set
      setUnread = setU
      return (
        <ChatSidebar
          slots={slots} activeSlot={open} unreadSlots={[...unread]}
          history={EMPTY_HISTORY} historyHasMore={false} defaultAgent="" installedAgents={EMPTY_AGENTS}
        />
      )
    }
    const view = render(wrap(<Harness />))
    return { view, open: (k: string) => act(() => { setOpen!(k) }), read: (keys: string[]) => act(() => { setUnread!(keys) }) }
  }
  const rowEls = (container: HTMLElement) => [...container.querySelectorAll<HTMLElement>('[data-slot-key]')]
    .filter((el, i, all) => all.findIndex(o => o.dataset.slotKey === el.dataset.slotKey) === i)
  const isOpen = (el: HTMLElement) => !!el.querySelector('[aria-current="true"]') || el.getAttribute('aria-current') === 'true'
  /** Every row but the last carries a divider unless it or the row below it is open. */
  const expectDividers = (container: HTMLElement) => {
    const rows = rowEls(container)
    rows.forEach((el, i) => {
      const want = i < rows.length - 1 && !isOpen(el) && !isOpen(rows[i + 1])
      expect(!!el.querySelector('[data-row-divider]'), `divider under ${el.dataset.slotKey}`).toBe(want)
    })
  }

  it('re-renders only the rows whose highlight or divider changes, and no sidebar body', () => {
    const { view, open } = renderSwitchable()
    expect(isOpen(rowEls(view.container).find(el => el.dataset.slotKey === 'k-a')!)).toBe(true)
    expectDividers(view.container)
    const order = rowEls(view.container).map(el => el.dataset.slotKey!)
    for (const k of Object.keys(counts)) delete counts[k]
    bodyRenders.n = 0

    open('k-d')

    // The row that lost the highlight, the one that gained it, and the row drawn
    // above each, whose divider shows or hides.
    const touched = new Set(['k-a', 'k-d'].flatMap(k => [k, order[order.indexOf(k) - 1]]).filter(Boolean))
    expect(Object.keys(counts).sort()).toEqual([...touched].sort())
    expect(Object.values(counts).every(n => n === 1)).toBe(true)
    expect(bodyRenders.n).toBe(0)
    const rows = rowEls(view.container)
    expect(rows.filter(isOpen).map(el => el.dataset.slotKey)).toEqual(['k-d'])
    expectDividers(view.container)
  })

  it('still repaints the unread marker when a session is read', () => {
    const { view, read } = renderSwitchable()
    const marker = () => view.container.querySelector('[data-slot-key="k-b"] [role="img"][style*="--ok"]')
    expect(marker()).not.toBeNull()

    read([])

    expect(marker()).toBeNull()
  })
})

/**
 * Every event of every listed session ends in a slots frame: a new slots array in
 * which one slot object is new. What the sidebar draws for it may not grow with
 * the list, or many busy sessions keep the page's one thread drawing rows that
 * did not change.
 */
describe('chat sidebar — a slots frame about one session', () => {
  const FOLDERS = ['f-0', 'f-1', 'f-2'].map((id, order) => ({ id, name: `Folder ${id}`, order }))
  type Fiber = { type: unknown; flags: number; child: Fiber | null; sibling: Fiber | null; alternate: Fiber | null }
  const nameOf = (type: unknown): string => {
    const t = type as { displayName?: string; name?: string; render?: unknown; type?: unknown } | null
    return !t ? '' : t.displayName || t.name || nameOf(t.render ?? t.type)
  }

  /** The components one frame about the first row drew, by name. React marks a fiber
   *  that worked with flag 1, and a subtree it did not visit still shares its child
   *  with the tree before the commit. */
  function drawnByFrame(rowCount: number): Record<string, number> {
    const rows = Array.from({ length: rowCount }, (_, i) => slot(`s-${String(i).padStart(3, '0')}`, { folder_id: FOLDERS[i % 4]?.id }))
    const drawn: Record<string, number> = {}
    let push: ((v: typeof rows) => void) | undefined
    const { sidebarWithSlots, wrap } = renderSidebarWithSlots(rows, FOLDERS)
    function Harness() {
      const [now, set] = React.useState(rows)
      push = set
      return <React.Profiler id="sidebar" onRender={() => visit(root())}>{sidebarWithSlots(now)}</React.Profiler>
    }
    const host = document.body.appendChild(document.createElement('div'))
    const root = (): Fiber => Object.entries(host).find(([k]) => k.startsWith('__reactContainer$'))![1].stateNode.current
    const visit = (from: Fiber | null) => {
      for (let f = from; f; f = f.sibling) {
        const name = typeof f.type === 'string' ? '' : nameOf(f.type)
        if (name && (!f.alternate || f.flags & 1)) drawn[name] = (drawn[name] ?? 0) + 1
        if (f.alternate?.child !== f.child) visit(f.child)
      }
    }
    const view = render(wrap(<Harness />), { container: host })
    expect(view.container.querySelectorAll('[data-folder-row]')).toHaveLength(FOLDERS.length)
    for (const k of Object.keys(drawn)) delete drawn[k]
    act(() => { push!([{ ...rows[0], title: 'Renamed' }, ...rows.slice(1)]) })
    expect(view.getByText('Renamed')).toBeTruthy()
    view.unmount()
    return drawn
  }

  it('draws the same components at any session count', () => {
    const few = drawnByFrame(8)
    expect(few.SessionRow).toBeGreaterThan(0)
    expect(few.ContextMenuContent).toBe(1)
    expect(drawnByFrame(32)).toEqual(few)
  })

  // A folder's header row and its two menus are drawn again only when a value they
  // draw with changed. Each change below moves one of those values, and the headers
  // and the menu of the sidebar that was kept must then equal those of a fresh one.
  it('keeps a folder header and its menu equal to a fresh one', async () => {
    let rows = [
      slot('s-0', { folder_id: 'f-0', pinned: true }), slot('s-1', { folder_id: 'f-0' }), slot('s-2', { folder_id: 'f-1' }), slot('s-3'),
    ]
    let unread: string[] = []
    const { store, qc, wrap } = renderSidebarWithSlots(rows, FOLDERS)
    function mount() {
      let redraw: () => void = () => {}
      function Harness() {
        const [, bump] = React.useReducer((n: number) => n + 1, 0)
        redraw = bump
        return (
          <ChatSidebar slots={rows} activeSlot={null} unreadSlots={unread} history={EMPTY_HISTORY} historyHasMore={false}
            defaultAgent="" installedAgents={EMPTY_AGENTS} onSelectSlot={NOOP_SELECT} />
        )
      }
      const { container, unmount } = render(wrap(<Harness />))
      // Radix counts its ids up per mount.
      const headers = () => [...container.querySelectorAll('[data-folder-row]')].map(el => el.outerHTML.replace(/[\w-]*:r\w+:[\w-]*/g, 'id'))
      /** What the first folder's menu holds when it opens. */
      const menuItems = async () => {
        fireEvent.contextMenu(container.querySelector('[data-folder-row="f-0"]')!)
        const menu = document.querySelector('[data-testid="folder-context-menu-f-0"]')!
        const items = [...menu.children].map(el => [el.textContent, el.getAttribute('title'), el.getAttribute('aria-disabled')])
        fireEvent.keyDown(menu, { key: 'Escape' })
        await waitFor(() => expect(menu.isConnected).toBe(false))
        return items
      }
      return { redraw: () => redraw(), headers, menuItems, unmount }
    }
    const folder = (id: string, over: Record<string, unknown>) => () =>
      qc.setQueryData(['chat-folders'], (old: typeof FOLDERS) => old.map(f => (f.id === id ? { ...f, ...over } : f)))
    const row = (i: number, over: Record<string, unknown>) => () => { rows = rows.map((r, at) => (at === i ? { ...r, ...over } : r)) }
    const changes: Record<string, () => void> = {
      'the folder is renamed': folder('f-0', { name: 'Renamed' }),
      'another folder is renamed, a place to move to': folder('f-2', { name: 'Target' }),
      'a row is filed in': row(3, { folder_id: 'f-0' }),
      'a folder is filed in': folder('f-2', { parent_id: 'f-0' }),
      'the folder inside is pinned': folder('f-2', { pinned: true }),
      'its rows resolve a conductor': row(1, { parent: { slot: 's-0', key: 's-0' } }),
      'it is collapsed': folder('f-0', { collapsed: true }),
      'a row in it is unread': () => { unread = ['s-1'] },
      'it is pinned': folder('f-0', { pinned: true }),
      'the gateway is gone': () => { store.dispatch(sseDisconnected()) },
      'its rows leave': () => { rows = rows.map(r => ({ ...r, folder_id: undefined })); unread = [] },
      'it has older sessions only': folder('f-0', { history_count: 2, pinned: false }),
    }
    const kept = mount()
    for (const [name, change] of Object.entries(changes)) {
      const before = kept.headers()
      act(() => { change(); kept.redraw() })
      await waitFor(() => expect(kept.headers(), name).not.toEqual(before))
      const fresh = mount()
      expect(kept.headers(), name).toEqual(fresh.headers())
      const items = await fresh.menuItems()
      fresh.unmount()
      expect(await kept.menuItems(), name).toEqual(items)
    }
    kept.unmount()
    // A closed menu hands the focus back in a later task.
    await act(async () => { await new Promise(done => requestAnimationFrame(done)) })
  })
})
const NOOP_SELECT = () => {}
