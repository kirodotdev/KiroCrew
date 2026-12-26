import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen } from '@testing-library/react'
import { act } from 'react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { __resetSecondClockForTests } from '../hooks/useSecondClock'
import type { CronJob } from '../types'

/**
 * The Next run column counts down while the Schedule page stays open: the
 * label follows the clock, with no further read of the job list.
 */

const NOW_MS = Date.UTC(2026, 10, 3, 12, 0, 0)

const JOB = {
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  next_run_ts: NOW_MS / 1000 + 52 * 60 + 30,
} as CronJob

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    models: vi.fn().mockResolvedValue([]),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
    members: vi.fn().mockResolvedValue({ members: [] }),
  },
}))

/** Move the wall clock and have the shared clock read it, as its next tick would.
 * The clock re-reads at once when the tab becomes visible, so the test does not
 * wait a real second for the interval. */
function advanceClock(toMs: number) {
  act(() => {
    vi.setSystemTime(toMs)
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

describe('SchedulePage next run countdown', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW_MS)
    __resetSecondClockForTests()
  })

  afterEach(() => {
    vi.useRealTimers()
    __resetSecondClockForTests()
  })

  it('counts the next run down without the job list being read again', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [JOB] })

    renderWithProviders(<SchedulePage />)
    expect(await screen.findByText('in 52m')).toBeInTheDocument()
    const reads = vi.mocked(api).crons.mock.calls.length

    advanceClock(NOW_MS + 60_000)
    expect(screen.getByText('in 51m')).toBeInTheDocument()
    expect(screen.queryByText('in 52m')).toBeNull()

    advanceClock(NOW_MS + 53 * 60_000)
    expect(screen.getByText('now')).toBeInTheDocument()
    expect(vi.mocked(api).crons.mock.calls.length).toBe(reads)
  })
})
