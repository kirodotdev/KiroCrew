/**
 * Reading Pierre's rendered editor rows from the DOM, without importing Pierre.
 *
 * A Pierre surface (`.pierre-surface`) scrolls its file views; each file view is a
 * `diffs-container` whose shadow root holds one row per built line, keyed by
 * `data-line` (one-based). Rows are windowed: only the ones near the view exist.
 * Kept free of Pierre imports so the always-loaded panel code can use it without
 * pulling the editor chunk into the first load.
 */

/** The built row of a one-based document line, or null when it is not built. */
export function lineRow(surface: HTMLElement, line: number): Element | null {
  for (const host of surface.querySelectorAll('diffs-container')) {
    const row = host.shadowRoot?.querySelector(`[data-line="${line}"]`)
    if (row) return row
  }
  return null
}

/** The one-based line of the first row whose bottom is below the surface's top edge. */
export function firstVisibleLine(surface: HTMLElement): number | undefined {
  const top = surface.getBoundingClientRect().top
  let best: number | undefined
  for (const host of surface.querySelectorAll('diffs-container')) {
    host.shadowRoot?.querySelectorAll('[data-line]').forEach((row) => {
      const rect = row.getBoundingClientRect()
      if (rect.height === 0 || rect.bottom <= top + 1) return
      const line = Number(row.getAttribute('data-line'))
      if (Number.isFinite(line) && (best === undefined || line < best)) best = line
    })
  }
  return best
}
