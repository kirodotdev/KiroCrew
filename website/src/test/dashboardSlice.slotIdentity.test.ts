import { describe, it, expect, vi } from 'vitest'
import reducer, { sseSlots, setPinRanks, touchSlotActivity, fetchSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

vi.mock('../api/client', () => ({
  api: { chatSlots: vi.fn(), chatMode: vi.fn() },
}))

/**
 * Referential stability of `dashboard.slots` under the two authoritative
 * writers.
 *
 * The sidebar renders each row as a Framer `motion.div` inside one
 * `LayoutGroup`, and its filter/sort hangs off a `useMemo` keyed on the array.
 * A writer that replaces the array wholesale therefore re-renders and
 * re-measures every row on every frame — several times a second while any
 * session is active — for what is usually one slot's change. These cases pin
 * the identity contract that keeps that cost proportional to the change.
 */

const mk = (key: string, over: Partial<ChatSlot> = {}): ChatSlot => ({
  key,
  title: key,
  messages: 1,
  running: false,
  pending_approval: false,
  waiting_for_input: false,
  last_activity_ts: undefined,
  ...over,
})

// Fresh objects per frame: the real payload is parsed from the wire, so a
// reducer that merely happened to receive the same reference would pass
// vacuously.
const frame = (...slots: ChatSlot[]): ChatSlot[] => slots.map(s => JSON.parse(JSON.stringify(s)) as ChatSlot)

describe('dashboard.slots referential stability', () => {
  const initial = reducer(undefined, { type: '@@INIT' })
  const loaded = reducer(initial, sseSlots(frame(mk('a'), mk('b'), mk('c'))))

  it('leaves the array untouched when a frame repeats the same content', () => {
    const again = reducer(loaded, sseSlots(frame(mk('a'), mk('b'), mk('c'))))
    expect(again.slots).toBe(loaded.slots)
  })

  it('ignores key order in the incoming payload', () => {
    // Guards against a serialization-based comparator: a row an in-place
    // reducer has patched can spell its keys in a different order than the
    // server does, and calling that unequal would defeat the merge silently.
    const reordered = loaded.slots.map(s => {
      const flipped: Record<string, unknown> = {}
      for (const k of Object.keys(s).reverse()) flipped[k] = (s as unknown as Record<string, unknown>)[k]
      return flipped as unknown as ChatSlot
    })
    const again = reducer(loaded, sseSlots(reordered))
    expect(again.slots).toBe(loaded.slots)
  })

  it('replaces only the row that changed', () => {
    const next = reducer(loaded, sseSlots(frame(mk('a'), mk('b', { running: true }), mk('c'))))
    expect(next.slots).not.toBe(loaded.slots)
    expect(next.slots[0]).toBe(loaded.slots[0])
    expect(next.slots[2]).toBe(loaded.slots[2])
    expect(next.slots[1]).not.toBe(loaded.slots[1])
    expect(next.slots[1].running).toBe(true)
  })

  it('reuses every row across a pure reorder while still publishing a new array', () => {
    // The array must change so the sidebar's sort re-runs; the rows must not, so
    // only the moved rows animate.
    const next = reducer(loaded, sseSlots(frame(mk('c'), mk('a'), mk('b'))))
    expect(next.slots).not.toBe(loaded.slots)
    expect(next.slots.map(s => s.key)).toEqual(['c', 'a', 'b'])
    expect(next.slots[0]).toBe(loaded.slots[2])
    expect(next.slots[1]).toBe(loaded.slots[0])
    expect(next.slots[2]).toBe(loaded.slots[1])
  })

  it('keeps surviving rows across an addition and a removal', () => {
    const added = reducer(loaded, sseSlots(frame(mk('a'), mk('b'), mk('c'), mk('d'))))
    expect(added.slots).toHaveLength(4)
    expect(added.slots[0]).toBe(loaded.slots[0])

    const removed = reducer(loaded, sseSlots(frame(mk('a'), mk('c'))))
    expect(removed.slots.map(s => s.key)).toEqual(['a', 'c'])
    expect(removed.slots[0]).toBe(loaded.slots[0])
    expect(removed.slots[1]).toBe(loaded.slots[2])
  })

  it('settles a locally patched row without churning the array', () => {
    // `touchSlotActivity` bumps recency off the finer-grained message stream, so
    // the authoritative frame that follows usually agrees with what the row
    // already holds. That agreement must cost nothing.
    const ts = '2026-01-01T00:00:00Z'
    const patched = reducer(loaded, touchSlotActivity({ key: 'b', ts, settled: true }))
    expect(patched.slots).not.toBe(loaded.slots)

    // The backend normalizes last_activity_ts to the newest non-notice durable row,
    // so after a settled prompt the SSE frame carries last_activity_ts = ts too.
    const confirmed = reducer(patched, sseSlots(frame(
      mk('a'), mk('b', { last_ts: ts, last_turn_ts: ts, last_activity_ts: ts }), mk('c'),
    )))
    expect(confirmed.slots).toBe(patched.slots)
  })

  it('applies the same contract to the HTTP refetch', () => {
    const same = reducer(loaded, {
      type: fetchSlots.fulfilled.type,
      payload: frame(mk('a'), mk('b'), mk('c')),
    })
    expect(same.slots).toBe(loaded.slots)
  })

  it('changes only a row somebody is drafting in when an HTTP list adds who is drafting', () => {
    // `GET /api/chat/slots` alone carries `owner_drafting`, false in nearly every row.
    const read = (drafting?: string) => reducer(loaded, {
      type: fetchSlots.fulfilled.type,
      payload: frame(mk('a'), mk('b'), mk('c')).map(s => ({ ...s, owner_drafting: s.key === drafting })),
    })
    expect(read().slots).toBe(loaded.slots)
    expect(read('b').slots.map((s, i) => s === loaded.slots[i])).toEqual([true, false, true])
  })

  it('still ignores an empty frame that arrives before the first snapshot', () => {
    const early = reducer(initial, sseSlots([]))
    expect(early.slotsLoaded).toBe(false)
    expect(early.slots).toEqual([])
  })

  it('still tears down on an empty frame once loaded', () => {
    const emptied = reducer(loaded, sseSlots([]))
    expect(emptied.slots).toEqual([])
    expect(emptied.slotsLoaded).toBe(true)
  })
})

describe('a list row handed on from list to list', () => {
  // A `slots_diff` hands on the rows it did not change as the very same objects,
  // so what one list cost for them must not be paid again by the next.
  const initial = reducer(undefined, { type: '@@INIT' })
  const sent = (key: string, over: Partial<ChatSlot> = {}): ChatSlot =>
    mk(key, { pinned: true, pin_rank: null, pin_rev: 1, manual_rank: null, manual_rev: 1, ...over })
  /** *row* with one more field, which counts how often it is read. */
  const counted = (row: ChatSlot): { row: ChatSlot; reads: () => number } => {
    let reads = 0
    Object.defineProperty(row, 'probe', { enumerable: true, get: () => { reads += 1; return 1 } })
    return { row, reads: () => reads }
  }

  it('is copied for the first list only', () => {
    const a = counted(sent('a'))
    const first = reducer(initial, sseSlots([a.row, sent('b')]))
    expect(first.slots[0]).not.toHaveProperty('pin_rev')
    expect(first.slots[0]).not.toHaveProperty('manual_rev')
    const copied = a.reads()
    const second = reducer(first, sseSlots([a.row, sent('b', { title: 'changed' })]))
    expect(a.reads()).toBe(copied)
    expect(second.slots[0]).toBe(first.slots[0])
    expect(second.slots[1].title).toBe('changed')
  })

  it('is compared once with the equal row that was on screen before it', () => {
    const onScreen = counted(mk('a', { pinned: true, pin_rank: null, manual_rank: null }))
    const row = { ...sent('a'), probe: 1 } as ChatSlot
    const first = reducer({ ...initial, slots: [onScreen.row] }, sseSlots([row, sent('b')]))
    expect(first.slots[0]).toBe(onScreen.row)
    const compared = onScreen.reads()
    const second = reducer(first, sseSlots([row, sent('b', { title: 'changed' })]))
    expect(onScreen.reads()).toBe(compared)
    expect(second.slots[0]).toBe(onScreen.row)
  })

  it('takes back a row this tab wrote since, as a fresh object', () => {
    // `switchSlot` reads a changed identity as "a list altered this row", so the
    // object from before the write must not come back.
    const a = sent('a')
    const first = reducer(initial, sseSlots([a]))
    const written = reducer(first, touchSlotActivity({ key: 'a', ts: '2026-01-01T00:00:00Z', settled: true }))
    const second = reducer(written, sseSlots([a]))
    expect(second.slots[0]).toEqual(first.slots[0])
    expect(second.slots[0]).not.toBe(first.slots[0])
  })

  it('keeps the places of a newer order while its list is behind that order', () => {
    const [a, b] = [sent('a', { pin_rank: 0 }), sent('b', { pin_rank: 1 })]
    const first = reducer(initial, sseSlots([a, b]))
    const ordered = reducer(first, setPinRanks({ order: ['b', 'a'], rev: 2 }))
    const behind = reducer(ordered, sseSlots([a, sent('b', { pin_rank: 1, title: 'changed' })]))
    expect(behind.slots.map(s => s.pin_rank)).toEqual([1, 0])
    expect(behind.slots[1].title).toBe('changed')
    const level = reducer(behind, sseSlots([sent('a', { pin_rank: 0, pin_rev: 2 }), sent('b', { pin_rank: 1, pin_rev: 2 })]))
    expect(level.slots.map(s => s.pin_rank)).toEqual([0, 1])
  })
})
