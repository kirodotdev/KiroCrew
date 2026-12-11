/**
 * Isolated capture entry for the side panel's Board tab beside its + menu row.
 *
 * The REAL `SidePanel` on a conductor mode root, so the Board tab is put on the
 * strip by the panel's own crew effect, and the + menu is opened once mounted:
 * the strip's Board tab and the menu's Board row are both on screen, and each
 * shows the bolt. The API is stubbed at the fetch boundary.
 *
 * Query string: ?theme=dark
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
import { sseSlots } from '../src/store/dashboardSlice'
import SidePanel from '../src/pages/chat/SidePanel'
import { usePanelTabs } from '../src/hooks/usePanelTabs'
import type { ChatSlot } from '../src/types'

initI18n()

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  return Promise.resolve(new Response('{}', {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }))
}

const SLOT = 'capture-root'
store.dispatch(sseSlots([
  { key: SLOT, title: 'Tea shop launch', messages: 3, crew_mode_root: true, agent: 'kirocrew-conductor', agent_kind: 'template' },
] as unknown as ChatSlot[]))

function Harness() {
  const tabsCtl = usePanelTabs(SLOT)
  useEffect(() => {
    // Open the + menu after mount, the way a pointer press opens it.
    const id = setTimeout(() => {
      document.querySelector('[aria-label="Open side panel tab"]')
        ?.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, pointerType: 'mouse' }))
    }, 300)
    return () => clearTimeout(id)
  }, [])
  return (
    <div style={{ width: 460, height: '100vh', marginLeft: 'auto', borderLeft: '1px solid var(--border)', display: 'flex', flexDirection: 'column' }} className="bg-bg text-text">
      <SidePanel tabsCtl={tabsCtl} slot={SLOT} onFileSave={async () => {}} onClose={() => {}} />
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
