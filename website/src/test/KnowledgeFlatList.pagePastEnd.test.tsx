import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { confirmAction } from './confirmAction'
import { namedCeiling } from './namedCeiling'
// Every wait here spans a request chain, so each carries a named lost-run
// ceiling (website/docs/testing.md).
const PAGE_REQUEST_CHAIN = () => namedCeiling('PAGE_REQUEST_CHAIN', 5000)

/**
 * The flat list's pager follows the list when the list shrinks under it.
 *
 * Search results (and a date view) page through items 20 at a time with the
 * page's own pager. When the items on the last page are deleted, the refetched
 * last page is empty, and the pager hides once one page is left, so a list that
 * kept its page number showed nothing, with no control to go back. A source
 * row's own pager already steps back (SourceGroup.tsx).
 *
 * The heavy children are stubbed, as in KnowledgeIndexErrors.test.tsx.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../pages/knowledge/DetailView', () => ({ default: () => <div>detail</div> }))
vi.mock('../pages/knowledge/SourcesList', () => ({ default: () => <div>sources</div> }))
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({ default: () => <div>graph</div> }))

const { default: KnowledgePage } = await import('../pages/knowledge/index')

const item = (n: number) => ({
  id: `k${n}`, title: `Ledger ${n}`, item_type: 'document', status: 'active', source_id: 's1',
  content: `Ledger ${n} body`, created_at: '2026-01-01', updated_at: '2026-01-01',
})

let live: ReturnType<typeof item>[]

function api(path: string, opts?: RequestInit): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/items/')) {
    const id = p.slice('/items/'.length)
    if (opts?.method === 'DELETE') live = live.filter(i => i.id !== id)
    return Promise.resolve({ ok: true })
  }
  if (p.startsWith('/items')) {
    const params = new URLSearchParams(p.split('?')[1] ?? '')
    const page = Number(params.get('page') ?? '1')
    const limit = Number(params.get('limit') ?? '100')
    return Promise.resolve({ items: live.slice((page - 1) * limit, page * limit), total: live.length })
  }
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { s1: live.length }, total: live.length })
  if (p === '/sources') return Promise.resolve([{ id: 's1', name: 'Notes', source_type: 'local_folder', uri: '/n', sync_status: 'synced', item_count: live.length }])
  if (p === '/stats') return Promise.resolve({ items: live.length, entities: 0, relations: 0, sources: 1 })
  if (p === '/config') return Promise.resolve({ enabled: true, supported_formats: ['.md'] })
  return Promise.resolve([])
}

let qc: QueryClient

beforeEach(() => {
  vi.clearAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  live = Array.from({ length: 21 }, (_, i) => item(i + 1))
  mockKnowledgeApi.mockImplementation((path: string, opts?: RequestInit) => api(path, opts))
})

afterEach(() => {
  qc.clear()
})

describe('KnowledgePage — flat list page past its end', () => {
  it('steps back to the last page with items when the last page empties', async () => {
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
      </MemoryRouter>,
    )
    await userEvent.type(await screen.findByPlaceholderText(/Search knowledge/i, {}, PAGE_REQUEST_CHAIN()), 'ledger{Enter}')
    expect(await screen.findByText('Ledger 1', {}, PAGE_REQUEST_CHAIN())).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Next/ }))
    await userEvent.click(await screen.findByLabelText('Select Ledger 21', {}, PAGE_REQUEST_CHAIN()))
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await confirmAction('Delete')
    // Page 2 is gone: the list shows page 1 again instead of an empty list.
    expect(await screen.findByText('Ledger 1', {}, PAGE_REQUEST_CHAIN())).toBeInTheDocument()
    expect(screen.getByText('Ledger 20')).toBeInTheDocument()
  })

  it('keeps the page when the page still has items', async () => {
    live.push(item(22))
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
      </MemoryRouter>,
    )
    await userEvent.type(await screen.findByPlaceholderText(/Search knowledge/i, {}, PAGE_REQUEST_CHAIN()), 'ledger{Enter}')
    expect(await screen.findByText('Ledger 1', {}, PAGE_REQUEST_CHAIN())).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Next/ }))
    await userEvent.click(await screen.findByLabelText('Select Ledger 21', {}, PAGE_REQUEST_CHAIN()))
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
    const pageTwoReads = () => mockKnowledgeApi.mock.calls.filter(([p]) => String(p).startsWith('/items?') && String(p).includes('page=2')).length
    const readsBeforeDelete = pageTwoReads()
    await confirmAction('Delete')
    // Ledger 22 was already on page 2, so wait for the refetch after the delete.
    await waitFor(() => expect(pageTwoReads()).toBeGreaterThan(readsBeforeDelete), PAGE_REQUEST_CHAIN())
    await waitFor(() => expect(screen.queryByText('Ledger 21')).not.toBeInTheDocument(), PAGE_REQUEST_CHAIN())
    expect(screen.getByText('Ledger 22')).toBeInTheDocument()
    expect(screen.queryByText('Ledger 1')).not.toBeInTheDocument()
  })
})
