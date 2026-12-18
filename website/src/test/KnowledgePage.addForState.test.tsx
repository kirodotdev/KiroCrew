import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * The Add Source form's For value is set once, when a closed form opens, and
 * after that only the person changes it (GPT 6.1 on PR #53649). The real page
 * and the real SourcesList: a failed upload that reopens the form, or a page
 * picker change while the form is open, must not rewrite it; a picker naming
 * a bot that is not listed opens the form at Global.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))
vi.mock('../api/client', async importOriginal => {
  const real = await importOriginal<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, dashboardConfig: vi.fn(() => Promise.resolve({ knowledge_upload_max_mb: 100 })) } }
})

const { default: KnowledgePage } = await import('../pages/knowledge/index')

let ingestFails: number

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/ingest')) {
    if (ingestFails > 0) { ingestFails--; return Promise.reject(new Error('temporary failure')) }
    return Promise.resolve({ job_id: 'j1' })
  }
  if (p.startsWith('/items')) return Promise.resolve({ items: [], total: 0 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: {}, total: 0 })
  if (p === '/stats') return Promise.resolve({ items: 0, entities: 0, relations: 0, sources: 0 })
  if (p === '/config') {
    return Promise.resolve({
      enabled: true, supported_formats: ['.md'], accepts_no_extension: false,
      audience_bots: [{ name: 'ada', label: 'Ada' }, { name: 'bram', label: 'Bram' }],
    })
  }
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  ingestFails = 0
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
  search = window.location.search
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

/** Render the page with ?audience=<picker>, wait for the bot list, open Sources. */
async function renderPage(picker: string) {
  window.history.replaceState(null, '', `${window.location.pathname}${picker ? `?audience=${picker}` : ''}`)
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByRole('tab', { name: /Sources/ }))
  // The bot list has loaded once the page picker offers a bot.
  fireEvent.click(screen.getByRole('combobox', { name: 'Show documents for' }))
  await screen.findByRole('option', { name: 'Ada' })
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('option', { name: 'Ada' })).not.toBeInTheDocument())
}

const forTrigger = () => screen.getByRole('combobox', { name: 'Available to' })

async function pick(combobox: string, label: string) {
  fireEvent.click(screen.getByRole('combobox', { name: combobox }))
  fireEvent.click(await screen.findByRole('option', { name: label }))
}

function dropFile(name: string) {
  const zone = screen.getByText('Drop files or a folder here, or click to choose files').closest('[role="button"]') as HTMLElement
  const f = new File(['x'], name)
  fireEvent.drop(zone, { dataTransfer: { files: [f], items: [{ kind: 'file', getAsFile: () => f, webkitGetAsEntry: () => ({ isDirectory: false, name }) }] } })
}

const ingestUrls = () => mockKnowledgeApi.mock.calls.map(c => String(c[0])).filter(p => p.startsWith('/ingest'))

describe('KnowledgePage — the Add Source For value belongs to the person', () => {
  it('keeps For when a failed upload reopens the form, so the retry goes to the same bot', async () => {
    ingestFails = 1
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')
    dropFile('a.md')
    // The failed upload reopens the form.
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Available to' })).toBeInTheDocument())
    expect(forTrigger()).toHaveTextContent('Ada')
    dropFile('a.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('keeps For when a tab switch remounts the list and the failed upload reopens the form', async () => {
    ingestFails = 1
    await renderPage('ada')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Bram')
    dropFile('d.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Available to' })).toBeInTheDocument())
    // Away and back while the failed row is still listed: SourcesList remounts
    // and reopens its form for that row.
    await userEvent.click(screen.getByRole('tab', { name: /List View/ }))
    await userEvent.click(screen.getByRole('tab', { name: /Sources/ }))
    expect(await screen.findByRole('combobox', { name: 'Available to' })).toHaveTextContent('Bram')
    dropFile('d.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=bram')
  })

  it('keeps For when the page picker changes while the form is open', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')
    await pick('Show documents for', 'Bram')
    expect(within(screen.getByRole('combobox', { name: 'Show documents for' })).getByText('Bram')).toBeInTheDocument()
    expect(forTrigger()).toHaveTextContent('Ada')
    dropFile('b.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).toContain('audience_bot=ada')
  })

  it('opens at Global when the picker names a bot that is not listed', async () => {
    await renderPage('ghost')
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('Global')
    dropFile('c.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).not.toContain('audience_bot')
  })
})
