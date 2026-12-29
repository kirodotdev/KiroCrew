import { useCallback, useRef, useState } from 'react'

export interface ScrollEdges {
  /** Content is hidden past the scroller's left edge. */
  left: boolean
  /** Content is hidden past the scroller's right edge. */
  right: boolean
}

/**
 * Which edges of a horizontal scroller hide content, measured rather than
 * inferred from a breakpoint — a strip inside a resizable pane overflows at
 * widths the viewport knows nothing about.
 *
 * This exists because a scroller with a hidden scrollbar reads as COMPLETE: the
 * row simply ends, and nothing says four of seventeen tabs are on screen. The
 * caller paints an edge cue from these flags so the clipping is visible, which
 * is the signal a horizontal overflow needs (a hidden scrollbar leaves none,
 * and a tooltip or a scroll-position dot is not a substitute on touch).
 *
 * Physical `left`/`right`, not logical start/end: every shipped locale is LTR,
 * so a logical mapping would be untested indirection.
 *
 * Returns a CALLBACK ref, and that is load-bearing: the scroller can mount
 * later than the component holding this hook — a strip that exists only below a
 * breakpoint appears on a mid-session resize, long after mount. A mount-only
 * effect would see a null node, attach nothing, and never run again, leaving the
 * cues frozen while the reader scrolls. Binding from the ref callback attaches
 * whenever the node arrives and detaches when it leaves.
 *
 * `remeasure` is for content changes no observer reports — the scroller keeps
 * its own box while its children change, e.g. a tab appearing behind a flag.
 *
 * `attachContent` (the fourth slot) is for the AUTO-SIZED case `remeasure`
 * cannot close: an auto-layout table's scrollWidth moves whenever its rows
 * re-render wider or narrower — a filter emptying rows, a locale switch
 * re-labelling every header, a webfont finishing load — none of which resize
 * the scroller's own box or announce themselves to the caller. The content
 * node's border-box IS the overflow driver, so observing it subsumes all of
 * them in one mechanism. Optional: scrollers whose overflow only moves with
 * their own box (fixed-layout tables, inline chip strips that call
 * `remeasure` on data changes) never attach one.
 */
export function useScrollEdges<T extends HTMLElement>(): [
  (node: T | null) => void,
  ScrollEdges,
  () => void,
  (node: HTMLElement | null) => void,
] {
  const elRef = useRef<T | null>(null)
  const detachRef = useRef<(() => void) | null>(null)
  const detachContentRef = useRef<(() => void) | null>(null)
  const [edges, setEdges] = useState<ScrollEdges>({ left: false, right: false })

  const remeasure = useCallback(() => {
    const el = elRef.current
    if (!el) return
    const hidden = el.scrollWidth - el.clientWidth
    const scrolled = el.scrollLeft
    // 1px of slack: fractional layout widths leave scrollWidth a hair above
    // clientWidth on a row that is not actually scrollable, and painting a
    // permanent cue on a row that fits is its own lie.
    const next = { left: scrolled > 1, right: hidden - scrolled > 1 }
    // Same-value writes are dropped so a scroll event per frame does not
    // re-render the whole page shell while the strip is being dragged.
    setEdges(prev => (prev.left === next.left && prev.right === next.right ? prev : next))
  }, [])

  // Stable, so React does not detach and re-attach on every render.
  const attach = useCallback((node: T | null) => {
    detachRef.current?.()
    detachRef.current = null
    elRef.current = node
    if (!node) {
      // No scroller means nothing is clipped; a surviving cue would point at
      // content that is not there.
      setEdges({ left: false, right: false })
      return
    }
    node.addEventListener('scroll', remeasure, { passive: true })
    // A new observer delivers once on its own, after the browser's layout and
    // before paint; measuring here too would force a layout inside the commit.
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(remeasure)
    if (!ro) remeasure()
    ro?.observe(node)
    detachRef.current = () => {
      node.removeEventListener('scroll', remeasure)
      ro?.disconnect()
    }
  }, [remeasure])

  // Stable, so React does not detach and re-attach on every render.
  const attachContent = useCallback((node: HTMLElement | null) => {
    detachContentRef.current?.()
    detachContentRef.current = null
    if (!node) return
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(remeasure)
    if (!ro) remeasure()
    ro?.observe(node)
    detachContentRef.current = () => ro?.disconnect()
  }, [remeasure])

  return [attach, edges, remeasure, attachContent]
}

