/**
 * A folder's conductor: the menu item and the folder row's chat button.
 *
 * A folder whose sessions were all opened by one of them offers that chat at the
 * top of the folder's actions menu and on the row itself, and choosing either
 * opens that conversation. The action NAMES the folder: a label reading only
 * "conductor" left a first-time reader unable to say what the click opens, with
 * two other chat affordances on the same row.
 *
 * Neither moves a card: every session filed in the folder stays where the lane's
 * order puts it, the conductor included.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import type { ChatFolder, ChatSlot } from '../types'
import type { RootState } from '../store'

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

vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, hideEmptyFolderBody: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

// `useIsMobile` resolves at module load, so the hook itself is mocked rather
// than the viewport: this file asserts the DESKTOP folder row, whose menu is a
// flyout. At phone width the same items are inlined under a caption instead.
vi.mock('../hooks/useIsMobile', () => ({
  MOBILE_BREAKPOINT: 768,
  useIsMobile: () => false,
}))

const mocks = vi.hoisted(() => ({ chatFolders: vi.fn() }))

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

const LANE = 'folder-lane'
const PLAIN = 'folder-plain'
const LEAD = 'k-lead'
const W1 = 'k-worker-1'
const W2 = 'k-worker-2'

const folders: ChatFolder[] = [
  { id: LANE, name: 'remote-crew', order: 0 },
  { id: PLAIN, name: 'docs', order: 1 },
]

/**
 * One conducted folder and one ordinary folder.
 *
 * No timestamps anywhere, deliberately: a row with no activity instant is never
 * stale, so every row stays in the live list and no assertion depends on where
 * `now` happens to sit. A single old `created` was enough to sweep a card into
 * the collapsed stale section, which reads exactly like the feature having
 * removed it.
 */
const slots: ChatSlot[] = [
  { key: LEAD, title: 'Remote crew rollout', messages: 9, running: false, folder_id: LANE },
  { key: W1, title: 'Fargate task definition', messages: 3, running: false, folder_id: LANE, parent: { slot: LEAD, key: LEAD } },
  { key: W2, title: 'Rotate remote crew token', messages: 2, running: false, folder_id: LANE, parent: { slot: LEAD, key: LEAD } },
  { key: 'k-plain-a', title: 'Blog draft', messages: 4, running: false, folder_id: PLAIN },
  { key: 'k-plain-b', title: 'Release notes', messages: 1, running: false, folder_id: PLAIN },
]

/**
 * Mount the sidebar. SYNCHRONOUS, and that is load-bearing.
 *
 * A Radix menu in jsdom opens only while the render is still in its first tick:
 * nothing here holds the focus it grabs, so the first macrotask both tears an
 * open menu down and leaves a later open gesture with nothing to open. So a test
 * that drives the menu must mount, open and assert with no await between them,
 * and call `settle` afterwards to let the lane finish painting.
 */
function renderSidebar(slotData: ChatSlot[] = slots, onSelectSlot?: (key: string) => void, folderData: ChatFolder[] = folders, over: { connected?: boolean } = {}) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: over.connected ?? true, slots: slotData, slotsLoaded: true, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, automations: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-tags'], [])
  qc.setQueryData(['tag-columns'], [])
  qc.setQueryData(['chat-folders'], folderData)
  qc.setQueryData(['kirocrewConfig'], { dashboard: {} })
  mocks.chatFolders.mockImplementation(() => Promise.resolve(folderData))
  const utils = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slotData} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
              onSelectSlot={onSelectSlot}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return utils
}

/**
 * Wait for the lane to finish painting.
 *
 * `ThemeProvider` settles its own state after mount, so a test that returns
 * before the rows are on screen leaves an act() warning behind, and one that
 * asserts before them reads a half-rendered lane.
 */
async function settle(utils: { findByText: (text: string) => Promise<HTMLElement> }) {
  await utils.findByText('Blog draft')
}

/** The folder row's own box, the only element carrying `data-folder-row`. */
function rowOf(container: HTMLElement, folderId: string): HTMLElement {
  const row = container.querySelector(`[data-folder-row="${folderId}"]`)
  if (!row) throw new Error(`no folder row for ${folderId}`)
  return row as HTMLElement
}

/**
 * A session CARD, as the ordinary lanes draw it.
 *
 * `data-slot-key`, which sits on the outermost row element the card renders —
 * NOT `data-session-row`, which carries the row IDENTITY (origin-qualified for a
 * federated row) and so does not match a bare slot key.
 */
