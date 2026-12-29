// Split a leading YAML frontmatter block off a markdown document for the FILE
// PREVIEW surface, so the preview shows it as a metadata strip instead of
// mis-parsing the `---` fence as a GFM thematic break + setext heading. The
// chat MarkdownRenderer does not call this; it is reached only through
// ContentRenderer's frontmatter split.
//
// The block is the one the shared reader's `splitBlock` finds: the document
// opens with `---` and a later line starting with `---` closes it. Parsing is deliberately tolerant and
// read-only — a display surface never rewrites the file — and preserves key
// order so the strip reads top-to-bottom as authored.
//
// The strip shows every key and every value as the file writes it. Like the
// rendered markdown body, which drops `<!-- -->` comments, it does not show a
// top-level value's YAML `#` comment, `!!tag` or `&anchor`; the raw editor
// shows them. A nested map is the exception: it is shown as its source lines
// from its first key on, so a comment after that key shows too (one before it
// shows in neither strip). A block whose keys or values the strip cannot all
// show stays unsplit.
//
// This module owns only what the preview adds on top of the shared reader: the
// block's line count (`findFrontmatterBlock`, over the reader's `splitBlock`) and the `splitFrontmatter` adapter that
// builds a body padded so every body line keeps its true source line number
// (see `body` below). Each key and value is flattened by the shared reader's
// `keyDisplayText` and `nodeText` in `SkillForm.tsx`, the functions behind
// `parseFrontmatter`, so the preview strip and the skill meta strips show the
// same text. The block is parsed once here, as the shared reader parses it.
import { isMap, isScalar, isSeq, parseDocument } from 'yaml'
import { keyDisplayText, nodeText, scalarDisplayText, splitBlock } from '../SkillForm'

/** The boundaries of a leading frontmatter block within the raw document.
 *  All offsets are character indices into the original `raw` string, so a
 *  caller can slice whatever shape it needs (trimmed body, padded body, the
 *  block text) without re-running the fence scan. */
export interface FrontmatterBlock {
  /** The YAML text between the fences (no fence lines, no surrounding newlines). */
  block: string
  /** Index in `raw` where the body begins: right after the closing `---`, as
   *  the shared reader's `splitBlock` slices it. */
  bodyStart: number
  /** Number of source lines the block occupied, fences included — i.e. the
   *  1-based line of the closing fence, so the body starts on the next line.
   *  The preview pads the body with this many blank lines so every body line
   *  keeps its true source line number. */
  blockLineCount: number
}

/** Find a leading frontmatter block where the shared reader's `splitBlock` finds
 *  it, or null when it finds none. Pure boundary finding, no YAML parse, and no
 *  fence rule of its own, so this strip and the skill meta strips read one block.
 *  The positions below take the block to start on line 2, so an opening line that
 *  holds more than the fence and spaces leaves the file unsplit. */
export function findFrontmatterBlock(raw: string): FrontmatterBlock | null {
  const split = splitBlock(raw)
  if (!split) return null
  let block = split.block
  if (raw[split.blockStart - 1] !== '\n') {
    // `splitBlock` starts the block right after `---`, so spaces after the fence open it.
    const openEnd = raw.indexOf('\n')
    if (openEnd < 0 || raw.slice(3, openEnd).trim() !== '') return null
    block = block.slice(block.indexOf('\n') + 1)
  }
  // The 1-based line of the closing fence: the line breaks before it, plus one.
  const blockLineCount = (raw.slice(0, split.bodyStart).match(/\n/g)?.length ?? 0) + 1
  return { block, bodyStart: split.bodyStart, blockLineCount }
}

/** A leading block whose text YAML reads cleanly as a map: frontmatter, even
 *  when the strip leaves it unsplit (a list of maps). Two horizontal rules
 *  around prose, or a block YAML cannot read, is not, and the file preview
 *  treats it as main did. Parsed as `splitFrontmatter` parses it. */
export function findYamlFrontmatterBlock(raw: string): FrontmatterBlock | null {
  const found = findFrontmatterBlock(raw)
  if (!found) return null
  const doc = parseDocument(`${found.block}\n`)
  return doc.errors.length === 0 && isMap(doc.contents) ? found : null
}

