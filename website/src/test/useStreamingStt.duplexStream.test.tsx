/**
 * A streaming capture that serves many utterances: the hands-free session's.
 *
 * `start({ endpoint: 'vad' })` asks the server for its model-free end of
 * utterance, and `cut()` ends one utterance and begins the next on the same
 * socket and microphone, so nothing said after the cut is lost.
 *
 * A start its asker gives up (`wanted`) while it waits, for the microphone,
 * the audio module or the context's resume, starts nothing more: the session's
 * capture and the panel's plain one alike. A discard during one of those waits
 * stops the tracks and closes the socket and the context at once, before the
 * wait ends, also through the voice input, and the start let go after it
 * leaves no rejection unhandled.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

vi.mock('../hooks/mic', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/mic')>(),
  acquireMicStream: () => acquire(),
  humanizeMicError: (e: unknown) => String(e),
  createLevelMeter: () => () => {},
  setPreferredMicId: () => {},
  activeDeviceId: (s: { id?: string } | null) => s?.id ?? 'dev-1',
}))

type Track = { stop: ReturnType<typeof vi.fn>; enabled: boolean; readyState: string; label: string; getSettings: () => { deviceId: string } }
const tracks: Track[] = []
const acquireNow = () => Promise.resolve(makeStream())
let acquire: () => Promise<ReturnType<typeof makeStream>> = acquireNow
let noAudioTracks = false
let streamSeq = 0

function makeStream() {
  const id = `dev-${++streamSeq}`
  const track: Track = { stop: vi.fn(), enabled: true, readyState: 'live', label: 'Mock Mic', getSettings: () => ({ deviceId: id }) }
  tracks.push(track)
  return { id, getAudioTracks: () => (noAudioTracks ? [] : [track]), getTracks: () => [track] }
}

const sockets: MockSocket[] = []
const lastSocket = () => sockets[sockets.length - 1]

class MockSocket {
  url: string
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
  constructor(url: string) {
    this.url = url
    sockets.push(this)
    setTimeout(() => this.onopen?.(), 0)
  }
  send(payload: unknown) { this.sent.push(payload) }
  /** A browser fires `close` after the closing handshake, never inside
   *  `close()`; a case that needs that gap keeps the events here until it
   *  lets them arrive. */
  static heldCloses: Array<() => void> | null = null
  close() {
    if (this.readyState === MockSocket.CLOSED) return
    this.readyState = MockSocket.CLOSED
    const fire = this.onclose
    this.onclose = null
    if (MockSocket.heldCloses) MockSocket.heldCloses.push(() => fire?.())
    else fire?.()
  }
  frame(msg: Record<string, unknown>) { this.onmessage?.({ data: JSON.stringify(msg) }) }
  /** Audio frames only, each as whether it carries any non-zero byte. */
  audible() {
    return this.sent.filter((p): p is ArrayBuffer => p instanceof ArrayBuffer).map(b => new Uint8Array(b).some(x => x !== 0))
  }
}

const nodes: MockWorkletNode[] = []
const lastNode = () => nodes[nodes.length - 1]

class MockWorkletNode {
  port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null } = { onmessage: null }
  constructor() { nodes.push(this) }
  connect() {}
  disconnect() {}
  /** One frame of non-silent audio, as the worklet would emit for speech. */
  speak(bytes = 640) { this.port.onmessage?.({ data: new Uint8Array(bytes).fill(7).buffer }) }
}

/** The capture's audio start: the module load and the context's resume,
 *  which a case may hold. */
const audio = {
  addModule: (): Promise<void> => Promise.resolve(),
  state: 'running' as AudioContextState,
  resume: (): Promise<void> => Promise.resolve(),
  resumes: 0,
}
const contexts: MockAudioContext[] = []

class MockAudioContext {
  closed = false
  sources = 0
  constructor() { contexts.push(this) }
  audioWorklet = { addModule: () => audio.addModule() }
  get state() { return audio.state }
  resume() { audio.resumes += 1; return audio.resume() }
  createMediaStreamSource() { this.sources += 1; return { connect() {}, disconnect() {} } }
  /** A second close rejects, as a browser's does; its `state` is the shared
   *  one, which a browser updates only later. */
  close() {
    if (this.closed) return Promise.reject(new DOMException('Cannot close a closed AudioContext.', 'InvalidStateError'))
    this.closed = true
    return Promise.resolve()
  }
}

