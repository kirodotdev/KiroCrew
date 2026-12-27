/**
 * Settings > Voice "Only after dictated messages"
 * (`voice_reply.auto_speak_after_dictation`): with it on, auto-speak reads a
 * reply aloud only when the turn it ends holds a message this tab sent from
 * dictation (`noteDictatedSend` at the composer send, matched by the user row's
 * `meta.sendId`). With it off, every reply is spoken as before.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useWebSocket } from '../hooks/useWebSocket'
import { store } from '../store'
import { setActiveSlot, clearSlotState } from '../store/chatSlice'
import { api } from '../api/client'
import { _resetDictationProvenance, noteDictatedSend } from '../chat-core/composer/dictationProvenance'

const voiceConfig = { autoSpeak: true, autoSpeakAfterDictation: true }
// What the next `api.voiceConfig()` answers with; a test swaps it, beforeEach resets it.
const defaultReader = () => Promise.resolve(voiceConfig)
let voiceConfigReader: () => Promise<typeof voiceConfig> = defaultReader

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn(() => voiceConfigReader()),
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

const REPLY = 'Here is the answer to your message.'

describe('auto-speak only after dictated messages', () => {
  let queryClient: QueryClient

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    voiceConfig.autoSpeakAfterDictation = true
    voiceConfig.autoSpeak = true
    voiceConfigReader = defaultReader
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    store.dispatch(setActiveSlot('slot-1'))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    _resetDictationProvenance()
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
    // Let the onopen voiceConfig() promise resolve so both flags are cached.
    await act(async () => {})
    return { hook, ws }
  }

  /** One turn on slot-1: the user's row (as the server echoes it), then the reply. */
  async function turn(ws: MockWebSocket, sendId: string, seq: number) {
    act(() => {
      ws.simulateMessage({ type: 'chat_message', data: { slot: 'slot-1', role: 'user', content: 'a question', ts: `${seq}.0`, meta: { sendId } } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'slot-1', content: REPLY, seq } })
      ws.simulateMessage({ type: 'chat_done', data: { slot: 'slot-1' } })
    })
    await act(async () => {})
  }

  it('speaks the reply to a dictated message and not the reply to a typed one', async () => {
    const { hook, ws } = await mount()
    noteDictatedSend('send-dictated')

    await turn(ws, 'send-dictated', 1)
    expect(api.voiceSynthesize).toHaveBeenCalledTimes(1)
    expect(api.voiceSynthesize).toHaveBeenCalledWith('slot-1', REPLY, expect.objectContaining({ request_id: expect.any(String) }))

    await turn(ws, 'send-typed', 2)
    expect(api.voiceSynthesize).toHaveBeenCalledTimes(1)

    hook.unmount()
  })

  it('speaks both replies while the option is off', async () => {
    voiceConfig.autoSpeakAfterDictation = false
    const { hook, ws } = await mount()
    noteDictatedSend('send-dictated')

    await turn(ws, 'send-dictated', 1)
    await turn(ws, 'send-typed', 2)
    expect(api.voiceSynthesize).toHaveBeenCalledTimes(2)

    hook.unmount()
  })

  it('follows an auto-speak change made elsewhere when the gateway pushes it', async () => {
    voiceConfig.autoSpeakAfterDictation = false
    const { hook, ws } = await mount()
    voiceConfig.autoSpeak = false
    act(() => { ws.simulateMessage({ type: 'refresh', data: { kinds: ['voice'] } }) })
    await act(async () => {})

    await turn(ws, 'send-typed', 1)
    expect(api.voiceSynthesize).not.toHaveBeenCalled()

    voiceConfig.autoSpeak = true
    act(() => { ws.simulateMessage({ type: 'refresh', data: { kinds: ['voice'] } }) })
    await act(async () => {})
    await turn(ws, 'send-typed-2', 2)
    expect(api.voiceSynthesize).toHaveBeenCalledTimes(1)

    hook.unmount()
  })

  it('drops an older voice config read that finishes after a newer one', async () => {
    voiceConfig.autoSpeakAfterDictation = false
    const { hook, ws } = await mount()
    let first!: (c: typeof voiceConfig) => void
    let reads = 0
    voiceConfigReader = () => ++reads === 1
      ? new Promise(r => { first = r })
      : Promise.resolve({ ...voiceConfig, autoSpeak: true })
    act(() => { ws.simulateMessage({ type: 'refresh', data: { kinds: ['voice'] } }) })
    act(() => { ws.simulateMessage({ type: 'refresh', data: { kinds: ['voice'] } }) })
    await act(async () => {})
    await act(async () => { first({ ...voiceConfig, autoSpeak: false }) })

    await turn(ws, 'send-typed', 1)
    expect(api.voiceSynthesize).toHaveBeenCalledTimes(1)

    hook.unmount()
  })
})
