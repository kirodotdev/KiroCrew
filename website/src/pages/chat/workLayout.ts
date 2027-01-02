import { useEffect, useState } from 'react'

/**
 * How the work container (a chat or a Bot, with its side panel) and the lists share a window.
 * `C` is the work container's width: the window minus the rail, the gaps, and the list while
 * the list is docked. The numbers are the container-types spec (section 4).
 */

/** The gap between containers and to the window edge (`--g` in design-tokens.css). */
export const GAP_PX = 4
/** The panel never gets less than this, and a drag under half of it closes it. */
export const PANE_MIN_W = 320
export const PANE_COLLAPSE_BELOW_W = 160
/** Resting width: a share of C, kept between 320 and 560. */
export const PANE_DEFAULT_SHARE = 0.4
export const PANE_DEFAULT_MAX_W = 560
/** The most a person can drag it to, as a share of C. */
export const PANE_MAX_SHARE = 0.75
/** The chat keeps at least this much beside the panel; the panel gives way first, down to its minimum. */
export const CHAT_MIN_W = 480
/** Below this C the list folds into the rail: with the panel open, and with it closed. */
export const FOLD_LIST_BELOW_PANE_OPEN = 800
export const FOLD_LIST_BELOW_PANE_CLOSED = 480
/** Below this C (chat 400 + panel 320) the box shows one view at a time. */
export const ONE_VIEW_BELOW = 720

/** How long after a layout change (a resize crossing one-view, or the phone form) a panel open/close
 *  edge is taken as the layout's own doing, not a person's toggle. */
export const LAYOUT_SETTLE_MS = 1000

/**
 * The one-view page to show when the panel's open flag flips, or null to leave it. Only a person's
 * toggle while ALREADY in one-view moves it (open shows the panel, close returns to chat). A flip
 * within LAYOUT_SETTLE_MS of a layout change (the window crossing into or out of one-view) never does:
 * the chat stays the main view and the panel stays open in state, offered by the switch.
 */
export function viewAfterPanelEdge(
  oneView: boolean, wasOpen: boolean, open: boolean, view: 'chat' | 'panel' | 'list', sinceLayoutChangeMs: number,
): 'chat' | 'panel' | null {
  if (!oneView || wasOpen === open || sinceLayoutChangeMs < LAYOUT_SETTLE_MS) return null
  if (open) return 'panel'
  return view === 'panel' ? 'chat' : null
}

/** C with the list folded away (the window minus rail and the two outer gaps). */
export function workWidthWithoutList(winW: number, insetX: number, railW: number): number {
  return winW - insetX - railW - 2 * GAP_PX
}

/** C while the list is docked. */
export function workWidthWithList(winW: number, insetX: number, railW: number, listW: number): number {
  return workWidthWithoutList(winW, insetX, railW) - listW - GAP_PX
}

/** The panel's resting width for a container of width `C`. */
export function paneDefaultWidth(C: number): number {
  return Math.max(PANE_MIN_W, Math.min(PANE_DEFAULT_MAX_W, Math.round(C * PANE_DEFAULT_SHARE), C - CHAT_MIN_W))
}

/** The widest the panel may be: 75% of C, and never so wide that the chat keeps less than 480. */
export function paneCeiling(C: number): number {
  return Math.max(PANE_MIN_W, Math.min(Math.round(C * PANE_MAX_SHARE), C - CHAT_MIN_W))
}

/** Whether the list folds into the rail, from C measured with the list docked. */
export function shouldFoldList(C: number, paneOpen: boolean): boolean {
  return C < (paneOpen ? FOLD_LIST_BELOW_PANE_OPEN : FOLD_LIST_BELOW_PANE_CLOSED)
}

/** The window's inner width, kept live. */
export function useWindowWidth(): number {
  const [w, setW] = useState(() => (typeof window === 'undefined' ? 0 : window.innerWidth))
  useEffect(() => {
    const on = () => setW(window.innerWidth)
    window.addEventListener('resize', on)
    return () => window.removeEventListener('resize', on)
  }, [])
  return w
}
