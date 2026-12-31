import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * An unsaved tag draft in the open document is never dropped without asking
 * (GPT on PR #53649): no notice offers the chat hand-off while it is held, and
 * every exit that leaves the document asks first. The real page and detail
 * view; only the API and the markdown body are stubbed.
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
    knowledgeEmbeddingGenerate: vi.fn(() => Promise.reject(new Error('embedder down'))),
  } }
})
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <div>{content}</div> }))
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({ default: () => <div>stub-graph</div> }))

const { default: KnowledgePage } = await import('../pages/knowledge/index')

const SOURCES = [{ id: 'g1', name: 'Team docs', source_type: 'folder', uri: '/docs', audience: null, audience_bot: null }]
const DOC = {
  id: 'g-doc', title: 'Global guide', item_type: 'document', status: 'active', source_id: 'g1', tags: '[]',
  content: 'Global guide body.', created_at: '2026-01-01', updated_at: '2026-01-01',
  source_locations: [{ item_id: 'g-doc', source_id: 'g1' }],
  entities: [{ id: 'e1', name: 'Ledger', entity_type: 'concept' }],
}

function api(path: string, init?: { method?: string }): Promise<unknown> {
  const p = String(path)
  if (init?.method === 'PATCH') return Promise.reject(new Error('store down'))
  if (p.includes('/related')) return Promise.resolve([])
  if (p.startsWith('/items/g-doc')) return Promise.resolve(DOC)
  if (p.startsWith('/items')) return Promise.resolve({ items: [DOC], total: 1 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: { g1: 1 }, total: 1 })
  if (p === '/sources') return Promise.resolve(SOURCES)
  if (p === '/stats') return Promise.resolve({ items: 1, entities: 0, relations: 0, sources: 1 })
  // An item still needs embedding, so the banner offers Generate now.
  if (p === '/embedding/status') return Promise.resolve({ enabled: true, available: true, model: 'm', total_items: 1, embedded_items: 0 })
  if (p === '/config') return Promise.resolve({ enabled: true, supported_formats: ['.md'], audience_bots: [{ name: 'ada', label: 'Ada' }] })
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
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
  // The only source opens on its own.
  await userEvent.click(await screen.findByText('Global guide'))
  await screen.findByText('Global guide body.')
}

const tagField = () => screen.queryByRole('textbox', { name: /tags/i })
async function typeTagDraft() {
  await userEvent.click(screen.getByRole('button', { name: 'edit' }))
  await userEvent.type(tagField()!, 'draft-tag')
}
const backButton = () => screen.getByRole('button', { name: /Back to list/i })

describe('KnowledgePage — an unsaved tag draft in the open document', () => {
  it('turns off every chat hand-off while the draft is held', async () => {
    await openDocument()
    await userEvent.click(await screen.findByText('Generate now'))
    const generateAsk = () => within(screen.getByTestId('knowledge-embedding-generate-error')).queryByRole('button', { name: /Ask the agent/ })
    await waitFor(() => expect(generateAsk()).toBeInTheDocument())
    // A failed archive of the still-clean document: its notice offers the hand-off too.
    await userEvent.click(screen.getByRole('button', { name: /Archive/ }))
    const actionAsk = () => screen.queryAllByRole('button', { name: /Ask the agent/ }).length
    await waitFor(() => expect(actionAsk()).toBe(2))
    await typeTagDraft()
    await waitFor(() => expect(generateAsk()).not.toBeInTheDocument())
    expect(actionAsk()).toBe(0)
  })

  it('asks before an exit leaves the document, and Cancel keeps the document and the draft', async () => {
    await openDocument()
    await typeTagDraft()
    for (const leave of [() => userEvent.click(backButton()), () => userEvent.click(screen.getByRole('tab', { name: /Graph/ }))]) {
      await leave()
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
      await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(screen.getByText('Global guide body.')).toBeInTheDocument()
      expect(tagField()).toHaveValue('draft-tag')
    }
  })

  it('asks before a Bot filter that hides the document, and Cancel keeps the filter, the document and the draft', async () => {
    await openDocument()
    await typeTagDraft()
    const trigger = screen.getByRole('combobox', { name: 'Bot' })
    const before = trigger.textContent
    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Ada' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByRole('combobox', { name: 'Bot' }).textContent).toBe(before)
    expect(screen.getByText('Global guide body.')).toBeInTheDocument()
    expect(tagField()).toHaveValue('draft-tag')
  })

  it('asks before an entity click opens the Graph, and Cancel keeps the document and the draft', async () => {
    await openDocument()
    await typeTagDraft()
    await userEvent.click(screen.getByText('concept').closest('[role="button"], button') as HTMLElement)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.queryByText('stub-graph')).not.toBeInTheDocument()
    expect(screen.getByText('Global guide body.')).toBeInTheDocument()
    expect(tagField()).toHaveValue('draft-tag')
  })

  it('leaves once the person confirms the discard', async () => {
    await openDocument()
    await typeTagDraft()
    await userEvent.click(backButton())
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard' }))
    await waitFor(() => expect(screen.queryByText('Global guide body.')).not.toBeInTheDocument())
    expect(tagField()).not.toBeInTheDocument()
  })

  it('leaves a clean document without asking', async () => {
    await openDocument()
    await userEvent.click(backButton())
    await waitFor(() => expect(screen.queryByText('Global guide body.')).not.toBeInTheDocument())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
