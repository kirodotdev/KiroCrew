/** The history window: a second list of rows the transcript draws while the
 *  reader is far from the live end. Every read goes through the real API client
 *  to a small copy of the server's page contract, so each test also counts what
 *  was asked for. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import { promptAboveFor, resetPromptAboveForTests } from '../api/promptAbove'
import { OLDER_FLUSH_MAX_WAIT_MS, OLDER_FLUSH_QUIET_MS, noteUserScrollActivity, resetScrollQuiet } from '../lib/scrollQuiet'
import { fakeTranscriptServer, savedRow, savedRows, type FakeTranscript } from '../test/fakeTranscriptServer'
import type { ChatMessage } from '../types'
import chatReducer, {
  appendMessage, clearMessages, closeHistoryWindow, drawnMessages, drawnPaging, heldChat, historyWindowOf,
  loadNewerHistory, loadOlderHistory, loadOlderMessages, openHistoryWindow, restoreHeldChat,
  sseChatMessage, sseChatMessagePatchByTs, sseChatMessageUpdate, switchSlot, truncateAfterIndex,
  type ChatState,
} from './chatSlice'

const SLOT = 'hw-1'
const LIVE_ROWS = 100

let server: FakeTranscript

function makeStore(over: Partial<ChatState> = {}) {
  const base = chatReducer(undefined, { type: '@@INIT' })
  const live = server.rows.slice(-LIVE_ROWS)
  return configureStore({
    reducer: { chat: chatReducer },
    preloadedState: {
      chat: {
        ...base, activeSlot: SLOT, messages: live,
        slotHasMore: server.rows.length > live.length, slotOldestIndex: server.rows.length - live.length, slotCursorKey: SLOT, ...over,
      },
    },
    middleware: gd => gd({ serializableCheck: false, immutableCheck: false }),
  })
}
type Store = ReturnType<typeof makeStore>

const chat = (store: Store) => store.getState().chat
const drawn = (store: Store) => drawnMessages(chat(store))
const mids = (rows: readonly ChatMessage[]) => rows.map(m => m.meta?.mid ?? `(${m.role})`)
const run = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => `m-${from + i}`)
const at = (i: number) => ({ mid: `m-${i}`, ts: savedRow(i).ts })
const jump = (store: Store, i: number) => store.dispatch(openHistoryWindow({ slot: SLOT, target: at(i) })).unwrap()
/** A chat whose reader jumped to row `i`. */
const opened = async (i = 700, over?: Partial<ChatState>) => {
  const store = makeStore(over)
  await jump(store, i)
  return store
}
const older = (store: Store) => store.dispatch(loadOlderHistory()).unwrap()
const newer = (store: Store) => store.dispatch(loadNewerHistory()).unwrap()
const expectDrawn = (store: Store, from: number, to: number) => expect(mids(drawn(store))).toEqual(run(from, to))
/** No window is left, and the live list holds these rows. */
const expectLive = (store: Store, from: number, to: number) => {
  expect(historyWindowOf(chat(store))).toBeNull()
  expectDrawn(store, from, to)
}
/** Says that row `i` is the first one on screen, as the page does when a chat changed. */
const reading = (i: number) => () => ({ ...at(i), top: 40 })
/** Rows so large that no other one fits their page. */
const fillPage = (...positions: number[]) => {
  server.pageBytes = 20_000
  for (const i of positions) server.rows[i] = { ...server.rows[i], content: 'x'.repeat(20_000) }
}
const asked = () => server.reads.map(q => Object.fromEntries([...q].filter(([k]) => k !== 'prompt_above')))

beforeEach(() => {
  server = fakeTranscriptServer(SLOT, savedRows(3000))
  vi.stubGlobal('fetch', vi.fn(server.fetch))
})
afterEach(() => {
  vi.unstubAllGlobals()
  resetPromptAboveForTests()
})

