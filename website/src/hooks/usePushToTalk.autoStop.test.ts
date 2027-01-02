import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { usePushToTalk, type VoiceControls } from './usePushToTalk'
import { savePttConfig, type PttConfig } from '../lib/pushToTalk'

/**
 * A keyboard hold whose capture ends on its own: the browser ended or muted the
 * track (`watchTrackHealth`). The transport has already committed, so the
 * transcript is draining; the key's release must not `cancel()` it away. The
 * touch gesture keeps the same rule (`useTouchPushToTalk.autoStop.test.ts`).
 */

/** A recording-state-tracking stand-in for useVoiceInput. */
function makeVoice() {
  const calls: string[] = []
  const v: VoiceControls & { calls: string[] } = {
    calls,
    recording: false,
    start: vi.fn(() => { calls.push('start'); v.recording = true }),
    stop: vi.fn(() => { calls.push('stop'); v.recording = false }),
    cancel: vi.fn(() => { calls.push('cancel'); v.recording = false }),
  }
  return v
}

const HYBRID: PttConfig = { enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }

function key(type: 'keydown' | 'keyup') {
  act(() => {
    document.dispatchEvent(new KeyboardEvent(type, { code: 'AltRight', altKey: type === 'keydown', bubbles: true, cancelable: true }))
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  savePttConfig(HYBRID)
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
})

/** A hold whose capture went live, as the composer re-renders on `recording`. */
function holdWithLiveCapture(voice: ReturnType<typeof makeVoice>) {
  const hook = renderHook(({ v }) => usePushToTalk({ ...v }), { initialProps: { v: voice } })
  key('keydown')
  hook.rerender({ v: voice })
  act(() => { vi.advanceTimersByTime(HYBRID.holdMs) })
  expect(hook.result.current.holding).toBe(true)
  return hook
}

describe('keyboard hold whose capture ended on its own', () => {
  it('releases without cancelling the draining transcript', () => {
    const voice = makeVoice()
    const hook = holdWithLiveCapture(voice)

    voice.recording = false
    hook.rerender({ v: voice })
    key('keyup')

    expect(voice.calls).toEqual(['start'])
    expect(hook.result.current.phase).toBe('idle')
  })

  it('still stops a hold whose capture is live', () => {
    const voice = makeVoice()
    holdWithLiveCapture(voice)

    key('keyup')

    expect(voice.calls).toEqual(['start', 'stop'])
  })

  it('still cancels the next press that never went live', () => {
    const voice = makeVoice()
    const hook = holdWithLiveCapture(voice)
    voice.recording = false
    hook.rerender({ v: voice })
    key('keyup')

    // The next press's startup is swallowed: nothing goes live, so its release
    // aborts it, and the first press's capture does not count for it.
    voice.start = vi.fn(() => { voice.calls.push('start') })
    hook.rerender({ v: voice })
    key('keydown')
    act(() => { vi.advanceTimersByTime(HYBRID.holdMs) })
    key('keyup')

    expect(voice.calls.slice(1)).toEqual(['start', 'cancel'])
  })
})
