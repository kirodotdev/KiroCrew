// The Add Source form picks whom a new source is for with its own "For" choice,
// which starts from the page's "Show documents for" picker. The picker alone
// no longer decides it (UX review on #53649).
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import SourcesList from '../pages/knowledge/SourcesList'
import * as api from '../pages/knowledge/api'
import { api as clientApi } from '../api/client'

vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: vi.fn() }))
vi.mock('../api/client', () => ({ api: { dashboardConfig: vi.fn() } }))

const BOTS = [{ name: 'ada', label: 'Ada' }, { name: 'bram', label: 'Bram' }]

async function openAdd(audience: string) {
  const onIngest = vi.fn()
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <SourcesList audience={audience} audienceBots={BOTS} onIngest={onIngest} uploadNamespace="default"
        setUploadNamespace={() => {}} namespaces={[]} ingestionJobs={[]} supportedFormatsDisplay=".md" acceptsNoExtension />
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByText('+ Add Source'))
  return { onIngest }
}

const forTrigger = () => screen.getByRole('combobox', { name: 'Available to' })

async function pickFor(label: string) {
  fireEvent.click(forTrigger())
  fireEvent.click(await screen.findByRole('option', { name: label }))
}

async function addFolder(path: string) {
  fireEvent.click(screen.getByRole('button', { name: /Add folder by path/ }))
  fireEvent.change(screen.getByLabelText('Folder path'), { target: { value: path } })
  fireEvent.click(screen.getByText('Add Folder'))
  let body: Record<string, unknown> = {}
  await waitFor(() => {
    const post = vi.mocked(api.knowledgeApi).mock.calls.find(([p, i]) => p === '/sources' && i?.method === 'POST')
    expect(post).toBeTruthy()
    body = JSON.parse(String(post![1]!.body))
  })
  return body
}

beforeEach(() => {
  vi.mocked(api.knowledgeApi).mockReset()
  vi.mocked(api.knowledgeApi).mockImplementation(((path: string, init?: RequestInit) => {
    if (path === '/sources' && init?.method === 'POST') return Promise.resolve({ id: 's1', status: 'pending_confirmation', file_count: 1 })
    if (path === '/sources') return Promise.resolve([])
    return Promise.resolve({ ok: true })
  }) as never)
  vi.mocked(clientApi.dashboardConfig).mockReset()
  vi.mocked(clientApi.dashboardConfig).mockResolvedValue({ knowledge_upload_max_mb: 100 })
})

describe('Add Source — its own For choice', () => {
  it('starts from the page picker and saves for that bot', async () => {
    await openAdd('ada')
    expect(forTrigger()).toHaveTextContent('Ada')
    const body = await addFolder('/home/u/ada')
    expect(body.audience_bot).toBe('ada')
  })

  it('saves for the bot picked in the form, not the page picker', async () => {
    await openAdd('ada')
    await pickFor('Bram')
    const body = await addFolder('/home/u/bram')
    expect(body.audience_bot).toBe('bram')
  })

  it('saves a Global source with no bot when Global is picked', async () => {
    await openAdd('ada')
    await pickFor('Global (every bot)')
    const body = await addFolder('/home/u/all')
    expect(body).not.toHaveProperty('audience_bot')
  })

  it('starts at Global when the page shows every source', async () => {
    await openAdd('')
    expect(forTrigger()).toHaveTextContent('Global')
  })

  it('uploads dropped files for the bot picked in the form', async () => {
    const { onIngest } = await openAdd('')
    await pickFor('Ada')
    const zone = screen.getByText('Drop files or a folder here, or click to choose files').closest('[role="button"]') as HTMLElement
    const f = new File(['x'], 'a.md')
    fireEvent.drop(zone, { dataTransfer: { files: [f], items: [{ kind: 'file', getAsFile: () => f, webkitGetAsEntry: () => ({ isDirectory: false, name: 'a.md' }) }] } })
    await waitFor(() => expect(onIngest).toHaveBeenCalledWith([f], 'ada'))
  })
})