describe('a jump to a row that is not loaded', () => {
  it('records the prompt above the window for the pinned card', async () => {
    await opened(701)
    expect(promptAboveFor(SLOT, 601)?.index).toBe(600)
  })

  it('rows that reach the live list extend it, with no window', async () => {
    const store = await opened(2850)
    expectLive(store, 2750, 3000)
    expect(chat(store)).toMatchObject({ slotHasMore: true, slotOldestIndex: 2750, slotCursorKey: SLOT })
    // The list on screen grew at its head, as after an older page: the reader stays where they are.
    expect(chat(store).historyEntry ?? null).toBeNull()
  })

  it('a second jump from a window to rows at the live end enters the live list at that row', async () => {
    const store = await opened()
    await jump(store, 2850)
    expectLive(store, 2750, 3000)
    expect(chat(store).historyEntry).toMatchObject({ n: 2, target: at(2850) })
  })
})

describe('leaving the window', () => {
  it('a close with no window drawn keeps the list that is on screen', () => {
    const store = makeStore()
    const before = chat(store)
    store.dispatch(closeHistoryWindow())
    expect(chat(store)).toBe(before)
  })

  it.each([
    ['the chat turns out to be gone', () => switchSlot.rejected(new Error('404'), 'r1', SLOT, { status: 404 } as never)],
    ['the chat is cleared', () => clearMessages()],
    ['no chat is open', () => ({ type: 'chat/setActiveSlot', payload: null })],
  ])('the window goes when %s', async (_, action) => {
    const store = await opened()
    expect(historyWindowOf(chat(store))).not.toBeNull()
    store.dispatch(action() as never)
    expect(chat(store).historyWindow ?? null).toBeNull()
  })

  it('opening the chat that is open keeps it, and no page joins the live list while that one is read again', async () => {
    const store = await opened(2750)
    const { historyWindow, messages } = chat(store)
    store.dispatch(switchSlot.pending('r1', SLOT) as never)
    await store.dispatch(loadNewerHistory())
    expect(chat(store)).toMatchObject({ historyWindow, messages })
    store.dispatch(switchSlot.rejected(new Error('down'), 'r1', SLOT) as never)
    await store.dispatch(loadNewerHistory())
    expectLive(store, 2650, 3000)
  })

  it('opening another chat closes it and forgets the entry: that chat starts as any does', async () => {
    const store = await opened()
    store.dispatch(switchSlot.pending('r1', 'other') as never)
    expect([chat(store).historyWindow ?? null, chat(store).historyEntry ?? null]).toEqual([null, null])
  })
})

describe('a live frame while the window is drawn', () => {
  it('that changes a row of the window shows in it', async () => {
    server.rows[650] = savedRow(650, { role: 'tool', content: 'run', meta: { tool_call_id: 'tc-1' } })
    const store = await opened()
    store.dispatch(sseChatMessagePatchByTs({ slot: SLOT, ts: at(651).ts, mid: 'm-651', content: 'edited' } as never))
    store.dispatch(sseChatMessageUpdate({ slot: SLOT, tool_call_id: 'tc-1', content: 'ran' } as never))
    expect(drawn(store)[51].content).toBe('edited')
    expect(drawn(store)[50].content).toBe('ran')
  })
})

describe('scrolling up in the window', () => {
  it('asks for the rows above with the first row it holds, shows the retry state when that fails, and puts them on top once', async () => {
    const store = await opened()
    server.reads.length = 0
    server.failWith = 500
    await store.dispatch(loadOlderHistory())
    expectDrawn(store, 600, 800)
    expect(drawnPaging(chat(store))).toMatchObject({ slotOlderError: true, loadingOlder: false, slotOldestIndex: 600 })
    server.failWith = null
    await older(store)
    expect(asked()).toEqual([{ limit: '101', before: '601' }, { limit: '101', before: '601' }])
    expectDrawn(store, 500, 800)
    expect(drawnPaging(chat(store))).toMatchObject({ slotOlderError: false, loadingOlder: false, slotOldestIndex: 500, slotHasMore: true })
    // Rows landed in the list on screen: it is not entered again.
    expect(chat(store).historyEntry).toMatchObject({ n: 1 })
  })

  it.each([
    ['opened there', 3, 103],
    ['came there by a page', 150, 250],
  ])('stops at the first row of the chat when it %s', async (_how, i, last) => {
    const store = await opened(i)
    if (i > 100) await older(store)
    expectDrawn(store, 0, last)
    expect(drawnPaging(chat(store))).toMatchObject({ slotHasMore: false, slotOldestIndex: 0 })
    server.reads.length = 0
    await store.dispatch(loadOlderHistory())
    expect(server.reads).toHaveLength(0)
  })

  it('a row too large to share a page with the one above it does not stop the climb', async () => {
    server.pageBytes = 2_000
    server.rows[600] = savedRow(600, { content: 'x'.repeat(5_000) })
    server.rows[599] = savedRow(599, { content: 'y'.repeat(5_000) })
    const store = await opened(600)
    expectDrawn(store, 600, 601)
    await older(store)
    expectDrawn(store, 599, 601)
  })
})

