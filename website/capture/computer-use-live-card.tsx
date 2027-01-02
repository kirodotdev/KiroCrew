/**
 * Isolated capture entry for the computer use live card in the chat: a user message,
 * the turn's Computer Use calls (the real tool rows, read from the store) and the card
 * `TurnBlock` places after them. The live stream's frames go straight into
 * `computerUseLiveStore`, the relayed screenshot through the window event the socket
 * raises, and the two owner-only routes are answered here, so the scene needs no
 * gateway. The frames are drawn in the page (a small editor window, JPEG-encoded by a
 * canvas). The card, its parts, the hook, the stylesheet and the theme tokens are the
 * shipped ones.
 *
 * Scenes: ?scene=live | paused | another | stale | stopped-off | stopped-disabled | back-on | off | relay
 *         | reason-<reason> | unsupported | waiting | waiting-off | first-shot | first-denied | first-check | first-no-desktop | busy | ended
 *         | expanded | sticky | stacked | away | refit | record | compare
 * Theme:  &theme=dark|light; language: &lang=<locale>, English by default.
 *
 * `waiting` is a running turn before its first picture with the live view on, and
 * `waiting-off` the same turn with the live view off: neither has a relayed screenshot.
 * `another` is a live frame whose stream waits while another chat's tick is held, and
 * `stale` a live frame the card no longer updates: its stream ended with no reason to
 * name (the card stopped watching), so the footer gives only the picture and its time.
 *
 * `stopped-off` and `stopped-disabled` are a live frame whose stream ended because the live
 * view or Computer Use was turned off. `back-on` goes on from `stopped-off`: the person
 * leaves the chat, turns the live view on and comes back, and the agent has not acted
 * since, so the line says the view is on. `unsupported` is a desktop that cannot stream, over
 * the agent's screenshot, `reason-<reason>` a live frame over that wire reason (`screen_locked`,
 * `not_driving` and so on; `&expand=1` opens it full screen,
 * `&app=1` shows it in the Mac app that offers the desktop agent's setup), and `first-shot` waits for that screenshot before the first frame.
 * `first-denied`, `first-check` and `first-no-desktop` are the first seconds of a run whose frames cannot leave: no
 * picture can come and no stream runs, so the empty picture drops its "yet" and its tip.
 *
 * `compare` puts a browser turn with its live card above the desktop turn, both
 * running, only so the two cards can be read side by side. `sticky` puts the chat in
 * a scroller under a stand-in title row marked as the transcript's top overlay, with
 * room below the card to scroll past it. `record` keeps the stream painting until the
 * capture script ends the turn (`window.__capFinish`), for a recording.
 *
 * Three scenes belong to `capture-computer-use-live-card-fit.mjs`. `stacked` is a split
 * view of two panes, one above the other, each with its own scroller and the lower one's
 * prompt pinned (stand-ins with the chat's markers). `away` has the live view off and
 * starts in another chat: this chat's turn takes its screenshot there, then the person
 * comes back. `refit` is the live card in a scroller over one row whose height the script
 * sets (`window.__capRow`).
 */
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { combineReducers, configureStore } from '@reduxjs/toolkit'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n/all'
import dashboardReducer from '../src/store/dashboardSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import chatReducer from '../src/store/chatSlice'
import instancesReducer from '../src/store/instancesSlice'
import { store as realStore } from '../src/store'
import ChatMessageList from '../src/app-sdk/ChatMessageList'
import { createTranscriptRenderers } from '../src/pages/chat/transcriptRenderers'
import TurnBlock from '../src/pages/chat/TurnBlock'
import ToolCallLine from '../src/pages/chat/ToolCallLine'
import type { DisplayItem, TurnItem } from '../src/pages/chat/types'
import type { ChatMessage } from '../src/types'
import { computerUseLiveStore } from '../src/hooks/useComputerUseLive'
import { encodeLiveFrame } from '../src/live/liveFrame'
import { browserLiveStore } from '../src/hooks/useBrowserLive'
import type { DecodedBrowserFrame } from '../src/hooks/useBrowserLive.frame'
import { PREVIEW_ASK_KIRO_CREW, setPreviewFlag } from '../src/utils/previewFlags'
import '../src/index.css'

const params = new URLSearchParams(location.search)
initI18n(params.get('lang') || 'en')
const scene = params.get('scene') || 'live'
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', `kiro-${theme}`)
document.documentElement.setAttribute('data-mode', theme)

const SLOT = 'dashboard:s1'
const LIVE_KEY = 's1'

