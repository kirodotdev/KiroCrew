/**
 * AppHost — dynamically loads and renders a KiroCrew app via ESM import.
 *
 * A single component that:
 * 1. Reads the app manifest to get permissions
 * 2. Creates the app's identity + a permission-scoped API context via AppApiProvider
 * 3. Dynamically imports the app's ESM bundle
 * 4. Renders it inside an ErrorBoundary + Suspense
 *
 * The app is a normal React component in the same tree — no iframes,
 * no Web Components, no Shadow DOM.
 */
import { Suspense, lazy, useMemo, useRef, useState, useCallback, useEffect } from 'react'
import React from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, RefreshCw, PowerOff, AlertTriangle, Package, Bot } from 'lucide-react'
import { AppApiProvider, type AppUpdate } from '../app-sdk'
import { KeepAliveContext, type KeepAliveControl } from '../app-sdk/keepAlive'
import { ChatLinkClaimContext } from '../app-sdk/chatLinkClaims'
import { useReloadHeldFor } from './keptAppReloadHold'
import { Btn, PageHeader } from './ui'
import AppLoadingFallback from './AppLoadingFallback'
import { importAppBundle } from './appBundleImport'
import { appStartupRefusal } from './appStartupRefusal'
import { appBundleReplacedSinceImport, appBundleReplacementCount, noteAppBundleImport } from './appBundleFreshness'
import { refusedDeclaredOrigin } from './appFrameSources'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { errMessage } from '../utils/thunkError'

import { i18nT } from '../i18n/t'
import { appDisplayName, appDescription } from './appstore/appManifest'
import { withBase } from '@/lib/basePath'
import { grantedEvents, useAppSlotPush } from '../utils/appSlotPush'
import { guideAppRootProps } from '../guide/appTargets'

