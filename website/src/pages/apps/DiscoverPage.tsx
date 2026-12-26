/**
 * DiscoverPage — the App Store storefront (`/apps`), one half of the PR1
 * Discover/Library split.
 *
 * Featured editorial blocks (published layout when the catalog carries one,
 * otherwise the same block shape synthesized from the ``featured`` flag — one
 * render path either way), then an "All apps" section with a category rail
 * (canonical categories + registry sources with counts) and a sortable dense
 * list. The editorial layer shows only for the unfiltered view.
 *
 * Supply-side controls (external registries, Install from Path) live behind
 * the Sources gear in the header (SourcesPopover).
 *
 * All data identity comes from `useAppsData` — the single contract shared with
 * LibraryPage, so the two pages cannot drift. Only view-local state (search
 * query, category pick, sort, action loading) lives here.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, Navigate, matchPath, useLocation, useNavigate } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, RefreshCw, ShoppingBag, X } from 'lucide-react'
import { Btn, EmptyState, IconButton, PageHeader, SearchInput } from '../../components/ui'
import { uiLocation } from '../../uiLocations/uiLocation'
import SimpleSelect from '../../components/SimpleSelect'
import { Tabs, TabsContent, TabsCount, TabsList, TabsTrigger } from '../../components/ui/tabs'
import { TABS_RAIL_ROW_CLASS } from '../../components/ui/tabsPill'
import FeaturedSpotlight from '../../components/appstore/FeaturedSpotlight'
import CategoryRail from '../../components/appstore/CategoryRail'
import AppListRow from '../../components/appstore/AppListRow'
import TrustAppModal, { isTrustDeniedError } from '../../components/appstore/TrustAppModal'
import SourcesPopover from '../../components/appstore/SourcesPopover'
import { MarketStoreSections, isMarketSourceKey, marketRowTags, useMarketSourceRows, useRailStoreRows } from '../../components/appstore/MarketListingRows'
import { registriesReadError, useMarketRegistriesQuery } from '../../components/appstore/marketAccount'
import { categoryCounts, categoryFor, categoryLabel, type Category } from '../../components/appstore/categories'
import { editorialCopy } from '../../components/appstore/editorialCopy'
import { sourceKey, sourceRowKey, type RegistryApp } from '../../components/appstore/types'
import { hasPermissionsWaiting } from '../../components/appstore/stagedGrants'
import { exploreSeed, rankByUsage } from '../../components/appstore/usageRank'
import { api } from '../../api/client'
import { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import { offlineProps } from '../../utils/offline'
import { i18nT } from '../../i18n/t'
import { compareText } from '../../i18n/format'
import { compareRecentlyUpdated } from '../../components/appstore/updatedOrder'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import ErrorBoundary from '../../components/ErrorBoundary'
import PageIntro from '../../components/PageIntro'
import { usePageIntro } from '../../hooks/usePageIntro'
import { appPathname } from '../../lib/basePath'
import useAppsData from './useAppsData'
import { useAppActions } from './useAppActions'
import { useAppUpdates } from './useAppUpdates'
import UpdatesList, { PermissionsWaitingList } from './UpdatesList'
import { cardDataKey } from './cardDataKey'
import {
  registryListingFailureMessage, registryRefreshFailureMessage,
} from '../../components/appstore/registryRefreshMessage'
import { getRegistryFetchNoticeFooter } from '../../components/appstore/registryFetchNoticeFooter'

/**
 * Which app in a featured card has an action in flight, or null.
 *
 * `actionLoading` is a single `"<name>:<action>"` slot, so only one app can be
 * busy at a time. Resolving it to a name lets each row disable its OWN control
 * instead of the card disabling all of them — pressing Get on one member of a
 * collection must not freeze the others.
 *
 * A value with no colon is treated as the whole name rather than silently losing
 * its last character, so a future caller that sets a bare name still disables the
 * right row instead of no row.
 */
export function featuredBusyName(actionLoading: string | null, apps: RegistryApp[]): string | null {
  if (!actionLoading) return null
  const sep = actionLoading.indexOf(':')
  const name = sep === -1 ? actionLoading : actionLoading.slice(0, sep)
  return apps.some(a => a.name === name) ? name : null
}

/**
 * Compact degraded placeholder for a Discover card whose render threw
 * (#3702). Mirrors the Library-card boundary fallback (#3689): the broken
 * card degrades in place while its siblings and the page chrome keep
 * rendering. Discover cards describe registry entries rather than installed
 * apps, so unlike the Library fallback there is no management action to
 * preserve — the card is notice-only.
 */
function BrowseCardFallback({ label, message, className }: { label?: string; message: string; className?: string }) {
  return (
    <div className={`border border-border rounded-lg p-4 flex items-center gap-3${className ? ` ${className}` : ''}`}>
      <AlertTriangle aria-hidden className="lucide-inline text-[var(--warn)] shrink-0" />
      <div className="min-w-0 text-sm">
        {label && <span className="font-medium text-text">{label}</span>}
        <span className={label ? 'text-muted ml-2' : 'text-muted'}>{message}</span>
      </div>
    </div>
  )
}