// The two owner-only routes, answered as the gateway would: an owner's watch, or the
// refusal a view that is off gets.
const realFetch = globalThis.fetch.bind(globalThis)
globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (url.includes('/api/computer-use/live/visibility')) {
    if (scene === 'off' || scene === 'waiting-off' || scene === 'away') return Promise.resolve(Response.json({ ok: false, code: 'live_off' }, { status: 403 }))
    const body = JSON.parse(String(init?.body ?? '{}')) as { visible?: boolean }
    return Promise.resolve(Response.json({ ok: true, session_key: LIVE_KEY, visible: body.visible === true, heartbeat_s: 10 }))
  }
  if (url.includes('/api/computer-use/live/ack')) return Promise.resolve(Response.json({ ok: true, acked: true }))
  if (url.includes('/api/file-read')) return Promise.resolve(new Response(null, { status: 200, headers: { 'X-Path-Kind': 'file' } }))
  if (url.includes('/api/link-meta')) return Promise.resolve(Response.json({}))
  return realFetch(input as RequestInfo, init)
}) as typeof fetch

browserLiveStore.__setWritesForTests({
  ack: async () => ({}), visibility: async () => ({}), claim: async () => ({}),
  release: async () => ({}), input: async () => ({}), open: async () => ({}),
})

// The desktop agent's Mac app: the one window whose Settings show that agent's setup.
if (params.get('app') === '1') {
  setPreviewFlag(PREVIEW_ASK_KIRO_CREW, true)
  window.desktopAgentAPI = { getConfig: async () => ({ enabled: false, hotkey: '', suggested: 'Alt+Space', offered: true }) } as unknown as DesktopAgentAPI
}

let seq = 0
const ts = () => `2026-12-20T09:00:${String(seq++).padStart(2, '0')}.000Z`
const user = (text: string): ChatMessage => ({ role: 'user', content: text, cls: '', ts: ts() })
const call = (id: string, tool: string, label: string): ChatMessage =>
  ({ role: 'tool', content: `🔧 ${label}`, cls: '', ts: ts(), meta: { tool_call_id: id, tool_name: tool } })
const entry = (id: string, text: string, purpose: string, output: string | null) =>
  ({ type: 'tool', tool_call_id: id, text, purpose, input: '{}', output, ts: Date.now() - 4_000 })

const DESKTOP_ASK = user('Open TextEdit and write up the notes from this morning')
const EARLIER = [
  user('What is on my calendar this morning?'),
  { role: 'assistant', content: 'Two meetings: a design review at 9:30 and the team sync at 11:00. Both are in the main room.', cls: '', ts: ts() } as ChatMessage,
]
const EARLIER_TOO = [
  user('Which of the two needs slides?'),
  { role: 'assistant', content: 'Only the design review. The deck from last week covers it, with two pages to update.', cls: '', ts: ts() } as ChatMessage,
]
const DESKTOP_ROWS = [
  call('cu-1', 'computer_get_state', 'computer_get_state TextEdit'),
  call('cu-2', 'computer_click', 'computer_click'),
  call('cu-3', 'computer_type_text', 'computer_type_text'),
]
const BROWSER_ASK = user('Draw a small house in jspaint.app')
const BROWSER_ROWS = [call('br-1', 'browser', 'browser navigate https://jspaint.app/'), call('br-2', 'browser', 'browser click')]

const rootReducer = combineReducers({ dashboard: dashboardReducer, notifications: notificationsReducer, chat: chatReducer, instances: instancesReducer })
const base = realStore.getState()
const store = configureStore({
  reducer: rootReducer,
  preloadedState: {
    ...base,
    chat: {
      ...base.chat,
      activeSlot: SLOT,
      slotRunning: true,
      messages: [BROWSER_ASK, ...BROWSER_ROWS, DESKTOP_ASK, ...DESKTOP_ROWS],
      toolLog: [
        entry('br-1', 'browser', 'Open the paint program', 'ok'),
        entry('br-2', 'browser', 'Pick the rectangle tool', null),
        entry('cu-1', 'computer_get_state', 'Read the TextEdit window', 'ok'),
        entry('cu-2', 'computer_click', 'Click into the document', 'ok'),
        // The last call returned in an ended turn, and in one that left the window: the gateway
        // says `not_driving` seconds after it. Any other running turn's is still out.
        entry('cu-3', 'computer_type_text', 'Type the notes', scene === 'ended' || scene === 'reason-not_driving' ? 'ok' : null),
      ],
    },
  },
})

const renderers = createTranscriptRenderers({
  slot: SLOT, onFileOpen: () => {}, onFolderOpen: () => {}, onOpenSubagentPanel: () => {},
  onToolDisclosureChange: () => {}, toolDisclosure: {}, appInPanel: false, onOpenApp: () => {},
})

