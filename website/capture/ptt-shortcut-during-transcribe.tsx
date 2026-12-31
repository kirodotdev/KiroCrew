/**
 * Isolated capture entry for #53821 (part 3): the chat composer when a
 * push-to-talk shortcut (right Option, then Left Arrow before the cutoff) is
 * pressed while an earlier dictation is still being transcribed.
 *
 * WHY ISOLATED: the full SPA needs a live gateway, a microphone and a speech
 * backend. This mounts the REAL ChatInput under the REAL Composer root, whose
 * Voice atom runs useComposerVoice, useVoiceInput, useStreamingStt and
 * usePushToTalk. Only the edges are fakes: `/api/` fetches answer from
 * fixtures, the microphone is Chromium's fake device, and the speech socket
 * answers `ready`, streams one partial, and holds its final transcript after
 * the `stop` frame until the capture script calls `window.__pttCapture.finish()`.
 *
 * `window.__pttCapture` reports how many speech sockets opened, whether the page
 * closed a socket itself (a cancel), and whether the stop frame arrived.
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

const PARTIAL = 'Please list the newest'
const FINAL = 'Please list the newest files.'

const sockets: FakeSpeechSocket[] = []
const report = {
  sockets: 0,
  stopFrames: 0,
  clientClosed: 0,
  finish: () => {
    for (const s of sockets) s.deliverFinal()
  },
}
;(window as unknown as { __pttCapture: typeof report }).__pttCapture = report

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

/** A speech socket whose final transcript waits for the capture script. */
class FakeSpeechSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = 0
  binaryType = 'blob'
  stopped = false
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: ((ev: unknown) => void) | null = null
  onerror: ((ev: unknown) => void) | null = null
  constructor() {
    report.sockets += 1
    sockets.push(this)
    setTimeout(() => {
      if (this.readyState === 3) return
      this.readyState = 1
      this.emit({ type: 'ready' })
      setTimeout(() => this.emit({ type: 'partial', text: PARTIAL }), 100)
    }, 40)
  }
  private emit(msg: object) {
    if (this.readyState === 1) this.onmessage?.({ data: JSON.stringify(msg) })
  }
  send(data: unknown) {
    if (typeof data === 'string' && JSON.parse(data).type === 'stop') {
      this.stopped = true
      report.stopFrames += 1
    }
  }
  /** The server's answer to `stop`: the final segment, then the close. */
  deliverFinal() {
    if (this.readyState !== 1 || !this.stopped) return
    this.emit({ type: 'final', text: FINAL })
    this.readyState = 3
    setTimeout(() => this.onclose?.({}), 0)
  }
  close() {
    if (this.readyState === 3) return
    report.clientClosed += 1
    this.readyState = 3
    setTimeout(() => this.onclose?.({}), 0)
  }
}
;(window as unknown as { WebSocket: unknown }).WebSocket = FakeSpeechSocket

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function Scene() {
  const [draft, setDraft] = useState('')
  return (
    <div data-capture-root className="bg-bg text-text p-6 w-[900px]">
      <Composer slotKey="capture-53821-p3" value={draft} onChange={setDraft} voice={{ pushToTalk: true }}>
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
