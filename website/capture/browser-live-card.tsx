/**
 * Isolated capture entry for the live-browser card (RFC: live browser in chat,
 * section 5). The card's state comes from `browser_live` websocket events and
 * binary frames; here both are fed straight into the live-browser store, with a
 * frame drawn in-browser (a small page mock, JPEG-encoded by a canvas) so the
 * scene needs no gateway, no relay and no Chrome. The card, its views, the
 * canvas painter, the stylesheet and the theme tokens are the shipped ones.
 *
 * Scenes: ?scene=allow | live | hover | takeover | done | lapsed | login | error
 *         | cut (a turn that was cut and goes on, now at a sign-in page)
 * Add &readonly=1 for a read-only app's chat (no Take over, Open live or Open in),
 * &sheet=1 to open the big view on the live turn, and &hint=1 to open its "Read only" hint.
 * Theme:  &theme=dark|light
 *
 * `hover` is the live card with the hover overlay forced on (the harness adds a
 * class the overlay also answers to), since a headless pointer hover is not a
 * reliable thing to screenshot. `lapsed` is a finished card whose ask ran out;
 * &sheet=1 on it opens the big view with the row in it. A press on "Ask me again" is
 * answered with a reached usage limit.
 */
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

import { initI18n } from '../src/i18n'
import { browserLiveStore } from '../src/hooks/useBrowserLive'
import { browserStageStore } from '../src/hooks/useBrowserLive.stage'
import type { DecodedBrowserFrame } from '../src/hooks/useBrowserLive.frame'
import BrowserLiveCard from '../src/pages/chat/BrowserLiveCard'
import TurnBlock from '../src/pages/chat/TurnBlock'
import type { TurnItem } from '../src/pages/chat/types'
import '../src/index.css'

initI18n('en')

const params = new URLSearchParams(location.search)
const scene = params.get('scene') || 'live'
document.documentElement.setAttribute('data-theme', params.get('theme') || 'dark')

const S = 'slot:capture'
// `&readonly=1`: a read-only app's chat on a store page, whose steps are reads only.
const RO = params.get('readonly') === '1'
const STEPS = RO
  ? ['Open shop.example/boots', 'Read the product list', 'Open the trail boot page', 'Read the price and stock', 'Read the reviews', 'Screenshot']
  : ['Open jspaint.app', 'Pick the rectangle tool', 'Draw the walls', 'Draw the roof', 'Door and windows', 'Screenshot']

// The card's writes are stubbed: nothing here has a gateway to post to.
browserLiveStore.__setWritesForTests({
  ack: async () => ({}), visibility: async () => ({}), claim: async () => ({}),
  release: async () => ({}), input: async () => ({}), open: async () => ({}),
  answer: async () => ({ ok: false, error: 'usage_limit' }),
})

/** A 1280x800 "page": the paint program's chrome and a little house. */
/** A 1280x800 store product page: header, picture, name, price, stock line. */
function drawStore(g: CanvasRenderingContext2D) {
  g.fillStyle = '#ffffff'; g.fillRect(0, 0, 1280, 800)
  g.fillStyle = '#1f3b2d'; g.fillRect(0, 0, 1280, 64)
  g.fillStyle = '#ffffff'; g.font = 'bold 28px sans-serif'; g.fillText('shop.example', 40, 42)
  g.fillStyle = '#e8e4dc'; g.fillRect(60, 110, 520, 520)
  g.fillStyle = '#6b4a2b'; g.beginPath(); g.moveTo(140, 520); g.lineTo(500, 520); g.lineTo(500, 450); g.lineTo(330, 300); g.lineTo(200, 300); g.lineTo(140, 450); g.closePath(); g.fill()
  g.fillStyle = '#222222'; g.font = 'bold 40px sans-serif'; g.fillText('Trail boot, waterproof', 640, 170)
  g.fillStyle = '#1f6f43'; g.font = 'bold 44px sans-serif'; g.fillText('$119.00', 640, 250)
  g.fillStyle = '#555555'; g.font = '26px sans-serif'; g.fillText('In stock · sizes 7-13', 640, 310)
  g.fillText('★★★★☆  212 reviews', 640, 360)
}

