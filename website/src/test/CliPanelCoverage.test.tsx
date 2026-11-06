/**
 * Behavioural coverage for CliPanel — the terminal pane host.
 *
 * A real xterm `Terminal` cannot boot under the test DOM (it measures a canvas
 * character cell), so this file follows the same approach as
 * `TerminalCompletion.test.tsx`: substitute a minimal xterm stand-in and drive
 * the contract CliPanel actually depends on (open/focus/selection events,
 * mutable `options`, `element.offsetParent`). What is under test here is
 * CliPanel's own logic — DOM attach, visibility gating, the floating selection
 * toolbar (clamping, copy, send-to-chat redaction handoff), the module-level
 * theme/font observers, and the teardown + delete-session exports.
 */
import { describe, it, expect, vi, beforeAll, afterAll, beforeEach, afterEach, onTestFinished } from 'vitest'
import { api } from '../api/client'
import { screen, fireEvent, act, waitFor, cleanup, within } from '@testing-library/react'
import { renderWithProviders, renderHookWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import { askAgentPrompt } from '../components/AskAgentButton'
import {
  consumeChatHandoff,
  installSoftNavigate,
  recordError,
  __resetErrorJournalForTests,
  __resetNavSeamForTests,
} from '../utils/errorReport'

/* ── xterm stand-in ───────────────────────────────────────────────────────── */

const xt = vi.hoisted(() => {
  interface FakeOptions {
    cursorBlink?: boolean
    cursorStyle?: string
    fontSize?: number
    fontFamily?: string
    theme?: Record<string, string>
    minimumContrastRatio?: number
  }
  class FakeTerminal {
    static instances: FakeTerminal[] = []
    options: FakeOptions
    element: HTMLElement | undefined = undefined
    /** xterm's helper textarea; its inline left/top stay unset until a render. */
    textarea: HTMLTextAreaElement | undefined = undefined
    /** The helper textarea's inline left/top at each focus() call. */
    focusedAt: { left: string; top: string }[] = []
    /** Ordered log of every fontFamily write — proves the re-measure toggle. */
    fontFamilyWrites: string[] = []
    openCalls = 0
    focusCalls = 0
    disposed = false
    clearCalls = 0
    addons: unknown[] = []
    selection = ''
    selectionListeners: (() => void)[] = []
    scrollListeners: (() => void)[] = []
    /** Controls `remeasureAndFit`'s laid-out-pane guard. */
    offsetParent: unknown = {}
    osc52Handler: ((data: string) => boolean) | undefined
    parser = {
      registerOscHandler: (id: number, handler: (data: string) => boolean) => {
        if (id === 52) this.osc52Handler = handler
        return { dispose: () => { if (id === 52) this.osc52Handler = undefined } }
      },
    }

    constructor(options: FakeOptions) {
      // Proxy fontFamily so writes are observable without hiding the value.
      this.options = new Proxy(options, {
        set: (target: FakeOptions, key: string, value: unknown) => {
          if (key === 'fontFamily') this.fontFamilyWrites.push(String(value))
          Reflect.set(target, key, value)
          return true
        },
      }) as FakeOptions
      FakeTerminal.instances.push(this)
    }
    loadAddon(addon: unknown) { this.addons.push(addon) }
    open(container: HTMLElement) {
      this.openCalls += 1
      const el = document.createElement('div')
      el.className = 'xterm'
      Object.defineProperty(el, 'offsetParent', { get: () => this.offsetParent, configurable: true })
      const ta = document.createElement('textarea')
      ta.className = 'xterm-helper-textarea'
      el.appendChild(ta)
      container.appendChild(el)
      this.element = el
      this.textarea = ta
    }
    pastes: string[] = []
    paste(data: string) { this.pastes.push(data) }
    focus() {
      this.focusCalls += 1
      this.textarea?.focus()
      if (this.textarea) this.focusedAt.push({ left: this.textarea.style.left, top: this.textarea.style.top })
    }
    dispose() { this.disposed = true }
    hasSelection() { return this.selection.length > 0 }
    getSelection() { return this.selection }
    clearSelection() { this.clearCalls += 1; this.selection = '' }
    onSelectionChange(cb: () => void) {
      this.selectionListeners.push(cb)
      return { dispose: () => { this.selectionListeners = this.selectionListeners.filter(c => c !== cb) } }
    }
    onData() { return { dispose() {} } }
    modes = { mouseTrackingMode: 'none' }
    keyListeners: ((e: { key: string, domEvent: KeyboardEvent }) => void)[] = []
    onKey(cb: (e: { key: string, domEvent: KeyboardEvent }) => void) {
      this.keyListeners.push(cb)
      return { dispose: () => { this.keyListeners = this.keyListeners.filter(c => c !== cb) } }
    }
    /** A key xterm sends to the program. */
    pressKey(key: string) {
      const domEvent = new KeyboardEvent('keydown', { key })
      for (const cb of this.keyListeners) cb({ key, domEvent })
    }
    onScroll(cb: () => void) {
      this.scrollListeners.push(cb)
      return { dispose: () => { this.scrollListeners = this.scrollListeners.filter(c => c !== cb) } }
    }
    /** The active buffer's rows: the printed text, how many cells after it
     *  nothing was printed in, and whether the row continues the one above. */
    rows: { text: string; empty?: number; wrapped?: boolean }[] = []
    get buffer() {
      const rows = this.rows
      return {
        active: {
          length: rows.length,
          getLine: (i: number) => rows[i] && {
            isWrapped: rows[i].wrapped === true,
            // Like xterm: trimming drops the never-printed cells, never a printed space.
            translateToString: (trimRight?: boolean) => rows[i].text + (trimRight ? '' : ' '.repeat(rows[i].empty ?? 0)),
          },
        },
      }
    }
  }
  class FakeFitAddon {
    static instances: FakeFitAddon[] = []
    fit = vi.fn()
    constructor() { FakeFitAddon.instances.push(this) }
  }
  class FakeWebLinksAddon {
    static instances: FakeWebLinksAddon[] = []
    /** The activation handler CliPanel passed, or undefined for the addon default. */
    handler: ((event: MouseEvent, uri: string) => void) | undefined
    constructor(handler?: (event: MouseEvent, uri: string) => void) {
      this.handler = handler
      FakeWebLinksAddon.instances.push(this)
    }
  }
  class FakeSearchAddon {
    static instances: FakeSearchAddon[] = []
    findNext = vi.fn()
    findPrevious = vi.fn()
    clearDecorations = vi.fn()
    onDidChangeResults = vi.fn(() => ({ dispose: vi.fn() }))
    constructor() { FakeSearchAddon.instances.push(this) }
  }
  return { FakeTerminal, FakeFitAddon, FakeWebLinksAddon, FakeSearchAddon }
})

vi.mock('@xterm/xterm', () => ({ Terminal: xt.FakeTerminal }))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: xt.FakeFitAddon }))
vi.mock('@xterm/addon-web-links', () => ({ WebLinksAddon: xt.FakeWebLinksAddon }))
vi.mock('@xterm/addon-search', () => ({ SearchAddon: xt.FakeSearchAddon }))

const registry = vi.hoisted(() => ({
  ensureTerminalConnection: vi.fn(),
  disposeTerminalConnection: vi.fn(),
  getTerminalCwd: vi.fn<(id: string) => string | undefined>(() => undefined),
  connStatus: { value: undefined as 'connected' | 'reconnecting' | 'disconnected' | undefined },
  manualRetry: { value: false },
  displaced: { value: false },
  disabledByConfig: { value: false },
  invalidCwd: { value: false },
  wrongMachine: { value: false },
  atLimit: { value: false },
  useTerminalConnStatus: vi.fn<() => 'connected' | 'reconnecting' | 'disconnected' | undefined>(),
  useTerminalManualRetry: vi.fn<() => boolean>(),
  useTerminalDisplaced: vi.fn<() => boolean>(),
  useTerminalDisabledByConfig: vi.fn<() => boolean>(),
  useTerminalInvalidCwd: vi.fn<() => boolean>(),
  useTerminalWrongMachine: vi.fn<() => boolean>(),
  useTerminalAtLimit: vi.fn<() => boolean>(),
  retryTerminalConnection: vi.fn<(id: string, manual?: boolean, cwd?: string) => void>(),
  // What the stand-ins typed into the shell, in order (the real buffer is
  // terminalKeysDuringLoad.test.tsx's subject).
  typeIntoTerminal: vi.fn<(id: string, data: string) => void>(),
  pasteIntoTerminal: vi.fn<(id: string, text: string) => void>(),
  takesEarlyInput: vi.fn(() => false),
  useTerminalInputCapped: vi.fn(() => false),
  dismissTerminalInputCapped: vi.fn(),
  EARLY_INPUT_CAP: 64 * 1024,
}))
registry.useTerminalConnStatus.mockImplementation(() => registry.connStatus.value)
registry.useTerminalManualRetry.mockImplementation(() => registry.manualRetry.value)
registry.useTerminalDisplaced.mockImplementation(() => registry.displaced.value)
registry.useTerminalDisabledByConfig.mockImplementation(() => registry.disabledByConfig.value)
registry.useTerminalInvalidCwd.mockImplementation(() => registry.invalidCwd.value)
registry.useTerminalWrongMachine.mockImplementation(() => registry.wrongMachine.value)
registry.useTerminalAtLimit.mockImplementation(() => registry.atLimit.value)
vi.mock('../utils/terminalRegistry', () => registry)

// Both children own their own xterm hooks and are covered by their own suites;
// stub them so this file exercises CliPanel alone.
vi.mock('../components/TerminalCompletion', () => ({
  default: ({ active }: { active: boolean }) => <div data-testid="completion" data-active={active} />,
}))
vi.mock('../components/TerminalKeyBar', () => ({ default: () => <div data-testid="key-bar" /> }))

const touch = vi.hoisted(() => ({ value: false }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => touch.value }))

import { skipFocusOnNextShow } from '../utils/terminalQuietShow'
import LazyCliPanel from '../components/LazyCliPanel'
import { __forgetTerminalModuleForTests, copyTerminalOutput } from '../components/terminalSessions'
import CliPanel, {
  prewarmTerminal,
  __resetTerminalThemeSyncForTests,
  disposeTerminalSession,
  isThemeSignal,
  useDeleteTerminalSession,
} from '../components/CliPanel'
import { setTerminalFontSize, setTerminalCursorStyle, setTerminalCopyOnSelect, __resetTerminalFontStore } from '../hooks/useTerminalFont'
import { setTerminalCloseFailed, useTerminalCloseFailed } from '../hooks/useBottomTerminal'
import { ansiPaletteFromVars } from '../utils/terminalPalette'
import { pressMouse } from './mousePress'

