/**
 * The room the minimized tray's icon takes in a wide page's top bar, given and taken back bit by bit.
 *
 * The search box beside the icon fills what the bar has left. Taken in one frame, the icon's room makes
 * the box jump narrower as the tray leaves for the bar, and wider as it comes back. Here the icon's place
 * pulls its own width back (a negative margin) and lets it go on the tray's way there, so the box follows.
 * A step lays out the few boxes of that part of the bar, not the page.
 *
 * A phone's bar keeps its icon in room it already has, so nothing moves there.
 */
export interface BarRoom {
  /** Gives the icon *u* of its room: 0 none, 1 all of it. */
  give: (u: number) => void
}

export function barRoom(slot: HTMLElement): BarRoom | null {
  if (slot.dataset.place !== 'focus') return null
  slot.style.marginLeft = ''
  const cell = slot.parentElement
  const px = slot.offsetWidth + (parseFloat(cell ? getComputedStyle(cell).columnGap : '') || 0)
  return { give: u => { slot.style.marginLeft = u >= 1 ? '' : `${(-(1 - u) * px).toFixed(2)}px` } }
}