async function mockFrame(seq: number, withSun: boolean): Promise<DecodedBrowserFrame> {
  const c = document.createElement('canvas')
  c.width = 1280
  c.height = 800
  const g = c.getContext('2d')!
  if (RO) return encodeFrame(c, seq, g)
  g.fillStyle = '#808080'
  g.fillRect(0, 0, 1280, 800)
  g.fillStyle = '#d4d0c8'
  g.fillRect(0, 0, 1280, 28)
  g.fillRect(0, 28, 70, 772)
  g.fillStyle = '#ffffff'
  g.fillRect(80, 36, 900, 500)
  g.fillStyle = '#ff0000'
  g.fillRect(300, 250, 320, 220)
  g.fillStyle = '#0000ff'
  g.beginPath(); g.moveTo(280, 250); g.lineTo(460, 120); g.lineTo(640, 250); g.closePath(); g.fill()
  g.fillStyle = '#80ffff'
  g.fillRect(330, 290, 70, 60); g.fillRect(520, 290, 70, 60)
  g.fillStyle = '#804000'
  g.fillRect(430, 350, 60, 120)
  if (withSun) { g.fillStyle = '#ffff00'; g.beginPath(); g.arc(860, 130, 50, 0, Math.PI * 2); g.fill() }
  return encodeFrame(c, seq)
}

async function encodeFrame(c: HTMLCanvasElement, seq: number, store?: CanvasRenderingContext2D): Promise<DecodedBrowserFrame> {
  if (store) drawStore(store)
  const blob: Blob = await new Promise(r => c.toBlob(b => r(b!), 'image/jpeg', 0.7))
  return {
    header: { type: 'browser_frame', session_key: S, seq, w: 1280, h: 800, mask: [] },
    jpeg: new Uint8Array(await blob.arrayBuffer()),
    receivedAt: 1000 + seq * 120,
  }
}

const base = {
  session_key: S, turn_id: 'turn-1',
  url: RO ? 'https://shop.example/p/trail-boot' : 'https://jspaint.app/',
  title: RO ? 'Trail boot, waterproof' : 'untitled - Paint',
  browser: 'user_chrome', headless: false, rung: 0, fps: 58,
  // `&readonly=1`: a read-only app's chat (`permissions.browserReadOnly`).
  ...(params.get('readonly') === '1' ? { read_only: true, tab: 'open' } : {}),
}
const steps = (doneUpTo: number) => STEPS.map((label, i) => ({ label, status: i < doneUpTo ? 'done' : i === doneUpTo ? 'active' : 'pending' }))

async function seed() {
  switch (scene) {
    case 'allow':
      browserLiveStore.applyEvent({ ...base, state: 'waiting_allow', title: '', steps: [] })
      return false
    case 'done':
    case 'lapsed':
      browserLiveStore.applyEvent({ ...base, state: 'live', steps: steps(5), step: { index: 5, label: 'Screenshot' } })
      for (let i = 1; i <= 6; i++) browserLiveStore.applyFrame(await mockFrame(i, i > 3))
      browserLiveStore.applyEvent({ ...base, state: 'done', steps: STEPS.map(label => ({ label, status: 'done' })), ...(scene === 'lapsed' ? { ask_lapsed: { id: 'a1', kind: 'credentials' } } : {}) })
      return true
    case 'error':
      browserLiveStore.applyEvent({ ...base, state: 'live', steps: steps(2), step: { index: 2, label: 'Draw the walls' } })
      browserLiveStore.applyFrame(await mockFrame(1, false))
      browserLiveStore.applyEvent({ ...base, state: 'error', detail: 'Chrome closed the remote debugging port' })
      return true
    case 'login':
      browserLiveStore.applyEvent({ ...base, state: 'login_needed', url: 'https://github.com/login', title: 'Sign in to GitHub', steps: steps(1), step: { index: 1, label: 'Open the sign-in page' } })
      browserLiveStore.applyFrame(await mockFrame(1, false))
      return true
    case 'takeover':
      browserLiveStore.applyEvent({ ...base, state: 'in_control', steps: steps(3), step: { index: 3, label: 'Draw the roof' } })
      browserLiveStore.applyFrame(await mockFrame(1, true))
      return true
    default:
      browserLiveStore.applyEvent({ ...base, state: 'live', steps: steps(3), step: { index: 3, label: RO ? 'Read · price and stock' : 'Click · polygon tool → draw the roof' } })
      browserLiveStore.applyFrame(await mockFrame(1, false))
      return true
  }
}

