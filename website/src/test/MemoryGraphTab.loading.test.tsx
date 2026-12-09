import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { graphClient } from './graphTestClient'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// The graph's canvas never starts here: these tests are about the wait before it.
vi.mock('@cosmos.gl/graph', () => ({ Graph: class { constructor() { throw new Error('no WebGL') } } }))
vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(), memoryGraphDots: vi.fn(),
    memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
  },
}))

import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'

// The picture's dots pages answer as these tests' node pages do.
// First of this file's hooks: every later one sets its answers on clean api mocks.
beforeEach(() => { restoreApi() })
beforeEach(() => { vi.mocked(api.memoryGraphDots).mockImplementation(((...a: Parameters<typeof api.memoryGraphNodes>) => api.memoryGraphNodes(...a)) as never) })
import { i18nT } from '../i18n/t'
import MemoryGraphTab, { dropKeptTiles } from '../pages/overview/MemoryGraphTab'
import { BUILD_PHASES } from '../pages/overview/memoryGraph/graphBuildSteps'

/** Every api mock back to its default before each test: no answer one test set reaches the next. */
const restoreApi = captureMockDefaults(api)

const READY = {
  status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r: 60, count: 1, label: 'topic' }],
  totals: { fact: 1 }, bounds: [-60, -60, 60, 60],
}
const never = () => new Promise<never>(() => {})

/** The tab, with `cached` as the overview answer it already holds, if one is given. */
function renderTab(cached?: unknown) {
  const client = graphClient()
  if (cached) client.setQueryData(['memory-graph', 'overview', 'member-a'], cached)
  render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
}

beforeEach(() => {
  dropKeptTiles()
  vi.clearAllMocks()
  vi.mocked(api.memoryGraphNodes).mockReturnValue(never() as never)
  vi.mocked(api.memoryGraphSearch).mockReturnValue(never() as never)
  vi.mocked(api.memoryGraphSelect).mockReturnValue(never() as never)
  vi.mocked(api.memoryRecords).mockReturnValue(never() as never)
  vi.mocked(api.memoryRecordHistory).mockReturnValue(never() as never)
})

describe('MemoryGraphTab loading bar', () => {
  it('shows the bar while the first overview read is in flight, once the browser store has none', async () => {
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab()
    // Before the browser's store answers, nothing is known to be missing: no bar.
    expect(screen.queryByRole('progressbar')).toBeNull()
    await waitFor(() => expect(screen.getByRole('progressbar')).toBeTruthy())
  })

  it('shows the bar while the server answers building', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building' } as never).mockReturnValue(never() as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('progressbar')).toBeTruthy()
  })

  it("fills the bar's first half with the share the building answer carries", async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building', progress: 0.3 } as never).mockReturnValue(never() as never)
    renderTab()
    // The build fills the first half of the track; the pages read fill the rest.
    await waitFor(() => expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('15'))
  })

  it('fills the rest with pages read of pages to read once the build is in, never going back', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building', progress: 0.8 } as never).mockResolvedValue({ ...READY, totals: { fact: 5000 } } as never)
    vi.mocked(api.memoryGraphDots).mockResolvedValueOnce({ status: 'ready', layout: 'L1', nodes: [], cursor: null } as never).mockReturnValue(never() as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphDots).toHaveBeenCalled(), { timeout: 3000 })
    // One page of the 25 tiles of these bounds read after a build: half the track plus
    // a 25th of the other half.
    await waitFor(() => expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe(String(Math.round((0.5 + 0.5 / 25) * 100))), { timeout: 3000 })
  })

  it('lists the build stages the building answer reports, under the one bar', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building', progress: 0.5, phase: 'link', rows: 30, done: 4, total: 30 } as never).mockReturnValue(never() as never)
    renderTab()
    const list = await screen.findByTestId('memory-graph-build')
    // One item per registered phase, each phase once, in the server's order.
    expect(within(list).getAllByRole('listitem')).toHaveLength(BUILD_PHASES.length)
    expect([...list.querySelectorAll('li')].map(li => li.getAttribute('data-phase'))).toEqual([...BUILD_PHASES])
    expect(list.querySelector('[data-state="current"]')!.getAttribute('data-phase')).toBe('link')
    expect(screen.getAllByRole('progressbar')).toHaveLength(1)
  })

  it('sweeps while the building answer carries no share', async () => {
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'building' } as never).mockReturnValue(never() as never)
    renderTab()
    await waitFor(() => expect(api.memoryGraphOverview).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('progressbar').hasAttribute('aria-valuenow')).toBe(false)
  })

  it('drops the bar once the graph is ready', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(READY as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [{ id: 'aa', kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1, label: 'aa', ref: 'r', record: { kind: 'fact', id: 'aa' } }], cursor: null } as never)
    renderTab()
    expect(await screen.findByTestId('memory-graph-canvas')).toBeTruthy()
    // The wait holds over the canvas until it draws, or, as here with no WebGL, says why not.
    await screen.findByTestId('memory-graph-canvas-error')
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('shows the bar while a failed read is read again', async () => {
    vi.mocked(api.memoryGraphOverview).mockRejectedValueOnce(new Error('down'))
    renderTab()
    const notice = await screen.findByTestId('memory-graph-load-error')
    expect(screen.queryByRole('progressbar')).toBeNull()
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    const card = notice.parentElement!
    fireEvent.click(within(card).getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    expect(await screen.findByRole('progressbar')).toBeTruthy()
    // Still the failed card: its Retry stays while the read runs again.
    expect(within(screen.getByRole('progressbar').closest('div.flex')!).getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') })).toBeTruthy()
  })

  it('says a failed layout build failed, with no bar, and reads a ready layout on Retry', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    // Every route answers failed, as the server does until its next try.
    vi.mocked(api.memoryGraphOverview).mockResolvedValue({ status: 'failed' } as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'failed', nodes: [], cursor: null } as never)
    renderTab()
    expect(await screen.findByTestId('memory-graph-build-failed')).toBeTruthy()
    expect(screen.queryByTestId('memory-graph-load-error')).toBeNull()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(screen.queryByTestId('memory-graph-canvas')).toBeNull()
    // The overview's own answer stops the read: no node page is asked.
    expect(api.memoryGraphNodes).not.toHaveBeenCalled()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(READY as never)
    vi.mocked(api.memoryGraphNodes).mockResolvedValue({ status: 'ready', layout: 'L1', nodes: [{ id: 'aa', kind: 'fact', x: 0, y: 0, cluster: 0, weight: 1, label: 'aa', ref: 'r', record: { kind: 'fact', id: 'aa' } }], cursor: null } as never)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    expect(await screen.findByTestId('memory-graph-canvas')).toBeTruthy()
  })
})