export interface FrontmatterEntry {
  key: string
  /** The value as `parseFrontmatter` flattens it: scalars as text, sequences
   *  joined with `, `, and a nested map as its source text. */
  value: string
  /** Where the key itself sits in the full document, same shape as `sourcepos`,
   *  so a comment on the key resolves to its own line, not the first line that
   *  repeats its text. Absent when the key has no source range. */
  keySourcepos?: string
  /** Where the value sits in the full document, as `startLine:startCol-endLine:endCol`
   *  (1-based, end column exclusive), the `data-sourcepos` shape the inline-comment
   *  resolver reads. Absent when the value has no source text (an empty value). */
  sourcepos?: string
  /** For a list value: each item's own text and position, so a comment on one
   *  item resolves to that item's line, not to the first line that repeats its
   *  text. Present only when the items joined with `, ` equal `value` exactly. */
  items?: { text: string; sourcepos: string }[]
  /** For a nested map value: one row per source line. `text` is the row's source
   *  text without its leading spaces, and `indent` is how many columns deeper it
   *  sits than the shallowest row, so the card draws the tree with layout while
   *  the text stays exactly the span `sourcepos` names. Each row carries its own
   *  position, so a comment on `fontSize` resolves to that line. */
  lines?: { text: string; indent: number; sourcepos: string }[]
}

export interface FrontmatterSplit {
  /** Ordered key/value entries, empty when there is no frontmatter block. */
  entries: FrontmatterEntry[]
  /** The markdown body the preview renders. When a block was stripped this is
   *  the body PADDED with as many leading blank lines as the block occupied, so
   *  every body line keeps the same 1-based source line number it has in the
   *  full document. That alignment is load-bearing: the preview renders this
   *  string with `sourcePos`, but the inline-comment resolver indexes the full
   *  file, so an unpadded body would shift every `data-sourcepos` line up by the
   *  block's height and anchor body comments to the wrong source line. Leading
   *  blank lines render as nothing, so the preview looks unchanged. Equals the
   *  input verbatim when there is no block. */
  body: string
  /** True only when a well-formed block was found and it held at least one field. */
  hasFrontmatter: boolean
}

const NO_FRONTMATTER: FrontmatterSplit = { entries: [], body: '', hasFrontmatter: false }

/** A top-level pair of the block's map, as the `yaml` parser gives it. */
type TopPair = { key: unknown; value: unknown }

/** Whether a top-level value is a list the strip cannot show without
 *  losing information: an empty list, an item that is not a plain value, or an
 *  item with no display text (an explicit empty string or bare `-`). The shared
 *  reader drops such items, so the strip would show a shorter list than the file
 *  holds, or make an empty list indistinguishable from a missing value.
 *  This only checks shape; values still come from the shared reader. */
function hasUnshownValue(block: string, pairs: TopPair[]): boolean {
  return pairs.some((pair) => isSeq(pair.value) && (pair.value.items.length === 0 || pair.value.items.some((item) => !isScalar(item) || scalarDisplayText(item, block) === '')))
}

/** Where each line of the last block asked about starts, so a position costs a
 *  binary search instead of a slice of the block per node. */
let lineStartCache: { block: string; starts: number[] } | null = null
function lineStartsOf(block: string): number[] {
  if (lineStartCache?.block !== block) {
    const starts = [0]
    for (let i = block.indexOf('\n'); i >= 0; i = block.indexOf('\n', i + 1)) starts.push(i + 1)
    lineStartCache = { block, starts }
  }
  return lineStartCache.starts
}

/** The 0-based index of the block line holding `offset` (clamped to the block). */
function lineIndexAt(block: string, offset: number): number {
  const at = Math.min(offset, block.length)
  const starts = lineStartsOf(block)
  let lo = 0
  let hi = starts.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (starts[mid] <= at) lo = mid
    else hi = mid - 1
  }
  return lo
}

/** The 1-based document position of `offset` into a block that starts on line 2
 *  (the line after the opening fence). An offset past the block's end (a range
 *  ending on the line break the parser was given) counts as its end. */
function docPosition(block: string, offset: number): string {
  const at = Math.min(offset, block.length)
  const line = lineIndexAt(block, at)
  return `${line + 2}:${at - lineStartsOf(block)[line] + 1}`
}

