import { useLayoutEffect } from 'react'
import { FOLD_TWO_PANE_QUERY } from '../hooks/useViewportSegments'
import { isChatRoute } from './chatRoute'
import { appPathname } from './basePath'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { registerModuleStateReset } from './moduleStateReset'

/** The width the phone form ends at; `useIsMobile` re-exports it. Kept here, in
 *  a module tests do not stub. */
export const MOBILE_BREAKPOINT = 768

/** Fired on `window` when the route changes (shell/appShell.tsx), so `useIsMobile`
 *  re-reads the form: the fold's two-pane form depends on the route. */
export const LAYOUT_ROUTE_CHANGED_EVENT = 'mc:layout-route-changed'

/** Fire LAYOUT_ROUTE_CHANGED_EVENT when `pathname` changes, from a layout
 *  effect: `useIsMobile` re-reads the form and React re-renders before the new
 *  route paints, so it never paints once in the old route's form. */
export function useLayoutRouteSignal(pathname: string): void {
  useLayoutEffect(() => { window.dispatchEvent(new Event(LAYOUT_ROUTE_CHANGED_EVENT)) }, [pathname])
}

export const TOUCH_LAYOUT_KEY = 'kc-touch-layout'
export const TOUCH_LAYOUT_CHOICES = ['auto', 'phone', 'desktop'] as const
export type TouchLayoutChoice = (typeof TOUCH_LAYOUT_CHOICES)[number]
/** Fired on `window` after the choice changes, so `useIsMobile` re-reads the form at once. */
export const TOUCH_LAYOUT_CHANGED_EVENT = 'mc:touch-layout-changed'

// The choice a write could not save (site storage blocked or full). It wins over
// whatever storage still holds, so the pick applies to this page; the next write
// that lands clears it and storage is the source again.
let unsavedChoice: TouchLayoutChoice | null = null

/** The saved choice; anything missing or unknown reads as Automatic. */
export function readTouchLayoutChoice(): TouchLayoutChoice {
  const stored = safeGetItem(TOUCH_LAYOUT_KEY)
  return unsavedChoice ?? TOUCH_LAYOUT_CHOICES.find(choice => choice === stored) ?? 'auto'
}

export function saveTouchLayoutChoice(choice: TouchLayoutChoice) {
  unsavedChoice = safeSetItem(TOUCH_LAYOUT_KEY, choice) ? null : choice
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(TOUCH_LAYOUT_CHANGED_EVENT))
}

/** Test seam: storage holds the choice again, as at load. */
export function __resetTouchLayoutFormForTests(): void {
  unsavedChoice = null
}
registerModuleStateReset(__resetTouchLayoutFormForTests)

/** Coarse primary pointer that cannot hover: the devices the choice applies to. */
export function isTouchFirst(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(pointer: coarse)').matches && window.matchMedia('(hover: none)').matches
}

/**
 * The layout form a touch-first device asks for: the person's own "Touch screen
 * layout" choice, else the browser's own mobile/desktop mode rather than the
 * window's width.
 *
 * A reported fold at 640px and wider returns `false` (the two-pane form) on the
 * chat route, on any device, ahead of the browser's mode. Only the person's own
 * Phone layout choice comes before it. Every other route keeps the unfolded
 * rule: below 768px only the chat shell takes the two-pane form
 * (rfc-foldable-viewport-segments, "Which poses switch"). A flat foldable reports no fold, so it keeps the rule
 * below.
 *
 * A touch-first device is one whose primary pointer is coarse AND cannot hover.
 * On it the browser already knows which form the person wants: a phone browser
 * reports itself as mobile, its "Request desktop site" toggle (and iPad Safari
 * by default) reports desktop. Width alone got this wrong on a wide phone: an
 * unfolded foldable in landscape is ~950px wide, past the 768px breakpoint, and
 * got the desktop form with none of the phone's touch drawers.
 *
 * A home-screen web app or an in-app browser has no such toggle, so Settings >
 * Display > View offers the same choice (Automatic, Phone layout, Desktop layout
 * on wide screens). It is saved on this browser only and read only here, after
 * the touch-first test, so a computer with a mouse keeps the width breakpoint.
 *
 * Returns `true` (phone form) for the Phone choice, or on Automatic for a
 * mobile-mode browser. Returns `null` (the width breakpoint decides, as before)
 * for everything else, including the Desktop choice and a desktop-mode browser:
 * both get the desktop form from 768px up and keep the phone form below it.
 */
export function touchFirstForm(pathname?: string): boolean | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null
  if (isTouchFirst() && readTouchLayoutChoice() === 'phone') return true
  // The path is read only past the browser guard: appPathname() reads window.location.
  if (isChatRoute(pathname ?? appPathname()) && window.matchMedia(FOLD_TWO_PANE_QUERY).matches) return false
  return touchFirstUnfoldedForm()
}

/** `touchFirstForm` as it reads with no fold reported: the touch-first rule alone. */
function touchFirstUnfoldedForm(): true | null {
  if (!isTouchFirst()) return null
  const choice = readTouchLayoutChoice()
  if (choice !== 'auto') return choice === 'phone' ? true : null
  // Mobile mode promotes to the phone form at any width. Desktop mode leaves
  // the width to decide: below 768px (iPad Split View or Slide Over, a tablet
  // in multi-window) the desktop top bar's collapse ladder has no rungs, so
  // those windows keep the phone form they had.
  return browserReportsMobile() ? true : null
}

/** The browser's own mobile/desktop mode: User-Agent Client Hints where the
 *  browser has them, else the `Mobile` token every phone browser's UA string
 *  carries (and its desktop-site mode drops). */
export function browserReportsMobile(): boolean {
  if (typeof navigator === 'undefined') return false
  const hinted = (navigator as Navigator & { userAgentData?: { mobile?: unknown } }).userAgentData?.mobile
  if (typeof hinted === 'boolean') return hinted
  return /\bMobile\b/.test(navigator.userAgent || '')
}
