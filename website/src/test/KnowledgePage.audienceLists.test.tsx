import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * Every list the List tab shows follows the "Show documents for" picker, the
 * way /items and /source-counts do: an expanded source group (the No source
 * group included) and a document's related items (GPT 6.1 on PR #53649).
 * The real page; only the API and the markdown body are stubbed.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))

const { default: KnowledgePage } = await import('../pages/knowledge/index')
const { NO_SOURCE } = await import('../pages/knowledge/SourceGroup')
const { default: DetailView } = await import('../pages/knowledge/DetailView')

const ITEM = {
  id: 'i1', title: 'Loose note', item_type: 'document', status: 'active', source_id: null,
  content: 'A note with no source.', created_at: '2026-01-01', updated_at: '2026-01-01',
  entities: [{ id: 'e1', name: 'Card', entity_type: 'concept' }],
}

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/items/i1/related')) return Promise.resolve([])
  if (p.startsWith('/items/i1')) return Promise.resolve(ITEM)
  if (p.startsWith('/items')) return Promise.resolve({ items: [ITEM], total: 1 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { [NO_SOURCE]: 1 }, total: 1 })
  if (p === '/stats') return Promise.resolve({ items: 1, entities: 1, relations: 0, sources: 0 })
  if (p === '/config') {
    return Promise.resolve({ enabled: true, supported_formats: ['.md'], accepts_no_extension: false, audience_bots: [] })
  }
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
  search = window.location.search
  // The page reads its picker from ?audience= once, on mount: Global here.
  window.history.replaceState(null, '', `${window.location.pathname}?audience=:global`)
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

const calls = () => mockKnowledgeApi.mock.calls.map(c => String(c[0]))

async function openNoSourceGroup() {
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByRole('button', { name: /No source/ }))
  await waitFor(() => expect(calls().some(p => p.startsWith('/items?') && p.includes('source_id='))).toBe(true))
}

describe('KnowledgePage — every list follows the audience picker', () => {
  it('an expanded No source group asks for the picked audience', async () => {
    await openNoSourceGroup()
    const group = calls().filter(p => p.startsWith('/items?') && p.includes('source_id='))
    expect(group.length).toBeGreaterThan(0)
    for (const p of group) expect(p).toContain('audience=%3Aglobal')
  })

  it("a document's related items ask for the picked audience", async () => {
    render(
      <QueryClientProvider client={qc}>
        <DetailView itemId="i1" onBack={() => {}} audience=":global" />
      </QueryClientProvider>,
    )
    await waitFor(() => expect(calls().some(p => p.startsWith('/items/i1/related'))).toBe(true))
    for (const p of calls().filter(c => c.startsWith('/items/i1/related'))) expect(p).toContain('audience=%3Aglobal')
  })
})
