import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// The graph's canvas never starts here: these tests are about the wait before it.
vi.mock('@cosmos.gl/graph', () => ({ Graph: class { constructor() { throw new Error('no WebGL') } } }))
vi.mock('../api/client', () => ({
  api: {
    memoryGraphOverview: vi.fn(), memoryGraphNodes: vi.fn(),
    memoryGraphSearch: vi.fn(), memoryGraphSelect: vi.fn(),
    memoryRecords: vi.fn(), memoryRecordHistory: vi.fn(),
  },
}))

import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import MemoryGraphTab from '../pages/overview/MemoryGraphTab'
import { BUILD_PHASES } from '../pages/overview/memoryGraph/graphBuildSteps'

const READY = {
  status: 'ready', layout: 'L1', clusters: [{ id: 0, x: 0, y: 0, r: 60, count: 1, label: 'topic' }],
  totals: { fact: 1 }, bounds: [-60, -60, 60, 60],
}
const never = () => new Promise<never>(() => {})

/** The tab, with `cached` as the overview answer it already holds, if one is given. */
function renderTab(cached?: unknown) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  if (cached) client.setQueryData(['memory-graph', 'overview', 'member-a'], cached)
  render(<QueryClientProvider client={client}><MemoryGraphTab store="member-a" /></QueryClientProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.memoryGraphNodes).mockReturnValue(never() as never)
  vi.mocked(api.memoryGraphSearch).mockReturnValue(never() as never)
  vi.mocked(api.memoryGraphSelect).mockReturnValue(never() as never)
  vi.mocked(api.memoryRecords).mockReturnValue(never() as never)
  vi.mocked(api.memoryRecordHistory).mockReturnValue(never() as never)
})

describe('MemoryGraphTab loading bar', () => {
  it('shows the bar while the first overview read is in flight', () => {
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab()
    expect(screen.getByRole('progressbar')).toBeTruthy()
  })

  it('shows the bar while the server answers building', () => {
    // The answer is in the tab from its first render, so this is the building
    // wait itself and never the read in flight before it.
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab({ status: 'building' })
    expect(screen.getByRole('progressbar')).toBeTruthy()
  })

  it('fills the bar with the share the building answer carries', () => {
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab({ status: 'building', progress: 0.3 })
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('30')
  })

  it('lists the build stages the building answer reports, under the one bar', () => {
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab({ status: 'building', progress: 0.5, phase: 'link', rows: 30, done: 4, total: 30 })
    const list = screen.getByTestId('memory-graph-build')
    const items = within(list).getAllByRole('listitem')
    expect(BUILD_PHASES.length).toBeGreaterThan(0)
    expect(items).toHaveLength(BUILD_PHASES.length)
    expect(items.map(item => item.dataset.phase)).toEqual(BUILD_PHASES)
    expect(list.querySelector('[data-state="current"]')!.getAttribute('data-phase')).toBe('link')
    expect(screen.getAllByRole('progressbar')).toHaveLength(1)
  })

  it('sweeps while the building answer carries no share', () => {
    vi.mocked(api.memoryGraphOverview).mockReturnValue(never() as never)
    renderTab({ status: 'building' })
    expect(screen.getByRole('progressbar').hasAttribute('aria-valuenow')).toBe(false)
  })

  it('drops the bar once the graph is ready', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(READY as never)
    renderTab()
    expect(await screen.findByTestId('memory-graph-canvas')).toBeTruthy()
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
    vi.mocked(api.memoryGraphOverview).mockResolvedValueOnce({ status: 'failed' } as never)
    renderTab()
    expect(await screen.findByTestId('memory-graph-build-failed')).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(screen.queryByTestId('memory-graph-canvas')).toBeNull()
    vi.mocked(api.memoryGraphOverview).mockResolvedValue(READY as never)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.memoryGraphTab.retry') }))
    expect(await screen.findByTestId('memory-graph-canvas')).toBeTruthy()
  })
})
