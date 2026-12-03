// `<!-- option-action:close=<label> -->` and `<!-- option-action:note=<label> -->` lines
// in a reply's trailing control-tag block; `isStringTagLine` decides what a tag line is.

/** A close offer. The label is inert prose. */
export interface OfferedAction {
  label: string
}

/** What a reply's option-action tags offer: at most one close and up to `MAX_NOTE_OFFERS`
 *  note labels, in reading order. */
export interface OfferedActions {
  close: OfferedAction | null
  notes: readonly string[]
}

import { hasKeepVisibleMarker, inOpenFence, isStringTagLine } from './keepVisibleMarker'

const HEAD = 'option-action:'

/** The most note chips one reply offers: with the close chip the action group stays at two
 *  buttons. Later note tags offer nothing. */
export const MAX_NOTE_OFFERS = 1

const NO_NOTES: readonly string[] = Object.freeze([])
const NO_ACTIONS: OfferedActions = Object.freeze({ close: null, notes: NO_NOTES })

/** The text after `option-action:` on a tag line `isStringTagLine` accepted, or null when
 *  the line is another family. */
function optionActionBody(line: string): string | null {
  const inner = line.trim().slice(4, -3).trimStart()
  return inner.slice(0, HEAD.length).toLowerCase() === HEAD ? inner.slice(HEAD.length) : null
}

/** The character offset where line `k` of `lines` starts. */
function lineOffset(lines: string[], k: number): number {
  let at = 0
  for (let i = 0; i < k; i++) at += (lines[i] ?? '').length + 1
  return at
}

/** The live `option-action` tag lines in the reply's trailing control-tag block, last line
 *  first, or none when that block sits inside an open code fence. */
function findTags(content: string, lines: string[]): { body: string; at: number }[] {
  const tags: { body: string; at: number }[] = []
  for (let k = lines.length - 1; k >= 0; k--) {
    const line = lines[k] ?? ''
    if (line.trim() === '' || hasKeepVisibleMarker(line)) continue
    if (!isStringTagLine(line)) break
    const body = optionActionBody(line)
    if (body !== null) tags.push({ body, at: k })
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
  const label = body.slice(eq + 1).trim()
  return label ? { action: body.slice(0, eq).trim().toLowerCase(), label } : null
}

/** Everything the reply's `option-action` tags offer. An unknown action, a missing `=`, or
 *  an empty label offers nothing, so a typo never becomes a chip. Of several close tags the
 *  last one counts; repeated note labels offer one chip. */
export function optionActionsOf(content: string): OfferedActions {
  const lines = content.split('\n')
  let close: OfferedAction | null = null
  const notes: string[] = []
  for (const tag of findTags(content, lines).reverse()) {
    const parsed = parseBody(tag.body)
    if (parsed?.action === 'close') close = { label: parsed.label }
    else if (parsed?.action === 'note' && notes.length < MAX_NOTE_OFFERS && !notes.includes(parsed.label)) notes.push(parsed.label)
  }
  return close === null && notes.length === 0 ? NO_ACTIONS : { close, notes: notes.length ? notes : NO_NOTES }
}

/** The close the reply's `option-action` tags offer, or null. */
export function optionActionOf(content: string): OfferedAction | null {
  return optionActionsOf(content).close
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
