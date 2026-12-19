import { leadingMentionBoundary } from '../utils/fileTokens'

// Markdown list continuation for the chat composer's "new line" action.
//
// Pure text in, one edit out: the composer hands over its plain-text value and
// a collapsed caret, and gets back either `null` (insert an ordinary newline)
// or the single replacement that continues or ends the list item under the
// caret. The stored prompt stays plain text; nothing here knows about editor
// nodes.

/** One replacement of `value.slice(start, end)` by `insert`. */
export interface ListLineBreakEdit {
  start: number
  end: number
  insert: string
  /** Rewrites below the new item, each a span of the ORIGINAL value after
   *  `end`, in document order: the number of an ordered item, and the
   *  indentation of the lines nested under an item whose number changed width.
   *  Present only when a number changes. Apply them last to first, then the
   *  edit itself, so no offset moves under a later write. */
  renumber?: ListLineBreakEdit[]
}

/** `value` with `edit` and its renumbering applied. */
export function applyListEdit(value: string, edit: ListLineBreakEdit): string {
  let next = value
  for (const write of [...(edit.renumber ?? [])].reverse()) {
    next = next.slice(0, write.start) + write.insert + next.slice(write.end)
  }
  return next.slice(0, edit.start) + edit.insert + next.slice(edit.end)
}

/** A half-open `[start, end)` span the caret must not split (an inline chip). */
export interface ProtectedRange {
  start: number
  end: number
}

export interface ListMarker {
  indent: string
  bullet: string | null
  /** The item's number, or its letters (`a`, `ab`) or roman numeral (`iv`) on an indented item. */
  ordinal: string | null
  delimiter: string | null
  gap: string
  task: boolean
  taskGap: string
  /** Offset in the line where the item's own text begins. */
  contentStart: number
}

// indent, then a bullet or `N.`/`N)`/`a.`/`i.`, then at least one space or tab.
// A bare marker with nothing after it ("-", "2024.") is ordinary text, so a
// line that merely ends in a number never loses it on Enter. Letters are one or
// two lowercase ones and a roman numeral is up to `xxxviii`. These shapes alone
// match prose such as "ok. thanks", so `markerAt` also needs a list above the
// line and an ordinal that opens a list or counts on from the item before it.
const MARKER_RE = /^([ \t]*)(?:([-*+])|(\d+|[ivx]{1,7}|[a-z]{1,2})([.)]))([ \t]+)/

function matchMarker(line: string): RegExpExecArray | null {
  const match = MARKER_RE.exec(line)
  if (!match) return null
  if (match[3] && /^[a-z]/.test(match[3]) && match[1] === '') return null
  return match
}
const TASK_RE = /^\[[ xX]\](?=[ \t]|$)([ \t]*)/

/**
 * Where a list line's text starts: its indent plus marker plus gap (`1. ` is 3,
 * `- ` is 2). A nested item must start at least here to nest under CommonMark.
 */
export function listContentColumn(line: string): number | null {
  return matchMarker(line)?.[0].length ?? null
}

export function parseMarker(line: string): ListMarker | null {
  const match = matchMarker(line)
  if (!match) return null
  const [whole, indent, bullet, ordinal, delimiter, gap] = match
  const task = TASK_RE.exec(line.slice(whole.length))
  return {
    indent,
    bullet: bullet ?? null,
    ordinal: ordinal ?? null,
    delimiter: delimiter ?? null,
    gap,
    task: task !== null,
    taskGap: task ? task[1] || ' ' : '',
    contentStart: whole.length + (task ? task[0].length : 0),
  }
}

/** The marker of the list item at `lineStart`, or `null` for a line that is not one. */
export function markerAt(value: string, lineStart: number): ListMarker | null {
  const newline = value.indexOf('\n', lineStart)
  const marker = parseMarker(value.slice(lineStart, newline === -1 ? value.length : newline))
  if (!marker?.ordinal || /^\d/.test(marker.ordinal)) return marker
  return opensOrContinues(marker, listStack(value, lineStart)) ? marker : null
}

