/** A capture with a socket of its own, as the voice that talks has. The socket signs in while the
 *  microphone opens, gets nothing before there is sound, and closes when this start gets no
 *  microphone. Speech-to-text keeps the microphone first. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

vi.mock('../hooks/mic', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/mic')>(),
  acquireMicStream: () => ask(),
  humanizeMicError: () => 'no microphone',
  createLevelMeter: () => () => {},
  activeDeviceId: () => 'dev-1',
}))

/** The microphones asked for, oldest first. Each opens, or is refused, when its case says so. */
let mics: { open: () => Promise<void>; refuse: () => Promise<void>; released: ReturnType<typeof vi.fn> }[] = []

function ask(): Promise<MediaStream> {
  const released = vi.fn()
  const track = { stop: released, enabled: true, label: 'Mic' }
  const stream = { getAudioTracks: () => [track], getTracks: () => [track] } as unknown as MediaStream
  return new Promise((resolve, reject) => {
    mics.push({
      released,
      open: () => act(async () => { resolve(stream) }),
      refuse: () => act(async () => { reject(new Error('refused')) }),
    })
  })
}

class Socket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 3
  static all: Socket[] = []
  readyState = Socket.OPEN
  sent: unknown[] = []
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  constructor(public url: string) { Socket.all.push(this) }
  send(data: unknown) { this.sent.push(data) }
  close() { if (this.readyState !== Socket.CLOSED) { this.readyState = Socket.CLOSED; this.onclose?.() } }
  frame(frame: object) { return act(async () => { this.onmessage?.({ data: JSON.stringify(frame) }) }) }
}
const socket = () => new Socket('ws://its-own') as unknown as WebSocket
const states = () => Socket.all.map(s => s.readyState)

let port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null }
const speak = (bytes: number) => act(() => { port.onmessage?.({ data: new ArrayBuffer(bytes) }) })

type Start = Parameters<ReturnType<typeof import('../hooks/useStreamingStt').useStreamingStt>['start']>[0]

async function capture() {
  // `streamingSupported` is read as the module loads, after the stubs below.
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onError = vi.fn()
  const { result } = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn(), onError }))
  return {
    capture: result,
    told: () => onError.mock.calls.map(call => call[0]),
    start: (opts: Start) => {
      let started: Promise<boolean> = Promise.resolve(true)
      act(() => { started = result.current.start(opts) })
      return () => started
    },
  }
}

beforeEach(() => {
  mics = []
  Socket.all = []
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('AudioContext', class {
    state = 'running'
    destination = {}
    audioWorklet = { addModule: async () => {} }
    createMediaStreamSource() { return { connect() {}, disconnect() {} } }
    close() { return Promise.resolve() }
  })
  vi.stubGlobal('AudioWorkletNode', class { port = (port = { onmessage: null }); connect() {} disconnect() {} })
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { mediaDevices: { getUserMedia: () => {} } }))
  vi.resetModules()
})
afterEach(() => { vi.unstubAllGlobals() })

it('opens its socket beside the microphone: ready by then, it gets the first sound at once', async () => {
  const { capture: now, start } = await capture()
  const started = start({ socket })
  expect([states(), mics.length]).toEqual([[Socket.OPEN], 1])
  await Socket.all[0].frame({ type: 'ready' })
  expect(now.current.recording).toBe(false)
  await mics[0].open()
  await expect(started()).resolves.toBe(true)
  expect(now.current.recording).toBe(true)
  expect(Socket.all[0].sent).toEqual([])
  speak(3200)
  expect(Socket.all[0].sent.map(sound => (sound as ArrayBuffer).byteLength)).toEqual([3200])
})

it('keeps what is said until the socket is ready, when the microphone is on first', async () => {
  const { start } = await capture()
  start({ socket })
  await mics[0].open()
  speak(3200)
  speak(1600)
  expect(Socket.all[0].sent).toEqual([])
  await Socket.all[0].frame({ type: 'ready' })
  expect(Socket.all[0].sent.map(sound => (sound as ArrayBuffer).byteLength)).toEqual([3200, 1600])
})

it('a refused microphone closes the socket, and is all that is told', async () => {
  const { capture: now, start, told } = await capture()
  const started = start({ socket })
  await mics[0].refuse()
  await expect(started()).resolves.toBe(false)
  expect(states()).toEqual([Socket.CLOSED])
  expect(told()).toEqual(['no microphone'])
  expect(now.current.recording).toBe(false)
})

it('a cancel while the microphone opens closes the socket at once and lets the late microphone go', async () => {
  const { capture: now, start, told } = await capture()
  const started = start({ socket })
  act(() => { now.current.cancel() })
  expect(states()).toEqual([Socket.CLOSED])
  await mics[0].open()
  await expect(started()).resolves.toBe(false)
  expect(mics[0].released).toHaveBeenCalled()
  expect([told(), now.current.recording]).toEqual([[], false])
})

it('a start nobody wants once the microphone opens closes the socket and lets the microphone go', async () => {
  const { start, told } = await capture()
  const ask = { wanted: true }
  const started = start({ socket, wanted: () => ask.wanted })
  ask.wanted = false
  await mics[0].open()
  await expect(started()).resolves.toBe(false)
  expect(states()).toEqual([Socket.CLOSED])
  expect(mics[0].released).toHaveBeenCalled()
  expect(told()).toEqual([])
})

it.each(['open', 'refuse'] as const)('a newer start closes the socket of the one before, whose microphone does no harm late: %s', async late => {
  const { capture: now, start, told } = await capture()
  const older = start({ socket })
  const newer = start({ socket })
  expect(states()).toEqual([Socket.CLOSED, Socket.OPEN])
  await mics[1].open()
  await expect(newer()).resolves.toBe(true)
  await mics[0][late]()
  await expect(older()).resolves.toBe(false)
  expect(mics[0].released).toHaveBeenCalledTimes(late === 'open' ? 1 : 0)
  expect(mics[1].released).not.toHaveBeenCalled()
  expect(states()).toEqual([Socket.CLOSED, Socket.OPEN])
  expect([told(), now.current.recording]).toEqual([[], true])
})

it.each([
  ['with a reason', 'open', (s: Socket) => s.frame({ type: 'error', code: 'duplex_failed' })],
  ['with none', 'open', (s: Socket) => act(async () => { s.close() })],
  ['and the microphone is refused too', 'refuse', (s: Socket) => act(async () => { s.close() })],
] as const)('a socket that ends while the microphone opens is told once, %s, and nothing is recorded', async (_case, mic, end) => {
  const { capture: now, start, told } = await capture()
  const started = start({ socket })
  await end(Socket.all[0])
  expect(told()).toHaveLength(1)
  await mics[0][mic]()
  await expect(started()).resolves.toBe(false)
  expect(told()).toHaveLength(1)
  expect(mics[0].released).toHaveBeenCalledTimes(mic === 'open' ? 1 : 0)
  expect(now.current.recording).toBe(false)
})

it.each([['dictation', undefined], ['a hands-free session', { endpoint: 'vad' as const }]])('speech-to-text opens its socket after the microphone: %s', async (_case, opts) => {
  const { start } = await capture()
  const started = start(opts)
  expect([states(), mics.length]).toEqual([[], 1])
  await mics[0].open()
  await expect(started()).resolves.toBe(true)
  expect(states()).toEqual([Socket.OPEN])
  start(opts)
  await mics[1].refuse()
  expect(states()).toEqual([Socket.CLOSED])
})