/* ── MutationObserver delivery pin ─────────────────────────────────────────
 * CliPanel's theme observer is MODULE-level: the first mount in this file
 * installs it and every later repaint assertion depends on it still delivering
 * records. happy-dom keeps each observer's record-delivery closure in a
 * `WeakRef` whose only referent is that WeakRef, so a garbage collection drops
 * the closure and the observer goes permanently silent for the rest of the
 * window's life: no error, no record, the terminal just keeps the palette it
 * booted with. Measured: `deref()` answers a function before a `global.gc()`
 * and `undefined` after it, and forcing one collection makes both <head>
 * repaint tests below read the unchanged baseline cursor instead of the probe's
 * colour. A full-shard run collects often enough to land inside that window
 * mid-file, which reads as a flaky assertion rather than as an environment
 * guarantee the file never established.
 *
 * Pin the closure at registration, so delivery depends on the observer being
 * connected rather than on when the collector last ran. A `WeakRef` is allowed
 * to never clear, real browsers hold their observers strongly, and nothing
 * about the production contract moves.
 *
 * Deliberately FILE-LOCAL rather than in `integration/setup.ts`. Promoting it
 * there covers every `findBy*` in the suite, which is tempting because the same
 * collection can degrade those to their polling fallback, but patching
 * `observe` for all ~369 files of a shard produced a run whose every test
 * PASSED and which still failed on a wall of unhandled `ECONNREFUSED`
 * rejections from windows that should already have been torn down. The blast
 * radius is not worth the reach: this file is the one with a module-level
 * observer spanning the whole file, so this is where the guarantee is needed. */
const MUTATION_LISTENERS_SYMBOL = 'mutationListeners'
/** Strong referents for the delivery closures; cleared with the patch. */
const pinnedDelivery: unknown[] = []
const nativeObserve = MutationObserver.prototype.observe

type WeakListener = { callback?: { deref: () => unknown } }

function pinDeliveryClosures(target: Node): void {
  const slot = Object.getOwnPropertySymbols(target).find(
    s => s.description === MUTATION_LISTENERS_SYMBOL,
  )
  // Loud on purpose: a happy-dom bump that renames the slot must fail here
  // rather than silently restore a load-dependent flake.
  if (!slot) throw new Error(`happy-dom node exposes no ${MUTATION_LISTENERS_SYMBOL} slot`)
  const listeners = (target as unknown as Record<symbol, WeakListener[] | undefined>)[slot]
  for (const listener of listeners ?? []) {
    const deliver = listener.callback?.deref()
    if (deliver) pinnedDelivery.push(deliver)
  }
}

beforeAll(() => {
  MutationObserver.prototype.observe = function (target: Node, options?: MutationObserverInit) {
    nativeObserve.call(this, target, options)
    pinDeliveryClosures(target)
  }
})

afterAll(() => {
  MutationObserver.prototype.observe = nativeObserve
  pinnedDelivery.length = 0
})

/* ── harness ──────────────────────────────────────────────────────────────── */

const SEND_LABEL = i18nT('components.cliPanel.send_to_chat')
const COPY_LABEL = i18nT('components.cliPanel.copy')
const COPIED_LABEL = i18nT('components.cliPanel.copied')
const COPY_FAILED_LABEL = i18nT('components.cliPanel.copy_failed')
const SEND_FAILED_LABEL = i18nT('components.cliPanel.failed_retry')

/** Layout numbers for the clamp maths — pane 400x300, toolbar 120x32. */
const boxProps = ['clientWidth', 'clientHeight', 'offsetWidth', 'offsetHeight'] as const
const savedBox = new Map<string, PropertyDescriptor | undefined>()
const sizes: Record<string, number> = { clientWidth: 400, clientHeight: 300, offsetWidth: 120, offsetHeight: 32 }
function stubLayout() {
  sizes.clientWidth = 400
  sizes.clientHeight = 300
  sizes.offsetWidth = 120
  sizes.offsetHeight = 32
  for (const p of boxProps) {
    savedBox.set(p, Object.getOwnPropertyDescriptor(HTMLElement.prototype, p))
    Object.defineProperty(HTMLElement.prototype, p, { get: () => sizes[p], configurable: true })
  }
}
function restoreLayout() {
  for (const p of boxProps) {
    const d = savedBox.get(p)
    if (d) Object.defineProperty(HTMLElement.prototype, p, d)
    else Reflect.deleteProperty(HTMLElement.prototype, p)
  }
  savedBox.clear()
}

function setClipboard(value: unknown) {
  Object.defineProperty(navigator, 'clipboard', { value, configurable: true, writable: true })
}

let seq = 0
/** Unique id per test — `termCache` is module-level and outlives a render. */
function nextId() { seq += 1; return `pty-${seq}` }

const live = new Set<string>()
function mount(props: Partial<{ sessionId: string; cwd: string; visible: boolean; onSendToChat: (t: string) => void; deferOpen: boolean }> = {}) {
  const sessionId = props.sessionId ?? nextId()
  live.add(sessionId)
  const view = renderWithProviders(
    <CliPanel
      sessionId={sessionId}
      cwd={props.cwd}
      visible={props.visible ?? true}
      onSendToChat={props.onSendToChat}
      deferOpen={props.deferOpen}
    />,
  )
  const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
  const fit = xt.FakeFitAddon.instances[xt.FakeFitAddon.instances.length - 1]
  return { ...view, sessionId, term, fit }
}

/** Finish the drag: the toolbar appears on the wrapper's mouseup. */
function endDrag(container: HTMLElement, at: { x: number; y: number }) {
  const wrap = container.firstElementChild!.firstElementChild as HTMLElement
  act(() => { fireEvent.mouseUp(wrap, { clientX: at.x, clientY: at.y }) })
  return wrap
}

beforeEach(() => {
  // Synchronous animation frames: CliPanel defers the selection read and the
  // theme/font refreshes by one frame, and a test must not wait on real ones.
  // Returning 0 matters — the coalescing guards store this handle and clear it
  // to 0 inside the callback, so a non-zero return would land AFTER the clear
  // and wedge every later refresh behind a permanently "pending" frame.
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0 })
  vi.stubGlobal('cancelAnimationFrame', () => {})
  vi.stubGlobal('fetch', vi.fn())
  registry.ensureTerminalConnection.mockClear()
  registry.disposeTerminalConnection.mockClear()
  registry.getTerminalCwd.mockReset()
  registry.getTerminalCwd.mockReturnValue(undefined)
  registry.retryTerminalConnection.mockClear()
  registry.connStatus.value = undefined
  registry.manualRetry.value = false
  registry.displaced.value = false
  registry.disabledByConfig.value = false
  registry.invalidCwd.value = false
  registry.wrongMachine.value = false
  registry.atLimit.value = false
  xt.FakeTerminal.instances = []
  xt.FakeFitAddon.instances = []
  xt.FakeSearchAddon.instances = []
  touch.value = false
  stubLayout()
  setClipboard({ writeText: vi.fn(() => Promise.resolve()) })
})

afterEach(() => {
  cleanup()
  __resetTerminalThemeSyncForTests()
  for (const id of live) disposeTerminalSession(id)
  live.clear()
  restoreLayout()
  __resetTerminalFontStore()
  vi.unstubAllGlobals()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.style.removeProperty('--accent')
  for (const s of Array.from(document.head.querySelectorAll('style'))) {
    if (s.id.startsWith('mc-custom-theme-') || s.id === 'unrelated-style') s.remove()
  }
})

/* ── mount / attach ───────────────────────────────────────────────────────── */