function cardOf(container: HTMLElement, key: string): Element | null {
  return container.querySelector(`[data-slot-key="${key}"]`)
}

/**
 * Open the folder's ⋯ menu, SYNCHRONOUSLY.
 *
 * Radix tears the menu down on the first macrotask because nothing in jsdom
 * holds the focus it grabs, so every caller must drive the item it wants in the
 * same tick with no await in between. Rename is the anchor item: it is in the
 * menu on main, so a silent no-open cannot pass a later query.
 */
function openFolderMenu(folderId: string) {
  // Keyboard, because a Radix trigger needs a real PointerEvent jsdom has not
  // got. Rename is the anchor: it is in this menu on main, so a silent no-open
  // cannot pass a later query.
  fireEvent.keyDown(document.querySelector(`[data-testid="folder-menu-${folderId}"]`)!, { key: 'Enter' })
  expect(document.querySelector(`[data-testid="folder-rename-${folderId}"]`)).not.toBeNull()
}

const menuItem = (folderId: string, suffix = ''): HTMLElement | null =>
  document.querySelector(`[data-testid="folder-conductor-chat-${folderId}${suffix}"]`)

/**
 * Type into the lane's search box, the one filter a test can drive without a
 * menu. `slotFilter` feeds `filters.search.text` with no debounce, so the lane
 * is narrowed on the next commit and the whole case stays synchronous.
 */
function typeSearch(container: HTMLElement, text: string) {
  const input = container.querySelector('[data-testid="search-field-glass"] input')
  if (!input) throw new Error('no search field')
  fireEvent.change(input, { target: { value: text } })
}

/** The folder row's own chat button -- the third control, not the menu item. */
const rowChatButton = (container: HTMLElement, folderId: string): HTMLElement | null =>
  container.querySelector(`[data-testid="folder-conductor-chat-row-${folderId}"]`)

/**
 * The folder row's action cluster, as the testids of its buttons in DOM order.
 *
 * The collapse toggle is excluded: it is the row's own disclosure control and
 * sits outside the cluster. What is left is what a reader sees on hover, in the
 * order they see it.
 */
function clusterOf(container: HTMLElement, folderId: string): string[] {
  return Array.from(rowOf(container, folderId).querySelectorAll('button'))
    .map(b => b.getAttribute('data-testid') ?? '')
    .filter(id => id.startsWith('folder-menu-')
      || id.startsWith('folder-new-chat-')
      || id.startsWith('folder-conductor-chat-row-'))
}

/** Every session card inside one folder's block, in the order the DOM holds them. */
function cardOrderIn(container: HTMLElement, folderId: string): (string | null)[] {
  const block = container.querySelector(`[data-folder-drop="${folderId}"]`)
  if (!block) throw new Error(`no folder block for ${folderId}`)
  return Array.from(block.querySelectorAll('[data-slot-key]')).map(e => e.getAttribute('data-slot-key'))
}

beforeEach(() => {
  localStorage.clear()
  mocks.chatFolders.mockImplementation(() => Promise.resolve(folders))
  // Freeze the stale sweep's clock to the instant the time fixture is anchored
  // to (`NOW`, in seconds -> ms here). The sweep reads `Date.now()` at render
  // time; pinning it to the fixture instant keeps fixture-time and render-time
  // identical, so no row drifts past the stale cutoff between the two reads.
  // Real timers stay in place, so `settle`'s `findByText` retry still runs.
  vi.spyOn(Date, 'now').mockReturnValue(NOW * 1000)
})
afterEach(() => vi.restoreAllMocks())