/** Position of one parsed node in the full document, or undefined when it has no source text. */
function nodePosition(block: string, node: unknown): string | undefined {
  const range = (node as { range?: [number, number, number] } | null)?.range
  if (!range || range[1] <= range[0]) return undefined
  // A block scalar's range starts at its `|` or `>` header, which the strip does
  // not show; start at its first content line, so a selected character maps to
  // the content, not to a header character that looks the same.
  let start = range[0]
  const type = isScalar(node) ? node.type : undefined
  if (type === 'BLOCK_LITERAL' || type === 'BLOCK_FOLDED') {
    const nl = block.indexOf('\n', range[0])
    if (nl >= 0 && nl + 1 < range[1]) start = nl + 1
  }
  return `${docPosition(block, start)}-${docPosition(block, range[1])}`
}

/** Per-item positions for each top-level list value, keyed by the shown key.
 *  Item text comes from the shared `scalarDisplayText`, and an item the shared
 *  reader drops (one with no text) is dropped here too, so the items join to the
 *  same value the reader shows. A list is left out unless every kept item has a
 *  source range. */
function itemPositions(block: string, pairs: TopPair[]): Map<string, { text: string; sourcepos: string }[]> {
  const out = new Map<string, { text: string; sourcepos: string }[]>()
  for (const pair of pairs) {
    if (!isSeq(pair.value)) continue
    const items = pair.value.items
      .map((item) => ({ text: isScalar(item) ? scalarDisplayText(item, block) : '', sourcepos: nodePosition(block, item) ?? '' }))
      .filter((i) => i.text !== '')
    if (items.length > 0 && items.every((i) => i.sourcepos)) out.set(keyDisplayText(pair, block), items)
  }
  return out
}

/** Per-line rows for each top-level key whose value is a nested map, keyed by
 *  the shown key. Rows keep the source's relative indentation (dedented by the
 *  shallowest line) so a map nested to any depth keeps its shape. */
function mapLines(block: string, pairs: TopPair[]): Map<string, { text: string; indent: number; sourcepos: string }[]> {
  const out = new Map<string, { text: string; indent: number; sourcepos: string }[]>()
  const sourceLines = block.split('\n')
  const lineStarts = lineStartsOf(block)
  for (const pair of pairs) {
    if (!isMap(pair.value)) continue
    const range = (pair.value as { range?: [number, number, number] }).range
    if (!range || range[1] <= range[0]) continue
    const first = lineIndexAt(block, range[0])
    const last = lineIndexAt(block, Math.max(range[0], range[1] - 1))
    // Clip the first and last row to the value node itself, so a flow map on its
    // key's line (`settings: {a: 1}`) does not repeat the key in the value cell.
    const rows: { index: number; text: string; col: number; indent: number }[] = []
    for (let i = first; i <= last; i++) {
      const line = sourceLines[i].replace(/\r$/, '')
      const from = i === first ? range[0] - lineStarts[i] : 0
      const to = i === last ? Math.min(line.length, range[1] - lineStarts[i]) : line.length
      // Trailing spaces are kept: inside a block scalar they are part of the value.
      const seg = line.slice(from, to)
      // Only spaces indent YAML, so only spaces become padding; a tab after
      // them is content and stays in the text.
      const text = seg.replace(/^ +/, '')
      // A blank line stays a row: inside a block scalar (`template: |`) it is
      // part of the value, so dropping it would show text the file does not hold.
      // A whitespace-only line keeps its spaces past the dedent (content inside
      // a block scalar); they are trimmed to the base below.
      if (text.trim() === '' && !text.includes('\t')) { rows.push({ index: i, text: seg, col: from, indent: -1 }); continue }
      // A flow map starts mid-line, so its first row dedents by the line's own indent.
      const col = from + (seg.length - text.length)
      rows.push({ index: i, text, col, indent: i === first ? line.length - line.trimStart().length : col })
    }
    if (!rows.some((r) => r.text !== '')) continue
    // A loop, not `Math.min(...)`: a spread passes one argument per row and
    // throws past the engine's argument limit on a very long map. Blank rows
    // (indent -1) have no indent of their own and do not set the base.
    let base = Infinity
    for (const r of rows) if (r.indent >= 0 && r.indent < base) base = r.indent
    out.set(
      keyDisplayText(pair, block),
      // The row's text is exactly its source span, so a selection inside it maps
      // back to that line; the indent is layout (`indent`), never text.
      rows.map((r) => {
        // A blank row (indent -1) holds its raw line: keep what lies past the base.
        const cut = r.indent < 0 ? Math.min(base, r.text.length) : 0
        const text = r.text.slice(cut)
        const col = r.col + cut
        return { text, indent: r.indent < 0 ? 0 : r.indent - base, sourcepos: `${r.index + 2}:${col + 1}-${r.index + 2}:${col + text.length + 1}` }
      }),
    )
  }
  return out
}