/** How an ordinal counts: `1`, `a` or `i`. */
export type OrdinalKind = 'number' | 'letter' | 'roman'

// Nesting depth picks the style: numbers, then letters, then roman numerals,
// and round again. Bullets cycle `-`, `*`, `+` the same way.
const KINDS: readonly OrdinalKind[] = ['number', 'letter', 'roman']
const BULLETS = ['-', '*', '+']

export function kindAtLevel(level: number): OrdinalKind {
  return KINDS[level % KINDS.length]
}

export function bulletAtLevel(level: number): string {
  return BULLETS[level % BULLETS.length]
}

interface StackItem {
  indent: number
  ordinal: string | null
}

// A lettered or roman item is a list item when a list line is indented less
// above it and it is either the first ordinal of its level's style or the one
// after the item before it at its indent. A word such as `ok.` is neither.
function opensOrContinues(marker: ListMarker, stack: readonly StackItem[]): boolean {
  const indent = marker.indent.length
  const level = stack.filter(item => item.indent < indent).length
  if (level === 0) return false
  const kind = ordinalKind(marker.ordinal!, level)
  if (marker.ordinal === firstOrdinal(kind)) return true
  const before = stack.find(item => item.indent === indent)?.ordinal
  return !!before && !/^\d/.test(before) && nextOrdinal(before, kind) === marker.ordinal
}

// The stack above every line start of one draft, built in one pass: a Tab over a
// selection asks for each of its lines, and the last draft asked about is reused.
let stackCache: { value: string; above: Map<number, StackItem[]> } | null = null

/**
 * The list items above the line that starts at `lineStart`, outermost first and
 * each indented more than the one before: the latest item at every indent.
 */
function listStack(value: string, lineStart: number): StackItem[] {
  if (stackCache?.value !== value) {
    const above = new Map<number, StackItem[]>()
    const stack: StackItem[] = []
    let start = 0
    for (const line of value.split('\n')) {
      above.set(start, [...stack])
      start += line.length + 1
      const marker = parseMarker(line)
      if (!marker) continue
      const indent = marker.indent.length
      if (marker.ordinal && !/^\d/.test(marker.ordinal) && !opensOrContinues(marker, stack)) continue
      while (stack.length > 0 && stack[stack.length - 1].indent >= indent) stack.pop()
      stack.push({ indent, ordinal: marker.ordinal })
    }
    stackCache = { value, above }
  }
  return stackCache.above.get(lineStart) ?? []
}

/**
 * How many list items enclose a line that starts at `lineStart` and sit at most
 * `maxIndent` in: the latest item above it at each shallower indent.
 */
export function listLevel(value: string, lineStart: number, maxIndent: number): number {
  return listStack(value, lineStart).filter(item => item.indent <= maxIndent).length
}

/** The kind of `ordinal` as typed at `level`: only a roman-shaped one (`i`, `v`, `x`, `ii`) depends on the level. */
export function ordinalKind(ordinal: string, level: number): OrdinalKind {
  if (/^\d/.test(ordinal)) return 'number'
  if (!/^[ivx]+$/.test(ordinal)) return 'letter'
  return kindAtLevel(level) === 'roman' ? 'roman' : 'letter'
}

/** The ordinal that opens a list of `kind`: `1` (zero padded as `like` is), `a` or `i`. */
export function firstOrdinal(kind: OrdinalKind, like = '1'): string {
  if (kind === 'letter') return 'a'
  if (kind === 'roman') return 'i'
  return like.length > 1 && like.startsWith('0') ? '1'.padStart(like.length, '0') : '1'
}

/** The next letters, `a` → `b`, `z` → `aa`, `az` → `ba`; `zz` repeats, as a third letter is not a marker. */
function nextLetters(letters: string): string {
  if (letters.length > 2 || letters === 'zz') return letters
  const last = letters.length - 1
  if (letters[last] !== 'z') return letters.slice(0, last) + String.fromCharCode(letters.charCodeAt(last) + 1)
  return letters.length === 1 ? 'aa' : `${nextLetters(letters.slice(0, last))}a`
}

