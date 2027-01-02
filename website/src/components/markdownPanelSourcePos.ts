/**
 * Where a selection in the rendered file sits in its SOURCE: `resolveSourcePos`
 * walks a markdown-rendered DOM range back to the `data-sourcepos` spans
 * `rehypeSourcepos` emits, and `findCoords` is the plain-text fallback. Pure
 * DOM-and-string functions, no React; `MarkdownPanel` anchors inline comments
 * with them and re-exports both for their tests, and copies a selection's
 * source lines with `selectedMarkdownSource`.
 */

import { lineBounds } from './codeComments'
import { codeShadowRoots, codeUnits } from '../utils/pierreShadow'
import { containedSelectionRange } from '../utils/selectionContainment'

/**
 * Locate the first char of `selected` in the raw source `content` and return
 * 1-based (line, column). Works perfectly for code files where rendered text
 * equals source text. For markdown, used as a fallback when DOM-based
 * `resolveSourcePos` can't resolve coordinates (rare). Exported for tests.
 */
export function findCoords(content: string, selected: string): { line: number; column: number } | undefined {
  if (!selected) return undefined
  const idx = content.indexOf(selected)
  return idx < 0 ? undefined : coordsAt(content, idx)
}

/** 1-based (line, column) of character `idx` of `content`. */
function coordsAt(content: string, idx: number): { line: number; column: number } {
  const before = content.slice(0, idx)
  const nl = before.lastIndexOf('\n')
  const line = (before.match(/\n/g)?.length ?? 0) + 1
  const column = (nl < 0 ? idx : idx - nl - 1) + 1
  return { line, column }
}

/** `needle`'s position in `content` when it occurs once. */
function uniqueCoords(content: string, needle: string): { line: number; column: number } | undefined {
  const at = content.indexOf(needle)
  if (at < 0 || at !== content.lastIndexOf(needle)) return undefined
  return coordsAt(content, at)
}

/**
 * Where the first visible character of `selected` sits in `content`, or undefined when
 * its first row is absent or occurs more than once. Only the first row is looked up
 * because rendered line separators and source prefixes can differ.
 */
export function findUniqueCoords(content: string, selected: string): { line: number; column: number } | undefined {
  const text = selected.trimStart()
  const row = text.split('\n')[0].trimEnd()
  return uniqueCoords(content, row)
}

/**
 * Resolve a selection `Range` inside a markdown-rendered `root` to 1-based
 * (line, column) in the source `content`, using the `data-sourcepos`
 * attributes emitted by the `rehypeSourcepos` plugin.
 *
 * Strategy: walk up from the selection start to the nearest ancestor element
 * carrying `data-sourcepos`, compute the rendered-text offset from that
 * element's start to the selection, then locate the corresponding char in
 * the element's source span by substring search scoped to that tight window
 * (duplicate-text ambiguity drops to near-zero vs global search). Returns
 * undefined when no ancestor carries a position (should not happen when the
 * renderer is built with `sourcePos`) — caller falls back to `findCoords`.
 * Exported for tests.
 */
