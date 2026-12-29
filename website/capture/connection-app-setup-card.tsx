/**
 * Isolated capture entry for a Connect card (`connection.connect`) and its
 * provider's OAuth app: a Gmail card with no app shows the app's form and holds
 * Connect; the same card with the app entered is the plain Connect card.
 *
 * Scene comes from the query string: ?scene=needs-app|ready&theme=dark|light&width=720|360
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import ChangeCard from '../src/cards/ChangeCard'
import { CardAuthorContext, CARD_AUTHOR_DEFAULT } from '../src/cards/cardAuthor'
import type { Card } from '../src/api/cards'
import type { ConnectionOAuthClient } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const scene = params.get('scene') || 'needs-app'
const width = Number(params.get('width') || 720)

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const now = Date.now()
const card: Card = {
  id: 'card-capture-1', slot_key: 'chat-capture', revision: 1, status: 'pending',
  risk: 'normal', editable: [], created_at: now - 60_000, expires_at: now + 22 * 3600_000,
  kind: 'connection.connect',
  title: 'Connect gmail',
  reason: 'You asked what is in your inbox, and Gmail is not connected yet.',
  changes: [{ label: 'Account', before: 'not connected', after: 'connected' }],
  params: { slug: 'gmail' },
  plan: {
    apply: [
      { method: 'POST', path: '/api/connections/mint', body: { slug: 'gmail' } },
      { method: 'GET', path: '/api/connections/mint?slug=gmail', body: null, repeat: true },
    ],
    undo: null,
  },
}

// Ports as `connections/registry.json` gives them.
const PORTS: Record<string, number> = {
  gmail: 48104, 'google-drive': 48103, 'google-calendar': 48105,
  'google-sheets': 48109, 'google-docs': 48110, 'google-slides': 48111,
}
const ready = scene === 'ready'
const clients: ConnectionOAuthClient[] = Object.entries(PORTS).map(([slug, port]) => ({
  slug,
  confidential: true,
  redirect_uri: `http://127.0.0.1:${port}/callback`,
  registration_guide: 'oauth-app-registration/google.md',
  client_id: ready ? '1234567890-abcdefg.apps.googleusercontent.com' : null,
  client_id_source: ready ? 'config' : null,
  client_secret_set: ready,
  client_secret_source: ready ? 'vault' : null,
  configured: ready,
}))

// The card reads the provider's status row and the form reads the OAuth
// clients; both are answered here, so the page reads no gateway.
const answers: Record<string, unknown> = {
  '/api/connections/status': {
    schema_version: 1,
    connections: [{ slug: 'gmail', status: 'not_connected', grantPresent: false, ...(ready ? {} : { needsClientConfig: true }) }],
  },
  '/api/connections/oauth-clients': { schema_version: 1, clients },
}
const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.pathname : input.url
  const answer = answers[url]
  return answer === undefined
    ? realFetch(input, init)
    : new Response(JSON.stringify(answer), { headers: { 'Content-Type': 'application/json' } })
}

initI18n('en')
const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <div data-capture-root style={{ width, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
          <CardAuthorContext.Provider value={CARD_AUTHOR_DEFAULT}>
            <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
          </CardAuthorContext.Provider>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
