/**
 * Isolated capture entry for Settings > Webhooks and the chat card of a webhook message.
 *
 * The full app needs a live gateway and a dashboard sign-in, so this mounts the REAL
 * WebhooksPanel (or the REAL `inject` renderer and QueueStack) against the REAL
 * stylesheet, with the snapshot seeded under the panel's own query key and the two
 * token-making calls answered here. The New connection and Rotate dialogs open from
 * the panel's own buttons, so a capture script clicks through them.
 *
 * Query string: ?scene=list|empty|off|chat|trust|advanced|app&theme=light|dark&lang=<locale>
 */
import type { ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

import { initI18n, changeLanguage } from '../src/i18n/all'
import { SUPPORTED_LANGUAGES } from '../src/i18n/languages'
import { store } from '../src/store'
import { sseSlots } from '../src/store/dashboardSlice'
import { MEMBERS_ROSTER_QUERY_KEY } from '../src/api/membersQuery'
import { WebhooksPanel } from '../src/pages/settings/WebhooksPanel'
import WebhooksPage from '../src/pages/WebhooksPage'
import { WebhookConnectionsBox, WebhookConnectionsStaged } from '../src/pages/AppDetailGrantBoxes'
import { defaultMessageRenderers, resolveRenderer } from '../src/app-sdk/messageRenderers'
import TrustAppModal from '../src/components/appstore/TrustAppModal'
import { trustGrants } from '../src/components/appstore/trustGrants'
import QueueStack from '../src/components/QueueStack'
import type { ChatMessage, ChatSlot } from '../src/types'
import '../src/index.css'

// Loopback and an invented token on purpose: both are baked into the PNG.
const SEND_URL = 'http://127.0.0.1:6776/api/hooks/send'
const EXAMPLE_TOKEN = 'kc_whk_example_only_not_a_real_token'
const NOW = Date.now() / 1000
const DAY = 86400

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'list'
const theme = params.get('theme') || 'dark'
const lang = SUPPORTED_LANGUAGES.find(l => l.code === params.get('lang'))?.code ?? 'en'

const base = { display_prefix: 'kc_whk_4f2b', last4: '1f3a', require_signature: false, legacy: false, enabled: true, created_by: '', instruction: '', expires_at: 0 }
const TOKENS = [
  {
    ...base, id: 'wht_a', label: 'Price checker', created_at: NOW - 3 * DAY, last_used_at: NOW - 480,
    target: { kind: 'chat', id: 'chat-1', label: 'Holiday shopping' }, instruction: 'Tell me if the price drops below 200',
  },
  {
    ...base, id: 'wht_b', label: 'Build results', created_at: NOW - DAY, last_used_at: NOW - 2 * 3600,
    target: { kind: 'bot', id: 'ada', label: 'crew-1a2b', display_name: 'Ada' }, previous_until: NOW + 2400,
  },
  {
    ...base, id: 'wht_c', label: 'Form replies', created_at: NOW - 5 * DAY, last_used_at: null, enabled: false,
    target: { kind: 'new', id: 'reviewer' }, created_by: 'dashboard:chat-1', expires_at: NOW + 6 * DAY,
  },
  {
    ...base, id: 'wht_d', label: 'Training run', created_at: NOW - 9 * DAY, last_used_at: NOW - 3 * DAY,
    target: { kind: 'chat', id: 'chat-2', label: 'Release work' }, created_by: 'dashboard:chat-2', expires_at: NOW - 2 * DAY,
  },
]
const run = (id: string, outcome: string, ago: number, token_id = '', name = '', detail = '') =>
  ({ id, outcome, token_id, name, detail, started_at: NOW - ago })
const RUNS = [
  run('r1', 'delivered', 480, 'wht_a', 'Price checker'),
  run('r2', 'disabled', 1500, 'wht_c', 'Form replies'),
  run('r3', 'unauthorized', 3000),
  run('r6', 'unauthorized', 4000, 'wht_b', 'Build results', 'Rejected: timestamp outside the allowed window'),
  run('r5', 'undelivered', 5400, 'wht_d', 'Training run', 'the chat this connection sends to is closed or gone; connect to another chat'),
  run('r4', 'delivered', 7200, 'wht_b', 'Build results'),
]

const tokens = scene === 'empty' ? [] : TOKENS
const switchOn = scene !== 'off'
const view = {
  enabled: switchOn && tokens.length > 0, switch_on: switchOn, has_tokens: tokens.length > 0,
  url: SEND_URL, slots: { in_use: 0, max: 6 },
  limits: {
    session_key_prefix: 'hook:', message_max: 49999, timeout_default: 599, timeout_max: 3593, max_concurrent: 6,
    body_max_bytes: 262144, signature_window_seconds: 300,
  },
  contexts: [], tokens, runs: scene === 'empty' ? [] : RUNS,
}

const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = String(input instanceof Request ? input.url : input)
  if (!url.includes('/api/')) return realFetch(input, init)
  const made = url.includes('/api/webhooks/tokens') && { id: 'wht_new', token: EXAMPLE_TOKEN, url: SEND_URL }
  const read = /\/api\/webhooks(\?|$)/.test(url) && view
  return new Response(JSON.stringify(made || read || {}), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

document.documentElement.dataset.theme = theme === 'light' ? 'kiro-light' : 'kiro-dark'
document.documentElement.dataset.mode = theme

store.dispatch(sseSlots([
  { key: 'chat-1', title: 'Holiday shopping' }, { key: 'chat-2', title: 'Release work' },
] as unknown as ChatSlot[]))

// `staleTime: Infinity` keeps the seeded snapshots: there is no gateway to refetch from.
const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false } } })
qc.setQueryDefaults(['webhooks'], { queryFn: () => view })
qc.setQueryData(['webhooks', 'settings'], view)
qc.setQueryData(['webhooks'], view)
qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, [{ slug: 'ada', name: 'ada', display_name: 'Ada' }])
qc.setQueryData(['agents-installed'], [{ name: 'reviewer' }, { name: 'writer' }])

