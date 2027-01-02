/**
 * How tall the run view's top block (its asks and steps tree) may be dragged,
 * above the step chat: never under `CARD_MIN_HEIGHT`, and never so tall that
 * the step chat below keeps less than `STEP_CHAT_MIN_HEIGHT`, so its transcript
 * and composer stay usable after a drag or a window resize.
 */

/** The shortest the top block can be dragged. */
export const CARD_MIN_HEIGHT = 120

/** The least room the step chat keeps under the divider. */
export const STEP_CHAT_MIN_HEIGHT = 220

/** How far one arrow key moves the divider. */
export const KEYBOARD_STEP = 24

/** Where the run view's parts sit on screen, in client pixels. */
export interface PanelGeometry {
  /** The bottom of the run view. */
  panelBottom: number
  /** The top of the block being sized. */
  cardTop: number
  /** The divider's own height. */
  separatorHeight: number
}

/** The height range the top block can take in `geometry`. */
export function cardHeightRange({ panelBottom, cardTop, separatorHeight }: PanelGeometry): { min: number; max: number } {
  const available = Math.max(0, panelBottom - cardTop - Math.max(0, separatorHeight))
  return { min: CARD_MIN_HEIGHT, max: Math.max(CARD_MIN_HEIGHT, available - STEP_CHAT_MIN_HEIGHT) }
}

/** `height` held inside {@link cardHeightRange}; a value that is not a number reads as the minimum. */
export function clampCardHeight(height: number, geometry: PanelGeometry): number {
  const { min, max } = cardHeightRange(geometry)
  return Math.max(min, Math.min(Number.isFinite(height) ? height : min, max))
}

/** The height a divider key moves to from `current` (Arrow keys a step, Home and
 *  End the ends of the range), or null for any other key. */
export function cardHeightForKey(key: string, current: number, geometry: PanelGeometry): number | null {
  const { min, max } = cardHeightRange(geometry)
  if (key === 'Home') return min
  if (key === 'End') return max
  if (key === 'ArrowUp') return clampCardHeight(current - KEYBOARD_STEP, geometry)
  if (key === 'ArrowDown') return clampCardHeight(current + KEYBOARD_STEP, geometry)
  return null
}
