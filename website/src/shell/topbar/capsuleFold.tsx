import { useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { OverlayPortal, useCloseWhenCrewHidden } from '../../components/overlayRoot'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { i18nT } from '../../i18n/t'

/**
 * The readout capsule while a fold hides its readouts.
 *
 * Three rules in shell-chrome.css hide every capsule child after the connection
 * dot: the measured ladder's `tbr-5`, the update-shifted container rung, and the
 * terminal rung. With the readouts hidden, the dot's own toggle (collapse to the
 * dot, expand again) has nothing to show, so at the fold its click opens the
 * readouts in an anchored popover instead and leaves the saved toggle alone.
 *
 * Whether the fold is on is read FROM CSS through a zero-size probe that sits
 * among the hidden children (`.tb-capsule-fold-probe`), so all three rules hide
 * it with the readouts; no threshold is copied out of the stylesheet. The probe
 * is out of flow at 0x0, so the ladder's measurement does not count it, and
 * nothing the bar renders changes with the verdict: only the dot's behaviour,
 * its name and the portalled popover do.
 */
export function useCapsuleFold({
  isMobile, updatePillShown, actionsLevel, groupRef, onOpen,
}: {
  isMobile: boolean
  updatePillShown: boolean
  actionsLevel: number
  groupRef: RefObject<HTMLElement | null>
  /** Runs when the popover opens, so the metrics card is never open beside it. */
  onOpen?: () => void
}) {
  const probeRef = useRef<HTMLSpanElement>(null)
  const dotRef = useRef<HTMLButtonElement>(null)
  /** The metrics control's own ref in the popover's copy of the readouts. */
  const metricsBtnRef = useRef<HTMLButtonElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)
  const [folded, setFolded] = useState(false)
  const [anchor, setAnchor] = useState<{ top: number; right: number } | null>(null)
  const open = anchor !== null
  const close = useCallback(() => setAnchor(null), [])
  const anchorAtDot = useCallback(() => {
    const r = dotRef.current?.getBoundingClientRect()
    return r ? { top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) } : null
  }, [])
  // A level change moves the dot, so the popover closes. Declared before the
  // read below: an expand that brings the fold on reopens it from that read.
  useEffect(() => { close() }, [actionsLevel, close])
  // Set by an expand click outside the fold. A collapsed capsule can fit where
  // the expanded one cannot, so the expand itself can bring the fold on and the
  // readouts would mount hidden. The next read then opens the popover, and the
  // click shows the readouts after all. Cleared by that read or after a moment.
  const openOnFold = useRef(0)
  // Re-read on any resize of the actions group (the container rungs read its
  // width), when the update pill mounts or unmounts (it moves a rung without
  // resizing anything), and when the measured ladder changes level.
  useEffect(() => {
    const probe = probeRef.current
    const group = groupRef.current
    if (!probe) { setFolded(false); return }
    const read = () => {
      const now = getComputedStyle(probe).display === 'none'
      setFolded(now)
      if (now && openOnFold.current && performance.now() - openOnFold.current < 1000) {
        const next = anchorAtDot()
        setAnchor(next)
        if (next) onOpen?.()
      }
      openOnFold.current = 0
    }
    if (typeof ResizeObserver === 'undefined' || !group) { read(); return }
    const ro = new ResizeObserver(read)
    ro.observe(group)
    return () => ro.disconnect()
  }, [groupRef, updatePillShown, isMobile, actionsLevel, anchorAtDot, onOpen])
  const toggle = useCallback(() => {
    const next = anchor ? null : anchorAtDot()
    setAnchor(next)
    if (next) onOpen?.()
  }, [anchor, anchorAtDot, onOpen])
  /** Call on an expand click outside the fold (see `openOnFold`). */
  const expandAsked = useCallback(() => { openOnFold.current = performance.now() }, [])
  // The anchor is a snapshot of the dot's box. Anything that can move the dot
  // closes the popover rather than leave it pointing at empty space: a click
  // outside, a window resize, a ladder level change, and the fold ending (the
  // readouts are back in the bar).
  useEffect(() => {
    if (!open) return
    // Focus moves into the popover so a keyboard or screen reader user lands on
    // the readouts; it is not a trap, and Escape hands focus back to the dot.
    popoverRef.current?.focus()
    const onPointerDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (dotRef.current?.contains(t) || popoverRef.current?.contains(t)) return
      close()
    }
    document.addEventListener('pointerdown', onPointerDown)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('resize', close)
    }
  }, [open, close])
  useEffect(() => { if (!folded) close() }, [folded, close])
  useEscapeLayer(open, e => {
    if (e.isComposing) return 'yield'
    close()
    dotRef.current?.focus()
    return 'take'
  }, ESCAPE_PRIORITY.menu)
  return { probeRef, dotRef, metricsBtnRef, popoverRef, folded, anchor, open, toggle, close, expandAsked }
}

export type CapsuleFold = ReturnType<typeof useCapsuleFold>

/** The readouts the fold hid, in a popover under the connection dot. */
export function CapsuleFoldPopover({ fold, children }: { fold: CapsuleFold; children: ReactNode }) {
  // Below the overlay root, where a Crew switch is visible; the hook above
  // runs in the shell, which sits outside it.
  useCloseWhenCrewHidden(fold.open, fold.close)
  if (!fold.anchor) return null
  return <OverlayPortal>
    <div
      ref={fold.popoverRef}
      role="dialog"
      aria-label={i18nT('app.readouts')}
      tabIndex={-1}
      data-testid="capsule-fold-popover"
      className="tb-capsule-fold-popover fixed z-[70] flex items-center gap-2 h-9 px-2.5 rounded-xl bg-card border border-border shadow-xl focus-visible:outline-offset-[-2px]"
      style={{ top: fold.anchor.top, right: fold.anchor.right }}
    >
      {children}
    </div>
  </OverlayPortal>
}
