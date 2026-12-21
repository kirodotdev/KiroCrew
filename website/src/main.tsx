// The look-preview frame's fences (utils/lookPreviewBoot.ts). Must stay the
// very first import: ES modules evaluate in import order, and this has to run
// before any module -- the base-path shim and the extension root included --
// touches storage, fetch or a socket. (A relayed remote pane's opaque-origin
// stand-ins, lib/opaqueOriginShim.ts, run before even this: the relay injects
// them as the shell's first classic script, vendor/opaque-origin-shim.js.)
import './utils/lookPreviewBoot'
// Base-path transport shims (sub-path builds only) run before any module that
// could capture `fetch`. A no-op in the stock build. See ./lib/basePath.ts.
import './lib/installBasePath'
// Extension composition root — the one file a downstream edition owns. Imported
// before store/providers/App so seam registrations run before render.
// Empty in the stock build. See website/src/extensions.ts.
import './extensions'
import { startMemoryWatch } from './lib/memoryWatch'
// Side effect only: when the slow frame log is on (Settings > Developer > Debug
// tools), it starts here so it sees the page load. Off, it creates no observer.
import './dev/slowFrameLog'
import React, { StrictMode, Suspense, lazy, startTransition } from 'react'
import { createRoot } from 'react-dom/client'
import { withCommitProfiler, installCommitProfilerConsoleApi } from './lib/commitProfiler'
import { Provider } from 'react-redux'
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { store } from './store'
import { BrandingProvider } from './hooks/useBranding'
import { ProviderProvider } from './providers'
import { ThemeProvider } from './hooks/useTheme'
import { UIModeProvider } from './hooks/useUIMode'
import ThemeExperienceLayer from './components/ThemeExperienceLayer'
import { NavigationLeaveGuardProvider, NavigationBackGuard } from './components/NavigationLeaveGuard'
import { RouteHistoryTracker } from './components/NavHistoryArrows'
import { StandaloneRouteRecorder } from './components/StandaloneRouteRecorder'
import { restoreStandaloneLastRoute } from './lib/standaloneLastRoute'
import { initRum } from './rum'
import { isEmbeddedPane } from './lib/embedded'
import { isEmbeddableHubOrigin } from './lib/tunnelOrigin'
import { BASE_PATH, appPathname, isRelayedPane } from './lib/basePath'
import { mirrorPaneDrafts, seedPaneDrafts } from './lib/paneDraftMirror'
import { appPopoutRouterBasename } from './utils/appPopoutRoute'
import { desktopWindowBridge, desktopWindowTarget } from './desktopWindow/desktopWindowTarget'
// i18n must initialize before the first render — a component rendering ahead of
// init would emit its bare translation key instead of text. The `/lazy` entry
// fetches a non-English catalog on demand; plain `./i18n` has no loader, so
// importing it here would render English for every user whatever they picked.
import { ensureCatalog, i18next, initI18n, isCatalogChunkError } from './i18n/lazy'
import { isSpeculativeTerminalChunkError } from './components/terminalSessions'
import { isSpeculativeAppRegistryChunkError } from './components/appRegistryPrefetch'
import { isSpeculativePublishPanelChunkError } from './components/publishPanelLoad'
import { isSpeculativeNotificationSheetChunkError } from './components/notifications/notificationSheetLoad'
import { isUnpromptedChunkError } from './components/unpromptedChunkLoads'
import { isGuideEngineChunkError } from './guide/guideEngineLoader'
import { isKatexChunkError } from './components/markdown/lazyKatex'
import { DEFAULT_LANGUAGE } from './i18n/languages'
import { LanguageProvider } from './i18n/LanguageProvider'
import { AppMotionConfig } from './AppMotionConfig'
import App from './App'
import { queryClient } from './api/queryClient'
import ErrorBoundary from './components/ErrorBoundary'
import DashboardBootstrap from './components/DashboardBootstrap'
import { installPageZoomSuppression } from './utils/pageZoom'
import { installStaleShellHeal } from './lib/staleShellHeal'
import { installScrollReveal } from './lib/scrollReveal'
import { installSwConnectedProbe } from './lib/swConnectedProbe'
import { captureSafeReload, reloadKeepingSafe } from './lib/safeReload'
import { failedChunkUrl, runningEntryScript, settleReloadBudget, takeReload, watchChunkLoaded } from './lib/preloadReloadBudget'
import { captureUrlToken } from './lib/urlToken'
import {
  hasUnreconciledKeys,
  hydrateUiPrefs,
  needsHydrate,
  reconcileNewDurableKeys,
  startUiPrefsSync,
} from './lib/uiPrefs'
import './index.css'
import './styles/cli-mode.css'
import './styles/message-font-size.css'
import './styles/crew-notes.css'
// The shared-modules registry for app bundles loads with the first app bundle
// (components/appBundleImport.ts), not here: it holds every lucide icon.

