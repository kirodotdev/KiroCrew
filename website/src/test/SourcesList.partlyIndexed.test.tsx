import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import SourcesList, { FolderProgress } from '../pages/knowledge/SourcesList'
import * as api from '../pages/knowledge/api'
import type { Source, SourceFilesResponse } from '../pages/knowledge/types'

vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: vi.fn() }))

// A document whose end did not fit in the library says up to where it is searchable.

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
)

function renderWith(partial: Source['partial']) {
  const sources: Source[] = [{
    id: 's1', name: 'contract.md', source_type: 'local_file', uri: '/tmp/contract.md', item_count: 50,
    sync_status: 'synced', partial,
  }]
  vi.mocked(api.knowledgeApi).mockImplementation(async (path: string) =>
    (path === '/sources' ? sources : {}) as unknown as never)
  return render(
    <SourcesList onIngest={() => {}} uploadNamespace="" setUploadNamespace={() => {}} namespaces={[]} ingestionJobs={[]} />,
    { wrapper },
  )
}

beforeEach(() => {
  queryClient.clear()
  vi.mocked(api.knowledgeApi).mockReset()
})

describe('SourcesList — a partly indexed source', () => {
  it.each([
    [{ documents: 1, indexed_lines: 1599, document_lines: 12900 }, 'Partly indexed: searchable up to line 1,599 of 12,900'],
    [{ documents: 1, indexed_lines: 0, document_lines: 1 }, 'Partly indexed: only the start is searchable'],
    [{ documents: 2 }, 'Partly indexed documents: 2'],
  ])('says how much of it is searchable: %o', async (partial, text) => {
    renderWith(partial)
    const badge = await screen.findByTestId('source-partly-indexed')
    expect(badge.textContent).toBe(text)
    // A Badge that wraps, so the long label fits a phone.
    expect(badge).toHaveClass('bg-warn-subtle', 'whitespace-normal')
  })

  it('says nothing on a source stored whole', async () => {
    renderWith(null)
    await screen.findByText('contract.md')
    expect(screen.queryByTestId('source-partly-indexed')).toBeNull()
  })

  it('names the partly indexed file inside a folder', async () => {
    const files: SourceFilesResponse = {
      files: [
        { file_path: '/kb/long.md', status: 'done', mtime: 0, item_count: 50, indexed_lines: 1599, document_lines: 12900 },
        { file_path: '/kb/short.md', status: 'done', mtime: 0, item_count: 1 },
      ],
      total: 2, done: 2, failed: 0, skipped: 0,
    }
    vi.mocked(api.knowledgeApi).mockResolvedValue(files as unknown as never)
    render(<FolderProgress sourceId="s1" />, { wrapper })
    const line = await screen.findByText('Partly indexed: searchable up to line 1,599 of 12,900')
    expect(line.parentElement?.textContent).toContain('long.md')
    expect(screen.getAllByText(/Partly indexed/)).toHaveLength(1)
  })
})
