/**
 * The real TelemetryPanel on its Spend tab, with one open and one closed session
 * under Top sessions. Only `/api/telemetry/startup` is stubbed.
 * theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import TelemetryPanel from '../src/pages/TelemetryPanel'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme')
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const total = { credits: 640, turns: 96, per_turn: 6.7, share_pct: 100 }
const session = {
  category: 'dashboard', channel: 'dashboard', peak_pct: 48, span_days: 2, first_ts: 1785445181,
}
const payload = {
  enabled: true, window_days: 7, shard_count: 4, metrics_dir: '/var/lib/kirocrew/metrics',
  startup: null, turn: null, context: null, other: [],
  cost: {
    ...total, window_days: 7, prior_credits: 510, prior_turns: 80, prior_per_turn: 6.4, delta_pct: 25,
    priciest: { credits: 42, slot: 'chat-1-1785445181', ts: '2026-12-02T09:14:02Z' },
    by_model: [{ ...total, name: 'model-a' }],
    by_channel: [{ ...total, name: 'dashboard' }],
    by_category: [{ ...total, name: 'dashboard' }],
    context_bands: [],
    conversations: [
      { ...session, slot: 'chat-1-1785445181', title: 'Release notes draft', credits: 410, turns: 52 },
      { ...session, slot: 'chat-2-1785446181', title: 'Fix the flaky test batch', credits: 230, turns: 44, closed: true },
    ],
    conversation_count: 2,
    navigable_category: 'dashboard',
  },
}

const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) =>
  String(input).startsWith('/api/telemetry/startup')
    ? Promise.resolve(new Response(JSON.stringify(payload), { status: 200 }))
    : realFetch(input, init)) as typeof globalThis.fetch

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <div className="min-h-screen bg-bg text-text p-8">
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <TelemetryPanel />
      </MemoryRouter>
    </QueryClientProvider>
  </div>,
)
