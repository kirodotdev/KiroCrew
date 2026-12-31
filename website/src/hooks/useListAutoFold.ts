import { useLayoutEffect, useRef } from 'react'
import { safeGetItem } from '../utils/safeStorage'

/**
 * Fold a list into the rail while the window is too narrow for it, and bring it back when there is
 * room again, unless the person toggled it by hand in between.
 *
 * Acts only on a crossing: once when `fold` turns true (the list closes, if it was open), once when
 * it turns false (it reopens, if it was ours that closed it). A hand toggle writes `storageKey`,
 * which then differs from what it held when we folded, so the restore is skipped; a list the person
 * reopened while narrow is left alone until the next crossing. Nothing is persisted by the fold.
 */
export function useListAutoFold({ active, fold, getPinned, setPinned, storageKey }: {
  active: boolean
  fold: boolean
  getPinned: () => boolean
  setPinned: (next: boolean) => void
  storageKey: string
}): void {
  const wasFolded = useRef(false)
  const hid = useRef<{ stored: string | null } | null>(null)
  // A layout effect: the fold lands before the first paint, so a narrow window never shows the list
  // docked for a frame and then folding it.
  useLayoutEffect(() => {
    const now = active && fold
    if (now && !wasFolded.current) {
      wasFolded.current = true
      if (getPinned()) {
        hid.current = { stored: safeGetItem(storageKey) }
        setPinned(false)
      } else {
        hid.current = null
      }
    } else if (!now && wasFolded.current) {
      wasFolded.current = false
      const h = hid.current
      hid.current = null
      if (h && !getPinned() && safeGetItem(storageKey) === h.stored) setPinned(true)
    }
  }, [active, fold, getPinned, setPinned, storageKey])
}
