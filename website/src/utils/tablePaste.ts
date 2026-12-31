import type { Element as HastElement, ElementContent } from 'hast'

import { hastTableToMarkdown } from './tableClipboard'

/**
 * Turn spreadsheet cells on the clipboard into a GFM table for a paste into a
 * Markdown file. Spreadsheets put the cells on the clipboard twice: as an HTML
 * `<table>` and as tab-separated plain text. Both are rebuilt as a hast table
 * and serialized by `hastTableToMarkdown`, the same code that copies a chat
 * table, so escaping and header rules match.
 *
 * Returns null for anything else, and the caller pastes the plain text as is.
 */

/** Past this the paste is left alone: the serializer spreads rows into one call. */
const MAX_ROWS = 5000

/** Tags whose text is not part of what the reader copied. */
const SKIP = new Set(['style', 'script', 'template', 'title', 'meta', 'link', 'head'])

function el(tagName: string, children: ElementContent[], properties: HastElement['properties'] = {}): HastElement {
  return { type: 'element', tagName, properties, children }
}

function domToHast(node: Node): ElementContent | null {
  if (node.nodeType === Node.TEXT_NODE) return { type: 'text', value: node.textContent ?? '' }
  if (node.nodeType !== Node.ELEMENT_NODE) return null
  const e = node as Element
  const tag = e.tagName.toLowerCase()
  if (SKIP.has(tag)) return null
  const properties: HastElement['properties'] = {}
  for (const [attr, prop] of [['colspan', 'colSpan'], ['rowspan', 'rowSpan'], ['align', 'align'], ['style', 'style'], ['href', 'href'], ['alt', 'alt']]) {
    const v = e.getAttribute(attr)
    if (v !== null) properties[prop] = v
  }
  const children = [...e.childNodes].map(domToHast).filter((c): c is ElementContent => c !== null)
  return el(tag, children, properties)
}

/** All visible text of a node with whitespace dropped, for comparing content. */
function bareText(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return (node.textContent ?? '').replace(/\s+/g, '')
  if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has((node as Element).tagName.toLowerCase())) return ''
  return [...node.childNodes].map(bareText).join('')
}

/** The table, when the HTML is one table and nothing else a reader would see,
 *  and the plain text beside it is the same text as TSV rows (a code view laid
 *  out as a table writes tab-indented lines; text hidden by a class is not in
 *  the plain text). */
function htmlTable(html: string, text: string): string | null {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const table = doc.querySelector('table')
  // One cell, one row or one column is copied text, not a table to keep.
  if (table === null || table.rows.length < 2 || table.rows.length > MAX_ROWS) return null
  if (![...table.rows].some(r => r.cells.length > 1)) return null
  const lines = tsvLines(text)
  if (bareText(doc.body) !== bareText(table) || lines?.length !== table.rows.length) return null
  if (bareText(table) !== lines.join('').replace(/\s+/g, '')) return null
  // A caption, hidden text or two blocks in one cell would not survive one table line.
  if (table.querySelector('caption, [hidden]') !== null) return null
  if ([...table.querySelectorAll('[style]')].some(e => /display\s*:\s*none|visibility\s*:\s*hidden/i.test(e.getAttribute('style') ?? ''))) return null
  if ([...table.querySelectorAll('td, th')].some(c => c.querySelectorAll('p, div, li, pre, blockquote').length > 1)) return null
  return hastTableToMarkdown(domToHast(table) as HastElement) || null
}

/** The lines of tab-separated text as a spreadsheet writes it: two or more
 *  lines with the same number of tabs, and not every line indented with a tab
 *  (code); else null. A quoted field (it may hold a tab or a line break) also
 *  gives null, as does a field the table would change: a run of spaces, a
 *  no-break space (the table makes it a plain one), an edge space, or a field
 *  of spaces alone (the table would make it an empty cell). An empty field
 *  stays an empty cell. */
function tsvLines(text: string): string[] | null {
  const lines = text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n')
  if (lines.length < 2 || lines.length > MAX_ROWS) return null
  const width = lines[0].split('\t').length
  if (width < 2 || lines.some(l => l.split('\t').length !== width) || lines.every(l => l.startsWith('\t'))) return null
  if (lines.some(l => l.split('\t').some(c => c.startsWith('"') || c.replace(/\s+/g, ' ').trim() !== c))) return null
  return lines
}

function tsvTable(text: string): string | null {
  const lines = tsvLines(text)
  if (lines === null) return null
  const row = (line: string) => el('tr', line.split('\t').map(c => el('td', c ? [{ type: 'text', value: c }] : [])))
  return hastTableToMarkdown(el('table', lines.map(row))) || null
}

/** GFM table text for a clipboard holding spreadsheet cells, else null. A
 *  clipboard with HTML but no lone table (a web page, most code editors) is
 *  never read as TSV: its tabs are indentation, not cell breaks. */
export function clipboardTableToMarkdown(html: string, text: string): string | null {
  return html.trim() ? htmlTable(html, text) : tsvTable(text)
}

type Position = { line: number; character: number }

/** Whether `line` sits inside a fenced code block or on a fence line, where a
 *  paste stays text. Any indent, `>` or list-marker prefix counts: a fence in
 *  a list item or a quote is still code. A backtick in a backtick fence's
 *  info string makes it an inline span, not a fence. */
function inFence(lines: string[], line: number): boolean {
  const fenceOf = (l: string) => {
    const m = /^[ \t>]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(`{3,}|~{3,})(.*)$/.exec(l)
    return m === null || (m[1][0] === '`' && m[2].includes('`')) ? null : m
  }
  if (fenceOf(lines[line] ?? '') !== null) return true
  let fence: string | null = null
  for (let i = 0; i < line; i++) {
    const m = fenceOf(lines[i])
    if (m === null) continue
    if (fence === null) fence = m[1]
    else if (m[1][0] === fence[0] && m[1].length >= fence.length && !m[2].trim()) fence = null
  }
  return fence !== null
}

/** The edit that puts `table` in place of the selection in `text` as its own
 *  block, and the caret after it; null inside a fenced code block. Whitespace
 *  beside the selection is replaced (it would indent the first row or trail
 *  the last), and a blank line separates the table from text around it. */
export function tableEdit(text: string, sel: { start: Position; end: Position }, table: string, eol: string) {
  const forward = sel.start.line < sel.end.line || (sel.start.line === sel.end.line && sel.start.character <= sel.end.character)
  let [start, end] = forward ? [sel.start, sel.end] : [sel.end, sel.start]
  const lines = text.split(/\r\n?|\n/)
  if (inFence(lines, start.line) || inFence(lines, end.line)) return null
  const before = (lines[start.line] ?? '').slice(0, start.character).trim()
  const after = (lines[end.line] ?? '').slice(end.character).trim()
  if (!before) start = { line: start.line, character: 0 }
  if (!after) end = { line: end.line, character: (lines[end.line] ?? '').length }
  const lead = before ? eol + eol : lines[start.line - 1]?.trim() ? eol : ''
  const tail = after ? eol + eol : lines[end.line + 1]?.trim() ? eol : ''
  const rows = table.split('\n')
  return {
    edit: { range: { start, end }, newText: lead + rows.join(eol) + tail },
    caret: { line: start.line + lead.split(eol).length - 1 + rows.length - 1, character: rows[rows.length - 1].length },
  }
}