/** A tool row as the transcript draws it: the shipped line in the column's row. */
const renderItem = (it: TurnItem) => it.kind === 'single' && it.msg.role === 'tool'
  ? (
    <div key={it.msg.meta?.tool_call_id as string} className="px-4 mx-auto w-full py-0" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <ToolCallLine message={it.msg} slot={SLOT} />
    </div>
  )
  : null
const turnOf = (rows: ChatMessage[], complete: boolean): Extract<DisplayItem, { kind: 'turn' }> =>
  ({ kind: 'turn', complete, items: rows.map((msg, idx) => ({ kind: 'single', msg, idx })) })

/** A 1280x800 editor window: the window the agent drives. */
function drawDesktop(lines: number): HTMLCanvasElement {
  const c = document.createElement('canvas')
  c.width = 1280
  c.height = 800
  const g = c.getContext('2d')!
  g.fillStyle = '#ffffff'
  g.fillRect(0, 0, 1280, 800)
  g.fillStyle = '#e9e9eb'
  g.fillRect(0, 0, 1280, 56)
  ;[['#ff5f57', 28], ['#febc2e', 54], ['#28c840', 80]].forEach(([fill, x]) => {
    g.fillStyle = fill as string
    g.beginPath(); g.arc(x as number, 28, 8, 0, Math.PI * 2); g.fill()
  })
  g.fillStyle = '#3c3c43'
  g.font = '600 22px -apple-system, system-ui, sans-serif'
  g.textAlign = 'center'
  g.fillText('Notes.txt', 640, 36)
  g.fillStyle = '#f4f4f6'
  g.fillRect(0, 56, 1280, 48)
  g.fillStyle = '#d6d6da'
  for (let i = 0; i < 6; i += 1) g.fillRect(28 + i * 64, 68, 48, 24)
  g.fillRect(0, 104, 1280, 1)
  const text = [
    'Notes from this morning',
    '',
    '- Show the desktop view as a card in the chat',
    '- One shell for the browser card and the desktop card',
    '- Stream on macOS, Windows and Linux X11',
    '- One shared budget for every stream',
  ]
  g.textAlign = 'left'
  g.fillStyle = '#1d1d1f'
  text.slice(0, lines).forEach((line, i) => {
    g.font = i === 0 ? '600 30px -apple-system, system-ui, sans-serif' : '26px -apple-system, system-ui, sans-serif'
    g.fillText(line, 72, 176 + i * 52)
  })
  const caretLine = Math.max(0, Math.min(lines, text.length) - 1)
  const caretX = 72 + g.measureText(text[caretLine] ?? '').width + 4
  g.fillStyle = '#0a84ff'
  g.fillRect(caretX, 152 + caretLine * 52, 3, 32)
  return c
}

async function jpegOf(c: HTMLCanvasElement): Promise<Uint8Array> {
  const blob: Blob = await new Promise(r => c.toBlob(b => r(b!), 'image/jpeg', 0.8))
  return new Uint8Array(await blob.arrayBuffer())
}

let liveSeq = 0
async function pushLiveFrame(lines: number) {
  liveSeq += 1
  const header = { type: 'computer_use_live_frame', session_key: LIVE_KEY, stream: 'st1', seq: liveSeq, w: 1280, h: 800, app: 'TextEdit' }
  computerUseLiveStore.applyBinary(encodeLiveFrame(header, await jpegOf(drawDesktop(lines))))
}

function pushRelayFrame(lines: number) {
  const data = drawDesktop(lines).toDataURL('image/jpeg', 0.8).split(',')[1]
  window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data, format: 'jpeg', width: 1280, height: 800, session_key: SLOT, app: 'TextEdit', ts: Date.now() / 1000 } }))
}

/** The browser card's frame, as the browser card capture draws it. */
async function browserFrame(n: number): Promise<DecodedBrowserFrame> {
  const c = document.createElement('canvas')
  c.width = 1280
  c.height = 800
  const g = c.getContext('2d')!
  g.fillStyle = '#808080'; g.fillRect(0, 0, 1280, 800)
  g.fillStyle = '#d4d0c8'; g.fillRect(0, 0, 1280, 28); g.fillRect(0, 28, 70, 772)
  g.fillStyle = '#ffffff'; g.fillRect(80, 36, 900, 500)
  g.fillStyle = '#ff0000'; g.fillRect(300, 250, 320, 220)
  g.fillStyle = '#0000ff'; g.beginPath(); g.moveTo(280, 250); g.lineTo(460, 120); g.lineTo(640, 250); g.closePath(); g.fill()
  return { header: { type: 'browser_frame', session_key: SLOT, seq: n, w: 1280, h: 800, mask: [] }, jpeg: await jpegOf(c), receivedAt: 1000 + n * 120 }
}

