/**
 * Work a test started that answers after the next test's reset writes nothing.
 *
 * The vitest setup runs every registered reset before each test, but a request an
 * earlier test left unanswered can still settle after it. Each case runs the resets in
 * the middle of a test, as the next test's setup would, then answers the request.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'

import { runModuleStateResets } from './moduleStateReset'
import { useLinkMeta } from './linkMeta'
import { pendingRefresh, refreshOnce } from '../api/refreshOnce'
import { checkSessionExpired } from '../api/client'
import { queryClient } from '../api/queryClient'
import { runQueuedUpload } from '../utils/uploadQueue'

const deny403 = (): Response =>
  new Response(JSON.stringify({ error: 'Token required' }), {
    status: 403,
    headers: { 'content-type': 'application/json', 'X-Auth-Required': 'true' },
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

  it('a silent refresh that succeeds after the reset leaves the next test\'s queries alone', async () => {
    const answers: Array<(r: Response) => void> = []
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((resolve) => { answers.push(resolve) })))
    checkSessionExpired(deny403())
    runModuleStateResets()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    answers[0]({ ok: true, status: 200, json: async () => ({}) } as unknown as Response)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ['auth-me'] })
  })

  it('a silent refresh refused after the reset leaves the next test free to refresh', async () => {
    const answers: Array<(r: Response) => void> = []
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => { answers.push(resolve) }))
    vi.stubGlobal('fetch', fetchMock)
    checkSessionExpired(deny403())
    runModuleStateResets()
    answers[0]({ ok: false, status: 401, json: async () => ({}) } as unknown as Response)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(document.getElementById('mc-session-expired')).toBeNull()
    checkSessionExpired(deny403())
    expect(fetchMock).toHaveBeenCalledTimes(2)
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
})
