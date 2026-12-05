/**
 * The pet's chat panel after its socket drops in the middle of a reply.
 *
 * The panel draws a turn from the bridge's frames: `chat_chunk` text while it
 * streams, then `chat_message` with the whole reply and `chat_done`. Frames sent
 * while the socket is down reach nobody. When the socket comes back, the
 * gateway's first `slots` frame (`{"type": "slots", "data": [...]}`) says
 * whether the pet's slot still runs, and a turn that ended in the gap has to be
 * read back from the slot's history.
 *
 * These tests drive the real bridge and the real panel over a fake socket.
 */
import React from 'react'
import { act, cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18nT } from '../../../i18n/t'

class FakeWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 3
  static all: FakeWebSocket[] = []
  // The bridge's silence watchdog reads this: a socket left OPEN by an earlier
  // test would be "replaced" by that test's abandoned bridge, adding to `all`.
  readyState = FakeWebSocket.CONNECTING
  onopen: (() => void) | null = null
  onmessage: ((ev: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(readonly url: string) {
    FakeWebSocket.all.push(this)
  }
  open(): void {
    this.readyState = FakeWebSocket.OPEN
    this.onopen?.()
  }
  shut(): void {
    this.readyState = FakeWebSocket.CLOSED
    this.onclose?.()
  }
  send(): void {}
  close(): void {}
  frame(type: string, data: unknown): void {
    this.onmessage?.({ data: JSON.stringify({ type, data }) })
  }
}

const history: { rows: Record<string, unknown>[]; reads: number; settled: number } = { rows: [], reads: 0, settled: 0 }

const user = (content: string, ts: number) => ({ role: 'user', content, timestamp: ts, meta: { mid: `u${ts}` } })
const reply = (content: string, ts: number) => ({ role: 'assistant', content, timestamp: ts, meta: { mid: `a${ts}` } })

/** The api seam spreads these bridge functions unchanged (`...panel` in mochiApi.ts). */
function mockApiSeam() {
  vi.doMock('../src/mochiApi', async () => {
    const p = await import('../panel/panelBridge')
    return {
      api: {
        onChatChunk: p.onChatChunk,
        onChatDone: p.onChatDone,
        onChatMessage: p.onChatMessage,
        onSlotsUpdate: p.onSlotsUpdate,
        onBackendStatus: p.onBackendStatus,
        getBackendStatus: p.getBackendStatus,
        getChatHistory: p.getChatHistory,
        readChatHistory: () => p.readChatHistory().then((rows) => { history.settled++; return rows }),
      },
    }
  })
}

// The panel's first import compiles its markdown stack; keep that out of the tests' timeout.
beforeAll(async () => {
  mockApiSeam()
  await import('../src/renderer/ChatPanel')
}, 60_000)

beforeEach(() => {
  // A fresh bridge per test: its socket and listeners are module state.
  vi.resetModules()
  mockApiSeam()
  FakeWebSocket.all = []
  history.rows = []
  history.reads = 0
  history.settled = 0
  vi.stubGlobal('WebSocket', FakeWebSocket as unknown as typeof WebSocket)
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/chat/slots/mochi') {
        history.reads++
        const rows = history.rows
        return { ok: true, json: async () => ({ messages: rows }) }
      }
      return { ok: true, json: async () => ({}) }
    }),
  )
})

afterEach(() => {
  for (const ws of FakeWebSocket.all) ws.readyState = FakeWebSocket.CLOSED
  cleanup()
  vi.unstubAllGlobals()
})

const last = () => FakeWebSocket.all[FakeWebSocket.all.length - 1]
const frame = (ws: FakeWebSocket, type: string, data: unknown) => act(async () => ws.frame(type, data))
const paint = () => act(async () => { await new Promise((r) => requestAnimationFrame(() => r(null))) })

async function mount() {
  const { ChatPanel } = await import('../src/renderer/ChatPanel')
  const view = render(<ChatPanel />)
  await act(async () => {})
  await act(async () => { last().open() })
  return view
}

async function startReply(ws: FakeWebSocket) {
  await frame(ws, 'slots', [{ key: 'mochi', running: true }])
  await frame(ws, 'chat_chunk', { slot: 'mochi', content: 'Half a repl' })
  await paint()
}

/** The socket closes, then the panel's Reconnect path opens a new one at once
 *  instead of after the bridge's backoff timer. */
async function drop(ws: FakeWebSocket): Promise<FakeWebSocket> {
  const before = FakeWebSocket.all.length
  await act(async () => { ws.shut() })
  const bridge = await import('../panel/panelBridge')
  await act(async () => { await bridge.retryConnect() })
  expect(FakeWebSocket.all.length).toBe(before + 1)
  const next = last()
  await act(async () => { next.open() })
  return next
}

