import { useLayoutEffect, useState, type RefObject } from 'react'
import { setCrewChipRowBudget } from '../../components/crewChipRowFit'

/** The touch target a bar control gets under a coarse pointer (`mc-touch-hit`). */
export const BAR_TOUCH_TARGET_PX = 44
/** Space kept between the name chip and the nearest control's touch target. */
export const BAR_STACK_CLEARANCE_PX = 4
/** The name chip's floor, in rem: the stack is never capped below it. */
export const BAR_STACK_FLOOR_REM = 7

/** A box's horizontal extent, as `getBoundingClientRect()` reports it. */
export interface Span {
  left: number
  right: number
}

const half = (s: Span) => Math.max(s.right - s.left, BAR_TOUCH_TARGET_PX) / 2
const mid = (s: Span) => (s.left + s.right) / 2

/** How far the lead side reaches in: its innermost touch target, or the header edge. */
function leadReach(bounds: Span, lead: Span[]): number {
  return Math.max(bounds.left, ...lead.map(s => mid(s) + half(s)))
}

/**
 * The widest the Bot's identity stack may be in the phone bar, in px.
 *
 * The stack is centred on the viewport (`centre`), so it may reach out from the
 * centre only as far as the nearer side allows. A side reaches in to the inner
 * edge of its innermost control's touch target, which is at least
 * `BAR_TOUCH_TARGET_PX` wide even when the control draws smaller; with no
 * control, to the header's own edge (`bounds`). The two sides are not equal:
 * a remote crew puts the crew switcher before the drawer toggle, and the trail
 * holds the search and panel openers.
 */
export function barStackMaxWidth(centre: number, bounds: Span, lead: Span[], trail: Span[]): number {
  const trailReach = Math.min(bounds.right, ...trail.map(s => mid(s) - half(s)))
  const room = Math.min(centre - leadReach(bounds, lead), trailReach - centre) - BAR_STACK_CLEARANCE_PX
  return Math.max(0, Math.floor(2 * room))
}

/**
 * The width the shell's pinned crew chip row may take, in px.
 *
 * The row sits before this header, so it moves the lead's controls with its own
 * width: the room the lead leaves before the stack's floor (`floor` px, centred)
 * is what the row may grow by, or must give up when negative. The sum is the
 * same whatever width the row has when measured, so the fit it drives settles.
 */
export function chipRowBudget(rowWidth: number, centre: number, floor: number, bounds: Span, lead: Span[]): number {
  const room = centre - floor / 2 - BAR_STACK_CLEARANCE_PX - leadReach(bounds, lead)
  return Math.max(0, Math.floor(rowWidth + room))
}

/** The cell's visible controls: a hidden one (`display: none`) measures 0 wide. */
function controls(cell: HTMLElement | null): HTMLElement[] {
  if (!cell) return []
  return [...cell.querySelectorAll<HTMLElement>('button, a[href]')].filter(el => el.getBoundingClientRect().width > 0)
}

/**
 * `barStackMaxWidth` for the live bar, re-measured when the bar or a control in
 * it changes size, when a control mounts or leaves, and on a window resize.
 * `null` while `enabled` is false or nothing has a layout (jsdom): the caller
 * keeps its class-based fallback then.
 *
 * It also publishes `chipRowBudget` for the crew switcher's pinned chips in the
 * shell's leading cell (`crewChipRowFit.ts`), so they stop before the floor. Any
 * change in that row's width resizes this header (it fills the bar's flexible
 * middle track), which is what re-measures it.
 */
export function useBarStackCap(
  enabled: boolean,
  header: RefObject<HTMLElement | null>,
  lead: RefObject<HTMLElement | null>,
  trail: RefObject<HTMLElement | null>,
): number | null {
  const [cap, setCap] = useState<number | null>(null)
  useLayoutEffect(() => {
    const bar = header.current
    if (!enabled || !bar) {
      setCap(null)
      setCrewChipRowBudget(null)
      return
    }
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => measure())
    function measure() {
      const width = document.documentElement.clientWidth
      const box = bar!.getBoundingClientRect()
      if (!width || !box.width) {
        setCap(null)
        setCrewChipRowBudget(null)
        return
      }
      const leadControls = controls(lead.current)
      const trailControls = controls(trail.current)
      // `observe` is a no-op for an element already observed.
      for (const el of [...leadControls, ...trailControls]) resize?.observe(el)
      const rects = (els: HTMLElement[]) => els.map(el => el.getBoundingClientRect())
      setCap(barStackMaxWidth(width / 2, box, rects(leadControls), rects(trailControls)))
      const row = bar!.ownerDocument.querySelector<HTMLElement>('[data-testid="topbar-lead"] [data-testid="crew-chip-row"]')
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
      setCrewChipRowBudget(
        row
          ? chipRowBudget(row.getBoundingClientRect().width, width / 2, BAR_STACK_FLOOR_REM * rem, box, rects(leadControls))
          : null,
      )
    }
    measure()
    resize?.observe(bar)
    const mutation = new MutationObserver(measure)
    for (const cell of [lead.current, trail.current]) {
      if (cell) mutation.observe(cell, { childList: true, subtree: true })
    }
    window.addEventListener('resize', measure)
    return () => {
      resize?.disconnect()
      mutation.disconnect()
      window.removeEventListener('resize', measure)
      setCrewChipRowBudget(null)
    }
  }, [enabled, header, lead, trail])
  return cap
}
