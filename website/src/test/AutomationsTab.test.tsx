import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import AutomationsTab from '../pages/overview/AutomationsTab'
import { getAdvertisedSurfaces } from '../surfaces/registry'
import '../surfaces/builtins'
import { PREVIEW_AUTOMATIONS } from '../utils/previewFlags'
import type { AutomationRow, AutomationsResponse } from '../api/client'

/**
 * The Automations tab of Customize (Feature Preview `automations`): every trigger store's
 * rows, read-only, in three groups. Time starts open, Watches and Events closed,
 * and a group's open state is kept in this browser.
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

  it('shows the total of every store and groups rows by trigger, Time open and the rest closed', async () => {
    renderWithProviders(<AutomationsTab />)
    expect(await screen.findByTestId('automations-total')).toHaveTextContent('Total 6')

    expect(screen.getByTestId('automations-group-time-toggle')).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('automations-group-watches-toggle')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByTestId('automations-group-events-toggle')).toHaveAttribute('aria-expanded', 'false')
    // A closed group still counts its rows, per kind.
    expect(screen.getByTestId('automations-group-watches-toggle')).toHaveTextContent('Watches2')
    const counts = screen.getByTestId('automations-group-watches-counts')
    expect(counts).toHaveTextContent('Loops 1')
    expect(counts).toHaveTextContent('Patrols 1')
    expect(counts).not.toHaveTextContent('Monitors')
    expect(screen.queryByTestId('automations-loops')).toBeNull()

    // Time: a schedule opens its job; a check-in is marked managed and opens its Bot.
    const schedules = screen.getByTestId('automations-schedules')
    expect(within(schedules).getByRole('link', { name: 'Open' })).toHaveAttribute('href', '/schedule?job=c1')
    // A managed maintenance job is a schedule, not a check-in: listed here, marked.
    expect(within(schedules).getByText('stale wake')).toBeInTheDocument()
    expect(within(schedules).getAllByText('Managed')).toHaveLength(1)
    expect(within(screen.getByTestId('automations-check_ins')).queryByText('stale wake')).toBeNull()
    const checkIns = screen.getByTestId('automations-check_ins')
    expect(within(checkIns).getByText('Managed')).toBeInTheDocument()
    expect(within(checkIns).getByRole('link', { name: 'Open' })).toHaveAttribute('href', '/members?member=scout')
    // A missing store is an empty section.
    expect(within(screen.getByTestId('automations-heartbeat')).getByText('None')).toBeInTheDocument()
  })

  it('opens and closes a group from the keyboard, and this browser keeps the choice', async () => {
    const user = userEvent.setup()
    const first = renderWithProviders(<AutomationsTab />)
    const events = await screen.findByTestId('automations-group-events-toggle')
    events.focus()
    await user.keyboard('{Enter}')
    expect(events).toHaveAttribute('aria-expanded', 'true')
    const body = document.getElementById(events.getAttribute('aria-controls')!)
    // An unreadable store says so; the rest of the group still renders.
    expect(body).toContainElement(screen.getByTestId('automations-webhook_source-unreadable'))
    expect(screen.getByTestId('automations-webhook_source-unreadable')).toHaveTextContent('not valid JSON')
    const subs = screen.getByTestId('automations-resource_subscription')
    expect(within(subs).getByText('file:///notes.md')).toBeInTheDocument()
    expect(within(subs).queryByRole('link')).toBeNull()

    const time = screen.getByTestId('automations-group-time-toggle')
    time.focus()
    await user.keyboard(' ')
    expect(time).toHaveAttribute('aria-expanded', 'false')
    first.unmount()

    renderWithProviders(<AutomationsTab />)
    expect(await screen.findByTestId('automations-group-events-toggle')).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('automations-group-time-toggle')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByTestId('automations-group-watches-toggle')).toHaveAttribute('aria-expanded', 'false')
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

  it('a table wider than its pane says so with an edge fade', async () => {
    const proto = window.HTMLElement.prototype
    vi.spyOn(proto, 'clientWidth', 'get').mockReturnValue(300)
    vi.spyOn(proto, 'scrollWidth', 'get').mockReturnValue(900)
    vi.spyOn(proto, 'scrollLeft', 'get').mockReturnValue(0)
    try {
      renderWithProviders(<AutomationsTab />)
      const section = await screen.findByTestId('automations-schedules')
      const scroller = section.querySelector('table')!.parentElement!
      act(() => { scroller.dispatchEvent(new Event('scroll')) })
      expect(await screen.findByTestId('automations-schedules-cue-right')).toBeInTheDocument()
      expect(screen.queryByTestId('automations-schedules-cue-left')).toBeNull()
    } finally {
      vi.restoreAllMocks()
    }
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
    expect(screen.queryByTestId('automations-group-time')).toBeNull()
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