describe('CliPanel mount', () => {
  it('opens one xterm into the pane, fits it, and wires the persistent connection', () => {
    const { term, fit, sessionId, container } = mount({ cwd: '/srv/app' })
    expect(term.openCalls).toBe(1)
    expect(container.querySelector('.xterm')).not.toBeNull()
    expect(fit.fit).toHaveBeenCalled()
    // The fifth and sixth arguments are the remote-workspace slot and the chat
    // a local shell belongs to; this bare panel has neither. The seventh is the
    // terminal's OSC 52 copy handle, which the connection suspends during a replay.
    expect(registry.ensureTerminalConnection).toHaveBeenCalledWith(
      sessionId, term, fit, '/srv/app', undefined, undefined,
      expect.objectContaining({ suspend: expect.any(Function), resume: expect.any(Function) }),
    )
    // A visible pane takes focus. open() has just measured the cell, so no
    // re-measure toggle follows it (that would render every row twice more).
    expect(term.focusCalls).toBe(1)
    expect(term.fontFamilyWrites).toEqual([])
  })

  it('loads the fit, web-links, and search addons and seeds the theme from CSS custom properties', () => {
    const { term } = mount()
    // fit + web-links + search (#10176 scrollback find).
    expect(term.addons).toHaveLength(3)
    expect(xt.FakeSearchAddon.instances.length).toBeGreaterThan(0)
    // No custom properties are set in the test document, so every slot falls
    // back to its hard-coded default rather than an empty string. The 16 ANSI
    // entries are asserted here only as wiring — that the palette reaches
    // xterm at all; their values are covered by terminalPalette.test.ts.
    expect(term.options.theme).toEqual({
      background: '#1e1e2e',
      foreground: '#cdd6f4',
      cursor: '#89b4fa',
      selectionBackground: '#313244',
      ...ansiPaletteFromVars(() => ''),
    })
  })

  it('keeps ANSI text legible on a light theme with a minimum contrast ratio', () => {
    // On a light theme ANSI white is the background itself, and PSReadLine
    // paints ordinary arguments in it; the floor makes xterm darken that text.
    const { term } = mount()
    expect(term.options.minimumContrastRatio).toBe(4.5)
  })

  it('opens a clicked terminal link by its own URL, never through a blank window', () => {
    // The addon's default handler calls window.open() with no URL and then
    // navigates the blank window. The desktop shell's window-open handler
    // classifies that about:blank target as unsupported and denies it, so the
    // click did nothing. Passing the URL lets the shell route it to the OS.
    const { term } = mount()
    const links = xt.FakeWebLinksAddon.instances[xt.FakeWebLinksAddon.instances.length - 1]
    expect(term.addons).toContain(links)
    expect(links.handler).toBeTypeOf('function')
    const open = vi.fn(() => null)
    vi.stubGlobal('open', open)
    links.handler!(new MouseEvent('click'), 'https://example.com/docs')
    expect(open).toHaveBeenCalledTimes(1)
    expect(open).toHaveBeenCalledWith('https://example.com/docs', '_blank', 'noopener,noreferrer')
  })

  it('routes a theme variable into its ANSI slot', () => {
    document.documentElement.style.setProperty('--danger', '#bf616a')
    try {
      const { term } = mount()
      expect(term.options.theme?.red).toBe('#bf616a')
    } finally {
      document.documentElement.style.removeProperty('--danger')
    }
  })

  it('reads the theme from --bg/--text/--accent when the document defines them', () => {
    document.documentElement.style.setProperty('--bg', '#101010')
    document.documentElement.style.setProperty('--text', '#f0f0f0')
    try {
      const { term } = mount()
      expect(term.options.theme?.background).toBe('#101010')
      expect(term.options.theme?.foreground).toBe('#f0f0f0')
    } finally {
      document.documentElement.style.removeProperty('--bg')
      document.documentElement.style.removeProperty('--text')
    }
  })

  it('focuses a freshly opened terminal with its input inside the pane, not parked off-screen', () => {
    // Before xterm's first render its helper textarea sits at the stylesheet's
    // left:-9999em, 0x0. iPhone Safari reveals the focused field when the
    // keyboard opens, so focusing it there left the new terminal under the
    // keyboard on the first open.
    const { term } = mount()
    expect(term.focusedAt).toEqual([{ left: '0px', top: '0px' }])
  })

  it('leaves a rendered terminal input where xterm put it', () => {
    const sessionId = nextId()
    const first = mount({ sessionId })
    first.term.textarea!.style.left = '18px'
    first.term.textarea!.style.top = '36px'
    cleanup()
    const second = mount({ sessionId })
    expect(second.term.focusedAt.at(-1)).toEqual({ left: '18px', top: '36px' })
  })

  it('holds a first-open terminal behind a focused stand-in that types each key into the shell, then opens xterm and hands focus over', () => {
    const sessionId = nextId()
    const view = mount({ sessionId, deferOpen: true })
    const { term } = view
    // The keyboard comes up on the stand-in; xterm is not built yet.
    const proxy = screen.getByTestId('terminal-focus-proxy') as HTMLTextAreaElement
    expect(document.activeElement).toBe(proxy)
    expect(term.openCalls).toBe(0)
    expect(term.focusCalls).toBe(0)
    registry.typeIntoTerminal.mockClear()
    registry.pasteIntoTerminal.mockClear()
    fireEvent.input(proxy, { target: { value: 'ls' } })
    fireEvent.keyDown(proxy, { key: 'Enter' })
    fireEvent.keyDown(proxy, { key: 'ArrowLeft' })
    // A paste with a newline must not run a command: it goes as a paste, which
    // the shell's bracketed paste guards (terminalKeysDuringLoad.test.tsx).
    fireEvent.input(proxy, { target: { value: 'ls\nrm' }, inputType: 'insertFromPaste' })
    expect(registry.typeIntoTerminal.mock.calls).toEqual([[sessionId, 'ls'], [sessionId, '\r'], [sessionId, '\x1b[D']])
    expect(registry.pasteIntoTerminal.mock.calls).toEqual([[sessionId, 'ls\nrm']])
    expect(proxy.value).toBe(' ') // only the sentinel a soft keyboard's Backspace deletes

    view.rerender(<CliPanel sessionId={sessionId} visible deferOpen={false} />)
    expect(term.openCalls).toBe(1)
    expect(term.focusCalls).toBe(1)
    expect(document.activeElement).toBe(term.textarea)
    expect(term.pastes).toEqual([])
    expect(screen.queryByTestId('terminal-focus-proxy')).toBeNull()
  })

  it('shows a terminal a Run-in-terminal action asked to open quietly without focusing it, then focuses it on the next show', () => {
    const sessionId = nextId()
    skipFocusOnNextShow(sessionId)
    const view = mount({ sessionId })
    const { term } = view
    expect(term.openCalls).toBe(1)
    expect(term.focusCalls).toBe(0)
    // Hidden and shown again (a tab switch): an ordinary show takes focus.
    view.rerender(<CliPanel sessionId={sessionId} visible={false} />)
    view.rerender(<CliPanel sessionId={sessionId} visible />)
    expect(term.focusCalls).toBe(1)
  })

  it('keeps a quietly shown first-open terminal unfocused through the stand-in and the hand-off', () => {
    const sessionId = nextId()
    skipFocusOnNextShow(sessionId)
    const view = mount({ sessionId, deferOpen: true })
    const proxy = screen.getByTestId('terminal-focus-proxy') as HTMLTextAreaElement
    expect(document.activeElement).not.toBe(proxy)
    view.rerender(<CliPanel sessionId={sessionId} visible deferOpen={false} />)
    expect(view.term.openCalls).toBe(1)
    expect(view.term.focusCalls).toBe(0)
  })

  it('does not take the focus back when the user moved to another field during the hold', () => {
    const sessionId = nextId()
    const composer = document.createElement('textarea')
    document.body.append(composer)
    try {
      const view = mount({ sessionId, deferOpen: true })
      act(() => composer.focus())
      view.rerender(<CliPanel sessionId={sessionId} visible deferOpen={false} />)
      expect(view.term.openCalls).toBe(1)
      expect(view.term.focusCalls).toBe(0)
      expect(document.activeElement).toBe(composer)
    } finally { composer.remove() }
  })

  // The real lazy boundary, not a mock: keys typed while the chunk loads must
  // reach the shell, and must not land on the control that opened the pane
  // (a Space there toggled the dock shut again).
  it('keeps what is typed while the terminal chunk loads and hands it to the shell', async () => {
    __forgetTerminalModuleForTests()
    const opener = document.createElement('button')
    document.body.append(opener)
    try {
      opener.focus()
      const sessionId = nextId()
      live.add(sessionId)
      renderWithProviders(<LazyCliPanel sessionId={sessionId} visible />)
      const standIn = screen.getByTestId('terminal-loading-focus-proxy')
      expect(document.activeElement).toBe(standIn)
      registry.typeIntoTerminal.mockClear()
      fireEvent.input(standIn, { target: { value: 'echo hi' } })
      expect(registry.typeIntoTerminal.mock.calls).toEqual([[sessionId, 'echo hi']])
      // Waits on LazyCliPanel's `import('./CliPanel')`; 1000 ms races a loaded shard.
      await waitFor(() => expect(screen.queryByTestId('terminal-loading-focus-proxy')).toBeNull(), { timeout: 5000 })
      const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
      await waitFor(() => expect(document.activeElement).toBe(term.textarea), { timeout: 5000 })
      expect(term.pastes).toEqual([])
    } finally { opener.remove() }
  })

  // LazyCliPanel passes `focusBeforeLoad` when the pane waited for this chunk.
  it('does not take the focus from a field the user moved to while the chunk loaded', () => {
    const row = document.createElement('button')
    const composer = document.createElement('textarea')
    document.body.append(row, composer)
    try {
      row.focus()
      const before = document.activeElement
      composer.focus()
      const sessionId = nextId()
      live.add(sessionId)
      const view = renderWithProviders(<CliPanel sessionId={sessionId} visible focusBeforeLoad={before} />)
      const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
      expect(term.focusCalls).toBe(0)
      expect(document.activeElement).toBe(composer)
      // The next show is an ordinary one and takes the focus.
      view.rerender(<CliPanel sessionId={sessionId} visible={false} focusBeforeLoad={before} />)
      view.rerender(<CliPanel sessionId={sessionId} visible focusBeforeLoad={before} />)
      expect(term.focusCalls).toBe(1)
    } finally { row.remove(); composer.remove() }
  })

  it('takes the focus after the chunk loaded when the user stayed where they asked for it', () => {
    const row = document.createElement('button')
    document.body.append(row)
    try {
      row.focus()
      const sessionId = nextId()
      live.add(sessionId)
      renderWithProviders(<CliPanel sessionId={sessionId} visible focusBeforeLoad={row} />)
      const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
      expect(term.focusCalls).toBe(1)
    } finally { row.remove() }
  })

  it('focuses a tab that was held while hidden when the user switches to it', () => {
    const sessionId = nextId()
    const chip = document.createElement('button')
    document.body.append(chip)
    try {
      const view = mount({ sessionId, deferOpen: true, visible: false })
      view.rerender(<CliPanel sessionId={sessionId} visible={false} deferOpen={false} />)
      expect(view.term.openCalls).toBe(1)
      act(() => chip.focus()) // the tab chip the user taps
      view.rerender(<CliPanel sessionId={sessionId} visible deferOpen={false} />)
      expect(view.term.focusCalls).toBe(1)
    } finally { chip.remove() }
  })

  it('attaches a terminal built ahead of time, focusing it in the opening tap with no stand-in', () => {
    const sessionId = nextId()
    live.add(sessionId)
    prewarmTerminal(sessionId, 390, 300)
    const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
    expect(term.openCalls).toBe(1)
    const host = term.element!.parentElement!
    expect(host.style.left).toBe('-10000px')
    const view = mount({ sessionId, deferOpen: true })
    expect(view.term).toBe(term)
    expect(term.openCalls).toBe(1) // re-attached, not opened again
    expect(screen.queryByTestId('terminal-focus-proxy')).toBeNull()
    expect(term.focusCalls).toBe(1)
    expect(host.isConnected).toBe(false)
  })

  it('focuses an already-opened terminal straight away even while its host holds new ones', () => {
    const sessionId = nextId()
    mount({ sessionId })
    cleanup()
    const again = mount({ sessionId, deferOpen: true })
    expect(screen.queryByTestId('terminal-focus-proxy')).toBeNull()
    expect(again.term.focusCalls).toBeGreaterThan(0)
    expect(document.activeElement).toBe(again.term.textarea)
  })

  it('prefers the dedicated --term-* surface variables over the general ones', () => {
    // A theme pack that sets --term-* colours the terminal surface independently
    // of the agent chat background (--bg) and text (--text).
    document.documentElement.style.setProperty('--bg', '#101010')
    document.documentElement.style.setProperty('--text', '#f0f0f0')
    document.documentElement.style.setProperty('--accent', '#111111')
    document.documentElement.style.setProperty('--accent-subtle', '#222222')
    document.documentElement.style.setProperty('--term-bg', '#001122')
    document.documentElement.style.setProperty('--term-fg', '#aabbcc')
    document.documentElement.style.setProperty('--term-cursor', '#ddeeff')
    document.documentElement.style.setProperty('--term-selection', '#334455')
    try {
      const { term } = mount()
      expect(term.options.theme?.background).toBe('#001122')
      expect(term.options.theme?.foreground).toBe('#aabbcc')
      expect(term.options.theme?.cursor).toBe('#ddeeff')
      expect(term.options.theme?.selectionBackground).toBe('#334455')
    } finally {
      for (const v of ['--bg', '--text', '--accent', '--accent-subtle',
        '--term-bg', '--term-fg', '--term-cursor', '--term-selection']) {
        document.documentElement.style.removeProperty(v)
      }
    }
  })

  it('falls back to --bg/--text/--accent/--accent-subtle when no --term-* is set', () => {
    // A pack written before the --term-* variables existed, or one that omits
    // them, keeps today's terminal colours.
    document.documentElement.style.setProperty('--bg', '#101010')
    document.documentElement.style.setProperty('--text', '#f0f0f0')
    document.documentElement.style.setProperty('--accent', '#111111')
    document.documentElement.style.setProperty('--accent-subtle', '#222222')
    try {
      const { term } = mount()
      expect(term.options.theme?.background).toBe('#101010')
      expect(term.options.theme?.foreground).toBe('#f0f0f0')
      expect(term.options.theme?.cursor).toBe('#111111')
      expect(term.options.theme?.selectionBackground).toBe('#222222')
    } finally {
      for (const v of ['--bg', '--text', '--accent', '--accent-subtle']) {
        document.documentElement.style.removeProperty(v)
      }
    }
  })

  it('orders the ANSI extremes by the terminal polarity, not the app polarity', () => {
    // A dark app with a light terminal is the case --term-bg/--term-fg exist
    // for. The ANSI black/white ends and the bright ramp must follow the
    // TERMINAL's own colours; keying them off the app's --bg/--text would put
    // ANSI white near #eee on a light terminal and render it invisible.
    document.documentElement.style.setProperty('--bg', '#111111')
    document.documentElement.style.setProperty('--text', '#eeeeee')
    document.documentElement.style.setProperty('--term-bg', '#fafafa')
    document.documentElement.style.setProperty('--term-fg', '#222222')
    try {
      const { term } = mount()
      const theme = term.options.theme as Record<string, string>
      // white is the light end: the terminal's own light background, not --text.
      expect(theme.white).toBe('#fafafa')
      expect(theme.black).toBe('#222222')
    } finally {
      for (const v of ['--bg', '--text', '--term-bg', '--term-fg']) {
        document.documentElement.style.removeProperty(v)
      }
    }
  })

  it('hides the pane and skips focus when not visible', () => {
    const { term, container } = mount({ visible: false })
    const wrap = container.firstElementChild!.firstElementChild as HTMLElement
    expect(wrap.style.display).toBe('none')
    expect(term.focusCalls).toBe(0)
  })

  it('re-attaches the cached xterm on remount instead of opening a second one', () => {
    const sessionId = nextId()
    const first = mount({ sessionId })
    cleanup()
    const second = mount({ sessionId })
    expect(second.term).toBe(first.term)
    expect(xt.FakeTerminal.instances).toHaveLength(1)
    expect(first.term.openCalls).toBe(1) // second mount took the appendChild path
    expect(second.container.querySelector('.xterm')).not.toBeNull()
  })

  it('renders the soft key bar only on a touch device', () => {
    mount()
    expect(screen.queryByTestId('key-bar')).toBeNull()
    cleanup()
    touch.value = true
    mount()
    expect(screen.getByTestId('key-bar')).toBeInTheDocument()
  })

  it('refits when the pane is resized, and skips a pane that has collapsed to zero height', () => {
    const observers: ResizeObserverCallback[] = []
    class CapturingResizeObserver {
      constructor(cb: ResizeObserverCallback) { observers.push(cb) }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('ResizeObserver', CapturingResizeObserver)
    const { fit } = mount()
    fit.fit.mockClear()
    const notify = () => act(() => {
      for (const cb of observers) cb([], {} as ResizeObserver)
    })
    notify()
    expect(fit.fit).toHaveBeenCalledTimes(1)
    sizes.offsetHeight = 0 // collapsed / hidden pane
    notify()
    expect(fit.fit).toHaveBeenCalledTimes(1) // no second fit
  })
})

/* ── disconnected banner ──────────────────────────────────────────────────── */

describe('CliPanel disconnected banner', () => {
  const DISCONNECTED_LABEL = i18nT('components.cliPanel.disconnected_message')
  const RECONNECT_LABEL = i18nT('components.cliPanel.reconnect')
  const RECONNECTING_LABEL = i18nT('components.cliPanel.reconnecting')

  it('shows no banner while connected or during an AUTOMATIC reconnect', () => {
    registry.connStatus.value = 'connected'
    mount()
    expect(screen.queryByText(DISCONNECTED_LABEL)).toBeNull()
    expect(screen.queryByText(RECONNECTING_LABEL)).toBeNull()
    cleanup()
    // Automatic reconnect: reconnecting status but NOT a user-initiated retry.
    registry.connStatus.value = 'reconnecting'
    registry.manualRetry.value = false
    mount()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('renders the disconnected banner with an enabled Reconnect button once the socket is dead', () => {
    registry.connStatus.value = 'disconnected'
    mount()
    // Retry exhaustion is a FAILED outcome: it renders through ErrorNotice
    // (role="alert", agent hand-off on), not the neutral status bar.
    const notice = screen.getByTestId('cli-panel-disconnected')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(DISCONNECTED_LABEL)
    expect(screen.queryByRole('status')).toBeNull()
    const button = screen.getByRole('button', { name: RECONNECT_LABEL })
    expect(button).toBeInTheDocument()
    expect(button).toBeEnabled()
  })

  it('re-arms the connection for this session when Reconnect is clicked', () => {
    registry.connStatus.value = 'disconnected'
    const { sessionId } = mount()
    fireEvent.click(screen.getByRole('button', { name: RECONNECT_LABEL }))
    expect(registry.retryTerminalConnection).toHaveBeenCalledWith(sessionId)
  })

  it('says why a refused shell was not opened instead of a bare disconnect', () => {
    registry.connStatus.value = 'disconnected'
    registry.wrongMachine.value = true
    mount({ cwd: '/w' })
    const banner = screen.getByTestId('cli-panel-disconnected')
    expect(banner).toHaveTextContent(i18nT('components.cliPanel.wrong_machine_message'))
    expect(screen.queryByText(DISCONNECTED_LABEL)).toBeNull()
    // Every redial meets the same refusal, so no Reconnect; the hand-off stays.
    expect(screen.queryByRole('button', { name: RECONNECT_LABEL })).toBeNull()
    expect(within(banner).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
  })

  it('names the gateway terminal limit and offers Reconnect for after one closes', () => {
    registry.connStatus.value = 'disconnected'
    registry.atLimit.value = true
    const { sessionId } = mount({ cwd: '/w' })
    const banner = screen.getByTestId('cli-panel-disconnected')
    expect(banner).toHaveTextContent(i18nT('components.cliPanel.at_limit_message'))
    expect(screen.queryByText(DISCONNECTED_LABEL)).toBeNull()
    // Close another terminal, then Reconnect.
    fireEvent.click(screen.getByRole('button', { name: RECONNECT_LABEL }))
    expect(registry.retryTerminalConnection).toHaveBeenCalledWith(sessionId)
  })

  it('shows the localized invalid-cwd error immediately and allows explicit recovery', () => {
    registry.connStatus.value = 'disconnected'
    registry.invalidCwd.value = true
    const cwd = '/work/another-workspace/long-directory-name-without-spaces/removed-project'
    const { sessionId, rerender } = mount({ cwd })
    const message = i18nT('components.cliPanel.invalid_cwd_message', { cwd })
    expect(message).not.toBe('components.cliPanel.invalid_cwd_message')
    expect(message).toContain(cwd)
    expect(screen.getByTestId('cli-panel-disconnected')).toHaveTextContent(message)
    expect(screen.getByTestId('cli-panel-disconnected')).toHaveAttribute('role', 'alert')
    expect(screen.queryByText(DISCONNECTED_LABEL)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: RECONNECT_LABEL }))
    expect(registry.retryTerminalConnection).toHaveBeenCalledWith(sessionId)

    registry.invalidCwd.value = false
    registry.connStatus.value = 'reconnecting'
    registry.manualRetry.value = true
    rerender(<CliPanel sessionId={sessionId} cwd={cwd} visible />)
    expect(screen.queryByText(message)).toBeNull()
    expect(screen.getByText(RECONNECTING_LABEL)).toBeInTheDocument()
    registry.connStatus.value = 'connected'
    registry.manualRetry.value = false
    rerender(<CliPanel sessionId={sessionId} cwd={cwd} visible />)
    expect(screen.queryByTestId('cli-panel-disconnected')).toBeNull()
  })

  it('keeps one contextual hand-off and both recovery controls outside the refused-path text', () => {
    registry.connStatus.value = 'disconnected'
    registry.invalidCwd.value = true
    const cwd = `/work/${'long-directory-without-spaces/'.repeat(12)}removed-project`
    const message = i18nT('components.cliPanel.invalid_cwd_message', { cwd })
    __resetErrorJournalForTests()
    __resetNavSeamForTests()
    const navigate = vi.fn()
    installSoftNavigate(navigate)
    try {
      const report = recordError({
        source: 'system', message, code: 'terminal_invalid_cwd',
        endpoint: '/api/ws/terminal/refused-workspace',
      })
      const { sessionId } = mount({ cwd })
      const notice = screen.getByTestId('cli-panel-disconnected')
      const text = within(notice).getByText(message)
      const handoff = within(notice).getByRole('button', { name: /ask the agent/i })
      const reconnect = screen.getByRole('button', { name: RECONNECT_LABEL })
      const startingDirectory = screen.getByRole('button', {
        name: i18nT('components.cliPanel.use_starting_directory'),
      })
      expect(text.textContent).toBe(message)
      expect(text.contains(handoff)).toBe(false)
      expect(text.contains(reconnect)).toBe(false)
      expect(text.contains(startingDirectory)).toBe(false)
      expect(within(notice).getAllByRole('button')).toEqual([handoff])
      expect(reconnect.parentElement).toBe(startingDirectory.parentElement)
      expect(reconnect.parentElement!.contains(handoff)).toBe(false)
      expect(within(notice.parentElement!).getAllByRole('button')).toHaveLength(3)

      fireEvent.click(reconnect)
      fireEvent.click(startingDirectory)
      expect(registry.retryTerminalConnection.mock.calls).toEqual([
        [sessionId], [sessionId, true, ''],
      ])
      fireEvent.click(handoff)
      expect(navigate.mock.calls).toEqual([['/chat']])
      expect(consumeChatHandoff()).toBe(askAgentPrompt(report))
      expect(consumeChatHandoff()).toBeNull()
    } finally {
      __resetErrorJournalForTests()
      __resetNavSeamForTests()
    }
  })

  it('shows the Reconnecting… banner with a disabled button during a MANUAL retry', () => {
    // The user clicked Reconnect and the dial is in flight: manualRetry is set
    // while the status is 'reconnecting'.
    registry.connStatus.value = 'reconnecting'
    registry.manualRetry.value = true
    mount()
    expect(screen.getByRole('status')).toHaveTextContent(RECONNECTING_LABEL)
    expect(screen.getByRole('button', { name: RECONNECT_LABEL })).toBeDisabled()
  })

  it('offers the starting directory only when the requested directory was refused', () => {
    registry.connStatus.value = 'disconnected'
    registry.invalidCwd.value = true
    const { sessionId, rerender } = mount({ cwd: '/missing/project' })
    const label = i18nT('components.cliPanel.use_starting_directory')
    expect(label).not.toBe('components.cliPanel.use_starting_directory')
    // The tooltip says where the shell opens, since the button cannot show the path.
    expect(screen.getByRole('button', { name: label })).toHaveAttribute(
      'title', expect.stringContaining('dashboard.terminal.cwd'),
    )
    fireEvent.click(screen.getByRole('button', { name: label }))
    expect(registry.retryTerminalConnection).toHaveBeenCalledWith(sessionId, true, '')

    registry.invalidCwd.value = false
    rerender(<CliPanel sessionId={sessionId} cwd="/missing/project" visible />)
    expect(screen.queryByRole('button', { name: label })).toBeNull()
  })

  it('returns to the disconnected presentation when a manual retry fails', () => {
    // Manual retry in flight → Reconnecting… with a disabled button.
    registry.connStatus.value = 'reconnecting'
    registry.manualRetry.value = true
    const { rerender, sessionId } = mount({ sessionId: 'pty-manual-fail' })
    expect(screen.getByText(RECONNECTING_LABEL)).toBeInTheDocument()

    // The dial fails: status flips back to disconnected and the manual flag
    // clears, so the banner returns to its disconnected (retryable) form.
    registry.connStatus.value = 'disconnected'
    registry.manualRetry.value = false
    rerender(<CliPanel sessionId={sessionId} visible />)
    expect(screen.getByText(DISCONNECTED_LABEL)).toBeInTheDocument()
    expect(screen.queryByText(RECONNECTING_LABEL)).toBeNull()
    expect(screen.getByRole('button', { name: RECONNECT_LABEL })).toBeEnabled()
  })

  it('disables completion while displaced and keeps it active for a connected pane', () => {
    registry.connStatus.value = 'disconnected'
    registry.displaced.value = true
    const { rerender, sessionId } = mount()
    expect(screen.getByTestId('completion')).toHaveAttribute('data-active', 'false')

    registry.connStatus.value = 'connected'
    registry.displaced.value = false
    rerender(<CliPanel sessionId={sessionId} visible />)
    expect(screen.getByTestId('completion')).toHaveAttribute('data-active', 'true')
  })

  it('names the other window, not a network failure, when the server displaced this socket', () => {
    // The registry parked the session after the server's `code: 'displaced'`
    // error frame: the banner must say so (neutral icon) rather than render
    // the generic disconnected copy, and Reconnect stays available to take
    // the terminal back deliberately.
    registry.connStatus.value = 'disconnected'
    registry.displaced.value = true
    const { sessionId } = mount()
    const banner = screen.getByRole('status')
    expect(banner).toHaveTextContent(i18nT('components.cliPanel.displaced_message'))
    expect(screen.queryByText(DISCONNECTED_LABEL)).toBeNull()
    expect(banner.querySelector('.text-danger')).toBeNull()
    // The button says what it does here -- take the terminal from the other
    // window -- not "Reconnect", which would imply repairing a broken link.
    expect(screen.queryByRole('button', { name: RECONNECT_LABEL })).toBeNull()
    const takeBack = screen.getByRole('button', { name: i18nT('components.cliPanel.use_here') })
    expect(takeBack).toBeEnabled()
    fireEvent.click(takeBack)
    expect(registry.retryTerminalConnection).toHaveBeenCalledWith(sessionId)
  })

  it('tells a keyboard user that Enter takes the displaced terminal back', () => {
    registry.connStatus.value = 'disconnected'
    registry.displaced.value = true
    mount()
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.cliPanel.displaced_enter_hint'))
    expect(screen.getByRole('button', { name: i18nT('components.cliPanel.use_here') }))
      .toHaveAttribute('aria-keyshortcuts', 'Enter')
  })

  it('drops the Enter hint on a touch device and for an ordinary disconnect', () => {
    registry.connStatus.value = 'disconnected'
    registry.displaced.value = true
    touch.value = true
    const { unmount } = mount()
    expect(screen.queryByTestId('cli-panel-displaced-enter-hint')).toBeNull()
    expect(screen.getByRole('button', { name: i18nT('components.cliPanel.use_here') }))
      .not.toHaveAttribute('aria-keyshortcuts')
    unmount()

    touch.value = false
    registry.displaced.value = false
    mount()
    expect(screen.queryByTestId('cli-panel-displaced-enter-hint')).toBeNull()
    expect(screen.getByRole('button', { name: RECONNECT_LABEL })).not.toHaveAttribute('aria-keyshortcuts')
  })

  it('T11: names the configuration, not a failure, when the gateway said the terminal is off', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const first = mount()
    act(() => { first.queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] }) })
    const notice = screen.getByTestId('cli-panel-disabled-by-config')
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice).toHaveTextContent(i18nT('components.cliPanel.terminal_off_message'))
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByTestId('cli-panel-disconnected')).toBeNull()
    expect(await screen.findByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') }))
      .toHaveAttribute('href', expect.stringContaining('dashboard.terminal.enabled'))

    // A policy lock, written into the cache by the look, names the policy instead.
    act(() => { first.queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    await waitFor(() => expect(screen.getByTestId('cli-panel-disabled-by-config'))
      .toHaveTextContent(i18nT('components.cliPanel.terminal_off_policy_message')))
    expect(screen.queryByRole('alert')).toBeNull()

    // The registry cleared the mark when the flag returned to true and redialled.
    first.unmount()
    registry.disabledByConfig.value = false
    registry.connStatus.value = 'reconnecting'
    mount()
    expect(screen.queryByTestId('cli-panel-disabled-by-config')).toBeNull()
  })

  it('T42: a tab in the terminal pop-out names the configuration with no link, since that window has no Settings', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    window.history.replaceState(null, '', '/popout/terminal')
    onTestFinished(() => window.history.replaceState(null, '', '/'))
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const { queryClient } = mount()
    expect(screen.getByTestId('cli-panel-disabled-by-config')).toHaveTextContent(i18nT('components.cliPanel.terminal_off_message'))
    await waitFor(() => expect(queryClient.getQueryData(['shared-crew', 'viewer', 'owner-ok'])).toBe(true))
    expect(screen.queryByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeNull()
  })

  it('T50: a refused tab whose list read has not answered offers no link, since a policy lock is not yet ruled out', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const { queryClient } = mount()
    await waitFor(() => expect(queryClient.getQueryData(['shared-crew', 'viewer', 'owner-ok'])).toBe(true))
    expect(screen.getByTestId('cli-panel-disabled-by-config')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeNull()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] }) })
    expect(await screen.findByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeInTheDocument()
  })

  it('T53: a failed refetch keeps an older off answer, which offers no link, since the lock may postdate it', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const { queryClient } = mount()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] }) })
    expect(await screen.findByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeInTheDocument()
    await act(async () => {
      await queryClient.fetchQuery({ queryKey: ['terminal-enabled'], queryFn: () => Promise.reject(new Error('terminal sessions 500')), retry: false, staleTime: 0 }).catch(() => {})
    })
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    await waitFor(() => expect(screen.queryByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeNull())
  })

  it('T54: a lock field that is not a boolean is no answer, so the banner offers no link', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const { queryClient } = mount()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] }) })
    expect(await screen.findByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeInTheDocument()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: 'true', sessions: [] }) })
    await waitFor(() => expect(screen.queryByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeNull())
    expect(screen.getByTestId('cli-panel-disabled-by-config')).toBeInTheDocument()
  })

  it('T47: a tab under a policy lock names the policy with no link, since the lock greys out the switch', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    onTestFinished(() => vi.mocked(api.viewerOwnerOk).mockRestore())
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    const { queryClient } = mount()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    await waitFor(() => expect(screen.getByTestId('cli-panel-disabled-by-config'))
      .toHaveTextContent(i18nT('components.cliPanel.terminal_off_policy_message')))
    await waitFor(() => expect(queryClient.getQueryData(['shared-crew', 'viewer', 'owner-ok'])).toBe(true))
    expect(screen.queryByRole('link', { name: i18nT('components.terminalOffNotice.open_settings') })).toBeNull()
  })

  it('T35: a tab the configuration turned off offers no Reconnect, since a redial is refused again', () => {
    registry.connStatus.value = 'disconnected'
    registry.disabledByConfig.value = true
    mount()
    expect(screen.getByTestId('cli-panel-disabled-by-config')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: RECONNECT_LABEL })).toBeNull()
  })
})

