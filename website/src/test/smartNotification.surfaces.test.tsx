/**
 * Every surface that lists notes reads `useShownNotes`: with Smart notification
 * on, the feed, its search and its counts, and the Notifications page's stat
 * cards hold only a note that waits on the person; a held note and one with no
 * `inbox` field are not listed, and there is no switch that shows them. With the
 * preview off every note is listed as before, and turning it off again shows the
 * held note, which was never removed.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, within } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import NotificationsPage from '../pages/NotificationsPage'
import { useShownNotes } from '../components/notifications/useShownNotes'
import { api } from '../api/client'
import type { RootState } from '../store'
import type { Notification } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY, keepSmartNotification } from '../utils/smartNotification'

vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: vi.fn().mockResolvedValue({}),
    ackAllNotifications: vi.fn().mockResolvedValue({}),
    clearNotifications: vi.fn().mockResolvedValue({}),
    updateNotificationChannelSettings: vi.fn().mockResolvedValue({}),
  },
}))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const WAITING: Notification = { kind: 'cron', ts: '2026-09-21T10:00:03.000Z', title: 'Deploy waits for you', body: 'sign off', inbox: 'waiting' }
const HELD: Notification = { kind: 'cron', ts: '2026-09-21T10:00:02.000Z', title: 'Weekly digest ready', body: 'in the folder', inbox: 'held', priority: 'passive' }
const UNSTAMPED: Notification = { kind: 'cron', ts: '2026-09-21T10:00:01.000Z', title: 'Old build passed', body: 'nothing to do' }
const storeWith = () => createTestStore({ notifications: { items: [UNSTAMPED, HELD, WAITING] } as RootState['notifications'] })
const smart = (on: boolean) => { if (on) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1'); else localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY) }

beforeEach(() => { localStorage.clear(); vi.spyOn(document, 'hasFocus').mockReturnValue(true) })
afterEach(() => { smart(false); vi.restoreAllMocks() })

describe.each([false, true])('Smart notification %s', (on) => {
  it('the feed lists, searches and counts only what is shown', () => {
    smart(on)
    renderWithProviders(<NotificationFeed variant="panel" selectedTs={null} onSelect={() => {}} />, { store: storeWith() })
    const titles = () => ['Deploy waits for you', 'Weekly digest ready', 'Old build passed'].filter(t => screen.queryByText(t))
    expect(titles()).toEqual(on ? ['Deploy waits for you'] : ['Deploy waits for you', 'Weekly digest ready', 'Old build passed'])
    fireEvent.change(screen.getByPlaceholderText('Search…'), { target: { value: 'digest' } })
    expect(screen.queryByText('Weekly digest ready') !== null).toBe(!on)
    expect(screen.queryByRole('button', { name: /show muted/i })).toBeNull()
  })

  it("the Notifications page's stat cards count only what is shown", () => {
    smart(on)
    renderWithProviders(<NotificationsPage />, { store: storeWith() })
    const card = (label: RegExp) => within(screen.getByText(label).closest('div')!.parentElement!).getByText(/^\d+$/).textContent
    expect(card(/^total$/i)).toBe(on ? '1' : '3')
    expect(card(/^unread$/i)).toBe(on ? '1' : '3')
    expect(card(/^cron$/i)).toBe(on ? '1' : '3')
    // The subtitle promises all activity, which the page lists only while the setting is off.
    expect(screen.queryByText(/^All agent activity/) !== null).toBe(!on)
  })
})

describe('what Mark all read and Clear all act on', () => {
  const OTHER: Notification = { ...WAITING, ts: '2026-09-21T10:00:04.000Z', title: 'Pay the invoice' }
  const MUTED: Notification = { ...WAITING, ts: '2026-09-21T10:00:05.000Z', title: 'Quiet one', silenced: true }
  const feed = (items: Notification[]) => renderWithProviders(<NotificationFeed variant="panel" selectedTs={null} onSelect={() => {}} />, { store: createTestStore({ notifications: { items } as RootState['notifications'] }) })
  const press = (name: string | RegExp) => act(async () => { fireEvent.click(screen.getByRole('button', { name })) })

  it('is the search result while one is typed', async () => {
    smart(true)
    feed([WAITING, OTHER])
    fireEvent.change(screen.getByPlaceholderText('Search…'), { target: { value: 'invoice' } })
    await press('All')
    expect(api.ackAllNotifications).toHaveBeenCalledWith([OTHER.ts])
    await press('Clear all')
    await press('Clear all')
    expect(api.clearNotifications).toHaveBeenCalledWith([OTHER.ts])
    // Nothing found: neither has a row to act on.
    fireEvent.change(screen.getByPlaceholderText('Search…'), { target: { value: 'no such note' } })
    expect(screen.queryByRole('button', { name: /^(All|Clear all)$/ })).toBeNull()
  })

  it('is a muted note only once it is shown', async () => {
    smart(true)
    feed([MUTED])
    expect(screen.queryByRole('button', { name: /^(All|Clear all)$/ })).toBeNull()
    await press('Show muted (1)')
    await press('All')
    expect(api.ackAllNotifications).toHaveBeenCalledWith([MUTED.ts])
  })
})

describe('useShownNotes', () => {
  it('is the slice list with Smart notification off, and follows the switch both ways', () => {
    const store = storeWith()
    const qc = new QueryClient()
    const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, createElement(Provider, { store, children }))
    const { result } = renderHook(() => useShownNotes(), { wrapper })
    expect(result.current).toBe(store.getState().notifications.items)
    act(() => { keepSmartNotification(true) })
    expect(result.current.map(n => n.title)).toEqual(['Deploy waits for you'])
    act(() => { keepSmartNotification(false) })
    expect(result.current.map(n => n.title)).toEqual(['Old build passed', 'Weekly digest ready', 'Deploy waits for you'])
  })
})
