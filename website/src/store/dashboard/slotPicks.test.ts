/**
 * A value a person just set stays on the chat's row until a list of the server carries it,
 * until the server refuses it, or until `PICK_MAX_MS` has passed (`slotPicks.ts`).
 *
 * The lists here are what the server had when it wrote them: the whole row, or only the
 * changed fields in a `slot_patch`.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import reducer, {
  dropSlotLinks, fetchSlots, patchSlotLink, pickSlot, removeSlotOptimistic, slotPickAnswered, slotPickRefused,
  sseSlotPatch, sseSlotTitle, sseSlots, updateSlot, type DashboardState,
} from '../dashboardSlice'
import type { ChatSlot } from '../../types'
import { PICK_MAX_MS, boundSlotPicks, slotPicksDue, type SlotValue } from './slotPicks'

const CHAT = 'chat-1'
const row = (fields: SlotValue = {}): ChatSlot => ({ key: CHAT, title: 'Old', messages: 1, running: false, ...fields }) as ChatSlot
const other = { key: 'chat-2', title: 'Other', messages: 0, running: false } as ChatSlot

const list = (state: DashboardState | undefined, fields: SlotValue) => reducer(state, sseSlots([row(fields), other]))
const change = (state: DashboardState, fields: SlotValue) => reducer(state, sseSlotPatch({ slots: [{ key: CHAT, ...fields }] }))
const pick = (state: DashboardState, id: number, patch: SlotValue) => reducer(state, pickSlot({ key: CHAT, id, patch }))
const answer = (state: DashboardState, id: number, value: SlotValue) => reducer(state, slotPickAnswered({ key: CHAT, id, value }))
const refuse = (state: DashboardState, id: number) => reducer(state, slotPickRefused({ key: CHAT, id }))
const shown = (state: DashboardState) => state.slots.find(slot => slot.key === CHAT)!
const colour = (color_index: number | null, color_hex: string | null = null): SlotValue => ({ color_index, color_hex })

/** Each value a person sets for a chat: what the server had, and what they pick. */
const VALUES: [name: string, had: SlotValue, picked: SlotValue][] = [
  ['colour', colour(1), colour(4)],
  ['first colour of the palette', colour(4), colour(0)],
  ['custom colour', colour(1), colour(null, '#336699')],
  ['no colour', colour(null, '#336699'), colour(null)],
  ['title', { title: 'Old' }, { title: 'New' }],
  ['folder', { folder_id: '' }, { folder_id: 'f-1' }],
  ['no folder', { folder_id: 'f-1' }, { folder_id: undefined }],
  ['pin', { pinned: false }, { pinned: true }],
  ['unpin', { pinned: true }, { pinned: false }],
  ['mute', {}, { muted: true }],
  ['mute of the chats it opens', {}, { mutes_opened: true }],
  ['PR and Issue chips off', {}, { source_links_off: true }],
]

