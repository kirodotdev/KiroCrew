/**
 * Isolated capture entry for Settings -> General with the Start in Focus Mode
 * switch (#58072).
 *
 * Mounts the REAL GeneralSettings panel against the real stylesheet, theme tokens
 * and i18n catalog, with the gateway's config read replaced by a fixture on the
 * same `api` method the panel calls (no gateway, no host data).
 *
 * Query string:
 *   ?on=1            the saved value is on (default: the key is absent, so off)
 *   &theme=dark|light
 *   &lang=<locale>   any shipped locale, e.g. zh-CN
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import { store } from '../src/store'
import { GeneralSettings } from '../src/pages/settings/GeneralSettings'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.dataset.theme = theme
document.documentElement.classList.toggle('dark', theme === 'dark')

const config = { dashboard: params.get('on') === '1' ? { focus_mode_default: true } : {} }
const stub = api as unknown as Record<string, unknown>
stub.kirocrewConfig = async () => config
stub.patchConfig = async () => ({ ok: true })

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

await initI18n(params.get('lang') || 'en')

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <div data-capture-root className="bg-bg text-text min-h-screen px-4 py-5 sm:p-8">
          <div className="max-w-[720px]">
            <h2 className="text-xl font-semibold text-text-strong m-0 mb-4">{i18nT('settings.tabs.general.label')}</h2>
            <GeneralSettings />
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
