/**
 * Isolated capture entry for the Knowledge detail view of one markdown chunk whose
 * tags are stored the way the store writes them: a JSON array string
 * ('["content_type:markdown"]', item_rows.py json.dumps).
 *
 * WHY ISOLATED: the full SPA needs a live gateway and a dashboard credential to open
 * a knowledge item. This mounts the REAL DetailView against the real stylesheet,
 * theme tokens and i18n catalog, with the item seeded into the same
 * ['knowledge-item', id] query key the view reads, so nothing touches the network.
 *
 * One harness shoots both frames: a build that reads the JSON tag string renders the
 * content as markdown; a build that only splits on commas shows it as raw text.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import DetailView from '../src/pages/knowledge/DetailView'
import type { KnowledgeItem } from '../src/pages/knowledge/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'

document.documentElement.dataset.theme = theme
document.documentElement.classList.toggle('dark', theme === 'dark')

const ITEM_ID = 'chunk-53244'
const ITEM: KnowledgeItem = {
  id: ITEM_ID,
  title: 'docs/release.md (chunk 1)',
  item_type: 'document',
  status: 'active',
  tags: '["content_type:markdown"]',
  summary: 'How a release is cut.',
  source_locations: [
    { item_id: ITEM_ID, source_id: 'src-docs', source_name: 'kb-docs', file_path: '/workspace/kb-docs/release.pdf', chunk_range: '1-1' },
    { item_id: ITEM_ID, source_id: 'src-artifacts', source_name: 'Artifacts', artifact_name: 'Q1/Q2 forecast', section_title: 'Checklist', chunk_range: '4-9' },
    { item_id: ITEM_ID, source_id: 'src-removed', section_title: 'Overview', chunk_range: '1-3' },
  ],
  content: [
    '## Release checklist',
    '',
    '- Cut the release branch',
    '- Run `make release` from the repo root',
    '- Post the notes to the channel',
  ].join('\n'),
  created_at: '2026-12-14T10:00:00Z',
  updated_at: '2026-12-14T10:00:00Z',
}

// staleTime Infinity + refetchOnMount false: there is no gateway to answer a refetch,
// and a failed one would replace the seeded item with the error card.
const qc = new QueryClient({
  defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false } },
})
qc.setQueryData(['knowledge-item', ITEM_ID], ITEM)

await initI18n()

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <div data-capture-root className="bg-bg text-text min-h-screen p-8">
          <div className="max-w-[900px]">
            <DetailView itemId={ITEM_ID} onBack={() => {}} />
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
