import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { failedRunReasonLine } from '../pages/SchedulePageFailedRunReason'
import type { CronJob } from '../types'

/**
 * A job whose last run failed showed a bare "Error" in its row, with the reason
 * only in the job dialog. This pins the reason line under the badge and the way
 * to that run's log.
 */

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'tmpl-job',
  schedule: 'Every hour',
  cron_expr: '0 * * * *',
  message: 'say hi',
  enabled: true,
  next_run_ts: null,
  ...overrides,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cron: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    deleteCron: vi.fn(),
    batchDeleteCron: vi.fn(),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    cronHistory: vi.fn().mockResolvedValue({ runs: [], total: 0 }),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

describe('failedRunReasonLine', () => {
  it('reads the first line, or a traceback\'s exception line', () => {
    expect(failedRunReasonLine('\n  Agent not found: reviewer\nmore detail')).toBe('Agent not found: reviewer')
    expect(failedRunReasonLine('Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad input\n')).toBe('ValueError: bad input')
    expect(failedRunReasonLine('  \n')).toBe('')
  })

  it('reads a script exit error\'s exception, not its header or its next step', () => {
    // The shape `cron_script._script_exit_error` stores as `last_error`.
    const next = 'Next: fix what it reports, or run `kirocrew cron preview <script>:<function>` to see all of it.'
    expect(failedRunReasonLine(`Script exited with code 1. The end of its error output:\nTraceback (most recent call last):\n  File "disk.py", line 3, in <module>\n    import psutil\nModuleNotFoundError: No module named 'psutil'\n\n${next}`))
      .toBe("ModuleNotFoundError: No module named 'psutil'")
    expect(failedRunReasonLine(`Script exited with code 2. The end of its error output:\ndisk.py: free space under 2G\n\n${next}`))
      .toBe('disk.py: free space under 2G')
    expect(failedRunReasonLine(`Script exited with code 1. It wrote no error output.\n${next}`))
      .toBe('Script exited with code 1. It wrote no error output.')
  })
})

describe('SchedulePage — a job whose last run failed', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('says why on the row and opens that run\'s log', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ last_status: 'error', last_error: 'Agent not found: reviewer\ndetail', last_run_ts: 1 })] })
    vi.mocked(api).cron.mockResolvedValue(mkJob({ last_status: 'error', last_error: 'Agent not found: reviewer\ndetail', last_run_ts: 1 }))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('tmpl-job')).toBeInTheDocument())

    const reason = screen.getByTestId('cron-failed-reason')
    expect(reason).toHaveTextContent('Agent not found: reviewer')
    expect(reason).not.toHaveTextContent('detail')

    // A click on the reason stays in it: the row's own click opens Details.
    fireEvent.click(reason)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('cron-failed-open-log'))
    await waitFor(() => expect(vi.mocked(api).cronHistory).toHaveBeenCalledWith('job-1', 0, expect.any(Number), expect.anything()))
  })

  it('keeps the run log link when the failed run recorded no reason', async () => {
    const { api } = await import('../api/client')
    // The Next Run cell words a last run only once it has a time (`JobWhen`).
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ last_status: 'error', last_error: '  ', last_run_ts: 1 })] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('tmpl-job')).toBeInTheDocument())

    expect(screen.queryByTestId('cron-failed-reason')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('cron-failed-open-log'))
    await waitFor(() => expect(vi.mocked(api).cronHistory).toHaveBeenCalledWith('job-1', 0, expect.any(Number), expect.anything()))
  })

  it('says why and links the log under a Timeout badge too', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ last_status: 'error', last_error: 'Timed out after 120s', last_run_ts: 1 })] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByTestId('cron-timed-out-note')).toBeInTheDocument())

    expect(screen.getByTestId('cron-failed-reason')).toHaveTextContent('Timed out after 120s')
    expect(screen.getByTestId('cron-failed-open-log')).toBeInTheDocument()
  })

  it('shows no reason for a run held by the host sign-in or a usage limit', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Sign-in job', last_status: 'error', last_error: 'held', last_run_ts: 1, host_sign_in_held: true }),
        mkJob({ id: 'b', name: 'Limit job', last_status: 'error', last_error: 'held', last_run_ts: 1, usage_limit_held: true }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Limit job')).toBeInTheDocument())

    expect(screen.queryByTestId('cron-failed-reason')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cron-failed-open-log')).not.toBeInTheDocument()
  })

  it('shows no reason for a job that succeeded or is running', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Good job', last_status: 'ok' }),
        mkJob({ id: 'b', name: 'Busy job', last_status: 'error', last_error: 'boom', is_running: true }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Busy job')).toBeInTheDocument())

    expect(screen.queryByTestId('cron-failed-reason')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cron-failed-open-log')).not.toBeInTheDocument()
  })
})
