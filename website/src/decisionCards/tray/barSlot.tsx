/**
 * The places in the top bar where the minimized decision tray may stand (`TrayBarIcon`).
 *
 * A bar only says where: it mounts `<DecisionBarSlot/>`, an empty element that is not laid out
 * until the tray draws its icon in it, and knows nothing else of the tray. The tray takes the
 * nearest one the page shows (`useBarSlot`); on a page that shows none it hangs its icon under the
 * page's title, in a slot of its own.
 */
import { useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'

/** Which bar: beside the Focus mode button on a wide page; on a phone the shell's, or a page's own header in it, which comes first. */
export type BarPlace = 'focus' | 'phone' | 'phone-page'

const slots = new Map<BarPlace, { el: HTMLElement | null }>()
const listeners = new Set<() => void>()
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }
const tell = () => { for (const l of [...listeners]) l() }

/** The slot the tray's icon stands in on this page, or null. */
export function useBarSlot(phoneBar: boolean): HTMLElement | null {
  const read = () => slots.get(!phoneBar ?'focus' : slots.has('phone-page') ? 'phone-page' : 'phone')?.el ?? null
  return useSyncExternalStore(subscribe, read, () => null)
}

/**
 * *off*: the bar is not on screen now (focus mode). *covered*: a sheet is open under the bar, so an icon
 * that hangs there steps out (`tray.css`).
 */
export function DecisionBarSlot({ place, off = false, covered = false }: { place: BarPlace; off?: boolean; covered?: boolean }) {
  const live = usePreviewFlag(PREVIEW_DECISION_CARDS) && !off
  const el = useRef<HTMLSpanElement>(null)
  useLayoutEffect(() => {
    if (!live) return
    const own = { el: el.current }
    slots.set(place, own)
    tell()
    // A page that comes in before the last one has gone has the place by now: it keeps it.
    return () => { if (slots.get(place) === own) { slots.delete(place); tell() } }
  }, [place, live])
  if (!live) return null
  return <span ref={el} data-testid="decision-bar-slot" data-place={place} data-covered={covered || undefined} className="flex flex-none items-center empty:hidden" />
}
