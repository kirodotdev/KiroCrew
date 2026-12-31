/**
 * The Notifications page with Smart notification on lists what the bell lists: the live
 * waits (questions, reply options) beside the stored notes, from the bell's own inbox.
 * Dismissing on either takes the item off both; notes already read stay behind "Show read".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import NotificationsPage from '../pages/NotificationsPage'
import { WithNotificationInbox } from '../components/notifications/useNotificationInbox'
import { MOVE_UNDO_MS } from '../components/MoveUndoBar'
import { waitingItemCount } from '../components/notifications/notificationInboxModel'
import { sseConnected, sseSlots, sseSlotsPartial } from '../store/dashboardSlice'
import { addInboxDismissed, addNotification, fetchNotifications } from '../store/notificationsSlice'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import type { ChatSlot, Notification } from '../types'
import { createTestStore } from './helpers'

vi.mock('../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => false }))
configure({ asyncUtilTimeout: 5000 })

const OPTIONS: ChatSlot = { key: 's2', title: 'PR fix', messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'], options_ts: 't1', last_message: 'Rerun or leave it?' }
const PAUSED: ChatSlot = { key: 's3', title: 'Paused run', messages: 2, running: false, needs_input: true, last_activity_ts: '2026-01-01T00:00:00Z' }
const WAITS: Notification = { kind: 'cron', title: 'Banner waits', body: 'Say yes', ts: '1700000000.1', inbox: 'waiting' }
const READ: Notification = { kind: 'cron', title: 'Old alert', body: 'Done with', ts: '1700000000.2', inbox: 'waiting', acked: true }

function setup(route = '/notifications', slots = [OPTIONS]) {
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: [] } as never)
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue(Object.assign([], { resolved: {} }) as never)
  vi.spyOn(api, 'approvals').mockResolvedValue([])
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { smart_notification: true } } as never)
  const dismiss = vi.spyOn(api, 'dismissInboxItems').mockImplementation(async ids => ({ dismissed: [...ids], refused: 0 }))
  const ack = vi.spyOn(api, 'ackNotification').mockResolvedValue(new Response('{}'))
  const store = createTestStore()
  store.dispatch(sseConnected())
  store.dispatch(sseSlotsPartial(false))
  store.dispatch(sseSlots(slots))
  for (const n of [WAITS, READ]) store.dispatch(addNotification(n))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><Provider store={store}><MemoryRouter initialEntries={[route]}>
    <WithNotificationInbox>{inbox => <output data-testid="bell">{inbox ? waitingItemCount(inbox.items) : 'off'}</output>}</WithNotificationInbox>
    <NotificationsPage />
  </MemoryRouter></Provider></QueryClientProvider>)
  return { store, dismiss, ack }
}
/** End the undo window at once: a page that goes away sends the removal it still holds. */
const sendNow = () => act(async () => { window.dispatchEvent(new Event('pagehide')) })
const REMOVE = { name: 'Take off this list' }
const rows = () => within(screen.getByRole('list', { name: 'Waiting on you' })).queryAllByRole('listitem')

beforeEach(() => { localStorage.clear() })
afterEach(() => vi.restoreAllMocks())

