/**
 * Chunks a part of the dashboard loads when something other than the person
 * mounts it: the composer's app boxes when a startup app takes one. Every such
 * load is speculative (`speculativeChunkLoad`), so a chunk that fails to load
 * never reloads the page under what the person is typing (main.tsx asks
 * `isUnpromptedChunkError`); the part shows its own failure notice instead.
 */
import { speculativeChunkLoad } from '../lib/speculativeChunkLoad'

const composerSpots = speculativeChunkLoad(() => import('./chat-input/AppComposerSpots'), {
  chunk: /\/assets\/AppComposerSpots-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('composer app boxes chunk failed to load'),
})

export const loadAppComposerSpots = () => composerSpots.load({ demanded: false })

export function isUnpromptedChunkError(error: unknown): boolean {
  return composerSpots.isSpeculativeChunkError(error)
}
