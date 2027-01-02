import { createAction, type UnknownAction } from '@reduxjs/toolkit'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import type { ChatSlot } from '../../types'
import { jsonEqual } from '../../utils/structuralEqual'
import type { SlotPatchFrame } from '../dashboardSlice'

/** Values of a chat's row that a person just set: its colour, title, folder, pin and the like.
 *
 *  The page shows such a value before the server has it, and a list the server wrote before it
 *  took the write can land after that, even after the write's own answer. So each one is held
 *  here and stays on the row until a list carries it, until the server refuses it, or until
 *  `PICK_MAX_MS` has passed.
 *
 *  No list names the writes it knows of, so the value it states decides. One the row showed
 *  before the pick counts as older than the pick. Any other one is somebody else's change.
 *  After the answer it wins at once. Before the answer it can be older than the write, so it
 *  waits.
 *
 *  A list from before the write is always followed by one that carries the write. So a list
 *  that stays the last one is right, whatever it states: that is what shows in the end. */

/** Fields of a row that are written and judged together: a colour is an index or a hex. */
export type SlotValue = Partial<ChatSlot>

export interface SlotPick {
  key: string
  /** The newest write of this value, until the server answers it. */
  id?: number
  value: SlotValue
  /** What the row showed before, oldest first. */
  before: SlotValue[]
  /** What the server said last: a list, or the answer to a write that no list has followed. */
  server: SlotValue
  /** The writes no list has followed yet. */
  unlisted: number[]
  /** From then on the server's word shows, whatever it is. */
  until: number
}

export interface SlotPicksState {
  slotPicks?: SlotPick[]
}

/** How long a value is held after the pick and after its answer. The lists of a busy gateway
 *  are about two seconds apart, so one that carries the value is due well before this. */
export const PICK_MAX_MS = 10_000

const fieldsOf = (row: SlotValue, fields: string[]): SlotValue =>
  Object.fromEntries(fields.map(field => [field, row[field as keyof ChatSlot]]))

/** A list and this page spell "not set" in different ways: no folder is `''` or no field. */
const unset = (value: unknown): boolean => value == null || value === '' || value === false

const same = (a: SlotValue, b: SlotValue): boolean => Object.keys(a).every(name => {
  const field = name as keyof ChatSlot
  return unset(a[field]) ? unset(b[field]) : jsonEqual(a[field], b[field])
})

const pickOf = (state: SlotPicksState, key: string, value: SlotValue): SlotPick | undefined =>
  state.slotPicks?.find(pick => pick.key === key && Object.keys(value).some(field => field in pick.value))

/** Whether a newer write of *value* than *id* is on its way. */
export const isSuperseded = (state: SlotPicksState, key: string, value: SlotValue, id: number | undefined): boolean => {
  const newest = pickOf(state, key, value)?.id
  return newest !== undefined && newest !== id
}

/** Show *patch* on *row* and hold it there. *id* names the write on its way; a patch without
 *  one is the server's answer already. Returns false when the row is left alone. */
export function startPick(state: SlotPicksState, row: ChatSlot, patch: SlotValue, id?: number): boolean | void {
  const picks = state.slotPicks ?? []
  const held = picks.filter(pick => pick.key === row.key && Object.keys(patch).some(field => field in pick.value))
  // The person's own newer choice is still on its way.
  if (id === undefined && held.some(pick => pick.id !== undefined)) return false
  const value: SlotValue = Object.assign({}, ...held.map(pick => pick.value), patch)
  const shown = fieldsOf(row, Object.keys(value))
  state.slotPicks = [...picks.filter(pick => !held.includes(pick)), {
    key: row.key,
    id,
    value,
    before: [...held.flatMap(pick => pick.before), shown],
    server: id === undefined ? value : Object.assign({}, shown, ...held.map(pick => pick.server)),
    unlisted: held.flatMap(pick => pick.unlisted).concat(id ?? []),
    until: Date.now() + PICK_MAX_MS,
  }]
  Object.assign(row, patch)
}

/** What a create sets on the chat once the server has made it, each value with its fields. */
const SET_BY_CREATE: (keyof ChatSlot)[][] = [['color_index', 'color_hex'], ['project'], ['agent', 'agent_kind', 'workspace']]

/** Show on *row* what a new *chat* has on top of what the server made it with (*created*): its
 *  colour, a carried project, its conductor. The list that announces the chat can be older than
 *  that, so each of them is held, unless the listed row shows another value by then than the chat
 *  was made with. Returns false when the row is left alone. */
