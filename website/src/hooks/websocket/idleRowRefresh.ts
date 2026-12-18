/** The turn whose completion refresh an idle `slots` row already dispatched.
 *
 *  A live `slots` row that reports the active slot not running ends its turn
 *  without a `_done` (`useSlotListSync`). That end dispatches the same
 *  completion refresh `chat_done` dispatches, so the pane is idle AND
 *  re-hydrated. The `_done` that usually follows milliseconds later for the
 *  same turn must then not fetch the same transcript a second time: the slot
 *  list owner records the ended turn's wire identity here and the turn
 *  completion owner takes it. Shared by those two owners only. A new
 *  connection clears the records, which can only cost one extra refresh,
 *  never skip one.
 *
 *  Not the store's `ChatState.endedTurn`, which records that a turn ended:
 *  every idle row writes that one, including a row that found the pane
 *  already idle and dispatched no refresh, and the `_done` reducer writes it
 *  before the turn completion owner runs. Only this record says the refresh
 *  was dispatched.
 *
 *  The same record covers an on-screen pane that is not the active slot: its
 *  idle row dispatches the warm `chat_done` would, and the `_done` that
 *  follows skips its own warm. */
import type { TurnIdentityFields } from '../../types'
import { wireTurnIdentity } from '../../store/chatSlice'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

export type WireIdentity = NonNullable<ReturnType<typeof wireTurnIdentity>>

const idleRowRefreshes = new Map<string, WireIdentity>()
/** Records a `_done` already took: it skipped its own read because of them. */
const takenRefreshes = new Map<string, WireIdentity>()

const sameTurn = (a: WireIdentity | undefined, b: WireIdentity): boolean => !!a && a.gen === b.gen && a.turn === b.turn

/** Remember that the idle row for `identity` dispatched `slot`'s completion
 *  refresh. A row without identity (an older gateway) leaves no record, so the
 *  `_done` that follows refreshes as before. */
export function recordIdleRowRefresh(slot: string, identity: WireIdentity | null): void {
  if (identity) idleRowRefreshes.set(slot, identity)
  else idleRowRefreshes.delete(slot)
}

/** Whether the idle `slots` row already dispatched the completion refresh for
 *  the turn this `chat_done` ends. Consumes the slot's record either way: the
 *  record answers exactly one `_done`. Only the same wire identity matches, so
 *  a record left by a lost `_done` cannot swallow the next turn's refresh, and
 *  an identity-less `_done` (an older gateway) always refreshes. */
export function takeIdleRowRefresh(slot: string, done: TurnIdentityFields): boolean {
  const recorded = idleRowRefreshes.get(slot)
  idleRowRefreshes.delete(slot)
  const identity = wireTurnIdentity(done)
  const matched = !!recorded && !!identity && sameTurn(recorded, identity)
  if (matched && recorded) takenRefreshes.set(slot, recorded)
  else takenRefreshes.delete(slot)
  return matched
}

/** Whether a `_done` already took `slot`'s record for `identity`. That `_done`
 *  relayed the turn's read itself, so the idle row's read relays none. */
export function idleRowReadTaken(slot: string, identity: WireIdentity): boolean {
  return sameTurn(takenRefreshes.get(slot), identity)
}

/** The idle row's read for `identity` finished. On failure, says whether a
 *  `_done` already skipped its own read for that turn (#39620), so the caller
 *  must read again; otherwise it drops the record, so the `_done` that follows
 *  reads as before. */
export function settleIdleRowRefresh(slot: string, identity: WireIdentity, failed: boolean): boolean {
  const taken = sameTurn(takenRefreshes.get(slot), identity)
  if (taken) takenRefreshes.delete(slot)
  if (failed && sameTurn(idleRowRefreshes.get(slot), identity)) idleRowRefreshes.delete(slot)
  return failed && taken
}

/** A `_done` the old socket never delivered will not arrive on the new one. */
export function clearIdleRowRefreshes(): void {
  idleRowRefreshes.clear()
  takenRefreshes.clear()
}
registerModuleStateReset(clearIdleRowRefreshes)
