/**
 * Deleting Library items refreshes the Sources rows' item counts.
 *
 * A source row's "N items" comes from the sources list (`/sources`, whose
 * `item_count` counts the items the store holds for that source). That list is
 * fetched once (staleTime Infinity) and polls only while a source syncs, so a
 * delete that does not invalidate it leaves every row on its old count until
 * the page is reloaded. Retry and Skip already invalidate it for the same
 * reason; the Library's own deletes, from the detail view and in bulk, must too.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { confirmAction } from './confirmAction'
import { i18nT } from '../i18n/t'
import { namedCeiling } from './namedCeiling'
import type { KnowledgeItem } from '../pages/knowledge/types'

// Each wait spans a request chain (website/docs/testing.md).
const REQUEST_CHAIN = () => namedCeiling('REQUEST_CHAIN', 5000)

const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))
vi.mock('../pages/knowledge/SourcesList', () => ({ default: () => <div>sources</div> }))
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({ default: () => <div>graph</div> }))

const { default: DetailView } = await import('../pages/knowledge/DetailView')
const { default: KnowledgePage } = await import('../pages/knowledge/index')

const item = (id: string, title: string): KnowledgeItem => ({
  id, title, item_type: 'document', status: 'active', source_id: 's1', content: `${title} body`,
  tags: '', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', entities: [],
})
const A = item('k1', 'Ledger alpha')
const B = item('k2', 'Ledger beta')

let live: Map<string, KnowledgeItem>
let refusedId: string | null
const sourcesReads = () => mockKnowledgeApi.mock.calls.filter(([p]) => p === '/sources').length

function api(path: string, opts?: RequestInit): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/items/')) {
    const id = p.slice('/items/'.length)
    if (opts?.method === 'DELETE') {
      if (id === refusedId) return Promise.reject(new Error('write refused'))
      live.delete(id)
      return Promise.resolve({ ok: true })
    }
    if (p.endsWith('/related')) return Promise.resolve([])
    return Promise.resolve(live.get(id) ?? A)
  }
  if (p.startsWith('/items')) {
    const items = [...live.values()]
    return Promise.resolve({ items, total: items.length })
  }
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { s1: live.size }, total: live.size })
  if (p === '/sources') {
    return Promise.resolve([{ id: 's1', name: 'Notes', source_type: 'local_folder', uri: '/n', sync_status: 'synced', item_count: live.size }])
  }
  if (p === '/stats') return Promise.resolve({ items: live.size, entities: 0, relations: 0, sources: 1 })
  if (p === '/config') return Promise.resolve({ enabled: true, supported_formats: ['.md'] })
  return Promise.resolve([])
}

let qc: QueryClient
const newClient = () => new QueryClient({
  defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
})

beforeEach(() => {
  vi.clearAllMocks()
  live = new Map([[A.id, A], [B.id, B]])
  refusedId = null
  mockKnowledgeApi.mockImplementation((path: string, opts?: RequestInit) => api(path, opts))
})

afterEach(() => {
  qc?.clear()
})

describe('Library deletes refresh the Sources item counts', () => {
  it('a delete from the detail view marks the sources list stale', async () => {
    qc = newClient()
    qc.setQueryData(['knowledge-sources'], [{ id: 's1', name: 'Notes', item_count: 2 }])
    const onBack = vi.fn()
    render(<QueryClientProvider client={qc}><DetailView itemId="k1" onBack={onBack} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.knowledge.detailView.delete') }, REQUEST_CHAIN()))
    await confirmAction(i18nT('pages.knowledge.detailView.delete'))
    await waitFor(() => expect(onBack).toHaveBeenCalledTimes(1), REQUEST_CHAIN())
    expect(qc.getQueryState(['knowledge-sources'])?.isInvalidated).toBe(true)
  })

  for (const partial of [false, true]) {
    it(`a bulk delete${partial ? ' that fails part-way' : ''} reads the sources list again`, async () => {
      if (partial) refusedId = B.id
      qc = newClient()
      render(
        <MemoryRouter>
          <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
        </MemoryRouter>,
      )
      await userEvent.type(await screen.findByPlaceholderText(/Search knowledge/i, {}, REQUEST_CHAIN()), 'ledger{Enter}')
      await userEvent.click(await screen.findByLabelText(`Select ${A.title}`, {}, REQUEST_CHAIN()))
      await userEvent.click(screen.getByLabelText(`Select ${B.title}`))
      await waitFor(() => expect(sourcesReads()).toBeGreaterThan(0), REQUEST_CHAIN())
      const before = sourcesReads()
      await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
      await confirmAction('Delete')
      await waitFor(() => expect(live.has(A.id)).toBe(false), REQUEST_CHAIN())
      await waitFor(() => expect(sourcesReads()).toBeGreaterThan(before), REQUEST_CHAIN())
    })
  }
})
