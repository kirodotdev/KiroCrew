/**
 * Smart notification's detail card in the REAL bell and sheet: the first card
 * opens by itself only on a measured wide pane; each item's card opens fresh
 * (no scroll offset carried from the last one); laid over a narrow pane the
 * card takes focus and the list under it leaves the tab order; the opaque
 * backing takes presses; and the open card counts as covering the page for the
 * cron notes read in view.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, configure, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { api } from '../api/client'
import { addNotification } from '../store/notificationsSlice'
import { sseConnected, sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { NotificationsBellButton } from '../shell/topbar/shellHeader'
import type { Notification } from '../types'
import { createTestStore, renderWithProviders } from './helpers'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

const cronView = vi.hoisted(() => ({ hidden: [] as boolean[] }))
vi.mock('../hooks/useAckCronNotesInView', () => ({
  useAckCronNotesInView: ({ hidden }: { hidden: boolean }) => { cronView.hidden.push(hidden) },
}))

// What a card draws from the gateway waits on a chain: the config read settles, the live
// list builds, and only then is the inbox read asked for. A loaded worker needs longer
// than the default second for it.
configure({ asyncUtilTimeout: 5000 })

const NOTES: Notification[] = [
  { kind: 'agent', title: 'Pick a branch', body: 'Which branch?\n\n'.repeat(40), ts: '1700000000.2', inbox: 'waiting' },
  { kind: 'agent', title: 'Renew the cert', body: 'It expires Friday.', ts: '1700000000.3', inbox: 'waiting' },
]

beforeAll(async () => {
  await import('../components/notifications/NotificationInbox')
}, 30_000)

/** A ResizeObserver that reports *width* for every element it observes. */
function measureAt(width: number) {
  vi.stubGlobal('ResizeObserver', class {
    constructor(private readonly cb: ResizeObserverCallback) {}
    observe() { this.cb([{ contentRect: { width } } as ResizeObserverEntry], this as unknown as ResizeObserver) }
    unobserve() {}
    disconnect() {}
  })
}