describe('the folder menu item', () => {
  it('names the FOLDER in one line: "Chat with <folder>"', async () => {
    // The label names the folder the menu was opened on -- the thing the reader
    // has in front of them -- not the conductor's own session title, which they
    // have not necessarily seen. It is one line with no lineage explanation and
    // no word for "folder", since the reader is already on the folder row.
    const utils = renderSidebar()
    openFolderMenu(LANE)
    const item = menuItem(LANE)
    expect(item).not.toBeNull()
    expect(item!.textContent!.trim()).toBe('Chat with remote-crew')
    expect(item!.textContent).not.toContain('Remote crew rollout')
    expect(item!.textContent).not.toContain('started this folder')
    await settle(utils)
  })

  it('is the first item in that menu', async () => {
    // First, because it is the one thing a reader opens the menu of a running
    // folder for; the housekeeping items below it are unchanged and unmoved.
    const utils = renderSidebar()
    openFolderMenu(LANE)
    const items = Array.from(document.querySelectorAll('[role="menuitem"]'))
    expect(items[0]?.getAttribute('data-testid')).toBe(`folder-conductor-chat-${LANE}`)
    await settle(utils)
  })

  it('is absent for a folder with no conductor', async () => {
    // `docs` holds two hand-made sessions: nobody opened anybody, so there is
    // nothing to open and the menu is the menu on main.
    const utils = renderSidebar()
    openFolderMenu(PLAIN)
    expect(menuItem(PLAIN)).toBeNull()
    await settle(utils)
  })

  it('opens the conductor when chosen', async () => {
    const onSelectSlot = vi.fn()
    const utils = renderSidebar(slots, onSelectSlot)
    openFolderMenu(LANE)
    fireEvent.click(menuItem(LANE)!)
    expect(onSelectSlot).toHaveBeenCalledWith(LEAD)
    await settle(utils)
  })

  it('is offered by the row\'s right-click menu too', async () => {
    // Both menus render from one list, so the action cannot be in one and not
    // the other. The context copy's testids carry a `-ctx` suffix.
    const utils = renderSidebar()
    fireEvent.contextMenu(rowOf(utils.container, LANE), { clientX: 40, clientY: 20 })
    expect(menuItem(LANE, '-ctx')).not.toBeNull()
    await settle(utils)
  })
})

describe('what a conducted folder must still render', () => {
  it('keeps the two controls it has on main, unmoved, and adds the third after them', async () => {
    // The two-controls-per-row cap is bypassed for this one action by an owner
    // ruling, so the assertion is no longer the COUNT -- it is that the existing
    // pair is untouched and the new control comes last. A reordering that put
    // the chat button first would move the ⋯ trigger and new-chat under a
    // reader's muscle memory, which the ruling did not ask for.
    const utils = renderSidebar()
    await settle(utils)
    expect(clusterOf(utils.container, LANE)).toEqual([
      `folder-menu-${LANE}`,
      `folder-new-chat-${LANE}`,
      `folder-conductor-chat-row-${LANE}`,
    ])
    // The MENU item is still only in the menu: the row button is an addition,
    // not a second copy of it rendered inline.
    expect(menuItem(LANE)).toBeNull()
  })

  it('draws a card for every session in it, the conductor included', async () => {
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    expect(cardOf(container, LEAD)).not.toBeNull()
    expect(cardOf(container, W1)).not.toBeNull()
    expect(cardOf(container, W2)).not.toBeNull()
  })

  it('keeps the folder glyph and the direct-child count', async () => {
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    // The lucide shape, not a mark standing in for it.
    const shape = container.querySelector(`[data-testid="folder-collapse-${LANE}-shape"]`)
    expect(shape?.tagName.toLowerCase()).toBe('svg')
    expect(rowOf(container, LANE).textContent).toContain('3')
  })
})

describe('a folder with no conductor', () => {
  it('renders the row and its cards exactly as it did before', async () => {
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    const shape = container.querySelector(`[data-testid="folder-collapse-${PLAIN}-shape"]`)
    expect(shape?.tagName.toLowerCase()).toBe('svg')
    expect(rowOf(container, PLAIN).textContent).toContain('2')
    expect(cardOf(container, 'k-plain-a')).not.toBeNull()
    expect(cardOf(container, 'k-plain-b')).not.toBeNull()
  })

  it('keeps the two-control cluster -- the third button is not emitted at all', async () => {
    // `docs` holds two hand-made sessions: nobody opened anybody. The cap is
    // bypassed only where there is something to reach, so this row is the row
    // on main, and the button is ABSENT rather than present-and-disabled.
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    expect(clusterOf(container, PLAIN)).toEqual([
      `folder-menu-${PLAIN}`,
      `folder-new-chat-${PLAIN}`,
    ])
    expect(rowChatButton(container, PLAIN)).toBeNull()
  })
})

/**
 * The folder ROW's chat button: the third control in the hover cluster.
 *
 * Zezhen's ruling put the action on the row itself and bypassed the
 * two-controls-per-row cap for it, so these cases pin that the button is there
 * for a conducted folder and that it opens the conductor the same selector
 * resolves.
 */
