/**
 * `slot_patch` frames: the gateway's one-row answer to a pin, rename, folder
 * move or close, sent instead of the full slot list to a tab that declared the
 * capability. The reducer must leave the sidebar exactly as the full list
 * would have, while touching only the named row.
 */
import { describe, it, expect, vi } from 'vitest'
import reducer, {
  sseSlots,
  sseSlotsPartial,
  sseSlotPatch,
  markSlotUnread,
  fetchSlots,
  removeSlotOptimistic,
  armConfirmedCloseHold,
  addSlotOptimistic,
} from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import type { ChatSlot } from '../types'

vi.mock('../api/client', () => ({
  api: { chatSlots: vi.fn(), chatMode: vi.fn() },
}))

const row = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({
  key, title: key, messages: 1, running: false, folder_id: '', pinned: false, ...extra,
})

// A complete list, the way the hook delivers one: the frame's `slotsPartial`
// label lands before its rows, and a frame without the label releases the
// boot-time unread hold so a removal drains the key's badge.
const loaded = () => reducer(reducer(undefined, sseSlotsPartial(false)), sseSlots([row('a'), row('b'), row('c')]))

describe('sseSlotPatch', () => {
  it('merges only the named fields into the named row', () => {
    const before = loaded()
    const after = reducer(before, sseSlotPatch({ slots: [{ key: 'b', pinned: true, title: 'Bee' }] }))
    const b = after.slots.find(s => s.key === 'b')!
    expect(b.pinned).toBe(true)
    expect(b.title).toBe('Bee')
    expect(b.messages).toBe(1)
    // Untouched rows keep their identity, so no other sidebar row re-renders.
    expect(after.slots[0]).toBe(before.slots[0])
    expect(after.slots[2]).toBe(before.slots[2])
    // Not a full snapshot: the pin reconciler's generation stays put.
    expect(after.slotsGeneration).toBe(before.slotsGeneration)
  })

  it('leaves an equal row alone', () => {
    const before = loaded()
    const after = reducer(before, sseSlotPatch({ slots: [{ key: 'a', pinned: false }] }))
    expect(after.slots).toBe(before.slots)
    expect(after.slotWriteSeq).toBe(before.slotWriteSeq)
  })

  it('reads an absent lineage_pending as false, so restating false is no write', () => {
    const before = loaded()
    const after = reducer(before, sseSlotPatch({ slots: [{ key: 'a', lineage_pending: false }] }))
    expect(after.slots).toBe(before.slots)
    expect(after.slotWriteSeq).toBe(before.slotWriteSeq)
  })

  it('clears a pending row when the patch says false', () => {
    const before = reducer(undefined, sseSlots([row('a', { lineage_pending: true })]))
    const after = reducer(before, sseSlotPatch({ slots: [{ key: 'a', lineage_pending: false }] }))
    expect(after.slots.find(s => s.key === 'a')!.lineage_pending).toBe(false)
  })

  it('drops a row for a key this tab does not hold', () => {
    const before = loaded()
    const after = reducer(before, sseSlotPatch({ slots: [{ key: 'zzz', pinned: true }] }))
    expect(after.slots).toBe(before.slots)
  })

  it.each([0, 1, 30, 100])('finds each row without walking the list for it, %i of 100 rows changed', changed => {
    // A sub-agent patch names every row, whether its counts moved or not. Here from
    // the last to the first, so a walk would pass rows nothing has written yet.
    const keys = Array.from({ length: 100 }, (_, i) => `s${i}`)
    const running = keys.map((_, i) => i >= keys.length - changed)
    let reads = 0
    const slots = keys.map(key => Object.defineProperty(row(key, { subagents_running: false }), 'key', {
      enumerable: true, get: () => { reads += 1; return key },
    }))
    const before = { ...loaded(), slots }
    const after = reducer(before, sseSlotPatch({ slots: keys.map((key, i) => ({ key, subagents_running: running[i] })).reverse() }))
    expect(reads).toBeLessThan(5 * keys.length)
    expect(after.slots.map(s => s.subagents_running)).toEqual(running)
    expect(after.slots.filter((s, i) => s === slots[i])).toHaveLength(keys.length - changed)
    expect(after.slots === before.slots).toBe(!changed)
  })

  it('applies a key named twice in one frame in the order it was named', () => {
    const after = reducer(loaded(), sseSlotPatch({
      slots: [{ key: 'a', pinned: true }, { key: 'a', pinned: false }, { key: 'b', title: 'x' }, { key: 'b', title: 'y' }],
    }))
    expect(after.slots.map(s => [s.pinned, s.title])).toEqual([[false, 'a'], [false, 'y'], [false, 'c']])
  })

  it('protects the patched value from an HTTP list that was already in flight', () => {
    let state = loaded()
    state = reducer(state, fetchSlots.pending('req-1', undefined))
    state = reducer(state, sseSlotPatch({ slots: [{ key: 'a', pinned: true }] }))
    // The reply was serialized before the pin and still says unpinned.
    state = reducer(state, fetchSlots.fulfilled([row('a'), row('b'), row('c')], 'req-1', undefined))
    expect(state.slots.find(s => s.key === 'a')!.pinned).toBe(true)
  })

  it('protects a remote removal from an HTTP list that was already in flight', () => {
    let state = loaded()
    state = reducer(state, fetchSlots.pending('req-1', undefined))
    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))
    expect(state.durablyRemoved).toEqual({ b: true })
    state = reducer(state, fetchSlots.fulfilled([row('a'), row('b'), row('c')], 'req-1', undefined))
    expect(state.slots.map(s => s.key)).toEqual(['a', 'c'])

    state = reducer(state, addSlotOptimistic(row('b')))
    expect(state.slots.map(s => s.key)).toEqual(['a', 'c', 'b'])
    expect(state.durablyRemoved).toEqual({})
  })

  it('allows a WebSocket list to show a same-key replacement after a remote removal', () => {
    let state = loaded()
    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))
    expect(state.durablyRemoved).toEqual({ b: true })
    state = reducer(state, sseSlots([row('a'), row('b', { title: 'replacement' }), row('c')]))
    expect(state.slots.find(s => s.key === 'b')?.title).toBe('replacement')
    expect(state.durablyRemoved).toEqual({})
  })

  it('removes a closed key and tears down its unread state like a full list', () => {
    let state = loaded()
    state = reducer(state, markSlotUnread('b'))
    const before = state
    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))
    expect(state.slots.map(s => s.key)).toEqual(['a', 'c'])
    expect(state.slots[0]).toBe(before.slots[0])
    expect(state.unreadSlots).not.toContain('b')
  })

  it('re-states orphaned parents carried beside a removal', () => {
    let state = reducer(undefined, sseSlots([
      row('conductor'),
      row('worker', { parent: { slot: 'conductor', key: 'conductor' } } as Partial<ChatSlot>),
    ]))
    state = reducer(state, sseSlotPatch({
      slots: [{ key: 'worker', parent: { slot: 'conductor', key: null } } as never],
      removed: ['conductor'],
    }))
    expect(state.slots.map(s => s.key)).toEqual(['worker'])
    expect((state.slots[0] as unknown as { parent: unknown }).parent).toEqual({ slot: 'conductor', key: null })
  })

  it('keeps a close tombstone holding a key a later list still names', () => {
    let state = loaded()
    state = reducer(state, armConfirmedCloseHold('b'))
    state = reducer(state, removeSlotOptimistic('b'))
    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))
    // A list serialized before the pop arrives afterwards; the row stays gone.
    state = reducer(state, sseSlots([row('a'), row('b'), row('c')]))
    expect(state.slots.map(s => s.key)).not.toContain('b')
  })

  it('tears down only the removed key while another close is still in flight', () => {
    let state = loaded()
    // A's DELETE is in flight: `pending` arms the hold, the thunk body drops the
    // row. The server still runs A, so its unread frames keep coming.
    state = reducer(state, { type: 'chat/deleteSlot/pending', meta: { arg: 'a', requestId: 'del-a' } })
    state = reducer(state, removeSlotOptimistic('a'))
    state = reducer(state, markSlotUnread({ slot: 'a', ts: '2026-01-01T00:00:00Z' }))
    state = reducer(state, markSlotUnread({ slot: 'b', ts: '2026-01-01T00:00:00Z' }))
    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))
    expect(state.slots.map(s => s.key)).toEqual(['c'])
    // B is gone for good; A's DELETE may still fail and bring the row back.
    expect(state.unreadSlots).not.toContain('b')
    expect(state.unreadSlots).toContain('a')
    expect(state.unreadSince?.a).toBe('2026-01-01T00:00:00Z')
  })

  it('drains an explicitly removed unread key while the partial-list hold is active', () => {
    localStorage.clear()
    let state = loaded()
    state = reducer(state, markSlotUnread({ slot: 'a', ts: '2026-01-01T00:00:00Z' }))
    state = reducer(state, markSlotUnread({ slot: 'b', ts: '2026-01-02T00:00:00Z' }))
    state = reducer(state, sseSlotsPartial(true))

    state = reducer(state, sseSlotPatch({ slots: [], removed: ['b'] }))

    expect(state.unreadSlots).toEqual(['a'])
    expect(state.unreadSince.b).toBeUndefined()
    expect(state.unreadSince.a).toBe('2026-01-01T00:00:00Z')
    expect(JSON.parse(localStorage.getItem('mc-unread-shared') ?? '{}')).toEqual({
      a: '2026-01-01T00:00:00Z',
    })
  })

  it('records a durable removal before the first snapshot without changing slot visibility', () => {
    const initial = reducer(undefined, { type: '@@INIT' })
    const after = reducer(initial, sseSlotPatch({ slots: [], removed: ['a'] }))
    expect(after.durablyRemoved).toEqual({ a: true })
    expect(after.slotsLoaded).toBe(initial.slotsLoaded)
    expect(after.slots).toBe(initial.slots)
  })

  it('clears durable removal on createSlot and refuses unsafe dynamic keys', () => {
    let state = reducer(undefined, sseSlotPatch({ slots: [], removed: ['b'] }))
    state = reducer(state, {
      type: 'chat/createSlot/fulfilled',
      payload: row('b'),
      meta: { requestId: 'create-b', requestStatus: 'fulfilled', arg: {} },
    })
    expect(state.durablyRemoved).toEqual({})

    state = reducer(state, sseSlotPatch({
      slots: [],
      removed: ['__proto__', 'constructor', 'prototype'],
    }))
    expect(state.durablyRemoved).toEqual({})
    expect(Object.getPrototypeOf(state.durablyRemoved)).toBe(Object.prototype)
  })
})

