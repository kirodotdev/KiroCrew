/**
 * Every live chat frame runs whole-list reads over the rows its slot holds: the
 * redelivery guard, the role scans, the optimistic-echo walk. Read through the
 * Immer draft each of those rows mints a proxy for itself and one for its
 * `meta`, so a long session pays several times the scan's real cost on every
 * frame. The appliers hand those reads the PLAIN rows and keep every write on
 * the draft.
 *
 * The rule is what is pinned here, not a wall-clock budget: a draft reaching a
 * read-only transcript predicate is the defect, and the reads that must NOT be
 * moved to the plain view are pinned by the behaviour they would break.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

/** Each call of the redelivery guard: whether it was handed a draft, and how
 *  many rows it saw (a base array emptied by a reassignment would read as
 *  "plain" too, so the length is part of the proof). */
const scans = vi.hoisted(() => ({ calls: [] as Array<{ draft: boolean; rows: number }> }))

vi.mock('./chat/transcript', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./chat/transcript')>()
  const { isDraft } = await import('@reduxjs/toolkit')
  return {
    ...actual,
    isRedeliveredMessage: ((msgs, meta) => {
      scans.calls.push({ draft: isDraft(msgs), rows: msgs.length })
      return actual.isRedeliveredMessage(msgs, meta)
    }) satisfies typeof actual.isRedeliveredMessage,
  }
})

import chatReducer, { appendMessage, setActiveSlot, sseChatMessage, switchSlot } from './chatSlice'
import { streamFlush } from './streamFlush'

const ACTIVE = 'chat-active'
const BG = 'chat-bg'

function makeStore() {
  const store = configureStore({
    reducer: { chat: chatReducer },
    middleware: (getDefault) => getDefault({ serializableCheck: false, immutableCheck: false }),
  })
  store.dispatch(setActiveSlot(ACTIVE))
  return store
}
type Store = ReturnType<typeof makeStore>
const active = (store: Store) => store.getState().chat.messages
const pane = (store: Store) => store.getState().chat.slotMessages[BG] ?? []

/** One `streamFlush` as the socket lands it: this slot's buffered reasoning
 *  and its buffered answer text, in that order, in ONE dispatch. */
const flush = (slot: string, thinking: string | undefined, text: string, seq: number) =>
  streamFlush({
    slots: [{ slot, ...(thinking ? { thinking } : {}), content: { text, seq, gen: undefined, parts: [{ seq, text }] } }],
    subagents: [],
    recency: [],
  })

