// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, within } from '@testing-library/react'
import { api } from '../api/client'
import { createTestStore, renderWithProviders } from './helpers'
import SessionDashboardsPage from '../pages/chat/command-center/SessionDashboardsPage'

vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (html: string | null) => ({ url: html ? '/sandbox/card' : null, pending: false, failed: false, retry: vi.fn() }),
}))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

describe('all session dashboards: a Bot thread card', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { dynamic_dashboard_cards: false } })
    vi.spyOn(api, 'dashboardCard').mockResolvedValue({ card: null, status: 'waiting', published_at: null, content_event_at: null, stale: false })
    vi.spyOn(api, 'pendingQuestions').mockResolvedValue([])
    vi.spyOn(api, 'approvals').mockResolvedValue([])
    vi.spyOn(api, 'workflowRuns').mockResolvedValue({ runs: [] })
    vi.spyOn(api, 'sessionSummary').mockResolvedValue({ enabled: true, stale: false, constraints: [], generated_at: null, user_turns: 0, last_activity: null, intents: [] })
  })

  it('opens a Bot thread on its Bots page and a plain session in chat', async () => {
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial, dashboard: { ...initial.dashboard, connected: true, slotsLoaded: true, slots: [
      { key: 'member-helper-1', title: 'Helper', messages: 2, running: false, mode: 'member', agent: 'Helper Bot' },
      { key: 'plain', title: 'Plain session', messages: 2, running: false },
    ] } })
    renderWithProviders(<SessionDashboardsPage />, { store })
    const cards = await screen.findAllByTestId('session-dashboard-card')
    const card = (slot: string) => cards.find(c => c.getAttribute('data-slot') === slot)!
    // The chat page cannot render a member-mode slot: a /chat?sid= link to one
    // times out and reports the live thread as closed.
    expect(within(card('member-helper-1')).getByRole('link', { name: 'Open session' })).toHaveAttribute('href', '/members?member=Helper%20Bot')
    expect(within(card('plain')).getByRole('link', { name: 'Open session' })).toHaveAttribute('href', '/chat?sid=plain')
  })
})
