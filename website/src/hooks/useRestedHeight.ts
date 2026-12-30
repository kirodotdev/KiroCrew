import { useEffect, useState, type RefObject } from 'react'
import { HEIGHT_REST_MS, afterQuiet } from '../utils/afterQuiet'

/**
 * The height of the box in *ref*, 0 until it has one: read at once the first time, and
 * after that only once the box has come to rest.
 *
 * Setting it renders the caller, and an area beside the box that opens or closes over
 * some frames resizes the box on each. For a caller that needs only where it ends up.
 */
export function useRestedHeight(ref: RefObject<HTMLElement | null>): number {
  const [height, setHeight] = useState(0)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setHeight(el.clientHeight)
    const rested = afterQuiet(HEIGHT_REST_MS)
    let read = false
    // The observer's first delivery measures it; reading here as well forced a
    // layout of the page inside the task that mounts the caller.
    const ro = new ResizeObserver(() => {
      if (read) { rested.ask(measure); return }
      read = el.clientHeight > 0
      measure()
    })
    ro.observe(el)
    return () => { ro.disconnect(); rested.cancel() }
  }, [ref])
  return height
}