const ROMAN_VALUES: readonly [number, string][] = [[10, 'x'], [9, 'ix'], [5, 'v'], [4, 'iv'], [1, 'i']]

function toRoman(value: number): string {
  let rest = value
  let roman = ''
  for (const [size, text] of ROMAN_VALUES) {
    for (; rest >= size; rest -= size) roman += text
  }
  return roman
}

// shortcut: no `l` or `c`, so a numeral past `xxxix` repeats; upgrade if a list goes past 39 siblings.
function nextRoman(roman: string): string {
  let value = 0
  let rest = roman
  for (const [size, text] of ROMAN_VALUES) {
    for (; rest.startsWith(text); rest = rest.slice(text.length)) value += size
  }
  if (rest !== '' || toRoman(value) !== roman || value >= 39) return roman
  return toRoman(value + 1)
}

/** `9` → `10`, `09` → `10`, `007` → `008`, `z` → `aa`, `ix` → `x`; unsafe integers repeat unchanged. */
export function nextOrdinal(ordinal: string, kind: OrdinalKind): string {
  if (kind === 'letter') return nextLetters(ordinal)
  if (kind === 'roman') return nextRoman(ordinal)
  const current = Number(ordinal)
  if (!Number.isSafeInteger(current) || !Number.isSafeInteger(current + 1)) return ordinal
  const next = String(current + 1)
  return ordinal.length > 1 && ordinal.startsWith('0') ? next.padStart(ordinal.length, '0') : next
}

function nextPrefix(marker: ListMarker, kind: OrdinalKind): string {
  const head = marker.bullet ?? `${nextOrdinal(marker.ordinal!, kind)}${marker.delimiter}`
  return `${marker.indent}${head}${marker.gap}${marker.task ? `[ ]${marker.taskGap}` : ''}`
}

// A mention starts a whitespace-free word, optionally after one opening
// wrapper, using the boundary mention resolution uses (`leadingMentionBoundary`
// in utils/fileTokens). A `$` only starts a skill mention before the skill
// slug's first character.
const MENTION_START_RE = new RegExp(`^(?:${leadingMentionBoundary})(?:@|\\$[a-z0-9])`)

// A plain-text @file or $skill mention the caret sits in the middle of.
function insideMentionToken(line: string, column: number): boolean {
  if (column === 0 || column >= line.length) return false
  if (/\s/.test(line[column - 1]) || /\s/.test(line[column])) return false
  // Walk back to the word's first character: linear in the word.
  let wordStart = column - 1
  while (wordStart > 0 && !/\s/.test(line[wordStart - 1])) wordStart -= 1
  return MENTION_START_RE.test(` ${line.slice(wordStart, Math.min(line.length, wordStart + 3))}`)
}

/**
 * The edit the composer's new-line action should make at `caret`, or `null`
 * for an ordinary newline.
 *
 * - On a list item, the break continues the list: same indent and bullet, or
 *   the next number with the same delimiter and zero padding; a task item
 *   continues as an unchecked `[ ]`. Text after the caret moves to the new
 *   item.
 * - On an empty item (marker and whitespace only) the marker is removed and
 *   the line is left empty, which is how a list is ended.
 * - A caret inside the marker, off a list line, or inside an inline chip or
 *   mention token gets `null`.
 */
