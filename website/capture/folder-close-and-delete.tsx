/**
 * Isolated capture entry for a folder's "Close sessions and delete…" panel.
 *
 * Renders the REAL `ChatSidebar` in the tree lane over a seeded slot store: one
 * ordinary session in the folder "oss", and a live Bot thread's worker filed in
 * its sub-folder "worker", which the sidebar's own list leaves out. Open "oss"
 * ⋮ → Close sessions and delete…: the panel lists both sessions. Only the
 * folder list (`/api/chat/folders`) and the dry run (`/api/chat/folders/cleanup`)
 * are answered locally. Query string: ?theme=dark|light.
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected, sseSlots } from '../src/store/dashboardSlice'
import { ThemeProvider } from '../src/hooks/useTheme'
import ChatSidebar from '../src/pages/ChatSidebar'
import type { ChatSlot } from '../src/types'
import '../src/index.css'

const light = new URLSearchParams(location.search).get('theme') === 'light'
localStorage.setItem('mc-theme', light ? 'light' : 'dark')
localStorage.setItem('mc-color-theme', 'kiro')
localStorage.setItem('mc-sidebar-lane', 'tree')
localStorage.setItem('mc-sidebar-width', '360')

const FOLDERS = [
  { id: 'a', name: 'oss', parent_id: null, order: 0 },
  { id: 'b', name: 'worker', parent_id: 'a', order: 0 },
]

const PLAN = { key: 'plan', title: 'Release plan', running: false, folder_id: 'a', messages: 4, agent: 'kirocrew' }
const SLOTS = [
  PLAN,
  { key: 'bot', title: 'Radar', running: false, mode: 'member', messages: 2, agent: 'kirocrew' },
  { key: 'mw', title: 'PR review worker', running: false, folder_id: 'b', mate_root: 'bot', messages: 3, agent: 'kirocrew' },
] as unknown as ChatSlot[]

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }))
const realFetch = window.fetch.bind(window)
window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.href).pathname
  if (path === '/api/chat/folders/cleanup') return json({ ok: true, dry_run: true, ids: ['a', 'b'], count: 2, archived: {} })
  if (path === '/api/chat/folders' && (init?.method ?? 'GET') === 'GET') return json(FOLDERS)
  return realFetch(input as RequestInfo, init)
}) as typeof window.fetch

function Harness() {
  useEffect(() => {
    store.dispatch(sseConnected())
    store.dispatch(sseSlots(SLOTS))
  }, [])
  return (
    <div className="flex h-screen bg-bg" data-capture-ready="">
      <ChatSidebar
        slots={[PLAN] as unknown as ChatSlot[]}
        activeSlot={null}
        unreadSlots={[]}
        history={[]}
        historyHasMore={false}
        defaultAgent="kirocrew"
        installedAgents={[{ name: 'kirocrew', source: 'builtin' }]}
      />
    </div>
  )
}

initI18n()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </QueryClientProvider>
  </Provider>,
)
