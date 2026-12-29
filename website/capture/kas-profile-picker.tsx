/**
 * Isolated capture entry for a company sign-in's Kiro profile steps: the sign-in
 * flow (`chrome=card`) and the Settings card's profile change (`chrome=settings`).
 *
 * WHY ISOLATED: both need a gateway that answers the sign-in routes. This mounts
 * the REAL components against the real stylesheet and theme tokens; every /api/
 * call is answered by the capture script's route interception
 * (scripts/capture-kas-profile-picker.mjs).
 *
 * Query string: ?theme=dark|light&chrome=card|settings
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer from '../src/store/dashboardSlice'
import chatReducer from '../src/store/chatSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import instancesReducer from '../src/store/instancesSlice'

import { KasLoginEmbedded } from '../src/components/KasLoginGate'
import { KiroSignInCard } from '../src/pages/developer/KiroSignInCard'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const chrome = params.get('chrome') || 'card'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
})

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}><MemoryRouter><QueryClientProvider client={queryClient}>
    <div className="min-h-screen bg-bg p-8 text-text" data-capture-root>
      <div className="max-w-2xl rounded-xl border border-border bg-bg-elevated p-5">
        {chrome === 'settings' ? <KiroSignInCard /> : <KasLoginEmbedded renderAuthenticated={() => null} />}
      </div>
    </div>
  </QueryClientProvider></MemoryRouter></Provider>,
)
