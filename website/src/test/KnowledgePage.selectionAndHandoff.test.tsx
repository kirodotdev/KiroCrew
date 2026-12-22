import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * Two page-level fixes on PR #53649.
 *
 * - A document opened from the Graph shows its detail even when the picked
 *   bot has no documents of its own: the empty-library onboarding must not
 *   replace it (GPT 6.1).
 * - The bot-list failure notice offers no hand-off while the Add Source form
 *   is open: "Ask the agent" leaves the page and drops the unsaved form
 *   (Opus 5.5). The real SourcesList, so the form state is the real one.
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
vi.mock('../pages/knowledge/DetailView', () => ({
  default: ({ itemId }: { itemId: string }) => <div data-testid="stub-detail">detail {itemId}</div>,
}))
// The graph lists a picked entity's documents itself, so the stub stands in
// for that list with the one document a click opens.
vi.mock('../pages/knowledge/KnowledgeGraph', () => ({
  default: ({ selectedEntity, onSelectEntity, onOpenItem }: {
    selectedEntity: string | null
    onSelectEntity: (name: string) => void
    onOpenItem?: (id: string) => void
  }) => (
    <>
      <button onClick={() => onSelectEntity('Ledger')}>stub-graph-pick</button>
      {selectedEntity && <button onClick={() => onOpenItem?.('g1')}>Global handbook</button>}
    </>
  ),
}))

// The Graph tab loads KnowledgeGraph through React.lazy. Load the mocked
// module here first, so the lazy import resolves from the module cache and
// the Graph queries do not race a module load.
await import('../pages/knowledge/KnowledgeGraph')
const { default: KnowledgePage } = await import('../pages/knowledge/index')

let configFails: boolean
// Items that still need embedding, so the banner offers Generate now.
let unembedded: boolean

function api(path: string): Promise<unknown> {
  const p = String(path)
  // The picked bot has no documents of its own.
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: {}, total: 0 })
  if (p.startsWith('/items')) return Promise.resolve({ items: [], total: 0 })
  if (p === '/stats') return Promise.resolve({ items: 1, entities: 1, relations: 0, sources: 1 })
  if (p === '/embedding/status') {
    return Promise.resolve({ enabled: true, available: true, model: 'm', total_items: unembedded ? 1 : 0, embedded_items: 0 })
  }
  if (p.startsWith('/entities/by-name/')) return Promise.resolve([{ id: 'g1', title: 'Global handbook' }])
  if (p === '/config') {
    if (configFails) return Promise.reject(new Error('config down'))
    return Promise.resolve({ enabled: true, supported_formats: ['.md'], audience_bots: [{ name: 'ada', label: 'Ada' }] })
  }
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  configFails = false
  unembedded = false
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
  search = window.location.search
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

function renderPage(picker: string) {
  window.history.replaceState(null, '', `${window.location.pathname}${picker ? `?audience=${picker}` : ''}`)
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('KnowledgePage — a document opened from the Graph', () => {
  it('shows its detail, not the onboarding, when the picked bot has no documents', async () => {
    renderPage('ada')
    expect(await screen.findByTestId('knowledge-onboarding')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: /Graph/ }))
    await userEvent.click(await screen.findByText('stub-graph-pick'))
    await userEvent.click(await screen.findByText('Global handbook'))
    expect(await screen.findByTestId('stub-detail')).toHaveTextContent('detail g1')
    expect(screen.queryByTestId('knowledge-onboarding')).not.toBeInTheDocument()
  })
})

describe('KnowledgePage — the bot-list failure notice', () => {
  const askAgent = () => within(screen.getByTestId('knowledge-audience-bots-error')).queryByRole('button', { name: /Ask the agent/ })

  it('offers no hand-off while the Add Source form is open', async () => {
    configFails = true
    renderPage('')
    await userEvent.click(await screen.findByRole('tab', { name: /Sources/ }))
    await waitFor(() => expect(screen.getByTestId('knowledge-audience-bots-error')).toBeInTheDocument())
    expect(askAgent()).toBeInTheDocument()
    await userEvent.click(await screen.findByText('+ Add Source'))
    await waitFor(() => expect(askAgent()).not.toBeInTheDocument())
    // Leaving the tab drops the form, so the hand-off comes back on List.
    await userEvent.click(screen.getByRole('tab', { name: /List/ }))
    await waitFor(() => expect(askAgent()).toBeInTheDocument())
  })

  it('the Generate-now failure notice offers no hand-off while the Add Source form is open', async () => {
    unembedded = true
    renderPage('')
    await userEvent.click(await screen.findByRole('tab', { name: /Sources/ }))
    await userEvent.click(await screen.findByText('Generate now'))
    const generateAsk = () => within(screen.getByTestId('knowledge-embedding-generate-error')).queryByRole('button', { name: /Ask the agent/ })
    await waitFor(() => expect(generateAsk()).toBeInTheDocument())
    await userEvent.click(await screen.findByText('+ Add Source'))
    await waitFor(() => expect(generateAsk()).not.toBeInTheDocument())
  })
})
