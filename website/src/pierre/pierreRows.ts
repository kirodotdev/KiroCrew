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

/** At most this much of a row may show under the top edge for it to count as a
 *  sliver the reader does not read. */
const SLIVER_PX = 12

/**
 * The one-based line of the first row the reader sees at the surface's top. A
 * row cut off by the edge with only a sliver showing (under half of it, and
 * under `SLIVER_PX`) is not the top line: the reader sees the row under it as
 * the first one. A tall wrapped row stays the top line while a real part of it
 * shows, and rows built past the bottom edge never count.
 */
export function firstVisibleLine(surface: HTMLElement): number | undefined {
  const view = surface.getBoundingClientRect()
  const top = view.top
  let best: number | undefined
  for (const host of surface.querySelectorAll('diffs-container')) {
    host.shadowRoot?.querySelectorAll('[data-line]').forEach((row) => {
      const rect = row.getBoundingClientRect()
      if (rect.height === 0 || rect.top >= view.bottom) return
      if (rect.bottom - top <= Math.min(rect.height / 2, SLIVER_PX)) return
      const line = Number(row.getAttribute('data-line'))
      if (Number.isFinite(line) && (best === undefined || line < best)) best = line
    })
  }
  return best
}
