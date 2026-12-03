/* Where a pasted link may be written, read off the draft by the transcript's
   own markdown parser rather than by hand-written rules: a link goes only on
   text the parser reads as plain prose, never into code, math, raw HTML or an
   existing link. A second parse of the rewritten draft confirms that each
   written link reads as a link and that nothing else in the draft changed.
   Anything uncertain keeps the plain copy. */

import type { Nodes as MdastNodes, Root as MdastRoot } from 'mdast'
import remarkMath from 'remark-math'
import remarkParse from 'remark-parse'
import { unified, type PluggableList } from 'unified'
import { REMARK_BASE_PLUGINS } from '../../components/markdown/remarkBase'
import { ALLOWED_TAGS, VERBATIM_CONTENT_TAGS } from '../../components/markdown/sanitize'
import { remarkLatexDelimiters } from '../../utils/remarkLatexDelimiters'

// Parse cost grows faster than linearly on a paragraph dense with links
// (about 0.25 s at this size); past it, in the draft plus the paste, the paste
// keeps its plain text.
export const MAX_CONTEXT_CHARS = 20_000
// The parser re-reads every open container on each line, so container
// markers stacked on one line (`- - - …`, `> > > …`) cost far more than their
// length: 10,000 list markers take over 30 s. A line that opens with a longer
// run of them keeps the paste plain; 256 characters is about 128 levels.
const MAX_CONTAINER_PREFIX = 256
const CONTAINER_PREFIX = /^(?:[ \t]*(?:[>*+-]|\d{1,9}[.)]))+/gm

function stacksContainers(text: string): boolean {
  for (const match of text.matchAll(CONTAINER_PREFIX)) if (match[0].length > MAX_CONTAINER_PREFIX) return true
  return false
}

// Math plugins as in MarkdownRenderer, so a formula's TeX is not read as prose.
const MATH_PLUGINS: PluggableList = [
  [remarkMath, { singleDollarTextMath: false }],
  [remarkLatexDelimiters, { verbatimTag: (tag: string) => VERBATIM_CONTENT_TAGS.has(tag) || !ALLOWED_TAGS.has(tag) }],
]
const parser = unified().use(remarkParse).use(REMARK_BASE_PLUGINS).use(MATH_PLUGINS).freeze()

/** Nodes whose text is not prose a link may be written into; a link GFM
 *  made from a bare URL or address is the exception (`isLiteralAutolink`). */
const FORBIDDEN = new Set([
  'code',
  'inlineCode',
  'math',
  'inlineMath',
  'html',
  'link',
  'linkReference',
  'image',
  'imageReference',
  'definition',
])
/** Blocks whose inline text an unclosed backtick or `[` can still reach. */
const INLINE_BLOCKS = new Set(['paragraph', 'heading', 'tableCell'])

/** A link the rewrite wrote: its text at [`start`, `end`) in the plain copy,
 *  replaced by `length` characters of markdown. */
export interface WrittenLink {
  start: number
  end: number
  length: number
}

export interface LinkSlots {
  /** True when every character of the plain copy's [`start`, `end`) is prose. */
  allowed: (start: number, end: number) => boolean
  /** True when `rewritten`, in place of the plain copy, reads each of
   *  `written` as a link and leaves every other node of the draft as it was;
   *  a link node the rewrite added beyond `written` is such a change. */
  rewriteHolds: (rewritten: string, written: readonly WrittenLink[]) => boolean
}

interface Visit {
  node: MdastNodes
  forbidden: boolean
  block: MdastNodes | null
}

function parse(text: string): MdastRoot {
  return parser.runSync(parser.parse(text), text) as MdastRoot
}

/** True for a link GFM made from a bare URL or email address in the text
 *  (`ops@example.com`), as opposed to one the source writes as `[x](y)` or
 *  `<url>`: its text is the prose the author typed. */
function isLiteralAutolink(node: MdastNodes, source: string): boolean {
  if (node.type !== 'link') return false
  const range = span(node)
  if (range === null) return false
  const first = source[range[0]]
  return first !== '[' && first !== '<'
}

function* walk(root: MdastRoot, source: string): Generator<Visit> {
  const stack: Visit[] = [{ node: root, forbidden: false, block: null }]
  while (stack.length > 0) {
    const visit = stack.pop() as Visit
    yield visit
    if (!('children' in visit.node)) continue
    const forbidden = visit.forbidden || (FORBIDDEN.has(visit.node.type) && !isLiteralAutolink(visit.node, source))
    const block = INLINE_BLOCKS.has(visit.node.type) ? visit.node : visit.block
    const children = visit.node.children as MdastNodes[]
    for (let i = children.length - 1; i >= 0; i--) stack.push({ node: children[i], forbidden, block })
  }
}

function span(node: MdastNodes): [number, number] | null {
  const start = node.position?.start.offset
  const end = node.position?.end.offset
  return start === undefined || end === undefined ? null : [start, end]
}

/** True when `source` holds a backtick, or a `[` no later `]` closes, that no
 *  backslash escapes. */
function holdsUnclosedMarker(source: string): boolean {
  let open = 0
  for (let i = 0; i < source.length; i++) {
    const char = source[i]
    if (char === '\\') i++
    else if (char === '`') return true
    else if (char === '[') open++
    else if (char === ']' && open > 0) open--
  }
  return open > 0
}

