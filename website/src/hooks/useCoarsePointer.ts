import { useEffect, useState } from 'react'

/** Whether the primary pointer is coarse (touch), following the media query's change. */
export function useCoarsePointer(): boolean {
  const [coarse, setCoarse] = useState(false)
  useEffect(() => {
    const query = window.matchMedia?.('(pointer: coarse)')
    const update = () => setCoarse(!!query?.matches)
    update()
    query?.addEventListener?.('change', update)
    return () => query?.removeEventListener?.('change', update)
  }, [])
  return coarse
}
