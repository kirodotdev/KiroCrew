/**
 * Isolated capture entry for the Knowledge List View: one artifacts source,
 * opened, holding a card with a title longer than a phone screen and a card
 * stored with no tags ("[]"). Mounts the REAL KnowledgePage (embedded, as the
 * Capabilities pane hosts it) against the real stylesheet, theme tokens and
 * i18n catalog. Every /api read is answered by the shoot script's route stub
 * (shoot-knowledge-list-phone.mjs), so no gateway or token is involved.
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
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

await initI18n('en')

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div className="bg-bg text-text h-screen">
          <KnowledgePage embedded />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
