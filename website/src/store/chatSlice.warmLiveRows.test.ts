/** A background pane's re-read (`warmSlotCache`) and a pane's first page
 *  (`hydrateSlotMessages`) must not show a reply segment twice.
 *  The page is read at one instant, so it can still fold a reply's first segment
 *  into one `streaming` row after a live frame finalized that segment in the pane's
 *  cache (`assistant` row with `meta.mid`) and added the tool row after it. The
 *  reducer keeps those rows; it must drop the page's older fold of the same text,
 *  or the pane draws the text twice and the next chunk lands above the segment.
 *
 *  Frames are the ones the gateway writes: a pre-tool segment is flushed as an
 *  `assistant` `chat_message` carrying `meta.mid` (`_flush_segment`), then the tool row
 *  as a `tool` `chat_message`; the page folds the open segment's chunk rows into one
 *  `streaming` row with its `seq` and `gen` (`_prepare_messages_scoped`). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

type Row = { role: string; content: string; cls: string; ts?: string; seq?: number; gen?: string; meta?: Record<string, unknown> }

let PAGES: Record<string, Row[]> = {}
let RUNNING: Record<string, boolean> = {}
let DURING_FETCH: Record<string, (() => void) | null> = {}

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn((slot: string) => {
      const messages = [...(PAGES[slot] ?? [])]
      const fire = DURING_FETCH[slot]
      if (fire) {
        DURING_FETCH[slot] = null
        fire()
      }
      return Promise.resolve({
        key: slot, messages, has_more: false, next_before: 0, total: messages.length, running: RUNNING[slot] ?? false, queue: [],
      })
    }),
  },
}))

import chatReducer, { warmSlotCache, switchSlot, sseChatMessage, hydrateSlotMessages } from './chatSlice'
import { streamFlush } from './streamFlush'

const A = 'slot-a'
const B = 'slot-b'
const GEN = 'g1'
const TS = '2026-12-05T17:00:00.000Z'
const piece = (seq: number) => 'abcdefgh'[seq - 1]

const makeStore = () => configureStore({
  reducer: { chat: chatReducer },
  middleware: getDefault => getDefault({ immutableCheck: false, serializableCheck: false }),
})
type Store = ReturnType<typeof makeStore>

const flush = (store: Store, slot: string, from: number, to: number) => {
  const seqs = Array.from({ length: to - from + 1 }, (_, i) => from + i)
  store.dispatch(streamFlush({
    slots: [{ slot, content: { text: seqs.map(piece).join(''), seq: to, gen: GEN, parts: seqs.map(seq => ({ seq, text: piece(seq) })) } }],
    subagents: [],
    recency: [],
  }))
}
const cache = (store: Store) => (store.getState().chat.slotMessages?.[A] ?? []).map(m => `${m.role}:${m.content}`)

const USER: Row = { role: 'user', content: 'q', cls: 'msg msg-u', ts: TS, meta: { mid: 'u1' } }
const SEGMENT: Row = { role: 'assistant', content: 'abcde', cls: 'msg msg-a', ts: TS, meta: { mid: 'a1' } }
const TOOL: Row = { role: 'tool', content: 'ls', cls: 'msg msg-t', ts: TS, meta: { mid: 't1', tool_call_id: 'c1' } }
const fold = (seq: number): Row => ({ role: 'streaming', content: 'abcde'.slice(0, seq), cls: 'msg msg-a', seq, gen: GEN })
const live = (store: Store, row: Row) => store.dispatch(sseChatMessage({ slot: A, role: row.role, content: row.content, cls: row.cls, ts: row.ts, meta: row.meta }))

/** B is open; A is a background pane, running and streaming 'abcde'. */
async function backgroundStreaming(): Promise<Store> {
  const store = makeStore()
  PAGES[B] = []
  await store.dispatch(switchSlot(B))
  PAGES[A] = [USER]
  RUNNING[A] = true
  await store.dispatch(warmSlotCache(A))
  live(store, USER)
  flush(store, A, 1, 5)
  return store
}

