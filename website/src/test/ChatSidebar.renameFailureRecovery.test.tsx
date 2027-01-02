/**
 * A rename the server refuses does not stay on the sidebar row: the title the server
 * stated last comes back, a notice names the refused one, and no other row changes.
 *
 * The test drives the real inline-rename UI (double-click -> textarea -> blur
 * commits) and reads the titles from the store, which every surface shows.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore, settleSidebarRowAnim } from './helpers'
import type { RootState } from '../store'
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
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const SERVER_TITLE = 'Server Title'
const SLOT_KEY = 'chat-rename-recovery-1'

const renameSlotMock = vi.hoisted(() => vi.fn())

// Every other api method resolves empty; the named mock drives the test.
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'renameSlot') return renameSlotMock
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
import type { ChatSlot } from '../types'
import { sseSlotTitle, sseDisconnected } from '../store/dashboardSlice'

const slot = { key: SLOT_KEY, title: SERVER_TITLE, running: false, tags: [], created: '', last_ts: '' } as unknown as ChatSlot

function renderSidebar(extraSlots: ChatSlot[] = [], connected = true) {
  const allSlots = [slot, ...extraSlots]
  const store = createTestStore({
    dashboard: {
      status: {}, connected, slots: allSlots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['chat-tags'], [])
  qc.setQueryData(['tag-columns'], [])
  qc.setQueryData(['chat-folders'], [])
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={allSlots} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { store, container: view.container }
}

// The row (and its textarea) can be remounted on every re-render under the
// framer-motion mock (plain elements swap instead of morphing), so events must
// fire on a freshly-queried node, never a stale reference.
function currentTextarea(container: HTMLElement, key = SLOT_KEY): HTMLTextAreaElement {
  const wrap = container.querySelector(`[data-slot-key="${key}"]`) as HTMLElement
  const textarea = wrap?.querySelector('textarea') as HTMLTextAreaElement
  expect(textarea).toBeTruthy()
  return textarea
}

function commitRename(container: HTMLElement, draft: string, key = SLOT_KEY, serverTitle = SERVER_TITLE) {
  const wrap = container.querySelector(`[data-slot-key="${key}"]`) as HTMLElement
  expect(wrap).toBeTruthy()
  const row = wrap.querySelector('.session-row') as HTMLElement
  expect(row).toBeTruthy()
  const title = within(row).getByTitle(serverTitle)
  fireEvent.click(title, { detail: 1 })
  fireEvent.click(title, { detail: 2 })
  fireEvent.doubleClick(title, { detail: 2 })
  fireEvent.change(currentTextarea(container, key), { target: { value: draft } })
  fireEvent.blur(currentTextarea(container, key))
}

const titleInStore = (store: ReturnType<typeof createTestStore>, key = SLOT_KEY) =>
  store.getState().dashboard.slots.find(s => s.key === key)?.title

beforeEach(() => {
  localStorage.clear()
  renameSlotMock.mockReset()
})
afterEach(() => vi.clearAllMocks())

describe('sidebar rename editor surface', () => {
  // The selected row, the ::selection highlight and the focus glow all paint
  // --accent-subtle, so a transparent editor lets the selected text and the
  // glow vanish into the row. The editor paints the elevated field surface,
  // as the header title editor's shared Input does.
  it('paints the elevated field surface, not a transparent one', () => {
    const { container } = renderSidebar()
    const wrap = container.querySelector(`[data-slot-key="${SLOT_KEY}"]`) as HTMLElement
    const title = within(wrap.querySelector('.session-row') as HTMLElement).getByTitle(SERVER_TITLE)
    fireEvent.click(title, { detail: 1 })
    fireEvent.click(title, { detail: 2 })
    fireEvent.doubleClick(title, { detail: 2 })
    const textarea = currentTextarea(container)
    expect(textarea.classList.contains('bg-bg-elevated')).toBe(true)
    expect(textarea.classList.contains('bg-transparent')).toBe(false)
    expect(textarea.classList.contains('border-accent')).toBe(true)
  })
})

describe('sidebar rename failure recovery', () => {
  const OTHER_KEY = 'chat-rename-recovery-2'
  const otherSlot = { key: OTHER_KEY, title: 'Other Server Title', running: false, tags: [], created: '', last_ts: '' } as unknown as ChatSlot
  const notice = (container: HTMLElement) => container.querySelector('[data-testid="rename-error"]')

  /** The next rename waits for the returned function, which refuses it. */
  function nextRenameWaits() {
    let refuse: (e: Error) => void = () => {}
    renameSlotMock.mockImplementationOnce(() => new Promise((_res, rej) => { refuse = rej }))
    return () => act(async () => { refuse(new Error('rename refused')) })
  }

  it('puts the previous title back and names the refused one', async () => {
    renameSlotMock.mockRejectedValue(new Error('gateway unreachable'))
    const { store, container } = renderSidebar()

    commitRename(container, 'Optimistic Draft')

    expect(titleInStore(store)).toBe('Optimistic Draft')
    await waitFor(() => expect(titleInStore(store)).toBe(SERVER_TITLE))
    expect(renameSlotMock).toHaveBeenCalledWith(SLOT_KEY, 'Optimistic Draft')
    await waitFor(() => expect(notice(container)?.textContent).toContain('Couldn\'t rename the session to “Optimistic Draft”'))
    expect(notice(container)?.textContent).toContain('gateway unreachable')
  })

  it('keeps the new title when the rename succeeds', async () => {
    renameSlotMock.mockResolvedValue({})
    const { store, container } = renderSidebar()

    commitRename(container, 'Accepted Title')

    expect(titleInStore(store)).toBe('Accepted Title')
    await waitFor(() => expect(renameSlotMock).toHaveBeenCalledWith(SLOT_KEY, 'Accepted Title'))
    // The rows re-mount once the lane's first population has painted.
    await settleSidebarRowAnim()
    await waitFor(() => expect(container.querySelector('[data-testid="slot-rename-status"]')?.textContent).toBe('Session renamed to Accepted Title'))
    expect(titleInStore(store)).toBe('Accepted Title')
  })

  it('leaves the newer titles that landed while the refused rename was on its way', async () => {
    const refuse = nextRenameWaits()
    const { store, container } = renderSidebar([otherSlot])

    commitRename(container, 'Optimistic Draft')
    await waitFor(() => expect(renameSlotMock).toHaveBeenCalledWith(SLOT_KEY, 'Optimistic Draft'))
    act(() => {
      store.dispatch(sseSlotTitle({ key: SLOT_KEY, title: 'Newer Title' }))
      store.dispatch(sseSlotTitle({ key: OTHER_KEY, title: 'Other Newer Title' }))
    })
    expect(titleInStore(store)).toBe('Optimistic Draft')
    await refuse()

    await waitFor(() => expect(titleInStore(store)).toBe('Newer Title'))
    expect(titleInStore(store, OTHER_KEY)).toBe('Other Newer Title')
  })

  it('sends the same name again after a refusal, and its notice goes when the retry starts', async () => {
    const X = 'Same Title X'
    renameSlotMock.mockRejectedValueOnce(new Error('rename refused')).mockResolvedValueOnce({})
    const { store, container } = renderSidebar()

    commitRename(container, X)
    await waitFor(() => expect(notice(container)).toBeTruthy())
    commitRename(container, X)
    expect(notice(container)).toBeNull()

    await waitFor(() => expect(renameSlotMock).toHaveBeenNthCalledWith(2, SLOT_KEY, X))
    await waitFor(() => expect(container.querySelector('[data-testid="slot-rename-status"]')?.textContent).toBe(`Session renamed to ${X}`))
    expect(titleInStore(store)).toBe(X)
  })

  // A notice naming a title must not outlive a newer attempt. Two attempts at
  // the same name, the second accepted: a late refusal of the first would name
  // the very title the row now holds as saved.
  it('drops the late refusal of an attempt a newer rename superseded', async () => {
    const X = 'Same Draft X'
    const refuse = nextRenameWaits()
    renameSlotMock.mockResolvedValueOnce({})
    const { store, container } = renderSidebar()

    commitRename(container, X)
    await waitFor(() => expect(renameSlotMock).toHaveBeenNthCalledWith(1, SLOT_KEY, X))
    commitRename(container, X)
    await refuse()

    await waitFor(() => expect(renameSlotMock).toHaveBeenNthCalledWith(2, SLOT_KEY, X))
    await waitFor(() => expect(container.querySelector('[data-testid="slot-rename-status"]')?.textContent).toBe(`Session renamed to ${X}`))
    expect(notice(container)).toBeNull()
    expect(titleInStore(store)).toBe(X)
  })

  // One notice covers every row, so only a newer attempt on the
  // session it names retires it.
  it('keeps a refused session\'s notice while another session is renamed', async () => {
    renameSlotMock
      .mockRejectedValueOnce(new Error('rename refused'))
      .mockResolvedValueOnce({})
    const { container } = renderSidebar([otherSlot])

    commitRename(container, 'Optimistic Draft')
    await waitFor(() => expect(container.querySelector('[data-testid="rename-error"]')).toBeTruthy())
    commitRename(container, 'Other Draft', OTHER_KEY, 'Other Server Title')
    await waitFor(() => expect(renameSlotMock).toHaveBeenNthCalledWith(2, OTHER_KEY, 'Other Draft'))

    expect(container.querySelector('[data-testid="rename-error"]')?.textContent)
      .toContain('Couldn\'t rename the session to “Optimistic Draft”')
  })

  it('shows "Untitled session", never the key, for a refused title that counts as untitled', async () => {
    renameSlotMock.mockRejectedValue(new Error('rename refused'))
    const { container } = renderSidebar()

    commitRename(container, SLOT_KEY)

    await waitFor(() => expect(container.querySelector('[data-testid="rename-error"]')).toBeTruthy())
    const text = container.querySelector('[data-testid="rename-error"]')?.textContent
    expect(text).toContain('Couldn\'t rename the session to “Untitled session”')
    expect(text).not.toContain(SLOT_KEY)
  })
})