export function holdNewChat(state: SlotPicksState, row: ChatSlot, created: ChatSlot, chat: ChatSlot): boolean {
  let held = false
  for (const fields of SET_BY_CREATE) {
    const made = fieldsOf(created, fields)
    const value = fieldsOf(chat, fields)
    if (same(value, made) || !same(made, row) || pickOf(state, row.key, value)) continue
    startPick(state, row, value)
    held = true
  }
  return held
}

/** The server took write *id* and stored *value*. */
export function answerPick(state: SlotPicksState, row: ChatSlot, id: number, value: SlotValue): boolean | void {
  const pick = pickOf(state, row.key, value)
  if (!pick) return false
  // A list since the write can know of a later change, so its word stands.
  if (pick.unlisted.includes(id)) Object.assign(pick.server, value)
  pick.until = Date.now() + PICK_MAX_MS
  // A newer write of the same value is still on its way.
  if (pick.id !== id) return false
  delete pick.id
  if (same(value, pick.value)) return false
  Object.assign(pick.value, value)
  Object.assign(row, value)
}

/** The server refused write *id*. A newer write of the same value keeps its own. */
export function refusePick(state: SlotPicksState, row: ChatSlot, id: number): boolean | void {
  const pick = state.slotPicks?.find(held => held.key === row.key && held.id === id)
  if (!pick) return false
  Object.assign(row, pick.server)
  state.slotPicks = state.slotPicks?.filter(held => held !== pick)
}

/** Some value has been held for as long as it may be. */
export const slotPicksDue = createAction('dashboard/slotPicksDue')

const LIST_ACTION = 'dashboard/sseSlots'
const PATCH_ACTION = 'dashboard/sseSlotPatch'
const TITLE_ACTION = 'dashboard/sseSlotTitle'
const REPLY_ACTION = 'dashboard/fetchSlots/fulfilled'

export const isSlotPicksAction = ({ type }: UnknownAction): boolean =>
  type === LIST_ACTION || type === PATCH_ACTION || type === TITLE_ACTION || type === REPLY_ACTION || type === slotPicksDue.type

/** What a frame of the socket states for *pick*, or undefined if it says nothing about it: a
 *  list leaves out a field that is not set, a frame of changes the fields that did not move. */
function statedIn({ type, payload }: UnknownAction, pick: SlotPick): SlotValue | undefined {
  const rows = type === LIST_ACTION ? payload : type === PATCH_ACTION ? (payload as SlotPatchFrame).slots : [payload]
  const row = (rows as SlotValue[] | undefined)?.find(listed => listed?.key === pick.key)
  if (!row || (type !== LIST_ACTION && !Object.keys(pick.value).some(field => field in row))) return undefined
  return fieldsOf(row, Object.keys(pick.value))
}

/** Runs after the slice's own reducer has put what the server sent on the rows. Returns the
 *  chats with a hold that ended here: a list asked for before this is older than their row. */
export function slotPicksReducer(state: SlotPicksState & { slots: ChatSlot[] }, action: UnknownAction): string[] {
  const ended: string[] = []
  if (!state.slotPicks?.length) return ended
  const now = Date.now()
  state.slotPicks = state.slotPicks.filter(pick => {
    const row = state.slots.find(slot => slot.key === pick.key)
    if (!row) return false
    const held = now < pick.until
    if (action.type === slotPicksDue.type) {
      if (held) return true
      Object.assign(row, pick.server)
      ended.push(pick.key)
      return false
    }
    if (action.type === REPLY_ACTION) {
      // A reply travels on a connection of its own, so an older frame can still follow it: it
      // neither ends the hold nor shows through it.
      if (held) Object.assign(row, pick.value)
      return held
    }
    const stated = statedIn(action, pick)
    if (!stated) return true
    const at = pick.before.findIndex(old => same(old, stated))
    const waits = at >= 0 || (pick.id !== undefined && !same(stated, pick.value))
    if (!held || !waits) {
      ended.push(pick.key)
      return false
    }
    // Frames come in order, so what the row showed earlier than this does not come again.
    if (at > 0) pick.before.splice(0, at)
    pick.server = stated
    pick.unlisted = []
    Object.assign(row, pick.value)
    return true
  })
  return ended
}

let dueTimer: ReturnType<typeof setTimeout> | undefined
registerModuleStateReset(() => { clearTimeout(dueTimer) })

/** The socket sent a list or a change. No other may follow it, so the end of a hold is timed. */
export function boundSlotPicks(dispatch: (action: UnknownAction) => unknown, getState: () => { dashboard: SlotPicksState }): void {
  clearTimeout(dueTimer)
  const ends = (getState().dashboard.slotPicks ?? []).map(pick => pick.until)
  if (!ends.length) return
  dueTimer = setTimeout(() => {
    dispatch(slotPicksDue())
    boundSlotPicks(dispatch, getState)
  }, Math.max(0, Math.min(...ends) - Date.now()))
}