/** The rejections nothing handled while *run* ran, and in the task after it. */
async function unhandledDuring(run: () => Promise<void>): Promise<unknown[]> {
  const seen: unknown[] = []
  const note = (reason: unknown) => { seen.push(reason) }
  process.on('unhandledRejection', note)
  try {
    await run()
    await new Promise(resolve => setTimeout(resolve, 0))
  } finally {
    process.off('unhandledRejection', note)
  }
  return seen
}

beforeEach(() => {
  tracks.length = 0
  sockets.length = 0
  nodes.length = 0
  contexts.length = 0
  noAudioTracks = false
  acquire = acquireNow
  audio.addModule = () => Promise.resolve()
  audio.state = 'running'
  audio.resume = () => Promise.resolve()
  audio.resumes = 0
  MockSocket.heldCloses = null
  vi.stubGlobal('WebSocket', MockSocket as unknown as typeof WebSocket)
  vi.stubGlobal('AudioContext', MockAudioContext as unknown as typeof AudioContext)
  vi.stubGlobal('AudioWorkletNode', MockWorkletNode as unknown as typeof AudioWorkletNode)
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: vi.fn().mockResolvedValue(makeStream()), enumerateDevices: vi.fn().mockResolvedValue([]) },
    configurable: true,
    writable: true,
  })
  // The stub above built a stream of its own; only capture's streams count.
  tracks.length = 0
})

afterEach(() => { vi.unstubAllGlobals() })

async function startReady(opts?: { endpoint?: 'vad' }) {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onPartial = vi.fn()
  const onFinal = vi.fn()
  const onEndpoint = vi.fn()
  const hook = renderHook(() => useStreamingStt({ onPartial, onFinal, onEndpoint }))
  await act(async () => { await hook.result.current.start(opts) })
  await waitFor(() => expect(lastNode()).toBeTruthy())
  await act(async () => { lastSocket().frame({ type: 'ready' }) })
  return { hook, onPartial, onFinal, onEndpoint }
}

describe('streaming capture: one stream, many utterances', () => {
  it('asks the server for the model-free end of utterance only when told to', async () => {
    const vad = await startReady({ endpoint: 'vad' })
    expect(lastSocket().url).toMatch(/\/api\/ws\/stt\?endpoint=vad$/)
    vad.hook.unmount()
    await startReady()
    expect(lastSocket().url).toMatch(/\/api\/ws\/stt$/)
  })

  it('a cut starts the next utterance with a fresh transcript on the same socket and microphone', async () => {
    const { hook, onPartial } = await startReady({ endpoint: 'vad' })
    const ws = lastSocket()
    await act(async () => { ws.frame({ type: 'final', text: 'Kiro open Notes' }) })
    await act(async () => { ws.frame({ type: 'partial', text: 'and' }) })
    expect(onPartial).toHaveBeenLastCalledWith('Kiro open Notes and', { parts: ['Kiro open Notes', 'and'], finals: 1 })
    act(() => { hook.result.current.cut() })
    await act(async () => { ws.frame({ type: 'partial', text: 'open Mail' }) })
    expect(onPartial).toHaveBeenLastCalledWith('open Mail', { parts: ['open Mail'], finals: 0 })
    expect(sockets).toHaveLength(1)
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(tracks[0].stop).not.toHaveBeenCalled()
    expect(hook.result.current.recording).toBe(true)
    // Audio after the cut still goes out on that socket.
    await act(async () => { lastNode().speak() })
    expect(ws.audible().at(-1)).toBe(true)
  })

  it('an end of utterance says whether the next utterance had already begun when the server sent it', async () => {
    const { onEndpoint } = await startReady({ endpoint: 'vad' })
    const ws = lastSocket()
    await act(async () => { ws.frame({ type: 'endpoint', complete: true, next_began: true }) })
    await act(async () => { ws.frame({ type: 'endpoint', complete: true }) })
    expect(onEndpoint.mock.calls).toEqual([[true, undefined], [false, undefined]])
  })

  it('an end of utterance says when its sound was heard, however late the frame or the sound came to the page', async () => {
    const { onEndpoint } = await startReady({ endpoint: 'vad' })
    const now = vi.spyOn(Date, 'now')
    // One second of sound each: the second comes late to a busy page, and the capture then stops for 10 s.
    for (const at of [101_000, 102_700, 103_000, 114_600, 115_000]) {
      now.mockReturnValue(at)
      lastNode().speak(32_000)
    }
    now.mockReturnValue(160_000)
    for (const began_at_ms of [0, 1_500, 3_200, 9_000, 'soon']) {
      await act(async () => { lastSocket().frame({ type: 'endpoint', complete: true, began_at_ms }) })
    }
    now.mockRestore()
    expect(onEndpoint.mock.calls.map(call => call[1])).toEqual([100_000, 101_500, 113_200, undefined, undefined])
  })

  it('a cut with no capture running does nothing', async () => {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn() }))
    act(() => { hook.result.current.cut() })
    expect(sockets).toHaveLength(0)
  })
})

