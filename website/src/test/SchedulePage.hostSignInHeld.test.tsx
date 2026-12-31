import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

/**
 * A run held for the host sign-in is a wait, not a failure. On a desktop its
 * Next Run cell shows the one-line "Waiting for sign-in" Badge where the next
 * run would be, "Last run ..." under it, then the note and Never wait for
 * sign-in, all in that cell: no extra row, never "Failed". A paused or
 * never-running job's pill stays on one line too.
 */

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

describe('SchedulePage, a run held for the host sign-in', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('puts the badge, the note and the button in the Next Run cell, with no extra row', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Morning digest', last_status: 'error', last_error: 'sign-in expired', host_sign_in_held: true, host_sign_in_waiting: true, wait_for_host_sign_in: true, next_run_ts: 1_770_000_030 }),
        mkJob({ id: 'b', name: 'Crashed job', last_status: 'error', last_error: 'Traceback: boom', host_sign_in_held: false, wait_for_host_sign_in: true }),
        mkJob({ id: 'c', name: 'Paused job', enabled: false, consecutive_failures: 5, auto_paused: true } as Partial<CronJob>),
      ],
      host_sign_in: true,
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
    const row = rowOf('Morning digest')
    const badge = within(row).getByTestId('cron-host-sign-in-held')
    expect(badge).toHaveTextContent('Waiting for sign-in')
    expect(badge.className).toMatch(/whitespace-nowrap/)
    const cell = badge.closest('td') as HTMLElement
    expect(cell).toHaveTextContent(/Last run/)
    expect(cell).not.toHaveTextContent(/^in /)
    expect(within(cell).getByRole('button', { name: 'Never wait for sign-in' })).toBeVisible()
    expect(within(row).queryByTestId('cron-failed-note')).toBeNull()
    expect(screen.getAllByTestId('cron-host-sign-in-held')).toHaveLength(1)
    expect(row.nextElementSibling?.textContent ?? '').not.toContain('Waiting for sign-in')
    expect(within(rowOf('Crashed job')).getByTestId('cron-failed-note')).toHaveTextContent(/^Failed/)
    for (const pill of within(rowOf('Paused job')).queryAllByText(/Paused|Never runs/)) {
      expect(pill.className).not.toMatch(/whitespace-normal/)
    }
  })

  it.each([
    ['once the wait is off', false],
    ['once the person signs in again', true],
  ])('%s, shows the next run again and keeps the held attempt as a neutral Last run', async (_when, waits) => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Morning digest', last_status: 'error', last_error: 'sign-in expired', host_sign_in_held: true, host_sign_in_waiting: false, wait_for_host_sign_in: waits, next_run_ts: 4_102_444_800 }),
      ],
      host_sign_in: true,
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Morning digest')).toBeInTheDocument())
    const row = rowOf('Morning digest')
    expect(screen.queryAllByTestId('cron-host-sign-in-held')).toHaveLength(0)
    expect(screen.queryByTestId('schedule-host-sign-in-held')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Never wait for sign-in' })).toBeNull()
    expect(within(row).getByText(/^in \d/)).toBeInTheDocument()
    expect(within(row).getByText(/Last run/)).toBeInTheDocument()
    expect(within(row).queryByTestId('cron-failed-note')).toBeNull()
    expect(row).not.toHaveTextContent(/Failed/)
    expect(row.nextElementSibling?.textContent ?? '').not.toContain('Waiting for sign-in')
  })
})
