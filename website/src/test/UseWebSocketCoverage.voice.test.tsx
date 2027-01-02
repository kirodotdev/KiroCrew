/**
 * Behavioural coverage for the multiplexed dashboard socket: the frame router's
 * voice arms -- the playback queue, the preparing state, interruption, and
 * auto-speak. The frame-router setup repeats
 * UseWebSocketCoverage.test.tsx's (keep the copies identical); the fakes are in
 * UseWebSocketCoverageTestUtils.tsx.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { api } from '../api/client'
import { store as globalStore } from '../store'
import chatReducer, { setActiveSlot, clearMessages, sseChatMessage, setVoicePreparing } from '../store/chatSlice'
import { recentErrors } from '../utils/errorReport'
import { ACTIVE, BACKGROUND, WS_INSTANCES, MockWebSocket, MockAudio, mirrorVoiceFlagsToSingleton } from './UseWebSocketCoverageTestUtils'
import { _resetSpoken, linesSince, noteAudible, noteReplyComplete, noteSpoken, noteVoiceIdle, onReplyPlayed, playedSince } from '../lib/spokenLines'

/** Whether a reply was handed to speech: then playing to its end is told. */
function replyNoted(): boolean {
  const played = vi.fn()
  const end = onReplyPlayed(played)
  noteAudible('its line')
  noteReplyComplete()
  noteVoiceIdle()
  end()
  return played.mock.calls.length === 1
}

/** A loudspeaker 750 ms behind the page; returns the PCM sources made for it. */
function stubLateLoudspeaker() {
  const sources: { onended: (() => void) | null }[] = []
  vi.stubGlobal('AudioContext', class {
    state = 'running'
    currentTime = 0
    baseLatency = 0.25
    outputLatency = 0.5
    destination = {}
    decodeAudioData = vi.fn().mockResolvedValue({ duration: 0.2 })
    close = vi.fn().mockResolvedValue(undefined)
    createBufferSource() {
      const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null }
      sources.push(source)
      return source
    }
  })
  return sources
}

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error { status = 500 },
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    answerQuestion: vi.fn().mockResolvedValue({ ok: true }),
    voiceSynthesize: vi.fn().mockResolvedValue({ ok: true }),
    voiceCancel: vi.fn().mockResolvedValue({ ok: true }),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
  },
}))

