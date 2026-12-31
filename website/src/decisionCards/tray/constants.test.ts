import { describe, it, expect } from 'vitest'
import * as C from './constants'
import { computerPace, letGoPace, phonePace, switchPace } from './pace'
import { SETTLE_EASE, SETTLE_IN_SECS, gestureSettle, tapSettle } from '../../hooks/useDrawerSwipe'
import { SIDEBAR_EASE, SIDEBAR_MS } from '../../utils/sidebarMotion'

// The approved mock's numbers. A change here changes what was approved.
describe('decision tray constants', () => {
  it('holds the done face 600 ms by default, never less than its 250 ms entrance', () => {
    expect(C.HOLD_MS).toBe(600)
    expect(C.HOLD_MIN_MS).toBe(250)
    expect(C.holdFor()).toBe(600)
    expect(C.holdFor(100)).toBe(250)
    expect(C.holdFor(900)).toBe(900)
  })

  it('draws the tick only after the old content is gone, and lifts the text over its last 60 ms', () => {
    expect(C.CONTENT_OUT_MS).toBe(70)
    expect(C.TICK_DELAY_MS).toBe(C.CONTENT_OUT_MS)
    expect(C.TICK_DRAW_MS).toBe(160)
    const tickEnd = C.TICK_DELAY_MS + C.TICK_DRAW_MS
    expect(tickEnd - C.ANSWER_DELAY_MS).toBe(60)
    expect(C.SENT_LINE_DELAY_MS + C.TEXT_IN_MS).toBe(C.HOLD_MIN_MS)
  })

  it('flies for 520 ms at -15 degrees while the row closes in 260 ms', () => {
    expect(C.FLIGHT_MS).toBe(520)
    expect(C.FLIGHT_TILT_DEG).toBe(-15)
    expect(C.SLIDE_MS).toBe(260)
    expect(C.SLIDE_MS).toBeLessThan(C.FLIGHT_MS)
  })

  it('keeps the page\'s sizes and easing', () => {
    expect([C.SMALL_W, C.SMALL_H, C.OPEN_W]).toEqual([164, 96, 420])
    expect([C.EDGE_FADE_PX, C.GAP, C.TRAY_CAP]).toEqual([28, 10, 960])
    expect(C.SHIFT_MS).toBe(260)
    expect(C.EASE_GROW).toEqual([0.32, 0, 0.24, 1])
  })

  it('goes to the next card on the sidebar\'s curve, and brings it in after an answer as before (owner, 12-27)', () => {
    expect(switchPace(false)).toMatchObject({ ms: SIDEBAR_MS, ease: SIDEBAR_EASE })
    expect(switchPace(true)).toMatchObject({ ms: 290, ease: SETTLE_EASE })
    // Nine tenths of the way in no more time than the whole of it took before.
    expect(switchPace(true).curve(130 / 290)).toBeGreaterThan(0.9)
    expect(letGoPace(280, -3).ms).toBeCloseTo(gestureSettle(0, 280, -3).secs * 1000, 5)
    expect(letGoPace(280, -0.1).ms).toBe(290)
    expect(C.ROW_CLOSES_MS).toBe(190)
  })

  it('opens and closes a card as the sidebar of the same page does', () => {
    expect(phonePace(true)).toMatchObject({ ms: SETTLE_IN_SECS * 1000, ease: SETTLE_EASE })
    const shut = tapSettle(false)
    expect(phonePace(false)).toMatchObject({ ms: shut.secs * 1000, ease: shut.ease })
    for (const opens of [true, false]) expect(computerPace(opens)).toMatchObject({ ms: SIDEBAR_MS, ease: SIDEBAR_EASE })
  })
})