// Initialize RUM as early as possible
initRum(__APP_VERSION__)

// Seeded from localStorage (written by the inline bootstrap in index.html) so
// the very first paint is already in the right language; LanguageProvider then
// reconciles against the server-authoritative config value.
initI18n()
// The active language's catalog is its own chunk. Fetch it now, in parallel with
// the rest of boot, and hold the first render until it settles (see boot()).
// `ensureCatalog` bounds that wait, so a stalled chunk renders English rather
// than leaving #root empty. English resolves immediately.
//
// `initI18n()` has already set the stored language, so when the fetch fails the
// store holds English under a non-English `i18next.language`. Resolving to
// English before the first render keeps the two in agreement: the page renders
// English and says so. LanguageProvider's mount effect then asks for the stored
// language again through `changeLanguage`, which retries the fetch and switches
// only if it succeeds. Never rejects, so boot() needs no failure branch.
const catalogReady = ensureCatalog(i18next.language).then(async (loaded) => {
  if (!loaded && i18next.language !== DEFAULT_LANGUAGE) {
    await i18next.changeLanguage(DEFAULT_LANGUAGE)
  }
})

// Page zoom is off on touch: the shell is an application, not a document. The
// viewport meta and the root `touch-action` cover Blink/Gecko; this covers
// WebKit, which ignores both for user gestures. Installed before render so the
// very first pinch is already suppressed. See utils/pageZoom.ts.
installPageZoomSuppression()
// Detect and break out of a stale service-worker shell (see the module doc).
installStaleShellHeal()
// Scrollbars show only while a box is scrolling: the reveal rules in index.css
// key on the attribute this sets. Before render, so the first scroll counts.
installScrollReveal()

// Answer the service worker's push probe from the live connection state, so a
// push is shown as an OS banner unless this tab is actually receiving notes.
installSwConnectedProbe(() => store.getState().dashboard.connected)
// A crash-recovery reload must not reopen the chat that crashed it. Read (and
// strip) `?safe=1` before the router sees the URL. See lib/safeReload.ts.
captureSafeReload()

// Give the stale-chunk reload below its whole budget again once this load
// proves the last reload worked (lib/preloadReloadBudget.ts).
// One id per page load: Resource Timing's origin of this document.
const preloadPageId = String(performance.timeOrigin)
settleReloadBudget({ store: () => sessionStorage, entry: runningEntryScript(), page: preloadPageId, watchChunkLoaded })

// Auto-recover from stale lazy-chunk errors after a frontend rebuild.
// Vite fires `vite:preloadError` on window when a dynamic import() of a
// hashed chunk 404s -- this happens when a tab loaded an old entry bundle
// before a rebuild, then lazy-loads a page whose hash has since changed
// (e.g. "Failed to fetch dynamically imported module: .../SomePage-<hash>.js").
// Reloading pulls the fresh index.html + chunk map, which self-heals the tab.
// Guarded in sessionStorage (lib/preloadReloadBudget.ts) so a genuinely-missing
// chunk (persistent 404) can't trigger an infinite reload loop.
window.addEventListener('vite:preloadError', (event) => {
  // Chromium and Firefox include the failed import URL in the Error message.
  // Suppress only known catalog chunks; URL-less errors keep the normal reload path.
  const preloadError = (event as Event & { payload?: unknown }).payload
  if (isCatalogChunkError(preloadError)) return
  // A hover or idle preload of the terminal is not worth a reload over unsaved work.
  if (isSpeculativeTerminalChunkError(preloadError)) return
  // Nor is a hover or startup-mount load of the app registry (appRegistryPrefetch.ts).
  // Cancelled so Vite does not rethrow it; the load sees the failure itself.
  if (isSpeculativeAppRegistryChunkError(preloadError)) { event.preventDefault(); return }
  // Nor is the artifact page's idle warm-up of its publish panel (publishPanelLoad.ts).
  if (isSpeculativePublishPanelChunkError(preloadError)) { event.preventDefault(); return }
  // Nor is the notification sheet's idle warm-up of its feed (notificationSheetLoad.ts).
  if (isSpeculativeNotificationSheetChunkError(preloadError)) { event.preventDefault(); return }
  // Nor is a part an agent or a startup app mounts unasked (unpromptedChunkLoads.ts).
  if (isUnpromptedChunkError(preloadError)) { event.preventDefault(); return }
  // Nor is the guide engine, loaded when a guide arrives (guideEngineLoader.ts).
  if (isGuideEngineChunkError(preloadError)) return
  // Nor is KaTeX: math stays TeX source and the next math block retries (lazyKatex.ts).
  if (isKatexChunkError(preloadError)) { event.preventDefault(); return }
  // Bail (let the error surface via ErrorBoundary) if we reloaded very recently,
  // or have reloaded too many times in a row without a load that proved the
  // reload worked, or cannot count the reload (lib/preloadReloadBudget.ts).
  const page = { entry: runningEntryScript(), chunk: failedChunkUrl(preloadError, window.location.href), id: preloadPageId }
  if (!takeReload(() => sessionStorage, Date.now(), page)) return
  // Prevent Vite from throwing the unhandled preload error before we reload.
  event.preventDefault()
  // Keep a crash-recovery load safe across this reload (see lib/safeReload.ts).
  reloadKeepingSafe()
})

