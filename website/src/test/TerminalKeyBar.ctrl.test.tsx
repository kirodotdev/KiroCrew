/**
 * The key bar's sticky Ctrl (#55142): a touch keyboard has no Ctrl key, so a tap
 * latches it and the next character typed into the terminal reaches the shell
 * as its control code. Real TerminalKeyBar and real terminalRegistry; only xterm
 * and the socket are doubles, and a typed key is what xterm's onData emits.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { Terminal } from '@xterm/xterm'
import type { FitAddon } from '@xterm/addon-fit'
import TerminalKeyBar from '../components/TerminalKeyBar'
import { disposeTerminalConnection, ensureTerminalConnection, pasteIntoTerminal } from '../utils/terminalRegistry'

class FakeSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  static last: FakeSocket | null = null
  readyState = FakeSocket.CONNECTING
  binaryType = 'blob'
  sent: string[] = []
  onopen: (() => void) | null = null
  onmessage: (() => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(public url: string) { FakeSocket.last = this }
  send(data: string | Uint8Array) { this.sent.push(typeof data === 'string' ? data : new TextDecoder().decode(data)) }
  close() { this.readyState = FakeSocket.CLOSED }
}

const SESSION = 'ctrl-latch'

const osc52 = { suspend: vi.fn(), resume: vi.fn(), closeWindow: vi.fn(), closeWindowFor: vi.fn() }

/** Dial a fresh socket for `term`, as a terminal tab does; it is not open yet. */
function dial(term: Terminal): FakeSocket {
  ensureTerminalConnection(SESSION, term, { fit() {} } as unknown as FitAddon, undefined, undefined, undefined, osc52)
  return FakeSocket.last!
}

/** Connect `term` to a fresh open socket, as a terminal tab does. */
function connect(term: Terminal): FakeSocket {
  const ws = dial(term)
  ws.readyState = FakeSocket.OPEN
  ws.onopen?.()
  return ws
}

/** A terminal wired to an open socket (or, with `open: false`, one still dialing),
 *  plus a way to type into it as xterm would. */
function connectedTerm({ open = true } = {}) {
  // A shown terminal's host, which holds xterm's textarea; jsdom lays nothing out.
  const element = document.body.appendChild(document.createElement('div'))
  Object.defineProperty(element, 'offsetParent', { value: document.body })
  const textarea = element.appendChild(document.createElement('textarea'))
  const keydowns: KeyboardEvent[] = []
  textarea.addEventListener('keydown', e => keydowns.push(e))
  // xterm keeps every onData listener, in order, for the cached terminal's life.
  const listeners: ((data: string) => void)[] = []
  const term = {
    textarea,
    element,
    cols: 80,
    rows: 24,
    onData: (cb: (data: string) => void) => { listeners.push(cb); return { dispose() {} } },
    onResize: () => ({ dispose() {} }),
    // xterm's paste emits the text on the data path, as typing does.
    paste: (text: string) => { for (const cb of listeners) cb(text) },
    reset() {},
    write() {},
  } as unknown as Terminal
  const ws = open ? connect(term) : dial(term)
  // The latch's callback re-renders the bar, so a typed key runs inside act.
  const type = (data: string) => act(() => { for (const cb of listeners) cb(data) })
  return { term, ws, keydowns, type }
}

const ctrl = () => screen.getByRole('button', { name: 'Control' })
const latched = () => ctrl().getAttribute('aria-pressed')
const label = () => ctrl().textContent
/** What reached the shell as keys: every frame but the JSON control messages. */
const keys = (ws: FakeSocket) => ws.sent.filter(s => !s.startsWith('{'))

/** The Paste key's clipboard read, for this test only. */
function stubReadText(readText: () => Promise<string>) {
  const orig = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { readText } })
  onTestFinished(() => {
    if (orig) Object.defineProperty(navigator, 'clipboard', orig)
    else delete (navigator as unknown as Record<string, unknown>).clipboard
  })
}