/** The guide root around an app's routed page adds no box: see `guide/appTargets.ts`. */
const GUIDE_ROOT_STYLE = { display: 'contents' } as const
// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface AppHostProps {
  /** Installed app metadata (from /api/apps). */
  app: {
    /** Declared `ui.frameSources` origins the owner approved, and those an update or edit holds back. */
    frameSourcesGrant?: { approved: string[]; staged: string[] }
    /** `permissions.browser` verbs the owner approved; published to the page as `info.permissions.browser`. */
    browserGrant?: { approved: string[] }
    /** The owner-approved grant set; absent when none is stored, which grants
     *  every declared entry. */
    approvedGrants?: { events?: string[] }
    name: string
    version?: string
    displayName?: string
    enabled?: boolean
    origin?: string
    /** Set when the gateway skipped this built-in at boot; its routes were never registered. */
    unavailable?: { reason: string }
    /** Cached update state, carried by both `GET /api/apps` and
     *  `GET /api/apps/{name}` so a routed page and a side-panel tab publish the
     *  same answer. Absent whenever no cache has seen this app, so the SDK
     *  publishes nothing rather than an unfounded "up to date". */
    update?: AppUpdate
    manifest?: {
      name?: string
      version?: string
      displayName?: string
      description?: string
      ui?: {
        entry?: string
        pages?: { route: string; label: string; icon?: string }[]
        /** Placeholder shape while the bundle loads, e.g. `{ layout: 'rail' }`.
         *  Typed `unknown` on purpose: it is read straight from `app.json` and
         *  `AppLoadingFallback` validates it against a closed set. */
        loading?: unknown
        /** Exact https origins the app's pages frame (validated by the gateway). */
        frameSources?: string[]
      }
      permissions?: {
        api?: string[]
        events?: string[]
      }
      /** The app's own listing copy per locale, read by the title helpers. */
      l10n?: unknown
    }
  }
  /** Bundle to mount, overriding `manifest.ui.entry`. Resolved against the app's
   *  `ui/` directory (`/apps/<name>/ui/<entry>`), the same base that override
   *  uses. A side-panel tab (`contributes.panelTabs[].entry`) mounts its own
   *  entry through this host rather than the app's default page bundle. */
  entry?: string
  /** Whether this host is the visible surface. A body-owning host (a side-panel
   *  tab, or a routed page kept alive while hidden) stays mounted while hidden, so
   *  it is handed `active` to pause polling or release global keys; defaults to
   *  visible. */
  active?: boolean
  /** Lets the app's `useKeepAlive` keep this page mounted, hidden, after the person
   *  leaves it. Only the shell's routed pages pass one (`KeptAppPages`); without it
   *  the hook answers `unsupported`. */
  keepAlive?: KeepAliveControl
  /** Called when the app throws, so the host that kept the page can release it. */
  onCrash?: () => void
  /** The chat identity this host's requests act under, sent as `X-Session-Key` on
   *  every scoped call the app makes. Without it the backend's restricted-session
   *  guard fails open, so an app mounted inside an incognito chat would be allowed
   *  the persistent writes incognito exists to deny -- the same reason
   *  `SessionControlHost` passes it. The routed `/apps/<name>` page uses the
   *  core API client's `dashboard:ui` page identity rather than a chat key. */
  sessionKey?: string
  /** The name the route asked for, shown when `app` is absent. The not-found
   *  title is "<name> isn't installed", so it needs the requested name. */
  requestedName?: string
  /** For a surface with no room for the inline fallbacks (a desktop window the
   *  shell hosts): a bundle that fails to load, or an app that throws, renders
   *  nothing and is reported here instead, the load placeholder is empty, and an
   *  automatic update shows no warning. */
  onFailure?: (error: unknown) => void
  /** Skip the full-page reload this host does when the app's files are replaced
   *  (the `mc:app-reload` broadcast and the bundle-replaced-since-import check).
   *  A startup mount (one per admitted app, present on every route via
   *  `StartupModules`) sets this: a reload there would reload every open tab at
   *  once on any app update/sync, and the new bytes are not admitted until the
   *  owner re-approves anyway. The mount instead remounts or unmounts through
   *  its key (name, version, entry, digest) and the next `/api/apps` refresh. */
  suppressReload?: boolean
}

// ---------------------------------------------------------------------------
// Error boundary (class component — React requirement)
// ---------------------------------------------------------------------------

interface EBProps {
  appName: string
  onReset: () => void
  onFailure?: (error: unknown) => void
  onCrash?: () => void
  children: React.ReactNode
}
interface EBState { error: Error | null }

class AppErrorBoundary extends React.Component<EBProps, EBState> {
  state: EBState = { error: null }

  static getDerivedStateFromError(error: Error): EBState {
    return { error }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    // eslint-disable-next-line no-console -- surface app crashes for debugging
    console.error('[AppHost] %s crashed:', this.props.appName, error, info.componentStack)
    this.props.onFailure?.(error)
    this.props.onCrash?.()
  }

  render() {
    if (this.state.error && this.props.onFailure) return null
    if (this.state.error) {
      return (
        <AppCrashFallback
          appName={this.props.appName}
          error={this.state.error}
          onRetry={() => { this.setState({ error: null }); this.props.onReset() }}
        />
      )
    }
    return this.props.children
  }
}

// ---------------------------------------------------------------------------
// Crash fallback
// ---------------------------------------------------------------------------

