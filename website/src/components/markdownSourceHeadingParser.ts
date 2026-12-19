import type { Heading, Nodes as MdastNode, Root as MdastRoot } from 'mdast'
import { parseFragment } from 'parse5'
import remarkParse from 'remark-parse'
import { unified } from 'unified'

import { parseBlocks } from '../hooks/useBlockAssembler'
import { fixCodeFences } from './markdown/fixCodeFences'
import { REMARK_PLUGINS } from './markdown/remarkPlugins'
import { MCWIDGET_STRIP_RE, TOOL_USE_STRIP_RE, strayTagRanges } from './markdown/strayTags'
import type { SourceHeading } from './markdownSourceHeadings'

/** Preview's exact remark pipeline, kept in the worker-only dependency graph. */
const SOURCE_HEADING_PARSER = unified()
  .use(remarkParse)
  .use(REMARK_PLUGINS)
  .freeze()

type TextNode = MdastNode & {
  value?: string
  children?: MdastNode[]
}

/**
 * Plain text corresponding to what Preview's heading contributes to its TOC.
 * Formatting and raw HTML tags contribute no characters; inline code and math
 * contribute the source value users see.
 */
function headingText(heading: Heading): string {
  const values: string[] = []
  const stack: MdastNode[] = [...heading.children].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as TextNode
    if (node.type === 'text' || node.type === 'inlineCode' || node.type === 'inlineMath' || node.type === 'math') {
      values.push(node.value ?? '')
    }
    if (Array.isArray(node.children)) {
      for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i])
    }
  }
  return values.join('').trim()
}

/**
 * Apply Preview's fence repair before parsing, and record the offset in
 * `source` of the first original character on each prepared line. fixCodeFences
 * only inserts characters, so walking the original as a subsequence keeps exact
 * positions even when one source line becomes several prepared lines.
 */
function prepareSource(source: string): { text: string; lineOffsets: number[] } {
  const text = fixCodeFences(source)
  const lineOffsets: number[] = []
  let sourceOffset = 0
  let preparedLine = 0

  for (let i = 0; i < text.length; i++) {
    const char = text[i]
    if (char === source[sourceOffset]) {
      lineOffsets[preparedLine] ??= sourceOffset
      sourceOffset++
    }
    if (char === '\n') preparedLine++
  }
  if (sourceOffset !== source.length) {
    throw new Error('Markdown source preparation must only insert characters')
  }
  return { text, lineOffsets }
}

/**
 * `text` without the `[start, end)` ranges (in offset order), and for each kept
 * character its offset in `text`; `kept` is null when nothing was cut.
 */
function cut(text: string, ranges: Array<[number, number]>): { text: string; kept: Int32Array | null } {
  if (ranges.length === 0) return { text, kept: null }
  let out = ''
  const kept: number[] = []
  let pos = 0
  for (const [start, end] of [...ranges, [text.length, text.length] as [number, number]]) {
    out += text.slice(pos, start)
    for (let i = pos; i < start; i++) kept.push(i)
    pos = Math.max(pos, end)
  }
  return { text: out, kept: Int32Array.from(kept) }
}

/** The zero-based line of `offset` in a text whose line starts are `starts`. */
function lineAt(starts: number[], offset: number): number {
  let lo = 0
  let hi = starts.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (starts[mid] <= offset) lo = mid
    else hi = mid - 1
  }
  return lo
}

type Parse5Node = {
  nodeName: string
  tagName?: string
  value?: string
  childNodes?: Parse5Node[]
  sourceCodeLocation?: { startLine: number } | null
}

const HTML_HEADING_TAG = /^h([1-6])$/

/** The text a parsed element shows: its text nodes, in order. */
function elementText(el: Parse5Node): string {
  let text = ''
  const stack = [...(el.childNodes ?? [])].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as Parse5Node
    if (node.nodeName === '#text') text += node.value ?? ''
    else if (node.childNodes) for (let i = node.childNodes.length - 1; i >= 0; i--) stack.push(node.childNodes[i])
  }
  return text.replace(/\s+/g, ' ').trim()
}

