/**
 * Drag to pin: an unpinned session released on a pinned row of its own list is
 * pinned and seated beside that row.
 *
 * Contract:
 *  (1) The drop sends the pin, then the pinned order with the session above or
 *      below the row it was dropped on: the side the collision layer stamped
 *      (`pinPlace`), above when it stamped none.
 *  (2) The order is not sent before the gateway answers the pin, because the
 *      gateway refuses an order naming a session it has not pinned.
 *  (3) A refused pin sends no order and says the move was not saved.
 *  (4) A session from another folder is not pinned by a drop on these rows. In
 *      the flat list every row shares the container `flat`, so a session from
 *      any folder is pinned there.
 *  (5) While a drop would pin, the hovered row's insertion line sits on the
 *      stamped side, and the drag preview carries a pin badge; a pinned
 *      session's preview does not.
 *  (6) A release far from the pinned rows pins nothing, even where they are
 *      the only targets (the flat list with "Group by kind" on).
 *
 * The drag lifecycle runs through the real handlers with the DndContext
 * stubbed, as in ChatSidebar.dragFreezeOrder.test.tsx. The geometry that
 * stamps `pinPlace` is pinned in ChatSidebar.collisionPinned.test.ts.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

type DragData = { current: Record<string, unknown> }

const dnd = vi.hoisted(() => ({
  handlers: {} as Record<string, ((e: unknown) => void) | undefined>,
  overId: null as string | null,
  active: null as { id: string; data?: DragData } | null,
  over: null as { id: string; data: DragData } | null,
  collisions: null as { id: string; data?: Record<string, unknown> }[] | null,
}))

/** The rows the fake gateway answers a re-read with. */
const gw = vi.hoisted(() => ({ slots: [] as unknown[] }))
/** The saved sort. Manual unless a case says otherwise. */
const SORT = vi.hoisted(() => ({ config: { dashboard: { session_sort: 'manual' } } as Record<string, unknown> }))

vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>()
  return {
    ...actual,
    DndContext: (props: { children?: unknown; onDragStart?: (e: unknown) => void; onDragEnd?: (e: unknown) => void }) => {
      dnd.handlers.onDragStart = props.onDragStart
      dnd.handlers.onDragEnd = props.onDragEnd
      return props.children as never
    },
    useDndContext: () => ({
      ...actual.useDndContext(), active: dnd.active, over: dnd.over, collisions: dnd.collisions,
    }),
    useDroppable: (args: Parameters<typeof actual.useDroppable>[0]) => ({
      ...actual.useDroppable(args),
      isOver: dnd.overId === String(args.id),
    }),
  }
})

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...Object.fromEntries(
        [
          'sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot',
          'resumeChatSlot', 'deleteSession', 'agentDetail', 'spawnList', 'fetchHistory',
          'renameSlot', 'forkSession',
        ].map(k => [k, vi.fn().mockResolvedValue({})]),
      ),
      // A failed write re-reads the rows; the gateway still holds the fixture.
      chatSlots: vi.fn(async () => structuredClone(gw.slots)),
      chatFolders: vi.fn().mockResolvedValue([]),
      // Manual: a joining pin lands where it was dropped only in the person's
      // own pinned order; every other sort orders the pinned rows itself.
      kirocrewConfig: vi.fn(async () => SORT.config),
      sessionsSearch: vi.fn().mockResolvedValue({ sessions: [] }),
      setPinnedOrder: vi.fn(),
      setSlotPin: vi.fn(),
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
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatSidebar, { sidebarCollision } from '../pages/ChatSidebar'
import { SessionDragGhost } from '../pages/chat-sidebar/dnd/targets'
import { api, ApiError } from '../api/client'
import type { ChatSlot } from '../types'
import { store as appStore, type RootState } from '../store'

const slot = (key: string, lastTs: string, pinned: boolean, pinRank: number | null = null, folder?: string): ChatSlot => ({
  key, title: `${key} title`, messages: 1, running: false, mode: '', created: lastTs, last_ts: lastTs,
  pinned, pin_rank: pinned ? pinRank : null, pin_rev: 1, ...(folder ? { folder_id: folder } : {}),
} as ChatSlot)

// a and b pinned in that saved order; c and d unpinned, newest first.
const SLOTS = [
  slot('a', '2026-01-01T00:00:00Z', true, 0),
  slot('b', '2026-02-01T00:00:00Z', true, 1),
  slot('c', '2026-04-01T00:00:00Z', false),
  slot('d', '2026-03-01T00:00:00Z', false),
]