const stopButton = (container: HTMLElement) =>
  Array.from(container.querySelectorAll('button')).find((b) => /stop/i.test(b.textContent ?? ''))

describe('mochi chat panel after a dropped socket', () => {
  it('shows the finished reply and no Stop button when the turn ended while the socket was down', async () => {
    const { container } = await mount()
    await startReply(last())
    expect(container.textContent).toContain('Half a repl')
    expect(stopButton(container)).toBeDefined()

    history.rows = [user('Tell me a story', 1), reply('The whole reply', 2)]
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    await act(async () => {})

    await waitFor(() => expect(container.textContent).toContain('The whole reply'), { timeout: 1000 })
    expect(container.textContent).not.toContain('Half a repl')
    expect(stopButton(container)).toBeUndefined()
  })

  it('recovers when the socket drops again before the first slots frame', async () => {
    const { container } = await mount()
    await startReply(last())
    history.rows = [user('Tell me a story', 1), reply('The whole reply', 2)]
    const ws = await drop(await drop(last()))
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    await act(async () => {})

    await waitFor(() => expect(container.textContent).toContain('The whole reply'), { timeout: 1000 })
    expect(container.textContent).not.toContain('Half a repl')
    expect(stopButton(container)).toBeUndefined()
  })

  it('keeps the streamed text when the turn still runs after the reconnect', async () => {
    const { container } = await mount()
    await startReply(last())
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: true }])
    await act(async () => {})
    expect(container.textContent).toContain('Half a repl')
    expect(history.reads).toBe(1)

    await frame(ws, 'chat_message', { slot: 'mochi', role: 'assistant', content: 'Half a reply, then the rest' })
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    await frame(ws, 'chat_done', { slot: 'mochi' })
    expect(container.textContent).toContain('Half a reply, then the rest')
    expect(stopButton(container)).toBeUndefined()
  })

  it.each([
    ['an HTTP 500', async () => ({ ok: false, status: 500, json: async () => ({}) }) as Response],
    ['a network error', async (): Promise<Response> => { throw new TypeError('Failed to fetch') }],
  ])('clears the half reply, keeps the transcript and says so when the history read after the reconnect gets %s', async (_name, failedFetch) => {
    history.rows = [user('Earlier question', 1), reply('Earlier answer', 2)]
    const { container } = await mount()
    await waitFor(() => expect(container.textContent).toContain('Earlier answer'), { timeout: 1000 })
    await startReply(last())

    vi.mocked(fetch).mockImplementation(failedFetch)
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])

    await waitFor(() => expect(container.textContent).toContain(i18nT('components.chatPane.history_load_failed')))
    expect(container.textContent).not.toContain('Half a repl')
    expect(stopButton(container)).toBeUndefined()
    expect(container.textContent).toContain('Earlier answer')
  })

  it('shows no error and keeps the transcript when the history after the reconnect is really empty', async () => {
    history.rows = [user('Earlier question', 1), reply('Earlier answer', 2)]
    const { container } = await mount()
    await waitFor(() => expect(container.textContent).toContain('Earlier answer'), { timeout: 1000 })
    await startReply(last())

    history.rows = []
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    await waitFor(() => expect(history.settled).toBe(1))
    await act(async () => {})

    expect(history.reads).toBe(2)
    expect(container.textContent).not.toContain(i18nT('components.chatPane.history_load_failed'))
    expect(container.textContent).not.toContain('Half a repl')
    expect(container.textContent).toContain('Earlier answer')
  })

  it('reads the history once when the socket drops again while that read is pending', async () => {
    const { container } = await mount()
    await startReply(last())
    let answer: (rows: Record<string, unknown>[]) => void = () => {}
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (url !== '/api/chat/slots/mochi') return { ok: true, json: async () => ({}) } as Response
      history.reads++
      const rows = await new Promise<Record<string, unknown>[]>((r) => { answer = r })
      return { ok: true, json: async () => ({ messages: rows }) } as Response
    })
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    expect(history.reads).toBe(2)

    const again = await drop(ws)
    await frame(again, 'slots', [{ key: 'mochi', running: false }])
    expect(history.reads).toBe(2)
    await act(async () => { answer([user('Tell me a story', 1), reply('The whole reply', 2)]) })

    await waitFor(() => expect(container.textContent).toContain('The whole reply'))
    expect(container.textContent).not.toContain('Half a repl')
    expect(stopButton(container)).toBeUndefined()
  })

  it('ends the shown turn when a different turn is running after the reconnect', async () => {
    const { container } = await mount()
    await frame(last(), 'slots', [{ key: 'mochi', running: true, turn: 4, turn_gen: 'g' }])
    await frame(last(), 'chat_chunk', { slot: 'mochi', content: 'Half a repl' })
    await paint()

    history.rows = [user('Tell me a story', 1), reply('The whole reply', 2), user('And another', 3)]
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: true, turn: 5, turn_gen: 'g' }])

    await waitFor(() => expect(container.textContent).toContain('The whole reply'))
    expect(container.textContent).not.toContain('Half a repl')
    expect(history.reads).toBe(2)

    await frame(ws, 'chat_chunk', { slot: 'mochi', content: 'The next one' })
    await paint()
    expect(container.textContent).toContain('The next one')
    expect(container.textContent).not.toContain('Half a repl')
    expect(stopButton(container)).toBeDefined()
  })

  it('ends the shown turn when the running row after the reconnect names no turn', async () => {
    const { container } = await mount()
    await frame(last(), 'slots', [{ key: 'mochi', running: true, turn: 4, turn_gen: 'g' }])
    await frame(last(), 'chat_chunk', { slot: 'mochi', content: 'Half a repl' })
    await paint()

    history.rows = [user('Tell me a story', 1), reply('The whole reply', 2)]
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: true }])

    await waitFor(() => expect(container.textContent).toContain('The whole reply'))
    expect(container.textContent).not.toContain('Half a repl')
  })

  it('keeps the streamed text when the same turn is running after the reconnect', async () => {
    const { container } = await mount()
    await frame(last(), 'slots', [{ key: 'mochi', running: true, turn: 4, turn_gen: 'g' }])
    await frame(last(), 'chat_chunk', { slot: 'mochi', content: 'Half a repl' })
    await paint()

    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: true, turn: 4, turn_gen: 'g' }])
    expect(container.textContent).toContain('Half a repl')
    expect(history.reads).toBe(1)
  })

  it('reads the history when the panel saw the slot running but no text before the drop', async () => {
    const { container } = await mount()
    await frame(last(), 'slots', [{ key: 'mochi', running: true }])

    history.rows = [user('Tell me a story', 1), reply('The whole reply', 2)]
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])

    await waitFor(() => expect(container.textContent).toContain('The whole reply'))
    expect(stopButton(container)).toBeUndefined()
  })

  it('keeps a row that arrived while the reconnect read was out', async () => {
    const { container } = await mount()
    await startReply(last())
    let answer: (rows: Record<string, unknown>[]) => void = () => {}
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (url !== '/api/chat/slots/mochi') return { ok: true, json: async () => ({}) } as Response
      history.reads++
      const rows = await new Promise<Record<string, unknown>[]>((r) => { answer = r })
      return { ok: true, json: async () => ({ messages: rows }) } as Response
    })
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    expect(history.reads).toBe(2)

    await frame(ws, 'chat_message', { slot: 'mochi', role: 'assistant', content: 'A newer reply' })
    await act(async () => { answer([user('Tell me a story', 1), reply('The whole reply', 2)]) })
    expect(container.textContent).toContain('A newer reply')
  })

  it('changes nothing when the first socket closes before it ever opened', async () => {
    history.rows = [user('Earlier question', 1), reply('Earlier answer', 2)]
    const { ChatPanel } = await import('../src/renderer/ChatPanel')
    const { container } = render(<ChatPanel />)
    await act(async () => {})
    const bridge = await import('../panel/panelBridge')
    await act(async () => { last().shut() })
    await act(async () => { await bridge.retryConnect() })
    await act(async () => { last().open() })
    await frame(last(), 'slots', [{ key: 'mochi', running: false }])

    await waitFor(() => expect(container.textContent).toContain('Earlier answer'))
    expect(history.reads).toBe(1)
  })

  it('leaves the transcript on screen after a drop with no turn in flight', async () => {
    history.rows = [user('Earlier question', 1), reply('Earlier answer', 2)]
    const { container } = await mount()
    await waitFor(() => expect(container.textContent).toContain('Earlier answer'), { timeout: 1000 })

    history.rows = []
    const ws = await drop(last())
    await frame(ws, 'slots', [{ key: 'mochi', running: false }])
    await act(async () => {})
    expect(container.textContent).toContain('Earlier answer')
    expect(history.reads).toBe(1)
  })
})

describe('mochi panel bridge and the gateway slots frame', () => {
  it('hands the listeners the slot list the gateway sends as the frame data', async () => {
    const bridge = await import('../panel/panelBridge')
    const seen: unknown[][] = []
    bridge.onSlotsUpdate((s) => seen.push(s))
    last().frame('slots', [{ key: 'mochi', running: true }])
    expect(seen).toEqual([[{ key: 'mochi', running: true }]])
  })
})
