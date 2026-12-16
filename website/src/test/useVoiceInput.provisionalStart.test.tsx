/**
 * A push-to-talk press that turns out to be a shortcut reports nothing (#53821).
 *
 * The key opens capture on its keydown, before anyone knows whether the press
 * is a hold, a tap or a shortcut such as Option+Left Arrow. A capture that
 * fails in that window (the speech model is not downloaded yet) used to show
 * its error under the composer and play the stopped-dictation sound for a
 * keystroke that only moved the caret. A provisional start holds both: a
 * confirm (the press became a hold or a latch) or a stop reports them, and a
 * cancel (the press was discarded) drops them, including a failure that only
 * arrives after the cancel. Every other start reports at once, as before.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'

/** The options `useVoiceInput` hands the streaming hook: the failure seams. */
const seen: { onError?: (msg: string) => void; onStopAlert?: () => void } = {}
const streamStart = vi.fn(async () => true)
vi.mock('../hooks/useStreamingStt', () => ({
  streamingSupported: true,
  useStreamingStt: (opts: typeof seen) => {
    seen.onError = opts.onError
    seen.onStopAlert = opts.onStopAlert
    return { recording: false, draining: false, start: streamStart, stop: vi.fn(), switchDevice: vi.fn(), cancel: vi.fn() }
  },
}))
vi.mock('../api/client', () => ({ api: { sttTranscribe: vi.fn() } }))

const MISSING = 'The speech model is not ready yet.'
const sounds: string[] = []
const onSound = (e: Event) => { sounds.push(String((e as CustomEvent<{ kind?: string }>).detail?.kind)) }
let soundEvent = ''

beforeEach(async () => {
  sounds.length = 0
  streamStart.mockClear()
  vi.resetModules()
  const { MC_NOTIFICATION_EVENT } = await import('../hooks/notificationEvent')
  soundEvent = MC_NOTIFICATION_EVENT
  window.addEventListener(soundEvent, onSound)
})

afterEach(() => {
  window.removeEventListener(soundEvent, onSound)
  vi.restoreAllMocks()
})

async function mount() {
  const { useVoiceInput } = await import('../hooks/useVoiceInput')
  return renderHook(() => useVoiceInput(vi.fn(), { streaming: true }))
}

/** The engine fails the way a missing local model does: an error frame. */
function fail() {
  act(() => {
    seen.onStopAlert?.()
    seen.onError?.(MISSING)
  })
}

describe('a provisional start holds its failure until the press resolves', () => {
  it('a discarded press shows no error and plays no sound, even for a failure after the cancel', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    fail()
    expect(result.current.error).toBeNull()

    act(() => { result.current.cancel() })
    fail()

    expect(result.current.error).toBeNull()
    expect(sounds).toEqual([])
  })

  it('a press confirmed as a hold or a latch reports the held failure', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    fail()
    expect(sounds).toEqual([])

    act(() => { result.current.confirm() })

    expect(result.current.error).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
  })

  it('reports a failure after the confirm at once', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    act(() => { result.current.confirm() })
    fail()
    expect(result.current.error).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
  })

  it('a stop keeps the capture, so it reports what was held', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    fail()
    act(() => { result.current.stop() })
    expect(result.current.error).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
  })

  it('a discarded start stays discarded through a later stop or confirm', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    act(() => { result.current.cancel() })
    fail()
    act(() => { result.current.stop() })
    act(() => { result.current.confirm() })
    fail()

    expect(result.current.error).toBeNull()
    expect(sounds).toEqual([])
  })

  it('the next start after a discarded one reports again', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start({ provisional: true }) })
    act(() => { result.current.cancel() })

    await act(async () => { await result.current.start() })
    fail()

    expect(result.current.error).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
  })

  it('any other start reports at once, and a cancel does not take it back', async () => {
    const { result } = await mount()
    await act(async () => { await result.current.start() })
    fail()
    expect(result.current.error).toBe(MISSING)
    expect(sounds).toEqual(['dictation'])
    act(() => { result.current.cancel() })
    expect(result.current.error).toBe(MISSING)
  })
})
