/**
 * Isolated capture entry for #53821: the chat composer right after a macOS word
 * jump (Option+Left Arrow) on the default push-to-talk key, bare right Option,
 * with speech-to-text on and its local model not downloaded yet.
 *
 * WHY ISOLATED: the full SPA needs a live gateway, a microphone and a speech
 * backend. This mounts the REAL ChatInput under the REAL Composer root, whose
 * Voice atom runs useComposerVoice, useVoiceInput, useStreamingStt and
 * usePushToTalk. Only the edges are fakes:
 * `/api/` fetches answer from fixtures, the speech socket answers every stream
 * with the `stt_model_missing` error frame the local backend sends, and the
 * page's microphone is Chromium's fake device. Nothing leaves the page.
 *
 * The capture script presses the keys. `window.__pttCapture` reports how many
 * speech sockets opened and how many stopped-dictation sounds were requested.
 *
 * Theme comes from the query string: ?theme=dark|light
 */
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import ChatInput from '../src/components/ChatInput'
import { Composer } from '../src/chat-core/composer/Composer'
import { savePttConfig } from '../src/lib/pushToTalk'
import '../src/index.css'

const theme = new URLSearchParams(location.search).get('theme') === 'light' ? 'light' : 'dark'
localStorage.setItem('mc-theme', theme)
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')
document.documentElement.setAttribute('data-mode', theme)

// The macOS default binding, so the run matches the report on any host.
savePttConfig({ enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 })

const report = { sockets: 0, sounds: 0 }
;(window as unknown as { __pttCapture: typeof report }).__pttCapture = report
window.addEventListener('mc-notification', e => {
  if ((e as CustomEvent<{ kind?: string }>).detail?.kind === 'dictation') report.sounds += 1
})

// STT on, local provider, streaming: the config the report describes.
const STT = { enabled: true, available: true, streaming: true, provider: 'local', streaming_providers: ['local'], dictation_panel: true }
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/config/stt')) {
    return Promise.resolve(new Response(JSON.stringify(STT), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  if (url.includes('/api/')) {
    const body = /commands|skills|agents|models|sessions|files|artifacts/.test(url) ? '[]' : '{}'
    return Promise.resolve(new Response(body, { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  return realFetch(input, init)
}) as typeof globalThis.fetch

/** The speech socket of a backend whose local model is not on disk yet. */
class ModelMissingSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = 0
  binaryType = 'blob'
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  constructor() {
    report.sockets += 1
    setTimeout(() => {
      if (this.readyState === 3) return
      this.readyState = 1
      this.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_model_missing', message: 'model missing' }) })
    }, 40)
  }
  send() {}
  close() {
    if (this.readyState === 3) return
    this.readyState = 3
    setTimeout(() => this.onclose?.({}), 0)
  }
}
;(window as unknown as { WebSocket: unknown }).WebSocket = ModelMissingSocket

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function Scene() {
  const [draft, setDraft] = useState('Ship the release notes after the review')
  return (
    <div data-capture-root className="bg-bg text-text p-6 w-[900px]">
      <Composer slotKey="capture-53821" value={draft} onChange={setDraft} voice={{ pushToTalk: true }}>
        <ChatInput value={draft} onChange={setDraft} onSend={() => setDraft('')} connected />
      </Composer>
    </div>
  )
}

await initI18n('en')
createRoot(document.getElementById('root')!).render(
  <Provider store={store}>
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <Scene />
      </MemoryRouter>
    </QueryClientProvider>
  </Provider>,
)