function AppCrashFallback({
  appName,
  error,
  onRetry,
}: {
  appName: string
  error: Error
  onRetry: () => void
}) {
  const navigate = useNavigate()
  return (
    <>
      <PageHeader title={appName} subtitle={i18nT('components.appHost.app_crashed')} />
      <div className="flex-1 flex items-center justify-center p-8">
        <div className="text-center max-w-md">
          <AlertTriangle size={48} className="text-danger mx-auto mb-4" />
          <h3 className="text-text font-medium mb-2">{appName} {i18nT('components.appHost.encountered_an_error')}</h3>
          {/* Crash fallback: the app tree is already gone, so the hand-off loses
              nothing. The message is the whole visible error — the stack stays
              in the console and in the journal the hand-off carries; a second,
              hand-written `<p>` of error text would bypass the shared surface. */}
          <ErrorNotice
            askAgent
            testId="app-host-crash-error"
            className="mb-6 text-left"
            message={error.message || error.name}
          />
          <div className="flex gap-2 justify-center">
            <Btn onClick={onRetry}><RefreshCw size={14} /> {i18nT('components.appHost.retry')}</Btn>
            <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
          </div>
        </div>
      </div>
    </>
  )
}

// ---------------------------------------------------------------------------
// Not found / not enabled
// ---------------------------------------------------------------------------

function AppNotFound({ name }: { name: string }) {
  const navigate = useNavigate()
  return (
    <>
      <PageHeader title={i18nT('components.appHost.not_installed', { name })} />
      <div className="flex-1 flex items-center justify-center p-8">
        <div className="text-center">
          <div className="text-[48px] mb-4 opacity-20"><Package size={48} /></div>
          <p className="text-muted mb-4">{i18nT('components.appHost.install_it_from_apps_or_via_cli')}</p>
          <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
        </div>
      </div>
    </>
  )
}

/** The button leads to the app's own page under Apps, where its Enable control is:
 *  the Apps landing (Discover) has none, and a hidden builtin is not in Library. */
function AppDisabled({ app }: { app: AppHostProps['app'] }) {
  const navigate = useNavigate()
  return (
    <>
      <PageHeader title={appDisplayName(app)} />
      <div className="flex-1 flex items-center justify-center p-8">
        <div className="text-center max-w-md">
          <PowerOff size={48} className="text-muted mx-auto mb-4 opacity-30" />
          <p className="text-sm text-muted mb-4">{i18nT('components.appHost.enable_this_app_from_apps_to_use_it')}</p>
          <Btn onClick={() => navigate(`/apps/detail/${encodeURIComponent(app.name)}`)}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
        </div>
      </div>
    </>
  )
}

function AppUnavailable({ app }: { app: AppHostProps['app'] & { unavailable: { reason: string } } }) {
  const navigate = useNavigate()
  return (
    <>
      <PageHeader title={appDisplayName(app)} />
      <div className="flex-1 flex items-center justify-center p-8">
        <div className="max-w-md grid gap-4 justify-items-center">
          {/* A caught import error, so it renders through ErrorNotice; leaving this
              page loses nothing, so the agent hand-off is on. */}
          <ErrorNotice
            message={i18nT('pages.appDetailPage.unavailable_notice', { reason: app.unavailable.reason })}
            askAgent
          />
          <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
        </div>
      </div>
    </>
  )
}

function AppNoUI({ app }: { app: AppHostProps['app'] }) {
  const navigate = useNavigate()
  return (
    <>
      <PageHeader
        title={appDisplayName(app)}
        subtitle={appDescription({ name: app.name, description: app.manifest?.description, origin: app.origin, l10n: app.manifest?.l10n })}
      />
      <div className="flex-1 flex items-center justify-center p-8">
        <div className="text-center max-w-md">
          <div className="text-[48px] mb-4 opacity-20"><Bot size={48} /></div>
          <h3 className="text-text font-medium mb-2">{i18nT('components.appHost.agent_only_app')}</h3>
          <p className="text-sm text-muted mb-4">
            {i18nT('components.appHost.this_app_provides_agents_and_skills_but_no_visua')}
          </p>
          <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
        </div>
      </div>
    </>
  )
}

/** Terminal commands the person types verbatim, so they stay out of the catalog. */
const startupApproveCommand = (name: string) => `kirocrew app startup ${name}`
const startupRevokeCommand = (name: string) => `kirocrew app startup ${name} --revoke`

