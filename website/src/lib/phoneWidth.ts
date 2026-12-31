/** A fine pointer (mouse, trackpad) keeps the desktop layout down to here; below it, the phone form. */
export const FINE_POINTER_DESKTOP_BREAKPOINT = 480

/**
 * The width rule for the phone form, given whether the window is under the 768px phone breakpoint:
 * under 480px for anyone, under 768px when the primary pointer is not fine. Touch-first devices
 * decide their form elsewhere (touchLayoutForm).
 */
export function phoneByWidth(narrow: boolean): boolean {
  if (!narrow) return false
  if (window.innerWidth < FINE_POINTER_DESKTOP_BREAKPOINT) return true
  if (typeof window.matchMedia !== 'function') return true
  // The primary pointer is fine or coarse, never both; a query that answers yes to everything is no pointer at all.
  const fine = window.matchMedia('(pointer: fine)').matches && !window.matchMedia('(pointer: coarse)').matches
  return !fine
}
