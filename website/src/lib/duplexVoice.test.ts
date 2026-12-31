/** The duplex provider's socket behind a hands-free capture, and how it ends. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { beginVoiceSession, captureStopped, endVoiceSession, duplexLive, duplexReads, interruptDuplex, onListeningOff, sayDuplex, setDuplexPicked, useDuplexListens, voiceSessionSocket } from './duplexVoice'

const STT = 'ws://crew.test/api/ws/stt?endpoint=vad'
const LIVE = 'ws://crew.test/api/computer-use/desktop-agent/voice?provider=acme'

class FakeSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 3
  static all: FakeSocket[] = []
  readyState = FakeSocket.CONNECTING
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sent: unknown[] = []
  constructor(public url: string) { FakeSocket.all.push(this) }
  send(data: unknown) { this.sent.push(typeof data === 'string' ? JSON.parse(data) : data) }
  close() { this.drop() }
  drop(code = 1000) {
    if (this.readyState === FakeSocket.CLOSED) return
    this.readyState = FakeSocket.CLOSED
    this.onclose?.(new CloseEvent('close', { code }))
  }
  get(frame: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) })) }
  ready() { this.readyState = FakeSocket.OPEN; this.get({ type: 'ready' }) }
}

const opened: WebSocket[] = []

/** A capture's socket with the provider picked, and the frames the capture got. */
function open() {
  setDuplexPicked('acme')
  beginVoiceSession()
  const socket = voiceSessionSocket(STT)
  opened.push(socket)
  const got: { type: string; text?: string }[] = []
  const closed = vi.fn()
  socket.onmessage = ev => { got.push(JSON.parse(ev.data)) }
  socket.onclose = closed
  return { socket, provider: FakeSocket.all[0], got, closed }
}

const READING = { onAudio: () => {}, onSentence: () => {} }

beforeEach(() => {
  FakeSocket.all = []
  vi.stubGlobal('WebSocket', FakeSocket)
})

afterEach(() => {
  // Every socket ends, so the next case starts with none live.
  act(() => { opened.splice(0).forEach(socket => socket.close()); setDuplexPicked(''); beginVoiceSession(); endVoiceSession() })
  vi.unstubAllGlobals()
})

describe('which socket a hands-free capture gets', () => {
  it('is the speech-to-text one with no provider picked, and one picked later waits for the next session', () => {
    beginVoiceSession()
    setDuplexPicked('acme')
    voiceSessionSocket(STT)
    beginVoiceSession()
    voiceSessionSocket(STT)
    expect(FakeSocket.all.map(s => s.url)).toEqual([STT, LIVE])
  })
})

it('names on every capture the provider the session opened with, not the one picked since', () => {
  open()
  setDuplexPicked('other')
  opened.push(voiceSessionSocket(STT))
  act(() => beginVoiceSession())
  opened.push(voiceSessionSocket(STT))
  expect(FakeSocket.all.map(s => s.url)).toEqual([LIVE, LIVE, LIVE.replace('acme', 'other')])
})

it('sends the number of the State the session began with, not the one since another account was confirmed', () => {
  setDuplexPicked('acme', true, false, 7)
  beginVoiceSession()
  setDuplexPicked('acme', true, false, 8)
  opened.push(voiceSessionSocket(STT))
  act(() => beginVoiceSession())
  opened.push(voiceSessionSocket(STT))
  expect(FakeSocket.all.map(s => s.url)).toEqual([`${LIVE}&consent=7`, `${LIVE}&consent=8`])
})

describe('a sentence given to the provider', () => {
  it('answers done once read, tts when the gateway will not play it, and never without a live provider', async () => {
    expect(await sayDuplex('x', 'Early.', READING)).toBe('tts')
    const { provider } = open()
    provider.ready()
    const audio = vi.fn()
    const sentence = vi.fn()
    const reading = { onAudio: audio, onSentence: sentence }
    expect(duplexReads()).toBe(false)
    const first = sayDuplex('a', 'One.', reading)
    expect(duplexReads()).toBe(true)
    expect(provider.sent).toEqual([{ type: 'say', id: 'a', text: 'One.' }])
    provider.get({ type: 'sentence', id: 'a', text: 'One, cleaned.' })
    expect(sentence).toHaveBeenCalledWith('One, cleaned.')
    provider.get({ type: 'speech', id: 'other', audio: 'no' })
    provider.get({ type: 'speech', id: 'a', audio: 'wav', words: 'one' })
    provider.get({ type: 'said', id: 'a', reason: 'done' })
    expect(await first).toBe('done')
    expect(duplexReads()).toBe(false)
    expect(audio.mock.calls).toEqual([['wav', 'one']])
    const second = sayDuplex('b', 'Two.', reading)
    provider.get({ type: 'said', id: 'b', reason: 'fallback' })
    expect(await second).toBe('tts')
    expect(await sayDuplex('c', 'x'.repeat(2001), reading)).toBe('tts')
  })

  it('stops on an interrupt, which goes out only while one is open', async () => {
    const { provider } = open()
    provider.ready()
    expect(interruptDuplex()).toBeNull()
    const said = sayDuplex('a', 'One.', READING)
    expect(interruptDuplex()).toBe('a')
    expect(await said).toBe('cut')
    expect(provider.sent.at(-1)).toEqual({ type: 'interrupt' })
  })

  it('a sentence the provider stopped by itself is cut, and the reply goes on: its echo may be what it heard', async () => {
    const { provider } = open()
    provider.ready()
    const stop = vi.fn()
    window.addEventListener('voice-stop', stop, { once: true })
    const said = sayDuplex('a', 'One.', READING)
    provider.get({ type: 'said', id: 'a', reason: 'interrupted' })
    expect(await said).toBe('cut')
    expect(stop).not.toHaveBeenCalled()
    window.removeEventListener('voice-stop', stop)
  })
})

