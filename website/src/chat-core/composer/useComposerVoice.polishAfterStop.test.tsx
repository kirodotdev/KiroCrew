/**
 * AI cleanup of a streaming dictation that the person ended with Stop.
 *
 * After Stop the socket drains: hypotheses keep arriving, then its close
 * delivers one final that holds the whole transcript, and nothing follows it.
 * That final is cleaned up the way a final from a stream that ended without a
 * Stop is, unless the person changed the words.
 *
 * Real `useComposerVoice`, `useVoiceInput` and `useStreamingStt`. The
 * microphone, the audio graph, the socket and the API client are fakes; the
 * test plays the speech server through the socket.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const fx = vi.hoisted(() => ({ polish: vi.fn(), mic: null as Promise<void> | null }))

vi.mock('../../hooks/mic', async importOriginal => ({
  ...await importOriginal<typeof import('../../hooks/mic')>(),
  acquireMicStream: () => (fx.mic ?? Promise.resolve()).then(() => makeStream()),
  createLevelMeter: () => () => {},
  activeDeviceId: () => 'dev-1',
  watchTrackHealth: () => () => {},
}))
vi.mock('../../hooks/usePushToTalk', () => ({ usePushToTalk: () => ({ config: { enabled: false, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }) }))
vi.mock('../../api/client', () => ({
  api: {
    sttConfig: vi.fn().mockResolvedValue({}),
    sttPrewarm: () => Promise.resolve(),
    sttTranscribe: vi.fn(),
    sttPolish: (raw: string) => fx.polish(raw),
  },
}))

function makeStream() {
  const track = { stop: () => {}, readyState: 'live', label: 'Mock Mic', getSettings: () => ({ deviceId: 'dev-1' }) }
  return { getAudioTracks: () => [track], getTracks: () => [track] }
}

const sockets: MockSocket[] = []
const lastSocket = () => sockets[sockets.length - 1]

class MockSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 3
  readyState = 1
  binaryType = ''
  sent: unknown[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor() { sockets.push(this); setTimeout(() => this.onopen?.(), 0) }
  send(payload: unknown) { this.sent.push(payload) }
  close() {
    if (this.readyState === MockSocket.CLOSED) return
    this.readyState = MockSocket.CLOSED
    const fire = this.onclose
    this.onclose = null
    fire?.()
  }
  /** A frame from the speech server. */
  frame(msg: Record<string, unknown>) { this.onmessage?.({ data: JSON.stringify(msg) }) }
  stopFrames() { return this.sent.filter(p => p === JSON.stringify({ type: 'stop' })).length }
}

const nodes: MockWorkletNode[] = []
class MockWorkletNode {
  port: { onmessage: ((e: { data: unknown }) => void) | null } = { onmessage: null }
  constructor() { nodes.push(this) }
  connect() {}
  disconnect() {}
}

class MockAudioContext {
  audioWorklet = { addModule: () => Promise.resolve() }
  createMediaStreamSource() { return { connect() {}, disconnect() {} } }
  close() { return Promise.resolve() }
}

let mediaDevices: PropertyDescriptor | undefined

beforeEach(() => {
  sockets.length = 0
  nodes.length = 0
  fx.polish.mockReset()
  fx.mic = null
  vi.stubGlobal('WebSocket', MockSocket as unknown as typeof WebSocket)
  vi.stubGlobal('AudioContext', MockAudioContext as unknown as typeof AudioContext)
  vi.stubGlobal('AudioWorkletNode', MockWorkletNode as unknown as typeof AudioWorkletNode)
  mediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: () => Promise.resolve(makeStream()), enumerateDevices: () => Promise.resolve([]) },
    configurable: true,
    writable: true,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  if (mediaDevices) Object.defineProperty(navigator, 'mediaDevices', mediaDevices)
  else delete (navigator as { mediaDevices?: unknown }).mediaDevices
})

