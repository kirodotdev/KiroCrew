import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

/**
 * On a phone the Next Run column sits beside the pinned Actions column, too
 * narrow for a long state pill. Each state pill (Waiting for sign-in, Paused
 * after N failures, Never runs) therefore shows once, on the job's own line
 * under it, and never inside the Next Run cell.
 */

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => true }))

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

describe('SchedulePage on a phone, the state pills', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it.each([
    ['Waiting for sign-in', { last_status: 'error', host_sign_in_held: true, host_sign_in_waiting: true, wait_for_host_sign_in: true }],
    ['Paused after 5 failures', { enabled: false, consecutive_failures: 5, user_paused: false }],
    ['Never runs', { never_runs: true }],
    ['Running', { is_running: true }],
    ['Paused', { enabled: false, user_paused: true }],
  ] as [string, Partial<CronJob>][])('shows %s once, on the line under the job, not in the Next Run cell', async (text, over) => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'a', name: 'Morning digest', ...over })], host_sign_in: true })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
    const pills = screen.getAllByText(text)
    expect(pills).toHaveLength(1)
    const row = rowOf('Morning digest')
    expect(row.contains(pills[0])).toBe(false)
    expect(row.nextElementSibling?.contains(pills[0])).toBe(true)
  })

  it('a paused job that waits for the sign-in shows Paused, then the held badge and the note, once each', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'a', name: 'Morning digest', enabled: false, user_paused: true, last_status: 'error', host_sign_in_held: true, host_sign_in_waiting: true, wait_for_host_sign_in: true })], host_sign_in: true })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
    const line = rowOf('Morning digest').nextElementSibling as HTMLElement
    expect(screen.getAllByText('Paused')).toHaveLength(1)
    expect(screen.getAllByText('Waiting for sign-in')).toHaveLength(1)
    expect(within(line).getByText('Paused')).toBeInTheDocument()
    expect(within(line).getByText('Waiting for sign-in')).toBeInTheDocument()
    expect(within(line).getByRole('button', { name: 'Never wait for sign-in' })).toBeInTheDocument()
  })

  it('a paused one-shot that missed its time says so once, beside Paused on the line under the job', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(1_770_000_060_000)
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'a', name: 'Morning digest', enabled: false, user_paused: true, at: 1_770_000_000, last_run_ts: undefined })] })

    renderWithProviders(<SchedulePage />)
    const note = await screen.findByTestId('cron-one-shot-note')
    expect(note).toHaveTextContent(/^Missed its time while paused$/)
    const line = rowOf('Morning digest').nextElementSibling as HTMLElement
    expect(line).toContainElement(note)
    expect(within(line).getByText('Paused')).toBeInTheDocument()
  })

  it('a healthy job keeps its next run in the cell and gets no line under it', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob({ id: 'a', name: 'Morning digest', next_run_ts: 4_102_444_800 })], host_sign_in: true })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
    const row = rowOf('Morning digest')
    expect(within(row).getByText(/^in \d/)).toBeInTheDocument()
    expect(row.nextElementSibling?.querySelector('[data-testid="schedule-host-sign-in-held"]') ?? null).toBeNull()
    expect(screen.queryByText(/Paused|Never runs|Waiting for sign-in|Running/)).toBeNull()
  })
})
