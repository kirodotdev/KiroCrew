/**
 * Isolated capture entry for the side panel's all-tabs menu, which closes
 * every tab but the fixed views.
 *
 * Mounts the REAL SidePanel on the real `usePanelTabs` store with three
 * dummy views open. The API is stubbed at the fetch boundary so no view waits
 * on a gateway. The capture script opens the chevron menu and picks the close
 * row.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'
import { ThemeProvider } from '../src/hooks/useTheme'
import { store } from '../src/store'
import SidePanel from '../src/pages/chat/SidePanel'
import { usePanelTabs } from '../src/hooks/usePanelTabs'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
// ThemeProvider reads `mc-theme` and applies the palette itself.
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  return Promise.resolve(new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }))
}

function Harness() {
  const tabsCtl = usePanelTabs('capture-slot')
  const { openView } = tabsCtl
  useEffect(() => {
    openView('issues')
    openView('pins')
    openView('browser')
  }, [openView])
  return (
    // A row, as the chat page hosts the panel, so it stretches to full height.
    <div style={{ height: '100vh', display: 'flex', justifyContent: 'flex-end' }} className="bg-bg text-text">
      <SidePanel tabsCtl={tabsCtl} slot="capture-slot" defaultWidth={560} onFileSave={async () => {}} onClose={() => {}} />
    </div>
  )
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={qc}>
    <Provider store={store}>
      <ThemeProvider>
        <MemoryRouter>
          <Harness />
        </MemoryRouter>
      </ThemeProvider>
    </Provider>
  </QueryClientProvider>,
)