describe('sidebar rename offline gate', () => {
  it('refuses to open the row editor while offline and names the reason on that row', () => {
    const { container } = renderSidebar([], false)
    const wrap = container.querySelector(`[data-slot-key="${SLOT_KEY}"]`) as HTMLElement
    const row = wrap.querySelector('.session-row') as HTMLElement
    const title = within(row).getByTitle(SERVER_TITLE)
    fireEvent.doubleClick(title, { detail: 2 })

    expect(wrap.querySelector('textarea')).toBeNull()
    const notice = container.querySelector(`[data-testid="session-rename-offline-${SLOT_KEY}"]`)
    expect(notice).toBeTruthy()
    expect(notice?.textContent).toContain('reconnect to rename sessions')
    expect(notice?.getAttribute('role')).toBe('status')
    expect(renameSlotMock).not.toHaveBeenCalled()
  })

  it('marks the row title aria-disabled while offline', () => {
    const { container } = renderSidebar([], false)
    const row = (container.querySelector(`[data-slot-key="${SLOT_KEY}"]`) as HTMLElement)
      .querySelector('.session-row') as HTMLElement
    const title = within(row).getByTitle(SERVER_TITLE)
    expect(title.getAttribute('aria-disabled')).toBe('true')
  })

  it('keeps the row editor and its draft when the gateway drops mid-edit', async () => {
    const { store, container } = renderSidebar()
    const wrap = container.querySelector(`[data-slot-key="${SLOT_KEY}"]`) as HTMLElement
    const row = wrap.querySelector('.session-row') as HTMLElement
    const title = within(row).getByTitle(SERVER_TITLE)
    fireEvent.doubleClick(title, { detail: 2 })
    fireEvent.change(currentTextarea(container), { target: { value: 'Typed while up' } })
    // The drop lands with the editor already open, which is the case the
    // open-time gate cannot catch.
    act(() => { store.dispatch(sseDisconnected()) })
    fireEvent.blur(currentTextarea(container))

    await waitFor(() => {
      expect(container.querySelector(`[data-testid="session-rename-offline-${SLOT_KEY}"]`)).toBeTruthy()
    })
    // Still open, still carrying the draft: nothing was sent, so closing would
    // have discarded the typed name.
    expect(currentTextarea(container).value).toBe('Typed while up')
    expect(renameSlotMock).not.toHaveBeenCalled()
    expect(titleInStore(store)).toBe(SERVER_TITLE)
  })

  // Holding the editor open earns nothing when the name is the slot's own: a
  // click-away would then be unable to close it until the gateway returned,
  // with no draft at stake. The header control closes in this case too.
  it('closes a row editor holding an unchanged name instead of keeping it open', async () => {
    const { store, container } = renderSidebar()
    const wrap = container.querySelector(`[data-slot-key="${SLOT_KEY}"]`) as HTMLElement
    const row = wrap.querySelector('.session-row') as HTMLElement
    fireEvent.doubleClick(within(row).getByTitle(SERVER_TITLE), { detail: 2 })
    expect(currentTextarea(container).value).toBe(SERVER_TITLE)
    act(() => { store.dispatch(sseDisconnected()) })
    fireEvent.blur(currentTextarea(container))

    await waitFor(() => {
      expect(wrap.querySelector('textarea')).toBeNull()
    })
    expect(container.querySelector(`[data-testid="session-rename-offline-${SLOT_KEY}"]`)).toBeNull()
    expect(renameSlotMock).not.toHaveBeenCalled()
    expect(titleInStore(store)).toBe(SERVER_TITLE)
  })
})
