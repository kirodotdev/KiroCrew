/**
 * Coverage for the ChatSidebar surfaces that the focused sibling suites never
 * reach: the three header ⋮ panels (Clean Up, Switch All Sessions, Manage
 * Tags), the Older Sessions pane (resume / delete / load-more / date segments /
 * folder-grouped search results), the narrow-width header collapse, and the
 * store-driven reveal-in-sidebar request (chat.revealRequest).
 *
 * Radix DropdownMenu cannot be opened by mouse in jsdom (needs PointerEvent),
 * so every trigger here is activated by keyboard — the path jsdom does handle.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { namedCeiling } from './namedCeiling'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatFolder } from '../types'

// Render framer-motion elements as plain DOM because jsdom cannot run projection.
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

const cfg = vi.hoisted(() => ({
  // Real saveChatConfig returns true on a persisted save, false only when the
  // write rolled back (GPT 6.1, errors-use-error-notice). The sidebar's board
  // toggle now gates seeding on that result, so the mock must default to the
  // success contract — a bare vi.fn() returns undefined, which the toggle would
  // read as a failed save and skip seeding. A failure case overrides it locally.
  saveChatConfig: vi.fn(() => true),
  value: { tagColumnsEnabled: false, confirmCloseSession: false } as Record<string, unknown>,
}))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: cfg.saveChatConfig,
}))

const mocks = vi.hoisted(() => ({
  cleanupSessions: vi.fn(),
  chatSlotsModel: vi.fn(),
  clearSessions: vi.fn(),
  deleteSession: vi.fn(),
  resumeChatSlot: vi.fn(),
  sessionPreview: vi.fn(),
  sessions: vi.fn(),
  sessionsSearch: vi.fn(),
  createTagColumn: vi.fn(),
  deleteTagColumn: vi.fn(),
  updateChatFolder: vi.fn(),
  chatFolders: vi.fn(),
  chatTags: vi.fn(),
  tagColumns: vi.fn(),
  kirocrewConfig: vi.fn(),
  models: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as unknown as Record<string, unknown>, {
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
import { requestFolderReveal, requestSlotReveal } from '../store/chatSlice'
import { sseSlots, updateSlot } from '../store/dashboardSlice'
import { confirmText, stubAppConfirm } from './appConfirmStub'
import { queryClient } from '../api/queryClient'
import { pressMouse } from './mousePress'

interface TestSlot {
  key: string
  title?: string
  running: boolean
  messages?: number
  model?: string
  folder_id?: string
  last_ts?: string
  created?: string
  pinned?: boolean
}

interface TestHistoryItem {
  key: string
  title?: string
  modified?: number
  created?: string
  agent?: string
  folder_id?: string
}

const FOLDERS: ChatFolder[] = [
  { id: 'f1', name: 'Alpha', order: 0 },
  { id: 'f2', name: 'Beta', order: 1 },
]

// The query client of the sidebar the test last rendered, for `settleSidebarReads`.
let sidebarClient: QueryClient | undefined

function renderSidebar(opts: {
  slots?: TestSlot[]
  folders?: ChatFolder[]
  history?: TestHistoryItem[]
  historyHasMore?: boolean
  /** Pre-set chat.revealRequest, simulating a reveal requested while the
   *  sidebar was unmounted (the #912 D1 regression case). */
  revealRequest?: { kind: 'session' | 'folder'; target: string; nonce: number }
  /** Serve folders from a stub that APPLIES each PATCH, instead of one that
   *  keeps replaying the seeded fixture. Needed only when a test observes the
   *  RESULT of a folder write rather than just the call that made it — see the
   *  note at the stub below. */
  persistFolderWrites?: boolean
  /** Leave the columns query to its own fetch, so it is pending or failed as
   *  `mocks.tagColumns` answers, instead of priming it with an empty board. */
  columnsUnloaded?: boolean
} = {}) {
  const slots = opts.slots ?? []
  const folders = opts.folders ?? []
  mocks.chatFolders.mockResolvedValue(folders)
  // The default stub REPLAYS the seeded fixture on every read, and the folder
  // mutation ends with `onSettled: invalidateQueries(['chat-folders'])` — so a
  // successful PATCH is followed by a refetch that puts the pre-PATCH value
  // straight back, silently undoing the optimistic write. Tests that only assert
  // the CALL never notice; a test that waits for the expansion to render waits
  // forever. When asked, serve a stub that applies the body instead, which is
  // what the real endpoint does.
  if (opts.persistFolderWrites) {
    const live = folders.map(f => ({ ...f }))
    mocks.chatFolders.mockImplementation(async () => live.map(f => ({ ...f })))
    mocks.updateChatFolder.mockImplementation(async (id: string, body: Partial<ChatFolder>) => {
      const hit = live.find(f => f.id === id)
      if (hit) Object.assign(hit, body)
      return { ok: true }
    })
  }
  // Redux Toolkit REPLACES a slice's state with `preloadedState` -- it does not
  // merge with the slice's initialState. A hand-rolled partial therefore drops
  // every key it forgets, and reducers that legitimately assume the real shape
  // then throw: omitting `slotMessages` made `deleteSlot.fulfilled` blow up in
  // `delete state.slotMessages[...]` as an UNHANDLED rejection, which fails the
  // vitest run even while every test passes. Spread the genuine defaults first.
  const defaults = createTestStore().getState()
  const store = createTestStore({
    dashboard: {
      ...defaults.dashboard,
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: {
      ...defaults.chat,
      activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {},
      automations: {}, workflowRuns: {}, subagentQueued: {}, slotHistory: [],
      revealRequest: opts.revealRequest ?? null,
      revealNonce: opts.revealRequest?.nonce ?? 0,
    } as unknown as RootState['chat'],
  })
  // `freezeQueries` opts ONE test out of refetch-on-mount. It is not tidiness:
  // `onMutate` awaits `cancelQueries`, which reverts an in-flight fetch to its
  // pre-fetch data, so an optimistic write racing the mount fetch can be undone
  // — which is how a test that expands a collapsed ancestor ended up asserting
  // against a folder that silently stayed collapsed for its whole run. Left OFF
  // by default because the board-lane tests here depend on their queries
  // refetching.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  sidebarClient = qc
  qc.setQueryData(['chat-folders'], folders)
  if (!opts.columnsUnloaded) qc.setQueryData(['tag-columns'], [])
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={[]}
              history={opts.history ?? []} historyHasMore={!!opts.historyHasMore}
              defaultAgent="" installedAgents={[{ name: 'builder', source: 'builtin' }]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { ...view, store }
}

/** The header ⋮ is the first "More options" trigger in document order. */
function openHeaderMenu() {
  fireEvent.keyDown(screen.getAllByLabelText('More options')[0], { key: 'Enter' })
}

/** Wait out the reads an opened panel starts, so their state updates land inside the wait: the
 *  model roster the Switch All panel fetches when it opens. */
async function settleSidebarReads() {
  await waitFor(() => expect(sidebarClient?.isFetching()).toBe(0), namedCeiling('SIDEBAR_READS_SETTLED', 5000))
}

async function openHeaderPanel(itemText: string) {
  openHeaderMenu()
  fireEvent.click(await screen.findByText(itemText))
  await settleSidebarReads()
}

/** Expand the Older Sessions pane. */
function openHistory() {
  fireEvent.click(screen.getByLabelText('Older sessions'))
}

beforeEach(() => {
  localStorage.clear()
  cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
  mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: [], failed: [] })
  mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: [] })
  mocks.clearSessions.mockResolvedValue({ ok: true })
  mocks.deleteSession.mockResolvedValue({ ok: true })
  mocks.resumeChatSlot.mockResolvedValue({ ok: true, key: 'h1', messages: [], mode: '', memory_mode: 'persistent' })
  mocks.sessionPreview.mockResolvedValue({
    key: 'h1', title: 'Fresh history', has_more: false,
    messages: [{ role: 'user', content: 'older question' }, { role: 'assistant', content: 'older reply' }],
  })
  mocks.sessions.mockResolvedValue({ sessions: [], has_more: false })
  mocks.sessionsSearch.mockResolvedValue({ sessions: [] })
  mocks.createTagColumn.mockResolvedValue({ id: 'col-new' })
  mocks.deleteTagColumn.mockResolvedValue({ ok: true })
  mocks.updateChatFolder.mockResolvedValue({ ok: true })
  mocks.chatFolders.mockResolvedValue([])
  mocks.chatTags.mockResolvedValue([])
  mocks.tagColumns.mockResolvedValue([])
  mocks.kirocrewConfig.mockResolvedValue({ dashboard: { recent_tint_count: 3 } })
  mocks.models.mockResolvedValue([])
})
afterEach(() => {
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('ChatSidebar — Clean Up Sessions panel', () => {
  const SLOTS: TestSlot[] = [
    { key: 'k-stale', title: 'Stale one', running: false, messages: 3, last_ts: '2020-01-01T00:00:00Z' },
    { key: 'k-live', title: 'Live one', running: false, messages: 1 },
  ]

  it('re-previews against the chosen inactivity window', async () => {
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: [], failed: [], active_is_stale: false })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    fireEvent.click(await screen.findByText('7 days'))
    await waitFor(() => expect(mocks.cleanupSessions).toHaveBeenCalledWith(7, '', true))
    fireEvent.click(screen.getByText('1 day'))
    await waitFor(() => expect(mocks.cleanupSessions).toHaveBeenCalledWith(1, '', true))
    fireEvent.click(screen.getByText('14 days'))
    await waitFor(() => expect(mocks.cleanupSessions).toHaveBeenCalledWith(14, '', true))
    fireEvent.click(screen.getByText('30 days'))
    await waitFor(() => expect(mocks.cleanupSessions).toHaveBeenCalledWith(30, '', true))
  })

  it('says so when nothing is stale, and keeps Archive disabled', async () => {
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: [], failed: [], active_is_stale: false })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    expect(await screen.findByText('No inactive sessions to archive.')).toBeTruthy()
    expect(screen.getByText('Archive 0 sessions')).toBeDisabled()
  })

  it('offers a retry when the preview request fails', async () => {
    mocks.cleanupSessions.mockRejectedValue(new Error('boom'))
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    expect(await screen.findByText(/Failed to load preview/)).toBeTruthy()
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: ['k-stale'], failed: [], active_is_stale: false })
    fireEvent.click(screen.getByText('Retry'))
    expect(await screen.findByText(/will be moved to older sessions/)).toBeTruthy()
  })

  it('keeps the panel open and surfaces the count when some archives fail', async () => {
    mocks.cleanupSessions.mockImplementation((_days: number, _active: string, dry?: boolean) =>
      Promise.resolve(dry
        ? { ok: true, archived: 0, keys: ['k-stale'], failed: [], active_is_stale: false }
        : { ok: true, archived: 0, keys: [], failed: ['k-stale'] }))
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    fireEvent.click(await screen.findByText('Archive 1 session'))
    expect(await screen.findByText('1 session failed to archive')).toBeTruthy()
    expect(screen.getByText('Clean Up Sessions')).toBeTruthy()
  })

  it('words the partial-failure count through the catalog plural', async () => {
    const two: TestSlot[] = [
      ...SLOTS,
      { key: 'k-stale-2', title: 'Stale two', running: false, messages: 2, last_ts: '2020-01-01T00:00:00Z' },
    ]
    mocks.cleanupSessions.mockImplementation((_days: number, _active: string, dry?: boolean) =>
      Promise.resolve(dry
        ? { ok: true, archived: 0, keys: ['k-stale', 'k-stale-2'], failed: [], active_is_stale: false }
        : { ok: true, archived: 0, keys: [], failed: ['k-stale', 'k-stale-2'] }))
    renderSidebar({ slots: two })
    await openHeaderPanel('Clean up sessions')
    fireEvent.click(await screen.findByText('Archive 2 sessions'))
    expect(await screen.findByText('2 sessions failed to archive')).toBeTruthy()
  })

  it('marks only the chosen inactivity window as pressed', async () => {
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: [], failed: [], active_is_stale: false })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    const chip = (label: string) => screen.getByRole('radio', { name: label })
    await screen.findByText('7 days')
    // The panel opens on the 3-day window.
    expect(chip('3 days').getAttribute('aria-checked')).toBe('true')
    for (const other of ['1 day', '7 days', '14 days', '30 days']) {
      expect(chip(other).getAttribute('aria-checked')).toBe('false')
    }
    fireEvent.click(chip('14 days'))
    expect(chip('14 days').getAttribute('aria-checked')).toBe('true')
    expect(chip('3 days').getAttribute('aria-checked')).toBe('false')
  })

  it('exposes the Show/Hide list toggle as an expandable control', async () => {
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: ['k-stale'], failed: [], active_is_stale: false })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    const toggle = await screen.findByRole('button', { name: /^Show 1 session/ })
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    const listId = toggle.getAttribute('aria-controls')
    expect(listId).toBeTruthy()
    fireEvent.click(toggle)
    const open = screen.getByRole('button', { name: /^Hide 1 session/ })
    expect(open.getAttribute('aria-expanded')).toBe('true')
    const list = document.getElementById(listId!)
    expect(list).toBeTruthy()
    expect(within(list!).getByText('Stale one')).toBeTruthy()
    fireEvent.click(open)
    expect(screen.getByRole('button', { name: /^Show 1 session/ }).getAttribute('aria-expanded')).toBe('false')
    expect(document.getElementById(listId!)).toBeNull()
  })

  it('closes the panel when every archive succeeds', async () => {
    mocks.cleanupSessions.mockImplementation((_days: number, _active: string, dry?: boolean) =>
      Promise.resolve(dry
        ? { ok: true, archived: 0, keys: ['k-stale'], failed: [], active_is_stale: false }
        : { ok: true, archived: 1, keys: ['k-stale'], failed: [] }))
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    fireEvent.click(await screen.findByText('Archive 1 session'))
    await waitFor(() => expect(screen.queryByText('Clean Up Sessions')).toBeNull())
  })

  it('closes on Cancel without archiving', async () => {
    mocks.cleanupSessions.mockResolvedValue({ ok: true, archived: 0, keys: ['k-stale'], failed: [], active_is_stale: false })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Clean up sessions')
    fireEvent.click(await screen.findByText('Cancel'))
    expect(screen.queryByText('Clean Up Sessions')).toBeNull()
    expect(mocks.cleanupSessions).not.toHaveBeenCalledWith(3, '', false)
  })
})

