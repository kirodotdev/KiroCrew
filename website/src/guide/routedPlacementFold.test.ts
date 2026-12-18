/**
 * A routed guide placement is judged by its destination's layout. At a 669px
 * fold the chat route takes the two-pane (desktop) form, but every other route
 * keeps the phone form below 768px (lib/touchLayoutForm). A guide started on
 * folded chat for a control on /artifacts must not claim the desktop placement
 * there: the artifacts page opens in the phone form, which does not draw it.
 * A placement that stays on the page (route null) keeps the current form.
 */
import { describe, it, expect, beforeAll, afterAll } from 'vitest'
import { FOLD_TWO_PANE_QUERY } from '../hooks/useViewportSegments'
import { GUIDE_BUILD_DIGEST, GUIDE_PLANS } from '../uiLocations/guidePlans.gen'
import { guideClaimPlacements, resolveGuideAction, currentGuideViewport } from './guideActions'

const media = { width: 669, folded: true }
let savedMatchMedia: typeof window.matchMedia
let savedPath: string

beforeAll(() => {
  savedMatchMedia = window.matchMedia
  savedPath = window.location.pathname
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: (q: string) => ({
      get matches() {
        if (q === FOLD_TWO_PANE_QUERY || q.includes('viewport-segments')) return media.folded && media.width >= 640
        const max = /max-width:\s*(\d+)px/.exec(q)
        return max ? media.width <= Number(max[1]) : false
      },
      media: q,
      addEventListener: () => {}, removeEventListener: () => {},
      addListener: () => {}, removeListener: () => {},
    }),
  })
  window.history.pushState({}, '', '/chat')
})

afterAll(() => {
  Object.defineProperty(window, 'matchMedia', { configurable: true, writable: true, value: savedMatchMedia })
  window.history.pushState({}, '', savedPath)
})

const show = (location_id: string) => ({ id: 'ui.show', params: { location_id }, build_digest: GUIDE_BUILD_DIGEST })

describe('a routed placement from folded chat', () => {
  it('the chat route reads desktop at the 669px fold (the premise)', () => {
    expect(currentGuideViewport()).toBe('desktop')
  })

  it('does not claim a desktop-only placement on /artifacts, which opens in the phone form', () => {
    const plan = GUIDE_PLANS['artifacts.add-menu']
    expect(plan.placements.map(p => [p.viewport, p.route])).toEqual([['desktop', '/artifacts']])
    expect(guideClaimPlacements([show('artifacts.add-menu')])).toEqual([null])
    expect(resolveGuideAction(show('artifacts.add-menu'))).toEqual({ ok: false, reason: 'location_not_on_this_screen' })
  })

  it('a placement that stays on the page keeps the current (desktop) form', () => {
    const desktop = GUIDE_PLANS['shell.report-problem'].placements.find(p => p.viewport === 'desktop')!
    expect(desktop.route).toBeNull()
    expect(guideClaimPlacements([show('shell.report-problem')])).toEqual(['desktop'])
  })
})
