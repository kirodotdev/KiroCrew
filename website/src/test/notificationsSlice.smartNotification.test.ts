/**
 * Smart notification in the notifications slice: `noteShown` is the one test of
 * what the dashboard lists; with Smart notification on the ring cap evicts a note it
 * leaves out before one it lists, and Clear all and Mark all read name what it
 * lists and apply what the gateway says it acted on. With Smart notification off
 * every path behaves as it always did.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import reducer, {
  ackAllNotifications,
  ackNotification,
  addNotification,
  clearNotifications,
  dismissInboxItems,
  fetchNotifications,
  noteShown,
  NOTIFICATIONS_RING_CAP,
  restoreHeldPriorities,
  ringGone,
  shownNotes,
  LOCAL_ROW_CAP,
  refetchFullRing,
  RING_REFETCH_MS,
  isLocalApprovalRow,
  approvalDecisionBegan,
  approvalDecisionSettled,
  ackNotificationByTs,
  unackNotification,
  unackNotificationByTs,
} from '../store/notificationsSlice'
import { api } from '../api/client'
import type { Notification } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import ringCases from '../../../test/fixtures/inbox_ring_cases.json'
import bulkCases from '../../../test/fixtures/inbox_bulk_listed_cases.json'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn(async () => ({ notifications: [], unread: 0 })),
    clearNotifications: vi.fn(async () => ({})),
    dismissInboxItems: vi.fn(async (ids: readonly string[]) => ({ dismissed: [...ids], refused: 0 })),
    ackAllNotifications: vi.fn(async () => ({})),
    ackNotification: vi.fn(async () => ({})),
    unackNotification: vi.fn(async () => ({})),
  },
}))

const mkStore = () => configureStore({ reducer: { notifications: reducer } })
const note = (ts: string, inbox?: 'waiting' | 'held'): Notification =>
  ({ kind: 'agent', title: ts, body: '', ts, ...(inbox ? { inbox } : {}) })
const localApproval: Notification = { kind: 'approval', title: 'a', body: '', ts: 'a1', _local: true }
const smart = (on: boolean) => { if (on) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1'); else localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY) }

// Each test's answers end with it: a reset keeps the `vi.fn(impl)` defaults above.
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { smart(false); vi.clearAllMocks() })

describe('taking items off the inbox', () => {
  it('clears only the named notes once Smart notification is off', async () => {
    const store = mkStore()
    for (const n of [note('1', 'waiting'), note('2')]) store.dispatch(addNotification(n))
    vi.mocked(api.clearNotifications).mockResolvedValueOnce({ ok: true, cleared: ['1'] })
    await store.dispatch(clearNotifications({ listed: ['1'], only: true }))
    expect(vi.mocked(api.clearNotifications).mock.calls).toEqual([[['1']]])
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual(['2'])
  })

  it('names at most 500 waits in a request and keeps the ones that went through', async () => {
    const store = mkStore()
    const ids = Array.from({ length: 501 }, (_, i) => `options:s:${i}`)
    vi.mocked(api.dismissInboxItems).mockImplementationOnce(async named => ({ dismissed: [...named], refused: 0 })).mockRejectedValueOnce(new Error('no'))
    const result = await store.dispatch(dismissInboxItems(ids))
    expect(result.meta.requestStatus).toBe('rejected')
    expect(vi.mocked(api.dismissInboxItems).mock.calls.map(c => c[0].length)).toEqual([500, 1])
    expect(store.getState().notifications.inboxDismissed).toEqual(ids.slice(0, 500))
  })

  it('takes off the waits a full gateway had room for, and says the rest stay', async () => {
    const store = mkStore()
    const ids = Array.from({ length: 501 }, (_, i) => `options:s:${i}`)
    vi.mocked(api.dismissInboxItems).mockImplementationOnce(async named => ({ dismissed: named.slice(0, 499), refused: 1 }))
    expect(await store.dispatch(dismissInboxItems(ids)).unwrap()).toEqual({ full: true })
    expect(api.dismissInboxItems).toHaveBeenCalledTimes(1)
    expect(store.getState().notifications.inboxDismissed).toEqual(ids.slice(0, 499))
  })
})

describe('noteShown', () => {
  it('lists every note with Smart notification off', () => {
    for (const n of [note('1', 'held'), note('2'), note('3', 'waiting'), localApproval]) expect(noteShown(n, false)).toBe(true)
  })

  it('lists only a waiting note or a local approval row with it on', () => {
    expect([note('1', 'held'), note('2'), note('3', 'waiting'), localApproval].map(n => noteShown(n, true)))
      .toEqual([false, false, true, true])
  })

  it('hands back the list itself with Smart notification off', () => {
    const items = [note('1', 'held')]
    expect(shownNotes(items, false)).toBe(items)
    expect(shownNotes(items, true)).toEqual([])
  })
})

describe.each([false, true])('the ring cap, Smart notification %s', (on) => {
  const fill = (store: ReturnType<typeof mkStore>) => {
    store.dispatch(addNotification(note('w', 'waiting')))
    for (let i = 0; i < NOTIFICATIONS_RING_CAP + 3; i++) store.dispatch(addNotification(note(`h${i}`, 'held')))
  }

  it('a burst of held notes evicts the waiting note only with Smart notification off', () => {
    smart(on)
    const store = mkStore()
    fill(store)
    const items = store.getState().notifications.items
    expect(items).toHaveLength(NOTIFICATIONS_RING_CAP)
    expect(items.some(n => n.ts === 'w')).toBe(on)
    // Held notes still leave oldest first.
    expect(items.some(n => n.ts === 'h0')).toBe(false)
    expect(items.at(-1)?.ts).toBe(`h${NOTIFICATIONS_RING_CAP + 2}`)
  })

  it('a refetch over the cap keeps the waiting note only with Smart notification on', async () => {
    smart(on)
    const rows = [note('w', 'waiting'), ...Array.from({ length: NOTIFICATIONS_RING_CAP + 3 }, (_, i) => note(`u${i}`))]
    vi.mocked(api.notifications).mockResolvedValue({ notifications: rows, unread: 0 } as never)
    const store = mkStore()
    await store.dispatch(fetchNotifications())
    const items = store.getState().notifications.items
    expect(items).toHaveLength(NOTIFICATIONS_RING_CAP)
    expect(items.some(n => n.ts === 'w')).toBe(on)
  })
})

describe('a note held while Smart notification was on, once it is off', () => {
  it('takes back the priority it had before, held or raised, and a note produced with none reads as default', () => {
    smart(true)
    const store = mkStore()
    const held = (ts: string, held_priority: string | null) =>
      ({ ts, kind: 'cron', title: ts, body: '', priority: 'passive', inbox: 'held', held_priority }) as unknown as Notification
    store.dispatch(addNotification(held('1', 'critical')))
    store.dispatch(addNotification(held('2', null)))
    store.dispatch(addNotification({ ts: '3', kind: 'cron', title: '3', body: '', priority: 'passive' } as unknown as Notification))
    // A Bot's question raised from passive so that it alerts.
    store.dispatch(addNotification({ ...held('4', 'passive'), priority: 'default', inbox: 'waiting' } as Notification))
    store.dispatch(restoreHeldPriorities())
    const byTs = Object.fromEntries(store.getState().notifications.items.map(n => [n.ts, n.priority]))
    expect(byTs).toEqual({ '1': 'critical', '2': 'default', '3': 'passive', '4': 'passive' })
  })
})

describe('the ring order the gateway keeps', () => {
  it('gives every case of the shared table', () => {
    for (const c of ringCases.cases) {
      const notes = c.notes.map((n, i) => ({ ts: String(i), kind: 'cron', ...n }) as unknown as Notification)
      const gone = ringGone(notes, c.cap, c.on)
      expect(notes.flatMap((n, i) => (gone.has(n) ? [] : [i])), c.name).toEqual(c.kept)
    }
  })
})

describe.each(bulkCases.cases)('a bulk action acts on what the request names: $name', (c) => {
  // Note 1 waits, 2 is held, 9 waits but the gateway no longer holds it; this tab
  // also raised an approval row. Note 3 arrives while the request is in flight.
  const seed = () => {
    smart(c.tab_on)
    const store = mkStore()
    const tabWaiting = 'tab_waiting' in c ? c.tab_waiting : []
    const read = 'acked_before' in c ? c.acked_before : []
    for (const ts of c.tab_rows) {
      store.dispatch(addNotification({ ...note(ts, ts === '2' && !tabWaiting.includes(ts) ? 'held' : 'waiting'), acked: read.includes(ts) }))
    }
    store.dispatch(addNotification(localApproval))
    return store
  }
  const inFlight = <T,>(mock: { mockImplementationOnce: (f: () => Promise<T>) => unknown }, answer: T) => {
    let finish: (v: T) => void = () => {}
    mock.mockImplementationOnce(() => new Promise<T>(r => { finish = r }))
    return () => finish(answer)
  }

  it('Clear all sends the list it showed and removes what the gateway cleared', async () => {
    const store = seed()
    const answer = inFlight(vi.mocked(api.clearNotifications), c.cleared ? { ok: true, cleared: c.cleared } : { ok: true })
    const clearing = store.dispatch(clearNotifications())
    store.dispatch(addNotification(note('3', 'waiting')))
    answer()
    await clearing
    // With Smart notification off the request is main's: no body at all.
    expect(vi.mocked(api.clearNotifications).mock.calls).toEqual([c.listed ? [c.listed] : []])
    const left = store.getState().notifications.items.map(n => n.ts).sort()
    const gone = new Set([...(c.cleared ?? []), localApproval.ts])
    expect(left).toEqual(c.tab_on ? [...c.tab_rows, '3'].filter(ts => !gone.has(ts)).sort() : [])
  })

  it('Mark all read sends the list it showed and marks what the gateway marked', async () => {
    const store = seed()
    // The gateway names what it marked and the listed notes it still holds unread.
    const stillUnread = (c.listed ?? []).filter(ts => c.unread.includes(ts))
    const answer = inFlight(vi.mocked(api.ackAllNotifications), c.acked ? { ok: true, acked: c.acked, unread: stillUnread } : { ok: true })
    const reading = store.dispatch(ackAllNotifications())
    store.dispatch(addNotification(note('3', 'waiting')))
    answer()
    await reading
    expect(vi.mocked(api.ackAllNotifications).mock.calls).toEqual([c.listed ? [c.listed] : []])
    const unread = store.getState().notifications.items.filter(n => !n.acked).map(n => n.ts).sort()
    // A listed row is read unless the gateway says it is still unread (a held one); a
    // row it no longer holds (9) stays read. Unlisted rows and the late one are untouched.
    const before = new Set('acked_before' in c ? c.acked_before : [])
    const listed = new Set([...(c.listed ?? []), localApproval.ts])
    const expected = [...c.tab_rows, '3'].filter(ts => (listed.has(ts) ? stillUnread.includes(ts) : !before.has(ts)))
    expect(unread).toEqual(c.tab_on ? expected.sort() : ['3'])
  })
})

describe('with Smart notification off', () => {
  it("a teammate's Clear all empties the list, the tab's own approval rows included, whatever the gateway answers", async () => {
    smart(false)
    const store = mkStore()
    for (const n of [note('1'), note('2', 'held'), localApproval]) store.dispatch(addNotification(n))
    // The gateway kept an owner-only note for this teammate and says so.
    vi.mocked(api.clearNotifications).mockResolvedValueOnce({ ok: true, cleared: ['1'] })
    await store.dispatch(clearNotifications())
    expect(store.getState().notifications.items).toEqual([])
  })
})

describe.each([false, true])('stored notes and this tab\'s own approval rows, Smart notification %s', (on) => {
  const row: Notification = { kind: 'approval', ts: 'r', title: 't', body: 'b', approval_id: 'apr', acked: false, _local: true }

  it('share one budget with it off, as before, and have their own with it on', () => {
    smart(on)
    let state = reducer(undefined, addNotification(row))
    for (let i = 0; i < NOTIFICATIONS_RING_CAP; i++) state = reducer(state, addNotification(note(`s${i}`)))
    // Off: one cap of 200, so the oldest row (the approval row) leaves. On: it keeps its seat.
    expect(state.items).toHaveLength(on ? NOTIFICATIONS_RING_CAP + 1 : NOTIFICATIONS_RING_CAP)
    expect(state.items.some(n => n.ts === 'r')).toBe(on)
  })

  it('a deciding local row is kept and evicted once settled, within its budget', () => {
    smart(on)
    let state = reducer(reducer(undefined, addNotification(row)), approvalDecisionBegan('r'))
    const fill = (tag: string) => {
      for (let i = 0; i < LOCAL_ROW_CAP; i++) state = reducer(state, addNotification({ ...row, ts: `${tag}${i}`, approval_id: `${tag}${i}` }))
    }
    fill('a')
    expect(state.items.some(n => n.ts === 'r')).toBe(true)
    expect(state.items.filter(isLocalApprovalRow)).toHaveLength(LOCAL_ROW_CAP)
    state = reducer(state, approvalDecisionSettled({ ts: 'r', outcome: 'refused' }))
    fill('b')
    expect(state.items.some(n => n.ts === 'r')).toBe(false)
    expect(state.retiredApprovals).toEqual({})
  })
})

describe('what a tab says itself, and a read that answers late', () => {
  it('a save this tab says failed takes no seat of a stored note', () => {
    smart(true)
    let state = reducer(undefined, { type: 'noop' })
    for (let i = 0; i < NOTIFICATIONS_RING_CAP; i++) state = reducer(state, addNotification(note(`w${i}`, 'waiting')))
    state = reducer(state, addNotification({ ...note('failed'), kind: 'agent', priority: 'critical', _local: true } as Notification))
    expect(state.items).toHaveLength(NOTIFICATIONS_RING_CAP + 1)
    expect(state.items[0].ts).toBe('w0')
  })

  it('a read made while it was on and answered after it was turned off keeps each note its own priority', () => {
    smart(false)
    const held = { ...note('h', 'held'), priority: 'passive', held_priority: 'default' } as Notification
    const state = reducer(undefined, fetchNotifications.fulfilled({ items: [held], seq: 0, ackSeq: 0, membershipSeq: 0 } as never, 'r', undefined))
    expect(state.items.map(n => n.priority)).toEqual(['default'])
  })

  it.each([[false, 'default'], [true, 'passive']])('a held note delivered while it is %s is listed as %s', (on, priority) => {
    smart(on)
    const held = { ...note('h', 'held'), priority: 'passive', held_priority: 'default' } as Notification
    expect(reducer(undefined, addNotification(held)).items.map(n => n.priority)).toEqual([priority])
  })
})

describe('the unread count the feed and the Notifications page show', () => {
  it('counts every unread note with Smart notification off, and only what the bell counts with it on', async () => {
    const { shownUnreadCount } = await import('../components/notifications/useShownNotes')
    const rows = [
      note('w', 'waiting'),
      { ...note('s', 'waiting'), silenced: true },
      { ...note('p'), priority: 'passive' },
      { ...note('r', 'waiting'), acked: true },
    ] as Notification[]
    expect(shownUnreadCount(rows, false)).toBe(3)
    expect(shownUnreadCount(shownNotes(rows, true), true)).toBe(1)
    // An approval row this tab raised is on the page too, so it counts until it is read.
    const approval = { ...note('a'), kind: 'approval', _local: true } as Notification
    expect(shownUnreadCount(shownNotes([...rows, approval], true), true)).toBe(2)
    expect(shownUnreadCount(shownNotes([...rows, { ...approval, acked: true }], true), true)).toBe(1)
  })
})

describe('a listed Clear all or Mark all read and the rest of the tab', () => {
  it('a fetch in flight when Clear all answers still lands, minus the rows it cleared', async () => {
    smart(true)
    const store = mkStore()
    for (const n of [note('1', 'waiting'), note('2', 'held')]) store.dispatch(addNotification(n))
    let fetched: (v: unknown) => void = () => {}
    vi.mocked(api.notifications).mockImplementationOnce(() => new Promise(r => { fetched = r }) as never)
    const fetching = store.dispatch(fetchNotifications())
    vi.mocked(api.clearNotifications).mockResolvedValueOnce({ ok: true, cleared: ['1'] })
    await store.dispatch(clearNotifications())
    // The fetch began before the clear: it still holds 1, and 5 arrived while the socket was down.
    fetched({ notifications: [note('1', 'waiting'), note('2', 'held'), note('5', 'waiting')], unread: 2 })
    await fetching
    expect(store.getState().notifications.items.map(n => n.ts).sort()).toEqual(['2', '5'])
  })

  it.each([
    ['leaves a muted note the list does not show', true, undefined, ['1'], [true, false]],
    ['takes it once the list shows it', true, { listed: ['1', '2'] }, ['1', '2'], [true, true]],
    ['leaves a row the search left out', true, { listed: ['2'] }, ['2'], [false, true]],
    ['takes the whole list with Smart notification off, as before', false, { listed: ['1'] }, undefined, [true, true]],
  ] as const)('a bulk action %s', async (_what, on, arg, named, read) => {
    smart(on)
    const store = mkStore()
    store.dispatch(addNotification(note('1', 'waiting')))
    store.dispatch(addNotification({ ...note('2', 'waiting'), silenced: true, priority: 'passive' }))
    vi.mocked(api.ackAllNotifications).mockResolvedValueOnce({ ok: true, acked: named, unread: [] } as never)
    const reading = store.dispatch(ackAllNotifications(arg))
    const acked = () => store.getState().notifications.items.map(n => !!n.acked)
    expect(acked()).toEqual(read)
    await reading
    expect(acked()).toEqual(read)
    vi.mocked(api.clearNotifications).mockResolvedValueOnce({ ok: true, cleared: named } as never)
    await store.dispatch(clearNotifications(arg))
    const sent = named ? [[...named]] : []
    expect(vi.mocked(api.ackAllNotifications).mock.calls).toEqual([sent])
    expect(vi.mocked(api.clearNotifications).mock.calls).toEqual([sent])
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual(named ? ['1', '2'].filter(ts => !(named as readonly string[]).includes(ts)) : [])
  })

  it('a note that lands while Mark all read is being saved evicts no row that may come back unread', async () => {
    smart(true)
    const store = mkStore()
    const old = { ...note('0', 'waiting'), acked: true }
    store.dispatch(addNotification(old))
    for (let i = 1; i < NOTIFICATIONS_RING_CAP; i++) store.dispatch(addNotification(note(String(i).padStart(4, '0'), 'waiting')))
    let failed: (e: Error) => void = () => {}
    vi.mocked(api.ackAllNotifications).mockImplementationOnce(() => new Promise((_, no) => { failed = no }) as never)
    const reading = store.dispatch(ackAllNotifications())
    store.dispatch(addNotification(note('9999', 'waiting')))
    // The one row that was read before the press leaves, not one the press flipped.
    expect(store.getState().notifications.items.some(n => n.ts === '0')).toBe(false)
    failed(new Error('500'))
    await reading
    const unread = store.getState().notifications.items.filter(n => !n.acked).map(n => n.ts)
    expect(unread).toHaveLength(NOTIFICATIONS_RING_CAP)
    expect(unread).toContain('0001')
  })

  it('two Mark all read presses that both fail leave every row unread again', async () => {
    smart(true)
    const store = mkStore()
    const fail: ((e: Error) => void)[] = []
    const held = () => new Promise((_, no) => { fail.push(no) }) as never
    vi.mocked(api.ackAllNotifications).mockImplementationOnce(held).mockImplementationOnce(held)
    store.dispatch(addNotification(note('1', 'waiting')))
    const first = store.dispatch(ackAllNotifications())
    store.dispatch(addNotification(note('2', 'waiting')))
    const second = store.dispatch(ackAllNotifications())
    for (const press of fail) press(new Error('500'))
    await Promise.all([first, second])
    expect(store.getState().notifications.items.map(n => [n.ts, !!n.acked])).toEqual(expect.arrayContaining([['1', false], ['2', false]]))
  })

  it('a Mark all read that fails leaves a row read whose own Mark read was saved meanwhile', async () => {
    smart(true)
    const store = mkStore()
    for (const ts of ['1', '2']) store.dispatch(addNotification(note(ts, 'waiting')))
    let saved: () => void = () => {}
    let failed: (e: Error) => void = () => {}
    vi.mocked(api.ackNotification).mockImplementationOnce(() => new Promise(yes => { saved = () => yes({ ok: true }) }) as never)
    vi.mocked(api.ackAllNotifications).mockImplementationOnce(() => new Promise((_, no) => { failed = no }) as never)
    const one = store.dispatch(ackNotification('1'))
    const all = store.dispatch(ackAllNotifications())
    saved()
    await one
    failed(new Error('500'))
    await all
    expect(store.getState().notifications.items.map(n => [n.ts, !!n.acked]).sort()).toEqual([['1', true], ['2', false]])
  })

  /** A Mark read and a Mark all read of note 1, neither answered yet. *between* runs after the first press. */
  const twoReads = (between: (store: ReturnType<typeof mkStore>) => void = () => {}) => {
    smart(true)
    const store = mkStore()
    store.dispatch(addNotification(note('1', 'waiting')))
    let saved: () => void = () => {}
    let failed: (e: Error) => void = () => {}
    vi.mocked(api.ackNotification).mockImplementationOnce(() => new Promise(yes => { saved = () => yes({ ok: true }) }) as never)
    vi.mocked(api.ackAllNotifications).mockImplementationOnce(() => new Promise((_, no) => { failed = no }) as never)
    const one = store.dispatch(ackNotification('1'))
    between(store)
    const all = store.dispatch(ackAllNotifications())
    return {
      read: () => store.getState().notifications.items.map(n => !!n.acked),
      save: async () => { saved(); await one },
      fail: async () => { failed(new Error('500')); await all },
    }
  }

  it('a Mark all read that fails first leaves the row read once its own Mark read is saved', async () => {
    const { read, save, fail } = twoReads()
    await fail()
    await save()
    expect(read()).toEqual([true])
  })

  it('a Mark read answered late takes nothing from a Mark all read pressed after another tab marked the note unread', async () => {
    const { read, save, fail } = twoReads(store => {
      store.dispatch(ackNotificationByTs('1'))
      store.dispatch(unackNotificationByTs('1'))
    })
    await save()
    await fail()
    // The gateway still holds it unread: the last word there was the other tab's.
    expect(read()).toEqual([false])
  })

  it('a note that lands while one row is being marked read does not evict that row', async () => {
    smart(true)
    const store = mkStore()
    for (let i = 0; i < NOTIFICATIONS_RING_CAP; i++) store.dispatch(addNotification(note(String(i).padStart(4, '0'), 'waiting')))
    let failed: (e: Error) => void = () => {}
    vi.mocked(api.ackNotification).mockImplementationOnce(() => new Promise((_, no) => { failed = no }) as never)
    const reading = store.dispatch(ackNotification('0100'))
    store.dispatch(addNotification(note('9999', 'waiting')))
    failed(new Error('500'))
    await reading
    const { items, ackAllFlipped } = store.getState().notifications
    expect(items.find(n => n.ts === '0100')?.acked).toBe(false)
    // As the gateway's ring does, the oldest of the unread rows left instead.
    expect(items.some(n => n.ts === '0000')).toBe(false)
    expect(items).toHaveLength(NOTIFICATIONS_RING_CAP)
    expect(ackAllFlipped).toEqual({})
  })

  it('a note the gateway says is read leaves a full ring first, though its own request has not answered', () => {
    smart(true)
    const store = mkStore()
    for (let i = 0; i < NOTIFICATIONS_RING_CAP; i++) store.dispatch(addNotification(note(String(i).padStart(4, '0'), 'waiting')))
    vi.mocked(api.ackNotification).mockImplementationOnce(() => new Promise(() => {}) as never)
    void store.dispatch(ackNotification('0100'))
    store.dispatch(ackNotificationByTs('0100'))
    store.dispatch(addNotification(note('9999', 'waiting')))
    const { items } = store.getState().notifications
    expect(items.some(n => n.ts === '0100')).toBe(false)
    expect(items.some(n => n.ts === '0000')).toBe(true)
  })

  it("Clear all also removes a notice this tab made itself, and never names it to the gateway", async () => {
    smart(true)
    const store = mkStore()
    store.dispatch(addNotification(note('1', 'waiting')))
    store.dispatch(addNotification({ kind: 'agent', title: 'Could not start a session', body: '', ts: '2', priority: 'critical', _local: true }))
    vi.mocked(api.clearNotifications).mockResolvedValueOnce({ ok: true, cleared: ['1'] } as never)
    await store.dispatch(clearNotifications())
    expect(api.clearNotifications).toHaveBeenCalledWith(['1'])
    expect(store.getState().notifications.items).toEqual([])
  })

  it('Mark all read keeps a row read that the gateway already held read', async () => {
    smart(true)
    const store = mkStore()
    // This tab missed the frame that marked 1 read elsewhere.
    store.dispatch(addNotification(note('1', 'waiting')))
    vi.mocked(api.ackAllNotifications).mockResolvedValueOnce({ ok: true, acked: [], unread: [] })
    await store.dispatch(ackAllNotifications())
    expect(store.getState().notifications.items[0].acked).toBe(true)
  })
})

