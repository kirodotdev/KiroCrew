/**
 * The page selects `chat.history` and `chat.slotHistory` by reference, so an
 * update that changes neither must hand back the same array: a new one
 * re-renders the whole chat page for nothing.
 */
import { describe, it, expect } from 'vitest'
import chatReducer, { fetchHistory } from '../chatSlice'
import { pushHistory, withoutKey } from './runState'
import { evictSlotState } from './slotResidue'
import type { ChatState } from './state'

const fulfilled = (sessions: unknown[], append = false) =>
  fetchHistory.fulfilled({ sessions, hasMore: false, offset: 0, append } as never, 'req', append)

describe('fetchHistory keeps an unchanged list', () => {
  const rows = [{ key: 'dashboard_chat-1-1790000000', title: 'One' }]

  it('keeps the array when a refetch returns the same rows', () => {
    const first = chatReducer(undefined, fulfilled(rows))
    const again = chatReducer(first, fulfilled(rows.map(r => ({ ...r }))))
    expect(again.history).toBe(first.history)
  })

  it('takes the new rows when the refetch differs', () => {
    const first = chatReducer(undefined, fulfilled(rows))
    const next = chatReducer(first, fulfilled([{ key: 'dashboard_chat-2-1790000100', title: 'Two' }]))
    expect(next.history).not.toBe(first.history)
    expect(next.history.map(s => s.key)).toEqual(['dashboard_chat-2-1790000100'])
  })

  it('stores the rows when the state holds no history yet', () => {
    const bare = { ...chatReducer(undefined, { type: 'init' }), history: undefined } as unknown as ChatState
    const next = chatReducer(bare, fulfilled(rows))
    expect(next.history.map(s => s.key)).toEqual([rows[0].key])
  })

  it('appends a page', () => {
    const first = chatReducer(undefined, fulfilled(rows))
    const next = chatReducer(first, fulfilled([{ key: 'dashboard_chat-3-1790000200', title: 'Three' }], true))
    expect(next.history.map(s => s.key)).toEqual([rows[0].key, 'dashboard_chat-3-1790000200'])
  })
})

describe('navigation MRU helpers keep an unchanged list', () => {
  it('withoutKey returns the list itself when the key is absent', () => {
    const list = ['a', 'b']
    expect(withoutKey(list, 'c')).toBe(list)
    expect(withoutKey(list, 'a')).toEqual(['b'])
  })

  it('pushHistory returns the list itself when the key is already newest', () => {
    const list = ['a', 'b']
    expect(pushHistory(list, 'b')).toBe(list)
    expect(pushHistory(list, 'a')).toEqual(['b', 'a'])
    expect(pushHistory(['b', 'a', 'b'], 'b')).toEqual(['a', 'b'])
  })

  it('evicting a slot the MRU does not hold keeps the MRU', () => {
    const state = { ...chatReducer(undefined, { type: 'init' }), slotHistory: ['a', 'b'] } as ChatState
    const before = state.slotHistory
    evictSlotState(state, 'gone')
    expect(state.slotHistory).toBe(before)
    evictSlotState(state, 'a')
    expect(state.slotHistory).toEqual(['b'])
  })

  it('evicting a slot drops its conductor mode suggestion', () => {
    const state = { ...chatReducer(undefined, { type: 'init' }), crewModeSuggestions: { a: { ts: 1 }, b: { ts: 2 } } } as ChatState
    evictSlotState(state, 'a')
    expect(state.crewModeSuggestions).toEqual({ b: { ts: 2 } })
  })
})
