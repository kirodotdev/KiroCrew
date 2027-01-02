/**
 * A Bot's Sessions search: the box filters the loaded rows by title and summary line
 * (Done unfolds while a query is on), and the conversation search under it names the
 * sessions whose transcript holds the query, closed ones the list never loaded
 * included, and a hit the filter also shows is listed too, so the route's cap never
 * hides a session behind rows already on screen. A hit's click hands its key to the host.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../test/helpers'
import type { CrewWorker, CrewWorkerSearchHit } from '../../types'

const crewWorkers = vi.fn()
const crewWorkerSearch = vi.fn()
vi.mock('../../api/client', () => ({
  api: {
    crewWorkers: (root: string) => crewWorkers(root),
    crewWorkerRecap: () => Promise.reject(new Error('unused')),
    crewWorkerSearch: (root: string, q: string) => crewWorkerSearch(root, q),
  },
}))

import MateSessionsList, { mateSessionsQueryKey } from './MateSessionsList'
import { MATE_SESSIONS_SEARCH_DEBOUNCE_MS } from './MateSessionsTranscriptHits'

const MATE = 'dm-ada'

function worker(key: string, over: Partial<CrewWorker> = {}): CrewWorker {
  return { key, title: key, agent: 'kirocrew', status: 'idle', group: 'waiting', last_activity: '', ledger_item: '', created_by: MATE, ...over }
}

/** Six rows, so the box shows: two waiting, four done. */
const SIX = [
  worker('w1', { title: 'Review PR 4711' }),
  worker('w2', { title: 'Triage the inbox', summary: 'Filed TICKET-88 for the outage' }),
  worker('d1', { title: 'Old review', group: 'done', status: 'closed' }),
  worker('d2', { title: 'Release notes', group: 'done', status: 'closed' }),
  worker('d3', { title: 'Flaky test', group: 'done', status: 'closed' }),
  worker('d4', { title: 'Docs pass', group: 'done', status: 'closed' }),
]

function mount(workers: CrewWorker[], onOpenKey: (key: string) => void = () => {}) {
  crewWorkers.mockResolvedValue({ root: MATE, root_kind: 'mate', workers })
  // The app's own default: a read is never stale unless it says otherwise.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <MateSessionsList root={MATE} mateName="Ada" liveSlots={[]} slotsLoaded
          empty={<p data-testid="empty">empty</p>} onOpen={() => {}} onOpenKey={onOpenKey} />
      </Provider>
    </QueryClientProvider>,
  )
}

function type(text: string) {
  fireEvent.change(screen.getByTestId('mate-sessions-search'), { target: { value: text } })
}

/** Past the debounce, then the search's answer. */
async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(MATE_SESSIONS_SEARCH_DEBOUNCE_MS + 1) })
  // The query's answer is delivered on react-query's own zero-delay timer.
  await act(async () => { await vi.advanceTimersByTimeAsync(10) })
}

function titles(): string[] {
  return screen.queryAllByTestId('mate-session-open').map(b => b.textContent || '')
}

beforeEach(() => {
  crewWorkers.mockReset()
  crewWorkerSearch.mockReset()
  sessionStorage.clear()
})

afterEach(() => {
  vi.useRealTimers()
  cleanup()
})