/** Values the page shows once the server has answered. */
const ANSWERED: [name: string, had: SlotValue, switched: SlotValue][] = [
  ['model', { model: 'a' }, { model: 'b' }],
  ['reasoning effort', { reasoning_effort: 'low' }, { reasoning_effort: 'high' }],
  ['project', { project: '/a' }, { project: '/b' }],
  ['agent', { agent: 'one', agent_kind: 'template', crew_mode_root: 'chat-9' }, { agent: 'two', agent_kind: 'template', crew_mode_root: undefined }],
  ['mode', { mode: '', surface: '' }, { mode: 'crew', surface: 'crew' }],
  ['Slack thread', { slack_linked: false }, { slack_linked: true, slack_channel: 'C1', slack_thread_ts: '1.2' }],
]

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe.each(VALUES)('%s', (_name, had, picked) => {
  const start = () => list(undefined, had)

  it('stays while lists from before it arrive, before and after the answer', () => {
    let state = pick(start(), 1, picked)
    expect(shown(state)).toMatchObject(picked)
    state = list(state, had)
    expect(shown(state)).toMatchObject(picked)
    state = answer(state, 1, picked)
    state = list(state, { ...had, messages: 2 })
    // The rest of the older list is not held back.
    expect(shown(state)).toMatchObject({ ...picked, messages: 2 })
  })

  it('stays when what comes is one changed row', () => {
    const state = change(answer(pick(start(), 1, picked), 1, picked), { ...picked, ...had })
    expect(shown(state)).toMatchObject(picked)
  })

  it('goes back when the server refuses it', () => {
    const state = refuse(list(pick(start(), 1, picked), had), 1)
    expect(fieldsLike(shown(state), picked)).toEqual(fieldsLike(row(had), picked))
    expect(state.slotPicks).toEqual([])
  })

  it('ends with the list that carries it, so a later change back shows at once', () => {
    let state = list(answer(pick(start(), 1, picked), 1, picked), picked)
    expect(shown(state)).toMatchObject(picked)
    expect(state.slotPicks).toEqual([])
    state = list(state, had)
    expect(shown(state)).toMatchObject(had)
  })

  it('gives way to a list that never carries it once the time is over', () => {
    let state = list(answer(pick(start(), 1, picked), 1, picked), had)
    vi.advanceTimersByTime(PICK_MAX_MS)
    state = list(state, { ...had, messages: 2 })
    expect(shown(state)).toMatchObject(had)
    expect(state.slotPicks).toEqual([])
  })

  it('gives way to another window that set the value back, in a list before the answer', () => {
    const state = answer(list(pick(start(), 1, picked), had), 1, picked)
    expect(shown(state)).toMatchObject(picked)
    vi.advanceTimersByTime(PICK_MAX_MS)
    expect(fieldsLike(shown(reducer(state, slotPicksDue())), picked)).toEqual(fieldsLike(row(had), picked))
  })
})

describe.each(ANSWERED)('%s', (_name, had, switched) => {
  it('stays while lists from before the switch arrive', () => {
    const state = reducer(list(undefined, had), updateSlot({ key: CHAT, ...switched }))
    expect(shown(state)).toMatchObject(switched)
    expect(shown(list(state, had))).toMatchObject(switched)
    expect(shown(list(list(state, switched), had))).toMatchObject(had)
  })

  it('stays when no list follows', () => {
    const state = reducer(list(undefined, had), updateSlot({ key: CHAT, ...switched }))
    vi.advanceTimersByTime(PICK_MAX_MS)
    expect(shown(reducer(state, slotPicksDue()))).toMatchObject(switched)
  })
})

describe('a changed row that names only a part of the value', () => {
  it('is judged like any other', () => {
    let state = answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4))
    state = change(state, { color_index: 1 })
    expect(shown(state)).toMatchObject(colour(4))
    state = change(state, { color_index: 7 })
    expect(shown(state)).toMatchObject(colour(7))
  })

  it('leaves the pick alone when it names none of it', () => {
    const state = change(answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4)), { title: 'New' })
    expect(shown(list(state, colour(1)))).toMatchObject(colour(4))
  })
})

describe('a flag that is not set', () => {
  it('is known in both spellings: the short list at a start leaves it out, the full one says false', () => {
    const state = answer(pick(list(undefined, {}), 1, { muted: true }), 1, { muted: true })
    expect(shown(list(state, { muted: false })).muted).toBe(true)
  })
})

const fieldsLike = (slot: SlotValue, like: SlotValue) =>
  Object.keys(like).map(field => slot[field as keyof ChatSlot] || null)

