/**
 * A stop that arrives BEFORE the server's `ready` must not out-run the audio.
 *
 * Capture (and therefore `recording`) begins as soon as the worklet connects,
 * but PCM cannot be SENT until the backend answers `{"type":"ready"}` — which
 * takes ~2-3s while Transcribe spins up. Everything captured in that window
 * sits in a local buffer.
 *
 * A stop frame sent inside that window ends the Transcribe stream while the
 * speech is still local, so the utterance is transcribed as silence. That is
 * the NORMAL case for a short push-to-talk tap (press, say "yes", release), not
 * an edge case, so these tests assert the ORDER of what reaches the wire rather
 * than merely that stop was called.
 *
 * The socket/worklet harness below is also what the second block uses, for the
 * other way a stop loses the dictation: a backend `error` frame that has to reach
 * the user before the close.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

vi.mock('../hooks/mic', () => ({
  acquireMicStream: () => Promise.resolve(makeStream()),
  humanizeMicError: (e: unknown) => String(e),
  createLevelMeter: () => () => {},
  setPreferredMicId: () => {},
  activeDeviceId: () => 'dev-1',
  watchTrackHealth: () => () => {},
}))

const trackStops: ReturnType<typeof vi.fn>[] = []

function makeStream() {
  const track = { stop: vi.fn(), readyState: 'live', label: 'Mock Mic', getSettings: () => ({ deviceId: 'dev-1' }) }
  trackStops.push(track.stop)
  return { getAudioTracks: () => [track], getTracks: () => [track] }
}

/** Every frame handed to the socket, in order, so ordering can be asserted. */
type Sent = { kind: 'audio' | 'stop' | 'other'; raw: unknown }

const sockets: MockSocket[] = []
const lastSocket = () => sockets[sockets.length - 1]

class MockSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 3
  readyState = 1
  binaryType = ''
  sent: Sent[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  deferClose = false
  private pendingClose: (() => void) | null = null
  constructor() {
    sockets.push(this)
    // The hook awaits `onopen` before it builds the audio graph, and a real
    // socket opens on a later task, not synchronously in the constructor.
    setTimeout(() => this.onopen?.(), 0)
  }
  send(payload: unknown) {
    if (typeof payload === 'string') {
      this.sent.push({ kind: payload.includes('"stop"') ? 'stop' : 'other', raw: payload })
    } else {
      this.sent.push({ kind: 'audio', raw: payload })
    }
  }
  close() {
    // A real socket fires `onclose` once. cleanup() also calls close(), so a
    // mock that re-fires would recurse through the hook's own close handler.
    if (this.readyState === MockSocket.CLOSED) return
    this.readyState = MockSocket.CLOSED
    const fire = this.onclose
    this.onclose = null
    if (this.deferClose) this.pendingClose = fire
    else fire?.()
  }
  finishClose() { const fire = this.pendingClose; this.pendingClose = null; fire?.() }
  /** Backend finished starting Transcribe. */
  becomeReady(fields: Record<string, unknown> = {}) { this.onmessage?.({ data: JSON.stringify({ type: 'ready', ...fields }) }) }
  kinds() { return this.sent.map(s => s.kind) }
}

/** Captures the worklet node so a test can push PCM frames like the real one. */
const nodes: MockWorkletNode[] = []
const lastNode = () => nodes[nodes.length - 1]

class MockWorkletNode {
  port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null } = { onmessage: null }
  constructor() { nodes.push(this) }
  connect() {}
  disconnect() {}
  /** One frame of captured audio, as the real pcm-worklet emits. */
  speak(bytes = 640) { this.port.onmessage?.({ data: new ArrayBuffer(bytes) }) }
}

class MockAudioContext {
  audioWorklet = { addModule: () => Promise.resolve() }
  createMediaStreamSource() { return { connect() {}, disconnect() {} } }
  close() { return Promise.resolve() }
}

beforeEach(() => {
  trackStops.length = 0
  sockets.length = 0
  nodes.length = 0
  vi.stubGlobal('WebSocket', MockSocket as unknown as typeof WebSocket)
  vi.stubGlobal('AudioContext', MockAudioContext as unknown as typeof AudioContext)
  vi.stubGlobal('AudioWorkletNode', MockWorkletNode as unknown as typeof AudioWorkletNode)
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: vi.fn().mockResolvedValue(makeStream()), enumerateDevices: vi.fn().mockResolvedValue([]) },
    configurable: true,
    writable: true,
  })
})

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers() })

