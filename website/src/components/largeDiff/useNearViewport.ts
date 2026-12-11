import { useEffect, useRef, useState } from 'react'

/** How far outside the scroll box a hunk or the page sentinel starts loading. */
const ROOT_MARGIN = '800px 0px'

/** A ref and whether its element is within `ROOT_MARGIN` of the viewport. */
export function useNearViewport<T extends Element>(): [React.RefObject<T>, boolean] {
  const ref = useRef<T>(null)
  // No IntersectionObserver (an old engine, a test DOM): everything counts as
  // near, which is the unvirtualized view, never a blank one.
  const [near, setNear] = useState(() => typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) setNear(entry.isIntersecting)
    }, { rootMargin: ROOT_MARGIN })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, near]
}