describe('a pane read mid-turn keeps the live rows and shows each reply segment once', () => {
  beforeEach(() => { PAGES = {}; RUNNING = {}; DURING_FETCH = {} })

  it('segment + tool row + new streaming row', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => { live(store, SEGMENT); live(store, TOOL); flush(store, A, 6, 6) }
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('segment + tool row, tool newest', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => { live(store, SEGMENT); live(store, TOOL) }
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
    flush(store, A, 6, 6)
    expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('a shorter fold of the same reply (seq 3) is also replaced by the finalized segment', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(3)]
    DURING_FETCH[A] = () => { live(store, SEGMENT); live(store, TOOL) }
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
  })

  it('a page fold the tab has not finalized stays', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(5)]
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toEqual(['user:q', 'streaming:abcde'])
  })

  it('leaves the open chat alone', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => { live(store, SEGMENT); live(store, TOOL) }
    await store.dispatch(warmSlotCache(A))
    expect(store.getState().chat.messages).toEqual([])
  })

  it('a later segment that shares the fold\'s prefix does not take the fold\'s place', async () => {
    const store = await backgroundStreaming()
    PAGES[A] = [USER, fold(1)]
    DURING_FETCH[A] = () => {
      live(store, TOOL)
      live(store, { role: 'assistant', content: 'another', cls: 'msg msg-a', ts: TS, meta: { mid: 'a2' } })
    }
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toContain('streaming:a')
  })

  it('tool row after a segment the page holds', async () => {
    const store = await backgroundStreaming()
    live(store, SEGMENT)
    PAGES[A] = [USER, SEGMENT]
    DURING_FETCH[A] = () => { live(store, TOOL); flush(store, A, 6, 6) }
    await store.dispatch(warmSlotCache(A))
    expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  describe('hydrateSlotMessages (a pane mounting onto a running chat)', () => {
    /** B is open; pane A has only live frames so far, then its first page lands. */
    const paneWithLiveFrames = async (): Promise<Store> => {
      const store = makeStore()
      PAGES[B] = []
      await store.dispatch(switchSlot(B))
      live(store, USER)
      flush(store, A, 1, 5)
      return store
    }
    const hydrate = (store: Store, messages: Row[]) => store.dispatch(hydrateSlotMessages({
      slot: A, messages: messages as never, hasMore: false, running: true, total: messages.length,
    }))

    it('segment + tool row + new chunk landed before the page: no second copy of the segment', async () => {
      const store = await paneWithLiveFrames()
      live(store, SEGMENT); live(store, TOOL); flush(store, A, 6, 6)
      hydrate(store, [USER, fold(5)])
      expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
    })

    it('segment + tool row landed before the page, no new chunk: no second copy of the segment', async () => {
      const store = await paneWithLiveFrames()
      live(store, SEGMENT); live(store, TOOL)
      hydrate(store, [USER, fold(5)])
      expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
    })

    it('a later segment that shares the fold\'s prefix does not take the fold\'s place', async () => {
      const store = await paneWithLiveFrames()
      live(store, TOOL)
      live(store, { role: 'assistant', content: 'another', cls: 'msg msg-a', ts: TS, meta: { mid: 'a2' } })
      hydrate(store, [USER, fold(1)])
      expect(cache(store)).toContain('streaming:a')
    })

    it.each([
      ['a bounded page', true],
      ['a held window with older rows behind it', false],
    ])('a wider page over %s: no second copy of the segment', async (_name, bounded) => {
      const store = makeStore()
      PAGES[B] = []
      await store.dispatch(switchSlot(B))
      store.dispatch(hydrateSlotMessages({ slot: A, messages: [USER] as never, hasMore: true, bounded, running: true, total: 2 }))
      live(store, USER); flush(store, A, 1, 5)
      live(store, SEGMENT); live(store, TOOL); flush(store, A, 6, 6)
      hydrate(store, [USER, fold(5)])
      expect(cache(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
    })

    it('a fold the pane has not finalized still takes the live row', async () => {
      const store = await paneWithLiveFrames()
      hydrate(store, [USER, fold(5)])
      expect(cache(store)).toEqual(['user:q', 'streaming:abcde'])
    })
  })
})
