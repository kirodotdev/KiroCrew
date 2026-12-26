import { describe, it, expect } from 'vitest'
import * as C from './constants'

// The approved mock's numbers. A change here changes what was approved.
describe('decision tray constants', () => {
  it('holds the done face 600 ms by default, never less than its 250 ms entrance', () => {
    expect(C.HOLD_MS).toBe(600)
    expect(C.HOLD_MIN_MS).toBe(250)
    expect(C.DONE_ENTRANCE_MS).toBe(C.HOLD_MIN_MS)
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
    expect(C.SENT_LINE_DELAY_MS + C.TEXT_IN_MS).toBe(250)
  })

  it('flies for 520 ms at -15 degrees while the row closes in 260 ms', () => {
    expect(C.FLIGHT_MS).toBe(520)
    expect(C.FLIGHT_TILT_DEG).toBe(-15)
    expect(C.SLIDE_MS).toBe(260)
    expect(C.SLIDE_MS).toBeLessThan(C.FLIGHT_MS)
  })

  it('keeps the page\'s sizes and easing', () => {
    expect([C.SMALL_W, C.SMALL_H, C.SMALL_W_NARROW, C.OPEN_W]).toEqual([164, 96, 132, 420])
    expect([C.EDGE_FADE_PX, C.GAP, C.TRAY_CAP, C.NARROW_MAX]).toEqual([28, 10, 960, 520])
    expect([C.OPEN_MS, C.CLOSE_MS, C.SWITCH_MS]).toEqual([260, 210, 300])
    expect(C.EASE_GROW).toEqual([0.32, 0, 0.24, 1])
  })
})