/** Each non-text node outside the written links as `type@start-end`, offsets
 *  mapped by `at`; null when an offset falls inside a written link. */
function signatures(root: MdastRoot, at: (offset: number) => number | null, skip: (node: MdastNodes) => boolean): string[] | null {
  const out: string[] = []
  const stack: MdastNodes[] = [root]
  while (stack.length > 0) {
    const node = stack.pop() as MdastNodes
    if (skip(node)) continue
    if (node.type !== 'text') {
      const range = span(node)
      if (range === null) out.push(`${node.type}@?`)
      else {
        const start = at(range[0])
        const end = at(range[1])
        if (start === null || end === null) return null
        out.push(`${node.type}@${start}-${end}`)
      }
    }
    if ('children' in node) stack.push(...(node.children as MdastNodes[]))
  }
  return out.sort()
}

/** Parses `before + plain + after` and says where in `plain` a link may be
 *  written, or null when none may: the draft is over `MAX_CONTEXT_CHARS` or
 *  stacks more container markers on a line than `MAX_CONTAINER_PREFIX`, or,
 *  in the block the paste starts in, prose before the paste holds a backtick
 *  or `[` still open, which text typed after the paste could close around a
 *  written link, or a block the paste overlaps holds inline HTML. */
export function linkSlots(before: string, plain: string, after: string): LinkSlots | null {
  if (before.length + plain.length + after.length > MAX_CONTEXT_CHARS) return null
  const draft = before + plain + after
  if (stacksContainers(draft)) return null
  const from = before.length
  const until = from + plain.length
  const root = parse(draft)
  const prose: Array<[number, number]> = []
  let pendingSource = ''
  for (const { node, forbidden, block } of walk(root, draft)) {
    const blockRange = block === null ? null : span(block)
    const inPasteBlock = blockRange !== null && blockRange[0] <= from && from <= blockRange[1]
    // Inline HTML (`<code>…</code>`) parses as sibling tags around plain text
    // nodes, so the text between them reads as prose here but renders as code.
    const overlapsPaste = blockRange !== null && blockRange[0] <= until && from <= blockRange[1]
    if (node.type === 'html' && overlapsPaste) return null
    if (node.type !== 'text' || forbidden) continue
    const range = span(node)
    if (range === null) continue
    prose.push(range)
    if (inPasteBlock && range[0] < from) {
      pendingSource += draft.slice(range[0], Math.min(range[1], from))
    }
  }
  if (holdsUnclosedMarker(pendingSource)) return null
  prose.sort((a, b) => a[0] - b[0])
  // The prose ranges merged, so one search answers a whole link.
  const merged: Array<[number, number]> = []
  for (const [start, end] of prose) {
    const last = merged[merged.length - 1]
    if (last !== undefined && start <= last[1]) last[1] = Math.max(last[1], end)
    else merged.push([start, end])
  }
  const allowed = (start: number, end: number): boolean => {
    const lo = from + start
    const hi = from + end
    let left = 0
    let right = merged.length
    while (left < right) {
      const mid = (left + right) >> 1
      if (merged[mid][1] < hi) left = mid + 1
      else right = mid
    }
    return left < merged.length && merged[left][0] <= lo && hi <= merged[left][1]
  }
  const rewriteHolds = (rewritten: string, written: readonly WrittenLink[]): boolean => {
    if (written.length === 0) return true
    const sorted = [...written].sort((a, b) => a.start - b.start)
    // An offset of the first parse, in the second parse's coordinates.
    const mapped = (offset: number): number | null => {
      if (offset <= from) return offset
      if (offset >= until) return offset + rewritten.length - plain.length
      let growth = 0
      for (const link of sorted) {
        if (from + link.end <= offset) growth += link.length - (link.end - link.start)
        else if (from + link.start < offset) return null
      }
      return offset + growth
    }
    const expected = new Set(sorted.map((link) => {
      const start = mapped(from + link.start) as number
      return `${start}-${start + link.length}`
    }))
    const regionEnd = from + rewritten.length
    const rewrittenDraft = before + rewritten + after
    const second = parse(rewrittenDraft)
    const writtenNodes = new Set<MdastNodes>()
    for (const { node } of walk(second, rewrittenDraft)) {
      const range = span(node)
      if (node.type !== 'link' || range === null || range[0] < from || range[0] >= regionEnd) continue
      // A link the first parse already read (a bare URL in the paste) is
      // compared with the rest of the tree below.
      if (expected.delete(`${range[0]}-${range[1]}`)) writtenNodes.add(node)
    }
    if (expected.size > 0) return false
    // A bare address the rewrite wrapped in a link is read as that link now.
    const absorbed = (node: MdastNodes): boolean => {
      const range = span(node)
      return range !== null && isLiteralAutolink(node, draft)
        && sorted.some((link) => from + link.start <= range[0] && range[1] <= from + link.end)
    }
    const first = signatures(root, mapped, absorbed)
    const next = signatures(second, (offset) => offset, (node) => writtenNodes.has(node))
    return first !== null && next !== null && first.join('\n') === next.join('\n')
  }
  return { allowed, rewriteHolds }
}
