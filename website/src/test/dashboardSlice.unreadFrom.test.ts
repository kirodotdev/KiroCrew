/**
 * Mark as unread on ONE reply (`unreadFrom`): the chat-level manual reminder
 * plus which reply it points at. The entry lives exactly as long as the manual
 * sentinel, belongs to this tab only, and nothing but a read in this window
 * clears it.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import dashboardReducer, { markSlotRead, markSlotUnread, markSlotUnreadFrom, remoteSlotRead, removeSlotOptimistic, restoreUnreadFrom, MANUAL_UNREAD } from '../store/dashboardSlice'
import { __resetSharedUnreadQueueForTests, drainUnreadKeys } from '../store/dashboard/unread'
import { sharedItem } from './unreadStorageTestUtils'

const SLOT = 'chat-a'
const REPLY = { ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' }
const LATER = '2026-12-14T11:00:00+00:00'

const fresh = () => dashboardReducer(undefined, { type: '@@INIT' })
const marked = () => dashboardReducer(fresh(), markSlotUnreadFrom({ slot: SLOT, ...REPLY }))
const storedFrom = () => JSON.parse(sessionStorage.getItem('mc-unread-from') ?? '{}') as Record<string, unknown>
const storedSince = () => JSON.parse(sessionStorage.getItem('mc-unread-since') ?? '{}') as Record<string, unknown>

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  __resetSharedUnreadQueueForTests()
})

describe('marking one reply as unread', () => {
  it('lights the chat, records the manual sentinel and names the reply', () => {
    const st = marked()
    expect(st.unreadSlots).toContain(SLOT)
    expect(st.unreadSince[SLOT]).toBe(MANUAL_UNREAD)
    expect(st.unreadFrom[SLOT]).toEqual(REPLY)
  })

  it('keeps a reply that has no mid by its ts alone', () => {
    const st = dashboardReducer(fresh(), markSlotUnreadFrom({ slot: SLOT, ts: REPLY.ts }))
    expect(st.unreadFrom[SLOT]).toEqual({ ts: REPLY.ts })
  })

  it('refuses a reply with no ts, which could not be found again', () => {
    const st = dashboardReducer(fresh(), markSlotUnreadFrom({ slot: SLOT, ts: '' }))
    expect(st.unreadSlots).not.toContain(SLOT)
    expect(st.unreadFrom[SLOT]).toBeUndefined()
  })

  it('persists to this tab only and never to the shared record', () => {
    marked()
    expect(storedSince()[SLOT]).toBe(MANUAL_UNREAD)
    expect(storedFrom()[SLOT]).toEqual(REPLY)
    expect(sharedItem('mc-unread-shared')).toBeNull()
    expect(localStorage.getItem('mc-unread-from')).toBeNull()
  })

  it('a second mark in the same chat replaces the first', () => {
    const st = dashboardReducer(marked(), markSlotUnreadFrom({ slot: SLOT, ts: LATER, mid: 'm-9' }))
    expect(st.unreadFrom[SLOT]).toEqual({ ts: LATER, mid: 'm-9' })
    expect(st.unreadSlots.filter(k => k === SLOT)).toHaveLength(1)
    expect(storedFrom()[SLOT]).toEqual({ ts: LATER, mid: 'm-9' })
  })

  it('a read in this window clears the badge, the sentinel and the reply', () => {
    const st = dashboardReducer(marked(), markSlotRead(SLOT))
    expect(st.unreadSlots).not.toContain(SLOT)
    expect(st.unreadSince[SLOT]).toBeUndefined()
    expect(st.unreadFrom[SLOT]).toBeUndefined()
    expect(storedSince()[SLOT]).toBeUndefined()
    expect(storedFrom()[SLOT]).toBeUndefined()
  })

  it('a read relayed from another window, newer than the reply, clears nothing', () => {
    const st = dashboardReducer(marked(), remoteSlotRead({ slot: SLOT, readTs: LATER }))
    expect(st.unreadSlots).toContain(SLOT)
    expect(st.unreadSince[SLOT]).toBe(MANUAL_UNREAD)
    expect(st.unreadFrom[SLOT]).toEqual(REPLY)
  })

  it('a message arriving later neither moves nor clears the mark', () => {
    const st = dashboardReducer(marked(), markSlotUnread({ slot: SLOT, ts: LATER }))
    expect(st.unreadSince[SLOT]).toBe(MANUAL_UNREAD)
    expect(st.unreadFrom[SLOT]).toEqual(REPLY)
  })

  it('closing the chat drops the mark', () => {
    const st = dashboardReducer(marked(), removeSlotOptimistic(SLOT))
    expect(st.unreadFrom[SLOT]).toBeUndefined()
    expect(storedFrom()[SLOT]).toBeUndefined()
  })

  it('a chat drained from the slot list drops the mark and leaves another chat its own', () => {
    const st = structuredClone(dashboardReducer(marked(), markSlotUnreadFrom({ slot: 'chat-b', ts: LATER })))
    drainUnreadKeys(st, new Set([SLOT]))
    expect(st.unreadFrom[SLOT]).toBeUndefined()
    expect(st.unreadFrom['chat-b']).toEqual({ ts: LATER })
    expect(storedFrom()).toEqual({ 'chat-b': { ts: LATER } })
  })
})

describe('restoring marked replies after a reload', () => {
  const since = { [SLOT]: MANUAL_UNREAD }

  it('brings back an entry whose manual sentinel came back too', () => {
    marked()
    expect(restoreUnreadFrom(since)).toEqual({ [SLOT]: REPLY })
  })

  it('drops an entry with no sentinel, or one guarded by a message watermark', () => {
    marked()
    expect(restoreUnreadFrom({})).toEqual({})
    expect(restoreUnreadFrom({ [SLOT]: LATER })).toEqual({})
  })

  it.each([
    ['malformed JSON', '{not json'],
    ['an array', '[]'],
    ['a null document', 'null'],
    ['an entry with no ts', JSON.stringify({ [SLOT]: { mid: 'm-2' } })],
    ['an entry whose ts is not a string', JSON.stringify({ [SLOT]: { ts: 7 } })],
    ['an entry that is not an object', JSON.stringify({ [SLOT]: 'yesterday' })],
  ])('drops %s', (_name, raw) => {
    sessionStorage.setItem('mc-unread-from', raw)
    expect(restoreUnreadFrom(since)).toEqual({})
  })

  it('keeps the ts and drops a mid that is not a string', () => {
    sessionStorage.setItem('mc-unread-from', JSON.stringify({ [SLOT]: { ts: REPLY.ts, mid: 4 } }))
    expect(restoreUnreadFrom(since)).toEqual({ [SLOT]: { ts: REPLY.ts } })
  })
})
