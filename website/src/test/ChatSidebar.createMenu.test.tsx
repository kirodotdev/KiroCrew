/**
 * The split create-button's caret menu must list the ORDINARY chat, not only
 * the alternative ways to create one.
 *
 * Two load-bearing assertions:
 *   (1) "New chat" renders in the menu — a menu that offers only the other
 *       create entries reads as if the caret could not make a plain chat at all;
 *   (2) it creates a PLAIN chat: the mode it sends is the default surface ('').
 *
 * Radix DropdownMenu cannot be opened by mouse in jsdom (needs PointerEvent),
 * so the trigger is activated by keyboard — the path jsdom does handle.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import chatReducer from '../store/chatSlice'
import { updateSlot } from '../store/dashboardSlice'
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

// A mutable box so a test can flip the config between renders.
const cfg = vi.hoisted(() => ({ value: { tagColumnsEnabled: false, confirmCloseSession: false } as Record<string, unknown> }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({
  createChatSlot: vi.fn(), listInstances: vi.fn(), chatFolders: vi.fn(),
  instancesCapabilities: vi.fn(), crewPeerPost: vi.fn(), dashboardConfig: vi.fn(),
  listApps: vi.fn(), prepareAppSession: vi.fn(), chatSlotProject: vi.fn(),
  chatSlotAgent: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

const mobileViewport = { value: false }

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    // A phone or a desktop with no fold: the fold query never matches.
    get matches() { return q.includes('viewport-segments') ? false : mobileViewport.value }, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import {
  consumeChatHandoff,
  installSoftNavigate,
  __resetErrorJournalForTests,
  __resetNavSeamForTests,
} from '../utils/errorReport'
// Not mocked: the gate reads real localStorage, so the fixture that turns crew
// on is the same write the Settings > Developer > Feature Previews toggle performs.
import { PREVIEW_REMOTE_CREW_CHAT } from '../utils/previewFlags'
import enManual from '../i18n/locales/en.manual.json'
import { openCrewWindow, closeCrewWindow } from '../pages/chat/crew-window/crewWindowStore'
import { setCrewModeCatalog } from '../lib/crewMode'
import { applyLockedControls, LOCKED_FEATURE_PREVIEWS } from '../utils/editionLocks'
import en from '../i18n/locales/en.json'

function renderSidebar(opts: { warm?: Record<string, unknown>; defaultAgent?: string; onOpenPeerSession?: (id: string, key: string) => void; connected?: boolean; firstSocketPending?: boolean; folders?: ChatFolder[]; apps?: unknown[] } = {}) {
  const store = createTestStore({
    dashboard: {
      // The creators are gateway-gated, so a case asserting a create reaches the
      // server needs a live gateway; the offline cases pass `connected: false`.
      status: {}, connected: opts.connected ?? true, firstSocketPending: opts.firstSocketPending ?? false, slots: [], approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    // The slice's full initial state: the notice reads the open chat's messages, and a
    // case that creates a second chat switches away from the first one.
    chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot: null },
    // Omitted entirely unless a test asks for a connected peer, which is also
    // the shape every other sidebar harness renders under — the sidebar's read
    // of the instances slice has to stay guarded.
    ...(opts.warm ? { instances: { warm: opts.warm } as unknown as RootState['instances'] } : {}),
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  // Seeded AND mocked: the ['chat-folders'] query refetches on mount, so a seed
  // alone is replaced by the Proxy's default [] mid-test.
  mocks.chatFolders.mockResolvedValue(opts.folders ?? [])
  qc.setQueryData(['chat-folders'], opts.folders ?? [])
  mocks.listApps.mockResolvedValue(opts.apps ?? [])
  qc.setQueryData(['apps'], opts.apps ?? [])
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={[]} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent={opts.defaultAgent ?? ''} installedAgents={[]}
              onOpenPeerSession={opts.onOpenPeerSession}
              />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { ...view, qc, store }
}

function openCreateMenu() {
  const caret = screen.getByLabelText('More create options')
  fireEvent.keyDown(caret, { key: 'Enter' })
}

/** Reach a menu ROW by role, never by text.
 *
 *  The split button's main segment carries its own "New" label and a title of
 *  "New chat", so a text query is one relabel away from matching the header as
 *  well as this row. The role scopes the query to the menu, and the
 *  accessible name is the row's own label — the leading lucide icon
 *  contributes no text. */
function findCreateMenuItem(label: string | RegExp) {
  return screen.findByRole('menuitem', { name: label })
}