/** `cut`: a turn whose agent was cut off and goes on, so it has a browser record for each part. */
const call = (id: string, idx: number): TurnItem => ({ kind: 'single', idx, msg: { role: 'tool', content: 'browser', cls: '', ts: String(Date.now() / 1000), meta: { tool_call_id: id, tool_name: 'browser' } } })
const cutRows = [call('before', 0), { kind: 'single', idx: 1, msg: { role: 'inject', content: '', cls: '', meta: { injectKind: 'recovery' } } }, call('after', 2)] satisfies TurnItem[]

function App({ running, rows }: { running: boolean; rows: TurnItem[] }) {
  if (scene === 'cut') {
    return (
      <div data-capture-root style={{ padding: 24, background: 'var(--bg)', minHeight: '100vh', ['--mc-content-width' as string]: '760px' }}>
        <TurnBlock turn={{ kind: 'turn', items: rows, complete: false }} renderItem={() => null} browserLiveSessionKey={S} />
      </div>
    )
  }
  return (
    <div data-capture-root style={{ padding: 24, background: 'var(--bg)', minHeight: '100vh', ['--mc-content-width' as string]: '760px' }}>
      <BrowserLiveCard sessionKey={S} anchorKey="call:capture" anchorTs={Date.now()} running={running} />
    </div>
  )
}

const hadFrame = await seed()
const running = scene !== 'done' && scene !== 'lapsed' && scene !== 'error'
const root = createRoot(document.getElementById('root')!)
const show = (rows: TurnItem[]) => root.render(<MemoryRouter><App running={running} rows={rows} /></MemoryRouter>)
show(cutRows.slice(0, 1))
if (scene === 'cut') {
  await new Promise(r => setTimeout(r, 300))
  browserLiveStore.applyEvent({ ...base, state: 'done' })
  show(cutRows)
  browserLiveStore.applyEvent({ ...base, turn_id: 'turn-2', state: 'login_needed', url: 'https://github.com/login', title: 'Sign in to GitHub', steps: [] })
  browserLiveStore.applyFrame(await mockFrame(2, false))
}

// A frame drawn once the canvas has mounted and subscribed: the first frame is
// already in the ring, so the painter picks it up on subscribe; this second one
// marks the scene ready for the capture script.
if (hadFrame) {
  await new Promise(r => setTimeout(r, 300))
  if (scene === 'hover') document.querySelector('[data-testid="browser-live-card"] .group')?.classList.add('capture-hover')
  const style = document.createElement('style')
  style.textContent = '.capture-hover > [aria-hidden="true"].opacity-0 { opacity: 1 !important }'
  document.head.appendChild(style)
}
if (params.get('sheet') === '1') {
  browserStageStore.open(S, { turnId: null, mode: 'live', preferSheet: true })
  await new Promise(r => setTimeout(r, 500))
}
if (params.get('hint') === '1') {
  // The "Read only" hint, opened as a click on its (i) opens it.
  (document.querySelector('[data-testid="browser-live-read-only"] button') as HTMLButtonElement | null)?.click()
  await new Promise(r => setTimeout(r, 300))
}
document.documentElement.setAttribute('data-capture-ready', '1')