/** Shown in place of an app whose bundle the gateway replaced after this page imported it. */
function ReplacedBundleNotice() {
  return (
    <div className="flex-1 flex items-center justify-center p-8" data-testid="app-host-replaced-bundle">
      <div className="text-center max-w-md">
        <p className="text-sm text-muted mb-4">{i18nT('components.appHost.app_updated_reload_to_open')}</p>
        <Btn onClick={() => window.location.reload()}><RefreshCw size={14} /> {i18nT('components.appHost.reload_page')}</Btn>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// AppHost
// ---------------------------------------------------------------------------

function AppHostInner({ app, entry: entryOverride, active = true, keepAlive, onCrash, sessionKey, onFailure, suppressReload = false }: AppHostProps) {
  const navigate = useNavigate()
  const [resetKey, setResetKey] = useState(0)
  // Another app's page is kept running, hidden (`keptAppReloadHold.ts`): a window
  // reload would end its work, so replaced files show the reload notice instead.
  const holdReload = useReloadHeldFor(app.name)
  const [replacedWhileHeld, setReplacedWhileHeld] = useState(false)
  const holdReloadRef = useRef(holdReload)
  holdReloadRef.current = holdReload

  // Live reload: the gateway broadcasts app_reload when an app's files are
  // replaced (an install, update or Sync, or a dev-flagged app's ui/ edit), and
  // useWebSocket re-dispatches it as a window CustomEvent. We do a FULL PAGE
  // RELOAD rather than only bumping the entry-module import URL: cache-busting
  // just the entry leaves its statically imported dependency chunks pinned to
  // their original URLs, and the browser's ESM module map is keyed by URL, so
  // edits confined to a chunk would stay stale. A page reload re-fetches every
  // module (the app's assets are revalidated on each load, and served no-store
  // in dev mode), guaranteeing the latest bytes across the whole graph.
  // An automatic update (`unattended`) leaves a mounted app running: nobody asked
  // for it, and both the reload and the replacing notice would end what the page
  // is doing. A dismissible warning above the running app says it is out of date
  // instead. appBundleFreshness still records it, so the next mount loads the new files.
  const [updatedWhileOpen, setUpdatedWhileOpen] = useState(false)
  // The replacement count (appBundleFreshness) the person last dismissed the warning at.
  const dismissedAtRef = useRef(0)
  useEffect(() => {
    if (suppressReload) return
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail as { app?: string; unattended?: boolean } | undefined
      if (detail?.app !== app.name) return
      if (detail.unattended === true) setUpdatedWhileOpen(true)
      else if (holdReloadRef.current) setReplacedWhileHeld(true)
      else window.location.reload()
    }
    window.addEventListener('mc:app-reload', handler)
    return () => window.removeEventListener('mc:app-reload', handler)
  }, [app.name, suppressReload])

  // A hidden kept page's host runs with `suppressReload` and does not hear the
  // event; only an automatic update leaves such a page kept, so a replacement
  // recorded while it was hidden shows the same warning when it is on screen again.
  // A startup mount never leaves `suppressReload` and shows nothing. A warning the
  // person dismissed comes back only for a replacement made after the dismissal.
  const wasSuppressedRef = useRef(suppressReload)
  useEffect(() => {
    if (wasSuppressedRef.current && !suppressReload && appBundleReplacementCount(app.name) > dismissedAtRef.current) {
      setUpdatedWhileOpen(true)
    }
    wasSuppressedRef.current = suppressReload
  }, [app.name, suppressReload])

  // The document's CSP is fixed at load. A declared frame origin the gateway
  // admitted later (the app was enabled, trusted or approved since) is refused here
  // until a reload, so a refusal of an approved one asks the owner to refresh the
  // page; one still waiting for approval points to the details page instead, since a
  // reload would be refused again. Neither acts by itself: the page may hold input
  // the owner has not saved.
  const frameSourcesKey = (app.manifest?.ui?.frameSources || []).join(' ')
  const [blockedFrameOrigin, setBlockedFrameOrigin] = useState('')
  const blockedFrameNeedsApproval = !!blockedFrameOrigin && !!app.frameSourcesGrant?.staged.includes(blockedFrameOrigin)
  useEffect(() => {
    if (!frameSourcesKey) return
    const declared = frameSourcesKey.split(' ')
    const onViolation = (e: SecurityPolicyViolationEvent) => {
      const origin = refusedDeclaredOrigin(e, declared)
      if (origin) setBlockedFrameOrigin(origin)
    }
    document.addEventListener('securitypolicyviolation', onViolation)
    return () => document.removeEventListener('securitypolicyviolation', onViolation)
  }, [frameSourcesKey])

  const entry = entryOverride || app.manifest?.ui?.entry
  const permissions = app.manifest?.permissions || {}
  const allowedApi = permissions.api || []
  const allowedEvents = permissions.events || []
  const bundlePath = withBase(`/apps/${app.name}/ui/${entry}`)

  // This document imported the app's bundle and the gateway has since replaced
  // its files while no host showed it. Importing again would return the module
  // already loaded, so this mount reloads the window, as the handler above does.
  // Read once per mount or retry, never per render: a host already showing the app
  // keeps showing it when an unsaved-changes prompt cancels the handler's reload.
  // `bundlePath` is not a key here or on LazyApp below: an updated record may name
  // another entry, and swapping to it would end what the running page is doing.
  //
  // A startup mount (`suppressReload`) never takes this path: its import URL is
  // the approval-pinned `startup:<digest>/` prefix, so a replacement the owner
  // re-approves arrives as a new digest -> a new key (StartupModules) -> a fresh
  // host whose URL imports the new bytes, and the stale-module problem this
  // guards against cannot arise. Treating it as replaced would strand the
  // re-approved module behind ReplacedBundleNotice with no reload to clear it.
  const bundleReplaced = useMemo(
    () => !suppressReload && appBundleReplacedSinceImport(app.name),
    [app.name, resetKey] // eslint-disable-line react-hooks/exhaustive-deps
  )
  useEffect(() => {
    if (suppressReload || holdReloadRef.current) return
    if (bundleReplaced) window.location.reload()
  }, [bundleReplaced, suppressReload])

  // Dynamically import the app bundle. Keyed on resetKey so retry works.
  const LazyApp = useMemo(
    () => lazy(() => {
      noteAppBundleImport(app.name)
      // A startup mount never reloads the page, so a missing registry chunk must
      // not either: it fails here instead and `onFailure` contains it.
      return importAppBundle(bundlePath, { demanded: !suppressReload }).catch(async err => {
        // eslint-disable-next-line no-console -- surface bundle load failures for debugging
        console.error('[AppHost] Failed to load %s from %s:', app.name, bundlePath, err)
        if (onFailure) {
          onFailure(err)
          return { default: () => null }
        }
        // A rejected import() carries no status or body, so the gateway's refusal
        // of an app whose files changed since its startup approval (a 409 with a
        // remedy) would reach the person as a bare import error.
        const approvalRefused = (await appStartupRefusal(bundlePath)) !== null
        // Return a module with a default export that shows the error
        return {
          default: () => (
            <div className="flex-1 flex items-center justify-center p-8">
              <div className="text-center max-w-md">
                <AlertTriangle size={48} className="text-danger mx-auto mb-4" />
                <h3 className="text-text font-medium mb-2">{i18nT('components.appHost.failed_to_load')} {appDisplayName(app)}</h3>
                {/* Bundle load failure: nothing rendered yet, so the hand-off loses nothing. */}
                <ErrorNotice
                  askAgent
                  testId="app-host-load-error"
                  className="mb-4 text-left"
                  message={approvalRefused
                    ? i18nT('components.appHost.startup_approval_changed', {
                      approve: startupApproveCommand(app.name),
                      revoke: startupRevokeCommand(app.name),
                    })
                    : errMessage(err) || String(err)}
                  footer={approvalRefused
                    // An approval reaches a tab only on its next load, and a failed
                    // module import can stay in this document's module map.
                    ? <Btn onClick={() => window.location.reload()}><RefreshCw size={14} /> {i18nT('components.appHost.reload_page')}</Btn>
                    : undefined}
                />
                <Btn onClick={() => navigate('/apps')}><ArrowLeft size={14} /> {i18nT('components.appHost.apps')}</Btn>
              </div>
            </div>
          ),
        }
      })
    }),
    [app.name, resetKey] // eslint-disable-line react-hooks/exhaustive-deps
  )

  // WebSocket event subscription bridge
  // TODO: Apps currently only receive CustomEvents; integrate WebSocket subscription when app event forwarding is implemented.
  const subscribeFn = useCallback((event: string, cb: (data: unknown) => void) => {
    // For now, use a simple CustomEvent bridge.
    // Apps subscribe to events, and the host's WebSocket handler dispatches them.
    const handler = (e: Event) => cb((e as CustomEvent).detail)
    window.addEventListener(`mc:app:${event}`, handler)
    return () => window.removeEventListener(`mc:app:${event}`, handler)
  }, [])

  const navigateFn = useCallback((path: string) => navigate(path), [navigate])
  // Signals only the slots the app's APPROVED event declarations admit.
  const slotPush = useAppSlotPush(
    app.name,
    grantedEvents(allowedEvents, app.approvedGrants ? (app.approvedGrants.events ?? []) : null),
  )

  // Kept explicit rather than relying on the SDK's default, which is byte-identical:
  // `AppHostCoverage` asserts this bridge's behaviour at the surface that owns it,
  // and moving the assertion elsewhere to delete three lines is a bad trade.
  const notifyFn = useCallback((message: string, opts?: { type?: 'info' | 'success' | 'error' }) => {
    // Dispatch to host notification system
    window.dispatchEvent(new CustomEvent('mc:notify', { detail: { message, ...opts } }))
  }, [])

  // A side-panel tab (`entry` override) is not the page a guide opens.
  const guideRoot = !entryOverride

  return (
    <AppErrorBoundary appName={app.name} onReset={() => setResetKey(k => k + 1)} onFailure={onFailure} onCrash={onCrash}>
      <AppApiProvider
        appName={app.name}
        appDisplayName={appDisplayName(app)}
        appVersion={app.manifest?.version || app.version}
        appUpdate={app.update}
        // Provenance verbatim from `GET /api/apps`, which is the one claim an app
        // cannot forge: `builtin` is assigned only by register_builtin_apps() and
        // is refused on the self-registration path. Anything else is external, and
        // `useTrustedAppId()` refuses it a host-owned state namespace — an app
        // that self-registers under a builtin's NAME must not inherit its keys.
        origin={app.origin === 'builtin' ? 'builtin' : 'external'}
        allowedApiPaths={allowedApi}
        allowedEvents={allowedEvents}
        approvedBrowserVerbs={app.browserGrant?.approved}
        appEnabled={app.enabled}
        active={active}
        subscribeFn={subscribeFn}
        navigateFn={navigateFn}
        notifyFn={notifyFn}
        sessionKey={sessionKey}
        slotPush={slotPush}
      >
        {/* No agent hand-off: it navigates away and unmounts the app, whose own
            page may hold input it has not saved. The fix is a refresh the owner starts. */}
        <ErrorNotice
          impact="partial"
          testId="app-host-frame-blocked"
          className="m-3"
          message={!blockedFrameOrigin ? '' : blockedFrameNeedsApproval
            ? i18nT('components.appHost.frame_needs_approval', { origin: blockedFrameOrigin })
            : i18nT('components.appHost.frame_blocked_refresh', { origin: blockedFrameOrigin })}
          onDismiss={() => setBlockedFrameOrigin('')}
          footer={blockedFrameNeedsApproval
            ? <Btn onClick={() => navigate(`/apps/detail/${encodeURIComponent(app.name)}`)}>{i18nT('components.appHost.open_app_details')}</Btn>
            : <Btn onClick={() => window.location.reload()}><RefreshCw size={14} /> {i18nT('components.appHost.reload_page')}</Btn>}
        />
        {/* Not in a desktop window (`onFailure`): a click on an overlay outside the
            app's own hit regions goes to the desktop, so no button here would act. */}
        <StatusNotice
          testId="app-host-updated-notice"
          className="m-3"
          message={updatedWhileOpen && !onFailure && !bundleReplaced && !replacedWhileHeld ? i18nT('components.appHost.app_updated_reload_to_open') : ''}
          onDismiss={() => {
            dismissedAtRef.current = appBundleReplacementCount(app.name)
            setUpdatedWhileOpen(false)
          }}
          footer={<Btn className="mt-2" onClick={() => window.location.reload()}><RefreshCw size={14} /> {i18nT('components.appHost.reload_page')}</Btn>}
        />
        {/* Delayed and shaped: nothing for the first 300 ms, then the layout the
            manifest declares in `ui.loading` (default "page"). See AppLoadingFallback. */}
        {/* `ui.loading` describes the app's routed page. A side-panel tab mounts
            its own bundle (`entry` override) in a narrow panel, so it keeps the
            default shape rather than borrowing the page's rail or split. */}
        <Suspense fallback={onFailure ? null : <AppLoadingFallback appName={appDisplayName(app)} appId={app.name} loading={entryOverride ? undefined : app.manifest?.ui?.loading} />}>
          {/* A replaced bundle is never imported again. The notice shows while the
              window reloads, and stays with a way to retry when a page's
              unsaved-changes prompt cancels that reload. */}
          {bundleReplaced || replacedWhileHeld ? <ReplacedBundleNotice /> : (
            <KeepAliveContext.Provider value={keepAlive ?? null}>
              {/* Only the routed page on screen may claim a card's chat links:
                  a side-panel tab, a startup module and a desktop window mount
                  an `entry` override, and a kept page is hidden while inactive. */}
              <ChatLinkClaimContext.Provider value={guideRoot && active}>
                {/* The guide's root for the routed page (`guide/appTargets.ts`).
                    `display: contents` draws no box of its own, so the app's own
                    elements lay out exactly as they would without it. */}
                {guideRoot ? <div style={GUIDE_ROOT_STYLE} {...guideAppRootProps(app.name)}><LazyApp /></div> : <LazyApp />}
              </ChatLinkClaimContext.Provider>
            </KeepAliveContext.Provider>
          )}
        </Suspense>
      </AppApiProvider>
    </AppErrorBoundary>
  )
}

export default function AppHost({ app, entry, active, keepAlive, onCrash, sessionKey, requestedName, onFailure, suppressReload }: AppHostProps) {
  // Guard: not installed
  if (!app) return <AppNotFound name={requestedName || 'unknown'} />
  // Guard: disabled
  if (app.enabled === false) return <AppDisabled app={app} />
  // Guard: skipped at boot. Its bundle may load, but every route behind it is missing.
  if (app.unavailable) return <AppUnavailable app={{ ...app, unavailable: app.unavailable }} />
  // Guard: no UI bundle. An explicit `entry` (a panel-tab body) is its own
  // bundle, so it does not require the app to also declare a routed `ui.entry`.
  if (!entry && !app.manifest?.ui?.entry) return <AppNoUI app={app} />

  return <AppHostInner app={app} entry={entry} active={active} keepAlive={keepAlive} onCrash={onCrash} sessionKey={sessionKey} onFailure={onFailure} suppressReload={suppressReload} />
}