/* ── selection toolbar ────────────────────────────────────────────────────── */

describe('CliPanel selection toolbar', () => {
  it('stays hidden when the drag selected nothing but whitespace', () => {
    const { term, container } = mount({ onSendToChat: vi.fn() })
    term.selection = '   \n '
    endDrag(container, { x: 200, y: 100 })
    expect(screen.queryByRole('button', { name: COPY_LABEL })).toBeNull()
  })

  it('stays hidden when xterm reports no selection at all on mouseup', () => {
    const { term, container } = mount({ onSendToChat: vi.fn() })
    term.selection = '' // hasSelection() false → nothing is captured
    endDrag(container, { x: 200, y: 100 })
    expect(screen.queryByRole('button', { name: COPY_LABEL })).toBeNull()
  })

  it('keeps the toolbar when the selection merely changes rather than clearing', () => {
    const { term, container } = mount()
    term.selection = 'first'
    endDrag(container, { x: 200, y: 100 })
    term.selection = 'grown wider'
    act(() => { for (const cb of term.selectionListeners) cb() })
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
  })

  it('appears above the pointer with both actions once text is selected', () => {
    const { term, container } = mount({ onSendToChat: vi.fn() })
    term.selection = 'total 12'
    endDrag(container, { x: 200, y: 100 })
    const copy = screen.getByRole('button', { name: COPY_LABEL })
    expect(copy).toBeInTheDocument()
    expect(screen.getByRole('button', { name: SEND_LABEL })).toBeInTheDocument()
    // left = clamp(200 - 120/2) = 140; top = 100 - 32 - 8 = 60 (room above)
    const bar = copy.parentElement as HTMLElement
    expect(bar.style.left).toBe('140px')
    expect(bar.style.top).toBe('60px')
    expect(bar.style.opacity).toBe('1')
  })

  it('clamps to the left edge and flips below the line when there is no room above', () => {
    const { term, container } = mount({ onSendToChat: vi.fn() })
    term.selection = 'x'
    endDrag(container, { x: 4, y: 10 })
    const bar = screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement
    expect(bar.style.left).toBe('8px')  // 4 - 60 is off-pane → margin
    expect(bar.style.top).toBe('26px')  // 10 - 40 < 8 → drop below (10 + 16)
  })

  it('omits the send action when the host provides no chat sink', () => {
    const { term, container } = mount()
    term.selection = 'ls -la'
    endDrag(container, { x: 200, y: 100 })
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SEND_LABEL })).toBeNull()
  })

  it('dismisses itself when xterm reports the selection was cleared', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
    term.selection = ''
    act(() => { for (const cb of term.selectionListeners) cb() })
    expect(screen.queryByRole('button', { name: COPY_LABEL })).toBeNull()
  })

  it('dismisses itself when the viewport scrolls under it', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    act(() => { for (const cb of term.scrollListeners) cb() })
    expect(screen.queryByRole('button', { name: COPY_LABEL })).toBeNull()
  })

  it('prevents the default on its own mousedown so pressing a button cannot restart a drag', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    const bar = screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement
    expect(pressMouse(bar, { clientX: 10, clientY: 10 })).toBe(false)
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
  })

  it('survives a mouseup on itself while the selection is still live', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    const bar = screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement
    act(() => { fireEvent.mouseUp(bar, { clientX: 200, clientY: 100 }) })
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
  })

  it('stays put and shows Copied when its own Copy is clicked', async () => {
    // Only the timer is faked: the deferred selection read needs the
    // synchronous requestAnimationFrame stub.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    const copy = screen.getByRole('button', { name: COPY_LABEL })
    await act(async () => {
      fireEvent.mouseDown(copy, { clientX: 20, clientY: 250 })
      fireEvent.mouseUp(copy, { clientX: 20, clientY: 250 })
      fireEvent.click(copy)
    })
    const bar = screen.getByRole('button', { name: COPIED_LABEL }).parentElement as HTMLElement
    expect(bar.style.left).toBe('140px')
    expect(bar.style.top).toBe('60px')
  })

  it('takes the new selection of a drag that ends over it', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    onTestFinished(() => { vi.useRealTimers() })
    const writeText = vi.fn(() => Promise.resolve())
    setClipboard({ writeText })
    const { term, container } = mount()
    term.selection = 'first'
    endDrag(container, { x: 200, y: 100 })
    const copy = screen.getByRole('button', { name: COPY_LABEL })
    term.selection = 'second'
    act(() => {
      fireEvent.mouseDown(term.element!, { button: 0 })
      fireEvent.mouseUp(copy, { clientX: 60, clientY: 200 })
    })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
    expect(writeText).toHaveBeenCalledExactlyOnceWith('second')
  })

  it('does not move for a right or middle release', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    const wrap = endDrag(container, { x: 200, y: 100 })
    for (const button of [2, 1]) {
      act(() => {
        fireEvent.mouseDown(term.element!, { button })
        fireEvent.mouseUp(wrap, { button, clientX: 20, clientY: 250 })
      })
    }
    const bar = screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement
    expect(bar.style.left).toBe('140px')
    expect(bar.style.top).toBe('60px')
  })

  it('steps aside when the browser menu opens, so it is the only one up', () => {
    const { term, container } = mount()
    term.selection = 'kept'
    endDrag(container, { x: 200, y: 100 })
    act(() => { fireEvent.contextMenu(term.element!) })
    expect(screen.queryByRole('button', { name: COPY_LABEL })).toBeNull()
  })

  it('re-measures the toolbar position for a second selection', () => {
    const { term, container } = mount()
    term.selection = 'first'
    endDrag(container, { x: 200, y: 100 })
    expect((screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement).style.top).toBe('60px')
    term.selection = 'second'
    endDrag(container, { x: 60, y: 200 })
    const bar = screen.getByRole('button', { name: COPY_LABEL }).parentElement as HTMLElement
    expect(bar.style.left).toBe('8px')
    expect(bar.style.top).toBe('160px')
  })
})

