/**
 * Below a window of old rows the transcript loads the next page as the reader comes
 * near the end of the rows, and the End key goes to the live end. The hook runs over a
 * real store, and the real API client reads from a small copy of the server's page
 * contract. The scroller is a stub: each row is `rowHeight` px tall.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { useMemo, useRef } from 'react'
import { Provider } from 'react-redux'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ store: undefined as unknown }))
vi.mock('../store', async (importOriginal) => {
  const real = await importOriginal<typeof import('../store')>()
  const store = () => h.store as typeof real.store
  return { ...real, store: { getState: () => store().getState(), subscribe: (l: () => void) => store().subscribe(l) } }
})

import { rowOnScreen } from '../pages/chat/page/drawnTranscript'
import { useNewerHistory } from '../pages/chat/page/newerHistory'
import { OLDER_RETRY_COOLDOWN_MS, OLDER_WALK_MAX_PAGES_PER_INPUT } from '../pages/chat/pagination'
import type { DisplayItem } from '../pages/chat/types'
import { useAppSelector } from '../store'
import chatReducer, { closeHistoryWindow, drawnMessages, historyWindowOf, openHistoryWindow, refreshSlot } from '../store/chatSlice'
import { fakeTranscriptServer, savedRow, savedRows, type FakeTranscript } from './fakeTranscriptServer'
import { createTestStore } from './helpers'

const SLOT = 'newer-1'
const ROWS = 3000
const LIVE_ROWS = 100
const SCREEN = 500
const PAGES_PER_MOVE = OLDER_WALK_MAX_PAGES_PER_INPUT
const readingRow = () => ({ mid: 'm-1005', top: -12 })

let server: FakeTranscript
let rowHeight: (position: number) => number
let frames: FrameRequestCallback[]

const mids = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => `m-${from + i}`)
const wheel = () => new WheelEvent('wheel', { deltaY: 40 })
const expectReads = (count: number, why?: string) => expect(server.reads, why).toHaveLength(count)

function makeStore() {
  const store = createTestStore({
    chat: {
      ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: SLOT, messages: server.rows.slice(-LIVE_ROWS),
      slotHasMore: true, slotOldestIndex: server.rows.length - LIVE_ROWS, slotCursorKey: SLOT,
    },
  })
  h.store = store
  return store
}
type TestStore = ReturnType<typeof makeStore>

const jumpTo = (store: TestStore, row: number) => store.dispatch(openHistoryWindow({ slot: SLOT, target: { mid: `m-${row}` } }))

/** The hook over `store`, with `children` in the scroller and the reader at its top. */
function mount(store: TestStore, ...children: HTMLElement[]) {
  const chat = () => store.getState().chat
  const positions = () => drawnMessages(chat()).map(m => Number(String(m.meta?.mid).slice(2)))
  const height = () => positions().reduce((sum, i) => sum + rowHeight(i), 0)
  let top = 0
  const el = document.createElement('div')
  el.append(...children)
  Object.defineProperty(el, 'clientHeight', { get: () => SCREEN })
  Object.defineProperty(el, 'scrollHeight', { get: () => Math.max(SCREEN, height()) })
  Object.defineProperty(el, 'scrollTop', { get: () => Math.min(top, Math.max(0, height() - SCREEN)), set: (v: number) => { top = Math.max(0, v) } })

  const view = renderHook(() => {
    const messages = useAppSelector(s => drawnMessages(s.chat))
    const inHistory = useAppSelector(s => historyWindowOf(s.chat) !== null)
    const entry = useAppSelector(s => s.chat.historyEntry?.n ?? 0)
    const rows = useMemo<DisplayItem[]>(() => messages.map((msg, idx) => ({ kind: 'single', msg, idx })), [messages])
    return useNewerHistory({ dispatch: store.dispatch, scrollerRef: useRef(el), inHistory, listId: `${SLOT}#${entry}`, rows, readingRow })
  }, { wrapper: ({ children: tree }) => <Provider store={store}>{tree}</Provider> })

  const nextFrame = () => act(() => { const due = frames; frames = []; due.forEach(f => f(0)) })
  const reading = () => historyWindowOf(chat())?.newerRead ?? null
  return {
    ...view, store, chat, reading,
    inHistory: () => historyWindowOf(chat()) !== null,
    drawn: () => drawnMessages(chat()).map(m => m.meta?.mid),
    shows(from: number, to: number) { expect(this.drawn()).toEqual(mids(from, to)) },
    fire(e: Event, on: Element = el) { act(() => { on.dispatchEvent(e) }); nextFrame() },
    /** Leaves `below` px of the rows under the screen. */
    scrollTo(below: number) { el.scrollTop = height() - SCREEN - below; this.fire(new Event('scroll')) },
    /** Waits for the page in flight and for every page that follows it by itself. */
    async drain() {
      while (reading() !== null) await waitFor(() => expect(reading()).toBeNull())
    },
  }
}

