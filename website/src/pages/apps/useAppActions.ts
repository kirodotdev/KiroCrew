/**
 * Shared action contract for the App Store pages.
 *
 * DiscoverPage and LibraryPage act on the same apps through the same
 * endpoints, so the pieces that define *how* an action behaves — detail
 * navigation, the trust-consent target, the single enable path, and the
 * page notice (the query-error banner, or one the page we came from handed
 * over as `appNotice` router state) — live here. Two inline copies of this plumbing
 * is the drift shape that produced the AppsPage/AppDetailPage
 * author-precedence bug; one shared hook cannot contradict itself.
 *
 * Page-specific flows (uninstall confirmation, Update All, install success
 * messaging) stay in the pages: they differ by design, not by accident.
 */

import { useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { recordEvent } from '../../rum'
import { isSessionApprovalConsentRequiredError, useTrustGate } from '../../components/appstore/TrustAppModal'
import type { TrustAppTarget } from '../../components/appstore/TrustAppModal'
import { desktopRequestOf } from '../../components/appstore/desktopRequest'
import { consentTierFor } from '../../components/appstore/registryTier'
import { appActionNotice } from '../../components/appstore/backendRefused'
import { trustGrants } from '../../components/appstore/trustGrants'
import { crewApiGivenOf } from '../../components/appstore/crewApiScopes'
import type { AppsData } from './useAppsData'

type AppActionsInput = Pick<
  AppsData,
  'apps' | 'browseApps' | 'appsError' | 'registryError' | 'announceAppsChanged' | 'sources'
  | 'registriesUnknown'
>

export function useAppActions({
  apps, browseApps, appsError, registryError, announceAppsChanged, sources,
  registriesUnknown,
}: AppActionsInput) {
  const navigate = useNavigate()
  const location = useLocation()
  const [error, setError] = useState('')
  // Notices handed over by the page we left: an uninstall's warnings
  // (`appNotice`, shown here) and a Bot-chat stop that did not finish (`botStop`,
  // which LibraryPage reads on its first render). Read on every navigation so a
  // page that is already open shows them too. Router state, so no URL can forge
  // them. Both are taken out of the history entry in one replace, other fields
  // kept, so a reload or Back does not show either again.
  useEffect(() => {
    const state = location.state
    if (!state || typeof state !== 'object' || !('appNotice' in state || 'botStop' in state)) return
    const { appNotice, botStop: _botStop, ...kept } = state as Record<string, unknown>
    if (typeof appNotice === 'string' && appNotice !== '') setError(appNotice)
    navigate(location.pathname + location.search, { replace: true, state: Object.keys(kept).length ? kept : null })
  }, [location.state, navigate, location.pathname, location.search])
  const [dismissedQueryError, setDismissedQueryError] = useState(false)

  // A NEW query failure re-arms the banner after an earlier dismissal. Set while
  // rendering, so React applies it before the render that shows the failure
  // commits: an effect would run after it, and undo a Dismiss made in between.
  const [seenQueryErrors, setSeenQueryErrors] = useState<[unknown, unknown]>([appsError, registryError])
  if (seenQueryErrors[0] !== appsError || seenQueryErrors[1] !== registryError) {
    setSeenQueryErrors([appsError, registryError])
    if (appsError || registryError) setDismissedQueryError(false)
  }
  const displayError = error
    || (!dismissedQueryError && appsError ? (appsError as Error)?.message || i18nT('pages.appsPage.failed_to_load_apps') : '')
    || (!dismissedQueryError && registryError ? (registryError as Error)?.message || i18nT('pages.appsPage.failed_to_load_registry') : '')
  const dismissError = () => { setError(''); setDismissedQueryError(true) }

  // Cmd/Ctrl-click opens the detail page in a new tab.
  const openDetail = (name: string, e?: React.MouseEvent | React.KeyboardEvent) => {
    if (e && (e.metaKey || e.ctrlKey)) { window.open(`/apps/detail/${name}`, '_blank', 'noopener,noreferrer'); return }
    navigate(`/apps/detail/${name}`)
  }
  // autoAction travels as router STATE, never a query param — a URL-reachable
  // trigger would let a cross-site navigation start a privileged install.
  const getApp = (name: string) => navigate(`/apps/detail/${name}`, { state: { autoAction: 'install' } })
  const updateApp = (name: string) => navigate(`/apps/detail/${name}`, { state: { autoAction: 'update' } })

  // Provenance the consent modal shows. For an installed app, the server-bound
  // source wins over today's registry row; for an install prompt, the registry's
  // server-resolved clone target is the authority.
  const trustTarget = (name: string): TrustAppTarget => {
    const row = browseApps.find(a => a.name === name)
    const installed = apps.find(a => a.name === name)
    if (installed) return {
      name,
      displayName: installed.displayName,
      trustRepository: installed.trustRepository,
      origin: installed.origin,
      _registry: row?._registry,
      ...trustGrants(installed.manifest.permissions), crewApiGiven: crewApiGivenOf(installed.crewApiGrant),
      desktop: desktopRequestOf(installed.manifest),
    }
    if (row) return {
      name: row.name,
      displayName: row.displayName,
      trustRepository: row.trustRepository,
      origin: row.origin,
      _registry: row._registry,
      ...trustGrants(row.manifest?.permissions, undefined, row.manifest?.ownerActions),
      desktop: desktopRequestOf(row.manifest),
    }
    return { name }
  }

  /** The single enable path — shared by the cards and the trust retry. */
  const runEnable = async (name: string) => {
    let result: unknown
    try {
      result = await api.enableApp(name)
    } catch (e) {
      if (isSessionApprovalConsentRequiredError(e)) {
        openDetail(name)
        return
      }
      throw e
    }
    recordEvent('app_enable', { app: name })
    announceAppsChanged()
    // Enabled, but the host refused its backend or a hook failed: say so.
    const refused = appActionNotice(apps.find(a => a.name === name)?.displayName || name, result, 'enable')
    if (refused) setError(refused)
  }

  const trust = useTrustGate(runEnable)

  // What the consent dialog renders: the gate's target with its registry badge
  // and review tier re-read at RENDER time, as the detail page does. `trust.open`
  // snapshots the target when a refusal lands, and a refusal can land before
  // `listRegistries` resolves; a tier read then would stay missing for the whole
  // dialog. While that list is loading or failed, the tier is unknown, so
  // `consentTierFor` shows the not-vetted box rather than read the listing as
  // vetted. Only display fields are replaced: the server-issued
  // `trustRepository` proof and the retry flags stay the gate's.
  const consentTarget = ((): TrustAppTarget | null => {
    const t = trust.target
    if (!t) return null
    // A local install has no listing, so it carries no registry claim even when
    // a registry row shares its name (the detail page's rule).
    if (apps.find(a => a.name === t.name)?.origin === 'local') return { ...t, _registry: undefined }
    const registry = browseApps.find(a => a.name === t.name)?._registry ?? t._registry
    return { ...t, _registry: registry, ...consentTierFor(registry, sources, registriesUnknown) }
  })()

  return {
    setError, displayError, dismissError,
    openDetail, getApp, updateApp, trustTarget, consentTarget, runEnable, trust,
  }
}