/* ── copy ─────────────────────────────────────────────────────────────────── */

describe('CliPanel copy action', () => {
  // copyToClipboard's execCommand fallback gets a genuine chance to run now
  // that Copy routes through it, so any test asserting a residual failure (or
  // a successful fallback) must stub execCommand itself — happy-dom's own
  // implementation is unmocked and unreliable, same as every other clipboard
  // test in this suite (clipboard.test.ts, clipboardCov80.test.ts).
  const origExecCommand = Object.getOwnPropertyDescriptor(document, 'execCommand')
  function stubExecCommand(result: boolean) {
    Object.defineProperty(document, 'execCommand', {
      configurable: true,
      value: vi.fn(() => result),
    })
  }
  afterEach(() => {
    if (origExecCommand) Object.defineProperty(document, 'execCommand', origExecCommand)
    else delete (document as unknown as Record<string, unknown>).execCommand
  })

  describe('OSC 52 copy results', () => {
    beforeEach(() => { vi.spyOn(performance, 'now').mockReturnValue(10_000) })
    afterEach(() => { vi.restoreAllMocks() })

    async function copyFromTerminal(term: InstanceType<typeof xt.FakeTerminal>) {
      await act(async () => {
        term.pressKey('y')
        expect(term.osc52Handler!(`c;${btoa('terminal copy')}`)).toBe(true)
      })
    }

    it('shows a dismissable inline error at the terminal top-right when copying fails', async () => {
      const writeText = vi.fn(() => Promise.reject(new Error('denied')))
      setClipboard({ writeText })
      stubExecCommand(false)
      const { term } = mount()
      await copyFromTerminal(term)
      expect(writeText).toHaveBeenCalledExactlyOnceWith('terminal copy')
      const notice = screen.getByTestId('cli-panel-osc52-copy-error')
      expect(notice).toHaveAttribute('role', 'alert')
      expect(notice).toHaveTextContent(COPY_FAILED_LABEL)
      expect(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeInTheDocument()
      expect(notice).toHaveClass('absolute', 'top-2', 'right-2', 'z-20')
      expect(notice.parentElement).toBe(term.element!.parentElement!.parentElement)
      fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
      expect(screen.queryByTestId('cli-panel-osc52-copy-error')).toBeNull()
    })

    it('clears a failed OSC 52 copy notice after a successful copy', async () => {
      setClipboard(undefined)
      stubExecCommand(false)
      const { term } = mount()
      await copyFromTerminal(term)
      expect(screen.getByTestId('cli-panel-osc52-copy-error')).toBeInTheDocument()
      const writeText = vi.fn(() => Promise.resolve())
      setClipboard({ writeText })
      await copyFromTerminal(term)
      expect(writeText).toHaveBeenCalledExactlyOnceWith('terminal copy')
      expect(screen.queryByTestId('cli-panel-osc52-copy-error')).toBeNull()
    })

    it('shows a short-lived status notice at the terminal top-right when a copy succeeds', async () => {
      // Only the timer is faked: vitest's default fake set includes
      // requestAnimationFrame, which the pane's deferred reads depend on.
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      onTestFinished(() => { vi.useRealTimers() })
      const writeText = vi.fn(() => Promise.resolve())
      setClipboard({ writeText })
      const { term } = mount()
      await copyFromTerminal(term)
      expect(writeText).toHaveBeenCalledExactlyOnceWith('terminal copy')
      const notice = screen.getByTestId('cli-panel-osc52-copied')
      expect(notice).toHaveAttribute('role', 'status')
      expect(notice).toHaveTextContent(i18nT('components.cliPanel.osc52_copied'))
      expect(notice).toHaveClass('absolute', 'top-2', 'right-2', 'z-20')
      expect(notice.parentElement).toBe(term.element!.parentElement!.parentElement)
      expect(screen.queryByTestId('cli-panel-osc52-copy-error')).toBeNull()
      await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
      expect(screen.queryByTestId('cli-panel-osc52-copied')).toBeNull()
    })

    it('replaces the copied notice with the failure notice when a later copy fails', async () => {
      setClipboard({ writeText: vi.fn(() => Promise.resolve()) })
      const { term } = mount()
      await copyFromTerminal(term)
      expect(screen.getByTestId('cli-panel-osc52-copied')).toBeInTheDocument()
      setClipboard(undefined)
      stubExecCommand(false)
      await copyFromTerminal(term)
      expect(screen.getByTestId('cli-panel-osc52-copy-error')).toBeInTheDocument()
      expect(screen.queryByTestId('cli-panel-osc52-copied')).toBeNull()
    })

    it('routes cached terminal results to its remounted pane without notifying another session', async () => {
      const first = mount()
      first.unmount()
      const other = mount()
      const again = mount({ sessionId: first.sessionId })
      setClipboard(undefined)
      stubExecCommand(false)
      await copyFromTerminal(first.term)
      expect(within(again.container).getByTestId('cli-panel-osc52-copy-error')).toBeInTheDocument()
      expect(within(other.container).queryByTestId('cli-panel-osc52-copy-error')).toBeNull()
    })
  })

  it('copies the captured text, confirms, then dismisses the toolbar', async () => {
    // Only the timer is faked: vitest's default fake set includes
    // requestAnimationFrame, which would displace the synchronous stub the
    // deferred selection read depends on.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const writeText = vi.fn(() => Promise.resolve())
      setClipboard({ writeText })
      const { term, container } = mount()
      term.selection = 'drwxr-xr-x  4 user'
      endDrag(container, { x: 200, y: 100 })
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
      expect(writeText).toHaveBeenCalledWith('drwxr-xr-x  4 user')
      expect(screen.getByRole('button', { name: COPIED_LABEL })).toBeInTheDocument()
      // The confirmation lingers deliberately, then the toolbar goes away.
      await act(async () => { await vi.advanceTimersByTimeAsync(900) })
      expect(screen.queryByRole('button', { name: COPIED_LABEL })).toBeNull()
      expect(term.clearCalls).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  })

  /**
   * Routed through the shared helper: a missing clipboard API alone no
   * longer ends the attempt, since the execCommand fallback still gets a
   * real chance to land the text — confirm only when that also fails.
   */
  it('reports failure and keeps the selection when the clipboard is unavailable and the fallback also fails', async () => {
    setClipboard(undefined)
    stubExecCommand(false)
    const { term, container } = mount()
    term.selection = 'secret-free output'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
    expect(screen.getByRole('button', { name: COPY_FAILED_LABEL })).toBeInTheDocument()
    expect(term.clearCalls).toBe(0)
  })

  /**
   * The residual-failure case pairs with its opposite: when the fallback
   * DOES land the text despite no async API, the key must confirm success
   * rather than name a remedy nothing actually needed.
   */
  it('confirms success when the clipboard is unavailable but the execCommand fallback lands the text', async () => {
    setClipboard(undefined)
    stubExecCommand(true)
    const { term, container } = mount()
    term.selection = 'secret-free output'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
    expect(screen.getByRole('button', { name: COPIED_LABEL })).toBeInTheDocument()
  })

  /**
   * A permission-denied writeText no longer ends the attempt either: the
   * fallback still gets a real chance, and a working fallback means success,
   * not failure.
   */
  it('confirms success when the clipboard write is rejected but the execCommand fallback lands the text', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      setClipboard({ writeText: vi.fn(() => Promise.reject(new Error('denied'))) })
      stubExecCommand(true)
      const { term, container } = mount()
      term.selection = 'output'
      endDrag(container, { x: 200, y: 100 })
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
      expect(screen.getByRole('button', { name: COPIED_LABEL })).toBeInTheDocument()
      await act(async () => { await vi.advanceTimersByTimeAsync(900) })
      expect(term.clearCalls).toBe(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports failure when the clipboard write is rejected and the fallback also fails', async () => {
    setClipboard({ writeText: vi.fn(() => Promise.reject(new Error('denied'))) })
    stubExecCommand(false)
    const { term, container } = mount()
    term.selection = 'output'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: COPY_LABEL })) })
    expect(screen.getByRole('button', { name: COPY_FAILED_LABEL })).toBeInTheDocument()
    expect(term.clearCalls).toBe(0)
  })

  /**
   * The reason the fallback was once unusable here: its textarea `select()`
   * moved focus off whatever the user was working in. The helper now restores
   * the previously focused element with `{preventScroll:true}`, so the click
   * target (the Copy button itself) must still hold focus once a
   * fallback-routed copy completes, and no scratch textarea is left behind.
   */
  it('keeps the clicked Copy button focused after a copy that falls back to execCommand', async () => {
    setClipboard({ writeText: vi.fn(() => Promise.reject(new Error('denied'))) })
    stubExecCommand(true)
    const { term, container } = mount()
    term.selection = 'output'
    endDrag(container, { x: 200, y: 100 })
    const copyBtn = screen.getByRole('button', { name: COPY_LABEL })
    copyBtn.focus()
    await act(async () => { fireEvent.click(copyBtn) })
    expect(document.querySelector('textarea:not(.xterm-helper-textarea)')).toBeNull()
    expect(document.activeElement).toBe(copyBtn)
  })
})