export function resolveSourcePos(range: Range, root: HTMLElement, content: string): { line: number; column: number } | undefined {
  let el: HTMLElement | null = range.startContainer.nodeType === Node.ELEMENT_NODE
    ? range.startContainer as HTMLElement
    : range.startContainer.parentElement
  while (el && el !== root && !el.hasAttribute('data-sourcepos')) el = el.parentElement
  if (!el || !el.hasAttribute('data-sourcepos')) return undefined
  const m = /^(\d+):(\d+)-(\d+):(\d+)$/.exec(el.getAttribute('data-sourcepos') || '')
  if (!m) return undefined
  // Block offset: useBlockAssembler splits raw content into separate
  // MarkdownBlocks, so data-sourcepos line numbers are relative to the
  // block's own text. The enclosing `[data-block-start]` wrapper carries
  // the 1-based line of that block within the full source.
  let blockEl: HTMLElement | null = el
  while (blockEl && blockEl !== root && !blockEl.hasAttribute('data-block-start')) blockEl = blockEl.parentElement
  const blockStart = blockEl?.hasAttribute('data-block-start') ? +(blockEl.getAttribute('data-block-start') || '1') : 1
  const lineOffset = blockStart - 1
  const sLine = +m[1] + lineOffset, sCol = +m[2], eLine = +m[3] + lineOffset, eCol = +m[4]
  // Rendered-text offset from element start to selection start
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
  let offset = 0
  let node: Node | null
  while ((node = walker.nextNode())) {
    if (node === range.startContainer) { offset += range.startOffset; break }
    offset += (node as Text).data.length
  }
  // Extract the element's source span from `content`
  const lines = content.split('\n')
  if (sLine < 1 || eLine > lines.length) return { line: sLine, column: sCol }
  let span: string
  if (sLine === eLine) span = lines[sLine - 1].slice(sCol - 1, eCol - 1)
  else {
    const parts = [lines[sLine - 1].slice(sCol - 1)]
    for (let i = sLine; i < eLine - 1; i++) parts.push(lines[i])
    parts.push(lines[eLine - 1].slice(0, eCol - 1))
    span = parts.join('\n')
  }
  // Align rendered text to source span char-by-char: walk `span`, advancing
  // a rendered cursor whenever they match. When the rendered cursor equals
  // `offset`, the current span index is the source position of the selection.
  // Handles `**bold**`, `*em*`, `` `code` ``, `# Heading`, list `- ` / `> `,
  // and similar leading / wrapping / trailing syntax without enumerating
  // syntax characters (anything in span that isn't in rendered is syntax).
  const rendered = el.textContent || ''
  if (offset >= rendered.length) return { line: sLine, column: sCol }
  let spanIdx = 0
  let renderedIdx = 0
  while (spanIdx < span.length && renderedIdx < offset) {
    if (span[spanIdx] === rendered[renderedIdx]) renderedIdx++
    spanIdx++
  }
  // spanIdx now points at the position in span for rendered[renderedIdx] —
  // but may sit on leading syntax between the previous match and the target
  // rendered char. Advance past any such syntax to land on the target.
  while (spanIdx < span.length && span[spanIdx] !== rendered[offset]) spanIdx++
  // Exhausted the span without finding rendered[offset] — happens when
  // rendered text can't be aligned to source char-by-char (HTML entities
  // like `&amp;` → `&`, raw HTML like `<br>` → newline). Returning
  // element-start would silently mislead the agent; return undefined so
  // the caller falls back to `findCoords`.
  if (spanIdx >= span.length) return undefined
  // Convert spanIdx back to (line, column) in source
  let ln = sLine, cl = sCol
  for (let i = 0; i < spanIdx; i++) {
    if (span[i] === '\n') { ln++; cl = 1 } else cl++
  }
  return { line: ln, column: cl }
}

/**
 * The 1-based `[first, last]` source lines of the nearest `data-sourcepos`
 * element at or above `node` inside its `[data-block-start]` block, shifted by
 * the block's own first line as in `resolveSourcePos`.
 */
export function sourceLines(node: Node, root: HTMLElement): [number, number] | undefined {
  let el = node.nodeType === Node.ELEMENT_NODE ? node as Element : node.parentElement
  while (el && el !== root && !el.hasAttribute('data-block-start') && !el.hasAttribute('data-sourcepos')) el = el.parentElement
  const m = /^(\d+):\d+-(\d+):\d+$/.exec(el?.getAttribute('data-sourcepos') ?? '')
  if (!el || !m) return undefined
  const shift = +(el.closest('[data-block-start]')?.getAttribute('data-block-start') ?? '1') - 1
  return [+m[1] + shift, +m[2] + shift]
}

/**
 * Where the body's text begins in `root`'s text when a frontmatter block of
 * `frontmatterLines` lines shows as plain text (no strip): the start of the
 * first text from a source line past the block (a fenced code block's text by
 * its fence's lines), or the text's length when none is.
 */