describe('MateSessionsList search', () => {
  it('shows no box under six sessions', async () => {
    mount(SIX.slice(0, 5))
    await screen.findByText('Review PR 4711')
    expect(screen.queryByTestId('mate-sessions-search')).toBeNull()
  })

  it('filters by title and by summary line, and unfolds Done while a query is on', async () => {
    mount(SIX)
    await screen.findByText('Review PR 4711')
    const done = screen.getByTestId('mate-sessions-done') as HTMLDetailsElement
    expect(done.open).toBe(false)
    type('ticket-88')
    expect(titles().join('|')).toContain('Triage the inbox')
    expect(titles().join('|')).not.toContain('Review PR 4711')
    type('review')
    expect(titles().some(t => t.includes('Old review'))).toBe(true)
    expect((screen.getByTestId('mate-sessions-done') as HTMLDetailsElement).open).toBe(true)
    // The count names the matches, not the whole group.
    expect(within(screen.getByTestId('mate-sessions-done')).getByText(/· 1$/)).toBeTruthy()
    type('')
    expect((screen.getByTestId('mate-sessions-done') as HTMLDetailsElement).open).toBe(false)
  })

  it('keeps the query for the tab, so Back from a session finds the search as left', async () => {
    sessionStorage.setItem(mateSessionsQueryKey(MATE), 'docs')
    mount(SIX)
    await screen.findByText('Docs pass')
    expect((screen.getByTestId('mate-sessions-search') as HTMLInputElement).value).toBe('docs')
    expect(titles()).toHaveLength(1)
  })

  it('lists a closed session the list never loaded, found in its conversation, and opens it by key', async () => {
    const hits: CrewWorkerSearchHit[] = [
      // Also a title match above: listed with its excerpt all the same.
      { worker: 'w1', key: 'dashboard_w1', title: 'Review PR 4711', snippet: 'reviewing PR 4711', marks: [[10, 17]] },
      { worker: 'gone-7', key: 'dashboard_gone-7', title: 'Hotfix', snippet: 'merged PR 4711 after the revert', marks: [[7, 14]] },
    ]
    crewWorkerSearch.mockResolvedValue({ sessions: hits })
    const onOpenKey = vi.fn()
    mount(SIX, onOpenKey)
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('PR 4711')
    expect(screen.getByTestId('mate-sessions-search-reading')).toBeTruthy()
    await settle()
    expect(crewWorkerSearch).toHaveBeenCalledWith(MATE, 'PR 4711')
    const found = screen.getByTestId('mate-sessions-search-hits')
    const rows = within(found).getAllByTestId('mate-sessions-search-hit')
    expect(rows.map(r => r.textContent)).toEqual([expect.stringContaining('Review PR 4711'), expect.stringContaining('Hotfix')])
    const marked = within(rows[1]).getByTestId('mate-sessions-search-snippet').querySelector('strong')
    expect(marked?.textContent).toBe('PR 4711')
    fireEvent.click(rows[1])
    expect(onOpenKey).toHaveBeenCalledWith('gone-7', {
      title: 'Hotfix',
      transcriptKey: 'dashboard_gone-7',
    })
  })

  it('says nothing matched only once the conversations were searched too', async () => {
    crewWorkerSearch.mockResolvedValue({ sessions: [] })
    mount(SIX, () => {})
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    expect(screen.queryByTestId('mate-sessions-search-empty')).toBeNull()
    await settle()
    expect(screen.getByTestId('mate-sessions-search-empty').textContent).toContain('walrus')
  })

  it('asks again when the same query is typed again, so a match written since shows', async () => {
    crewWorkerSearch.mockResolvedValueOnce({ sessions: [] })
      .mockResolvedValueOnce({ sessions: [{ worker: 'new-3', key: 'dashboard_new-3', title: 'Fresh', snippet: 'walrus here' }] })
    mount(SIX, () => {})
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-empty')).toBeTruthy()
    type('')
    type('walrus')
    await settle()
    expect(crewWorkerSearch).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('mate-sessions-search-hit').textContent).toContain('Fresh')
  })

  it('keeps a cached empty answer hidden while the repeated search refetches', async () => {
    let answer: (value: { sessions: CrewWorkerSearchHit[] }) => void = () => {}
    crewWorkerSearch.mockResolvedValueOnce({ sessions: [] })
      .mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    mount(SIX, () => {})
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-empty')).toBeTruthy()

    type('')
    type('walrus')
    await act(async () => { await vi.advanceTimersByTimeAsync(MATE_SESSIONS_SEARCH_DEBOUNCE_MS + 1) })
    expect(screen.queryByTestId('mate-sessions-search-empty')).toBeNull()
    expect(screen.getByTestId('mate-sessions-search-reading')).toBeTruthy()

    await act(async () => {
      answer({ sessions: [{ worker: 'new-3', key: 'dashboard_new-3', title: 'Fresh', snippet: 'walrus here' }] })
      await vi.advanceTimersByTimeAsync(10)
    })
    expect(screen.getByTestId('mate-sessions-search-hit')).toHaveTextContent('Fresh')
  })

  it('says older sessions were not searched when the Bot has more than the search reads', async () => {
    crewWorkerSearch.mockResolvedValue({
      sessions: [{ worker: 'old-2', key: 'dashboard_old-2', title: 'Old one', snippet: 'walrus' }],
      scan: { start: 0, searched: 2000, total: 2300 },
    })
    mount(SIX)
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-cut').textContent).toMatch(/2,000.*2,300/)
  })

  it('says it with no hit too, under the "no match" line', async () => {
    crewWorkerSearch.mockResolvedValue({ sessions: [], scan: { start: 0, searched: 2000, total: 2300 } })
    mount(SIX)
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-empty')).toBeTruthy()
    expect(screen.getByTestId('mate-sessions-search-cut')).toBeTruthy()
  })

  it('adds no line when the search read every session', async () => {
    crewWorkerSearch.mockResolvedValue({ sessions: [], scan: { start: 0, searched: 40, total: 40 } })
    mount(SIX)
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('walrus')
    await settle()
    expect(screen.queryByTestId('mate-sessions-search-cut')).toBeNull()
  })

  it('says a one-character query is too short for the messages, never that nothing matched', async () => {
    mount(SIX, () => {})
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('7')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-short')).toBeTruthy()
    expect(screen.queryByTestId('mate-sessions-search-empty')).toBeNull()
    expect(crewWorkerSearch).not.toHaveBeenCalled()
  })

  it('counts one emoji as one character, as the gateway does', async () => {
    mount(SIX)
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('🚨')
    await settle()
    expect(screen.getByTestId('mate-sessions-search-short')).toBeTruthy()
    expect(crewWorkerSearch).not.toHaveBeenCalled()
  })

  it('says a failed conversation search, and keeps the filtered rows', async () => {
    crewWorkerSearch.mockRejectedValue(new Error('boom'))
    mount(SIX, () => {})
    await screen.findByText('Review PR 4711')
    vi.useFakeTimers()
    type('review')
    await settle()
    expect(titles().some(t => t.includes('Review PR 4711'))).toBe(true)
    expect(screen.queryByTestId('mate-sessions-search-hits')).toBeNull()
    expect(screen.getByRole('alert')).toBeTruthy()
  })
})