describe('the sticky Ctrl key', () => {
  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeSocket)
    osc52.closeWindowFor.mockClear()
  })
  afterEach(() => {
    cleanup()
    disposeTerminalConnection(SESSION)
    vi.unstubAllGlobals()
  })

  it('sends the next typed character as its control code, once', async () => {
    const { term, ws, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    // Its own group, the first in the caps that scroll, holding no other key.
    const group = screen.getByTestId('terminal-key-caps').firstElementChild!
    expect(group.contains(ctrl())).toBe(true)
    expect(group.querySelectorAll('button')).toHaveLength(1)
    expect(latched()).toBe('false')
    expect(label()).toBe('ctrl')

    await userEvent.click(ctrl())
    expect(latched()).toBe('true')
    expect(label()).toBe('ctrl +')
    type('d')
    type('d')

    expect(keys(ws)).toEqual(['\x04', 'd'])
    expect(latched()).toBe('false')
    expect(label()).toBe('ctrl')
  })

  it.each([['D', '\x04'], ['[', '\x1b'], ['@', '\x00'], [' ', '\x00'], ['1', '1']])('sends %j as %j and unlatches', async (typed, sent) => {
    const { term, ws, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    type(typed)
    expect(keys(ws)).toEqual([sent])
    expect(latched()).toBe('false')
  })

  it('moves focus to the terminal when latched from the keyboard, so the next key reaches it', async () => {
    const { term } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    ctrl().focus()
    await userEvent.keyboard(' ')
    expect(latched()).toBe('true')
    expect(document.activeElement).toBe(term.textarea)
  })

  it('leaves longer input alone and stays latched for the next key', async () => {
    const { term, ws, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    type('\x1b[?1;2c')
    expect(latched()).toBe('true')
    type('r')
    expect(keys(ws)).toEqual(['\x1b[?1;2c', '\x12'])
  })

  it('cancels on a second tap, and when the bar goes away', async () => {
    const { term, ws, type } = connectedTerm()
    const { unmount } = render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    await userEvent.click(ctrl())
    expect(latched()).toBe('false')
    expect(label()).toBe('ctrl')
    type('d')
    await userEvent.click(ctrl())
    unmount()
    type('d')
    expect(keys(ws)).toEqual(['d', 'd'])
  })

  it('is spent by a bar key, which sends an arrow with Ctrl', async () => {
    const { term, ws, keydowns, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    expect(keydowns).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Left arrow' }))
    await userEvent.click(screen.getByRole('button', { name: 'Left arrow' }))
    // A key that reaches no data path (an open completion menu claims Tab) spends it too.
    await userEvent.click(ctrl())
    await userEvent.click(screen.getByRole('button', { name: 'Tab' }))
    expect(keydowns.map(e => [e.key, e.ctrlKey])).toEqual([['ArrowLeft', true], ['ArrowLeft', false], ['Tab', false]])
    expect(latched()).toBe('false')
    type('d')
    expect(keys(ws)).toEqual(['d'])
  })

  it('is spent by the Paste key, so a one-letter paste arrives as that letter', async () => {
    const { term, ws } = connectedTerm()
    stubReadText(() => Promise.resolve('d'))
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    await userEvent.click(screen.getByRole('button', { name: 'Paste' }))
    expect(latched()).toBe('false')
    await vi.waitFor(() => expect(keys(ws)).toEqual(['d']))
  })

  it('is spent by a Paste whose clipboard read lands after Ctrl was tapped', async () => {
    const { term, ws } = connectedTerm()
    let deliver!: (text: string) => void
    stubReadText(() => new Promise<string>(resolve => { deliver = resolve }))
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(screen.getByRole('button', { name: 'Paste' }))
    await userEvent.click(ctrl())
    expect(latched()).toBe('true')
    await act(async () => { deliver('d') })
    expect(keys(ws)).toEqual(['d'])
    expect(latched()).toBe('false')
  })

  it('is spent by a paste from the system menu, which arrives as the letter it pasted', async () => {
    const { term, ws } = connectedTerm()
    // xterm's own paste handler, on its textarea, delivers the pasted text as data.
    term.textarea!.addEventListener('paste', () => term.paste('d'))
    render(<TerminalKeyBar term={term} />)
    await userEvent.click(ctrl())
    act(() => { term.textarea!.dispatchEvent(new Event('paste', { bubbles: true })) })
    expect(keys(ws)).toEqual(['d'])
    expect(latched()).toBe('false')
  })

  it('leaves a held paste that goes out after Ctrl was tapped as text, and stays latched for the next key', async () => {
    // Only the held paste's poll and its clock are fake; the clicks keep real timeouts.
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-12-18T00:00:00Z'))
    const { term, ws, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    // The shell has not turned bracketed paste on, so the paste is held while Ctrl is tapped.
    pasteIntoTerminal(SESSION, 'y')
    await userEvent.click(ctrl())
    expect(keys(ws)).toEqual([])
    // The hold runs out (EARLY_PASTE_WAIT_MS) and the paste goes as plain text.
    act(() => { vi.advanceTimersByTime(3000) })
    expect(keys(ws)).toEqual(['y'])
    expect(latched()).toBe('true')
    type('d')
    expect(keys(ws)).toEqual(['y', '\x04'])
  })

  it('hands the OSC 52 copy guard the control code it sent, which the guard saw as a letter', async () => {
    const { term, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    type('m')
    expect(osc52.closeWindowFor).not.toHaveBeenCalled()
    await userEvent.click(ctrl())
    type('m')
    expect(osc52.closeWindowFor.mock.calls).toEqual([['\r']])
  })

  it('is spent by the live connection after the tab reconnected', async () => {
    const { term, type } = connectedTerm()
    render(<TerminalKeyBar term={term} />)
    // A pop-out and back: the first connection is released, its listener stays on the term.
    disposeTerminalConnection(SESSION)
    const ws = connect(term)
    await userEvent.click(ctrl())
    type('c')
    expect(keys(ws)).toEqual(['\x03'])
    expect(latched()).toBe('false')
  })

  it('sends each key once after a tab released before its socket opened reconnected', async () => {
    const { term, type } = connectedTerm({ open: false })
    render(<TerminalKeyBar term={term} />)
    // A pop-out before the first socket opens, and back: the released listener stays on the term.
    disposeTerminalConnection(SESSION)
    const ws = connect(term)
    await userEvent.click(ctrl())
    type('a')
    expect(keys(ws)).toEqual(['\x01'])
    type('a')
    expect(keys(ws)).toEqual(['\x01', 'a'])
  })
})