describe('the links of a chat', () => {
  const links = [{ channel: 'slack', binding: 'A', paused: false }, { channel: 'discord', binding: 'B', paused: false }] as unknown as ChatSlot['links']
  const had = { links, slack_linked: true, slack_channel: 'C1', slack_thread_ts: '1.2' }

  it('stay paused and then unlinked while older lists arrive', () => {
    let state = reducer(list(undefined, had), patchSlotLink({ key: CHAT, channel: 'slack', patch: { paused: true } }))
    state = list(state, had)
    expect(shown(state).links?.map(link => link.paused)).toEqual([true, false])
    state = list(reducer(state, dropSlotLinks({ key: CHAT, channel: 'slack', binding: 'A' })), had)
    expect(shown(state)).toMatchObject({ links: [{ binding: 'B' }], slack_linked: false })
    expect(shown(state).slack_channel).toBeUndefined()
  })

  it('keep the Slack thread when another channel is unlinked', () => {
    const state = reducer(list(undefined, had), dropSlotLinks({ key: CHAT, channel: 'discord', binding: 'B' }))
    expect(shown(state)).toMatchObject({ links: [{ binding: 'A' }], slack_linked: true, slack_channel: 'C1' })
  })
})

describe('a change by somebody else', () => {
  const start = () => list(undefined, colour(1))

  it('shows at once after the server has answered the pick', () => {
    const state = list(answer(pick(start(), 1, colour(4)), 1, colour(4)), colour(7))
    expect(shown(state)).toMatchObject(colour(7))
  })

  it('waits while the write is on its way: it may be older than the pick', () => {
    let state = list(pick(start(), 1, colour(4)), colour(7))
    expect(shown(state)).toMatchObject(colour(4))
    state = answer(state, 1, colour(4))
    expect(shown(list(state, colour(4)))).toMatchObject(colour(4))
    expect(shown(list(state, colour(7)))).toMatchObject(colour(7))
    // No list follows one that is newer than the pick.
    vi.advanceTimersByTime(PICK_MAX_MS)
    expect(shown(reducer(state, slotPicksDue()))).toMatchObject(colour(7))
  })

  it('is what a refused pick leaves', () => {
    const state = refuse(list(pick(start(), 1, colour(4)), colour(7)), 1)
    expect(shown(state)).toMatchObject(colour(7))
  })

  it('shows at once after this window got its own change back as a changed row', () => {
    // The row's own echo comes before the answer on the other connection.
    let state = change(pick(list(undefined, { pinned: false }), 1, { pinned: true }), { pinned: true })
    state = change(state, { pinned: false })
    expect(shown(state).pinned).toBe(false)
    expect(shown(answer(state, 1, { pinned: true })).pinned).toBe(false)
  })

  it('to one half of a colour takes the whole colour', () => {
    const state = list(answer(pick(start(), 1, colour(4)), 1, colour(4)), colour(null, '#336699'))
    expect(shown(state)).toMatchObject(colour(null, '#336699'))
  })
})

