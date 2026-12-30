/**
 * "New chat with favorite" in the create-button caret menu: a saved favorite
 * (`dashboard.session_favorites`) starts a New chat with its own agent, model,
 * reasoning effort and memory mode, all riding the CREATE call so the first
 * turn already runs on them.
 *
 * Load-bearing assertions:
 *   (1) the row is always there, so the feature can be found: with no favorite
 *       saved its only entry is "Add a favorite…", which opens Settings ▸ Chat ▸
 *       Favorite sessions with a new favorite's form, and with favorites "Manage
 *       favorites…" opens the same page on its list;
 *   (2) on desktop the row is a sub-trigger below the divider, right after
 *       New temporary chat, so New chat and New folder stay the two everyday
 *       rows above it;
 *   (3) a pick creates with the favorite's fields in the create's arguments,
 *       and one that names no memory mode starts on the person's Default
 *       Memory Mode, as a plain New does;
 *   (4) a favorite carries no harness: its model rides the create unchanged
 *       whatever harness is active, as a hand-picked model does.
 *
 * Radix DropdownMenu cannot be opened by mouse in jsdom (needs PointerEvent),
 * so the trigger is activated by keyboard; the phone layout lists the rows
 * inline, which is where the picks are exercised.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import en from '../i18n/locales/en.manual.json'
import { attachReport, consumeChatHandoff, installSoftNavigate, recordError } from '../utils/errorReport'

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

// A mutable box so a test can flip the config between renders.
const cfg = vi.hoisted(() => ({ value: { tagColumnsEnabled: false, confirmCloseSession: false } as Record<string, unknown> }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ createChatSlot: vi.fn(), chatFolders: vi.fn(), dashboardConfig: vi.fn(), kirocrewConfig: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

/* `useIsMobile` resolves its media query at MODULE LOAD, so a matchMedia stub
   installed in this file's body would land after the hoisted import. Mocking the
   hook itself is both deterministic and flippable per test. Default is DESKTOP,
   so the flyout tests below read exactly as they did before the phone branch
   existed. */
