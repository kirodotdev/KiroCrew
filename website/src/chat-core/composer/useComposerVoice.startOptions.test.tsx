import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/**
 * What `startVoice` hands the engine's `start`.
 *
 * `holdReports` (a key press that may not be dictation), `duplex` (the
 * desktop agent's hands-free session, which listens while a reply is read
 * aloud) and `wanted` (asked after each wait of the start) pass through as they
 * were asked for, and a plain start passes none.
 */

const fx = vi.hoisted(() => ({
  engine: {
    recording: false, transcribing: false, sessionOwner: null as string | null, streamEnabled: false,
    toggle: () => {}, start: vi.fn(async () => {}), stop: () => {}, cancel: () => {}, prewarm: () => {},
    error: null, level: 0, deviceLabel: '', deviceId: '', clearError: () => {}, partial: '',
    download: null, sampleRef: { current: {} }, switchDevice: () => {}, deviceSwitchIsLive: false,
  },
}))
vi.mock('../../hooks/useVoiceInput', () => ({ useVoiceInput: () => fx.engine, voiceInputSupported: true }))
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue(null) } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'

const wanted = () => true

const STT_ON = { enabled: true, available: true, streaming: false, dictation_panel: true, provider: 'local' }

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['sttConfig'], STT_ON)
  const inputRef = { current: '' }
  return renderHook(
    () => useComposerVoice({ sessionId: 'slot-a', inputRef, setInput: () => {} }),
    { wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> },
  )
}

beforeEach(() => {
  _resetMicOwner()
  fx.engine.start.mockClear()
})

describe('useComposerVoice: the start options it passes on', () => {
  it.each([
    [undefined, undefined],
    [{ silent: true }, undefined],
    [{ holdReports: true }, { holdReports: true }],
    [{ duplex: true }, { duplex: true }],
    [{ duplex: true, silent: true }, { duplex: true }],
    [{ holdReports: true, duplex: true }, { holdReports: true, duplex: true }],
    [{ wanted }, { wanted }],
    [{ duplex: true, silent: true, wanted }, { duplex: true, wanted }],
  ])('startVoice(%o) starts the engine with %o', async (opts, expected) => {
    const { result } = mount()
    await act(async () => { await result.current.startVoice(opts) })
    expect(fx.engine.start).toHaveBeenCalledTimes(1)
    expect(fx.engine.start).toHaveBeenCalledWith(expected)
  })
})
