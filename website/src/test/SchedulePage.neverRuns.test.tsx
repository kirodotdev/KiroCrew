import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

/**
 * A cron expression that matches no calendar date (`0 0 31 2 *`) saves, but the
 * job never runs. The row said "Ready" with a Next run of "—"; this pins the
 * badge and the note the row shows from the gateway's `never_runs`.
 */

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Feb 31 job',
  schedule: 'At 12:00 AM, on day 31 of the month, only in February',
  cron_expr: '0 0 31 2 *',
  message: 'send report',
  enabled: true,
  next_run_ts: null,
  ...overrides,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    deleteCron: vi.fn(),
    batchDeleteCron: vi.fn(),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

describe('SchedulePage — a job whose schedule never runs', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows Never runs instead of Ready, and says what to change', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ never_runs: true })] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Feb 31 job')).toBeInTheDocument())

    const badge = screen.getByTestId('cron-never-runs-badge')
    expect(badge).toHaveTextContent('Never runs')
    expect(badge).toHaveAttribute('title', expect.stringMatching(/matches no calendar date .* pick a schedule that runs/))
    expect(screen.queryByText('Ready')).not.toBeInTheDocument()
    expect(screen.getByTestId('cron-never-runs-note')).toHaveTextContent('No date matches · edit the schedule')
    // 11px text: the raw `--warn` is about 3.4:1 on the table, `--warn-text` clears 4.5:1.
    expect(screen.getByTestId('cron-never-runs-note')).toHaveClass('text-warn-text')
    expect(screen.getByTestId('cron-never-runs-note')).not.toHaveClass('text-warn')
  })

  it('renders neither when the job runs, or the field is absent (older gateway)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Daily job', cron_expr: '0 9 * * *', never_runs: false }),
        mkJob({ id: 'b', name: 'Old gateway job', cron_expr: '0 9 * * *' }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Old gateway job')).toBeInTheDocument())

    expect(screen.queryByTestId('cron-never-runs-badge')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cron-never-runs-note')).not.toBeInTheDocument()
    expect(screen.getAllByText('Ready')).toHaveLength(2)
  })
})
