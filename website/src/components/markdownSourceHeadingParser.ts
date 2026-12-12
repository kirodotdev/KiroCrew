import type { Heading, Nodes as MdastNode, Root as MdastRoot } from 'mdast'
import remarkParse from 'remark-parse'
import { unified } from 'unified'

import { fixCodeFences } from './markdown/fixCodeFences'
import { REMARK_PLUGINS } from './markdown/remarkPlugins'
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
 * Apply Preview's fence repair before parsing, and record which original line
 * contributed characters to each prepared line. fixCodeFences only inserts
 * characters, so walking the original as a subsequence preserves exact line
 * identity even when one source line becomes several prepared lines.
 */
function prepareSource(source: string): { text: string; originalLines: number[] } {
  const text = fixCodeFences(source)
  const originalLines: number[] = []
  let sourceOffset = 0
  let sourceLine = 1
  let preparedLine = 1

  for (let i = 0; i < text.length; i++) {
    const char = text[i]
    if (char === source[sourceOffset]) {
      originalLines[preparedLine - 1] ??= sourceLine
      sourceOffset++
      if (char === '\n' || (char === '\r' && source[sourceOffset] !== '\n')) sourceLine++
    }
    if (char === '\n' || (char === '\r' && text[i + 1] !== '\n')) preparedLine++
  }
  if (sourceOffset !== source.length) {
    throw new Error('Markdown source preparation must only insert characters')
  }
  return { text, originalLines }
}

/** Parse source headings with Preview's grammar and map them to original lines. */
export function parseSourceHeadings(source: string): SourceHeading[] {
  const prepared = prepareSource(source)
  const parsed = SOURCE_HEADING_PARSER.parse(prepared.text)
  const tree = SOURCE_HEADING_PARSER.runSync(parsed, prepared.text) as MdastRoot
  const out: SourceHeading[] = []
  const stack: MdastNode[] = [...tree.children].reverse()
  while (stack.length > 0) {
    const node = stack.pop() as TextNode
    if (node.type === 'heading') {
      const text = headingText(node as Heading)
      const preparedLine = node.position?.start.line
      const line = preparedLine === undefined ? undefined : prepared.originalLines[preparedLine - 1]
      if (text && line !== undefined) out.push({ level: (node as Heading).depth, text, line })
      continue
    }
    if (Array.isArray(node.children)) {
      for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i])
    }
  }
  return out
}
