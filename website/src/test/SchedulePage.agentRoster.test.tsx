/**
 * SchedulePage's own wiring of the roster failure (#5990).
 *
 * The sibling `JobForm.agentRoster` tests hand `rosterFailure` straight to the
 * form, so they pin the FORM's behaviour and say nothing about whether the page
 * ever builds that object. Mutation testing caught exactly that: replacing
 * SchedulePage's `rosterFailure = rosterError ? {...} : undefined` with a
 * constant `undefined` left every other test green while silently restoring the
 * original bug. This file closes that hole by driving the real page against a
 * failing `/api/agents`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { captureMockDefaults } from './mockDefaults'
import { api } from '../api/client'
import { screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

const job = {
  id: 'job-1', name: 'Nightly report', schedule: 'every 1d', message: 'send report', enabled: true,
} as CronJob

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    // The job form also lists the chat sidebar's folders; an unmocked endpoint
    // would fail that load and put a second Retry on screen beside the roster's.
    chatFolders: vi.fn().mockResolvedValue([]),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    createCron: vi.fn().mockResolvedValue({}),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew' }),
    kirocrewAgents: vi.fn(),
    agentCatalog: vi.fn(),
  },
}))

const ROSTER = [
  { name: 'kirocrew', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', description: 'built-in', source: 'kirocrew' },
  { name: 'oncall', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'oncall-kb', description: 'paging', source: 'package' },
]

/** Render the page, open the job's detail dialog, open its agent picker. */
async function openJobAgentPicker() {
  const { api } = await import('../api/client')
  vi.mocked(api).crons.mockResolvedValue({ jobs: [job] })
  renderWithProviders(<SchedulePage />)
  fireEvent.click(await screen.findByText('Nightly report', {}, { timeout: 5000 }))
  fireEvent.click(await screen.findByLabelText('Switch agent', {}, { timeout: 5000 }))
}

// Each test starts from these mocks' own answers: a cleared mock keeps the answer
// an earlier test set, and the next test would read it.
const restoreApiDefaults = captureMockDefaults(api)
beforeEach(restoreApiDefaults)

describe('SchedulePage roster failure wiring (#5990)', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).chatFolders.mockResolvedValue([])
    vi.mocked(api).cronHistoryAll.mockResolvedValue({ runs: [] })
    vi.mocked(api).models.mockResolvedValue([])
    vi.mocked(api).defaultAgent.mockResolvedValue({ default_agent: 'default', default_template: 'kirocrew' })
    vi.mocked(api).kirocrewAgents.mockRejectedValue(new Error('gateway restarting'))
    vi.mocked(api).agentCatalog.mockRejectedValue(new Error('gateway restarting'))
  })

  it('hands the picker a failure it can act on when /api/agents rejects', async () => {
    await openJobAgentPicker()

    await waitFor(() => {
      expect(screen.getByText("Couldn't load the agent list.")).toBeInTheDocument()
    })
    expect(screen.getByText('Retry')).toBeInTheDocument()
    // The trigger still reads the default agent, because that name comes from a
    // SEPARATE query that succeeded -- the exact shape of the report.
    expect(screen.getByLabelText('Switch agent')).toHaveTextContent('kirocrew')
    expect(screen.queryByText('No matches')).not.toBeInTheDocument()
  })

  it('recovers the roster through the page\u2019s own reload', async () => {
    const { api } = await import('../api/client')
    await openJobAgentPicker()
    await waitFor(() => expect(screen.getByText('Retry')).toBeInTheDocument())

    vi.mocked(api).kirocrewAgents.mockResolvedValue({ agents: ROSTER, default_agent: 'kirocrew' })

    vi.mocked(api).agentCatalog.mockResolvedValue({ agents: ROSTER, default_agent: 'kirocrew' })
    fireEvent.click(screen.getByText('Retry'))

    await waitFor(() => expect(screen.getByText('oncall')).toBeInTheDocument())
    expect(screen.queryByText("Couldn't load the agent list.")).not.toBeInTheDocument()
  })

  it('recovers every roster consumer, not just this form', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [job] })
    const { store } = renderWithProviders(<SchedulePage />)
    fireEvent.click(await screen.findByText('Nightly report', {}, { timeout: 5000 }))
    fireEvent.click(await screen.findByLabelText('Switch agent', {}, { timeout: 5000 }))
    await waitFor(() => expect(screen.getByText('Retry')).toBeInTheDocument())

    const before = store.getState().dashboard.refreshTrigger
    vi.mocked(api).kirocrewAgents.mockResolvedValue({ agents: ROSTER, default_agent: 'kirocrew' })
    vi.mocked(api).agentCatalog.mockResolvedValue({ agents: ROSTER, default_agent: 'kirocrew' })
    fireEvent.click(screen.getByText('Retry'))

    // `useAgents` state is per-instance and the app shell holds its own copy, so
    // a retry that refreshed only this page would leave the shell's roster (and
    // its agent-cycle shortcuts) on the empty one it failed with.
    await waitFor(() => expect(store.getState().dashboard.refreshTrigger).toBe(before + 1))
  })

  it('keeps keyboard focus on the list-page roster Retry while it runs, and ignores a second press', async () => {
    // A native `disabled` takes the focused button out of the tab order, so a
    // keyboard press dropped focus to the page for the whole retry.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [job] })
    renderWithProviders(<SchedulePage />)
    const notice = await screen.findByTestId('schedule-roster-error', {}, { timeout: 5000 })
    const retry = within(notice.parentElement!).getByRole('button', { name: 'Retry' })

    let fail: (e: Error) => void = () => {}
    vi.mocked(api).agentCatalog.mockReturnValue(new Promise((_, reject) => { fail = reject }))
    const calls = vi.mocked(api).agentCatalog.mock.calls.length

    retry.focus()
    fireEvent.click(retry)
    await waitFor(() => expect(retry).toHaveAttribute('aria-disabled', 'true'))
    expect(retry).not.toBeDisabled()
    expect(retry).toHaveFocus()
    fireEvent.click(retry)

    await act(async () => { fail(new Error('still down')) })
    await waitFor(() => expect(retry).not.toHaveAttribute('aria-disabled'))
    // Counted after the retry settles: a second press would have started a
    // second catalog fetch by now.
    expect(vi.mocked(api).agentCatalog.mock.calls.length).toBe(calls + 1)
    expect(retry.isConnected).toBe(true)
    expect(retry).toHaveFocus()
  })
})