describe('two picks in a row', () => {
  const both = () => pick(pick(list(undefined, colour(1)), 1, colour(4)), 2, colour(6))

  it('never show the first one again', () => {
    let state = answer(both(), 1, colour(4))
    for (const older of [colour(1), colour(4)]) {
      state = list(state, older)
      expect(shown(state)).toMatchObject(colour(6))
    }
    state = answer(state, 2, colour(6))
    for (const older of [colour(4), colour(4)]) {
      state = list(state, older)
      expect(shown(state)).toMatchObject(colour(6))
    }
    state = list(state, colour(6))
    expect(state.slotPicks).toEqual([])
  })

  it('keep the second one when the first is refused', () => {
    const state = refuse(both(), 1)
    expect(shown(state)).toMatchObject(colour(6))
    expect(shown(refuse(state, 2))).toMatchObject(colour(1))
  })

  it('of the same value keep it when only the first is refused', () => {
    const state = refuse(pick(pick(list(undefined, colour(1)), 1, colour(4)), 2, colour(4)), 1)
    expect(shown(state)).toMatchObject(colour(4))
    expect(shown(refuse(state, 2))).toMatchObject(colour(1))
  })

  it('know the list from between them, however it spells "not set"', () => {
    // Out of its folder and into another one: the list in between has an empty folder.
    let state = answer(pick(list(undefined, { folder_id: 'f-1' }), 1, { folder_id: undefined }), 1, { folder_id: undefined })
    state = answer(pick(state, 2, { folder_id: 'f-2' }), 2, { folder_id: 'f-2' })
    expect(shown(list(state, { folder_id: '' })).folder_id).toBe('f-2')
  })

  it('leave the first one when only the second is refused', () => {
    expect(shown(refuse(answer(both(), 1, colour(4)), 2))).toMatchObject(colour(4))
  })

  it('back to the value from before end with the row that answers the second', () => {
    const had = { pinned: false }
    let state = pick(pick(list(undefined, had), 1, { pinned: true }), 2, had)
    for (const echo of [{ pinned: true }, had]) {
      state = change(state, echo)
      expect(shown(state).pinned).toBe(false)
    }
    expect(state.slotPicks).toEqual([])
  })

  it('of different values do not hold each other', () => {
    let state = pick(pick(list(undefined, { title: 'Old', pinned: false }), 1, { title: 'New' }), 2, { pinned: true })
    state = list(state, { title: 'New', pinned: false })
    expect(shown(state)).toMatchObject({ title: 'New', pinned: true })
    expect(state.slotPicks?.map(held => held.value)).toEqual([{ pinned: true }])
  })

  it('of different values are answered each on its own', () => {
    const state = answer(pick(pick(list(undefined, { title: 'Old', ...colour(1) }), 1, { title: 'Mine' }), 2, colour(4)), 2, colour(4))
    // The title's write is still on its way.
    expect(shown(list(state, { title: 'Theirs', ...colour(7) }))).toMatchObject({ title: 'Mine', ...colour(7) })
  })

  it('for two chats are answered each on its own', () => {
    const both = (color_index: number) => sseSlots([row({ color_index }), { ...other, color_index }])
    let state = pick(reducer(undefined, both(1)), 1, { color_index: 4 })
    state = reducer(state, pickSlot({ key: other.key, id: 2, patch: { color_index: 6 } }))
    state = reducer(state, slotPickAnswered({ key: other.key, id: 2, value: { color_index: 6 } }))
    // The first chat's write is still on its way.
    expect(reducer(state, both(7)).slots.map(slot => slot.color_index)).toEqual([4, 7])
  })

  it('that share a field hold the fields of both', () => {
    let state = reducer(list(undefined, { model: 'a', reasoning_effort: 'low' }), updateSlot({ key: CHAT, model: 'b', reasoning_effort: 'high' }))
    state = reducer(state, updateSlot({ key: CHAT, model: 'c' }))
    for (const older of [{ model: 'a', reasoning_effort: 'low' }, { model: 'b', reasoning_effort: 'high' }]) {
      state = list(state, older)
      expect(shown(state)).toMatchObject({ model: 'c', reasoning_effort: 'high' })
    }
  })
})

describe('two picks, what comes of them, a change by another window and the lists, in every order', () => {
  /** This page, and a gateway that owes a list after each change and puts into it what it has by then. */
  interface World {
    page: DashboardState
    has: number
    owesList: boolean
    lists: number[]
    toPick: number[]
    toSet: number[]
    /** The gateway gets these one at a time. */
    writes: { id: number; sets: number; taken?: boolean }[]
  }

  /** What can happen next. */
  const steps = (w: World): [name: string, next: World][] => {
    const next: [string, World][] = []
    const [write, ...later] = w.writes
    const changed = (has: number) => ({ ...w, has, owesList: true })
    if (w.toPick.length) {
      const [sets, ...toPick] = w.toPick
      const id = w.toPick.length
      next.push(['pick', { ...w, page: pick(w.page, id, colour(sets)), toPick, writes: [...w.writes, { id, sets }] }])
    }
    if (write && write.taken === undefined) {
      next.push(['taken', { ...changed(write.sets), writes: [{ ...write, taken: true }, ...later] }])
      next.push(['refused', { ...w, writes: [{ ...write, taken: false }, ...later] }])
    } else if (write) {
      next.push(['answer', { ...w, page: write.taken ? answer(w.page, write.id, colour(write.sets)) : refuse(w.page, write.id), writes: later }])
    }
    if (w.toSet.length) next.push(['other window', { ...changed(w.toSet[0]), toSet: w.toSet.slice(1) }])
    if (w.owesList) next.push(['list sent', { ...w, owesList: false, lists: [...w.lists, w.has] }])
    if (w.lists.length) next.push(['list lands', { ...w, page: list(w.page, colour(w.lists[0])), lists: w.lists.slice(1) }])
    return next
  }

  // The chat has colour 1 at first.
  const PICKS = [[4, 6], [4, 4], [4, 1], [1, 4]]
  it.each(PICKS.flatMap(picks => [1, 4, 7].map(theirs => ({ picks, theirs }))))(
    'ends on what the gateway has: picks $picks, the other window sets $theirs', ({ picks, theirs }) => {
      const began = Date.now()
      const seen = new Set<string>()
      const walk = (w: World, path: string[]) => {
        const key = JSON.stringify({ ...w, page: [shown(w.page), w.page.slotPicks] })
        if (seen.has(key)) return
        seen.add(key)
        const next = steps(w)
        for (const [name, world] of next) walk(world, [...path, name])
        if (next.length) return
        vi.setSystemTime(began + PICK_MAX_MS)
        expect(shown(reducer(w.page, slotPicksDue())).color_index, path.join(', ')).toBe(w.has)
        vi.setSystemTime(began)
      }
      walk({ page: list(undefined, colour(1)), has: 1, owesList: false, lists: [], toPick: picks, toSet: [theirs], writes: [] }, [])
      expect(seen.size).toBeGreaterThan(100)
    },
  )
})

