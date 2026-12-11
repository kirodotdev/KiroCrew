import type { UIEvent } from 'react'

/**
 * What the rails' scroll regions (the main rail and phone drawer in
 * `navRail.tsx`, the phone rail in `adaptiveMobileRail.tsx`) add so they only
 * ever scroll up and down.
 *
 * `overflow-x-hidden` alone is not enough on iPhone and iPad: WebKit lets a
 * finger pan the hidden axis of an element that scrolls on the other one
 * whenever a child is even a few pixels wider than the region, so the list
 * can slide sideways under the finger. `touch-pan-y` hands the browser vertical
 * pans only. A horizontal move stays with the page's own gestures (the
 * drawer's swipe to close, a row's touch-hold reorder).
 */
export const RAIL_SCROLLER_TOUCH_CLS = 'touch-pan-y'

/**
 * The regions' scroll handler: a sideways offset that arrived some other way
 * (focus or scroll-into-view moves both axes and ignores `overflow-x-hidden`)
 * goes back to 0, because no finger can move it back under `touch-pan-y`.
 */
export function keepRailScrollLeftAtZero(e: UIEvent<HTMLElement>) {
  if (e.currentTarget.scrollLeft !== 0) e.currentTarget.scrollLeft = 0
}
