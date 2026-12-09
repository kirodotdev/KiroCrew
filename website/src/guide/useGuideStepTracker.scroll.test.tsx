/** The tracker keeps a control it points at inside the sideways strip that holds it. */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, cleanup, render, renderHook } from '@testing-library/react'
import { uiLocation } from '../uiLocations/uiLocation'
import type { GuideStepPlan } from './guideActions'
import { GUIDE_FOUND_RETRY_MS, GUIDE_TRACK_TICK_MS, clippedSideways, useGuideStepTracker } from './useGuideStepTracker'

const box = (left: number, width: number) => ({ top: 10, left, width, height: 44, right: left + width, bottom: 54, x: left, y: 10, toJSON: () => ({}) }) as DOMRect

/** A 390px strip that scrolls sideways, holding the gear at *left*. */
function strip(left: number) {
  const { getByTestId } = render(
    <div data-testid="strip" style={{ overflowX: 'auto' }}>
      <button data-testid="gear" {...uiLocation('memory.settings-tab')}>⚙</button>
    </div>,
  )
  const gear = getByTestId('gear')
  getByTestId('strip').getBoundingClientRect = () => box(0, 390)
  let at = left
  gear.getBoundingClientRect = () => box(at, 44)
  const scroll = vi.fn()
  gear.scrollIntoView = scroll
  return { gear, scroll, moveTo: (x: number) => { at = x } }
}

const step: GuideStepPlan = { target: { kind: 'location', id: 'memory.settings-tab' }, complete: { kind: 'ack' }, textKey: 'components.guideLayer.next' }
const track = () => renderHook(() => useGuideStepTracker({ stepId: 's', step, enabled: true, suppressMissing: false, reduceMotion: true, onObserved: () => true, onMissing: () => true }))

afterEach(() => { cleanup(); vi.useRealTimers() })

describe('a target in a sideways-scrolling strip', () => {
  it('knows when the strip cuts it off', () => {
    const { gear, moveTo } = strip(400)
    expect(clippedSideways(gear)).toBe(true)
    moveTo(300)
    expect(clippedSideways(gear)).toBe(false)
  })

  it('is brought back into the strip when the strip scrolls it out again', () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'setTimeout', 'Date', 'requestAnimationFrame'] })
    const { scroll, moveTo } = strip(300)
    track()
    expect(scroll).toHaveBeenCalledTimes(1)
    // In view: never scrolled again, however long the step stays.
    act(() => { vi.advanceTimersByTime(GUIDE_FOUND_RETRY_MS * 3) })
    expect(scroll).toHaveBeenCalledTimes(1)
    // The strip was drawn again with the gear past its right edge.
    moveTo(400)
    act(() => { vi.advanceTimersByTime(GUIDE_TRACK_TICK_MS * 2) })
    expect(scroll).toHaveBeenLastCalledWith({ block: 'nearest', inline: 'center', behavior: 'auto' })
    const calls = scroll.mock.calls.length
    // Still cut off (the person scrolled it away): at most once per retry gap.
    act(() => { vi.advanceTimersByTime(GUIDE_FOUND_RETRY_MS / 2) })
    expect(scroll.mock.calls.length).toBe(calls)
  })
})