/* ── copy on select ───────────────────────────────────────────────────────── */

describe('CliPanel copy on select', () => {
  /** A drag on the terminal screen: press with `button`, release on the wrapper. */
  function dragOnScreen(term: InstanceType<typeof xt.FakeTerminal>, container: HTMLElement, button = 0) {
    act(() => { fireEvent.mouseDown(term.element!, { button }) })
    endDrag(container, { x: 200, y: 100 })
  }

  it('copies the selection when the drag ends and keeps the toolbar up', async () => {
    setTerminalCopyOnSelect(true)
    const writeText = vi.fn(() => Promise.resolve())
    setClipboard({ writeText })
    const { term, container } = mount()
    term.selection = 'ip-10-0-3-17.internal'
    await act(async () => { dragOnScreen(term, container) })
    expect(writeText).toHaveBeenCalledWith('ip-10-0-3-17.internal')
    expect(screen.getByRole('button', { name: COPIED_LABEL })).toBeInTheDocument()
    expect(term.clearCalls).toBe(0)
  })

  it('does nothing until Copy is pressed when the preference is off', async () => {
    const writeText = vi.fn(() => Promise.resolve())
    setClipboard({ writeText })
    const { term, container } = mount()
    term.selection = 'ip-10-0-3-17.internal'
    await act(async () => { dragOnScreen(term, container) })
    expect(writeText).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: COPY_LABEL })).toBeInTheDocument()
  })

  it('leaves the clipboard alone unless the release ends a left press on the screen', async () => {
    setTerminalCopyOnSelect(true)
    const writeText = vi.fn(() => Promise.resolve())
    setClipboard({ writeText })
    const { term, container } = mount()
    term.selection = 'ip-10-0-3-17.internal'
    // A right-click on the old selection.
    await act(async () => { dragOnScreen(term, container, 2) })
    // A press on the pane outside the screen (the find bar, a banner).
    const wrap = container.firstElementChild!.firstElementChild as HTMLElement
    await act(async () => {
      fireEvent.mouseDown(wrap, { button: 0 })
      endDrag(container, { x: 200, y: 100 })
    })
    // A screen press released elsewhere, then a press outside released here.
    await act(async () => {
      fireEvent.mouseDown(term.element!, { button: 0 })
      fireEvent.mouseDown(document.body, { button: 0 })
      endDrag(container, { x: 200, y: 100 })
    })
    expect(writeText).not.toHaveBeenCalled()
  })

  it('says Copy failed when the clipboard refuses the write', async () => {
    setTerminalCopyOnSelect(true)
    setClipboard(undefined)
    const origExecCommand = Object.getOwnPropertyDescriptor(document, 'execCommand')
    Object.defineProperty(document, 'execCommand', { configurable: true, value: vi.fn(() => false) })
    try {
      const { term, container } = mount()
      term.selection = 'ip-10-0-3-17.internal'
      await act(async () => { dragOnScreen(term, container) })
      expect(screen.getByRole('button', { name: COPY_FAILED_LABEL })).toBeInTheDocument()
    } finally {
      if (origExecCommand) Object.defineProperty(document, 'execCommand', origExecCommand)
      else delete (document as unknown as Record<string, unknown>).execCommand
    }
  })
})

