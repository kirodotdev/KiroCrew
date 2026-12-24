import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

/**
 * The Add Source form's For value is set only when a closed form opens, and
 * after that only the person changes it (GPT 6.1 on PR #53649). The real page
 * and the real SourcesList: a form the person opens starts from the page
 * picker; only a failure that reopens a closed form takes that upload's
 * choice; a failure or a page picker change while the form is open must not
 * rewrite it; a picker naming
 * a bot that no list holds keeps that name, so the For value never depends on
 * when the bot list arrives; the server refuses a name that is no bot at save
 * and the form shows that refusal.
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
// While set, /config (the bot list) stays pending until it is resolved.
let configGate: Promise<void> | null
const REFUSAL = 'ghost cannot have its own documents. Pick another bot, or Global.'

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/ingest') && p.includes('audience_bot=ghost')) {
    // What `knowledgeApi` throws for the server's 400 `invalid_audience`.
    return Promise.reject(Object.assign(new Error(REFUSAL), { code: 'invalid_audience' }))
  }
  if (p.startsWith('/ingest')) {
    if (ingestFails > 0) { ingestFails--; return Promise.reject(new Error('temporary failure')) }
    return Promise.resolve({ job_id: 'j1' })
  }
  if (p.startsWith('/items')) return Promise.resolve({ items: [], total: 0 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: {}, total: 0 })
  if (p === '/stats') return Promise.resolve({ items: 0, entities: 0, relations: 0, sources: 0 })
  if (p === '/config') {
    const config = {
      enabled: true, supported_formats: ['.md'], accepts_no_extension: false,
      audience_bots: [{ name: 'ada', label: 'Ada' }, { name: 'bram', label: 'Bram' }],
    }
    return configGate ? configGate.then(() => config) : Promise.resolve(config)
  }
  return Promise.resolve([])
}

let qc: QueryClient
let search: string

beforeEach(() => {
  vi.clearAllMocks()
  ingestFails = 0
  configGate = null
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
  fireEvent.click(screen.getByRole('combobox', { name: 'Bot' }))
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

/** Close the form the way a person does: the web page form's Cancel. */
function closeForm() {
  fireEvent.click(screen.getByRole('radio', { name: 'Web Page' }))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(screen.queryByRole('combobox', { name: 'Available to' })).not.toBeInTheDocument()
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

  it('keeps the bot chosen in the reopened form when an earlier Global upload fails', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    let failUpload!: (error: Error) => void
    const pending = new Promise<void>((_, reject) => { failUpload = reject })
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/ingest') ? pending : api(path))
    dropFile('first.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).not.toContain('audience_bot=')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')

    mockKnowledgeApi.mockImplementation(api)
    failUpload(new Error('Upload interrupted'))
    await screen.findByText('Upload interrupted')
    await waitFor(() => expect(forTrigger()).toHaveTextContent('Ada'))
    dropFile('next.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('keeps the page picker default in the reopened form when an earlier Global upload fails', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    let failUpload!: (error: Error) => void
    const pending = new Promise<void>((_, reject) => { failUpload = reject })
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/ingest') ? pending : api(path))
    dropFile('first.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).not.toContain('audience_bot=')
    // The person picks a bot on the page; the new form starts there.
    await pick('Bot', 'Ada')
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('Ada')

    mockKnowledgeApi.mockImplementation(api)
    failUpload(new Error('Upload interrupted'))
    await screen.findByText('Upload interrupted')
    expect(forTrigger()).toHaveTextContent('Ada')
    dropFile('next.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('restores the failed upload\'s bot when the failure reopens a form the person closed', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')
    let failUpload!: (error: Error) => void
    const pending = new Promise<void>((_, reject) => { failUpload = reject })
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/ingest') ? pending : api(path))
    dropFile('private.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    // Opened again (Global, from the page picker) and closed before the failure.
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('Global')
    closeForm()

    mockKnowledgeApi.mockImplementation(api)
    failUpload(new Error('Upload interrupted'))
    // The form comes back on the kind the person left it on (Web Page).
    expect(await screen.findByRole('combobox', { name: 'Available to' })).toHaveTextContent('Ada')
    fireEvent.click(screen.getByRole('radio', { name: 'Files and folders' }))
    expect(screen.getByText('Upload interrupted')).toBeInTheDocument()
    dropFile('private.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('starts a form the person reopens from the page picker, even while a failed Global upload is listed', async () => {
    ingestFails = 1
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    dropFile('a.md')
    // The failed Global upload reopens the form; the person closes it.
    await screen.findByText('temporary failure')
    expect(forTrigger()).toHaveTextContent('Global')
    closeForm()
    await pick('Bot', 'Ada')
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('Ada')
    fireEvent.click(screen.getByRole('radio', { name: 'Files and folders' }))
    // The failed row is still listed in the form.
    expect(screen.getByText('temporary failure')).toBeInTheDocument()
    dropFile('b.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('restores the failed upload\'s bot when a tab switch closed the reopened form before the failure', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')
    let failUpload!: (error: Error) => void
    const pending = new Promise<void>((_, reject) => { failUpload = reject })
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/ingest') ? pending : api(path))
    dropFile('private.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('Global')
    // No failure is listed yet, so the remounted list shows the form closed.
    await userEvent.click(screen.getByRole('tab', { name: /List View/ }))
    await userEvent.click(screen.getByRole('tab', { name: /Sources/ }))
    await screen.findByText('+ Add Source')
    expect(screen.queryByRole('combobox', { name: 'Available to' })).not.toBeInTheDocument()

    mockKnowledgeApi.mockImplementation(api)
    failUpload(new Error('Upload interrupted'))
    await screen.findByText('Upload interrupted')
    expect(forTrigger()).toHaveTextContent('Ada')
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

  it('keeps the bot chosen after an upload failure across a tab switch', async () => {
    ingestFails = 1
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    dropFile('first.md')
    await screen.findByText('temporary failure')
    await pick('Available to', 'Ada')
    await userEvent.click(screen.getByRole('tab', { name: /List View/ }))
    await userEvent.click(screen.getByRole('tab', { name: /Sources/ }))
    await screen.findByText('temporary failure')
    await waitFor(() => expect(forTrigger()).toHaveTextContent('Ada'))
    dropFile('next.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })

  it('keeps For when the page picker changes while the form is open', async () => {
    await renderPage('')
    fireEvent.click(screen.getByText('+ Add Source'))
    await pick('Available to', 'Ada')
    await pick('Bot', 'Bram')
    expect(within(screen.getByRole('combobox', { name: 'Bot' })).getByText('Bram')).toBeInTheDocument()
    expect(forTrigger()).toHaveTextContent('Ada')
    dropFile('b.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).toContain('audience_bot=ada')
  })

  it('takes For from the picker before the bot list loads, and the upload saves for that bot', async () => {
    let release!: () => void
    configGate = new Promise<void>(r => { release = r })
    window.history.replaceState(null, '', `${window.location.pathname}?audience=ada`)
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
      </MemoryRouter>,
    )
    await userEvent.click(await screen.findByRole('tab', { name: /Sources/ }))
    fireEvent.click(await screen.findByText('+ Add Source'))
    // The list has not answered: the choice is the picker's bot, by its name.
    expect(forTrigger()).toHaveTextContent('ada')
    release()
    // Once the list answers, the same choice shows its label.
    await waitFor(() => expect(forTrigger()).toHaveTextContent('Ada'))
    dropFile('e.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).toContain('audience_bot=ada')
  })

  it('keeps a picker name that is no bot, and shows the server refusal in the open form', async () => {
    await renderPage('ghost')
    fireEvent.click(screen.getByText('+ Add Source'))
    expect(forTrigger()).toHaveTextContent('ghost')
    dropFile('c.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(1))
    expect(ingestUrls()[0]).toContain('audience_bot=ghost')
    // The refused upload's row says why, inside the form, which stays open
    // with the person's choice so they can pick another and drop again.
    expect(await screen.findByText(REFUSAL)).toBeInTheDocument()
    expect(forTrigger()).toHaveTextContent('ghost')
    await pick('Available to', 'Ada')
    dropFile('c.md')
    await waitFor(() => expect(ingestUrls()).toHaveLength(2))
    expect(ingestUrls()[1]).toContain('audience_bot=ada')
  })
})