const mobile = vi.hoisted(() => ({ value: false }))
// Whether this document is a pane served through the pane relay.
const relayed = vi.hoisted(() => ({ value: false }))
vi.mock('../lib/basePath', async (orig) => ({
  ...(await orig<typeof import('../lib/basePath')>()),
  isRelayedPane: () => relayed.value,
}))
vi.mock('../hooks/useIsMobile', () => ({
  MOBILE_BREAKPOINT: 768,
  useIsMobile: () => mobile.value,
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

const DEFAULT_AGENT = 'kirocrew'
// api.createChatSlot(name, agent, model, mode, memory_mode, title, artifact, folder_id,
//   agent_kind, no_session_folder, app_agent_owner, default_folder, project_from_slot,
//   start_mode_default, project, previous_slot, session_create_item, reasoning_effort)
const ARG_AGENT = 1
const ARG_MODEL = 2
const ARG_MEMORY_MODE = 4
const ARG_AGENT_KIND = 8
const ARG_DEFAULT_FOLDER = 11
const ARG_PROJECT = 14
const ARG_PREVIOUS_SLOT = 15
const ARG_EFFORT = 17

const BOT = { label: '', agent: 'kirocrew-bot', agent_kind: 'member', model: 'm-large', reasoning_effort: 'high', memory_mode: '' }
const TEMPORARY = { label: 'Quick question', agent: 'kirocrew-agent', agent_kind: 'template', model: 'm-small', reasoning_effort: '', memory_mode: 'temporary' }

let lastPath = ''
function LocationProbe() {
  const { pathname, search } = useLocation()
  lastPath = pathname + search
  return null
}

function renderSidebar(favorites: unknown[], { loadFails = false, harness = 'kas', onOpenSlotInNewTab, connecting = false }: { loadFails?: boolean; harness?: string; onOpenSlotInNewTab?: (key: string, opts?: { background?: boolean }) => void; connecting?: boolean } = {}) {
  const store = createTestStore({
    dashboard: {
      // `connecting`: the page has booted and its first socket is still opening.
      status: {}, connected: !connecting, firstSocketPending: connecting, slots: [], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  if (!loadFails) qc.setQueryData(['dashboardConfig'], { session_favorites: favorites })
  qc.setQueryData(['kirocrewConfig'], { agent: { acp_backend: harness } })
  mocks.chatFolders.mockResolvedValue([])
  if (loadFails) mocks.dashboardConfig.mockRejectedValue(new Error('HTTP 500'))
  else mocks.dashboardConfig.mockResolvedValue({ session_favorites: favorites })
  mocks.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: harness } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={[]} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent={DEFAULT_AGENT} installedAgents={[]}
              onOpenSlotInNewTab={onOpenSlotInNewTab}
            />
            <LocationProbe />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { client: qc, store }
}

function openCreateMenu() {
  fireEvent.keyDown(screen.getByLabelText('More create options'), { key: 'Enter' })
}

beforeEach(() => {
  lastPath = ''
  localStorage.clear()
  mobile.value = false
  relayed.value = false
  cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
  mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1' })
})
afterEach(() => vi.clearAllMocks())

describe('create-button caret menu: New chat with favorite', () => {
  it.each([false, true])('with no favorite saved, the row is left out (phone width: %s)', async isMobile => {
    mobile.value = isMobile
    renderSidebar([])
    openCreateMenu()
    // The favorites list is seeded in the query cache, so once the menu is
    // drawn the empty list is already what it renders from.
    expect(await screen.findByTestId('new-temporary-chat')).toBeInTheDocument()
    expect(screen.queryByTestId('new-chat-with-favorite')).toBeNull()
    expect(screen.queryByTestId('new-chat-with-favorite-caption')).toBeNull()
    expect(screen.queryByTestId('manage-session-favorites')).toBeNull()
  })

  it('a favorites read that failed says so with Retry, not as an empty list', async () => {
    mobile.value = true
    renderSidebar([], { loadFails: true })
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-load-error')).toHaveTextContent('Failed to load dashboard config.')
    expect(screen.queryByTestId('manage-session-favorites')).toBeNull()
    const calls = mocks.dashboardConfig.mock.calls.length
    mocks.dashboardConfig.mockResolvedValue({ session_favorites: [BOT] })
    fireEvent.click(screen.getByTestId('retry-session-favorites'))
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toHaveTextContent('kirocrew-bot')
    expect(mocks.dashboardConfig.mock.calls.length).toBeGreaterThan(calls)
    expect(screen.queryByTestId('new-chat-with-favorite-load-error')).toBeNull()
  })

  it.each([
    { layout: 'desktop', isMobile: false },
    { layout: 'phone', isMobile: true },
  ])('keeps cached favorites and Manage alongside the failed refresh and Retry on $layout', async ({ isMobile }) => {
    mobile.value = isMobile
    const { client } = renderSidebar([BOT])
    openCreateMenu()
    if (!isMobile) fireEvent.keyDown(await screen.findByTestId('new-chat-with-favorite'), { key: 'ArrowRight' })
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toHaveTextContent('kirocrew-bot')

    mocks.dashboardConfig.mockRejectedValue(new Error('HTTP 500'))
    await act(() => client.invalidateQueries({ queryKey: ['dashboardConfig'] }))
    const notice = await screen.findByTestId('new-chat-with-favorite-load-error')
    expect(notice).toHaveTextContent('Failed to load dashboard config.')
    expect(screen.getByTestId('new-chat-with-favorite-0')).toHaveTextContent('kirocrew-bot')
    expect(screen.getByRole('menuitem', { name: 'Manage favorites…' })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Ask the agent' })).toHaveAttribute('aria-describedby', notice.id)

    mocks.dashboardConfig.mockResolvedValue({ session_favorites: [TEMPORARY] })
    fireEvent.click(screen.getByRole('menuitem', { name: 'Retry' }))
    expect(await screen.findByText('Quick question')).toBeInTheDocument()
    expect(screen.queryByTestId('new-chat-with-favorite-load-error')).toBeNull()
  })

  it('Ask the agent hands off the failed read\'s own report, not the localized notice', async () => {
    mobile.value = true
    const navigated: string[] = []
    installSoftNavigate(to => { navigated.push(to) })
    onTestFinished(() => installSoftNavigate(null))
    const { client } = renderSidebar([BOT])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toHaveTextContent('kirocrew-bot')

    const report = recordError({ source: 'api', message: 'HTTP 500', status: 500, code: 'favorites_read_failed', endpoint: '/api/dashboard/config' })
    mocks.dashboardConfig.mockRejectedValue(attachReport(new Error('HTTP 500'), report))
    await act(() => client.invalidateQueries({ queryKey: ['dashboardConfig'] }))
    expect(await screen.findByTestId('new-chat-with-favorite-load-error')).toHaveTextContent('Failed to load dashboard config.')
    fireEvent.click(screen.getByRole('menuitem', { name: 'Ask the agent' }))

    expect(navigated).toEqual(['/chat'])
    const staged = consumeChatHandoff() ?? ''
    expect(staged).toContain('favorites_read_failed')
    expect(staged).toContain('/api/dashboard/config')
  })

  it('Manage favorites opens the Settings page on the saved list', async () => {
    mobile.value = true
    renderSidebar([BOT, TEMPORARY])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('manage-session-favorites'))
    await waitFor(() => expect(lastPath).toBe('/settings/chat/favorite-sessions?highlight=chat.favorite-sessions'))
  })

  it('an embedded pane offers no Manage favorites, which would open the full Settings page', async () => {
    mobile.value = true
    window.history.pushState({}, '', '/embed/sessions')
    onTestFinished(() => { window.history.pushState({}, '', '/') })
    renderSidebar([BOT])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toBeInTheDocument()
    expect(screen.queryByTestId('manage-session-favorites')).toBeNull()
  })

  it('a Bot and an agent template of one name read differently: each row names its kind', async () => {
    mobile.value = true
    const AS_TEMPLATE = { ...BOT, agent_kind: 'template' as const }
    renderSidebar([BOT, AS_TEMPLATE])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toHaveTextContent('kirocrew-bot · Bot · m-large')
    expect(screen.getByTestId('new-chat-with-favorite-1')).toHaveTextContent('kirocrew-bot · Agent template · m-large')
  })

  it('sits below the divider, right after New temporary chat, on desktop', async () => {
    renderSidebar([BOT])
    openCreateMenu()
    const trigger = await screen.findByTestId('new-chat-with-favorite')
    expect(trigger).toHaveTextContent('New chat with favorite')
    const items = within(trigger.closest('[role="menu"]') as HTMLElement).getAllByRole('menuitem')
    const names = items.map(el => el.textContent ?? '')
    const at = names.findIndex(n => n.includes('New chat with favorite'))
    expect(names[at - 1]).toContain('New temporary chat')
    expect(names.findIndex(n => n.includes('New folder'))).toBeLessThan(at)
  })

  it("a pick creates with the favorite's agent, model, effort and memory mode", async () => {
    mobile.value = true
    renderSidebar([BOT, TEMPORARY])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-caption')).toHaveTextContent('New chat with favorite')
    fireEvent.click(screen.getByTestId('new-chat-with-favorite-1'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[ARG_AGENT]).toBe('kirocrew-agent')
    expect(call[ARG_AGENT_KIND]).toBe('template')
    expect(call[ARG_MODEL]).toBe('m-small')
    expect(call[ARG_MEMORY_MODE]).toBe('temporary')
    expect(call[ARG_EFFORT]).toBeUndefined()
  })

  it.each([
    { kind: 'a Temporary favorite only once its chat is there', at: 1, atOnce: false },
    { kind: 'a normal favorite as it is sent', at: 0, atOnce: true },
  ])('the message box is taken by $kind', async ({ at, atOnce }) => {
    // Until a private chat is there the box belongs to another chat (see the ephemeral create test).
    mobile.value = true
    const box = document.body.appendChild(document.createElement('textarea'))
    onTestFinished(() => box.remove())
    box.setAttribute('data-composer-input', '')
    const focused = vi.fn()
    box.addEventListener('focus', focused)
    let created = (_: { key: string }) => {}
    mocks.createChatSlot.mockReturnValue(new Promise(resolve => { created = resolve }))
    renderSidebar([BOT, TEMPORARY])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId(`new-chat-with-favorite-${at}`))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    expect(focused.mock.calls.length > 0).toBe(atOnce)
    created({ key: 'chat-new-1' })
    await waitFor(() => expect(focused).toHaveBeenCalled())
  })

  it('Ctrl-click on a favorite opens the new chat as a background tab, as on the New button', async () => {
    mobile.value = true
    const onOpen = vi.fn()
    renderSidebar([BOT], { onOpenSlotInNewTab: onOpen })
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'), { ctrlKey: true })
    await waitFor(() => expect(onOpen).toHaveBeenCalledWith('chat-new-1', { background: true }))
    expect(mocks.createChatSlot.mock.calls[0][ARG_AGENT]).toBe('kirocrew-bot')
  })

  it.each([
    { pick: 'a plain click', choose: (row: HTMLElement) => { fireEvent.click(row) } },
    { pick: 'Enter', choose: (row: HTMLElement) => { fireEvent.keyDown(row, { key: 'Enter' }) } },
  ])('$pick on a favorite opens the new chat in place, with no tab', async ({ choose }) => {
    mobile.value = true
    const onOpen = vi.fn()
    const { store } = renderSidebar([BOT], { onOpenSlotInNewTab: onOpen })
    openCreateMenu()
    choose(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new-1'))
    expect(onOpen).not.toHaveBeenCalled()
  })

  it('while the first socket opens, favorite rows and Manage say connecting, not offline, like New temporary chat', async () => {
    mobile.value = true
    renderSidebar([BOT], { connecting: true })
    openCreateMenu()
    const row = await screen.findByTestId('new-chat-with-favorite-0')
    const connecting = screen.getByTestId('new-temporary-chat').getAttribute('title')
    expect(connecting).toBe(en.app.gateway_connecting)
    expect(row).toHaveAttribute('aria-disabled', 'true')
    expect(row).toHaveAttribute('title', connecting)
    expect(screen.getByTestId('manage-session-favorites')).toHaveAttribute('title', connecting)
    expect(row.getAttribute('aria-label') ?? '').not.toContain('offline')
  })

  describe('a list longer than its box fades at the bottom, since its scrollbar is hidden at rest', () => {
    const proto = HTMLElement.prototype
    const saved = {
      scrollHeight: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
      clientHeight: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
    }
    /** Pixels each favorite row adds past the list box's 240px. */
    let hiddenPerRow = 0
    // A browser's observer reports once when it starts observing a box; the
    // list's observer is kept so a test can deliver that first report, which
    // is what measures a flyout that mounts after the menu opened. Other
    // observers on the page stay silent.
    let listReports: Array<() => void> = []
    class ListObserver {
      constructor(private readonly cb: (entries: ResizeObserverEntry[], observer: unknown) => void) {}
      observe(el: Element) {
        if ((el as HTMLElement).dataset.testid === 'new-chat-with-favorite-list') listReports.push(() => { this.cb([], this) })
      }
      unobserve() {}
      disconnect() {}
    }
    const reportListSize = () => { act(() => { for (const report of listReports) report() }) }
    beforeEach(() => {
      hiddenPerRow = 0
      listReports = []
      vi.stubGlobal('ResizeObserver', ListObserver)
      Object.defineProperty(proto, 'clientHeight', { configurable: true, get() { return 240 } })
      Object.defineProperty(proto, 'scrollHeight', {
        configurable: true,
        get(this: HTMLElement) {
          if (this.dataset.testid !== 'new-chat-with-favorite-list') return 240
          return 240 + hiddenPerRow * this.querySelectorAll('[role="menuitem"]').length
        },
      })
    })
    afterEach(() => {
      vi.unstubAllGlobals()
      for (const [k, d] of Object.entries(saved)) {
        if (d) Object.defineProperty(proto, k, d)
        else delete (proto as unknown as Record<string, unknown>)[k]
      }
    })
    const MASK = '[mask-image:linear-gradient(to_bottom'

    it.each([
      { layout: 'desktop', isMobile: false },
      { layout: 'phone', isMobile: true },
    ])('on $layout, rows past the fold fade the list, never Manage', async ({ isMobile }) => {
      mobile.value = isMobile
      hiddenPerRow = 40
      renderSidebar([BOT, TEMPORARY])
      openCreateMenu()
      if (!isMobile) fireEvent.keyDown(await screen.findByTestId('new-chat-with-favorite'), { key: 'ArrowRight' })
      const list = await screen.findByTestId('new-chat-with-favorite-list')
      reportListSize()
      await waitFor(() => expect(list.className).toContain(MASK))
      expect(list).not.toContainElement(screen.getByTestId('manage-session-favorites'))
    })

    it('a list that fits draws no fade', async () => {
      mobile.value = true
      renderSidebar([BOT, TEMPORARY])
      openCreateMenu()
      const list = await screen.findByTestId('new-chat-with-favorite-list')
      expect(within(list).getAllByRole('menuitem')).toHaveLength(2)
      reportListSize()
      expect(list.className).not.toContain(MASK)
    })
  })

  it.each(['temporary', 'incognito', 'persistent'])('a favorite with no memory mode starts on the Default Memory Mode (%s)', async (defaultMode) => {
    mobile.value = true
    renderSidebar([BOT])
    // The create reads the default itself, as a plain New does.
    mocks.dashboardConfig.mockResolvedValue({ session_favorites: [BOT], default_memory_mode: defaultMode })
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    expect(mocks.createChatSlot.mock.calls[0][ARG_MEMORY_MODE]).toBe(defaultMode)
  })

  it('a favorite with no memory mode starts Temporary when the default cannot be read', async () => {
    mobile.value = true
    renderSidebar([BOT])
    mocks.dashboardConfig.mockRejectedValue(new Error('HTTP 500'))
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    expect(mocks.createChatSlot.mock.calls[0][ARG_MEMORY_MODE]).toBe('temporary')
  })

  it("a favorite's own Temporary wins over a persistent default", async () => {
    mobile.value = true
    renderSidebar([TEMPORARY])
    mocks.dashboardConfig.mockResolvedValue({ session_favorites: [TEMPORARY], default_memory_mode: 'persistent' })
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    expect(mocks.createChatSlot.mock.calls[0][ARG_MEMORY_MODE]).toBe('temporary')
  })

  it('a favorite with an effort sends it on the create', async () => {
    mobile.value = true
    renderSidebar([BOT])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[ARG_AGENT]).toBe('kirocrew-bot')
    expect(call[ARG_AGENT_KIND]).toBe('member')
    expect(call[ARG_EFFORT]).toBe('high')
  })

  // An agent template its project's own spec defines runs only there, so the
  // favorite's project rides the create and replaces the plain-New placement.
  it("a favorite with a project creates in it, not in the default folder or the previous chat's project", async () => {
    mobile.value = true
    renderSidebar([{ ...TEMPORARY, agent: 'local-agent', project: '/work/repo' }])
    openCreateMenu()
    fireEvent.click(await screen.findByTestId('new-chat-with-favorite-0'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[ARG_AGENT]).toBe('local-agent')
    expect(call[ARG_AGENT_KIND]).toBe('template')
    expect(call[ARG_PROJECT]).toBe('/work/repo')
    expect(call[ARG_DEFAULT_FOLDER]).toBe(false)
    expect(call[ARG_PREVIOUS_SLOT]).toBeUndefined()
  })

  it.each([false, true])('a relayed pane omits create and manage favorites (mobile=%s)', async isMobile => {
    mobile.value = isMobile
    relayed.value = true
    renderSidebar([{ ...TEMPORARY, agent: 'local-agent', project: '/work/repo' }, BOT])
    openCreateMenu()
    expect(await screen.findByTestId('new-temporary-chat')).toBeInTheDocument()
    expect(screen.queryByText('New chat with favorite')).toBeNull()
    expect(screen.queryByTestId('new-chat-with-favorite-0')).toBeNull()
    expect(screen.queryByTestId('manage-session-favorites')).toBeNull()
  })

  it('two unlabelled favorites in checkouts of one folder name each show the whole path', async () => {
    mobile.value = true
    const LOCAL = { ...BOT, label: '', agent: 'local-agent', agent_kind: 'template' }
    renderSidebar([{ ...LOCAL, project: '/work/client-a/service' }, { ...LOCAL, project: '/work/client-b/service' }])
    openCreateMenu()
    expect(await screen.findByTestId('new-chat-with-favorite-0')).toHaveTextContent('/work/client-a/service')
    expect(screen.getByTestId('new-chat-with-favorite-1')).toHaveTextContent('/work/client-b/service')
  })

  it('shows a label and, under it, what the favorite starts', async () => {
    mobile.value = true
    renderSidebar([TEMPORARY])
    openCreateMenu()
    const row = await screen.findByTestId('new-chat-with-favorite-0')
    expect(row).toHaveTextContent('Quick question')
    expect(row).toHaveTextContent('kirocrew-agent · m-small · Temporary')
  })

  it('two unlabelled favorites that differ only in effort and memory mode read differently in the flyout', async () => {
    const LOW = { ...BOT, reasoning_effort: 'low', memory_mode: '' as const }
    const HIGH_INCOGNITO = { ...BOT, reasoning_effort: 'high', memory_mode: 'incognito' as const }
    renderSidebar([LOW, HIGH_INCOGNITO])
    openCreateMenu()
    fireEvent.keyDown(await screen.findByTestId('new-chat-with-favorite'), { key: 'ArrowRight' })
    const rows = [await screen.findByTestId('new-chat-with-favorite-0'), screen.getByTestId('new-chat-with-favorite-1')]
    // What they start on the first line, how they run on its own second line,
    // and neither line cut off.
    for (const row of rows) expect(within(row).getByText('kirocrew-bot · m-large')).toBeInTheDocument()
    expect(within(rows[0]).getByText('Low')).toBeInTheDocument()
    expect(within(rows[1]).getByText('High · Incognito')).toBeInTheDocument()
    for (const row of rows) expect(row.querySelector('.truncate')).toBeNull()
  })

  it.each(['kas', 'claude'])("a favorite's model rides the create unchanged while the %s harness is active", async (harness) => {
    mobile.value = true
    renderSidebar([BOT], { harness })
    openCreateMenu()
    const row = await screen.findByTestId('new-chat-with-favorite-0')
    expect(row).not.toHaveAttribute('data-disabled')
    fireEvent.click(row)
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalledTimes(1))
    expect(mocks.createChatSlot.mock.calls[0][ARG_MODEL]).toBe('m-large')
  })
})
