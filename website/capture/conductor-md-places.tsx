/**
 * Capture page: Settings > Developer > Feature previews, the real section, with
 * the "Worker guidance for conductor chats" switch on. `?theme=light` for the
 * light palette. Only the config reads are fixtures.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../src/api/client'
import { store } from '../src/store'
import { initI18n } from '../src/i18n/all'
import { FeaturePreviewsSection } from '../src/pages/settings/FeaturePreviewsSection'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../src/utils/previewFlags'
import '../src/index.css'

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') === 'light' ? 'light' : 'dark')
localStorage.setItem(PREVIEW_CONDUCTOR_WORKER_GUIDANCE, '1')
Object.assign(api, {
  dashboardConfig: async () => ({ decisions_enabled: true }),
  kirocrewConfig: async () => ({ dashboard: { feature_previews: { conductor_worker_guidance: true } } }),
  getDecisionsConsent: async () => ({ enabled: false, endpoint: '', configured_endpoint: '', permits: false }),
})
initI18n('en')
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings']}>
        <div style={{ width: 720 }} className="bg-bg text-text p-4" data-testid="capture-frame">
          <FeaturePreviewsSection />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
