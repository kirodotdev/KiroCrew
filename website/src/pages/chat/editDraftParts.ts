import { parseBlocks } from '../../hooks/useBlockAssembler'
import type { ContentBlock } from '../../types'

/**
 * The Edit & resend draft cut into text parts and code parts, for the code
 * view (`EditResendCodeView`). A code part is one top-level backtick fence as
 * `parseBlocks`, the parser that draws the bubble, reads it: fences inside a
 * list or a quote and `~~~` fences stay in the text around them.
 *
 * The parts tile the draft: every part keeps the exact bytes it covers and the
 * line break that follows it (`sep`), so `joinDraft(splitDraft(d)) === d` for
 * any draft, line endings included. A code part that was never edited joins
 * back as its own bytes; an edited one is rebuilt from its fence lines with
 * the block's line ending.
 */

export interface TextPart {
  kind: 'text'
  /** The text box's value. Line breaks at either edge, the blank lines that
   *  set prose apart from a fence, stay in `before` and `after`. */
  text: string
  before: string
  after: string
  sep: string
}

export interface CodePart {
  kind: 'code'
  /** The editor's text: the fence's content lines joined with `\n`. */
  code: string
  /** `code` when the draft was split. While they match the part joins as `raw`. */
  original: string
  raw: string
  /** The opening fence line, info string included. */
  opener: string
  /** The closing backtick run and any spaces after it; '' for an unclosed fence. */
  closer: string
  /** The line ending an edited body is written with. */
  eol: string
  lang?: string
  info?: string
  sep: string
}

export type DraftPart = TextPart | CodePart

const FENCED: ReadonlySet<ContentBlock['type']> = new Set(['code', 'diff', 'mermaid', 'excalidraw'])
// The three line endings parseBlocks folds into `\n`, matched in the same order.
const LINE_BREAK = /\r\n|\r|\n/g
const LEADING_BREAKS = /^[\r\n]*/

function textPart(region: string, sep: string): TextPart {
  const start = LEADING_BREAKS.exec(region)?.[0].length ?? 0
  let end = region.length
  while (end > start && (region[end - 1] === '\n' || region[end - 1] === '\r')) end--
  return { kind: 'text', text: region.slice(start, end), before: region.slice(0, start), after: region.slice(end), sep }
}

export function draftHasCode(draft: string): boolean {
  return parseBlocks(draft, false).some(b => FENCED.has(b.type))
}

export function splitDraft(draft: string): DraftPart[] {
  const starts = [0]
  const seps: string[] = []
  for (const m of draft.matchAll(LINE_BREAK)) {
    seps.push(m[0])
    starts.push((m.index ?? 0) + m[0].length)
  }
  seps.push('')
  const lineEnd = (i: number) => starts[i] + lineAt(i).length
  const lineAt = (i: number) => draft.slice(starts[i], i + 1 < starts.length ? starts[i + 1] - seps[i].length : draft.length)
  const fallbackEol = seps[0] || '\n'

  const parts: DraftPart[] = []
  let pos = 0
  for (const block of parseBlocks(draft, false)) {
    if (!FENCED.has(block.type) || block.startLine === undefined) continue
    const open = block.startLine - 2
    // `content` is '' both for an empty fence and for one blank line; the line
    // after the opener tells them apart, since a blank line never closes.
    const lines = block.content !== '' ? block.content.split('\n').length
      : open + 1 < starts.length && lineAt(open + 1) === '' ? 1 : 0
    const close = open + 1 + lines
    const start = starts[open]
    if (start > pos) {
      const before = seps[open - 1]
      parts.push(textPart(draft.slice(pos, start - before.length), before))
    }
    let end: number
    let sep = ''
    if (block.unclosed) {
      end = draft.length
    } else {
      const closeLine = lineAt(close)
      const run = /^`+/.exec(closeLine)?.[0] ?? ''
      if (/^\s*$/.test(closeLine.slice(run.length))) {
        end = lineEnd(close)
        sep = seps[close]
      } else {
        // A closer glued to prose (```**Summary**): the prose opens the next text part.
        end = starts[close] + run.length
      }
    }
    parts.push({
      kind: 'code',
      code: block.content,
      original: block.content,
      raw: draft.slice(start, end),
      opener: lineAt(open),
      closer: block.unclosed ? '' : draft.slice(starts[close], end),
      eol: seps[open] || fallbackEol,
      lang: block.language,
      info: block.info,
      sep,
    })
    pos = end + sep.length
  }
  if (pos < draft.length) parts.push(textPart(draft.slice(pos), ''))
  return parts
}

function codeText(part: CodePart): string {
  if (part.code === part.original) return part.raw
  const body = part.code.split(LINE_BREAK).join(part.eol)
  if (!part.closer) return part.code === '' ? part.opener : part.opener + part.eol + body
  return part.opener + part.eol + (part.code === '' ? '' : body + part.eol) + part.closer
}

export function joinDraft(parts: readonly DraftPart[]): string {
  return parts.map(p => (p.kind === 'text' ? p.before + p.text + p.after : codeText(p)) + p.sep).join('')
}
