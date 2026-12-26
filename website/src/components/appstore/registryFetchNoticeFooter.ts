/**
 * Footer slot on the App Store's registry fetch notice.
 *
 * The Discover page shows one notice when the listing reports registries whose
 * index fetch failed (`registryListingFailureMessage`). The core names a remedy
 * for each cause it can tell apart, but only an edition knows what a reader can
 * do about a registry the edition itself pins (who grants access to it, where to
 * ask). Without a slot it could only say so by patching `DiscoverPage.tsx`.
 *
 * One owner, like `overviewPanel`: a second registration is a collision, and
 * `reportSeamCollision` fails loud in dev/test. The component renders inside the
 * notice, under its message, so it closes and comes back with the notice. It
 * receives the failures the notice speaks for and decides itself whether it has
 * anything to add for them; it renders `null` when it does not.
 *
 * Registration is expected at module-load time (edition composition), before the
 * page renders. This registry is not reactive. The core registers nothing, so the
 * notice is unchanged in the stock build.
 */
import type { ComponentType } from 'react'
import { reportSeamCollision } from '../../apps/seamCollision'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import type { RegistryFetchFailure } from './registryRefreshMessage'

export interface RegistryFetchNoticeFooterProps {
  /** The registries whose latest index fetch failed, as the notice lists them. */
  failures: readonly RegistryFetchFailure[]
}

export interface RegistryFetchNoticeFooter {
  /** Stable key, used for the ErrorBoundary scope and the collision message. */
  id: string
  component: ComponentType<RegistryFetchNoticeFooterProps>
}

let FOOTER: RegistryFetchNoticeFooter | null = null

/**
 * Claim the footer slot. First registration wins; a second one is a collision
 * (throws in dev/test, warns and is ignored in production).
 */
export function registerRegistryFetchNoticeFooter(footer: RegistryFetchNoticeFooter): void {
  if (FOOTER) {
    reportSeamCollision(
      'registryFetchNoticeFooter',
      `footer ${FOOTER.id} already owns the registry fetch notice footer; ignoring ${footer.id}`,
    )
    return
  }
  FOOTER = footer
}

/** The registered footer, or `null` in the stock build. */
export function getRegistryFetchNoticeFooter(): RegistryFetchNoticeFooter | null {
  return FOOTER
}

/** Test-only: forget the registration. */
export function __resetRegistryFetchNoticeFooterForTests(): void {
  FOOTER = null
}
registerModuleStateReset(__resetRegistryFetchNoticeFooterForTests)