describe('the folder row\'s chat button', () => {
  it('renders for a conducted folder and carries the folder-named label', async () => {
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    const button = rowChatButton(container, LANE)
    expect(button).not.toBeNull()
    // Reachable without hover: the accessible name is the same string the menu
    // item shows, so the action is named identically wherever it is reached.
    expect(button!.getAttribute('aria-label')).toContain('remote-crew')
    expect(button!.getAttribute('title')).toBe(button!.getAttribute('aria-label'))
    // A glyph, not a mark standing in for it.
    expect(button!.querySelector('svg')).not.toBeNull()
  })

  it('carries its name IN THE PAGE, not only in the OS tooltip', async () => {
    // The UX finding this answers: an icon-only control keeps its name in
    // `title`, which is OS chrome a reader may never see and no screenshot can
    // show, and a blind read of the hovered row came back "nothing tells me
    // what it does". So the name is rendered in the page, revealed on hover and
    // on keyboard focus -- and it is the SAME string as `title`, `aria-label`
    // and the menu item, so one action never acquires a second name.
    const { container, findByText } = renderSidebar()
    await settle({ findByText })
    const button = rowChatButton(container, LANE)!
    const tip = button.querySelector('span[aria-hidden="true"]')
    expect(tip).not.toBeNull()
    expect(tip!.textContent!.trim()).toBe(button.getAttribute('aria-label'))
    // Hidden from assistive tech: the button's own `aria-label` already carries
    // the string, and a screen reader must not say it twice.
    expect(tip!.getAttribute('aria-hidden')).toBe('true')
    // Out of flow, so it costs the row no width at any sidebar width -- the
    // inline label this replaced made the hover overlay 136px of a 242px row
    // and covered the folder's own name.
    expect(tip!.className).toContain('absolute')
    expect(tip!.className).toContain('pointer-events-none')
    // Revealed by hover AND by keyboard focus, never only by hover.
    expect(tip!.className).toContain('group-hover/conductor-chat:block')
    expect(tip!.className).toContain('group-focus-visible/conductor-chat:block')
    expect(button.className).toContain('group/conductor-chat')
    // And the touch state is spelled out on the element rather than implied.
    // `hoverVariantPolicy` fails the build without it; this pins it here too,
    // so a reader who takes it for a redundant class has a second place saying
    // it is load-bearing.
    expect(tip!.className).toContain('[@media(hover:none)]:hidden')
  })

  it('switches to the conductor when clicked', async () => {
    const onSelectSlot = vi.fn()
    const { container, findByText } = renderSidebar(slots, onSelectSlot)
    await settle({ findByText })
    fireEvent.click(rowChatButton(container, LANE)!)
    expect(onSelectSlot).toHaveBeenCalledWith(LEAD)
  })

  it('is a no-op while the backend is offline', async () => {
    // The gate every session click has. Switching to a session nothing can load
    // would leave an empty pane, and the row the click came from is the only way
    // back to it.
    const onSelectSlot = vi.fn()
    const { container, findByText } = renderSidebar(slots, onSelectSlot, folders, { connected: false })
    await settle({ findByText })
    expect(rowChatButton(container, LANE)).not.toBeNull()
    fireEvent.click(rowChatButton(container, LANE)!)
    expect(onSelectSlot).not.toHaveBeenCalled()
  })
})

/**
 * A payload in which the conductor is the oldest row in its folder, and so sorts
 * LAST under the lane's `date-desc` order. Every instant is within the hour, so
 * nothing here is old enough for the stale sweep to collapse.
 *
 * `NOW` is a FIXED instant, not `Date.now()` read at import time, and the stale
 * sweep's clock is frozen to the same instant for every render (see the
 * `Date.now` freeze in `beforeEach`). The fixture used to anchor on the live
 * clock while the render read `Date.now()` again when it ran: a clock that
 * stepped forward past the stale cutoff between the two reads would collapse
 * `Blog draft` out of the lane and make `settle` reject though no layout had
 * changed. One frozen instant for both reads keeps the sweep off these rows
 * deterministically. The value is an arbitrary fixed point in 2026, in seconds
 * (the slot `modified` unit); the freeze below hands the sweep the millisecond
 * form.
 */
const NOW = 1_767_225_600 // 2026-01-01T00:00:00Z, in seconds
const timeSlots: ChatSlot[] = [
  { key: LEAD, title: 'Remote crew rollout', messages: 9, running: false, folder_id: LANE, modified: NOW - 600 },
  { key: W1, title: 'Fargate task definition', messages: 3, running: false, folder_id: LANE, modified: NOW - 300, parent: { slot: LEAD, key: LEAD } },
  { key: W2, title: 'Rotate remote crew token', messages: 2, running: false, folder_id: LANE, modified: NOW - 30, parent: { slot: LEAD, key: LEAD } },
  { key: 'k-plain-a', title: 'Blog draft', messages: 4, running: false, folder_id: PLAIN, modified: NOW - 600 },
  { key: 'k-plain-b', title: 'Release notes', messages: 1, running: false, folder_id: PLAIN, modified: NOW - 30 },
] as unknown as ChatSlot[]

