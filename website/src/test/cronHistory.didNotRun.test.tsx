import { beforeEach, describe, it, expect, vi } from 'vitest'
import { screen, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ExecutionsView from '../components/ExecutionsView'
import LogEntry from '../components/LogEntry'

// A run that did not start, and one the person stopped, are no "OK": the badge is what a person reads first.

/** The dash of a cell with nothing to say. */
const NONE = '\u2014'

const { crons, cronHistoryAll } = vi.hoisted(() => ({ crons: vi.fn(), cronHistoryAll: vi.fn() }))
vi.mock('../api/client', () => ({ api: { crons, cronHistoryAll, cronRunDetail: vi.fn() } }))

const run = (status: 'skipped' | 'stopped') => ({
  job_id: status, job_name: `A ${status} job`, run_id: `r-${status}`, started_at: 1_790_000_000, duration_ms: 3000,
  status, trigger: 'scheduled' as const, summary: 'why',
})

beforeEach(() => {
  crons.mockReset()
  cronHistoryAll.mockReset()
})

describe.each([['skipped', 'Not run', NONE], ['stopped', 'Stopped', '3s']] as const)('a %s run in the history', (status, badge, took) => {
  it('reads so on the Executions tab', async () => {
    crons.mockResolvedValue({ jobs: [{ id: status }] })
    cronHistoryAll.mockResolvedValue({ runs: [run(status)] })
    renderWithProviders(<ExecutionsView />)
    const row = within((await screen.findByRole('button', { name: `A ${status} job` })).closest('tr') as HTMLElement)
    expect(row.getByText(badge)).toBeInTheDocument()
    expect(row.queryByText('OK')).toBeNull()
    expect(row.queryByText(NONE) !== null).toBe(took === NONE)
  })

  it('reads so on the Logs tab', () => {
    renderWithProviders(<LogEntry entry={run(status)} jobId={status} />)
    expect(screen.getByText(badge)).toBeInTheDocument()
    expect(screen.queryByText('OK')).toBeNull()
    expect(screen.getByText(took)).toBeInTheDocument()
  })
})