const framed = (name: string, text: string) =>
  `[Webhook message from "${name}"]\nA program the user connected sent this.\nWhat the user asked for when this arrives: Tell me if the price drops below 200\n\n${text}\n[End of webhook message]`
const MESSAGES: ChatMessage[] = [
  { role: 'inject', cls: 'msg msg-u', content: framed('Price checker', 'Price of the red kettle is now **189**. It was 219 yesterday.'), meta: { injectKind: 'webhook', webhookLabel: 'Price checker' } } as ChatMessage,
  { role: 'assistant', cls: 'msg msg-a', content: 'The kettle dropped to 189, which is below your limit of 200.' } as ChatMessage,
]
const QUEUED = [{
  role: 'queued', cls: 'msg msg-queued', ts: '', content: framed('Build results', 'Build 42 failed in the lint step.'),
  meta: { queueId: 'q1', kind: 'webhook_message', webhookLabel: 'Build results' },
}] as ChatMessage[]

function ChatScene() {
  return (
    <div className="flex flex-col gap-4">
      {MESSAGES.map((m, index) => (
        <div key={index}>
          {resolveRenderer(m, defaultMessageRenderers)?.render(m, {
            index, messages: MESSAGES, running: false, key: `capture-${index}`, hideCardOwnedOAuth: false,
            autoDeniedIds: new Set<string>(),
            wrapper: children => <div className="flex max-w-[80%] flex-col items-start">{children}</div>,
            row: children => <div>{children}</div>,
          })}
        </div>
      ))}
      <QueueStack messages={QUEUED} onCancel={() => {}} onEdit={() => {}} onInterrupt={() => {}} />
    </div>
  )
}

function TrustScene() {
  const app = {
    name: 'price-watch', displayName: 'Price Watch', origin: 'registry' as const, retryInstalls: true,
    trustRepository: 'https://github.com/example/price-watch', ...trustGrants({ webhookConnections: true }),
  }
  return <TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />
}

/** What the app's page shows for the permission: its box, and the line of an update that holds it back. */
function AppScene() {
  return (
    <div className="flex flex-col gap-4 text-[13px]">
      <WebhookConnectionsBox />
      <WebhookConnectionsStaged />
    </div>
  )
}

const SCENES = new Map<string, ReactNode>([
  ['chat', <ChatScene />], ['trust', <TrustScene />], ['app', <AppScene />], ['advanced', <WebhooksPage />],
])

await initI18n()
if (lang !== 'en') await changeLanguage(lang)

createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <div className="min-h-screen bg-bg p-4 text-text sm:p-8">
          {/* The Settings content column's width, so wrapping matches the app. */}
          <div className={`flex flex-col gap-6 ${scene === 'advanced' ? 'h-[860px]' : 'max-w-[760px]'}`} data-capture-root>
            {SCENES.get(scene) ?? <WebhooksPanel />}
          </div>
        </div>
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
