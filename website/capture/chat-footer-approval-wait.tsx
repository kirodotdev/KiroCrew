/**
 * Isolated capture entry for the chat footer's status row while a turn is
 * parked on an approval card: it reads "Waiting for approval" (a press focuses
 * the card) where it used to read "Thinking…". The plain thinking row is drawn
 * above it for comparison.
 *
 * Mounts the REAL ChatFooter against the real stylesheet, theme tokens and live
 * i18n catalog, gateway-free. `?theme=light` switches the theme; `?scene=` picks
 * `before`, `after` or `card` (the row above a stand-in card, for the press).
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
// `before` / `after`: one row each; `card`: the new row above a stand-in card's actions.
const scene = params.get('scene') || 'both'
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
              {(scene === 'before' || scene === 'both') && <ChatFooter running stopping={false} state="tool_running" lastRole="tool" />}
              {scene !== 'before' && <ChatFooter running stopping={false} state="tool_running" lastRole="tool" waitingOnUser awaitingApproval />}
              {scene === 'card' && (
                // A stand-in for the docked card's action row, so a press shows where focus lands.
                <div data-approval-actions className="mt-2 flex gap-2 rounded border border-border p-2">
                  <button type="button" className="rounded border border-border px-2 py-1">Reject</button>
                  <button type="button" data-approval-primary className="rounded border border-border px-2 py-1">Allow once</button>
                </div>
              )}
            </div>
          </div>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

main()