// Accessibility: runtime DOM scanning in dev mode (logs violations to console)
if (import.meta.env.DEV) {
  // The `meta-viewport` rule is deliberately NOT waived, even though this shell ships
  // `maximum-scale=1, user-scalable=no` and axe therefore reports a critical WCAG 1.4.4
  // finding on every dev render. A waiver was written and removed; do not re-add one.
  // The finding is not noise — it is the only recurring reminder that suppressing page
  // zoom is an accessibility trade nobody has yet accepted in writing, and "nobody can
  // action it" was wrong: it is a decision, and a decision stays owed.
  // See the page-zoom row in website/docs/page-layout.md for the policy.
  import('react-dom').then(ReactDOM => import('@axe-core/react').then(axe => axe.default(React, ReactDOM, 1000)))
}

// Warm the Pierre code/diff renderer while the tab is idle: loading the chunk
// creates the module-level highlight worker pool, so the first code surface a
// user opens paints immediately instead of paying chunk + worker + grammar
// startup on click.
//
// NOT in an embedded remote-instance pane. Each warm pane is a full copy of this
// SPA in its own realm, and every realm that evaluates PierreImpl spawns
// PIERRE_WORKER_POOL_SIZE workers, each loading its own highlighter bundle + WASM
// regex engine. With a warm-set cap that tracks the connected crews (automatic,
// bounded at 8) that is 4 workers x up to 8 panes eagerly-spawned in one renderer
// process, and the background panes paint
// nothing, so most of them buy no responsiveness at all. Observed consequence: the
// renderer accumulated 20 DedicatedWorker threads and was killed by a V8 fatal
// abort raised on one of them, taking the whole window black.
//
// Panes are not left slower than before in any case a user can see: the lazy
// import in pierre/index.tsx still creates the pool on the first real code
// surface, so a pane the user actually opens a diff in pays exactly the
// pre-warm cost it used to pay on click.
const idle: (cb: () => void) => void =
  typeof requestIdleCallback === 'function' ? cb => requestIdleCallback(cb) : cb => setTimeout(cb, 2000)
if (!isEmbeddedPane()) {
  idle(() => { import('./pierre/PierreImpl').catch(() => { /* warmed on first use instead */ }) })
}

// Sample this renderer's memory trajectory so a V8 cage OOM has a before, not
// just an after. Reports V8 external memory (backing stores + external strings),
// which is where EVERY ArrayBuffer lands regardless of which API created it --
// unlike the constructor wrap this replaces, which saw one of ~25 allocation
// paths in one realm. Cheap (four integers per 5s), and no-ops when there is no
// main process to report to (a plain-browser dashboard).
startMemoryWatch('main')

// Debug-only, and inert unless explicitly armed with ?profile=commits. When
// disarmed withCommitProfiler returns the children untouched, so no Profiler
// element enters the tree on a normal load.
installCommitProfilerConsoleApi()

// The installed web app opens at the manifest's `/`; reopen the page it last
// showed instead (#29497). Before the router mounts, so it reads the new URL.
// A browser tab is left alone. See lib/standaloneLastRoute.ts.
restoreStandaloneLastRoute()

