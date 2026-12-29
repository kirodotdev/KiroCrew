/**
 * Capture: the real Embedding Model card while the memory of three Bots waits, two of
 * them with one display name. Its two answers come from here, as no gateway runs.
 * ?theme=dark|light, and ?many for twelve more.
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import EmbeddingModelCard from '../src/pages/overview/EmbeddingModelCard'
import { MemoryStoreOpenContext } from '../src/pages/overview/memoryPage/MemoryCopyTo'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const BOTS: Record<string, string> = { rita: 'Rita', 'rita-2': 'Rita', 'release-notes': 'Release notes for the desktop app' }
if (params.has('many')) for (let n = 1; n <= 12; n++) BOTS['helper-' + n] = 'Helper ' + n
const ANSWERS: Record<string, unknown> = {
  '/api/memory/embedding-status': {
    provider: 'ollama', setup_step: 'done', model_available: true, model_active: true, model_source: 'default', model_id: 'qwen3-embedding:0.6b', model_dim: 1024,
    reembed: { step: 'deferred' },
    repair: { generation: 'again', deferred_stores: Object.keys(BOTS).length, deferred_names: Object.keys(BOTS).map(bot => `member-${bot}`) },
  },
  '/api/memory/stores': {
    active: 'default',
    stores: Object.entries(BOTS).map(([bot, name]) => ({ name: `member-${bot}`, is_default: false, memory_version: 2, owner_member: bot, owner_display_name: name })),
  },
}
globalThis.fetch = async input => {
  const { pathname } = new URL(input instanceof Request ? input.url : input, location.href)
  return new Response(JSON.stringify(ANSWERS[pathname] ?? {}), { headers: { 'Content-Type': 'application/json' } })
}

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter>
      <MemoryStoreOpenContext.Provider value={() => {}}>
        <div data-capture-root style={{ maxWidth: 760, padding: 12, background: 'var(--bg)' }}><EmbeddingModelCard /></div>
      </MemoryStoreOpenContext.Provider>
    </MemoryRouter>
  </QueryClientProvider>,
)
