import { useLayoutEffect, useState, type CSSProperties, type RefObject } from 'react'
import { TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS } from '../../pages/chat/browserLiveClearance'

/**
 * Top-down layout only. The composer's own top gap (the input area's top
 * padding plus the 6px spacer or resize handle above the glass) is
 * transparent, which is what the bottom layout wants: there the transcript
 * runs up to the glass. Top-down, when nothing sits above the composer, that
 * gap is the band between the solid strip above the dock and the glass, and
 * the rows scrolled up past the dock showed through it at full contrast (UX
 * review on PR #54098). This paints the gap with the page colour then, and
 * only then: a status bar, queue card, precard or any other box above the
 * composer moves the glass further down than the gap, and the fill stays off,
 * so the queue card's 11px seam into the composer looks as it does without
 * it. A CSS `:empty` test cannot say "nothing above": the split pane's status
 * stack always renders its card column and notices wrappers.
 */

/** The top-down dock root: the only element that carries the growing
 *  top-overlay mark (ComposerDockView, ChatPane). The bottom dock carries none. */
const TOP_DOWN_DOCK_SELECTOR = `[${TOP_OVERLAY_ATTR}="${TOP_OVERLAY_GROWS}"]`
/** The composer pane (ChatInput's `Glass`). */
const COMPOSER_PANE_SELECTOR = '[data-testid="composer-dock"]'
/** Sub-pixel layout tolerance for the edge comparisons. */
const EDGE_TOLERANCE_PX = 0.5

/** The fill height in px for `root` (ChatInput's input area) inside the
 *  top-down `dock`: the distance from the dock's top edge to the glass's top
 *  edge when that distance is no more than the composer's own gap, else 0. */
export function topGapFillHeight(root: HTMLElement, dock: HTMLElement): number {
  const pane = root.querySelector<HTMLElement>(COMPOSER_PANE_SELECTOR)
  // The gap box above the pane: the plain spacer, or the resize handle in its place.
  const box = root.querySelector<HTMLElement>(
    ':scope > [data-testid="composer-top-gap"], :scope > [data-testid="composer-resize-handle"]',
  )
  if (!pane || !box) return 0
  const gap = pane.getBoundingClientRect().top - dock.getBoundingClientRect().top
  const own = (parseFloat(getComputedStyle(root).paddingTop) || 0) + box.getBoundingClientRect().height
  return gap > EDGE_TOLERANCE_PX && gap <= own + EDGE_TOLERANCE_PX ? gap : 0
}

/** The background that paints the top `height` px of the input area solid.
 *  Longhands, so a theme's `background-color` on `.input-area` stays. */
export function topGapFillStyle(height: number): CSSProperties {
  return { backgroundImage: 'linear-gradient(var(--bg), var(--bg))', backgroundRepeat: 'no-repeat', backgroundSize: `100% ${height}px` }
}

/** Measures `topGapFillHeight` while `openBelow` (ChatInput's top-down signal)
 *  is on and the input area sits in the top-down dock, and again whenever the
 *  dock or the input area resizes: a bar, card or chip that comes or goes
 *  changes one of the two. 0 in the bottom layout, which never measures. */
export function useTopDownGapFill(rootRef: RefObject<HTMLElement | null>, openBelow: boolean): number {
  const [height, setHeight] = useState(0)
  useLayoutEffect(() => {
    const root = rootRef.current
    const dock = openBelow && root ? root.closest<HTMLElement>(TOP_DOWN_DOCK_SELECTOR) : null
    if (!root || !dock) { setHeight(0); return }
    const measure = () => setHeight(topGapFillHeight(root, dock))
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(dock)
    ro.observe(root)
    return () => ro.disconnect()
  }, [rootRef, openBelow])
  return height
}