const appTree = (
  <StrictMode>
    <ErrorBoundary root scope="app-shell">
      <QueryClientProvider client={queryClient}>
        <Provider store={store}>
          <LanguageProvider>
            <ThemeProvider>
              <UIModeProvider>
                <ThemeExperienceLayer />
                <NavigationLeaveGuardProvider>
                  {/* The build base, plus `/popout/app` when this document is an
                      app pop-out window: the apps inside then see their own
                      dashboard paths (see utils/appPopoutRoute.ts). Read once
                      at load, like the shell's own popout-ness. */}
                  <BrowserRouter basename={appPopoutRouterBasename(window.location.pathname, BASE_PATH)}>
                    {/* Inside the router (it navigates) and outside the routes
                        (it must survive every route change). Renders nothing,
                        and stays out of the history stack entirely until a page
                        publishes work at stake. */}
                    <NavigationBackGuard />
                    {/* Same placement contract as the guard above: inside the
                        router so it sees every navigation, outside the routes so
                        no route change unmounts it. Feeds the position store the
                        top-bar arrows and the ⌘/Ctrl+←/→ chords read. */}
                    <RouteHistoryTracker />
                    <StandaloneRouteRecorder />
                    <Routes>
                      <Route
                        path="*"
                        element={(
                          <BrandingProvider>
                            <ProviderProvider>
                              <DashboardBootstrap>{withCommitProfiler('app', <App />)}</DashboardBootstrap>
                            </ProviderProvider>
                          </BrandingProvider>
                        )}
                      />
                    </Routes>
                  </BrowserRouter>
                </NavigationLeaveGuardProvider>
              </UIModeProvider>
            </ThemeProvider>
          </LanguageProvider>
        </Provider>
      </QueryClientProvider>
    </ErrorBoundary>
  </StrictMode>
)

// A window the desktop shell hosts for an app mounts only that app's declared
// module, never the dashboard (desktopWindow/DesktopWindowRoot.tsx). It is a
// lazy chunk so the dashboard's own chunk graph does not carry it, and a chunk
// that fails to load closes the window rather than leaving it unrevealed.
const desktopTarget = desktopWindowTarget(appPathname())
const DesktopWindowRoot = lazy(() =>
  import('./desktopWindow/DesktopWindowRoot').catch((err: unknown) => {
    // eslint-disable-next-line no-console -- the window is never revealed, so the log is the only trace
    console.error('[DesktopWindow] could not load the window host:', err)
    if (desktopTarget) desktopWindowBridge(desktopTarget)?.close()
    return { default: () => null }
  }),
)
const rootTree = desktopTarget
  ? <Suspense fallback={null}><DesktopWindowRoot target={desktopTarget} /></Suspense>
  : appTree

// Restore the host-side backup of the renderer's own settings BEFORE the first
// render, on any profile that has never successfully reached the host — a fresh
// browser profile, a moved dashboard port (localStorage is per-origin), or a
// relocated Electron userData directory. That is the case where the user would
// otherwise see every setting back at its default and conclude the upgrade ate
// them. Keyed on "never synced" rather than "no settings present" so a boot whose
// fetch failed retries on the next one instead of forfeiting the restore.
//
// When something WAS restored we reload rather than render. Restoring before the
// first render is not enough on its own: static imports are evaluated before any
// statement here, so a store that reads its key at module scope (e.g.
// hooks/useBottomTerminal.ts) has already captured the pre-restore value, and its
// first write would persist that stale copy back over what we just restored. A
// reload is the one move that is correct for every module-scope reader, present
// and future, without a per-store re-init hook a new store would silently miss.
// It costs one extra load on a fresh profile and cannot loop: hydrateUiPrefs
// records the synced marker, so the next boot does not hydrate, and even with
// that write dropped the second pass finds the keys present and restores nothing.
//
// Sync starts ONLY once this profile knows the host's state — i.e. the GET landed,
// which is what clears needsHydrate(). If the fetch failed we render but do NOT
// sync: the local keys at that moment are whatever the defaults-persisting hooks
// just wrote, and uploading those would overwrite the very backup the failed
// restore was trying to read. No sync means no backup for this session and the
// next boot retries the restore. The asymmetry is deliberate — losing one
// session's backup is recoverable, overwriting the host's copy is not.
//
// A profile that has synced pays nothing: needsHydrate() is a synchronous
// localStorage read, so the usual launch renders on the same tick as before. The
// first-time path is bounded by hydrateUiPrefs' own timeout, and a gateway that
// never answers renders defaults rather than hanging the boot. See lib/uiPrefs.ts.

