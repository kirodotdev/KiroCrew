/**
 * A chat a view registered (`speakRepliesOf`, the desktop agent panel's Speak
 * replies) is read aloud sentence by sentence as its reply streams, through the
 * auto-speak path, while Settings > Voice's auto-speak is off. A chat nobody
 * registered stays silent, and a Stop mutes the rest of the reply. A chat
 * registered with the client fallback is read by the webview, sentence after
 * sentence, when the gateway cannot synthesize; a question the webview reads to
 * its end opens the hands-free session's follow-up window, and one it does not
 * read whole opens none.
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
import { _resetSpoken } from '../lib/spokenLines'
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
    desktopAgentAddressed: vi.fn().mockResolvedValue('none'),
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
      return useHandsFreeSession({ voice, textRef: field, setText: v => { field.current = v }, deliver, lastLine: () => '', available: true, onLost: () => {} })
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
    field.current = 'the second one'
    act(() => hook.result.current.onEndpoint())
    await act(async () => {})
    hook.unmount()
    return { sentences, deliver }
  }

  it.each(['frame', 'http'] as const)('a one-sentence question the webview reads to its end, after the gateway\'s %s failure, opens the follow-up window: an answer with no name is taken', async via => {
    const { sentences, deliver } = await answerAfterWebviewReads(['Which file should I open?'], ([only]) => { only.onstart?.(); only.onend?.() }, via)
    expect(sentences.map(u => u.text)).toEqual(['Which file should I open?'])
    expect(deliver).toHaveBeenCalledWith('the second one')
    expect(api.desktopAgentAddressed).not.toHaveBeenCalled()
  })

  it.each(['frame', 'http'] as const)('a question the gateway failed to synthesize, after its %s failure, opens no follow-up window when the webview may not read it', async via => {
    const { sentences, deliver } = await answerAfterWebviewReads(['Which file should I open?'], () => {}, via, false)
    expect(sentences).toEqual([])
    expect(deliver).not.toHaveBeenCalled()
    expect(api.desktopAgentAddressed).toHaveBeenCalled()
  })

  it('a question the webview stops short of its end opens no follow-up window', async () => {
    const { deliver } = await answerAfterWebviewReads(['Which file should I open?'], ([only]) => { only.onstart?.(); only.onerror?.({ error: 'synthesis-failed' }) })
    expect(deliver).not.toHaveBeenCalled()
    expect(api.desktopAgentAddressed).toHaveBeenCalledWith('the second one', 'Which file should I open?', true)
  })

  it('a question whose earlier sentence the webview failed to read opens no follow-up window, though the last played to its end', async () => {
    const { sentences, deliver } = await answerAfterWebviewReads(['I found two files. ', 'Which should I open?'], all => {
      all[0].onerror?.({ error: 'synthesis-failed' })
      all.at(-1)?.onstart?.()
      all.at(-1)?.onend?.()
    })
    expect(sentences.length).toBe(2)
    expect(deliver).not.toHaveBeenCalled()
    expect(api.desktopAgentAddressed).toHaveBeenCalled()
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
