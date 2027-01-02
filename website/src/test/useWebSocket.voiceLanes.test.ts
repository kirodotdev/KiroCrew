/** A chat read by the sentence has its next sentence made while the first one still is, and
 *  plays them one after the other: the order, the failures and the Stop. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store } from '../store'
import { clearSlotState, setActiveSlot } from '../store/chatSlice'
import { api } from '../api/client'
import { speakRepliesOf } from '../lib/autoSpeakSlots'
import { _resetSpoken, linesSince, setPersonSpeaks } from '../lib/spokenLines'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false, autoSpeakAfterDictation: false }),
    voiceSynthesize: vi.fn(),
    voiceCancel: vi.fn().mockResolvedValue({}),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

const played = vi.hoisted(() => [] as string[])
vi.mock('../lib/voicePlayback', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/voicePlayback')>(),
  VoicePcmPlayer: class {
    constructor(private playing: (on: boolean) => void, _error: unknown, _paused: unknown, private audible: (tag: string | null) => void) {}
    enqueue(_bytes: ArrayBuffer, tag: string) { played.push(tag); this.playing(true); this.audible(tag) }
    unlock() {}
    stop() {}
    close() {}
    latency() { return null }
  },
}))

class Socket {
  static OPEN = 1
  static last: Socket
  readyState = 1
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor() { Socket.last = this }
}

/** What the gateway was asked to make, with its answer to each. */
let asked: { text: string; id: string; answer: () => void; refuse: () => void }[] = []
const texts = () => asked.map(a => a.text)
const failures: string[] = []
const noteFailure = (event: Event) => { failures.push((event as CustomEvent<{ request_id: string }>).detail.request_id) }

async function frames(...data: object[]) {
  act(() => { for (const frame of data) Socket.last.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) })) })
  await act(async () => {})
}
const frame = (type: string, n: number, more: object = {}) => ({ type, data: { slot: 'slot-1', request_id: asked[n].id, ...more } })
const chunk = (n: number, more: object = {}) => frame('voice_chunk', n, { audio: btoa('wav'), audioMime: 'audio/wav', ...more })
const done = (n: number) => frame('voice_complete', n)
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
let turns = 0
/** A turn of its own whose reply is *content*. */
const reply = (content: string) => frames(
  { type: 'chat_done', data: { slot: 'slot-1' } },
  { type: 'chat_message', data: { slot: 'slot-1', role: 'user', content: 'a question', ts: `${++turns}.0` } },
  { type: 'chat_chunk', data: { slot: 'slot-1', content, seq: turns } },
)

let end: () => void
let hook: { unmount: () => void }

