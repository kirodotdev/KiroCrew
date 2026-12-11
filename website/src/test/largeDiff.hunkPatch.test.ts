/**
 * Where the paged diff's gaps of unchanged lines sit, including the git
 * convention that a side with no lines (`+12,0`) names the line before the
 * change, and the context-only hunk an expanded gap renders as.
 */
import { describe, expect, it } from 'vitest'
import type { FileDiffHunk } from '../api/fileDiffTypes'
import { contextPatch, contextPatches, gapAfter, gapBefore, gapKey, hunkOpenLine } from '../components/largeDiff/hunkPatch'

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
})
