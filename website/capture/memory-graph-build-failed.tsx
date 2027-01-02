/**
 * Isolated capture entry for the Memory > Graph tab when a store's first layout
 * build failed: every graph route answers `{"status": "failed"}`, as the server
 * does until its next try, and the tab shows "The graph could not be built." with Retry.
 *
 * WHY ISOLATED: a failed first build needs a store with no layout file and a build
 * child that exits with an error, which a capture run has no gateway for. This
 * mounts the REAL MemoryGraphTab against the real stylesheet, theme tokens and
 * i18n catalog, with the network seam stubbed.
 *
 * Theme comes from the query string: ?theme=dark|light
 * ?scene=store-unreadable shows the notice of a Global memory that could not be read.
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import MemoryGraphTab from '../src/pages/overview/MemoryGraphTab'
import { MemoryStoreNotices } from '../src/pages/overview/MemoryStoreCard'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const storeUnreadable = params.get('scene') === 'store-unreadable'
const STORES = JSON.stringify(storeUnreadable ? {
  active: 'default',
  stores: [{ name: 'default', is_default: true, exists: false, unavailable_reason: 'file is not a database' }],
} : { stores: [], active: 'capture-store' })

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// Stub the network seam: the capture server has no gateway.
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/memory/stores')) {
    return Promise.resolve(new Response(STORES, { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  if (url.includes('/api/memory/graph')) {
    return Promise.resolve(new Response('{"status":"failed","nodes":[],"cursor":null}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  if (url.includes('/api/')) {
    return Promise.resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  return realFetch(input, init)
}) as typeof globalThis.fetch

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width: 720, minHeight: '100vh', padding: 12, background: 'var(--bg)' }}>
          {storeUnreadable ? <MemoryStoreNotices store="" /> : <MemoryGraphTab store="capture-store" />}
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
