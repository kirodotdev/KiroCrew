/**
 * A mate's home folder (`mate_home`, no parent) and everything under it is
 * managed by the gateway: a person may open and collapse it, and the backend
 * refuses every other write (403 mate_home_locked). The sidebar must therefore
 * not OFFER those writes anywhere, not only in the list view's folder row. Its
 * menu holds the way to its Bot instead, so a right-click opens Crew's menu
 * and never the browser's (#56670).
 *
 * Load-bearing assertions:
 *   (1) the header's "New chat in folder" picker omits a mate home and its
 *       child folder, and keeps an ordinary folder;
 *   (2) with only mate folders, the picker is absent rather than empty;
 *   (3) a board column's copy of a mate home renders a ⋯ menu holding one
 *       item, the way to its Bot, and no header new-chat button and no
 *       empty-folder new-chat row, while an ordinary folder in the same column
 *       keeps all three;
 *   (4) an EMPTY folder inside a mate home opens a menu holding Delete folder
 *       and nothing else, and its row shows the `0` count an ordinary empty
 *       folder shows, while a child that holds an archived session opens only
 *       the way to its Bot;
 *   (5) a board column's copy of that empty child gives the same Delete-only
 *       menu and no new-chat control;
 *   (6) a child holding a live Bot thread's session, which the person's list
 *       leaves out, opens only the way to its Bot;
 *   (7) a mate home none of whose sessions the list shows draws no row at all,
 *       in the list and in a board column,
 *       so a Bot whose sessions left the list leaves no empty `0` row behind;
 *       the same home holding one listed session draws its row again, and
 *       the empty-folder cleanup still names a folder inside a hidden home;
 *   (8) a right-click on the home is Crew's: the browser's menu is prevented,
 *       the menu holds one item that opens the Bot on the Bots page and no
 *       write, and with no roster row for the Bot, or in the embedded
 *       Sessions pane (`/embed/sessions`), that item is disabled and goes
 *       nowhere;
 *   (9) every folder row, list and board, ordinary or the Bot's, draws its
 *       count as its last item, so the counts share one column.
 *
 * Cases (1)-(6) give the home one listed session (`listedInHome`), the state
 * in which the list draws a Bot's rows.
 *
 * Radix DropdownMenu cannot be opened by mouse in jsdom (needs PointerEvent),
 * so the create menu is opened by keyboard. The phone branch lists folder rows
 * inline, so they are queryable without opening a flyout.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, createEvent, render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import type { MemberRosterRow } from '../api/client'
import { requestFolderReveal } from '../store/chatSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatFolder, ChatTag, TagColumn } from '../types'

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

const cfg = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => cfg.value,
  saveChatConfig: vi.fn(),
}))

const mocks = vi.hoisted(() => ({ createChatSlot: vi.fn(), chatFolders: vi.fn(), cleanupChatFolders: vi.fn() }))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (target, prop: string) => (prop in target ? target[prop] : vi.fn().mockResolvedValue([])),
  }),
}))

// `useIsMobile` resolves its media query at module load, so the hook itself is
// mocked: the phone branch lists the picker's folder rows inline.
const mobile = vi.hoisted(() => ({ value: false }))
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

const HOME = 'f-home'
const HOME_CHILD = 'f-home-child'
const PLAIN = 'f-plain'
const COL = 'col-aaaa'
const TAG = '11111111-1111-1111-1111-111111111111'

const mateHome: ChatFolder = { id: HOME, name: 'Radar', order: 0, mate_home: true, owner_app: 'member:radar' }
const mateChild: ChatFolder = { id: HOME_CHILD, name: 'Radar inbox', order: 0, parent_id: HOME }
const plain: ChatFolder = { id: PLAIN, name: 'Research', order: 1 }

type Slots = RootState['dashboard']['slots']
/** A session of the person's own, filed in the mate home: the list shows it,
 *  so it draws the home's rows. */
const listedInHome = [{ key: 'own-1', folder_id: HOME, title: 'Old chat', agent: '' }] as unknown as Slots

const tags: ChatTag[] = [{ id: TAG, name: 'Review', color: '#1a1', order: 0, status: true }]
const columns: TagColumn[] = [{ id: COL, name: 'Review', tag_ids: [TAG], mode: 'any', order: 0 }]

/** The roster row of the Bot whose home is `mateHome`. */
const radarRoster = [{ name: 'Radar', slug: 'radar', slot_key: 'mate-1', memory_store: 'radar' }] as unknown as MemberRosterRow[]

/** Prints where the router is, so a menu item's navigation can be read. */
function LocationProbe() {
  const loc = useLocation()
  return <span data-testid="location">{loc.pathname + loc.search}</span>
}