async function startRecording() {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onFinal = vi.fn()
  const onPartial = vi.fn()
  const onCaptureStop = vi.fn()
  const hook = renderHook(() => useStreamingStt({ onPartial, onFinal, onCaptureStop }))
  await act(async () => { hook.result.current.start() })
  await waitFor(() => expect(lastNode()).toBeTruthy())
  return { hook, onFinal, onPartial, onCaptureStop }
}

describe('streaming stop before the server is ready', () => {
  it('sends the buffered speech BEFORE the stop frame', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()

    // The user speaks while Transcribe is still starting: three frames land in
    // the local buffer and nothing has gone out yet.
    await act(async () => { lastNode().speak(); lastNode().speak(); lastNode().speak() })
    expect(ws.kinds()).toEqual([])

    // Release the key -- still pre-`ready`.
    await act(async () => { hook.result.current.stop() })
    expect(ws.kinds(), 'stop must not out-run the audio').toEqual([])

    // Transcribe comes up. The buffer flushes, and only then does stop go out.
    await act(async () => { ws.becomeReady() })
    await waitFor(() => expect(ws.kinds()).toContain('stop'))

    expect(ws.kinds()).toEqual(['audio', 'audio', 'audio', 'stop'])
    expect(ws.kinds().indexOf('stop')).toBe(ws.sent.length - 1)
  })

  it('keeps a cold local model load\'s worth of speech, not just Transcribe\'s', async () => {
    // The local recogniser's first load is ~7.4s of GPU-pipeline compile after up to
    // ~4s of digest verification, and the cap used to be 8s of audio. Past it the
    // OLDEST frames go, so the user lost the words they opened with while the UI
    // showed a live mic. Twelve seconds of speech is inside the real wait and well
    // past the old ceiling.
    const { hook } = await startRecording()
    const ws = lastSocket()

    // 32 KB per second at 16 kHz mono Int16. One frame per second keeps the loop
    // cheap while still crossing the old cap by 50%.
    const ONE_SECOND = 32 * 1024
    await act(async () => {
      for (let i = 0; i < 12; i++) lastNode().speak(ONE_SECOND)
    })
    expect(ws.kinds(), 'nothing may ship before ready').toEqual([])

    await act(async () => { ws.becomeReady() })
    await waitFor(() => expect(ws.kinds().length).toBeGreaterThan(0))

    const shipped = ws.sent.filter(s => s.kind === 'audio')
    expect(shipped.length, 'the opening seconds were dropped').toBe(12)
    const bytes = shipped.reduce((n, s) => n + (s.raw as ArrayBuffer).byteLength, 0)
    expect(bytes).toBe(12 * ONE_SECOND)
    void hook
  })

  it('still stops immediately when the server is already ready', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })
    await act(async () => { lastNode().speak() })
    expect(ws.kinds()).toEqual(['audio'])

    await act(async () => { hook.result.current.stop() })
    expect(ws.kinds()).toEqual(['audio', 'stop'])
  })

  it('auto-stops at sixty seconds and drains every opening frame plus the short tail', async () => {
    const { hook, onCaptureStop } = await startRecording()
    const ws = lastSocket()
    const node = lastNode()
    const postMessage = vi.fn()
    Object.assign(node.port, { postMessage })
    const captured: ArrayBuffer[] = []
    await act(async () => {
      for (let i = 0; i < 600; i++) {
        const frame = new ArrayBuffer(3200)
        new DataView(frame).setUint32(0, i, true)
        captured.push(frame)
        node.port.onmessage?.({ data: frame })
      }
    })
    expect(hook.result.current.recording).toBe(false)
    expect(hook.result.current.draining).toBe(true)
    expect(trackStops.at(-1)).toHaveBeenCalledOnce()
    expect(postMessage).toHaveBeenCalledOnce()
    expect(postMessage).toHaveBeenCalledWith({ type: 'flush' })
    expect(onCaptureStop).toHaveBeenCalledOnce()
    expect(ws.kinds()).toEqual([])

    const tail = new ArrayBuffer(192)
    await act(async () => {
      node.port.onmessage?.({ data: tail })
      node.port.onmessage?.({ data: { type: 'flushed' } as unknown as ArrayBuffer })
      node.speak()
      ws.becomeReady()
    })
    const audio = ws.sent.filter(frame => frame.kind === 'audio')
    expect(audio).toHaveLength(601)
    expect(audio.slice(0, 600).every((frame, i) => frame.raw === captured[i])).toBe(true)
    expect(audio[600].raw).toBe(tail)
    expect(audio.reduce((size, frame) => size + (frame.raw as ArrayBuffer).byteLength, 0)).toBe(60 * 16000 * 2 + 192)
    expect(ws.kinds().at(-1)).toBe('stop')
    expect(onCaptureStop).toHaveBeenCalledOnce()
  })

  it('stops capturing at release — post-release speech never ships', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    const node = lastNode()

    await act(async () => { node.speak(); node.speak() })
    await act(async () => { hook.result.current.stop() })

    // The room keeps making noise between release and `ready`. Deferring the
    // stop FRAME must not defer the end of CAPTURE, or those frames ride out on
    // the flush and get transcribed as words the user never meant to say.
    await act(async () => { node.speak(); node.speak(); node.speak() })
    await act(async () => { ws.becomeReady() })
    await waitFor(() => expect(ws.kinds()).toContain('stop'))

    expect(ws.kinds()).toEqual(['audio', 'audio', 'stop'])
  })

  it('releases the mic when `ready` never arrives', async () => {
    vi.useFakeTimers()
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn() }))

    // Fake timers mean the mock socket's own `onopen` has to be driven too;
    // `...Async` also flushes the microtasks the hook awaits.
    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const ws = lastSocket()
    expect(lastNode()).toBeTruthy()

    await act(async () => { lastNode().speak() })
    await act(async () => { hook.result.current.stop() })

    // Deferring the stop must not mean deferring it forever: a backend that
    // accepts the socket and never answers would otherwise hold the mic open.
    expect(hook.result.current.recording).toBe(false)
    expect(hook.result.current.draining).toBe(true)
    expect(ws.readyState).toBe(MockSocket.OPEN)

    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(hook.result.current.recording).toBe(false)
    expect(ws.readyState).toBe(MockSocket.CLOSED)
  })

  it('drains the final short worklet frame before stop and stops capture immediately', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    const node = lastNode()
    await act(async () => { ws.becomeReady() })
    const postMessage = vi.fn()
    Object.assign(node.port, { postMessage })
    await act(async () => { node.speak(); hook.result.current.stop() })
    expect(hook.result.current.recording).toBe(false)
    expect(hook.result.current.draining).toBe(true)
    expect(postMessage).toHaveBeenCalledWith({ type: 'flush' })
    expect(ws.kinds()).toEqual(['audio'])
    await act(async () => {
      node.speak(320)
      node.port.onmessage?.({ data: { type: 'flushed' } as unknown as ArrayBuffer })
      node.speak()
    })
    expect(ws.kinds()).toEqual(['audio', 'audio', 'stop'])
    expect((ws.sent[1].raw as ArrayBuffer).byteLength).toBe(320)
  })

  it('keeps the unfinished utterance after an earlier final when the connection drops', async () => {
    const { hook, onFinal, onPartial } = await startRecording()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'final', text: '你好。' }) })
      ws.onmessage?.({ data: JSON.stringify({ type: 'partial', text: '请继续' }) })
      ws.close()
    })
    expect(onPartial).toHaveBeenNthCalledWith(
      1,
      '你好。',
      { parts: ['你好。'], finals: 1 },
    )
    expect(onPartial).toHaveBeenNthCalledWith(
      2,
      '你好。请继续',
      { parts: ['你好。', '请继续'], finals: 1 },
    )
    expect(onFinal).toHaveBeenCalledWith(
      '你好。请继续',
      { parts: ['你好。', '请继续'], finals: 2 },
    )
    expect(hook.result.current.recording).toBe(false)
  })

  it('does not resurrect an unstable hypothesis rejected by an empty final', async () => {
    const { onFinal } = await startRecording()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'final', text: '请保留真实内容。' }) })
      ws.onmessage?.({ data: JSON.stringify({ type: 'partial', text: '谢谢观看字幕' }) })
      ws.onmessage?.({ data: JSON.stringify({ type: 'final', text: '' }) })
      ws.close()
    })
    expect(onFinal).toHaveBeenCalledWith(
      '请保留真实内容。',
      { parts: ['请保留真实内容。', '', ''], finals: 3 },
    )
  })

  it('preserves a short utterance released while the socket is still connecting', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    ws.readyState = MockSocket.CONNECTING
    await act(async () => { lastNode().speak(320); hook.result.current.stop() })
    expect(ws.kinds()).toEqual([])
    expect(hook.result.current.draining).toBe(true)
    await act(async () => { ws.readyState = MockSocket.OPEN; ws.becomeReady() })
    expect(ws.kinds()).toEqual(['audio', 'stop'])
  })

  it('a cancel during the wait does not later stop an abandoned session', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    await act(async () => { lastNode().speak() })
    await act(async () => { hook.result.current.stop() })
    await act(async () => { hook.result.current.cancel() })

    // cancel() tears the socket down; a `ready` that arrives afterwards must not
    // resurrect the pending stop and ship audio the user discarded.
    await act(async () => { ws.becomeReady() })
    expect(ws.kinds()).not.toContain('stop')
  })

  it('keeps active-session cancel as a discard without a capture-stop delivery', async () => {
    const { hook, onCaptureStop, onFinal } = await startRecording()
    await act(async () => { lastNode().speak(); hook.result.current.cancel() })

    expect(onCaptureStop).not.toHaveBeenCalled()
    expect(onFinal).not.toHaveBeenCalled()
  })
})

