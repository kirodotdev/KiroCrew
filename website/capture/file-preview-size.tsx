/**
 * Isolated capture entry for Settings -> Chat -> Side Panel with the File
 * Preview Size row (#58346).
 *
 * Mounts the REAL ChatPanel on its Side Panel page against the real stylesheet,
 * theme tokens and i18n catalog. Every gateway read on `api` answers a fixture
 * (no gateway, no host data); the config read carries the row's saved value.
 *
 * Query string:
 *   ?kb=<n>          the saved dashboard.file_preview_max_kb (default: absent, so 500)
 *   &theme=dark|light
 *   &lang=<locale>   any shipped locale, e.g. ja
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import { store } from '../src/store'
import { UIModeProvider } from '../src/hooks/useUIMode'
import { ChatPanel } from '../src/pages/settings/ChatPanel'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.dataset.theme = theme
document.documentElement.classList.toggle('dark', theme === 'dark')

const kb = params.get('kb')
const config = { dashboard: kb ? { file_preview_max_kb: Number(kb) } : {} }
const stub = api as unknown as Record<string, unknown>
for (const name of Object.keys(stub)) {
  if (typeof stub[name] === 'function') stub[name] = async () => ({})
}
stub.kirocrewConfig = async () => config
stub.dashboardConfig = async () => ({})

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

await initI18n(params.get('lang') || 'en')

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <UIModeProvider>
      <MemoryRouter initialEntries={['/settings/chat?sub=sidepanel']}>
        <div data-capture-root className="bg-bg text-text min-h-screen px-4 py-5 sm:p-8">
          <div className="max-w-[900px]">
            <h2 className="text-xl font-semibold text-text-strong m-0 mb-4">{i18nT('settings.tabs.chat.label')}</h2>
            <ChatPanel />
          </div>
        </div>
      </MemoryRouter>
      </UIModeProvider>
    </QueryClientProvider>
  </Provider>,
)