function renderSidebar(slots: ChatSlot[]) {
  gw.slots = slots
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots,
      approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: null, messages: [], slotStatusDetail: {}, history: [], historyHasMore: false,
      subagents: {}, toolLog: [], slotActivity: {}, slotHistory: [], slotMessages: {},
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['kirocrewConfig'], SORT.config)
  const tree = (s: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar slots={s} activeSlot={null} unreadSlots={[]} history={[]} historyHasMore={false}
              defaultAgent="default" installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const view = render(tree(slots))
  return { store, rerenderFromStore: () => view.rerender(tree(store.getState().dashboard.slots)) }
}

/** Rendered order of the given keys' rows, top to bottom. */
function order(keys: string[]): string[] {
  return keys
    .map(k => ({ k, el: screen.getByText(`${k} title`) }))
    .sort((x, y) => (x.el.compareDocumentPosition(y.el) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1))
    .map(n => n.k)
}

const sessionDrag = (key: string, pinned = false, container = 'root') =>
  ({ id: `session:${key}`, data: { current: { type: 'session', key, pinned, container } } })
const pinnedRow = (key: string, container = 'root') =>
  ({ id: `pinned-session:list:${key}`, data: { current: { type: 'pinned-session', key, container } } })

function drop(key: string, overKey: string, opts: { place?: 'before' | 'after'; container?: string; flat?: boolean } = {}) {
  const active = sessionDrag(key, false, opts.flat ? 'flat' : opts.container)
  const over = pinnedRow(overKey, opts.flat ? 'flat' : undefined)
  act(() => {
    dnd.active = { id: active.id }
    dnd.handlers.onDragStart!({ active })
    dnd.active = null
    dnd.handlers.onDragEnd!({
      active, over,
      collisions: opts.place ? [{ id: over.id, data: { pinPlace: opts.place } }] : null,
    })
  })
}

/** A pinned row of the flat list as dnd-kit hands it to the detector: 40px tall at *top*. */
function flatPinnedTarget(key: string, top: number) {
  const id = `pinned-session:flat:${key}`
  return {
    id, key: id, disabled: false,
    data: { current: { type: 'pinned-session', key, container: 'flat' } },
    rect: { current: { top, bottom: top + 40, left: 0, right: 240, width: 240, height: 40 } },
    node: { current: document.createElement('div') },
  }
}

/** Until the last order write's answer is painted: the store hands the painted
 *  order back to the rows' ranks only then, so rows re-read before it would
 *  still carry the ranks from before the drop. */
async function orderSettled(store: ReturnType<typeof renderSidebar>['store']) {
  await waitFor(() => expect(store.getState().dashboard.pendingPinOrder ?? null).toBeNull())
}

/** Person-initiated order writes: the first-load seed (`only_if_unset`) excluded. */
const orderWrites = () => vi.mocked(api.setPinnedOrder).mock.calls
  .filter(([, onlyIfUnset]) => !onlyIfUnset).map(([keys]) => keys)

beforeEach(() => {
  localStorage.clear()
  SORT.config = { dashboard: { session_sort: 'manual' } }
  localStorage.setItem('mc-session-stale-collapse-ms', '0')
  let rev = 1
  vi.mocked(api.setPinnedOrder).mockReset().mockImplementation(async (keys: string[]) => ({ ok: true, order: keys, rev: ++rev }))
  vi.mocked(api.setSlotPin).mockReset().mockImplementation(async (_key: string, pinned: boolean) => ({ ok: true, pinned, changed: true }))
  dnd.handlers = {}
  dnd.overId = null
  dnd.active = null
  dnd.over = null
  dnd.collisions = null
})

afterEach(() => { vi.restoreAllMocks() })