/** Move focus onto a menu row inside act(): Radix flips the row's highlight
 *  state on focus and blur, so a bare `.focus()` lands after the last barrier. */
function focusRow(row: HTMLElement) {
  act(() => { row.focus() })
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  mobileViewport.value = false
  __resetErrorJournalForTests()
  __resetNavSeamForTests()
  installSoftNavigate(() => {})
  cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false }
  // Reset first: a test's one-shot or rejected answer must not reach the next test.
  mocks.createChatSlot.mockReset()
  mocks.chatSlotAgent.mockReset()
  mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1' })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent' })
  mocks.crewPeerPost.mockResolvedValue({ key: 'peer-new-1' })
  mocks.listInstances.mockResolvedValue({
    active: true, warm_set_cap: 5, sso: {},
    instances: [{ id: 'i-nobita', name: 'nobita' }, { id: 'i-gian', name: 'gian' }],
  })
})
afterEach(() => {
  mobileViewport.value = false
  __resetNavSeamForTests()
  vi.clearAllMocks()
})

describe('create-button caret menu', () => {
  const workspaceApp = (enabled: boolean, name = 'ws') => ({
    name, enabled,
    manifest: { contributes: { sessionCreateItems: [{ id: 'new-workspace', label: `New ${name} session`, endpoint: `/api/apps/${name}/create` }] } },
  })

  it('lists an enabled app\'s session row with its app named, and creates on its project', async () => {
    mocks.prepareAppSession.mockResolvedValue({ project_dir: '/mnt/ws' })
    renderSidebar({ apps: [workspaceApp(true), workspaceApp(false, 'off')] })
    openCreateMenu()
    const row = await findCreateMenuItem(/New ws session/)
    expect(row.textContent).toContain('ws')
    expect(screen.queryByRole('menuitem', { name: /New off session/ })).toBeNull()
    fireEvent.click(row)
    await waitFor(() => expect(mocks.createChatSlot.mock.calls.at(-1)?.[14]).toBe('/mnt/ws'))
    // The row it was dispatched from rides last, so the server can name the app's title notice.
    expect(mocks.createChatSlot.mock.calls.at(-1)?.[16]).toEqual({ app: 'ws', id: 'new-workspace' })
    expect(mocks.chatSlotProject).not.toHaveBeenCalled()
    expect(mocks.prepareAppSession).toHaveBeenCalledWith(expect.objectContaining({ app: 'ws', endpoint: '/api/apps/ws/create' }))
  })

  it('creates no session when the app answers without a project', async () => {
    mocks.prepareAppSession.mockResolvedValue({})
    renderSidebar({ apps: [workspaceApp(true)] })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(/New ws session/))
    expect(await screen.findByTestId('new-chat-error')).toBeTruthy()
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it('lists "New chat" in the caret menu', async () => {
    renderSidebar()
    openCreateMenu()
    expect(await findCreateMenuItem('New chat')).toBeTruthy()
  })

  it('offers importing a session from a file among the create entries', async () => {
    // Import creates a session, so it is reachable without first opening the
    // ⋯ menu of some unrelated session.
    renderSidebar()
    openCreateMenu()
    expect(await findCreateMenuItem(/import a session from a file/i)).toBeTruthy()
  })

  it('leaves the plain entries single-line', async () => {
    // "New chat" / "New folder" need no gloss; only the private modes, which
    // say what they do with memory, carry one.
    renderSidebar()
    openCreateMenu()
    await findCreateMenuItem('New chat')
    // Assert on the menu ITEM, not the text node: the label is a bare child of
    // the menu container, so parentElement there is the whole menu and would
    // sweep in every sibling's copy.
    for (const label of ['New chat', 'New folder']) {
      const item = screen.getByRole('menuitem', { name: label })
      expect(item.textContent?.trim()).toBe(label)
    }
  })

  it('orders the rows: the two everyday creates, a rule, then the other kinds of session', async () => {
    // New chat and New folder first (the two things people make all day), one
    // separator, then the private modes and import. No folders or favorites
    // are seeded and no peer is warm, so these six are the whole menu (New
    // chat with favorite, like New chat in folder, waits for one to exist).
    renderSidebar()
    openCreateMenu()
    await findCreateMenuItem('New chat')
    const menu = screen.getByRole('menu')
    const rows = Array.from(menu.querySelectorAll('[role="menuitem"], [role="separator"]'))
      .map(el => el.getAttribute('role') === 'separator' ? '---' : el.getAttribute('data-testid') ?? el.textContent?.trim())
    expect(rows).toEqual([
      'new-plain-chat',
      'new-folder',
      '---',
      'new-incognito-chat',
      'new-temporary-chat',
      expect.stringMatching(/import a session from a file/i),
    ])
  })

  it('"New chat" creates a plain session', async () => {
    renderSidebar()
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem('New chat'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    // `mode` is the FOURTH positional argument of createChatSlot.
    expect(mocks.createChatSlot.mock.calls.at(-1)?.[3]).toBe('')
    // No Sessions New row was picked, so none is named.
    expect(mocks.createChatSlot.mock.calls.at(-1)?.[16]).toBeUndefined()
  })

  // The Mates door is gone from this menu: every row here creates something and
  // is named "New …"; a row that navigated instead read as an unnamed create
  // action on every open. Mates is reached from the rail. The retired Crew Mode
  // ingress stays gone too.
  it('offers no Mates door and no Crew Mode ingress among the create entries', async () => {
    // Asserted on a plain `localStorage.clear()` (the beforeEach): a fresh install.
    renderSidebar()
    openCreateMenu()
    // Anchor on a sibling entry first: an empty query below would also pass if
    // the menu simply failed to open.
    await findCreateMenuItem('New chat')
    expect(screen.queryByTestId('open-crew-members')).toBeNull()
    expect(screen.queryByRole('menuitem', { name: /^Mates\b/ })).toBeNull()
    expect(screen.queryByText(/Opens the Bots page/)).toBeNull()
    expect(screen.queryByText(/Opens Settings first/)).toBeNull()
    expect(screen.queryByTestId('new-crew-chat')).toBeNull()
    expect(screen.queryByText('New Crew Mode chat')).toBeNull()
    expect(screen.queryByTestId('crew-experimental-tag')).toBeNull()
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  // "New chat on crew" — creating a session that runs on a connected peer. The
  // row mirrors "New chat in folder": a dynamic list behind one submenu. It is
  // preview-gated on its own flag, so both conditions have to
  // hold: a warm peer AND the opt-in.
  it('offers no crew entry when no peer holds a live tunnel', async () => {
    // Absent, not disabled. A disabled row on a single-machine install
    // advertises a capability that install may never have, and every existing
    // sidebar harness renders with no instances slice at all — so this is also
    // the shape that proves the slice read stays guarded.
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    renderSidebar()
    openCreateMenu()
    await findCreateMenuItem('New chat')
    expect(screen.queryByTestId('new-chat-on-crew')).toBeNull()
    expect(screen.queryByText('New chat on crew')).toBeNull()
  })

  it('offers no crew entry on a fresh install even with a peer connected', async () => {
    // The gate is the point: a connected crew alone must not surface the entry,
    // because the landing is what is unfinished. Anchored on a sibling entry so
    // an empty query cannot pass on a menu that simply failed to open.
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()
    await findCreateMenuItem('New chat')
    expect(screen.queryByTestId('new-chat-on-crew')).toBeNull()
  })

  it('lists each connected crew and creates the session on the one picked', async () => {
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()
    // The trigger names the action; the crew names live one level down, so a
    // second connected peer never lengthens the top-level menu.
    const trigger = await screen.findByTestId('new-chat-on-crew')
    expect(trigger.textContent).toContain('New chat on crew')
    fireEvent.keyDown(trigger, { key: 'ArrowRight' })

    // Only the WARM peer is offered: `listInstances` also returns gian, which
    // holds no tunnel, and a row for it would fail the moment it was clicked.
    const row = await screen.findByTestId('new-chat-on-crew-i-nobita')
    expect(row.textContent).toContain('nobita')
    expect(screen.queryByTestId('new-chat-on-crew-i-gian')).toBeNull()

    fireEvent.click(row)
    // The session is minted ON the peer through the proxy, with this machine's
    // privacy default, and opens as a window. Nothing is created locally.
    await waitFor(() =>
      expect(mocks.crewPeerPost).toHaveBeenCalledWith('i-nobita', 'api/chat/slots', { memory_mode: 'persistent' }))
    await waitFor(() =>
      expect(JSON.parse(sessionStorage.getItem('kirocrew.crewWindow') || 'null')).toEqual({ instanceId: 'i-nobita', key: 'peer-new-1' }))
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it('hands a new crew session to a host with no chat pane of its own', async () => {
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    const onOpenPeerSession = vi.fn()
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } }, onOpenPeerSession })
    openCreateMenu()
    fireEvent.keyDown(await screen.findByTestId('new-chat-on-crew'), { key: 'ArrowRight' })
    fireEvent.click(await screen.findByTestId('new-chat-on-crew-i-nobita'))
    await waitFor(() => expect(onOpenPeerSession).toHaveBeenCalledWith('i-nobita', 'peer-new-1'))
    expect(sessionStorage.getItem('kirocrew.crewWindow') || null).toBeNull()
  })

  it('does not yank the view onto the new crew session when the user moved meanwhile', async () => {
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    let finish: (v: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise(r => { finish = r }))
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()
    fireEvent.keyDown(await screen.findByTestId('new-chat-on-crew'), { key: 'ArrowRight' })
    fireEvent.click(await screen.findByTestId('new-chat-on-crew-i-nobita'))
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalled())
    // The user opens another crew session while the create is in flight.
    act(() => { openCrewWindow({ instanceId: 'i-other', key: 'elsewhere' }) })
    await act(async () => { finish({ key: 'peer-new-1' }) })
    expect(JSON.parse(sessionStorage.getItem('kirocrew.crewWindow') || 'null')).toEqual({ instanceId: 'i-other', key: 'elsewhere' })
    act(() => { closeCrewWindow() })
  })

  it('refuses a crew create across a version mismatch before minting anything', async () => {
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    mocks.instancesCapabilities.mockResolvedValue({ version_match: false, version: '0.6.0', local_version: '0.9.0' })
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()
    fireEvent.keyDown(await screen.findByTestId('new-chat-on-crew'), { key: 'ArrowRight' })
    fireEvent.click(await screen.findByTestId('new-chat-on-crew-i-nobita'))
    const alert = await screen.findByTestId('new-chat-on-crew-error')
    expect(alert.textContent).toContain('0.6.0')
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it.each([
    ['desktop', 'Enter', false, '{Enter}'],
    ['desktop', 'Space', false, ' '],
    ['mobile', 'Enter', true, '{Enter}'],
    ['mobile', 'Space', true, ' '],
  ])('keeps the crew row action in %s and stages its failure with %s', async (_surface, _label, mobile, key) => {
    const user = userEvent.setup()
    mobileViewport.value = mobile
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    mocks.crewPeerPost.mockRejectedValue(new Error('peer version mismatch'))
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()

    if (!mobile) {
      const trigger = await screen.findByTestId('new-chat-on-crew')
      fireEvent.keyDown(trigger, { key: 'ArrowRight' })
    }
    let row = await screen.findByTestId('new-chat-on-crew-i-nobita')
    focusRow(row)
    await user.keyboard('{Enter}')
    const alert = await screen.findByTestId('new-chat-on-crew-error')
    expect(mocks.crewPeerPost).toHaveBeenCalledTimes(1)

    row = await screen.findByTestId('new-chat-on-crew-i-nobita')
    focusRow(row)
    await user.keyboard('{Enter}')
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalledTimes(2))
    await screen.findByTestId('new-chat-on-crew-error')

    row = await screen.findByTestId('new-chat-on-crew-i-nobita')
    focusRow(row)
    await user.keyboard('{ArrowDown}')
    const handoff = screen.getByRole('menuitem', { name: /^Ask the agent$/i })
    expect(handoff).toHaveFocus()
    expect(handoff).toHaveAttribute('aria-describedby', alert.id)
    await user.keyboard(key)

    expect(consumeChatHandoff()).toContain('peer version mismatch')
    expect(mocks.crewPeerPost).toHaveBeenCalledTimes(2)
  })

  it('sends no agent with a crew create even when this machine has a default', async () => {
    // `defaultAgent` names a crew from THIS machine's roster, where the peer's
    // name means nothing (or a different crew). The peer applies its own.
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } }, defaultAgent: 'planner' })
    openCreateMenu()
    const trigger = await screen.findByTestId('new-chat-on-crew')
    fireEvent.keyDown(trigger, { key: 'ArrowRight' })
    fireEvent.click(await screen.findByTestId('new-chat-on-crew-i-nobita'))

    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalled())
    expect(JSON.stringify(mocks.crewPeerPost.mock.calls.at(-1))).not.toContain('planner')
  })

  it('sends no agent on an ordinary local create either', async () => {
    // `defaultAgent` is the roster's default CREWMATE alias. A session created
    // without picking a crewmate runs the default custom agent (a template),
    // which the server stamps, so the local entry carries no agent at all.
    renderSidebar({ defaultAgent: 'planner' })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem('New chat'))
    await waitFor(() => expect(mocks.createChatSlot).toHaveBeenCalled())
    expect(mocks.createChatSlot.mock.calls.at(-1)?.[1]).toBeUndefined()
  })

  // A crew create takes seconds (a version read, then the peer's own create),
  // so the picked row must show the pending window: a spinner and a label naming
  // the crew, both gone once the create settles either way.
  it.each([
    ['succeeds', true],
    ['fails', false],
  ])('shows a pending crew create until it %s', async (_outcome, ok) => {
    let settle: (v: unknown) => void = () => {}
    let fail: (e: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise((resolve, reject) => { settle = resolve; fail = reject }))
    localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
    renderSidebar({ warm: { 'i-nobita': { local_port: 7879, token: 't' } } })
    openCreateMenu()
    fireEvent.keyDown(await screen.findByTestId('new-chat-on-crew'), { key: 'ArrowRight' })
    // Wait for the crew NAME, not the id fallback: the pending label reads it.
    await waitFor(() => expect(screen.getByTestId('new-chat-on-crew-i-nobita').textContent).toContain('nobita'))
    expect(screen.queryByTestId('new-chat-on-crew-spinner-i-nobita')).toBeNull()
    const pendingText = enManual.pages.chatSidebar.creating_on_crew.replace('{{name}}', 'nobita')

    fireEvent.click(screen.getByTestId('new-chat-on-crew-i-nobita'))
    await screen.findByTestId('new-chat-on-crew-spinner-i-nobita')
    expect(screen.getByTestId('new-chat-on-crew-i-nobita').textContent?.trim()).toBe(pendingText)
    expect(screen.getByTestId('new-chat-on-crew-i-nobita')).toHaveAttribute('aria-busy', 'true')
    // Not disabled (so not faded): it is the progress cue. A second pick is
    // refused by the guard, not by the disabled state.
    expect(screen.getByTestId('new-chat-on-crew-i-nobita')).not.toHaveAttribute('data-disabled')
    fireEvent.click(screen.getByTestId('new-chat-on-crew-i-nobita'))
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalledTimes(1))

    if (ok) settle({ key: 'peer-new-1' })
    else fail(new Error('peer version mismatch'))
    await waitFor(() => expect(screen.queryByTestId('new-chat-on-crew-spinner-i-nobita')).toBeNull())
    expect(screen.queryByText(pendingText)).toBeNull()
    if (!ok) expect(await screen.findByTestId('new-chat-on-crew-error')).toBeTruthy()
  })
})