describe('streaming capture: a start its asker no longer wants once the microphone opens', () => {
  async function startPending() {
    let open: () => void = () => {}
    acquire = () => new Promise(resolve => { open = () => resolve(makeStream()) })
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn() }))
    const ask = { wanted: true }
    let started: Promise<boolean> = Promise.resolve(true)
    act(() => { started = hook.result.current.start({ endpoint: 'vad', wanted: () => ask.wanted }) })
    return { hook, ask, open: () => act(async () => { open(); await Promise.resolve() }), started: () => started }
  }

  it('releases the microphone and opens no socket', async () => {
    const { hook, ask, open, started } = await startPending()
    ask.wanted = false
    await open()
    await expect(started()).resolves.toBe(false)
    expect(tracks).toHaveLength(1)
    expect(tracks[0].stop).toHaveBeenCalled()
    expect(sockets).toHaveLength(0)
    expect(hook.result.current.recording).toBe(false)
  })

  it('opens the socket when it is still wanted', async () => {
    const { open } = await startPending()
    await open()
    await waitFor(() => expect(sockets).toHaveLength(1))
    expect(tracks[0].stop).not.toHaveBeenCalled()
  })
})

/** The two captures that pass `wanted`, the hands-free session's and the
 *  panel's plain one, with the options each gives the stream and the voice
 *  input. */
const CAPTURES = [
  ['the hands-free session\'s capture', { endpoint: 'vad' as const }, { duplex: true }],
  ['the panel\'s plain capture', {}, {}],
] as const

/** Hold *step* of the audio start until `release`. The context is suspended,
 *  so a start that goes on past the module load resumes it. */
function hold(step: 'module' | 'resume') {
  let letGo: () => void = () => {}
  const held = new Promise<void>(resolve => { letGo = resolve })
  const state = { reached: false }
  const wait = () => { state.reached = true; return held }
  if (step === 'module') audio.addModule = wait
  else audio.resume = wait
  audio.state = 'suspended'
  return { state, release: () => act(async () => { letGo(); await Promise.resolve() }) }
}