describe('scrolling down in the window', () => {
  // The byte budget cuts a page at its old end, which is where the window goes on.
  const fills = (...rows: number[]) => () => fillPage(...rows)
  it.each([
    ['30 rows fit', () => { server.pageBytes = (JSON.stringify(savedRow(851)).length + 2) * 30 }, 829, 2],
    ['each row fills a page', fills(...Array.from({ length: 100 }, (_, i) => 800 + i)), 801, 3],
    ['the next row fills a page', fills(800), 801, 3],
    ['the last row held fills a page', fills(799), 900, 2],
  ])('what fits of a page below lands after a few reads: %s', async (_which, cut, end, reads) => {
    const store = await opened()
    server.reads.length = 0
    cut()
    await newer(store)
    expectDrawn(store, 600, end)
    expect(server.reads).toHaveLength(reads)
    await newer(store)
    expect(mids(drawn(store)).slice(0, end - 599)).toEqual(run(600, end + 1))
  })

  it.each([['below the window', 2899], ['with its last row', 2800]])('shows the live list when the chat ends %s and the two do not meet', async (_where, saved) => {
    const store = await opened(2700, { messages: [] })
    server.rewindTo(saved)
    server.streaming = 'so far'
    await newer(store)
    expectLive(store, 0, 0)
  })

  it('does nothing while the live list is drawn', async () => {
    const store = makeStore()
    await store.dispatch(loadNewerHistory())
    expect(server.reads).toHaveLength(0)
  })
})

describe('the live list takes over while a reply streams', () => {
  const chunk = (content: string) => sseChatMessage({ slot: SLOT, role: 'chunk', content } as never)
  const reply = savedRow(3000, { role: 'assistant', content: 'so far and on' })
  /** A window whose next page reaches the live list, and a reply under way below it.
   *  The live list is short, as after a newest page that the byte budget cut, so that
   *  page also reaches the end of the chat. */
  const midReply = async () => {
    const store = await opened(2750, { messages: server.rows.slice(-40), slotOldestIndex: 2960 })
    await newer(store)
    store.dispatch(chunk('so far'))
    expect(mids(chat(store).messages)).toEqual([...run(2960, 3000), '(streaming)'])
    server.reads.length = 0
    return store
  }

  it.each([
    ['the server counts it and has no text of it yet', () => { server.streaming = '' }],
    ['the server has saved it already', () => { server.append(reply) }],
  ])('the reply is last, and there once, when %s', async (_when, onServer) => {
    const store = await midReply()
    onServer()
    await newer(store)
    expect(asked()).toEqual([{ limit: '101', before: '3050' }])
    expect(historyWindowOf(chat(store))).toBeNull()
    expect(mids(drawn(store))).toEqual([...run(2650, 3000), '(streaming)'])
    expect(chat(store)).toMatchObject({ slotHasMore: true, slotOldestIndex: 2650, slotCursorKey: SLOT })
    // The reader's rows stayed in the list: it is not entered again.
    expect(chat(store).historyEntry).toMatchObject({ n: 1 })
    // What follows goes on in that row, and the saved copy takes its place.
    store.dispatch(chunk(' and on'))
    expect(drawn(store).at(-1)).toMatchObject({ role: 'streaming', content: 'so far and on' })
    store.dispatch(sseChatMessage({ slot: SLOT, ...reply } as never))
    expectDrawn(store, 2650, 3001)
  })

  it('has every row that arrived while the page was on its way', async () => {
    const store = await midReply()
    const answer = server.hold()
    const landing = store.dispatch(loadNewerHistory()).unwrap()
    const call = savedRow(3000, { role: 'tool', cls: 'msg msg-tool' })
    store.dispatch(sseChatMessage({ slot: SLOT, ...call } as never))
    store.dispatch(chunk(' and on'))
    answer()
    await landing
    expect(mids(drawn(store))).toEqual([...run(2650, 3001), '(streaming)'])
    expect(drawn(store).at(-1)).toMatchObject({ content: 'so far and on' })
  })
})