// The row that makes, in one click, the chat type a plain New does not
// (`dashboard.new_chat_crew_mode`). Conductor mode is an agent switch to the
// conductor after a plain create, so the wire proof is the create plus whether
// a switch to the conductor follows it.
describe('the other chat type in the New menu', () => {
  // A row's accessible name is its label alone, never its tip glyph's name.
  const CONDUCTOR_ROW = en.pages.chatSidebar.new_conductor_mode_chat
  const PLAIN_ROW = en.pages.chatSidebar.new_plain_chat
  const TIP = en.pages.chatSidebar.new_chat_conductor_mode_tip
  const HINT = en.pages.chatSidebar.new_conductor_mode_chat_hint
  /** A gateway that runs conductor mode on `kirocrew-conductor`, `kirocrew` the default. */
  function gatewayRunsConductor(defaultAgent = 'kirocrew') {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'], defaultAgent)
  }
  function newChats(crewDefault: boolean, memoryMode = 'persistent') {
    mocks.dashboardConfig.mockResolvedValue({ default_memory_mode: memoryMode, new_chat_crew_mode: crewDefault })
  }
  const switchedToConductor = () => mocks.chatSlotAgent.mock.calls.some(c => c[1] === 'kirocrew-conductor' && c[2] === 'template')
  /** Every create has run its `onSuccess`: TanStack marks a mutation
   *  `success` only after its options' `onSuccess` has returned. */
  const createsSettled = (qc: QueryClient) => waitFor(() => {
    const all = qc.getMutationCache().getAll()
    expect(all.length).toBeGreaterThan(0)
    expect(all.every(m => m.state.status === 'success')).toBe(true)
  })

  beforeEach(() => {
    gatewayRunsConductor()
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew', agent_kind: 'template', memory_mode: 'persistent' })
    mocks.chatSlotAgent.mockResolvedValue({ ok: true, agent: 'kirocrew-conductor', agent_kind: 'template', workspace: 'default' })
  })

  it.each([
    ['plain', false, CONDUCTOR_ROW, true],
    ['conductor mode', true, PLAIN_ROW, false],
  ])('with New chats starting %s, the row names and makes the other type', async (_default, crewDefault, label, conductor) => {
    newChats(crewDefault)
    const { qc, store } = renderSidebar()
    openCreateMenu()
    const row = await findCreateMenuItem(label)
    expect(row.getAttribute('data-chat-type')).toBe(conductor ? 'conductor' : 'plain')
    // The label names the type. What conductor mode does is the row's InfoTip;
    // the lock stays visible as the conductor row's hint line, and a plain row
    // has none. Hint and tip are the row's description, since a menu keeps Tab
    // from reaching the tip's glyph. The icon names the type (the conductor mode
    // bolt, or the bolt struck out), never New chat's plus.
    expect(row).toHaveAccessibleName(label)
    if (conductor) {
      expect(within(row).getByTestId('new-inverse-chat-hint').textContent).toBe(HINT)
      expect(row).toHaveAccessibleDescription(`${HINT} ${TIP}`)
    } else {
      expect(screen.queryByTestId('new-inverse-chat-hint')).toBeNull()
      expect(row).toHaveAccessibleDescription(TIP)
    }
    expect(within(row).getByRole('button', { name: 'More information' })).toHaveAttribute('title', TIP)
    expect(row.querySelector(conductor ? 'svg.lucide-zap' : 'svg.lucide-zap-off')).not.toBeNull()
    expect(row.querySelector('svg.lucide-message-square-plus')).toBeNull()
    expect(screen.getByTestId('new-plain-chat').querySelector('svg.lucide-message-square-plus')).not.toBeNull()
    // Right under New chat, before New folder.
    const ids = Array.from(screen.getByRole('menu').querySelectorAll('[role="menuitem"]')).map(el => el.getAttribute('data-testid'))
    expect(ids.slice(0, 3)).toEqual(['new-plain-chat', 'new-inverse-chat', 'new-folder'])
    fireEvent.click(row)
    // The switch to the conductor runs inside the create, before the chat opens,
    // so once it is the active chat every request the create makes has been made.
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new-1'))
    expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
    // The person's own New chat: their start mode, default folder, no agent.
    const call = mocks.createChatSlot.mock.calls[0]
    expect(call[1]).toBeUndefined()
    expect(call[11]).toBe(true)
    expect(call[13]).toBe(true)
    expect(switchedToConductor()).toBe(conductor)
    // The could-not-start notices are decided in the create's onSuccess.
    await createsSettled(qc)
    expect(screen.queryByTestId('new-chat-error')).toBeNull()
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
  })

  it('a click on the row\'s tip glyph shows the tip and makes no chat', async () => {
    newChats(false)
    renderSidebar()
    openCreateMenu()
    const row = await findCreateMenuItem(CONDUCTOR_ROW)
    fireEvent.click(within(row).getByRole('button', { name: 'More information' }))
    expect(screen.getByRole('tooltip').textContent).toBe(TIP)
    // Radix closes a menu on a pick, so a menu still open is the glyph's click
    // stopping short of the row.
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it.each([
    [false, false],
    [true, true],
  ])('+ New still makes the default type (conductor mode default %s)', async (crewDefault, conductor) => {
    newChats(crewDefault)
    const { store } = renderSidebar()
    fireEvent.click(screen.getByRole('button', { name: 'New chat session' }))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new-1'))
    expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
    expect(switchedToConductor()).toBe(conductor)
  })

  it('relabels the open menu when the default changes, and makes what it names', async () => {
    newChats(false)
    const { qc, store } = renderSidebar()
    openCreateMenu()
    await findCreateMenuItem(CONDUCTOR_ROW)
    act(() => { qc.setQueryData(['dashboardConfig'], { default_memory_mode: 'persistent', new_chat_crew_mode: true }) })
    const row = await findCreateMenuItem(PLAIN_ROW)
    expect(screen.queryByRole('menuitem', { name: CONDUCTOR_ROW })).toBeNull()
    fireEvent.click(row)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-new-1'))
    expect(switchedToConductor()).toBe(false)
  })

  it('says so when conductor mode could not start, and keeps the plain chat', async () => {
    newChats(false)
    mocks.chatSlotAgent.mockRejectedValue(new Error('refused'))
    renderSidebar()
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(CONDUCTOR_ROW))
    const notice = await screen.findByTestId('new-chat-error')
    expect(notice.textContent).toContain(enManual.pages.chatPage.conductor_link_not_started)
    expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
  })

  it('says so in a neutral notice when the plain row\'s chat runs a conductor anyway (a default folder pinned to one)', async () => {
    newChats(true)
    // The server applies the default folder's agent pin to a create that names no agent.
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew-conductor', agent_kind: 'template', memory_mode: 'persistent' })
    const { qc } = renderSidebar()
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(PLAIN_ROW))
    // Nothing failed, so it is a status, not an alert. It names the composer's
    // chip that makes the chat plain.
    const notice = await screen.findByTestId('new-chat-notice')
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice.textContent).toContain(en.pages.chatSidebar.new_plain_chat_not_started)
    await createsSettled(qc)
    expect(screen.queryByTestId('new-chat-error')).toBeNull()
    expect(mocks.createChatSlot).toHaveBeenCalledTimes(1)
    expect(switchedToConductor()).toBe(false)
  })

  it('the notice offers no switch of its own: its only button closes it, and closing it sends nothing', async () => {
    newChats(true)
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew-conductor', agent_kind: 'template', memory_mode: 'persistent' })
    renderSidebar({ defaultAgent: 'kirocrew' })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(PLAIN_ROW))
    const notice = await screen.findByTestId('new-chat-notice')
    // The composer's Conductor mode chip is the one control that turns it off.
    const buttons = within(notice).getAllByRole('button')
    expect(buttons.map(b => b.getAttribute('aria-label'))).toEqual([enManual.components.errorNotice.dismiss])
    fireEvent.click(buttons[0])
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
    expect(mocks.chatSlotAgent).not.toHaveBeenCalled()
  })

  it('the notice shows only while its chat is the one open', async () => {
    newChats(true)
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew-conductor', agent_kind: 'template', memory_mode: 'persistent' })
    const { store } = renderSidebar({ defaultAgent: 'kirocrew' })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(PLAIN_ROW))
    await screen.findByTestId('new-chat-notice')
    act(() => { store.dispatch({ type: 'chat/setActiveSlot', payload: 'other-chat' }) })
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
    act(() => { store.dispatch({ type: 'chat/setActiveSlot', payload: 'chat-new-1' }) })
    expect(screen.getByTestId('new-chat-notice')).toBeTruthy()
  })

  it('the notice goes once its chat has its first message or a running turn, when the chip can no longer turn it off', async () => {
    newChats(true)
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew-conductor', agent_kind: 'template', memory_mode: 'persistent' })
    const { store } = renderSidebar({ defaultAgent: 'kirocrew' })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(PLAIN_ROW))
    await screen.findByTestId('new-chat-notice')
    // A running turn locks it too: the gateway switches no chat mid-turn.
    act(() => { store.dispatch(updateSlot({ key: 'chat-new-1', running: true })) })
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
    act(() => { store.dispatch(updateSlot({ key: 'chat-new-1', running: false })) })
    expect(screen.getByTestId('new-chat-notice')).toBeTruthy()
    act(() => { store.dispatch({ type: 'chat/appendMessage', payload: { role: 'user', content: 'first message' } }) })
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
  })

  it('the notice goes once the chip has turned conductor mode off, since pressing it again would turn it back on', async () => {
    newChats(true)
    mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1', agent: 'kirocrew-conductor', agent_kind: 'template', memory_mode: 'persistent' })
    const { store } = renderSidebar({ defaultAgent: 'kirocrew' })
    openCreateMenu()
    fireEvent.click(await findCreateMenuItem(PLAIN_ROW))
    await screen.findByTestId('new-chat-notice')
    act(() => { store.dispatch(updateSlot({ key: 'chat-new-1', agent: 'kirocrew', agent_kind: 'template' })) })
    expect(screen.queryByTestId('new-chat-notice')).toBeNull()
  })

  it.each([
    ['the build has no conductor mode', () => { applyLockedControls([LOCKED_FEATURE_PREVIEWS]) }, () => newChats(false)],
    ['the default agent is itself a conductor', () => gatewayRunsConductor('kirocrew-conductor'), () => newChats(false)],
    ['New chats are Incognito', () => {}, () => newChats(false, 'incognito')],
    ['the gateway runs no conductor mode', () => setCrewModeCatalog(undefined, undefined, 'kirocrew'), () => newChats(true)],
  ])('offers no other-type row when %s', async (_why, arrange, config) => {
    arrange()
    config()
    const { qc } = renderSidebar()
    openCreateMenu()
    await findCreateMenuItem('New folder')
    // The row waits for the config read, so its absence counts only once it landed.
    await waitFor(() => expect(qc.getQueryState(['dashboardConfig'])?.status).toBe('success'))
    expect(screen.queryByTestId('new-inverse-chat')).toBeNull()
  })

  it('a failed read of the New chat setting says so in the row\'s place, and reopening the menu retries it', async () => {
    mocks.dashboardConfig.mockRejectedValue(new Error('boom'))
    const { qc } = renderSidebar()
    openCreateMenu()
    await findCreateMenuItem('New folder')
    await waitFor(() => expect(qc.getQueryState(['dashboardConfig'])?.status).toBe('error'))
    const notice = await screen.findByTestId('new-inverse-chat-error')
    expect(notice.textContent).toContain(en.pages.chatSidebar.new_chat_type_read_failed)
    expect(screen.queryByTestId('new-inverse-chat')).toBeNull()
    // The notice's next step is true: the closed menu unmounts the row, and the
    // row that mounts when it reopens reads the setting again.
    newChats(false)
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    openCreateMenu()
    await findCreateMenuItem(CONDUCTOR_ROW)
    expect(screen.queryByTestId('new-inverse-chat-error')).toBeNull()
  })

  it('offline the row dims and refuses the pick', async () => {
    newChats(false)
    renderSidebar({ connected: false })
    openCreateMenu()
    const row = await screen.findByTestId('new-inverse-chat')
    expect(row.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(row)
    // Radix closes a menu on a pick, so a menu still open is the refusal firing.
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(screen.getByTestId('new-menu-offline-reason')).toBeInTheDocument()
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it('while the first socket opens the row gives the menu\'s one reason', async () => {
    newChats(false)
    renderSidebar({ connected: false, firstSocketPending: true })
    openCreateMenu()
    const row = await screen.findByTestId('new-inverse-chat')
    expect(row.getAttribute('aria-disabled')).toBe('true')
    expect(row.getAttribute('title')).toBe(enManual.app.gateway_connecting)
    expect(screen.getByTestId('new-menu-offline-reason').textContent).toBe(enManual.app.gateway_connecting)
  })
})

describe('create-menu offline gating', () => {
  // Listed INLINE at phone width, which is also the only width where jsdom can
  // reach the folder rows: a Radix flyout needs PointerEvent support jsdom lacks.
  const folders: ChatFolder[] = [{ id: 'f-alpha', name: 'Alpha', order: 0 } as ChatFolder]

  it('offline a folder row dims, announces itself, and refuses the pick', async () => {
    mobileViewport.value = true
    renderSidebar({ connected: false, folders })
    openCreateMenu()
    // The offline accessible name REPLACES the folder name: finding it under
    // 'Alpha' would mean the announcement never applied.
    const row = await screen.findByRole('menuitem', { name: 'Alpha disabled \u2014 gateway offline' })
    expect(row.className).toContain('opacity-40')
    expect(row.className).toContain('text-muted')
    expect(row.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(row)
    // Radix closes a menu on onSelect, so a surviving menu is the refusal firing.
    expect(screen.getByTestId('new-menu-offline-reason')).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Alpha disabled \u2014 gateway offline' })).toBeInTheDocument()
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it('connected the same folder row keeps its name and carries no dim', async () => {
    mobileViewport.value = true
    renderSidebar({ connected: true, folders })
    openCreateMenu()
    const row = await screen.findByRole('menuitem', { name: 'Alpha' })
    expect(row.className).not.toContain('opacity-40')
    expect(screen.queryByTestId('new-menu-offline-reason')).toBeNull()
  })

  it('offline every create row is dimmed and the menu says why', async () => {
    renderSidebar({ connected: false })
    openCreateMenu()
    const rows = [
      await screen.findByTestId('new-plain-chat'),
      screen.getByTestId('new-incognito-chat'),
      screen.getByTestId('new-temporary-chat'),
      screen.getByTestId('new-folder'),
    ]
    for (const row of rows) {
      expect(row.getAttribute('aria-disabled')).toBe('true')
      expect(row.getAttribute('title')).toMatch(/offline/i)
      expect(row.className).toContain('opacity-40')
    }
    expect(screen.getByTestId('new-menu-offline-reason')).toBeInTheDocument()
    fireEvent.click(rows[0])
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })

  it('offline the split button\'s primary segment refuses with a notice, not a failure', async () => {
    renderSidebar({ connected: false })
    fireEvent.click(screen.getByRole('button', { name: /new chat session disabled/i }))
    expect(await screen.findByTestId('folder-action-offline')).toHaveTextContent(/reconnect to create sessions/i)
    expect(mocks.createChatSlot).not.toHaveBeenCalled()
  })
})
