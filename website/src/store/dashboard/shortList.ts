import { createAction, type UnknownAction } from '@reduxjs/toolkit'
import { isUnsafeKey } from '../../utils/sanitize'
import type { ChatSlot } from '../../types'
import type { DashboardState } from './state'
import { relayUnreadCount } from './unread'

/** The short session list on screen (`store/shortList.ts`): the rows a page draws until the
 *  socket's own list replaces them. They fill gaps and decide nothing: no row already here is
 *  touched or dropped, and `slotsLoaded` stays as it is, so everything that waits for a real
 *  list still does. */

export interface ShortListState {
  /** `coming` while a short list is on its way and nothing is on screen. `whole` or
   *  `partial` once one is on screen: whether the gateway knew every chat it brings back.
   *  `over` once a complete list has landed: a short list that arrives after that is older
   *  than it. */
  shortList?: 'coming' | 'whole' | 'partial' | 'over'
  /** The socket's newest list, kept back because it names only the chats a restoring
   *  gateway has rebuilt so far, and the short list with the others is `coming`. */
  heldList?: ChatSlot[]
}

export const applyShortList = createAction<{ rows: ChatSlot[]; partial: boolean }>('dashboard/applyShortList')
/** A short list was asked for: an empty page waits for it. */
export const shortListComing = createAction('dashboard/shortListComing')
/** Nothing waits for a short list any more: it is on screen, or there is none. */
export const shortListSettled = createAction('dashboard/shortListSettled')

const LIST_ACTION = 'dashboard/sseSlots'
const PATCH_ACTION = 'dashboard/sseSlotPatch'

export const isShortListAction = (action: UnknownAction): boolean =>
  applyShortList.match(action) || shortListComing.match(action) || shortListSettled.match(action)
  || action.type === LIST_ACTION || action.type === PATCH_ACTION

/** Whether the few chats a restoring gateway has back would show alone, a moment before the
 *  short list shows them all. */
export const awaitsShortList = (state: DashboardState): boolean =>
  state.shortList === 'coming' && !state.slots.length && state.slotsListPartial && state.slotsRestoring != null

/** Keep *rows* back meanwhile. */
export function holdsBackList(state: DashboardState, rows: ChatSlot[]): boolean {
  if (!awaitsShortList(state)) return false
  state.heldList = rows
  return true
}

/** A one-row change goes into the list kept back as it does into one on screen. */
function patchHeldList(state: ShortListState, { slots, removed }: { slots?: Partial<ChatSlot>[]; removed?: string[] }): void {
  const changed = new Map((slots ?? []).map(row => [row?.key, row]))
  state.heldList = state.heldList
    ?.filter(row => !removed?.includes(row.key))
    .map(row => ({ ...row, ...changed.get(row.key) }))
}

/** Runs after the slice's own reducer, so the hold fields and `slotsLoaded` are the list's. */
export function shortListReducer(state: DashboardState, action: UnknownAction): void {
  if (shortListComing.match(action)) {
    if (!state.shortList && !state.slots.length && !state.slotsLoaded) state.shortList = 'coming'
    return
  }
  if (shortListSettled.match(action)) {
    if (state.shortList === 'coming') delete state.shortList
    delete state.heldList
    return
  }
  if (action.type === PATCH_ACTION) {
    if (state.heldList) patchHeldList(state, action.payload as Parameters<typeof patchHeldList>[1])
    return
  }
  if (!applyShortList.match(action)) {
    // This list went on screen, so one kept back before it is older and must not follow it.
    if (!awaitsShortList(state)) delete state.heldList
    const restoring = state.slotsListPartial && state.slotsRestoring != null
    if (state.slotsLoaded && !restoring && state.shortList !== 'over') state.shortList = 'over'
    return
  }
  if (state.shortList === 'over') return
  const { rows, partial } = action.payload
  const here = new Set(state.slots.map(slot => slot.key))
  const missing = rows.filter(({ key }) =>
    !isUnsafeKey(key) && !here.has(key) && !state.closingSlots?.[key] && !state.durablyRemoved?.[key])
  if (missing.length) {
    state.slots.push(...missing)
    relayUnreadCount(state)
  }
  // No chat at all says nothing yet: the restore can still surface a channel's.
  if (state.slots.length) state.shortList = partial ? 'partial' : 'whole'
  else delete state.shortList
}

/** Whether the rows on screen came with a short list and no complete list has replaced them. */
export const holdsShortList = (state: ShortListState): boolean =>
  state.shortList === 'whole' || state.shortList === 'partial'
