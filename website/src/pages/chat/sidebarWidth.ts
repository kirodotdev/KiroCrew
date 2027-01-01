/**
 * Sidebar width bounds and the viewport clamp.
 *
 * Deliberately NOT in ChatSidebar: ~20 ChatPage suites replace that module with
 * `{ default, SIDEBAR_MIN, SIDEBAR_MAX }`, so anything else imported from it is
 * `undefined` at run time -- silent for a constant, a crash for a function.
 */
import { safeAreaLeft } from '../../hooks/useDrawerSwipe'
import { leadingEdge } from '../../lib/layoutFormTransition'

export const SIDEBAR_MIN = 180
/** The view ceiling in the list views, which gain nothing from a wider
 *  sidebar. Board view has no view ceiling of its own: it may grow to the
 *  room the window leaves (`sidebarRoomWidth`), which holds every view. */
export const SIDEBAR_MAX = 1400

/**
 * The room the shell has in the leading segment: its width less the
 * inline-start safe-area inset, since the shell grid starts after `p-safe`.
 * `inset` is `safeAreaLeft()` (hooks/useDrawerSwipe.ts) in a left-to-right
 * document.
 */
function foldRoom(segments: readonly { width: number }[], leading: 'left' | 'right', inset: number): number {
  return leadingSegment(segments, leading).width - inset
}

/**
 * The width that ends the sessions list at a reported fold: the shell's room
 * in the leading segment (the right-hand one in a right-to-left document) less
 * the nav rail, floored at `SIDEBAR_MIN`. Segments are listed left to right.
 */
export function foldSidebarWidth(
  { segments, railW, leading, inset = 0 }: { segments: readonly { width: number }[]; railW: number; leading: 'left' | 'right'; inset?: number },
): number {
  return Math.max(SIDEBAR_MIN, foldRoom(segments, leading, inset) - railW)
}

/** Whether the rail must stay compact beside a fold: expanded, it would leave
 *  the shell's room in the leading segment less than `SIDEBAR_MIN`, so the
 *  list would cross the fold. */
export function foldHoldsRailCompact(
  { segments, expandedRailW, leading, inset = 0 }: { segments: readonly { width: number }[]; expandedRailW: number; leading: 'left' | 'right'; inset?: number },
): boolean {
  return foldRoom(segments, leading, inset) < expandedRailW + SIDEBAR_MIN
}

function leadingSegment<T>(segments: readonly T[], leading: 'left' | 'right'): T {
  return leading === 'right' ? segments[segments.length - 1] : segments[0]
}

/**
 * A stored width read back from localStorage: `null` when it is not a usable
 * number or is under `SIDEBAR_MIN`, otherwise the value as saved. It is NOT
 * narrowed to this window: a width saved on a wider window stays in state, and
 * `sidebarPaintWidth` holds it to the current ceiling at render, so widening
 * the window again restores it.
 */
export function parseStoredSidebarWidth(raw: string | null): number | null {
  const n = raw ? parseInt(raw, 10) : NaN
  if (isNaN(n) || n < SIDEBAR_MIN) return null
  return n
}

type SidebarRoom = { winW: number; railW: number; chatMin: number; insetX?: number }

/**
 * The widest the sidebar root may paint: the usable shell row minus the nav
 * rail and a `chatMin` chat pane, floored at `SIDEBAR_MIN`. One rule on
 * both sides of `SIDEBAR_MAX`, so a saved 1400 and a saved 1401 paint the
 * same on a window too narrow for either.
 */
export function sidebarRoomWidth(
  { winW, railW, chatMin, insetX = 0 }: SidebarRoom,
): number {
  return Math.max(SIDEBAR_MIN, winW - insetX - railW - chatMin)
}

/**
 * The width the sidebar root paints at for a stored preference: the stored
 * width held to `sidebarRoomWidth`, so the chat pane keeps its `chatMin` and the
 * resize handle on the root's right edge stays on screen, whatever the stored
 * width and whichever side of `SIDEBAR_MAX` it is on. The preference itself is
 * not narrowed, so widening the window again restores it.
 */
export function sidebarPaintWidth(
  { stored, ...room }: SidebarRoom & { stored: number },
): number {
  return Math.min(stored, sidebarRoomWidth(room))
}

/**
 * The width narrowed to the space the window actually leaves beside the nav
 * rail. Reserves NOTHING for the chat pane: `ChatPage` passes it the width the
 * sidebar root reports it paints at (`sidebarPaintWidth`), which in every view
 * beside a chat pane already leaves it its minimum, so drawer and root agree. Subtracting a
 * chat minimum again here would cap the drawer below the root it holds.
 */
export function clampSidebarWidth(
  { stored, winW, railW }: { stored: number; winW: number; railW: number },
): number {
  return Math.min(stored, Math.max(SIDEBAR_MIN, winW - railW))
}

/** The recent-sessions flyout's width. It overlays the chat, so it is held to
 *  the list's usable range whatever the inline list paints at: a list squeezed
 *  to 0 beside a right dock still opens a usable flyout, and a board view's
 *  wide report gives no session list past SIDEBAR_MAX. */
export function flyoutPanelWidth(listWidth: number): number {
  return Math.min(Math.max(listWidth, SIDEBAR_MIN), SIDEBAR_MAX)
}

/** The inline-start inset the fold room subtracts. shortcut: left-to-right
 *  only (the left inset); a right-to-left document reads 0 until one ships. */
export function foldInset(): number {
  return leadingEdge() === 'left' ? safeAreaLeft() : 0
}
