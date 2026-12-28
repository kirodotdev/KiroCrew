/**
 * An open memory's History follows the record it sits under.
 *
 * The Memory page re-reads every `/api/memory/*` read it owns (MEMORY_QUERY_PREFIXES)
 * when a turn wrote memory, when the person comes back to the tab, every 30 s while
 * it stays open, and when a Bot's memory card is applied. The record list and the
 * open detail follow those re-reads. The History under the detail has to follow them
 * too, or an edit an agent made to this memory shows in the detail's text while its
 * History still marks the older revision Current and never lists the new one. Runs
 * on the dashboard's own query client, whose reads never go stale on their own.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'
import { newQueryClient } from '../api/queryClient'
import { MEMORY_QUERY_PREFIXES } from '../api/memoryQueryKeys'
import { applyCardUpdate } from '../api/cards'

const { api } = vi.hoisted(() => ({ api: {
  memoryRecords: vi.fn(),
  memoryStores: vi.fn(),
  memoryRecall: vi.fn(),
  vectorContextPreview: vi.fn(),
  memoryRecordHistory: vi.fn(),
} }))
vi.mock('../api/client', () => ({ api }))
const { default: MemoryList } = await import('../pages/overview/memoryPage/MemoryList')

const STORE = 'member-reviewer-abc'
const lesson = (rule: string, revision: string) => ({ kind: 'directive', id: 'lesson.tool', key: 'lesson.tool', value_json: JSON.stringify({ rule, category: 'tool', applies: 'always' }), text: '', importance: 0.95, source: 'user_explicit', updated_at: '2026-11-20T10:00:00Z', created_at: '2026-11-01T10:00:00Z', revision })
const created = { id: 1, revision: 1, base_revision: 0, status: 'accepted', operation: 'create', source: 'user_explicit', before_json: null, after_json: JSON.stringify({ rule: 'Work in a worktree' }), metadata_json: '{}', created_at: '2026-11-01T10:00:00Z' }
const edited = { id: 2, revision: 2, base_revision: 1, status: 'accepted', operation: 'set', source: 'consolidation', before_json: JSON.stringify({ rule: 'Work in a worktree' }), after_json: JSON.stringify({ rule: 'Work in a fresh worktree' }), metadata_json: '{}', created_at: '2026-11-21T10:00:00Z' }

let record = lesson('Work in a worktree', 'a'.repeat(64))
let history: { entries: typeof created[]; has_more: boolean; current_revision: number } = { entries: [created], has_more: false, current_revision: 1 }
const clients: QueryClient[] = []

function renderList() {
  const qc = newQueryClient()
  clients.push(qc)
  render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter>
            <MemoryList store={STORE} storeName="reviewer" privateMemory selecting={false} onSelectingChange={() => {}} recallOpen={false} onRecallOpenChange={() => {}} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return qc
}

/** Each History entry's heading, as the person reads it. */
const summaries = (detail: HTMLElement) => [...detail.querySelectorAll('details > summary')].map(summary => {
  const spans = [...summary.querySelectorAll('span')].map(span => span.textContent ?? '')
  return spans.includes('Current') ? `${spans[0]} · Current` : spans[0]
})

async function openDetail() {
  fireEvent.click((await screen.findAllByRole('button', { name: 'View details' }))[0])
  const detail = await screen.findByTestId('memory-record-detail')
  await waitFor(() => expect(summaries(detail)).toEqual(['Created · Current']))
  return detail
}

/** An agent edits the open memory: the store now has revision 2. */
function agentEdits() {
  record = lesson('Work in a fresh worktree', 'b'.repeat(64))
  history = { entries: [edited, created], has_more: false, current_revision: 2 }
}

describe('Memory page: an open record History follows the page re-read', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    record = lesson('Work in a worktree', 'a'.repeat(64))
    history = { entries: [created], has_more: false, current_revision: 1 }
    api.memoryRecords.mockImplementation(() => Promise.resolve({ entries: [record], total: 1, has_more: false, facets: {} }))
    api.memoryStores.mockResolvedValue({ stores: [], active: 'default' })
    api.memoryRecall.mockResolvedValue({ semantic_context: '', episodic_context: '', lessons_context: '', retrieval: { facts: [], episodes: [] } })
    api.vectorContextPreview.mockResolvedValue({ semantic_context: '', episodic_context: '', lessons_context: '' })
    api.memoryRecordHistory.mockImplementation(() => Promise.resolve(history))
  })

  afterEach(() => {
    cleanup()
    for (const qc of clients.splice(0)) qc.clear()
  })

  it('lists the agent edit once the page re-reads its memory reads', async () => {
    const qc = renderList()
    const detail = await openDetail()
    agentEdits()
    // The Memory tab's own re-read on a store change, a return to the tab or its 30 s tick.
    await act(async () => { for (const prefix of MEMORY_QUERY_PREFIXES) void qc.invalidateQueries({ queryKey: prefix }) })
    // The detail beside it follows the re-read: the agent's wording is shown.
    expect((await within(detail).findAllByText('Work in a fresh worktree')).length).toBeGreaterThan(0)
    // Current moves to the agent's revision, off the one it replaced.
    await waitFor(() => expect(summaries(detail)).toEqual(['Edited · Current', 'Created']))
  })

  it('lists the agent edit once a Bot memory card for this store is applied', async () => {
    const qc = renderList()
    const detail = await openDetail()
    agentEdits()
    await act(async () => {
      applyCardUpdate(qc, { id: 'card-1', slot_key: 'slot-1', kind: 'crewmate.memory', status: 'applied', revision: 1, changes: [], params: { store: STORE } } as never)
    })
    expect((await within(detail).findAllByText('Work in a fresh worktree')).length).toBeGreaterThan(0)
    await waitFor(() => expect(summaries(detail)).toEqual(['Edited · Current', 'Created']))
  })

  it('asks the history route again on the page re-read', async () => {
    const qc = renderList()
    await openDetail()
    await waitFor(() => expect(api.memoryRecordHistory).toHaveBeenCalledTimes(1))
    agentEdits()
    await act(async () => { for (const prefix of MEMORY_QUERY_PREFIXES) void qc.invalidateQueries({ queryKey: prefix }) })
    await waitFor(() => expect(api.memoryRecordHistory).toHaveBeenCalledTimes(2))
  })
})
