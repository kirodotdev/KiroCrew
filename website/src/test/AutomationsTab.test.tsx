import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import AutomationsTab, { kindLabel, openLabel, stateChip, storeFix } from '../pages/overview/AutomationsTab'
import { getAdvertisedSurfaces } from '../surfaces/registry'
import '../surfaces/builtins'
import { PREVIEW_AUTOMATIONS } from '../utils/previewFlags'
import type { AutomationRow, AutomationsResponse } from '../api/client'

/**
 * The Automations tab of Customize (Feature Preview `automations`): every trigger store's
 * rows, read-only, under three sub-tabs (Time, Watches, Events) with counts, as list
 * rows that open in place to their details. The open sub-tab is kept in this browser.
 */

const row = (overrides: Partial<AutomationRow>): AutomationRow => ({
  source: 'cron', id: 'x', kind: 'agent', name: 'x', owner: 'user', target: 'default',
  next_fire: null, last_fire: null, state: 'on', open: null, managed: false, ...overrides,
})

const payload: AutomationsResponse = {
  now: 1_900_000_000,
  stores: [
    { source: 'cron', path: '/h/crons.json', state: 'ok', error: '', rows: 3 },
    { source: 'autonudge', path: '/h/autonudge.json', state: 'ok', error: '', rows: 2 },
    { source: 'heartbeat', path: '/w/HEARTBEAT.md', state: 'missing', error: '', rows: 0 },
    { source: 'webhook_source', path: '/h/webhooks.json', state: 'unreadable', error: 'not valid JSON', rows: 0 },
    { source: 'register_hook', path: '/h/hooks.json', state: 'ok', error: '', rows: 0 },
    { source: 'resource_subscription', path: '/h/subs.json', state: 'ok', error: '', rows: 1 },
  ],
  rows: [
    row({ id: 'c1', name: 'Morning digest', open: '/schedule?job=c1' }),
    row({ id: 'c2', kind: 'check-in', name: 'Daily Goal Reminder', owner: 'check-in (daily)', open: '/members?member=scout', managed: true }),
    row({ id: 'c3', name: 'stale wake', managed: true }),
    row({ source: 'autonudge', id: 'l1', kind: 'loop', name: 'Keep going', owner: 'chat-1-1', open: '/chat?slot=chat-1-1' }),
    row({ source: 'autonudge', id: 'p1', kind: 'patrol', name: 'patrol01', owner: 'gateway', open: '/chat?slot=chat-3-3' }),
    row({ source: 'resource_subscription', id: 'r1', kind: 'resource subscription', name: 'file:///notes.md' }),
  ],
  total: 6,
}

vi.mock('../api/client', () => ({ api: { automations: vi.fn() } }))

describe('AutomationsTab', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    localStorage.clear()
    const { api } = await import('../api/client')
    vi.mocked(api).automations.mockResolvedValue(payload)
  })
  afterEach(() => localStorage.clear())

  const openRow = async (user: ReturnType<typeof userEvent.setup>, testId: string) => {
    await user.click(within(screen.getByTestId(testId)).getByRole('button'))
  }

  it('shows the total, one sub-tab per trigger with its count, and Time first', async () => {
    renderWithProviders(<AutomationsTab />)
    expect(await screen.findByTestId('automations-total')).toHaveTextContent('Total 6')
    expect(screen.getByTestId('automations-tab-time')).toHaveAttribute('data-state', 'active')
    expect(screen.getByTestId('automations-tab-time')).toHaveTextContent('Time3')
    expect(screen.getByTestId('automations-tab-watches')).toHaveTextContent('Watches2')
    expect(screen.getByTestId('automations-tab-events')).toHaveTextContent('Events1')

    // Time: schedules (the managed stale-wake job among them), check-ins, HEARTBEAT.md.
    const schedules = screen.getByTestId('automations-schedules')
    expect(within(schedules).getByText('Morning digest')).toBeInTheDocument()
    expect(within(schedules).getByText('stale wake')).toBeInTheDocument()
    expect(within(schedules).getAllByText('Managed')).toHaveLength(1)
    const checkIns = screen.getByTestId('automations-check_ins')
    expect(within(checkIns).getByText('Daily Goal Reminder')).toBeInTheDocument()
    expect(within(checkIns).queryByText('stale wake')).toBeNull()
    // A missing store is an empty section.
    expect(within(screen.getByTestId('automations-heartbeat')).getByText('None')).toBeInTheDocument()
    // Rows are a list, not a table: nothing at narrow widths scrolls sideways.
    expect(screen.getByTestId('automations-tab').querySelector('table')).toBeNull()
  })

  it('opens a row in place to its details and a link naming where it goes', async () => {
    const user = userEvent.setup()
    renderWithProviders(<AutomationsTab />)
    await screen.findByTestId('automations-total')
    const button = within(screen.getByTestId('automation-row-cron-c1')).getByRole('button')
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('automation-detail-cron-c1')).toBeNull()
    await openRow(user, 'automation-row-cron-c1')
    expect(button).toHaveAttribute('aria-expanded', 'true')
    const detail = screen.getByTestId('automation-detail-cron-c1')
    expect(button).toHaveAttribute('aria-controls', detail.id)
    expect(within(detail).getByText('default')).toBeInTheDocument()
    // The link names the page it goes to.
    expect(within(detail).getByRole('link', { name: 'Open in Schedule' })).toHaveAttribute('href', '/schedule?job=c1')
    // A check-in opens its Bot.
    await openRow(user, 'automation-row-cron-c2')
    expect(within(screen.getByTestId('automation-detail-cron-c2')).getByRole('link', { name: 'Open Bot' })).toHaveAttribute('href', '/members?member=scout')
  })

  it('switches sub-tabs from the keyboard, and this browser keeps the one left open', async () => {
    const user = userEvent.setup()
    const first = renderWithProviders(<AutomationsTab />)
    const time = await screen.findByTestId('automations-tab-time')
    time.focus()
    await user.keyboard('{ArrowRight}{ArrowRight}')
    const events = screen.getByTestId('automations-tab-events')
    expect(events).toHaveAttribute('data-state', 'active')
    // An unreadable store says so; the rest of the tab still renders.
    // It leads with the file to fix, and shows the store's own error under it.
    const notice = screen.getByTestId('automations-webhook_source-unreadable')
    expect(notice).toHaveTextContent('Fix webhooks.json, then reload this page.')
    expect(notice).toHaveTextContent('not valid JSON')
    const subs = screen.getByTestId('automations-resource_subscription')
    expect(within(subs).getByText('file:///notes.md')).toBeInTheDocument()
    await openRow(user, 'automation-row-resource_subscription-r1')
    expect(within(screen.getByTestId('automation-detail-resource_subscription-r1')).queryByRole('link')).toBeNull()
    first.unmount()

    renderWithProviders(<AutomationsTab />)
    expect(await screen.findByTestId('automations-tab-events')).toHaveAttribute('data-state', 'active')
  })

  it('marks an unreadable store on its sub-tab and the total, before the tab is opened', async () => {
    renderWithProviders(<AutomationsTab />)
    await screen.findByTestId('automations-total')
    // Events holds the unreadable webhook store; Time is open.
    expect(screen.getByTestId('automations-tab-events-incomplete')).toBeInTheDocument()
    expect(screen.queryByTestId('automations-tab-time-incomplete')).toBeNull()
    expect(screen.getByTestId('automations-partial')).toBeInTheDocument()
  })

  it('reads again on every visit, even under a cache that never goes stale', async () => {
    const { api } = await import('../api/client')
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const mount = () => render(
      <QueryClientProvider client={qc}><MemoryRouter><AutomationsTab /></MemoryRouter></QueryClientProvider>,
    )
    const first = mount()
    await screen.findByTestId('automations-total')
    first.unmount()
    mount()
    await screen.findByTestId('automations-total')
    expect(api.automations).toHaveBeenCalledTimes(2)
  })

  it('reads again every half minute while it is open', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { api } = await import('../api/client')
      renderWithProviders(<AutomationsTab />)
      await screen.findByTestId('automations-total')
      expect(api.automations).toHaveBeenCalledTimes(1)
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
      expect(api.automations).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a failed read shows one notice', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).automations.mockRejectedValue(new Error('boom'))
    renderWithProviders(<AutomationsTab />)
    expect(await screen.findByTestId('automations-error')).toBeInTheDocument()
    expect(screen.queryByTestId('automations-tab-time')).toBeNull()
  })
})