describe('drag to pin', () => {
  it('pins a session dropped on the lower half of the last pinned row, last in the pinned order', async () => {
    const { store, rerenderFromStore } = renderSidebar(SLOTS)
    expect(order(['a', 'b', 'c', 'd'])).toEqual(['a', 'b', 'c', 'd'])
    drop('d', 'b', { place: 'after' })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'b', 'd']]))
    expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['d', true]])
    await orderSettled(store)
    rerenderFromStore()
    // d joined the pinned band below b; c is the only automatic row.
    expect(order(['a', 'b', 'c', 'd'])).toEqual(['a', 'b', 'd', 'c'])
    const divider = screen.getByTestId('pinned-session-divider')
    expect(screen.getByText('d title').compareDocumentPosition(divider) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(divider.compareDocumentPosition(screen.getByText('c title')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('seats the session above the row when the drop was stamped before it, or not stamped at all', async () => {
    const { store, rerenderFromStore } = renderSidebar(SLOTS)
    drop('c', 'b', { place: 'before' })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'c', 'b']]))
    await orderSettled(store)
    rerenderFromStore()
    drop('d', 'a')
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'c', 'b'], ['d', 'a', 'c', 'b']]))
    expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['c', true], ['d', true]])
  })

  it('sends the order only once the gateway has answered the pin', async () => {
    let answer!: () => void
    let pinAnswered = false
    let orderBeforePin = false
    vi.mocked(api.setSlotPin).mockImplementationOnce(() => new Promise(resolve => {
      answer = () => { pinAnswered = true; resolve({ ok: true, pinned: true, changed: true }) }
    }))
    vi.mocked(api.setPinnedOrder).mockImplementation(async (keys: string[], onlyIfUnset?: boolean) => {
      if (!onlyIfUnset && !pinAnswered) orderBeforePin = true
      return { ok: true, order: keys, rev: 2 }
    })
    renderSidebar(SLOTS)
    drop('c', 'a', { place: 'after' })
    await waitFor(() => expect(vi.mocked(api.setSlotPin)).toHaveBeenCalledWith('c', true))
    await act(async () => { answer() })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'c', 'b']]))
    expect(orderBeforePin).toBe(false)
  })

  it('draws the session in its new place while the pin is still in flight', async () => {
    let answer!: () => void
    vi.mocked(api.setSlotPin).mockImplementationOnce(() => new Promise(resolve => {
      answer = () => resolve({ ok: true, pinned: true, changed: true })
    }))
    const { store, rerenderFromStore } = renderSidebar(SLOTS)
    drop('c', 'a', { place: 'after' })
    // The optimistic pin, sent and not yet answered.
    await waitFor(() => expect(vi.mocked(api.setSlotPin)).toHaveBeenCalledWith('c', true))
    expect(store.getState().dashboard.slots.find(s => s.key === 'c')?.pinned).toBe(true)
    rerenderFromStore()
    expect(order(['a', 'b', 'c', 'd'])).toEqual(['a', 'c', 'b', 'd'])
    expect(orderWrites()).toEqual([])
    // Answered, so the pin write this file's later tests wait behind has settled.
    await act(async () => { answer() })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'c', 'b']]))
    await orderSettled(store)
  })

  it('only pins under an automatic sort: no place, no order write', async () => {
    SORT.config = {}
    renderSidebar(SLOTS)
    drop('d', 'a', { place: 'before' })
    await waitFor(() => expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['d', true]]))
    // Drained: a later drop's writes would queue behind any this one made.
    drop('c', 'a', { place: 'after' })
    await waitFor(() => expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['d', true], ['c', true]]))
    expect(orderWrites()).toEqual([])
  })

  it('shows a pin failure under an automatic sort and clears it when the drop is retried', async () => {
    SORT.config = {}
    vi.mocked(api.setSlotPin).mockRejectedValueOnce(new ApiError(500, 'boom'))
    const { store, rerenderFromStore } = renderSidebar(SLOTS)
    // Pin reconciliation reads the app singleton; point it at this test's Provider store.
    vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
    drop('c', 'a', { place: 'after' })
    expect(await screen.findByText("The move wasn't saved, so the last saved order is back. Try the move again.")).toBeTruthy()
    expect(store.getState().dashboard.slots.find(s => s.key === 'c')?.pinned).toBe(false)
    rerenderFromStore()

    let answer!: () => void
    vi.mocked(api.setSlotPin).mockImplementationOnce(() => new Promise(resolve => {
      answer = () => resolve({ ok: true, pinned: true, changed: true })
    }))
    drop('c', 'a', { place: 'after' })
    expect(screen.queryByTestId('pinned-order-error')).toBeNull()
    await waitFor(() => expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['c', true], ['c', true]]))
    await act(async () => { answer() })
    expect(store.getState().dashboard.slots.find(s => s.key === 'c')?.pinned).toBe(true)
    expect(screen.queryByTestId('pinned-order-error')).toBeNull()
    expect(orderWrites()).toEqual([])
  })

  it('sends no order for a refused pin and says the move was not saved', async () => {
    vi.mocked(api.setSlotPin).mockImplementationOnce(async () => {
      throw new ApiError(500, 'boom', JSON.stringify({ code: 'pinned_order_write_failed' }))
    })
    renderSidebar(SLOTS)
    drop('c', 'a', { place: 'after' })
    expect(await screen.findByText("The move wasn't saved, so the last saved order is back. Try the move again.")).toBeTruthy()
    expect(orderWrites()).toEqual([])
  })

  it('does not pin a session from another folder dropped on these rows', async () => {
    renderSidebar(SLOTS)
    drop('c', 'a', { place: 'after', container: 'f1' })
    // A drop from this list after it: its writes queue behind any the first
    // drop made, so once they land the first drop's are known to be none.
    drop('d', 'a', { place: 'after' })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'd', 'b']]))
    expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['d', true]])
  })

  it('pins a session from any folder on a pinned row of the flat list', async () => {
    renderSidebar([...SLOTS, slot('e', '2026-03-15T00:00:00Z', false, null, 'f1')])
    drop('e', 'a', { place: 'after', flat: true })
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'e', 'b']]))
    expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['e', true]])
  })

  it('pins nothing on a release far from the pinned rows of the flat list with "Group by kind" on', async () => {
    // There the pinned rows are the only enabled targets. The real detector
    // answers each release, and the drop handlers act on its answer: they read
    // only the drag data, so the tree this file renders serves.
    renderSidebar(SLOTS)
    const targets = [flatPinnedTarget('a', 100), flatPinnedTarget('b', 140)]
    const release = (y: number) => {
      const active = sessionDrag('d', false, 'flat')
      const collisions = sidebarCollision({
        active: { ...active, rect: { current: { initial: null, translated: null } } },
        collisionRect: { top: y - 10, bottom: y + 10, left: 0, right: 40, width: 40, height: 20 },
        droppableRects: new Map(targets.map(t => [t.id, t.rect.current])),
        droppableContainers: targets,
        pointerCoordinates: { x: 50, y },
      } as unknown as Parameters<typeof sidebarCollision>[0])
      const hit = collisions[0]?.data?.droppableContainer as (typeof targets)[number] | undefined
      act(() => {
        dnd.active = { id: active.id }
        dnd.handlers.onDragStart!({ active })
        dnd.active = null
        dnd.handlers.onDragEnd!({ active, over: hit ? { id: hit.id, data: hit.data } : null, collisions })
      })
    }
    // On the dragged session's own row, far below the pinned rows.
    release(400)
    // Then a near miss just below b, whose writes queue behind any the far one made.
    release(190)
    await waitFor(() => expect(orderWrites()).toEqual([['a', 'b', 'd']]))
    expect(vi.mocked(api.setSlotPin).mock.calls).toEqual([['d', true]])
  })

  it('draws the hovered row\'s insertion line on the stamped side', () => {
    renderSidebar(SLOTS)
    const over = pinnedRow('b')
    dnd.overId = over.id
    dnd.collisions = [{ id: over.id, data: { pinPlace: 'after' } }]
    act(() => {
      dnd.active = { id: 'session:d' }
      dnd.handlers.onDragStart!({ active: sessionDrag('d') })
    })
    expect(screen.getByTestId('pinned-session-insertion').getAttribute('data-pin-place')).toBe('after')
  })
})

