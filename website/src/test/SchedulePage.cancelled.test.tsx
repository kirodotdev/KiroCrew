import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { isCancelledByUser } from '../utils/cronCancelled'
import { appRunStates } from '../appRunState'
import type { CronJob } from '../types'

/**
 * A cron run the user cancelled keeps `last_status: "error"` (it did not
 * finish) and names the cancel in `last_error` as "Cancelled by user after Ns".
 * The Schedule page reads that reason and shows the run as "Cancelled", not the
 * "Error" a run that failed shows, and the app rail does not flag it.
 */

const CANCELLED = 'Cancelled by user after 4s'
const CANCELLED_KILL_FAILED = 'Cancelled by user after 4s; kill failed: RuntimeError: pool shut down'

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  last_run_ts: 1_770_000_000,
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

/** The row that carries the job's name. */
const rowOf = (name: string) => screen.getByText(name).closest('tr') as HTMLElement

describe('isCancelledByUser', () => {
  it('reads a clean user cancel, and keeps a cancel whose kill failed a failure', () => {
    expect(isCancelledByUser({ last_status: 'error', last_error: CANCELLED })).toBe(true)
    expect(isCancelledByUser({ last_status: 'error', last_error: CANCELLED_KILL_FAILED })).toBe(false)
  })

  it('does not read another error, a clean run or a reason quoted mid-text', () => {
    expect(isCancelledByUser({ last_status: 'error', last_error: 'Traceback: boom' })).toBe(false)
    expect(isCancelledByUser({ last_status: 'error', last_error: null as unknown as string })).toBe(false)
    expect(isCancelledByUser({ last_status: 'ok', last_error: CANCELLED })).toBe(false)
    expect(isCancelledByUser({ last_status: 'error', last_error: `stderr: ${CANCELLED}` })).toBe(false)
  })
})

describe('appRunState, cancelled run', () => {
  it('does not mark an app whose job the user cancelled as errored', () => {
    const app = (last_error: string) => mkJob({ app: 'notes', last_status: 'error', last_error } as Partial<CronJob>)
    expect(appRunStates([app(CANCELLED)], 1_770_000_000_000).notes).toBeUndefined()
    expect(appRunStates([app('Traceback: boom')], 1_770_000_000_000).notes).toBe('error')
  })
})

describe('SchedulePage Next Run cell, cancelled run', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows "Cancelled", not "Failed", for a run the user cancelled', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Ninety minute check', last_status: 'error', last_error: CANCELLED }),
        mkJob({ id: 'b', name: 'Crashed job', last_status: 'error', last_error: 'Traceback: boom' }),
        mkJob({ id: 'c', name: 'Unkilled job', last_status: 'error', last_error: CANCELLED_KILL_FAILED }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Ninety minute check')).toBeInTheDocument())
    expect(within(rowOf('Unkilled job')).getByTestId('cron-failed-note')).toHaveTextContent(/^Failed/)

    const row = rowOf('Ninety minute check')
    expect(within(row).getByTestId('cron-cancelled-badge')).toHaveTextContent(/^Cancelled/)
    // The reason is error text: no hover-only copy of it on the row.
    expect(within(row).getByTestId('cron-cancelled-badge')).not.toHaveAttribute('title')
    expect(within(row).queryByTestId('cron-failed-note')).toBeNull()
    expect(within(rowOf('Crashed job')).getByTestId('cron-failed-note')).toHaveTextContent(/^Failed/)
    expect(within(rowOf('Crashed job')).queryByTestId('cron-cancelled-badge')).toBeNull()
  })
})