let finish: (() => void) | null = null
let comeBack: (() => void) | null = null
let goAway: (() => void) | null = null

function App() {
  const [complete, setComplete] = useState(false)
  const [away, setAway] = useState(scene === 'away')
  useEffect(() => { finish = () => setComplete(true); comeBack = () => setAway(false); goAway = () => setAway(true) }, [])
  const compare = scene === 'compare'
  const rows = (
    <>
      {compare && (
        <>
          <ChatMessageList messages={[BROWSER_ASK]} running contentWidth="760px" renderers={renderers} />
          <TurnBlock turn={turnOf(BROWSER_ROWS, false)} renderItem={renderItem} browserLiveSessionKey={SLOT} />
        </>
      )}
      <ChatMessageList messages={[DESKTOP_ASK]} running contentWidth="760px" renderers={renderers} />
      <TurnBlock turn={turnOf(DESKTOP_ROWS, complete)} renderItem={renderItem} browserLiveSessionKey={SLOT} />
    </>
  )
  if (scene === 'stacked') {
    const pane = (name: string, pinned: string | null) => (
      <div data-chat-pane={name === 'lower' ? 'focused' : ''} data-testid={`capture-pane-${name}`} className="relative border-b border-border" style={{ height: '50%' }}>
        <div data-transcript-top-overlay="" className="absolute top-0 left-0 right-0 z-[45] flex items-center h-10 px-5 bg-bg border-b border-border text-[13px] font-semibold">{name === 'upper' ? 'Notes from this morning' : 'Calendar'}</div>
        {pinned && <div data-testid="pinned-prompt" className="absolute rounded-lg border border-border bg-card shadow-sm" style={{ top: 48, left: 186, right: 186, zIndex: 44, padding: '10px 16px', fontSize: 13 }}>{pinned}</div>}
        <div data-testid={`capture-scroller-${name}`} style={{ height: '100%', overflowY: 'auto' }}>
          <div style={{ height: name === 'upper' ? 48 : 104 }} />
          {name === 'upper' ? rows : <ChatMessageList messages={[...EARLIER.slice(1), ...EARLIER_TOO]} running={false} contentWidth="760px" renderers={renderers} />}
        </div>
      </div>
    )
    return (
      <div data-capture-root className="bg-bg text-text" style={{ height: '100vh', ['--mc-content-width' as string]: '760px' }}>
        {pane('upper', null)}
        {pane('lower', 'What is on my calendar this morning?')}
      </div>
    )
  }
  if (away) {
    return (
      <div data-capture-root data-testid="capture-other-chat" className="bg-bg text-text" style={{ minHeight: '100vh', paddingTop: 12, ['--mc-content-width' as string]: '760px' }}>
        <ChatMessageList messages={EARLIER} running={false} contentWidth="760px" renderers={renderers} />
      </div>
    )
  }
  if (scene === 'refit') {
    return (
      <div data-capture-root className="bg-bg text-text" style={{ height: '100vh', ['--mc-content-width' as string]: '760px' }}>
        <div data-testid="capture-scroller" style={{ height: '100%', overflowY: 'auto', paddingBottom: 120 }}>
          <ChatMessageList messages={EARLIER} running={false} contentWidth="760px" renderers={renderers} />
          {rows}
          <div data-testid="capture-row" style={{ height: 100 }} />
        </div>
      </div>
    )
  }
  if (scene === 'sticky') {
    return (
      <div data-capture-root className="bg-bg text-text relative" style={{ height: '100vh', ['--mc-content-width' as string]: '760px' }}>
        {/* A stand-in for the chat's title row, marked as the transcript's top overlay. */}
        <div data-transcript-top-overlay="" className="absolute top-0 left-0 right-0 z-[45] flex items-center h-14 px-5 bg-bg border-b border-border text-[15px] font-semibold">Notes from this morning</div>
        <div data-testid="capture-scroller" style={{ height: '100%', overflowY: 'auto' }}>
          <div className="h-16" />
          <ChatMessageList messages={EARLIER} running={false} contentWidth="760px" renderers={renderers} />
          {rows}
          <div style={{ height: 900 }} />
        </div>
      </div>
    )
  }
  return (
    <div data-capture-root className="bg-bg text-text" style={{ minHeight: '100vh', paddingTop: 12, paddingBottom: 24, ['--mc-content-width' as string]: '760px' }}>
      {rows}
    </div>
  )
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <App />
      </Provider>
    </QueryClientProvider>
  </MemoryRouter>,
)

