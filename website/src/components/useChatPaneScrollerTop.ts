import { useLayoutEffect, useState, type RefObject } from 'react'

/** Top-down layout: the dock root is positioned in the pane root, and the
 *  pane's own title row sits in flow above the scroller, so the dock's top
 *  edge is the scroller's top in the pane (its `offsetTop`, measured: the
 *  row's height follows its font and controls) plus `topInset`. The title
 *  row resizing resizes the flex-1 scroller under it, so one observer on the
 *  scroller catches it. 0 in the bottom layout, which never reads it. */
export function useChatPaneScrollerTop(scrollerRef: RefObject<HTMLDivElement | null>, topDown: boolean): number {
  const [scrollerTop, setScrollerTop] = useState(0)
  useLayoutEffect(() => {
    const sc = scrollerRef.current
    if (!topDown || !sc) { setScrollerTop(0); return }
    const measure = () => setScrollerTop(sc.offsetTop)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(sc)
    return () => ro.disconnect()
  }, [scrollerRef, topDown])
  return scrollerTop
}