/** A composer over `draft`, recording into a ready socket. */
async function dictate({
  polish = true, draft = '', submitOnRelease = false,
  caretRef = undefined as { current: { start: number; end: number } | null } | undefined,
} = {}) {
  // Imported after the stubs above: whether streaming is supported is read once,
  // when the streaming hook's module loads.
  const { useComposerVoice, _resetMicOwner } = await import('./useComposerVoice')
  _resetMicOwner()
  const inputRef = { current: draft }
  const sent: string[] = []
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(['sttConfig'], { enabled: true, available: true, provider: 'local', streaming: true, polish, submit_on_release: submitOnRelease })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  const view = renderHook(
    () => useComposerVoice({
      sessionId: 'slot-a',
      inputRef,
      setInput: (v: string) => { inputRef.current = v },
      onAutoSubmit: () => { sent.push(inputRef.current) },
      caretRef,
    }),
    { wrapper },
  )
  /** Starts a recording into a new socket, which the server then readies. */
  const record = async () => {
    const built = nodes.length
    await act(async () => { await view.result.current.startVoice() })
    return connect(built)
  }
  /** The mic button's press, with the microphone not open yet; call the result to open it. */
  const press = () => {
    const built = nodes.length
    let open: () => void = () => {}
    fx.mic = new Promise<void>(resolve => { open = resolve })
    let started: Promise<unknown> = Promise.resolve()
    act(() => { started = view.result.current.startVoice() })
    return async () => {
      fx.mic = null
      open()
      await act(async () => { await started })
      return connect(built)
    }
  }
  async function connect(built: number) {
    await waitFor(() => expect(nodes.length, 'the audio graph is built').toBe(built + 1))
    const ws = lastSocket()
    act(() => { ws.frame({ type: 'ready' }) })
    return {
      ws,
      /** The server's hypothesis; the composer renders the write, as a host does. */
      hear: (text: string) => { act(() => { ws.frame({ type: 'partial', text }) }); view.rerender() },
      /** The server commits the utterance it heard; the composer renders it. */
      commit: (text: string) => { act(() => { ws.frame({ type: 'final', text }) }); view.rerender() },
      /** The server ends the session: the close delivers the whole transcript. */
      close: () => act(() => { ws.close() }),
      /** The mic button's click; a Shift-click (`keep`) stops without sending. */
      stop: (keep = false) => act(() => { view.result.current.stopVoice(keep ? undefined : 'finish') }),
    }
  }
  return {
    inputRef,
    sent,
    record,
    press,
    /** Dictation's record of its last run of writes, which the desktop panel sends from. */
    lastWrite: () => view.result.current.lastWrite(),
    /** The composer goes away, as when its window closes. */
    unmount: () => act(() => { view.unmount() }),
    ...await record(),
    /** The person types `value`, and the composer renders it. */
    type: (value: string) => {
      act(() => { view.result.current.noteUserInput() })
      inputRef.current = value
      view.rerender()
    },
    /** The person types `value`; the composer has not rendered it yet. */
    typeUnrendered: (value: string) => {
      act(() => { view.result.current.noteUserInput() })
      inputRef.current = value
    },
  }
}

