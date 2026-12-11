import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import { act, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import SchedulePage from '../../pages/SchedulePage'
import { api } from '../../api/client'
import { runReconnectCatchUp, type CatchUpContext } from './reconnectCatchUp'
import type { CronJob } from '../../types'

vi.mock('../../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    chatSlots: vi.fn().mockResolvedValue([]),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    models: vi.fn().mockResolvedValue([]),
    cronHistory: vi.fn().mockResolvedValue({ runs: [], total: 0 }),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

const job = (overrides: Partial<CronJob> = {}): CronJob =>
  ({
    id: 'job-1',
    name: 'Nightly report',
    schedule: 'every 1d',
    message: 'send report',
    enabled: true,
    last_run_ts: 1_770_000_000,
    ...overrides,
  }) as CronJob

const rowOf = (name: string) => screen.getByText(name).closest('tr') as HTMLElement

/** A client this test owns, cleared when it ends. */
function testQueryClient(): QueryClient {
  const qc = new QueryClient()
  onTestFinished(() => qc.clear())
  return qc
}

// A fresh store per test: the reconnect bumps its cron counter, and a counter an
// earlier test moved would make the page read twice on mount.
let testStore: ReturnType<typeof createTestStore>

/** What the open tab does when its socket opens again, after a drop or a gateway restart. */
function reconnect(queryClient: QueryClient = testQueryClient()): void {
  const ctx = {
    dispatch: testStore.dispatch,
    queryClient,
    socket: { logCbRef: { current: null }, awaitsFirstFrame: () => false },
    buffers: { dropForReconnect: () => {} },
    seedAutomations: () => {},
    syncPendingApprovals: () => Promise.resolve(),
    syncPendingQuestions: () => Promise.resolve(),
    syncWorkflowRuns: () => Promise.resolve(),
    focusedSlot: () => '',
    recordShown: () => {},
    reconnectSnapshot: { arm: () => {}, onSlots: () => {}, disarm: () => {} },
  } as unknown as CatchUpContext
  act(() => {
    runReconnectCatchUp({ send: vi.fn() } as unknown as WebSocket, ctx)
  })
}

const cronReads = () => vi.mocked(api.crons).mock.calls.length

describe('the open Schedule page after the socket opens again', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.crons).mockReset()
    testStore = createTestStore()
    window.history.pushState({}, '', '/schedule')
  })
  afterEach(() => {
    window.history.pushState({}, '', '/')
  })

  it('stops showing a run that ended while the socket was down as Running', async () => {
    vi.mocked(api.crons).mockResolvedValue({
      jobs: [job({ is_running: true, running_since: 1_770_000_100 })],
    } as never)
    renderWithProviders(<SchedulePage />, { store: testStore })
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())
    expect(within(rowOf('Nightly report')).getByText('Running')).toBeInTheDocument()

    vi.mocked(api.crons).mockResolvedValue({
      jobs: [job({ is_running: false, last_status: 'error', last_run_ts: 1_770_000_200 })],
    } as never)
    const before = cronReads()
    reconnect()

    await waitFor(() => expect(within(rowOf('Nightly report')).queryByText('Running')).not.toBeInTheDocument(), {
      timeout: 2000,
    })
    expect(cronReads()).toBe(before + 1)
  })

  it('replaces the load error of a page opened while the gateway was down', async () => {
    vi.mocked(api.crons).mockRejectedValue(new Error('Failed to fetch'))
    renderWithProviders(<SchedulePage />, { store: testStore })
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.getByText(/Failed to fetch/)).toBeInTheDocument()

    vi.mocked(api.crons).mockResolvedValue({ jobs: [job()] } as never)
    reconnect()

    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument(), { timeout: 2000 })
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
  })

  it('marks the caches a crons frame refreshes stale, and leaves other caches alone', async () => {
    const qc = testQueryClient()
    const stale = [['cron-jobs'], ['crons', 'crew-wake', 'bot-a'], ['cron-history-all'], ['agent-templates'], ['cron-history', 'job-1', 0, false]]
    for (const key of [...stale, ['unrelated-read']]) {
      await qc.fetchQuery({ queryKey: key, queryFn: () => Promise.resolve([]) })
    }
    reconnect(qc)
    for (const key of stale) expect(qc.getQueryState(key)?.isInvalidated, JSON.stringify(key)).toBe(true)
    expect(qc.getQueryState(['unrelated-read'])?.isInvalidated).toBe(false)
  })

  it('reads again after a second drop, and costs nothing when the page is not open', async () => {
    reconnect()
    expect(api.crons).not.toHaveBeenCalled()

    vi.mocked(api.crons).mockResolvedValue({ jobs: [job()] } as never)
    renderWithProviders(<SchedulePage />, { store: testStore })
    await waitFor(() => expect(screen.getByText('Nightly report')).toBeInTheDocument())

    vi.mocked(api.crons).mockResolvedValue({ jobs: [job({ name: 'Renamed while down' })] } as never)
    reconnect()
    await waitFor(() => expect(screen.getByText('Renamed while down')).toBeInTheDocument(), { timeout: 2000 })

    vi.mocked(api.crons).mockResolvedValue({ jobs: [job({ name: 'Renamed again' })] } as never)
    reconnect()
    await waitFor(() => expect(screen.getByText('Renamed again')).toBeInTheDocument(), { timeout: 2000 })
  })
})