/**
 * Legacy tab migration wrapper — the default `/apps` mount.
 *
 * The pre-split AppsPage persisted its active tab in
 * `sessionStorage['appstore-tab']` (values: discover/library/installed/browse,
 * see the retired `initialTab()`). A stored library/installed value means the
 * user's last view was the Library, so redirect there once via a declarative
 * `<Navigate replace>`.
 *
 * The read is SYNCHRONOUS during render (not in a passive effect) so a
 * Library-bound visit never paints a Discover frame — the same read-side
 * fallback pattern as other legacy query→path migrations. The key is cleared
 * in an idempotent effect in ALL cases (library, discover, or garbage) so the
 * redirect can never fire twice and the legacy key dies here.
 *
 * The redirect only applies to the bare `/apps` mount: a `/apps/-/updates`
 * deep-link is an explicit destination, and a stale legacy key must not
 * hijack it. (The key is still cleared either way.)
 */
export default function DiscoverPage() {
  const { pathname, state } = useLocation()
  // Decided once per mount: a re-render before the redirect lands (the key is
  // gone by then) must not fall through to the body, which would consume the
  // router state and replace the URL back to /apps.
  const [legacyLibrary] = useState(() => {
    const stored = sessionStorage.getItem('appstore-tab')
    return (stored === 'library' || stored === 'installed') && pathname !== UPDATES_PATH
  })
  useEffect(() => { sessionStorage.removeItem('appstore-tab') }, [])
  // Router state (an uninstall's notice) is for whichever page this lands on.
  if (legacyLibrary && pathname !== UPDATES_PATH) return <Navigate to="/apps/library" replace state={state} />
  return <DiscoverPageBody />
}

/** The Updates sub-tab's canonical URL. The `-/` prefix can never collide with
 *  an installed app: `-` is not a valid app name, so unlike `library` it needs
 *  no server-side reservation (see the route comment in App.tsx). */
const UPDATES_PATH = '/apps/-/updates'

type DiscoverTab = 'featured' | 'updates'
/** All apps order: usage with explore picks (default), or an explicit sort. */
type SortKey = 'recommended' | 'name' | 'category' | 'updated'

/** URL → sub-tab. Anything that is not the Updates path is Featured — `/apps`
 *  is the default mount and stays the canonical Featured URL. */
function tabForPath(pathname: string): DiscoverTab {
  return pathname === UPDATES_PATH ? 'updates' : 'featured'
}

