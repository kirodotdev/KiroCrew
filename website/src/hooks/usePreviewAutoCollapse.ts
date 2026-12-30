import { useEffect, useRef } from 'react'
import { safeGetItem } from '../utils/safeStorage'

/**
 * Preview option "Auto-collapse lists" (containers-cleanup preview branch).
 *
 * Inert unless the preview panel sets `<html data-pv-auto="on">`; the shipped app
 * never sets it. While the window is narrower than `data-pv-bp` (default 1200) the
 * list is collapsed once on crossing below the breakpoint, and re-opened on crossing
 * back, unless the person toggled it by hand in between (their toggle writes
 * `storageKey`, which then differs from what it held when the list was collapsed).
 * An open list while narrow is drawn over the chat by the preview's `data-pv-overlay`.
 */
export function usePreviewAutoCollapse(opts: {
  active: boolean
  getPinned: () => boolean
  setPinned: (next: boolean) => void
  storageKey: string
}): void {
  const { active, getPinned, setPinned, storageKey } = opts
  const wasNarrow = useRef(false)
  const hid = useRef<{ stored: string | null } | null>(null)
  useEffect(() => {
    const run = () => {
      const el = document.documentElement
      const narrow = active && el.dataset.pvAuto === 'on' && window.innerWidth < Number(el.dataset.pvBp || 1200)
      if (narrow && !wasNarrow.current) {
        wasNarrow.current = true
        if (getPinned()) {
          hid.current = { stored: safeGetItem(storageKey) }
          setPinned(false)
        } else {
          hid.current = null
        }
      } else if (!narrow && wasNarrow.current) {
        wasNarrow.current = false
        const h = hid.current
        hid.current = null
        if (h && !getPinned() && safeGetItem(storageKey) === h.stored) setPinned(true)
      }
    }
    run()
    window.addEventListener('resize', run)
    window.addEventListener('pv:options', run)
    return () => {
      window.removeEventListener('resize', run)
      window.removeEventListener('pv:options', run)
    }
  }, [active, getPinned, setPinned, storageKey])
}
