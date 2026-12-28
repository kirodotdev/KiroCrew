/**
 * Where the paged diff's gaps of unchanged lines sit, including the git
 * convention that a side with no lines (`+12,0`) names the line before the
 * change, and the context-only hunk an expanded gap renders as.
 */
import { describe, expect, it } from 'vitest'
import type { FileDiffHunk } from '../api/fileDiffTypes'
import { contextPatch, contextPatches, firstChangedLine, firstOpenLine, gapAfter, gapBefore, gapKey, hunkOpenLine } from '../components/largeDiff/hunkPatch'

const h = (old_start: number, old_lines: number, new_start: number, new_lines: number): FileDiffHunk => ({
  index: 0, old_start, old_lines, new_start, new_lines, header: '', patch: '',
})

describe('gaps between hunks', () => {
  it('starts at line 1 before the first hunk and sits between two hunks', () => {
    const hunks = [h(5, 2, 5, 3), h(20, 1, 21, 1)]
    expect(gapBefore(hunks, 0)).toEqual({ oldFrom: 1, newFrom: 1, count: 4 })
    expect(gapBefore(hunks, 1)).toEqual({ oldFrom: 7, newFrom: 8, count: 13 })
    expect(gapAfter(hunks, 30)).toEqual({ oldFrom: 21, newFrom: 22, count: 9 })
  })

  it('reads a side with no lines as the line before the change', () => {
    // A pure deletion after new line 9, then an insertion after old line 40.
    const hunks = [h(10, 3, 9, 0), h(40, 0, 38, 2)]
    expect(gapBefore(hunks, 0)).toEqual({ oldFrom: 1, newFrom: 1, count: 9 })
    expect(gapBefore(hunks, 1)).toEqual({ oldFrom: 13, newFrom: 10, count: 28 })
  })

  it('has no gap when hunks touch, and none after the end of the file', () => {
    expect(gapBefore([h(1, 1, 1, 1)], 0)).toBeNull()
    expect(gapAfter([h(1, 1, 10, 1)], 10)).toBeNull()
    expect(gapAfter([], 10)).toBeNull()
  })
})

describe('contextPatch and hunkOpenLine', () => {
  it('draws unchanged lines with both sides numbered', () => {
    expect(contextPatch('a.ts', 7, 8, ['x', 'y'])).toBe('diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -7,2 +8,2 @@\n x\n y\n')
    expect(contextPatch('a.ts', 7, 8, [])).toBe('')
  })

  it('draws each context page as its own patch at its own lines, so no patch grows with the pages', () => {
    // A stand-in for the browser's string ceiling: the pages together pass it, one page does not.
    const CEILING = 1000
    const line = 'x'.repeat(100)
    const gap = { oldFrom: 7, newFrom: 11, count: 30 }
    const pages = [0, 1, 2].map(k => ({ start: 11 + k * 5, lines: Array.from({ length: 5 }, () => line) }))
    expect(pages.reduce((n, p) => n + p.lines.join('\n').length, 0)).toBeGreaterThan(CEILING)
    const patches = contextPatches('a.ts', gap, pages)
    expect(patches.map(p => p.start)).toEqual([11, 16, 21])
    expect(patches.map(p => p.patch.split('\n')[3])).toEqual(['@@ -7,5 +11,5 @@', '@@ -12,5 +16,5 @@', '@@ -17,5 +21,5 @@'])
    for (const p of patches) expect(p.patch.length).toBeLessThan(CEILING)
    expect(contextPatches('a.ts', gap, [{ start: 11, lines: [] }])).toEqual([])
  })

  it('keys a gap by its diff and coordinates', () => {
    const gap = { oldFrom: 7, newFrom: 11, count: 30 }
    expect(gapKey('d1', gap)).not.toBe(gapKey('d2', gap))
    expect(gapKey('d1', gap)).not.toBe(gapKey('d1', { ...gap, newFrom: 21 }))
    expect(gapKey('d1', gap)).toBe(gapKey('d1', { ...gap }))
  })

  it('opens a hunk at its first new line, never below 1', () => {
    expect(hunkOpenLine(h(3, 1, 12, 1))).toBe(12)
    expect(hunkOpenLine(h(1, 1, 0, 0))).toBe(1)
    expect(hunkOpenLine(undefined)).toBe(1)
  })

  it('opens a hunk at the first line it changes, not at the context above it', () => {
    const withPatch = (patch: string): FileDiffHunk => ({ ...h(7, 6, 7, 7), patch })
    // Three context lines, then an added line: new lines 7, 8, 9 are context, 10 is added.
    expect(hunkOpenLine(withPatch('@@ -7,6 +7,7 @@\n a\n b\n c\n+new\n d\n'))).toBe(10)
    // A deleted line opens at the line that now sits where it was.
    expect(hunkOpenLine(withPatch('@@ -7,6 +7,5 @@\n a\n b\n-gone\n c\n'))).toBe(9)
    // The "no newline" marker is not a line.
    expect(hunkOpenLine(withPatch('@@ -7,2 +7,2 @@\n a\n\\ No newline at end of file\n-x\n+y\n'))).toBe(8)
    // A patch with no change line, or none at all, falls back to the hunk's first new line.
    expect(hunkOpenLine(withPatch('@@ -7,1 +7,1 @@\n a\n'))).toBe(7)
    expect(hunkOpenLine(withPatch(''))).toBe(7)
  })

  it('opens a pure deletion at the line that now sits where it was, and skips a context-only segment', () => {
    const seg = (old_start: number, old_lines: number, new_start: number, new_lines: number, patch: string): FileDiffHunk => (
      { ...h(old_start, old_lines, new_start, new_lines), patch }
    )
    // Three context lines, then one deleted line 10: the next surviving line is now line 10.
    const context = seg(7, 3, 7, 3, '@@ -7,3 +7,3 @@\n a\n b\n c\n')
    const deletion = seg(10, 1, 9, 0, '@@ -10,1 +9,0 @@\n-gone\n')
    expect(hunkOpenLine(deletion)).toBe(10)
    expect(hunkOpenLine(seg(10, 1, 9, 0, ''))).toBe(10)
    expect(hunkOpenLine(context)).toBe(7)
    expect(firstOpenLine([context, deletion])).toBe(10)
    // No segment changes a line: the first segment's first line.
    expect(firstOpenLine([context])).toBe(7)
    expect(firstOpenLine([])).toBe(1)
  })

  it('opens a whole inline pair at the first line where the texts differ', () => {
    // Equal texts change no line (a mode change alone): line 1, not the end of the file.
    expect(firstChangedLine('a\nb\nc\n', 'a\nb\nc\n')).toBe(1)
    expect(firstChangedLine('a\nb\nc\n', 'a\nb\nX\n')).toBe(3)
    expect(firstChangedLine('a\nb\nc\n', 'X\nb\nc\n')).toBe(1)
    // A text that only grows changes the line after the shared ones; one that only
    // ends sooner opens at the last line it still has.
    expect(firstChangedLine('a\nb\nc\n', 'a\nb\n')).toBe(2)
    expect(firstChangedLine('a\n', 'a\nb\nc\n')).toBe(2)
    expect(firstChangedLine('', 'a\n')).toBe(1)
    expect(firstChangedLine('a\n', '')).toBe(1)
    // A line's terminator is part of it: adding the final newline changes line 1,
    // and a new file that opens with a blank line changes line 1 too.
    expect(firstChangedLine('hello', 'hello\n')).toBe(1)
    expect(firstChangedLine('a\nhello', 'a\nhello\n')).toBe(2)
    expect(firstChangedLine('', '\nhello\n')).toBe(1)
  })
})
