/**
 * Isolated capture entry for Settings > Developer > Feature previews, for the
 * Bot messaging row (scripts/capture-bot-messaging-mock.mjs).
 *
 * Mounts the REAL FeaturePreviewsSection against the real stylesheet, theme
 * tokens and i18n catalog. The capture script answers its `/api/*` reads with
 * `page.route` (gateway-free) and seeds the switches in localStorage, so a
 * frame shows the switch as the page draws it from saved state.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { FeaturePreviewsSection } from '../src/pages/settings/FeaturePreviewsSection'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') || 'dark'
document.documentElement.dataset.theme = theme
document.documentElement.classList.toggle('dark', theme === 'dark')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

await initI18n()

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings/developer/feature-previews']}>
        {/* Width mirrors the Settings content column so wrapping matches production. */}
        <div className="bg-bg text-text min-h-screen p-8" data-capture-root>
          <div className="max-w-[760px]">
            <FeaturePreviewsSection />
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