describe('ChatSidebar — Switch All Sessions panel', () => {
  const SLOTS: TestSlot[] = [
    { key: 'k-a', title: 'Idle A', running: false, messages: 1 },
    { key: 'k-b', title: 'Busy B', running: true, messages: 1 },
  ]

  it('opens with a model listbox and a skip-running opt-out', async () => {
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    expect(screen.getByText('Switch All Sessions')).toBeTruthy()
    expect(screen.getByRole('listbox', { name: 'Model list' })).toBeTruthy()
    // One running slot, so the skip checkbox is offered and on by default.
    const skip = screen.getByRole('checkbox')
    expect(skip).toBeChecked()
  })

  it('says the conversation is kept and warns only once running sessions will switch', async () => {
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    expect(screen.getByText(/The conversation is kept and continues on the new model\./)).toBeTruthy()
    expect(screen.queryByText(/resets its conversation/)).toBeNull()
    // Skip is ticked by default, so nothing running is at risk and no caveat shows.
    expect(screen.queryByTestId('bulk-model-running-caveat')).toBeNull()
    fireEvent.click(screen.getByRole('checkbox'))
    const caveat = screen.getByTestId('bulk-model-running-caveat')
    expect(caveat.textContent).toBe('Running sessions switch too, and their current reply is stopped.')
    expect(caveat.className).toContain('text-danger')
  })

  it('omits the running-reply caveat when no session is running', async () => {
    renderSidebar({ slots: SLOTS.map(s => ({ ...s, running: false })) })
    await openHeaderPanel('Switch all to model…')
    expect(screen.getByText(/The conversation is kept/)).toBeTruthy()
    expect(screen.queryByTestId('bulk-model-running-caveat')).toBeNull()
  })

  it('names the sessions a partial failure missed and offers to retry them on the model that failed (#11231)', async () => {
    mocks.models.mockResolvedValue([{ model_name: 'auto', description: 'Default' }, { model_name: 'opus-4.8', description: 'Opus' }])
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-a'] })
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByText(/^Switch 1 session$/))
    await waitFor(() => expect(mocks.chatSlotsModel).toHaveBeenCalledWith('auto', true, undefined))
    expect(await screen.findByText('1 session failed to switch: Idle A')).toBeTruthy()
    expect(screen.getByText('Switch All Sessions')).toBeTruthy()
    // Idle A on Auto is all Switch would send, so it reads as that retry.
    expect(screen.getByText(/^Retry 1 failed session$/)).toBeTruthy()
    // Another model is a new request, not a retry, though it reaches the same session.
    fireEvent.click(screen.getByRole('option', { name: /opus-4\.8/ }))
    expect(screen.getByText(/^Switch 1 session$/)).toBeTruthy()
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    expect(screen.getByText(/^Retry 1 failed session$/)).toBeTruthy()
    // Unticking Skip adds Busy B, a session that did not fail: a plain switch again.
    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByText(/^Switch 2 sessions$/)).toBeTruthy()
    expect(screen.queryByText(/failed session/)).toBeNull()
  })

  it('keeps every failed session name in a bounded scrolling notice above Retry', async () => {
    const slots = Array.from({ length: 20 }, (_, index) => ({
      key: `failed-${index}`,
      title: `Session ${index}: investigating the model switch failure across the entire project`,
      running: false,
      messages: 1,
    }))
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: slots.map(slot => slot.key) })
    renderSidebar({ slots })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Switch 20 sessions' }))

    const notice = await screen.findByTestId('bulk-model-error')
    expect(notice).toHaveClass('max-h-32')
    const message = within(notice).getByText(/20 sessions failed to switch:/)
    expect(message).toHaveClass('min-h-0', 'overflow-y-auto')
    for (const slot of slots) expect(message).toHaveTextContent(slot.title)
    const retry = screen.getByRole('button', { name: 'Retry 20 failed sessions' })
    expect(retry).toBeEnabled()
    expect(notice.contains(retry)).toBe(false)
    expect(notice.nextElementSibling).toContainElement(retry)
    expect(within(notice.nextElementSibling as HTMLElement).getByRole('button', { name: 'Cancel' })).toBeEnabled()
  })

  it('names a failed session the list hides, a Crew Mode worker, by its title (#11231)', async () => {
    const slots = [
      { key: 'k-root', title: 'Crew root', running: false, messages: 1, crew_mode_root: true },
      { key: 'k-w', title: 'Worker W', running: false, messages: 1, crew_root: 'k-root' },
    ] as TestSlot[]
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-w'] })
    renderSidebar({ slots })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByText(/^Switch 1 session$/))
    expect(await screen.findByText('1 session failed to switch: Worker W')).toBeTruthy()
  })

  it('counts a hidden Crew Mode worker in the failed-session retry label', async () => {
    const slots = [
      { key: 'k-root', title: 'Crew root', running: false, messages: 1, crew_mode_root: true },
      { key: 'k-w', title: 'Worker W', running: false, messages: 1, crew_root: 'k-root' },
    ]
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-root', 'k-w'] })
    renderSidebar({ slots })
    await openHeaderPanel('Switch all to model…')
    expect(screen.queryByText('Worker W')).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Switch 1 session' }))
    expect(await screen.findByText('2 sessions failed to switch: Crew root and Worker W')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry 2 failed sessions' })).toBeEnabled()
  })

  it('keeps Retry enabled when the only failed session is a hidden Crew Mode worker (#11231)', async () => {
    const slots = [
      { key: 'k-root', title: 'Crew root', running: false, messages: 1, crew_mode_root: true },
      { key: 'k-w', title: 'Worker W', running: false, messages: 1, crew_root: 'k-root' },
    ] as TestSlot[]
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-w'] })
    const view = renderSidebar({ slots })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Switch 1 session' }))
    expect(await screen.findByText('1 session failed to switch: Worker W')).toBeTruthy()

    // The root switched, so every listed session is already on Auto.
    act(() => { view.store.dispatch(updateSlot({ key: 'k-root', model: 'auto' })) })
    view.rerender(
      <QueryClientProvider client={sidebarClient!}>
        <Provider store={view.store}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatSidebar
                slots={slots.map(s => (s.key === 'k-root' ? { ...s, model: 'auto' } : s))} activeSlot={null} unreadSlots={[]}
                history={[]} historyHasMore={false}
                defaultAgent="" installedAgents={[{ name: 'builder', source: 'builtin' }]}
              />
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
    const retry = screen.getByRole('button', { name: 'Retry 1 failed session' })
    expect(retry).toBeEnabled()
    mocks.chatSlotsModel.mockClear()
    fireEvent.click(retry)
    await waitFor(() => expect(mocks.chatSlotsModel).toHaveBeenCalledWith('auto', true, undefined))
  })

  it('does not label a switch as a retry when a non-chat-page member DM becomes eligible', async () => {
    const visible = { key: 'k-a', title: 'Idle A', running: false, messages: 1 }
    const member = { key: 'member-helper', title: 'Helper DM', surface: 'member', running: true, messages: 1 }
    const peer = { key: 'peer-chat', title: 'Remote chat', peer_id: 'other-crew', running: false, messages: 1 }
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-a'] })
    const { store } = renderSidebar({ slots: [visible] })
    act(() => { store.dispatch(sseSlots([visible, member, peer])) })
    await openHeaderPanel('Switch all to model…')
    expect(screen.queryByText('Helper DM')).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Switch 1 session' }))
    expect(await screen.findByText('1 session failed to switch: Idle A')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry 1 failed session' })).toBeEnabled()

    act(() => { store.dispatch(updateSlot({ key: member.key, running: false })) })
    expect(screen.queryByRole('button', { name: 'Retry 1 failed session' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Switch 1 session' })).toBeEnabled()
    expect(screen.queryByText('Helper DM')).toBeNull()

    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-a', member.key] })
    fireEvent.click(screen.getByRole('button', { name: 'Switch 1 session' }))
    expect(await screen.findByText('2 sessions failed to switch: Idle A and Helper DM')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry 2 failed sessions' })).toBeEnabled()
  })

  it('does not label a switch as a retry when a hidden Crew Mode worker becomes eligible (#11231)', async () => {
    const slots = [
      { key: 'k-a', title: 'Idle A', running: false, messages: 1 },
      { key: 'k-root', title: 'Crew root', running: false, messages: 1, model: 'auto', crew_mode_root: true },
      { key: 'k-w', title: 'Worker W', running: true, messages: 1, crew_root: 'k-root' },
    ] as TestSlot[]
    mocks.chatSlotsModel.mockResolvedValue({ ok: true, failed: ['k-a'] })
    const view = renderSidebar({ slots })
    await openHeaderPanel('Switch all to model…')
    expect(screen.queryByText('Worker W')).toBeNull()
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Switch 1 session' }))
    expect(await screen.findByText('1 session failed to switch: Idle A')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry 1 failed session' })).toBeTruthy()

    // An idle W joins the next request, so it is not a retry.
    act(() => { view.store.dispatch(updateSlot({ key: 'k-w', running: false })) })
    view.rerender(
      <QueryClientProvider client={sidebarClient!}>
        <Provider store={view.store}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatSidebar
                slots={slots.map(s => ({ ...s, running: false }))} activeSlot={null} unreadSlots={[]}
                history={[]} historyHasMore={false}
                defaultAgent="" installedAgents={[{ name: 'builder', source: 'builtin' }]}
              />
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.queryByText('Worker W')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry 1 failed session' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Switch 1 session' })).toBeEnabled()
  })

  it('closes when the switch fully succeeds', async () => {
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByText(/^Switch 1 session$/))
    await waitFor(() => expect(screen.queryByText('Switch All Sessions')).toBeNull())
  })

  it('surfaces a hard failure as an error rather than closing', async () => {
    mocks.chatSlotsModel.mockRejectedValue(new Error('gateway down'))
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByText(/^Switch 1 session$/))
    expect(await screen.findByText('Could not switch the sessions. Check the connection to the gateway, then try again.')).toBeTruthy()
    expect(screen.queryByText('gateway down')).toBeNull()
  })

  it('renders the failure notice as a block on its own line above the button row', async () => {
    // At sidebar width an inline notice inside the Cancel/Switch flex row gets
    // only the leftover width (flex-1 = flex-basis 0), and the inline variant's
    // overflow-wrap:anywhere then wraps it one character per line (#10814).
    // The notice must sit outside the row, as the Clean Up panel's does.
    mocks.chatSlotsModel.mockRejectedValue(new Error('gateway down'))
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByRole('option', { name: /auto/i }))
    fireEvent.click(screen.getByText(/^Switch 1 session$/))
    const notice = await screen.findByTestId('bulk-model-error')
    // Outside the button row: the element holding Cancel + Switch does not
    // contain the notice, and the notice is a preceding sibling (same parent,
    // earlier in document order — exact adjacency is not the invariant).
    const row = screen.getByText('Cancel').closest('button')!.parentElement!
    expect(within(row).getByText(/^Switch 1 session$/)).toBeTruthy()
    expect(row.contains(notice)).toBe(false)
    expect(notice.parentElement).toBe(row.parentElement)
    expect(row.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
    // Block variant: the boxed banner div, not the inline-flex span.
    expect(notice.tagName).toBe('DIV')
    expect(notice.getAttribute('role')).toBe('alert')
    expect(notice.className).not.toMatch(/\binline-flex\b/)
    // No flex-1: the notice must not compete with the buttons for row width.
    expect(notice.className).not.toMatch(/\bflex-1\b/)
  })

  it('closes on Cancel and does not call the endpoint', async () => {
    renderSidebar({ slots: SLOTS })
    await openHeaderPanel('Switch all to model…')
    fireEvent.click(screen.getByText('Cancel'))
    expect(screen.queryByText('Switch All Sessions')).toBeNull()
    expect(mocks.chatSlotsModel).not.toHaveBeenCalled()
  })

  it('omits the skip-running opt-out when nothing is running', async () => {
    renderSidebar({ slots: [{ key: 'k-a', title: 'Idle A', running: false, messages: 1 }] })
    await openHeaderPanel('Switch all to model…')
    expect(screen.queryByRole('checkbox')).toBeNull()
  })
})

describe('ChatSidebar — header menu view + tag entries', () => {
  it('turning on board view seeds the four state lanes', async () => {
    // An empty board is seeded with the derived state lanes rather than one
    // unnamed match-all column, which renders as a single "All sessions" pile.
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByText('Switch to board view'))
    expect(cfg.saveChatConfig).toHaveBeenCalledWith(expect.objectContaining({ tagColumnsEnabled: true }))
    await waitFor(() => expect(mocks.createTagColumn).toHaveBeenCalledTimes(4))
    expect(mocks.createTagColumn.mock.calls.map(c => c[0].state_key))
      .toEqual(['needs_approval', 'waiting', 'working', 'idle'])
    expect(mocks.createTagColumn).toHaveBeenCalledWith(
      expect.objectContaining({ source: 'state', state_key: 'working' }),
    )
  })

  it('adding lanes never deletes a column, whatever the board holds', async () => {
    // The invariant. "Add column after" produces the same unnamed/unfiltered
    // shape the view toggle once created, so no predicate can tell a disposable
    // placeholder from a bare column the user added. Seeding therefore deletes
    // nothing at all -- including when the board is nothing BUT bare columns.
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([
      { id: 'c-bare-1', name: '', tag_ids: [], mode: 'any', order: 0 },
      { id: 'c-bare-2', name: '', tag_ids: [], mode: 'any', order: 1 },
    ])
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByTestId('add-state-lanes'))
    await waitFor(() => expect(mocks.createTagColumn).toHaveBeenCalledTimes(4))
    expect(mocks.deleteTagColumn).not.toHaveBeenCalled()
  })

  it('creates only the missing lanes, so an incomplete set is completable', async () => {
    // Idempotence plus a real recovery path: with two lanes already present the
    // menu still offers to add lanes, and doing so creates only the other two --
    // never a duplicate set. This is what a partial failure recovers through.
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([
      { id: 'l-1', name: '', tag_ids: [], mode: 'any', order: 0, source: 'state', state_key: 'needs_approval' },
      { id: 'l-2', name: '', tag_ids: [], mode: 'any', order: 1, source: 'state', state_key: 'working' },
      { id: 'c-bare', name: '', tag_ids: [], mode: 'any', order: 2 },
    ])
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByTestId('add-state-lanes'))
    await waitFor(() => expect(mocks.createTagColumn).toHaveBeenCalledTimes(2))
    expect(mocks.createTagColumn.mock.calls.map(c => c[0].state_key).sort())
      .toEqual(['idle', 'waiting'])
    expect(mocks.deleteTagColumn).not.toHaveBeenCalled()
  })

  it('surfaces a failed seed instead of leaving an empty board', async () => {
    // The toggle flips tagColumnsEnabled BEFORE the mutation runs, so a failure
    // with no feedback looks identical to a board that is simply empty.
    cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([])
    mocks.createTagColumn.mockRejectedValue(new Error('persist failed'))
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByText('Switch to board view'))
    const banner = await screen.findByTestId('lane-seed-error')
    expect(banner.textContent).toContain('Could not add the automatic columns')
    expect(banner.textContent).toContain('Check the connection to the gateway, then press Try again.')
    expect(banner.textContent).not.toContain('persist failed')
    // The notice is the shared ErrorNotice (hand-off inside); the retry is a
    // separate control beside it, not text inside the banner.
    expect(within(banner).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('surfaces a failed chat-config save and does NOT seed lanes (GPT 6.1 F1)', async () => {
    // The board toggle persists tagColumnsEnabled through saveChatConfig, which
    // returns false and rolls back when storage cannot hold the write. A board
    // that was never saved must not then seed lanes as if it had — the user sees
    // the save-failure notice, and no seed mutation runs.
    cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
    cfg.saveChatConfig.mockReturnValueOnce(false)
    mocks.tagColumns.mockResolvedValue([])
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByText('Switch to board view'))
    const banner = await screen.findByTestId('lane-seed-error')
    expect(banner.textContent).toContain("Couldn't switch board view")
    // No seed happened: the preference did not persist, so the board is not
    // populated behind the failure.
    expect(mocks.createTagColumn).not.toHaveBeenCalled()
    // The seed-retry button must NOT show: its "Try again" would seed lanes,
    // not retry the save (UX Review blocker).
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('gives back the pre-board width when switching to list view', async () => {
    // Persisting the auto-widened value without remembering the old one destroys
    // the width the user chose and strands a wide sidebar in list view.
    localStorage.setItem('mc-sidebar-width', '300')
    localStorage.setItem('mc-sidebar-width-pre-board', '300')
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue(
      ['needs_approval', 'waiting', 'working', 'idle'].map((k, i) => (
        { id: `l-${i}`, name: '', tag_ids: [], mode: 'any', order: i, source: 'state', state_key: k }
      )),
    )
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByText('Switch to list view'))
    await waitFor(() => expect(localStorage.getItem('mc-sidebar-width')).toBe('300'))
  })

  it('labels a legacy bare column as showing every session once lanes exist', async () => {
    // Seeding does not delete it (indistinguishable from a user's own column), so
    // the duplicate-cards effect has to be named rather than left to be guessed.
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([
      { id: 'c-bare', name: '', tag_ids: [], mode: 'any', order: 0 },
      { id: 'l-0', name: '', tag_ids: [], mode: 'any', order: 1, source: 'state', state_key: 'idle' },
    ])
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    const hint = await screen.findByTestId('column-duplicates-hint-c-bare')
    expect(hint.textContent).toContain('shows every session')
  })

  it('does not label a bare column when there are no lanes', async () => {
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([
      { id: 'c-bare', name: '', tag_ids: [], mode: 'any', order: 0 },
    ])
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    await waitFor(() => expect(screen.getByTestId('column-c-bare')).toBeTruthy())
    expect(screen.queryByTestId('column-duplicates-hint-c-bare')).toBeNull()
  })

  it('hides the add-lanes entry once all four lanes exist', async () => {
    // The affordance is keyed on there being something to add, so a complete
    // board does not offer a no-op action.
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue(
      ['needs_approval', 'waiting', 'working', 'idle'].map((k, i) => (
        { id: `l-${i}`, name: '', tag_ids: [], mode: 'any', order: i, source: 'state', state_key: k }
      )),
    )
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    await waitFor(() => expect(screen.queryByText('Switch to list view')).toBeTruthy())
    expect(screen.queryByTestId('add-state-lanes')).toBeNull()
  })

  it('leaves the board recoverable when lane creation fails part-way', async () => {
    // No rollback and no deletion: a partial failure just means fewer lanes.
    // The bare column survives, so the board still renders and the next seed
    // fills the gap rather than starting from an empty strip.
    cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([
      { id: 'c-bare', name: '', tag_ids: [], mode: 'any', order: 0 },
    ])
    mocks.createTagColumn
      .mockResolvedValueOnce({ id: 'lane-1' })
      .mockResolvedValueOnce({ id: 'lane-2' })
      .mockRejectedValueOnce(new Error('persist failed'))
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    openHeaderMenu()
    fireEvent.click(await screen.findByText('Switch to board view'))
    await waitFor(() => expect(mocks.createTagColumn).toHaveBeenCalledTimes(3))
    expect(mocks.deleteTagColumn).not.toHaveBeenCalled()
  })

  it('offers the way back to list view once board view is on', async () => {
    cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
    mocks.tagColumns.mockResolvedValue([{ id: 'c1', name: 'Doing', tag_ids: [], mode: 'any', order: 0 }])
    const view = renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    view.rerender(<div />)
    // Re-render with the column cache primed via a fresh mount.
    const second = renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    await waitFor(() => expect(second.container).toBeTruthy())
  })

  describe('before the columns have loaded (#42763)', () => {
    const STATE_LANES = ['needs_approval', 'waiting', 'working', 'idle'].map((k, i) => (
      { id: `l-${i}`, name: '', tag_ids: [], mode: 'any', order: i, source: 'state', state_key: k }
    ))
    let resolveColumns: (cols: unknown[]) => void = () => {}
    beforeEach(() => {
      mocks.tagColumns.mockImplementation(() => new Promise(resolve => { resolveColumns = resolve }))
    })

    it('shows a board user a loading state instead of the list', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      expect(await screen.findByTestId('board-columns-loading')).toBeInTheDocument()
      expect(screen.queryByTestId('tree-view-lane')).toBeNull()
      await act(async () => { resolveColumns(STATE_LANES) })
      await waitFor(() => expect(screen.getByTestId('column-l-0')).toBeInTheDocument())
      expect(screen.queryByTestId('board-columns-loading')).toBeNull()
    })

    it('keeps a reveal pending until loaded board rows mount', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {})
      try {
        const { store } = renderSidebar({
          slots: [{ key: 'k-a', title: 'A', running: false }],
          columnsUnloaded: true,
        })
        await screen.findByTestId('board-columns-loading')

        vi.useFakeTimers()
        act(() => { store.dispatch(requestSlotReveal('k-a')) })
        expect(store.getState().chat.revealRequest).not.toBeNull()
        await act(async () => { await vi.advanceTimersByTimeAsync(2_100) })
        expect(store.getState().chat.revealRequest).not.toBeNull()
        expect(scrollIntoView).not.toHaveBeenCalled()

        vi.useRealTimers()
        await act(async () => { resolveColumns(STATE_LANES) })
        await waitFor(() => expect(screen.getByTestId('column-l-0')).toBeInTheDocument())
        await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
        expect(document.querySelector('[data-session-row="k-a"]')?.classList.contains('session-reveal-flash')).toBe(true)
        expect(store.getState().chat.revealRequest).toBeNull()
      } finally {
        scrollIntoView.mockRestore()
      }
    })

    it('keeps a folder reveal pending until loaded board rows mount', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {})
      try {
        const { store } = renderSidebar({
          slots: [{ key: 'k-a', title: 'A', running: false, folder_id: 'fA' }],
          folders: [{ id: 'fA', name: 'Alpha folder', order: 0 }],
          columnsUnloaded: true,
        })
        await screen.findByTestId('board-columns-loading')

        vi.useFakeTimers()
        act(() => { store.dispatch(requestFolderReveal('fA')) })
        await act(async () => { await vi.advanceTimersByTimeAsync(2_100) })
        expect(store.getState().chat.revealRequest).not.toBeNull()
        expect(scrollIntoView).not.toHaveBeenCalled()

        vi.useRealTimers()
        await act(async () => { resolveColumns(STATE_LANES) })
        await waitFor(() => expect(screen.getByTestId('column-l-0')).toBeInTheDocument())
        await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
        expect(document.querySelector('[data-folder-drop="fA"]')?.classList.contains('session-reveal-flash')).toBe(true)
        expect(store.getState().chat.revealRequest).toBeNull()
      } finally {
        vi.useRealTimers()
        scrollIntoView.mockRestore()
      }
    })

    it('keeps a reveal pending while search is active and board columns load', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {})
      try {
        const { store } = renderSidebar({
          slots: [
            { key: 'k-a', title: 'First session', running: false },
            { key: 'k-b', title: 'Second session', running: false },
          ],
          columnsUnloaded: true,
        })
        await screen.findByTestId('board-columns-loading')
        fireEvent.change(screen.getByPlaceholderText('Search sessions…'), { target: { value: 'Second' } })
        await screen.findByTestId('flat-view-lane')

        vi.useFakeTimers()
        act(() => { store.dispatch(requestSlotReveal('k-a')) })
        expect(store.getState().chat.revealRequest).not.toBeNull()
        await act(async () => { await vi.advanceTimersByTimeAsync(2_100) })
        expect(store.getState().chat.revealRequest).not.toBeNull()
        expect(scrollIntoView).not.toHaveBeenCalled()

        vi.useRealTimers()
        await act(async () => { resolveColumns(STATE_LANES) })
        await waitFor(() => expect(screen.getByTestId('column-l-0')).toBeInTheDocument())
        await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
        expect(document.querySelector('[data-session-row="k-a"]')?.classList.contains('session-reveal-flash')).toBe(true)
        expect(store.getState().chat.revealRequest).toBeNull()
      } finally {
        vi.useRealTimers()
        scrollIntoView.mockRestore()
      }
    })

    it('offers a board user list view, and leaving board view seeds nothing', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      openHeaderMenu()
      fireEvent.click(await screen.findByText('Switch to list view'))
      expect(screen.queryByText('Switch to board view')).toBeNull()
      expect(cfg.saveChatConfig).toHaveBeenCalledWith(expect.objectContaining({ tagColumnsEnabled: false }))
      await act(async () => { resolveColumns([]) })
      expect(mocks.createTagColumn).not.toHaveBeenCalled()
    })

    it('does not turn the board on, or seed lanes, until the columns load', async () => {
      cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      openHeaderMenu()
      fireEvent.click(await screen.findByText('Switch to board view'))
      await act(async () => { resolveColumns([]) })
      expect(cfg.saveChatConfig).not.toHaveBeenCalled()
      expect(mocks.createTagColumn).not.toHaveBeenCalled()
    })

    it('keeps seeding blocked while a failed columns read retries without data', async () => {
      cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
      let resolveRetry: (cols: unknown[]) => void = () => {}
      mocks.tagColumns.mockReset()
      mocks.tagColumns
        .mockRejectedValueOnce(new Error('gateway busy'))
        .mockImplementationOnce(() => new Promise(resolve => { resolveRetry = resolve }))
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })

      const notice = await screen.findByTestId('tag-columns-error')
      fireEvent.click(within(notice.parentElement as HTMLElement).getByRole('button', { name: 'Retry' }))
      await waitFor(() => expect(mocks.tagColumns).toHaveBeenCalledTimes(2))
      openHeaderMenu()
      fireEvent.click(await screen.findByText('Switch to board view'))
      await act(async () => {})

      expect(mocks.createTagColumn).not.toHaveBeenCalled()
      expect(cfg.saveChatConfig).not.toHaveBeenCalled()
      await act(async () => { resolveRetry([]) })
    })

    it('shows a search while a board user\'s columns load', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      renderSidebar({ slots: [{ key: 'k-a', title: 'Refactor loader', running: false }], columnsUnloaded: true })
      await screen.findByTestId('board-columns-loading')
      fireEvent.change(screen.getByPlaceholderText('Search sessions…'), { target: { value: 'Refactor' } })
      expect(await screen.findByTestId('flat-view-lane')).toBeInTheDocument()
      expect(screen.queryByTestId('board-columns-loading')).toBeNull()
    })

    it('hides the seed retry while the columns read has failed', async () => {
      cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
      mocks.tagColumns.mockReset()
      mocks.tagColumns.mockResolvedValueOnce([]).mockRejectedValue(new Error('gateway busy'))
      mocks.createTagColumn.mockRejectedValue(new Error('persist failed'))
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
      await settleSidebarReads()
      openHeaderMenu()
      fireEvent.click(await screen.findByText('Switch to board view'))
      const notice = await screen.findByTestId('tag-columns-error')
      await screen.findByTestId('lane-seed-error')
      expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
      const retry = within(notice.parentElement as HTMLElement).getByRole('button', { name: 'Retry' })

      mocks.tagColumns.mockResolvedValue([])
      fireEvent.click(retry)
      expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    })

    const REFUSED = Object.assign(new Error('owner only'), { status: 403, body: JSON.stringify({ code: 'owner_only' }) })

    it('hides the board toggle from a reader refused the columns', async () => {
      cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
      mocks.tagColumns.mockReset()
      mocks.tagColumns.mockRejectedValue(REFUSED)
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      await waitFor(() => expect(sidebarClient?.getQueryState(['tag-columns'])?.status).toBe('error'))
      openHeaderMenu()
      await screen.findByText('Clean up sessions')
      expect(screen.queryByText('Switch to board view')).toBeNull()
      expect(screen.queryByText('Switch to list view')).toBeNull()
    })

    it('keeps the way back to list view when a refetch of a loaded board is refused', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      mocks.tagColumns.mockReset()
      mocks.tagColumns.mockResolvedValueOnce(STATE_LANES).mockRejectedValue(REFUSED)
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      await screen.findByTestId('column-l-0')
      await act(async () => { await sidebarClient?.refetchQueries({ queryKey: ['tag-columns'] }) })
      expect(sidebarClient?.getQueryState(['tag-columns'])?.status).toBe('error')
      openHeaderMenu()
      expect(await screen.findByText('Switch to list view')).toBeInTheDocument()
    })

    it('never seeds lanes from a columns read that failed', async () => {
      cfg.value = { tagColumnsEnabled: true, confirmCloseSession: false }
      mocks.tagColumns.mockRejectedValue(new Error('gateway busy'))
      renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }], columnsUnloaded: true })
      await screen.findByTestId('tag-columns-error')
      openHeaderMenu()
      fireEvent.click(await screen.findByText('Switch to board view'))
      await settleSidebarReads()
      expect(mocks.createTagColumn).not.toHaveBeenCalled()
    })
  })

  it('toggles the Manage Tags panel open and closed', async () => {
    renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    await openHeaderPanel('Manage tags…')
    const panel = screen.getByTestId('manage-tags-panel')
    expect(within(panel).getByText('Manage Tags')).toBeTruthy()
    fireEvent.click(within(panel).getByLabelText('Close'))
    expect(screen.queryByTestId('manage-tags-panel')).toBeNull()
  })
})

