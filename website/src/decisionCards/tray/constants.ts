/**
 * Every number the decision tray's layout and motion use, in one place.
 *
 * Taken from the approved mock of the flat tray (`index-approved-20261214T0018Z.html`,
 * its `T3`, `FLY` and stylesheet values). A change here changes what was approved, so
 * each value names where it came from.
 */

/** A cubic Bézier as Framer Motion takes it. */
export type Bezier = readonly [number, number, number, number]

// ── Easing ──
/** The mock's `EASE_GROW`: open, close, the row closing behind a card that left. */
export const EASE_GROW: Bezier = [0.32, 0, 0.24, 1]
/** The tick's stroke: an ease-out that starts fast (`doneIn`). */
export const EASE_TICK: Bezier = [0.3, 0.7, 0.4, 1]

// ── Open and close (T3) ──
export const OPEN_MS = 260
export const CLOSE_MS = 210
/** One card closing while another opens (`T3.sw`). */
export const SWITCH_MS = 300
/** The open card growing to show all its evidence, and back. */
export const STRETCH_MS = 200
/** The cards beside a phone's open card fade in once it is open, and out as it closes. */
export const PEEK_IN_MS = 200
export const PEEK_OUT_MS = 68
/** A phone's resting row fades out under an open card and back in as it closes. */
export const ROW_FADE_MS = 150
/** Minimize to the pill and back (`T3.min`). */
export const MIN_MS = 300
/** Minimize to the top bar and back: the whole height of the page, so a little longer. */
export const TO_BAR_MS = 380

// ── The done face (`doneIn`, notes §14-16) ──
/** The open face fades out in this long after Send (`T3.colOut`). */
export const CONTENT_OUT_MS = 70
/** The old content's opacity on its last frames: it goes from there to none when the tick starts. */
export const CONTENT_OUT_LAST = 0.12
/** The tick starts drawing once the old content is gone. */
export const TICK_DELAY_MS = CONTENT_OUT_MS
export const TICK_DRAW_MS = 160
/** The answer and the 'sent to' line rise in over the tick's last 60 ms. */
export const TEXT_IN_MS = 75
export const ANSWER_DELAY_MS = TICK_DELAY_MS + 100
export const SENT_LINE_DELAY_MS = TICK_DELAY_MS + 105
/** The rise of the two text lines, in px. */
export const TEXT_RISE_PX = 5
/** Where the entrance ends: the shortest hold there can be. */
export const DONE_ENTRANCE_MS = SENT_LINE_DELAY_MS + TEXT_IN_MS
/** How long the done face shows, counted from Send (`READ`). */
export const HOLD_MS = 600
export const HOLD_MIN_MS = 250

// ── The flight (`FLY`) ──
export const FLIGHT_MS = 520
/** The tilt the card takes on its way (`ROT`), in degrees. */
export const FLIGHT_TILT_DEG = -15
/** The row closing the place the card left, from the flight's first frame (`SLIDE`). */
export const SLIDE_MS = 260
/** The page's dimming fades out when the answered card takes off. */
export const SCRIM_OUT_MS = 300

// ── The last card (round 2: `closeTray`, `TRAY_BEAT`, `TRAY_OUT`, `LAND_FX`) ──
/** At the landing the count's last number fades out and a tick fades in. */
export const COUNT_OUT_MS = 50
export const COUNT_TICK_IN_MS = 90
/** The tray leaves once the landing's effect is over and a beat has passed. */
export const TRAY_BEAT_MS = 180
export const TRAY_LEAVES_AFTER_LANDING_MS = 520 + TRAY_BEAT_MS
/**
 * It fades over this long while the room it took under the page closes on the same curve, its
 * top on the room's top, so it sinks with the composer and the chat settles frame by frame
 * (`dockReserve`).
 */
export const TRAY_OUT_MS = 300
export const EASE_TRAY_OUT: Bezier = [0.4, 0, 0.2, 1]
/**
 * The dock's arrival (`T3.arrive`): its room under the page grows over this long on
 * `EASE_DOCK_IN`, the dock rising with the composer as it fades in over the first 70%.
 */
export const DOCK_IN_MS = 260
/**
 * The room's curve as the dock arrives: an even in-out (a sine), so the chat above it moves
 * at most about 1.6 times its average speed. `EASE_GROW` peaks near three times it, which moves a
 * phone's chat some 34 px in one frame under a 140 px dock.
 */
