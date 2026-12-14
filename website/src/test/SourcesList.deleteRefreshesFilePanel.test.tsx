import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { confirmAction } from './confirmAction'
import SourcesList from '../pages/knowledge/SourcesList'
import * as api from '../pages/knowledge/api'
import type { Source } from '../pages/knowledge/types'
import { KnowledgeToggleIconButton } from '../components/MarkdownPanelHeader'
import { useFileKnowledgeState } from '../components/useMarkdownPanelFileState'

vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: vi.fn() }))

// A file open in a chat's side panel shows whether it is in the knowledge
// library (MarkdownPanelHeader's knowledge toggle). useFileKnowledgeState reads
// that status per file under ['knowledge-config', <path>], and the panel's own
// Remove refreshes it. Removing the same source from the Knowledge page must
// refresh it too.

const FILE = '/work/project/notes/plan.md'
const FILE_SOURCE: Source = {
  id: 'p1', name: 'plan.md', source_type: 'local_file', uri: FILE,
  sync_status: 'active', item_count: 1,
}
const REMOVE_FROM_LIBRARY = /^Remove from Knowledge Library/

let library: Source[] = []

function FilePanelToggle() {
  const state = useFileKnowledgeState(FILE, () => {})
  return <KnowledgeToggleIconButton state={state} />
}

beforeEach(() => {
  library = [FILE_SOURCE]
  vi.mocked(api.knowledgeApi).mockReset()
  vi.mocked(api.knowledgeApi).mockImplementation((async (path: string, opts?: RequestInit) => {
    if (path === '/sources' && !opts?.method) return library
    if (path === '/sources/p1' && opts?.method === 'DELETE') { library = []; return { ok: true } }
    return { ok: true }
  }) as unknown as never)
  // The panel's status read goes through fetch: the config, then the sources
  // whose uri is exactly this file's path, as the gateway filters them.
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://dashboard.invalid')
    if (url.pathname === '/api/knowledge/config') {
      return new Response(JSON.stringify({ enabled: true, supported_formats: ['.md'] }), { status: 200 })
    }
    if (url.pathname === '/api/knowledge/sources' && url.searchParams.has('uri')) {
      const uri = url.searchParams.get('uri')
      const rows = library.filter(s => s.uri === uri).map(s => ({ id: s.id, source_type: s.source_type }))
      return new Response(JSON.stringify(rows), { status: 200 })
    }
    return new Response('{}', { status: 200 })
  }))
})

afterEach(() => { vi.unstubAllGlobals() })

describe('Knowledge page delete and the file panel status', () => {
  it('a source removed on the Knowledge page no longer shows as in the library in an open file panel', async () => {
    // The dashboard's client never marks a read stale on its own
    // (api/queryClient.ts), so only an invalidation refreshes the panel.
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
    })
    render(
      <QueryClientProvider client={queryClient}>
        <FilePanelToggle />
        <SourcesList onIngest={() => {}} uploadNamespace="" setUploadNamespace={() => {}} namespaces={[]} ingestionJobs={[]} />
      </QueryClientProvider>,
    )
    // The file is its own source, so the panel offers Remove.
    await screen.findByLabelText(REMOVE_FROM_LIBRARY)
    await screen.findByText('plan.md')

    fireEvent.click(screen.getByLabelText('Remove source', { selector: 'button' }))
    await confirmAction('Remove source')
    await waitFor(() => expect(screen.queryByText('plan.md')).toBeNull())

    // The file is no longer in the library: the panel offers Add again.
    await waitFor(() => expect(screen.getByLabelText(/^Add to Knowledge Library$/)).toBeInTheDocument())
    expect(screen.queryByLabelText(REMOVE_FROM_LIBRARY)).toBeNull()
  })
})
