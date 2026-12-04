/**
 * Capture entry for ChatEmbed's close chip (#47301): the real ChatEmbed under the real
 * AppApiProvider, fetch stubbed. `window.__closeOffers` holds each label the host's
 * `onCloseOffer` got; `window.__writes` counts every non-GET request.
 * Panes render solid, as the dashboard's index.html sets for most people.
 * Query: ?theme=dark|light  ?host=0 (no `onCloseOffer`)
 *        ?tone=default|neutral|danger (`closeChip`: none, "Hide chat", or "End session" in danger)
 * After the click the host replaces the embed with its own feedback panel.
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { initI18n } from '../src/i18n/all'
import { AppApiProvider, ChatEmbed } from '../src/app-sdk/index'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const withHost = params.get('host') !== '0'
const tone = params.get('tone') || 'default'
const CLOSE_CHIPS = {
  default: { chip: undefined, feedback: 'Chat closed' },
  neutral: { chip: { label: 'Hide chat' }, feedback: 'Chat hidden' },
  danger: { chip: { label: 'End session', tone: 'danger' as const }, feedback: 'Session ended' },
}
const closeCase = CLOSE_CHIPS[tone as keyof typeof CLOSE_CHIPS] ?? CLOSE_CHIPS.default

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.dataset.reduceTransparency = 'on'

declare global {
  interface Window { __closeOffers: string[]; __writes: number }
}
window.__closeOffers = []
window.__writes = 0

const SLOT = 'chat-embed-close-chip-capture'
const transcript = {
  title: 'Release checklist',
  running: false,
  messages: [
    { role: 'user', content: 'Tag the release once CI is green.', cls: 'msg msg-u', ts: '2026-12-04T09:00:00Z' },
    {
      role: 'assistant',
      content: 'Tagged v2.4.0 and pushed the tag. CI passed all nine jobs.\n[OPTIONS: Show the release notes]\n<!-- option-action:close=Release is tagged -->',
      cls: 'msg msg-a',
      ts: '2026-12-04T09:00:05Z',
    },
  ],
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.origin)
  const method = (init?.method || 'GET').toUpperCase()
  if (path.pathname.startsWith('/api/') && method !== 'GET') {
    window.__writes++
    return json({ ok: true })
  }
  if (path.pathname === `/api/chat/slots/${SLOT}`) return json(transcript)
  if (path.pathname === `/api/chat/slots/${SLOT}/question`) return json({ pending: [] })
  return realFetch(input, init)
}

function Host() {
  const [closed, setClosed] = useState<string | null>(null)
  const onCloseOffer = (label: string) => { window.__closeOffers.push(label); setClosed(label) }
  return (
    <div data-capture-root style={{ width: 560, height: 440, margin: '16px auto', background: 'var(--bg)', padding: 16, display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ flex: 1, minHeight: 0 }}>
        {closed === null
          ? <ChatEmbed slotKey={SLOT} {...(withHost ? { onCloseOffer, closeChip: closeCase.chip } : {})} />
          : (
            <div data-host-feedback style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--text)', fontSize: 14 }}>
              {closeCase.feedback}
            </div>
          )}
      </div>
      <div data-host-status style={{ color: 'var(--text-muted)', fontSize: 12 }}>
        {closed === null ? 'App: chat open' : `App: onCloseOffer("${closed}")`}
      </div>
    </div>
  )
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <AppApiProvider
      appName="capture"
      allowedApiPaths={['/api/chat']}
      allowedEvents={[]}
      subscribeFn={() => () => {}}
      navigateFn={() => {}}
      notifyFn={() => {}}
    >
      <Host />
    </AppApiProvider>
  </QueryClientProvider>,
)
