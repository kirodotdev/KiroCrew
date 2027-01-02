/** What the page keeps of the rows a session list carries. */
import { jsonEqual } from '../../utils/structuralEqual'
import type { ChatSlot } from '../../types'
import type { DashboardState } from './state'

/** The gateway orders a slot row carries a place in: the place field, the
 *  revision field beside it, and the state field holding the highest revision
 *  whose places the rows hold. */
export const ORDER_GATES = [
  { rank: 'pin_rank', rev: 'pin_rev', applied: 'pinOrderRev' },
  { rank: 'manual_rank', rev: 'manual_rev', applied: 'manualOrderRev' },
] as const
export type OrderGate = typeof ORDER_GATES[number]

/** Fold each order's revision in *rows* into its state field. Returns the orders
 *  *rows* is behind on: newer places than its own are applied already. A list
 *  with no revision (a scoped stream) is behind on none. */
export function ordersBehind(state: DashboardState, rows: ChatSlot[]): OrderGate[] {
  const behind: OrderGate[] = []
  for (const gate of ORDER_GATES) {
    let rev = -1
    for (const row of rows) {
      const value = row[gate.rev]
      if (typeof value === 'number' && value > rev) rev = value
    }
    if (rev < 0) continue
    if (rev < (state[gate.applied] ?? 0)) behind.push(gate)
    else state[gate.applied] = rev
  }
  return behind
}

/** By list row, the row it was last shown as. A `slots_diff` hands on the rows it did
 *  not change as the very same objects, and no reducer mutates a list's row or one
 *  on screen, so a row is copied and compared for the first list that carries it and
 *  not again while it stays on screen. An entry lives as long as its list row. */
const SHOWN = new WeakMap<ChatSlot, ChatSlot>()

/** The row to show for *row* of a list: *existing*, the one on screen, unless
 *  something changed. An order's revision is left out, or each reorder would
 *  change every row. So is an `owner_drafting` that is false: only the rows of
 *  `GET /api/chat/slots` carry it, so each reply would change every row and the
 *  next frame would change them back. A true one is kept, because the discard of
 *  an app's unsent draft (`useLaunchedDraftDiscard`) reads it. A list *behind*
 *  an order leaves the places on screen alone. */
export function shownRow(row: ChatSlot, existing: ChatSlot | undefined, behind: OrderGate[]): ChatSlot {
  if (existing && (row === existing || SHOWN.get(row) === existing)) return existing
  // Left out of the copy and not deleted from it: a `delete` makes every later
  // read of the row slow.
  const { pin_rev: _pin, manual_rev: _manual, owner_drafting, ...rest } = row
  const incoming: ChatSlot = owner_drafting ? { ...rest, owner_drafting } : rest
  if (existing) for (const { rank } of behind) incoming[rank] = existing[rank] ?? null
  const shown = existing && jsonEqual(existing, incoming) ? existing : incoming
  SHOWN.set(row, shown)
  return shown
}

/** Note the rows a list frame changed, added or dropped on every `fetchSlots` in
 *  flight; *before* and *after* are the rows on screen around it. */
export function noteFramedRows(state: DashboardState, before: ChatSlot[], after: ChatSlot[]): void {
  const marks = Object.values(state.slotFetchWriteMark ?? {})
  if (!marks.length || before === after) return
  const was = new Map(before.map(s => [s.key, s])), is = new Map(after.map(s => [s.key, s]))
  const moved = [...was.keys(), ...is.keys()].filter(key => was.get(key) !== is.get(key))
  for (const mark of marks) mark.framedKeys = [...new Set([...(mark.framedKeys ?? []), ...moved])]
}