describe('final decoding has its own negotiated deadline', () => {
  async function startDraining(fields: Record<string, unknown> = {}) {
    vi.useFakeTimers()
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onFinal = vi.fn()
    const onError = vi.fn()
    const onCaptureStop = vi.fn()
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal, onError, onCaptureStop }))
    await act(async () => { await hook.result.current.start() })
    const ws = lastSocket()
    await act(async () => { ws.becomeReady(fields) })
    await act(async () => { lastNode().speak(); hook.result.current.stop() })
    return { hook, ws, onFinal, onError, onCaptureStop }
  }

  it('accepts a valid CPU final at eighty-five seconds under the server deadline', async () => {
    const { hook, ws, onFinal, onError } = await startDraining({ final_timeout_ms: 120000 })
    await act(async () => { await vi.advanceTimersByTimeAsync(85000) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(hook.result.current.recording).toBe(false)
    expect(hook.result.current.draining).toBe(true)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'final', text: '完整的最终识别结果' }) })
      ws.close()
    })
    expect(onFinal).toHaveBeenCalledWith(
      '完整的最终识别结果',
      { parts: ['完整的最终识别结果', ''], finals: 2 },
    )
    expect(hook.result.current.draining).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(40000) })
    expect(onError).not.toHaveBeenCalled()
  })

  it('still closes a hung session when the negotiated final budget expires', async () => {
    const { hook, ws, onError } = await startDraining({ final_timeout_ms: 120000 })
    await act(async () => { await vi.advanceTimersByTimeAsync(119999) })
    expect(hook.result.current.draining).toBe(true)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(hook.result.current.draining).toBe(false)
    expect(onError).toHaveBeenCalledOnce()
  })

  it.each([undefined, -1, '120000', 2147483648])('uses a bounded legacy fallback for an absent or invalid budget: %s', async budget => {
    const { hook, ws, onError } = await startDraining({ final_timeout_ms: budget })
    await act(async () => { await vi.advanceTimersByTimeAsync(314999) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(hook.result.current.draining).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()
  })

  it('cancels immediately during a long final decode without a later timeout error', async () => {
    const { hook, ws, onFinal, onError, onCaptureStop } = await startDraining({ final_timeout_ms: 625000 })
    await act(async () => { await vi.advanceTimersByTimeAsync(85000); hook.result.current.cancel() })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(hook.result.current.draining).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(625000) })
    expect(onFinal).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
    expect(onCaptureStop).toHaveBeenCalledOnce()
  })
})