export function plainFrontmatterEnd(root: HTMLElement, frontmatterLines: number): number {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let at = 0
  let node: Node | null
  while ((node = walker.nextNode())) {
    const fence = node.parentElement?.closest('[data-source-lines]')
    const lines = sourceLines(node, root) ?? (fence && root.contains(fence) ? fenceLines(fence) : undefined)
    if ((lines?.[0] ?? 0) > frontmatterLines) return at
    at += (node as Text).nodeValue?.length ?? 0
  }
  return at
}

/**
 * The frontmatter strip field (`[data-fm-key]`) holding characters `start` to
 * `end` of `root`'s text, and where `start` falls in that field's text. Found
 * from the text nodes holding the first and last characters, not from the
 * selection's ends: a triple-click ends the range at the next block, past the
 * text it selected. Undefined when the text is not wholly in one field.
 */
export function fieldAt(root: HTMLElement, start: number, end: number): { field: Element; offset: number } | undefined {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let at = 0
  let current: Element | null = null
  let currentStart = 0
  let first: { field: Element | null; start: number } | undefined
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const len = (n as Text).length
    const field = n.parentElement?.closest('[data-fm-key]') ?? null
    if (field !== current) { current = field; currentStart = at }
    if (!first && len > 0 && start < at + len) first = { field, start: currentStart }
    if (first && len > 0 && end - 1 < at + len) {
      return first.field && field === first.field ? { field: first.field, offset: start - first.start } : undefined
    }
    at += len
  }
  return undefined
}

/** A fenced code block's own source lines, opening fence to closing, as `CodeBlock` stamps them. */
function fenceLines(unit: Element): [number, number] | undefined {
  const m = /^(\d+)-(\d+)$/.exec(unit.getAttribute('data-source-lines') ?? '')
  return m ? [+m[1], +m[2]] : undefined
}

/** An end of a selection: its outermost visible character, and the source lines of that character's element. */
type SelectionEnd = { node: Text; offset: number; span: [number, number] }

/**
 * The source lines of `node` when it is an element `lineAt` can measure from: one
 * stamped with its own position, other than a `<br>`, whose position takes in the
 * line ending the `\n` rendered after it already counts.
 */
function landmarkLines(node: Node, root: HTMLElement): [number, number] | undefined {
  const stamped = node.nodeType === Node.ELEMENT_NODE && node.nodeName !== 'BR' && (node as Element).hasAttribute('data-sourcepos')
  return stamped ? sourceLines(node, root) : undefined
}

/**
 * A selection end's source line, counted in rendered line breaks from the
 * nearest known line on the end's own side, inside its element: the end of a
 * stamped sibling before a first end, the start of one after a `last` end, else
 * the element's own first or last line. Between the two a source line ending
 * can render no break, but no break renders without one (short of a `&#10;`),
 * so a first end can only land early and a last end late, inside the element's
 * lines: every selected line is copied.
 */
function lineAt({ node, offset, span }: SelectionEnd, last: boolean, root: HTMLElement): number {
  const at = document.createRange()
  at.setStart(node, offset)
  const el = node.parentElement?.closest('[data-sourcepos]')
  if (!el) return last ? span[1] : span[0]
  const kids = [...el.childNodes]
  const own = kids.findIndex(kid => kid.contains(node))
  const near = (last ? kids.slice(own + 1) : kids.slice(0, own).reverse()).find(kid => landmarkLines(kid, root))
  const known = near && landmarkLines(near, root)
  if (last) {
    if (near) at.setEndBefore(near)
    else at.setEnd(el, kids.length)
  } else if (near) at.setStartAfter(near)
  else at.setStart(el, 0)
  const breaks = at.toString().match(/\n/g)?.length ?? 0
  return last
    ? Math.max(Math.min(known?.[0] ?? span[1], span[1]) - breaks, span[0])
    : Math.min(Math.max(known?.[1] ?? span[0], span[0]) + breaks, span[1])
}

/**
 * Whether `range` selects something inside `el`: text, or the shadow host a
 * code block draws its lines in. A boundary that only touches its edge (the
 * end a triple-click leaves at the start of the next block) does not count.
 */