describe('CliPanel Copy all output', () => {
  it('copies the whole scrollback with wrapped rows rejoined, and confirms in the pane', async () => {
    const writeText = vi.fn(() => Promise.resolve())
    setClipboard({ writeText })
    const { term, sessionId } = mount()
    term.rows = [
      { text: '$ ls', empty: 3 },
      { text: 'a long line that wraps on a ' },
      { text: 'space', wrapped: true, empty: 2 },
      // A wide character that did not fit the last column left it empty.
      { text: 'a中中', empty: 1 },
      { text: '中', wrapped: true },
      { text: '$ ' },
      { text: '', empty: 8 },
    ]
    term.selection = 'not this'
    await act(async () => { copyTerminalOutput(sessionId) })
    expect(writeText).toHaveBeenCalledExactlyOnceWith('$ ls\na long line that wraps on a space\na中中中\n$')
    expect(screen.getByTestId('cli-panel-osc52-copied')).toBeInTheDocument()
  })
})

/* ── send to chat ─────────────────────────────────────────────────────────── */

/** Answer POST /api/terminal/redact with `text`, or a failure status. */
function mockRedact(text: string, ok = true, status = 200) {
  const f = vi.fn(() => Promise.resolve({
    ok, status, json: () => Promise.resolve({ text }),
  } as unknown as Response))
  vi.stubGlobal('fetch', f)
  return f
}

describe('CliPanel send-to-chat', () => {
  it('redacts the whole selection server-side, then hands off a fenced block with the live cwd', async () => {
    const f = mockRedact('token REDACTED here')
    registry.getTerminalCwd.mockReturnValue('/srv/app/sub')
    const onSendToChat = vi.fn()
    const { term, container, sessionId } = mount({ cwd: '/srv/app', onSendToChat })
    term.selection = 'token abc123 here'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })

    expect(f).toHaveBeenCalledWith('/api/terminal/redact', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ text: 'token abc123 here' }),
    }))
    expect(registry.getTerminalCwd).toHaveBeenCalledWith(sessionId)
    // Live cwd wins over the spawn dir, and the fence is the default three ticks.
    expect(onSendToChat).toHaveBeenCalledWith(
      'Terminal output (`/srv/app/sub`):\n```\ntoken REDACTED here\n```',
    )
    expect(term.clearCalls).toBe(1)
    expect(screen.queryByRole('button', { name: SEND_LABEL })).toBeNull()
  })

  it('falls back to the spawn cwd when the live cwd is unknown', async () => {
    mockRedact('plain')
    const onSendToChat = vi.fn()
    const { term, container } = mount({ cwd: '/spawn/dir', onSendToChat })
    term.selection = 'plain'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })
    expect(onSendToChat).toHaveBeenCalledWith('Terminal output (`/spawn/dir`):\n```\nplain\n```')
  })

  it('omits the path entirely when no cwd is known', async () => {
    mockRedact('plain')
    const onSendToChat = vi.fn()
    const { term, container } = mount({ onSendToChat })
    term.selection = 'plain'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })
    expect(onSendToChat).toHaveBeenCalledWith('Terminal output:\n```\nplain\n```')
  })

  it('widens the fence past the longest backtick run in the output', async () => {
    mockRedact('see ```code``` and ````wide```` here')
    const onSendToChat = vi.fn()
    const { term, container } = mount({ onSendToChat })
    term.selection = 'anything'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })
    const handoff = onSendToChat.mock.calls[0][0] as string
    expect(handoff).toContain('\n`````\nsee ```code``` and ````wide```` here\n`````')
  })

  it('fails closed on a redaction error: nothing is inserted and the selection survives', async () => {
    mockRedact('', false, 500)
    const onSendToChat = vi.fn()
    const { term, container } = mount({ onSendToChat })
    term.selection = 'token abc123'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })
    expect(onSendToChat).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: SEND_FAILED_LABEL })).toBeInTheDocument()
    expect(term.clearCalls).toBe(0) // toolbar kept so the user can retry
  })

  it('fails closed when the redaction request itself throws', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('offline'))))
    const onSendToChat = vi.fn()
    const { term, container } = mount({ onSendToChat })
    term.selection = 'output'
    endDrag(container, { x: 200, y: 100 })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: SEND_LABEL })) })
    expect(onSendToChat).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: SEND_FAILED_LABEL })).toBeInTheDocument()
  })
})