/**
 * A cold model load gets its own budget, and the silent socket does not.
 *
 * Releasing the key before `ready` parks the retained audio on a timer. One timer
 * for both waits has to be either short enough for a socket that says nothing or
 * long enough for a first run, and it cannot be both: the local recogniser's
 * weight fetch and GPU-pipeline compile are minutes of work, so a sixty-second
 * timer expires mid-load, discards the utterance, and reports "stt connection
 * lost" about a backend that is working normally. A `status` frame is what tells
 * the two waits apart, so these cases assert the budget that frame selects — in
 * both directions.
 */
describe('the wait for a model that is still being prepared', () => {
  // The wire's own spellings, written out rather than imported: they are the
  // backend's contract, and a test that reads them from the hook could not notice
  // the hook renaming the stage it listens for.
  const STAGE_PREPARING = 'preparing'
  const STAGE_DOWNLOADING = 'downloading'

  async function startPrepared (stage: string | null, prepareTimeoutMs?: unknown) {
    vi.useFakeTimers()
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onDownload = vi.fn()
    const onError = vi.fn()
    const hook = renderHook(() => useStreamingStt({
      onPartial: vi.fn(),
      onFinal: vi.fn(),
      onError,
      onDownload,
    }))
    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const ws = lastSocket()
    expect(lastNode()).toBeTruthy()
    if (stage !== null) {
      const frame: Record<string, unknown> = { type: 'status', stage, downloaded_bytes: 0, total_bytes: 0 }
      // Absent by default: the older backends, whose wait the local fallback
      // covers. A test that wants the negotiated figure passes it explicitly.
      if (prepareTimeoutMs !== undefined) frame.prepare_timeout_ms = prepareTimeoutMs
      await act(async () => {
        ws.onmessage?.({ data: JSON.stringify(frame) })
      })
    }
    await act(async () => { lastNode().speak() })
    await act(async () => { hook.result.current.stop() })
    return { hook, ws, onDownload, onError }
  }

  it('shows the load on the same line the download uses', async () => {
    const { onDownload } = await startPrepared(STAGE_PREPARING)
    // No bytes to report, so the stage is what the label has to key off.
    expect(onDownload).toHaveBeenLastCalledWith({ done: 0, total: 0, stage: 'preparing' })
  })

  it('keeps the released utterance for the whole load and still ships it', async () => {
    const { ws, onDownload, onError } = await startPrepared(STAGE_PREPARING)

    // The point a single sixty-second budget would end the session at, losing
    // the words the user already said.
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(ws.kinds()).toEqual([])
    expect(onError).not.toHaveBeenCalled()

    // Four minutes in, the model comes up: the retained audio goes out ahead of
    // the stop frame exactly as it does on a fast start.
    await act(async () => { await vi.advanceTimersByTimeAsync(180000) })
    await act(async () => { ws.becomeReady() })
    expect(ws.kinds()).toEqual(['audio', 'stop'])
    expect(onError).not.toHaveBeenCalled()
    // `ready` retires the line; a progress figure outliving its session reads as
    // work still running.
    expect(onDownload).toHaveBeenLastCalledWith(null)
  })

  it('bounds the load wait rather than holding the socket open forever', async () => {
    const { hook, ws, onError } = await startPrepared(STAGE_PREPARING)
    await act(async () => { await vi.advanceTimersByTimeAsync(299999) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(hook.result.current.draining).toBe(false)
    expect(onError).toHaveBeenCalledOnce()
  })

  it('gives the weight download the same allowance', async () => {
    // The fetch is the slower half of the same wait, so a release during it must
    // not be judged as a socket nobody has heard from.
    const { ws, onDownload, onError } = await startPrepared(STAGE_DOWNLOADING)
    expect(onDownload).toHaveBeenLastCalledWith({ done: 0, total: 0, stage: 'downloading' })
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()
  })

  it('waits as long as the announcing backend says it needs', async () => {
    // The backend owns this ceiling: it knows which model, which device and which
    // decode is queued ahead. Ten minutes, well past the local fallback, so a
    // hook still using its own figure closes the socket at five and fails here.
    const { ws, onError } = await startPrepared(STAGE_PREPARING, 600000)
    await act(async () => { await vi.advanceTimersByTimeAsync(599999) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()
  })

  it('keeps its own fallback when the announced figure is unusable', async () => {
    // Zero would arm a timer that fires at once and discard the utterance the
    // whole budget exists to keep, so an out-of-range figure is not adopted.
    const { ws, onError } = await startPrepared(STAGE_PREPARING, 0)
    await act(async () => { await vi.advanceTimersByTimeAsync(299999) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
  })

  it('ignores a figure that is not a number at all', async () => {
    const { ws, onError } = await startPrepared(STAGE_PREPARING, '600000')
    await act(async () => { await vi.advanceTimersByTimeAsync(299999) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
  })

  it('gives the wait another full budget on every frame that says work continues', async () => {
    // The figure cannot be right for everyone: a 1.6 GB fetch on a slow link
    // outlasts any ceiling, and expiring mid-fetch discards the recording this
    // whole budget exists to keep. What the client CAN judge is silence, so a
    // frame reporting progress buys the wait another budget from itself.
    const { ws, onError } = await startPrepared(STAGE_DOWNLOADING)
    await act(async () => { await vi.advanceTimersByTimeAsync(290000) })
    expect(onError).not.toHaveBeenCalled()

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'status',
          stage: STAGE_DOWNLOADING,
          downloaded_bytes: 900_000_000,
          total_bytes: 1_600_000_000,
        }),
      })
    })

    // Past the deadline the release alone would have set, and still waiting.
    await act(async () => { await vi.advanceTimersByTimeAsync(290000) })
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(onError).not.toHaveBeenCalled()

    // A budget of real silence after that last frame does end it, so the socket
    // is bounded rather than held open by the re-arm.
    await act(async () => { await vi.advanceTimersByTimeAsync(10001) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()
  })

  it('names the stage when the wait expires instead of blaming the connection', async () => {
    const { onError: silentError } = await startPrepared(null)
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    const silentText = silentError.mock.calls[0][0]

    const { onError: loadError, onDownload } = await startPrepared(STAGE_PREPARING)
    await act(async () => { await vi.advanceTimersByTimeAsync(300000) })
    const loadText = loadError.mock.calls[0][0]

    // A socket that announced a load and then went quiet did not lose the
    // connection, and reporting it as one sends the user to their network for a
    // model that is still loading -- the mislabelling this whole change is about.
    expect(loadText).not.toBe(silentText)
    expect(loadText.length).toBeGreaterThan(0)
    expect(silentText.length).toBeGreaterThan(0)
    // The strip promises the released dictation is kept, and expiry is where that
    // stops being true: the retained audio is discarded here. So the line has to
    // be retired in the same breath, or the promise outlives the recording and
    // the user waits on a transcript that is never coming.
    expect(onDownload).toHaveBeenLastCalledWith(null)
  })

  it('does not lend one session\'s announced figure to the next', async () => {
    // Same hook both times, so the refs survive between them. A ten-minute
    // figure left in place would hand the second session a wait its own backend
    // never asked for.
    vi.useFakeTimers()
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onError = vi.fn()
    const hook = renderHook(() => useStreamingStt({
      onPartial: vi.fn(),
      onFinal: vi.fn(),
      onError,
    }))

    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const first = lastSocket()
    await act(async () => {
      first.onmessage?.({
        data: JSON.stringify({ type: 'status', stage: STAGE_PREPARING, downloaded_bytes: 0, total_bytes: 0, prepare_timeout_ms: 600000 }),
      })
    })
    await act(async () => { lastNode().speak(); hook.result.current.stop() })
    await act(async () => { await vi.advanceTimersByTimeAsync(600000) })
    expect(first.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()

    // A second recording that announces preparation but states no figure: the
    // local fallback applies, not the previous session's ten minutes.
    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const second = lastSocket()
    expect(second).not.toBe(first)
    await act(async () => {
      second.onmessage?.({
        data: JSON.stringify({ type: 'status', stage: STAGE_PREPARING, downloaded_bytes: 0, total_bytes: 0 }),
      })
    })
    await act(async () => { lastNode().speak(); hook.result.current.stop() })
    await act(async () => { await vi.advanceTimersByTimeAsync(300000) })
    expect(second.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledTimes(2)
  })

  it('still ends a silent socket at sixty seconds', async () => {
    // The control. Nothing announced preparation, so nothing justifies the longer
    // wait: a backend that accepts the socket and says nothing may be dead.
    const { ws, onError } = await startPrepared(null)
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()
  })

  it('does not carry one session\'s announcement into the next', async () => {
    // The flag survives a teardown unless cleanup clears it, and a stale one would
    // hand a genuinely dead socket the five-minute budget. Same hook both times --
    // a second hook gets fresh refs and could not tell the two cases apart.
    vi.useFakeTimers()
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onError = vi.fn()
    const hook = renderHook(() => useStreamingStt({
      onPartial: vi.fn(),
      onFinal: vi.fn(),
      onError,
    }))

    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const first = lastSocket()
    await act(async () => {
      first.onmessage?.({
        data: JSON.stringify({ type: 'status', stage: STAGE_PREPARING, downloaded_bytes: 0, total_bytes: 0 }),
      })
    })
    await act(async () => { lastNode().speak(); hook.result.current.stop() })
    await act(async () => { await vi.advanceTimersByTimeAsync(300000) })
    expect(first.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()

    // A second recording on the same hook, with no announcement of its own.
    await act(async () => { hook.result.current.start() })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const second = lastSocket()
    expect(second).not.toBe(first)
    await act(async () => { lastNode().speak(); hook.result.current.stop() })
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(second.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledTimes(2)
  })
})

/**
 * A failed decode after the user presses stop must SAY so.
 *
 * The backend answers a failed whole-buffer decode with an `error` frame carrying
 * `stt_decode_failed` and then closes. Before that code existed the socket simply
 * closed with no frame at all, so the hook cleared the partial and the dictation
 * disappeared with nothing on screen — indistinguishable from a silent room.
 */
describe('streaming errors reach the user', () => {
  async function startWithHandlers () {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onError = vi.fn()
    const onPartial = vi.fn()
    const onFinal = vi.fn()
    const hook = renderHook(() => useStreamingStt({ onPartial, onFinal, onError }))
    await act(async () => { hook.result.current.start() })
    await waitFor(() => expect(lastNode()).toBeTruthy())
    return { hook, onError, onPartial, onFinal }
  }

  it('renders localised text keyed off `code`, not the English `message`', async () => {
    const { unavailableMessage } = await import('../lib/sttProviders')
    const { onError } = await startWithHandlers()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })

    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'error',
          message: 'the speech recogniser could not finish this transcript',
          code: 'stt_decode_failed',
        }),
      })
    })

    expect(onError).toHaveBeenCalledTimes(1)
    const shown = onError.mock.calls[0][0]
    // The backend's own sentence is advisory; a 12-language UI cannot render it.
    expect(shown).not.toBe('the speech recogniser could not finish this transcript')
    // And it is the DECODE reason, not a generic failure or the settings panel's
    // model-download copy.
    expect(shown).not.toBe(unavailableMessage('stt_model_missing'))
    expect(shown.length).toBeGreaterThan(0)
  })

  it('a registered provider that did not start says its reason and what to sign in to', async () => {
    const { onError } = await startWithHandlers()
    const ws = lastSocket()
    await act(async () => {
      ws.onmessage?.({
        data: JSON.stringify({ type: 'error', code: 'stt_provider_unavailable', message: 'Not signed in to Acme.', account: 'Acme account' }),
      })
    })
    expect(onError).toHaveBeenCalledExactlyOnceWith(
      'Not signed in to Acme. Sign in with your Acme account to use it.', 'stt_provider_unavailable',
    )
  })

  it('keeps the error visible when the backend closes right after it', async () => {
    const { onError, onFinal } = await startWithHandlers()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', message: 'x', code: 'stt_decode_failed' }) })
    })
    const shown = onError.mock.calls[0][0]

    // The close carries no finals, which is the state the hook used to treat as
    // "nothing was said". It may clear the partial; it must not retract the error or
    // commit a transcript that does not exist.
    await act(async () => { ws.close() })
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][0]).toBe(shown)
    expect(onFinal).not.toHaveBeenCalled()
  })

  it('releases the mic on a fatal frame without waiting for the native decoder to close', async () => {
    const { hook, onError, onFinal } = await startWithHandlers()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'partial', text: '请保留这些话' }) })
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_decode_failed' }) })
    })
    expect(trackStops.at(-1)).toHaveBeenCalled()
    expect(hook.result.current.recording).toBe(false)
    expect(hook.result.current.draining).toBe(false)
    expect(ws.readyState).toBe(MockSocket.CLOSED)
    expect(onError).toHaveBeenCalledOnce()
    expect(onFinal).toHaveBeenCalledWith(
      '请保留这些话',
      { parts: ['请保留这些话'], finals: 1 },
    )
  })

  it('reports capture ended once before a fatal frame waits for socket close', async () => {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onCaptureStop = vi.fn()
    const onFinal = vi.fn()
    const hook = renderHook(() => useStreamingStt({
      onPartial: vi.fn(),
      onFinal,
      onCaptureStop,
      onError: vi.fn(),
    }))
    await act(async () => { await hook.result.current.start() })
    const ws = lastSocket()
    ws.deferClose = true
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'partial', text: 'keep this' }) })
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_decode_failed' }) })
    })

    expect(onCaptureStop).toHaveBeenCalledOnce()
    expect(onFinal).not.toHaveBeenCalled()
    await act(async () => { ws.finishClose() })
    expect(onFinal).toHaveBeenCalledWith(
      'keep this',
      { parts: ['keep this'], finals: 1 },
    )
    expect(onCaptureStop).toHaveBeenCalledOnce()
  })

  it('falls back to a generic message when the frame carries no known code', async () => {
    const { onError } = await startWithHandlers()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'error' }) })
    })
    // No code and no message: the user still gets a sentence rather than silence.
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0][0]).toBeTruthy()
  })
})