describe('what the server answers', () => {
  it('shows in place of what was sent', () => {
    const state = answer(pick(list(undefined, { title: 'Old' }), 1, { title: ' New ' }), 1, { title: 'New' })
    expect(shown(state).title).toBe('New')
    expect(shown(list(state, { title: 'Old' })).title).toBe('New')
    expect(list(state, { title: 'New' }).slotPicks).toEqual([])
  })

  it('to another request does not replace a pick on its way', () => {
    const state = reducer(pick(list(undefined, { title: 'Old' }), 1, { title: 'Mine' }), updateSlot({ key: CHAT, title: 'Generated' }))
    expect(shown(state).title).toBe('Mine')
  })
})

describe('a title that is still being written out', () => {
  it('does not paint over a rename on its way', () => {
    const state = reducer(pick(list(undefined, { title: 'Old' }), 1, { title: 'Mine' }), sseSlotTitle({ key: CHAT, title: 'Gen' }))
    expect(shown(state).title).toBe('Mine')
  })
})

describe('a list read over HTTP', () => {
  const reply = (state: DashboardState, id: string, fields: SlotValue) => reducer(state, fetchSlots.fulfilled([row(fields), other], id))

  it('neither shows through the pick nor ends it, as an older frame can follow', () => {
    let state = reducer(answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4)), fetchSlots.pending('r1'))
    state = reply(state, 'r1', { ...colour(1), messages: 2 })
    expect(shown(state)).toMatchObject({ ...colour(4), messages: 2 })
    state = reply(reducer(state, fetchSlots.pending('r2')), 'r2', colour(4))
    expect(shown(list(state, colour(1)))).toMatchObject(colour(4))
  })

  it.each<[name: string, step: (state: DashboardState) => DashboardState]>([
    ['the answer to what the row shows', state => answer(state, 2, colour(6))],
    ['the answer to an earlier pick', state => answer(state, 1, colour(4))],
    ['the refusal of an earlier pick', state => refuse(state, 1)],
    ['the answer to another request', state => reducer(state, updateSlot({ key: CHAT, ...colour(9) }))],
  ])('still brings the rest of the row after %s, as that changed nothing', (_name, step) => {
    const state = pick(pick(list(undefined, colour(1)), 1, colour(4)), 2, colour(6))
    const after = reply(step(reducer(state, fetchSlots.pending('r1'))), 'r1', { ...colour(6), messages: 2 })
    expect(shown(after)).toMatchObject({ ...colour(6), messages: 2 })
  })

  it('still brings the rest of the row after an answer that comes later than the changed row', () => {
    const state = change(pick(list(undefined, colour(1)), 1, colour(4)), colour(4))
    const after = reply(answer(reducer(state, fetchSlots.pending('r1')), 1, colour(4)), 'r1', { ...colour(4), messages: 2 })
    expect(shown(after)).toMatchObject({ ...colour(4), messages: 2 })
  })

  it.each<[name: string, end: (state: DashboardState) => DashboardState]>([
    ['a changed row that carries the pick', state => change(state, colour(4))],
    ['a list that carries it', state => list(state, colour(4))],
    ['the end of the time', state => { vi.advanceTimersByTime(PICK_MAX_MS); return reducer(state, slotPicksDue()) }],
  ])('leaves the row alone after %s, when it was asked for before', (_name, end) => {
    const state = answer(reducer(pick(list(undefined, colour(1)), 1, colour(4)), fetchSlots.pending('r1')), 1, colour(4))
    expect(shown(reply(end(state), 'r1', colour(1)))).toMatchObject(colour(4))
  })

  it('wins once the time is over', () => {
    let state = answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4))
    vi.advanceTimersByTime(PICK_MAX_MS)
    state = reply(reducer(state, fetchSlots.pending('r1')), 'r1', colour(1))
    expect(shown(state)).toMatchObject(colour(1))
    expect(state.slotPicks).toEqual([])
  })
})

