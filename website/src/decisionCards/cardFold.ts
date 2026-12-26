/**
 * Where a card's evidence folds: always between two of its parts (a paragraph, a list
 * item, a check, a chart), never through a line of text, and only when it hides enough to
 * be worth a press.
 */

/** The most of the evidence a card shows before it folds the rest. */
export const EVIDENCE_MAX = 232
/** About four lines of evidence text: less than this is shown, not folded away. */
export const FOLD_MIN_HIDDEN = 80
/** The least a fold leaves on show; a first part taller than the fold is cut between two lines. */
export const FOLD_MIN_SHOWN = 96

/** A part's or a line's top and bottom, from the evidence's top. */
export type Span = readonly [top: number, bottom: number]

/**
 * The height to show, or null to show everything. *room* is the height the card can give
 * the evidence now: evidence taller than that folds however little it hides.
 */
export function foldAt(total: number, room: number, parts: readonly Span[], lines: readonly Span[]): number | null {
  const fits = total <= room + 0.5
  if (fits && total < EVIDENCE_MAX + FOLD_MIN_HIDDEN) return null
  const most = Math.max(FOLD_MIN_SHOWN, Math.min(EVIDENCE_MAX, room))
  const ends = parts.map(p => p[1]).filter(b => b <= most && b < total - 0.5)
  const part = Math.max(0, ...ends)
  if (part >= FOLD_MIN_SHOWN) return part
  let cut = most
  for (const [top, bottom] of [...lines].sort((a, b) => b[1] - a[1])) if (top < cut && bottom > cut) cut = top
  return cut > 0 ? cut : most
}

/** The most of a view *h* tall that ends between two *lines*: one the view cuts through is left out whole. */
export function wholeLines(h: number, lines: readonly Span[]): number {
  let cut = h
  // Half a pixel of a line's box is empty: a line that ends there is not cut.
  for (const [top, bottom] of [...lines].sort((a, b) => b[1] - a[1])) if (top < cut && bottom > cut + 0.5) cut = top
  return Math.max(0, cut)
}

/** The most of a view *h* tall that also cuts through no *solid* piece, unless one is so tall that
 *  leaving it out would empty half the view: that one is cut between two of its lines. */
export function wholeView(h: number, lines: readonly Span[], solid: readonly Span[]): number {
  const cut = wholeLines(h, [...lines, ...solid])
  return cut >= h / 2 ? cut : wholeLines(h, lines)
}

/** The spans of *content*'s parts, its text lines, and what else no edge may cut (a check's row, a
 *  timeline's row, a scale). Read as shares of its drawn height, so a card still scaling open
 *  measures the same as one at rest. */
export function readSpans(content: HTMLElement): { parts: Span[]; lines: Span[]; solid: Span[] } {
  const box = content.getBoundingClientRect()
  const scale = content.offsetHeight > 0 ? box.height / content.offsetHeight : 1
  const span = (r: DOMRect): Span => [(r.top - box.top) / scale, (r.bottom - box.top) / scale]
  const parts = [...content.querySelectorAll(':scope > *, li')].map(e => span(e.getBoundingClientRect()))
  const solid = [...content.querySelectorAll('[data-check], [data-whole]')].map(e => span(e.getBoundingClientRect()))
  const lines: Span[] = []
  const walk = document.createTreeWalker(content, NodeFilter.SHOW_TEXT)
  const range = document.createRange()
  while (walk.nextNode()) {
    range.selectNodeContents(walk.currentNode)
    for (const r of range.getClientRects()) lines.push(span(r))
  }
  return { parts, lines, solid }
}
