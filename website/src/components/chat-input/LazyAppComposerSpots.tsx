/**
 * The docked composer's app boxes (`AppComposerSpots`), loaded once a startup
 * app holds a box instead of with the dashboard. Until one does, no app calls
 * `useComposerSpots`, so nothing reads the dock this would register.
 */
import { composerSpotHolders, useComposerSpotsVersion } from '../../app-sdk/composerSpots'
import type { ComposerSpotDraftState } from './AppComposerSpots'
import { i18nT } from '../../i18n/t'
import { lazyRetry } from '../lazyRetry'
import { loadAppComposerSpots } from '../unpromptedChunkLoads'

// A startup app mounts it, not a click, so its load never reloads the page
// (unpromptedChunkLoads.ts): a chunk that fails to load shows one line in the
// composer row, with Try Again. No hand-off: the composer's draft beside it is unsaved.
const AppComposerSpots = lazyRetry(loadAppComposerSpots, {
  layout: 'inline',
  title: () => i18nT('components.startupModules.load_failed'),
  scope: 'app-composer-spots',
  askAgent: false,
})

export default function LazyAppComposerSpots(props: { sessionKey: string } & ComposerSpotDraftState) {
  useComposerSpotsVersion()
  if (!composerSpotHolders().length) return null
  return <AppComposerSpots {...props} />
}