describe('the drag preview', () => {
  function ghostOver(active: ReturnType<typeof sessionDrag>, over: { id: string; data: DragData } | null) {
    dnd.active = active
    dnd.over = over
    return render(<SessionDragGhost fallbackLabel="d" />)
  }

  it('carries a pin badge while a release would pin the session', () => {
    ghostOver(sessionDrag('d'), pinnedRow('b'))
    expect(screen.getByTestId('session-drag-ghost').getAttribute('data-will-pin')).toBe('true')
    expect(screen.getByTestId('session-drag-pin-badge')).toBeTruthy()
  })

  it('carries none for a pinned session, a row of another folder, or an unpinned row', () => {
    const cases: [ReturnType<typeof sessionDrag>, { id: string; data: DragData } | null][] = [
      [sessionDrag('a', true), pinnedRow('b')],
      [sessionDrag('d', false, 'f1'), pinnedRow('b')],
      [sessionDrag('d'), { id: 'manual-session:list:c', data: { current: { type: 'manual-session', key: 'c', container: 'root' } } }],
      [sessionDrag('d'), null],
    ]
    for (const [active, over] of cases) {
      const { unmount } = ghostOver(active, over)
      expect(screen.queryByTestId('session-drag-pin-badge')).toBeNull()
      expect(screen.getByTestId('session-drag-ghost').getAttribute('data-will-pin')).toBeNull()
      unmount()
    }
  })
})
