/**
 * Where a file-panel comment sits relative to the frontmatter strip: what a new
 * comment records about the part of the preview it was made in, and where a
 * saved comment's quote is found again. The strip renders before the body in
 * the text the comment offsets measure, and its text changes length on its own
 * (an edit to a value, a block made unshowable or splittable), so a comment is
 * kept to its part: the frontmatter (and, inside one field, to that field's key)
 * or the body.
 */
import { findBestOccurrence, findLooseSpan, indexPage, type PageIndex, type TextSpan } from '../hooks/useMarkdownCommentHighlights'
import type { InlineComment } from './CommentOverlay'
import { findFrontmatterBlock, findYamlFrontmatterBlock } from './markdown/frontmatter'
import { fieldAt, plainFrontmatterEnd, sourceLines } from './markdownPanelSourcePos'

/** The strip's root, as `FrontmatterCard` renders it. */
export const STRIP_SELECTOR = '[data-testid="md-frontmatter"]'

/** The leading block's size, from the file's text. */
export interface FrontmatterLayout {
  /** Source lines (fences included) of a block YAML reads as a map; 0 without one. */
  frontmatterLines: number
  /** That block's YAML text length; 0 without one. */
  frontmatterChars: number
  /** Source lines of a leading `---` block that reads like YAML (its first line
   *  past blank and `#` comment lines is a `key:`, indented or not), even one YAML rejects (a typo,
   *  a duplicate key): its text renders before the body as plain markdown. Two
   *  rules around prose or a heading are not one: they are body text, as on main.
   *  0 without one. */
  fencedLines: number
}