describe.each(CAPTURES)('streaming capture: %s, given up while its audio starts', (_, shape, voiceShape) => {
  /** Start with *step* of the audio start held. */
  async function startHeld(step: 'module' | 'resume') {
    const { state, release } = hold(step)
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const heard = { onPartial: vi.fn(), onFinal: vi.fn(), onError: vi.fn() }
    const hook = renderHook(() => useStreamingStt(heard))
    const ask = { wanted: true }
    let started: Promise<boolean> = Promise.resolve(true)
    act(() => { started = hook.result.current.start({ ...shape, wanted: () => ask.wanted }) })
    await waitFor(() => expect(state.reached).toBe(true))
    return { hook, heard, ask, release, started: () => started }
  }

  /** What a discard mid-wait must have closed before the wait ends. */
  function expectClosedAtOnce() {
    expect(tracks).toHaveLength(1)
    expect(tracks[0].stop).toHaveBeenCalled()
    expect(contexts).toHaveLength(1)
    expect(contexts[0].closed).toBe(true)
    expect(sockets).toHaveLength(1)
    expect(lastSocket().readyState).toBe(MockSocket.CLOSED)
  }

  it.each(['module', 'resume'] as const)('a discard during the %s wait stops the tracks and closes the socket and context at once, and builds nothing after it', async step => {
    const { hook, heard, release, started } = await startHeld(step)
    act(() => { hook.result.current.cancel() })
    expectClosedAtOnce()
    // The start, let go after the discard closed its context, leaves nothing unhandled.
    expect(await unhandledDuring(async () => {
      await release()
      await expect(started()).resolves.toBe(false)
    })).toEqual([])
    expect(audio.resumes).toBe(step === 'module' ? 0 : 1)
    expect(contexts[0].sources).toBe(0)
    expect(nodes).toHaveLength(0)
    expect(lastSocket().sent).toHaveLength(0)
    expect(hook.result.current.recording).toBe(false)
    expect(heard.onPartial).not.toHaveBeenCalled()
    expect(heard.onFinal).not.toHaveBeenCalled()
    expect(heard.onError).not.toHaveBeenCalled()
  })

  it('through the voice input, as the session cancels, a discard during the module wait stops the tracks at once and leaves nothing unhandled', async () => {
    const { state, release } = hold('module')
    const { useVoiceInput } = await import('../hooks/useVoiceInput')
    const hook = renderHook(() => useVoiceInput(vi.fn(), { streaming: true }))
    let started: Promise<void> = Promise.resolve()
    act(() => { started = hook.result.current.start({ ...voiceShape, wanted: () => true }) })
    await waitFor(() => expect(state.reached).toBe(true))
    act(() => { hook.result.current.cancel() })
    expectClosedAtOnce()
    expect(await unhandledDuring(async () => {
      await release()
      await act(async () => { await started })
    })).toEqual([])
    expect(nodes).toHaveLength(0)
    expect(hook.result.current.recording).toBe(false)
  })

  it.each(['module', 'resume'] as const)('given up during the %s wait: the tracks stop, the socket and context close, and no graph is built', async step => {
    const { hook, heard, ask, release, started } = await startHeld(step)
    ask.wanted = false
    // The start closes what it built itself, before the socket's close arrives.
    MockSocket.heldCloses = []
    await release()
    await expect(started()).resolves.toBe(false)
    expect(tracks).toHaveLength(1)
    expect(tracks[0].stop).toHaveBeenCalled()
    expect(contexts).toHaveLength(1)
    expect(contexts[0].closed).toBe(true)
    expect(audio.resumes).toBe(step === 'module' ? 0 : 1)
    expect(contexts[0].sources).toBe(0)
    expect(nodes).toHaveLength(0)
    expect(sockets).toHaveLength(1)
    expect(lastSocket().readyState).toBe(MockSocket.CLOSED)
    expect(lastSocket().sent).toHaveLength(0)
    expect(hook.result.current.recording).toBe(false)
    // The socket's close reports and delivers nothing.
    const closes = MockSocket.heldCloses ?? []
    MockSocket.heldCloses = null
    expect(closes).toHaveLength(1)
    act(() => { closes.forEach(fire => fire()) })
    expect(heard.onPartial).not.toHaveBeenCalled()
    expect(heard.onFinal).not.toHaveBeenCalled()
    expect(heard.onError).not.toHaveBeenCalled()
  })

  it.each(['module', 'resume'] as const)('still wanted after the %s wait, it connects as before', async step => {
    const { hook, release, started } = await startHeld(step)
    await release()
    await expect(started()).resolves.toBe(true)
    expect(tracks[0].stop).not.toHaveBeenCalled()
    expect(contexts[0].closed).toBe(false)
    expect(contexts[0].sources).toBe(1)
    expect(nodes).toHaveLength(1)
    expect(lastSocket().readyState).toBe(MockSocket.OPEN)
    expect(hook.result.current.recording).toBe(true)
  })
})
