/**
 * Isolated capture entry for ChatEmbed's note chip (#46570).
 *
 * Mounts the REAL ChatEmbed inside the REAL AppApiProvider, the way an app
 * mounts it. Fetch is stubbed: the slot's newest reply offers one option and a
 * note (`<!-- option-action:note=… -->`), and the note route answers as the
 * scene asks. An accepted note appends the row the real route writes, so the
 * next poll shows it. `window.__notePosts` and `window.__chatPosts` count the
 * requests.
 *
 * Panes render solid, as the dashboard's index.html does for anyone who has not
 * turned on Translucent panels; this page does not load index.html.
 *
 * Query: ?theme=dark|light  ?refuse=1 (the note route answers 409, so the
 * chip's failure notice shows)  ?glass=1 (the opt-in Liquid Glass material)
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { initI18n } from '../src/i18n/all'
import { AppApiProvider, ChatEmbed } from '../src/app-sdk/index'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'
const refuse = params.get('refuse') === '1'
const glass = params.get('glass') === '1'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.dataset.reduceTransparency = glass ? 'off' : 'on'

declare global {
  interface Window { __notePosts: number; __chatPosts: number }
}
window.__notePosts = 0
window.__chatPosts = 0

const SLOT = 'chat-embed-note-chip-capture'
const transcript: { title: string, running: boolean, messages: Record<string, unknown>[] } = {
  title: 'Release checklist',
  running: false,
  messages: [
    { role: 'user', content: 'Is the release branch ready to tag?', cls: 'msg msg-u', ts: '2026-12-03T09:00:00Z' },
    {
      role: 'assistant',
      content: 'Not yet. CI is still running on the release branch, and two of its nine jobs have not finished.\n[OPTIONS: Show the failing job log]\n<!-- option-action:note=Wait for CI -->',
      cls: 'msg msg-a',
      ts: '2026-12-03T09:00:05Z',
    },
  ],
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.origin)
  if (path.pathname === `/api/chat/slots/${SLOT}`) return json(transcript)
  if (path.pathname === `/api/chat/slots/${SLOT}/question`) return json({ pending: [] })
  if (path.pathname === `/api/chat/slots/${SLOT}/note` && init?.method === 'POST') {
    window.__notePosts++
    if (refuse) return json({ error: 'the offer is no longer current', code: 'option_action_stale' }, 409)
    const { content } = JSON.parse(String(init.body))
    transcript.messages.push({
      role: 'inject',
      content,
      cls: 'reconcile-note',
      ts: '2026-12-03T09:00:20Z',
      meta: { noteSession: SLOT, optionAction: 'note' },
    })
    return json({ ok: true, appended: true, visibleDeferred: false })
  }
  if (path.pathname === '/api/chat' && init?.method === 'POST') {
    window.__chatPosts++
    return json({ ok: true, queued: false, dispatched: true })
  }
  return realFetch(input, init)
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
      <div data-capture-root style={{ width: 560, height: 420, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
        <ChatEmbed slotKey={SLOT} />
      </div>
    </AppApiProvider>
  </QueryClientProvider>,
)
