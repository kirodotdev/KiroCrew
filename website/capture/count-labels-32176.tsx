/**
 * Isolated capture entry for #32176: the local storage debug key counts, which
 * glued a raw number to a fixed plural label ("1 keys").
 *
 * Mounts the REAL LocalStorageDebug page (against a localStorage seeded here),
 * so the count strings render exactly as they do in production.
 *
 * Query string: ?scene=<scene>&lang=en|ru&theme=dark|light
 *   storage-one    — one localStorage key: "1 key"
 *   storage-many   — 205 keys, over the 200-row cap: "205 keys" + the overflow notice
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import LocalStorageDebug from '../src/pages/LocalStorageDebug'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'storage-one'
const lang = params.get('lang') || 'en'
const theme = params.get('theme') || 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

localStorage.clear()
const n = scene === 'storage-one' ? 1 : 205
for (let i = 0; i < n; i++) localStorage.setItem(`demo-key-${String(i).padStart(3, '0')}`, 'x'.repeat(24))

const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/')) {
    return Promise.resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  return realFetch(input, init)
}) as typeof globalThis.fetch

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

initI18n(lang)
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/']}>
        <div style={{ height: '100vh', display: 'flex', flexDirection: 'column', overflow: 'auto', padding: 16 }}>
          <LocalStorageDebug />
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