/**
 * The `<h1>`-`<h6>` elements in a piece of raw HTML, which Preview renders (its
 * sanitizer allows them) and so lists in its outline. Read with an HTML parser,
 * as Preview's raw-HTML step reads them, so a tag inside a comment, an attribute
 * value or a raw-text element is not one. `line` is zero-based within `source`.
 */
function htmlHeadings(source: string): Array<{ level: number; text: string; line: number }> {
  if (!/<h[1-6]/i.test(source)) return []
  const root = parseFragment(source, { sourceCodeLocationInfo: true }) as unknown as Parse5Node
  const out: Array<{ level: number; text: string; line: number }> = []
  const stack = [...(root.childNodes ?? [])].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as Parse5Node
    const heading = node.tagName ? HTML_HEADING_TAG.exec(node.tagName) : null
    if (heading && node.sourceCodeLocation) {
      out.push({ level: Number(heading[1]), text: elementText(node), line: node.sourceCodeLocation.startLine - 1 })
      continue
    }
    if (node.childNodes) for (let i = node.childNodes.length - 1; i >= 0; i--) stack.push(node.childNodes[i])
  }
  return out
}

/**
 * The headings of one markdown block, prepared as Preview's MarkdownBlock
 * prepares it: stray `<mcwidget>` tags cut out, then stray `<tool_use>` tags,
 * then the fence repair. Lines are zero-based within the block.
 */
function blockHeadings(content: string): Array<{ level: number; text: string; line: number }> {
  const noWidget = cut(content, strayTagRanges(content, '<mcwidget', MCWIDGET_STRIP_RE))
  const clean = cut(noWidget.text, strayTagRanges(noWidget.text, '<tool_use', TOOL_USE_STRIP_RE))
  const prepared = prepareSource(clean.text)
  const tree = SOURCE_HEADING_PARSER.runSync(SOURCE_HEADING_PARSER.parse(prepared.text), prepared.text) as MdastRoot
  let starts: number[] | null = null
  const out: Array<{ level: number; text: string; line: number }> = []
  const stack: MdastNode[] = [...tree.children].reverse()
  const add = (level: number, text: string, preparedLine: number | undefined) => {
    let offset = preparedLine === undefined ? undefined : prepared.lineOffsets[preparedLine - 1]
    if (!text || offset === undefined) return
    if (clean.kept) offset = clean.kept[offset]
    if (noWidget.kept) offset = noWidget.kept[offset]
    if (!starts) {
      starts = [0]
      for (let i = 0; i < content.length; i++) if (content[i] === '\n') starts.push(i + 1)
    }
    out.push({ level, text, line: lineAt(starts, offset) })
  }
  while (stack.length > 0) {
    const node = stack.pop() as TextNode
    if (node.type === 'heading') {
      add((node as Heading).depth, headingText(node as Heading), node.position?.start.line)
      continue
    }
    if (node.type === 'html' && node.value && node.position) {
      for (const h of htmlHeadings(node.value)) add(h.level, h.text, node.position.start.line + h.line)
      continue
    }
    // An inline `<h2>…</h2>` arrives as separate tag nodes inside a paragraph;
    // read the paragraph's own source for it.
    const start = node.position?.start
    const end = node.position?.end
    if (node.type === 'paragraph' && start?.offset !== undefined && end?.offset !== undefined
      && node.children?.some(c => c.type === 'html' && /^<h[1-6]\b/i.test((c as TextNode).value ?? ''))) {
      for (const h of htmlHeadings(prepared.text.slice(start.offset, end.offset))) add(h.level, h.text, start.line + h.line)
      continue
    }
    if (Array.isArray(node.children)) {
      for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i])
    }
  }
  return out
}

/**
 * Parse source headings as Preview renders them, with one-based source lines.
 * Preview splits the file into blocks first (`parseBlocks`) and parses each
 * markdown block on its own, so a fenced block or a widget never contributes a
 * heading, and a fence closes where Preview closes it.
 */
export function parseSourceHeadings(source: string): SourceHeading[] {
  const out: SourceHeading[] = []
  for (const block of parseBlocks(source, false)) {
    if (block.type !== 'markdown' || block.startLine == null) continue
    for (const h of blockHeadings(block.content)) out.push({ level: h.level, text: h.text, line: block.startLine + h.line })
  }
  return out
}
