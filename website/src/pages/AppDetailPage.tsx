/**
 * AppDetailPage — unified detail view for both installed and registry apps.
 *
 * Route: /apps/detail/:name
 * Fetches from both /api/apps/{name} (installed) and /api/apps/registry (browse).
 * Shows full description, features, screenshots, tags, and action buttons.
 */
import { useEffect, useState, useCallback, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useParams, useNavigate, useLocation } from 'react-router-dom'
import { useRenderedLocationIsCurrent } from '../hooks/useRenderedLocationIsCurrent'
import {
  ArrowLeft, Download, Check, Loader2, Power, PowerOff,
  Trash2, RefreshCw, ArrowUp, Monitor, Copy, Terminal, Star, ShieldAlert, MoreHorizontal,
} from 'lucide-react'
import { connectionCallGrantsShown, connectionCallLabel } from '../components/appstore/connectionCallLabel'
import {
  DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem,
} from '../components/ui/dropdown-menu'
import { needsDesktopApp } from '../lib/electron'
import { api } from '../api/client'
import { isNotFoundError } from '../api/apiError'
import { PageHeader, Card, Badge, Btn } from '../components/ui'
import { uiLocation } from '../uiLocations/uiLocation'
import AppIcon from '../components/AppIcon'
import TrustAppModal, {
  APP_EXECUTION_DENIED, DESKTOP_BUILD_STEP_UNSUPPORTED, isSessionApprovalConsentRequiredError,
  callsChannelApprove, callsHostsAttach, hasOneSegmentWildcard, isTrustDeniedError, listedGrantsConsent, localOnlyTrustRepository, SESSION_APPROVAL_CONSENT_REQUIRED, useTrustGate,
} from '../components/appstore/TrustAppModal'
import { isMarketSourced, isRegistrySourced } from '../components/appstore/types'
import { desktopRequestOf } from '../components/appstore/desktopRequest'
import AddedPermissions from '../components/appstore/AddedPermissions'
import { addedBy, updateAskOf, withUpdateAsk, type UpdateAsk } from '../components/appstore/updateAsk'
import { REGISTRY_STALE_MS, registryQueryFn } from './apps/useAppsData'
import AppSource from '../components/appstore/AppSource'
import { consentTierFor } from '../components/appstore/registryTier'
import { appActionNotice, backendRefusedNotice, botChatStopFailedSlugs, splitApprovalHeld } from '../components/appstore/backendRefused'
import { botStopAppState, carryState, stopResultOf, useBotChatStop } from '../components/appstore/useBotChatStop'
import { recordEvent } from '../rum'
import { useTheme } from '../hooks/useTheme'
import { useActionsInFlight } from '../hooks/useActionsInFlight'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import ErrorNotice from '../components/ErrorNotice'
import StatusNotice from '../components/StatusNotice'
import OwnerOnly from '../components/OwnerOnly'
import { useConfirm } from '../components/ConfirmDialog'
import { findReport, recordError } from '../utils/errorReport'
import { copyCode } from '../utils/clipboard'
import AppStoreDialog from '../components/appstore/AppStoreDialog'

import { i18nT } from '../i18n/t'
import LinkOpenChoices from '../linkOpen/LinkOpenChoices'
import { appDisplayName } from '../components/appstore/appManifest'
import { isBuiltinServerRow, mergeBuiltinRow } from '../components/appstore/mergeBuiltinRow'
import { installedArt, installedArtList, installedArtListAligned, installedIcon, installedPageIcon } from '../components/appstore/useHeroArt'
import { fmtCompact, fmtList } from '../i18n/format'
import { HeroBanner, ScreenshotGallery } from './AppDetailPageArt'
import { messageActionGrantLabel } from '../messageActions/messageActionRegistry'
import AppDetailAdoptionNotice from './AppDetailAdoptionNotice'
import { StagedConnectionTools, useConnectionToolPicks } from './AppDetailConnectionTools'
import AppDetailContent, { AppDetailInstallLog, useAppDetailContentState } from './AppDetailContent'
import AppDetailPageLocalOnlyNotice from './AppDetailPageLocalOnlyNotice'
import { useGitMissingRefusal } from './AppDetailPageGitMissingNotice'
import AppDetailPageMcpServers from './AppDetailPageMcpServers'
import { openLocalSourceSwitch } from './appDetailPageLocalSwitch'
import { StagedBotScopes } from './AppDetailBotGrants'
import AppDetailServerDown from './AppDetailServerDown'
import AppDetailStartup from './AppDetailStartup'
import { selectionActionGrantLabel } from '../selectionActions/selectionActionRegistry'
import type { AppInfo, NormalizedRegistryEntry, RegistryEntry } from './appDetailPageTypes'
import { actionGrant } from '../composerActions/composerActionRegistry'
import { managerLabel, originLabel } from './appDetailPageLabels'
import { OwnerActionList } from '../components/appstore/OwnerActionList'
import { useAppBotMemory } from './AppDetailBotMemory'
import { AgentToolsStaged, crewApiScopeLine, runsToolsUnasked, GrantsReconsentUndo, StagedBrowserRecipes, BrowserVerbsStaged, StagedCodeList, DesktopCapabilitiesStaged, HostDataStaged, HostsStaged, hostDataLabels, UserSessionReachStaged, WorkerAutoApproveStaged, MembersStaged, UnattendedStaged, SlackStaged, PodsStaged, PullRequestsStaged, WebhookConnectionsStaged, browserVerbLine } from './AppDetailGrantBoxes'
import { ApprovalsUnreadable, CrewApiWaiting, OwnBotsUnreadableHint, confirmOwnBots } from './AppDetailOwnBotNames'
import { agentToolEntries, trustGrants } from '../components/appstore/trustGrants'
import { recipeLine } from '../components/appstore/browserRecipes'
import { OWN_BOTS_PREFIX, hasAnyApproval } from '../components/appstore/stagedGrants'
import { PODS_GRANT_ENTRIES, hasApprovalBanner, stagedBotScopes, stagedGrantsOf } from './appDetailPageStagedGrants'
// The page's parts live in sibling owners that never import this module:
// `AppDetailPageArt.tsx` (the hero banner and the screenshot gallery, each with
// its local-art second chance), `appDetailPageTypes.ts` (the page's view
// model), `appDetailPageLabels.ts` (the origin and lifecycle words) and
// `appDetailPageStagedGrants.ts` (what the approved set holds back).
// Callers import the two art components from this module.
export { HeroBanner, ScreenshotGallery }

