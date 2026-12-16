/**
 * Isolated capture entry for the `hook.create` card: the hook's matcher, its whole
 * command, and the tick boxes for where it runs.
 *
 * WHY ISOLATED: a pending card exists only while an agent's turn has just proposed
 * it. The two records in assets/hook-card-cards.json were built by the gateway's own
 * catalog and card store (`catalog.build_preview`, `CardStore.public`): a bot's
 * chat (bot ticked) and an ordinary chat (folder ticked). This mounts the REAL
 * ChangeCard with the real stylesheet, theme tokens and live i18n catalog.
 *
 * ?scene=bot|chat|all|long&theme=dark|light&width=720|360
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import { CardAuthorContext, CARD_AUTHOR_DEFAULT } from '../src/cards/cardAuthor'
import type { Card } from '../src/api/cards'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'
import cards from './assets/hook-card-cards.json'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = (params.get('scene') || 'bot') as 'bot' | 'chat' | 'all' | 'long'
const width = Number(params.get('width') || 720)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const now = Date.now()
const card = { ...(cards as unknown as Record<string, Card>)[scene], created_at: now - 60_000, expires_at: now + 23 * 3600_000 }

initI18n('en')
const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
          <CardAuthorContext.Provider value={scene === 'chat' ? CARD_AUTHOR_DEFAULT : 'Release Helper'}>
            <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
          </CardAuthorContext.Provider>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