/** Each top-level key's value position in the full document, keyed by the
 *  shown key. A key without a value in the source is left out. */
function valuePositions(block: string, pairs: TopPair[]): Map<string, string> {
  const positions = new Map<string, string>()
  for (const pair of pairs) {
    const pos = nodePosition(block, pair.value)
    if (pos) positions.set(keyDisplayText(pair, block), pos)
  }
  return positions
}

/** Each top-level key's own position in the full document, keyed by the shown key. */
function keyPositions(block: string, pairs: TopPair[]): Map<string, string> {
  const positions = new Map<string, string>()
  for (const pair of pairs) {
    const pos = nodePosition(block, pair.key)
    if (pos) positions.set(keyDisplayText(pair, block), pos)
  }
  return positions
}

export function splitFrontmatter(raw: string): FrontmatterSplit {
  const found = findFrontmatterBlock(raw)
  if (!found) return { ...NO_FRONTMATTER, body: raw }
  const block = found.block

  // A block YAML cannot parse cleanly (a duplicated key, for one) is left as the
  // file holds it: the shared reader keeps the last duplicate while the position
  // maps keep the first, so the strip would hide text and anchor comments wrongly.
  // Parsed exactly as the shared reader parses it (`readBlock` adds the line
  // break the closing fence ends), so a keep-chomped `|+` value reads the same
  // in both. The break is appended, so every range still indexes `block`.
  const doc = parseDocument(`${block}\n`)
  if (doc.errors.length > 0 || !isMap(doc.contents)) return { ...NO_FRONTMATTER, body: raw }
  const pairs: TopPair[] = doc.contents.items
  // Strip only when every top-level pair becomes its own row. A key the reader
  // cannot name (`? [a, b]`, an empty key) is dropped from its fields, and two
  // keys written differently but read alike (`"1"` and `1`) share one field, so
  // the strip would hide a key and its value. Keys that differ only by spaces
  // or line breaks at their ends (`"name "` and `name`) look the same in a row.
  const keys = pairs.map((pair) => keyDisplayText(pair, block))
  const seen = keys.map((key) => key.trim())
  if (seen.some((key) => key === '') || new Set(seen).size !== seen.length) return { ...NO_FRONTMATTER, body: raw }
  // The shared reader drops a list item that is not a plain value (a list of
  // maps, a list of lists), so the strip would show less than the file holds.
  // Leave such a document unsplit, so every word stays visible and findable.
  if (hasUnshownValue(block, pairs)) return { ...NO_FRONTMATTER, body: raw }

  const positions = valuePositions(block, pairs)
  const keyPos = keyPositions(block, pairs)
  const lists = itemPositions(block, pairs)
  const maps = mapLines(block, pairs)
  // One row per parsed pair, in file order, its text from the shared `nodeText`.
  // Not `Object.entries` of the reader's `meta` object: that orders integer-like
  // keys first, and a `__proto__` key is not stored on a plain object at all.
  const entries: FrontmatterEntry[] = pairs.map((pair, index) => {
    const key = keys[index]
    const value = nodeText(pair.value, block)
    const sourcepos = value ? positions.get(key) : undefined
    const items = lists.get(key)
    const itemsMatch = items && items.map((i) => i.text).join(', ') === value
    const lines = value ? maps.get(key) : undefined
    const keySourcepos = keyPos.get(key)
    return { key, value, ...(keySourcepos ? { keySourcepos } : {}), ...(sourcepos ? { sourcepos } : {}), ...(itemsMatch ? { items } : {}), ...(lines ? { lines } : {}) }
  })
  if (entries.length === 0) return { ...NO_FRONTMATTER, body: raw }

  // Pad the body with one blank line per stripped source line so body line
  // numbers stay aligned with the full document (see `body` doc above).
  // The body text starts on the closing fence's own line, after the `---`.
  const rawBody = raw.slice(found.bodyStart)
  const body = '\n'.repeat(found.blockLineCount - 1) + rawBody
  return { entries, body, hasFrontmatter: true }
}