describe('useWebSocket frame router', () => {
  let testStore: ReturnType<typeof createTestStore>
  let rafCbs: FrameRequestCallback[]
  let originalCreateObjectUrl: typeof URL.createObjectURL
  let originalRevokeObjectUrl: typeof URL.revokeObjectURL

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    MockAudio.instances.length = 0
    MockAudio.playResult = () => Promise.resolve()
    rafCbs = []
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: ACTIVE },
    })
    // The production tree dispatches and reads through the same singleton
    // store. This harness intentionally dispatches through a Provider test
    // store, so mirror only production-marked coordinator rows into the
    // singleton read side; unmarked runner rows remain explicit per test.
    const mirroredCoordinatorRows = new Set<string>()
    testStore.subscribe(() => {
      const state = testStore.getState().chat
      const bySlot: Array<[string | null, typeof state.messages]> = [
        [state.activeSlot, state.messages],
        ...Object.entries(state.slotMessages),
      ]
      for (const [slot, messages] of bySlot) {
        if (!slot) continue
        for (const message of messages ?? []) {
          const id = message.meta?.approval_id
          if (message.role !== 'permission'
            || message.meta?.registry !== 'coordinator'
            || typeof id !== 'string') continue
          const key = `${slot}\u0000${id}\u0000${message.ts ?? ''}`
          if (mirroredCoordinatorRows.has(key)) continue
          mirroredCoordinatorRows.add(key)
          globalStore.dispatch(sseChatMessage({
            slot,
            role: message.role,
            content: message.content,
            ts: message.ts,
            cls: message.cls,
            meta: message.meta,
          }))
        }
      }
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafCbs.push(cb); return rafCbs.length })
    originalCreateObjectUrl = URL.createObjectURL
    originalRevokeObjectUrl = URL.revokeObjectURL
    let blobSeq = 0
    URL.createObjectURL = vi.fn(() => `blob:voice-${++blobSeq}`)
    URL.revokeObjectURL = vi.fn()
    // Read paths resolve against the singleton store, not the Provider store.
    globalStore.dispatch(setActiveSlot(ACTIVE))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    URL.createObjectURL = originalCreateObjectUrl
    URL.revokeObjectURL = originalRevokeObjectUrl
    globalStore.dispatch(clearMessages())
    globalStore.dispatch(setActiveSlot(null))
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children))
  }

  function mount() {
    const hook = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => {
      ws.simulateOpen()
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot: ACTIVE, request_id: 'test-voice' } }))
    })
    return { ...hook, ws }
  }

  const chat = () => testStore.getState().chat

  it('queues, plays and drains voice chunks for the viewed slot', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    const audio = () => (URL.createObjectURL as ReturnType<typeof vi.fn>).mock.calls.length

    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('first') } })
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('second') } })
    })
    expect(audio()).toBe(2)
    expect(chat().voicePlaying).toBe(true)
    // Only the head plays; the tail waits for `onended`.
    expect(MockAudio.instances).toHaveLength(1)

    act(() => { MockAudio.instances[0].onended?.() })
    expect(MockAudio.instances).toHaveLength(2)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-1')

    // Draining the last chunk stops the playing indicator.
    act(() => { MockAudio.instances[1].onended?.() })
    expect(chat().voicePlaying).toBe(false)
  })

  it('marks the viewed slot as preparing until its first voice chunk arrives', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    expect(chat().voicePreparing).toBe(true)
    expect(chat().voicePlaying).toBe(false)

    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('first') } })
    })
    expect(chat().voicePreparing).toBe(false)
    expect(chat().voicePlaying).toBe(true)
  })

  describe('pause and resume', () => {
    let stopMirroring: () => void
    beforeEach(() => { stopMirroring = mirrorVoiceFlagsToSingleton(testStore) })
    afterEach(() => { stopMirroring() })

    const pause = () => act(() => { window.dispatchEvent(new Event('voice-pause')) })
    const resume = () => act(() => { window.dispatchEvent(new Event('voice-resume')) })
    const stop = () => act(() => { window.dispatchEvent(new Event('voice-stop')) })
    const sendChunk = (ws: ReturnType<typeof mount>['ws'], text: string) => act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa(text) } })
    })

    it('pauses the playing audio element and resumes the same element', async () => {
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      await sendChunk(ws, 'first')
      const audio = MockAudio.instances[0]
      expect(audio.play).toHaveBeenCalledOnce()

      pause()
      expect(chat().voicePaused).toBe(true)
      expect(audio.pause).toHaveBeenCalledOnce()

      resume()
      expect(chat().voicePaused).toBe(false)
      expect(audio.play).toHaveBeenCalledTimes(2)
      expect(MockAudio.instances).toHaveLength(1)
    })

    it('ignores a pause or resume when nothing is being read', () => {
      mount()
      act(() => { testStore.dispatch(setVoicePreparing(false)) })
      pause()
      expect(chat().voicePaused).toBe(false)
      resume()
      expect(chat().voicePaused).toBe(false)
    })

    it('holds the next queued chunk when the audio ends while paused, and plays it on resume', async () => {
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      await sendChunk(ws, 'first')
      await sendChunk(ws, 'second')
      expect(MockAudio.instances).toHaveLength(1)

      pause()
      act(() => { MockAudio.instances[0].onended?.() })
      expect(MockAudio.instances).toHaveLength(1)
      expect(chat().voicePlaying).toBe(true)
      expect(chat().voicePaused).toBe(true)

      resume()
      expect(MockAudio.instances).toHaveLength(2)
      expect(MockAudio.instances[1].play).toHaveBeenCalledOnce()
    })

    it('queues a chunk that arrives while paused and plays it only on resume', async () => {
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      expect(chat().voicePreparing).toBe(true)
      pause()
      expect(chat().voicePaused).toBe(true)

      await sendChunk(ws, 'arrives while paused')
      expect(MockAudio.instances).toHaveLength(0)
      expect(chat().voicePlaying).toBe(true)
      expect(chat().voicePaused).toBe(true)

      resume()
      expect(MockAudio.instances).toHaveLength(1)
      expect(MockAudio.instances[0].play).toHaveBeenCalledOnce()
    })

    it('does not report a failure when pausing interrupts a play() that was still starting', async () => {
      let rejectPlayback!: (reason: Error) => void
      MockAudio.playResult = () => new Promise((_, reject) => { rejectPlayback = reject })
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      const errors = vi.fn()
      window.addEventListener('voice-error', errors)
      try {
        await sendChunk(ws, 'first')
        pause()
        await act(async () => { rejectPlayback(new DOMException('interrupted by pause()', 'AbortError')) })
        expect(errors).not.toHaveBeenCalled()
        expect(chat().voicePlaying).toBe(true)
        expect(chat().voicePaused).toBe(true)
        expect(api.voiceCancel).not.toHaveBeenCalled()
      } finally {
        window.removeEventListener('voice-error', errors)
      }
    })

    it('ignores a stale AbortError that arrives after pause and resume start a new play attempt', async () => {
      let rejectFirstPlayback!: (reason: Error) => void
      let attempt = 0
      MockAudio.playResult = () => {
        attempt++
        return attempt === 1
          ? new Promise((_, reject) => { rejectFirstPlayback = reject })
          : Promise.resolve()
      }
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      const errors = vi.fn()
      window.addEventListener('voice-error', errors)
      try {
        await sendChunk(ws, 'first')
        const audio = MockAudio.instances[0]
        pause()
        resume()
        expect(audio.play).toHaveBeenCalledTimes(2)

        await act(async () => {
          rejectFirstPlayback(new DOMException('interrupted by pause()', 'AbortError'))
        })
        expect(errors).not.toHaveBeenCalled()
        expect(chat().voicePlaying).toBe(true)
        expect(chat().voicePaused).toBe(false)
        expect(api.voiceCancel).not.toHaveBeenCalled()
        expect(audio.pause).toHaveBeenCalledOnce()
      } finally {
        window.removeEventListener('voice-error', errors)
      }
    })

    it('reports a NotAllowedError from the current play attempt and stops playback', async () => {
      let rejectPlayback!: (reason: Error) => void
      MockAudio.playResult = () => new Promise((_, reject) => { rejectPlayback = reject })
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      const errors = vi.fn()
      window.addEventListener('voice-error', errors)
      try {
        await sendChunk(ws, 'first')
        await act(async () => {
          rejectPlayback(new DOMException('autoplay blocked', 'NotAllowedError'))
        })
        expect(errors).toHaveBeenCalledOnce()
        expect((errors.mock.calls[0][0] as CustomEvent).detail.code).toBe('voice_playback_blocked')
        expect(chat().voicePlaying).toBe(false)
        expect(api.voiceCancel).toHaveBeenCalledWith(ACTIVE, 'test-voice')
      } finally {
        window.removeEventListener('voice-error', errors)
      }
    })

    it('clears the paused state on stop and lets the next reading start', async () => {
      vi.stubGlobal('Audio', MockAudio)
      const { ws } = mount()
      await sendChunk(ws, 'first')
      pause()
      expect(chat().voicePaused).toBe(true)

      stop()
      expect(chat().voicePaused).toBe(false)
      expect(chat().voicePlaying).toBe(false)
      expect(MockAudio.instances[0].pause).toHaveBeenCalled()

      act(() => {
        window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot: ACTIVE, request_id: 'next' } }))
      })
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'next', slot: ACTIVE, audio: btoa('next') } })
      })
      expect(MockAudio.instances).toHaveLength(2)
      expect(MockAudio.instances[1].play).toHaveBeenCalledOnce()
    })

    it('keeps PCM audio that arrives while paused silent until resume', async () => {
      const contexts: { state: string; suspend: ReturnType<typeof vi.fn>; resume: ReturnType<typeof vi.fn>; sources: { start: ReturnType<typeof vi.fn> }[] }[] = []
      class FakeContext {
        state = 'running'
        currentTime = 0
        destination = {}
        sources: { start: ReturnType<typeof vi.fn> }[] = []
        decodeAudioData = vi.fn().mockResolvedValue({ duration: 0.2 })
        suspend = vi.fn(() => { this.state = 'suspended'; return Promise.resolve() })
        resume = vi.fn(() => { this.state = 'running'; return Promise.resolve() })
        close = vi.fn().mockResolvedValue(undefined)
        createBufferSource() {
          const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null }
          this.sources.push(source)
          return source
        }
        constructor() { contexts.push(this) }
      }
      vi.stubGlobal('AudioContext', FakeContext)
      const { ws } = mount()
      pause()
      expect(contexts[0].suspend).toHaveBeenCalledOnce()

      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('wav'), audioMime: 'audio/wav' } })
      })
      await vi.waitFor(() => expect(contexts[0].sources).toHaveLength(1))
      expect(contexts[0].state).toBe('suspended')
      expect(contexts[0].resume).not.toHaveBeenCalled()
      expect(chat().voicePaused).toBe(true)

      resume()
      expect(contexts[0].resume).toHaveBeenCalledOnce()
      expect(contexts[0].state).toBe('running')
    })

    it('clears the paused state when the request fails while preparing', () => {
      const { ws } = mount()
      pause()
      expect(chat().voicePaused).toBe(true)
      act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'test-voice', code: 'voice_synthesis_failed' } }) })
      expect(chat().voicePreparing).toBe(false)
      expect(chat().voicePaused).toBe(false)
    })
  })

  it('ends preparing when synthesis errors, fails over HTTP or is stopped, and ignores a background slot', () => {
    const { ws } = mount()
    const start = (slot: string, request_id: string) => {
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot, request_id } }))
    }

    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'test-voice', code: 'voice_unavailable' } }) })
    expect(chat().voicePreparing).toBe(false)

    act(() => { start(ACTIVE, 'http') })
    expect(chat().voicePreparing).toBe(true)
    act(() => {
      window.dispatchEvent(new CustomEvent('voice-synthesis-failed', { detail: { slot: ACTIVE, request_id: 'http', code: 'voice_unavailable' } }))
    })
    expect(chat().voicePreparing).toBe(false)

    act(() => { start(ACTIVE, 'stopped') })
    expect(chat().voicePreparing).toBe(true)
    act(() => { window.dispatchEvent(new Event('voice-stop')) })
    expect(chat().voicePreparing).toBe(false)

    act(() => { start(BACKGROUND, 'other') })
    expect(chat().voicePreparing).toBe(false)
  })

  it('ends preparing when the user switches chats, so a late chunk for the old chat cannot strand it', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    expect(chat().voicePreparing).toBe(true)

    act(() => { globalStore.dispatch(setActiveSlot(BACKGROUND)) })
    expect(chat().voicePreparing).toBe(false)

    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('late') } })
      ws.simulateMessage({ type: 'voice_complete', data: { request_id: 'test-voice', slot: ACTIVE } })
    })
    expect(chat().voicePreparing).toBe(false)
    expect(chat().voicePlaying).toBe(false)
  })

  it('uses the WAV MIME type supplied with a local voice chunk', async () => {
    const blobs: Blob[] = []
    URL.createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob)
      return 'blob:voice-wav'
    })
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()

    await act(async () => {
      ws.simulateMessage({
        type: 'voice_chunk',
        data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('wav'), audioMime: 'audio/wav' },
      })
    })

    expect(blobs).toHaveLength(1)
    expect(blobs[0].type).toBe('audio/wav')
  })

  it.each(['media-error', 'autoplay-blocked'])('cancels the entire voice queue after %s', async failure => {
    let rejectPlayback!: (reason: Error) => void
    MockAudio.playResult = () => new Promise((_, reject) => { rejectPlayback = reject })
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    const errors = vi.fn()
    window.addEventListener('voice-error', errors)
    try {
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('a') } })
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('b') } })
      })
      await act(async () => {
        if (failure === 'media-error') MockAudio.instances[0].onerror?.()
        else rejectPlayback(new DOMException('autoplay blocked', 'NotAllowedError'))
      })
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('late') } })
      })
      expect(errors).toHaveBeenCalledOnce()
      expect((errors.mock.calls[0][0] as CustomEvent).detail.code).toBe(
        failure === 'media-error' ? 'voice_playback_failed' : 'voice_playback_blocked',
      )
      expect(MockAudio.instances).toHaveLength(1)
      expect(MockAudio.instances[0].pause).toHaveBeenCalledOnce()
      expect(api.voiceCancel).toHaveBeenCalledWith(ACTIVE, 'test-voice')
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-1')
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-2')
      expect(chat().voicePlaying).toBe(false)
    } finally {
      window.removeEventListener('voice-error', errors)
    }
  })

  it('drops voice audio for a background slot and a malformed payload', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: BACKGROUND, audio: btoa('x') } })
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: 'not-base64-@@@' } })
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE } })
    })
    expect(MockAudio.instances).toHaveLength(0)
    expect(chat().voicePlaying).toBe(false)
  })

  it('stores the stitched replay audio from voice_complete', () => {
    const { ws } = mount()
    act(() => { ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice', audio: 'BASE64MP3' } }) })
    expect(chat().voiceAudio).toBe('BASE64MP3')

    act(() => { ws.simulateMessage({ type: 'voice_complete', data: {} }) })
    expect(chat().voiceAudio).toBe('BASE64MP3')
  })

  it('journals an asynchronous synthesis failure with no ChatPage listener mounted', () => {
    const { ws } = mount()
    const before = recentErrors().map(report => report.id)
    act(() => {
      ws.simulateMessage({ type: 'voice_error', data: {
        slot: ACTIVE, request_id: 'test-voice', code: 'voice_synthesis_failed',
      } })
      // A repeated terminal frame belongs to the already-consumed request.
      ws.simulateMessage({ type: 'voice_error', data: {
        slot: ACTIVE, request_id: 'test-voice', code: 'voice_synthesis_failed',
      } })
    })
    const added = recentErrors().filter(report => !before.includes(report.id))
    expect(added).toHaveLength(1)
    expect(added[0]).toMatchObject({
      source: 'system', code: 'voice_synthesis_failed', endpoint: '/api/voice/synthesize',
    })
  })

  it('interrupts playback and empties the queue on a voice-stop event', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('a') } })
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('b') } })
    })
    expect(chat().voicePlaying).toBe(true)

    act(() => { window.dispatchEvent(new Event('voice-stop')) })
    expect(MockAudio.instances[0].pause).toHaveBeenCalled()
    expect(chat().voicePlaying).toBe(false)
    // The un-played tail url was released, not leaked.
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-2')

    // Muted afterwards: a further chunk is ignored.
    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('c') } })
    })
    expect(chat().voicePlaying).toBe(false)
  })

  it('interrupts playback when the user speaks over the agent', async () => {
    vi.stubGlobal('Audio', MockAudio)
    const { ws } = mount()
    await act(async () => {
      ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'test-voice', slot: ACTIVE, audio: btoa('a') } })
    })
    expect(chat().voicePlaying).toBe(true)

    act(() => {
      ws.simulateMessage({ type: 'chat_message', data: { slot: ACTIVE, role: 'user', content: 'stop', ts: '9' } })
    })
    expect(chat().voicePlaying).toBe(false)
  })

  it('speaks completed sentences once per flush when auto-speak is on', async () => {
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })
    // The auto-speak reader looks at the SINGLETON store's streaming message.
    act(() => {
      globalStore.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'chunk', content: 'This sentence is long enough. ', batched: true,
      }))
    })

    await act(async () => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: 'This sentence is long enough. ', seq: 1 } })
    })
    await act(async () => { rafCbs[0](0) })

    expect(api.voiceSynthesize).toHaveBeenCalledWith(ACTIVE, 'This sentence is long enough.', expect.objectContaining({ request_id: expect.any(String) }))
  })

  it('notes that a reply is read aloud', async () => {
    _resetSpoken()
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })
    act(() => {
      globalStore.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'chunk', content: 'This sentence is long enough. ', batched: true,
      }))
    })
    await act(async () => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: 'This sentence is long enough. ', seq: 1 } })
    })
    await act(async () => { rafCbs[0](0) })

    expect(replyNoted()).toBe(true)
  })

  it('notes a manual Read aloud it did not request itself', () => {
    _resetSpoken()
    mount()
    act(() => {
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', {
        detail: { slot: ACTIVE, request_id: 'manual-read', text: 'The whole reply, read on request.' },
      }))
    })
    expect(replyNoted()).toBe(true)
  })

  describe('what plays, apart from the lines queued after it', () => {
    const read = 'The whole reply, read on request.'
    /** A message read aloud, with nine lines handed to speech after it. */
    function readWithQueue() {
      _resetSpoken()
      const { ws } = mount()
      act(() => {
        window.dispatchEvent(new CustomEvent('voice-synthesis-start', {
          detail: { slot: ACTIVE, request_id: 'manual-read', text: read },
        }))
      })
      for (let i = 1; i <= 9; i++) noteSpoken(`Queued line ${i}.`)
      // Nothing of it plays yet, and its line has left the queued window.
      expect(playedSince(Infinity)).not.toContain(read)
      return ws
    }

    it('notes the request whose audio element plays until it ends', async () => {
      vi.stubGlobal('Audio', MockAudio)
      const ws = readWithQueue()
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read') } })
      })
      expect(playedSince(Infinity)).toContain(read)
      act(() => { MockAudio.instances[0].onended?.() })
      expect(playedSince(Infinity)).not.toContain(read)
    })

    it('notes the request whose PCM chunk plays until a stop', async () => {
      const sources: unknown[] = []
      class FakeContext {
        state = 'running'
        currentTime = 0
        destination = {}
        decodeAudioData = vi.fn().mockResolvedValue({ duration: 0.2 })
        close = vi.fn().mockResolvedValue(undefined)
        createBufferSource() {
          const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null }
          sources.push(source)
          return source
        }
      }
      vi.stubGlobal('AudioContext', FakeContext)
      const ws = readWithQueue()
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('wav'), audioMime: 'audio/wav' } })
      })
      await vi.waitFor(() => expect(sources).toHaveLength(1))
      expect(playedSince(Infinity)).toContain(read)
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      expect(playedSince(Infinity)).not.toContain(read)
    })

    it.each([['audio element', undefined], ['PCM', 'audio/wav']])('notes what the %s chunk says it voiced, not the request\'s markup', async (_path, audioMime) => {
      const sources: unknown[] = []
      vi.stubGlobal('Audio', MockAudio)
      vi.stubGlobal('AudioContext', class {
        state = 'running'
        currentTime = 0
        destination = {}
        decodeAudioData = vi.fn().mockResolvedValue({ duration: 0.2 })
        close = vi.fn().mockResolvedValue(undefined)
        createBufferSource() {
          const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null }
          sources.push(source)
          return source
        }
      })
      const ws = readWithQueue()
      const voiced = 'The whole reply, code block, read on request.'
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read'), audioMime, sentence: voiced, words: 'As the voice says it.' } })
      })
      if (audioMime) await vi.waitFor(() => expect(sources).toHaveLength(1))
      expect(playedSince(Infinity)).toContain(voiced)
      expect(playedSince(Infinity)).not.toContain(read)
      expect(linesSince(Infinity)).toMatchObject([{ said: 'As the voice says it.' }])
    })

    // An element can have waited for the loudspeaker when it ends, so its line is over then, and surely only later.
    it.each([
      ['audio element', undefined, 'ends', 0], ['audio element', undefined, 'is stopped', 750], ['PCM', 'audio/wav', 'ends', 750], ['PCM', 'audio/wav', 'is stopped', 750],
    ])('notes the line of the %s chunk (%s) as the loudspeaker plays it, 750 ms late: when it %s, %i ms after', async (_path, audioMime, how, after) => {
      vi.useFakeTimers({ toFake: ['Date'] })
      try {
        vi.stubGlobal('Audio', MockAudio)
        const sources = stubLateLoudspeaker()
        const ws = readWithQueue()
        const began = Date.now()
        await act(async () => {
          ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read'), audioMime } })
        })
        if (audioMime) await vi.waitFor(() => expect(sources).toHaveLength(1))
        const now = Date.now()
        act(() => { if (how === 'ends') (audioMime ? sources : MockAudio.instances)[0].onended?.(); else window.dispatchEvent(new Event('voice-stop')) })
        expect(linesSince(0, began + 749)).toEqual([])
        expect(linesSince(now + after)).toMatchObject([{ said: read, over: now + 750 }])
        expect(linesSince(now + after + 1)).toEqual([])
      } finally {
        vi.useRealTimers()
      }
    })

    it('ends the line of an audio element when the next element begins', async () => {
      vi.useFakeTimers({ toFake: ['Date'] })
      try {
        vi.stubGlobal('Audio', MockAudio)
        vi.stubGlobal('AudioContext', class { state = 'running'; outputLatency = 0.75; close = vi.fn().mockResolvedValue(undefined) })
        const ws = readWithQueue()
        for (const sentence of ['The whole reply.', 'Read on request.']) {
          await act(async () => {
            ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read'), sentence } })
          })
        }
        const now = Date.now()
        act(() => { MockAudio.instances[0].onended?.() })
        expect(linesSince(now)).toMatchObject([{ said: 'The whole reply.', over: now + 750 }, { said: 'Read on request.', from: now + 750 }])
        expect(linesSince(now + 1)).toHaveLength(1)
      } finally {
        vi.useRealTimers()
      }
    })
  })

  describe('a reply that played to its end', () => {
    // Speak replies is off again after a case that kept it on.
    afterEach(() => { vi.mocked(api.voiceConfig).mockResolvedValue({ autoSpeak: false }) })

    /** A finished turn read aloud: its tail goes to synthesis, the mount's own
     *  request settles, and the tail's audio arrives and plays. */
    async function speakTurn(content: string, audioMime?: string) {
      _resetSpoken()
      vi.stubGlobal('Audio', MockAudio)
      ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
      const played = vi.fn()
      const off = onReplyPlayed(played)
      const { ws } = mount()
      await act(async () => { await Promise.resolve() })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content, ts: '1' })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      const call = (api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)
      const requestId = (call?.[2] as { request_id: string }).request_id
      await act(async () => {
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice' } })
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: requestId, slot: ACTIVE, audio: btoa('tail'), audioMime } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: requestId } })
      })
      await vi.waitFor(() => expect(chat().voicePlaying).toBe(true))
      return { played, off }
    }

    it('is told once its last audio ends, with its last line', async () => {
      const { played, off } = await speakTurn('Which file should I open?')
      expect(played).not.toHaveBeenCalled()
      act(() => { MockAudio.instances[0].onended?.() })
      expect(played).toHaveBeenCalledTimes(1)
      expect(played.mock.calls[0][0]).toMatchObject({ last: 'Which file should I open?' })
      off()
    })

    // An answer can begin as soon as an element ends, which can have waited for the loudspeaker.
    it.each([['audio element', undefined, 0], ['PCM chunk', 'audio/wav', 750]])('is told that it ended, in a loudspeaker 750 ms late, when the %s (%s) did, and %i ms after', async (_path, audioMime, after) => {
      vi.useFakeTimers({ toFake: ['Date'] })
      try {
        const sources = stubLateLoudspeaker()
        const { played, off } = await speakTurn('Notes or Mail?', audioMime)
        const now = Date.now()
        act(() => { (audioMime ? sources : MockAudio.instances)[0].onended?.() })
        expect(played.mock.calls).toEqual([[{ last: 'Notes or Mail?', at: now + after }]])
        off()
      } finally {
        vi.useRealTimers()
      }
    })

    it('is told it ended when its audio stopped, though the turn ends long after', async () => {
      vi.useFakeTimers({ toFake: ['Date'] })
      try {
        vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
        _resetSpoken()
        vi.stubGlobal('Audio', MockAudio)
        ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
        const played = vi.fn()
        const off = onReplyPlayed(played)
        const { ws } = mount()
        await act(async () => { await Promise.resolve() })
        const question = 'Which file should I open? '
        act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: question, batched: true })) })
        await act(async () => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: question, seq: 1 } }) })
        await act(async () => { rafCbs[0](0) })
        await act(async () => { ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice' } }) })
        await playNewest(ws)
        const stopped = Date.now()
        expect(played).not.toHaveBeenCalled()
        vi.setSystemTime(stopped + 20_000)
        await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
        expect(played).toHaveBeenCalledTimes(1)
        expect(played.mock.calls[0][0]).toEqual({ last: 'Which file should I open?', at: stopped })
        off()
      } finally {
        vi.useRealTimers()
      }
    })

    it('is not told when a stop cut short a reply on the PCM path, whose stop reports the end of playing', async () => {
      _resetSpoken()
      const contexts: { sources: { start: ReturnType<typeof vi.fn> }[] }[] = []
      class FakeContext {
        state = 'running'
        currentTime = 0
        destination = {}
        sources: { start: ReturnType<typeof vi.fn> }[] = []
        decodeAudioData = vi.fn().mockResolvedValue({ duration: 0.2 })
        suspend = vi.fn().mockResolvedValue(undefined)
        resume = vi.fn().mockResolvedValue(undefined)
        close = vi.fn().mockResolvedValue(undefined)
        createBufferSource() {
          const source = { start: vi.fn(), stop: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), onended: null }
          this.sources.push(source)
          return source
        }
        constructor() { contexts.push(this) }
      }
      vi.stubGlobal('AudioContext', FakeContext)
      ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
      const played = vi.fn()
      const off = onReplyPlayed(played)
      const { ws } = mount()
      await act(async () => { await Promise.resolve() })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content: 'Which file should I open?', ts: '1' })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      const call = (api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)
      const requestId = (call?.[2] as { request_id: string }).request_id
      await act(async () => {
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice' } })
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: requestId, slot: ACTIVE, audio: btoa('wav'), audioMime: 'audio/wav' } })
      })
      await vi.waitFor(() => expect(contexts[0]?.sources).toHaveLength(1))
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      expect(played).not.toHaveBeenCalled()
      off()
    })

    it('is not told when a stop cut it short', async () => {
      const { played, off } = await speakTurn('Which file should I open?')
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      act(() => { MockAudio.instances[0].onended?.() })
      expect(played).not.toHaveBeenCalled()
      off()
    })

    /** The newest synthesis request's audio arrives, settles and plays to its end. */
    async function playNewest(ws: MockWebSocket) {
      const call = (api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)
      const requestId = (call?.[2] as { request_id: string }).request_id
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: requestId, slot: ACTIVE, audio: btoa('next') } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: requestId } })
      })
      act(() => { MockAudio.instances.at(-1)?.onended?.() })
    }

    it('a new turn after a reply a stop cut short is a reply of its own, told once it plays to its end', async () => {
      const { played, off } = await speakTurn('Which file should I open?')
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      const ws = WS_INSTANCES[0]
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'user', content: 'the second', ts: '2' })) })
      act(() => { ws.simulateMessage({ type: 'chat_message', data: { slot: ACTIVE, role: 'user', content: 'the second', ts: '2' } }) })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content: 'Should I open it now?', ts: '3' })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      await playNewest(ws)
      expect(played).toHaveBeenCalledTimes(1)
      expect(played.mock.calls[0][0]).toMatchObject({ last: 'Should I open it now?' })
      off()
    })

    it('a message read aloud after a reply a stop cut short is a whole reply of its own', async () => {
      const { played, off } = await speakTurn('Which file should I open?')
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      const ws = WS_INSTANCES[0]
      act(() => {
        window.dispatchEvent(new CustomEvent('voice-synthesis-start', {
          detail: { slot: ACTIVE, request_id: 'manual-read', text: 'Which file should I open?' },
        }))
      })
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read') } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'manual-read' } })
      })
      act(() => { MockAudio.instances.at(-1)?.onended?.() })
      expect(played).toHaveBeenCalledTimes(1)
      off()
    })

    /** The newest synthesis request's audio arrives and starts to play. */
    async function playNewestUnended(ws: MockWebSocket) {
      const call = (api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)
      const requestId = (call?.[2] as { request_id: string }).request_id
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: requestId, slot: ACTIVE, audio: btoa('first') } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: requestId } })
      })
    }

    /** A reply still streaming, its first sentence playing, then a Stop:
     *  the reply is cut and never complete. */
    async function stopMidStream() {
      _resetSpoken()
      vi.stubGlobal('Audio', MockAudio)
      // Speak replies stays on through the next turn, whose start reads the config again.
      vi.mocked(api.voiceConfig).mockResolvedValue({ autoSpeak: true })
      const played = vi.fn()
      const off = onReplyPlayed(played)
      const { ws } = mount()
      await act(async () => { await Promise.resolve() })
      const first = 'I found two files in the folder. '
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: first, batched: true })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: first, seq: 1 } }) })
      await act(async () => { rafCbs[0](0) })
      await playNewestUnended(ws)
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      return { ws, played, off }
    }

    it('a new turn after a reply a stop cut mid-stream is a reply of its own, told once it plays to its end', async () => {
      const { ws, played, off } = await stopMidStream()
      // The stopped turn ends while the voice is stopped: its reply never completes.
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content: 'I found two files in the folder. Which one?', ts: '1' })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'user', content: 'the second', ts: '2' })) })
      act(() => { ws.simulateMessage({ type: 'chat_message', data: { slot: ACTIVE, role: 'user', content: 'the second', ts: '2' } }) })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content: 'Should I open it now?', ts: '3' })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      await playNewest(ws)
      expect(played).toHaveBeenCalledTimes(1)
      expect(played.mock.calls[0][0]).toMatchObject({ last: 'Should I open it now?' })
      off()
    })

    it('a message read aloud after a reply a stop cut mid-stream is a whole reply of its own', async () => {
      const { ws, played, off } = await stopMidStream()
      act(() => {
        window.dispatchEvent(new CustomEvent('voice-synthesis-start', {
          detail: { slot: ACTIVE, request_id: 'manual-read', text: 'Which file should I open?' },
        }))
      })
      await act(async () => {
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: 'manual-read', slot: ACTIVE, audio: btoa('read') } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'manual-read' } })
      })
      act(() => { MockAudio.instances.at(-1)?.onended?.() })
      expect(played).toHaveBeenCalledTimes(1)
      expect(played.mock.calls[0][0]).toMatchObject({ last: 'Which file should I open?' })
      off()
    })

    it('a replay of a reply still streaming starts it again: once its tail plays to its end, it is told', async () => {
      _resetSpoken()
      vi.stubGlobal('Audio', MockAudio)
      ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
      const played = vi.fn()
      const off = onReplyPlayed(played)
      const { ws } = mount()
      await act(async () => { await Promise.resolve() })
      const first = 'I found two files in the folder. '
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: first, batched: true })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: first, seq: 1 } }) })
      await act(async () => { rafCbs[0](0) })
      await act(async () => { window.dispatchEvent(new Event('voice-restart')) })
      await playNewest(ws)
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: 'Which file should I open?', batched: true })) })
      await act(async () => {
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice' } })
        ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } })
      })
      await playNewest(ws)
      expect(played).toHaveBeenCalledTimes(1)
      expect(played.mock.calls[0][0]).toMatchObject({ last: 'Which file should I open?' })
      off()
    })

    it('is not told when an early sentence failed to synthesize, though its last question then plays to its end', async () => {
      _resetSpoken()
      vi.stubGlobal('Audio', MockAudio)
      ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
      const played = vi.fn()
      const off = onReplyPlayed(played)
      const { ws } = mount()
      await act(async () => { await Promise.resolve() })
      const first = 'I found two files in the folder. '
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: first, batched: true })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: first, seq: 1 } }) })
      await act(async () => { rafCbs[0](0) })
      const early = ((api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)?.[2] as { request_id: string }).request_id
      // No client fallback for this code: the first sentence is never heard.
      await act(async () => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: early, code: 'voice_synthesis_failed' } }) })
      act(() => { globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'chunk', content: 'Which file should I open?', batched: true })) })
      await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
      const call = (api.voiceSynthesize as ReturnType<typeof vi.fn>).mock.calls.at(-1)
      expect(call?.[1]).toBe('Which file should I open?')
      const tail = (call?.[2] as { request_id: string }).request_id
      await act(async () => {
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: 'test-voice' } })
        ws.simulateMessage({ type: 'voice_chunk', data: { request_id: tail, slot: ACTIVE, audio: btoa('tail') } })
        ws.simulateMessage({ type: 'voice_complete', data: { slot: ACTIVE, request_id: tail } })
      })
      act(() => { MockAudio.instances[0].onended?.() })
      expect(chat().voicePlaying).toBe(false)
      expect(played).not.toHaveBeenCalled()
      off()
    })
  })

  it('does not re-speak a sentence it already sent, nor a fragment', async () => {
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })
    act(() => {
      globalStore.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'chunk', content: 'Short. and then an unterminated tail', batched: true,
      }))
    })
    await act(async () => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: ACTIVE, content: 'x', seq: 1 } })
    })
    await act(async () => { rafCbs[0](0) })
    // A short sentence is still speakable; the unfinished tail waits.
    expect(api.voiceSynthesize).toHaveBeenCalledWith(ACTIVE, 'Short.', expect.objectContaining({ request_id: expect.any(String) }))
  })

  it('speaks the unspoken tail when the turn finishes', async () => {
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })
    act(() => {
      globalStore.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'assistant', content: 'A complete final answer.', ts: '1',
      }))
    })

    await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    expect(api.voiceSynthesize).toHaveBeenCalledWith(ACTIVE, 'A complete final answer.', expect.objectContaining({ request_id: expect.any(String) }))
  })

  it('does not read an earlier reply again when the newest Sessions turn said nothing', async () => {
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ autoSpeak: true })
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })
    act(() => {
      globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'assistant', content: 'An earlier answer.', ts: '1' }))
      globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'user', content: 'And now?', ts: '2' }))
      globalStore.dispatch(sseChatMessage({ slot: ACTIVE, role: 'error', content: 'Sign in again to continue.', ts: '3' }))
    })

    await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    expect(api.voiceSynthesize).not.toHaveBeenCalled()
  })

  it('re-reads the auto-speak preference when the finished turn had it off', async () => {
    const { ws } = mount()
    ;(api.voiceConfig as ReturnType<typeof vi.fn>).mockClear()
    await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    expect(api.voiceConfig).toHaveBeenCalled()
  })

  it('follows the auto-speak preference when the settings pane changes it', async () => {
    const { ws } = mount()
    await act(async () => { await Promise.resolve() })  // settle the on-open config read
    act(() => {
      window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { autoSpeak: true } }))
      globalStore.dispatch(sseChatMessage({
        slot: ACTIVE, role: 'assistant', content: 'Spoken because the pane turned it on.', ts: '1',
      }))
    })
    await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    expect(api.voiceSynthesize).toHaveBeenCalledWith(ACTIVE, 'Spoken because the pane turned it on.', expect.objectContaining({ request_id: expect.any(String) }))

    // ...and switching it back off silences the next turn.
    ;(api.voiceSynthesize as ReturnType<typeof vi.fn>).mockClear()
    act(() => {
      window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { autoSpeak: false } }))
    })
    await act(async () => { ws.simulateMessage({ type: 'chat_done', data: { slot: ACTIVE } }) })
    expect(api.voiceSynthesize).not.toHaveBeenCalled()
  })
})
