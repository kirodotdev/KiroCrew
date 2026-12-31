import { describe, expect, it } from 'vitest'
import { parseDiffFromFile, VirtualizedFile, VirtualizedFileDiff, Virtualizer } from '@pierre/diffs'

/**
 * #52588: an edit that adds or removes a line (Enter, or a Backspace that joins
 * two lines) must keep the row heights the editor has measured. When they were
 * cleared, every wrapped row above the viewport fell back to one line of height,
 * the virtualizer anchored on that shrunken layout, and re-measuring scrolled the
 * view several screens down. `website/scripts/patch-pierre-diffs-row-heights.mjs`
 * (run by `postinstall`) patches @pierre/diffs 1.3.5 to keep them, as 1.7.0 does.
 */
describe('applyDocumentChange (patched @pierre/diffs)', () => {
  it('keeps the measured row heights when the line count changes', () => {
    const file = new VirtualizedFile({ overflow: 'wrap' }, new Virtualizer())
    file.cache.heights.set(10, 140)
    file.cache.heights.set(42, 60)

    file.applyDocumentChange({ getText: () => 'a\nb\n' } as never, undefined)

    expect([...file.cache.heights]).toEqual([[10, 140], [42, 60]])
  })

  it('keeps the live-diff editor row height deltas when the line count changes (#52596)', () => {
    const diff = new VirtualizedFileDiff({ overflow: 'wrap' }, new Virtualizer())
    diff.cache.heightDeltas.set(10, 120)
    diff.cache.heightDeltas.set(42, 40)
    diff.cache.measuredHeightDeltaTotal = 160

    diff.applyDocumentChange({ getText: () => 'a\nb\n' } as never, undefined)

    expect([...diff.cache.heightDeltas]).toEqual([[10, 120], [42, 40]])
    expect(diff.cache.measuredHeightDeltaTotal).toBe(160)
  })

  it('drops the live-diff deltas of rows past the new last row', () => {
    const diff = new VirtualizedFileDiff({ overflow: 'wrap', diffStyle: 'unified' }, new Virtualizer())
    diff.fileDiff = parseDiffFromFile(
      { name: 'a.md', contents: 'one\ntwo\nthree\n' },
      { name: 'a.md', contents: 'one\ntwo\n' },
    )
    diff.cache.heightDeltas.set(0, 20)
    diff.cache.heightDeltas.set(500, 40)
    diff.cache.measuredHeightDeltaTotal = 60

    diff.applyDocumentChange({ getText: () => 'one\ntwo\n' } as never, undefined)

    expect([...diff.cache.heightDeltas]).toEqual([[0, 20]])
    expect(diff.cache.measuredHeightDeltaTotal).toBe(20)
  })
})