function reachesInto(range: Range, el: Element): boolean {
  if (!range.intersectsNode(el)) return false
  const inside = document.createRange()
  inside.selectNodeContents(el)
  if (range.compareBoundaryPoints(Range.START_TO_START, inside) > 0) inside.setStart(range.startContainer, range.startOffset)
  if (range.compareBoundaryPoints(Range.END_TO_END, inside) < 0) inside.setEnd(range.endContainer, range.endOffset)
  return !inside.collapsed && (inside.toString().trim() !== '' || codeShadowRoots(el).some(r => inside.intersectsNode(r.host)))
}

/**
 * The document's selection as far as it lies inside `root` (`containedSelectionRange`:
 * a triple-click on the last block ends just past it), cloned so a later selection
 * change cannot move it. Null when the selection is not `root`'s own (none, or text outside it too).
 */
export function selectionIn(root: HTMLElement | null): Range | null {
  const sel = window.getSelection()
  if (!root || !sel || sel.rangeCount === 0 || sel.isCollapsed) return null
  return containedSelectionRange(sel.getRangeAt(0), root)?.cloneRange() ?? null
}

/**
 * The Markdown source behind a selection in the rendered preview, as whole
 * lines of `content`: from the first source line a selected character comes
 * from to the last, in source order (a footnote renders after the text that
 * follows its definition), blank lines at either end dropped. A code block draws its
 * text where no source position reaches, so one the selection reaches into
 * adds its own lines (`fenceLines`, or the nearest `data-sourcepos` at or above it),
 * fences included; a block that marks neither (a diagram, a diff) adds
 * none of its own at either end. `saved`, the passage an open comment box was
 * opened over, wins while it is set, as the box's Copy copies that passage too;
 * otherwise the document's selection is read with `selectionIn`. Undefined when
 * nothing selected can be placed.
 */
export function selectedMarkdownSource(root: HTMLElement, content: string, saved: Range | null): string | undefined {
  const range = saved ?? selectionIn(root)
  if (!range || range.collapsed || !root.contains(range.commonAncestorContainer)) return undefined
  const { starts, ends } = lineBounds(content)
  let start = Infinity
  let end = -Infinity
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    if (range.comparePoint(node, 0) > 0) break
    if (!range.intersectsNode(node)) continue
    const span = sourceLines(node, root)
    const from = node === range.startContainer ? range.startOffset : 0
    const to = node === range.endContainer ? range.endOffset : node.length
    const picked = node.data.slice(from, to)
    if (!span || !picked.trim()) continue
    start = Math.min(start, lineAt({ node, offset: from + picked.length - picked.trimStart().length, span }, false, root))
    end = Math.max(end, lineAt({ node, offset: to - 1 - (picked.length - picked.trimEnd().length), span }, true, root))
  }
  for (const unit of codeUnits(root)) {
    const own = fenceLines(unit) ?? sourceLines(unit, root)
    if (!own || !reachesInto(range, unit)) continue
    start = Math.min(start, own[0])
    end = Math.max(end, own[1])
  }
  start = Math.max(start, 1)
  end = Math.min(end, starts.length)
  const blank = (line: number) => !content.slice(starts[line - 1], ends[line - 1]).trim()
  while (start <= end && blank(start)) start++
  while (end >= start && blank(end)) end--
  if (start > end) return undefined
  return content.slice(starts[start - 1], ends[end - 1])
}

/**
 * The largest share of a block the reader is recorded as past. It stays below 1
 * so the block still crosses the top edge after the move, and a switch back
 * reads the same block.
 */
const MAX_BLOCK_FRACTION = 0.999

/** `fraction` limited to `[0, MAX_BLOCK_FRACTION]`; 0 for anything not a positive finite number. */
export function clampBlockFraction(fraction: number): number {
  return Number.isFinite(fraction) && fraction > 0 ? Math.min(fraction, MAX_BLOCK_FRACTION) : 0
}

