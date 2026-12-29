/**
 * Patches @pierre/diffs 1.3.5's VirtualizedFile and VirtualizedFileDiff so an
 * edit that changes the line count keeps the row heights they have measured.
 *
 * Root cause: `applyDocumentChange` runs on every edit that adds or removes a
 * line (Enter, or a Backspace that joins two lines) and calls `resetLayoutCache`,
 * which clears the measured heights (`cache.heights` in the plain editor,
 * `cache.heightDeltas` in the live-diff editor). With word wrap on, every row
 * above the viewport then falls back to one line of height, the virtualizer takes
 * its scroll anchor from that shrunken layout, and re-measuring scrolls the view
 * several screens down (#52588 for the plain editor, #52596 for the live diff).
 *
 * @pierre/diffs 1.7.0 made the same change upstream: a structural change calls
 * `invalidateLayout(...)`, which keeps the measured heights. This patch does that
 * in 1.3.5. The plain editor marks the layout dirty, drops the checkpoints and
 * recomputes its size. The live-diff editor calls its own
 * `invalidateDerivedLayoutCache(true, false)`, which also drops the estimated
 * totals (the line count changed) but keeps `cache.heightDeltas` and
 * `cache.measuredHeightDeltaTotal`. Its size adds that total, so the deltas of
 * rows past the new last row are dropped from both, as 1.7.0's
 * `dropMeasurementsPastEnd` does. (The plain editor sums heights row by row up
 * to the line count, so its stale keys are never read.) Remove it once the
 * dependency is on 1.7.0 or newer.
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const componentsDir = resolve(__dirname, '../node_modules/@pierre/diffs/dist/components')

const PATCHES = [
  {
    file: 'VirtualizedFile.js',
    marker: '/* kiro-crew: keep measured row heights (#52588) */',
    oldCode: `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		this.resetLayoutCache(this.isSimpleMode(), false);`,
    newCode: (marker) => `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		${marker}
		this.layoutDirty = true;
		if (this.cache.checkpoints.length > 0) this.cache.checkpoints.length = 0;
		if (this.isSimpleMode()) this.computeApproximateSize();`,
  },
  {
    file: 'VirtualizedFileDiff.js',
    marker: '/* kiro-crew: keep measured row height deltas (#52596) */',
    oldCode: `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		this.resetLayoutCache({
			forceSimpleRecompute: this.isSimpleMode(),
			includeEstimatedHeights: true,
			resetRenderRange: false
		});`,
    newCode: (marker) => `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		${marker}
		this.invalidateDerivedLayoutCache(true, false);
		if (this.fileDiff != null && this.cache.heightDeltas.size > 0) {
			const rowCount = this.getLayoutLineCount(this.fileDiff, this.getDiffStyle());
			for (const [row, delta] of this.cache.heightDeltas) {
				if (row < rowCount) continue;
				this.cache.heightDeltas.delete(row);
				this.cache.measuredHeightDeltaTotal -= delta;
			}
		}
		if (this.isSimpleMode()) this.computeApproximateSize();`,
  },
]

let missing = false
for (const { file, marker, oldCode, newCode } of PATCHES) {
  const target = resolve(componentsDir, file)
  const original = readFileSync(target, 'utf8').replace(/\r\n/g, '\n')
  if (original.includes(oldCode)) {
    writeFileSync(target, original.replace(oldCode, newCode(marker)))
    console.log(`patch-pierre-diffs-row-heights: patched ${file} applyDocumentChange to keep measured row heights.`)
  } else if (original.includes(marker)) {
    console.log(`patch-pierre-diffs-row-heights: ${file} already patched, skipping.`)
  } else {
    missing = true
    console.warn(
      `patch-pierre-diffs-row-heights: target code not found in ${file} — @pierre/diffs may have been updated.\n` +
      '  The patch is SKIPPED. On 1.7.0 or newer it is no longer needed: remove it and its postinstall entry.\n' +
      '  Otherwise update it to match the new source. See: website/scripts/patch-pierre-diffs-row-heights.mjs'
    )
  }
}

// In CI, fail closed: a silently skipped patch would bring the editor's scroll
// jump back. Locally, exit 0 so `npm install` doesn't break for everyone.
if (missing) process.exitCode = process.env.CI ? 1 : 0
