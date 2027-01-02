/**
 * GFM alert callouts: a blockquote whose first line is exactly `[!NOTE]`,
 * `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]` or `[!CAUTION]` (any case) becomes
 * `div.mc-callout.mc-callout-<kind>` holding `p.mc-callout-title` and
 * `div.mc-callout-body` (theming contract, *Markdown hooks*). Only known mdast
 * node types are used, re-tagged through `data.hName`, so later passes still
 * read the tree.
 */
import type { Blockquote, Nodes, Paragraph, Root } from 'mdast'
import type { Point } from 'unist'
import type { VFile } from 'vfile'
import { i18nT } from '../../i18n/t'

export const CALLOUT_KINDS = ['note', 'tip', 'important', 'warning', 'caution'] as const
export type CalloutKind = (typeof CALLOUT_KINDS)[number]

// The marker alone on the first line; trailing spaces or tabs are allowed.
const MARKER_RE = /^\[!(note|tip|important|warning|caution)\][ \t]*(?:\r?\n|$)/i

const TITLE_KEYS: Record<CalloutKind, string> = {
  note: 'components.markdownRenderer.callout_note',
  tip: 'components.markdownRenderer.callout_tip',
  important: 'components.markdownRenderer.callout_important',
  warning: 'components.markdownRenderer.callout_warning',
  caution: 'components.markdownRenderer.callout_caution',
}

/** The kind a blockquote's first line names, with that line removed from it;
 *  null when it is not an alert. Mutates only on a match. */
function takeMarker(quote: Blockquote, source: string | undefined): CalloutKind | null {
  const first = quote.children[0]
  if (first?.type !== 'paragraph') return null
  const head = first.children[0]
  if (head?.type !== 'text') return null
  // The marker must open the quote's first line, not a later one.
  if (quote.position && head.position && head.position.start.line !== quote.position.start.line) return null
  const m = MARKER_RE.exec(head.value)
  if (!m) return null
  const at = head.position?.start.offset
  // An escaped `\[!NOTE]` or `[\!NOTE]` decodes to the same text; the source
  // must spell the whole marker as written.
  const marker = m[1].length + 3
  if (source !== undefined && at !== undefined && source.slice(at, at + marker) !== head.value.slice(0, marker)) return null
  // `[!NOTE]` is the paragraph's whole first line only when the line ends in
  // the text itself (a newline) or the text ends and a hard break follows.
  const rest = head.value.slice(m[0].length)
  if (!m[0].endsWith('\n') && first.children.length > 1 && first.children[1].type !== 'break') return null
  // Trailing spaces make that break; a backslash is text after the marker.
  const brAt = first.children[1]?.type === 'break' ? first.children[1].position?.start.offset : undefined
  if (!m[0].endsWith('\n') && source !== undefined && brAt !== undefined && source[brAt] === '\\') return null
  if (rest) {
    head.value = rest
    const start = source !== undefined && at !== undefined && head.position ? bodyStart(source, at, head.position.start.line) : undefined
    if (start && head.position) head.position = { ...head.position, start }
    else delete head.position
  } else {
    first.children.splice(0, first.children[1]?.type === 'break' ? 2 : 1)
  }
  if (first.children.length === 0) quote.children.shift()
  else if (first.position) {
    const start = first.children[0].position?.start
    if (start) first.position = { ...first.position, start: { ...start } }
    else delete first.position
  }
  return m[1].toLowerCase() as CalloutKind
}

/** Where the body begins: the line after the marker, past its quote prefix. */
function bodyStart(source: string, markerAt: number, markerLine: number): Point | undefined {
  const nl = source.indexOf('\n', markerAt)
  if (nl === -1) return undefined
  let i = nl + 1
  while (i < source.length && ' \t>'.includes(source[i])) i++
  return { line: markerLine + 1, column: i - nl, offset: i }
}

function toCallout(quote: Blockquote, kind: CalloutKind): void {
  const title: Paragraph = {
    type: 'paragraph',
    data: { hName: 'p', hProperties: { className: ['mc-callout-title'] } },
    children: [
      { type: 'text', value: '', data: { hName: 'span', hProperties: { className: ['mc-callout-icon'], ariaHidden: 'true' } } },
      { type: 'text', value: i18nT(TITLE_KEYS[kind]) },
    ],
  }
  const body: Blockquote = {
    type: 'blockquote',
    data: { hName: 'div', hProperties: { className: ['mc-callout-body'] } },
    children: quote.children,
  }
  quote.data = { ...quote.data, hName: 'div', hProperties: { className: ['mc-callout', `mc-callout-${kind}`], role: 'note' } }
  quote.children = [title, body]
}

export function remarkGfmAlerts() {
  return (tree: Root, file?: VFile) => {
    const source = typeof file?.value === 'string' ? file.value : undefined
    const bodies = new WeakSet<Nodes>()
    const walk = (node: Nodes) => {
      if (node.type === 'blockquote' && !bodies.has(node)) {
        const kind = takeMarker(node, source)
        if (kind) {
          toCallout(node, kind)
          bodies.add(node.children[1])
        }
      }
      if ('children' in node) for (const child of node.children) walk(child)
    }
    walk(tree)
  }
}