/** The 1-based `[first, last]` source lines a stamped preview element renders: a fenced code block's `data-source-lines`, else its shifted `data-sourcepos`. */
export function elementSourceLines(el: Element, root: HTMLElement): [number, number] | undefined {
  return el.hasAttribute('data-source-lines') ? fenceLines(el) : sourceLines(el, root)
}

/** The block at the top edge of a preview: its first and last source lines, and how far down it the edge sits. */
export interface TopVisibleBlock { line: number; last: number; fraction: number }

/**
 * The block at the top edge of `viewport`, read from the rendered preview under
 * `root`: the deepest stamped element that crosses the top edge, else the first
 * one below it. With nested scroll boxes, pass each one that can clip the
 * preview: the visible top edge is the largest of their tops. Prose carries
 * `data-sourcepos` (shifted by its `[data-block-start]` group) and a fenced code
 * block `data-source-lines`.
 *
 * `line` and `last` are the block's first and last source lines, not the exact
 * row the reader sees: the preview only knows where each block starts and ends,
 * and soft wrapping breaks any finer correspondence. `fraction` carries the rest:
 * how far down the block the edge sits, as a share of its rendered height, for a
 * crossing block, and 0 for one below the edge, so the editor can open the same
 * share of the way into those lines.
 */
export function topVisibleSourceBlock(root: HTMLElement, ...viewports: HTMLElement[]): TopVisibleBlock | undefined {
  const top = Math.max(...viewports.map(v => v.getBoundingClientRect().top))
  let crossing: TopVisibleBlock | undefined
  let crossingEl: Element | undefined
  for (const el of root.querySelectorAll('[data-sourcepos], [data-source-lines]')) {
    const rect = el.getBoundingClientRect()
    if (rect.height === 0 && rect.width === 0) continue
    const lines = elementSourceLines(el, root)
    if (!lines) continue
    if (rect.top <= top && rect.bottom > top) {
      crossing = { line: lines[0], last: lines[1], fraction: clampBlockFraction((top - rect.top) / rect.height) }
      crossingEl = el
    } else if (rect.top > top) {
      const below = { line: lines[0], last: lines[1], fraction: 0 }
      // The edge sits in the gap between two items of a list no item crosses: the
      // next item is where the reader is, not the list's first line.
      if (crossingEl && /^(UL|OL)$/.test(crossingEl.tagName) && crossingEl.contains(el)) return below
      return crossing ?? below
    }
  }
  return crossing
}

/** The first source line of the block `topVisibleSourceBlock` reads. */
export function topVisibleSourceLine(root: HTMLElement, ...viewports: HTMLElement[]): number | undefined {
  return topVisibleSourceBlock(root, ...viewports)?.line
}

/**
 * The rendered preview element under `root` that holds source `line`, the inverse
 * of `topVisibleSourceLine`: the deepest laid-out `data-sourcepos` element (shifted
 * by its `[data-block-start]` group) or fenced code block (`data-source-lines`)
 * whose lines take in `line`, else, for a line between blocks, the one starting
 * nearest before it. Undefined while nothing is rendered at or past `line`: the
 * preview mounts its blocks over several frames, and a block that only starts
 * before `line` is not the answer until a later one shows the preview got that far.
 */
export function sourceLineElement(root: HTMLElement, line: number): HTMLElement | undefined {
  let holder: HTMLElement | undefined
  let before: { el: HTMLElement; start: number } | undefined
  let reached = false
  for (const el of root.querySelectorAll<HTMLElement>('[data-sourcepos], [data-source-lines]')) {
    const rect = el.getBoundingClientRect()
    if (rect.height === 0 && rect.width === 0) continue
    const lines = elementSourceLines(el, root)
    if (!lines) continue
    if (lines[1] >= line) reached = true
    if (lines[0] <= line && line <= lines[1]) {
      // Document order puts a descendant after its ancestor, so a later holder inside the current one is deeper.
      if (!holder || holder.contains(el)) holder = el
    } else if (lines[0] < line && (!before || lines[0] >= before.start)) before = { el, start: lines[0] }
  }
  return holder ?? (reached ? before?.el : undefined)
}
