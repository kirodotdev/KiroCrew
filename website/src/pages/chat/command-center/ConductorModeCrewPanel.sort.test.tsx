/**
 * Conductor mode Board: the Workers list's Default / Newest / Oldest sort sits
 * beside the search box, orders members by creation time and is remembered
 * across mounts in one global localStorage key.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), resumeChatSlot: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), sessionSummary: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))
vi.mock('../../../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import ConductorModeCrewPanel from './ConductorModeCrewPanel'
import { CREW_WORKER_SORT_KEY } from './CrewWorkerList'
import { fmtRelativeTime } from '../sessionOrder'

const ROOT = { key: 'root-1', title: 'Main', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true, running: true }

const row = (key: string, created_at: number) => ({
  key, title: key, agent: 'kirocrew-worker', status: 'idle', group: 'waiting', last_activity: '', created_at,
  ledger_item: '', created_by: 'root-1', dispatched_by: 'root-1',
})

// Server order is neither newest nor oldest first.
const WORKERS = [row('mid', 20), row('new', 30), row('old', 10)]

async function mount(workers = WORKERS) {
  api.crewWorkers.mockResolvedValue({ root: 'root-1', workers })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: [ROOT] } } as never)
  render(<QueryClientProvider client={qc}><Provider store={store}><ConductorModeCrewPanel root="root-1" viewing="root-1" active /></Provider></QueryClientProvider>)
  fireEvent.click(screen.getByTestId('conductor-mode-view-list'))
  await screen.findAllByTestId('conductor-mode-member')
}

const titles = () => screen.getAllByTestId('conductor-mode-member-title').map(t => t.textContent)
// The time after the location on each row's last line, or null when it shows none.
const times = () => screen.getAllByTestId('conductor-mode-member-location').map(l => l.parentElement?.textContent?.split(' · ')[1] ?? null)

// The clock the start-time tests pin (only Date is faked), and h:m on that same
// day, so every row formats as a clock time.
const NOW = new Date(2026, 11, 12, 10, 0)
const today = (h: number, m: number) => new Date(2026, 11, 12, h, m)
// The issue's case: `early` started first but was active last, so its activity
// time would sit out of order in a list sorted by start time.
const timed = (key: string, created: Date | null, active: Date) => ({ ...row(key, created ? created.getTime() : 0), last_activity: active.toISOString() })
const TIMED = [timed('mid', today(9, 0), today(9, 5)), timed('early', today(8, 30), today(9, 50)), timed('late', today(9, 30), today(9, 35))]
const clock = (d: Date) => fmtRelativeTime(d.toISOString())

describe('Conductor mode Workers list sort', () => {
  beforeEach(() => {
    localStorage.clear()
    api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [], take_over_available: false })
    api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  })
  afterEach(() => { vi.clearAllMocks(); localStorage.clear() })

  it('keeps the server order until a sort is picked', async () => {
    await mount()
    expect(titles()).toEqual(['mid', 'new', 'old'])
    expect(screen.getByTestId('crew-worker-sort-default')).toHaveAttribute('aria-checked', 'true')
  })

  it('sorts newest and oldest first and remembers the choice for the next mount', async () => {
    await mount()
    fireEvent.click(screen.getByTestId('crew-worker-sort-newest'))
    expect(titles()).toEqual(['new', 'mid', 'old'])
    expect(localStorage.getItem(CREW_WORKER_SORT_KEY)).toBe('newest')
    fireEvent.click(screen.getByTestId('crew-worker-sort-oldest'))
    expect(titles()).toEqual(['old', 'mid', 'new'])
    expect(localStorage.getItem(CREW_WORKER_SORT_KEY)).toBe('oldest')
  })

  it('opens on the stored sort', async () => {
    localStorage.setItem(CREW_WORKER_SORT_KEY, 'oldest')
    await mount()
    expect(titles()).toEqual(['old', 'mid', 'new'])
  })

  it('treats an unknown stored value as default', async () => {
    localStorage.setItem(CREW_WORKER_SORT_KEY, 'sideways')
    await mount()
    expect(titles()).toEqual(['mid', 'new', 'old'])
    expect(screen.getByTestId('crew-worker-sort-default')).toHaveAttribute('aria-checked', 'true')
  })

  it('sits beside the search box once the list is long enough to search', async () => {
    await mount([...WORKERS, row('d', 1), row('e', 2), row('f', 3)])
    expect(screen.getByTestId('crew-search').closest('.flex-wrap')).toContainElement(screen.getByTestId('crew-worker-sort'))
  })

  describe('the row\'s time', () => {
    beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
    afterEach(() => { vi.useRealTimers() })

    it('shows each row\'s start time under Newest and Oldest, in the order the rows are in', async () => {
      await mount(TIMED)
      fireEvent.click(screen.getByTestId('crew-worker-sort-newest'))
      expect(titles()).toEqual(['late', 'mid', 'early'])
      expect(times()).toEqual([`Started ${clock(today(9, 30))}`, `Started ${clock(today(9, 0))}`, `Started ${clock(today(8, 30))}`])
      fireEvent.click(screen.getByTestId('crew-worker-sort-oldest'))
      expect(titles()).toEqual(['early', 'mid', 'late'])
      expect(times()).toEqual([`Started ${clock(today(8, 30))}`, `Started ${clock(today(9, 0))}`, `Started ${clock(today(9, 30))}`])
    })

    it('shows last activity under Default', async () => {
      await mount(TIMED)
      expect(titles()).toEqual(['mid', 'early', 'late'])
      expect(times()).toEqual([clock(today(9, 5)), clock(today(9, 50)), clock(today(9, 35))])
    })

    it('falls back to last activity for a row with no creation time', async () => {
      localStorage.setItem(CREW_WORKER_SORT_KEY, 'newest')
      await mount([...TIMED, timed('remote', null, today(7, 15))])
      expect(titles()).toEqual(['late', 'mid', 'early', 'remote'])
      expect(times()[3]).toBe(clock(today(7, 15)))
      expect(times()[0]).toBe(`Started ${clock(today(9, 30))}`)
    })
  })

  it('stands on its own above a list too short to search', async () => {
    await mount()
    expect(screen.queryByTestId('crew-search')).toBeNull()
    expect(screen.getByTestId('crew-worker-sort')).toBeInTheDocument()
  })

  it('offers no sort for a single worker', async () => {
    await mount([row('only', 1)])
    expect(screen.queryByTestId('crew-worker-sort')).toBeNull()
  })
})
