/**
 * Evidence for the model-gateway key UI.
 *
 * Settings → Kiro account → Model gateway, in the states a preview user meets:
 * the gateway is required and no key is saved; a key the organization's script
 * saved during the grace period; no Kiro agent running yet, so no key is taken.
 * Then the chat error row for a turn KAS refused because no key is saved, which
 * offers "Enter gateway key" beside Resume.
 *
 * Each card reads a status seeded into its own query cache, so nothing is fetched.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { GATEWAY_KEY_QUERY_KEY, type GatewayKeyStatus } from '../src/api/client/gatewayKey'
import { initI18n } from '../src/i18n/all'
import { ErrorCard } from '../src/pages/chat/ErrorCard'
import { ModelGatewayCard } from '../src/pages/developer/ModelGatewayCard'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n(params.get('lang') || 'en')

const URL = 'https://ai-gateway.example.com/v1'

const STATES: Array<{ episode: string; label: string; status: GatewayKeyStatus }> = [
  {
    episode: 'no-key',
    label: 'Gateway required, no key saved',
    status: { state: 'enforced', url: URL, enforcedDate: '', key: { stored: false, updatedBy: '', updatedAt: '' }, canEnterKey: true },
  },
  {
    episode: 'admin-key',
    label: 'Grace period, key saved by the organization',
    status: {
      state: 'grace',
      url: URL,
      enforcedDate: '2027-01-15',
      key: { stored: true, updatedBy: 'admin', updatedAt: '2026-12-01T17:30:00Z' },
      canEnterKey: true,
    },
  },
  {
    episode: 'no-agent',
    label: 'No Kiro agent running yet',
    status: { state: 'enforced', url: URL, enforcedDate: '', key: { stored: false, updatedBy: '', updatedAt: '' }, canEnterKey: false },
  },
]

function seeded(status: GatewayKeyStatus): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } })
  client.setQueryData(GATEWAY_KEY_QUERY_KEY, status)
  return client
}

function Label({ children }: { children: string }) {
  return (
    <div
      style={{
        fontSize: 11,
        letterSpacing: '0.08em',
        textTransform: 'uppercase',
        opacity: 0.55,
        margin: '18px 0 6px',
        fontFamily: 'ui-sans-serif, system-ui, sans-serif',
      }}
    >
      {children}
    </div>
  )
}

function Scene() {
  return (
    <div data-capture-root style={{ width: 600, padding: 24 }} className="bg-bg text-text">
      {STATES.map(s => (
        <div key={s.episode} data-episode={s.episode}>
          <Label>{s.label}</Label>
          <QueryClientProvider client={seeded(s.status)}>
            <ModelGatewayCard />
          </QueryClientProvider>
        </div>
      ))}
      <div data-episode="chat-row">
        <Label>Chat: a turn refused for a missing gateway key</Label>
        <ErrorCard
          content="Enter your gateway key to use Kiro through your organization’s gateway."
          meta={{ kind: 'gateway_key' }}
          onContinue={() => {}}
          onOpenGatewayKey={() => {}}
        />
      </div>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <Scene />
  </MemoryRouter>,
)
