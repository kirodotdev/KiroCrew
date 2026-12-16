import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

/**
 * Only the push-to-talk key starts a capture provisionally (#53821).
 *
 * The key's start holds a failure until the press is known to be a recording,
 * and hands the engine's `confirm` to the key driver so a hold or a latch can
 * report it. The mic button is a deliberate request and reports at once.
 */

const fx = vi.hoisted(() => ({
  engine: {
    recording: false, transcribing: false, sessionOwner: null as string | null, streamEnabled: false,
    toggle: () => {}, start: vi.fn(async (_opts?: { provisional?: boolean }) => {}), stop: () => {}, cancel: () => {},
    confirm: () => {}, prewarm: () => {},
    error: null, level: 0, deviceLabel: '', deviceId: '', clearError: () => {}, partial: '',
    download: null, sampleRef: { current: {} }, switchDevice: () => {}, deviceSwitchIsLive: false,
  },
  keyVoice: null as null | { start: () => unknown; confirm?: () => void },
}))
vi.mock('../../hooks/useVoiceInput', () => ({ useVoiceInput: () => fx.engine, voiceInputSupported: true }))
vi.mock('../../hooks/usePushToTalk', () => ({
  usePushToTalk: (voice: { start: () => unknown; confirm?: () => void }) => {
    fx.keyVoice = voice
    return { config: { enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }, phase: 'idle', holding: false }
  },
}))
vi.mock('../../api/client', () => ({ api: { sttConfig: vi.fn().mockResolvedValue(null) } }))

import { useComposerVoice, _resetMicOwner } from './useComposerVoice'

const STT_ON = { enabled: true, available: true, streaming: false, dictation_panel: true, provider: 'local' }

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['sttConfig'], STT_ON)
  const inputRef = { current: '' }
  return renderHook(
    () => useComposerVoice({ sessionId: 'slot-a', inputRef, setInput: () => {}, pushToTalk: true }),
    { wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider> },
  )
}

beforeEach(() => {
  _resetMicOwner()
  fx.engine.start.mockClear()
  fx.keyVoice = null
})

describe('useComposerVoice: the key starts provisionally, the mic button does not', () => {
  it('the key start is provisional and the key driver gets the engine confirm', async () => {
    mount()
    await act(async () => { await fx.keyVoice?.start() })
    expect(fx.engine.start).toHaveBeenCalledWith({ provisional: true })
    expect(fx.keyVoice?.confirm).toBe(fx.engine.confirm)
  })

  it('the mic button start reports at once', async () => {
    const { result } = mount()
    await act(async () => { await result.current.startVoice() })
    expect(fx.engine.start).toHaveBeenCalledWith({ provisional: false })
  })
})