function renderSidebar(folders: ChatFolder[], slots: RootState['dashboard']['slots'] = [], roster: MemberRosterRow[] = radarRoster, path = '/') {
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slotsLoaded: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], folders)
  qc.setQueryData(['chat-tags'], tags)
  qc.setQueryData(['tag-columns'], columns)
  qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, roster)
  mocks.chatFolders.mockResolvedValue(folders)
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[path]}>
            <LocationProbe />
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { ...view, store }
}

function openCreateMenu() {
  fireEvent.keyDown(screen.getByLabelText('More create options'), { key: 'Enter' })
}

beforeEach(() => {
  localStorage.clear()
  mobile.value = false
  cfg.value = { tagColumnsEnabled: false, confirmCloseSession: false, hideEmptyFolderBody: false }
  mocks.createChatSlot.mockResolvedValue({ key: 'chat-new-1' })
})
afterEach(() => vi.clearAllMocks())

describe('mate-managed folders offer no person writes', () => {
  it('the header "New chat in folder" picker omits a mate home and its child', async () => {
    mobile.value = true
    renderSidebar([mateHome, mateChild, plain], listedInHome)
    openCreateMenu()
    await screen.findByTestId('new-chat-in-folder-caption')
    const menu = within(screen.getByRole('menu'))
    expect(menu.getByText('Research').closest('[role="menuitem"]')).not.toBeNull()
    expect(menu.queryByText('Radar')).toBeNull()
    expect(menu.queryByText('Radar inbox')).toBeNull()
  })

  it('drops the picker entirely when only mate folders exist', async () => {
    mobile.value = true
    renderSidebar([mateHome, mateChild], listedInHome)
    openCreateMenu()
    // The menu is open (its fixed rows render) but carries no folder section.
    await screen.findByTestId('new-temporary-chat')
    expect(screen.queryByTestId('new-chat-in-folder-caption')).toBeNull()
  })

  it('a board column gives a mate home a menu holding only the way to its Bot', async () => {
    cfg.value = { ...cfg.value, tagColumnsEnabled: true }
    const { container } = renderSidebar([mateHome, plain], listedInHome)
    const q = (id: string) => container.querySelector(`[data-testid="${id}"]`)
    // Both folders render in the column: the mate home stays openable.
    expect(q(`col-${COL}-folder-${HOME}`)).not.toBeNull()
    expect(q(`col-${COL}-folder-${PLAIN}`)).not.toBeNull()
    // The ordinary folder keeps its controls, so the absences below are real.
    expect(q(`col-${COL}-folder-${PLAIN}-menu`)).not.toBeNull()
    expect(q(`col-${COL}-folder-${PLAIN}-new-chat`)).not.toBeNull()
    expect(q(`col-${COL}-folder-${PLAIN}-empty-new-chat`)).not.toBeNull()
    expect(q(`col-${COL}-folder-${HOME}-new-chat`)).toBeNull()
    expect(q(`col-${COL}-folder-${HOME}-empty-new-chat`)).toBeNull()
    fireEvent.keyDown(q(`col-${COL}-folder-${HOME}-menu`) as Element, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
    expect(within(menu).getByTestId(`col-${COL}-folder-${HOME}-open-bot`).textContent?.trim()).toBe('Open Radar')
  })

  it('a board column gives an empty folder inside a mate home a Delete-only menu', async () => {
    cfg.value = { ...cfg.value, tagColumnsEnabled: true }
    const { container } = renderSidebar([mateHome, mateChild, plain], listedInHome)
    const q = (id: string) => container.querySelector(`[data-testid="${id}"]`)
    expect(q(`col-${COL}-folder-${HOME_CHILD}`)).not.toBeNull()
    expect(q(`col-${COL}-folder-${HOME_CHILD}-new-chat`)).toBeNull()
    expect(q(`col-${COL}-folder-${HOME_CHILD}-empty-new-chat`)).toBeNull()
    fireEvent.keyDown(q(`col-${COL}-folder-${HOME_CHILD}-menu`) as Element, { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
    expect(within(menu).getByRole('menuitem').textContent).toMatch(/delete/i)
  })

  it('an empty folder inside a mate home offers Delete folder and nothing else', async () => {
    const { container } = renderSidebar([mateHome, mateChild, plain], listedInHome)
    const q = (id: string) => container.querySelector(`[data-testid="${id}"]`)
    await screen.findByTestId(`folder-menu-${HOME_CHILD}`)
    expect(q(`folder-new-chat-${HOME}`)).toBeNull()
    expect(q(`folder-new-chat-${HOME_CHILD}`)).toBeNull()
    // Its row says it is empty: the same `0` an ordinary empty folder shows.
    const countOf = (id: string) => [...container.querySelectorAll(`[data-folder-row="${id}"] span`)]
      .find(s => s.children.length === 0 && /^\d+$/.test(s.textContent ?? ''))?.textContent
    expect(countOf(PLAIN)).toBe('0')
    expect(countOf(HOME_CHILD)).toBe('0')
    fireEvent.keyDown(screen.getByTestId(`folder-menu-${HOME_CHILD}`), { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getByTestId(`folder-delete-${HOME_CHILD}`)).toBeTruthy()
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
  })

  it('a folder inside a mate home that holds a live Bot thread\'s session offers only the way to its Bot', async () => {
    // The person's list drops a live mate thread's sessions, but the folder
    // still holds one, so the server would refuse the delete.
    const slots = [
      { key: 'mate-1', mode: 'member', title: 'Radar', agent: '' },
      { key: 'work-1', mate_root: 'mate-1', folder_id: HOME_CHILD, title: 'Inbox run', agent: '' },
      ...listedInHome,
    ] as unknown as Slots
    const { container } = renderSidebar([mateHome, mateChild, plain], slots)
    // The child row is drawn, so the missing menu below is the rule, not a hidden row.
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    expect(container.querySelector(`[data-folder-row="${HOME_CHILD}"]`)).not.toBeNull()
    await expectOnlyOpenBot(HOME_CHILD)
  })

  it('a folder inside a mate home that holds an archived session offers only the way to its Bot', async () => {
    renderSidebar([mateHome, { ...mateChild, history_count: 1 }, plain], listedInHome)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    await expectOnlyOpenBot(HOME_CHILD)
  })
})

/** Opens *id*'s ⋯ menu and checks it holds the way to its Bot and nothing else. */
async function expectOnlyOpenBot(id: string) {
  fireEvent.keyDown(screen.getByTestId(`folder-menu-${id}`), { key: 'Enter' })
  const menu = await screen.findByRole('menu')
  expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
  expect(within(menu).getByTestId(`folder-open-bot-${id}`).textContent?.trim()).toBe('Open Radar')
  expect(within(menu).queryByTestId(`folder-delete-${id}`)).toBeNull()
}

describe('a Bot\'s folder opens Crew\'s menu, never the browser\'s', () => {
  it('a right-click on the home opens one item that opens the Bot on the Bots page', async () => {
    const { container } = renderSidebar([mateHome, mateChild, plain], listedInHome)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    const row = container.querySelector(`[data-folder-row="${HOME}"]`) as Element
    const ev = createEvent.contextMenu(row)
    fireEvent(row, ev)
    expect(ev.defaultPrevented).toBe(true)
    const menu = await screen.findByTestId(`folder-context-menu-${HOME}`)
    const items = within(menu).getAllByRole('menuitem')
    expect(items).toHaveLength(1)
    expect(items[0].textContent?.trim()).toBe('Open Radar')
    for (const write of ['rename', 'delete', 'settings', 'new-incognito', 'new-temporary']) {
      expect(within(menu).queryByTestId(`folder-${write}-${HOME}-ctx`)).toBeNull()
    }
    expect(container.querySelector(`[data-testid="folder-new-chat-${HOME}"]`)).toBeNull()
    expect(container.querySelector(`[data-testid="folder-conductor-chat-row-${HOME}"]`)).toBeNull()
    fireEvent.click(items[0])
    expect(screen.getByTestId('location').textContent).toBe('/members?member=Radar')
  })

  it('with no roster row for the Bot the one item is disabled and goes nowhere', async () => {
    renderSidebar([mateHome, plain], listedInHome, [])
    fireEvent.keyDown(await screen.findByTestId(`folder-menu-${HOME}`), { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const item = within(menu).getByTestId(`folder-open-bot-${HOME}`)
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
    expect(item.getAttribute('aria-disabled')).toBe('true')
    expect(item.textContent?.trim()).toBe('Open Radar')
    fireEvent.click(item)
    expect(screen.getByTestId('location').textContent).toBe('/')
  })

  it('in the embedded Sessions pane the one item is disabled and stays in the pane', async () => {
    // The pane's router has its own routes; leaving them drops the IDE's frame.
    renderSidebar([mateHome, plain], listedInHome, radarRoster, '/embed/sessions')
    fireEvent.keyDown(await screen.findByTestId(`folder-menu-${HOME}`), { key: 'Enter' })
    const menu = await screen.findByRole('menu')
    const item = within(menu).getByTestId(`folder-open-bot-${HOME}`)
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(1)
    expect(item.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(item)
    expect(screen.getByTestId('location').textContent).toBe('/embed/sessions')
  })

  it('every folder row draws its count last, so the Bot row\'s count shares the column', async () => {
    // An empty ordinary row with its body hidden draws its cluster inline, the
    // state in which the count used to sit left of the buttons.
    cfg.value = { ...cfg.value, hideEmptyFolderBody: true }
    const { container } = renderSidebar([mateHome, plain], listedInHome)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    for (const id of [PLAIN, HOME]) {
      const row = container.querySelector(`[data-folder-row="${id}"]`) as Element
      expect(row.lastElementChild?.textContent).toMatch(/^\d+$/)
      expect(row.lastElementChild?.previousElementSibling?.querySelector(`[data-testid="folder-menu-${id}"]`)).not.toBeNull()
    }
  })

  it('a board column draws every folder row\'s count last', () => {
    cfg.value = { ...cfg.value, tagColumnsEnabled: true }
    const { container } = renderSidebar([mateHome, plain], listedInHome)
    for (const id of [PLAIN, HOME]) {
      const row = container.querySelector(`[data-board-folder-row="${COL}:${id}"]`) as Element
      expect(row.lastElementChild?.textContent).toMatch(/^\d+$/)
      expect(row.lastElementChild?.previousElementSibling?.querySelector(`[data-testid="col-${COL}-folder-${id}-menu"]`)).not.toBeNull()
    }
  })
})

describe('a Bot whose sessions the list leaves out draws no row', () => {
  // Its live mate thread hides the Bot's session from the person's list.
  const hiddenOnly = [
    { key: 'mate-1', mode: 'member', title: 'Radar', agent: '' },
    { key: 'work-1', mate_root: 'mate-1', folder_id: HOME_CHILD, title: 'Inbox run', agent: '' },
  ] as unknown as Slots

  it('the list draws no row for the home or its child', async () => {
    const { container } = renderSidebar([mateHome, mateChild, plain], hiddenOnly)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    expect(container.querySelector(`[data-folder-row="${PLAIN}"]`)).not.toBeNull()
    expect(container.querySelector(`[data-folder-row="${HOME}"]`)).toBeNull()
    expect(container.querySelector(`[data-folder-row="${HOME_CHILD}"]`)).toBeNull()
  })

  it('a board column draws no copy of the home', () => {
    cfg.value = { ...cfg.value, tagColumnsEnabled: true }
    const { container } = renderSidebar([mateHome, mateChild, plain], hiddenOnly)
    expect(container.querySelector(`[data-testid="col-${COL}-folder-${PLAIN}"]`)).not.toBeNull()
    expect(container.querySelector(`[data-testid="col-${COL}-folder-${HOME}"]`)).toBeNull()
    expect(container.querySelector(`[data-testid="col-${COL}-folder-${HOME_CHILD}"]`)).toBeNull()
  })

  it('a listed session in the child folder alone keeps the home and child drawn', async () => {
    const inChild = [{ key: 'own-2', folder_id: HOME_CHILD, title: 'Child chat', agent: '' }] as unknown as Slots
    const { container } = renderSidebar([mateHome, mateChild, plain], [...hiddenOnly, ...inChild] as unknown as Slots)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    expect(container.querySelector(`[data-folder-row="${HOME}"]`)).not.toBeNull()
    expect(container.querySelector(`[data-folder-row="${HOME_CHILD}"]`)).not.toBeNull()
  })

  it('the empty-folder cleanup still names a folder inside the hidden home', async () => {
    // The server may list such a folder; the preview must say which one it deletes.
    mocks.cleanupChatFolders.mockResolvedValue({ ids: [HOME_CHILD], archived: {} })
    renderSidebar([mateHome, mateChild, plain], hiddenOnly)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    fireEvent.keyDown(screen.getByLabelText('More options'), { key: 'Enter' })
    fireEvent.click(await screen.findByTestId('clean-up-empty-folders'))
    expect(await screen.findByText('Radar / Radar inbox')).toBeTruthy()
  })

  it('a folder reveal of the hidden home keeps the search text', async () => {
    // The command bar lists every folder; picking a hidden Bot home must not
    // clear the person's search for a row that is not drawn (#39653).
    const { store } = renderSidebar([mateHome, mateChild, plain], hiddenOnly)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    const search = screen.getByPlaceholderText('Search sessions…')
    fireEvent.change(search, { target: { value: 'Rese' } })
    act(() => { store.dispatch(requestFolderReveal(HOME)) })
    expect(screen.getByPlaceholderText('Search sessions…')).toHaveValue('Rese')
    expect(store.getState().chat.revealRequest).toBeFalsy()
  })

  it('the home with one listed session draws its row again', async () => {
    const { container } = renderSidebar([mateHome, mateChild, plain], [...hiddenOnly, ...listedInHome] as unknown as Slots)
    await screen.findByTestId(`folder-menu-${PLAIN}`)
    expect(container.querySelector(`[data-folder-row="${HOME}"]`)).not.toBeNull()
  })
})
