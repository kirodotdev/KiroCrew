/**
 * Pure helpers of the paged diff view: the one-file patch a hunk renders as,
 * the context-only patch an expanded gap renders as, and where the gaps of
 * unchanged lines between loaded hunks sit.
 */
import type { FileDiffHunk } from '../../api/fileDiffTypes'
import { unchangedHunkHeader, withUnifiedPatchHeaders } from '../unifiedPatchHeaders'

/** The patch one hunk renders as: the file headers Pierre's parser needs to
 *  read a lone hunk as one file's patch (the view hides the header it draws). */
export function hunkPatch(name: string, hunk: FileDiffHunk): string {
  const body = hunk.patch.endsWith('\n') ? hunk.patch : hunk.patch + '\n'
  return withUnifiedPatchHeaders(name, body)
}

/** Unchanged lines shown between two hunks, as a context-only hunk whose
 *  gutter carries the lines' real numbers on both sides. */
export function contextPatch(name: string, oldStart: number, newStart: number, lines: readonly string[]): string {
  if (lines.length === 0) return ''
  const body = lines.map(line => ' ' + line).join('\n') + '\n'
  return withUnifiedPatchHeaders(name, unchangedHunkHeader(oldStart, newStart, lines.length) + body)
}

/** One lines page an expanded gap read: `lines` start at new line `start`. */
export interface ContextPage {
  start: number
  lines: readonly string[]
}

/** The context patches of an expanded gap, one per page read. Each page is
 *  bounded by the gateway's byte budget, so drawing pages apart keeps every
 *  patch string bounded however many pages a gap reveals; one joined patch
 *  would outgrow the browser's string limit. The old side's lines are the
 *  same text, offset from the gap's start as the new side's are. */
export function contextPatches(name: string, gap: ContextGapRange, pages: readonly ContextPage[]): Array<{ start: number; patch: string }> {
  return pages
    .filter(page => page.lines.length > 0)
    .map(page => ({ start: page.start, patch: contextPatch(name, gap.oldFrom + (page.start - gap.newFrom), page.start, page.lines) }))
}

/** A stretch of unchanged lines the view does not show until asked. Line
 *  numbers are 1-based; `count` lines start at `oldFrom` / `newFrom`. */
export interface ContextGapRange {
  oldFrom: number
  newFrom: number
  count: number
}

/** Last line of a hunk's side. A side with no lines (`+12,0`) names the line
 *  BEFORE the change, which is also its last line of context. */
function sideEnd(start: number, lines: number): number {
  return lines === 0 ? start : start + lines - 1
}

/** First line of a hunk's side; a side with no lines starts after `start`. */
function sideStart(start: number, lines: number): number {
  return lines === 0 ? start + 1 : start
}

/** The gap before hunk `index` (after the previous hunk, or from line 1). */
export function gapBefore(hunks: readonly FileDiffHunk[], index: number): ContextGapRange | null {
  const hunk = hunks[index]
  if (!hunk) return null
  const prev = index > 0 ? hunks[index - 1] : null
  const newFrom = prev ? sideEnd(prev.new_start, prev.new_lines) + 1 : 1
  const oldFrom = prev ? sideEnd(prev.old_start, prev.old_lines) + 1 : 1
  const count = sideStart(hunk.new_start, hunk.new_lines) - newFrom
  return count > 0 ? { oldFrom, newFrom, count } : null
}

/** A gap's React identity: its diff and where it sits. The pages a gap
 *  expanded hold absolute line numbers of that diff, so another base or view
 *  (a new `diff_id`) or a moved gap starts with nothing expanded. */
export function gapKey(diffId: string, gap: ContextGapRange): string {
  return `${diffId}:${gap.oldFrom}:${gap.newFrom}:${gap.count}`
}

/** The gap after the last hunk, up to the new side's last line. */
export function gapAfter(hunks: readonly FileDiffHunk[], newTotalLines: number): ContextGapRange | null {
  const last = hunks[hunks.length - 1]
  if (!last) return null
  const newFrom = sideEnd(last.new_start, last.new_lines) + 1
  const oldFrom = sideEnd(last.old_start, last.old_lines) + 1
  const count = newTotalLines - newFrom + 1
  return count > 0 ? { oldFrom, newFrom, count } : null
}

/** Where to open the current file for a hunk: the first line the hunk changes on
 *  the new side (an added line, or the line that now sits where a deleted one was),
 *  not the leading context git puts above it. A hunk with no patch text opens at
 *  its first new line. */
export function hunkOpenLine(hunk: FileDiffHunk | undefined): number {
  return changedLineIn(hunk) ?? hunkStartLine(hunk)
}

/** A hunk's first new line; a side with no lines (`+9,0`) names the line before
 *  the change, so the line that now sits there is the next one. */
function hunkStartLine(hunk: FileDiffHunk | undefined): number {
  const start = hunk?.new_start ?? 1
  return Math.max(1, hunk && hunk.new_lines === 0 ? start + 1 : start)
}

/** The first line a hunk's patch changes on the new side, or null when the
 *  segment holds only context (a long run of leading context is its own segment). */
function changedLineIn(hunk: FileDiffHunk | undefined): number | null {
  const patch = hunk?.patch ?? ''
  let line = hunkStartLine(hunk)
  let at = patch.startsWith('@@') ? patch.indexOf('\n') + 1 : 0
  while (at > 0 && at < patch.length) {
    const mark = patch.charCodeAt(at)
    if (mark === 43 /* + */ || mark === 45 /* - */) return Math.max(1, line)
    if (mark === 32 /* space */) line += 1
    const next = patch.indexOf('\n', at)
    at = next < 0 ? patch.length : next + 1
  }
  return null
}

/** Where to open the current file for a diff paged as segments: the first
 *  segment that changes a line, else the first segment's first line. */
export function firstOpenLine(hunks: readonly FileDiffHunk[]): number {
  for (const hunk of hunks) {
    const line = changedLineIn(hunk)
    if (line !== null) return line
  }
  return hunkOpenLine(hunks[0])
}

/** A text's physical lines with their terminators kept: `hello` and `hello\n` are
 *  different lines, and an empty text has none. */
function lineRecords(text: string): string[] {
  const records: string[] = []
  let at = 0
  while (at < text.length) {
    const next = text.indexOf('\n', at)
    const end = next < 0 ? text.length : next + 1
    records.push(text.slice(at, end))
    at = end
  }
  return records
}

/** The first line a small pair changes on the new side: where the two texts'
 *  lines, terminators included, first differ; when one only ends sooner or grows,
 *  the first line past the shared ones (the last line the new text has, if it
 *  ends there); 1 for two equal texts, which change none. */
export function firstChangedLine(original: string, current: string): number {
  if (original === current) return 1
  const before = lineRecords(original)
  const after = lineRecords(current)
  const shared = Math.min(before.length, after.length)
  for (let i = 0; i < shared; i += 1) {
    if (before[i] !== after[i]) return i + 1
  }
  return Math.max(1, Math.min(shared + 1, after.length))
}
