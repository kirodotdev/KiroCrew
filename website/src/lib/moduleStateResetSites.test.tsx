/**
 * The resets the vitest setup runs before each test keep what a composition root
 * registered at module load, and work started before a reset writes nothing after it.
 *
 * A module-load registry is checked in a fresh module graph (`vi.resetModules`), so
 * the registration happens before that graph's first reset run, as an edition's
 * `extensions.tsx` does before the setup's first `beforeEach`. Late work is checked
 * by running the resets in the middle of a test, as the next test's setup would.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement } from 'react'

import { runModuleStateResets } from './moduleStateReset'
import { useLinkMeta } from './linkMeta'
import { pendingRefresh, refreshOnce } from '../api/refreshOnce'
import { _heldCount, beginTranscription, settleTranscription } from '../hooks/voiceTranscriptInbox'
import { api, checkSessionExpired } from '../api/client'
import { queryClient } from '../api/queryClient'
import { QueryClient } from '@tanstack/react-query'
import { healRedactionSwitchAfterReconnect } from '../hooks/useWebSocket'
import { nextPromptAboveRead, notePromptAbove, promptAboveFor } from '../api/promptAbove'
import { flushUiPrefs, hydrateUiPrefs } from './uiPrefs'
import { runQueuedUpload } from '../utils/uploadQueue'
import { READ_GATE_WIDTH, gatedRead } from '../api/readGate'
import { TAKEOVER_HEARTBEAT_MS, browserLiveStore } from '../hooks/useBrowserLive'
import { playPreset } from '../hooks/useNotificationSound'
import { toggleNavPinned } from './navPinned'
import { SYNCED_KEYS_KEY, mockFetch, okJson } from '../test/uiPrefsTestUtils'

const Card = () => createElement('span')
const deny403 = (): Response =>
  new Response(JSON.stringify({ error: 'Token required' }), {
    status: 403,
    headers: { 'content-type': 'application/json', 'X-Auth-Required': 'true' },
  })

/** A fresh module graph whose registry and `run` share one moduleStateReset. */
async function freshGraph<T>(path: () => Promise<T>): Promise<{ mod: T; run: () => void }> {
  vi.resetModules()
  const registry = await import('./moduleStateReset')
  const mod = await path()
  return { mod, run: registry.runModuleStateResets }
}

describe('a registry filled at module load keeps that content across resets', () => {
  it('capsule segments', async () => {
    const { mod, run } = await freshGraph(() => import('../apps/capsuleSegments'))
    mod.registerCapsuleSegment([{ id: 'edition', component: Card }])
    run()
    mod.registerCapsuleSegment([{ id: 'from-a-test', component: Card }])
    run()
    expect(mod.getCapsuleSegments().map((s) => s.id)).toEqual(['edition'])
  })

  it('overview stat cards', async () => {
    const { mod, run } = await freshGraph(() => import('../pages/overviewStatCards'))
    mod.registerOverviewStatCards([{ id: 'edition', component: Card }])
    run()
    mod.registerOverviewStatCards([{ id: 'from-a-test', component: Card }])
    run()
    expect(mod.getOverviewStatCards().map((c) => c.id)).toEqual(['edition'])
  })

  it('the overview panel', async () => {
    const { mod, run } = await freshGraph(() => import('../pages/overviewPanel'))
    mod.registerOverviewPanel({ id: 'edition', component: Card })
    run()
    run()
    expect(mod.getOverviewPanel()?.id).toBe('edition')
  })

  it('suppressed overview built-ins', async () => {
    const { mod, run } = await freshGraph(() => import('../pages/overviewBuiltins'))
    mod.suppressOverviewBuiltin('tailnet-mobile')
    run()
    run()
    expect(mod.isOverviewBuiltinSuppressed('tailnet-mobile')).toBe(true)
  })

  it('drops what a test added to a registry that was empty at load', async () => {
    const { mod, run } = await freshGraph(() => import('../pages/overviewBuiltins'))
    run()
    mod.suppressOverviewBuiltin('tailnet-mobile')
    run()
    expect(mod.isOverviewBuiltinSuppressed('tailnet-mobile')).toBe(false)
  })

  it('widget heights go back to what storage held at load', async () => {
    localStorage.setItem('mc-widget-heights', JSON.stringify([['stored', 321]]))
    const { mod, run } = await freshGraph(() => import('../utils/widgetHeights'))
    mod.setWidgetHeight('from-a-test', 150)
    run()
    expect(mod.getWidgetHeight('stored')).toBe(321)
    expect(mod.getWidgetHeight('from-a-test')).toBeUndefined()
  })
})

