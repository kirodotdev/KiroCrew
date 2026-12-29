/**
 * Failure surface for the feature-request flow's `api.sendChat` caller: its
 * transcript after a refused send, the optimistic user bubble with the error
 * row under it, rendered through the REAL row registry
 * (`createTranscriptRenderers` over `ChatMessageList`), so the frame shows
 * exactly what a reader sees.
 *
 * No Tailwind classes are hand-written here beyond ones already used under
 * `src/` (capture/ is outside the Tailwind content glob, so novel classes
 * would silently not compile — see transcript-row-style.tsx for the full
 * argument).
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { i18nT } from '../src/i18n/t'
import { store } from '../src/store'
import ChatMessageList from '../src/app-sdk/ChatMessageList'
import { createTranscriptRenderers } from '../src/pages/chat/transcriptRenderers'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') || 'dark'

document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

// The transcript's file and link previews are the network calls it makes, so
// those are the ones stubbed.
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.startsWith('/api/file-read')) {
    return Promise.resolve(new Response(null, { status: 200, headers: { 'X-Path-Kind': 'file' } }))
  }
  if (url.startsWith('/api/link-meta')) return Promise.resolve(Response.json({}))
  return realFetch(input as RequestInfo, init)
}) as typeof fetch

initI18n('en')

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

let seq = 0
const msg = (role: string, content: string): ChatMessage => ({
  role,
  content,
  cls: '',
  ts: `2026-08-17T00:00:${String(seq++).padStart(2, '0')}.000Z`,
})

function FeatureSite() {
  const renderers = createTranscriptRenderers({
    slot: 'main',
    onFileOpen: () => {},
    onFolderOpen: () => {},
    onOpenSubagentPanel: () => {},
    onToolDisclosureChange: () => {},
    toolDisclosure: {},
    appInPanel: false,
    onOpenApp: () => {},
  })
  // Exactly what the fixed flow leaves on screen: the optimistic bubble the
  // user's click produced, and the error row `reportFailedSend` appends with
  // the server's own reason, framed by the existing catalog entry.
  // (`setSlotRunning(false)` has no visual row — its effect is the ABSENCE of
  // the running footer here.)
  const messages: ChatMessage[] = [
    msg('user', "I'd like to request a feature"),
    msg('error', i18nT('pages.chatPage.send_failed_with_error', { error: 'slot agent mismatch' })),
  ]
  return (
    <div data-capture-root className="bg-bg text-text py-4" style={{ width: 760, ['--mc-content-width' as string]: '680px' }}>
      <ChatMessageList messages={messages} running={false} contentWidth="680px" renderers={renderers} />
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <FeatureSite />
      </Provider>
    </QueryClientProvider>
  </MemoryRouter>,
)
