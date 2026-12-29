/**
 * Isolated capture entry for the Knowledge List View: one artifacts source,
 * opened, holding a card with a title longer than a phone screen and a card
 * stored with no tags ("[]"). Mounts the REAL KnowledgePage (embedded, as the
 * Capabilities pane hosts it) against the real stylesheet, theme tokens and
 * i18n catalog. Every /api read is answered by the shoot script's route stub
 * (shoot-knowledge-list-phone.mjs), so no gateway or token is involved.
 *
 * ?scene=partly-indexed mounts the Sources tab's real list instead, over two
 * sources whose documents did not fit whole, and answers its own /api reads.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import KnowledgePage from '../src/pages/knowledge'
import SourcesList from '../src/pages/knowledge/SourcesList'
import type { Source, SourceFilesResponse } from '../src/pages/knowledge/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const partlyIndexed = params.get('scene') === 'partly-indexed'
if (partlyIndexed) {
  const sources: Source[] = [
    { id: 's1', name: 'contract.md', source_type: 'local_file', uri: '/workspace/project/contract.md', sync_status: 'synced',
      item_count: 50, partial: { documents: 1, indexed_lines: 1599, document_lines: 12900 } },
    { id: 's2', name: 'handbook', source_type: 'local_folder', uri: '/workspace/project/handbook', sync_status: 'synced',
      item_count: 214, partial: { documents: 2 } },
    { id: 's3', name: 'notes.md', source_type: 'local_file', uri: '/workspace/project/notes.md', sync_status: 'synced',
      item_count: 3, partial: null },
  ]
  const realFetch = window.fetch.bind(window)
  window.fetch = (input, init) => {
    const url = String(input instanceof Request ? input.url : input)
    if (!url.includes('/api/')) return realFetch(input, init)
    const path = new URL(url, location.href).pathname
    const files: SourceFilesResponse = {
      files: ['guide.md', 'policy.md'].map(name => ({
        file_path: `/workspace/project/handbook/${name}`, status: 'done', mtime: 0, item_count: 50, indexed_lines: 1599, document_lines: 12900,
      })),
      total: 2, done: 2, failed: 0, skipped: 0,
    }
    return Promise.resolve(Response.json(
      path === '/api/knowledge/sources' ? sources : path.endsWith('/files') ? files : {},
    ))
  }
}

await initI18n('en')

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div className="bg-bg text-text h-screen">
          {partlyIndexed
            ? <SourcesList onIngest={() => {}} uploadNamespace="" setUploadNamespace={() => {}} namespaces={[]} ingestionJobs={[]} />
            : <KnowledgePage embedded />}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
