import { useCallback, useContext, useEffect, useRef, useState, type CSSProperties } from 'react'
import { PierreFarmHoldContext } from './pierreStaging'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Lets the browser skip style, layout and paint of a heavy block (a code block,
 * a table) while it is off screen, with `content-visibility: auto`.
 *
 * Why: a transcript row mounts ahead of the reader, and a row with long code
 * blocks or big tables paid one style + layout pass over thousands of nodes in
 * the frame it mounted, measured as 60-100 ms long tasks in a fast fling. A
 * skipped block costs nothing until it nears the viewport, and then it is laid
 * out alone, not with the whole row.
 *
 * The catch is height. A skipped block is as tall as its
 * `contain-intrinsic-block-size`, and a guess there moves the rows under the
 * reader when the real height lands. So the skip is used only for a block
 * whose real height is KNOWN: the size it was last laid out at, recorded here
 * per content key by an observer (the measure farm renders every unmeasured
 * row once, and a mounted block records itself). A block not seen yet renders
 * as before. `auto` makes the browser keep the real height once the block has
 * rendered. The recorded size belongs to one column width and one set of text
 * metrics (font size, line height, font family, which the chat's message font
 * size and zoom settings change); a block that finds either changed drops the
 * skip and lays out once, which records the new size.
 *
 * Find in page, selection, copy and the accessibility tree still see a skipped
 * block's content: that is what `auto` keeps (unlike `hidden`).
 *
 * Chromium 85+, Firefox 125+ and Safari 18+ honour it; elsewhere the style is
 * ignored and the block renders as it always did.
 */

interface Seen { w: number; h: number; font: string }
/** Laid-out size per content key, this page load. Cleared past the cap rather
 *  than LRU-tracked, as `warmSwapHeights` is: keys are content hashes of blocks
 *  the transcript rendered. */
const seen = new Map<string, Seen>()
const SEEN_CAP = 4000
function __resetOffscreenSkipForTests(): void { seen.clear() }
registerModuleStateReset(__resetOffscreenSkipForTests)

/** Cheap stable content key: length plus FNV-1a over the whole text. A
 *  collision costs one block a wrong placeholder height until it renders. */
export function offscreenKeyOf(prefix: string, text: string): string {
  let h = 0x811c9dc5
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return `${prefix}:${text.length}:${(h >>> 0).toString(36)}`
}

/** A markdown element tree as text, for a cached-height key: every tag,
 *  attribute and text node, so two tables that lay out differently (a `<br>`
 *  in a cell, an alignment) never share a height. Source positions are left
 *  out: they say where the block sits, not how it lays out. */
export function hastLayoutText(node: object): string {
  return JSON.stringify(node, (k, v: unknown) => (k === 'position' ? undefined : v))
}

/** Test seam: the size recorded for a key. */
export function offscreenSeenFor(key: string): Seen | undefined { return seen.get(key) }

/**
 * Returns a callback ref for the block's root and the style to spread on it.
 * `key` names the content; undefined opts the block out.
 */
export function useOffscreenSkip(key: string | undefined): { ref: (el: HTMLElement | null) => void; style: CSSProperties | undefined } {
  // In the measure farm the block must lay out for real: the farm reads the
  // row's height, and this hook records the block's for when the row mounts.
  const farm = useContext(PierreFarmHoldContext)
  const known = key !== undefined && !farm ? seen.get(key) : undefined
  // The column changed width since the size was recorded: drop the skip for
  // this block and let it render once at the new width.
  const [stale, setStale] = useState(false)
  const skip = known !== undefined && !stale ? known : undefined
  const keyRef = useRef(key)
  keyRef.current = key
  const skipRef = useRef(skip)
  skipRef.current = skip
  const roRef = useRef<ResizeObserver | null>(null)

  const ref = useCallback((el: HTMLElement | null) => {
    roRef.current?.disconnect()
    roRef.current = null
    if (!el || typeof ResizeObserver === 'undefined') return
    // An observer, never a read in the commit: it delivers after layout.
    const ro = new ResizeObserver(entries => {
      const k = keyRef.current
      const entry = entries[entries.length - 1]
      if (k === undefined || !entry) return
      // The CONTENT box: `contain-intrinsic-block-size` sizes the content box,
      // and the block's own padding and border are added around it.
      const box = entry.contentBoxSize?.[0]
      const w = Math.round(box ? box.inlineSize : entry.contentRect.width)
      const h = box ? box.blockSize : entry.contentRect.height
      if (w <= 0 || h <= 0) return
      // An observer delivers after layout, so this style read forces nothing.
      const cs = getComputedStyle(entry.target)
      const font = `${cs.fontSize} ${cs.lineHeight} ${cs.fontFamily}`
      const s = skipRef.current
      // While skipped the height is the placeholder: a changed width or text
      // metric means it belongs to another layout, so render for real once.
      if (s) { if (s.w !== w || s.font !== font) setStale(true); return }
      if (seen.size >= SEEN_CAP && !seen.has(k)) seen.clear()
      seen.set(k, { w, h, font })
    })
    ro.observe(el)
    roRef.current = ro
  }, [])

  useEffect(() => () => roRef.current?.disconnect(), [])

  const style = skip
    ? { contentVisibility: 'auto', containIntrinsicBlockSize: `auto ${skip.h}px` } as CSSProperties
    : undefined
  return { ref, style }
}