const NO_LAYOUT: FrontmatterLayout = { frontmatterLines: 0, frontmatterChars: 0, fencedLines: 0 }
const KEY_LINE = /^[^\s#][^\n]*?:(?:\s|$)/

/** The layout of a markdown file's leading block. */
export function frontmatterLayout(content: string): FrontmatterLayout {
  const fenced = findFrontmatterBlock(content)
  if (!fenced) return NO_LAYOUT
  const found = findYamlFrontmatterBlock(content)
  const firstLine = fenced.block.split('\n').find(l => l.trim() !== '' && !l.trimStart().startsWith('#')) ?? ''
  return {
    frontmatterLines: found?.blockLineCount ?? 0,
    frontmatterChars: found?.block.length ?? 0,
    fencedLines: found || KEY_LINE.test(firstLine.trimStart()) ? fenced.blockLineCount : 0,
  }
}

/** What a new comment records about the part of the preview it was made in.
 *  See `InlineComment.inFrontmatter`, `bodyStart` and `frontmatterKey`. */
export interface FrontmatterAnchor {
  inFrontmatter?: boolean
  bodyStart?: number
  frontmatterKey?: string
  frontmatterIndex?: number
}

/**
 * The part a selection is in, from the quote's own characters (`startOffset`
 * and `quote`, in `anchorFromRange`'s text), not the range's ends: a
 * triple-click ends the range at the next block. True when the quote lies
 * wholly in the frontmatter (the strip, or the block shown as plain text, one
 * YAML rejects included), false when it does not touch it; absent when it spans
 * both, or when the file has no frontmatter.
 * `bodyStart` is where the body began: the strip's text length, the plain
 * block's, or 0 when the file opens with no such block. A quote wholly inside
 * one field of the strip also records that field's key and which copy of the
 * quote in the field's text (key and value) it is, counted from 0.
 */
export function frontmatterAnchor(root: HTMLElement, range: Range, startOffset: number | undefined, quote: string,
  layout: FrontmatterLayout): FrontmatterAnchor {
  const strip = root.querySelector(STRIP_SELECTOR)
  const quoteEnd = startOffset == null ? undefined : startOffset + quote.length
  // The strip comes first in the preview's text.
  const stripLen = strip ? (strip.textContent ?? '').length : 0
  const plainLines = layout.frontmatterLines || layout.fencedLines
  const plainEnd = !strip && plainLines > 0 ? plainFrontmatterEnd(root, plainLines) : undefined
  const end = strip ? stripLen : plainEnd
  const inFrontmatter = end == null ? undefined
    : startOffset == null || quoteEnd == null
      ? (strip ? (strip.contains(range.commonAncestorContainer) ? true : !range.intersectsNode(strip) ? false : undefined) : undefined)
    : quoteEnd <= end ? true
    : startOffset >= end ? false
    : undefined
  const out: FrontmatterAnchor = {}
  if (inFrontmatter != null) out.inFrontmatter = inFrontmatter
  if (inFrontmatter === false) out.bodyStart = end
  else if (!strip && layout.fencedLines === 0) out.bodyStart = 0
  const hit = inFrontmatter === true && strip && startOffset != null && quoteEnd != null ? fieldAt(root, startOffset, quoteEnd) : undefined
  if (hit && strip?.contains(hit.field)) {
    const t = hit.field.textContent ?? ''
    let n = 0
    for (let i = t.indexOf(quote); i >= 0 && i < hit.offset; i = t.indexOf(quote, i + 1)) n++
    const key = hit.field.getAttribute('data-fm-key')
    if (key != null) { out.frontmatterKey = key; out.frontmatterIndex = n }
  }
  return out
}

/** The preview's text for one highlight pass, as the panel walks it. */
export interface PreviewText {
  root: HTMLElement
  text: string
  nodes: { node: Text; start: number }[]
  /** The text a reader cannot select (Copy buttons), built lazily by the caller. */
  skipped: () => TextSpan[]
  /** The whitespace-blind index of the whole page, built lazily by the caller. */
  page: () => PageIndex
}

type Region = 'strip' | 'body' | null

/**
 * For one highlight pass, the function that finds where a saved comment's quote
 * is on the page now, as a span of `preview.text`, or null when it is not there.
 *
 * - A comment made in one field of the strip is looked up in that field alone,
 *   by its key and copy index; a field that is gone leaves it unpainted, and with
 *   fewer copies now the last is taken.
 * - Otherwise a comment is looked up only in the part it recorded: the
 *   frontmatter (an empty part, for a deleted block, leaves it unpainted) or the
 *   body, its offset remapped from where the body began then to where it begins
 *   now. Where YAML rejects the leading block, that block's text still renders
 *   before the body, so the part ends after it.
 * - One saved before the part was recorded is a body comment when its line is a
 *   body line. On a frontmatter line, with a strip shown, it takes only a copy
 *   in the strip (on its saved line first), or failing that one that starts in
 *   the strip and crosses the fence (a selection across it); the loose match
 *   searches the strip only.
 * - A copy exactly at the saved offset wins where that offset is in this page's
 *   layout: a recorded body comment, or any comment on a page with no strip.
 *   Elsewhere (the frontmatter part, an estimated or main-era offset) a copy on
 *   the saved line comes first, since an edit that lengthens an earlier value
 *   moves offsets, not lines. The nearest offset decides among copies on that
 *   line, and when none is on it. A comment with no `renderedQuote` falls back
 *   to the whitespace-blind match (`findLooseSpan`) in the same part.
 */
export function frontmatterLocator(p: PreviewText, layout: FrontmatterLayout): (comment: InlineComment) => { start: number; end: number } | null {
  const { root, text: fullText, nodes } = p
  const { frontmatterLines, frontmatterChars, fencedLines } = layout
  const strip = root.querySelector(STRIP_SELECTOR)
  const stripEnd = strip ? (nodes.find(t => !strip.contains(t.node))?.start ?? fullText.length) : 0
  // Where the frontmatter's text ends: the strip's end, or the first text from a
  // source line past a block YAML reads, shown as plain text. 0 without one.
  const partEnd = strip ? stripEnd : frontmatterLines > 0 ? plainFrontmatterEnd(root, frontmatterLines) : 0
  let fencedEnd: number | undefined
  const linesAt = (i: number): [number, number] | undefined => {
    let a = 0
    let b = nodes.length - 1
    while (a < b) {
      const mid = (a + b + 1) >> 1
      if (nodes[mid].start <= i) a = mid
      else b = mid - 1
    }
    return nodes[a] ? sourceLines(nodes[a].node, root) : undefined
  }
  const texts = new Map<string, string>()
  const regionText = (region: Region, lo: number, hi: number): string => {
    if (region === null) return fullText
    const key = `${lo}:${hi}`
    let t = texts.get(key)
    if (t === undefined) texts.set(key, t = fullText.slice(lo, hi))
    return t
  }
  const pages = new Map<string, PageIndex>()
  const regionPage = (region: Region, end: number): PageIndex => {
    if (region === null) return p.page()
    const key = `${region}:${end}`
    let pg = pages.get(key)
    if (!pg) {
      const other: TextSpan = region === 'strip' ? [end, fullText.length] : [0, end]
      pages.set(key, pg = indexPage(fullText, [...p.skipped(), other].sort((a, b) => a[0] - b[0])))
    }
    return pg
  }
  const nearest = (text: string, quote: string, offset: number | undefined, accept: (i: number) => boolean): number => {
    let found = -1
    let bestDist = Infinity
    for (let i = text.indexOf(quote); i >= 0; i = text.indexOf(quote, i + 1)) {
      if (!accept(i)) continue
      const dist = offset == null ? 0 : Math.abs(i - offset)
      if (dist < bestDist) { bestDist = dist; found = i }
    }
    return found
  }

  return (comment) => {
    const quote = comment.renderedQuote || comment.anchor
    if (!quote) return null
    // A keyed comment belongs to one strip field: with no strip, no field or no copy at its index it has no place.
    // Only a block that still renders as plain text (YAML it no longer reads) keeps the comment on that text;
    // valid YAML shown without a strip (a list of maps) has no field left to find it in.
    if (comment.frontmatterKey != null && (strip || frontmatterLines > 0 || fencedLines === 0)) {
      if (!strip) return null
      const field = [...strip.querySelectorAll('[data-fm-key]')].find(el => el.getAttribute('data-fm-key') === comment.frontmatterKey)
      const first = field ? nodes.findIndex(t => field.contains(t.node)) : -1
      if (!field || first < 0) return null
      const start = nodes[first].start
      const fieldText = fullText.slice(start, start + (field.textContent ?? '').length)
      const copies: number[] = []
      for (let i = fieldText.indexOf(quote); i >= 0; i = fieldText.indexOf(quote, i + 1)) copies.push(i)
      if (copies.length === 0) return null
      const index = Number.isInteger(comment.frontmatterIndex) && comment.frontmatterIndex! >= 0 ? comment.frontmatterIndex! : 0
      if (index >= copies.length) return null
      const at = start + copies[index]
      return { start: at, end: at + quote.length }
    }
    const isBody = comment.inFrontmatter === false || comment.bodyStart != null
    const region: Region = comment.inFrontmatter === true ? 'strip'
      : isBody ? 'body'
      : partEnd === 0 ? null
      : comment.line != null && comment.line > frontmatterLines ? 'body' : null
    const recorded = comment.inFrontmatter === true || comment.bodyStart != null
    const end = recorded && partEnd === 0 && fencedLines > 0 ? (fencedEnd ??= plainFrontmatterEnd(root, fencedLines)) : partEnd
    const [lo, hi] = region === 'strip' ? [0, end] : region === 'body' ? [end, fullText.length] : [0, fullText.length]
    // A comment from before `bodyStart` was saved on main's plain rendering of
    // the block: with no strip, this page shows that same text, so its offset
    // stands; with one, the block is taken as about as long as its YAML.
    const estimated = comment.bodyStart == null && region === 'body' && strip != null
    const savedBodyStart = comment.bodyStart ?? (estimated ? frontmatterChars : undefined)
    const startOffset = comment.startOffset == null ? undefined
      : savedBodyStart == null ? comment.startOffset
      : comment.startOffset - savedBodyStart + end
    const offsetIn = startOffset == null ? undefined : startOffset - lo
    const text = regionText(region, lo, hi)
    const legacyStrip = region === null && strip != null && comment.inFrontmatter == null
      && comment.line != null && comment.line <= frontmatterLines
    const exact = (region === 'body' && !estimated) || (region === null && !strip)
    let found = exact && offsetIn != null && offsetIn >= 0 && text.startsWith(quote, offsetIn) ? offsetIn : -1
    const line = comment.line
    if (found < 0 && (region === 'strip' || estimated || legacyStrip) && line != null) {
      found = nearest(text, quote, offsetIn, i => {
        if (legacyStrip && i + quote.length > partEnd) return false
        const l = linesAt(i + lo)
        return !!l && line >= l[0] && line <= l[1]
      })
    }
    if (found < 0 && legacyStrip) found = nearest(text, quote, offsetIn, i => i < partEnd)
    if (found < 0 && !legacyStrip) found = findBestOccurrence(text, quote, offsetIn)
    if (found >= 0) return { start: found + lo, end: found + lo + quote.length }
    if (comment.renderedQuote) return null
    const span = findLooseSpan(regionPage(legacyStrip ? 'strip' : region, end), comment.anchor, startOffset)
    return span ?? null
  }
}
