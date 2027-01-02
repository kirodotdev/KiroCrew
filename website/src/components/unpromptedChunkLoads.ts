/**
 * Chunks a part of the dashboard loads beside work the person has open, where a
 * page reload would lose it: the composer's app boxes when a startup app takes
 * one, an app page's guide, and live, error or change cards mounted by a transcript row.
 * Every such load is speculative (`speculativeChunkLoad`), so a chunk that fails
 * to load never reloads the page under what the person is typing (main.tsx asks
 * `isUnpromptedChunkError`); the part shows its own failure notice, or the guide
 * ends, instead.
 */
import { freshChunkImport } from '../lib/freshChunkImport'
import { speculativeChunkLoad } from '../lib/speculativeChunkLoad'

const composerSpots = speculativeChunkLoad(() => import('./chat-input/AppComposerSpots'), {
  chunk: /\/assets\/AppComposerSpots-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('composer app boxes chunk failed to load'),
})

const pageGuide = speculativeChunkLoad(() => import('../guide/PageGuide'), {
  chunk: /\/assets\/PageGuide-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('app page guide chunk failed to load'),
})

const browserLiveCard = speculativeChunkLoad(() => import('../pages/chat/BrowserLiveCard'), {
  chunk: /\/assets\/BrowserLiveCard-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('BrowserLiveCard chunk failed to load'),
})

const computerUseLiveCard = speculativeChunkLoad(() => import('../pages/chat/ComputerUseLiveCard'), {
  chunk: /\/assets\/ComputerUseLiveCard-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('ComputerUseLiveCard chunk failed to load'),
})

const errorCard = speculativeChunkLoad(() => import('../pages/chat/ErrorCard'), {
  chunk: /\/assets\/ErrorCard-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('ErrorCard chunk failed to load'),
})

const changeCard = speculativeChunkLoad(() => import('../cards/changeCardChunk'), {
  chunk: /\/assets\/(?:changeCardChunk|ChangeCard)-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('ChangeCard chunk failed to load'),
})

export const loadAppComposerSpots = () => composerSpots.load({ demanded: false })

export const loadPageGuide = () => pageGuide.load({ demanded: false })

// The transcript cards' Try Again fetches a failed chunk again (freshChunkImport):
// the speculative load rejects with the cancelled preload error, which names it.
export const loadBrowserLiveCard = freshChunkImport(() => browserLiveCard.load({ demanded: false }))
export const loadComputerUseLiveCard = freshChunkImport(() => computerUseLiveCard.load({ demanded: false }))
export const loadErrorCard = freshChunkImport(() => errorCard.load({ demanded: false }))
export const loadChangeCard = freshChunkImport(() => changeCard.load({ demanded: false }))

export function isUnpromptedChunkError(error: unknown): boolean {
  return [composerSpots, pageGuide, browserLiveCard, computerUseLiveCard, errorCard, changeCard].some(load => load.isSpeculativeChunkError(error))
}
