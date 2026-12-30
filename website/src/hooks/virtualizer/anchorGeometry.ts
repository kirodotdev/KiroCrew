// Reader-row DOM geometry for the chat virtualizer's anchors.
//
// Every compensation and restore in the hook asks the same two questions of
// the mounted rows: which row is the reader looking at, and where is that row
// on screen now. These are the pure answers, over the scroller, the
// Element -> index registry of mounted rows, and a caller-supplied identity
// resolver -- so the shift compensation (see shiftCompensation.ts) and the
// persisted reading position (see readingPosition.ts) resolve a row the same
// way. None of them writes anything.
//
// THE FOLD is the line the reader reads from: the scroller's top edge, or in
// the top-down layout the bottom of the band the composer dock covers there
// (`coveredTopInset`). A row that ends above the fold is under the glass, so it
// is never the reader's row. Every read of "the reader's row" in the hook
// (the captures here, `noteRowTops` and the resize anchor in measurement.ts) uses
// this same fold. Positions are still measured from the scroller's top edge.

/**
 * Pixels at the top of `scroller` that the top-down composer dock covers.
 *
 * Top-down transcripts (`TranscriptScrollShell` with `liveEdgeAtTop`) float the
 * dock over the scroller's top edge and pay for the strip with the scroller's
 * top padding (dock top + dock height + clearance). The shell marks that layout
 * with a `[data-vc-leading]` direct child. The answer is that padding, read
 * live, the same source as `usePinnedPrompt`'s `pinnedJumpChrome`; it is 0 for
 * every other scroller, so the bottom layout centres exactly as before.
 */
export function coveredTopInset(scroller: Element): number {
  if (typeof getComputedStyle !== 'function') return 0
  let topDown = false
  for (const child of Array.from(scroller.children)) {
    if (child.hasAttribute('data-vc-leading')) { topDown = true; break }
  }
  if (!topDown) return 0
  return Math.max(0, parseFloat(getComputedStyle(scroller).paddingTop) || 0)
}

/**
 * Offset from the scroller's top edge of the centre of the band the reader
 * can see: from the covered inset (`coveredTopInset`, clamped to `height`) to
 * the scroller's bottom. `height` is the scroller's viewport height as the
 * caller measures it (`clientHeight`, or its box height). Every centred jump
 * and Find centre on this one line. With inset 0 (every layout but top-down)
 * it is `height / 2`, the full-scroller centre.
 */
export function uncoveredBandCentre(scroller: Element, height: number): number {
  const band = Math.min(coveredTopInset(scroller), height)
  return (band + height) / 2
}


// Capture the topmost visible mounted row (smallest index whose bottom edge
// is still below the fold) and its offset from the scroller's top.
// Pure over its inputs so it can run both from the hook's callbacks (live
// items) and from the slot-switch flush, which must resolve keys against the
// OUTGOING session's items snapshot. Returns null when no mounted row
// qualifies or the environment has no layout (jsdom). `index` is the row's
// index as the mounted node carries it — the PREVIOUS commit's, for a caller
// resolving across a list change.
export function captureTopAnchorFrom(
  el: HTMLDivElement,
  entries: Iterable<[Element, number]>,
  keyAt: (index: number) => string | null,
): { key: string; top: number; bottom: number; index: number } | null {
  if (typeof el.getBoundingClientRect !== 'function') return null
  const srTop = el.getBoundingClientRect().top
  const fold = coveredTopInset(el)
  let bestIdx = Infinity
  let bestTop = 0
  let bestBottom = 0
  let bestKey: string | null = null
  for (const [node, idx] of entries) {
    const rect = (node as HTMLElement).getBoundingClientRect()
    const top = rect.top - srTop
    // Skip rows fully above the fold — they aren't the anchor the user is
    // looking at (off screen, or under the top-down dock's glass).
    if (rect.bottom - srTop <= fold) continue
    if (idx < bestIdx) {
      const key = keyAt(idx)
      if (key === null) continue
      bestIdx = idx
      bestTop = top
      bestBottom = rect.bottom - srTop
      bestKey = key
    }
  }
  return bestKey !== null ? { key: bestKey, top: bestTop, bottom: bestBottom, index: bestIdx } : null
}

/** Screen offset of the mounted row whose key matches, relative to the
 *  scroller's top; null when it is not mounted. Pure over its inputs like the
 *  capture above, so both anchor consumers resolve a row the same way. */
export function rowTopFrom(
  el: HTMLDivElement,
  entries: Iterable<[Element, number]>,
  keyAt: (index: number) => string | null,
  key: string,
): number | null {
  if (typeof el.getBoundingClientRect !== 'function') return null
  for (const [node, idx] of entries) {
    if (keyAt(idx) !== key) continue
    const srTop = el.getBoundingClientRect().top
    return (node as HTMLElement).getBoundingClientRect().top - srTop
  }
  return null
}

/** Like `rowTopFrom`, with the row's bottom edge and its index too. */
export function rowBoxFrom(
  el: HTMLDivElement,
  entries: Iterable<[Element, number]>,
  keyAt: (index: number) => string | null,
  key: string,
): { top: number; bottom: number; index: number } | null {
  if (typeof el.getBoundingClientRect !== 'function') return null
  for (const [node, idx] of entries) {
    if (keyAt(idx) !== key) continue
    const srTop = el.getBoundingClientRect().top
    const r = (node as HTMLElement).getBoundingClientRect()
    return { top: r.top - srTop, bottom: r.bottom - srTop, index: idx }
  }
  return null
}

/** Collect up to 3 visible rows as height-anchor candidates, priced through
 *  `idOf` against the CURRENT items/registry pairing. Only meaningful when
 *  those two are consistent — i.e. not mid-prepend-commit, where the items
 *  have already advanced while the registry still carries pre-shift indices
 *  and every priced key is off by the inserted count (the capture tear behind
 *  the measured −721px dropped correction). */
export function captureAnchorCandsFrom<T>(
  el: HTMLElement,
  entries: Iterable<[Element, number]>,
  itemAt: (index: number) => T | undefined,
  idOf: (item: T, index: number) => string,
): { key: string; top: number }[] {
  if (typeof el.getBoundingClientRect !== 'function') return []
  const srTop = el.getBoundingClientRect().top
  // A row that ends inside the top-down dock's band is under the glass, not a
  // row the reader sees. 0 in every other layout.
  const fold = coveredTopInset(el)
  const cands: { key: string; top: number }[] = []
  for (const [node, i] of entries) {
    if (typeof node.getBoundingClientRect !== 'function') continue
    const r = node.getBoundingClientRect()
    if (r.height <= 0 || r.bottom - srTop <= fold) continue
    const it = itemAt(i)
    if (!it) continue
    cands.push({ key: idOf(it, i), top: r.top - srTop })
  }
  cands.sort((x, y) => x.top - y.top)
  return cands.slice(0, 3)
}