describe('the order of a conducted folder\'s cards', () => {
  it('leaves the conductor where recency puts it', async () => {
    const { container, findByText } = renderSidebar(timeSlots)
    await settle({ findByText })
    expect(cardOrderIn(container, LANE)).toEqual([W2, W1, LEAD])
    expect(cardOrderIn(container, PLAIN)).toEqual(['k-plain-b', 'k-plain-a'])
  })
})

/**
 * A filter that conceals the folder's ROOT.
 *
 * Detection answers "which session in this folder opened the others", and that
 * is a fact about the folder, not about what the lane is showing. Read off the
 * FILTERED rows it was not: a query that dropped the root left the row below it
 * with no visible creator, so that row became a root of what was left, and the
 * menu offered it under a label reading "started this folder's other chats",
 * which was false.
 *
 * The fixture is a three-level chain for exactly that reason. Hide a root above
 * two rows and the two are left rootless, which resolves to nothing; hide a root
 * above a MIDDLE row and the middle row inherits a subtree, which is the shape
 * that produced the false claim.
 *
 * So the folder's whole membership is detected over, and the answer is then
 * required to be a row the folder DRAWS. A filter that hides the root therefore
 * hides the feature -- no item -- rather than moving it to another
 * session.
 */
const MID = 'k-mid-supervisor'
/** Every title carrying `fargate` EXCEPT the root's; keys carry it nowhere. With
 *  no backend ranking the query matches title + key + agent, so both are checked. */
const chainSlots: ChatSlot[] = [
  { key: LEAD, title: 'Remote crew rollout', messages: 9, running: false, folder_id: LANE },
  { key: MID, title: 'Fargate lane supervisor', messages: 7, running: false, folder_id: LANE, parent: { slot: LEAD, key: LEAD } },
  { key: W1, title: 'Fargate task definition', messages: 3, running: false, folder_id: LANE, parent: { slot: MID, key: MID } },
  { key: W2, title: 'Fargate token rotation', messages: 2, running: false, folder_id: LANE, parent: { slot: MID, key: MID } },
  { key: 'k-plain-a', title: 'Blog draft', messages: 4, running: false, folder_id: PLAIN },
  { key: 'k-plain-b', title: 'Release notes', messages: 1, running: false, folder_id: PLAIN },
]

describe('a filter that hides the folder\'s root', () => {
  it('opens the root with no filter, and offers NOTHING once the query hides it', async () => {
    // One case, both states, so it cannot pass by the fixture simply
    // having no conductor. What it OPENS is asserted rather than what it reads,
    // because the label names the folder now and so says nothing about which
    // row was detected: with no query the item opens `k-lead`, the real root,
    // and not `k-mid-supervisor`, the row the filtered lane would leave on top.
    const onSelectSlot = vi.fn()
    const utils = renderSidebar(chainSlots, onSelectSlot)
    openFolderMenu(LANE)
    expect(menuItem(LANE)!.textContent).toContain('remote-crew')
    fireEvent.click(menuItem(LANE)!)
    expect(onSelectSlot).toHaveBeenCalledWith(LEAD)
    typeSearch(utils.container, 'fargate')
    // Opened in the same tick as the query, before the search reply can switch
    // lanes: the tree is still drawn, narrowed locally, so the folder menu exists
    // and must offer no conductor item for a root the query hides.
    openFolderMenu(LANE)
    expect(cardOf(utils.container, MID)).not.toBeNull()
    expect(cardOf(utils.container, LEAD)).toBeNull()
    expect(menuItem(LANE)).toBeNull()
    await utils.findByText('Fargate task definition')
  })
})

describe('with the backend offline', () => {
  it('switches no session when the item is chosen', async () => {
    // The same gate every session-row click has. Selecting a slot nothing can
    // load closes the menu onto an empty pane, with the row the click came from
    // no longer on screen to go back to.
    const onSelectSlot = vi.fn()
    const utils = renderSidebar(slots, onSelectSlot, folders, { connected: false })
    openFolderMenu(LANE)
    fireEvent.click(menuItem(LANE)!)
    expect(onSelectSlot).not.toHaveBeenCalled()
    await settle(utils)
  })
})
