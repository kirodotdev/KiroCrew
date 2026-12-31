/**
 * Chunks a part of the dashboard loads beside work the person has open, where a
 * page reload would lose it: the composer's app boxes when a startup app takes
 * one, and an app page's own guide (`PageGuide`) when the app's page starts it.
 * Every such load is speculative (`speculativeChunkLoad`), so a chunk that fails
 * to load never reloads the page under what the person is typing (main.tsx asks
 * `isUnpromptedChunkError`); the part shows its own failure notice, or the guide
 * ends, instead.
 */
import { speculativeChunkLoad } from '../lib/speculativeChunkLoad'

const composerSpots = speculativeChunkLoad(() => import('./chat-input/AppComposerSpots'), {
  chunk: /\/assets\/AppComposerSpots-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('composer app boxes chunk failed to load'),
})

const pageGuide = speculativeChunkLoad(() => import('../guide/PageGuide'), {
  chunk: /\/assets\/PageGuide-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('app page guide chunk failed to load'),
})

export const loadAppComposerSpots = () => composerSpots.load({ demanded: false })

export const loadPageGuide = () => pageGuide.load({ demanded: false })

export function isUnpromptedChunkError(error: unknown): boolean {
  return composerSpots.isSpeculativeChunkError(error) || pageGuide.isSpeculativeChunkError(error)
}