describe('live frame appliers read plain rows', () => {
  beforeEach(() => { scans.calls = [] })

  it('still drops a redelivered ACTIVE frame, and never scans the draft', () => {
    const store = makeStore()
    const frame = { slot: ACTIVE, role: 'assistant', content: 'answer', ts: '2026-01-01T00:00:01Z', meta: { mid: 'mid-1' } }
    store.dispatch(sseChatMessage({ slot: ACTIVE, role: 'tool', content: 'ran', meta: { mid: 'mid-0' } }))
    store.dispatch(sseChatMessage(frame))
    expect(active(store).map(m => m.role)).toEqual(['tool', 'assistant'])

    store.dispatch(sseChatMessage(frame))

    expect(active(store).map(m => m.role)).toEqual(['tool', 'assistant'])
    expect(store.getState().chat._redeliveredFramesDropped).toBe(1)
    // Guard against a vacuous pass: the guard really ran, on the real list.
    expect(scans.calls).toHaveLength(3)
    expect(scans.calls.map(c => c.draft)).toEqual([false, false, false])
    expect(scans.calls.at(-1)?.rows).toBe(2)
  })

  it('still drops a redelivered BACKGROUND frame, and never scans the draft', () => {
    const store = makeStore()
    const frame = { slot: BG, role: 'assistant', content: 'answer', ts: '2026-01-01T00:00:01Z', meta: { mid: 'bg-1' } }
    store.dispatch(sseChatMessage({ slot: BG, role: 'tool', content: 'ran', meta: { mid: 'bg-0' } }))
    store.dispatch(sseChatMessage(frame))
    expect(pane(store).map(m => m.role)).toEqual(['tool', 'assistant'])

    store.dispatch(sseChatMessage(frame))

    expect(pane(store).map(m => m.role)).toEqual(['tool', 'assistant'])
    expect(scans.calls.map(c => c.draft)).toEqual([false, false, false])
    expect(scans.calls.at(-1)?.rows).toBe(2)
  })

  it.each([{ background: false }, { background: true }])(
    'still reconciles the optimistic user bubble instead of pushing a second one: %j',
    ({ background }) => {
      const store = makeStore()
      const sendId = 'send-1'
      store.dispatch(appendMessage({ role: 'user', content: 'hello', cls: '', ts: '2026-01-01T00:00:00Z', meta: { sendId, optimistic: true } }))
      if (background) store.dispatch(switchSlot.pending('req-switch', 'elsewhere'))

      store.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'user', content: 'hello', ts: '2026-01-01T00:00:02Z', meta: { sendId, mid: 'mid-user' },
      }))

      const rows = background ? store.getState().chat.slotMessages[ACTIVE] ?? [] : active(store)
      expect(rows.map(m => m.role)).toEqual(['user'])
      // The scan reads the plain rows; the WRITE lands on the draft, so the
      // reconciled row carries the server identity and has lost its flag.
      expect(rows[0].meta?.mid).toBe('mid-user')
      expect(rows[0].meta?.optimistic).toBeUndefined()
      expect(rows[0].ts).toBe('2026-01-01T00:00:02Z')
    },
  )

  it.each([{ slot: ACTIVE }, { slot: BG }])('still keeps exactly one thinking row: %j', ({ slot }) => {
    const store = makeStore()
    store.dispatch(sseChatMessage({ slot, role: 'thinking', content: '' }))
    store.dispatch(sseChatMessage({ slot, role: 'thinking', content: '' }))

    const rows = slot === ACTIVE ? active(store) : pane(store)
    expect(rows.filter(m => m.role === 'thinking')).toHaveLength(1)
  })

  it.each([{ slot: ACTIVE }, { slot: BG }])(
    'keeps reasoning that arrived in the SAME dispatch as the chunk that follows it: %j',
    ({ slot }) => {
      // `streamFlush` lands this slot's reasoning chunk and its content chunk in
      // one dispatch, and the reasoning fills the empty placeholder IN PLACE --
      // so the base array still reads that row as empty. The chunk branch's
      // "drop the empty Thinking… placeholder" filter must therefore stay on the
      // draft: read plain, it deletes the reasoning that just arrived.
      const store = makeStore()
      store.dispatch(sseChatMessage({ slot, role: 'thinking', content: '' }))
      const rows0 = slot === ACTIVE ? active(store) : pane(store)
      expect(rows0.map(m => m.role)).toEqual(['thinking'])
      expect(rows0[0].content).toBe('')

      store.dispatch(flush(slot, 'because…', 'answer', 1))

      const rows = slot === ACTIVE ? active(store) : pane(store)
      expect(rows.map(m => m.role)).toEqual(['thinking', 'streaming'])
      expect(rows[0].content).toBe('because…')
      expect(rows[1].content).toBe('answer')
    },
  )

  it.each([{ slot: ACTIVE }, { slot: BG }])(
    'opens one streaming row for a batch and extends it on the next: %j',
    ({ slot }) => {
      const store = makeStore()
      store.dispatch(flush(slot, 'thought', 'one ', 1))
      store.dispatch(flush(slot, undefined, 'two', 2))

      const rows = slot === ACTIVE ? active(store) : pane(store)
      expect(rows.filter(m => m.role === 'streaming')).toHaveLength(1)
      expect(rows.find(m => m.role === 'streaming')?.content).toBe('one two')
    },
  )

  it('still drops the empty placeholder when the reasoning never arrived', () => {
    const store = makeStore()
    store.dispatch(sseChatMessage({ slot: ACTIVE, role: 'thinking', content: '' }))

    store.dispatch(flush(ACTIVE, undefined, 'answer', 1))

    expect(active(store).map(m => m.role)).toEqual(['streaming'])
  })
})