it.each(['duplex_not_ready', 'duplex_no_permission', 'duplex_no_answer', 'duplex_account_waits', 'duplex_too_many'])('a start refused with %s says so, and the next conversation asks the same provider again', code => {
  const { provider, got, closed } = open()
  act(() => provider.get({ type: 'error', code }))
  expect(got).toEqual([{ type: 'error', code }])
  expect(closed).toHaveBeenCalledTimes(1)
  act(() => { endVoiceSession(); beginVoiceSession() })
  opened.push(voiceSessionSocket(STT))
  expect(FakeSocket.all.map(s => s.url)).toEqual([LIVE, LIVE])
})

describe('a provider that ends while the capture runs', () => {
  it.each([
    ['its socket breaks', 'duplex_failed', (s: FakeSocket) => s.drop(1006)],
    ['its socket closes as if all were well', 'duplex_failed', (s: FakeSocket) => s.drop()],
    ['it fails', 'duplex_failed', (s: FakeSocket) => s.get({ type: 'error', code: 'duplex_failed' })],
    ['the gateway refuses with a code of its own', 'duplex_failed', (s: FakeSocket) => s.get({ type: 'error', code: 'duplex_busy' })],
  ])('%s: the capture hears %s once and closes, nothing is opened, and speech-to-text listens next', async (_case, code, end) => {
    const listens = renderHook(() => useDuplexListens()).result
    const { provider, got, closed } = open()
    provider.ready()
    const heard = sayDuplex('a', 'One.', READING)
    provider.get({ type: 'speech', id: 'a', audio: 'wav' })
    act(() => end(provider))
    provider.get({ type: 'partial', text: 'too late' })
    expect(got).toEqual([{ type: 'ready' }, { type: 'error', code }])
    expect(closed).toHaveBeenCalledTimes(1)
    expect(await heard).toBe('cut')
    // The rest of the reply is text-to-speech's.
    expect(await sayDuplex('b', 'Two.', READING)).toBe('tts')
    expect(duplexLive()).toBe(false)
    expect(FakeSocket.all).toHaveLength(1)

    act(() => endVoiceSession())
    expect(listens.current).toBe(false)
    act(() => beginVoiceSession())
    voiceSessionSocket(STT)
    act(() => endVoiceSession())
    // Computer Use off and on again is no other choice.
    act(() => { setDuplexPicked('acme', false); setDuplexPicked('acme') })
    expect(listens.current).toBe(false)
    // Another choice, or the same one made again, is asked again.
    act(() => setDuplexPicked('acme', true, true)) // the other way to talk is one
    expect(listens.current).toBe(true)
    act(() => { setDuplexPicked(''); setDuplexPicked('acme') })
    expect(listens.current).toBe(true)
    act(() => beginVoiceSession())
    opened.push(voiceSessionSocket(STT))
    expect(FakeSocket.all.slice(1).map(s => s.url)).toEqual([STT, LIVE])
  })

  it.each([
    ['duplex_off', false, LIVE],
    ['duplex_provider_changed', false, LIVE],
    ['duplex_max_duration', true, STT],
  ])('%s is no failure (longest time: %s), and the next conversation opens %s', (code, longest, following) => {
    const off = vi.fn()
    const unsubscribe = onListeningOff(off)
    const { provider, got, closed } = open()
    provider.ready()
    act(() => provider.get({ type: 'error', code }))
    unsubscribe()
    expect(off.mock.calls).toEqual([[longest]])
    expect(got).toEqual([{ type: 'ready' }])
    expect(closed).toHaveBeenCalledTimes(1)
    act(() => beginVoiceSession())
    opened.push(voiceSessionSocket(STT))
    expect(FakeSocket.all.map(s => s.url)).toEqual([LIVE, following])
  })

  it('a sentence of which nothing was heard is read by text-to-speech', async () => {
    const { provider } = open()
    provider.ready()
    const said = sayDuplex('a', 'One.', READING)
    act(() => provider.drop())
    expect(await said).toBe('tts')
  })
})

it.each([
  ['a failure', (p: FakeSocket) => p.get({ type: 'error', code: 'duplex_failed' })],
  ['a withdrawal', (p: FakeSocket) => p.get({ type: 'error', code: 'duplex_off' })],
  ['a connection that breaks', (p: FakeSocket) => p.drop(1006)],
])('%s while the capture stops says once that its last words may be missing, and opens nothing new', (_case, ends) => {
  const { socket, provider, got, closed } = open()
  provider.ready()
  captureStopped(socket)
  provider.get({ type: 'final', text: 'open the' })
  ends(provider)
  expect(got.slice(1)).toEqual([{ type: 'final', text: 'open the' }, { type: 'error', code: 'stt_session_failed' }])
  expect(FakeSocket.all).toHaveLength(1)
  expect(closed).toHaveBeenCalledTimes(1)
})

it('the capture\'s own end is no failure, stop frame or close', () => {
  const { socket, provider, got, closed } = open()
  provider.ready()
  captureStopped(socket)
  provider.drop()
  expect(closed).toHaveBeenCalledTimes(1)
  expect(got).toEqual([{ type: 'ready' }])
  const second = voiceSessionSocket(STT)
  second.close()
  expect(FakeSocket.all.map(s => s.url)).toEqual([LIVE, LIVE])
  expect(duplexLive()).toBe(false)
})

it('gives no sentence to a capture that stopped before the provider was ready, and still tells it', () => {
  const { socket, provider, got } = open()
  captureStopped(socket)
  provider.ready()
  expect(duplexLive()).toBe(false)
  expect(got).toEqual([{ type: 'ready' }])
})