/**
 * A dictation that stops before the user ends it must be audible.
 *
 * Someone reading from another screen while dictating does not see the mic
 * button or the Listening pill clear, so the hook raises the `dictation` sound
 * whenever capture ends without the user's stop or cancel.
 */
describe('a dictation that stops on its own is announced', () => {
  const kinds: string[] = []
  const onSound = (e: Event) => { kinds.push(String((e as CustomEvent<{ kind?: string }>).detail?.kind)) }

  beforeEach(async () => {
    kinds.length = 0
    const { MC_NOTIFICATION_EVENT } = await import('../hooks/notificationEvent')
    window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
  })

  afterEach(async () => {
    const { MC_NOTIFICATION_EVENT } = await import('../hooks/notificationEvent')
    window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
  })

  it('on an error frame while capturing, once, even when the close follows', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_max_duration_exceeded' }) })
    })
    await act(async () => { ws.close() })
    expect(hook.result.current.recording).toBe(false)
    expect(kinds).toEqual(['dictation'])
  })

  it('through the caller instead of the sound when the caller announces it', async () => {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onStopped = vi.fn()
    const onError = vi.fn()
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn(), onError, onStopped }))
    await act(async () => { hook.result.current.start() })
    await waitFor(() => expect(lastNode()).toBeTruthy())
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_model_missing' }) })
    })
    expect(kinds).toEqual([])
    expect(onStopped).toHaveBeenCalledTimes(1)
    // With the server's code, for a caller that acts on the cause.
    expect(onError).toHaveBeenCalledExactlyOnceWith(expect.any(String), 'stt_model_missing')
  })

  it('on a connection that drops while capturing', async () => {
    await startRecording()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.close()
    })
    expect(kinds).toEqual(['dictation'])
  })

  it('on a socket error followed by its close, once', async () => {
    await startRecording()
    const ws = lastSocket()
    await act(async () => {
      ws.becomeReady()
      ws.onerror?.()
      ws.close()
    })
    expect(kinds).toEqual(['dictation'])
  })

  it('when the readiness buffer fills and capture stops itself', async () => {
    await startRecording()
    const node = lastNode()
    await act(async () => {
      for (let i = 0; i < 600; i++) node.speak(3200)
    })
    expect(kinds).toEqual(['dictation'])
  })

  it('when the gateway asks it to stop, once, with the reason and with all that was said', async () => {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const onFinal = vi.fn()
    const onError = vi.fn()
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal, onError }))
    await act(async () => { hook.result.current.start() })
    await waitFor(() => expect(lastNode()).toBeTruthy())
    const ws = lastSocket()
    const ask = JSON.stringify({ type: 'stop', code: 'stt_max_duration_exceeded' })
    await act(async () => {
      ws.becomeReady()
      lastNode().speak()
      ws.onmessage?.({ data: ask })
      ws.onmessage?.({ data: ask })
    })
    expect(hook.result.current).toMatchObject({ recording: false, draining: true })
    expect(ws.kinds()).toEqual(['audio', 'stop'])
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'final', text: 'all of it' }) })
      ws.close()
    })
    expect(onFinal).toHaveBeenCalledExactlyOnceWith('all of it', expect.anything())
    expect(onError).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('length limit'), 'stt_max_duration_exceeded')
    expect(kinds).toEqual(['dictation'])
  })

  it('not after the user stops, even when the drain then fails', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })
    await act(async () => { hook.result.current.stop() })
    await act(async () => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', code: 'stt_decode_failed' }) })
      ws.close()
    })
    expect(kinds).toEqual([])
  })

  it('not on cancel', async () => {
    const { hook } = await startRecording()
    const ws = lastSocket()
    await act(async () => { ws.becomeReady() })
    await act(async () => { hook.result.current.cancel() })
    expect(kinds).toEqual([])
  })
})
