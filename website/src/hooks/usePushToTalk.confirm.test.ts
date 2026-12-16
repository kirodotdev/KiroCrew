import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { usePushToTalk, type VoiceControls } from './usePushToTalk'
import { savePttConfig, type PttConfig } from '../lib/pushToTalk'

/**
 * Which presses confirm the capture they opened (#53821).
 *
 * The key opens capture on its keydown, so a failure can arrive before the
 * press is known to be a recording. `confirm` is how the key says it was one:
 * a hold past the cutoff, or a tap that turns dictation on. A press discarded
 * before the cutoff (a shortcut such as Option+Left Arrow, or a tap in
 * hold-only mode) never confirms, so its failure goes unreported.
 */
function makeVoice() {
  const calls: string[] = []
  const v: VoiceControls & { calls: string[] } = {
    calls,
    recording: false,
    start: vi.fn(() => { calls.push('start'); v.recording = true }),
    stop: vi.fn(() => { calls.push('stop'); v.recording = false }),
    cancel: vi.fn(() => { calls.push('cancel'); v.recording = false }),
    confirm: vi.fn(() => { calls.push('confirm') }),
  }
  return v
}

const MAC_ALT_RIGHT: PttConfig = { enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500 }

function down(code: string, init: KeyboardEventInit = {}) {
  act(() => {
    document.dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true, ...init }))
  })
}
function up(code: string, init: KeyboardEventInit = {}) {
  act(() => {
    document.dispatchEvent(new KeyboardEvent('keyup', { code, bubbles: true, ...init }))
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  savePttConfig(MAC_ALT_RIGHT)
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
})

describe('push-to-talk confirms only a press that became a recording', () => {
  it('Option+Left Arrow before the cutoff discards without confirming', () => {
    const voice = makeVoice()
    renderHook(() => usePushToTalk(voice))
    down('AltRight', { altKey: true })
    act(() => { vi.advanceTimersByTime(150) })
    down('ArrowLeft', { altKey: true })
    up('ArrowLeft', { altKey: true })
    up('AltRight')
    act(() => { vi.advanceTimersByTime(1000) })
    expect(voice.calls).toEqual(['start', 'cancel'])
  })

  it('a hold past the cutoff confirms once, at the cutoff', () => {
    const voice = makeVoice()
    renderHook(() => usePushToTalk(voice))
    down('AltRight', { altKey: true })
    act(() => { vi.advanceTimersByTime(499) })
    expect(voice.confirm).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    up('AltRight')
    expect(voice.calls).toEqual(['start', 'confirm', 'stop'])
  })

  it('a tap that turns dictation on confirms', () => {
    const voice = makeVoice()
    renderHook(() => usePushToTalk(voice))
    down('AltRight', { altKey: true })
    act(() => { vi.advanceTimersByTime(120) })
    up('AltRight')
    expect(voice.calls).toEqual(['start', 'confirm'])
    expect(voice.recording).toBe(true)
  })

  it('unmounting while the press is still arming discards, even with a startup pending', () => {
    const voice = makeVoice()
    // A startup that has not settled yet: the producer's promise is pending.
    voice.start = vi.fn(() => { voice.calls.push('start'); voice.recording = true; return new Promise<void>(() => {}) })
    const hook = renderHook(() => usePushToTalk(voice))
    down('AltRight', { altKey: true })
    act(() => { vi.advanceTimersByTime(150) })
    hook.unmount()
    expect(voice.calls).toEqual(['start', 'cancel'])
  })

  it('a tap in hold-only mode discards without confirming', () => {
    savePttConfig({ ...MAC_ALT_RIGHT, mode: 'ptt' })
    const voice = makeVoice()
    renderHook(() => usePushToTalk(voice))
    down('AltRight', { altKey: true })
    up('AltRight')
    expect(voice.calls).toEqual(['start', 'cancel'])
  })
})
