/**
 * Isolated capture entry for the Wrapped share sheet on "All 5 cards": the
 * "Save all 5" button (one zip), the "Save as a row" line below it, and the real PNG
 * the row export makes (html-to-image on the offscreen `.kw-row`, the same
 * call the button makes).
 *
 * The components are the real WrappedHost, unmodified. Every /api call is
 * answered from one fixture so no gateway is needed. `theme` comes from the
 * query string: ?theme=light. The capture script serves /logo.png, which the
 * gateway serves in the app.
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { toPng } from 'html-to-image'
import WrappedHost from '../src/pages/wrapped/WrappedHost'
import { openWrapped } from '../src/pages/wrapped/wrappedData'
import { initI18n } from '../src/i18n/all'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme)

const DATA = {
  year: 2026,
  turns: 52_000,
  hours: 9474,
  credits: 2_379_995,
  on_their_own: 14_968,
  on_their_own_share: 0.12,
  models: [
    { model: 'claude-opus-5.5', turns: 33_800, share: 0.65 },
    { model: 'claude-fable-5.2', turns: 11_440, share: 0.22 },
    { model: 'claude-opus-5', turns: 2080, share: 0.04 },
    { model: '', turns: 4680, share: 0.09 },
  ],
  busiest_day: '2026-12-04',
  busiest_sessions: 343,
  usual_sessions: 71,
  weekly_hours: Array.from({ length: 53 }, (_, i) => (i < 30 ? 0 : 20 + (i % 7) * 15)),
}
// One answer for every read: the usage totals, the share policy and the
// harness config (credits are billed on kas).
const ANSWER = { ...DATA, social_share_enabled: true, social_share_sites: ['x', 'linkedin', 'instagram'], agent: { acp_backend: 'kas' } }
const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!new URL(url, location.href).pathname.startsWith('/api/')) return realFetch(input, init)
  return new Response(JSON.stringify(ANSWER), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

/** For the capture script: the PNG the row export makes, as a data URL. */
;(window as unknown as { rowPng: () => Promise<string> }).rowPng = async () => {
  const row = document.querySelector('[data-testid="wrapped-row"]') as HTMLElement
  return toPng(row, { pixelRatio: 2, cacheBust: true })
}

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
initI18n('en')
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}><WrappedHost /></QueryClientProvider>,
)
setTimeout(() => openWrapped({ view: 'share', mode: 'all' }), 300)