describe('an approval nobody answered', () => {
  /** The gateway sends it where it was asked for, and it holds a position there. */
  const askedAfter = (i: number) => {
    const approval: ChatMessage = { role: 'permission', content: '', cls: '{"request_id":"ap-1"}', meta: { mid: 'ap-1' } }
    server.rows = [...savedRows(i), approval, ...savedRows(3000 - i, i)]
  }

  it.each([
    ['in the page above', 2550, [2501, 2401]],
    ['first in the page above', 2501, [2501, 2402]],
    ['first in the window', 2601, [2502, 2402]],
  ])('does not stop the climb past one %s', async (_where, i, firstRows) => {
    askedAfter(i)
    const store = await opened(2700)
    for (const first of firstRows) {
      await older(store)
      expectDrawn(store, first, 2800)
    }
  })

  it.each([
    ['in the window', 2700],
    ['last in the window', 2749],
    ['in the page below it', 2800],
    ['last in the page below it', 2849],
  ])('does not stop the way down past one %s', async (_where, i) => {
    askedAfter(i)
    const store = await opened(2650)
    // The page below comes in parts: about 30 rows fit one.
    server.pageBytes = JSON.stringify(savedRow(2850)).length * 30
    for (let pages = 0; historyWindowOf(chat(store)); pages++) {
      expect(pages).toBeLessThan(10)
      expect(mids(drawn(store))[0]).toBe('m-2550')
      await newer(store)
    }
    expectDrawn(store, 2550, 3000)
  })

  const below = Array.from({ length: 99 }, (_, i) => 2801 + i)
  it.each([
    ['below the window, the next row', 2800, [2801], 2600, 2801, 5],
    ['below the window, each row after it', 2800, below, 2600, 2801, 4],
    ['below the window, the last row held', 2800, [2799], 2600, 2899, 2],
    ['below the window, the rows on both sides', 2800, [2799, ...below], 2600, 2801, 5],
    ['above the window, the first row held', 2600, [2601], 2501, 2800, 2],
    ['above the window, the rows on both sides', 2600, [2599, 2601], 2599, 2800, 3],
  ])('does not stop the way past one beside a row that fills a page: %s', async (_where, i, large, from, to, reads) => {
    askedAfter(i)
    const store = await opened(2700)
    fillPage(...large)
    server.reads.length = 0
    await (i < 2700 ? older : newer)(store)
    expectDrawn(store, from, to)
    expect(server.reads).toHaveLength(reads)
  })

  it('skips no row when it is answered between two reads', async () => {
    askedAfter(2800)
    const store = await opened(2700)
    fillPage(...below)
    server.reads.length = 0
    const { answer } = server
    server.answer = query => {
      const page = answer(query)
      // The second page showed it, alone below the last row held. An answered one is not in the chat.
      if (server.reads.length === 2) server.rows = server.rows.filter(m => m.role !== 'permission')
      return page
    }
    await store.dispatch(loadNewerHistory(reading(2799)))
    await newer(store)
    expect(mids(drawn(store)).slice(-2)).toEqual(['m-2799', 'm-2800'])
  })
})

