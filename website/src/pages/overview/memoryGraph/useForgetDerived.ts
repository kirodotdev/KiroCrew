import { useEffect, useRef } from 'react'

/** Each state on the graph worked out from the picture before a forget, and how
 *  it is worked out again. The PR description lists them with a test each. */
export type ForgetDerived = {
  /** A kept box: counted again. */
  keptBox: () => void
  /** A lit search's set and its "N found": asked again. */
  searchCount: () => void
  /** A hover name or a keyboard focus on a dot: dropped. */
  hoverAndFocus: () => void
  /** The memory and topic names placed on the canvas: placed again from the picture. */
  canvasNames: () => void
}

/** When the store's forget count `forgets` moves, everything in `again` runs once.
 *  A count from before the forget may be one too high until its recount lands. */
export function useForgetDerived(forgets: number, again: ForgetDerived): void {
  const seen = useRef(forgets)
  const fns = useRef(again)
  fns.current = again
  useEffect(() => {
    if (seen.current === forgets) return
    seen.current = forgets
    const f = fns.current
    f.keptBox(); f.searchCount(); f.hoverAndFocus(); f.canvasNames()
  }, [forgets])
}
