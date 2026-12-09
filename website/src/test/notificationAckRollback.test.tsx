/**
 * A refused read-state write puts the row back the way the server still has it,
 * as a refused single "Mark read" already does (`ackNotification.rejected`).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import { useAppSelector, type RootState } from '../store'
import { ackAllNotifications, ackNotificationByTs, unackNotificationByTs } from '../store/notificationsSlice'
import { api } from '../api/client'
import type { Notification } from '../types'
import '../i18n/all'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn(),
    unackNotification: vi.fn(),
    ackAllNotifications: vi.fn(),
    deleteNotification: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
    cron: vi.fn(),
  },
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))

const note = (over: Partial<Notification>): Notification => ({
  kind: 'info', ts: '2026-12-01T10:00:00Z', title: 'Note', body: 'body', acked: false, ...over,
} as Notification)

const storeWith = (items: Notification[]) =>
  createTestStore({ notifications: { items } as RootState['notifications'] })

const ackedOf = (store: ReturnType<typeof createTestStore>) =>
  store.getState().notifications.items.map(n => n.acked)

function StoredDetail({ ts }: { ts: string }) {
  const n = useAppSelector(s => s.notifications.items.find(i => i.ts === ts))
  return n ? <NotificationDetailPanel n={n} onClose={() => {}} /> : null
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(api.unackNotification).mockReset()
  vi.mocked(api.ackAllNotifications).mockReset()
})

describe('read-state rollback on a refused write', () => {
  it('a refused Mark unread shows the note read again', async () => {
    vi.mocked(api.unackNotification).mockRejectedValue(new Error('500 Internal Server Error'))
    const store = storeWith([note({ ts: 't1', acked: true })])
    renderWithProviders(<StoredDetail ts="t1" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /Mark unread/ }))
    await waitFor(() => expect(api.unackNotification).toHaveBeenCalledWith('t1'))
    await waitFor(() => expect(ackedOf(store)).toEqual([true]))
    expect(screen.getByRole('button', { name: /Mark unread/ })).toBeTruthy()
  })

  it('a refused Mark all read shows the unread notes unread again and keeps a read one read', async () => {
    vi.mocked(api.ackAllNotifications).mockRejectedValue(new Error('500 Internal Server Error'))
    const store = storeWith([
      note({ ts: 't1', acked: false }),
      note({ ts: 't2', acked: true }),
      note({ ts: 't3', acked: false }),
    ])
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /^All$/ }))
    await waitFor(() => expect(api.ackAllNotifications).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(ackedOf(store)).toEqual([false, true, false]))
    expect(screen.getByRole('button', { name: /^All$/ })).toBeTruthy()
  })

  it('frames that land while a refused Mark all read is in flight are not overwritten by its rollback', async () => {
    let refuse: (e: Error) => void = () => {}
    vi.mocked(api.ackAllNotifications).mockImplementation(() => new Promise((_r, rej) => { refuse = rej }))
    const store = storeWith([
      note({ ts: 't1', acked: true }),
      note({ ts: 't2', acked: false }),
      note({ ts: 't3', acked: false }),
    ])
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store })
    await userEvent.click(screen.getByRole('button', { name: /^All$/ }))
    expect(ackedOf(store)).toEqual([true, true, true])
    await act(async () => {
      store.dispatch(unackNotificationByTs('t1'))
      store.dispatch(ackNotificationByTs('t3'))
    })
    await act(async () => { refuse(new Error('500 Internal Server Error')) })
    await waitFor(() => expect(ackedOf(store)).toEqual([false, false, true]))
    expect(screen.getByRole('button', { name: /^All$/ })).toBeTruthy()
  })

  it('a Mark all read whose broadcast landed keeps the notes read when its response is lost', async () => {
    let refuse: (e: Error) => void = () => {}
    vi.mocked(api.ackAllNotifications).mockImplementation(() => new Promise((_r, rej) => { refuse = rej }))
    const store = storeWith([note({ ts: 't1', acked: false }), note({ ts: 't2', acked: false })])
    const request = store.dispatch(ackAllNotifications())
    expect(ackedOf(store)).toEqual([true, true])
    store.dispatch(ackNotificationByTs('*'))
    refuse(new Error('network error'))
    const settled = await request
    expect(settled.type).toBe(ackAllNotifications.rejected.type)
    expect(ackedOf(store)).toEqual([true, true])
  })
})
