/** A refresh of the open chat must keep the rows the gateway pushed while its
 *  page was in flight. The page is read at one instant, so a segment or tool row
 *  pushed after that read is in the view (the live frame reduced it) and not on
 *  the page. The open chat is re-read mid-turn when its tab comes back from the
 *  background (`paneResync`), when a chunk watch joins (`chunk_watch_ack`) and on
 *  a Regenerate swap; the refresh kept only the person's own sends and the
 *  trailing reply, so those rows vanished until the turn's end refresh.
 *
 *  Frames are the ones the gateway writes: a pre-tool segment is flushed as an
 *  `assistant` `chat_message` carrying `meta.mid` (`_flush_segment`), then the
 *  tool row follows as a `tool` `chat_message`; the page folds the open segment's
 *  chunk rows into one `streaming` row with its `seq` and `gen`
 *  (`_prepare_messages_scoped`). */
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

import chatReducer, { refreshSlot, switchSlot, sseChatMessage } from './chatSlice'
import { streamFlush } from './streamFlush'

const A = 'slot-a'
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
const rows = (store: Store) => store.getState().chat.messages.map(m => `${m.role}:${m.content}`)

const USER: Row = { role: 'user', content: 'q', cls: 'msg msg-u', ts: TS, meta: { mid: 'u1' } }
const SEGMENT: Row = { role: 'assistant', content: 'abcde', cls: 'msg msg-a', ts: TS, meta: { mid: 'a1' } }
const TOOL: Row = { role: 'tool', content: 'ls', cls: 'msg msg-t', ts: TS, meta: { mid: 't1', tool_call_id: 'c1' } }
const STOP_META = { kind: 'stop_event', id: 'stop-1', state: 'stopping' }
const STOP: Row = { role: 'system', content: JSON.stringify(STOP_META), cls: JSON.stringify(STOP_META), ts: TS, meta: { ...STOP_META, mid: 's9' } }
const fold = (seq: number): Row => ({ role: 'streaming', content: 'abcde'.slice(0, seq), cls: 'msg msg-a', seq, gen: GEN })
const live = (store: Store, row: Row) => store.dispatch(sseChatMessage({ slot: A, role: row.role, content: row.content, cls: row.cls, ts: row.ts, meta: row.meta }))

/** A is open and streaming 'abcde'. */
async function streamingOnScreen(): Promise<Store> {
  const store = makeStore()
  PAGES[A] = [USER]
  RUNNING[A] = true
  await store.dispatch(switchSlot(A))
  live(store, USER)
  flush(store, A, 1, 5)
  return store
}

describe('refreshSlot.fulfilled keeps the rows live frames added while its page was in flight', () => {
  beforeEach(() => {
    PAGES = {}
    RUNNING = {}
    DURING_FETCH = {}
  })

  it('keeps a stop card below the streaming reply it followed', async () => {
    const store = await streamingOnScreen()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, STOP)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'streaming:abcde', `system:${STOP.content}`])
  })

  it('keeps a finalized segment and its tool row beside the live reply', async () => {
    const store = await streamingOnScreen()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
    flush(store, A, 7, 7)
    expect(rows(store).at(-1)).toBe('streaming:fg')
  })

  it('keeps the segment and the tool row when the tool is the newest row', async () => {
    const store = await streamingOnScreen()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
  })

  it('keeps a tool row pushed after a segment the page already holds', async () => {
    const store = await streamingOnScreen()
    live(store, SEGMENT)
    PAGES[A] = [USER, SEGMENT]
    DURING_FETCH[A] = () => {
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('does not draw a row twice when the page already carries it', async () => {
    const store = await streamingOnScreen()
    PAGES[A] = [USER, SEGMENT, TOOL, { role: 'streaming', content: 'f', cls: 'msg msg-a', seq: 6, gen: GEN }]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('keeps a live row below the page rows the view had missed', async () => {
    const store = makeStore()
    PAGES[A] = [USER]
    RUNNING[A] = true
    await store.dispatch(switchSlot(A))
    PAGES[A] = [USER, SEGMENT, TOOL]
    DURING_FETCH[A] = () => {
      live(store, { role: 'tool', content: 'pwd', cls: 'msg msg-t', ts: TS, meta: { mid: 't2', tool_call_id: 'c2' } })
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'tool:pwd'])
  })

  it('keeps the live run state over an idle page read before the turn its rows came from', async () => {
    const store = makeStore()
    PAGES[A] = [USER]
    RUNNING[A] = false
    await store.dispatch(switchSlot(A))
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      flush(store, A, 6, 6)
    }

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'streaming:f'])
    expect(store.getState().chat.slotRunning).toBe(true)
  })

  it('lands exactly the page when no live frame arrived during the read', async () => {
    const store = await streamingOnScreen()
    live(store, SEGMENT)
    live(store, TOOL)
    flush(store, A, 6, 6)
    PAGES[A] = [USER, SEGMENT, TOOL, { role: 'streaming', content: 'f', cls: 'msg msg-a', seq: 6, gen: GEN }]

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('does not carry a row the view held before the refresh that the page no longer holds', async () => {
    const store = await streamingOnScreen()
    live(store, SEGMENT)
    live(store, TOOL)
    PAGES[A] = [USER]
    RUNNING[A] = false

    await store.dispatch(refreshSlot(A))

    expect(rows(store)).toEqual(['user:q'])
  })
})