describe('chatSlice on sseSlotPatch', () => {
  it('retires a folder suggestion when the patch files the slot', () => {
    const initial = chatReducer(undefined, { type: '@@INIT' })
    const withSuggestion = { ...initial, folderSuggestions: { a: { folderId: 'f', ts: 1 } } } as typeof initial
    const after = chatReducer(withSuggestion, sseSlotPatch({ slots: [{ key: 'a', folder_id: 'f' }] }))
    expect(after.folderSuggestions?.a).toBeUndefined()
  })

  it('keeps an applied card while the slot sits in its folder, and retires it once moved elsewhere', () => {
    const initial = chatReducer(undefined, { type: '@@INIT' })
    const applied = { ...initial, folderSuggestions: { a: { folderId: 'f', ts: 1, applied: true } } } as typeof initial
    // The patch reporting the auto-apply's own filing, or a stale unfiled row,
    // must not take the card away.
    let s = chatReducer(applied, sseSlotPatch({ slots: [{ key: 'a', folder_id: 'f' }] }))
    s = chatReducer(s, sseSlotPatch({ slots: [{ key: 'a', folder_id: '' }] }))
    expect(s.folderSuggestions?.a).toMatchObject({ applied: true })
    s = chatReducer(s, sseSlotPatch({ slots: [{ key: 'a', folder_id: 'g' }] }))
    expect(s.folderSuggestions?.a).toBeUndefined()
  })

  it('evicts a removed slot residue but never the active slot', () => {
    const initial = chatReducer(undefined, { type: '@@INIT' })
    const seeded = {
      ...initial,
      activeSlot: 'keep',
      slotMessages: { gone: [], keep: [] },
    } as unknown as typeof initial
    const partial = chatReducer(seeded, sseSlotsPartial(true))
    const after = chatReducer(partial, sseSlotPatch({ slots: [], removed: ['gone', 'keep'] }))
    const messages = (after as unknown as { slotMessages: Record<string, unknown> }).slotMessages
    expect(messages.gone).toBeUndefined()
    expect(messages.keep).toBeDefined()
  })
})
