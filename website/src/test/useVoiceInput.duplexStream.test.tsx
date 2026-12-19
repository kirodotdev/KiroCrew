/**
 * A hands-free (duplex) capture on the streaming transport: it asks the server
 * for the model-free end of utterance, and its utterances are cut on one
 * stream rather than ended. An ordinary capture asks for neither.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'

const streamState = { recording: false }
const streamStart = vi.fn(async (_opts?: { endpoint?: 'vad'; wanted?: () => boolean }) => { streamState.recording = true })
const streamCut = vi.fn()

vi.mock('../hooks/useStreamingStt', () => ({
  streamingSupported: true,
  useStreamingStt: () => ({
    recording: streamState.recording,
    draining: false,
    start: streamStart,
    stop: vi.fn(),
    switchDevice: vi.fn(),
    cancel: vi.fn(),
    cut: streamCut,
  }),
}))
vi.mock('../api/client', () => ({ api: { sttTranscribe: vi.fn() } }))

beforeEach(() => {
  streamState.recording = false
  streamStart.mockClear()
  streamCut.mockClear()
  vi.resetModules()
})

afterEach(() => {
  vi.restoreAllMocks()
})

async function mount() {
  const { useVoiceInput } = await import('../hooks/useVoiceInput')
  return renderHook(() => useVoiceInput(vi.fn(), { streaming: true }))
}

describe('a duplex capture on the stream', () => {
  it('asks for the model-free end of utterance; an ordinary capture does not', async () => {
    const hook = await mount()
    await act(async () => { await hook.result.current.start({ duplex: true }) })
    expect(streamStart).toHaveBeenLastCalledWith({ endpoint: 'vad' })
    hook.unmount()
    streamState.recording = false
    const plain = await mount()
    await act(async () => { await plain.result.current.start() })
    expect(streamStart).toHaveBeenLastCalledWith(undefined)
  })

  it('hands the stream the check of whether its asker still wants it, on either kind of capture', async () => {
    const wanted = () => true
    const hook = await mount()
    await act(async () => { await hook.result.current.start({ duplex: true, wanted }) })
    expect(streamStart).toHaveBeenLastCalledWith({ endpoint: 'vad', wanted })
    hook.unmount()
    streamState.recording = false
    const plain = await mount()
    await act(async () => { await plain.result.current.start({ wanted }) })
    expect(streamStart).toHaveBeenLastCalledWith({ wanted })
  })

  it('cuts the live stream, and says so', async () => {
    const hook = await mount()
    await act(async () => { await hook.result.current.start({ duplex: true }) })
    hook.rerender()
    let cut = false
    act(() => { cut = hook.result.current.cut() })
    expect(cut).toBe(true)
    expect(streamCut).toHaveBeenCalledTimes(1)
  })

  it('cuts nothing when no stream records', async () => {
    const hook = await mount()
    let cut = true
    act(() => { cut = hook.result.current.cut() })
    expect(cut).toBe(false)
    expect(streamCut).not.toHaveBeenCalled()
  })
})
