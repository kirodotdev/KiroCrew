/**
 * How wide the phone bar lets the pinned crew chip row be, and the whole-chip
 * width the row takes inside that.
 *
 * On the Bots page the phone bar centres the Bot's identity stack on the viewport
 * and never lets it go below its 7rem floor. The chip row sits before the drawer
 * toggle, so every pinned chip pushes the toggle toward that floor. The page owns
 * the floor and measures the room left of it (`useBarStackCap`), so it publishes
 * the row's budget here; the row (`CrewChipRow`) owns its chips, so it fits them.
 * No other page publishes a budget, and with none the row keeps its old form.
 *
 * A module store, like the pin store in `InstanceTabBar.tsx`: the publisher is a
 * page portalled into the shell's bar, and the row is the shell's own crew
 * switcher, so they share no React ancestor below the app root.
 */
import { useLayoutEffect, useState, useSyncExternalStore, type RefObject } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

let budgetState: number | null = null
const listeners = new Set<() => void>()

/** Publish the row's budget in px, or `null` when no page caps it. */
export function setCrewChipRowBudget(px: number | null) {
  // A sub-pixel re-measure is not a change: the row would re-fit for nothing.
  if (px === budgetState || (px !== null && budgetState !== null && Math.abs(px - budgetState) < 1)) return
  budgetState = px
  listeners.forEach(l => l())
}

export function __resetCrewChipRowBudgetForTests(): void {
  budgetState = null
}
registerModuleStateReset(__resetCrewChipRowBudgetForTests)

function subscribe(cb: () => void) {
  listeners.add(cb)
  return () => {
    listeners.delete(cb)
  }
}

/** The published budget, reactive. */
export function useCrewChipRowBudget(): number | null {
  return useSyncExternalStore(subscribe, () => budgetState, () => budgetState)
}

/**
 * The trailing edge of the last chip that ends within `budget`, so the row stops
 * between two chips rather than through one. 0 when not even the first fits.
 * Pure because jsdom lays nothing out.
 */
export function wholeChipsWidth(chips: readonly { left: number; width: number }[], budget: number): number {
  let edge = 0
  for (const chip of chips) {
    const right = chip.left + chip.width
    if (right > budget + 0.5) break
    edge = right
  }
  return edge
}

/**
 * The `max-width` the row should carry, or `undefined` for none.
 *
 * Only for the Bots page phone bar's icon-only chips (`enabled`, the
 * switcher's `compact`), which have a fixed width: an icon-only chip never
 * shrinks, so cutting one would leave a sliced badge. The
 * chips' offsets do not depend on the row's own width (`nowrap`, and the row is
 * their offsetParent), so the fit cannot feed back into what it measured. A chip
 * past the fit is clipped by the row's `overflow:hidden`, and `useClippedChipIds`
 * then marks its menu row *no room*, as for any cut chip.
 */
export function useCrewChipRowFit(
  rowRef: RefObject<HTMLElement | null>,
  idsKey: string,
  enabled: boolean,
): number | undefined {
  const budget = useCrewChipRowBudget()
  const [fit, setFit] = useState<number | undefined>(undefined)
  useLayoutEffect(() => {
    const row = rowRef.current
    if (!enabled || budget === null || !row) {
      setFit(undefined)
      return
    }
    const measure = () => {
      const chips = (Array.from(row.children) as HTMLElement[]).map(el => ({ left: el.offsetLeft, width: el.offsetWidth }))
      // `scrollWidth` is the whole line even while the row is capped.
      setFit(row.scrollWidth <= budget + 0.5 ? undefined : wholeChipsWidth(chips, budget))
    }
    measure()
    // A chip changes width without its id changing: an unread badge, a spinner.
    const observer = new ResizeObserver(measure)
    for (const el of Array.from(row.children)) observer.observe(el)
    return () => observer.disconnect()
  }, [rowRef, idsKey, enabled, budget])
  return fit
}