/* ── theme + font observers ───────────────────────────────────────────────── */

describe('CliPanel theme and font sync', () => {
  it('repaints cached terminals when the document theme attribute flips', async () => {
    const { term } = mount()
    document.documentElement.style.setProperty('--bg', '#222233')
    try {
      act(() => { document.documentElement.setAttribute('data-theme', 'legacy-default') })
      await waitFor(() => expect(term.options.theme?.background).toBe('#222233'))
    } finally {
      document.documentElement.style.removeProperty('--bg')
    }
  })

  it('treats a custom-theme <style> insertion as a theme signal', () => {
    // A custom theme's vars only resolve once useTheme injects its <style> into
    // <head>, with no data-theme change to notice -- so the observer has to act on
    // that insertion or the terminal stays on the boot-default palette.
    //
    // Asserted on the CLASSIFIER, not through a live MutationObserver: happy-dom's
    // record delivery for a <head> childList registration is bistable in this suite
    // (identical file, `--coverage` passes and without it does not), so the observer
    // route reports on the environment rather than on this rule. `isThemeSignal` is
    // the whole decision the callback makes.
    const style = document.createElement('style')
    style.id = 'mc-custom-theme-probe'
    expect(isThemeSignal([{ type: 'childList', addedNodes: [style] } as unknown as MutationRecord]))
      .toBe(true)
  })

  it('ignores a <style> insertion that is not a custom theme', () => {
    const style = document.createElement('style')
    style.id = 'unrelated-style'
    expect(isThemeSignal([{ type: 'childList', addedNodes: [style] } as unknown as MutationRecord]))
      .toBe(false)
  })

  it('treats a data-theme attribute change as a theme signal', () => {
    expect(isThemeSignal([{ type: 'attributes', addedNodes: [] } as unknown as MutationRecord]))
      .toBe(true)
  })

  it('still repaints after a frame handle whose callback never fires', async () => {
    // requestAnimationFrame may return a live handle whose callback never runs.
    // happy-dom does exactly that -- a truthy `{}` when the window is closed or
    // a timer-loop limit trips -- and browsers drop queued frames for a page in
    // the back/forward cache. A scheduler that defers to any pending handle
    // latches on the first such frame and drops every later theme signal, so the
    // terminal stops tracking the app theme for the life of the page. Reproduced
    // deterministically here rather than waiting for the load-dependent version
    // of it to bite a CI shard.
    const { term } = mount()
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })

    // One dead frame, exactly as the environment would hand it over.
    vi.stubGlobal('requestAnimationFrame', () => ({}) as unknown as number)
    act(() => { document.documentElement.setAttribute('data-theme', 'probe') })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })

    // Frames work again, and a real theme signal arrives. The signal is a data-theme
    // flip with an inline var, not a <head> <style> insertion: the SUBJECT here is the
    // scheduler, and happy-dom's <head> childList delivery is bistable in this suite,
    // so using it would make a scheduler test fail for an unrelated reason. Which
    // records count as a signal is covered by the `isThemeSignal` cases above.
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0 })
    document.documentElement.style.setProperty('--accent', '#ff8800')
    try {
      act(() => { document.documentElement.setAttribute('data-theme', 'probe-live') })
      await waitFor(() => expect(term.options.theme?.cursor).toBe('#ff8800'))
    } finally {
      document.documentElement.style.removeProperty('--accent')
    }
  })

  it('ignores an unrelated style element added to <head>', async () => {
    const { term } = mount()
    // Drain any observer records queued by earlier tests before measuring.
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    const before = term.options.theme
    const style = document.createElement('style')
    style.id = 'unrelated-style'
    act(() => { document.head.appendChild(style) })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(term.options.theme).toBe(before) // same object -> no refresh ran
  })

  it('pushes a font-size preference change onto every live terminal and refits', () => {
    const { term, fit } = mount()
    fit.fit.mockClear()
    act(() => { setTerminalFontSize(19) })
    expect(term.options.fontSize).toBe(19)
    expect(term.fontFamilyWrites.slice(-2)).toEqual(['monospace', term.options.fontFamily])
    expect(fit.fit).toHaveBeenCalled()
  })

  it('skips the refit for a hidden pane whose cell would measure zero', () => {
    const { term, fit } = mount()
    term.offsetParent = null // display:none / detached
    fit.fit.mockClear()
    const writesBefore = term.fontFamilyWrites.length
    act(() => { setTerminalFontSize(21) })
    expect(term.options.fontSize).toBe(21) // option still applied
    // Only the plain family assignment — no monospace/restore re-measure toggle.
    expect(term.fontFamilyWrites).toHaveLength(writesBefore + 1)
    expect(fit.fit).not.toHaveBeenCalled()
  })

  it('constructs a terminal with the default block cursor', () => {
    const { term } = mount()
    expect(term.options.cursorStyle).toBe('block')
  })

  it('pushes a cursor-style preference change onto every live terminal', () => {
    const { term } = mount()
    act(() => { setTerminalCursorStyle('bar') })
    expect(term.options.cursorStyle).toBe('bar')
    act(() => { setTerminalCursorStyle('underline') })
    expect(term.options.cursorStyle).toBe('underline')
  })
})

/* ── web font readiness ───────────────────────────────────────────────────── */

describe('CliPanel web-font refit', () => {
  const original = Object.getOwnPropertyDescriptor(Document.prototype, 'fonts')
  function setFonts(value: unknown) {
    Object.defineProperty(document, 'fonts', { value, configurable: true })
  }
  afterEach(() => {
    Reflect.deleteProperty(document, 'fonts')
    if (original) Object.defineProperty(Document.prototype, 'fonts', original)
  })

  it('refits once the pending web fonts settle and after explicitly loading the terminal font', async () => {
    const load = vi.fn(() => Promise.resolve([]))
    // The terminal font is still loading when xterm opens, and has loaded by
    // the time `ready` settles: that change is what earns a re-measure.
    let loaded = false
    let settle!: () => void
    const ready = new Promise<void>(r => { settle = r })
    setFonts({ ready, load, check: () => loaded })
    const { term, fit } = mount()
    loaded = true
    await act(async () => { settle(); await Promise.resolve() })
    // The pre-loaded family must match the terminal's configured stack — the
    // previous implementation hardcoded 'JetBrains Mono', which silently
    // missed any custom Terminal Font Family (Nerd Fonts, OpenDyslexicMono,
    // etc.), so xterm's canvas renderer measured against the fallback until
    // some other var(--mono) surface forced the load. Asserting against
    // `term.options.fontFamily` pins the fix: whatever family the terminal
    // was configured with is what gets pre-loaded.
    const configuredFontFamily = term.options.fontFamily
    expect(configuredFontFamily).toBeTruthy()
    expect(load).toHaveBeenCalledWith(expect.stringContaining(configuredFontFamily!))
    expect(fit.fit).toHaveBeenCalled()
    expect(term.fontFamilyWrites).toContain('monospace')
  })

  it('survives an engine that rejects the font-load spec', async () => {
    setFonts({ ready: Promise.resolve(), load: () => { throw new Error('bad spec') } })
    const { fit } = mount()
    await act(async () => { await Promise.resolve() })
    expect(fit.fit).toHaveBeenCalled() // the `ready` handler still refits
  })

  it('swallows a rejected font load without escaping the effect', async () => {
    setFonts({ ready: Promise.resolve(), load: () => Promise.reject(new Error('nope')) })
    mount()
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(screen.getByTestId('completion')).toBeInTheDocument()
  })

  it('no-ops when the document exposes no font set', () => {
    setFonts(undefined)
    const { term } = mount()
    expect(term.openCalls).toBe(1)
  })
})

/* ── teardown + PTY delete ────────────────────────────────────────────────── */

describe('disposeTerminalSession', () => {
  it('closes the socket, disposes the xterm, and evicts it from the cache', () => {
    const sessionId = nextId()
    const first = mount({ sessionId })
    cleanup()
    disposeTerminalSession(sessionId)
    expect(registry.disposeTerminalConnection).toHaveBeenCalledWith(sessionId)
    expect(first.term.disposed).toBe(true)
    // Evicted: the next mount of the same id constructs a fresh terminal.
    const second = mount({ sessionId })
    expect(second.term).not.toBe(first.term)
    expect(xt.FakeTerminal.instances).toHaveLength(2)
  })

  it('is a safe no-op for a session that was never cached', () => {
    expect(() => disposeTerminalSession('never-opened')).not.toThrow()
    expect(registry.disposeTerminalConnection).toHaveBeenCalledWith('never-opened')
  })
})

describe('useDeleteTerminalSession', () => {
  it('DELETEs the backend PTY for the given session', async () => {
    const f = vi.fn(() => Promise.resolve({ ok: true, status: 200 } as unknown as Response))
    vi.stubGlobal('fetch', f)
    const { result } = renderHookWithProviders(() => useDeleteTerminalSession())
    await act(async () => { await result.current.mutateAsync('pty-42') })
    // `keepalive` lets the last popout tab's DELETE outlive its window.
    expect(f).toHaveBeenCalledWith('/api/terminal/sessions/pty-42', { method: 'DELETE', keepalive: true })
  })

  it('surfaces a non-ok response as a mutation error carrying the status', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: false, status: 409 } as unknown as Response)))
    const { result } = renderHookWithProviders(() => useDeleteTerminalSession())
    await expect(
      act(async () => { await result.current.mutateAsync('pty-43') }),
    ).rejects.toThrow('Failed to delete terminal session (409)')
  })

  it('treats 404 as already gone: no error, and the close-failed toast stays down', async () => {
    // The backend answers 404 once the PTY has been reaped (idle sweep, gateway
    // restart, a second close racing the first); the shell is stopped, which
    // is the outcome the user asked for, so the toast must not claim otherwise.
    setTerminalCloseFailed(false)
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: false, status: 404 } as unknown as Response)))
    const { result } = renderHookWithProviders(() => ({
      del: useDeleteTerminalSession(),
      failed: useTerminalCloseFailed(),
    }))
    await act(async () => { await result.current.del.mutateAsync('pty-44') })
    expect(result.current.del.isError).toBe(false)
    expect(result.current.failed).toBe(false)
  })
})
