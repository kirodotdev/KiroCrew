/**
 * The OAuth app form a Connect card shows (`ConnectionAppSetup`): the Settings →
 * Connections form for the card's provider. A Google product lists the other
 * Google products after itself, since one Google app serves them all and one
 * Save here sets every one of them up.
 */
import { useCallback } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { i18nT } from '../i18n/t'
import { OAuthAppPanel, OAuthClientWrittenContext, OAuthDraftsContext, OAuthNotAppliedContext } from '../pages/connections/OAuthAppPanel'
import { GOOGLE_ENTRY_SLUG, isGoogleSlug } from '../pages/connections/connectionsLinks'
import { CONNECTION_PROVIDERS } from '../pages/connections/registry'
import { NOT_APPLIED_SUFFIX } from './ConnectionAppSetup'
import { CREW_SIGN_IN_ROW_KEY } from './ConnectionNoSignInNotice'

/** The slugs the form covers, the card's own first: that one takes the Save. */
export function appSetupSlugs(slug: string): string[] {
  if (!isGoogleSlug(slug)) return [slug]
  const others = CONNECTION_PROVIDERS.map(p => p.slug).filter(s => s !== slug && isGoogleSlug(s))
  return [slug, ...others]
}

export default function ConnectionAppSetupForm({ slug, readOnly, onHold }: {
  slug: string
  readOnly: boolean
  /** Told, per reason, what must keep the form shown: a form of the panel that
   *  holds unsaved input or an unfinished shared Save, or one that shows its
   *  saved-but-not-applied notice. */
  onHold: (reason: string, held: boolean) => void
}) {
  // Its own key beside the form's draft key: a saved form reports no draft while
  // its notice still shows.
  const onNotApplied = useCallback((settingSlug: string, shown: boolean) => {
    onHold(`${settingSlug}${NOT_APPLIED_SUFFIX}`, shown)
  }, [onHold])
  const provider = CONNECTION_PROVIDERS.find(p => p.slug === slug)?.name ?? slug
  const queryClient = useQueryClient()
  // A write the gateway took changes what the provider waits on, also when the
  // Save as a whole failed on another product: the card reads its status row again.
  const written = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: CREW_SIGN_IN_ROW_KEY })
  }, [queryClient])
  return (
    <div className="py-2" data-testid="change-card-app-setup">
      <p className="m-0 mb-3 text-[13px] leading-5 text-text">
        {i18nT('pages.connectionsPage.needs_configuration_help', { provider })}
      </p>
      <OAuthClientWrittenContext.Provider value={written}>
        <OAuthDraftsContext.Provider value={onHold}>
          <OAuthNotAppliedContext.Provider value={onNotApplied}>
            {/* The shared Google form answers to the Google entry, as on the Settings
                page: a product that keeps its own form reports its drafts under its
                own slug, and the two must not share one. */}
            <OAuthAppPanel slugs={appSetupSlugs(slug)} settingSlug={isGoogleSlug(slug) ? GOOGLE_ENTRY_SLUG : slug} readOnly={readOnly} />
          </OAuthNotAppliedContext.Provider>
        </OAuthDraftsContext.Provider>
      </OAuthClientWrittenContext.Provider>
    </div>
  )
}
