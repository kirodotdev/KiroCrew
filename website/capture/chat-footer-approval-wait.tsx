/**
 * Isolated capture entry for the chat footer's status row while a turn is
 * parked on an approval card: it reads "Waiting for approval" (a press focuses
 * the card) where it used to read "Thinking…". The plain thinking row is drawn
 * above it for comparison.
 *
 * Mounts the REAL ChatFooter against the real stylesheet, theme tokens and live
 * i18n catalog, gateway-free. `?theme=light` switches the theme.
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import ChatFooter from '../src/pages/chat/ChatFooter'
import { newQueryClient } from '../src/api/queryClient'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const queryClient = newQueryClient()

async function main() {
  await initI18n()
  createRoot(document.getElementById('root')!).render(
    <Provider store={store}>
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <div className="min-h-screen bg-bg text-text p-4" data-capture-root>
            <div style={{ width: 720 }} data-capture-box>
              <ChatFooter running stopping={false} state="tool_running" lastRole="tool" />
              <ChatFooter running stopping={false} state="tool_running" lastRole="tool" waitingOnUser awaitingApproval />
            </div>
          </div>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

main()
