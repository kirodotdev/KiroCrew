import { describe, expect, it } from 'vitest'
import { VirtualizedFile, Virtualizer } from '@pierre/diffs'

/**
 * #52588: an edit that adds or removes a line (Enter, or a Backspace that joins
 * two lines) must keep the row heights the editor has measured. When they were
 * cleared, every wrapped row above the viewport fell back to one line of height,
 * the virtualizer anchored on that shrunken layout, and re-measuring scrolled the
 * view several screens down. `website/scripts/patch-pierre-diffs-row-heights.mjs`
 * (run by `postinstall`) patches @pierre/diffs 1.3.5 to keep them, as 1.7.0 does.
 */
describe('VirtualizedFile.applyDocumentChange (patched @pierre/diffs)', () => {
  it('keeps the measured row heights when the line count changes', () => {
    const file = new VirtualizedFile({ overflow: 'wrap' }, new Virtualizer())
    file.cache.heights.set(10, 140)
    file.cache.heights.set(42, 60)

    file.applyDocumentChange({ getText: () => 'a\nb\n' } as never, undefined)

    expect([...file.cache.heights]).toEqual([[10, 140], [42, 60]])
  })
})
