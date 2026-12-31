/** Opening a chat that is mid-turn must keep the rows the gateway pushed while
 *  its page was in flight. The page is read at one instant, so a segment or tool
 *  row pushed after that read is in the view (the live frame reduced it) and not
 *  on the page; the switch used to keep only the trailing reply and the user's
 *  own sends, so those rows vanished until the turn's end refresh.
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

import chatReducer, { appendQueuedMessage, loadOlderMessages, switchSlot, sseChatMessage } from './chatSlice'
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
const rows = (store: Store) => store.getState().chat.messages.map(m => `${m.role}:${m.content}`)

const USER: Row = { role: 'user', content: 'q', cls: 'msg msg-u', ts: TS, meta: { mid: 'u1' } }
const SEGMENT: Row = { role: 'assistant', content: 'abcde', cls: 'msg msg-a', ts: TS, meta: { mid: 'a1' } }
const TOOL: Row = { role: 'tool', content: 'ls', cls: 'msg msg-t', ts: TS, meta: { mid: 't1', tool_call_id: 'c1' } }
// A stop card as `turn_stop` writes it: its JSON `cls` is its meta, the live frame adds the
// row's `mid`, and the page rebuilds its meta from the `cls` alone, so its copy has none.
const STOP_META = { kind: 'stop_event', id: 'stop-1', state: 'stopping' }
const STOP: Row = { role: 'system', content: JSON.stringify(STOP_META), cls: JSON.stringify(STOP_META), ts: TS, meta: { ...STOP_META, mid: 's9' } }
const STOP_ON_PAGE: Row = { ...STOP, meta: STOP_META }
const stopStates = (store: Store) => store.getState().chat.messages
  .filter(m => m.meta?.kind === 'stop_event').map(m => m.meta?.state)
const fold = (seq: number): Row => ({ role: 'streaming', content: 'abcde'.slice(0, seq), cls: 'msg msg-a', seq, gen: GEN })
const live = (store: Store, row: Row) => store.dispatch(sseChatMessage({ slot: A, role: row.role, content: row.content, cls: row.cls, ts: row.ts, meta: row.meta }))

/** A is on screen and streaming 'abc'; the person leaves for B and 'de' arrives meanwhile. */
async function streamingAway(): Promise<Store> {
  const store = makeStore()
  PAGES[A] = [USER]
  RUNNING[A] = true
  await store.dispatch(switchSlot(A))
  live(store, USER)
  flush(store, A, 1, 3)
  await store.dispatch(switchSlot(B))
  flush(store, A, 4, 5)
  return store
}

describe('switchSlot.fulfilled keeps the rows live frames added while its page was in flight', () => {
  beforeEach(() => {
    PAGES = { [B]: [{ role: 'user', content: 'b', cls: 'msg msg-u', ts: TS, meta: { mid: 'b1' } }] }
    RUNNING = {}
    DURING_FETCH = {}
  })

  it('keeps a finalized segment and its tool row beside the live reply', async () => {
    const store = await streamingAway()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
    flush(store, A, 7, 7)
    expect(rows(store).at(-1)).toBe('streaming:fg')
  })

  it('keeps the segment and the tool row when the tool is the newest row', async () => {
    const store = await streamingAway()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
  })

  it('keeps them when the chat had no cached rows to restore', async () => {
    const store = makeStore()
    PAGES[A] = [USER, fold(5)]
    RUNNING[A] = true
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
  })

  it('does not draw a row twice when the page already carries it', async () => {
    const store = await streamingAway()
    PAGES[A] = [USER, SEGMENT, TOOL, { role: 'streaming', content: 'f', cls: 'msg msg-a', seq: 6, gen: GEN }]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('draws a stop card the page also holds once, and its settlement updates it', async () => {
    const store = await streamingAway()
    PAGES[A] = [USER, SEGMENT, TOOL, STOP_ON_PAGE]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      live(store, STOP)
    }

    await store.dispatch(switchSlot(A))

    expect(stopStates(store)).toEqual(['stopping'])
    live(store, { ...STOP, meta: { ...STOP.meta, state: 'stopped' } })
    expect(stopStates(store)).toEqual(['stopped'])
  })

  it('keeps a stop card pressed after the page was read', async () => {
    const store = await streamingAway()
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      live(store, STOP)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', `system:${STOP.content}`])
  })

  it('leaves another JSON-class row to the page, which holds it without its mid', async () => {
    const store = await streamingAway()
    const note = JSON.stringify({ kind: 'notice', text: 'n' })
    const NOTE: Row = { role: 'system', content: 'n', cls: note, ts: TS, meta: { kind: 'notice', text: 'n', mid: 'n1' } }
    PAGES[A] = [USER, SEGMENT, TOOL, { ...NOTE, meta: { kind: 'notice', text: 'n' } }]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
      live(store, NOTE)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls', 'system:n'])
  })

  it('does not carry a cached row the page no longer holds', async () => {
    const store = await streamingAway()
    // The segment and its tool row reached the cache while the chat was off screen, and the
    // server's transcript no longer holds them: the page is the authority for rows the view
    // held when the switch began.
    live(store, SEGMENT)
    live(store, TOOL)
    PAGES[A] = [USER]
    RUNNING[A] = false

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q'])
  })

  it('keeps the live rows when a queued send was on screen before the switch', async () => {
    const store = makeStore()
    PAGES[A] = [USER]
    RUNNING[A] = true
    await store.dispatch(switchSlot(A))
    live(store, USER)
    flush(store, A, 1, 3)
    store.dispatch(appendQueuedMessage({ slot: A, content: 'next', ts: TS, queue_id: 'q1', meta: { sendId: 's1' } }))
    await store.dispatch(switchSlot(B))
    flush(store, A, 4, 5)
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      live(store, SEGMENT)
      live(store, TOOL)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store).filter(r => !r.startsWith('queued:'))).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
  })

  it('leaves older rows another read wrote meanwhile above the page', async () => {
    const store = await streamingAway()
    const older: Row[] = [
      { role: 'user', content: 'p', cls: 'msg msg-u', ts: TS, meta: { mid: 'o1' } },
      { role: 'assistant', content: 'old', cls: 'msg msg-a', ts: TS, meta: { mid: 'o2' } },
    ]
    PAGES[A] = [USER, fold(5)]
    DURING_FETCH[A] = () => {
      store.dispatch(loadOlderMessages.fulfilled({ slot: A, messages: older, hasMore: false, nextBefore: 0, total: 4 } as never, 'older', undefined))
      live(store, SEGMENT)
      live(store, TOOL)
      flush(store, A, 6, 6)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:p', 'assistant:old', 'user:q', 'assistant:abcde', 'tool:ls', 'streaming:f'])
  })

  it('keeps the run a live row shows when the page reads the chat idle', async () => {
    const store = makeStore()
    PAGES[A] = [USER]
    DURING_FETCH[A] = () => {
      flush(store, A, 1, 5)
      live(store, SEGMENT)
      live(store, TOOL)
    }

    await store.dispatch(switchSlot(A))

    expect(rows(store)).toEqual(['user:q', 'assistant:abcde', 'tool:ls'])
    expect(store.getState().chat.slotRunning).toBe(true)
  })
})
