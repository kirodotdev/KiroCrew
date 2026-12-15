/** Executes the popped-out widget tab's link bridge (`lib/popoutLinkBridge.js`,
 * configured by `appendPopoutLinkBridge`) against a stand-in for that tab's
 * window and navigator over a real document,
 * and pins the same rules the in-dashboard bridge keeps: only its own frame, only
 * a web URL, only right after a click with the frame focused, once per click,
 * and the "Open <host>" button when the click cannot be tied to the frame.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'
import { ACTIVATION_LIFESPAN_MS, appendPopoutLinkBridge } from '../lib/widgetSrcdoc'
import BRIDGE from '../lib/popoutLinkBridge.js?raw'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const OPEN = 'kirocrew-dashboard:open'
const LINK = 'https://code.example.test/reviews/CR-1'
const DASHBOARD = 'https://crew.example.test'

type Listener = (e: { source?: unknown; data?: unknown; target?: unknown }) => void

function setup({ active = true, base = '', activationMs }: { active?: boolean; base?: string; activationMs?: string | null } = {}) {
  const frame = document.createElement('iframe')
  frame.tabIndex = 0
  frame.setAttribute('data-popout-test', '')
  document.body.appendChild(frame)
  const frameWindow = {}
  Object.defineProperty(frame, 'contentWindow', { configurable: true, value: frameWindow })
  const listeners: Record<string, Listener[]> = {}
  const open = vi.fn()
  const win = {
    addEventListener: (type: string, fn: Listener) => { (listeners[type] ??= []).push(fn) },
    open,
  }
  const state = { active }
  const nav = { userActivation: { get isActive() { return state.active } } }
  // The tab's <script> element as appendPopoutLinkBridge writes it, built in a
  // detached document (so nothing loads its src) and copied, src aside, into this one.
  const written = bridgeElement('Open %HOST%', base)
  const config = document.createElement('script')
  config.type = 'text/plain'
  config.setAttribute('data-popout-test', '')
  for (const { name, value } of Array.from(written.attributes)) if (name !== 'src') config.setAttribute(name, value)
  if (activationMs === null) config.removeAttribute('data-activation-ms')
  else if (activationMs !== undefined) config.setAttribute('data-activation-ms', activationMs)
  document.body.appendChild(config)
  new Function('window', 'document', 'navigator', BRIDGE)(win, document, nav)
  const fire = (type: string, e: Parameters<Listener>[0] = {}) => listeners[type]?.forEach((fn) => fn(e))
  const send = (data: unknown, source: unknown = frameWindow) => fire('message', { source, data })
  /** Focus moving from the tab into the frame: the tab's window blurs. */
  const enter = () => { frame.focus(); fire('blur') }
  /** A click or key in the tab itself, outside the frame. */
  const tabInput = (type = 'pointerdown', target: unknown = document.body) => fire(type, { target })
  const chip = () => document.querySelector<HTMLButtonElement>('[data-frame-link-chip]')
  return { frame, send, enter, tabInput, chip, open, state, listeners }
}

function bridgeElement(label: string, base = ''): HTMLScriptElement {
  const doc = document.implementation.createHTMLDocument('')
  appendPopoutLinkBridge(doc, label, DASHBOARD, base)
  return doc.body.querySelector('script')!
}

afterEach(() => {
  vi.useRealTimers()
  document.querySelectorAll('[data-popout-test], [data-frame-link-chip]').forEach((n) => n.remove())
})

