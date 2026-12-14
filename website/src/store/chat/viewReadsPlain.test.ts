import { describe, it, expect, vi } from 'vitest'
import { freeze } from 'immer'

vi.mock('../../utils/structuralEqual', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../utils/structuralEqual')>()
  return { ...real, jsonEqual: vi.fn(real.jsonEqual) }
})

import chatReducer, { loadOlderMessages, refreshSlot } from '../chatSlice'
import { jsonEqual } from '../../utils/structuralEqual'
import type { ChatMessage, ChatState } from './state'

// A long chat's tab holds thousands of rows, and two actions used to cost more
// the more rows it held: the end-of-turn refresh and "Load earlier messages".
// Both read the loaded view; read through the Immer draft, every row they touch
// becomes a draft of its own. These pin that both read the plain rows instead,
// so the rows they keep stay the same objects and are never compared field by
// field, while what they keep and drop stays the same.

const row = (i: number, role = i % 2 ? 'assistant' : 'user'): ChatMessage => ({
  role,
  content: `message ${i} ` + 'x'.repeat(40),
  cls: 'msg',
  ts: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
  meta: { mid: `mid-${i}`, extra: { n: i, tags: ['a', 'b'] } },
} as ChatMessage)

/** A chat state holding `view` for slot S, frozen as the store holds it. */
const stateWith = (view: ChatMessage[]): ChatState => {
  const base = chatReducer(undefined, { type: '@@init' })
  return freeze({ chat: { ...base, activeSlot: 'S', messages: view } }, true).chat
}

describe('reading the loaded view', () => {
  it('an end-of-turn refresh keeps the rows above its page as the same objects without comparing them', () => {
    const view = Array.from({ length: 2000 }, (_, i) => row(i))
    const state = stateWith(view)
    // The refresh page: the newest 50 rows as the server sends them, new objects.
    const page = structuredClone(view.slice(-50))
    const payload = {
      key: 'S', messages: page, hasMore: true, nextBefore: 1950, total: 2000,
      running: false, stopping: false, queue: [], context: undefined,
      refreshSeq: 1, liveFrameSeqAtDispatch: state.liveFrameSeq ?? 0,
      idsAtDispatch: view.map(m => String(m.meta?.mid)),
    }
    vi.mocked(jsonEqual).mockClear()
    const out = chatReducer(state, refreshSlot.fulfilled(payload as never, 'r', 'S'))
    expect(out.messages).toHaveLength(2000)
    // Unchanged: every row, the page's included, is handed back as the store's own object.
    expect(out.messages.every((m, i) => m === view[i])).toBe(true)
    // Only the page's 50 new objects are compared field by field; the 1,950
    // rows kept above the page reach the comparison as the very same objects.
    const deep = vi.mocked(jsonEqual).mock.calls.filter(([a, b]) => a !== b)
    expect(deep.length).toBeLessThanOrEqual(page.length)
  })

  it('"Load earlier messages" prepends the older page, drops rows the view already holds, and keeps the view as is', () => {
    const view = Array.from({ length: 300 }, (_, i) => row(i + 500))
    const state = stateWith(view)
    // The older page overlaps the view by two rows (a redelivered mid) and
    // carries one row with no mid, which can never count as a redelivery.
    const older = [...structuredClone(Array.from({ length: 500 }, (_, i) => row(i))), structuredClone(view[0]), structuredClone(view[1])]
    const noMid = { role: 'notice', content: 'no id', cls: 'msg', ts: '2026-01-01T00:00:00.500Z' } as ChatMessage
    older.splice(10, 0, noMid)
    const out = chatReducer(state, loadOlderMessages.fulfilled(
      { slot: 'S', messages: older, hasMore: true, nextBefore: 0 } as never, 'r', undefined as never))
    expect(out.messages).toHaveLength(501 + 300)
    expect(out.messages.slice(501).every((m, i) => m === view[i])).toBe(true)
    expect(out.messages.filter(m => m.meta?.mid === 'mid-500')).toHaveLength(1)
    expect(out.messages[10]).toEqual(noMid)
  })
})