export function listLineBreakEdit(
  value: string,
  caret: number,
  protectedRanges: readonly ProtectedRange[] = [],
): ListLineBreakEdit | null {
  if (caret < 0 || caret > value.length) return null
  if (protectedRanges.some(range => range.start < caret && caret < range.end)) return null
  const lineStart = value.lastIndexOf('\n', caret - 1) + 1
  const newline = value.indexOf('\n', caret)
  const lineEnd = newline === -1 ? value.length : newline
  const line = value.slice(lineStart, lineEnd)
  const marker = markerAt(value, lineStart)
  if (!marker) return null
  const column = caret - lineStart
  if (column < marker.contentStart) return null
  if (insideMentionToken(line, column)) return null
  if (line.slice(marker.contentStart).trim() === '') {
    return removeMarker({ start: lineStart, end: lineEnd, insert: '' }, value, lineStart, lineEnd, marker, protectedRanges)
  }
  const kind = markerKind(value, lineStart, marker)
  const edit: ListLineBreakEdit = { start: caret, end: caret, insert: `\n${nextPrefix(marker, kind)}` }
  // The new item takes the next number, so the items below move down by one.
  return withRenumber(edit, value, lineEnd, marker, kind, protectedRanges, marker.ordinal && nextOrdinal(nextOrdinal(marker.ordinal, kind), kind))
}

/** `edit` that removes an ordered item's marker, with the items below moved
 *  up by one into the number it gave up, so Enter then Backspace (or Enter on
 *  that empty item) puts the list back as it was. */
function removeMarker(
  edit: ListLineBreakEdit,
  value: string,
  lineStart: number,
  lineEnd: number,
  marker: ListMarker,
  protectedRanges: readonly ProtectedRange[],
): ListLineBreakEdit {
  return withRenumber(edit, value, lineEnd, marker, markerKind(value, lineStart, marker), protectedRanges, marker.ordinal)
}

function markerKind(value: string, lineStart: number, marker: ListMarker): OrdinalKind {
  return ordinalKind(marker.ordinal ?? '1', listLevel(value, lineStart, marker.indent.length - 1))
}

function withRenumber(
  edit: ListLineBreakEdit,
  value: string,
  lineEnd: number,
  marker: ListMarker,
  kind: OrdinalKind,
  protectedRanges: readonly ProtectedRange[],
  first: string | null,
): ListLineBreakEdit {
  if (first === null) return edit
  const renumber = renumberFollowing(value, lineEnd, marker, kind, protectedRanges, first)
  if (renumber.length) edit.renumber = renumber
  return edit
}

/**
 * The number rewrites for the ordered items below `marker`'s line: the first
 * of them becomes `first` and each later one counts on from it. A new item
 * passes the number after its own, so `1. |foo` / `2. bar` ends as 1, 2, 3
 * rather than repeating 2; a removed marker passes its own number, so the
 * items below close the gap it leaves.
 *
 * Only a run the user already numbered in sequence moves: siblings at the same
 * indent with the same delimiter, each one higher than the item before it. The
 * first sibling off that count (a `1.` / `1.` / `1.` list, a deliberate jump),
 * a blank line, or a line at a shallower or equal indent that is not a sibling
 * ends the run, and nothing past it changes. Deeper lines (nested items, wrapped
 * text) are never renumbered. When a rewritten number gains or loses a digit,
 * the lines nested under that item move by as many columns (`nestedShifts`),
 * so they stay under it.
 */
export function renumberFollowing(
  value: string,
  lineEnd: number,
  marker: ListMarker,
  kind: OrdinalKind,
  protectedRanges: readonly ProtectedRange[],
  first: string,
): ListLineBreakEdit[] {
  const writes: ListLineBreakEdit[] = []
  let typed = marker.ordinal!
  let assigned = first
  let pos = lineEnd
  while (pos < value.length) {
    const start = pos + 1
    const newline = value.indexOf('\n', start)
    const end = newline === -1 ? value.length : newline
    pos = end
    const line = value.slice(start, end)
    if (line.trim() === '') break
    const sibling = parseMarker(line)
    if (sibling && sibling.indent === marker.indent && sibling.ordinal !== null) {
      if (sibling.delimiter !== marker.delimiter) break
      typed = nextOrdinal(typed, kind)
      if (sibling.ordinal !== typed) break
      const digitsStart = start + sibling.indent.length
      const digitsEnd = digitsStart + sibling.ordinal.length
      if (protectedRanges.some(range => range.start < digitsEnd && digitsStart < range.end)) break
      if (sibling.ordinal !== assigned) {
        writes.push({ start: digitsStart, end: digitsEnd, insert: assigned })
        const grown = assigned.length - sibling.ordinal.length
        // The text column as typed: indent, number, one delimiter character, gap.
        const column = digitsEnd - start + 1 + sibling.gap.length
        if (grown) writes.push(...nestedShifts(value, end, sibling.indent.length, column, grown))
      }
      assigned = nextOrdinal(assigned, kind)
      continue
    }
    const indent = /^[ \t]*/.exec(line)![0]
    if (indent.length <= marker.indent.length) break
  }
  return writes
}

