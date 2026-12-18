/** Executes the popped-out widget tab's frame loader (`lib/popoutFrameLoader.js`,
 * configured by `appendPopoutFrameLoader`) against a stand-in for that tab's
 * window over a real document, and pins its rules: it says it is ready to the
 * window that opened it, takes a URL only from that window, only an http(s)
 * `/sandbox-doc/` URL on the dashboard's origin, only once, and drops the opener
 * first when asked.
 */
import { afterEach, describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { appendPopoutFrameLoader } from '../lib/widgetSrcdoc'
import LOADER from '../lib/popoutFrameLoader.js?raw'

const DASHBOARD = 'https://crew.example.test'
const MINTED = `${DASHBOARD}/sandbox-doc/d/tok`

type Listener = (e: { source?: unknown; data?: unknown }) => void

function setup({ severOpener = false, origin = DASHBOARD }: { severOpener?: boolean; origin?: string } = {}) {
  const frame = document.createElement('iframe')
  frame.setAttribute('data-popout-frame', '')
  frame.setAttribute('data-popout-test', '')
  document.body.appendChild(frame)
  // The tab's <script> element as appendPopoutFrameLoader writes it, built in a
  // detached document (so nothing loads its src) and copied, src aside, into this one.
  const holder = document.implementation.createHTMLDocument('')
  appendPopoutFrameLoader(holder, { severOpener, origin: DASHBOARD })
  const written = holder.body.querySelector('script')!
  const config = document.createElement('script')
  config.type = 'text/plain'
  config.setAttribute('data-popout-test', '')
  for (const { name, value } of Array.from(written.attributes)) if (name !== 'src') config.setAttribute(name, value)
  document.body.appendChild(config)
  const posted: Array<{ data: unknown; target: string }> = []
  const opener = { postMessage: (data: unknown, target: string) => { posted.push({ data, target }) } }
  const listeners: Listener[] = []
  const win: { opener: unknown; origin: string; addEventListener: (type: string, fn: Listener) => void } = {
    opener,
    origin,
    addEventListener: (type, fn) => { if (type === 'message') listeners.push(fn) },
  }
  new Function('window', 'document', LOADER)(win, document)
  const send = (data: unknown, source: unknown = opener) => listeners.forEach((fn) => fn({ source, data }))
  return { frame, win, opener, posted, send, written }
}

afterEach(() => {
  document.querySelectorAll('[data-popout-test]').forEach((el) => el.remove())
})

describe('popped-out widget tab frame loader', () => {
  it('says it is ready to the window that opened it, at the dashboard origin, and carries nothing', () => {
    const { posted } = setup()
    expect(posted).toEqual([{ data: { type: 'kirocrew-popout:ready' }, target: DASHBOARD }])
  })

  it('names no origin only from an opaque tab, whose opener is opaque too', () => {
    const { posted } = setup({ origin: 'null' })
    expect(posted).toEqual([{ data: { type: 'kirocrew-popout:ready' }, target: '*' }])
  })

  it('loads the minted URL its opener sends into the widget frame', () => {
    const { frame, send } = setup()
    send({ type: 'kirocrew-popout:frame', url: MINTED })
    expect(frame.getAttribute('src')).toBe(MINTED)
  })

  it('takes a URL from no window but its opener', () => {
    const { frame, send } = setup()
    send({ type: 'kirocrew-popout:frame', url: MINTED }, {})
    expect(frame.hasAttribute('src')).toBe(false)
  })

  it('takes only an http(s) /sandbox-doc/ URL on the dashboard origin', () => {
    const { frame, send } = setup()
    for (const url of [
      'https://evil.example.test/sandbox-doc/d/tok',
      `${DASHBOARD}/api/secret`,
      'javascript:alert(1)',
      'not a url',
    ]) send({ type: 'kirocrew-popout:frame', url })
    send({ type: 'other', url: MINTED })
    expect(frame.hasAttribute('src')).toBe(false)
  })

  it('loads once, so a later message cannot repoint the frame', () => {
    const { frame, send } = setup()
    send({ type: 'kirocrew-popout:frame', url: MINTED })
    send({ type: 'kirocrew-popout:frame', url: `${DASHBOARD}/sandbox-doc/other/tok` })
    expect(frame.getAttribute('src')).toBe(MINTED)
  })

  it('drops the opener before the widget loads when asked, and keeps it otherwise', () => {
    const severed = setup({ severOpener: true })
    severed.send({ type: 'kirocrew-popout:frame', url: MINTED })
    expect(severed.win.opener).toBeNull()
    document.querySelectorAll('[data-popout-test]').forEach((el) => el.remove())
    const kept = setup()
    kept.send({ type: 'kirocrew-popout:frame', url: MINTED })
    expect(kept.win.opener).toBe(kept.opener)
  })

  it('is a loaded file, never inline text, and is imported so the build emits it as written', () => {
    const { written } = setup()
    expect(written.textContent).toBe('')
    expect(new URL(written.getAttribute('src')!).origin).toBe(window.location.origin)
    const source = readFileSync(join(__dirname, '..', 'lib', 'widgetSrcdoc.ts'), 'utf8')
    expect(source).toMatch(/from '\.\/popoutFrameLoader\.js\?url&no-inline'/)
  })
})