// Embedded panes only: tell the parent this bundle EXECUTED, before React renders
// anything. The parent's pane journal records `boot` for it. Without this line a
// pane that loads its shell (a 200 the parent can see) and then never announces
// `mc-embedded-ready` is indistinguishable from one whose bundle never ran; with
// it the parent can tell "the entry ran but App/its bridge never mounted" from
// "no JavaScript of ours ever executed in that frame". `stage` names how far
// this file got. Wildcard target is safe: the payload carries no data and the
// parent validates the origin. See EmbeddedHostBridge for the ready half.
function announceBoot(stage: string): void {
  if (!isEmbeddedPane()) return
  try {
    // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
    window.parent?.postMessage({ type: 'mc-embedded-boot', v: 1, stage }, '*')
  } catch {
    /* no parent reachable — the ready announce carries its own retries */
  }
}
announceBoot('entry')
// Tells the shell's boot-module reload in index.html that this entry and its
// whole static import graph ran, so a module-script error it saw belongs to
// something the app does not need, and reloading would only repeat the load.
;(window as Window & { __kcBootEntryRan?: boolean }).__kcBootEntryRan = true

// (See the block above announceBoot for why the first-time boot may reload.)
function boot(startSync: boolean): void {
  // The sign-in token leaves the address bar before any screen renders, the
  // first-run setup gate included. Not earlier: the prefs-restore reload below
  // must still carry it, or the reloaded page loses a signed link's prompt.
  captureUrlToken()
  // catalogReady never rejects: a failed catalog fetch renders English (see its
  // definition for how the language is reconciled first).
  void catalogReady.then(() => {
    announceBoot('render')
    // The first render reads the display keys; index.html's early theme boot
    // stops seeding them from here on (see its head script).
    ;(window as Window & { __mcAppRendering?: boolean }).__mcAppRendering = true
    const rootEl = document.getElementById('root')!
    const root = createRoot(rootEl)
    // The first render of the whole app is one long task when it runs
    // synchronously. As a transition React renders it in slices and yields
    // to the browser between them. Nothing is on screen to keep responsive yet,
    // so the only visible effect is that this render no longer blocks input.
    startTransition(() => { root.render(<AppMotionConfig>{rootTree}</AppMotionConfig>) })
    if (startSync) startUiPrefsSync()
  })
}

function start(): void {
  if (isRelayedPane()) {
    // A relayed pane's storage is an in-memory stand-in that starts empty on every
    // load, so the reload the paths below take after a restore would hydrate and
    // reload again forever. It restores the remote's preferences once into that
    // storage and boots without a reload or a sync (the relay denies the write).
    // shortcut: a preference a module read at import time keeps its default here
    // until the pane is opened directly; restore before those imports to upgrade.
    // Its unsent drafts come back from the host first (paneDraftMirror), so the
    // composer reads them on mount, and every later change is mirrored back.
    void seedPaneDrafts()
      .then(() => { mirrorPaneDrafts(); return hydrateUiPrefs() })
      .then(() => boot(false), () => boot(false))
  } else if (needsHydrate()) {
    void hydrateUiPrefs().then(
      (restored) => {
        if (restored > 0) reloadKeepingSafe()
        else boot(!needsHydrate())
      },
      () => boot(false),
    )
  } else if (hasUnreconciledKeys()) {
    // A WARM profile whose build upgrade added keys to DURABLE_PREF_KEYS: read
    // the host's copy of the new keys before the first flush may run, or a
    // default a hook persists on mount would overwrite the value another origin
    // backed up (growth-gap issue 9491). Same shape as the cold path above --
    // reload when something was written locally (module-scope readers already
    // captured the pre-restore value), and do NOT sync after a failure (the
    // next boot retries; flushing unreconciled keys is the clobber itself).
    // Runs once per allowlist growth, not per boot: success records the roster.
    void reconcileNewDurableKeys().then(
      (restored) => {
        if (restored > 0) reloadKeepingSafe()
        else boot(restored === 0)
      },
      () => boot(false),
    )
  } else {
    boot(true)
  }
}

// A loopback pane (a remote crew in another dashboard, on its own port) keeps
// its drafts in its own storage, and mirrors them to the hub as a relayed pane
// does: a reconnect that moves the forward to another port opens a new origin
// with empty storage, and the copy brings the unsent text back. Only keys this
// document lacks are seeded, so the pane's own copy wins.
const loopbackHost = isEmbeddedPane() && !isRelayedPane() ? referrerOrigin() : ''
if (loopbackHost) {
  void seedPaneDrafts(window, undefined, { host: loopbackHost, onlyMissing: true })
    .then(() => { mirrorPaneDrafts(window, undefined, { host: loopbackHost }) })
    .then(start, start)
} else {
  start()
}

// The hub that framed this pane, and only a loopback one (the set a pane relays
// to): drafts never go to a framer outside it.
function referrerOrigin(): string {
  try {
    const origin = document.referrer ? new URL(document.referrer).origin : ''
    return isEmbeddableHubOrigin(origin) ? origin : ''
  } catch { return '' }
}