describe('the end of the time', () => {
  /** The frame handlers' own call, over this reducer. */
  const timed = (from: DashboardState) => {
    const page = { state: from, asked: 0 }
    const frame = () => boundSlotPicks(action => { page.asked += 1; page.state = reducer(page.state, action) }, () => ({ dashboard: page.state }))
    frame()
    return Object.assign(page, { frame })
  }

  it('comes without another list: what the server said last shows', () => {
    const page = timed(list(answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4)), colour(1)))
    vi.advanceTimersByTime(PICK_MAX_MS - 1)
    expect(shown(page.state)).toMatchObject(colour(4))
    vi.advanceTimersByTime(1)
    expect(shown(page.state)).toMatchObject(colour(1))
    expect(page.state.slotPicks).toEqual([])
    expect(vi.getTimerCount()).toBe(0)
  })

  it('is waited for once, however many frames come', () => {
    const page = timed(pick(list(undefined, colour(1)), 1, colour(4)))
    page.frame()
    expect(vi.getTimerCount()).toBe(1)
    vi.advanceTimersByTime(PICK_MAX_MS - 1)
    expect(page.asked).toBe(0)
  })

  it('leaves the answered value where no list says otherwise', () => {
    const page = timed(answer(pick(list(undefined, colour(1)), 1, colour(4)), 1, colour(4)))
    vi.advanceTimersByTime(PICK_MAX_MS)
    expect(shown(page.state)).toMatchObject(colour(4))
  })

  it('is counted from the answer as well, and for each pick on its own', () => {
    let state = pick(list(undefined, { title: 'Old', pinned: false }), 1, { title: 'New' })
    vi.advanceTimersByTime(PICK_MAX_MS - 1)
    state = list(answer(pick(state, 2, { pinned: true }), 1, { title: 'New' }), { title: 'Old', pinned: false })
    vi.advanceTimersByTime(PICK_MAX_MS - 1)
    expect(shown(reducer(state, slotPicksDue()))).toMatchObject({ title: 'New', pinned: true })
    vi.advanceTimersByTime(1)
    expect(shown(reducer(state, slotPicksDue()))).toMatchObject({ title: 'Old', pinned: false })
  })
})

describe('a chat that leaves the list', () => {
  it('takes its picks along', () => {
    const state = reducer(pick(list(undefined, colour(1)), 1, colour(4)), removeSlotOptimistic(CHAT))
    expect(reducer(state, sseSlots([other])).slotPicks).toEqual([])
  })

  it('takes no pick of its own', () => {
    expect(reducer(list(undefined, {}), pickSlot({ key: 'gone', id: 1, patch: colour(4) })).slotPicks).toBeUndefined()
  })
})
