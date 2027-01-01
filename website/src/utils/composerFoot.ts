// The shelf under the composer is one 28px row, or more, around 16px of text. In a Bot's chat it has no row.
const SHELF_ROW_PX = 28
const SHELF_TEXT_PX = 16

/** How much of the composer's *dock* is empty below the last thing it shows: its shelf's text, or the box itself. */
export function roomUnderComposer(dock: HTMLElement | null): number {
  const shelf = dock?.querySelector('.glass-shelf')
  if (!dock || !shelf) return 0
  const row = shelf.getBoundingClientRect()
  const last = row.height >= SHELF_ROW_PX ? row.bottom - (SHELF_ROW_PX - SHELF_TEXT_PX) / 2 : row.top
  return Math.max(0, dock.getBoundingClientRect().bottom - last)
}
