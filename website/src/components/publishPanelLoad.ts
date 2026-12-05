/**
 * Loads the artifact page's publish panel (`PublishHub`), which the dashboard's
 * first load leaves out. The page warms it at idle once it mounts, so a Publish
 * click renders the panel with no fetch; opening the panel is the demanded load,
 * and a failed warm-up does not reload the page (main.tsx asks
 * `isSpeculativePublishPanelChunkError`).
 */
import { speculativeChunkLoad } from '../lib/speculativeChunkLoad'

const panel = speculativeChunkLoad(() => import('./PublishHub'), {
  chunk: /\/assets\/PublishHub-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('publish panel chunk failed to load'),
})

export function loadPublishPanel(opts?: { demanded?: boolean }) {
  return panel.load(opts).then(m => ({ default: m.PublishHub }))
}

export const isSpeculativePublishPanelChunkError = panel.isSpeculativeChunkError
