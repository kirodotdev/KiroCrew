import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * A Bot picker change keeps the open document when the new filter still shows
 * it, so an unsaved tag edit survives; it closes one the filter hides
 * (GPT 6.1 on PR #53649). The real page; only the API and the markdown body are stubbed.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))

const { default: KnowledgePage } = await import('../pages/knowledge/index')

const SOURCES = [
  { id: 'g1', name: 'Team docs', source_type: 'folder', uri: '/docs', audience: null, audience_bot: null },
  { id: 'a1', name: 'Ada notes', source_type: 'folder', uri: '/ada', audience: 'm-ada', audience_bot: 'ada' },
]
const doc = (id: string, title: string, source: string) => ({
  id, title, item_type: 'document', status: 'active', source_id: source, tags: '[]',
  content: `${title} body.`, created_at: '2026-01-01', updated_at: '2026-01-01',
  source_locations: [{ item_id: id, source_id: source }],
})
const ITEMS = [doc('g-doc', 'Global guide', 'g1'), doc('a-doc', 'Ada plan', 'a1')]

// An empty library holding one imported document that no source holds.
const LOOSE = { ...doc('n-doc', 'Loose note', ''), source_id: null, source_locations: [] }
let emptyLibrary: boolean

function emptyApi(p: string): Promise<unknown> {
  if (p.includes('/related')) return Promise.resolve([])
  if (p.startsWith('/items/n-doc')) return Promise.resolve(LOOSE)
  if (p.startsWith('/items')) return Promise.resolve({ items: [LOOSE], total: 1 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { __none__: 1 }, total: 1 })
  if (p === '/sources') return Promise.resolve([])
  if (p === '/stats') return Promise.resolve({ items: 1, entities: 0, relations: 0, sources: 0 })
  if (p === '/config') {
    return Promise.resolve({
      enabled: true, supported_formats: ['.md'], accepts_no_extension: false,
      audience_bots: [{ name: 'ada', label: 'Ada' }],
    })
  }
  return Promise.resolve([])
}

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (emptyLibrary) return emptyApi(p)
  if (p.includes('/related')) return Promise.resolve([])
  for (const it of ITEMS) if (p.startsWith(`/items/${it.id}`)) return Promise.resolve(it)
  if (p.startsWith('/items')) {
    const src = new URLSearchParams(p.split('?')[1] ?? '').get('source_id')
    const items = src ? ITEMS.filter(it => it.source_id === src) : ITEMS
    return Promise.resolve({ items, total: items.length })
  }
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { g1: 1, a1: 1 }, total: 2 })
  if (p === '/sources') return Promise.resolve(SOURCES)
  if (p === '/stats') return Promise.resolve({ items: 2, entities: 0, relations: 0, sources: 2 })
  if (p === '/config') {
    return Promise.resolve({
      enabled: true, supported_formats: ['.md'], accepts_no_extension: false,
      audience_bots: [{ name: 'ada', label: 'Ada' }],
    })
  }
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  emptyLibrary = false
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
  search = window.location.search
  window.history.replaceState(null, '', window.location.pathname)
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

// A null group opens a document from a group that starts open (No source).
async function openDocument(group: string | null, title: string) {
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  if (group) await userEvent.click(await screen.findByRole('button', { name: new RegExp(group) }))
  await userEvent.click(await screen.findByText(title))
  await screen.findByText(`${title} body.`)
}

async function pickBot(label: string) {
  const trigger = screen.getByRole('combobox', { name: 'Bot' })
  fireEvent.click(trigger)
  fireEvent.click(await screen.findByRole('option', { name: label }))
  // The picker hands focus back to its trigger on a frame; wait for it here.
  await waitFor(() => expect(trigger).toHaveFocus())
}

describe('KnowledgePage — the Bot picker and the open document', () => {
  it('keeps a document the new filter still shows, with its unsaved tag edit', async () => {
    await openDocument('Team docs', 'Global guide')
    await userEvent.click(screen.getByRole('button', { name: 'edit' }))
    await userEvent.type(screen.getByRole('textbox', { name: /tags/i }), 'draft-tag')
    await pickBot('Global only')
    expect(screen.getByText('Global guide body.')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: /tags/i })).toHaveValue('draft-tag')
  })

  it('closes a document the new filter hides', async () => {
    await openDocument('Ada notes', 'Ada plan')
    await pickBot('Global only')
    expect(screen.queryByText('Ada plan body.')).not.toBeInTheDocument()
  })

  it('keeps a source-less document open under Global only when the library has no source', async () => {
    emptyLibrary = true
    await openDocument(null, 'Loose note')
    await waitFor(() => expect(qc.getQueryState(['knowledge-sources'])?.status).toBe('success'))
    await pickBot('Global only')
    expect(screen.getByText('Loose note body.')).toBeInTheDocument()
  })
})
