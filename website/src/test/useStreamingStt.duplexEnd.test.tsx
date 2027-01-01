/** A hands-free capture whose duplex provider goes: the microphone is let go, the sound not
 *  sent is dropped, and the words stay. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

const released = vi.hoisted(() => vi.fn())
vi.mock('../hooks/mic', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/mic')>(),
  acquireMicStream: async () => ({ getAudioTracks: () => [{ label: 'Mic', enabled: true }], getTracks: () => [{ stop: released }] }),
  createLevelMeter: () => () => {},
  activeDeviceId: () => 'dev-1',
}))

class Socket {
  static OPEN = 1
  static all: Socket[] = []
  readyState = 1
  sent: unknown[] = []
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: ((e: { code: number }) => void) | null = null
  constructor(public url: string) { Socket.all.push(this) }
  send(data: unknown) { this.sent.push(data) }
  close() { if (this.readyState !== 3) { this.readyState = 3; this.onclose?.({ code: 1000 }) } }
  frame(frame: object) { this.onmessage?.({ data: JSON.stringify(frame) }) }
  get bytes() { return this.sent.reduce<number>((n, d) => n + (d instanceof ArrayBuffer ? d.byteLength : 0), 0) }
}

let port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null; postMessage?: (message: object) => void }

beforeEach(() => {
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

afterEach(() => {
  vi.unstubAllGlobals()
})

it.each([
  ['while it listens', true, (s: Socket) => s.frame({ type: 'error', code: 'duplex_failed' })],
  ['before it was ready, with sound held', false, (s: Socket) => { s.readyState = 3; s.onclose?.({ code: 1006 }) }],
])('the provider fails %s', async (_case, isReady, fail) => {
  // `streamingSupported` is read as the module loads, after the stubs above.
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const duplex = await import('../lib/duplexVoice')
  duplex.setDuplexPicked('acme')
  duplex.beginVoiceSession()
  const onFinal = vi.fn()
  const onError = vi.fn()
  const { result, unmount } = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal, onError }))
  await act(async () => { await result.current.start({ endpoint: 'vad' }) })
  const [provider] = Socket.all
  if (isReady) await act(async () => { provider.frame({ type: 'ready' }); provider.frame({ type: 'partial', text: 'open the' }) })
  released.mockClear()
  act(() => port.onmessage?.({ data: new ArrayBuffer(32000) }))
  const heard = isReady ? 32000 : 0
  await act(async () => { fail(provider) })
  expect(result.current.recording).toBe(false)
  expect(released).toHaveBeenCalled()
  expect(onError).toHaveBeenCalledTimes(1)
  expect(onError.mock.calls[0][1]).toBe('duplex_failed')
  if (isReady) expect(onFinal.mock.calls.map(call => call[0])).toEqual(['open the'])
  port.onmessage?.({ data: new ArrayBuffer(32000) })
  expect(provider.bytes).toBe(heard)
  expect(Socket.all).toHaveLength(1)
  unmount()
})

it('a withdrawal after the capture stopped, before its last sound is out: the last words may be missing, and it says so', async () => {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const duplex = await import('../lib/duplexVoice')
  duplex.setDuplexPicked('acme')
  duplex.beginVoiceSession()
  const onError = vi.fn()
  const { result, unmount } = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn(), onError }))
  await act(async () => { await result.current.start({ endpoint: 'vad' }) })
  const [provider] = Socket.all
  await act(async () => { provider.frame({ type: 'ready' }); provider.frame({ type: 'partial', text: 'delete the' }) })
  const asked: object[] = []
  port.postMessage = message => { asked.push(message) } // the worklet has not answered yet
  act(() => result.current.stop())
  expect(asked).toEqual([{ type: 'flush' }])
  expect(provider.sent).toEqual([])
  act(() => provider.frame({ type: 'error', code: 'duplex_provider_changed' }))
  expect(onError.mock.calls.map(call => call[1])).toEqual(['stt_session_failed'])
  unmount()
})

it('a withdrawal the State tells first: the last sound stays here, the socket closes at once, and the words stay', async () => {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const duplex = await import('../lib/duplexVoice')
  duplex.setDuplexPicked('acme')
  duplex.beginVoiceSession()
  const onFinal = vi.fn()
  const onError = vi.fn()
  const { result, unmount } = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal, onError }))
  await act(async () => { await result.current.start({ endpoint: 'vad' }) })
  const [provider] = Socket.all
  await act(async () => { provider.frame({ type: 'ready' }); provider.frame({ type: 'partial', text: 'open the' }) })
  port.postMessage = () => {}
  // As the hands-free session does it: the capture stops as a draft, and the socket goes.
  act(() => { result.current.stop(); duplex.dropDuplex() })
  port.onmessage?.({ data: new ArrayBuffer(32000) })
  expect(provider.readyState).toBe(3)
  expect(provider.sent).toEqual([])
  expect(onFinal.mock.calls.map(call => call[0])).toEqual(['open the'])
  expect(onError).not.toHaveBeenCalled()
  unmount()
})

it("keeps no words of a socket its caller opened: the caller shows them, and can take them back", async () => {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onFinal = vi.fn()
  const { result, unmount } = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal }))
  await act(async () => { await result.current.start({ socket: () => new Socket('ws://its-own') as unknown as WebSocket }) })
  const [own] = Socket.all
  await act(async () => { for (const frame of [{ type: 'ready' }, { type: 'final', text: 'my key is 1234' }, { type: 'partial', text: 'open' }]) own.frame(frame) })
  await act(async () => { own.close() })
  expect(onFinal.mock.calls.map(call => call[0]).join(' ')).not.toContain('1234')
  unmount()
})

it('an empty partial takes back what was heard', async () => {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onPartial = vi.fn()
  const { result, unmount } = renderHook(() => useStreamingStt({ onPartial, onFinal: vi.fn() }))
  await act(async () => { await result.current.start({ endpoint: 'vad' }) })
  await act(async () => { for (const text of ['Kiro, open Notes', '']) Socket.all[0].frame({ type: 'partial', text }) })
  expect(onPartial.mock.calls.map(call => call[0])).toEqual(['Kiro, open Notes', ''])
  unmount()
})