describe('AI cleanup of a streaming dictation ended with Stop', () => {
  it('cleans up the whole transcript once the drain ends, and only the dictated words', async () => {
    fx.polish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const t = await dictate({ draft: 'Note:' })
    t.hear('hello')
    t.hear('hello there')
    expect(t.inputRef.current).toBe('Note: hello there')

    t.stop()
    expect(t.ws.stopFrames(), 'Stop hands the socket to the server to drain').toBe(1)
    t.hear('hello there')
    t.commit('hello there')
    expect(fx.polish, 'nothing is cleaned up while the socket drains').not.toHaveBeenCalled()
    t.close()

    expect(fx.polish).toHaveBeenCalledTimes(1)
    expect(fx.polish).toHaveBeenCalledWith('hello there')
    await waitFor(() => expect(t.inputRef.current).toBe('Note: Hello there.'))
  })

  it('cleans up once when the stream ends without a Stop', async () => {
    fx.polish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const t = await dictate()
    t.hear('hello there')

    t.commit('hello there')
    t.close()

    expect(fx.polish).toHaveBeenCalledTimes(1)
    expect(fx.polish).toHaveBeenCalledWith('hello there')
    await waitFor(() => expect(t.inputRef.current).toBe('Hello there.'))
  })

  it('delivers the transcript as heard and asks nothing when the cleanup is off', async () => {
    const t = await dictate({ polish: false })
    t.hear('hello there')

    t.stop()
    t.commit('hello there')
    t.close()

    expect(t.inputRef.current).toBe('hello there')
    expect(fx.polish).not.toHaveBeenCalled()
  })

  it('keeps words typed after Stop, and leaves the words they edited as they are', async () => {
    fx.polish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const t = await dictate()
    t.hear('hello there')

    t.stop()
    t.type('hello there please')
    t.commit('hello there')
    t.close()

    expect(t.inputRef.current).toBe('hello there please')
    expect(fx.polish).not.toHaveBeenCalled()
  })

  it('does the same when the session ends before the composer renders the typing', async () => {
    fx.polish.mockResolvedValue({ ok: true, changed: true, text: 'Hello there.', original: 'hello there' })
    const t = await dictate()
    t.hear('hello there')

    t.stop()
    t.commit('hello there')
    t.typeUnrendered('hello there please')
    t.close()

    expect(t.inputRef.current).toBe('hello there please')
    expect(fx.polish).not.toHaveBeenCalled()
  })

  it('puts the next dictation after the cleaned-up words when the cleanup lands after that dictation stopped', async () => {
    let reply: (value: unknown) => void = () => {}
    fx.polish.mockImplementation(() => new Promise(resolve => { reply = resolve }))
    const t = await dictate()
    t.hear('hello there how are you')
    t.stop()
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.stop()
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    expect(t.inputRef.current).toBe('Hello there, how are you?')
    next.commit('see you soon')
    next.close()

    expect(t.inputRef.current).toBe('Hello there, how are you? see you soon')
  })

  it('still sends the next dictation released to send, on its own words alone, when the cleanup lands after that release', async () => {
    let reply: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockResolvedValue({ ok: true, changed: false, text: 'see you soon', original: 'see you soon' })
    const t = await dictate({ submitOnRelease: true })
    t.hear('hello there how are you')
    t.stop(true)
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.stop()
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    next.commit('see you soon')
    next.close()

    await waitFor(() => expect(t.sent).toEqual(['Hello there, how are you? see you soon']))
    // The desktop panel sends a dictation's own words from this record and puts
    // `from` back in the field, so the late cleanup must not be in it.
    expect(t.lastWrite()).toMatchObject({ from: 'Hello there, how are you?', words: 'see you soon' })
    expect(t.lastWrite()?.polished).toBeFalsy()
  })

  it("never sends the draft without the next dictation's words when the cleanup lands after that dictation took back what it showed", async () => {
    let reply: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockResolvedValue({ ok: true, changed: false, text: 'see you soon', original: 'see you soon' })
    const t = await dictate({ submitOnRelease: true })
    t.hear('hello there how are you')
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.hear('uh')
    next.hear('')
    next.stop()
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    next.commit('see you soon')
    next.close()
    await act(async () => { await Promise.resolve() })

    expect(t.inputRef.current).toMatch(/^Hello there, how are you\?/)
    expect(t.sent.filter(text => !text.includes('see you soon')), 'a send carries these words or does not happen').toEqual([])
    expect(fx.polish, 'only the first dictation is cleaned up').toHaveBeenCalledTimes(1)
  })

  it('keeps the next dictation\'s record of its writes when the cleanup lands after that dictation took back what it showed', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const t = await dictate()
    t.hear('hello there how are you')
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.hear('uh')
    next.hear('')
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    next.hear('see you soon')
    next.commit('see you soon')
    next.close()
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'see you soon', original: 'see you soon' }) })

    // The desktop panel sends a dictation's own words from this record and puts
    // `from` back in the field, so the record must still know where it started.
    expect(t.lastWrite()).toMatchObject({ from: 'Hello there, how are you?', words: 'see you soon' })
    expect(t.lastWrite()?.value).toBe(t.inputRef.current)
    expect(t.lastWrite()?.polished).toBeFalsy()
  })

  it('leaves the words a Stop left as heard while the next dictation holds a span, so that dictation\'s words still land', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const t = await dictate()
    t.hear('hello there how are you')
    t.stop(true)
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.hear('uh')
    next.hear('')
    next.stop(true)
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    const afterReply = t.inputRef.current
    next.commit('see you soon')
    next.close()
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'see you soon', original: 'see you soon' }) })

    expect(afterReply, 'the earlier cleanup is skipped').toBe('hello there how are you')
    expect(t.inputRef.current).toBe('hello there how are you see you soon')
  })

  it('does the same when the Stop came before the earlier dictation showed any words', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const t = await dictate()
    t.stop(true)
    t.hear('hello there how are you')
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    const next = await t.record()
    next.hear('uh')
    next.hear('')
    next.stop(true)
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })
    next.commit('see you soon')
    next.close()
    expect(t.inputRef.current, 'the next words land').toBe('hello there how are you see you soon')
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'see you soon', original: 'see you soon' }) })

    expect(t.inputRef.current).toBe('hello there how are you see you soon')
  })

  it('skips the cleanup when the next dictation will replace words inside the text it would rewrite', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const caretRef = { current: null as { start: number; end: number } | null }
    const t = await dictate({ caretRef })
    t.hear('hello alice are you there')
    t.stop(true)
    t.commit('hello alice are you there')
    t.close()
    caretRef.current = { start: 6, end: 11 }

    const next = await t.record()
    next.stop(true)
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello, Alice, are you there?', original: 'hello alice are you there' }) })
    next.commit('Bob')
    next.close()
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'Bob', original: 'Bob' }) })

    expect(t.inputRef.current).toBe('hello Bob are you there')
  })

  it('skips the cleanup while a new recording will replace a selected word inside the text it would rewrite', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const caretRef = { current: null as { start: number; end: number } | null }
    const t = await dictate({ caretRef })
    t.hear('twenty one dollars')
    t.stop(true)
    t.commit('twenty one dollars')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)
    caretRef.current = { start: 7, end: 10 }

    const next = await t.record()
    await act(async () => { reply({ ok: true, changed: true, text: '21 dollars', original: 'twenty one dollars' }) })
    next.hear('two')
    next.commit('two')
    next.close()
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'two', original: 'two' }) })

    expect(t.inputRef.current).toBe('twenty two dollars')
  })

  it('skips the cleanup while the next recording is still opening over a selected word', async () => {
    let reply: (value: unknown) => void = () => {}
    let replyNext: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { replyNext = resolve }))
    const caretRef = { current: null as { start: number; end: number } | null }
    const t = await dictate({ caretRef })
    t.hear('twenty one dollars')
    t.stop(true)
    t.commit('twenty one dollars')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)
    caretRef.current = { start: 7, end: 10 }

    const open = t.press()
    await act(async () => { reply({ ok: true, changed: true, text: '21 dollars', original: 'twenty one dollars' }) })
    const next = await open()
    next.hear('two')
    next.commit('two')
    next.close()
    expect(fx.polish).toHaveBeenCalledTimes(2)
    await act(async () => { replyNext({ ok: true, changed: false, text: 'two', original: 'two' }) })

    expect(t.inputRef.current).toBe('twenty two dollars')
  })

  it('still cleans up a dictation stopped over a selection once its longer words have landed', async () => {
    let reply: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    const caretRef = { current: null as { start: number; end: number } | null }
    const t = await dictate({ caretRef, draft: 'hello alice are you there' })
    caretRef.current = { start: 6, end: 11 }
    t.stop(true)
    t.hear('bob and carol')
    t.commit('bob and carol')
    t.close()
    expect(t.inputRef.current).toBe('hello bob and carol are you there')
    expect(fx.polish).toHaveBeenCalledWith('bob and carol')

    await act(async () => { reply({ ok: true, changed: true, text: 'Bob and Carol', original: 'bob and carol' }) })

    expect(t.inputRef.current).toBe('hello Bob and Carol are you there')
  })

  it('drops a cleanup that lands after the composer went away', async () => {
    let reply: (value: unknown) => void = () => {}
    fx.polish.mockImplementationOnce(() => new Promise(resolve => { reply = resolve }))
    const t = await dictate()
    t.hear('hello there how are you')
    t.stop(true)
    t.commit('hello there how are you')
    t.close()
    expect(fx.polish).toHaveBeenCalledTimes(1)

    t.unmount()
    await act(async () => { reply({ ok: true, changed: true, text: 'Hello there, how are you?', original: 'hello there how are you' }) })

    expect(t.inputRef.current).toBe('hello there how are you')
  })
})