describe('popped-out widget link bridge', () => {
  it('opens at once on a click inside the frame, without an opener', () => {
    const { send, enter, open, chip } = setup()
    enter()
    send({ type: OPEN, url: LINK })
    expect(open).toHaveBeenCalledWith(LINK, '_blank', 'noopener,noreferrer')
    expect(chip()).toBeNull()
  })

  it('opens once per click, however many requests the page queues', () => {
    const { send, enter, open } = setup()
    enter()
    send({ type: OPEN, url: LINK })
    send({ type: OPEN, url: LINK })
    send({ type: OPEN, url: 'https://example.test/other' })
    expect(open).toHaveBeenCalledTimes(1)
  })

  it('opens nothing with no activation or with focus elsewhere', () => {
    const quiet = setup({ active: false })
    quiet.enter()
    quiet.send({ type: OPEN, url: LINK })
    expect(quiet.open).not.toHaveBeenCalled()
    expect(quiet.chip()).toBeNull()
    quiet.frame.remove()
    const away = setup()
    away.send({ type: OPEN, url: LINK })
    expect(away.open).not.toHaveBeenCalled()
    expect(away.chip()).toBeNull()
  })

  it.each([
    'javascript:alert(1)',
    'data:text/html,x',
    'file:///etc/hosts',
    'mailto:a@example.test',
    'https://user:pass@example.test/',
  ])('refuses %s', (url) => {
    const { send, enter, open, chip } = setup()
    enter()
    send({ type: OPEN, url })
    expect(open).not.toHaveBeenCalled()
    expect(chip()).toBeNull()
  })

  // A dashboard path is a page of the dashboard, as in chat: its origin, and its
  // base the way the dashboard's own window.open adds one. Another host keeps its URL.
  it.each([
    ['', '/schedule', `${DASHBOARD}/schedule`],
    ['/proxy/crew', '/chat?sid=a#b', `${DASHBOARD}/proxy/crew/chat?sid=a#b`],
    ['/proxy/crew', '/proxy/crew/schedule', `${DASHBOARD}/proxy/crew/schedule`],
    ['/proxy/crew', LINK, LINK],
  ])('with base %j opens %s as %s', (base, url, href) => {
    const { send, enter, open } = setup({ base })
    enter()
    send({ type: OPEN, url })
    expect(open).toHaveBeenCalledWith(href, '_blank', 'noopener,noreferrer')
  })

  it('ignores another window and another message type', () => {
    const { send, enter, open } = setup()
    enter()
    send({ type: OPEN, url: LINK }, {})
    send({ type: 'kirocrew-dashboard:act', url: LINK })
    expect(open).not.toHaveBeenCalled()
  })

  it('listens for the tab\'s own clicks and keys and for focus coming into the frame', () => {
    const { listeners } = setup()
    expect(Object.keys(listeners).sort()).toEqual(
      ['blur', 'focus', 'keydown', 'message', 'mousedown', 'pointerdown', 'pointerup', 'touchend'],
    )
  })

  it.each([
    ['a key in the tab itself is still live', (s: ReturnType<typeof setup>) => { s.enter(); s.tabInput('keydown') }],
    ['focus did not come into the frame from the tab', (s: ReturnType<typeof setup>) => { s.frame.focus() }],
  ])('shows the button instead of opening when %s, and its click opens', (_label, arrange) => {
    const s = setup()
    arrange(s)
    s.send({ type: OPEN, url: LINK })
    expect(s.open).not.toHaveBeenCalled()
    const button = s.chip()
    expect(button?.textContent).toBe('Open code.example.test')
    expect(button?.title).toBe(LINK)
    // It takes focus, so the frame cannot ask again on the same click.
    expect(document.activeElement).toBe(button)
    button!.click()
    expect(s.open).toHaveBeenCalledWith(LINK, '_blank', 'noopener,noreferrer')
    expect(s.chip()).toBeNull()
  })

  // A key in the tab a minute ago is long dead under the configured lifespan, so
  // the click opens. With the lifespan missing or unreadable the bridge cannot
  // tell, and shows the button rather than opening.
  it.each([
    ['configured', undefined, true],
    ['missing', null, false],
    ['unreadable', 'soon', false],
  ] as const)('after a tab key a minute ago, with the activation lifespan %s (%s), opens directly: %s', (_label, activationMs, opens) => {
    vi.useFakeTimers({ toFake: ['Date'] })
    const s = setup({ activationMs })
    s.tabInput('keydown')
    vi.advanceTimersByTime(60_000)
    s.enter()
    s.send({ type: OPEN, url: LINK })
    if (opens) {
      expect(s.open).toHaveBeenCalledWith(LINK, '_blank', 'noopener,noreferrer')
      expect(s.chip()).toBeNull()
    } else {
      expect(s.open).not.toHaveBeenCalled()
      expect(s.chip()?.title).toBe(LINK)
    }
  })

  it('keeps the button however long it waits, and takes it away on input elsewhere or Escape', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const s = setup()
    const ask = () => { s.frame.focus(); s.send({ type: OPEN, url: LINK }); expect(s.chip()).not.toBeNull() }
    ask()
    // No timer: a slow reader still finds it a minute later.
    vi.advanceTimersByTime(60_000)
    expect(s.chip()).not.toBeNull()
    s.tabInput('pointerdown')
    expect(s.chip()).toBeNull()
    ask()
    s.tabInput('pointerdown')
    expect(s.chip()).toBeNull()
    ask()
    s.tabInput('keydown', s.chip())
    expect(s.chip()).not.toBeNull()
    s.chip()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(s.chip()).toBeNull()
    expect(s.open).not.toHaveBeenCalled()
  })

  it('loads as a fixed same-origin file, its label and settings on the element', () => {
    // The tab is a blob: page under the dashboard's script policy: a script with
    // no inline text needs no inline-script allowance there.
    const label = '</script><b>%HOST%'
    const doc = document.implementation.createHTMLDocument('')
    appendPopoutLinkBridge(doc, label, DASHBOARD, '/proxy/crew')
    const reparsed = new DOMParser().parseFromString(doc.documentElement.outerHTML, 'text/html')
    const scripts = Array.from(reparsed.querySelectorAll('script'))
    expect(scripts).toHaveLength(1)
    const [script] = scripts
    expect(script.textContent).toBe('')
    expect(new URL(script.getAttribute('src')!).origin).toBe(window.location.origin)
    expect(script.getAttribute('src')).toMatch(/popoutLinkBridge/)
    expect(script.getAttribute('data-label')).toBe(label)
    expect(script.getAttribute('data-origin')).toBe(DASHBOARD)
    expect(script.getAttribute('data-base')).toBe('/proxy/crew')
    expect(script.getAttribute('data-activation-ms')).toBe(String(ACTIVATION_LIFESPAN_MS))
    // The file itself is fixed text: nothing of the label reaches it.
    expect(BRIDGE).not.toContain('%HOST%</')
    expect(BRIDGE).toContain("querySelector('script[data-popout-link-bridge]')")
  })

  it('is emitted as a file, never inlined as a data: URL', () => {
    // The build inlines a small asset as a data: URL unless told not to, and a
    // policy that admits only 'self' refuses one. A test run never inlines, so
    // the import itself is what this pins.
    const source = readFileSync(join(process.cwd(), 'src/lib/widgetSrcdoc.ts'), 'utf8')
    expect(source).toMatch(/from '\.\/popoutLinkBridge\.js\?url&no-inline'/)
  })

  it('does nothing when the tab carries no settings element', () => {
    const win = { addEventListener: vi.fn(), open: vi.fn() }
    new Function('window', 'document', 'navigator', BRIDGE)(win, document, {})
    expect(win.addEventListener).not.toHaveBeenCalled()
  })
})
