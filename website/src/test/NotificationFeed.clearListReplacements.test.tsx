import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import { applyNotificationDismiss, deleteNotification, NOTIFICATIONS_RING_CAP } from '../store/notificationsSlice'
import type { RootState } from '../store'
import type { Notification } from '../types'

// A note deleted from this tab leaves the list twice: the gateway broadcasts
// `notification_dismiss` to every open socket, this tab's included, and then answers
// the DELETE. Only the first removal changes the list; the second must keep it, or
// every reader of `items` (the open feed among them) re-renders for nothing.

const mockDelete = vi.hoisted(() => vi.fn())
const live = vi.hoisted(() => ({ dispatch: null as null | ((a: unknown) => unknown) }))

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    deleteNotification: (...a: unknown[]) => mockDelete(...a),
    clearNotifications: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('../lib/disintegrate', () => ({ disintegrate: () => Promise.resolve() }))
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const mk = (i: number): Notification => ({
  kind: 'cron', ts: `2026-07-24T10:${String(Math.floor(i / 60)).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}.${String(i).padStart(3, '0')}Z`,
  title: `Note ${i}`, body: 'b'.repeat(1000), acked: false, job_id: `job-${i % 7}`, channel: 'system.cron',
})

// The gateway handles one DELETE at a time (each holds the rewrite lock), and the
// frame and the answer each arrive in their own task.
let serverQueue: Array<() => void> = []
let serverBusy = false
const runServer = () => {
  const next = serverQueue.shift()
  if (!next) { serverBusy = false; return }
  serverBusy = true
  setTimeout(() => { next(); setTimeout(runServer, 0) }, 0)
}

const watchListReplacements = (store: ReturnType<typeof createTestStore>) => {
  const seen = { count: 0 }
  let last = store.getState().notifications.items
  store.subscribe(() => {
    const cur = store.getState().notifications.items
    if (cur !== last) { seen.count += 1; last = cur }
  })
  return seen
}

beforeEach(() => {
  localStorage.clear()
  serverQueue = []
  serverBusy = false
  mockDelete.mockReset().mockImplementation((ts: string) => {
    return new Promise(resolve => {
      serverQueue.push(() => {
        live.dispatch?.(applyNotificationDismiss(ts))
        setTimeout(() => resolve({}), 0)
      })
      if (!serverBusy) runServer()
    })
  })
})
// The server's last timer is the one that marks it idle, so a drained server leaves
// no timer behind for the next test.
afterEach(async () => {
  await waitFor(() => expect(serverBusy).toBe(false), { timeout: 30000 })
  live.dispatch = null
})

// Each list, with the approval row the clear keeps, stays under the ring cap, so no
// dismissal frame takes the at-cap refetch.
describe.each([NOTIFICATIONS_RING_CAP / 4, NOTIFICATIONS_RING_CAP / 2, NOTIFICATIONS_RING_CAP - 2])('a day clear over %i notes', size => {
  it('replaces the list once per note it removes', async () => {
    const items = [...Array.from({ length: size }, (_, i) => mk(i)), { ...mk(size + 5), kind: 'approval', title: 'Keep me' } as Notification]
    const store = createTestStore({ notifications: { items, clearSeq: 0 } as RootState['notifications'] })
    live.dispatch = store.dispatch as (a: unknown) => unknown
    const replaced = watchListReplacements(store)
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store })
    const clearDay = screen.getAllByRole('button').find(b => /clear/i.test(b.getAttribute('aria-label') ?? '') && !/all/i.test(b.getAttribute('aria-label') ?? ''))
    expect(clearDay).toBeTruthy()
    fireEvent.click(clearDay!)
    fireEvent.click(clearDay!)
    await waitFor(() => expect(store.getState().notifications.items.length).toBe(1), { timeout: 30000 })
    await waitFor(() => expect(serverBusy).toBe(false), { timeout: 30000 })
    expect(mockDelete).toHaveBeenCalledTimes(size)
    expect(store.getState().notifications.items.map(n => n.title)).toEqual(['Keep me'])
    expect(replaced.count, `Clear day over ${size} notes replaced the list ${replaced.count} times; each note leaves it once`).toBe(size)
  }, 60000)
})

describe('one note', () => {
  it('replaces the list once when its frame lands before its DELETE answer', async () => {
    const items = Array.from({ length: 20 }, (_, i) => mk(i))
    const store = createTestStore({ notifications: { items, clearSeq: 0 } as RootState['notifications'] })
    live.dispatch = store.dispatch as (a: unknown) => unknown
    const replaced = watchListReplacements(store)
    await store.dispatch(deleteNotification(items[3].ts))
    expect(store.getState().notifications.items.map(n => n.ts)).toEqual(items.filter((_, i) => i !== 3).map(n => n.ts))
    expect(replaced.count, `one delete replaced the list ${replaced.count} times`).toBe(1)
  })

  it('keeps the list for a dismissal of a note this view does not hold', () => {
    const items = Array.from({ length: 20 }, (_, i) => mk(i))
    const store = createTestStore({ notifications: { items, clearSeq: 0 } as RootState['notifications'] })
    const before = store.getState().notifications.items
    const replaced = watchListReplacements(store)
    store.dispatch(applyNotificationDismiss('2026-07-24T09:00:00.000Z'))
    expect(store.getState().notifications.items).toBe(before)
    expect(replaced.count, `a dismissal of a note not held replaced the list ${replaced.count} times`).toBe(0)
  })
})
