/**
 * Patches @pierre/diffs 1.3.5's VirtualizedFile so an edit that changes the line
 * count keeps the row heights it has measured.
 *
 * Root cause: `VirtualizedFile.applyDocumentChange` runs on every edit that adds
 * or removes a line (Enter, or a Backspace that joins two lines) and calls
 * `resetLayoutCache`, which clears `cache.heights`. With word wrap on, every row
 * above the viewport then falls back to one line of height, the virtualizer takes
 * its scroll anchor from that shrunken layout, and re-measuring scrolls the view
 * several screens down (#52588).
 *
 * @pierre/diffs 1.7.0 made the same change upstream: a structural change calls
 * `invalidateLayout({ forceSimpleRecompute, resetRenderRange: false })`, which
 * keeps the measured heights. This patch does exactly that in 1.3.5: mark the
 * layout dirty, drop the checkpoints, recompute the approximate size, and leave
 * `cache.heights` and `cache.fileAnnotationHeight` alone. Remove it once the
 * dependency is on 1.7.0 or newer.
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const target = resolve(__dirname, '../node_modules/@pierre/diffs/dist/components/VirtualizedFile.js')

const MARKER = '/* kiro-crew: keep measured row heights (#52588) */'

const oldCode = `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		this.resetLayoutCache(this.isSimpleMode(), false);`

const newCode = `		super.applyDocumentChange(textDocument, newLineAnnotations);
		this.getSimpleVirtualizer()?.markDOMDirty();
		${MARKER}
		this.layoutDirty = true;
		if (this.cache.checkpoints.length > 0) this.cache.checkpoints.length = 0;
		if (this.isSimpleMode()) this.computeApproximateSize();`

const original = readFileSync(target, 'utf8').replace(/\r\n/g, '\n')

if (original.includes(oldCode)) {
  writeFileSync(target, original.replace(oldCode, newCode))
  console.log('patch-pierre-diffs-row-heights: patched VirtualizedFile.applyDocumentChange to keep measured row heights.')
} else if (original.includes(MARKER)) {
  console.log('patch-pierre-diffs-row-heights: already patched, skipping.')
} else {
  console.warn(
    'patch-pierre-diffs-row-heights: target code not found — @pierre/diffs may have been updated.\n' +
    '  The patch is SKIPPED. On 1.7.0 or newer it is no longer needed: remove it and its postinstall entry.\n' +
    '  Otherwise update it to match the new VirtualizedFile.js. See: website/scripts/patch-pierre-diffs-row-heights.mjs'
  )
  // In CI, fail closed: a silently skipped patch would bring the editor's scroll
  // jump back. Locally, exit 0 so `npm install` doesn't break for everyone.
  process.exitCode = process.env.CI ? 1 : 0
}
