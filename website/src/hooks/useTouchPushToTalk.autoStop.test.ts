import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CANCEL_THRESHOLD_PX, useTouchPushToTalk } from './useTouchPushToTalk'
import { type VoiceControls } from './usePushToTalk'
import { MAX_HOLD_MS, savePttConfig, type PttConfig } from '../lib/pushToTalk'

/**
 * A hold whose capture ends on its own: the browser ended or muted the track
 * (`watchTrackHealth`), or another surface stopped it. The transport has
 * already committed, so the transcript is draining; the gesture's own teardown
 * must not `cancel()` it away. A discard the person or the system makes still
 * does.
 */

/** A recording-state-tracking stand-in for useVoiceInput. */
function makeVoice(overrides: Partial<VoiceControls> = {}) {
  const calls: string[] = []
  const v: VoiceControls & { calls: string[] } = {
    calls,
    recording: false,
    start: vi.fn(() => { calls.push('start'); v.recording = true }),
    stop: vi.fn(() => { calls.push('stop'); v.recording = false }),
    cancel: vi.fn(() => { calls.push('cancel'); v.recording = false }),
    ...overrides,
  }
  return v
}

const HYBRID: PttConfig = { enabled: true, mode: 'hybrid', binding: { code: 'AltRight' }, holdMs: 500, pointerHold: false, pointerHoldMs: 500 }

let target: HTMLButtonElement

const ORIGIN_Y = 400

function pointer(type: string, init: PointerEventInit = {}) {
  act(() => {
    target.dispatchEvent(new PointerEvent(type, {
      pointerId: 1, pointerType: 'touch', isPrimary: true,
      bubbles: true, cancelable: true, clientX: 100, clientY: ORIGIN_Y, ...init,
    }))
  })
}
const down = () => pointer('pointerdown')
const up = (init?: PointerEventInit) => pointer('pointerup', init)
const passThreshold = () => act(() => { vi.advanceTimersByTime(HYBRID.holdMs) })

/** The transport ended capture on its own: `recording` drops with no call through the controls. */
const captureEndsOnItsOwn = (voice: VoiceControls) => act(() => { voice.recording = false })

function mountDetachable(voice: VoiceControls) {
  return renderHook(
    ({ el }: { el: HTMLElement | null }) => useTouchPushToTalk(voice, { target: el }),
    { initialProps: { el: target as HTMLElement | null } },
  )
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  savePttConfig(HYBRID)
  target = document.createElement('button')
  document.body.appendChild(target)
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  target.remove()
})

describe('useTouchPushToTalk: a capture that ended on its own mid-hold', () => {
  // The hold bar unmounts when `recording` drops while a draft is in the composer
  // (voice.ts suspends hold mode for a draft), so this teardown follows every
  // auto-stop that already produced a partial. It must leave the drain alone.
  it('is not cancelled when the target detaches', () => {
    const voice = makeVoice()
    const { result, rerender } = mountDetachable(voice)
    down()
    passThreshold()
    expect(result.current.holding).toBe(true)

    captureEndsOnItsOwn(voice)
    rerender({ el: null })

    expect(voice.calls).toEqual(['start'])
    expect(result.current.phase).toBe('idle')
    expect(result.current.owns).toBe(false)
  })

  it('is not cancelled by a plain release after it', () => {
    const voice = makeVoice()
    const { result } = mountDetachable(voice)
    down()
    passThreshold()

    captureEndsOnItsOwn(voice)
    up()

    expect(voice.calls).toEqual(['start'])
    expect(result.current.phase).toBe('idle')
    expect(result.current.owns).toBe(false)
  })

  it('is not cancelled by the hard cap either', () => {
    const voice = makeVoice()
    const { result } = mountDetachable(voice)
    down()
    passThreshold()

    captureEndsOnItsOwn(voice)
    act(() => { vi.advanceTimersByTime(MAX_HOLD_MS) })

    expect(voice.calls).toEqual(['start'])
    expect(result.current.phase).toBe('idle')
  })

  // Leaving the drain alone is for a teardown nobody chose. A release in the
  // cancel zone is the person throwing the speech away, and the bar is still
  // there to take it when no partial has reached the composer yet.
  it('is still discarded by a release in the cancel zone', () => {
    const voice = makeVoice()
    const { result } = mountDetachable(voice)
    down()
    passThreshold()

    captureEndsOnItsOwn(voice)
    up({ clientY: ORIGIN_Y - CANCEL_THRESHOLD_PX })

    expect(voice.calls).toEqual(['start', 'cancel'])
    expect(result.current.phase).toBe('idle')
    expect(result.current.owns).toBe(false)
  })

  // The system took the gesture: the person never released, so nothing they
  // said was chosen to be kept.
  it('is still discarded on pointercancel', () => {
    const voice = makeVoice()
    const { result } = mountDetachable(voice)
    down()
    passThreshold()

    captureEndsOnItsOwn(voice)
    pointer('pointercancel')

    expect(voice.calls).toEqual(['start', 'cancel'])
    expect(result.current.phase).toBe('idle')
  })

  // A press that never became a hold is not a recording the person asked for, so
  // a tap keeps its discard even when capture ended on its own under it.
  it('still discards a tap whose capture ended before the hold threshold', () => {
    const voice = makeVoice()
    const { result } = mountDetachable(voice)
    down()
    expect(result.current.phase).toBe('arming')

    captureEndsOnItsOwn(voice)
    up()

    expect(voice.calls).toEqual(['start', 'cancel'])
    expect(result.current.bar).toBe('tap-too-short')
  })

  it('still discards a press that never became a hold when the target detaches', () => {
    const voice = makeVoice()
    const { rerender } = mountDetachable(voice)
    down()

    captureEndsOnItsOwn(voice)
    rerender({ el: null })

    expect(voice.calls).toEqual(['start', 'cancel'])
  })

  // The one case that looks the same from `recording` alone: capture never began
  // because the startup is still in flight. Only `cancel()` can end that window,
  // so the teardown must keep cancelling it.
  it('still cancels a startup that is pending when the target detaches', () => {
    const voice = makeVoice({ start: vi.fn(() => new Promise<void>(() => {})) })
    const { rerender } = mountDetachable(voice)
    down()
    passThreshold()
    expect(voice.recording).toBe(false)

    rerender({ el: null })

    expect(voice.cancel).toHaveBeenCalledTimes(1)
    expect(voice.stop).not.toHaveBeenCalled()
  })
})