const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))
const card = () => document.querySelector('[data-testid="computer-use-live-card"]')
const painted = () => (document.querySelector('[data-testid="cu-live-canvas"]') as HTMLCanvasElement | null)?.width === 1280

async function waitFor(ok: () => boolean, step: () => Promise<void> | void = () => {}) {
  for (let i = 0; i < 100 && !ok(); i += 1) {
    await step()
    await sleep(100)
  }
  if (!ok()) throw new Error(`scene ${scene}: the card never reached its state`)
}

if (scene === 'away') {
  // This chat's agent takes its screenshot while the person reads another chat.
  await waitFor(() => document.querySelector('[data-testid="capture-other-chat"]') !== null)
  pushRelayFrame(4)
  await sleep(300)
  comeBack?.()
}
await waitFor(() => card() !== null)
if (scene === 'compare') {
  browserLiveStore.applyEvent({ session_key: SLOT, turn_id: 'turn-b', url: 'https://jspaint.app/', title: 'untitled - Paint', browser: 'user_chrome', headless: false, rung: 0, fps: 30, state: 'live', steps: [], step: { index: 1, label: 'Pick the rectangle tool' } })
  browserLiveStore.applyFrame(await browserFrame(1))
}
if (scene === 'off' || scene === 'relay') {
  await sleep(300)
  pushRelayFrame(4)
  await waitFor(() => card()?.getAttribute('data-state') === scene)
} else if (scene === 'away') {
  // The script reads which picture the card came back with.
  await waitFor(() => card()?.getAttribute('data-state') === 'off')
} else if (scene === 'waiting' || scene === 'waiting-off') {
  // No picture at all: no relayed screenshot and no live frame.
  await sleep(300)
  await waitFor(() => card()?.getAttribute('data-state') === (scene === 'waiting' ? 'waiting' : 'off'))
} else if (scene === 'busy' || scene.startsWith('first-') || scene === 'unsupported') {
  await sleep(300)
  if (scene === 'unsupported') pushRelayFrame(4)
  const reason = { busy: 'busy', unsupported: 'unsupported', 'first-denied': 'observation_withheld', 'first-check': 'check_pending', 'first-no-desktop': 'no_desktop_session' }[scene] ?? 'consent_pending'
  computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: '', state: 'ended', reason })
  await waitFor(() => card()?.getAttribute('data-state') === 'paused')
} else if (scene === 'record') {
  // Typing, a line every 600 ms, until the capture script ends the turn.
  let lines = 1
  let typing = true
  ;(window as unknown as { __capFinish: () => void }).__capFinish = () => { typing = false; finish?.() }
  await waitFor(painted, () => pushLiveFrame(lines))
  void (async () => { while (typing) { lines = (lines % 6) + 1; await pushLiveFrame(lines); await sleep(600) } })()
} else {
  if (scene === 'back-on') { await sleep(300); pushRelayFrame(4) }
  await waitFor(painted, () => pushLiveFrame(scene === 'ended' ? 6 : 5))
  // The scenes whose frame stays under a stream that is no longer live: its state and reason.
  const STILL: Record<string, [string, string]> = {
    paused: ['paused', 'secure_field'],
    another: ['paused', 'another_window'],
    stale: ['ended', 'not_watched'],
    'stopped-off': ['ended', 'live_off'],
    'back-on': ['ended', 'live_off'],
    'stopped-disabled': ['ended', 'disabled'],
  }
  const still = scene.startsWith('reason-') ? ['paused', scene.slice('reason-'.length)] : STILL[scene]
  const stop = async () => {
    if (!still) return
    computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: still[0], reason: still[1] })
    await waitFor(() => card()?.getAttribute('data-state') === 'paused')
  }
  await stop()
  if (scene === 'back-on') {
    goAway?.()
    await waitFor(() => document.querySelector('[data-testid="capture-other-chat"]') !== null)
    comeBack?.()
    // The script reads what the card says once its first post is answered.
    await waitFor(() => card() !== null)
    await sleep(600)
  }
  if (scene === 'ended') {
    finish?.()
    await waitFor(() => card()?.getAttribute('data-state') === 'ended')
  }
  if (scene === 'expanded' || params.get('expand') === '1') {
    ;(document.querySelector('[data-testid="cu-live-expand"]') as HTMLElement).click()
    await waitFor(() => document.querySelector('[data-testid="cu-live-sheet"]') !== null)
    // The sheet's own canvas needs a frame, which reads as live until the stream says again.
    await pushLiveFrame(5)
    await sleep(300)
    await stop()
  }
}
await sleep(400)
document.documentElement.setAttribute('data-capture-ready', '1')
