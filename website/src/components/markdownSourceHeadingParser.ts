import type { Heading, Nodes as MdastNode, Root as MdastRoot } from 'mdast'
import { parseFragment } from 'parse5'
import remarkParse from 'remark-parse'
import { unified } from 'unified'

import { parseBlocks } from '../hooks/useBlockAssembler'
import { fixCodeFences } from './markdown/fixCodeFences'
import { REMARK_PLUGINS } from './markdown/remarkPlugins'
import { ALLOWED_TAGS } from './markdown/sanitize'
import { MCWIDGET_STRIP_RE, TOOL_USE_STRIP_RE, strayTagRanges } from './markdown/strayTags'
import type { SourceHeading } from './markdownSourceHeadings'

/** Preview's exact remark pipeline, kept in the worker-only dependency graph. */
const SOURCE_HEADING_PARSER = unified()
  .use(remarkParse)
  .use(REMARK_PLUGINS)
  .freeze()

type TextNode = MdastNode & {
  value?: string
  alt?: string | null
  children?: MdastNode[]
}

/**
 * Plain text corresponding to what Preview's heading contributes to its TOC.
 * Formatting and raw HTML tags contribute no characters; inline code and math
 * contribute the source value users see.
 */
function mdastVisibleText(nodes: readonly MdastNode[]): string {
  const values: string[] = []
  const stack: MdastNode[] = [...nodes].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as TextNode
    if (node.type === 'text' || node.type === 'inlineCode' || node.type === 'inlineMath' || node.type === 'math') {
      values.push(node.value ?? '')
      continue
    }
    // Preview names an image by its alt text, so a logo-only title keeps a label.
    if (node.type === 'image' || node.type === 'imageReference') {
      values.push(node.alt ?? '')
      continue
    }
    if (Array.isArray(node.children)) {
      for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i])
    }
  }
  return values.join('')
}

function headingText(heading: Heading): string {
  return mdastVisibleText(heading.children).trim()
}

/**
 * Apply Preview's fence repair before parsing, and map each retained character
 * back to its offset in `source`. fixCodeFences only inserts characters, so
 * walking the original as a subsequence keeps exact positions even when one
 * source line becomes several prepared lines.
 */
function prepareSource(source: string): { text: string; sourceOffsets: Int32Array } {
  const text = fixCodeFences(source)
  const sourceOffsets = new Int32Array(text.length).fill(-1)
  let sourceOffset = 0

  for (let i = 0; i < text.length; i++) {
    if (text[i] === source[sourceOffset]) {
      sourceOffsets[i] = sourceOffset
      sourceOffset++
    }
  }
  if (sourceOffset !== source.length) {
    throw new Error('Markdown source preparation must only insert characters')
  }
  return { text, sourceOffsets }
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
  sourceCodeLocation?: { startLine: number; startOffset: number } | null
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
 * value or a raw-text element is not one. `offset` is within `source`.
 */
function htmlHeadings(source: string): Array<{ level: number; text: string; offset: number }> {
  if (!/<h[1-6]/i.test(source)) return []
  const root = parseFragment(source, { sourceCodeLocationInfo: true }) as unknown as Parse5Node
  const out: Array<{ level: number; text: string; offset: number }> = []
  const stack = [...(root.childNodes ?? [])].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as Parse5Node
    const tag = node.tagName?.toLowerCase()
    if (tag && !ALLOWED_TAGS.has(tag)) continue
    const heading = tag ? HTML_HEADING_TAG.exec(tag) : null
    if (heading && node.sourceCodeLocation) {
      out.push({
        level: Number(heading[1]),
        text: elementText(node),
        offset: node.sourceCodeLocation.startOffset,
      })
      continue
    }
    if (node.childNodes) for (let i = node.childNodes.length - 1; i >= 0; i--) stack.push(node.childNodes[i])
  }
  return out
}

/**
 * Map offsets in remark's raw-HTML value back into the prepared source. Remark
 * removes blockquote and list prefixes from that value, so it is a subsequence
 * of the positioned source span rather than a byte-for-byte slice.
 */
