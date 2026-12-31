/**
 * Isolated capture entry for two offline composer states of a remote crew pane:
 * the idle composer with "Offline – showing what's loaded" (no connection
 * banner up), and the busy composer with Stop, steer and queue held
 * (OfflineHold) while a turn runs.
 *
 * Mounts the REAL ChatInput against the real stylesheet, theme tokens and i18n
 * catalog. The page must run in a frame (the capture script loads it in one),
 * since only an embedded pane reads offline; the store's socket is opened and
 * dropped so the pane reads offline.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import { sseConnected, sseDisconnected } from '../src/store/dashboardSlice'
import ChatInput from '../src/components/ChatInput'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n('en')
store.dispatch(sseConnected())
store.dispatch(sseDisconnected())

const noop = () => {}

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width: 'min(640px, 100%)', boxSizing: 'border-box', margin: '0 auto', background: 'var(--bg)', padding: 16, display: 'flex', flexDirection: 'column', gap: 28 }}>
          <div data-testid="capture-idle">
            <ChatInput slotId="s-idle" value="A reply written while the link is down." onChange={noop} onSend={noop} connected={false} />
          </div>
          <div data-testid="capture-busy">
            <ChatInput slotId="s-busy" value="Also summarize the high clouds." onChange={noop} onSend={noop} connected={false}
              isRunning onStop={noop} canSteer onSteer={noop} />
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