beforeEach(() => {
  cronView.hidden.length = 0
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue([] as never)
  vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: [] })
  vi.spyOn(api, 'approvals').mockResolvedValue([])
})
afterEach(() => {
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function openBell(slots: ChatSlot[] = [], notes: Notification[] = NOTES) {
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  const store = createTestStore()
  store.dispatch(sseConnected())
  store.dispatch(sseSlots(slots))
  for (const n of notes) store.dispatch(addNotification(n))
  renderWithProviders(<LocalOverlayRoot hidden={false}><NotificationsBellButton /></LocalOverlayRoot>, { store })
  const bell = screen.getByRole('button', { name: 'Notifications' })
  fireEvent.click(bell)
  await screen.findByTestId('notification-inbox-list', {}, LAZY_ROUTE_CHUNK)
  return { bell, store }
}
/** The open card: its chunk loads with the first one, as the list's does. */
const openedCard = () => screen.findByTestId('notification-inbox-card', {}, LAZY_ROUTE_CHUNK)
const rowToggle = (title: string) => screen.getAllByRole('button').find(b => b.hasAttribute('data-inbox-toggle') && b.textContent?.includes(title))!

describe('Smart notification card in the sheet', () => {
  it('opens the first card by itself only once the pane is measured wide', async () => {
    // No measure (the test DOM's observer never reports): the list shows, no card.
    await openBell()
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
  })

  it('draws no hint over the open inbox, whose header holds Open inbox', async () => {
    const { bell } = await openBell()
    expect(bell).not.toHaveAttribute('aria-describedby')
    fireEvent.click(bell)
    await waitFor(() => expect(bell).toHaveAccessibleDescription('2 items waiting on you'))
  })

  it('opens the first card by itself on a measured wide pane', async () => {
    measureAt(1400)
    await openBell()
    expect(await openedCard()).toBeInTheDocument()
  })

  it('beside the list the card has a Close that puts it away and returns focus to its row, and no Back', async () => {
    measureAt(1400)
    await openBell()
    await openedCard()
    expect(screen.queryByTestId('notification-inbox-card-back')).toBeNull()
    fireEvent.click(within(screen.getByTestId('notification-inbox-card')).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    expect(screen.getByTestId('notification-inbox-list')).toBeInTheDocument()
    await waitFor(() => expect(document.activeElement).toBe(rowToggle('Pick a branch')))
  })

  it("opens the next item's card as a new card, not the last one's scrolled body", async () => {
    measureAt(1400)
    await openBell()
    await openedCard()
    const firstBody = document.querySelector('[data-inbox-card-body]')!
    fireEvent.click(rowToggle('Renew the cert'))
    await waitFor(() => expect(screen.getByTestId('notification-inbox-card')).toHaveAttribute('data-inbox-card', expect.stringContaining('1700000000.3')))
    const nextBody = document.querySelector('[data-inbox-card-body]')!
    expect(nextBody).not.toBe(firstBody)
    expect(firstBody.isConnected).toBe(false)
  })

  it('the next wait in the same chat opens a new card, not the last one', async () => {
    measureAt(1400)
    const change: ChatSlot = { key: 's3', title: 'Config', messages: 2, running: false, needs_full_chat: true, last_activity_ts: '2026-12-22T10:00:00' }
    const { store } = await openBell([change], [])
    const first = await openedCard()
    act(() => { store.dispatch(sseSlots([{ ...change, last_activity_ts: '2026-12-22T10:05:00' }])) })
    await waitFor(() => expect(first.isConnected).toBe(false))
    expect(screen.getByTestId('notification-inbox-card')).toBeInTheDocument()
  })

  it('laid over a narrow pane, the card takes focus and the list under it leaves the tab order', async () => {
    measureAt(700)
    await openBell()
    const list = screen.getByTestId('notification-inbox-list')
    const toggle = rowToggle('Pick a branch')
    toggle.focus()
    fireEvent.click(toggle)
    const card = await openedCard()
    expect(screen.getByTestId('notification-inbox-card-back')).toBeInTheDocument()
    expect(screen.queryByTestId('notification-inbox-card-close')).toBeNull()
    const wrapper = list.closest('[inert]')
    expect(wrapper).not.toBeNull()
    expect(wrapper).toHaveAttribute('aria-hidden', 'true')
    expect(card.contains(wrapper)).toBe(false)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'Pick a branch', level: 3 })))
    // Back: the list is reachable again.
    fireEvent.click(screen.getByTestId('notification-inbox-card-back'))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    expect(screen.getByTestId('notification-inbox-list').closest('[inert]')).toBeNull()
  })

  it('Escape on a card laid over the list closes the card alone and returns focus to its row', async () => {
    measureAt(700)
    await openBell()
    fireEvent.click(rowToggle('Renew the cert'))
    await openedCard()
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    expect(screen.getByTestId('notification-inbox-list')).toBeInTheDocument()
    // While the card is up the row is inert and takes no focus.
    await waitFor(() => expect(document.activeElement).toBe(rowToggle('Renew the cert')))
  })

  it('a card with several choices gives focus back to its row too', async () => {
    measureAt(1200)
    await openBell([{ key: 's1', title: 'PR fix', messages: 1, running: false, has_options: true, options: ['Rerun', 'Leave it'], options_ts: 't1', last_message: 'Rerun or leave it?' }], [])
    fireEvent.click(await screen.findByTestId('notification-inbox-card-close'))
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector('[data-inbox-toggle]')))
  })

  it('beside a wide pane the list stays in the tab order', async () => {
    measureAt(1400)
    await openBell()
    await openedCard()
    expect(screen.getByTestId('notification-inbox-list').closest('[inert]')).toBeNull()
  })

  it('the backing takes presses: a press on it dismisses the sheet and reaches no page under it', async () => {
    measureAt(1400)
    const { bell } = await openBell()
    await openedCard()
    const backing = screen.getByTestId('notification-inbox-backing')
    expect(backing.className.split(/\s+/)).toContain('pointer-events-auto')
    expect(backing.className.split(/\s+/)).not.toContain('pointer-events-none')
    fireEvent.pointerDown(backing); fireEvent.pointerUp(backing); fireEvent.click(backing)
    await waitFor(() => expect(bell).toHaveAttribute('aria-expanded', 'false'))
  })

  it("a press in a card's More actions menu keeps the sheet and its card, and Escape closes the menu alone", async () => {
    measureAt(1400)
    const links = [{ id: 'one', label: 'Allow this rule', url: '/schedule?allow=1' }, { id: 'two', label: 'Review in job', url: '/schedule?job=j1' }, { id: 'three', label: 'See the runs', url: '/schedule?runs=j1' }]
    const { bell } = await openBell([], [{ ...NOTES[1], actions: links } as Notification])
    const card = await openedCard()
    const more = () => within(card).getByRole('button', { name: 'More actions', hidden: true })
    fireEvent.pointerDown(more(), { button: 0, pointerType: 'mouse' })
    const item = await screen.findByRole('menuitem', { name: 'Review in job' })
    fireEvent.pointerDown(item, { button: 0, pointerType: 'mouse' })
    expect(bell).toHaveAttribute('aria-expanded', 'true')
    expect(item).toBeInTheDocument()
    fireEvent.keyDown(document.activeElement ?? item, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menuitem')).toBeNull())
    expect(bell).toHaveAttribute('aria-expanded', 'true')
    expect(card.isConnected).toBe(true)
  })

  it('the second half of a double press never answers the item that takes the answered one\'s place', async () => {
    measureAt(1400)
    const reads = NOTES.map(n => ({ id: `note:${n.ts}`, slot: null, answer: [{ action: 'ack', method: 'POST', path: '/api/notifications/ack', body: { ts: n.ts } }] }))
    vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: reads } as never)
    const ack = vi.spyOn(api, 'ackNotification').mockResolvedValue(new Response('{}'))
    await openBell()
    const press = async (detail: number) => {
      const button = await within(await openedCard()).findByRole('button', { name: 'Mark read' })
      await act(async () => { fireEvent.click(button, { detail }) })
    }
    await press(1)
    await waitFor(() => expect(screen.getByTestId('notification-inbox-card')).toHaveAttribute('data-inbox-card', expect.stringContaining('1700000000.3')))
    await press(2)
    expect(ack.mock.calls.map(([ts]) => ts)).toEqual(['1700000000.2'])
    // A press of its own answers it.
    await press(1)
    expect(ack.mock.calls.map(([ts]) => ts)).toEqual(['1700000000.2', '1700000000.3'])
  })

  it('counts the open inbox card as covering the page for cron notes in view', async () => {
    measureAt(1400)
    await openBell()
    await openedCard()
    expect(cronView.hidden.at(-1)).toBe(true)
  })
})
