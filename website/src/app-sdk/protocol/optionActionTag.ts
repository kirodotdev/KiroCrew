// `<!-- option-action:<action>=<label> -->` tag lines, read by the gateway's own rules:
// it refuses a note pick whose label differs from the one `_offered_note_labels` reads.

/** What a reply's option-action tags offer: up to `MAX_NOTE_OFFERS` note labels, in
 *  reading order. */
export interface OfferedActions {
  notes: readonly string[]
}

import { inOpenFence } from './keepVisibleMarker'
import {
  GATEWAY_SPACE_CLASS as SPACE,
  codePointLength,
  gatewayIgnoreCase as anyCase,
  gatewayStrip,
  gatewayStripStart,
} from './gatewayText'

const FAMILY = 'option-action'

/** The most note chips one reply offers. Later note tags offer nothing. */
export const MAX_NOTE_OFFERS = 1

const NO_NOTES: readonly string[] = Object.freeze([])
const NO_ACTIONS: OfferedActions = Object.freeze({ notes: NO_NOTES })

// One line of the backend's `_TRAILING_CONTROL_LINES_RE`. Every quantifier is bounded, so
// a failed match does constant work.
const SIBLING_TAG_LINE_RE = new RegExp(
  `^[ \\t]{0,3}<!--(?:[${SPACE}]{0,16}${anyCase('keep-visible')}[${SPACE}]{0,16}` +
    `|[${SPACE}]{0,16}(?:${anyCase('deliver')}|${anyCase('plan_task_id')}):[^>\\n]{0,256})-->` +
    `[ \\t]{0,16}[${SPACE}]{0,16}$`,
  'u',
)

/** Mirrors `constants._is_string_tag_line`: indent ≤3, ≤16 blanks before the family name,
 *  ≤256 code points after its colon, no `>`, trailing blanks ≤16, family name compared
 *  case-insensitively. */
function isOptionActionLine(line: string): boolean {
  let lead = 0
  while (lead < line.length && (line[lead] === ' ' || line[lead] === '\t')) lead++
  let stop = line.length
  while (stop > lead && (line[stop - 1] === ' ' || line[stop - 1] === '\t')) stop--
  if (lead > 3 || line.length - stop > 16) return false
  const s = line.slice(lead, stop)
  if (s.length < 7 || !s.startsWith('<!--') || !s.endsWith('-->')) return false
  const body = s.slice(4, -3)
  const inner = gatewayStripStart(body)
  if (body.includes('>') || body.length - inner.length > 16) return false
  const colon = inner.indexOf(':')
  return (
    colon !== -1 &&
    inner.slice(0, colon).toLowerCase() === FAMILY &&
    codePointLength(inner.slice(colon + 1)) <= 256
  )
}

/** The character offset where line `k` of `lines` starts. */
function lineOffset(lines: string[], k: number): number {
  let at = 0
  for (let i = 0; i < k; i++) at += (lines[i] ?? '').length + 1
  return at
}

/** The live `option-action` tag lines in the reply's trailing control-tag block, last line
 *  first, or none when that block sits inside an open code fence. Each `body` is the text
 *  after the tag's `option-action:`. */
function findTags(content: string, lines: string[]): { body: string; at: number }[] {
  const tags: { body: string; at: number }[] = []
  for (let k = lines.length - 1; k >= 0; k--) {
    const line = lines[k] ?? ''
    if (gatewayStrip(line) === '' || SIBLING_TAG_LINE_RE.test(line)) continue
    if (!isOptionActionLine(line)) break
    const inner = gatewayStrip(gatewayStrip(line).slice(4, -3))
    tags.push({ body: inner.slice(inner.indexOf(':') + 1), at: k })
  }
  // Tag lines never open or close a fence, so the topmost one answers for the whole block.
  const top = tags[tags.length - 1]
  if (top === undefined || inOpenFence(content, lineOffset(lines, top.at))) return []
  return tags
}

/** The action and label a tag body names, or null for a missing `=` or an empty label. */
function parseBody(body: string): { action: string; label: string } | null {
  const eq = body.indexOf('=')
  if (eq < 0) return null
  const label = gatewayStrip(body.slice(eq + 1))
  return label ? { action: gatewayStrip(body.slice(0, eq)).toLowerCase(), label } : null
}

/** Everything the reply's `option-action` tags offer. An unknown action (`close`
 *  included), a missing `=`, or an empty label offers nothing, so a typo never becomes a
 *  chip. Repeated note labels offer one chip. */
export function optionActionsOf(content: string): OfferedActions {
  const lines = content.split('\n')
  const notes: string[] = []
  for (const tag of findTags(content, lines).reverse()) {
    const parsed = parseBody(tag.body)
    if (parsed?.action === 'note' && notes.length < MAX_NOTE_OFFERS && !notes.includes(parsed.label)) notes.push(parsed.label)
  }
  return notes.length === 0 ? NO_ACTIONS : { notes }
}

/** `content` without its live `option-action` tag lines, for copy and search. The tags are
 *  HTML comments the renderer never shows, so text read from them would be a phantom match. */
export function stripOptionActionTag(content: string): string {
  const lines = content.split('\n')
  const tags = findTags(content, lines)
  if (tags.length === 0) return content
  // Last line first, so each splice leaves the earlier indexes in place.
  for (const tag of tags) lines.splice(tag.at, 1)
  return lines.join('\n').trimEnd()
}
