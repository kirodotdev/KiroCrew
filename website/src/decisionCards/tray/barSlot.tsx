/**
 * The places in the top bar where the minimized decision tray may stand (`TrayBarIcon`).
 *
 * A bar only says where: it mounts `<DecisionBarSlot/>`, an empty element that is not laid out
 * until the tray draws its icon in it, and knows nothing else of the tray. The tray takes the
 * nearest one the page shows (`useBarSlot`); on a page that shows none it stays where it is.
 */
import { useLayoutEffect, useRef, useState, useSyncExternalStore, type CSSProperties, type RefObject } from 'react'
import { usePreviewFlag } from '../../hooks/usePreviewFlag'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'

/** Which bar: beside the Focus mode button on a wide page; on a phone the shell's, or a page's own header in it, which comes first. */
export type BarPlace = 'focus' | 'phone' | 'phone-page'

/** `el` is null when the page's own bar has no room for the icon; the shell's place beside it is not used instead. */
const slots = new Map<BarPlace, { el: HTMLElement | null }>()
const listeners = new Set<() => void>()
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }
const tell = () => { for (const l of [...listeners]) l() }

/** The slot the tray's icon stands in on this page, or null. */
export function useBarSlot(phoneBar: boolean): HTMLElement | null {
  const read = () => slots.get(!phoneBar ?'focus' : slots.has('phone-page') ? 'phone-page' : 'phone')?.el ?? null
  return useSyncExternalStore(subscribe, read, () => null)
}

/** What the group draws: the 28px icon, its 7px gap and the 1px line (`TrayBarIcon`). */
const GROUP_PX = 36
/** How far left of the icon a finger may land: with it, the icon's 28px and the 6px to its right, 44px. */
const REACH_PX = 10
/** Kept between what is on the left and the icon, at least. */
const CLEAR_PX = 4

/** How far a tap may reach left of the icon in the room between *left* and *right*, or null with no room for the icon. */
export function barReach(left: number, right: number): number | null {
  const room = Math.floor(right - left - GROUP_PX)
  // 2px short of it: a browser rounds a tap area outward by up to a pixel.
  return room < CLEAR_PX ? null : Math.min(REACH_PX, room - 2)
}

/** `barReach` between *clearOf* and the control after the slot, read again whenever the bar changes. */
function useReach(slot: RefObject<HTMLElement | null>, live: boolean, clearOf?: RefObject<HTMLElement | null>): number | null {
  const [reach, setReach] = useState<number | null>(REACH_PX)
  useLayoutEffect(() => {
    const el = slot.current, cell = el?.parentElement, bar = cell?.parentElement
    if (!live || !clearOf || !el || !cell || !bar) return
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => measure())
    const measure = () => {
      let next = el.nextElementSibling
      while (next && !next.getBoundingClientRect().width) next = next.nextElementSibling
      const left = clearOf.current?.getBoundingClientRect()
      for (const c of cell.children) resize?.observe(c)
      setReach(next && left?.width ? barReach(left.right, next.getBoundingClientRect().left - (parseFloat(getComputedStyle(cell).columnGap) || 0)) : REACH_PX)
    }
    measure()
    resize?.observe(bar)
    const changed = new MutationObserver(measure)
    changed.observe(bar, { childList: true, subtree: true })
    window.addEventListener('resize', measure)
    return () => { resize?.disconnect(); changed.disconnect(); window.removeEventListener('resize', measure) }
  }, [slot, live, clearOf])
  return reach
}

/** *off*: the bar is not on screen now (focus mode). *clearOf*: what stands left of the slot without being laid out beside it; neither the icon nor a tap on it may reach it. */
export function DecisionBarSlot({ place, off = false, clearOf }: { place: BarPlace; off?: boolean; clearOf?: RefObject<HTMLElement | null> }) {
  const live = usePreviewFlag(PREVIEW_DECISION_CARDS) && !off
  const el = useRef<HTMLSpanElement>(null)
  const reach = useReach(el, live, clearOf), room = reach !== null
  useLayoutEffect(() => {
    if (!live) return
    const mine = { el: room ? el.current : null }
    slots.set(place, mine)
    tell()
    // A page that comes in before the last one has gone has the place by now: it keeps it.
    return () => { if (slots.get(place) === mine) { slots.delete(place); tell() } }
  }, [place, live, room])
  if (!live) return null
  return <span ref={el} data-testid="decision-bar-slot" data-place={place} className="flex flex-none items-center empty:hidden" style={{ '--bar-reach': `${reach ?? 0}px` } as CSSProperties} />
}
