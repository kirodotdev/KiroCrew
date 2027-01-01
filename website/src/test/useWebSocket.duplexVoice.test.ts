/** A registered chat's reply read by a duplex provider: the order, the fall back and the Stop. */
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
import { playedSince } from '../lib/spokenLines'
import type { SaidHow } from '../lib/duplexVoice'

const duplex = vi.hoisted(() => ({ live: true, asked: [] as { id: string; text: string; onSentence: (text: string) => void; onAudio: (wav: string, words?: string) => void; answer: (how: string) => void }[] }))
vi.mock('../lib/duplexVoice', () => ({
  duplexLive: () => duplex.live,
  sayDuplex: (id: string, text: string, reading: { onSentence: (text: string) => void; onAudio: (wav: string, words?: string) => void }) => new Promise<SaidHow>(resolve => {
    duplex.asked.push({ id, text, ...reading, answer: how => resolve(how as SaidHow) })
  }),
  interruptDuplex: () => {
    const open = duplex.asked.at(-1)
    open?.answer('cut')
    return open?.id ?? null
  },
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false, autoSpeakAfterDictation: false }),
    voiceSynthesize: vi.fn().mockResolvedValue({}),
    voiceCancel: vi.fn().mockResolvedValue({}),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

const played = vi.hoisted(() => [] as string[])
const player = vi.hoisted(() => ({ playing: (_on: boolean) => {}, audible: (_tag: string | null) => {} }))
vi.mock('../lib/voicePlayback', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/voicePlayback')>(),
  VoicePcmPlayer: class {
    constructor(playing: (on: boolean) => void, _error: unknown, _paused: unknown, audible: (tag: string | null) => void) { Object.assign(player, { playing, audible }) }
    enqueue(_bytes: ArrayBuffer, tag: string) { played.push(tag); player.playing(true); player.audible(tag) }
    unlock() {}
    stop() { played.push('stopped') }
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

async function frames(...data: object[]) {
  act(() => { for (const frame of data) Socket.last.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) })) })
  await act(async () => {})
}
const settle = (how: SaidHow) => act(async () => { duplex.asked.at(-1)?.answer(how) })
/** What the PCM player has played to its end. */
const ended = () => act(async () => { player.audible(null); player.playing(false) })
const spoken = () => vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])

let end: () => void
let hook: { unmount: () => void }

beforeEach(async () => {
  vi.clearAllMocks()
  duplex.live = true
  duplex.asked = []
  played.length = 0
  vi.stubGlobal('WebSocket', Socket)
  vi.stubGlobal('AudioContext', class {})
  store.dispatch(setActiveSlot('slot-1'))
  end = speakRepliesOf('slot-1', { bySentence: true })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  hook = renderHook(() => useWebSocket(), {
    wrapper: ({ children }: { children: React.ReactNode }) => createElement(Provider, { store }, createElement(QueryClientProvider, { client }, children)),
  })
  act(() => { Socket.last.onopen?.(new Event('open')) })
  await frames(
    { type: 'chat_message', data: { slot: 'slot-1', role: 'user', content: 'a question', ts: '1.0' } },
    { type: 'chat_chunk', data: { slot: 'slot-1', content: 'One is done. Two is not. Three waits. ', seq: 1 } },
  )
  played.length = 0
})

afterEach(() => {
  end()
  hook.unmount()
  vi.unstubAllGlobals()
  store.dispatch(clearSlotState())
  store.dispatch(setActiveSlot(null))
})

it('reads one sentence at a time, and nothing starts before the sentence before it ended, whoever reads it', async () => {
  expect(duplex.asked.map(a => a.text)).toEqual(['One is done.'])
  act(() => duplex.asked[0].onAudio(btoa('wav')))
  await settle('done')
  // The provider may prepare the next one while its own sentence plays.
  expect(duplex.asked.map(a => a.text)).toEqual(['One is done.', 'Two is not.'])
  await settle('tts')
  expect(spoken()).toEqual([])
  await ended()
  expect(spoken()).toEqual(['Two is not.'])
  const { request_id } = vi.mocked(api.voiceSynthesize).mock.calls[0][2] as { request_id: string }
  await frames({ type: 'voice_chunk', data: { slot: 'slot-1', request_id, audio: btoa('wav'), audioMime: 'audio/wav' } })
  await frames({ type: 'voice_complete', data: { slot: 'slot-1', request_id } })
  expect(duplex.asked).toHaveLength(2)
  await ended()
  expect(duplex.asked.at(-1)?.text).toBe('Three waits.')
})

it('goes on in synthesis once the provider is gone and its last sound has ended, and never reads again what was heard in part', async () => {
  act(() => duplex.asked[0].onAudio(btoa('wav')))
  duplex.live = false
  await settle('cut')
  expect(spoken()).toEqual([])
  await ended()
  expect(played).toEqual(['One is done.'])
  expect(spoken()).toEqual(['Two is not.', 'Three waits.'])
})

it('plays the form the gateway cleaned, and synthesizes the reply\'s own text, which is cleaned there', async () => {
  act(() => duplex.asked[0].onSentence('One, is it done?'))
  act(() => duplex.asked[0].onAudio(btoa('wav')))
  expect(played).toEqual(['One, is it done?'])
  await settle('done')
  await ended()
  act(() => duplex.asked[1].onSentence('<!-- keep-visible -->'))
  await settle('tts')
  expect(spoken()).toEqual(['Two is not.'])
})

it('a Stop while a sentence waits for its turn ends the wait and reads nothing', async () => {
  act(() => duplex.asked[0].onAudio(btoa('wav')))
  await settle('done')
  await settle('tts')
  act(() => { window.dispatchEvent(new Event('voice-stop')) })
  await act(async () => {})
  expect(spoken()).toEqual([])
  expect(duplex.asked).toHaveLength(2)
})

it.each([
  ['silences', { silent: true }, 0],
  ['leaves', undefined, 1],
])('the view\'s own switch off %s the dashboard\'s auto-speak', async (_case, view, heard) => {
  end()
  if (view) end = speakRepliesOf('slot-1', view)
  act(() => { window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { autoSpeak: true } })) })
  for (let sentence = 0; sentence < 3; sentence++) await settle('done')
  duplex.asked = []
  await frames({ type: 'chat_chunk', data: { slot: 'slot-1', content: 'Four is new. And ', seq: 2 } })
  await ended()
  expect(duplex.asked.filter(a => a.text === 'Four is new.')).toHaveLength(heard)
})

it('gives the echo rule the words the provider said beside the written ones', () => {
  act(() => duplex.asked[0].onAudio(btoa('wav'), '1 is finished'))
  expect(playedSince()).toEqual(['One is done.', '1 is finished'])
})

it('a Stop clears what plays at once, interrupts the provider and cancels no synthesis for it', async () => {
  const id = duplex.asked[0].id
  act(() => duplex.asked[0].onAudio(btoa('wav')))
  act(() => { window.dispatchEvent(new Event('voice-stop')) })
  expect(played).toEqual(['One is done.', 'stopped'])
  await act(async () => {})
  expect(vi.mocked(api.voiceCancel).mock.calls.map(call => call[1])).not.toContain(id)
  expect(duplex.asked).toHaveLength(1)
  expect(spoken()).toEqual([])
  act(() => duplex.asked[0].onAudio(btoa('late')))
  expect(played).toEqual(['One is done.', 'stopped'])
})
