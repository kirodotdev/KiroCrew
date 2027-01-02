import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { IngestionJob } from '../pages/knowledge/types'

/**
 * The Add Source form's For choice reaches the upload request unchanged,
 * through the page's real upload handler (index.tsx), while the page picker
 * shows a bot. Global is `undefined` from the form, so a handler that falls
 * back to the picker for `undefined` files a Global upload for that bot
 * (review finding on PR #53649).
 *
 * SourcesList is stubbed to fire `onIngest` exactly as its form does (its own
 * For select is pinned in SourcesList.addFor.test.tsx); everything from
 * `onIngest` to the request is the page's own code.
 */
const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args),
}))

vi.mock('../pages/knowledge/SourcesList', () => ({
  default: ({ audience, onIngest, ingestionJobs }: {
    audience: string
    onIngest: (files: File[], bot: string | undefined) => void
    ingestionJobs: IngestionJob[]
  }) => (
    <div>
      <span>picker:{audience}</span>
      <button onClick={() => onIngest([new File(['g'], 'global.md', { type: 'text/markdown' })], undefined)}>stub-upload-global</button>
      <button onClick={() => onIngest([new File(['a'], 'ada.md', { type: 'text/markdown' })], 'ada')}>stub-upload-ada</button>
      <ul>{ingestionJobs.map(j => <li key={j.name}>job:{j.name}:{j.status}</li>)}</ul>
    </div>
  ),
}))

const { default: KnowledgePage } = await import('../pages/knowledge/index')

function api(path: string): Promise<unknown> {
  const p = String(path)
  if (p.startsWith('/ingest')) return Promise.resolve({ job_id: 'j1' })
  if (p.startsWith('/items')) return Promise.resolve({ items: [], total: 0 })
  if (p.startsWith('/source-counts')) return Promise.resolve({ counts: {}, total: 0 })
  if (p === '/stats') return Promise.resolve({ items: 0, entities: 0, relations: 0, sources: 0 })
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
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mockKnowledgeApi.mockImplementation((path: string) => api(path))
  // The page reads its picker from ?audience= once, on mount.
  search = window.location.search
  window.history.replaceState(null, '', `${window.location.pathname}?audience=ada`)
})

afterEach(() => {
  qc.clear()
  window.history.replaceState(null, '', `${window.location.pathname}${search}`)
})

async function uploadFrom(button: string, file: string): Promise<string> {
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}><KnowledgePage /></QueryClientProvider>
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByRole('tab', { name: /Sources/ }))
  expect(await screen.findByText('picker:ada')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: button }))
  expect(await screen.findByText(`job:${file}:done`)).toBeInTheDocument()
  const ingests = mockKnowledgeApi.mock.calls.filter(c => String(c[0]).startsWith('/ingest'))
  expect(ingests).toHaveLength(1)
  return String(ingests[0][0])
}

describe('KnowledgePage — the upload goes to whom the form chose', () => {
  it('uploads a Global choice as Global while the picker shows a bot', async () => {
    const url = await uploadFrom('stub-upload-global', 'global.md')
    expect(url).not.toContain('audience_bot')
  })

  it('uploads a bot choice for that bot', async () => {
    const url = await uploadFrom('stub-upload-ada', 'ada.md')
    expect(url).toContain('audience_bot=ada')
  })
})