export interface ScrollEdgesY {
  /** Content is hidden past the scroller's top edge. */
  top: boolean
  /** Content is hidden past the scroller's bottom edge. */
  bottom: boolean
}

/** Bottom fade for a vertical scroller whose last visible row would otherwise
 *  be cut mid-line by whatever sits under it: a half row against that border
 *  read as overlap. The gradient ends at a third of full opacity, not at
 *  nothing: a row that faded out completely read as no row at all, and a
 *  reader took the row below it for filtered out. Apply only while
 *  `useScrollEdgesY` reports content below the fold: a fade on a box that is
 *  fully visible dims a real last row for nothing. It lives beside the hook,
 *  not in a component's module, so a caller does not load that component to
 *  wear the fade. */
export const MORE_BELOW_MASK =
  '[mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))] [-webkit-mask-image:linear-gradient(to_bottom,black_calc(100%-20px),color-mix(in_srgb,black_35%,transparent))]'

/**
 * The vertical twin of `useScrollEdges`, for a column that scrolls inside a
 * fixed-height box. It exists for the same reason the horizontal one does: a
 * fixed-height panel that scrolls internally reads as COMPLETE — the content
 * simply ends at the box, and an overlay scrollbar that fades when idle leaves
 * no standing sign that more sits below the fold. The caller paints a top/bottom
 * edge cue from these flags so the clipping stays visible.
 *
 * Same mechanics as the horizontal hook, deliberately duplicated rather than
 * abstracted: ~40 lines that read as obviously correct beat a shared generic
 * whose axis is a parameter. A callback ref (the scroller can mount after this
 * component — a tall state appears only for one status), a passive scroll
 * listener, a ResizeObserver on the box, `remeasure` for content changes no
 * observer reports, and `attachContent` for the auto-sized case where the
 * content's own border-box is the overflow driver (the panel body swaps with
 * the gate's state).
 */
export function useScrollEdgesY<T extends HTMLElement>(): [
  (node: T | null) => void,
  ScrollEdgesY,
  () => void,
  (node: HTMLElement | null) => void,
] {
  const elRef = useRef<T | null>(null)
  const detachRef = useRef<(() => void) | null>(null)
  const detachContentRef = useRef<(() => void) | null>(null)
  const [edges, setEdges] = useState<ScrollEdgesY>({ top: false, bottom: false })

  const remeasure = useCallback(() => {
    const el = elRef.current
    if (!el) return
    const hidden = el.scrollHeight - el.clientHeight
    const scrolled = el.scrollTop
    // 1px of slack: fractional layout heights leave scrollHeight a hair above
    // clientHeight on a column that is not actually scrollable, and a permanent
    // cue on content that fits is its own lie.
    const next = { top: scrolled > 1, bottom: hidden - scrolled > 1 }
    // Same-value writes are dropped so a scroll event per frame does not
    // re-render the whole page shell while the column is being scrolled.
    setEdges(prev => (prev.top === next.top && prev.bottom === next.bottom ? prev : next))
  }, [])

  // Stable, so React does not detach and re-attach on every render.
  const attach = useCallback((node: T | null) => {
    detachRef.current?.()
    detachRef.current = null
    elRef.current = node
    if (!node) {
      // No scroller means nothing is clipped; a surviving cue would point at
      // content that is not there.
      setEdges({ top: false, bottom: false })
      return
    }
    node.addEventListener('scroll', remeasure, { passive: true })
    // A new observer delivers once on its own, after the browser's layout and
    // before paint; measuring here too would force a layout inside the commit.
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(remeasure)
    if (!ro) remeasure()
    ro?.observe(node)
    detachRef.current = () => {
      node.removeEventListener('scroll', remeasure)
      ro?.disconnect()
    }
  }, [remeasure])

  // Stable, so React does not detach and re-attach on every render.
  const attachContent = useCallback((node: HTMLElement | null) => {
    detachContentRef.current?.()
    detachContentRef.current = null
    if (!node) return
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(remeasure)
    if (!ro) remeasure()
    ro?.observe(node)
    detachContentRef.current = () => ro?.disconnect()
  }, [remeasure])

  return [attach, edges, remeasure, attachContent]
}
