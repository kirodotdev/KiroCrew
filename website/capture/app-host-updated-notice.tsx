/**
 * Capture entry: an app page open while an automatic update replaced the app's
 * files. Mounts the REAL AppHost; its bundle is the capture-only
 * `stubs/UpdatedAppBody.tsx` (reached through the `entry` override, which the
 * host resolves under `/apps/<name>/ui/`), and that body dispatches the
 * `unattended` `mc:app-reload` event once it is on screen. The shot shows the
 * dismissible "This app was updated" warning above the app, which keeps running.
 *
 * Query: ?theme=dark|light (default dark)
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseConnected } from '../src/store/dashboardSlice'
import chatReducer from '../src/store/chatSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import instancesReducer from '../src/store/instancesSlice'
import { initI18n } from '../src/i18n/all'
import { ThemeProvider } from '../src/hooks/useTheme'
import AppHost from '../src/components/AppHost'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
localStorage.setItem('mc-color-theme', 'kiro')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n('en')

const app = { name: 'notes-pad', displayName: 'Notes', enabled: true, manifest: { ui: { entry: 'index.mjs' } } }

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
})
store.dispatch(sseConnected())

createRoot(document.getElementById('root')!).render(
  <Provider store={store}><MemoryRouter><QueryClientProvider client={client}>
    <ThemeProvider>
      <div className="min-h-screen bg-bg text-text flex flex-col">
        <AppHost app={app} entry="../../../capture/stubs/UpdatedAppBody.tsx" />
      </div>
    </ThemeProvider>
  </QueryClientProvider></MemoryRouter></Provider>,
)