describe('a row whose id another row has', () => {
  // A client can choose the id of a row. Its time tells it from the other one.
  it.each([
    ['above', 550, loadOlderHistory, 500, 800],
    ['below', 850, loadNewerHistory, 600, 900],
  ])('is drawn when the page %s the window brings it, and a copy of a row is not', async (_where, twin, loadPage, from, to) => {
    const store = await opened()
    server.rows[twin] = savedRow(twin, { meta: { mid: 'm-700' } })
    server.rows[twin + 1] = savedRow(700)
    await store.dispatch(loadPage())
    const rows = [...savedRows(twin + 1 - from, from), ...savedRows(to - twin - 2, twin + 2)]
    expect(drawn(store).map(m => m.ts)).toEqual(rows.map(m => m.ts))
  })
})

it('rows written before ids existed are read on from, in both directions', async () => {
  server.rows = server.rows.map(m => ({ ...m, meta: {} }))
  const store = makeStore()
  await store.dispatch(openHistoryWindow({ slot: SLOT, target: { ts: at(700).ts } }))
  await older(store)
  await newer(store)
  expect(drawn(store).map(m => m.ts)).toEqual(savedRows(400, 500).map(m => m.ts))
})

describe('a chat that changed under the window', () => {
  it('shows the live end when the row on screen is gone too', async () => {
    const store = await opened()
    server.rewindTo(500)
    await store.dispatch(loadOlderHistory(reading(600)))
    expect(historyWindowOf(chat(store))).toBeNull()
    expect(chat(store).historyEntry).toMatchObject({ n: 2, target: null })
  })
})

describe('a reader who goes to the live end before the rows are there', () => {
  let answer: () => void
  /** The row on screen. What is asked for from then on waits for `answer`. */
  const row = () => { answer = server.hold(); return at(700) }

  it.each<[string, (store: Store) => Promise<{ payload?: unknown }>, unknown]>([
    ['the rows around theirs', store => store.dispatch(openHistoryWindow({ slot: SLOT, target: row() })), { kind: 'gone' }],
    ['a row that is gone', store => store.dispatch(openHistoryWindow({ slot: SLOT, target: { ...row(), mid: 'm-none' } })), { kind: 'gone' }],
    ['a page below, and the chat went back', store => { server.rewindTo(750); return store.dispatch(loadNewerHistory(row)) }, null],
    ['a page above, and old rows were cut', store => { server.rows = server.rows.slice(50); return store.dispatch(loadOlderHistory(row)) }, null],
  ])('stays there: they had asked for %s', async (_what, read, payload) => {
    const store = await opened()
    server.reads.length = 0
    const late = read(store)
    await vi.waitFor(() => expect(server.reads.at(-1)?.has('around')).toBe(true))
    store.dispatch(closeHistoryWindow())
    answer()
    expect((await late).payload).toEqual(payload)
    expectLive(store, 2900, 3000)
  })

  it.each([
    ['below', () => server.rewindTo(750), loadNewerHistory],
    ['above', () => { server.rows = server.rows.slice(50) }, loadOlderHistory],
  ])('a page %s that does not join asks for nothing more', async (_where, change, loadPage) => {
    const store = await opened()
    change()
    const late = store.dispatch(loadPage(() => at(700)))
    store.dispatch(closeHistoryWindow())
    await late
    expect(server.reads.at(-1)?.has('before')).toBe(true)
    expectLive(store, 2900, 3000)
  })

  it('a page above the old rows does not land in the next ones they jump to', async () => {
    const store = await opened()
    answer = server.hold()
    const late = store.dispatch(loadOlderHistory())
    store.dispatch(closeHistoryWindow())
    server.hold()()
    // An older page of the live list takes the one abort handle over, so the jump ends nothing.
    await store.dispatch(loadOlderMessages())
    await jump(store, 1500)
    answer()
    await late
    expectDrawn(store, 1400, 1600)
  })
})

