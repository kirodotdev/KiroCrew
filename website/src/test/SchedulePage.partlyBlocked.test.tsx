import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { isPartlyBlocked } from '../utils/cronPartlyBlocked'
import type { CronJob } from '../types'

/**
 * A cron run that did its work but had SOME tool calls refused by the security
 * gate keeps `last_status: "error"` on purpose (it lost work, so it is not
 * `ok`), and names the loss in `last_error` as "N of M tool call(s) blocked by
 * the security gate: ...". The Schedule page reads that reason and words the
 * last run as its own state, "Partial", rather than the "Failed" a run
 * that died shows; the hover title says what the state means. The reason
 * itself is error text, so it stays in the job panel's `ErrorNotice`.
 */

const PARTIAL = '1 of 54 tool call(s) blocked by the security gate: Write /vault/daily.md (Blocked by security policy: write outside workspace)'
const TOTAL = 'all 2 tool call(s) blocked by the security gate: Write /etc/example.conf, Read /etc/example.key'
const HINT = 'The run finished, but the security gate refused some of its tool calls.'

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

describe('isPartlyBlocked', () => {
  it('reads a partial gate refusal on an agent job', () => {
    expect(isPartlyBlocked({ last_status: 'error', last_error: PARTIAL })).toBe(true)
  })

  it('does not read a total refusal, another error, or a clean run', () => {
    expect(isPartlyBlocked({ last_status: 'error', last_error: TOTAL })).toBe(false)
    expect(isPartlyBlocked({ last_status: 'error', last_error: 'Traceback: boom' })).toBe(false)
    expect(isPartlyBlocked({ last_status: 'error', last_error: null })).toBe(false)
    expect(isPartlyBlocked({ last_status: 'ok', last_error: PARTIAL })).toBe(false)
  })

  it('matches only at the start of the reason', () => {
    expect(isPartlyBlocked({ last_status: 'error', last_error: `stderr: ${PARTIAL}` })).toBe(false)
  })

  it('never reads a script or command job, which no tool gate runs on', () => {
    expect(isPartlyBlocked({ last_status: 'error', last_error: PARTIAL, script: 'job.py' })).toBe(false)
    expect(isPartlyBlocked({ last_status: 'error', last_error: PARTIAL, command: 'echo hi' })).toBe(false)
  })
})

describe('SchedulePage Next Run cell, partly blocked run', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows "Partial", not "Failed", for a run that lost one call', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ name: 'Vault digest', last_status: 'error', last_error: PARTIAL })],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Vault digest')).toBeInTheDocument())

    const row = rowOf('Vault digest')
    const note = within(row).getByTestId('cron-partly-blocked-note')
    // On hover the line says what the state means. The reason (`last_error`)
    // is error text, which a hover-only title does not surface: it stays in
    // the job panel.
    expect(note).toHaveAttribute('title', HINT)
    expect(note.getAttribute('title')).not.toContain(PARTIAL)
    expect(within(row).queryByTestId('cron-failed-note')).not.toBeInTheDocument()
  })

  it('keeps "Failed" for a run whose every call was blocked, and for other failures', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Blocked job', last_status: 'error', last_error: TOTAL }),
        mkJob({ id: 'b', name: 'Crashed job', last_status: 'error', last_error: 'Traceback: boom' }),
        mkJob({ id: 'c', name: 'Script job', last_status: 'error', last_error: PARTIAL, script: 'job.py' }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Blocked job')).toBeInTheDocument())

    for (const name of ['Blocked job', 'Crashed job', 'Script job']) {
      const row = rowOf(name)
      expect(within(row).getByTestId('cron-failed-note')).toHaveTextContent(/^Failed/)
      expect(within(row).queryByTestId('cron-partly-blocked-note')).not.toBeInTheDocument()
    }
  })

  it('words a clean run as its last run, and a paused job as paused', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob({ id: 'a', name: 'Clean job', last_status: 'ok' }),
        mkJob({ id: 'b', name: 'Paused job', enabled: false, last_status: 'error', last_error: PARTIAL }),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Clean job')).toBeInTheDocument())

    expect(within(rowOf('Clean job')).getByText(/^Last run /)).toBeInTheDocument()
    expect(within(rowOf('Paused job')).getByText('Paused')).toBeInTheDocument()
    // Line 1 is the pause; line 2 still says how the last run ended.
    expect(within(rowOf('Paused job')).getByTestId('cron-partly-blocked-note')).toBeInTheDocument()
  })
})