/** A window opened at `row`. Without more, its rows are far taller than the lead. */
async function openAt(row = 1000, ...children: HTMLElement[]) {
  const store = makeStore()
  await jumpTo(store, row)
  server.reads.length = 0
  return mount(store, ...children)
}

beforeEach(() => {
  server = fakeTranscriptServer(SLOT, savedRows(ROWS))
  rowHeight = () => 50
  frames = []
  vi.stubGlobal('fetch', vi.fn(server.fetch))
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-10T12:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the next page below old rows', () => {
  it('is asked for once three screens are left, and continues from the last row', async () => {
    const t = await openAt()
    t.shows(900, 1100)
    t.scrollTo(3 * SCREEN + 1)
    expect(t.reading()).toBeNull()
    t.scrollTo(3 * SCREEN)
    await t.drain()
    // The page put the end of the rows far below the reader, so one was enough.
    expect(server.reads.map(Object.fromEntries)).toEqual([expect.objectContaining({ before: '1200', limit: '101' })])
    t.shows(900, 1200)
  })

  it('is one request at a time', async () => {
    const t = await openAt()
    const release = server.hold()
    t.scrollTo(0)
    const first = t.reading()
    t.scrollTo(-10)
    t.fire(wheel())
    expect(t.reading()).toBe(first)
    release()
    await t.drain()
    expectReads(1)
  })
})

describe('pages that add no height', () => {
  // Every row below the first window belongs to one folded turn.
  beforeEach(() => { rowHeight = i => (i < 1100 ? 50 : 0) })

  it('stop after two for one move; any move of the reader buys two more', async () => {
    const t = await openAt(1050)
    t.scrollTo(0)
    await t.drain()
    expectReads(PAGES_PER_MOVE)
    const moves = [wheel(), new Event('touchmove'), new Event('pointerdown'), new KeyboardEvent('keydown', { key: 'PageDown' })]
    for (const [i, move] of moves.entries()) {
      t.fire(move)
      await t.drain()
      expectReads(PAGES_PER_MOVE * (i + 2), move.type)
    }
  })

  it('a list opened near its end counts as one move, and so does the next list', async () => {
    rowHeight = i => (i % 1000 < 100 ? 2 : 0)
    const t = await openAt()
    await t.drain()
    expectReads(PAGES_PER_MOVE)
    await act(async () => { await jumpTo(t.store, 2000) })
    server.reads.length = 0
    t.fire(new Event('scroll'))
    await t.drain()
    t.shows(1900, 2100 + 100 * PAGES_PER_MOVE)
  })

  it('a scroll while a page is on its way does not use up the move', async () => {
    const t = await openAt(1050)
    const release = server.hold()
    t.scrollTo(0)
    t.scrollTo(10)
    t.scrollTo(20)
    release()
    await t.drain()
    expectReads(PAGES_PER_MOVE)
  })

  it('a scroll up buys none, a scroll down two more', async () => {
    const t = await openAt(1050)
    t.scrollTo(0)
    await t.drain()
    t.scrollTo(200)
    expect(t.reading()).toBeNull()
    expectReads(PAGES_PER_MOVE)
    t.scrollTo(100)
    await t.drain()
    expectReads(2 * PAGES_PER_MOVE)
  })
})

describe('a page that fails', () => {
  it('is asked for again by the next move, once the cooldown is over', async () => {
    const t = await openAt()
    server.failWith = 503
    t.scrollTo(0)
    await t.drain()
    const failed = server.reads.length
    expect(failed).toBeGreaterThan(0)
    server.failWith = null
    vi.setSystemTime(Date.now() + OLDER_RETRY_COOLDOWN_MS - 1)
    t.fire(wheel())
    expect(t.reading()).toBeNull()
    vi.setSystemTime(Date.now() + 1)
    t.fire(wheel())
    await t.drain()
    expectReads(failed + 1)
    t.shows(900, 1200)
  })

  it('is reported until the rows land, and asked for at once when the reader says so', async () => {
    const t = await openAt()
    const expectFailed = (failed: boolean) => expect(historyWindowOf(t.chat())?.newerError).toBe(failed)
    expectFailed(false)
    server.failWith = 503
    t.scrollTo(0)
    await t.drain()
    // As often as the reader asks: a first try that is refused uses up no move.
    for (const failWith of [503, null]) {
      server.failWith = failWith
      expectFailed(true)
      act(() => t.result.current())
      expect(t.reading()).not.toBeNull()
      expectFailed(true)
      await t.drain()
    }
    expectFailed(false)
    t.shows(900, 1200)
  })
})