export const EASE_DOCK_IN: Bezier = [0.37, 0, 0.63, 1]
export const DOCK_IN_FADE_SHARE = 0.7

// ── A card that leaves without an answer from here (the pre-flight page's `withdraw`) ──
/** Its frame collapses sideways and fades while its place closes (owner ruling 12-17: it never scales). */
export const WITHDRAW_MS = 220
/** The last card: the tray sinks and fades with it. */
export const WITHDRAW_LAST_SINK_PX = 10
/** The count's pop at the landing (`pop`, strength 3): [scale, offset] steps. */
export const POP_MS = 480
export const POP_STEPS: ReadonlyArray<readonly [number, number]> = [[1, 0], [1.6, 0.28], [0.92, 0.6], [1.04, 0.8], [1, 1]]
/** The landing's burst on the canvas. */
export const BURST_MS = 520
/** The count fades in when the card takes off: [opacity, offset] steps over this long. */
export const COUNT_IN_MS = 200
/** A card of the open size keeps 0.85 of its size until the top of the arc ('late' shape). */
export const LATE_MIN_SCALE = 0.85
/** The size the card lands at: this wide, in px (`sEnd` for the count tile). */
export const LAND_WIDTH_PX = 44
/** No frame of the flight puts an edge of the card closer than this to the window's edge. */
export const FLIGHT_MARGIN_PX = 4

// ── Sizes (the stylesheet) ──
export const SMALL_W = 164
export const SMALL_W_NARROW = 132
export const SMALL_H = 96
/** The open card's width (`W_MAX`). */
export const OPEN_W = 420
/** The tray's widest (`CAP`) and its distance from the area's sides (`SIDE`). */
export const TRAY_CAP = 960
export const TRAY_SIDE = 16
export const TRAY_BOTTOM = 14
/** From the window's bottom edge to a tray that stands over the page (a computer's). */
export const FLOAT_BOTTOM = 20
/** A new card kept back while the owner writes comes out this soon after the box is left, at most. */
export const WAIT_POLL_MS = 250
/** The tray's inner padding: top, right, bottom, left (`.bar-face`). */
export const TRAY_PAD = { top: 20, right: 8, bottom: 10, left: 10 } as const
/** Space between the cards of the row and between the tray's parts (`GAP`). */
export const GAP = 10
/** The left block that holds the count (`.front-tile`). */
export const FRONT_W = 128
export const FRONT_W_NARROW = 112
/**
 * Room the row keeps inside its scroll box at each end, taken back by a negative margin
 * so nothing moves: a card at an end keeps its border ring and shadow, which the scroll
 * box would otherwise cut in a straight line.
 */
export const ROW_BLEED_PX = 8
/** The fade at a clipped end of the row, in px (`--fw`). */
export const EDGE_FADE_PX = 28
/** A screen this narrow or narrower is a phone layout (`narrow()`). */
export const NARROW_MAX = 520
/**
 * On a phone (`NARROW_MAX` or narrower) every size is a share of the screen's width, so no
 * phone width is written down: the open card is `PHONE_OPEN_SHARE` of it, centred. What is
 * left on each side is one neighbour's edge plus one row gap, split as the build plan's
 * 14 : 10 (`phoneRow`). The cards beside the open one are drawn at `PEEK_SCALE` about their
 * bottom centres (the approved mock's `PH_CARD`, `PH_GAP`, `PEEK_S`).
 */
export const PHONE_OPEN_SHARE = 0.86
export const PHONE_GAP_SHARE = 10 / 24
export const PEEK_SCALE = 0.94
/** The Bot's avatar riding the card's top-left edge (`.dk-rider`). */
export const RIDER = { size: 24, left: 8, top: -12, openSize: 30, openLeft: 12, openTop: -13 } as const
/** The pill the tray minimizes to (`.tray.min`). */
export const PILL_H = 32
/** The open card stops this far below the area's top. */
export const OPEN_TOP_ROOM = 8
/** The open card is never taller than this (the list sheet's `min(62vh, 540px)`). */
export const OPEN_MAX_H = 540
export const OPEN_MAX_VH = 0.62

/** The hold to use for *requested* ms: never shorter than the done face's entrance. */
export function holdFor(requested: number = HOLD_MS): number {
  return Math.max(HOLD_MIN_MS, requested)
}