describe('a full ring after a read change', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })
  const filled = (rows: number) => {
    const store = mkStore()
    for (let i = 0; i < rows; i++) store.dispatch(addNotification(note(String(i).padStart(4, '0'), 'waiting')))
    vi.mocked(api.notifications).mockResolvedValue({ notifications: [note('back', 'waiting')], unread: 1 } as never)
    return store
  }

  it('is read again once for a burst, and takes the row the gateway kept', async () => {
    smart(true)
    const store = filled(NOTIFICATIONS_RING_CAP)
    for (let i = 0; i < 3; i++) store.dispatch(refetchFullRing())
    expect(api.notifications).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    expect(api.notifications).toHaveBeenCalledTimes(1)
    expect(store.getState().notifications.items.some(n => n.ts === 'back')).toBe(true)
    // The next burst earns its own.
    store.dispatch(refetchFullRing())
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    expect(api.notifications).toHaveBeenCalledTimes(2)
  })

  it('is read again when a note could not be marked unread, whose seat may have cost another its own', async () => {
    smart(true)
    const store = filled(NOTIFICATIONS_RING_CAP)
    const read = store.getState().notifications.items[0].ts
    store.dispatch(ackNotificationByTs(read))
    vi.mocked(api.unackNotification).mockRejectedValueOnce(new Error('offline'))
    await store.dispatch(unackNotification(read))
    expect(store.getState().notifications.items.find(n => n.ts === read)?.acked).toBe(true)
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    expect(api.notifications).toHaveBeenCalledTimes(1)
    expect(store.getState().notifications.items.some(n => n.ts === 'back')).toBe(true)
  })

  it('is read again below the cap when a Mark unread and the Mark all read before it both failed', async () => {
    smart(true)
    const store = filled(2)
    vi.mocked(api.notifications).mockResolvedValue({ notifications: [note('0000', 'waiting'), note('0001', 'waiting')], unread: 2 } as never)
    let failed: (e: Error) => void = () => {}
    vi.mocked(api.ackAllNotifications).mockImplementationOnce(() => new Promise((_, no) => { failed = no }) as never)
    vi.mocked(api.unackNotification).mockRejectedValueOnce(new Error('500'))
    const all = store.dispatch(ackAllNotifications())
    const one = store.dispatch(unackNotification('0000'))
    failed(new Error('500'))
    await Promise.all([all, one])
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    // Neither was saved, so the gateway holds both unread.
    expect(store.getState().notifications.items.map(n => !!n.acked)).toEqual([false, false])
  })

  it('leaves a note the gateway no longer holds read, and is read again', async () => {
    smart(true)
    const store = filled(NOTIFICATIONS_RING_CAP)
    const read = store.getState().notifications.items[0].ts
    store.dispatch(ackNotificationByTs(read))
    vi.mocked(api.unackNotification).mockResolvedValueOnce({ ok: false } as never)
    await store.dispatch(unackNotification(read))
    expect(store.getState().notifications.items.find(n => n.ts === read)?.acked).toBe(true)
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    expect(store.getState().notifications.items.some(n => n.ts === 'back')).toBe(true)
  })

  it.each([true, false])('keeps a notice this tab made itself unread after Mark unread, with the setting on: %s', async on => {
    smart(on)
    const store = mkStore()
    store.dispatch(addNotification({ kind: 'agent', title: 'Could not start a session', body: '', ts: '2', priority: 'critical', _local: true }))
    await store.dispatch(ackNotification('2'))
    // The gateway never held it, so its answer names no such note.
    vi.mocked(api.unackNotification).mockResolvedValueOnce({ ok: false } as never)
    await store.dispatch(unackNotification('2'))
    expect(store.getState().notifications.items[0].acked).toBe(false)
  })

  it('is read again when the setting was just turned on, whatever it holds', async () => {
    smart(true)
    const store = filled(2)
    store.dispatch(refetchFullRing(true))
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS)
    expect(api.notifications).toHaveBeenCalledTimes(1)
    expect(store.getState().notifications.items.some(n => n.ts === 'back')).toBe(true)
  })

  it.each([['below the cap', true, NOTIFICATIONS_RING_CAP - 1], ['with Smart notification off', false, NOTIFICATIONS_RING_CAP]] as const)('asks nothing %s', async (_name, on, rows) => {
    smart(on)
    filled(rows).dispatch(refetchFullRing())
    await vi.advanceTimersByTimeAsync(RING_REFETCH_MS * 2)
    expect(api.notifications).not.toHaveBeenCalled()
  })
})

describe('a failed write another request already answered', () => {
  it("the gateway's unread correction wins over the 200 that marked the row read", async () => {
    smart(true)
    const store = mkStore()
    store.dispatch(addNotification(note('1', 'waiting')))
    // The second request found the note read in memory: nothing still unread.
    vi.mocked(api.ackAllNotifications).mockResolvedValueOnce({ ok: true, acked: [], unread: [] })
    await store.dispatch(ackAllNotifications())
    expect(store.getState().notifications.items[0].acked).toBe(true)
    // The first request's write failed: the gateway announces the note unread.
    store.dispatch(unackNotificationByTs('1'))
    expect(store.getState().notifications.items[0].acked).toBe(false)
  })
})
