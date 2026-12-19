import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * While a write on the open document is in flight (archive, unarchive, delete,
 * or the tag save itself), the tag field takes no new text, so the write's
 * answer, which may close the field or the view, never drops a draft (GPT on
 * PR #53649). The real page and detail view; only the API is stubbed, and each
 * write waits on a promise the test settles.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../api/client', async importOriginal => {
  const real = await importOriginal<typeof import('../api/client')>()
  return { ...real, api: { ...real.api,
    dashboardConfig: vi.fn(() => Promise.resolve({ knowledge_upload_max_mb: 100 })),
    vectorEmbeddingStatus: vi.fn(() => Promise.resolve({ server_healthy: true })),
  } }
})
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({ default: () => <div>stub-graph</div> }))

const { default: KnowledgePage } = await import('../pages/knowledge/index')

const SOURCES = [{ id: 'g1', name: 'Team docs', source_type: 'folder', uri: '/docs', audience: null, audience_bot: null }]
let doc: Record<string, unknown>
let settle: { resolve: (v: unknown) => void; reject: (e: Error) => void } | null

function api(path: string, init?: { method?: string }): Promise<unknown> {
  const p = String(path)
  if (init?.method === 'PATCH' || init?.method === 'DELETE') {
    return new Promise((resolve, reject) => { settle = { resolve, reject } })
  }
  if (p.includes('/related')) return Promise.resolve([])
  if (p.startsWith('/items/g-doc')) return Promise.resolve(doc)
  if (p.startsWith('/items')) return Promise.resolve({ items: [doc], total: 1 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { g1: 1 }, total: 1 })
  if (p === '/sources') return Promise.resolve(SOURCES)
  if (p === '/stats') return Promise.resolve({ items: 1, entities: 0, relations: 0, sources: 1 })
  if (p === '/embedding/status') return Promise.resolve({ enabled: true, available: true, model: 'm', total_items: 1, embedded_items: 1 })
  if (p === '/config') return Promise.resolve({ enabled: true, supported_formats: ['.md'], audience_bots: [] })
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  settle = null
  doc = {
    id: 'g-doc', title: 'Global guide', item_type: 'document', status: 'active', source_id: 'g1', tags: '[]',
    content: 'Global guide body.', created_at: '2026-01-01', updated_at: '2026-01-01',
    source_locations: [{ item_id: 'g-doc', source_id: 'g1' }], entities: [],
  }
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string, init?: { method?: string }) => api(path, init))
  search = window.location.search
  window.history.replaceState(null, '', window.location.pathname)
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

async function openDocument() {
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByText('Global guide'))
  await screen.findByText('Global guide body.')
}

const tagField = () => screen.queryByRole('textbox', { name: /tags/i })
const editButton = () => screen.getByRole('button', { name: 'edit' })
const writeStarted = () => waitFor(() => expect(settle).not.toBeNull())

/** With the field open and clean, start a write; typing then changes nothing. */
async function typingIsHeldDuring(startWrite: () => Promise<void>) {
  await userEvent.click(editButton())
  await startWrite()
  await writeStarted()
  await userEvent.type(tagField()!, 'late-tag')
  expect(tagField()).toHaveValue('')
  expect(tagField()).toHaveAttribute('readonly')
}

describe('KnowledgePage — the tag field during a write on the open document', () => {
  it('takes no text while an archive is in flight, and takes it again when the archive fails', async () => {
    await openDocument()
    await typingIsHeldDuring(() => userEvent.click(screen.getByRole('button', { name: /^Archive/ })))
    settle!.reject(new Error('store down'))
    await waitFor(() => expect(tagField()).not.toHaveAttribute('readonly'))
    await userEvent.type(tagField()!, 'kept')
    expect(tagField()).toHaveValue('kept')
  })

  it('takes no text while an unarchive is in flight, and closes the view on success with no draft', async () => {
    doc = { ...doc, status: 'archived' }
    await openDocument()
    await typingIsHeldDuring(() => userEvent.click(screen.getByRole('button', { name: /Unarchive/ })))
    settle!.resolve({})
    await waitFor(() => expect(screen.queryByText('Global guide body.')).not.toBeInTheDocument())
  })

  it('takes no text while a delete is in flight', async () => {
    await openDocument()
    await typingIsHeldDuring(async () => {
      await userEvent.click(screen.getByRole('button', { name: /^Delete/ }))
      await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /^Delete/ }))
    })
  })

  it('does not open the field while an archive is in flight', async () => {
    await openDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Archive/ }))
    await writeStarted()
    await userEvent.click(editButton())
    expect(tagField()).not.toBeInTheDocument()
  })

  it('takes no text while the tag save is in flight, and keeps the draft when the save fails', async () => {
    await openDocument()
    await userEvent.click(editButton())
    await userEvent.type(tagField()!, 'draft-tag')
    await userEvent.click(screen.getByRole('button', { name: 'save' }))
    await writeStarted()
    await userEvent.type(tagField()!, '-more')
    expect(tagField()).toHaveValue('draft-tag')
    settle!.reject(new Error('store down'))
    await waitFor(() => expect(tagField()).not.toHaveAttribute('readonly'))
    expect(tagField()).toHaveValue('draft-tag')
  })

  it('keeps the field open through Escape and Cancel while the tag save is in flight', async () => {
    await openDocument()
    await userEvent.click(editButton())
    await userEvent.type(tagField()!, 'draft-tag')
    await userEvent.click(screen.getByRole('button', { name: 'save' }))
    await writeStarted()
    await userEvent.type(tagField()!, '{Escape}')
    await userEvent.click(screen.getByRole('button', { name: 'cancel' }))
    // Still the same field, still held: no reopened field for the save's answer to close.
    expect(tagField()).toHaveValue('draft-tag')
    expect(tagField()).toHaveAttribute('readonly')
    settle!.reject(new Error('store down'))
    await waitFor(() => expect(tagField()).not.toHaveAttribute('readonly'))
    expect(tagField()).toHaveValue('draft-tag')
  })
})