describe('Automations state chip and kind words', () => {
  it.each([
    ['on', 'Active', 'ok'],
    ['on, last ok', 'Active', 'ok'],
    ['on, last error', 'Failing', 'warn'],
    ['auto-paused', 'Auto-paused', 'warn'],
    ['paused (3 wakes today; resumes at the next UTC day)', 'Paused', 'warn'],
    ["off (webhook source 'agent' refused by the security policy)", 'Off', 'warn'],
    ['not running (AutoNudge is not running)', 'Not running', 'warn'],
    ['held (approval)', 'Held', 'warn'],
    ['stopped (owner stopped it)', 'Stopped', 'muted'],
    ['waiting', 'Waiting', 'muted'],
    ['failing (last run failed)', 'Failing', 'warn'],
    ['something new', 'something new', 'muted'],
  ])('%s -> %s, %s', (state, label, tone) => {
    // The chip is one short word: the full reason stays in the details, where it wraps.
    expect(stateChip(state)).toEqual({ label, tone })
  })

  it('translates the gateway kind words and keeps a monitor provider', () => {
    expect(kindLabel('reminder')).toBe('Reminder')
    expect(kindLabel('monitor (github_pull_request)')).toBe('Monitor (github_pull_request)')
    expect(kindLabel('brand-new kind')).toBe('brand-new kind')
  })

  it('says what to fix for an unreadable store, by why it could not be read', () => {
    const store = { source: 'cron', path: '/h/cron/crons.json', state: 'unreadable' as const, error: 'e', rows: 0 }
    expect(storeFix(store)).toBe('Fix crons.json, then reload this page.')
    expect(storeFix({ ...store, path: '/h/cron', access_denied: true })).toBe('Let Kiro Crew read cron, then reload this page.')
    expect(storeFix({ ...store, path: '' })).toBe('Kiro Crew could not find this list. Check the data folder, then reload this page.')
  })

  it('names the page each Open link goes to', () => {
    expect(openLabel('/schedule?job=c1')).toBe('Open in Schedule')
    expect(openLabel('/members?member=scout')).toBe('Open Bot')
    expect(openLabel('/chat?slot=chat-1-1')).toBe('Open chat')
    expect(openLabel('/webhooks')).toBe('Open in Webhooks')
    expect(openLabel('/somewhere-new')).toBe('Open')
  })
})

describe('Automations palette and pin entry', () => {
  afterEach(() => localStorage.clear())

  it('is advertised only while the preview is on, and stays off the rail until pinned', () => {
    const entry = () => getAdvertisedSurfaces().find(s => s.navId === 'capabilities-automations')
    expect(entry()).toBeUndefined()
    localStorage.setItem(PREVIEW_AUTOMATIONS, '1')
    expect(entry()?.route).toBe('/capabilities?tab=automations')
    expect(entry()?.pinnable).toBe(true)
  })
})
