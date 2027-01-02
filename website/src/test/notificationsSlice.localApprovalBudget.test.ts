/**
 * With Smart notification on, the ring cap budgets stored notes and this tab's own
 * approval rows apart (with it off one budget holds every row, as before; see
 * `notificationsSlice.smartNotification.test.ts`): the
 * stored notes get `NOTIFICATIONS_RING_CAP` seats, as the gateway's store does,
 * and the local approval rows (`_local`, no stored copy) get their own
 * `LOCAL_ROW_CAP`. A local row must never evict a note the gateway still
 * lists, on any path: a live approval frame or a reconnect adoption (both go
 * through `addNotification`), or a snapshot that keeps a row this tab holds.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import reducer, {
  addNotification,
  applyNotificationDismiss,
  approvalDecisionBegan,
  fetchNotifications,
  LOCAL_ROW_CAP,
  NOTIFICATIONS_RING_CAP,
} from '../store/notificationsSlice'
import { api } from '../api/client'
import type { Notification } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn(async () => ({ notifications: [], unread: 0 })),
  },
}))

const mkStore = () => configureStore({ reducer: { notifications: reducer } })
const stored = (i: number): Notification =>
  ({ kind: 'agent', title: `n${i}`, body: '', ts: `n${i}`, inbox: 'waiting', acked: false })
const storedNotes = (count: number) => Array.from({ length: count }, (_, i) => stored(i))
const local = (ts: string): Notification =>
  ({ kind: 'approval', title: ts, body: '', ts, approval_id: ts, approval_instance: `${ts}-i`, _local: true, acked: false })
const smart = (on: boolean) => { if (on) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1'); else localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY) }
const snapshot = (store: ReturnType<typeof mkStore>, items: Notification[], keepHeld?: boolean) => {
  const s = store.getState().notifications
  store.dispatch(fetchNotifications.fulfilled(
    { items, seq: s.clearSeq, ackSeq: s.ackSeq ?? 0, membershipSeq: s.membershipSeq ?? 0, keepHeld }, '', undefined))
}
const tsOf = (store: ReturnType<typeof mkStore>) => store.getState().notifications.items.map(n => n.ts)

// Each test's answers end with it: a reset keeps the `vi.fn(impl)` default above.
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { smart(false); vi.clearAllMocks() })

describe('the local approval budget, Smart notification on', () => {
  beforeEach(() => { smart(true) })

  it('keeps all 200 stored waiting notes when a local approval row arrives', () => {
    const store = mkStore()
    for (const n of storedNotes(NOTIFICATIONS_RING_CAP)) store.dispatch(addNotification(n))
    store.dispatch(addNotification(local('a1')))
    expect(tsOf(store)).toEqual([...storedNotes(NOTIFICATIONS_RING_CAP).map(n => n.ts), 'a1'])
  })

  it('keeps all 200 stored waiting notes when a snapshot keeps a row this tab is deciding', () => {
    const store = mkStore()
    store.dispatch(addNotification(local('a1')))
    store.dispatch(approvalDecisionBegan('a1'))
    snapshot(store, storedNotes(NOTIFICATIONS_RING_CAP))
    const ts = tsOf(store)
    expect(ts).toHaveLength(NOTIFICATIONS_RING_CAP + 1)
    expect(ts).toContain('a1')
    for (const n of storedNotes(NOTIFICATIONS_RING_CAP)) expect(ts).toContain(n.ts)
  })

  it('keeps all 200 stored waiting notes when a keep-held snapshot keeps an idle local row', () => {
    const store = mkStore()
    store.dispatch(addNotification(local('a1')))
    snapshot(store, storedNotes(NOTIFICATIONS_RING_CAP), true)
    const ts = tsOf(store)
    expect(ts).toHaveLength(NOTIFICATIONS_RING_CAP + 1)
    expect(ts).toContain('a1')
  })

  it('bounds local approval rows on their own, oldest first, without touching stored notes', () => {
    const store = mkStore()
    for (const n of storedNotes(NOTIFICATIONS_RING_CAP)) store.dispatch(addNotification(n))
    for (let i = 0; i < LOCAL_ROW_CAP + 3; i++) store.dispatch(addNotification(local(`a${i}`)))
    const items = store.getState().notifications.items
    expect(items.filter(n => n._local)).toHaveLength(LOCAL_ROW_CAP)
    expect(items.filter(n => !n._local)).toHaveLength(NOTIFICATIONS_RING_CAP)
    expect(items.some(n => n.ts === 'a0')).toBe(false)
    expect(items.at(-1)?.ts).toBe(`a${LOCAL_ROW_CAP + 2}`)
  })

  it('still evicts the oldest stored note when a stored note overflows the ring', () => {
    const store = mkStore()
    store.dispatch(addNotification(local('a1')))
    for (const n of storedNotes(NOTIFICATIONS_RING_CAP + 1)) store.dispatch(addNotification(n))
    const ts = tsOf(store)
    expect(ts).toHaveLength(NOTIFICATIONS_RING_CAP + 1)
    expect(ts).toContain('a1')
    expect(ts).not.toContain('n0')
  })

  it('refetches on a dismissal only when the stored notes fill the ring', async () => {
    const store = mkStore()
    for (const n of storedNotes(NOTIFICATIONS_RING_CAP - 1)) store.dispatch(addNotification(n))
    store.dispatch(addNotification(local('a1')))
    await store.dispatch(applyNotificationDismiss('n0'))
    expect(api.notifications).not.toHaveBeenCalled()
    store.dispatch(addNotification(stored(NOTIFICATIONS_RING_CAP)))
    store.dispatch(addNotification(stored(NOTIFICATIONS_RING_CAP + 1)))
    await store.dispatch(applyNotificationDismiss('n1'))
    expect(api.notifications).toHaveBeenCalledTimes(1)
  })
})