describe('a page that arrives while the reader scrolls', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] }) })
  afterEach(() => { resetScrollQuiet(); vi.useRealTimers() })

  /** The reader scrolls for `ms` without a rest. */
  const scrollFor = async (ms: number) => {
    for (let t = 0; t < ms; t += 50) {
      noteUserScrollActivity()
      await vi.advanceTimersByTimeAsync(50)
    }
  }
  const rest = () => vi.advanceTimersByTimeAsync(OLDER_FLUSH_QUIET_MS + 50)

  it.each([
    ['above', 700, loadOlderHistory, run(600, 800), run(500, 800)],
    ['below', 700, loadNewerHistory, run(600, 800), run(600, 900)],
    ['that reaches the live list', 2750, loadNewerHistory, run(2650, 2850), run(2650, 3000)],
  ] as const)('the one %s lands once the scroller rests', async (_which, i, load, before, after) => {
    const store = await opened(i)
    const landing = store.dispatch(load())
    await scrollFor(OLDER_FLUSH_MAX_WAIT_MS / 2)
    expect(mids(drawn(store))).toEqual(before)
    await rest()
    await landing
    expect(mids(drawn(store))).toEqual(after)
  })
})

describe('reasoning, which only this browser holds', () => {
  const thought = (mid: string) => ({ msg: { role: 'thinking', content: `about ${mid}`, cls: '', meta: { clientTs: mid } } as ChatMessage, anchor: { mid } })
  /** The rows that have their reasoning in front of them. */
  const explained = (store: Store) => drawn(store).flatMap((m, i, rows) => (m.role === 'thinking' ? [rows[i + 1].meta?.mid] : []))

  it('is in the window with its row, and waits for that row again when the window closes', async () => {
    const store = await opened(2650, { thinkingOrphans: { [SLOT]: [thought('m-2501'), thought('m-2651'), thought('m-2801')] } })
    expect(explained(store)).toEqual(['m-2651'])
    await older(store)
    await newer(store)
    expect(explained(store)).toEqual(['m-2501', 'm-2651', 'm-2801'])
    store.dispatch(closeHistoryWindow())
    expect(explained(store)).toEqual([])

    await jump(store, 2750)
    while (historyWindowOf(chat(store))) await newer(store)
    expect(explained(store)).toEqual(['m-2651', 'm-2801'])
  })
})

describe('an edit made from the window', () => {
  const edited = { role: 'user', content: 'edited', cls: 'msg msg-u', ts: '2026-12-04T00:00:00Z', meta: { clientTs: 7 } } as ChatMessage

  it('ends the chat at the edited row, and the rows above it page on', async () => {
    const store = await opened()
    store.dispatch(truncateAfterIndex(100))
    store.dispatch(appendMessage(edited))
    expect(historyWindowOf(chat(store))).toBeNull()
    expect(mids(chat(store).messages.slice(0, -1))).toEqual(run(600, 700))
    expect(chat(store).messages.at(-1)).toMatchObject({ content: 'edited' })
    server.rewindTo(700)
    server.reads.length = 0
    await store.dispatch(loadOlderMessages()).unwrap()
    expect(asked()).toEqual([{ limit: '100', before: '600' }])
    expect(mids(chat(store).messages.slice(0, -1))).toEqual(run(500, 700))
  })

  it('a refused one is taken back whole', async () => {
    const store = await opened()
    const before = chat(store)
    const held = heldChat(before)
    store.dispatch(truncateAfterIndex(100))
    store.dispatch(appendMessage(edited))
    store.dispatch(restoreHeldChat(held!))
    expectDrawn(store, 600, 800)
    expect(mids(chat(store).messages)).toEqual(run(2900, 3000))
    expect(chat(store)).toMatchObject({ slotHasMore: true, slotOldestIndex: 2900, slotCursorKey: SLOT })
    // Both lists still read on from where they were.
    await older(store)
    expectDrawn(store, 500, 800)
  })

  it('a refusal for a chat that is no longer open touches nothing', async () => {
    const store = await opened()
    const held = heldChat(chat(store))
    store.dispatch({ type: 'chat/setActiveSlot', payload: 'other' })
    const before = chat(store)
    store.dispatch(restoreHeldChat(held!))
    expect(chat(store)).toEqual(before)
  })
})