describe('the row on screen', () => {
  const EDGE = 100
  const items = savedRows(4).map<DisplayItem>((msg, idx) => ({ kind: 'single', msg, idx }))
  const boxed = (top: number, height: number, index?: number) => {
    const el = document.createElement('div')
    if (index !== undefined) el.dataset.displayIndex = String(index)
    el.getBoundingClientRect = () => ({ top, height, bottom: top + height }) as DOMRect
    return el
  }
  const scroller = (...blocks: HTMLElement[]) => {
    const el = boxed(EDGE, SCREEN)
    el.append(...blocks)
    return el
  }

  it('is the first one that shows something below the top edge', () => {
    const el = scroller(boxed(0, EDGE, 0), boxed(EDGE + 1, 0, 1), boxed(EDGE - 30, 80, 2), boxed(EDGE + 50, 80, 3))
    expect(rowOnScreen(el, items)).toEqual({ mid: 'm-2', ts: savedRow(2).ts, top: -30 })
  })

  it('is none without rows on screen, and without a list', () => {
    expect(rowOnScreen(scroller(boxed(0, EDGE, 0)), items)).toBeNull()
    expect(rowOnScreen(null, items)).toBeNull()
  })
})

describe('a host allowed in old rows', () => {
  const allowed = (detail: object) => act(async () => { window.dispatchEvent(new CustomEvent('mc:redaction-hosts-changed', { detail })) })

  it('reads the window again at the row on screen, when it holds the row of the card', async () => {
    const t = await openAt()
    server.rows = server.rows.map((m, i) => (i === 1010 ? { ...m, content: 'a live link' } : m))
    await allowed({ slot: SLOT, messageTs: savedRow(ROWS - 1).ts })
    await allowed({ slot: 'another', messageTs: savedRow(1010).ts })
    expectReads(0)
    await allowed({ slot: SLOT, messageTs: savedRow(1010).ts })
    await waitFor(() => expect(historyWindowOf(t.chat())?.rows.find(m => m.meta?.mid === 'm-1010')?.content).toBe('a live link'))
    expect(server.reads.map(q => q.get('around'))).toEqual(['m-1005'])
    expect(t.chat().historyEntry?.target).toEqual(readingRow())
  })
})

describe('a chat that went back to an older message elsewhere', () => {
  it.each([
    ['around the reader, when their row is left', 1020, 1, readingRow()],
    ['around the reader, when new rows took the place of the old ones', 1020, 200, readingRow()],
    ['at its live end, when their row is gone', 500, 1, null],
  ])('is read again at the end of that turn: %s', async (_where, left, added, target) => {
    const t = await openAt()
    server.rewindTo(left)
    server.append(...Array.from({ length: added }, (_, i) => savedRow(ROWS + i)))
    await act(async () => { await t.store.dispatch(refreshSlot(SLOT)) })
    await waitFor(() => expect(t.inHistory()).toBe(false))
    expect(t.drawn().slice(-added - 1)).toEqual([...mids(left - 1, left), ...mids(ROWS, ROWS + added)])
    expect(t.chat().historyEntry?.target ?? null).toEqual(target)
  })
})

describe('the End key', () => {
  const END = { key: 'End', bubbles: true, cancelable: true }

  it.each([['End', END], ['Cmd+Down', { ...END, key: 'ArrowDown', metaKey: true }]])('%s goes to the live end', async (_, key) => {
    const t = await openAt()
    const press = new KeyboardEvent('keydown', key)
    t.fire(press)
    expect(press.defaultPrevented).toBe(true)
    expect(t.inHistory()).toBe(false)
    t.shows(ROWS - LIVE_ROWS, ROWS)
    expect(t.chat().historyEntry?.target).toBeNull()
    expectReads(0)
  })

  it('moves the cursor in an open editor, and a key that a control took is not read', async () => {
    const editor = document.createElement('textarea')
    const t = await openAt(1000, editor)
    const typed = new KeyboardEvent('keydown', END)
    t.fire(typed, editor)
    expect(typed.defaultPrevented).toBe(false)
    const taken = new KeyboardEvent('keydown', END)
    taken.preventDefault()
    t.fire(taken)
    expect(t.inHistory()).toBe(true)
  })

  it('is left to the browser while the live list is drawn, and after the window closed', async () => {
    const live = mount(makeStore())
    const press = new KeyboardEvent('keydown', END)
    live.fire(press)
    live.scrollTo(0)
    expect(press.defaultPrevented).toBe(false)
    expectReads(0)

    const t = await openAt()
    act(() => { t.store.dispatch(closeHistoryWindow()) })
    const after = new KeyboardEvent('keydown', END)
    t.fire(after)
    t.scrollTo(0)
    expect(after.defaultPrevented).toBe(false)
    expectReads(0)
  })
})
