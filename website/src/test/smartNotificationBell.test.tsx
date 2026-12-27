/**
 * Smart notification (`notification inbox` surface) at the bell: with the
 * preview off every count and the sheet are as before; with it on the bell's
 * badge, the dock badge and the tab title count only what waits, the sheet
 * shows the inbox in the feed's place, and a banner tap opens the inbox
 * without selecting (and so without reading) the note.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { api } from '../api/client'
import { addNotification } from '../store/notificationsSlice'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { NotificationsBellButton } from '../shell/topbar/shellHeader'
import { useNotificationSheet } from '../shell/notifications/notificationSheet'
import { selectUnacknowledgedNotificationCount } from '../surfaces/builtins'
import type { Notification } from '../types'
import { createTestStore, renderWithProviders } from './helpers'
import { INBOX_BACKING_CLASS } from '../shell/notifications/notificationSheet'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

const NOTES: Notification[] = [
  { kind: 'agent', title: 'Unread from before', body: '', ts: '1700000000.1' },
  { kind: 'agent', title: 'Pick one', body: '', ts: '1700000000.2', inbox: 'waiting' },
  { kind: 'agent', title: 'Held', body: '', ts: '1700000000.3', inbox: 'held', priority: 'passive' },
  { kind: 'cron', title: 'Unread cron', body: '', ts: '1700000000.4' },
  // Do Not Disturb silenced a note that waits: under Show muted, never counted.
  { kind: 'cron', title: 'Reminder in quiet hours', body: '', ts: '1700000000.5', inbox: 'waiting', silenced: true, priority: 'passive' },
]

// The sheet loads its feed or inbox on demand; the first import is the slow part.
beforeAll(async () => {
  await import('../components/notifications/NotificationFeed')
  await import('../components/notifications/NotificationInbox')
}, 30_000)

const setBadgeCount = vi.fn()
beforeEach(() => {
  setBadgeCount.mockReset()
  ;(window as unknown as { electronAPI?: unknown }).electronAPI = { setBadgeCount }
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue([])
  vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: [] })
  vi.spyOn(api, 'approvals').mockResolvedValue([])
})
afterEach(() => {
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  delete (window as unknown as { electronAPI?: unknown }).electronAPI
  vi.restoreAllMocks()
})

const At = () => <p data-testid="at">{useLocation().pathname}</p>

function renderBell(preview: boolean) {
  if (preview) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  const store = createTestStore()
  for (const n of NOTES) store.dispatch(addNotification(n))
  renderWithProviders(<LocalOverlayRoot hidden={false}><NotificationsBellButton /><At /></LocalOverlayRoot>, { store })
  const badge = () => document.querySelector('[data-testid="notifications-bell-host"] button > span[aria-hidden="true"]')
  return { store, badge }
}

describe('bell counts', () => {
  it('counts every unread loud note with Smart notification off', async () => {
    const { store, badge } = renderBell(false)
    expect(badge()).toHaveTextContent('3')
    await waitFor(() => expect(setBadgeCount).toHaveBeenLastCalledWith(3))
    expect(selectUnacknowledgedNotificationCount(store.getState(), { smartNotification: false })).toBe(3)
  })

  it('counts only what waits with Smart notification on', async () => {
    const { store, badge } = renderBell(true)
    await waitFor(() => expect(badge()).toHaveTextContent('1'))
    await waitFor(() => expect(setBadgeCount).toHaveBeenLastCalledWith(1))
    expect(selectUnacknowledgedNotificationCount(store.getState(), { smartNotification: true })).toBe(1)
  })

  it('lists a waiting note Do Not Disturb silenced, and counts it nowhere', async () => {
    const { badge } = renderBell(true)
    await waitFor(() => expect(badge()).toHaveTextContent('1'))
    fireEvent.click(screen.getByRole('button', { name: /Notifications/ }))
    fireEvent.click(await screen.findByRole('button', { name: 'Show muted (1)' }, LAZY_ROUTE_CHUNK))
    expect((await screen.findAllByText('Reminder in quiet hours')).length).toBeGreaterThan(0)
  })
})

describe('the sheet', () => {
  it('shows the feed with Smart notification off', async () => {
    renderBell(false)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    expect(await screen.findByTestId('notification-feed-list', {}, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
    expect(screen.queryByTestId('notification-inbox')).toBeNull()
  })

  it('shows the inbox with Smart notification on', async () => {
    renderBell(true)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    expect(await screen.findByTestId('notification-inbox', {}, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
    expect(screen.queryByTestId('notification-feed-list')).toBeNull()
    expect(screen.getByText('Pick one')).toBeInTheDocument()
    expect(screen.queryByText('Unread from before')).toBeNull()
  })

  it.each([false, true])('leads to the Notifications page through one Open inbox link (Smart notification on: %s)', async on => {
    renderBell(on)
    const bell = screen.getByRole('button', { name: 'Notifications' })
    fireEvent.click(bell)
    await screen.findByTestId(on ? 'notification-inbox' : 'notification-feed-list', {}, LAZY_ROUTE_CHUNK)
    fireEvent.click(screen.getByRole('button', { name: 'Open inbox' }))
    await waitFor(() => expect(bell).toHaveAttribute('aria-expanded', 'false'))
    expect(screen.getByTestId('at')).toHaveTextContent('/notifications')
  })

  it('backs the inbox with the detail card material, and the old sheet keeps its see-through column', async () => {
    renderBell(true)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    await screen.findByTestId('notification-inbox', {}, LAZY_ROUTE_CHUNK)
    const backing = screen.getByTestId('notification-inbox-backing')
    // The detail card's own opaque material, not glass a page can read through.
    expect(INBOX_BACKING_CLASS.split(' ')).toEqual(expect.arrayContaining(['bg-card', 'border', 'border-border', 'rounded-xl', 'shadow-xl']))
    expect(INBOX_BACKING_CLASS).not.toMatch(/glass|\/\d|backdrop|bg-transparent/)
    expect(backing.className.split(/\s+/)).toEqual(expect.arrayContaining([...INBOX_BACKING_CLASS.split(' '), 'absolute', 'inset-y-0', 'pointer-events-auto']))
    expect(backing).toHaveAttribute('aria-hidden', 'true')
    // The column itself: the backing is its child, so it spans the whole column height.
    expect(backing.parentElement).toHaveAttribute('data-nc-phase')
  })

  it('a press where the backing sits still dismisses the sheet', async () => {
    renderBell(true)
    const bell = screen.getByRole('button', { name: 'Notifications' })
    fireEvent.click(bell)
    const list = await screen.findByTestId('notification-inbox-list', {}, LAZY_ROUTE_CHUNK)
    // The empty column under the rows is still the sheet's background.
    fireEvent.pointerDown(list); fireEvent.pointerUp(list); fireEvent.click(list)
    await waitFor(() => expect(bell).toHaveAttribute('aria-expanded', 'false'))
  })

  it('draws no backing with Smart notification off', async () => {
    renderBell(false)
    fireEvent.click(screen.getByRole('button', { name: 'Notifications' }))
    await screen.findByTestId('notification-feed-list', {}, LAZY_ROUTE_CHUNK)
    expect(screen.queryByTestId('notification-inbox-backing')).toBeNull()
  })

  it("opens the inbox on a banner's note without selecting it", () => {
    const store = createTestStore()
    const qc = new QueryClient()
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter>{children}</MemoryRouter></Provider></QueryClientProvider>
    const inbox = renderHook(() => useNotificationSheet(true), { wrapper })
    act(() => { inbox.result.current.openPanelOn('1700000000.2') })
    expect(inbox.result.current.open).toBe(true)
    expect(inbox.result.current.selectedTs).toBeNull()
    expect(inbox.result.current.revealTs).toBe('1700000000.2')
    const feed = renderHook(() => useNotificationSheet(), { wrapper })
    act(() => { feed.result.current.openPanelOn('1700000000.2') })
    expect(feed.result.current.selectedTs).toBe('1700000000.2')
    expect(feed.result.current.revealTs).toBeNull()
  })
})
