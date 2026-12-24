/**
 * Isolated capture entry for Settings > About's release notes on 0.15.0, whose
 * list holds 0.14.3: a patch to the 0.14 line dated after 0.15.0's candidate cut.
 * Its row says it is a fix for 0.14 and that 0.15.0 is newer.
 *
 * `/api/releases` is stubbed (the dev server has no backend); the panel,
 * stylesheet and theme tokens are the shipped ones.
 * Theme: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { store } from '../src/store'
import { api } from '../src/api/client'
import ReleasesPanel from '../src/pages/settings/ReleasesPanel'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
document.documentElement.setAttribute('data-theme', params.get('theme') || 'dark')

const release = (version: string, date: string, body: string, isCurrent = false) => ({
  version, date, body, is_current: isCurrent, in_progress: false,
})

;(api as unknown as { releases: () => Promise<unknown> }).releases = async () => ({
  current_version: '0.15.0',
  stale: false,
  edition: 'oss',
  releases: [
    release('0.15.0', '2026-11-30', 'Kiro Crew 0.15.0.\n\n- Faster chat start', true),
    release('0.14.3', '2026-12-06', '- Fix the update check'),
    release('0.14.2', '2026-12-04', '- Fix a crash on resume'),
    release('0.14.1', '2026-12-02', '- Fix the theme picker'),
    release('0.14.0', '2026-11-24', 'Kiro Crew 0.14.0.'),
  ],
})

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings/about']}>
        <div className="mx-auto max-w-2xl p-6">
          <ReleasesPanel />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