describe('NotificationsPage with Smart notification on', () => {
  it('lists the waits the bell lists, with no stat cards', async () => {
    setup()
    await waitFor(() => expect(rows()).toHaveLength(2))
    expect(screen.getByTestId('bell')).toHaveTextContent('2')
    expect(screen.getByTestId('notification-inbox-count')).toHaveTextContent('2')
    expect(screen.queryByText('Heartbeat')).toBeNull()
  })

  it('takes a dismissed wait off the page and the bell, by its reply and not its chat', async () => {
    const { store, dismiss } = setup()
    await waitFor(() => expect(rows()).toHaveLength(2))
    const row = rows().find(r => r.textContent?.includes('PR fix'))!
    fireEvent.click(within(row).getByRole('button', { name: 'Take off this list' }))
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('1'))
    expect(dismiss).not.toHaveBeenCalled()
    await sendNow()
    await waitFor(() => expect(dismiss).toHaveBeenCalledExactlyOnceWith(['options:s2:t1']))
    expect(screen.getByTestId('bell')).toHaveTextContent('1')
    await waitFor(() => expect(screen.queryByText('Removed. Still waiting in the chat.')).toBeNull())
    // Its next reply is another wait.
    act(() => { store.dispatch(sseSlots([{ ...OPTIONS, options_ts: 't2' }])) })
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('2'))
  })

  it('gives a removed item back on Undo, and tells the gateway nothing', async () => {
    const { dismiss } = setup()
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', REMOVE))
    expect(await screen.findByText('Removed. Still waiting in the chat.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('2'))
    expect(screen.getByRole('list', { name: 'Waiting on you' })).toHaveFocus()
    await sendNow()
    expect(dismiss).not.toHaveBeenCalled()
    await waitFor(() => expect(rows()).toHaveLength(2))
  })

  it('sends a removal when its undo window ends, not while the pointer rests on the offer', async () => {
    const { dismiss } = setup()
    await waitFor(() => expect(rows()).toHaveLength(2))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', REMOVE))
      const bar = screen.getByTestId('notification-inbox-undo')
      fireEvent.mouseEnter(bar)
      fireEvent.mouseMove(bar)
      act(() => { vi.advanceTimersByTime(MOVE_UNDO_MS * 2) })
      expect(dismiss).not.toHaveBeenCalled()
      fireEvent.mouseLeave(bar)
      await act(async () => { vi.advanceTimersByTime(MOVE_UNDO_MS) })
      expect(dismiss).toHaveBeenCalledExactlyOnceWith(['options:s2:t1'])
    } finally { vi.useRealTimers() }
  })

  it('sends a removal in time when its bar appears under a pointer that does not move', async () => {
    const { dismiss } = setup()
    await waitFor(() => expect(rows()).toHaveLength(2))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', REMOVE))
      fireEvent.mouseEnter(screen.getByTestId('notification-inbox-undo'))
      await act(async () => { vi.advanceTimersByTime(MOVE_UNDO_MS) })
      expect(dismiss).toHaveBeenCalledExactlyOnceWith(['options:s2:t1'])
    } finally { vi.useRealTimers() }
  })

  it('sends the first removal when a second one follows, and offers to undo the second', async () => {
    const { dismiss } = setup('/notifications', [OPTIONS, { ...OPTIONS, key: 's4', title: 'Other fix', options_ts: 't4' }])
    const clear = vi.spyOn(api, 'clearNotifications').mockResolvedValue({ ok: true, cleared: [WAITS.ts] } as never)
    await waitFor(() => expect(rows()).toHaveLength(3))
    fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', REMOVE))
    fireEvent.click(within(rows().find(r => r.textContent?.includes('Banner waits'))!).getByRole('button', { name: 'Dismiss notification' }))
    await waitFor(() => expect(dismiss).toHaveBeenCalledExactlyOnceWith(['options:s2:t1']))
    // A note has no chat behind it, so its line promises none.
    expect(await screen.findByText('Removed.')).toBeInTheDocument()
    expect(clear).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('1'))
  })

  it('sends a wait and its note at once when the page goes away, so neither is lost with it', async () => {
    const { store, dismiss } = setup()
    act(() => { store.dispatch(addNotification(FOLDED)) })
    const clear = vi.spyOn(api, 'clearNotifications').mockReturnValue(new Promise(() => {}) as never)
    await removeFolded()
    expect(clear).toHaveBeenCalledExactlyOnceWith([FOLDED.ts])
    expect(dismiss).toHaveBeenCalledExactlyOnceWith(['options:s2:t1'])
  })

  it("follows another device's dismissal, and a chat's next activity lists it again", async () => {
    const { store } = setup('/notifications', [PAUSED])
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('2'))
    act(() => { store.dispatch(addInboxDismissed([`chat:s3@${PAUSED.last_activity_ts}`])) })
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('1'))
    act(() => { store.dispatch(sseSlots([{ ...PAUSED, last_activity_ts: '2026-01-02T00:00:00Z' }])) })
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('2'))
  })

  it('lists nothing until the first read says which waits were taken off, so none opens and vanishes', async () => {
    const { store } = setup()
    act(() => { store.dispatch(fetchNotifications.pending('r1', undefined)) })
    expect(screen.getByTestId('bell')).toHaveTextContent('0')
    act(() => { store.dispatch(fetchNotifications.fulfilled({ items: [WAITS], seq: store.getState().notifications.clearSeq, ackSeq: 0, membershipSeq: 0, keepHeld: undefined, inboxDismissed: ['options:s2:t1'] }, 'r1', undefined)) })
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('1'))
    expect(rows()[0]).toHaveTextContent('Banner waits')
  })

  it('lists what waits when that read fails', async () => {
    const { store } = setup()
    act(() => { store.dispatch(fetchNotifications.pending('r1', undefined)) })
    act(() => { store.dispatch(fetchNotifications.rejected(new Error('down'), 'r1', undefined)) })
    await waitFor(() => expect(screen.getByTestId('bell')).toHaveTextContent('2'))
  })

  it('keeps the item listed and says so when the gateway refuses', async () => {
    const { dismiss } = setup()
    dismiss.mockRejectedValue(new Error('no'))
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', { name: 'Take off this list' }))
    await sendNow()
    expect(await screen.findByText('Some notifications could not be cleared. Try again.')).toBeInTheDocument()
    await waitFor(() => expect(rows()).toHaveLength(2))
  })

  // The note folds into the choice of its chat, so one row stands for both.
  const FOLDED: Notification = { kind: 'agent', title: 'Rerun?', body: 'Rerun or leave it?', ts: '1700000000.3', inbox: 'waiting', asks_user: true, slot: 's2', reply_ts: 't1' } as Notification
  const pressFolded = async () => {
    await waitFor(() => expect(rows()).toHaveLength(2))
    fireEvent.click(within(rows().find(r => r.textContent?.includes('PR fix'))!).getByRole('button', REMOVE))
  }
  const removeFolded = async () => {
    await pressFolded()
    await sendNow()
  }

  it('keeps the wait to retry from when the note it stands for cannot be cleared', async () => {
    const { store, dismiss } = setup()
    act(() => { store.dispatch(addNotification(FOLDED)) })
    vi.spyOn(api, 'clearNotifications').mockRejectedValue(new Error('no'))
    await pressFolded()
    // The next removal sends this one while the page stays.
    fireEvent.click(within(rows().find(r => r.textContent?.includes('Banner waits'))!).getByRole('button', { name: 'Dismiss notification' }))
    expect(await screen.findByText('Some notifications could not be cleared. Try again.')).toBeInTheDocument()
    expect(dismiss).not.toHaveBeenCalled()
    await waitFor(() => expect(rows().some(r => r.textContent?.includes('PR fix'))).toBe(true))
  })

  it('clears the note a removed wait stands for, and no other', async () => {
    const { store, dismiss } = setup()
    act(() => { store.dispatch(addNotification(FOLDED)) })
    const clear = vi.spyOn(api, 'clearNotifications').mockResolvedValue({ ok: true, cleared: [FOLDED.ts] } as never)
    await removeFolded()
    await waitFor(() => expect(dismiss).toHaveBeenCalledWith(['options:s2:t1']))
    expect(clear).toHaveBeenCalledExactlyOnceWith([FOLDED.ts])
  })

  it('keeps read notes behind Show read, with a way back', async () => {
    setup()
    fireEvent.click(await screen.findByRole('button', { name: 'Show read (1)' }))
    expect(screen.getByText('Old alert')).toBeInTheDocument()
    expect(screen.queryByText('Banner waits')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Waiting on you' }))
    await waitFor(() => expect(rows()).toHaveLength(2))
  })

  it('opens a linked note that waits in the inbox without reading it, and a read one in the read view', async () => {
    const { ack } = setup(`/notifications?note=${WAITS.ts}`)
    await waitFor(() => expect(within(screen.getByTestId('notification-inbox-card')).getByRole('heading', { name: 'Banner waits' })).toBeInTheDocument())
    expect(ack).not.toHaveBeenCalled()
  })

  it('opens a linked note already read in the read view', async () => {
    setup(`/notifications?note=${READ.ts}`)
    expect(await screen.findByRole('button', { name: 'Waiting on you' })).toBeInTheDocument()
    expect(screen.getAllByText('Old alert').length).toBeGreaterThan(1)
  })
})
