/**
 * Isolated capture entry for the side panel's resting width beside a chat.
 *
 * The real `SidePanel`, on a width key no chat uses, laid out in a
 * row like the chat page's: the expanded nav rail, a 260px session sidebar
 * (passed as `extraReserveW`, as the chat page does) and a chat column. Capture
 * it at a laptop-sized viewport (1440px wide) to see the panel rest at a share
 * of the row rather than at a fixed width. The API is stubbed at the fetch
 * boundary so no code path waits on a gateway.
 *
 * Query string: ?theme=dark
 */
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
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
// A width key of the capture's own: it reads no width a chat remembered and
// deletes none, so the panel shows its resting width.
const CAPTURE_WIDTH_KEY = 'mc-capture-side-panel-default-width'

const realFetch = window.fetch.bind(window)
window.fetch = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  return Promise.resolve(new Response('{}', {
    status: 200, headers: { 'Content-Type': 'application/json' },
  }))
}

const RAIL_W = 236
const SIDEBAR_W = 260

function Harness() {
  const tabsCtl = usePanelTabs('capture-slot')
  return (
    <div style={{ display: 'flex', height: '100vh' }} className="bg-bg text-text">
      <div style={{ width: RAIL_W, flexShrink: 0, borderRight: '1px solid var(--border)' }} />
      <div style={{ width: SIDEBAR_W, flexShrink: 0, borderRight: '1px solid var(--border)' }} />
      <div style={{ flex: 1, minWidth: 0, padding: 16 }} data-testid="capture-chat-column">
        <p>Chat transcript</p>
      </div>
      <div style={{ borderLeft: '1px solid var(--border)', display: 'flex', flexDirection: 'column' }}>
        <SidePanel
          tabsCtl={tabsCtl}
          slot="capture-slot"
          widthKey={CAPTURE_WIDTH_KEY}
          extraReserveW={SIDEBAR_W}
          onFileSave={async () => {}}
          onClose={() => {}}
        />
      </div>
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