beforeEach(async () => {
  vi.clearAllMocks()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  asked = []
  played.length = failures.length = turns = 0
  _resetSpoken()
  vi.mocked(api.voiceSynthesize).mockImplementation((_slot, text, opts) => new Promise((resolve, reject) => {
    asked.push({ text, id: opts?.request_id ?? '', answer: () => resolve({}), refuse: () => reject(new Error('refused')) })
  }))
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('AudioContext', class {})
  window.addEventListener('voice-error', noteFailure)
  store.dispatch(setActiveSlot('slot-1'))
  end = speakRepliesOf('slot-1', { bySentence: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  hook = renderHook(() => useWebSocket(), {
    wrapper: ({ children }: { children: React.ReactNode }) => createElement(Provider, { store }, createElement(QueryClientProvider, { client }, children)),
  })
  act(() => { Socket.last.onopen?.(new Event('open')) })
  await reply('One is done. Two is not. Three waits. ')
})

afterEach(() => {
  vi.useRealTimers()
  end()
  hook.unmount()
  setPersonSpeaks(null)
  window.removeEventListener('voice-error', noteFailure)
  vi.unstubAllGlobals()
  store.dispatch(clearSlotState())
  store.dispatch(setActiveSlot(null))
})

it('makes the next sentence beside the first after a head start, and never three at once', async () => {
  await wait(499)
  expect(texts()).toEqual(['One is done.'])
  await wait(1)
  expect(texts()).toEqual(['One is done.', 'Two is not.'])
  await wait(60_000)
  expect(asked).toHaveLength(2)
  await act(async () => { asked[0].answer() })
  expect(texts()).toEqual(['One is done.', 'Two is not.', 'Three waits.'])
})

it('asks for no third one while the first still is made, though the second is ready', async () => {
  await reply('Four is a long sentence. Five is short. Six is next. Seven follows. ')
  asked.splice(0, asked.length - 1)
  await wait(500)
  await frames(chunk(1), done(1))
  await act(async () => { asked[1].answer() })
  await wait(60_000)
  expect(texts()).toEqual(['Four is a long sentence.', 'Five is short.', 'Six is next.'])
  await act(async () => { asked[0].answer() })
  expect(texts()).toEqual(['Four is a long sentence.', 'Five is short.', 'Six is next.', 'Seven follows.'])
})

it('asks for the next one at once when the first is ready before the head start is over', async () => {
  await act(async () => { asked[0].answer() })
  expect(texts()).toEqual(['One is done.', 'Two is not.'])
})

it('asks for one at a time in a chat that is not read by the sentence', async () => {
  end()
  end = speakRepliesOf('slot-1')
  asked = []
  await reply('Four is new. ')
  await frames({ type: 'chat_chunk', data: { slot: 'slot-1', content: 'Five follows. ', seq: 3 } })
  await wait(60_000)
  expect(texts()).toEqual(['Four is new.'])
  await act(async () => { asked[0].answer() })
  expect(texts()).toEqual(['Four is new.', 'Five follows.'])
})

it('plays them in the order of the reply, each whole and with its words, whichever is ready first', async () => {
  await wait(500)
  await frames(chunk(1, { sentence: 'Two is not.', words: 'two is naught' }), chunk(1, { sentence: 'Two, its end.' }), done(1))
  await act(async () => { asked[1].answer() })
  expect(played).toEqual([])
  await frames(chunk(0), done(0))
  expect(played).toEqual(['One is done.', 'Two is not.', 'Two, its end.'])
  expect(linesSince(0).map(line => line.said)).toEqual(['One is done.', 'two is naught', 'Two, its end.'])
  await act(async () => { asked[0].answer() })
  await frames(chunk(2), done(2))
  expect(played.at(-1)).toBe('Three waits.')
  expect(store.getState().chat.voicePreparing).toBe(false)
})

it('holds the next sentence behind the first one while the person speaks', async () => {
  let speaks = false
  setPersonSpeaks(() => speaks)
  await wait(500)
  speaks = true
  await frames(chunk(1), done(1), chunk(0), done(0))
  await wait(3_000)
  expect(played).toEqual([])
  speaks = false
  await wait(300)
  expect(played).toEqual(['One is done.', 'Two is not.'])
})

it('a Stop ends both, and the next reply does not wait for what the gateway still has of them', async () => {
  await wait(500)
  await frames(chunk(1), done(1))
  act(() => { window.dispatchEvent(new Event('voice-stop')) })
  expect(vi.mocked(api.voiceCancel).mock.calls.map(call => call[1])).toEqual(expect.arrayContaining([asked[0].id, asked[1].id]))
  await frames(chunk(0), done(0))
  await wait(60_000)
  expect(asked).toHaveLength(2)
  const [first, second] = asked.splice(0)
  await reply('Four is new. Five follows. ')
  await wait(500)
  await frames(chunk(1), done(1), chunk(0), done(0))
  await act(async () => { first.refuse(); second.refuse() })
  expect(played).toEqual(['Four is new.', 'Five follows.'])
  expect(failures).toEqual([])
})

it.each(['the frame', 'the answer', 'the event'])('a sentence that fails is told in its turn, and the one after it is read (%s)', async how => {
  const fail = async (n: number) => {
    if (how === 'the frame') await frames(frame('voice_error', n, { code: 'voice_synthesis_failed' }))
    if (how === 'the answer') await act(async () => { asked[n].refuse() })
    if (how === 'the event') act(() => { window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot: 'slot-1', request_id: asked[n].id, code: 'voice_synthesis_failed' } })) })
  }
  await wait(500)
  await fail(1)
  expect(failures).toEqual([])
  await frames(chunk(0), done(0))
  expect(failures).toEqual([asked[1].id])
  await act(async () => { asked[0].answer(); asked[1].answer() })
  await reply('Four is new. Five follows. ')
  asked.splice(0, asked.length - 1)
  await wait(500)
  await frames(chunk(1), done(1))
  await fail(0)
  expect(failures.at(-1)).toBe(asked[0].id)
  await act(async () => {})
  expect(played).toEqual(['One is done.', 'Five follows.'])
})
