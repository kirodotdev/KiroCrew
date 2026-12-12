/**
 * Isolated capture entry for ChatEmbed's uploading line (#48531).
 *
 * Mounts the REAL ChatEmbed inside the REAL AppApiProvider, the way an app
 * mounts it, with the upload path granted. Fetch is stubbed: the slot detail
 * loads fixed fake data and the upload never answers until it is aborted, so
 * the uploading line stays on screen as a stalled upload does.
 *
 * Query: ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { initI18n } from '../src/i18n/all'
import { AppApiProvider, ChatEmbed } from '../src/app-sdk/index'
import { COMPOSER_UPLOAD_PATH } from '../src/utils/composerUpload'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

const SLOT = 'chat-embed-upload-cancel-capture'
const transcript = {
  title: 'Interview notes',
  running: false,
  messages: [
    { role: 'user', content: 'Summarise the interview recording once it is attached.', cls: 'msg msg-u', ts: '2026-12-07T09:00:00Z' },
    { role: 'assistant', content: 'Attach the recording and I will write the summary.', cls: 'msg msg-a', ts: '2026-12-07T09:00:04Z' },
  ],
}

const realFetch = window.fetch.bind(window)
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const path = new URL(url, location.origin)
  if (path.pathname === `/api/chat/slots/${SLOT}`) {
    return new Response(JSON.stringify(transcript), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  if (path.pathname === COMPOSER_UPLOAD_PATH && init?.method === 'POST') {
    return new Promise<Response>((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
    })
  }
  if (path.pathname === '/api/chat' && init?.method === 'POST') {
    return new Response(JSON.stringify({ ok: true, queued: false, dispatched: true }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  return realFetch(input, init)
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <AppApiProvider
      appName="capture"
      allowedApiPaths={['/api/chat', COMPOSER_UPLOAD_PATH]}
      allowedEvents={[]}
      subscribeFn={() => () => {}}
      navigateFn={() => {}}
      notifyFn={() => {}}
    >
      <div data-capture-root style={{ width: 560, height: 420, margin: '16px auto', background: 'var(--bg)', padding: 16 }}>
        <ChatEmbed slotKey={SLOT} agent="notes" />
      </div>
    </AppApiProvider>
  </QueryClientProvider>,
)
