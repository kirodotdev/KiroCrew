/** Key-to-row lookup over `dashboard.slots`.
 *
 *  Selectors that resolve one slot's row run on every store notification, and
 *  `slots.find(x => x.key === key)` is a linear scan of every row each time.
 *  The index is built once per `slots` array identity and kept in a WeakMap,
 *  so it lives exactly as long as that array and needs no invalidation: any
 *  write to a row gives the array a new identity, and the next lookup rebuilds.
 *  It works from a selector and from a one-off `store.getState()` read alike. */
import { isDraft, original } from '@reduxjs/toolkit'
import type { ChatSlot } from '../types'

const INDEX = new WeakMap<readonly ChatSlot[], Map<string, number>>()

/** The place of the row for `key` in `slots`, -1 when none has it. */
function placeOf(slots: readonly ChatSlot[], key: string): number {
  let index = INDEX.get(slots)
  if (!index) {
    index = new Map()
    // From the last row to the first, so the first of two rows with one key
    // stays, the row `Array.prototype.find` would return.
    for (let place = slots.length - 1; place >= 0; place--) index.set(slots[place].key, place)
    INDEX.set(slots, index)
  }
  return index.get(key) ?? -1
}

/** The row for `key`, the same row `slots.find(x => x.key === key)` returns,
 *  an empty key included. A null or undefined key matches no row, as a string
 *  key never equals either. Callers that must skip an empty key guard it. */
export function slotRowByKey(slots: readonly ChatSlot[], key: string | null | undefined): ChatSlot | undefined {
  return key == null ? undefined : slots[placeOf(slots, key)]
}

/** The row for `key` in a reducer's draft of the list, as a draft. A scan of the
 *  draft makes a draft of every row it passes, so the row is taken by its place
 *  in the list the update started from. A plain list is scanned, as the update may
 *  still be building it, and so is a draft it has added to or reordered. */
export function slotDraftByKey(slots: ChatSlot[], key: string): ChatSlot | undefined {
  const base = isDraft(slots) ? original(slots) : undefined
  const row = base && slots[placeOf(base, key)]
  if (row ? row.key === key : base?.length === slots.length) return row
  return slots.find(s => s.key === key)
}
