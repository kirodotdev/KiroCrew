import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { isTimedOut } from '../utils/cronTimedOut'
import type { CronJob } from '../types'

/**
 * A cron run stopped at the job's time limit keeps `last_status: "error"` and
 * names the stop in `last_error` ("Timed out after 120s", or "Reaped after
 * 130s (exceeded 120s deadline)" from the reaper).
 * The Schedule page names that cause on the row as "Timeout", not "Failed",
 * and a job that paused itself after failing offers Resume in the row's Run slot.
 */

const TIMED_OUT = 'Timed out after 120s'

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

describe('isTimedOut', () => {
  it('reads each reason a time-limit stop writes', () => {
    for (const reason of [
      TIMED_OUT,
      'Timed out after 120s while sleep 3000 was waiting for approval',
      'Reaped after 130s (exceeded 120s deadline)',
      'Reaped after 130s (exceeded 120s deadline); kill failed: RuntimeError: pool shut down',
    ]) expect(isTimedOut({ last_status: 'error', last_error: reason })).toBe(true)
  })

  it('does not read another error, a clean run or a reason quoted mid-text', () => {
    expect(isTimedOut({ last_status: 'error', last_error: 'command failed (exit_code=1)' })).toBe(false)
    expect(isTimedOut({ last_status: 'error', last_error: 'Script timed out after 30s' })).toBe(false)
    expect(isTimedOut({ last_status: 'error', last_error: null as unknown as string })).toBe(false)
    expect(isTimedOut({ last_status: 'ok', last_error: TIMED_OUT })).toBe(false)
    expect(isTimedOut({ last_status: 'error', last_error: `stderr: ${TIMED_OUT}` })).toBe(false)
  })
})

describe('SchedulePage row, timed-out and auto-paused jobs', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const jobs = () => [
    mkJob({ id: 'a', name: 'hanger', enabled: false, user_paused: false, consecutive_failures: 5, last_status: 'error', last_error: TIMED_OUT }),
    mkJob({ id: 'b', name: 'Crashed job', enabled: false, user_paused: false, consecutive_failures: 5, last_status: 'error', last_error: 'command failed (exit_code=1)' }),
    mkJob({ id: 'c', name: 'Held job', enabled: false, user_paused: true, consecutive_failures: 2, last_status: 'error', last_error: TIMED_OUT }),
  ]

  it('names a time-out as the cause and offers Resume on a job that paused itself', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: jobs() })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())

    const hanger = rowOf('hanger')
    expect(within(hanger).getByText('Paused after 5 failures')).toBeInTheDocument()
    expect(within(hanger).getByTestId('cron-timed-out-note')).toHaveTextContent(/^Timeout/)
    expect(within(hanger).queryByTestId('cron-failed-note')).toBeNull()
    expect(within(hanger).getByRole('button', { name: 'Resume' })).toBeEnabled()
    expect(within(hanger).queryByRole('button', { name: 'Run' })).toBeNull()

    const crashed = rowOf('Crashed job')
    expect(within(crashed).getByTestId('cron-failed-note')).toHaveTextContent(/^Failed/)
    expect(within(crashed).queryByTestId('cron-timed-out-note')).toBeNull()
    expect(within(crashed).getByRole('button', { name: 'Resume' })).toBeEnabled()

    // A job the person paused is their own choice: Run stays, disabled.
    const held = rowOf('Held job')
    expect(within(held).getByTestId('cron-timed-out-note')).toHaveTextContent(/^Timeout/)
    expect(within(held).queryByRole('button', { name: 'Resume' })).toBeNull()
    expect(within(held).getByRole('button', { name: 'Run' })).toBeDisabled()
  })

  it("the row's Resume turns the job back on and reloads the list", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: jobs() })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())
    const loads = vi.mocked(api).crons.mock.calls.length

    fireEvent.click(within(rowOf('hanger')).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(vi.mocked(api).toggleCron).toHaveBeenCalledWith('a', true))
    await waitFor(() => expect(vi.mocked(api).crons.mock.calls.length).toBeGreaterThan(loads))
    // The press is the button's own: the job's dialog does not open.
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it("a refused Resume shows the gateway's reason under the row", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: jobs() })
    vi.mocked(api).toggleCron.mockRejectedValueOnce(new Error('job is locked'))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())

    fireEvent.click(within(rowOf('hanger')).getByRole('button', { name: 'Resume' }))
    expect(await screen.findByTestId('schedule-job-action-error')).toHaveTextContent('job is locked')
  })

  it('a Resume answered ok: false (the job is gone) says so and keeps the row', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: jobs() })
    vi.mocked(api).toggleCron.mockResolvedValueOnce({ ok: false })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())
    const loads = vi.mocked(api).crons.mock.calls.length

    fireEvent.click(within(rowOf('hanger')).getByRole('button', { name: 'Resume' }))
    expect(await screen.findByTestId('schedule-job-action-error')).toHaveTextContent('Failed to resume job')
    // No reload: it would drop the row, and the row's notice with it.
    expect(vi.mocked(api).crons.mock.calls.length).toBe(loads)
  })

  it("the row's ⋯ Resume answered ok: false shows the same notice", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: jobs() })
    vi.mocked(api).toggleCron.mockResolvedValueOnce({ ok: false })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())

    // Radix opens the menu on keyboard in jsdom.
    fireEvent.keyDown(within(rowOf('hanger')).getByRole('button', { name: 'Actions' }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Resume' }))
    expect(await screen.findByTestId('schedule-job-action-error')).toHaveTextContent('Failed to resume job')
    expect(vi.mocked(api).toggleCron).toHaveBeenCalledWith('a', true)
  })

  it('keeps focus on the same button when Resume turns into Run', async () => {
    const { api } = await import('../api/client')
    const [hanger] = jobs()
    vi.mocked(api).crons.mockResolvedValue({ jobs: [hanger] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('hanger')).toBeInTheDocument())
    const resume = within(rowOf('hanger')).getByRole('button', { name: 'Resume' })
    resume.focus()
    expect(document.activeElement).toBe(resume)

    // The reload after the Resume reads the job back on.
    vi.mocked(api).crons.mockResolvedValue({ jobs: [{ ...hanger, enabled: true, consecutive_failures: 0 }] })
    fireEvent.click(resume)
    const run = await within(rowOf('hanger')).findByRole('button', { name: 'Run' })
    expect(run).toBe(resume)
    expect(document.activeElement).toBe(run)
  })
})
