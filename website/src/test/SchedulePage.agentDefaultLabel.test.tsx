import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

// Issue #6495: an agent-less cron job resolves the CURRENT default custom agent
// (a template) at run time, so the accurate row label is that template, not the
// literal 'default' and not the roster's default crewmate alias. The row names
// its runner in the Name cell's hover text, and the literal 'default' must
// still render while the roster has not loaded.

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  ...overrides,
} as CronJob)

/** Line 2 of the Name cell's hover text: who runs the job. */
const runnerOf = (name: string) =>
  screen.getByText(name).closest('td')?.getAttribute('title')?.split('\n')[1]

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
    defaultAgent: vi.fn(),
  },
}))

describe('SchedulePage agent-less cron row label (#6495)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('names the resolved default alias in the Name cell tooltip', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    vi.mocked(api).defaultAgent.mockResolvedValue({ default_agent: 'radar', default_template: 'atlas' })

    renderWithProviders(<SchedulePage />)

    await screen.findByText('Nightly report')
    // The resolved template plus the inherited-default marker, not the
    // roster's 'radar'.
    await waitFor(() => expect(runnerOf('Nightly report')).toBe('atlas · default'))
  })

  it('keeps a pinned agent untouched by the resolved default', async () => {
    const { api } = await import('../api/client')
    // The agent-less control row in the same table proves the resolved
    // default has FLUSHED into the page before the pinned row is asserted —
    // without it this would pass on a render that never applied the fetch.
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob({ agent: 'coder' }), mkJob({ id: 'job-2', name: 'Legacy job' })],
    })
    vi.mocked(api).defaultAgent.mockResolvedValue({ default_agent: 'radar', default_template: 'atlas' })

    renderWithProviders(<SchedulePage />)

    await screen.findByText('Legacy job')
    await waitFor(() => expect(runnerOf('Legacy job')).toBe('atlas · default'))
    // A pin reads bare: the inherited-default marker must NOT leak onto it.
    expect(runnerOf('Nightly report')).toBe('coder')
  })

  it("names the literal 'default' while the roster has not loaded", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob()] })
    // Never resolves: the pre-load frame is the state under test.
    vi.mocked(api).defaultAgent.mockReturnValue(new Promise(() => {}))

    renderWithProviders(<SchedulePage />)

    await screen.findByText('Nightly report')
    expect(runnerOf('Nightly report')).toBe('default')
  })
})