function DiscoverPageBody() {
  const location = useLocation()
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<Category | 'all'>('all')
  const [source, setSource] = useState<string | null>(null)
  const [installedOnly, setInstalledOnly] = useState(false)
  const [sort, setSort] = useState<SortKey>('recommended')
  // One seed per page visit; it changes by UTC day, so the explore picks hold
  // still across refreshes.
  const [seed] = useState(() => exploreSeed())
  const [sourcesOpen, setSourcesOpen] = useState(false)
  // One visit for both tabs. Sources as it is now, for a new chat that is ready
  // after the guide's button was pressed: open, the user stays on this page.
  // Once this visit is over it stays true, so that chat never takes a later visit away.
  // The browser already on another page's address, while this one is still drawn, stays too.
  const intro = usePageIntro('discover')
  const sourcesOpenNow = useRef(sourcesOpen)
  useEffect(() => {
    sourcesOpenNow.current = sourcesOpen
    return () => { sourcesOpenNow.current = true }
  }, [sourcesOpen])
  const [successMsg, setSuccessMsg] = useState('')
  /* Whether the success notice carries the Library link. Only the
     install-from-path flow sets it — that notice hands off to another page
     (enable lives in Library) and persists until acted on; an update success
     resolves HERE, so it links nowhere and auto-dismisses instead. */
  const [successLink, setSuccessLink] = useState(false)
  /* Update All's chat-control consent lines: the update landed, so not the red
     error notice; warn-toned like the detail page's own re-consent notice,
     because the app is now disabled; and not transient, because each names an
     app the user still has to enable. */
  const [updateNotice, setUpdateNotice] = useState('')
  const [actionLoading, setActionLoading] = useState<string | null>(null)
  // The store refresh, Enable and the Updates tab write to the gateway, so each
  // is refused while it is offline (offlineProps names why), as on the Library.
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const offlineVerb = i18nT('utils.offline.manage_apps')

  /* Sub-tab state (V1 mockup: Featured | Updates). Component-internal state
     initialized SYNCHRONOUSLY from the URL so a `/apps/-/updates` deep-link or
     refresh renders the Updates tab on the first frame (no Featured flash —
     the same read-side rule as the legacy-key migration above). The effect
     re-syncs on history navigation (back/forward), where the path changes
     without going through `switchTab`. */
  const [tab, setTab] = useState<DiscoverTab>(() => tabForPath(location.pathname))
  useEffect(() => { setTab(tabForPath(location.pathname)) }, [location.pathname])
  const switchTab = (next: DiscoverTab) => {
    setTab(next)
    // Push (not replace): the tabs are navigation between two addressable
    // screens, so Back must return to the one the user came from.
    navigate(next === 'updates' ? UPDATES_PATH : '/apps')
  }

  const {
    apps, appsError, registryError, loading,
    browseApps, featuredSections, categories, sources, updatables,
    announceAppsChanged, registriesUnknown, catalogUnavailable, catalogFetchSkipped, registryFetchFailures,
    usageScores,
  } = useAppsData()

  // Each added Kiro Space store is one more source in the rail.
  const marketSources = useMarketSourceRows(query)
  // A failed store-list read is said in the loading and empty branches too:
  // the store sections, which say it otherwise, are not mounted there. It must
  // not choose the branch: a refetch clears `error`, and the flip would remount
  // the sections and refetch again.
  const marketReadError = registriesReadError(useMarketRegistriesQuery().error)
  const storeReadNotice = marketReadError
    ? <div className="mb-4" data-testid="market-registries-error"><ErrorNotice message={marketReadError} askAgent /></div>
    : null
  const railSources = useMemo(() => [...sources, ...marketSources], [sources, marketSources])
  const marketSelected = isMarketSourceKey(source)
  // The store rows the rail counts beside the git rows: every added store's for
  // All sources, the picked store's for a store source, none for a git source.
  const storeRows = useRailStoreRows(source, query)

  useEffect(() => {
    if (!loading && source !== null && !railSources.some(row => sourceRowKey(row) === source)) {
      setSource(null)
    }
  }, [loading, source, railSources])

  const {
    setError, displayError, dismissError,
    openDetail, getApp, updateApp, trustTarget, consentTarget, runEnable, trust,
  } = useAppActions({
    apps, browseApps, appsError, registryError, announceAppsChanged, sources, registriesUnknown,
  })
  // The Updates tab's waiting list: the enabled apps the Library tile and the
  // sidebar row mark, by the same test as their detail page's banner.
  const waitingApps = useMemo(
    () => apps.filter(a => a.enabled && !a.unavailable && hasPermissionsWaiting(a)),
    [apps],
  )

  // Transient success surface for the shared update hook: the hook reports
  // outcomes, this page owns display + auto-dismiss (the Library's 4s).
  const showSuccess = (msg: string) => {
    setSuccessMsg(msg)
    setSuccessLink(false)
    setTimeout(() => setSuccessMsg(''), 4000)
  }

  // Per-row update and Update All for the Updates sub-tab — the SAME
  // useAppUpdates instance shape the Library runs, so the two surfaces cannot
  // drift on pending state and the sequential batch. `rowUpdatesInPlace`
  // keeps every row on this worklist updating where it stands: the header
  // and Update All promise in-place updating, so a row's button must not
  // navigate away mid-triage (the hook's comment carries the full contract).
  const { updatingAll, updatePending, runUpdate, updateAll, trustHandoff } = useAppUpdates({
    apps, updatables, announceAppsChanged, updateApp,
    setError, setSuccess: showSuccess, setNotice: setUpdateNotice,
    // A lapsed execution trust on an in-place update is a consent prompt:
    // reuse the enable path's modal, but hand the gate the UPDATE retry —
    // its default retry is the enable action, which would start the app
    // instead of updating it after the user consents.
    onTrustDenied: (name, retryUpdate) => trust.open(trustTarget(name), retryUpdate),
    rowUpdatesInPlace: true,
  })
  // The "Open <app> details" buttons of the Update All notice showing
  // *message*, if that notice named any. One app per line: a batch can name
  // any number of apps, and a row of buttons holds at most two
  // (max-two-buttons-per-row).
  const handoffButtons = (message: string) => {
    const linked = trustHandoff.find(h => h.message === message)?.apps
    return linked && (
      <div className="flex flex-col items-start gap-2 mt-1">
        {linked.map(({ name, label, rerunUpdate }) => (
          <Btn key={name} onClick={() => (rerunUpdate ? updateApp(name) : openDetail(name))}>
            {i18nT('pages.appsPage.open_app_details', { name: label })}
          </Btn>
        ))}
      </div>
    )
  }

  // Manual store refresh. This exists because the two cache layers degrade
  // silently -- a failed catalog fetch leaves the store on the seed listing
  // for up to an hour with nothing the user can do about it from the UI.
  // Order matters: the POSTs drop the server's document caches (official
  // documents AND the user's external registries -- both sources the store
  // renders), then the invalidations rebuild both lists past their staleTime
  // (same mechanism as TrustAppModal / RegistryManager; awaiting them holds
  // the spinner until the refetches settle). allSettled, because one source
  // being unreachable must not stop the refetch from repairing the other.
  //
  // The settled results are READ, not discarded: a failed refresh keeps
  // serving the prior (stale or seed) listing, which looks identical to a
  // successful one, so the outcome must reach the error banner or the user
  // cannot tell them apart. THREE outcomes are observable here and the code
  // claims only those: a REJECTED POST reports its own message, a fulfilled
  // registries response reporting per-source failures names them (the same
  // branch RegistryManager runs on this response shape), and a refetched
  // listing that says it is the offline fallback (`catalogUnavailable`).
  //
  // The official catalog is judged by that refetched listing, not by the store
  // POST: the POST only drops caches and never fetches (see
  // handle_registry_refresh), so it resolves ok whatever the catalog's health.
  //
  // Reporting never skips the invalidations below -- the healthy source still
  // gets its refetch.
  const queryClient = useQueryClient()
  const [refreshing, setRefreshing] = useState(false)
  // The last banner text THIS handler wrote, so a later success clears its own
  // stale error without erasing an unrelated one. `setError` is shared page
  // state (useAppActions): SourcesPopover, runEnable and useAppUpdates all
  // write it, and Update All's failure notice has no auto-dismiss -- so an
  // unconditional clear here would silently drop the only report of a failed
  // update the moment the user clicked the adjacent refresh.
  const refreshErrorRef = useRef('')
  const reportRefreshOutcome = (message: string) => {
    const previous = refreshErrorRef.current
    refreshErrorRef.current = message
    if (message) setError(message)
    // Clear only while the banner still shows what this handler put there.
    else setError(prev => (prev === previous ? '' : prev))
  }

  // The sources the listing reports it could not read: the official catalog,
  // when the shelf is the offline fallback, then the registries whose index
  // fetch failed, whose apps are missing from the shelf or shown as last synced.
  // Nothing else on the page says so. Shown whatever the banner above holds,
  // because the banner speaks for one refresh and this notice for the listing on
  // screen. A dismissal holds until the text changes, so a new failure or cause
  // shows again.
  const [dismissedFetchNotice, setDismissedFetchNotice] = useState('')
  const fetchNotice = [
    catalogUnavailable ? i18nT('pages.appsPage.store_catalog_unreachable') : '',
    registryListingFailureMessage(registryFetchFailures ?? []),
  ].filter(Boolean).join('\n')
  const showFetchNotice = fetchNotice !== '' && fetchNotice !== dismissedFetchNotice
  // An edition's own line under the notice (registryFetchNoticeFooter), inside it
  // so it closes and returns with it. None in the stock build.
  const fetchNoticeFooter = getRegistryFetchNoticeFooter()
  const FetchNoticeFooter = fetchNoticeFooter?.component
  const handleRefresh = async () => {
    if (refreshing || !connected) return
    setRefreshing(true)
    try {
      const [storeResult, registriesResult] = await Promise.allSettled([
        api.refreshAppStore(),
        api.refreshRegistries(),
      ])
      const rejection = [storeResult, registriesResult].find(
        (r): r is PromiseRejectedResult => r.status === 'rejected',
      )
      const outcome = rejection
        ? (rejection.reason instanceof Error && rejection.reason.message
            ? rejection.reason.message
            : i18nT('components.registryManager.failed_to_refresh_registries'))
        : (registriesResult.status === 'fulfilled'
            ? registryRefreshFailureMessage(registriesResult.value)
            : '')
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['registry'] }),
        queryClient.invalidateQueries({ queryKey: ['apps'] }),
      ])
      const offline = storeResult.status === 'fulfilled'
        && queryClient.getQueryData<{ catalogUnavailable?: boolean }>(['registry'])?.catalogUnavailable
      reportRefreshOutcome([outcome, offline ? i18nT('pages.appsPage.store_catalog_unreachable') : '']
        .filter(Boolean).join(' '))
    } finally {
      setRefreshing(false)
    }
  }

  /* Installed-app lookup for the featured cards' local-art second chance
     (#6887): a card whose LEAD app is installed hands its installed record to
     FeaturedSpotlight, so a registry hero that fails to load swaps to the
     app's own on-disk art instead of the gradient. `apps` is the normalized
     installed list this page already holds via useAppsData — no extra fetch. */
  const installedByName = useMemo(
    () => new Map(apps.map(a => [a.name, a] as const)),
    [apps],
  )

  const sourceBrowse = useMemo(() => {
    const q = query.trim().toLowerCase()
    return browseApps.filter(a => {
      if (source !== null && sourceKey(a) !== source) return false
      if (!q) return true
      return a.displayName.toLowerCase().includes(q)
        || a.description.toLowerCase().includes(q)
        || (a.tags || []).some(t => t.toLowerCase().includes(q))
    })
  }, [browseApps, source, query])

  const filteredCategories = useMemo(() => {
    // Git rows of the picked source (none when a store is picked) plus store rows.
    const counted = [...sourceBrowse, ...storeRows.map(r => ({ tags: marketRowTags(r) }))]
    const allCounts = categoryCounts(counted)
    const counts = new Map(allCounts.map(row => [row.category, row.count]))
    // Keep zero-count categories visible so a selected category never vanishes:
    // the git categories, any category only store rows have, and the picked one.
    const known = new Set(categories.map(row => row.category))
    const extra = allCounts.filter(row => !known.has(row.category))
    const picked = category !== 'all' && !known.has(category) && !extra.some(row => row.category === category)
      ? [{ category, count: 0 }]
      : []
    return [...categories, ...extra, ...picked].map(row => ({ ...row, count: counts.get(row.category) || 0 }))
  }, [categories, sourceBrowse, storeRows, category])
  const storeInstalledCount = useMemo(
    () => storeRows.filter(r => r.installed
      && (category === 'all' || categoryFor(marketRowTags(r)) === category)).length,
    [storeRows, category],
  )

  /* The install-state facet narrows the registry shelf only: an installed
     app the catalog does not list is never added here (Library lists it). */
  const categoryBrowse = useMemo(
    () => sourceBrowse.filter(a => category === 'all' || categoryFor(a.tags) === category),
    [sourceBrowse, category],
  )
  const installedBrowse = useMemo(
    () => categoryBrowse.filter(a => installedByName.has(a.name)),
    [categoryBrowse, installedByName],
  )

  const filteredBrowse = useMemo(() => {
    const list = [...(installedOnly ? installedBrowse : categoryBrowse)]
    // Recommended orders the browsing view only: a search lists its matches by
    // name, as it did before, so what is typed decides what shows first.
    if (sort === 'recommended' && !query.trim()) return rankByUsage(list, { seed, scores: usageScores, compare: compareText })
    return list.sort((a, b) => sort === 'category'
      ? compareText(categoryFor(a.tags), categoryFor(b.tags)) || compareText(a.displayName, b.displayName)
      : sort === 'updated'
        ? compareRecentlyUpdated(a, b)
        : compareText(a.displayName, b.displayName))
  }, [categoryBrowse, installedBrowse, installedOnly, sort, query, seed, usageScores])

  /* Editorial placements survive category picks, but not a search or source
     filter: unrelated featured apps would contradict the selected source. */
  const showEditorial = source === null && !query.trim() && featuredSections.length > 0

  // ---- Actions --------------------------------------------------------------
  // Detail navigation, install/update routing, the trust-consent target, and
  // the single enable path come from useAppActions — shared with LibraryPage
  // so the two pages cannot drift on how an action behaves. Get / Update on
  // this page NAVIGATE and never call an install endpoint themselves
  // (FeaturedSpotlight, the Browse cards and AppListRow all route their
  // `onGet` there), so the registry-install trust refusal — which the gateway
  // raises before cloning — surfaces on the detail page, where
  // `handleInstall` owns the consent modal.

  const enableApp = async (name: string) => {
    if (!connected) return
    setActionLoading(`${name}:enable`)
    setError('')
    try {
      await runEnable(name)
    } catch (e) {
      // A third-party app that has not been granted execution trust yet is a
      // consent prompt, not an error — branch on the machine-readable code.
      if (isTrustDeniedError(e)) trust.open(trustTarget(name))
      else setError((e as Error)?.message || i18nT('pages.appsPage.failed_to_enable', { name }))
    } finally {
      setActionLoading(null)
    }
  }

  return (
    <>
      {/* Standard page header with a right-side actions slot: search and the
          Sources gear (page-layout-pattern). No tab switch any more — Library
          is its own page at /apps/library. */}
      <PageHeader
        title={i18nT('pages.discoverPage.title')}
        subtitle={i18nT('pages.discoverPage.subtitle')}
        actions={<>
          {/* Search filters the Featured browse grid only, so the field hides
              on the Updates worklist — a live input that visibly does nothing
              there reads as broken. */}
          {tab === 'featured' && (
            <SearchInput
              placeholder={i18nT('pages.appsPage.search_apps')}
              value={query}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              className="w-[220px]"
              aria-label={i18nT('pages.appsPage.search_apps')}
            />
          )}
          {/* Manual store refresh — always visible (unlike search): the
              degraded-catalog state it repairs also starves the Updates
              worklist, whose update map derives from the same registry rows. */}
          <IconButton
            {...uiLocation('apps.refresh-store')}
            // Inert while a refresh runs, so the name carries the reason: an
            // inert "Refresh the store" reads as unavailable, not busy.
            // `aria-disabled` plus the guard in handleRefresh, NOT `disabled`,
            // like FileBrowserRail's Refresh: `disabled` leaves the tab order and
            // drops a keyboard user's focus to the page for the whole refresh.
            aria-label={refreshing ? i18nT('pages.appsPage.refreshing_store') : i18nT('pages.appsPage.refresh_store')}
            title={refreshing ? i18nT('pages.appsPage.refreshing_store') : i18nT('pages.appsPage.refresh_store')}
            {...offlineProps(connected, offlineVerb, i18nT('pages.appsPage.refresh_store'), connecting)}
            onClick={handleRefresh}
            aria-disabled={refreshing || !connected || undefined}
            className="aria-disabled:opacity-30 aria-disabled:cursor-default"
          >
            <RefreshCw size={15} className={refreshing ? 'animate-spin' : undefined} />
          </IconButton>
          <SourcesPopover
            open={sourcesOpen}
            onOpenChange={setSourcesOpen}
            onError={setError}
            onInstalled={(name) => {
              // A path-installed app lands DISABLED, so it never shows in the
              // sidebar. Library is its own page now, so instead of switching a
              // tab we confirm here and point at it — with a direct action,
              // because the required next step (enable) lives on another page.
              // No auto-dismiss: the notice carries a pending task, so it stays
              // until the user acts on it or dismisses it.
              setSuccessMsg(i18nT('pages.appsPage.installed_app_find_in_library_and_enable', { name }))
              setSuccessLink(true)
            }}
          />
        </>}
      />

      <div ref={intro.contentRef} tabIndex={intro.focusable ? -1 : undefined} className={`px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0 ${intro.focusable ? 'outline-none' : ''}`}>
        {intro.shown && <PageIntro page="discover" className="pl-rail-offset-0 pr-rail-offset-0" stay={() => sourcesOpenNow.current || !['/apps', UPDATES_PATH].some(path => matchPath(path, appPathname()))} onClose={intro.close} onTurnOff={intro.turnOff} />}
        {/* Width cap on the content column only (the scrollbar stays at the
            viewport edge). Discover is the one storefront surface: uncapped,
            an ultrawide monitor stretches the lead card's 16:9 art and the
            copy's line length past comfortable reading. Utility pages stay
            full-width; a content shelf follows store convention instead. */}
        <div className="max-w-[1200px] mx-auto">
        {/* The Tabs root spans the rail and both panels, so they are one
            tablist. The notices and the trust modal sitting between them are
            ordinary children, not panel content. */}
        <Tabs
          value={tab}
          onValueChange={v => switchTab(v as DiscoverTab)}
          layoutId="discover-subtab"
        >
        {/* Sub-tabs: Featured is the storefront, Updates the pending-updates
            worklist. Radix carries the WAI-ARIA tabs contract (roving tabindex,
            arrow keys, aria-selected, and the trigger ⇄ panel linkage);
            TabsCount hides the count at zero, so no badge noise when
            everything is current. */}
        <div className={TABS_RAIL_ROW_CLASS}>
          {/* Replace the parent gutter for the tabs without moving the rule. */}
          <div className="-mx-4 pl-rail-offset-4 pr-rail-offset-4 md:-mx-6 md:pl-rail-offset-6 md:pr-rail-offset-6">
            <TabsList aria-label={i18nT('pages.discoverPage.title')}>
              <TabsTrigger value="featured">
                <span>{i18nT('pages.discoverPage.tab_featured')}</span>
              </TabsTrigger>
              <TabsTrigger
                value="updates"
                title={updatables.length > 0
                  ? i18nT('pages.discoverPage.updates_badge_label', { count: updatables.length })
                  : undefined}
              >
                <span>{i18nT('pages.discoverPage.tab_updates')}</span>
                <TabsCount value={updatables.length} />
              </TabsTrigger>
            </TabsList>
          </div>
        </div>
        {/* Notifications. No hand-off on the error notice: the SourcesPopover's
            form for a source shares this page — navigating away would discard
            what the user typed. An Update All notice that sends apps to their
            details (repository trust, chat-control consent) carries a button
            per app to the detail page; a trust app's button reruns the update
            there, which offers that trust. Only while that notice is the one
            shown. */}
        {displayError && (
          <ErrorNotice
            message={displayError}
            onDismiss={dismissError}
            className="mb-4 animate-rise"
            footer={handoffButtons(displayError)}
          />
        )}
        {/* No hand-off: the SourcesPopover's form for a source shares this
            page, and navigating away would discard what the user typed. */}
        {showFetchNotice && (
          <ErrorNotice
            message={fetchNotice}
            messageClassName="whitespace-pre-line"
            onDismiss={() => setDismissedFetchNotice(fetchNotice)}
            className="mb-4 animate-rise"
            testId="registry-fetch-notice"
            footer={fetchNoticeFooter && FetchNoticeFooter ? (
              <ErrorBoundary scope={`registry-fetch-notice-footer:${fetchNoticeFooter.id}`} fallback={null}>
                <FetchNoticeFooter failures={registryFetchFailures ?? []} />
              </ErrorBoundary>
            ) : undefined}
          />
        )}
        <StatusNotice
          message={updateNotice}
          tone="warn"
          onDismiss={() => setUpdateNotice('')}
          className="mb-4 animate-rise"
          testId="update-all-notice"
          footer={handoffButtons(updateNotice)}
        />
        {successMsg && (
          <div className="mb-4 bg-bg-elevated border rounded-lg p-3 flex items-center gap-3 animate-rise" style={{ borderColor: 'color-mix(in srgb, var(--ok) 45%, transparent)' }}>
            <span className="text-text text-sm flex-1">{successMsg}</span>
            {/* Set only by the install-from-path notice: that flow finishes on
                another page, so the notice carries the navigation instead of
                asking the user to hunt. Update successes resolve here and
                carry no link. */}
            {successLink && (
              <Link to="/apps/library" className="text-accent text-sm font-medium hover:underline shrink-0">
                {i18nT('nav.library')}
              </Link>
            )}
            <button aria-label={i18nT('pages.appsPage.dismiss_message')} className="text-muted hover:text-text text-sm" onClick={() => { setSuccessMsg(''); setSuccessLink(false) }}><X className="lucide-inline" /></button>
          </div>
        )}

        {/* Third-party execution-trust consent. Opened when an enable is
            refused with code `app_execution_denied`, instead of surfacing the
            raw backend string in the error card above. */}
        <TrustAppModal
          app={consentTarget}
          pending={trust.pending}
          failed={trust.failed}
          detail={trust.detail}
          detailCode={trust.detailCode}
          granted={trust.granted}
          onCancel={trust.cancel}
          onConfirm={trust.confirm}
        />

        <TabsContent value="updates">{
          /* Updates sub-page: the pending-updates worklist. This panel owns
             the tab's frame (loading, the all-current empty state); the row
             list and its Update All header render through UpdatesList, driven
             by the shared useAppUpdates instance above. Below it, once
             loaded and whatever the updates show, the apps with permissions
             waiting. The two lists hold different items, so no row moves
             between them: a row above is an update offer, gone once the update
             lands; a row below is an approval request, and an app can sit in
             both. */
          loading ? (
            <div className="text-center py-12 text-muted text-sm">{i18nT('pages.appsPage.loading_apps')}</div>
          ) : updatables.length === 0 ? (
            /* An empty list is only an all-clear when the data actually
               loaded: on a failed registry/apps fetch the count is UNKNOWN —
               a success checkmark there would visually assert "up to date"
               over a dismissed error notice, so the failed state wears the
               warning glyph and offers a refetch instead of an exit. The
               offline listing (`catalogUnavailable`) is the same case: it
               answers 200 without the catalog's rows, so the apps only the
               catalog lists are missing and the count is incomplete. A listing
               the operator held off the network (`catalogFetchSkipped`) is a
               choice, not a failed check, and keeps the all-clear. */
            registryError || appsError || (catalogUnavailable && !catalogFetchSkipped) ? (
              <EmptyState
                icon={<AlertTriangle size={36} />}
                title={i18nT('pages.discoverPage.updates_check_failed')}
                action={
                  registryError || appsError ? (
                    <button
                      type="button"
                      className="text-accent text-sm font-medium hover:underline bg-transparent border-none cursor-pointer"
                      onClick={announceAppsChanged}
                    >
                      {i18nT('pages.discoverPage.updates_retry')}
                    </button>
                  ) : (
                    // The offline listing takes the store refresh, not the
                    // refetch a failed read gets: the refresh drops the
                    // catalog's remembered failure first, or the retry would
                    // answer from that memory. It is a gateway write, so it
                    // carries the header refresh's offline gate.
                    <button
                      type="button"
                      className="text-accent text-sm font-medium hover:underline bg-transparent border-none cursor-pointer aria-disabled:opacity-30 aria-disabled:cursor-default"
                      {...offlineProps(connected, offlineVerb, i18nT('pages.discoverPage.updates_retry'), connecting)}
                      onClick={handleRefresh}
                      aria-disabled={refreshing || !connected || undefined}
                    >
                      {i18nT('pages.discoverPage.updates_retry')}
                    </button>
                  )
                }
              />
            ) : (
            <EmptyState
              icon={<CheckCircle2 size={36} />}
              title={i18nT('pages.discoverPage.updates_empty')}
              action={
                <button
                  type="button"
                  className="text-accent text-sm font-medium hover:underline bg-transparent border-none cursor-pointer"
                  onClick={() => switchTab('featured')}
                >
                  {i18nT('pages.discoverPage.updates_empty_back_to_featured')}
                </button>
              }
            />
            )
          ) : (
            <UpdatesList
              rows={updatables}
              updatingAll={updatingAll}
              updatePending={updatePending}
              connected={connected}
              connecting={connecting}
              onUpdate={runUpdate}
              onUpdateAll={updateAll}
            />
          )
        }{!loading && waitingApps.length > 0 && <PermissionsWaitingList rows={waitingApps} onOpen={openDetail} />}</TabsContent>
        <TabsContent value="featured">{
          /* An added store keeps the rail and its own sections up whatever
             the git catalog did: a failed or empty catalog read must not hide
             a store that loaded. */
          loading && marketSources.length === 0 ? (
          <>{storeReadNotice}<div className="text-center py-12 text-muted text-sm">{i18nT('pages.appsPage.loading_apps')}</div></>
        ) : browseApps.length === 0 && marketSources.length === 0 ? (
          <>{storeReadNotice}<EmptyState
            icon={<ShoppingBag size={36} />}
            title={i18nT('pages.appsPage.no_apps_available')}
            subtitle={i18nT('pages.appsPage.add_an_app_source_gear_icon_above_or_install_fro')}
          /></>
        ) : (
          <>
            {/* One render path, whatever fed it. `featuredSections` already
                resolved the choice between a published layout and the derived
                pick (a published layout replaces the derived one entirely:
                mixing a curator's cards with `featured`-flag picks would show
                the same app twice and give the curator no way to say "only
                these"). By here the source is invisible: each block renders
                the arrangement its FORM names -- `full` runs one card across
                the width with its art beside the copy; `row` lays its cards
                side by side, one column on a narrow viewport. */}
            {showEditorial && (
              <div className="flex flex-col gap-3.5 mb-6">
              {featuredSections.map((block, position) => (
                <div
                  key={`block:${position}`}
                  className={
                    block.form === 'row'
                      ? 'grid grid-cols-1 md:grid-cols-2 gap-3.5 items-start'
                      : ''
                  }
                >
                {block.items.map((section, idx) => (
                <ErrorBoundary
                  /* Keyed by block+item POSITION plus the item's FULL data
                     identity (cardDataKey: members, title, blurb, artwork).
                     The position prefix keeps two content-identical cards from
                     colliding -- the publish gate checks duplicate refs within
                     an item, not across them, and a colliding key lets React
                     reconcile one card against the other's fiber. The
                     cardDataKey suffix gives this boundary the same "any field
                     changed" remount contract as the other three sites, so a
                     corrected payload clears a latched fallback. */
                  key={`${position}:${idx}:${cardDataKey(section)}`}
                  scope={`apps:featured-section:${position}:${idx}:${section.type}`}
                  fallback={
                    <BrowseCardFallback
                      /* A collection is labeled by its theme; an `app` item
                         has no title by design, so its label is the app's
                         own name -- same line the old dedicated fallback
                         cards printed. */
                      label={editorialCopy(section).title || section.apps[0]?.displayName || section.apps[0]?.name}
                      message={i18nT('pages.appsPage.this_section_could_not_be_displayed')}
                      className="mb-6"
                    />
                  }
                >
                  <FeaturedSpotlight
                    type={section.type}
                    apps={section.apps}
                    sources={sources}
                    title={section.title}
                    blurb={section.blurb}
                    artwork={section.artwork}
                    /* Data-driven, not a render branch: a curated placement
                       draws editorial art or nothing (the lead app's own hero
                       may not fill the art band -- see FeaturedSpotlight's
                       `curated`); a derived placement may use the app's own
                       hero, since no curator chose art for it. */
                    curated={block.curated}
                    layout={block.form === 'full' ? 'side' : 'stacked'}
                    /* A row's collections fold their rows into a dialog: three
                       inline install rows per card made the row taller than
                       the lead above it, inverting the hierarchy. */
                    compact={block.form === 'row'}
                    /* The local second-chance art source: present only when
                       the lead app is installed, absent otherwise — which is
                       what keeps a non-installed lead's card on the plain
                       hide-to-gradient path. */
                    leadInstalled={installedByName.get(section.apps[0]?.name ?? '')}
                    busyName={
                      featuredBusyName(actionLoading, section.apps)
                    }
                    connected={connected}
                    connecting={connecting}
                    onGet={name => getApp(name)}
                    onEnable={name => enableApp(name)}
                    onOpenApp={(name, e) => openDetail(name, e)}
                  />
                </ErrorBoundary>
                ))}
                </div>
              ))}
              </div>
            )}

            <div className="flex items-baseline justify-between mt-2 mb-3">
              <h3 className="text-[17px] font-semibold text-text-strong">
                {category === 'all' ? i18nT('pages.appsPage.all_apps') : categoryLabel(category)}
              </h3>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-[224px_minmax(0,1fr)] gap-6 items-start">
              <div className="md:sticky md:top-2">
                <CategoryRail
                  categories={filteredCategories}
                  total={sourceBrowse.length + storeRows.length}
                  selected={category}
                  onSelect={setCategory}
                  installedOnly={installedOnly}
                  installedCount={installedBrowse.length + storeInstalledCount}
                  onSelectInstalledOnly={setInstalledOnly}
                  sources={railSources}
                  selectedSource={source}
                  onSelectSource={setSource}
                  onAddSource={() => setSourcesOpen(true)}
                />
              </div>
              <div className="min-w-0">
                {/* Kiro Space stores: their own blocks, keyed by store and ref.
                    Shown for All sources or their own source; a git source hides them. */}
                <MarketStoreSections query={query} source={source} category={category} installedOnly={installedOnly} />
                {!marketSelected && (<>
                <div className="flex items-center justify-between mb-3 text-[12.5px] text-muted">
                  <span role="status" aria-live="polite">{i18nT('pages.appsPage.app', { count: filteredBrowse.length })}</span>
                  {/* A `<label>` cannot wrap this any more: `SimpleSelect`
                      renders a button, and a button takes its accessible name
                      from its own content, not from an enclosing label. The
                      name is on `aria-label` instead. */}
                  <span className="flex items-center gap-1.5">
                    <span>{i18nT('pages.appsPage.sort')}</span>
                    <SimpleSelect
                      options={['recommended', 'name', 'category', 'updated']}
                      optionLabels={[i18nT('pages.appsPage.recommended'), i18nT('pages.appsPage.name'), i18nT('pages.appsPage.category'), i18nT('pages.appsPage.recently_updated')]}
                      value={sort}
                      onChange={v => setSort(v as SortKey)}
                      // The trigger hugs the picked label, so the list must not
                      // take its width: "Name" would clip "Recommended".
                      contentClassName="min-w-max"
                      aria-label={i18nT('pages.appsPage.sort_apps')}
                      style={{ flexShrink: 0 }}
                    />
                  </span>
                </div>
                {loading ? (
                  <div className="text-center py-12 text-muted text-sm">{i18nT('pages.appsPage.loading_apps')}</div>
                ) : filteredBrowse.length === 0 ? (
                  <EmptyState icon={<ShoppingBag size={32} />} title={i18nT('pages.appsPage.no_matching_apps')} subtitle={source !== null ? i18nT('appStoreSources.empty') : i18nT('pages.appsPage.try_a_different_search_or_category')} />
                ) : (
                  /* Two rows to a line on a desktop dashboard. A row is a
                     name, a provenance line and one control -- it never needed
                     1100px, and at one per line the list spent a whole screen
                     on four apps. `items-start` is not needed: every row is
                     the same height. */
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-x-3.5">
                  {filteredBrowse.map(app => (
                    <ErrorBoundary
                      /* Full-data key (cardDataKey): the boundary latches
                         its error state, so ANY corrected registry payload —
                         including a same-version metadata fix — must remount
                         it; a partial key would reuse the errored fiber and
                         leave the placeholder up after the data is fixed. */
                      key={cardDataKey(app)}
                      scope={`apps:app-list-row:${app.name}`}
                      fallback={
                        <BrowseCardFallback
                          label={app.displayName || app.name}
                          message={i18nT('pages.appsPage.this_app_could_not_be_displayed')}
                          className="mb-2"
                        />
                      }
                    >
                      <AppListRow
                        app={app}
                        sources={sources}
                        /* Update All lives on the Library page, so the old
                           `|| !!updatingAll` freeze no longer applies here. */
                        busy={actionLoading === `${app.name}:enable`}
                        connected={connected}
                        connecting={connecting}
                        onOpen={e => openDetail(app.name, e)}
                        onGet={() => getApp(app.name)}
                        onUpdate={() => updateApp(app.name)}
                        onEnable={() => enableApp(app.name)}
                      />
                    </ErrorBoundary>
                  ))}
                  </div>
                )}
                </>)}
              </div>
            </div>
          </>
        )}</TabsContent>
        </Tabs>
        </div>
      </div>
    </>
  )
}
