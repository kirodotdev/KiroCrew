import { useState, useRef, useCallback, useEffect } from 'react'
import { useTouchReplay } from '../../hooks/useTouchReplay'

/** The one rail label on screen, so showing a label takes down any other. */
let shownTip: { owner: object; dismiss: () => void } | null = null

/** A focus that script moved after a pointer action (a menu returning focus to
 *  its row, Unpin handing it to the next row) matches `:focus` but not
 *  `:focus-visible`. It is not a keyboard stop, so it must not open a label. */
function focusWithoutRing(el: Element): boolean {
  try { return el.matches(':focus') && !el.matches(':focus-visible') } catch { return false }
}

/** Shared hover-label state for collapsed (icon-only) nav rows. The label is
 *  rendered through a portal anchored to the row's screen position rather than
 *  as an in-flow absolute child, because the nav's scroll container clips
 *  vertically (so a tall icon list scrolls instead of spilling out of the rail)
 *  and a vertical clip forces horizontal clipping too, which would chop the
 *  flyout at the 58px rail edge. Repositions while shown so it follows the row
 *  when the rail is scrolled/resized. */
export function useNavTip<T extends HTMLElement>(enabled: boolean) {
  const [tip, setTip] = useState<{ top: number; left: number; height: number; width: number } | null>(null)
  const [tipOn, setTipOn] = useState(false) // drives the opacity fade
  const rowRef = useRef<T | null>(null)
  const hideTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const rafId = useRef<number | null>(null)
  // Overlay the row exactly (same top-left + height) so the flyout reads as the
  // collapsed row expanding in place. Only `mount` (showTip) may create a label
  // from null; the follow loop only moves one, so a frame that lands after the
  // hide timer's setTip(null) cannot bring it back.
  const measure = useCallback((mount: boolean) => {
    if (!rowRef.current) return
    const r = rowRef.current.getBoundingClientRect()
    setTip(prev => {
      if (!prev) return mount ? { top: r.top, left: r.left, height: r.height, width: r.width } : null
      return prev.top === r.top && prev.left === r.left && prev.height === r.height && prev.width === r.width
        ? prev
        : { top: r.top, left: r.left, height: r.height, width: r.width }
    })
  }, [])
  // A touch tap's replayed mouseenter (or the focus its mousedown gives the
  // row) must not mount the label: on iOS that reads the tap as a hover and
  // drops the row's click. Consumers spread `pointerProps` on the row so the
  // tap's own pointer type is recorded (see useTouchReplay).
  const { fromTouch, pointerProps } = useTouchReplay()
  const owner = useRef({}).current
  // Dismiss with NO fade-out, for rows whose label text changes on activation
  // (the Apps overflow toggle flips "N more" <-> "Show less"). A fading label
  // stays mounted through the re-render, so it would flash the OPPOSITE label
  // as a ghost at the old coordinates before unmounting.
  const dismissTip = useCallback(() => {
    if (hideTimer.current) { clearTimeout(hideTimer.current); hideTimer.current = null }
    if (rafId.current != null) { cancelAnimationFrame(rafId.current); rafId.current = null }
    if (shownTip?.owner === owner) shownTip = null
    setTipOn(false)
    setTip(null)
  }, [owner])
  const showTip = useCallback((e?: { type: string; target: EventTarget | null }) => {
    if (!enabled || !rowRef.current || fromTouch()) return
    if (e?.type === 'focus' && e.target instanceof Element && focusWithoutRing(e.target)) return
    if (hideTimer.current) { clearTimeout(hideTimer.current); hideTimer.current = null }
    if (shownTip && shownTip.owner !== owner) shownTip.dismiss()
    shownTip = { owner, dismiss: dismissTip }
    measure(true)
    // Mount at opacity 0, then flip next frame so the CSS opacity transition
    // runs (a portal can't fade if it mounts already-visible). Track the handle
    // so a fast hover-out can cancel it — otherwise the rAF fires after hideTip
    // and flashes the label to full opacity before the unmount timer.
    if (rafId.current != null) cancelAnimationFrame(rafId.current)
    rafId.current = requestAnimationFrame(() => { rafId.current = null; setTipOn(true) })
  }, [enabled, measure, fromTouch, owner, dismissTip])
  const hideTip = useCallback(() => {
    if (rafId.current != null) { cancelAnimationFrame(rafId.current); rafId.current = null }
    setTipOn(false)
    if (hideTimer.current) clearTimeout(hideTimer.current)
    hideTimer.current = setTimeout(() => { // keep mounted for fade-out
      hideTimer.current = null
      if (shownTip?.owner === owner) shownTip = null
      setTip(null)
    }, 150)
  }, [owner])
  // While shown, follow the row every frame: that covers scroll, resize and the
  // layout glide when an unpin slides the rows below up. Drop the label once its
  // row is gone. Depend on a stable boolean, not `tip`, so the loop starts once.
  const tipVisible = tip !== null
  useEffect(() => {
    if (!tipVisible) return
    let raf = requestAnimationFrame(function follow() {
      if (!rowRef.current) { dismissTip(); return }
      measure(false)
      raf = requestAnimationFrame(follow)
    })
    return () => cancelAnimationFrame(raf)
  }, [tipVisible, measure, dismissTip])
  // Reset when the row stops being collapsible (sidebar expands while a tip is
  // up). mouseLeave may never fire if the cursor stays over the row as it grows,
  // which would otherwise leave the follow loop running even though the portal
  // no longer renders.
  useEffect(() => {
    if (enabled) return
    if (hideTimer.current) { clearTimeout(hideTimer.current); hideTimer.current = null }
    if (rafId.current != null) { cancelAnimationFrame(rafId.current); rafId.current = null }
    setTip(null)
    setTipOn(false)
  }, [enabled])
  useEffect(() => () => {
    if (hideTimer.current) clearTimeout(hideTimer.current)
    if (rafId.current != null) cancelAnimationFrame(rafId.current)
    if (shownTip?.owner === owner) shownTip = null
  }, [owner])
  return { tip, tipOn, rowRef, showTip, hideTip, dismissTip, pointerProps }
}