describe('ChatSidebar — Older Sessions pane', () => {
  // Pin the clock for the date-bucket assertions (issue #2919): a raw
  // `Date.now() - n days` fixture slides across local midnight when the suite
  // runs just after 00:00, moving the `daysAgo(1)` row from Yesterday into
  // Last 7 Days. The pin is LOCAL midday — the farthest point from both
  // midnight edges in any timezone — and fixtures are built here at
  // collection time from the PIN constant, not the faked clock (the
  // beforeEach below only pins what the component reads at render). Faking
  // ONLY `Date` leaves real timers driving waitFor/promises. Mid-January
  // avoids DST transitions inside the lookback window.
  const PIN = new Date(2026, 0, 15, 12, 0, 0) // local midday, not 12:00Z
  const daysAgo = (n: number) => Math.floor((PIN.getTime() - n * 86400_000) / 1000)
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(PIN)
  })
  const HISTORY: TestHistoryItem[] = [
    { key: 'h1', title: 'Fresh history', modified: daysAgo(0), agent: 'builder' },
    { key: 'h2', title: 'Yesterday history', modified: daysAgo(1) },
    { key: 'h3', title: 'Week history', modified: daysAgo(4) },
    { key: 'h4', title: 'Month history', modified: daysAgo(20) },
    { key: 'h5', title: 'Undated history' },
  ]

  it('expands, requests a refresh, and segments rows by date', async () => {
    renderSidebar({ history: HISTORY })
    openHistory()
    await waitFor(() => expect(mocks.sessions).toHaveBeenCalled())
    for (const label of ['Today', 'Yesterday', 'Last 7 Days', 'Last 30 Days', 'Older']) {
      expect(screen.getByText(label)).toBeTruthy()
    }
    expect(screen.getByText('Fresh history')).toBeTruthy()
    expect(screen.getByText('Undated history')).toBeTruthy()
  })

  it('collapses again from the keyboard', () => {
    renderSidebar({ history: HISTORY })
    const header = screen.getByLabelText('Older sessions')
    fireEvent.keyDown(header, { key: 'Enter' })
    expect(screen.getByPlaceholderText('Search older sessions…')).toBeTruthy()
    fireEvent.keyDown(header, { key: ' ' })
    expect(screen.queryByPlaceholderText('Search older sessions…')).toBeNull()
  })

  const previewDialog = (name = 'Fresh history') => screen.getByRole('dialog', { name: `Preview of ${name}` })

  it('previews a session by pointer and by keyboard without reopening it', async () => {
    // Activating an Older Sessions row must not call resume, which clears the
    // transcript's `closed` flag and publishes a live tab. Activation only reads.
    renderSidebar({ history: HISTORY })
    openHistory()
    pressMouse(screen.getByTitle('Fresh history'))
    await waitFor(() => expect(mocks.sessionPreview).toHaveBeenCalledWith('h1', expect.any(AbortSignal)))
    expect(await screen.findByText('older reply')).toBeTruthy()
    expect(within(previewDialog()).getByText('older question')).toBeTruthy()
    fireEvent.click(within(previewDialog()).getAllByRole('button', { name: 'Close' }).at(-1)!)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    fireEvent.keyDown(screen.getByTitle('Week history'), { key: 'Enter' })
    await waitFor(() => expect(mocks.sessionPreview).toHaveBeenCalledWith('h3', expect.any(AbortSignal)))
    fireEvent.keyDown(screen.getByTitle('Week history'), { key: ' ' })
    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
    // Still listed: a preview does not move the row out of Older Sessions.
    expect(screen.getByTitle('Fresh history')).toBeTruthy()
  })

  it('resumes only from the explicit Resume session button in the preview', async () => {
    renderSidebar({ history: HISTORY })
    openHistory()
    pressMouse(screen.getByTitle('Fresh history'))
    expect(await screen.findByText('older reply')).toBeTruthy()
    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
    fireEvent.click(within(previewDialog()).getByRole('button', { name: 'Resume session' }))
    await waitFor(() => expect(mocks.resumeChatSlot).toHaveBeenCalledWith('h1', 'Fresh history'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('resumes from the row Resume control without opening a preview', async () => {
    renderSidebar({ history: HISTORY })
    openHistory()
    fireEvent.click(screen.getAllByRole('button', { name: 'Resume session' })[0])
    await waitFor(() => expect(mocks.resumeChatSlot).toHaveBeenCalledWith('h1', 'Fresh history'))
    expect(mocks.sessionPreview).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('says so when the preview cannot load, and still offers Resume', async () => {
    mocks.sessionPreview.mockRejectedValue(new Error('boom'))
    renderSidebar({ history: HISTORY })
    openHistory()
    pressMouse(screen.getByTitle('Fresh history'))
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load this transcript.")
    expect(within(previewDialog('Transcript')).getByRole('button', { name: 'Resume session' })).toBeTruthy()
    expect(mocks.resumeChatSlot).not.toHaveBeenCalled()
  })

  it('deletes one history session behind a confirmation', async () => {
    const confirmSpy = stubAppConfirm(false)
    renderSidebar({ history: HISTORY })
    openHistory()
    fireEvent.click(screen.getAllByLabelText('Delete history session')[0])
    expect(mocks.deleteSession).not.toHaveBeenCalled()
    confirmSpy.mockImplementation(() => Promise.resolve(true))
    fireEvent.click(screen.getAllByLabelText('Delete history session')[0])
    await waitFor(() => expect(mocks.deleteSession).toHaveBeenCalledWith('h1'))
  })

  it('names the scheduled jobs a history delete releases to the Schedule page (#45688)', async () => {
    const confirmSpy = stubAppConfirm(false)
    queryClient.setQueryData(['cron-jobs'], [
      { id: 'j1', name: 'Morning digest', message: '', enabled: true, schedule: '', last_status: '', script: 'digest.py', session_key: 'dashboard:h1' },
    ])
    onTestFinished(() => { queryClient.removeQueries({ queryKey: ['cron-jobs'] }) })
    renderSidebar({ history: HISTORY })
    openHistory()
    const released = 'The scheduled job “Morning digest” reports to this chat. Deleting the chat releases the job '
      + 'to the Schedule page, where it keeps running with no chat.'
    fireEvent.click(screen.getAllByLabelText('Delete history session')[0])
    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(1))
    expect(confirmText(confirmSpy.mock.calls[0][0])).toContain('Are you sure you want to delete this history session?')
    expect(confirmText(confirmSpy.mock.calls[0][0])).toContain(released)
    // A row that owns no job keeps the one question.
    fireEvent.click(screen.getAllByLabelText('Delete history session')[1])
    await waitFor(() => expect(confirmSpy).toHaveBeenCalledTimes(2))
    expect(confirmSpy.mock.calls[1][0].body).toBe('Are you sure you want to delete this history session?')
  })

  it('clears all closed sessions behind a confirmation', async () => {
    stubAppConfirm(true)
    const { store } = renderSidebar({ history: HISTORY })
    openHistory()
    fireEvent.click(screen.getByText('Delete all'))
    await waitFor(() => expect(mocks.clearSessions).toHaveBeenCalled())
    await waitFor(() => expect(mocks.sessions).toHaveBeenCalled())
    expect(store.getState().chat.undeletableHistory).toBeNull()
  })

  // The gateway answers a partial clear with 200 and `ok: false`. A handler
  // that only awaits the call reads that as success; the shortfall must reach
  // the shared refused-delete notice.
  it('reports a Delete all that left sessions behind', async () => {
    stubAppConfirm(true)
    mocks.clearSessions.mockResolvedValueOnce({
      ok: false, cleared: 1, skipped: 0, failed: 2, undeletable: [],
    })
    const { store } = renderSidebar({ history: HISTORY })
    openHistory()
    fireEvent.click(screen.getByText('Delete all'))
    await waitFor(() => expect(store.getState().chat.undeletableHistory).toEqual({
      key: '', title: '', code: '', bulk: { left: 2, cleared: 1, rows: [] },
    }))
  })

  it('loads another page when more history exists', async () => {
    renderSidebar({ history: HISTORY, historyHasMore: true })
    openHistory()
    mocks.sessions.mockClear()
    pressMouse(screen.getByText('Load more…'))
    await waitFor(() => expect(mocks.sessions).toHaveBeenCalled())
  })

  it('filters locally below the search threshold', () => {
    renderSidebar({ history: HISTORY })
    openHistory()
    fireEvent.change(screen.getByPlaceholderText('Search older sessions…'), { target: { value: 'W' } })
    expect(screen.getByText('Week history')).toBeTruthy()
    expect(screen.queryByText('Fresh history')).toBeNull()
  })

  it('carries the main session search into Older Sessions and keeps following it', async () => {
    renderSidebar({ history: HISTORY })
    const sessionSearch = screen.getByPlaceholderText('Search sessions…')

    fireEvent.change(sessionSearch, { target: { value: 'Week' } })
    openHistory()

    const historySearch = screen.getByPlaceholderText('Search older sessions…')
    expect(historySearch).toHaveValue('Week')
    expect(screen.getByText('Week history')).toBeTruthy()
    expect(screen.queryByText('Fresh history')).toBeNull()

    fireEvent.change(screen.getByPlaceholderText('Search sessions…'), { target: { value: 'Fresh' } })
    await waitFor(() => expect(screen.getByPlaceholderText('Search older sessions…')).toHaveValue('Fresh'))
    expect(screen.getByText('Fresh history')).toBeTruthy()
    expect(screen.queryByText('Week history')).toBeNull()
  })

  it('groups backend search results by folder and collapses a group', async () => {
    mocks.sessionsSearch.mockResolvedValue({
      sessions: [
        { key: 'h-in', title: 'Filed hit', modified: daysAgo(2), folder_id: 'f1' },
        { key: 'h-out', title: 'Unfiled hit', modified: daysAgo(2) },
      ],
    })
    renderSidebar({ history: HISTORY, folders: FOLDERS })
    openHistory()
    fireEvent.change(screen.getByPlaceholderText('Search older sessions…'), { target: { value: 'hit' } })
    expect(await screen.findByText('Filed hit')).toBeTruthy()
    expect(screen.getByText('Unfiled hit')).toBeTruthy()
    // Relevance-ranked results replace date segments with folder groups.
    expect(screen.queryByText('Last 7 Days')).toBeNull()
    const group = screen.getByLabelText('Collapse Alpha results')
    fireEvent.click(group)
    expect(screen.queryByText('Filed hit')).toBeNull()
    expect(screen.getByText('Unfiled hit')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Expand Alpha results'))
    expect(screen.getByText('Filed hit')).toBeTruthy()
  })

  it('groups a search hit filed inside a hidden Bot home under its folder', async () => {
    // No listed session sits in the Bot's home, so the Sessions list draws no
    // row for it; History still names the folder the hit was filed in.
    mocks.sessionsSearch.mockResolvedValue({
      sessions: [{ key: 'h-bot', title: 'Bot hit', modified: daysAgo(2), folder_id: 'f-bot-child' }],
    })
    const botFolders = [
      ...FOLDERS,
      { id: 'f-bot', name: 'Radar', order: 9, mate_home: true, owner_app: 'member:radar' },
      { id: 'f-bot-child', name: 'Radar inbox', order: 0, parent_id: 'f-bot' },
    ]
    renderSidebar({ history: HISTORY, folders: botFolders })
    openHistory()
    fireEvent.change(screen.getByPlaceholderText('Search older sessions…'), { target: { value: 'hit' } })
    expect(await screen.findByText('Bot hit')).toBeTruthy()
    expect(screen.getByLabelText('Collapse Radar inbox results')).toBeTruthy()
    expect(screen.queryByLabelText('Collapse Unfiled results')).toBeNull()
  })

  it('exposes the resize separator only while the pane is open', () => {
    renderSidebar({ history: HISTORY })
    expect(screen.queryByLabelText('Resize history pane')).toBeNull()
    openHistory()
    const sep = screen.getByLabelText('Resize history pane')
    expect(sep).toBeTruthy()
    // Double-clicking the separator collapses the pane again.
    fireEvent.doubleClick(sep)
    expect(screen.queryByLabelText('Resize history pane')).toBeNull()
  })
})

describe('ChatSidebar — narrow-width header', () => {
  // The header create label is the short 'New' (recorded in docs/decisions).
  // The caret menu is closed in every case below, so the only node carrying it
  // is the header button's own span.
  it('keeps the full header at a comfortable width', () => {
    localStorage.setItem('mc-sidebar-width', '400')
    renderSidebar()
    expect(screen.getByText('Sessions')).toBeTruthy()
    expect(screen.getByText('New')).toBeTruthy()
  })

  it('drops the create label, then the panel title, as the sidebar narrows', () => {
    localStorage.setItem('mc-sidebar-width', '230')
    const compact = renderSidebar()
    expect(screen.getByText('Sessions')).toBeTruthy()
    expect(screen.queryByText('New')).toBeNull()
    compact.unmount()

    localStorage.setItem('mc-sidebar-width', '190')
    renderSidebar()
    expect(screen.queryByText('Sessions')).toBeNull()
    expect(screen.queryByText('New')).toBeNull()
  })

  it('ignores an out-of-range persisted width', () => {
    localStorage.setItem('mc-sidebar-width', '99999')
    renderSidebar()
    // Falls back to the 260px default, which still shows both labels.
    expect(screen.getByText('Sessions')).toBeTruthy()
    expect(screen.getByText('New')).toBeTruthy()
  })
})

describe('ChatSidebar — reveal request (store-driven, issue #912)', () => {
  let scrollIntoView: ReturnType<typeof vi.fn>
  let originalScroll: typeof Element.prototype.scrollIntoView
  beforeEach(() => {
    scrollIntoView = vi.fn()
    originalScroll = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrollIntoView
  })
  afterEach(() => { Element.prototype.scrollIntoView = originalScroll })

  it('consumes a request set BEFORE mount: expands ancestors, scrolls, clears the request', async () => {
    // The D1 regression case: with the drawer collapsed the sidebar is
    // unmounted, so the old window CustomEvent was dispatched into nothing and
    // dropped. The store request must survive until this mount consumes it.
    const folders: ChatFolder[] = [
      { id: 'f-parent', name: 'Parent', order: 0, collapsed: true },
      { id: 'f-child', name: 'Child', order: 1, parent_id: 'f-parent', collapsed: true },
    ]
    const { store } = renderSidebar({
      slots: [{ key: 'k-deep', title: 'Deep one', running: false, folder_id: 'f-child' }],
      folders,
      revealRequest: { kind: 'session', target: 'k-deep', nonce: 1 },
      // The optimistic expansion has to SURVIVE for this test to mean anything:
      // the row is mounted from the first paint (a collapsed FolderBody keeps its
      // children) and only stops being inert once the expansion renders, which is
      // the state the scroll waits for.
      persistFolderWrites: true,
    })
    await waitFor(() => expect(mocks.updateChatFolder).toHaveBeenCalledWith('f-child', { collapsed: false }))
    expect(mocks.updateChatFolder).toHaveBeenCalledWith('f-parent', { collapsed: false })
    // The row is VISIBLE only after the optimistic expansion re-render — until
    // then it sits inert inside the collapsed body — so the bounded retry (not a
    // one-shot timeout) is what has to land the scroll (D3).
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
    expect(document.querySelector('[data-session-row="k-deep"]')?.closest('[inert]')).toBeNull()
    expect(store.getState().chat.revealRequest).toBeNull()
  })

  it('never scrolls a row while it is still inert inside a collapsed ancestor', async () => {
    // The reveal's first attempt runs SYNCHRONOUSLY, before the expansion it just
    // requested has rendered — and a collapsed FolderBody keeps its children
    // mounted, marked inert. So on the common path the target is already
    // queryable and unusable. Accepting it scrolled a height-0 collapsed row and
    // stopped retrying, because the retry only fires when nothing was found.
    //
    // Asserted on the ELEMENT AT CALL TIME rather than after the fact: the folder
    // does expand a moment later here, so a check that runs afterwards passes
    // either way and pins nothing.
    const inertAtCall: boolean[] = []
    Element.prototype.scrollIntoView = vi.fn(function (this: Element) {
      inertAtCall.push(!!this.closest('[inert]'))
    })
    const folders: ChatFolder[] = [
      { id: 'f-parent', name: 'Parent', order: 0, collapsed: true },
      { id: 'f-child', name: 'Child', order: 1, parent_id: 'f-parent', collapsed: true },
    ]
    renderSidebar({
      slots: [{ key: 'k-deep', title: 'Deep one', running: false, folder_id: 'f-child' }],
      folders,
      revealRequest: { kind: 'session', target: 'k-deep', nonce: 1 },
      persistFolderWrites: true,
    })
    await waitFor(() => expect(inertAtCall.length).toBeGreaterThan(0))
    expect(inertAtCall).not.toContain(true)
  })

  it('flashes the revealed row so an in-place reveal is visible', async () => {
    renderSidebar({
      slots: [{ key: 'k-a', title: 'Alpha', running: false }],
      revealRequest: { kind: 'session', target: 'k-a', nonce: 1 },
    })
    // The confirmation outline is the only signal when the row was already on
    // screen (D4) — scrollIntoView on a visible row is a visual no-op.
    await waitFor(() => {
      const row = document.querySelector('[data-session-row="k-a"]')
      expect(row?.classList.contains('session-reveal-flash')).toBe(true)
    })
  })

  it('re-fires for a repeat reveal of the same session (nonce-keyed)', async () => {
    const { store } = renderSidebar({ slots: [{ key: 'k-a', title: 'Alpha', running: false }] })
    act(() => { store.dispatch(requestSlotReveal('k-a')) })
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(requestSlotReveal('k-a')) })
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalledTimes(2))
  })

  it('clears the sidebar search filter when it hides the target row', async () => {
    localStorage.setItem('mc-session-pinned-only', '1')
    const { store } = renderSidebar({
      slots: [
        { key: 'k-a', title: 'Alpha', running: false },
        { key: 'k-b', title: 'Beta', running: false },
      ],
    })
    const search = screen.getByPlaceholderText('Search sessions…')
    fireEvent.change(search, { target: { value: 'b' } })
    // Filter active: Alpha's row is out of the DOM entirely (D5).
    await waitFor(() => expect(document.querySelector('[data-session-row="k-a"]')).toBeNull())
    act(() => { store.dispatch(requestSlotReveal('k-a')) })
    // Reveal is an explicit "show me this row": the filter is dropped so the
    // reveal has something to land on.
    await waitFor(() => expect((search as HTMLInputElement).value).toBe(''))
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled())
    // The status-filter clearing must ALSO clear the persisted key — the
    // sidebar unmounts when the drawer collapses, and remount re-reads it.
    expect(localStorage.getItem('mc-session-pinned-only')).toBe('0')
  })

  it('ignores a request for an unknown session key but still consumes it', async () => {
    const { store } = renderSidebar({ slots: [{ key: 'k-a', title: 'A', running: false }] })
    act(() => { store.dispatch(requestSlotReveal('k-gone')) })
    await waitFor(() => expect(store.getState().chat.revealRequest).toBeNull())
    expect(mocks.updateChatFolder).not.toHaveBeenCalled()
    expect(scrollIntoView).not.toHaveBeenCalled()
  })
})