/**
 * The edit that moves a nested line `columns` further in, or back out when
 * negative, at `at`, the end of its indentation: that many spaces added there,
 * or up to that many of the spaces in front of it removed.
 */
export function indentShift(value: string, at: number, columns: number): ListLineBreakEdit {
  if (columns >= 0) return { start: at, end: at, insert: ' '.repeat(columns) }
  let spare = 0
  while (spare < -columns && value[at - spare - 1] === ' ') spare += 1
  return { start: at - spare, end: at, insert: '' }
}

/**
 * The moves that keep the lines nested under an item on its text column when
 * its number changes width by `columns`. The item's line ends at `lineEnd`, its
 * marker is indented `floor` characters and its text started at `column`. A
 * line indented to `column` or past it is nested and moves. A blank line and a
 * line short of `column` stay. The first line indented `floor` or less ends
 * the item.
 */
export function nestedShifts(value: string, lineEnd: number, floor: number, column: number, columns: number): ListLineBreakEdit[] {
  const writes: ListLineBreakEdit[] = []
  let pos = lineEnd
  while (pos < value.length) {
    const start = pos + 1
    const newline = value.indexOf('\n', start)
    const end = newline === -1 ? value.length : newline
    pos = end
    const line = value.slice(start, end)
    if (line.trim() === '') continue
    let indent = 0
    while (line[indent] === ' ' || line[indent] === '\t') indent += 1
    if (indent <= floor) break
    if (indent < column) continue
    const move = indentShift(value, start + indent, columns)
    // A tab-indented line has no space to give back.
    if (move.start < move.end || move.insert) writes.push(move)
  }
  return writes
}

/**
 * The edit the composer's Backspace should make at `caret`, or `null` for an
 * ordinary one-character delete.
 *
 * Backspace with the caret right where a list item's text begins removes the
 * whole marker in one press: the bullet or number, its delimiter, the gap and
 * any `[ ]` task box. Without this, clearing a `2. ` the Enter key just made
 * takes three presses, and `  - [ ] ` takes eight.
 *
 * - An empty item (marker and whitespace only) is cleared to an empty line,
 *   indent included: the same result as Enter on that item, so either key
 *   ends the list in one press.
 * - An item with text keeps its indent and its text and loses only the
 *   marker, so the text stays where it was as a plain line.
 * - A caret anywhere else (inside or before the marker, mid-text, off a list
 *   line, inside an inline chip) gets `null`.
 */
export function listMarkerBackspaceEdit(
  value: string,
  caret: number,
  protectedRanges: readonly ProtectedRange[] = [],
): ListLineBreakEdit | null {
  if (caret <= 0 || caret > value.length) return null
  if (protectedRanges.some(range => range.start < caret && caret < range.end)) return null
  const lineStart = value.lastIndexOf('\n', caret - 1) + 1
  const newline = value.indexOf('\n', caret)
  const lineEnd = newline === -1 ? value.length : newline
  const line = value.slice(lineStart, lineEnd)
  const marker = markerAt(value, lineStart)
  if (!marker || caret - lineStart !== marker.contentStart) return null
  if (line.slice(marker.contentStart).trim() === '') {
    return removeMarker({ start: lineStart, end: lineEnd, insert: '' }, value, lineStart, lineEnd, marker, protectedRanges)
  }
  return { start: lineStart + marker.indent.length, end: caret, insert: '' }
}
