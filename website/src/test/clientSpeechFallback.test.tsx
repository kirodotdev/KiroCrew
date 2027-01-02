/**
 * Client-speech fallback for Read aloud on a headless remote gateway (#22710):
 * the window.speechSynthesis helper, the voiceSynthesize start/fail contract,
 * and the playback owner's decision — speak on the client vs show the failure
 * notice — driven through the real useWebSocket frame router.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { createVoiceEndpoints } from '../api/client/voice'
import { ApiError } from '../api/apiError'
import { clientSpeechAvailable, pauseClientSpeech, resumeClientSpeech, speakOnClient, stopClientSpeech } from '../lib/clientSpeech'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import chatReducer, { setActiveSlot, clearMessages } from '../store/chatSlice'
import { recentErrors } from '../utils/errorReport'
import { _resetSpoken, linesSince, noteSpoken, playedSince } from '../lib/spokenLines'
import { ACTIVE, WS_INSTANCES, MockWebSocket, mirrorVoiceFlagsToSingleton } from './UseWebSocketCoverageTestUtils'

// ── Web Speech fake ───────────────────────────────────────────────────

class FakeUtterance {
  rate = 1
  onstart: (() => void) | null = null
  onend: (() => void) | null = null
  onerror: ((e: { error: string }) => void) | null = null
  constructor(public text: string) {}
}

function installSpeechSynthesis() {
  const spoken: FakeUtterance[] = []
  let cancelCount = 0
  const engine = {
    paused: false,
    speak: (u: FakeUtterance) => { spoken.push(u) },
    cancel: () => { cancelCount++ },
    pause: vi.fn(() => { engine.paused = true }),
    resume: vi.fn(() => { engine.paused = false }),
  }
  ;(window as unknown as { speechSynthesis: unknown }).speechSynthesis = engine
  ;(window as unknown as { SpeechSynthesisUtterance: unknown }).SpeechSynthesisUtterance = FakeUtterance
  return { spoken, engine, getCancelCount: () => cancelCount }
}

function removeSpeechSynthesis() {
  delete (window as unknown as { speechSynthesis?: unknown }).speechSynthesis
  delete (window as unknown as { SpeechSynthesisUtterance?: unknown }).SpeechSynthesisUtterance
}

// ── clientSpeech helper ───────────────────────────────────────────────

describe('clientSpeech helper', () => {
  afterEach(() => { removeSpeechSynthesis() })

  it('reports unavailable when the webview has no speech API', () => {
    removeSpeechSynthesis()
    expect(clientSpeechAvailable()).toBe(false)
    const onPlaying = vi.fn()
    expect(speakOnClient('hello', { onPlaying, onError: vi.fn() })).toBe(false)
    expect(onPlaying).not.toHaveBeenCalled()
  })

  it('does not wake the engine to say it is there, nor to stop it when nothing plays', () => {
    // The first read of `speechSynthesis` loads the system's voices on the browser's main thread.
    const { getCancelCount } = installSpeechSynthesis()
    const engine = window.speechSynthesis
    let reads = 0
    Object.defineProperty(window, 'speechSynthesis', { configurable: true, get: () => { reads += 1; return engine } })
    expect(clientSpeechAvailable()).toBe(true)
    stopClientSpeech()
    expect([reads, getCancelCount()]).toEqual([0, 0])
    expect(speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })).toBe(true)
    stopClientSpeech()
    expect(getCancelCount()).toBe(1)
  })

  it('speaks on the client and brackets playback with onPlaying', () => {
    const { spoken } = installSpeechSynthesis()
    expect(clientSpeechAvailable()).toBe(true)
    const onPlaying = vi.fn()
    const onError = vi.fn()
    expect(speakOnClient('read this aloud', { onPlaying, onError })).toBe(true)
    expect(spoken).toHaveLength(1)
    expect(spoken[0].text).toBe('read this aloud')
    expect(onPlaying).toHaveBeenLastCalledWith(true)
    spoken[0].onend?.()
    expect(onPlaying).toHaveBeenLastCalledWith(false)
    expect(onError).not.toHaveBeenCalled()
  })

  it('speaks at the requested rate multiplier', () => {
    const { spoken } = installSpeechSynthesis()
    speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn(), rate: 1.5 })
    expect(spoken[0].rate).toBe(1.5)
  })

  it('leaves the engine at its normal rate when none is given', () => {
    const { spoken } = installSpeechSynthesis()
    speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })
    expect(spoken[0].rate).toBe(1)
  })

  it('does not report a user cancel as an error', () => {
    const { spoken } = installSpeechSynthesis()
    const onError = vi.fn()
    speakOnClient('x', { onPlaying: vi.fn(), onError })
    spoken[0].onerror?.({ error: 'canceled' })
    expect(onError).not.toHaveBeenCalled()
  })

  it('reports a genuine synthesis error', () => {
    const { spoken } = installSpeechSynthesis()
    const onError = vi.fn()
    speakOnClient('x', { onPlaying: vi.fn(), onError })
    spoken[0].onerror?.({ error: 'synthesis-failed' })
    expect(onError).toHaveBeenCalledWith('voice_playback_failed')
  })

  it('cancels the engine on stop', () => {
    const { getCancelCount } = installSpeechSynthesis()
    speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })
    stopClientSpeech()
    expect(getCancelCount()).toBeGreaterThan(0)
  })

  it('refuses to speak empty text', () => {
    installSpeechSynthesis()
    expect(speakOnClient('   ', { onPlaying: vi.fn(), onError: vi.fn() })).toBe(false)
  })

  describe('pause and resume', () => {
    // Drop any utterance an earlier test left in flight in the module state.
    beforeEach(() => {
      installSpeechSynthesis()
      stopClientSpeech()
    })
    afterEach(() => { stopClientSpeech() })

    it('holds and continues the utterance in flight', () => {
      const { engine } = installSpeechSynthesis()
      speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })
      pauseClientSpeech()
      expect(engine.pause).toHaveBeenCalledOnce()
      resumeClientSpeech()
      expect(engine.resume).toHaveBeenCalledOnce()
    })

    it('leaves the engine alone when this module has no utterance in flight', () => {
      const { engine, spoken } = installSpeechSynthesis()
      pauseClientSpeech()
      resumeClientSpeech()
      speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })
      spoken[0].onend?.()
      pauseClientSpeech()
      resumeClientSpeech()
      expect(engine.pause).not.toHaveBeenCalled()
      expect(engine.resume).not.toHaveBeenCalled()
    })

    it('does nothing without a speech API', () => {
      removeSpeechSynthesis()
      expect(() => { pauseClientSpeech(); resumeClientSpeech() }).not.toThrow()
    })

    it('does not leave the engine paused after a stop, so the next utterance is heard', () => {
      const { engine } = installSpeechSynthesis()
      speakOnClient('x', { onPlaying: vi.fn(), onError: vi.fn() })
      pauseClientSpeech()
      stopClientSpeech()
      expect(engine.paused).toBe(false)
    })
  })
})

// ── voiceSynthesize start/fail contract ───────────────────────────────

function makeEndpoints(rejectCode: string | null, body: object = {}) {
  const post = vi.fn().mockResolvedValue({} as Response)
  const j = vi.fn().mockImplementation(() =>
    rejectCode === null
      ? Promise.resolve({ ok: true })
      : Promise.reject(new ApiError(502, 'no audio', JSON.stringify({ code: rejectCode, ...body }))))
  const transport = { post, put: vi.fn(), j, jfetch: vi.fn() } as unknown as Parameters<typeof createVoiceEndpoints>[0]
  return createVoiceEndpoints(transport).synthesis
}

function captureEvents(types: string[]) {
  const seen: { type: string; detail: unknown }[] = []
  const handlers = types.map(type => {
    const h = (e: Event) => seen.push({ type, detail: (e as CustomEvent).detail })
    window.addEventListener(type, h)
    return { type, h }
  })
  return { seen, dispose: () => handlers.forEach(({ type, h }) => window.removeEventListener(type, h)) }
}

describe('voiceSynthesize start/fail contract', () => {
  it('carries clientFallback and text on the start event so the owner can decide', () => {
    const synthesis = makeEndpoints(null)
    const cap = captureEvents(['voice-synthesis-start'])
    try {
      void synthesis.voiceSynthesize('chat-a', 'speak me', { clientFallback: true })
    } finally {
      cap.dispose()
    }
    const start = cap.seen.find(e => e.type === 'voice-synthesis-start')
    expect((start!.detail as { clientFallback: boolean; text: string }).clientFallback).toBe(true)
    expect((start!.detail as { text: string }).text).toBe('speak me')
  })

  it('emits voice-synthesis-failed with the gateway code on failure (owner decides the fallback)', async () => {
    const synthesis = makeEndpoints('voice_unavailable')
    const cap = captureEvents(['voice-synthesis-failed', 'voice-client-speak'])
    try {
      await expect(synthesis.voiceSynthesize('chat-a', 'x', { clientFallback: true })).rejects.toBeInstanceOf(ApiError)
    } finally {
      cap.dispose()
    }
    // The HTTP catch no longer routes to client speech itself — the playback
    // owner does, off the start event — so no bespoke event is emitted here.
    expect(cap.seen.some(e => e.type === 'voice-client-speak')).toBe(false)
    const failed = cap.seen.find(e => e.type === 'voice-synthesis-failed')
    expect((failed!.detail as { code: string }).code).toBe('voice_unavailable')
  })
})

// ── playback owner fallback decision (real frame router) ───────────────

describe('playback owner client fallback (#22710)', () => {
  let testStore: ReturnType<typeof createTestStore>

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    testStore = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: ACTIVE } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    installSpeechSynthesis()
    globalStore.dispatch(setActiveSlot(ACTIVE))
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    removeSpeechSynthesis()
    globalStore.dispatch(clearMessages())
    globalStore.dispatch(setActiveSlot(null))
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children))
  }

  function mount(detail: Record<string, unknown>) {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => {
      ws.simulateOpen()
      window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail }))
    })
    return ws
  }

  const speechSpoken = () => (window as unknown as { speechSynthesis: { speak: unknown } }).speechSynthesis

  it('speaks on the client and shows NO failure notice when a fallback request hits voice_unavailable', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-fb', clientFallback: true, text: 'hello world' })
    const before = recentErrors().map(r => r.id)
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-fb', code: 'voice_unavailable' } }) })
    expect(spoken.map(u => u.text)).toContain('hello world')
    // The WS voice_error frame did NOT raise a failure notice — the fallback owned it.
    expect(recentErrors().filter(r => !before.includes(r.id))).toHaveLength(0)
  })

  it('speaks on the client and shows NO failure notice when a fallback request hits voice_polly_rejected', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-polly', clientFallback: true, text: 'hello world' })
    const before = recentErrors().map(r => r.id)
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-polly', code: 'voice_polly_rejected', speakable: 'hello world' } }) })
    expect(spoken.map(u => u.text)).toContain('hello world')
    expect(recentErrors().filter(r => !before.includes(r.id))).toHaveLength(0)
  })

  it('shows the failure notice (no client speech) for a refused voice, though the request allows a fallback', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-refused', clientFallback: true, text: 'hello world' })
    const before = recentErrors().map(r => r.id)
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-refused', code: 'voice_rejected' } }) })
    expect(spoken).toHaveLength(0)
    expect(recentErrors().filter(r => !before.includes(r.id)).map(r => r.code)).toEqual(['voice_rejected'])
  })

  it('shows the failure notice (no client speech) for a request that did NOT allow fallback', () => {
    const before = recentErrors().map(r => r.id)
    const ws = mount({ slot: ACTIVE, request_id: 'rq-nofb' })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-nofb', code: 'voice_unavailable' } }) })
    expect(speechSpoken()).toBeDefined()
    expect(recentErrors().filter(r => !before.includes(r.id)).length).toBeGreaterThan(0)
  })

  it('does not start client speech after Stop (late voice_error is ignored)', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-stop', clientFallback: true, text: 'cancelled reply' })
    act(() => { window.dispatchEvent(new Event('voice-stop')) })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-stop', code: 'voice_unavailable' } }) })
    expect(spoken.map(u => u.text)).not.toContain('cancelled reply')
  })

  it('notes what it speaks as playing once the engine starts saying it, until it ends', () => {
    _resetSpoken()
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-heard', clientFallback: true, text: 'The reply said on the client.' })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-heard', code: 'voice_unavailable', words: 'As the voice says it.' } }) })
    for (let i = 1; i <= 9; i++) noteSpoken(`Queued line ${i}.`)
    expect(playedSince(Infinity)).not.toContain('The reply said on the client.')
    act(() => { spoken[0].onstart?.() })
    expect(playedSince(Infinity)).toContain('The reply said on the client.')
    expect(linesSince(Infinity)).toMatchObject([{ said: 'As the voice says it.' }])
    act(() => { spoken[0].onend?.() })
    expect(playedSince(Infinity)).not.toContain('The reply said on the client.')
  })

  it.each(['ends it', 'begins the next'])('notes its line as the loudspeaker plays it: over when the engine %s, and surely as late as that one is', how => {
    _resetSpoken()
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      vi.stubGlobal('AudioContext', class { state = 'running'; baseLatency = 0.25; outputLatency = 0.5; close = vi.fn().mockResolvedValue(undefined) })
      const { spoken } = installSpeechSynthesis()
      const ws = mount({ slot: ACTIVE, request_id: 'rq-late', clientFallback: true, text: 'The reply said on the client.' })
      const fails = (request_id: string) => act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id, code: 'voice_unavailable' } }) })
      fails('rq-late')
      const began = Date.now()
      act(() => { spoken[0].onstart?.() })
      vi.setSystemTime(began + 2_000)
      if (how === 'begins the next') {
        act(() => { window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot: ACTIVE, request_id: 'rq-next', clientFallback: true, text: 'And another one.' } })) })
        fails('rq-next')
      }
      act(() => { if (how === 'ends it') spoken[0].onend?.(); else spoken[1].onstart?.() })
      expect(linesSince(began + 2_000)[0]).toMatchObject({ forms: ['The reply said on the client.'], from: began + 750, over: began + 2_750 })
      expect(linesSince(began + 2_001).map(({ said }) => said)).toEqual(how === 'ends it' ? [] : ['And another one.'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps how the gateway reads it also where the HTTP failure comes first', async () => {
    _resetSpoken()
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-http', clientFallback: true, text: '1. Pull weeds.' })
    const reading = { speakable: '1. Pull weeds.', words: 'one. Pull weeds.' }
    await expect(makeEndpoints('voice_unavailable', reading).voiceSynthesize(ACTIVE, '1. Pull weeds.', { clientFallback: true, request_id: 'rq-http' })).rejects.toBeInstanceOf(ApiError)
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-http', code: 'voice_unavailable', ...reading } }) })
    expect(spoken).toHaveLength(1)
    act(() => { spoken[0].onstart?.() })
    expect(linesSince(Infinity)).toMatchObject([{ said: 'one. Pull weeds.' }])
  })

  it('speaks the gateway-cleaned text when the error carries speakable', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-clean', clientFallback: true, text: 'Here is code:\n```js\nconst x=1\n```' })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-clean', code: 'voice_unavailable', speakable: 'Here is code: (code block)' } }) })
    // The cleaned text is spoken, not the raw fenced markdown.
    expect(spoken.map(u => u.text)).toContain('Here is code: (code block)')
    expect(spoken.map(u => u.text)).not.toContain('```js')
  })

  it("a new turn of the chat silences its own fallback speech, and not the live voice's", () => {
    const { getCancelCount } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-before', clientFallback: true, text: 'a reply' })
    const turn = (mid: string) => act(() => { ws.simulateMessage({ type: 'chat_message', data: { slot: ACTIVE, role: 'user', content: 'and now?', mid } }) })
    act(() => { speakOnClient('What the live voice says.', { onPlaying: () => {}, onError: () => {} }) })
    turn('m1')
    expect(getCancelCount()).toBe(0)
    stopClientSpeech()
    const before = getCancelCount()
    act(() => { window.dispatchEvent(new CustomEvent('voice-synthesis-start', { detail: { slot: ACTIVE, request_id: 'rq-own', clientFallback: true, text: 'a reply' } })) })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-own', code: 'voice_unavailable' } }) })
    turn('m2')
    expect(getCancelCount()).toBe(before + 1)
  })

  describe('pause and resume of the client speech', () => {
    let stopMirroring: () => void
    beforeEach(() => { stopMirroring = mirrorVoiceFlagsToSingleton(testStore) })
    afterEach(() => { stopMirroring(); stopClientSpeech() })

    const press = (type: 'voice-pause' | 'voice-resume') => act(() => { window.dispatchEvent(new Event(type)) })

    it('pauses and resumes the utterance that is speaking', () => {
      const { engine } = installSpeechSynthesis()
      const ws = mount({ slot: ACTIVE, request_id: 'rq-pr', clientFallback: true, text: 'pause me' })
      act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-pr', code: 'voice_unavailable' } }) })

      press('voice-pause')
      expect(testStore.getState().chat.voicePaused).toBe(true)
      expect(engine.pause).toHaveBeenCalledOnce()

      press('voice-resume')
      expect(testStore.getState().chat.voicePaused).toBe(false)
      expect(engine.resume).toHaveBeenCalledOnce()
    })

    it('starts the fallback speech paused when the listener paused while it was preparing', () => {
      const { engine, spoken } = installSpeechSynthesis()
      const ws = mount({ slot: ACTIVE, request_id: 'rq-early', clientFallback: true, text: 'held reply' })
      press('voice-pause')
      expect(testStore.getState().chat.voicePaused).toBe(true)
      expect(engine.pause).not.toHaveBeenCalled()

      act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-early', code: 'voice_unavailable' } }) })
      expect(spoken.map(u => u.text)).toContain('held reply')
      expect(engine.pause).toHaveBeenCalledOnce()
      expect(testStore.getState().chat.voicePaused).toBe(true)

      press('voice-resume')
      expect(engine.resume).toHaveBeenCalledOnce()
    })

    it('stop while paused clears the pause', () => {
      const { engine } = installSpeechSynthesis()
      const ws = mount({ slot: ACTIVE, request_id: 'rq-sp', clientFallback: true, text: 'stop me' })
      act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-sp', code: 'voice_unavailable' } }) })
      press('voice-pause')
      act(() => { window.dispatchEvent(new Event('voice-stop')) })
      expect(testStore.getState().chat.voicePaused).toBe(false)
      expect(engine.paused).toBe(false)
    })

    it('keeps a paused reading paused when the speed changes', () => {
      const { engine, getCancelCount } = installSpeechSynthesis()
      const ws = mount({ slot: ACTIVE, request_id: 'rq-pause-rate', clientFallback: true, text: 'hold on' })
      act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-pause-rate', code: 'voice_unavailable' } }) })
      press('voice-pause')
      const cancelsBefore = getCancelCount()

      act(() => { window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { rate: '150%' } })) })
      expect(testStore.getState().chat.voicePaused).toBe(true)
      expect(engine.paused).toBe(true)
      expect(engine.resume).not.toHaveBeenCalled()
      expect(getCancelCount()).toBe(cancelsBefore)
    })
  })

  it('speaks at the rate chosen in the playback bar', () => {
    const { spoken } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-rate', clientFallback: true, text: 'fast please' })
    act(() => { window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { rate: '150%' } })) })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-rate', code: 'voice_unavailable' } }) })
    expect(spoken[0].rate).toBe(1.5)
  })

  it('does not silence a reading when a rate-only config change arrives', () => {
    const { spoken, getCancelCount } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-keep', clientFallback: true, text: 'keep going' })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-keep', code: 'voice_unavailable' } }) })
    const cancelsBefore = getCancelCount()
    act(() => { window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: { rate: '125%' } })) })
    expect(spoken.map(u => u.text)).toContain('keep going')
    expect(getCancelCount()).toBe(cancelsBefore)
  })

  it('keeps client speech alive and raises no notice when the socket drops', () => {
    const { spoken, getCancelCount } = installSpeechSynthesis()
    const ws = mount({ slot: ACTIVE, request_id: 'rq-sock', clientFallback: true, text: 'still speaking' })
    act(() => { ws.simulateMessage({ type: 'voice_error', data: { slot: ACTIVE, request_id: 'rq-sock', code: 'voice_unavailable' } }) })
    expect(spoken.map(u => u.text)).toContain('still speaking')
    const cancelsBefore = getCancelCount()
    const before = recentErrors().map(r => r.id)
    // Socket closes while client speech (which does not need the socket) plays.
    act(() => { ws.onclose?.(new CloseEvent('close')) })
    // Speech was not cancelled and no "Read aloud failed" notice was raised.
    expect(getCancelCount()).toBe(cancelsBefore)
    expect(recentErrors().filter(r => !before.includes(r.id))).toHaveLength(0)
  })
})