describe('work started before a reset writes nothing after it', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('a link preview fetch that settles after the reset leaves the cache empty', async () => {
    const url = 'https://example.com/late'
    let answer!: (r: Response) => void
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => { answer = resolve }))
    vi.stubGlobal('fetch', fetchMock)
    const first = renderHook(() => useLinkMeta(url, true))
    first.unmount()
    runModuleStateResets()
    answer({ ok: true, status: 200, json: async () => ({ url, title: 'Earlier test', domain: 'example.com' }) } as unknown as Response)
    await new Promise((resolve) => setTimeout(resolve, 0))
    const second = renderHook(() => useLinkMeta(url, true))
    expect(second.result.current).toBeUndefined()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    second.unmount()
  })

  it('an auth refresh that settles after the reset keeps the next one in flight', async () => {
    const answers: Array<(r: Response) => void> = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => { answers.push(resolve) })))
    const earlier = refreshOnce()
    runModuleStateResets()
    const current = refreshOnce()
    expect(current).not.toBe(earlier)
    const earlierSettled = vi.fn()
    void earlier.then(earlierSettled)
    answers[0]({ ok: true, status: 200, json: async () => ({}) } as unknown as Response)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(earlierSettled).not.toHaveBeenCalled()
    expect(pendingRefresh()).toBe(current)
    answers[1]({ ok: true, status: 200, json: async () => ({}) } as unknown as Response)
    await current
  })

  it('a refresh pending across the reset logs nothing in the next test', async () => {
    const answers: Array<(r: Response) => void> = []
    const failures: Array<(e: unknown) => void> = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve, reject) => {
      answers.push(resolve)
      failures.push(reject)
    })))
    const info = vi.spyOn(console, 'info').mockImplementation(() => {})
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    void refreshOnce()
    runModuleStateResets()
    answers[0]({ ok: true, status: 200, json: async () => ({}) } as unknown as Response)
    void refreshOnce()
    runModuleStateResets()
    failures[1](new TypeError('Failed to fetch'))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(info).not.toHaveBeenCalled()
    expect(warn).not.toHaveBeenCalled()
  })

  it('a silent refresh that succeeds after the reset touches nothing of the next test', async () => {
    const answers: Array<(r: Response) => void> = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => { answers.push(resolve) })))
    checkSessionExpired(deny403())
    runModuleStateResets()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const recovered = vi.fn()
    window.addEventListener('mc-auth-recovered', recovered)
    answers[0](new Response('{}', { status: 200 }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    window.removeEventListener('mc-auth-recovered', recovered)
    expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ['auth-me'] })
    expect(recovered).not.toHaveBeenCalled()
  })

  it('a silent refresh refused after the reset leaves the next test free to refresh', async () => {
    const answers: Array<(r: Response) => void> = []
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => { answers.push(resolve) }))
    vi.stubGlobal('fetch', fetchMock)
    checkSessionExpired(deny403())
    runModuleStateResets()
    answers[0](new Response('{}', { status: 401 }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(document.getElementById('mc-session-expired')).toBeNull()
    checkSessionExpired(deny403())
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  // Deferred to #46162: the read goes through the shared query cache, so fencing it means
  // replacing fetchQuery. This pins the gap and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a redaction read answered after the reset still publishes', async () => {
    let answer!: (v: { enabled: boolean }) => void
    vi.spyOn(api, 'credentialRedaction').mockImplementation(() => new Promise((resolve) => { answer = resolve }) as never)
    const qc = new QueryClient()
    void healRedactionSwitchAfterReconnect(qc).catch(() => {})
    runModuleStateResets()
    answer({ enabled: true })
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    expect(qc.getQueryData(['credential-redaction'])).toEqual({ enabled: true })
  })

  // Deferred to #46162: a flush in flight at the reset still commits what it sent, into
  // the next test's storage. This pins the gap and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a ui prefs flush answered after the reset still records what it sent', async () => {
    mockFetch(() => okJson({ prefs: {} }))
    await hydrateUiPrefs()
    toggleNavPinned('capabilities-skills')
    const answers: Array<(r: unknown) => void> = []
    mockFetch(() => new Promise((resolve) => { answers.push(resolve) }))
    void flushUiPrefs()
    await vi.waitFor(() => expect(answers).toHaveLength(1))
    runModuleStateResets()
    const before = localStorage.getItem(SYNCED_KEYS_KEY)
    answers[0](okJson({ prefs: {} }))
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    expect(localStorage.getItem(SYNCED_KEYS_KEY)).not.toBe(before)
  })

  // Deferred to #46162: a read out at the reset still releases its old gate, which starts
  // the read an earlier test queued behind it. This pins the gap and turns red once #46162
  // fences it.
  it('KNOWN GAP (#46162): a read queued at the reset still starts after it', async () => {
    const finishers: Array<() => void> = []
    const start = vi.fn(() => new Promise<Response>((resolve) => { finishers.push(() => resolve(new Response(null))) }))
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('http://pin.test/a', null, start)
    void gatedRead('http://pin.test/a', null, start)
    expect(start).toHaveBeenCalledTimes(READ_GATE_WIDTH)
    runModuleStateResets()
    finishers[0]()
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    expect(start).toHaveBeenCalledTimes(READ_GATE_WIDTH + 1)
    for (const finish of finishers.slice(1)) finish()
  })

  // Deferred to #46162: a hand-back refused after the reset still keeps its note as a
  // draft for the next test. This pins the gap and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a hand-back refused after the reset still leaves its draft', async () => {
    let refuse!: (e: unknown) => void
    const restore = browserLiveStore.__setWritesForTests({
      claim: vi.fn(async () => ({ ok: true })) as never,
      release: vi.fn(() => new Promise((_resolve, reject) => { refuse = reject })) as never,
    })
    try {
      browserLiveStore.applyEvent({ session_key: 'slot:pin', turn_id: 't1', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      await browserLiveStore.claim('slot:pin')
      void browserLiveStore.release('slot:pin', { note: 'from an earlier test' })
      await vi.waitFor(() => expect(refuse).toBeTypeOf('function'))
      runModuleStateResets()
      refuse(new Error('refused'))
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      expect(browserLiveStore.handBackDraft('slot:pin', 't1')).toEqual({ note: 'from an earlier test' })
    } finally {
      browserLiveStore.__setWritesForTests(restore)
      runModuleStateResets()
    }
  })

  // Deferred to #46162: a claim answered after the reset still starts the takeover
  // heartbeat in the next test. This pins the gap and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a claim answered after the reset still starts the heartbeat', async () => {
    let grant!: () => void
    const restore = browserLiveStore.__setWritesForTests({
      claim: vi.fn(() => new Promise<unknown>((resolve) => { grant = () => resolve({ ok: true }) })) as never,
    })
    try {
      browserLiveStore.applyEvent({ session_key: 'slot:pin-claim', turn_id: 't1', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      void browserLiveStore.claim('slot:pin-claim')
      await vi.waitFor(() => expect(grant).toBeTypeOf('function'))
      runModuleStateResets()
      const intervals = vi.spyOn(globalThis, 'setInterval')
      grant()
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      expect(intervals).toHaveBeenCalledWith(expect.any(Function), TAKEOVER_HEARTBEAT_MS)
    } finally {
      browserLiveStore.__setWritesForTests(restore)
      runModuleStateResets()
    }
  })

  // Deferred to #46162: every refusal handler writes through the session record, which the
  // store creates again after the reset, so an earlier test's refused claim lands on the next
  // test's record for the same key. This pins the gap and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a claim refused after the reset writes onto the next test\'s record', async () => {
    let refuse!: (e: unknown) => void
    const restore = browserLiveStore.__setWritesForTests({
      claim: vi.fn(() => new Promise<unknown>((_resolve, reject) => { refuse = reject })) as never,
    })
    try {
      browserLiveStore.applyEvent({ session_key: 'slot:pin-refused', turn_id: 't1', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      void browserLiveStore.claim('slot:pin-refused')
      await vi.waitFor(() => expect(refuse).toBeTypeOf('function'))
      runModuleStateResets()
      browserLiveStore.applyEvent({ session_key: 'slot:pin-refused', turn_id: 't2', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      refuse(new Error('refused in an earlier test'))
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      const record = browserLiveStore.current('slot:pin-refused')
      expect(record?.turnId).toBe('t2')
      expect(record?.controlError).toBe('refused in an earlier test')
    } finally {
      browserLiveStore.__setWritesForTests(restore)
      runModuleStateResets()
    }
  })

  // Deferred to #46162: a reopen refused after the reset writes its control error onto the
  // next test's record for the same key and turn. This pins the gap and turns red once
  // #46162 fences it.
  it('KNOWN GAP (#46162): a reopen refused after the reset writes the next test\'s control error', async () => {
    let refuse!: (e: unknown) => void
    const restore = browserLiveStore.__setWritesForTests({
      reopen: vi.fn(() => new Promise<unknown>((_resolve, reject) => { refuse = reject })) as never,
    })
    try {
      void browserLiveStore.reopen('slot:pin-reopen', 't1')
      await vi.waitFor(() => expect(refuse).toBeTypeOf('function'))
      runModuleStateResets()
      browserLiveStore.applyEvent({ session_key: 'slot:pin-reopen', turn_id: 't1', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      refuse(new Error('reopen refused in an earlier test'))
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      expect(browserLiveStore.turn('slot:pin-reopen', 't1')?.controlError).toBe('reopen refused in an earlier test')
    } finally {
      browserLiveStore.__setWritesForTests(restore)
      runModuleStateResets()
    }
  })

  // Deferred to #46162: a hand-back whose canvas drain finishes after the reset still
  // sends the release in the next test. This pins the gap and turns red once #46162
  // fences it.
  it('KNOWN GAP (#46162): a hand-back drained after the reset still sends the release', async () => {
    const release = vi.fn(async () => ({ ok: true }))
    const restore = browserLiveStore.__setWritesForTests({
      claim: vi.fn(async () => ({ ok: true })) as never,
      release: release as never,
    })
    try {
      browserLiveStore.applyEvent({ session_key: 'slot:pin-drain', turn_id: 't1', state: 'live', url: 'https://x.test/', title: 'x', browser: 'kiro_chromium', headless: true, steps: [] })
      await browserLiveStore.claim('slot:pin-drain')
      let drained!: () => void
      browserLiveStore.onHandBack('slot:pin-drain', () => new Promise<void>((resolve) => { drained = resolve }))
      void browserLiveStore.release('slot:pin-drain')
      await vi.waitFor(() => expect(drained).toBeTypeOf('function'))
      runModuleStateResets()
      expect(release).not.toHaveBeenCalled()
      drained()
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      expect(release).toHaveBeenCalledWith('slot:pin-drain')
    } finally {
      browserLiveStore.__setWritesForTests(restore)
      runModuleStateResets()
    }
  })

  // Deferred to #46162: a suspended context's resume answered after the reset still
  // schedules the earlier test's tones. This pins the gap and turns red once #46162
  // fences it.
  it('KNOWN GAP (#46162): a sound resumed after the reset still plays', async () => {
    let resume!: () => void
    const createOscillator = vi.fn(() => ({
      type: 'sine', frequency: { value: 0 }, connect: vi.fn(), disconnect: vi.fn(), start: vi.fn(), stop: vi.fn(), onended: null,
    }))
    const param = { setValueCurveAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn(), setValueAtTime: vi.fn(), linearRampToValueAtTime: vi.fn() }
    const ctx = {
      state: 'suspended',
      currentTime: 0,
      destination: {},
      resume: vi.fn(() => new Promise<void>((resolve) => { resume = resolve })),
      createOscillator,
      createGain: vi.fn(() => ({ gain: param, connect: vi.fn(), disconnect: vi.fn() })),
    }
    vi.stubGlobal('AudioContext', function AudioContextStub() { return ctx })
    playPreset('chime', 1)
    expect(ctx.resume).toHaveBeenCalledTimes(1)
    runModuleStateResets()
    ctx.state = 'running'
    resume()
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    expect(createOscillator).toHaveBeenCalled()
    runModuleStateResets()
  })

  // Deferred to #46162: a token pasted into the session banner and answered after the
  // reset still invalidates the next test's queries. This pins the gap and turns red once
  // #46162 fences it.
  it('KNOWN GAP (#46162): a pasted sign-in answered after the reset still invalidates queries', async () => {
    let answerExchange!: (r: Response) => void
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (String(url).startsWith('/api/auth/me?token=')) return new Promise<Response>((resolve) => { answerExchange = resolve })
      return Promise.resolve(new Response('{}', { status: 401 }))
    }))
    checkSessionExpired(deny403())
    const banner = await vi.waitFor(() => {
      const el = document.getElementById('mc-session-expired')
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    const input = banner.querySelector('input') as HTMLInputElement
    input.value = 'pasted-token'
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))
    await vi.waitFor(() => expect(answerExchange).toBeTypeOf('function'))
    runModuleStateResets()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    answerExchange(new Response(JSON.stringify({ token_accepted: true, owner_ok: true }), { status: 200 }))
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    // The banner's exchange heals failed queries by predicate (invalidateAcrossQueryClients).
    expect(invalidate).toHaveBeenCalledWith(expect.objectContaining({ predicate: expect.any(Function) }))
  })

  it('a transcription answered after the reset logs nothing in the next test', async () => {
    let fail!: (e: unknown) => void
    const sttTranscribe = vi.fn(() => new Promise((_resolve, reject) => { fail = reject }))
    vi.doMock('../api/client', () => ({ api: { sttTranscribe } }))
    vi.doMock('../hooks/useStreamingStt', () => ({
      streamingSupported: false,
      useStreamingStt: () => ({ recording: false, start: vi.fn(), stop: vi.fn(), cancel: vi.fn() }),
    }))
    const track = { stop: vi.fn(), readyState: 'live', label: 'Mock Mic' }
    const stream = { getAudioTracks: () => [track], getTracks: () => [track] }
    const devices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    Object.defineProperty(navigator, 'mediaDevices', {
      value: { getUserMedia: vi.fn(() => Promise.resolve(stream)), enumerateDevices: vi.fn(() => Promise.resolve([])) },
      configurable: true,
      writable: true,
    })
    const recorders: { feed: () => void }[] = []
    vi.stubGlobal('MediaRecorder', class {
      static isTypeSupported() { return true }
      state = 'inactive'
      ondataavailable: ((e: { data: Blob }) => void) | null = null
      onstop: (() => void) | null = null
      constructor() { recorders.push(this) }
      start() { this.state = 'recording' }
      stop() { this.state = 'inactive'; this.onstop?.() }
      feed() { this.ondataavailable?.({ data: new Blob(['x'.repeat(200)]) }) }
    })
    vi.stubGlobal('AudioContext', class {
      createMediaStreamSource() { return { connect() {} } }
      createAnalyser() {
        return { fftSize: 0, frequencyBinCount: 16, getByteTimeDomainData() {}, getByteFrequencyData() {}, connect() {} }
      }
      close() { return Promise.resolve() }
    })
    try {
      // A fresh graph, so the hook sees the stubbed recorder at load and the mocked client.
      vi.resetModules()
      const registry = await import('./moduleStateReset')
      const { useVoiceInput } = await import('../hooks/useVoiceInput')
      const { result, unmount } = renderHook(() => useVoiceInput(vi.fn(), { sessionId: 'chat-a', ownsSession: (id) => id === 'chat-a', acceptsUnowned: false }))
      await act(async () => { await result.current.start() })
      await waitFor(() => expect(result.current.recording).toBe(true))
      act(() => { recorders[recorders.length - 1]?.feed() })
      await act(async () => { result.current.stop() })
      await waitFor(() => expect(sttTranscribe).toHaveBeenCalledTimes(1))
      unmount()
      registry.runModuleStateResets()
      const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
      fail(new TypeError('Failed to fetch'))
      for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
      expect(errors).not.toHaveBeenCalledWith('[voice] transcription failed:', expect.anything())
    } finally {
      vi.doUnmock('../api/client')
      vi.doUnmock('../hooks/useStreamingStt')
      if (devices) Object.defineProperty(navigator, 'mediaDevices', devices)
      else delete (navigator as { mediaDevices?: unknown }).mediaDevices
    }
  })

  it('a transcription that settles after the reset is not held for the next test', () => {
    const request = beginTranscription('slot-a')
    runModuleStateResets()
    settleTranscription({ id: request.id, text: 'from an earlier test', sessionId: 'slot-a' })
    expect(_heldCount()).toBe(0)
  })

  it('an upload that finishes after the reset settles nothing into its caller', async () => {
    let finish!: (v: string) => void
    const settled = vi.fn()
    void runQueuedUpload(new AbortController().signal, () => new Promise<string>((resolve) => { finish = resolve }))
      .then(settled, settled)
    runModuleStateResets()
    finish('from an earlier test')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(settled).not.toHaveBeenCalled()
  })

  it('a slot-detail read that answers after the reset records no pinned prompt', () => {
    const started = nextPromptAboveRead()
    runModuleStateResets()
    const ask = { role: 'user', content: 'from an earlier test' } as const
    notePromptAbove('slot-a', { next_before: 50, prompt_above: { index: 3, message: ask } }, started)
    expect(promptAboveFor('slot-a', 50)).toBeNull()
  })
})