function htmlOffsetsInPrepared(
  value: string,
  offsets: readonly number[],
  prepared: string,
  start: number,
  end: number,
): Map<number, number> {
  const wanted = new Set(offsets)
  const mapped = new Map<number, number>()
  let preparedOffset = start
  for (let valueOffset = 0; valueOffset < value.length && preparedOffset < end; valueOffset++) {
    while (preparedOffset < end && prepared[preparedOffset] !== value[valueOffset]) preparedOffset++
    if (preparedOffset >= end) break
    if (wanted.has(valueOffset)) mapped.set(valueOffset, preparedOffset)
    preparedOffset++
  }
  return mapped
}

/**
 * A paragraph fragment for parse5 where only remark's actual HTML nodes remain
 * markup. Less-than signs in text and inline code are entities, so examples and
 * backslash-escaped tags stay visible text instead of becoming outline entries.
 * Each output character maps to its offset in the paragraph's prepared source.
 */
function paragraphHtmlFragment(source: string, paragraph: TextNode): { text: string; sourceOffsets: Int32Array } | null {
  const start = paragraph.position?.start.offset
  const end = paragraph.position?.end.offset
  if (start === undefined || end === undefined) return null

  const out: string[] = []
  const sourceOffsets: number[] = []
  let hasHeadingTag = false
  const append = (value: string, sourceOffset: number) => {
    out.push(value)
    for (let i = 0; i < value.length; i++) sourceOffsets.push(sourceOffset)
  }
  const appendText = (value: string, sourceOffset: number) => {
    for (const char of value) {
      const code = char.charCodeAt(0)
      if (code === 38 || code === 60 || code === 62) append(`&#${code};`, sourceOffset)
      else append(char, sourceOffset)
    }
  }

  const stack = [...(paragraph.children ?? [])].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as TextNode
    const nodeStart = node.position?.start.offset
    const nodeEnd = node.position?.end.offset
    if (node.type === 'html' && nodeStart !== undefined && nodeEnd !== undefined) {
      const raw = source.slice(nodeStart, nodeEnd)
      if (/^<h[1-6]\b/i.test(raw)) hasHeadingTag = true
      out.push(raw)
      for (let i = nodeStart; i < nodeEnd; i++) sourceOffsets.push(i - start)
      continue
    }
    if (node.type === 'text' || node.type === 'inlineCode' || node.type === 'inlineMath' || node.type === 'math') {
      appendText(node.value ?? '', Math.max(0, (nodeStart ?? start) - start))
      continue
    }
    if (Array.isArray(node.children)) {
      for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i])
    }
  }
  if (!hasHeadingTag) return null
  return { text: out.join(''), sourceOffsets: Int32Array.from(sourceOffsets) }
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
  const add = (level: number, text: string, preparedOffset: number | undefined) => {
    let offset = preparedOffset === undefined ? undefined : prepared.sourceOffsets[preparedOffset]
    if (!text || offset === undefined || offset < 0) return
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
      add((node as Heading).depth, headingText(node as Heading), node.position?.start.offset)
      continue
    }
    if (node.type === 'html' && node.value) {
      const nodeStart = node.position?.start.offset
      const nodeEnd = node.position?.end.offset
      if (nodeStart !== undefined && nodeEnd !== undefined) {
        const headings = htmlHeadings(node.value)
        const offsets = htmlOffsetsInPrepared(
          node.value,
          headings.map(h => h.offset),
          prepared.text,
          nodeStart,
          nodeEnd,
        )
        for (const h of headings) add(h.level, h.text, offsets.get(h.offset))
      }
      continue
    }
    // Inline heading tags arrive as separate HTML nodes inside a paragraph.
    // Parse a fragment that preserves only those nodes as markup, keeping code
    // examples and escaped tags as the literal text Preview shows.
    if (node.type === 'paragraph') {
      const fragment = paragraphHtmlFragment(prepared.text, node)
      if (fragment && node.position?.start.offset !== undefined) {
        for (const h of htmlHeadings(fragment.text)) {
          add(h.level, h.text, node.position.start.offset + fragment.sourceOffsets[h.offset])
        }
        continue
      }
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
