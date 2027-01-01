/**
 * A chat a view registered (`speakRepliesOf`, the desktop agent panel's Speak
 * replies) is read aloud sentence by sentence as its reply streams, through the
 * auto-speak path, while Settings > Voice's auto-speak is off. A chat nobody
 * registered stays silent, and a Stop mutes the rest of the reply. A chat
 * registered with the client fallback is read by the webview, sentence after
 * sentence, when the gateway cannot synthesize; after a question the webview
 * reads to its end, words that repeat it are the person's answer, and after one
 * it does not read whole they are its echo. A reply does not begin while the
 * person is in the middle of a phrase.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement, useState } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store } from '../store'
import { setActiveSlot, clearSlotState } from '../store/chatSlice'
import { api } from '../api/client'
import { speakRepliesOf } from '../lib/autoSpeakSlots'
import { _resetSpoken, setPersonSpeaks } from '../lib/spokenLines'
import type { ComposerVoice } from '../chat-core/composer/useComposerVoice'
import { BARGE_IN_LEVEL } from '../pages/desktop-agent/handsFree'
import { useHandsFreeSession } from '../pages/desktop-agent/useHandsFreeSession'

const voiceConfig = { autoSpeak: false, autoSpeakAfterDictation: false }

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn(() => Promise.resolve(voiceConfig)),
    voiceSynthesize: vi.fn().mockResolvedValue({}),
    voiceCancel: vi.fn().mockResolvedValue({}),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()

  constructor() { WS_INSTANCES.push(this) }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  simulateMessage(data: object) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }
}

const FIRST = 'The first sentence is here. '
const SECOND = 'The second one follows.'

describe('a registered chat is spoken as its reply streams', () => {
  let queryClient: QueryClient
  let ends: Array<() => void>

  beforeEach(() => {
    vi.clearAllMocks()
    // A case may answer the synthesis itself; each starts from the factory's answer.
    vi.mocked(api.voiceSynthesize).mockReset().mockResolvedValue({})
    WS_INSTANCES.length = 0
    ends = []
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    store.dispatch(setActiveSlot('slot-1'))
  })

  afterEach(() => {
    ends.forEach(end => end())
    vi.unstubAllGlobals()
    store.dispatch(clearSlotState())
    store.dispatch(setActiveSlot(null))
  })

  async function mount() {
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, { store },
        createElement(QueryClientProvider, { client: queryClient }, children))
    }
    const hook = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    await act(async () => {})
    return { hook, ws }
  }

  async function frames(ws: MockWebSocket, ...data: object[]) {
    act(() => { for (const frame of data) ws.simulateMessage(frame) })
    await act(async () => {})
  }

  const userTurn = { type: 'chat_message', data: { slot: 'slot-1', role: 'user', content: 'a question', ts: '1.0' } }

  it('speaks each finished sentence before the turn ends', async () => {
    ends.push(speakRepliesOf('slot-1'))
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST, seq: 1 } })
    expect(api.voiceSynthesize).toHaveBeenCalledWith('slot-1', FIRST.trim(), expect.objectContaining({ request_id: expect.any(String) }))
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: SECOND, seq: 2 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])).toEqual([FIRST.trim(), SECOND])
    hook.unmount()
  })

  it('says nothing of a steering note, in pieces or at the end', async () => {
    ends.push(speakRepliesOf('slot-1'))
    const { hook, ws } = await mount()
    const chunks = [FIRST, '\n\n[ST', 'EERING steer-398b321a: I did not repeat', ' the call.\nNo other work', ' was left.]']
    await frames(ws, userTurn)
    for (const [i, content] of chunks.entries()) await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content, seq: i + 1 } })
    await frames(ws, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])).toEqual([FIRST.trim()])
    hook.unmount()
  })

  it('speaks a sentence when it ends, also with a steering note after it, and keeps a literal bracket at the end', async () => {
    const said = () => vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])
    ends.push(speakRepliesOf('slot-1', { bySentence: true }))
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Ready to go on? ', seq: 1 } })
    expect(said()).toEqual(['Ready to go on?'])
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'All is set.\n\n[STEERING steer-1a: I', seq: 2 } })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: ' waited.]\n\nType [STEER', seq: 3 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(said()).toEqual(['Ready to go on?', 'All is set.', 'Type [STEER'])
    hook.unmount()
  })

  it.each([false, true])('does not begin while the person speaks, and a Stop meanwhile leaves it unsaid (stopped: %s)', async stopped => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    let speaks = true
    setPersonSpeaks(() => speaks)
    try {
      ends.push(speakRepliesOf('slot-1'))
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST, seq: 1 } })
      await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
      expect(api.voiceSynthesize).not.toHaveBeenCalled()
      if (stopped) act(() => { window.dispatchEvent(new Event('voice-stop')) })
      speaks = false
      await act(async () => { await vi.advanceTimersByTimeAsync(200) })
      expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])).toEqual(stopped ? [] : [FIRST.trim()])
      hook.unmount()
    } finally {
      setPersonSpeaks(null)
      vi.useRealTimers()
    }
  })

  /** A reply of two sentences whose audio comes only after the person began to speak. */
  async function spokenOver(meanwhile: (audio: (n: number, of: string) => object, done: (n: number) => object) => object[]) {
    const played: string[] = []
    let speaks = false
    setPersonSpeaks(() => speaks)
    vi.stubGlobal('Audio', class { onended: (() => void) | null = null; constructor(public src: string) {} play() { played.push(this.src); setTimeout(() => this.onended?.(), 10); return Promise.resolve() } pause() {} })
    const made = vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => `${(blob as Blob).size}`)
    const freed = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    ends.push(speakRepliesOf('slot-1', { bySentence: true }), () => { setPersonSpeaks(null); made.mockRestore(); freed.mockRestore() })
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST + SECOND, seq: 1 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    const id = (n: number) => vi.mocked(api.voiceSynthesize).mock.calls[n][2]?.request_id
    expect(vi.mocked(api.voiceSynthesize)).toHaveBeenCalledTimes(2)
    speaks = true
    // A chunk is told from another by its length.
    await frames(ws, ...meanwhile(
      (n, of) => ({ type: 'voice_chunk', data: { slot: 'slot-1', request_id: id(n), audio: btoa(of) } }),
      n => ({ type: 'voice_complete', data: { slot: 'slot-1', request_id: id(n) } }),
    ))
    return { played, hook, quiet: () => { speaks = false } }
  }

  it.each(['the end of the phrase', 'the longest wait', 'a Stop'])('audio made while the person began to speak waits, all of it in order, for %s', async until => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      const { played, hook, quiet } = await spokenOver((audio, done) => [audio(0, 'a'), audio(0, 'aa'), done(0), audio(1, 'aaa'), done(1)])
      await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
      expect(played).toEqual([])
      if (until === 'a Stop') act(() => { window.dispatchEvent(new Event('voice-stop')) })
      if (until === 'the longest wait') {
        await act(async () => { await vi.advanceTimersByTimeAsync(4_900) })
        expect(played).toEqual([])
      } else quiet()
      await act(async () => { await vi.advanceTimersByTimeAsync(300) })
      expect(played).toEqual(until === 'a Stop' ? [] : ['1', '2', '3'])
      expect(store.getState().chat.voicePreparing).toBe(false)
      hook.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('the webview, which reads what the gateway cannot, waits for the person too', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    const engine: string[] = []
    let speaks = false
    setPersonSpeaks(() => speaks)
    vi.stubGlobal('speechSynthesis', { speak: (u: { text: string }) => { engine.push(u.text) }, cancel: vi.fn(), pause: vi.fn(), resume: vi.fn(), paused: false })
    vi.stubGlobal('SpeechSynthesisUtterance', class { text: string; rate = 1; onend: unknown = null; onerror: unknown = null; constructor(text: string) { this.text = text } })
    vi.mocked(api.voiceSynthesize).mockImplementation(async (slot, text, opts) => {
      const request_id = opts?.request_id ?? ''
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id, clientFallback: true, text } }))
      speaks = true
      window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot, request_id, code: 'voice_unavailable' } }))
      throw new Error('voice_unavailable')
    })
    try {
      ends.push(speakRepliesOf('slot-1', { clientFallback: true, bySentence: true }))
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST + SECOND, seq: 1 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
      await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
      expect(engine).toEqual([])
      speaks = false
      await act(async () => { await vi.advanceTimersByTimeAsync(200) })
      expect(engine).toEqual([FIRST.trim(), SECOND])
      hook.unmount()
    } finally {
      setPersonSpeaks(null)
      vi.useRealTimers()
    }
  })

  it('a noise that never stops holds a reply back once, not again as its audio comes', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    setPersonSpeaks(() => true)
    const played: string[] = []
    vi.stubGlobal('Audio', class { onended = null; constructor(public src: string) {} play() { played.push(this.src); return Promise.resolve() } pause() {} })
    const made = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:first')
    try {
      ends.push(speakRepliesOf('slot-1'))
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST, seq: 1 } })
      await act(async () => { await vi.advanceTimersByTimeAsync(8_100) })
      const request_id = vi.mocked(api.voiceSynthesize).mock.calls[0][2]?.request_id
      await frames(ws, { type: 'voice_chunk', data: { slot: 'slot-1', request_id, audio: btoa('a') } })
      expect(played).toEqual(['blob:first'])
      hook.unmount()
    } finally {
      made.mockRestore()
      setPersonSpeaks(null)
      vi.useRealTimers()
    }
  })

  it('leaves a chat nobody registered silent', async () => {
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST + SECOND, seq: 1 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(api.voiceSynthesize).not.toHaveBeenCalled()
    hook.unmount()
  })

  it('a Stop mutes the rest of the reply', async () => {
    ends.push(speakRepliesOf('slot-1'))
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST, seq: 1 } })
    act(() => { window.dispatchEvent(new Event('voice-stop')) })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: SECOND, seq: 2 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])).toEqual([FIRST.trim()])
    hook.unmount()
  })

  it('a sentence that may fall back to the webview never joins a waiting request that may not', async () => {
    let release = () => {}
    vi.mocked(api.voiceSynthesize).mockImplementationOnce(() => new Promise(resolve => { release = () => resolve({}) }))
    ends.push(speakRepliesOf('slot-1'))
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'One is here. ', seq: 1 } })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Two is here. ', seq: 2 } })
    ends.push(speakRepliesOf('slot-1', { clientFallback: true }))
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Three is here.', seq: 3 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    await act(async () => { release() })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => [call[1], call[2]?.clientFallback])).toEqual([
      ['One is here.', false],
      ['Two is here.', false],
      ['Three is here.', true],
    ])
    hook.unmount()
  })

  it('a view that hears what plays gets each sentence in its own request; another view\'s sentences join while one synthesizes', async () => {
    const spoken = async (opts: { bySentence?: boolean }) => {
      let release = () => {}
      vi.mocked(api.voiceSynthesize).mockReset().mockImplementationOnce(() => new Promise(resolve => { release = () => resolve({}) })).mockResolvedValue({})
      const end = speakRepliesOf('slot-1', opts)
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'One is here. ', seq: 1 } })
      await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Two is here. ', seq: 2 } })
      await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Three is here.', seq: 3 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
      await act(async () => { release() })
      const texts = vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])
      hook.unmount()
      end()
      store.dispatch(clearSlotState())
      WS_INSTANCES.length = 0
      return texts
    }
    // The desktop agent panel compares what plays with what its microphone
    // hears, so a request never holds a sentence that has not started playing.
    expect(await spoken({ bySentence: true })).toEqual(['One is here.', 'Two is here.', 'Three is here.'])
    expect(await spoken({})).toEqual(['One is here.', 'Two is here.\nThree is here.'])
  })

  it('a view that hears what plays gets one request per sentence when one flush or the turn\'s tail brings several', async () => {
    const spoken = async (opts: { bySentence?: boolean }) => {
      let release = () => {}
      vi.mocked(api.voiceSynthesize).mockReset().mockImplementationOnce(() => new Promise(resolve => { release = () => resolve({}) })).mockResolvedValue({})
      const end = speakRepliesOf('slot-1', opts)
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'I found three windows. Open Safari. ', seq: 1 } })
      await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Then Notes. And Mail? Or both', seq: 2 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
      await act(async () => { release() })
      const texts = vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])
      hook.unmount()
      end()
      store.dispatch(clearSlotState())
      WS_INSTANCES.length = 0
      return texts
    }
    expect(await spoken({ bySentence: true })).toEqual(['I found three windows.', 'Open Safari.', 'Then Notes.', 'And Mail?', 'Or both'])
    expect(await spoken({})).toEqual(['I found three windows. Open Safari.', 'Then Notes. And Mail?\nOr both'])
  })

  it('a view that hears what plays has a list item\'s number spoken with its item, never alone', async () => {
    vi.mocked(api.voiceSynthesize).mockReset().mockResolvedValue({})
    const end = speakRepliesOf('slot-1', { bySentence: true })
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'Here is what a garden is.\n\n1. ', seq: 1 } })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'A garden is a place where plants grow.\n2. People plant it', seq: 2 } })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: ' on purpose.\n3. Water', seq: 3 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])).toEqual([
      'Here is what a garden is.', '1. A garden is a place where plants grow.', '2. People plant it on purpose.', '3. Water',
    ])
    hook.unmount()
    end()
  })

  it('a view that hears what plays never has a flush cut a link, a table or a sentence still arriving', async () => {
    const spoken = async (opts: { bySentence?: boolean }) => {
      vi.mocked(api.voiceSynthesize).mockReset().mockResolvedValue({})
      const end = speakRepliesOf('slot-1', opts)
      const { hook, ws } = await mount()
      await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: 'See https://example.com/a?b=1', seq: 1 } })
      await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: ' for details.\n| Tab | Title |\n', seq: 2 } })
      await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: '| 1 | Notes |\nDone!', seq: 3 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
      const texts = vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[1])
      hook.unmount()
      end()
      store.dispatch(clearSlotState())
      WS_INSTANCES.length = 0
      return texts
    }
    expect(await spoken({ bySentence: true })).toEqual(['See https://example.com/a?b=1 for details.', '| Tab | Title |\n| 1 | Notes |', 'Done!'])
    // Another chat keeps the flush main has: it cuts for speed where it can.
    expect((await spoken({}))[0]).toBe('See https://example.com/a?')
  })

  it('with the client fallback, a gateway that cannot synthesize has the webview read each sentence in turn', async () => {
    // What the webview's engine was asked, in order: a sentence, or a cancel.
    const engine: string[] = []
    vi.stubGlobal('speechSynthesis', { speak: (u: { text: string }) => { engine.push(u.text) }, cancel: () => { engine.push('cancel') }, pause: vi.fn(), resume: vi.fn(), paused: false })
    vi.stubGlobal('SpeechSynthesisUtterance', class { text: string; rate = 1; onend: unknown = null; onerror: unknown = null; constructor(text: string) { this.text = text } })
    vi.mocked(api.voiceSynthesize).mockImplementation(async (slot, text, opts) => {
      const request_id = opts?.request_id ?? ''
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id, clientFallback: opts?.clientFallback ?? false, text } }))
      window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot, request_id, code: 'voice_unavailable' } }))
      throw new Error('voice_unavailable')
    })
    ends.push(speakRepliesOf('slot-1', { clientFallback: true }))
    const { hook, ws } = await mount()
    await frames(ws, userTurn, { type: 'chat_chunk', data: { slot: 'slot-1', content: FIRST, seq: 1 } })
    await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content: SECOND, seq: 2 } }, { type: 'chat_done', data: { slot: 'slot-1' } })
    expect(vi.mocked(api.voiceSynthesize).mock.calls.map(call => call[2]?.clientFallback)).toEqual([true, true])
    expect(engine.slice(engine.indexOf(FIRST.trim()))).toEqual([FIRST.trim(), SECOND])
    hook.unmount()
  })

  /** The reply *chunks* stream in a chat the panel speaks, with the client
   *  *fallback* or not, while a hands-free session listens; the gateway cannot
   *  synthesize, which the gateway says *via* its `voice_error` frame or the
   *  HTTP failure, so with the fallback the webview reads each sentence.
   *  *played* is what the webview's speech does (it starts, ends or fails); the
   *  person then answers with no name. */
  async function answerAfterWebviewReads(chunks: string[], played: (sentences: FakeUtterance[]) => void, via: 'frame' | 'http' = 'http', fallback = true) {
    _resetSpoken()
    const sentences: FakeUtterance[] = []
    vi.stubGlobal('speechSynthesis', { speak: (u: FakeUtterance) => { sentences.push(u) }, cancel: vi.fn(), pause: vi.fn(), resume: vi.fn(), paused: false })
    vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance)
    vi.mocked(api.voiceSynthesize).mockImplementation(async (slot, text, opts) => {
      const request_id = opts?.request_id ?? ''
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id, clientFallback: opts?.clientFallback ?? false, text } }))
      if (via === 'frame') WS_INSTANCES[0].simulateMessage({ type: 'voice_error', data: { slot, request_id, code: 'voice_unavailable' } })
      window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot, request_id, code: 'voice_unavailable' } }))
      throw new Error('voice_unavailable')
    })
    ends.push(speakRepliesOf('slot-1', { clientFallback: fallback }))
    const deliver = vi.fn()
    const field = { current: '' }
    let setLevel: (level: number) => void = () => {}
    function usePanel() {
      useWebSocket()
      const [recording, setRecording] = useState(false)
      const [level, setLevelState] = useState(0)
      setLevel = setLevelState
      const voice = {
        voice: { recording, transcribing: false, level, partial: '', error: null, streamEnabled: true },
        voiceOwned: true,
        editedDuringCapture: false,
        startVoice: () => { setRecording(true); return Promise.resolve() },
        stopVoice: () => setRecording(false),
        cancelVoice: () => setRecording(false),
        disarmForSend: () => setRecording(false),
        cutUtterance: () => true,
        // Only the voice writes this field, each time onto the empty field.
        lastWrite: () => ({ value: field.current, from: '', words: field.current }),
      } as unknown as ComposerVoice
      return useHandsFreeSession({ voice, textRef: field, setText: v => { field.current = v }, deliver, available: true, onLost: () => {} })
    }
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, { store }, createElement(QueryClientProvider, { client: queryClient }, children))
    }
    const hook = renderHook(usePanel, { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    await act(async () => {})
    act(() => hook.result.current.openSession())
    await act(async () => {})
    await frames(ws, userTurn)
    for (const [i, content] of chunks.entries()) await frames(ws, { type: 'chat_chunk', data: { slot: 'slot-1', content, seq: i + 1 } })
    await frames(ws, { type: 'chat_done', data: { slot: 'slot-1' } })
    await act(async () => {})
    act(() => played(sentences))
    act(() => setLevel(BARGE_IN_LEVEL))
    field.current = 'open file'
    act(() => hook.result.current.onEndpoint())
    await act(async () => {})
    hook.unmount()
    return { sentences, deliver }
  }

  it.each(['frame', 'http'] as const)('a one-sentence question the webview reads to its end, after the gateway\'s %s failure, is one a quick answer may repeat', async via => {
    const { sentences, deliver } = await answerAfterWebviewReads(['Which file should I open?'], ([only]) => { only.onstart?.(); only.onend?.() }, via)
    expect(sentences.map(u => u.text)).toEqual(['Which file should I open?'])
    expect(deliver).toHaveBeenCalledWith('open file')
  })

  it.each(['frame', 'http'] as const)('a question the gateway failed to synthesize, after its %s failure, played nothing an answer could be the echo of', async via => {
    const { sentences, deliver } = await answerAfterWebviewReads(['Which file should I open?'], () => {}, via, false)
    expect(sentences).toEqual([])
    expect(deliver).toHaveBeenCalledWith('open file')
  })

  it('after a question the webview stops short of its end, words that repeat it are its echo', async () => {
    const { deliver } = await answerAfterWebviewReads(['Which file should I open?'], ([only]) => { only.onstart?.(); only.onerror?.({ error: 'synthesis-failed' }) })
    expect(deliver).not.toHaveBeenCalled()
  })

  it('after a question whose earlier sentence the webview failed to read, words that repeat it are its echo, though the last played to its end', async () => {
    const { sentences, deliver } = await answerAfterWebviewReads(['I found two files. ', 'Which file should I open?'], all => {
      all[0].onerror?.({ error: 'synthesis-failed' })
      all.at(-1)?.onstart?.()
      all.at(-1)?.onend?.()
    })
    expect(sentences.length).toBe(2)
    expect(deliver).not.toHaveBeenCalled()
  })
})

/** The webview's speech for one sentence, with the handlers the client
 *  fallback sets. */
class FakeUtterance {
  text: string
  rate = 1
  onstart: (() => void) | null = null
  onend: (() => void) | null = null
  onerror: ((event: { error: string }) => void) | null = null
  constructor(text: string) { this.text = text }
}