export default function AppDetailPage() {
  const { name } = useParams<{ name: string }>()
  const [app, setApp] = useState<AppInfo | null>(null)
  const queryClient = useQueryClient()
  const { data: registriesData, error: registriesError } = useQuery({
    queryKey: ['registries'],
    queryFn: () => api.listRegistries(),
    enabled: !!app?._registry && app.origin !== 'local',
  })
  const sourceNames = [...(registriesData?.pinned || []), ...(registriesData?.registries || [])]
    .map(r => ({ name: r.name || r.repo, label: r.label || r.name || r.repo, review: r.review, trust: r.trust }))
  const navigate = useNavigate()
  const location = useLocation()
  const { theme: resolvedMode } = useTheme()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  /** Success for an in-place sync: a same-version re-copy changes nothing visible. */
  const [successMsg, setSuccessMsg] = useState('')
  /** The action landed but the host refused the app's backend (`backend_refused`). */
  const [backendRefusedMsg, setBackendRefusedMsg] = useState('')
  /** A sidebar request skipped while an action ran here. Nothing failed, and the
   *  running action keeps the error slot for its own result. */
  const [railBusyMsg, setRailBusyMsg] = useState('')
  const botStop = useBotChatStop(setError, null, name => (app?.name === name ? botStopAppState(app) : undefined))
  // A fresh install and a widening update set this same flag, so the copy must hold for both.
  const reconsentMsg = app?.sessionApprovalConsentPending
    ? i18nT('pages.appDetailPage.session_approval_reconsent_notice', { name: appDisplayName(app) })
    : ''
  const {
    stagedApi, stagedEvents, stagedLinkHosts, stagedLinkPatterns, stagedFullUrl,
    stagedMessageActions, declaredMessageActions, stagedOpenHosts, stagedOpenFullUrl,
    stagedComposerActions, stagedSelection, declaredSelectionActions, stagedWorkerAutoApprove, stagedMembers, stagedUnattended, stagedSlack, stagedPods, stagedPullRequests, stagedHosts, stagedWebhookConnections,
    onlyOwnBots, firstBesideOwnBots, stagedUserSessionReach, stagedDesktopCapabilities, stagedFrameSources, stagedBrowserSites, stagedKiroOperations, stagedConnectionCalls, stagedHarnessRequirements, stagedGithubCli, stagedCrewApi, stagedAwsCli, stagedWorkflows, stagedHostData, stagedBrowserRecipes, stagedBrowser, stagedAgentTools, stagedOwnerActions, firstKiroApproval: firstKiroOnly, firstApproval, onlyConnectionCalls,
  } = stagedGrantsOf(app)
  // What a staged bots:chat line says of memory follows the Bot memory the grant takes.
  const stagedBotsChat = !!app?.installed && stagedCrewApi.includes('bots:chat')
  const stagedMemory = useAppBotMemory(app?.name || '', stagedBotsChat)
  const stagedMemoryWrites = stagedMemory.data?.memory === 'read_write'
  // Until the setting is read, the staged bots:chat line cannot say what it grants.
  const stagedMemoryUnknown = stagedBotsChat && !stagedMemory.data
  // Any stored approval, of any family, ends the one-button shortcut for a lone tool.
  const holdsApproval = Object.values(app?.approvedGrants ?? {}).some(entries => !!entries?.length)
  const toolPicks = useConnectionToolPicks(app?.name || '', app?.connectionCallsGrant, stagedConnectionCalls, onlyConnectionCalls, holdsApproval)
  // Bot scopes the owner has not approved wait the same way (the Bot card is `AppDetailBotGrants.tsx`).
  const stagedBots = stagedBotScopes(app)
  // The banner test. The Library tile and the sidebar marks add an unread approval to it.
  const hasStagedGrants = !!app && hasApprovalBanner(app)
  const firstKiroApproval = firstKiroOnly && stagedBots.length === 0
  const reconsentInGrantsBox = !!reconsentMsg && !!app?.installed && !app.enabled && hasStagedGrants
  // Shown where the notice was once the owner approves, so the moment is confirmed.
  const [grantsApprovedMsg, setGrantsApprovedMsg] = useState('')
  // An approval that is stored and takes effect once the app is turned off and on.
  const [approvalHeldMsg, setApprovalHeldMsg] = useState('')
  const clearError = useCallback(() => {
    setError('')
  }, [])
  // Each button's spinner reads its own action; `actionBusy` locks every action
  // button while ANY action runs, since they all change the same app.
  const { startAction, finishAction, isActionRunning, actionBusy } = useActionsInFlight()
  const [installLog, setInstallLog] = useState('')
  const [showInstallLog, setShowInstallLog] = useState(false)
  const [installDone, setInstallDone] = useState(false)
  /**
   * Dismiss for the permanent desktop refusal's banner: one event, one control.
   * The refusal renders the banner AND the install-log panel whose header states
   * the same outcome, so clearing the banner alone would leave "Install failed"
   * on screen beside a re-enabled Install -- or, once `error` is empty, flip the
   * panel's header to "Install complete" over a log that ends in a refusal.
   * Dropping the panel with the banner leaves the page as it was before the
   * attempt, which is what a retry starts from.
   */
  const dismissRefusal = useCallback(() => {
    setError('')
    setShowInstallLog(false)
  }, [])
  const installLogRef = useRef<HTMLPreElement>(null)
  const installAbortRef = useRef<AbortController | null>(null)
  /**
   * The last install failure as reported: its message, for the trust retry to
   * throw, and the machine `code` the stream's `done` payload carried beside it.
   *
   * A REF, not state: the retry closure reads it immediately after `runInstall()`
   * returns, and a state update is not visible in that same tick. The message is
   * the string `reportInstallFailure` journaled, so the consent modal's
   * `ErrorNotice` recovers the endpoint and the install log tail from the same
   * key it renders; the code rides on the thrown error so the modal can tell a
   * permanent refusal from a failure worth retrying.
   */
  const installFailureRef = useRef<{ message: string; code: string }>({ message: '', code: '' })
  /** What a trust refusal says the update adds too, so one window asks for both. */
  const trustAddsRef = useRef<UpdateAsk | undefined>(undefined)
  /** An `app_trust_local_only` refusal's repository, offered while its message is the error. */
  const [localSwitch, setLocalSwitch] = useState<{ message: string; repository: string } | null>(null)
  const gitMissing = useGitMissingRefusal()
  const [clientInstall, setClientInstall] = useState<{ shell?: string; postInstall?: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [serverHostname, setServerHostname] = useState('')
  const [showUninstallConfirm, setShowUninstallConfirm] = useState(false)
  const [keepData, setKeepData] = useState(true)
  // The disabled self-managed app's overflow menu opens the uninstall confirm
  // from a menu item: defer the open past the menu's close, skip its trigger
  // restore, and have the dialog return focus to the trigger itself.
  const overflowMenu = useMenuOpensDialog()
  const overflowTriggerRef = useRef<HTMLButtonElement | null>(null)
  const uninstallOpenerRef = useRef<HTMLElement | null>(null)
  const contentState = useAppDetailContentState(app)

  /** Journal an install failure WITH the tail of its log, then show it.
   *
   *  The streaming install bypasses the `api.*` journal hook, so without this the
   *  agent hand-off on the failure notice would carry only the one-line message.
   *  The log is read from the rendered <pre> (the accumulated state, not a stale
   *  closure); `recordError` redacts and caps it. The message string is the
   *  journal key, so it must be exactly what `setError` shows. `code` is the
   *  `done` payload's machine code, when it carried one, journaled so a client
   *  can act on the failure instead of matching its prose. */
  const reportInstallFailure = useCallback((message: string, source: 'api' | 'system', code = '') => {
    recordError({
      source,
      message,
      code: code || undefined,
      endpoint: '/api/apps/registry/install-stream',
      detail: installLogRef.current?.textContent || undefined,
    })
    installFailureRef.current = { message, code }
    setError(message)
  }, [])

  // Abort in-flight streaming install on unmount
  useEffect(() => () => { installAbortRef.current?.abort() }, [])
  // A failed Retry refocuses the new Retry if focus fell to <body>; only the load Retry starts claims the press.
  const retryRef = useRef<HTMLButtonElement>(null)
  const retryPressed = useRef(false)
  const [refocusRetry, setRefocusRetry] = useState(false)
  useEffect(() => { if (!refocusRetry) return; setRefocusRetry(false); if (!document.activeElement || document.activeElement === document.body) retryRef.current?.focus() }, [refocusRetry])

  /**
   * Resolve the page's record. The three reads are independent, so they run at
   * the same time: the installed record, the registry listing (richer metadata
   * such as screenshots and highlights) and the server hostname for the client
   * install template.
   *
   * `shareListing` reads the listing through the `['registry']` query the app
   * shell observes, so the first render shares the request the shell already
   * has in flight, or its fresh answer, instead of building the whole listing a
   * second time. Every other caller (a reload after an action, Retry) asks the
   * server again, because the rows carry server-stamped install state that the
   * action just changed.
   */
  const load = useCallback(async ({ shareListing = false, keepView = false }: { shareListing?: boolean; keepView?: boolean } = {}) => {
    if (!name) return
    const fromRetry = retryPressed.current; retryPressed.current = false; let failed = false
    // `keepView` refreshes in place: the loader would unmount the pressed button.
    if (!keepView) {
      setLoading(true)
      // Drop the previous record before resolving the new name: a genuine miss
      // sets nothing below, and without this an in-session navigation from a
      // loaded app to a non-existent one would keep rendering the old app under
      // the new URL instead of the not-found page.
      setApp(null)
    }
    clearError()
    try {
      const [installedRead, registryRead, systemRead] = await Promise.allSettled([
        api.getApp(name),
        shareListing
          ? queryClient.fetchQuery({
              queryKey: ['registry'],
              queryFn: registryQueryFn,
              staleTime: REGISTRY_STALE_MS,
            })
          : registryQueryFn(),
        api.system(),
      ])
      // Only a 404 means "not installed"; any other rejection is a load failure
      // and must not be shown as "not found".
      let installed: Awaited<ReturnType<typeof api.getApp>> | null = null
      if (installedRead.status === 'fulfilled') installed = installedRead.value
      else if (!isNotFoundError(installedRead.reason)) throw installedRead.reason
      // A registry failure is held rather than swallowed: an INSTALLED app can
      // still render from its manifest, but the reader is told the catalog was
      // not reachable; an app that is not installed cannot be resolved without it.
      //
      // `registryQueryFn` normalizes the rows with the same `normalizeRegistryApp`
      // the browse list uses, so every branch below reads coerced display fields
      // and a sanitized star count. The RAW rows ride beside them for one reader
      // only: `mergeBuiltinRow` is row-first, and normalize fills a missing
      // `displayName` with the slug, which would then beat the manifest's own
      // name. The merge already accepts a loose row and fills its own gaps, so it
      // is handed the row as the server sent it.
      let rawRegistryList: RegistryEntry[] = []
      let registryList: NormalizedRegistryEntry[] = []
      let sideFailure: unknown = null
      let listing = registryRead.status === 'fulfilled' ? registryRead.value : null
      if (registryRead.status === 'rejected') sideFailure = registryRead.reason
      // A shared listing can be up to REGISTRY_STALE_MS old, and its `installed`
      // stamp is server state. When it says installed but the fresh installed
      // read just answered 404 (the app was removed, by the CLI for example),
      // ask the server again instead of rendering a removed app as installed.
      // The fresh row still says installed for an app the server detects
      // outside the app manager (`detectInstalled`).
      if (shareListing && !installed && listing?.apps.some((r) => r.name === name && r.installed)) {
        try {
          listing = await queryClient.fetchQuery({
            queryKey: ['registry'],
            queryFn: registryQueryFn,
            staleTime: 0,
          })
        } catch (e: unknown) {
          listing = null
          sideFailure = e
        }
      }
      if (listing) {
        rawRegistryList = listing.rawApps as RegistryEntry[]
        registryList = listing.apps as NormalizedRegistryEntry[]
      }
      if (systemRead.status === 'fulfilled') {
        if (systemRead.value.hostname) setServerHostname(systemRead.value.hostname)
      } else {
        sideFailure ??= systemRead.reason
      }
      const registryEntry = registryList.find((r) => r.name === name)
      const rawRegistryEntry = rawRegistryList.find((r) => r.name === name)

      if (installed) {
        const m = installed.manifest || {}
        // A built-in the registry response carries goes through the SAME merge
        // the browse list uses. Spelled separately, the two chains disagreed:
        // this page preferred the manifest (`m.author || registryEntry?.author`)
        // while the list preferred the row, so one app could read
        // "Kiro Crew · Developer Tools" in the list and "kirocrew · Productivity"
        // one click later. The catalog is the store's inventory on both surfaces
        // or on neither.
        if (rawRegistryEntry && registryEntry && isBuiltinServerRow(registryEntry)) {
          setApp({
            ...mergeBuiltinRow(rawRegistryEntry, { ...m, version: installed.version }),
            name: installed.name,
            installed: true,
            installedVersion: installed.version,
            enabled: installed.enabled,
            sessionApprovalConsentPending: installed.sessionApprovalConsentPending,
            adoption: installed.adoption,
            approvedGrants: installed.approvedGrants,
            linkPreviewGrant: installed.linkPreviewGrant,
            messageActionGrant: installed.messageActionGrant,
            linkOpenGrant: installed.linkOpenGrant,
            composerActionGrant: installed.composerActionGrant,
            selectionActionGrant: installed.selectionActionGrant,
            workerAutoApproveGrant: installed.workerAutoApproveGrant, membersGrant: installed.membersGrant, unattendedGrant: installed.unattendedGrant, slackGrant: installed.slackGrant, podsGrant: installed.podsGrant, pullRequestsGrant: installed.pullRequestsGrant, hostsGrant: installed.hostsGrant, webhookConnectionsGrant: installed.webhookConnectionsGrant,
            userSessionReachGrant: installed.userSessionReachGrant,
            desktopCapabilitiesGrant: installed.desktopCapabilitiesGrant,
            frameSourcesGrant: installed.frameSourcesGrant,
            browserSitesGrant: installed.browserSitesGrant,
            kiroOperationsGrant: installed.kiroOperationsGrant, connectionCallsGrant: installed.connectionCallsGrant, harnessRequirementsGrant: installed.harnessRequirementsGrant, agentToolsGrant: installed.agentToolsGrant, ownerActionsGrant: installed.ownerActionsGrant, githubCliGrant: installed.githubCliGrant, crewApiGrant: installed.crewApiGrant, awsCliGrant: installed.awsCliGrant, workflowsGrant: installed.workflowsGrant, hostDataGrant: installed.hostDataGrant,
            browserRecipesGrant: installed.browserRecipesGrant,
            browserGrant: installed.browserGrant,
            managed: installed.managed,
            source: installed.source,
            installedAt: installed.installedAt,
            origin: installed.origin,
            resources: installed.resources,
            lifecycle: installed.lifecycle,
            updateAvailable: registryEntry.updateAvailable || false,
            // Built-ins never carry a star count (they have no repository of
            // their own) — enforce the invariant here rather than trusting the
            // spread above, since mergeBuiltinRow copies the raw server row.
            stargazersCount: undefined,
            manifest: m,
          })
        } else {
          // A non-built-in installed app may have no registry row carrying art
          // at all — a local-directory install has none, and a row built from a
          // cached manifest older than the release that added the art carries
          // those fields empty. The manifest on disk still has the paths, and
          // since the app IS installed those paths resolve against its own
          // install directory through `installedArt` — no repo identifier, no
          // clone, no network.
          setApp({
            name: installed.name,
            displayName: installed.displayName || m.displayName || installed.name,
            description: m.description || '',
            // The installed record wins, and the registry row is the LAST
            // resort. Version is the one field where the catalog does not get
            // to speak for the machine: the row is fetched from the network and
            // cached, so it can name an older version than the clone installed
            // here — a repo publishing 0.1.0 while this machine runs 0.2.0. The
            // built-in branch above resolves it the same way
            // (`mergeBuiltinRow(registryEntry, { ...m, version: installed.version })`,
            // whose contract names version as its one reversed field), so both
            // branches agree rather than disagreeing the way the comment there
            // records for `author`.
            version: installed.version || m.version || registryEntry?.version || '0.0.0',
            author: m.author || registryEntry?.author || '',
            _registry: registryEntry?._registry,
            provenance: registryEntry?.provenance,
            catalogListed: !!registryEntry,
            icon: registryEntry?.icon || m.ui?.pages?.[0]?.icon || '',
            // `iconPath` is preferred over a manifest-declared `iconUrl` for the
            // same reason the backend honours only `iconPath`: a repo-relative
            // path stays on our own proxy, which enforces the extension
            // allowlist and the trusted-repo gate. The `iconUrl` fallback goes
            // through the same resolver rather than straight to `<img>`, so a
            // manifest naming an external host is refused on this surface too.
            iconUrl: registryEntry?.iconUrl
              || installedIcon(m.iconPath, m.iconUrl, installed.name) || installedPageIcon(m.ui?.pages?.[0]?.iconUrl, installed.name) || '',
            iconUrlDark: registryEntry?.iconUrlDark
              || installedIcon(m.iconPathDark, m.iconUrlDark, installed.name) || '',
            // The app IS installed on this branch, so its icon bytes are on
            // local disk: carry that route as a LOAD-failure fallback for
            // AppIcon. Deliberately not a precedence change — the registry's
            // immutable content-addressed asset above stays the primary `src`
            // and keeps its cache-forever win (#6804 rejects a flip); the local
            // candidate is consulted only when that src errors (offline,
            // captive portal, blocked host). When the local candidate itself
            // won the precedence above, AppIcon skips the identical URL.
            iconUrlFallback: installedIcon(m.iconPath, m.iconUrl, installed.name) || '',
            iconUrlFallbackDark: installedIcon(m.iconPathDark, m.iconUrlDark, installed.name) || '',
            tags: m.tags || registryEntry?.tags || [],
            highlights: m.highlights || registryEntry?.highlights || [],
            useCases: m.useCases || registryEntry?.useCases || [],
            configuration: m.configuration || registryEntry?.configuration || [],
            links: m.links || registryEntry?.links,
            // `||` would be wrong for the list fields: an empty array is truthy,
            // so a declared-but-unresolvable list would short-circuit the
            // blob-proxy fallback instead of falling through to it.
            screenshots: registryEntry?.screenshots
              || installedArtList(m.screenshots, installed.name),
            screenshotsDark: registryEntry?.screenshotsDark
              || installedArtList(m.screenshotsDark, installed.name),
            heroImage: registryEntry?.heroImage || installedArt(m.heroImage, installed.name),
            heroImageDark: registryEntry?.heroImageDark
              || installedArt(m.heroImageDark, installed.name),
            heroImageDetail: registryEntry?.heroImageDetail
              || installedArt(m.heroImageDetail, installed.name),
            heroImageDetailDark: registryEntry?.heroImageDetailDark
              || installedArt(m.heroImageDetailDark, installed.name),
            // The app IS installed on this branch, so its hero/screenshot
            // bytes are on local disk: carry those routes as LOAD-failure
            // fallbacks, the same shape as the icon pair above. Deliberately
            // not a precedence change — the registry assets stay the primary
            // `src` (#6804 rejects a flip); these are consulted only when a
            // primary errors (offline, captive portal, blocked host) (#6864).
            heroImageFallback: installedArt(m.heroImage, installed.name),
            heroImageDarkFallback: installedArt(m.heroImageDark, installed.name),
            heroImageDetailFallback: installedArt(m.heroImageDetail, installed.name),
            heroImageDetailDarkFallback: installedArt(m.heroImageDetailDark, installed.name),
            // The screenshot fallbacks pair with their primaries BY INDEX, so
            // they use the aligned resolver (refused entries stay as ''
            // placeholders) — the filtered list would shift every entry after
            // a refusal and pair a thumbnail with its neighbour's art. Set
            // only when the registry supplied the primary list: when the
            // local list won the precedence above, the primary already IS the
            // local route (filtered, so aligned indices would not match), and
            // retrying an identical URL is a guaranteed second failure.
            screenshotsFallback: registryEntry?.screenshots
              ? installedArtListAligned(m.screenshots, installed.name)
              : undefined,
            screenshotsDarkFallback: registryEntry?.screenshotsDark
              ? installedArtListAligned(m.screenshotsDark, installed.name)
              : undefined,
            // Left as the row's own value: this field also names the repo in the
            // trust-consent prompt and the details list, and widening those to a
            // fallback identifier is a separate decision from resolving art.
            repo: registryEntry?.repo || '',
            trustRepository: installed.trustRepository,
            stargazersCount: registryEntry?.stargazersCount,
            installed: true,
            installedVersion: installed.version,
            enabled: installed.enabled,
            sessionApprovalConsentPending: installed.sessionApprovalConsentPending,
            adoption: installed.adoption,
            approvedGrants: installed.approvedGrants,
            linkPreviewGrant: installed.linkPreviewGrant,
            messageActionGrant: installed.messageActionGrant,
            linkOpenGrant: installed.linkOpenGrant,
            composerActionGrant: installed.composerActionGrant,
            selectionActionGrant: installed.selectionActionGrant,
            workerAutoApproveGrant: installed.workerAutoApproveGrant, membersGrant: installed.membersGrant, unattendedGrant: installed.unattendedGrant, slackGrant: installed.slackGrant, podsGrant: installed.podsGrant, pullRequestsGrant: installed.pullRequestsGrant, hostsGrant: installed.hostsGrant, webhookConnectionsGrant: installed.webhookConnectionsGrant,
            userSessionReachGrant: installed.userSessionReachGrant,
            desktopCapabilitiesGrant: installed.desktopCapabilitiesGrant,
            frameSourcesGrant: installed.frameSourcesGrant,
            browserSitesGrant: installed.browserSitesGrant,
            kiroOperationsGrant: installed.kiroOperationsGrant, connectionCallsGrant: installed.connectionCallsGrant, harnessRequirementsGrant: installed.harnessRequirementsGrant, agentToolsGrant: installed.agentToolsGrant, ownerActionsGrant: installed.ownerActionsGrant, githubCliGrant: installed.githubCliGrant, crewApiGrant: installed.crewApiGrant, awsCliGrant: installed.awsCliGrant, workflowsGrant: installed.workflowsGrant, hostDataGrant: installed.hostDataGrant,
            browserRecipesGrant: installed.browserRecipesGrant,
            browserGrant: installed.browserGrant,
            managed: installed.managed,
            source: installed.source,
            installedAt: installed.installedAt,
            origin: installed.origin,
            resources: installed.resources,
            lifecycle: installed.lifecycle,
            updateAvailable: registryEntry?.updateAvailable || false,
            manifest: m,
          })
        }
      } else if (registryEntry) {
        setApp({
          // Already normalized at the fetch site: display fields are strings
          // with their fallbacks filled and the star count is sanitized.
          ...registryEntry,
          // Preserve install status from registry (set by detectInstalled)
          installed: registryEntry.installed ?? false,
          platform: registryEntry.platform,
        })
      } else if (sideFailure) {
        // Neither installed nor in the catalog — but the catalog read FAILED, so
        // this is a load failure, not a missing app.
        throw sideFailure
      } else {
        // A real not-found (null app, no error) shows the "doesn't exist" page;
        // a `keepView` refresh still holds the old record, so drop it here.
        setApp(null)
      }
      if (sideFailure) setError(sideFailure instanceof Error ? sideFailure.message : String(sideFailure))
    } catch (e: unknown) {
      failed = true; setError(e instanceof Error ? e.message : i18nT('pages.appDetailPage.failed_to_load_app'))
    } finally {
      setLoading(false); if (fromRetry && failed) setRefocusRetry(true)
    }
  }, [name, clearError, queryClient])

  useEffect(() => { void load({ shareListing: true }) }, [load])

  // Auto-trigger install/update after an IN-APP action navigated here.
  //
  // The trigger is router state (``location.state.autoAction``) and ONLY that:
  // a query param is attacker-reachable — a cross-site page can navigate an
  // authenticated browser to a detail URL and the Lax session cookie rides
  // along, so any URL-driven trigger (install OR update, since update installs
  // an absent app) would run third-party setup code with gateway privileges
  // without user intent. Router state can only be produced by an in-app
  // navigate() call, so it cannot be forged from outside the app.
  // One run per history entry, so a sidebar Update reaches a page already open
  // for its app. While an action runs here, the request runs nothing and says why.
  // Only the newest history entry runs it: a replace built from an older render's
  // location would overwrite a navigation that has not rendered yet.
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()
  const autoActionTakenFor = useRef<string | null>(null)
  useEffect(() => {
    if (!app || autoActionTakenFor.current === location.key || !renderedLocationIsCurrent()) return
    const stateAction = (location.state as { autoAction?: string } | null)?.autoAction
    if (stateAction !== 'install' && stateAction !== 'update') return
    if (stateAction === 'install' && app.installed) return
    autoActionTakenFor.current = location.key
    // Clear the state so a refresh or Back/Forward doesn't re-fire it.
    navigate(`${location.pathname}${location.search}`, { replace: true, state: null })
    if (actionBusy) { setRailBusyMsg(i18nT('pages.libraryPage.rail_busy_notice', { name: appDisplayName(app) })); return }
    // A directory install with no registry update pending is this page's Sync (a
    // re-copy). Everything else runs the streaming registry install, as Update does.
    if (stateAction === 'update' && isMarketSourced(app)) return
    if (stateAction === 'update' && app.installed && !isRegistrySourced(app) && !app.updateAvailable) {
      handleAction('update')
      return
    }
    handleInstall()
  }, [app, location, renderedLocationIsCurrent]) // eslint-disable-line react-hooks/exhaustive-deps

  /**
   * The registry install itself. Resolves `'trust-required'` when the gateway
   * refused it for missing execution trust instead of failing it, so the CALLER
   * owns the consent modal — which is what lets this same function BE the retry
   * the modal re-runs once the grant lands.
   *
   * `'failed'` is reported separately from `'done'` for every unsuccessful
   * install. The distinction is load-bearing rather than cosmetic: when this
   * function runs AS the trust retry, the modal rolls its fresh grant back only if
   * the retry rejects, and collapsing an ordinary `{ok:false}` failure into
   * `'done'` therefore left a grant standing over a name no app occupies — a
   * consent bypass for whatever gets installed under that name next.
   */
  const runInstall = async (agentToolsConsent?: string[], grantsConsent?: Record<string, string[]>, permissionsConsent?: string): Promise<'done' | 'trust-required' | 'failed' | 'aborted' | 'declined'> => {
    if (!app) return 'done'
    startAction('install')
    setRailBusyMsg('')
    setInstallLog('')
    setInstallDone(false)
    setShowInstallLog(true)
    clearError()
    // Drop the previous attempt's reason: a retry that fails for a new cause (or
    // is aborted, which has none) must never show the first attempt's.
    installFailureRef.current = { message: '', code: '' }
    setLocalSwitch(null)
    setBackendRefusedMsg('')
    setClientInstall(null)
    trustAddsRef.current = undefined
    let asks: UpdateAsk | null = null
    installAbortRef.current?.abort()
    const controller = new AbortController()
    installAbortRef.current = controller
    try {
      const result = await api.installFromRegistryStream(
        app.name,
        (line) => {
          setInstallLog(prev => prev + (prev ? '\n' : '') + line)
          // Auto-scroll to bottom
          requestAnimationFrame(() => {
            if (installLogRef.current) {
              installLogRef.current.scrollTop = installLogRef.current.scrollHeight
            }
          })
        },
        controller.signal, agentToolsConsent, grantsConsent, ...(permissionsConsent ? [permissionsConsent] : []),
      )
      // Server says this app needs client-side installation
      //
      // Deliberately `'done'` and NOT a non-terminal outcome, unlike the abort and
      // failure paths below. Nothing is on disk yet, so the rollback probe would
      // 404 and withdraw the grant — but the grant is exactly what the user just
      // consented to so they can complete the client-side install being shown to
      // them. Withdrawing it here would break the flow it was granted for. The
      // residual window (user consents, then abandons the client install, leaving
      // a grant with no owner) is real but is a product question about that flow,
      // not a defect in this one: revoking is available in Settings, and the
      // uninstall path refuses to leave the grant behind if they finish later.
      if (result.needsClientInstall) {
        setClientInstall(result.clientInstall || app.platform?.clientInstall || {})
        setShowInstallLog(false)
        finishAction('install')
        return 'done'
      }
      // A refused install is a consent prompt, not an error. The gate runs
      // BEFORE the clone, so nothing landed on disk and the log holds nothing
      // the user needs to read — drop the log panel and hand the refusal back.
      // The stream RESOLVES this refusal (SSE `done` carries the code), so it is
      // checked on the result, not only in the catch below.
      if (isTrustDeniedError(result)) {
        trustAddsRef.current = addedBy(result) ?? undefined
        setShowInstallLog(false)
        return 'trust-required'
      }
      asks = updateAskOf(result)
      if (asks) setShowInstallLog(false)
      else setInstallDone(true)
      if (asks) { /* Asked below, once this attempt has ended. */ } else if (result.ok) {
        recordEvent('app_install', { app: app.name, source: 'registry', version: app.version })
        // Over an installed app this is its registry Update, which answers the
        // update's warnings (a cron entry it could not schedule) as Sync does.
        setBackendRefusedMsg(app.installed
          ? appActionNotice(appDisplayName(app), result, 'update')
          : backendRefusedNotice(appDisplayName(app), result))
        // Refresh in place: the loader would unmount the install log being read.
        await load({ keepView: true })
        window.dispatchEvent(new Event('mc:apps-changed'))
      } else {
        const message = result.error || i18nT('pages.appDetailPage.install_failed')
        reportInstallFailure(message, 'system', result.code || '')
        if (gitMissing.capture(result)) setShowInstallLog(false) // Refused before any fetch: nothing to read.
        const repository = localOnlyTrustRepository(result)
        if (repository) {
          // Refused before the clone: the log is empty and the banner's button is the way on.
          setShowInstallLog(false)
          setLocalSwitch({ message, repository })
        }
        return 'failed'
      }
    } catch (e: unknown) {
      // An ABORT is not a completed install, and reporting it as `'done'` was the
      // third way a grant could be orphaned (after an ordinary `{ok:false}` and
      // after a second trust refusal). Navigating away aborts the stream, so:
      // confirm trust -> navigate -> the install never lands -> the retry resolved
      // -> nothing rejected -> the fresh grant stayed over a name no app occupies.
      // Reported as its own outcome so the retry rejects and the rollback probe
      // decides from what is ACTUALLY installed: if the abort raced a completed
      // install the app is there and the grant is rightly kept, and if it did not
      // land the 404 withdraws it.
      if (e instanceof Error && e.name === 'AbortError') return 'aborted'
      // The non-streaming install route answers 403 with the same code.
      if (isTrustDeniedError(e)) {
        setShowInstallLog(false)
        return 'trust-required'
      }
      setInstallDone(true)
      reportInstallFailure(e instanceof Error ? e.message : i18nT('pages.appDetailPage.install_failed'), 'api')
      return 'failed'
    } finally {
      // Only clear loading if this is still the active install —
      // compare by identity to avoid the race where a second invocation
      // replaces the ref before this finally runs.
      if (installAbortRef.current === controller) {
        finishAction('install')
      }
    }
    if (asks) return await askAdded(asks) ? runInstall(agentToolsConsent, grantsConsent, asks.consent) : 'declined'
    return 'done'
  }

  /**
   * The single enable path — shared by the action buttons and the trust retry.
   * `memberThreads` is what the confirmed disclosure named; the trust retry
   * passes none, so it falls back to the same `app` snapshot its modal showed.
   */
  const runEnable = useCallback(async (name: string, memberThreads?: boolean) => {
    const consent = app?.sessionApprovalConsentPending === true
    const shownMemberThreads = memberThreads ?? app?.manifest?.permissions?.memberThreads === true
    const result = await api.enableApp(name, consent, undefined, consent && shownMemberThreads)
    recordEvent('app_enable', { app: name, version: app?.installedVersion || app?.version })
    setBackendRefusedMsg(appActionNotice(app ? appDisplayName(app) : name, result, 'enable'))
    await load({ keepView: true })
    window.dispatchEvent(new Event('mc:apps-changed'))
  }, [app, load])

  const trust = useTrustGate(runEnable)
  // The listing registry's review tier, resolved at RENDER time rather than
  // when the gate opens: the Get button's autoAction install can be refused
  // before the registries list lands, and a tier snapshotted then would be
  // missing for the whole dialog. A local app has no listing, so it carries no
  // claim, the same rule the Source line applies. Display only. The app's
  // `_registry` rides on the target too, as it does on Discover and Library, so
  // the dialog's source badge names the listing registry (whatever its tier)
  // instead of the first-party fallback label (#20656).
  // Until the registries list lands (or when it fails) the tier is unknown, so
  // the not-vetted box shows (`consentTierFor`) rather than read it as vetted.
  // Except a local-source switch: it asks to trust the listing's own repository.
  const consentTarget = trust.target && app && app.name === trust.target.name
    && (app.origin !== 'local' || trust.target.switchesLocalSource === true) && app._registry
    ? { ...trust.target, _registry: app._registry, ...consentTierFor(app._registry, sourceNames, registriesData === undefined) }
    : trust.target
  const { confirm: confirmConsent, confirmDialog: consentDialog } = useConfirm()
  /** The question before an update that gains something at once. */
  const askAdded = (asks: UpdateAsk) => confirmConsent({
    title: i18nT('components.appstore.updateAsk.title', { app: app ? appDisplayName(app) : '', version: asks.version }),
    body: <AddedPermissions app={app?.name ?? ''} added={asks.added} />,
    confirmLabel: i18nT('components.appstore.updateAsk.confirm'),
    primary: true,
  })

  /**
   * Get / Install / Update entry point — owns the consent modal.
   *
   * Every install surface funnels here (the Get button, the two Update buttons,
   * and the `autoAction` navigation the App Store's Get uses), so the refusal is
   * handled once no matter which one triggered it. The retry re-runs the INSTALL,
   * not the enable: this refusal came from the registry-install gate and there is
   * nothing installed yet to enable.
   */
  const handleInstall = async () => {
    if (!app) return
    if (await runInstall() !== 'trust-required') return
    const adds = trustAddsRef.current
    trust.open(
      {
        name: app.name,
        displayName: app.displayName,
        trustRepository: app.trustRepository,
        origin: app.origin,
        ...trustGrants(app.manifest?.permissions, app.installed ? undefined : app.manifest?.agentTools, app.installed ? undefined : app.manifest?.ownerActions),
        desktop: desktopRequestOf(app.manifest),
        retryInstalls: true,
        // The Update buttons funnel here too, over an app that is already there.
        replacesInstalled: app.installed === true,
        adds,
      },
      async () => {
        // ANY unsuccessful retry must REJECT, not resolve. `useTrustGate` rolls the
        // fresh grant back on rejection (and only then), so resolving here on an
        // ordinary install failure left the grant orphaned over a name no app
        // occupies. A second trust refusal additionally means the grant did not
        // take effect, which the modal reports inline rather than closing on a
        // silent no-op.
        const outcome = app.installed ? await runInstall(undefined, undefined, adds?.consent)
          : await runInstall(agentToolEntries(app.manifest?.agentTools), listedGrantsConsent(app.name, app.manifest?.permissions, app.manifest?.ownerActions))
        // Carries the code as a property so `isTrustDeniedError` reads it as the
        // trust refusal it is, the same as a refused enable's response body.
        if (outcome === 'trust-required') {
          throw Object.assign(new Error(APP_EXECUTION_DENIED), { code: APP_EXECUTION_DENIED })
        }
        // The server's own sentence, so the modal can show WHY instead of only
        // the generic copy, with the machine code beside it so the modal can tell
        // a permanent refusal from a failure worth retrying (`errorCode` reads a
        // direct `code` property). `installFailureRef` holds what
        // `reportInstallFailure` journaled; an abort reports nothing, so it falls
        // back to the generic string rather than reusing a stale reason.
        // A no to what the update adds is not a failure: the trust just given stays, as after
        // any update that did not happen, and the window closes.
        if (outcome !== 'done' && outcome !== 'declined') {
          const { message, code } = installFailureRef.current
          throw Object.assign(
            new Error(message || i18nT('pages.appDetailPage.install_failed')),
            code ? { code } : {},
          )
        }
        // Declined: nothing was installed or updated, so nothing chosen with it is saved.
        return outcome === 'done'
      },
    )
  }

  // The local-only refusal's way on (`appDetailPageLocalSwitch.ts`).
  const openLocalSwitch = () => {
    if (!app || !localSwitch) return
    openLocalSourceSwitch(app, localSwitch.repository, {
      openTrust: trust.open,
      settle: async () => {
        clearError(); setLocalSwitch(null); setShowInstallLog(false)
        await load({ keepView: true })
        window.dispatchEvent(new Event('mc:apps-changed'))
      },
      setBackendRefusedMsg,
      askAdded,
      showSuccess: (msg) => { setSuccessMsg(msg); setTimeout(() => setSuccessMsg(''), 4000) },
    })
  }

  const handleAction = async (action: 'enable' | 'disable' | 'uninstall' | 'update') => {
    if (!app) return
    setRailBusyMsg('')
    // Intercept uninstall to show confirmation modal
    if (action === 'uninstall') {
      setShowUninstallConfirm(true)
      setKeepData(true)
      return
    }
    startAction(action)
    let updateResult: { notice?: string; backend_refused?: string } | undefined
    clearError()
    setSuccessMsg('')
    setBackendRefusedMsg('')
    setApprovalHeldMsg('')
    try {
      if (action === 'enable') {
        // Consent to chat control is restated at click time, on the trusted and
        // the untrusted path alike, so the button has one ceremony: a dialog
        // that names the grant, then enable (the trust modal may still follow
        // for an untrusted repository).
        // What the dialog names is what the enable consents to: an update that
        // adds the scope while the dialog is open is refused, not lent this click.
        const memberThreads = app.manifest?.permissions?.memberThreads === true
        if (app.sessionApprovalConsentPending) {
          // The dialog is the consent moment, and for a trusted repository the
          // only one (no trust modal follows), so it must name everything the
          // grant reaches: when the manifest widens it to member threads --
          // which may be the very reason re-consent is pending -- say so here,
          // in the same words as the Permissions box and the trust modal.
          // The two lines the Permissions box shows for an app whose paths admit the channel approve route.
          const channels = callsChannelApprove(app.manifest?.permissions?.api ?? [])
          const ok = await confirmConsent({
            title: i18nT('pages.appDetailPage.session_approval_confirm_title', { name: appDisplayName(app) }),
            body: memberThreads || channels
              ? (
                <>
                  <p className="m-0">{i18nT('pages.appDetailPage.session_approval_desc')}</p>
                  {memberThreads && <p className="m-0 mt-1">{i18nT('pages.appDetailPage.session_approval_member_threads')}</p>}
                  {channels && <p className="m-0 mt-1">{i18nT('components.appstore.trustAppModal.session_approval_channels')}</p>}
                  {channels && <p className="m-0 mt-1">{i18nT('components.appstore.trustAppModal.session_approval_channels_lasting')}</p>}
                </>
              )
              : i18nT('pages.appDetailPage.session_approval_desc'),
            confirmLabel: i18nT('pages.appDetailPage.enable_and_allow_chat_control'),
            danger: false,
          })
          if (!ok) return
        }
        await runEnable(app.name, memberThreads)
        return
      }
      if (action === 'disable') {
        const result = await api.disableApp(app.name)
        setBackendRefusedMsg(appActionNotice(appDisplayName(app), result, 'disable'))
        botStop.show('disable', app.name, appDisplayName(app), botChatStopFailedSlugs(result))
      }
      else if (action === 'update') {
        const answered = await withUpdateAsk(
          consent => (consent ? api.updateApp(app.name, undefined, undefined, consent) : api.updateApp(app.name)), askAdded,
        )
        if (answered.declined) return
        updateResult = answered.result
      }
      if (action === 'disable') {
        recordEvent('app_disable', { app: app.name, version: app.installedVersion || app.version })
      }
      // Reload in place: Sync keeps its focus, and the page never drops to the loader.
      await load({ keepView: true })
      // Say where the update came from: a registry app re-clones, a local one re-copies.
      // An update whose backend the host refused, or that carries gateway warnings,
      // gets the warning, not the toast.
      const refused = action === 'update' ? appActionNotice(appDisplayName(app), updateResult, 'update') : ''
      if (refused) setBackendRefusedMsg(refused)
      else if (action === 'update') {
        // A widened session-approval grant leaves the app DISABLED pending
        // re-consent (`notice: session_approval_reconsent`). Saying "updated"
        // alone would report success over an app that just stopped running, so
        // that case gets its own persistent notice instead of the 4s toast.
        if (updateResult?.notice !== 'session_approval_reconsent') {
          setSuccessMsg(isRegistrySourced(app)
            ? i18nT('pages.appsPage.updated_from_the_registry', { name: appDisplayName(app) })
            : i18nT('pages.appsPage.synced_from_its_source_directory', { name: appDisplayName(app) }))
          setTimeout(() => setSuccessMsg(''), 4000)
        }
      }
      window.dispatchEvent(new Event('mc:apps-changed'))
    } catch (e: unknown) {
      // A third-party app that has not been granted execution trust yet is a
      // consent prompt, not an error — branch on the machine-readable code, and
      // let the modal grant it inline instead of sending the user to a blanket
      // switch. Every OTHER failure still renders its own prose.
      if (action === 'enable' && isTrustDeniedError(e)) {
        trust.open({
          name: app.name,
          displayName: app.displayName,
          trustRepository: app.trustRepository,
          origin: app.origin,
          ...trustGrants(app.manifest?.permissions),
          desktop: desktopRequestOf(app.manifest),
        })
      } else if (action === 'disable' && stopResultOf(e)) {
        botStop.show('disable', app.name, appDisplayName(app), stopResultOf(e) ?? [])
        await load({ keepView: true })
      } else if (action === 'enable' && isSessionApprovalConsentRequiredError(e)) {
        // The grant changed under the dialog (an update added a scope it did not
        // name). Reload so the next click shows the grant as it now stands.
        await load()
        setError(e instanceof Error ? e.message : i18nT('pages.appDetailPage.failed_to', { action }))
      } else {
        if (action === 'update') gitMissing.captureError(e)
        setError(e instanceof Error ? e.message : i18nT('pages.appDetailPage.failed_to', { action }))
      }
    } finally {
      finishAction(action)
    }
  }

  const confirmUninstall = async () => {
    if (!app) return
    startAction('uninstall')
    clearError()
    try {
      const res = await api.uninstallApp(app.name, keepData)
      if (res.uninstall_log) setInstallLog(res.uninstall_log)
      recordEvent('app_uninstall', { app: app.name, version: app.installedVersion || app.version })
      window.dispatchEvent(new Event('mc:apps-changed'))
      // Bot chats the uninstall could not stop: the Library shows the notice and its retry.
      const carried = carryState({ action: 'uninstall', app: app.name, display: appDisplayName(app), slugs: botChatStopFailedSlugs(res) })
      navigate(carried ? '/apps/library' : '/apps', { state: { ...carried, appNotice: appActionNotice(appDisplayName(app), res, 'uninstall') } })
    } catch (e: unknown) {
      const named = stopResultOf(e)
      if (named?.length) navigate('/apps/library', { state: carryState({ action: 'uninstall', app: app.name, display: appDisplayName(app), slugs: named }) })
      else setError(e instanceof Error ? e.message : i18nT('pages.appDetailPage.failed_to_uninstall'))
    } finally {
      finishAction('uninstall')
      setShowUninstallConfirm(false)
    }
  }

  if (loading) {
    return (
      <>
        <PageHeader title={i18nT('pages.appDetailPage.apps')} subtitle={i18nT('pages.appDetailPage.loading')} />
        <div className="flex-1 flex items-center justify-center text-muted text-sm">
          <Loader2 size={16} className="animate-spin mr-2" /> {i18nT('pages.appDetailPage.loading_app_details')}
        </div>
      </>
    )
  }

  if (!app) {
    // Two different pages share this branch: `error` set means the load FAILED
    // (transport, 5xx), so the header must not announce "not found" and the
    // failure gets the shared surface plus a retry; no error means the name
    // genuinely resolves to nothing.
    return (
      <>
        <PageHeader
          title={error ? i18nT('pages.appDetailPage.apps') : i18nT('pages.appDetailPage.app_not_found')}
          subtitle={error ? i18nT('pages.appDetailPage.failed_to_load_app') : i18nT('pages.appDetailPage.doesnt_exist', { name })}
        />
        <div className="flex-1 flex flex-col items-center justify-center gap-4 p-8">
          {/* Nothing on this page is editable, so the hand-off loses nothing. */}
          <ErrorNotice message={error} askAgent />
          <div className="flex items-center gap-2">
            {error && <Btn ref={retryRef} onClick={() => { retryPressed.current = true; void load() }}>{i18nT('pages.appDetailPage.retry')}</Btn>}
            <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('pages.appDetailPage.back_to_apps')}</Btn>
          </div>
        </div>
      </>
    )
  }

  const isSelfManaged = app.resources === 'app'
  const isBuiltin = app.origin === 'builtin'
  // An app can declare that its UI only works inside the Electron shell
  // (native always-on-top windows, global shortcuts, tray). Browser sessions
  // are told to use the desktop app instead of being handed a broken UI.
  // UX gate only: the marker is client-side, so nothing security-relevant may
  // rest on it (see PlatformConfig.requiresDesktopApp in manifest.py).
  const desktopOnly = needsDesktopApp(app)
  // A Kiro Space install has no update path yet: no Sync, no Update.
  const canUpdate = app.lifecycle === 'gateway' && !isMarketSourced(app)
  const canUninstall = app.lifecycle !== 'locked'
  // Theme-aware hero banner source (mirrors the Browse card resolution).
  // Prefer the wide detail-ratio banner (heroImageDetail*); fall back to the
  // Browse hero, then the opposite theme.
  const heroDetailSrc = resolvedMode === 'dark'
    ? (app.heroImageDetailDark || app.heroImageDetail || '')
    : (app.heroImageDetail || app.heroImageDetailDark || '')
  const heroBrowseSrc = resolvedMode === 'dark'
    ? (app.heroImageDark || app.heroImage || '')
    : (app.heroImage || app.heroImageDark || '')
  const heroSrc = heroDetailSrc || heroBrowseSrc
  // When a dedicated detail banner is shown, size the container to its
  // 1200x288 (25:6) ratio so object-cover doesn't horizontally crop the art
  // on viewports narrower than 1200px. Fall back to 16:9 for the Browse hero.
  const heroIsDetail = Boolean(heroDetailSrc)
  // Local-art fallback candidate (#6864): the SAME two-level choice
  // re-evaluated over the fallback fields. The detail-vs-Browse order cannot
  // put detail-ratio art into the 16:9 container: a non-empty detail FALLBACK
  // implies a detail PRIMARY (the primary resolution above already falls back
  // to the same local candidate when the registry has none), so whenever the
  // first term below is non-empty, heroIsDetail is true and the container is
  // already sized 25:6. The reachable cross-tier case is the converse — a
  // registry detail banner failing with only local Browse art on disk — where
  // borrowing the other tier's art beats no art, the ratio stays keyed on the
  // primary (heroIsDetail above), and object-cover crops rather than distorts.
  const heroDetailFallback = resolvedMode === 'dark'
    ? (app.heroImageDetailDarkFallback || app.heroImageDetailFallback || '')
    : (app.heroImageDetailFallback || app.heroImageDetailDarkFallback || '')
  const heroBrowseFallback = resolvedMode === 'dark'
    ? (app.heroImageDarkFallback || app.heroImageFallback || '')
    : (app.heroImageFallback || app.heroImageDarkFallback || '')
  const heroSrcFallback = heroDetailFallback || heroBrowseFallback
  const dark = app.screenshotsDark || []
  const light = app.screenshots || []
  const useDark = resolvedMode === 'dark' && dark.length > 0
  // Pair fallback and primary screenshots by index within the same theme.
  // What waits for the app's own Bots: alone it leads the notice, and nothing approves it
  // while the gateway cannot read which Bots the app made.
  const ownBotsWait = stagedCrewApi.some(e => e.startsWith(OWN_BOTS_PREFIX))
  const ownBotsUnreadable = ownBotsWait && app.crewApiGrant?.ownBots === null
  const approvalsUnreadable = !!app.crewApiGrant?.unknown
  // A self-managed app's page has no Disable button.
  const offInLibrary = isSelfManaged && !isBuiltin
  const ownBotsLead = !!app.enabled && onlyOwnBots
  const crewApiWaiting = <CrewApiWaiting waiting={stagedCrewApi} grant={app.crewApiGrant} onlyOwnBots={onlyOwnBots} approvable={!!app.enabled} label={appDisplayName(app)} memoryWrites={stagedMemoryWrites} />
  const screenshots = (
    <ScreenshotGallery
      screenshots={useDark ? dark : light}
      fallbacks={useDark ? app.screenshotsDarkFallback : app.screenshotsFallback}
    />
  )
  // The journal entry behind the current error, when there is one: its `code` is
  // the `done` payload's machine code, journaled by `reportInstallFailure`, and
  // it selects the error box's copy below. Looked up by the message, which is
  // the journal key, so a later unrelated `setError` never inherits an install
  // failure's code.
  const errorReport = error ? findReport(error) : undefined
  const localOnlyRepo = localSwitch && localSwitch.message === error ? localSwitch.repository : ''
  // The desktop build-step refusal is permanent for this app as it is: the
  // Install / Update buttons below are disabled while its banner is up, because
  // pressing them runs the same clone and build into the same refusal. The
  // banner's dismiss clears `error`, which is how a retry is reached once the
  // app's author has shipped the packages. The disabled buttons SAY so: a
  // reader who met the banner's label alone could not tell what dismissing a
  // notice had to do with being allowed to install again, so the causality is
  // stated at the point of action too -- a `title` on the button they are
  // actually looking at.
  const installRefusedForGood = Boolean(error) && errorReport?.code === DESKTOP_BUILD_STEP_UNSUPPORTED
  // The verb follows the action the user pressed: on an INSTALLED app the button
  // beside "Installed version" is Update, and a banner saying "can't be
  // installed" with a dismiss that "re-enables Install" would describe a button
  // that is not there. Every key is resolved as a LITERAL (`check-i18n-keys.mjs`
  // verifies only a key it can read at the `i18nT()` call site), and the page
  // help sentence carries the shared explanation in `{{help}}` either way.
  const refusalHelp = i18nT('components.appstore.trustAppModal.failed_desktop_unsupported_help')
  const refusalCopy = !installRefusedForGood
    ? undefined
    : app.installed
      ? {
        title: i18nT('pages.appDetailPage.update_desktop_unsupported'),
        message: i18nT('pages.appDetailPage.update_desktop_unsupported_help', { help: refusalHelp }),
        dismiss: i18nT('pages.appDetailPage.dismiss_to_update_again'),
        disabledTitle: i18nT('pages.appDetailPage.dismiss_notice_to_update_again'),
      }
      : {
        title: i18nT('pages.appDetailPage.install_desktop_unsupported'),
        message: i18nT('pages.appDetailPage.install_desktop_unsupported_help', { help: refusalHelp }),
        dismiss: i18nT('pages.appDetailPage.dismiss_to_install_again'),
        disabledTitle: i18nT('pages.appDetailPage.dismiss_notice_to_install_again'),
      }
  // Hidden under the local-only notice: it reruns the refusal, and disabled it still read as ready to press.
  const updateHidden = Boolean(localOnlyRepo)
  const installDisabledTitle = refusalCopy?.disabledTitle
  // An enable refused for a `memberThreads` scope the dialog did not name shows
  // the catalog's sentence, picked by the journal entry's code like the build
  // refusal above; `error` keeps the server's English, the report's key. The
  // grant's own pending refusal shares the code and keeps the server's text
  // unless the reloaded manifest declares the scope.
  const memberThreadsRefused = Boolean(error)
    && errorReport?.code === SESSION_APPROVAL_CONSENT_REQUIRED
    && app.manifest?.permissions?.memberThreads === true

  return (
    <>
      <PageHeader title={i18nT('pages.appDetailPage.apps')} subtitle={appDisplayName(app)} />
      <div className="px-4 md:px-6 pb-8 overflow-y-auto flex-1 min-h-0">
        {/* Back link */}
        <div className="mb-5 pl-rail-offset-0 pr-rail-offset-0">
          <button className="flex items-center gap-1.5 text-[13px] text-muted hover:text-text bg-transparent border-none cursor-pointer p-0 font-body transition-colors" onClick={() => navigate('/apps')}>
            <ArrowLeft size={14} /> {i18nT('pages.appDetailPage.back_to_apps')}
          </button>
        </div>

        {/* In-place sync succeeded. Stated because nothing else on the page
            changes when a re-copy carries the same version. No dismiss control:
            unlike the error box below — which persists until cleared and so needs
            one — this clears itself, and a close button on a self-closing notice
            is a control whose only outcome is to race the timer. */}
        {successMsg && (
          <div className="mb-4 bg-ok/10 border border-ok/20 rounded-lg p-3 animate-rise">
            <span className="text-ok text-sm block">{successMsg}</span>
          </div>
        )}

        {botStop.notice}
        <StatusNotice
          message={railBusyMsg}
          onDismiss={() => setRailBusyMsg('')}
          className="mb-4 animate-rise"
          testId="app-detail-rail-busy"
        />
        {/* The action landed but the host refused the app's backend: a failure
            the server named, so it gets the error surface, not a success. */}
        {backendRefusedMsg && (
          <ErrorNotice
            message={backendRefusedMsg}
            askAgent
            onDismiss={() => setBackendRefusedMsg('')}
            className="mb-4 animate-rise"
          />
        )}

        {/* Re-consent after an update that widened the session-approval grant.
            Warn-styled like the PR's other session-approval surfaces -- the text
            says "it is now disabled", so a green box would contradict it. Cleared
            when the user enables the app again; heads the grants box when that one shows. */}
        {[reconsentInGrantsBox ? '' : reconsentMsg, approvalHeldMsg].filter(Boolean).map(text => (
          <div
            key={text}
            role="status"
            className="mb-4 flex items-start gap-2 rounded-lg border border-warn/30 bg-warn-subtle p-3 animate-rise"
          >
            <ShieldAlert size={14} className="mt-[3px] shrink-0 text-warn" />
            <span className="text-text text-sm">{text}</span>
          </div>
        ))}

        {/* A former built-in's move to its published registry copy: blocked, retrying,
            staged for the next restart, or installed on a host too old for it. */}
        {app.installed && (
          <AppDetailAdoptionNotice
            adoption={app.adoption}
            name={appDisplayName(app)}
            builtinOwned={app.origin === 'builtin'}
          />
        )}

        {app.installed && hasStagedGrants && (
          <div
            role="status"
            className="mb-4 flex flex-wrap items-start gap-3 rounded-lg border border-warn/30 bg-warn-subtle p-3 animate-rise"
          >
            <ShieldAlert size={14} className="mt-[3px] shrink-0 text-warn" />
            <div className="text-text text-sm flex-[1_1_14rem] min-w-0 grid gap-2">
              {ownBotsLead && <><strong>{i18nT('pages.appDetailPage.own_bots_title')}</strong>{crewApiWaiting}</>}
              <span>
                {app.enabled
                  ? i18nT(firstKiroApproval ? 'pages.appDetailPage.kiro_operations_first_notice' : firstApproval || firstBesideOwnBots ? 'pages.appDetailPage.grants_first_notice' : onlyOwnBots ? 'pages.appDetailPage.grants_reconsent_notice_own_bots' : 'pages.appDetailPage.grants_reconsent_notice', { name: appDisplayName(app) })
                  : reconsentInGrantsBox ? reconsentMsg
                  : i18nT(firstKiroApproval || firstApproval ? 'pages.appDetailPage.grants_first_notice_disabled' : 'pages.appDetailPage.grants_reconsent_notice_disabled', { name: appDisplayName(app) })}
              </span>
              {app.enabled && !firstKiroApproval && !firstApproval && (onlyOwnBots || hasAnyApproval(app)) && <span className="text-[13px] text-text">{onlyOwnBots ? i18nT('pages.appDetailPage.own_bots_keep') : i18nT('pages.appDetailPage.grants_reconsent_keep', { name: appDisplayName(app) })}</span>}
              {stagedApi.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_api')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedApi.map(p => (
                      <code key={p} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{p}</code>
                    ))}
                  </div>
                  {callsHostsAttach(stagedApi) && (
                    <div className="text-[13px] mt-1">{i18nT('components.appstore.trustAppModal.host_api_hosts_attach')}</div>
                  )}
                  {hasOneSegmentWildcard(stagedApi) && (
                    <div className="text-[13px] mt-1">{i18nT('components.appstore.trustAppModal.host_api_one_segment')}</div>
                  )}
                  {/* An added path is held here and asks no consent dialog again, so this box
                      is where the owner reads what the grant reaches through it. */}
                  {app.manifest?.permissions?.sessionApproval === true && callsChannelApprove(stagedApi) && (
                    <>
                      <div className="text-[13px] mt-1">{i18nT('components.appstore.trustAppModal.session_approval_channels')}</div>
                      <div className="text-[13px] mt-1">{i18nT('components.appstore.trustAppModal.session_approval_channels_lasting')}</div>
                    </>
                  )}
                </div>
              )}
              {stagedEvents.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_events')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedEvents.map(e => (
                      <code key={e} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{e}</code>
                    ))}
                  </div>
                </div>
              )}
              <StagedBotScopes scopes={stagedBots} />
              {stagedLinkHosts.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_link_hosts')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedLinkHosts.map(h => (
                      <code key={h} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{h}</code>
                    ))}
                  </div>
                </div>
              )}
              {stagedLinkPatterns.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_link_patterns')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedLinkPatterns.map(p => (
                      <code key={p} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text break-all">{p}</code>
                    ))}
                  </div>
                </div>
              )}
              {stagedFullUrl && (
                <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_link_full_url')}</div>
              )}
              {stagedMessageActions.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_message_actions')}</div>
                  <ul className="mt-1 text-[13px] list-disc pl-5" data-testid="staged-message-actions">
                    {stagedMessageActions.map(e => (
                      <li key={e}>{messageActionGrantLabel(e, declaredMessageActions)}</li>
                    ))}
                  </ul>
                </div>
              )}
              {stagedOpenHosts.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_link_open_hosts')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedOpenHosts.map(h => (
                      <code key={h} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{h}</code>
                    ))}
                  </div>
                </div>
              )}
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_frame_sources')} entries={stagedFrameSources} testId="staged-frame-sources" />
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_browser_sites')} entries={stagedBrowserSites} testId="staged-browser-sites" />
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_kiro_operations')} entries={stagedKiroOperations} testId="staged-kiro-operations" />
              <StagedConnectionTools staged={stagedConnectionCalls} picks={toolPicks} canApprove={!!app.enabled} busy={actionBusy} />
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_harness_requirements')} entries={stagedHarnessRequirements} testId="staged-harness-requirements" />
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_github_cli')} entries={stagedGithubCli} testId="staged-github-cli" />
              {!ownBotsLead && crewApiWaiting}
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_aws_cli')} entries={stagedAwsCli.map(op => `aws ${op}`)} testId="staged-aws-cli" />
              <StagedCodeList label={i18nT('pages.appDetailPage.grants_reconsent_workflows')} entries={stagedWorkflows} testId="staged-workflows" />
              <HostDataStaged staged={stagedHostData} />
              <StagedBrowserRecipes label={i18nT('pages.appDetailPage.grants_reconsent_browser_recipes')} entries={stagedBrowserRecipes} />
              {stagedComposerActions.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_composer_actions')}</div>
                  <div className="flex flex-wrap gap-1 mt-1">
                    {stagedComposerActions.map(id => (
                      <code key={id} className="bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-text">{id}</code>
                    ))}
                  </div>
                </div>
              )}
              {stagedSelection.length > 0 && (
                <div>
                  <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_selection_actions')}</div>
                  <ul className="mt-1 text-[13px] list-disc pl-5" data-testid="staged-selection-actions">
                    {stagedSelection.map(e => (
                      <li key={e}>{selectionActionGrantLabel(e, declaredSelectionActions)}</li>
                    ))}
                  </ul>
                </div>
              )}
              {stagedOpenFullUrl && <div className="text-[13px]">{i18nT('pages.appDetailPage.grants_reconsent_link_open_full_url')}</div>}
              {stagedWorkerAutoApprove && <WorkerAutoApproveStaged />}{stagedMembers && <MembersStaged />}{stagedUnattended && <UnattendedStaged />}{stagedSlack && <SlackStaged />}{stagedPods && <PodsStaged />}{stagedPullRequests && <PullRequestsStaged />}{stagedHosts && <HostsStaged />}{stagedWebhookConnections && <WebhookConnectionsStaged />}
              <UserSessionReachStaged staged={stagedUserSessionReach} />
              <DesktopCapabilitiesStaged staged={stagedDesktopCapabilities} />
              <BrowserVerbsStaged staged={stagedBrowser} first={firstApproval} /><AgentToolsStaged staged={stagedAgentTools} /><OwnerActionList actions={stagedOwnerActions} testId="staged-owner-actions" />
              {app.enabled && !onlyOwnBots && <GrantsReconsentUndo agentTools={stagedAgentTools.length > 0} ownBots={ownBotsWait} name={appDisplayName(app)} offInLibrary={offInLibrary} />}
            </div>
            {/* Approval is offered only on a running app: on a disabled one the
                enable route would also switch the app on. Enabling it first runs
                it on the approved set, and the notice stays until approval. */}
            {app.enabled && (
            <div className="flex flex-col items-start gap-2 sm:max-w-[16rem] sm:items-end">
            <Btn
              primary
              onClick={async () => {
                if (onlyOwnBots && !await confirmOwnBots(stagedCrewApi, offInLibrary)) return
                startAction('approve_grants')
                setGrantsApprovedMsg('')
                let landed = false
                const approved = fmtList([...stagedApi, ...stagedEvents, ...stagedBots, ...stagedLinkHosts, ...stagedLinkPatterns, ...(stagedFullUrl ? [i18nT('pages.appDetailPage.grant_label_link_full_url')] : []), ...stagedMessageActions.map(e => messageActionGrantLabel(e, declaredMessageActions)), ...stagedOpenHosts, ...(stagedOpenFullUrl ? [i18nT('pages.appDetailPage.grant_label_link_open_full_url')] : []), ...stagedComposerActions, ...stagedSelection.map(e => selectionActionGrantLabel(e, declaredSelectionActions)), ...(stagedWorkerAutoApprove ? [i18nT('pages.appDetailPage.grant_label_worker_auto_approve')] : []), ...(stagedMembers ? [i18nT('pages.appDetailPage.grant_label_members')] : []), ...(stagedUnattended ? [i18nT('pages.appDetailPage.grant_label_unattended')] : []), ...(stagedSlack ? [i18nT('pages.appDetailPage.grant_label_slack')] : []), ...(stagedPods ? [i18nT('pages.appDetailPage.grant_label_pods')] : []), ...(stagedPullRequests ? [i18nT('pages.appDetailPage.grant_label_pull_requests')] : []), ...(stagedHosts ? [i18nT('pages.appDetailPage.grant_label_hosts')] : []), ...(stagedWebhookConnections ? [i18nT('pages.appDetailPage.grant_label_webhook_connections')] : []), ...stagedUserSessionReach, ...stagedDesktopCapabilities, ...stagedFrameSources, ...stagedBrowserSites, ...stagedKiroOperations, ...toolPicks.picked.map(connectionCallLabel), ...stagedHarnessRequirements, ...stagedGithubCli, ...stagedCrewApi.map(s => crewApiScopeLine(s, runsToolsUnasked([...(app.crewApiGrant?.approved || []), ...stagedCrewApi]), stagedMemoryWrites)), ...stagedAwsCli.map(op => `aws ${op}`), ...stagedWorkflows, ...hostDataLabels(stagedHostData), ...stagedBrowserRecipes.map(e => recipeLine(e)?.name || e), ...stagedBrowser.map(v => browserVerbLine(v).replace(/\.$/, '')), ...stagedAgentTools.map(t => t.name), ...stagedOwnerActions.map(a => a.kind)], { style: 'narrow' })
                try {
                  const consent = {
                    api: stagedApi,
                    events: stagedEvents,
                    bots: stagedBots,
                    linkPreviewHosts: stagedLinkHosts,
                    linkPreviewTextPatterns: stagedLinkPatterns,
                    linkPreviewFullUrl: stagedFullUrl ? ['fullUrl'] : [],
                    messageActions: stagedMessageActions,
                    linkOpenHosts: stagedOpenHosts,
                    linkOpenFullUrl: stagedOpenFullUrl ? ['fullUrl'] : [],
                    composerActions: stagedComposerActions.map(actionGrant),
                    selectionActions: stagedSelection,
                    workerAutoApprove: stagedWorkerAutoApprove ? ['ownSlots'] : [], members: stagedMembers ? ['ownBots'] : [], unattended: stagedUnattended ? ['ownAgentTurns'] : [], slack: stagedSlack ? ['configuredChannels'] : [], pods: stagedPods ? [...PODS_GRANT_ENTRIES] : [], pullRequests: stagedPullRequests ? ['read'] : [], hosts: stagedHosts ? ['ownLaunches'] : [], webhookConnections: stagedWebhookConnections ? ['ownTargets'] : [],
                    reachableByUserSessions: stagedUserSessionReach,
                    desktopCapabilities: stagedDesktopCapabilities,
                    frameSources: stagedFrameSources,
                    browserSites: stagedBrowserSites,
                    kiroOperations: stagedKiroOperations, ...(toolPicks.picked.length ? { connectionCalls: toolPicks.picked } : {}), ...(stagedHarnessRequirements.length ? { harnessRequirements: stagedHarnessRequirements } : {}), ...(stagedAgentTools.length ? { agentTools: stagedAgentTools.map(t => t.entry) } : {}), ...(stagedOwnerActions.length ? { ownerActions: stagedOwnerActions.map(a => a.entry) } : {}), ...(stagedGithubCli.length ? { githubCli: stagedGithubCli } : {}), ...(stagedCrewApi.length ? { crewApi: stagedCrewApi } : {}), ...(stagedAwsCli.length ? { awsCli: stagedAwsCli } : {}), ...(stagedWorkflows.length ? { workflows: stagedWorkflows } : {}), ...(stagedHostData.length ? { hostData: stagedHostData } : {}),
                    browserRecipes: stagedBrowserRecipes,
                    browser: stagedBrowser,
                  }
                  // The sign-in each Connection tool was shown under; the server refuses a stale one.
                  const result = toolPicks.picked.length
                    ? await api.enableApp(app.name, false, consent, false, connectionCallGrantsShown(app.connectionCallsGrant, toolPicks.picked))
                    : await api.enableApp(app.name, false, consent)
                  landed = true
                  const { held, rest } = splitApprovalHeld(result)
                  setApprovalHeldMsg(held)
                  setBackendRefusedMsg(appActionNotice(appDisplayName(app), rest, 'enable'))
                  setGrantsApprovedMsg(held ? '' : i18nT('pages.appDetailPage.grants_approved', { entries: approved }))
                  await load({ keepView: true })
                  // The Bot card's own query: `mc:apps-changed` marks it stale without a refetch.
                  if (stagedBots.length) void queryClient.invalidateQueries({ queryKey: ['apps', app.name, 'bot-grants'] })
                  if (stagedBrowserSites.length) void queryClient.invalidateQueries({ queryKey: ['apps', app.name, 'browser-sites'] })
                  window.dispatchEvent(new Event('mc:apps-changed'))
                } catch (e) {
                  const msg = e instanceof Error ? e.message : String(e)
                  // A sign-in that changed since the page loaded: show the current one to approve.
                  // The refresh clears the error first, so the refusal is set after it.
                  if (toolPicks.picked.length) await load({ keepView: true })
                  setError(msg)
                } finally {
                  finishAction('approve_grants')
                  toolPicks.approvalEnded(landed)
                }
              }}
              disabled={actionBusy || toolPicks.nothingPicked || ownBotsUnreadable || approvalsUnreadable || stagedMemoryUnknown}
              aria-describedby={approvalsUnreadable ? 'approvals-unreadable' : ownBotsUnreadable ? 'own-bots-unreadable' : undefined}
              className="max-w-full text-left break-words"
            >
              {toolPicks.approveLabel || i18nT(firstKiroApproval ? 'pages.appDetailPage.approve_kiro_operations' : firstApproval ? 'pages.appDetailPage.approve_permissions' : onlyOwnBots ? 'pages.appDetailPage.own_bots_allow' : 'pages.appDetailPage.approve_new_permissions')}
            </Btn>
            {approvalsUnreadable && <ApprovalsUnreadable id="approvals-unreadable" label={appDisplayName(app)} />}
            {ownBotsUnreadable && <OwnBotsUnreadableHint id="own-bots-unreadable" />}
            </div>
            )}
          </div>
        )}
        {grantsApprovedMsg && (!hasStagedGrants || onlyConnectionCalls) && (
          <div role="status" className="mb-4 bg-ok/10 border border-ok/20 rounded-lg p-3 animate-rise">
            <span className="text-ok text-sm block">{grantsApprovedMsg}</span>
          </div>
        )}
        {app.installed && <AppDetailServerDown name={app.name} label={appDisplayName(app)} />}
        {app.installed && <AppDetailStartup key={app.name} name={app.name} />}
        {app.installed && <LinkOpenChoices appName={app.name} label={appDisplayName(app)} />}

        {/* Error. No special execution-policy branch here any more: an untrusted
            third-party app is refused with `app_execution_denied`, and that
            refusal is now resolved INLINE by the consent modal (granting this
            one app) rather than by sending the user off to flip a blanket
            switch. Everything that still reaches this box is an unrecognized
            backend failure, so it renders the prose — better than swallowing
            it — plus the agent hand-off, since raw backend prose is otherwise
            a dead end. The page holds no draft (every action commits on
            click), so the hand-off is safe.

            One recognized case: the desktop build-step refusal. An app that is
            ALREADY trusted never opens the consent modal, so its refusal lands
            here, and the raw sentence alone is developer vocabulary with no hint
            that retrying is futile. The journal carries the `done` payload's code
            beside the message (`reportInstallFailure`), so the code the modal
            keys its copy on is read here too. One verb on both surfaces: the
            refusal is the install's (the build step runs at install and nowhere
            else, so the untrusted path reaches the modal's copy from this same
            Install button), and a reader who meets the modal's sentence and then
            this banner behind it must not have to wonder whether installing and
            turning on are two steps. The plain sentence beneath is shared, with
            this page's own trailing sentence naming the way back to a retry: the
            banner's dismiss is that way, so the control carries a visible label
            saying so instead of the icon-only ✕ -- nothing else on the page
            re-enables Install. The server's own sentence is NOT repeated here:
            the install-log panel beneath shows it verbatim as the streamed
            refusal line, and the agent hand-off carries it through the report,
            so the banner says the refusal once in plain words rather than three
            times in three registers. */}
        {refusalCopy ? (
          <ErrorNotice
            title={refusalCopy.title}
            message={refusalCopy.message}
            report={errorReport}
            askAgent
            onDismiss={dismissRefusal}
            dismissLabel={refusalCopy.dismiss}
            dismissLabelVisible
            className="mb-4 animate-rise"
          />
        ) : localOnlyRepo ? (
          // The refusal's error notice keeps the trust-and-update path in its footer.
          <AppDetailPageLocalOnlyNotice name={appDisplayName(app)} repository={localOnlyRepo}
            report={errorReport} busy={actionBusy} onTrust={openLocalSwitch} onDismiss={clearError} />
        ) : gitMissing.notice(errorReport, { name: appDisplayName(app), busy: actionBusy,
          onRetry: (op) => { void (op === 'update' ? handleAction('update') : handleInstall()) }, onDismiss: clearError }) || (
          <ErrorNotice
            message={memberThreadsRefused ? i18nT('pages.appDetailPage.session_approval_member_threads_refused') : error}
            report={memberThreadsRefused ? errorReport : undefined}
            askAgent onDismiss={clearError} className="mb-4 animate-rise"
          />
        )}

        {/* Third-party execution-trust consent. Opened when an enable OR a
            registry install is refused with code `app_execution_denied`, instead
            of surfacing the raw backend string in the error card above. */}
        <TrustAppModal
          app={consentTarget}
          pending={trust.pending}
          failed={trust.failed}
          detail={trust.detail}
          detailCode={trust.detailCode}
          granted={trust.granted}
          memoryUnsaved={trust.memoryUnsaved}
          onCancel={trust.cancel}
          onConfirm={trust.confirm}
        />
        {consentDialog}

        {/* Uninstall confirmation modal. Click-to-dismiss on the backdrop is a
            mouse affordance; keyboard users close with Escape, and Tab stays
            inside the dialog (AppStoreDialog). */}
        {showUninstallConfirm && app && (
          <AppStoreDialog
            className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/60 backdrop-blur-xs animate-rise p-safe"
            onClose={() => { setShowUninstallConfirm(false); uninstallOpenerRef.current = null }}
            returnFocusTo={uninstallOpenerRef}
            aria-label={i18nT('pages.appDetailPage.confirm_uninstall')}
          >
            {/* Presentational wrapper: stops backdrop-dismiss on inner clicks. */}
            {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions, jsx-a11y/click-events-have-key-events */}
            <div className="bg-card border border-border rounded-xl p-6 max-w-sm w-full mx-4 shadow-xl" onClick={e => e.stopPropagation()}>
              <div className="flex items-center gap-3 mb-4">
                <div className="w-10 h-10 rounded-xl bg-danger/10 flex items-center justify-center">
                  <Trash2 size={20} className="text-danger" />
                </div>
                <div>
                  <div className="font-medium text-text">{i18nT('pages.appsPage.uninstall_app_title', { name: appDisplayName(app) })}</div>
                  <div className="text-[12px] text-muted">{i18nT('pages.appDetailPage.v')}{app.installedVersion || app.version}</div>
                </div>
              </div>

              <p className="text-[13px] text-muted mb-4">{i18nT('pages.appDetailPage.this_will_remove_the_app_and_all_its_registered')}</p>

              <OwnerOnly action="app_data.delete" message={i18nT('sharedCrew.app_data_owner_only')}>
                <label htmlFor="keep-app-data" className="flex items-center gap-2 text-[13px] text-muted mb-5 cursor-pointer select-none has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60">
                  <input id="keep-app-data" type="checkbox" checked={keepData} onChange={e => setKeepData(e.target.checked)} className="rounded" aria-label={i18nT('pages.appDetailPage.keep_app_data')} />
                  {i18nT('pages.appDetailPage.keep_app_data')}
                </label>
              </OwnerOnly>

              <div className="flex items-center gap-2 justify-end">
                <Btn onClick={() => setShowUninstallConfirm(false)}>{i18nT('pages.appDetailPage.cancel')}</Btn>
                <Btn danger onClick={confirmUninstall} disabled={actionBusy}>
                  {isActionRunning('uninstall') ? i18nT('pages.appDetailPage.removing') : i18nT('pages.appDetailPage.uninstall')}
                </Btn>
              </div>
            </div>
          </AppStoreDialog>
        )}

        {/* Hero banner (only when the app ships one, or its local fallback survives a load failure) */}
        <HeroBanner src={heroSrc} fallbackSrc={heroSrcFallback || undefined} isDetail={heroIsDetail} />

        {/* Hero */}
        <div className="flex items-start gap-5 mb-6">
          {/* `relative` is load-bearing, not decoration: `rasterFill` absolutely
              insets the image, so without a positioned plate the icon resolves
              against the nearest positioned ancestor — there is none above this
              hero row, so it would escape to a page-level box. `overflow-hidden`
              is what makes the bled image take this plate's `rounded-2xl`. */}
          <div className="w-24 h-24 rounded-2xl bg-accent/10 flex items-center justify-center shrink-0 overflow-hidden relative">
            <AppIcon icon={app.icon} iconUrl={app.iconUrl} iconUrlDark={app.iconUrlDark} iconUrlFallback={app.iconUrlFallback} iconUrlFallbackDark={app.iconUrlFallbackDark} size={64} rasterFill />
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-3 mb-1 flex-wrap">
              <span className="text-xl font-medium text-text">{appDisplayName(app)}</span>
              {app.installed && isBuiltin && <Badge variant="aim">{i18nT('pages.appDetailPage.built_in')}</Badge>}
              {app.installed && isBuiltin && <Badge variant={app.enabled ? 'ok' : 'warn'}>{app.enabled ? i18nT('pages.appDetailPage.enabled') : i18nT('pages.appDetailPage.disabled')}</Badge>}
              {app.installed && isSelfManaged && !isBuiltin && <Badge variant="ok">{i18nT('pages.appDetailPage.self_managed')}</Badge>}
              {app.installed && !isSelfManaged && !isBuiltin && <Badge variant={app.enabled ? 'ok' : 'warn'}>{app.enabled ? i18nT('pages.appDetailPage.enabled') : i18nT('pages.appDetailPage.disabled')}</Badge>}
            </div>
            <div className="text-[13px] text-muted mb-3 flex items-center gap-1 flex-wrap">
              <span>{app.author} {i18nT('pages.appDetailPage.v_2')}{app.version}</span>
              {typeof app.stargazersCount === 'number' && (
                <span className="inline-flex items-center gap-0.5">
                  · <Star size={13} className="shrink-0" role="img" aria-label={i18nT('pages.appDetailPage.github_stars')} />
                  {fmtCompact(app.stargazersCount)}
                </span>
              )}
            </div>

            <div className="mb-3">
              <AppSource app={app} sources={sourceNames} unlisted={app.installed && (app.catalogListed === false || app.origin === 'local')} />
              {app._registry && app.origin !== 'local' && registriesError && (
                <ErrorNotice message={registriesError.message} variant="inline" askAgent />
              )}
            </div>

            {/* Actions */}
            <div className="flex items-center gap-2 flex-wrap">
              {!app.installed && !clientInstall && (
                <Btn {...uiLocation('apps.detail.install')} primary onClick={handleInstall} disabled={actionBusy || installRefusedForGood} title={installDisabledTitle}>
                  {isActionRunning('install') ? <><Loader2 size={14} className="animate-spin" /> {i18nT('pages.appDetailPage.installing')}</> : <><Download size={14} /> {i18nT('pages.appDetailPage.install')}</>}
                </Btn>
              )}
              {!app.installed && clientInstall && (
                <div className="text-[13px] text-muted flex items-center gap-1.5"><Monitor size={14} /> {i18nT('pages.appDetailPage.requires_local_install')}</div>
              )}
              {app.installed && isBuiltin && (
                <>
                  {app.enabled ? (
                    <Btn onClick={() => handleAction('disable')} disabled={actionBusy}><PowerOff size={14} /> {i18nT('pages.appDetailPage.disable')}</Btn>
                  ) : (
                    /* Enable stays available in a browser: enabling is a
                       server-side state change (backend, agents and crons run
                       in the gateway) and only the app's own window needs the
                       desktop shell. The requirement is shown in TEXT here (not
                       only a hover title): a tooltip is unreachable by touch or
                       keyboard, and the bare "Desktop app" label reads as a
                       category tag rather than a requirement — and this detail
                       page is where a user decides to enable the app. The compact
                       store row / feature card keep the badge alone (the decision
                       does not happen there). */
                    <>
                    <Btn {...uiLocation('apps.detail.enable-builtin')} onClick={() => handleAction('enable')} disabled={actionBusy}><Power size={14} /> {app.sessionApprovalConsentPending ? i18nT('pages.appDetailPage.enable_and_allow_chat_control') : i18nT('pages.appDetailPage.enable')}</Btn>
                    {desktopOnly && (
                    <span className="text-[13px] text-muted flex items-center gap-1.5">
                      <Monitor size={14} /> {i18nT('pages.appDetailPage.desktop_app_hint')}
                    </span>
                  )}
                    </>
                  )}
                </>
              )}
              {app.installed && isSelfManaged && !isBuiltin && (
                <>
                  <div className="text-[13px] text-ok flex items-center gap-1.5"><Check size={14} /> {i18nT('pages.appDetailPage.installed_version', { version: app.installedVersion })}</div>
                  {app.enabled ? (
                    <>
                      {app.updateAvailable && !updateHidden && <Btn onClick={handleInstall} disabled={actionBusy || installRefusedForGood} title={installDisabledTitle} className="!bg-[var(--info)] !text-info-fg hover:!opacity-80">{isActionRunning('install') ? <><Loader2 size={14} className="animate-spin" /> {i18nT('pages.appDetailPage.updating')}</> : <><ArrowUp size={14} /> {i18nT('pages.appDetailPage.update')}</>}</Btn>}
                      {canUninstall && <Btn danger onClick={() => handleAction('uninstall')} disabled={actionBusy} title={i18nT('pages.appDetailPage.removes_kirocrew_metadata_only_the_app_itself_is')}><Trash2 size={14} /> {i18nT('pages.appDetailPage.uninstall')}</Btn>}
                    </>
                  ) : (
                    /* A self-managed app can be disabled too (Library's menu, or
                       the gateway holding it until the owner consents to a new
                       sessionApproval). Without Enable here the consent notice
                       above pointed at a control this branch never rendered
                       (#23336). Same handler, label and dialog as the other
                       branches. Update and Uninstall move into one overflow
                       menu so the row stays at two controls. */
                    <>
                      <Btn {...uiLocation('apps.detail.enable-self-managed')} onClick={() => handleAction('enable')} disabled={actionBusy}><Power size={14} /> {app.sessionApprovalConsentPending ? i18nT('pages.appDetailPage.enable_and_allow_chat_control') : i18nT('pages.appDetailPage.enable')}</Btn>
                      {((app.updateAvailable && !updateHidden) || canUninstall) && (
                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <Btn ref={overflowTriggerRef} aria-label={i18nT('pages.appDetailPage.more_actions', { name: appDisplayName(app) })} disabled={actionBusy}><MoreHorizontal size={14} aria-hidden /></Btn>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="start" onCloseAutoFocus={overflowMenu.onCloseAutoFocus}>
                            {app.updateAvailable && !updateHidden && (
                              <DropdownMenuItem disabled={actionBusy || installRefusedForGood} title={installDisabledTitle} onSelect={() => { void handleInstall() }}>
                                <ArrowUp size={12} aria-hidden /> {i18nT('pages.appDetailPage.update')}
                              </DropdownMenuItem>
                            )}
                            {canUninstall && (
                              <DropdownMenuItem disabled={actionBusy} title={i18nT('pages.appDetailPage.removes_kirocrew_metadata_only_the_app_itself_is')} onSelect={() => {
                                uninstallOpenerRef.current = overflowTriggerRef.current
                                overflowMenu.openLayer(() => { void handleAction('uninstall') })
                              }}>
                                <Trash2 size={12} aria-hidden /> {i18nT('pages.appDetailPage.uninstall')}
                              </DropdownMenuItem>
                            )}
                          </DropdownMenuContent>
                        </DropdownMenu>
                      )}
                    </>
                  )}
                </>
              )}
              {app.installed && !isSelfManaged && !isBuiltin && (
                <>
                  {app.enabled ? (
                    <Btn {...uiLocation('apps.detail.disable')} onClick={() => handleAction('disable')} disabled={actionBusy}><PowerOff size={14} /> {i18nT('pages.appDetailPage.disable')}</Btn>
                  ) : (
                    /* Enable stays available in a browser: enabling is a
                       server-side state change (backend, agents and crons run
                       in the gateway) and only the app's own window needs the
                       desktop shell. Replacing the button with a static claim
                       left every browser user at a dead end — and this page is
                       where store rows land, so it was the common path. Same
                       pattern as AppListRow / FeaturedSpotlight rows. */
                    <>
                    <Btn {...uiLocation('apps.detail.enable')} onClick={() => handleAction('enable')} disabled={actionBusy}><Power size={14} /> {app.sessionApprovalConsentPending ? i18nT('pages.appDetailPage.enable_and_allow_chat_control') : i18nT('pages.appDetailPage.enable')}</Btn>
                    {desktopOnly && (
                    /* The consequence is VISIBLE here, not only in `title`. A
                       hover tooltip does not exist on touch and is not reachable
                       by keyboard, and on its own the bare "Desktop app" label
                       reads as a category tag rather than a requirement — so the
                       one place a user decides whether to enable the app was the
                       one place the requirement could go unread. The compact
                       store row and feature card keep the badge alone: every
                       other badge in those components works that way, and the
                       decision does not happen there. */
                    <span className="text-[13px] text-muted flex items-center gap-1.5">
                      <Monitor size={14} /> {i18nT('pages.appDetailPage.desktop_app_hint')}
                    </span>
                  )}
                    </>
                  )}
                  {canUpdate && app.updateAvailable && !updateHidden && <Btn {...uiLocation('apps.detail.update')} onClick={handleInstall} disabled={actionBusy || installRefusedForGood} title={installDisabledTitle} className="!bg-[var(--info)] !text-info-fg hover:!opacity-80">{isActionRunning('install') ? <><Loader2 size={14} className="animate-spin" /> {i18nT('pages.appDetailPage.updating')}</> : <><ArrowUp size={14} /> {i18nT('pages.appDetailPage.update')}</>}</Btn>}
                  {canUpdate && !app.updateAvailable && <Btn {...uiLocation('apps.detail.sync')} onClick={() => { if (!actionBusy) void handleAction('update') }} aria-disabled={isActionRunning('update') || undefined} disabled={actionBusy && !isActionRunning('update')} className="aria-disabled:cursor-not-allowed aria-disabled:opacity-30" title={i18nT('pages.appDetailPage.sync_app_from_its_source_directory')}><RefreshCw size={14} /> {i18nT('pages.appDetailPage.sync')}</Btn>}
                  {canUninstall && <Btn {...uiLocation('apps.detail.uninstall')} danger onClick={() => handleAction('uninstall')} disabled={actionBusy}><Trash2 size={14} /> {i18nT('pages.appDetailPage.uninstall')}</Btn>}
                </>
              )}
            </div>
          </div>
        </div>

        {/* Install log (inline, between hero and description) */}
        {showInstallLog && (
          <AppDetailInstallLog
            installDone={installDone} error={error} installRefusedForGood={installRefusedForGood}
            installed={app.installed} installLog={installLog} installLogRef={installLogRef}
            onClose={() => setShowInstallLog(false)}
          />
        )}

        {/* Client install instructions */}
        {clientInstall && clientInstall.shell && (() => {
          // Replace template variables with actual values
          const gatewayUrl = window.location.origin
          const gatewayHost = serverHostname || '<your-cloud-desktop-host>'
          const replaceVars = (s: string) => s
            .replace(/\{\{gateway_url\}\}/g, gatewayUrl)
            .replace(/\{\{gateway_host\}\}/g, gatewayHost)
          const resolvedShell = replaceVars(clientInstall.shell!)
          const resolvedPostInstall = replaceVars(clientInstall.postInstall || '')
          return (
          <Card>
            <div className="flex items-start gap-3">
              <div className="w-10 h-10 rounded-xl bg-accent/10 flex items-center justify-center shrink-0 mt-0.5">
                <Terminal size={20} className="text-accent" />
              </div>
              <div className="flex-1 min-w-0">
                <div className="font-medium text-text mb-1">{i18nT('pages.appDetailPage.install_on_your_mac')}</div>
                <p className="text-[13px] text-muted mb-3">
                  {i18nT('pages.appDetailPage.this_app_requires_macos_and_needs_to_be_installe')}
                </p>
                <div className="relative group/cmd">
                  <pre className="bg-bg border border-border rounded-lg p-3 pr-10 text-[13px] font-mono text-text overflow-x-auto whitespace-pre-wrap break-all">{resolvedShell}</pre>
                  <button
                    className="absolute top-2 right-2 p-1.5 rounded-md bg-bg-elevated border border-border text-muted hover:text-text hover:border-accent/40 transition-all opacity-0 group-hover/cmd:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
                    aria-label={i18nT('pages.appDetailPage.copy_command')}
                    onClick={async () => {
                      // Gate the confirmation on the boolean: a tick over an
                      // unchanged clipboard is worse than no affordance.
                      if (await copyCode(resolvedShell)) {
                        setCopied(true)
                        setTimeout(() => setCopied(false), 2000)
                      }
                    }}
                  >
                    {copied ? <Check size={14} className="text-ok" /> : <Copy size={14} />}
                  </button>
                </div>
                {resolvedPostInstall && (
                  <p className="text-[12px] text-muted mt-2">
                    {i18nT('pages.appDetailPage.after_installation_run')} <code className="bg-bg-elevated px-1.5 py-0.5 rounded text-[12px]">{resolvedPostInstall}</code>
                  </p>
                )}
                <p className="text-[12px] text-muted mt-2">
                  {i18nT('pages.appDetailPage.once_launched_the_app_will_automatically_connect')}
                </p>
              </div>
            </div>
          </Card>
          )
        })()}

        <AppDetailContent
          app={app} state={contentState} canUpdate={canUpdate}
          offInLibrary={offInLibrary} unreadableSaidAbove={hasStagedGrants && !!app.enabled && approvalsUnreadable}
          staged={{ stagedApi, stagedEvents, stagedWorkerAutoApprove, stagedUserSessionReach, stagedDesktopCapabilities, stagedBrowser }}
          onGrantsChanged={() => void load({ keepView: true })}
          screenshots={screenshots}
          mcpServers={<AppDetailPageMcpServers servers={app.manifest?.mcpServers} />}
          originDetails={app.origin && (
            <div>
              {i18nT('pages.appDetailPage.origin_resources_lifecycle', {
                origin: originLabel(app.origin),
                resources: managerLabel(app.resources || 'gateway'),
                lifecycle: managerLabel(app.lifecycle || 'gateway'),
              })}
            </div>
          )}
        />
      </div>
    </>
  )
}
