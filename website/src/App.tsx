import { useState, createContext, lazy, memo, Suspense } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { useAppSelector } from './store'
// Side-effect: registers every built-in surface in the registry, ahead of every
// module below that reads it (`shell/nav/navItems.ts` computes `NAV_ITEMS`).
import './surfaces/builtins'
import { surfaceLabel } from './surfaces/registry'
import AgentSwitchNoticeBanner from './components/AgentSwitchNoticeBanner'
import ConnectionBanner from './components/ConnectionBanner'
import { GuideProvider } from './guide/GuideContext'
import { metricColor } from './utils/metricColor'
import { railWidthFor } from './hooks/useRailWidth'
import { FOCUS_INSET } from './hooks/useFocusMode'
import { OVERLAY_Z_MAX, THEME_DECOR_BEHIND_SLOT_ID, THEME_DECOR_SLOT_ID, registerThemeDecorBehindSlot, registerThemeDecorSlot, useThemeDecorSlot } from './lib/themeDecorLayer'
import RegisteredThemeOverlays from './shell/RegisteredThemeOverlays'
import { isFullScreenExitHint } from './utils/agentSwitchFeedback'
import { ZoomProvider } from './hooks/ZoomProvider'
import { MetricsCard } from './shell/topbar/metricsReadout'
import { Compass, KeyRound, LayoutGrid, SquareTerminal, Search as SearchIcon } from 'lucide-react'
import { FirstRunChapters } from './shell/boot/firstRun'
import { useFirstRunSignInHeld } from './components/FirstRunSignInHold'
import { MobileConnectDialog } from './components/mobileConnect'
import { isMacElectron, isWinElectron, isLinuxFramelessElectron } from './lib/electron'
import ChatPage from './pages/ChatPage'
import PopoutFrame from './pages/PopoutFrame'
import TerminalPopoutFrame from './pages/TerminalPopoutFrame'
import CrewPopoutFrame from './pages/CrewPopoutFrame'
import { CREW_POPOUT_ROUTE } from './lib/crewPopout'
import AppPopoutFrame, { AppPopoutHardExit } from './pages/AppPopoutFrame'
import { PermissionGuideHardExit } from './pages/desktop-agent/permissionGuideHandoff'

import ErrorBoundary from './components/ErrorBoundary'
import DecisionTrayMount from './decisionCards/tray/DecisionTrayMount'
import { KeptAppPagesProvider } from './components/KeptAppPages'
import { Lightbox } from './components/MarkdownRenderer'
const GoLinkPage = lazy(() => import('./guide/GoLinkPage'))
const ConnectPage = lazy(() => import('./pages/ConnectPage'))
const SessionsPage = lazy(() => import('./pages/SessionsPage'))
// Lazy: /members is a standalone surface not needed at startup, and the main
// chunk sits at its size budget — the import() boundary keeps the page (and
// its drawer/roster tree) out of the initial bundle.
const MembersPage = lazy(() => import('./pages/members/MembersPage'))
// The guide pill renders only once a guide is offered; keep it off the entry chunk.
const GuideLayer = lazy(() => import('./guide/GuideLayer'))
// App-contributed link previews (`contributes.linkPreviews`): hover detection only;
// an app's module loads on the first hover of one of its links.
const LinkPreviewLayer = lazy(() => import('./linkPreview/LinkPreviewLayer'))
// App startup modules (`ui.startup`): each admitted app's component, on every route.
const StartupModules = lazy(() => import('./components/StartupModules'))
// App-contributed message actions (`contributes.messageActions`): a More-menu row per
// approved action; an app's module loads only when its row is clicked.
const MessageActionLayer = lazy(() => import('./messageActions/MessageActionLayer'))
// App-contributed link opening (`contributes.linkOpen`): click detection only; an
// app's module loads when the user chooses to open a link in it.
const LinkOpenLayer = lazy(() => import('./linkOpen/LinkOpenLayer'))
const ExternalOpenFailedNotice = lazy(() => import('./components/ExternalOpenFailedNotice'))
// The Kiro account modal loads with its first open (the top bar's credits pill),
// not with the dashboard. A chunk that fails to load shows its notice, with
// Try Again, at the top of the page (LazyModalFrame).
const KiroAccountModal = lazyRetry(() => import('./components/KiroAccountModal'), {
  layout: 'block',
  title: () => i18nT('components.kiroAccountModal.load_failed'),
  scope: 'kiro-account-modal',
})
const SelectionActionLayer = lazy(() => import('./selectionActions/SelectionActionLayer'))
// Lazy for the same reason: the crew work-item board is opened from a conductor
// session or the Crew page, never at startup.
const CrewBoardPage = lazy(() => import('./pages/CrewBoardPage'))
const SessionDashboardsPage = lazy(() => import('./pages/chat/command-center/SessionDashboardsPage'))
import KiroCrewNavBridge from './components/KiroCrewNavBridge'
import AfterFirstScreen from './components/AfterFirstScreen'
import InstancesViewport from './components/InstancesViewport'
import { LocalOverlayRoot, OffScreenOverlayScope } from './components/overlayRoot'
import EmbeddedHostBridge from './components/EmbeddedHostBridge'
import AppConfirmHost from './components/AppConfirmHost'
import EmbeddedDragRegionReporter from './components/EmbeddedDragRegionReporter'
import EmbedTabStrip from './components/EmbedTabStrip'
// Dev-only layout-editor harness (RFC §7 PR 2). Lazy so it never weighs the main
// bundle — it is a developer route, not a shipped surface.
const LayoutEditorHarnessPage = lazy(() => import('./pages/LayoutEditorHarnessPage'))

import BottomTerminalPanel, { TerminalDetachedBar } from './components/BottomTerminalPanel'
import { toggleBottomTerminal, useTerminalFullscreen } from './hooks/useBottomTerminal'
import { RunInTerminalShellNotice, useRunInTerminalShellBridge } from './shell/runInTerminalShellBridge'
import { TerminalHostContext } from './hooks/useTerminalCommand'
import { usePinnedScrollOrigin } from './hooks/usePinnedScrollOrigin'
import { usePreventFileDropNavigation } from './hooks/usePreventFileDropNavigation'
// Side effect: closes a terminal tab when its shell exits (main window and popout).
import './utils/terminalExitClose'
import { focusPopout as focusTerminalPopout } from './utils/terminalPopout'
import { preloadTerminalOnIntent } from './components/terminalSessions'
import { mainStackingClass } from './utils/terminalFullscreen'
import MigrationCheck from './components/MigrationCheck'
import CrashReportNotice from './components/CrashReportNotice'
import DataHomeNotSavingNotice from './components/DataHomeNotSavingNotice'
import HiddenProfilesNotice from './components/HiddenProfilesNotice'
import { relayPaneBridge } from './lib/relayCrewPanes'
// Only in a desktop shell with the relay pane calls, so its code stays out of the first load elsewhere.
const RelayCrewPaneHost = lazy(() => import('./components/RelayCrewPaneHost'))
import KiroSignInNoticeFallback from './components/KiroSignInNoticeFallback'
import { ImportSessionOutcomeNotice } from './components/ImportSessionItem'
import { FileMenuResultToastFrame } from './components/notifications/FileMenuResultToast'
import { LazyWrappedHost, WrappedBanner } from './pages/wrapped/WrappedBanner'
import BuiltinAppRoute from './apps/BuiltinAppRoute'
import { MobileNavRailContext, MobileRosterBarContext, type MobileNavRailOptions } from './components/MobileNavRailContext'
import ShortcutsModal from './components/ShortcutsModal'
import QuickSearchSurface from './components/QuickSearchSurface'
import GlobalChatSearchHost from './components/globalChatSearch/GlobalChatSearchHost'
import ReportProblemModal from './components/ReportProblemModal'
import { lazyRetry } from './components/lazyRetry'
import LazyModalFrame from './components/LazyModalFrame'
import { AccountAvatar, ACCOUNT_AVATAR_TOUCH_PX } from './components/AccountAvatar'

import { i18nT } from './i18n/t'
import { KIRO_SIGN_IN_PATH } from './pages/developer/kiroSignInLink'
import { useLanguageGeneration } from './i18n/useLanguageGeneration'
import { isAppNavId } from './appNotificationBadges'
import { lazyPage, ConnectionsRedirect, McpRedirect, TasksRedirect, ChatRedirect, OnboardingRoute, OrchestratedRedirect, TerminalRoute, ShareTargetRedirect } from './shell/routes'
import { NAV_ITEMS } from './shell/nav/navItems'
import { RailHeaderGlyph } from './shell/nav/railChrome'
import { AdaptiveMobileRail } from './shell/nav/adaptiveMobileRail'
import { guideTarget } from './uiLocations/targetRegistry'
import { useAppShell } from './shell/appShell'
import { DESKTOP_AGENT_PANEL_PATH, PERMISSION_GUIDE_PATH } from './lib/framedWindow'
import { ShellHeader } from './shell/topbar/shellHeader'
import { hiddenChromeProps } from './shell/focus/focusChrome'
import { SIDEBAR_TRANSITION } from './utils/sidebarMotion'
import { RelayReconnectingView } from './shell/RelayReconnectingView'
import { OfflineWatcher } from './components/OfflineReading'
import { ShellNavRail } from './shell/nav/navRail'
import { NavItem, NavBadge } from './shell/nav/navRow'
import { menulessRailStatus } from './shell/nav/appRailStatus'
import { DockMatesTiles, useDockMates } from './shell/nav/matesDock'

// Lazy for the app-core chunk's size budget: it decides its own visibility (KAS backend + a
// lapsed stored sign-in), so it is always mounted and its chunk is fetched once
// at boot; it renders nothing in the common case.
const KiroSignInNotice = lazy(() => import('./components/KiroSignInNotice'))
const KasEngineNotice = lazy(() => import('./components/KasEngineNotice'))
const YoloMigrationNotice = lazy(() => import('./components/YoloMigrationNotice'))
const KiroCliRemovedNotice = lazy(() => import('./components/KiroCliRemovedNotice'))

// Route-level code splitting for the App Store split (PR1): Discover and
// Library are independent surfaces, and neither belongs in the app-core
// chunk -- each rides its own on-demand chunk fetched on first navigation.
const DiscoverPage = lazy(() => import('./pages/apps/DiscoverPage'))
const LibraryPage = lazy(() => import('./pages/apps/LibraryPage'))

// Every page below is reached only through its own route, so each rides an
// on-demand chunk instead of the app-core chunk the chat route has to parse on
// first load.
const LogsPage = lazyPage(() => import('./pages/LogsPage'))
const ArtifactDetailPage = lazyPage(() => import('./pages/ArtifactDetailPage'))
// An artifact popout window's frame; it holds ArtifactDetailPage.
const ArtifactPopoutFrame = lazyPage(() => import('./pages/ArtifactPopoutFrame'))
// A file popout window's frame: it holds the side panel's file tab body, which
// the dashboard's first load does not draw.
const FilePopoutFrame = lazyPage(() => import('./pages/FilePopoutFrame'))
const DesktopAgentRoute = lazyPage(() => import('./pages/desktop-agent/DesktopAgentRoute'))
const PermissionGuidePage = lazyPage(() => import('./pages/desktop-agent/PermissionGuidePage'))
const NotificationsPage = lazyPage(() => import('./pages/NotificationsPage'))
// The one-field page a channel's change card links to for a secret's value.
const CardSecretPage = lazyPage(() => import('./pages/CardSecretPage'))
const WebhooksPage = lazyPage(() => import('./pages/WebhooksPage'))
const ProjectsPage = lazyPage(() => import('./pages/ProjectsPage'))
const ChannelPage = lazyPage(() => import('./pages/ChannelPage'))
const CapabilitiesPage = lazyPage(() => import('./pages/CapabilitiesPage'))
const ArtifactsPage = lazyPage(() => import('./pages/ArtifactsPage'))
const RemoteArtifactDetailPage = lazyPage(() => import('./pages/RemoteArtifactDetailPage'))
const ArtifactDeployPage = lazyPage(() => import('./pages/ArtifactDeployPage'))
const SettingsPage = lazyPage(() => import('./pages/SettingsPage'))
const EmbedSettingsPage = lazyPage(() => import('./pages/EmbedSettingsPage'))
const DeveloperPage = lazyPage(() => import('./pages/DeveloperPage'))
const SchedulePage = lazyPage(() => import('./pages/SchedulePage'))
const AppPage = lazyPage(() => import('./pages/AppPage'))
const AppDetailPage = lazyPage(() => import('./pages/AppDetailRoute'))
const MarketListingPage = lazyPage(() => import('./pages/apps/MarketListingPage'))
const MigrationPage = lazyPage(() => import('./pages/MigrationRoute'))
const HooksPage = lazyPage(() => import('./pages/HooksPage'))

type LogSubscribeFn = (cb: ((data: { level: string; msg: string }) => void) | null) => void

export const WsContext = createContext<{
  subscribeLogs: LogSubscribeFn
  subscribeSubagents: (s: boolean) => void
  forceReconnect: () => void
}>({ subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} })

/** Re-exported for the topbar readout's existing consumers; defined in
 *  `utils/metricColor` so a pure test need not import the app root.
 *  `memColorClass` is the historical alias for the same function — preserved so
 *  the moved definition does not silently drop a public `App.tsx` export a
 *  downstream edition might still name. */
export { metricColor }
export const memColorClass = metricColor

/** Re-exported where `RailHeaderGlyph.test.tsx` imports it from; owned by
 *  `shell/nav/railChrome.tsx`. */
export { RailHeaderGlyph }

/** Rendered by the shell owners, and re-exported here for the tests and capture
 *  harnesses that import them from the app root. */
export { MobileNavGlyph } from './shell/topbar/shellHeader'
export { NavItem, NavBadge }

// The shell's routes close over nothing from App, so they live in a component
// of their own that takes no props. `memo` then skips the routes (and the page
// they show) when App renders again for a reason of its own; a location change
// still reaches them through the router's context. A language switch must also
// reach them: most pages read `i18nT()` and subscribe to nothing, and
// LanguageProvider's repaint stops at this `memo`, so the component subscribes
// itself and builds the route elements again for the new language. The pages
// are drawn again, not mounted again.
const MainRoutes = memo(function MainRoutes() {
  useLanguageGeneration()
  return (
    <Routes>
      <Route path="/chat/:slug?" element={<ErrorBoundary><ChatPage /></ErrorBoundary>} />
      <Route path="/orchestrated/:slug?" element={<OrchestratedRedirect />} />
      <Route path="/share" element={<ShareTargetRedirect />} />
      <Route path="/notifications" element={<ErrorBoundary><NotificationsPage /></ErrorBoundary>} />
      <Route path="/cards/:cardId/secret" element={<ErrorBoundary><CardSecretPage /></ErrorBoundary>} />
      {/* Bookmarkable session chooser: neutral list, no auto-select; rows
          open the full /chat/<key> experience inside this same shell. */}
      <Route path="/sessions" element={<ErrorBoundary><Suspense fallback={null}><SessionsPage /></Suspense></ErrorBoundary>} />
      <Route path="/session-dashboards" element={<ErrorBoundary><Suspense fallback={null}><SessionDashboardsPage /></Suspense></ErrorBoundary>} />
      {/* Knowledge moved into Agent Capabilities; old bookmarks land on its tab. */}
      <Route path="/knowledge" element={<Navigate to="/capabilities?tab=knowledge" replace />} />

      <Route path="/members" element={<ErrorBoundary><Suspense fallback={null}><MembersPage /></Suspense></ErrorBoundary>} />
      <Route path="/overview" element={<Navigate to="/settings/about" replace />} />
      <Route path="/crew-board" element={<ErrorBoundary><Suspense fallback={null}><CrewBoardPage /></Suspense></ErrorBoundary>} />
      <Route path="/schedule" element={<SchedulePage />} />
      {/* Task Runner: a core page, routed here rather than through the builtin app registry. */}
      <Route path="/projects/*" element={<ProjectsPage />} />
      {/* Channels: a core page too, shown in the rail by `dashboard.channels_enabled`. */}
      <Route path="/channels/*" element={<ChannelPage />} />
      {/* Agents live in the Agent Capabilities panel; Connections is a Settings tab. */}
      <Route path="/agents" element={<Navigate to="/capabilities" replace />} />
      <Route path="/mc-agents" element={<Navigate to="/capabilities" replace />} />
      <Route path="/connections" element={<ConnectionsRedirect />} />
      <Route path="/tasks" element={<TasksRedirect />} />
      <Route path="/logs" element={<LogsPage />} />
      <Route path="/hooks" element={<HooksPage />} />
      <Route path="/webhooks" element={<ErrorBoundary><WebhooksPage /></ErrorBoundary>} />
      <Route path="/capabilities" element={<CapabilitiesPage />} />
      <Route path="/mcp" element={<McpRedirect />} />
      {/* Instances setup moved into Settings; switching happens via the header tab strip. */}
      <Route path="/instances" element={<Navigate to="/settings/instances" replace />} />
      {/* Static segments (library, detail, migrate) MUST stay registered
          before the /apps/:name installed-app catch-all -- they are
          reserved app-name words enforced server-side. The '-/' prefix
          (e.g. /apps/-/updates) needs NO server-side reservation: '-' is
          not a valid app name, so it can never collide with an installed
          app -- the reserved set stays frozen at 'library'. */}
      <Route path="/apps" element={<Suspense fallback={null}><DiscoverPage /></Suspense>} />
      <Route path="/apps/-/updates" element={<Suspense fallback={null}><DiscoverPage /></Suspense>} />
      <Route path="/apps/library" element={<Suspense fallback={null}><LibraryPage /></Suspense>} />
      <Route path="/apps/detail/:name" element={<AppDetailPage />} />
      {/* One Kiro Space store listing, keyed by store and ref, never by app name. */}
      <Route path="/apps/-/market/:registry/:namespace/:name" element={<MarketListingPage />} />
      <Route path="/apps/migrate/:name" element={<MigrationPage />} />
      <Route path="/apps/:name" element={<AppPage />} />
      {/* Splat route: SettingsPage parses the trailing segments itself
          (segment[0] = tab, segment[1] = sub; deeper segments reserved).
          Matches bare /settings too (empty splat). */}
      <Route path="/settings/*" element={<SettingsPage />} />
      <Route path="/developer" element={<DeveloperPage />} />
      {/* Dev-only layout-editor harness (RFC §7 PR 2) — a standalone route
          to exercise the editor in isolation. Not linked from nav. */}
      <Route path="/developer/layout-editor" element={<ErrorBoundary><Suspense fallback={null}><LayoutEditorHarnessPage /></Suspense></ErrorBoundary>} />
      <Route path="/artifacts" element={<ArtifactsPage />} />
      <Route path="/artifacts/deploy" element={<Navigate to="/deploy" replace />} />
      <Route path="/artifacts/remote/:provider/:externalId" element={<ErrorBoundary><RemoteArtifactDetailPage /></ErrorBoundary>} />
      <Route path="/artifacts/:slug" element={<ArtifactDetailPage />} />
      <Route path="/deploy" element={<ArtifactDeployPage />} />
      {/* Builtin app routes — auto-discovered from registry. React Router v6
          ranks static paths higher than parameterized ones, so /settings, /agents
          etc. still match first. Unrecognized paths fall through to /chat.
          The trailing splat also matches the BARE app path (empty splat),
          so this one arm serves /my-app and /my-app/usage alike —
          an app carries sub-segments for its own path navigation, same
          shape as /settings/<tab>. */}
      {/* A guide link opened as an address (`guide/GoLinkPage.tsx`). */}
      <Route path="/go/:kind/:id" element={<Suspense fallback={null}><GoLinkPage /></Suspense>} />
      {/* A connect link from another product (`kirocrew://connect/<provider>?n=`, `pages/ConnectPage.tsx`). */}
      <Route path="/connect/:provider" element={<ErrorBoundary><Suspense fallback={null}><ConnectPage /></Suspense></ErrorBoundary>} />
      <Route path="/terminal" element={<TerminalRoute />} />
      {/* The address form of the `/onboarding` slash command. */}
      <Route path="/onboarding" element={<OnboardingRoute />} />
      <Route path="/:builtinApp/*" element={<BuiltinAppRoute />} />
      <Route path="*" element={<ChatRedirect />} />
    </Routes>
  )
})

export default function App() {
  const shell = useAppShell()
  const {
    isEmbed, isPopout, initialPopoutPath, appPopoutRoute, settingsDotLabel, terminalEnabled, terminalPoppedOut,
    bottomTerminalOpen, mobileConnect, getActiveSlotProject, terminalPosition, navigate, mayLeaveForNavigation,
    colorTheme, onboarded, markOnboarded, markImportOnboarded, firstRun,
    lookPreviewFrame, branding, avatar, isMobile, bottomDock, activeInstanceId, macFullscreen, macInset,
    topReservePx, focusActive, topPeek, railPeek, topPeekTrigger, railPeekTrigger, topChromeShown,
    gatewayStatusAnnounce, relayCrewWindow, relayCrewPane, relayPaneHeader, offlineCoverKind, focusModeExitMsg, focusChromeInert,
    localHeaderDragGaps, shellEntered, setShellEntered, shellRef, setMembersBar, advertisedNavItems,
    sortedAppGroup, slotOwners, commandBarOn, quickSearchLauncher, appBadges, discoverBadges, discoverInRail, railAppBadges, railAppRunStates, railAppPermissionsWaiting, railAppStatus, shortcutsOpen,
    setShortcutsOpen, toggleShortcutsModal, commandPalette, agentSwitchNotice, kiroUsageOpen, setKiroUsageOpen,
    kiroUsageState, kiroSignInPrompt, metrics, subscribeLogs, subscribeSubagents, forceReconnect,
    reportProblemOpen, setReportProblemOpen, effectiveCollapsed, activePath,
    libraryNavActive, discoverNavActive, isChat, needsFixedHeight, navRowActive, membersRoute, mobileSingle,
  } = shell
  // A relay Crew pane whose desktop app did not ask for a header: an older app,
  // whose own top bar is the only one in the window.
  const paneWithoutHeader = relayCrewPane && !relayPaneHeader
  // A calm offline view covers <main> and the docked terminal (see `offlineCover`).
  const contentCovered = offlineCoverKind !== null
  // The first-run sign-in hides this app behind it, so the local layers hide too.
  const signInHeld = useFirstRunSignInHeld()
  // "Run in terminal" from a code block outside every chat, on any route.
  const runInTerminal = useRunInTerminalShellBridge(getActiveSlotProject, !isPopout && !isEmbed)
  usePinnedScrollOrigin(shellRef)
  usePreventFileDropNavigation()
  // The dock terminal fills the content area only while maximized, so <main>
  // becomes its own stacking context ONLY then — confining the fullscreen panel
  // above the in-content chat layers it covers. Docked or closed, <main> creates
  // no stacking context, so a page-level inline modal (fixed inset-0 z-[100])
  // still paints over the dock as it does elsewhere.
  const terminalFullscreen = useTerminalFullscreen()
  // A relay Crew tab covers <main> with its pane; <main> stays laid out, so the
  // pane can take its rect, but hidden and inert under it.
  const relayActive = useAppSelector(s => s.instances.relayActive ?? null)
  const [relayPanesOn] = useState(() => relayPaneBridge() !== null)
  // Mounted from the modal's first open on, so each later close still animates out.
  const [kiroAccountMounted, setKiroAccountMounted] = useState(false)
  if (kiroUsageOpen && !kiroAccountMounted) setKiroAccountMounted(true)
  const decorSlot = useThemeDecorSlot()

  /**
   * Phone chat page: the main navigation as a 72px icon rail.
   *
   * The chat page renders this beside its sessions pane, inside the ONE drawer
   * a phone chat has (MobileNavRailContext). The rows are the shell's — the
   * same registry (`advertisedNavItems`, `sortedAppGroup`, the Bottom group),
   * the same `NavItem`, the same badges and active rules the desktop rail and
   * the nav drawer use — so a destination added to the registry appears here
   * without a second list to maintain. `touch` gives each row a 64x56
   * `rounded-xl` tile with a one-word caption under the glyph -- the desktop
   * rail names its collapsed rows with a hover tip a finger cannot summon; the
   * selected paint is the desktop rail's.
   *
   * Two rows behave differently from the nav drawer's, both because the host
   * drawer minted a duplicate history entry when it opened (see ChatPage's
   * `pushDrawerEntry`): the row for the page the user is ON only closes the
   * drawer (`onActivate`), and a row that leaves the chat page navigates with
   * `replace` so Back returns to the chat rather than to a second copy of it.
   * That is a property of the drawer that hosts the rail, so it is not an option.
   *
   * The only row the full nav drawer offers and this rail does not is
   * Connect-your-phone, which is moot on the phone itself. Terminal toggles the
   * docked panel and closes the drawer so the panel is not left behind it.
   *
   * The brand mark on top is a control -- the product's "home": it goes to the
   * chat root (the page every other app's logo returns to) and closes the
   * drawer. A cold reader tapped it expecting exactly that, and an inert mark
   * in the tap-target position of every other app read as broken. Search is
   * pinned at the bottom and opens the same command palette the header's
   * search square used to.
   *
   * `null` off the phone chat and Crewmates pages, so every other consumer
   * renders no rail. The Crewmates page hosts it the same way, beside its
   * roster in the drawer over the open chat.
   */
  // A docked mate's tile is the lit one while its chat is open (see navRail).
  const { openIsDocked } = useDockMates()
  const railHost = mobileSingle || (isMobile && membersRoute)
  const mobileNavRail = railHost
    ? ({ onActivate }: MobileNavRailOptions) => {
      const railRow = (
        n: { path: string; id: string; label: string; labelKey?: string; icon: React.ReactNode; appName?: string },
      ) => {
        const active = navRowActive(n.path) && !(n.id === 'members' && openIsDocked)
        return (
          <NavItem
            key={n.id}
            navId={n.id}
            path={n.path}
            label={surfaceLabel(n)}
            icon={n.icon}
            active={active}
            collapsed
            touch
            replace
            caption={n.id === 'capabilities' ? i18nT('nav.agent_capabilities_short') : undefined}
            onClickOverride={active ? onActivate : undefined}
            badge={<NavBadge navId={n.id} collapsed appBadges={isAppNavId(n.id) ? railAppBadges : appBadges} runState={n.appName ? railAppRunStates[n.appName] : undefined} permissionsWaiting={!!n.appName && railAppPermissionsWaiting.has(n.appName)} appStatus={n.appName ? menulessRailStatus(railAppStatus[n.appName]) : undefined} />}
          />
        )
      }
      const settingsSurface = NAV_ITEMS.find(n => n.id === 'settings')!
      const capabilitiesSurface = NAV_ITEMS.find(n => n.id === 'capabilities')!
      const searchLabel = quickSearchLauncher
        ? i18nT('app.open_command_bar')
        : i18nT('app.search_sessions_files_and_commands')
      return (
        <AdaptiveMobileRail
          data-testid="mobile-nav-rail"
          role="navigation"
          aria-label={i18nT('app.main_navigation')}
          className="w-[72px] shrink-0 h-full flex flex-col items-center gap-1 pt-1.5 pb-2.5 border-r border-border bg-bg-accent overflow-hidden"
          top={<>
            <button
              type="button"
              data-testid="mobile-nav-rail-home"
              // On the chat page it closes the host drawer (and goes to the chat
              // root). From another host page it navigates with `replace` and
              // does NOT close first: closing pops the drawer's duplicate
              // entry, and that pop would land after the replace and carry the
              // user back to the page being left. Leaving asks the page's
              // leave guard first, as every rail row does, so a draft held
              // there (a Profile schedule form) is not dropped silently.
              onClick={() => {
                if (!isChat) { if (mayLeaveForNavigation()) navigate('/chat', { replace: true }); return }
                onActivate()
                if (!(activePath === '/chat' || activePath === '/')) navigate('/chat', { replace: true })
              }}
              className="w-11 h-11 mb-1 flex items-center justify-center shrink-0 rounded-xl bg-transparent border-none cursor-pointer"
              // Named for what it DOES (home = the chat root), not for the brand
              // it shows: an icon-only control announced as the product name told
              // a screen-reader user nothing about where the tap goes.
              aria-label={i18nT('nav.home')}
            >
              <RailHeaderGlyph avatar={avatar} boxClass={branding?.logoClass ?? 'w-7 h-7'} iconSize={18} />
            </button>
            {advertisedNavItems.filter(n => n.group === 'Main').map(railRow)}
            {/* Off in Settings > Display > View, Discover leaves this rail too
                and its updates badge rides Library (see shell/nav/navRail.tsx). */}
            {discoverInRail && (
              <NavItem
                navId="apps"
                path="/apps"
                label={i18nT('nav.discover')}
                icon={<Compass size={16} />}
                active={discoverNavActive}
                collapsed
                touch
                replace
                onClickOverride={discoverNavActive ? onActivate : undefined}
                badge={<NavBadge navId="apps" collapsed appBadges={discoverBadges} />}
              />
            )}
            <NavItem
              navId="apps-library"
              path="/apps/library"
              label={i18nT('nav.library')}
              icon={<LayoutGrid size={16} />}
              active={libraryNavActive}
              collapsed
              touch
              replace
              onClickOverride={libraryNavActive ? onActivate : undefined}
              badge={discoverInRail ? undefined : <NavBadge navId="apps" collapsed appBadges={discoverBadges} />}
            />
          </>}
          apps={<>{sortedAppGroup.map(railRow)}<DockMatesTiles onActivate={onActivate} /></>}
          // After the apps, behind a divider, in the rail's one scroll region;
          // only `bottom` is pinned (shell/nav/adaptiveMobileRail.tsx).
          secondary={<>
            {terminalEnabled && (
              <NavItem
                ref={preloadTerminalOnIntent}
                navId="terminal"
                path="#"
                label={i18nT('app.terminal')}
                icon={<SquareTerminal size={16} />}
                active={bottomTerminalOpen || terminalPoppedOut}
                pressed={bottomTerminalOpen || terminalPoppedOut}
                collapsed
                touch
                onClickOverride={() => { onActivate(); if (terminalPoppedOut) focusTerminalPopout(); else toggleBottomTerminal(getActiveSlotProject()) }}
              />
            )}
            {railRow(capabilitiesSurface)}
            {/* The capsule's quiet "Sign in to Kiro" segment, for the phone. A
                plain guarded route with `replace`, like Settings below: closing
                the drawer first would pop history after this push lands. */}
            {kiroSignInPrompt && (
              <NavItem
                navId="kiro-sign-in"
                path={KIRO_SIGN_IN_PATH}
                label={i18nT('components.kasLogin.sign_in_to_kiro')}
                icon={<KeyRound size={16} />}
                active={false}
                collapsed
                touch
                replace
              />
            )}
          </>}
          bottom={<>
            <NavItem
              path={settingsSurface.path}
              label={i18nT('nav.account_and_settings')}
              icon={<AccountAvatar usage={kiroUsageState} size={ACCOUNT_AVATAR_TOUCH_PX} />}
              active={navRowActive(settingsSurface.path)}
              collapsed
              touch
              replace
              onClickOverride={navRowActive(settingsSurface.path) ? onActivate : undefined}
              badge={settingsDotLabel ? <span title={settingsDotLabel.title} role="status" aria-label={settingsDotLabel.label} className="absolute top-1 right-1 w-2 h-2 bg-accent rounded-full z-10" /> : undefined}
            />
            <button
              type="button"
              data-testid="mobile-nav-rail-search"
              // The same palette as the top bar's Search, under its id for a
              // guide (`guide/trustRoot.ts`): its label is a variable, so it
              // is not a registered site of its own.
              {...guideTarget('shell.search')}
              onClick={() => { onActivate(); commandPalette.openPalette() }}
              className="mt-1 w-16 h-14 px-0.5 rounded-xl border border-border bg-card text-text flex flex-col items-center justify-center gap-0.5 cursor-pointer shrink-0"
              aria-label={searchLabel}
              title={searchLabel}
            >
              <SearchIcon size={18} />
              <span aria-hidden="true" className="max-w-full whitespace-normal text-center text-[10px] leading-[1.1] font-medium tracking-tight line-clamp-2">{i18nT('nav.search_short')}</span>
            </button>
          </>}
        />
      )
    }
    : null

  return (
    <ZoomProvider>
    {shell.tabTitle}
    <WsContext.Provider value={{ subscribeLogs, subscribeSubagents, forceReconnect }}>
    {/* A crew's pop-out framed by a desktop hub's window learns its host here;
        no-op when not framed. */}
    {isPopout && <EmbeddedHostBridge />}
    {/* The import row's outcome lands after its menu has closed, so every layout
        that can host the row hosts the notice: the popout and embed frames here,
        the dashboard inside the local pane (below), where it hides with the
        local Crew. */}
    {(isPopout || isEmbed) && <ImportSessionOutcomeNotice />}
    {/* Every layout a framed pane can render (popout, embed, shell) refuses
        offline presses, so the watcher sits above all three. */}
    <OfflineWatcher />
    {/* Same rule for a file-menu action's result: the dashboard shows it in the
        notification sheet's banner region, which these frames do not render. */}
    {(isPopout || isEmbed) && <FileMenuResultToastFrame />}
    {/* A pop-out is its own window: the desktop app reports a refused link to it. */}
    {isPopout && <Suspense fallback={null}><ExternalOpenFailedNotice /></Suspense>}
    {/* The keyboard cycle, the session pickers and the auto-compact write all
        dispatch this notice in a popout and an embed window too, and for several
        of them it is the only surface: the picker closes on failure, and the
        auto-compact flush fires from an unmount. */}
    {(isPopout || isEmbed) && agentSwitchNotice && <AgentSwitchNoticeBanner notice={agentSwitchNotice} />}
    {appPopoutRoute ? (
      /* An app pop-out window. Its router is mounted at `/popout/app`
         (main.tsx, via appPopoutRouterBasename), so the paths here are the
         app's OWN — `/dev-fleet/…`, `/apps/<name>` — exactly as the dashboard
         branch below spells them, and an app's absolute sub-path navigation
         resolves unchanged. The two arms are the dashboard's two app arms; the
         frame renders the pinned app for its own route and hands any other
         destination (an app's "go to chat" exit, a link to Settings) to the
         main window instead of mounting it here. The hard-exit sink is
         installed above the route boundary, so a hard "Ask the agent" from a
         crashed app (or a crashed frame) hands off to main instead of loading
         the dashboard here. */
      <>
        <AppPopoutHardExit />
        <Routes>
          <Route path="/apps/:name" element={<ErrorBoundary><AppPopoutFrame route={appPopoutRoute} /></ErrorBoundary>} />
          <Route path="/:builtinApp/*" element={<ErrorBoundary><AppPopoutFrame route={appPopoutRoute} /></ErrorBoundary>} />
          <Route path="*" element={<ErrorBoundary><AppPopoutFrame route={appPopoutRoute} /></ErrorBoundary>} />
        </Routes>
      </>
    ) : isPopout ? (
      <>
      {/* A popped-out chat offers app items on selected text too. */}
      <Suspense fallback={null}><SelectionActionLayer /></Suspense>
      <Routes>
        <Route path="/popout/chat/:slug?" element={<ErrorBoundary><PopoutFrame /></ErrorBoundary>} />
        <Route path="/popout/artifact/:slug" element={<ErrorBoundary><ArtifactPopoutFrame /></ErrorBoundary>} />
        <Route path="/popout/terminal" element={<ErrorBoundary><TerminalPopoutFrame /></ErrorBoundary>} />
        {/* A file's window keeps its frame at every address: mounting it anew would lose an unsaved edit. */}
        <Route path={initialPopoutPath.startsWith('/popout/file') ? '*' : '/popout/file'} element={<ErrorBoundary><FilePopoutFrame /></ErrorBoundary>} />
        <Route path={CREW_POPOUT_ROUTE} element={<ErrorBoundary><CrewPopoutFrame /></ErrorBoundary>} />
        <Route path={DESKTOP_AGENT_PANEL_PATH} element={<ErrorBoundary><DesktopAgentRoute /></ErrorBoundary>} />
        {/* The guide's hard-exit sink sits above its route boundary, so its
            "Ask the agent", from the page or from the boundary's crash card,
            reaches the main window's chat instead of loading the dashboard
            into the guide. */}
        <Route path={PERMISSION_GUIDE_PATH} element={<><PermissionGuideHardExit /><ErrorBoundary><PermissionGuidePage /></ErrorBoundary></>} />
        {/* Belt-and-braces: any stray in-window navigation re-pins to the
            frame this window loaded as (isPopout is sticky, so the dashboard
            branch is unreachable — without this the wildcard would bounce a
            stray path to '/', which no longer matches anything here). */}
        <Route path="*" element={<Navigate to={initialPopoutPath} replace />} />
      </Routes>
      </>
    ) : isEmbed ? (
      <div className="h-screen supports-[height:100dvh]:h-dvh w-screen overflow-hidden bg-bg flex flex-col">
        <KiroCrewNavBridge />
        <Suspense fallback={null}><SelectionActionLayer /></Suspense>
        <EmbedTabStrip />
        {/* In the column, so the chat below shrinks rather than pushing its composer off screen. */}
        <DataHomeNotSavingNotice />
        <HiddenProfilesNotice />
        <div className="flex-1 min-h-0">
          <Routes>
            <Route path="/embed/chat/:slug?" element={<ErrorBoundary><ChatPage embedded embedMode="chat" /></ErrorBoundary>} />
            <Route path="/embed/sessions" element={<ErrorBoundary><ChatPage embedded embedMode="sessions" /></ErrorBoundary>} />
            <Route path="/embed/settings" element={<ErrorBoundary><EmbedSettingsPage /></ErrorBoundary>} />
            <Route path="*" element={<Navigate to="/embed/sessions" replace />} />
          </Routes>
        </div>
      </div>
    ) : (
    /* h-dvh (100vh fallback) so the shell tracks the visible viewport on
       mobile: a 100vh shell extends under the browser's collapsible UI,
       which hides the bottom row (the chat composer) on phones.
       w-full, not w-screen: 100vw resolves independently of layout, so it can
       disagree with the `(max-width: 767px)` query this shell branches on. */
    <TerminalHostContext.Provider value={terminalPoppedOut ? 'detached' : 'docked'}>
    <div className="h-screen supports-[height:100dvh]:h-dvh w-full flex flex-col overflow-hidden bg-bg"
      data-testid="app-frame"
      style={topReservePx ? { paddingTop: topReservePx } : undefined}>
      {/* Embedded remote panes receive their switcher model from the parent via
          this bridge (option B) — no-op in the top-level dashboard. */}
      <EmbeddedHostBridge />
      {/* Embedded remote panes report their header's control-free gaps up to the
          Electron host so it can make the pane title bar draggable — no-op in
          the top-level dashboard and under a browser host. */}
      <EmbeddedDragRegionReporter />
      <div className="flex-1 min-h-0 relative">
      {/* Local pane: the native dashboard. Hidden (not unmounted) while a remote
          instance tab is active, so local state/websocket survive the switch. */}
      <div data-local-pane className="absolute inset-0" style={{ display: activeInstanceId === null ? 'block' : 'none' }}>
      {/* Floating layers this pane opens portal into a container hidden with it
          (see components/overlayRoot), and while the first-run sign-in holds the
          app (FirstRunSignInHold hides the pane itself). */}
      <LocalOverlayRoot hidden={activeInstanceId !== null || signInHeld}>
    <div
      ref={shellRef}
      data-testid="dashboard-shell"
      className={`relative z-[1] h-full grid ${shellEntered ? '' : 'animate-rise'} overflow-hidden bg-app-bg p-safe-shell ${isMacElectron ? `mac-electron ${macFullscreen ? 'mac-fullscreen' : ''}` : ''} ${isWinElectron ? 'win-electron' : ''} ${isLinuxFramelessElectron ? 'linux-electron' : ''} ${isMobile ? 'grid-cols-[minmax(0,1fr)] grid-rows-[minmax(42px,auto)_minmax(0,1fr)]' : bottomDock ? 'grid-rows-[42px_minmax(0,1fr)_auto]' : 'grid-rows-[42px_minmax(0,1fr)]'}`}
      // Retire the entrance animation once it has played, so re-showing this
      // pane cannot replay it. Guarded on BOTH the keyframe name and the event
      // target: `animationend` bubbles, and descendants (banners, cards) use
      // `animate-rise` too, so an unguarded handler would retire the shell's
      // entrance from an unrelated child's animation.
      onAnimationEnd={e => {
        if (e.target === e.currentTarget && e.animationName === 'rise') setShellEntered(true)
      }}
      style={{
        gridTemplateAreas: isMobile ? '"topbar" "content"' : bottomDock ? '"topbar topbar" "nav content" "nav actbar" "nav dock"' : '"topbar topbar topbar" "nav content actbar" "nav dock dock"',
        ...(!isMobile && {
          gridTemplateColumns: bottomDock
            ? `${focusActive ? 0 : railWidthFor({ isMobile, collapsed: effectiveCollapsed })}px minmax(0,1fr)`
            : `${focusActive ? 0 : railWidthFor({ isMobile, collapsed: effectiveCollapsed })}px minmax(0,1fr) auto`,
          // Transition fires only when the template string itself changes (the
          // collapse toggle) — content-driven resizes of the auto track (e.g.
          // the Activity panel opening) don't alter the value, so keeping this
          // unconditional is safe and avoids the gated-pulse snap regression.
          transition: `grid-template-columns ${SIDEBAR_TRANSITION}`,
        }),
        // Focus mode collapses the chrome tracks. Inline so it beats the Tailwind
        // `grid-rows-[42px_...]` class rather than having to fight it there, and
        // so the one platform that needs a gutter (see FOCUS_INSET) can keep it.
        ...(focusActive && {
          gridTemplateRows: bottomDock
            ? `${FOCUS_INSET}px minmax(0,1fr) auto`
            : `${FOCUS_INSET}px minmax(0,1fr)`,
        }),
        // A relay Crew pane that draws no header of its own (the desktop app's
        // top bar sits above it): the header row takes no height. Last, so it
        // also wins over focus mode's gutter.
        ...(paneWithoutHeader && {
          gridTemplateRows: bottomDock ? '0px minmax(0,1fr) auto' : '0px minmax(0,1fr)',
        }),
      }}
    >
      {/* Theme decoration slot (#7377). ThemeExperienceLayer portals a pack's
          decorative overlays here so they share the shell's stacking context
          with the header — rendered as a sibling of <App /> they compete with
          the shell's z-1 as a whole and paint OVER the top bar whatever their
          z-index (see lib/themeDecorLayer.ts). Fixed + inset-0 so it takes no
          grid cell; click-through so it never intercepts (an overlay declaring
          pointerEvents opts its own iframe back in); its own stacking context
          at OVERLAY_Z_MAX so nothing inside can outrank the header (TOPBAR_Z /
          TOPBAR_FOCUS_Z). Must precede the header in DOM order. */}
      <div
        id={THEME_DECOR_SLOT_ID}
        ref={registerThemeDecorSlot}
        data-testid="theme-decor-slot"
        className="fixed inset-0 pointer-events-none"
        style={{ zIndex: OVERLAY_Z_MAX }}
      />
      {/* Behind-content slot for `layer: "behind"` overlays. z-index -1 inside
          the shell's stacking context paints over the shell's bg-bg but under
          the non-positioned nav and content, so bubbles and cards cover it. */}
      <div
        id={THEME_DECOR_BEHIND_SLOT_ID}
        ref={registerThemeDecorBehindSlot}
        data-testid="theme-decor-slot-behind"
        className="fixed inset-0 pointer-events-none"
        style={{ zIndex: -1 }}
      />

      {/* Full-height activity bar slot: ChatSidePanels portals its
          Activity panel here on desktop so it spans the window top-to-bottom
          instead of sitting below the header row. Empty (0 width) when the
          panel is closed or on non-chat routes. */}
      {!isMobile && <div id="activity-bar-slot" className="h-full min-h-0 min-w-0" style={{ gridArea: 'actbar' }} />}
      {/* The bottom terminal is a Dock: its own row under the rail's right edge, spanning the list, the chat and
          the side panel, so opening it pushes all three up. Maximised, it takes the whole area right of the rail. */}
      {!isMobile && terminalEnabled && !terminalPoppedOut && terminalPosition === 'bottom' && (
        <div
          data-dock-slot=""
          className={`min-w-0 min-h-0 flex flex-col ${terminalFullscreen ? 'relative z-[51]' : ''}`}
          style={terminalFullscreen ? { gridRow: '2 / -1', gridColumn: '2 / -1' } : { gridArea: 'dock' }}
          {...hiddenChromeProps(contentCovered && !terminalFullscreen)}
        >
          <BottomTerminalPanel />
        </div>
      )}

      {/* Skip to content — visible only on focus for keyboard users */}
      <a href="#main-content" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[9999] focus:px-4 focus:py-2 focus:rounded-lg focus:bg-accent focus:text-accent-fg focus:text-sm focus:font-medium">{i18nT('app.skip_to_content')}</a>
      {/* Spoken way out of focus mode. Turning it on makes the header and rail
          inert and moves focus to main, so a screen-reader user who clicked the
          toggle has lost every chrome control and hears nothing about how to get
          them back. This region is mounted permanently and its TEXT changes, so
          the message is announced (a live region does not speak content it
          mounts with). Outside the header on purpose: that is the element that
          turns aria-hidden. Empty while focus mode is off. */}
      <span role="status" className="sr-only" data-testid="focus-mode-announce">
        {focusActive ? focusModeExitMsg : ''}
      </span>

      {/* Focus mode: edge strips that summon the hidden chrome. Rendered before
          the chrome itself, but BELOW it in z-order (61 vs 62): the chrome covers
          the strip it was summoned by, so hover and clicks land on the chrome's own
          surface handlers and the strip never has to resize or opt out of
          hit-testing — a hit target that changes under a resting pointer is what
          made this flicker open/closed indefinitely. `.focus-peek-top` / `.focus-peek-rail`
          (index.css) carry `-webkit-app-region:no-drag`, which is load-bearing on the TOP one: Electron injects a 42px drag bar on
          document.body, and an ordinary div inside it becomes a window-drag
          region whose hover never reaches React. */}
      {focusActive && (
        <>
          <div
            ref={topPeekTrigger}
            data-testid="focus-peek-top"
            aria-hidden="true"
            className="focus-peek-top absolute left-0 right-0 top-0 z-[61]"
            {...topPeek.triggerProps}
          />
          <div
            ref={railPeekTrigger}
            data-testid="focus-peek-rail"
            aria-hidden="true"
            className="focus-peek-rail absolute left-0 bottom-0 z-[61]"
            // Starts below the top strip so the two tile the corner rather than
            // overlapping, where whichever won would be arbitrary.
            style={{ top: FOCUS_INSET }}
            {...railPeek.triggerProps}
          />
          {/* While the header is hidden it is aria-hidden, which silences the
              connection capsule's role="status" region -- the only
              screen-reader carrier of the gateway going offline. This stand-in
              carries the same message from outside the header for exactly that
              interval. Mounted only while hidden, so the two regions never
              announce the same change twice; a live region does not speak the
              text it mounts with, only later changes, which is the case that
              matters (the gateway dropping mid focus mode). Only while the
              header is actually aria-hidden (focusChromeInert). */}
          {!paneWithoutHeader && !topChromeShown && focusChromeInert && (
            <span role="status" className="sr-only" data-testid="focus-gateway-status">{gatewayStatusAnnounce}</span>
          )}
        </>
      )}

      {paneWithoutHeader ? (
        // The header's connection capsule is this page's live region for the
        // gateway state; with no header, this one speaks it instead.
        <span role="status" className="sr-only" data-testid="relay-pane-gateway-status">{gatewayStatusAnnounce}</span>
      ) : <ShellHeader shell={shell} />}

      {agentSwitchNotice && <AgentSwitchNoticeBanner notice={agentSwitchNotice} />}

      {/* Report a Problem — mounted by the nav rail's "Report issue" link. */}
      <ReportProblemModal open={reportProblemOpen} onClose={() => setReportProblemOpen(false)} />

      {/* Every surface that opens ITSELF at launch, mounted from one place so
          the look-preview frame (utils/lookPreview.ts: the scaled dashboard
          inside the first-run "Pick your look" step) can leave all of them out
          at once. A launch dialog that mounted inside that picture would be
          invisible to every test but the one that boots App in frame mode
          (App.lookPreviewFrame.test.tsx). Add a new auto-opening surface HERE,
          inside this block, never beside it. */}
      {!lookPreviewFrame && (
        <>
          <MobileConnectDialog mobileConnect={mobileConnect} />

          <FirstRunChapters firstRun={firstRun} onboarded={onboarded} markOnboarded={markOnboarded} markImportOnboarded={markImportOnboarded} />
          {/* Once per install, for an install that used Kiro CLI before this release.
              Its own boundary keeps a chunk that failed to load from taking down the
              dashboard. No visible fallback: this block sits in the shell grid, not in
              <main>, so a banner would take a row of the rail column; a notice that
              failed to load shows nothing and comes back on the next visit. */}
          {!isEmbed && !isPopout && (
            <ErrorBoundary scope="kiro-cli-removed-notice" fallback={null}>
              <Suspense fallback={null}>
                <KiroCliRemovedNotice
                  firstRunDone={onboarded && firstRun.importOnboarded}
                  chapterOpen={firstRun.showAgentImport || firstRun.showOnboarding}
                />
              </Suspense>
            </ErrorBoundary>
          )}
        </>
      )}

      <ShellNavRail shell={shell} />

      {/* Content */}
      <div
        className="flex flex-col min-h-0 min-w-0"
        // Focus mode reclaims the 236px rail column, which leaves everything in
        // this column — the chat sessions drawer first — flush against the
        // window's left edge, while the same surfaces stay inset 8px at the
        // bottom by their own `mb-2`/`pb-2`. The inset goes on the COLUMN rather
        // than on the drawer: the drawer's collapse animates a clip-path whose
        // insets are computed in its own container space against its `width`
        // prop, so padding it would desync the morph from the toggle it converges
        // on. Padding the column shifts the drawer and that toggle together.
        // Transition matched to the shell's own column animation so the 8px
        // arrives with the track change instead of snapping ahead of it.
        style={focusActive
          ? {
            gridArea: 'content',
            paddingLeft: FOCUS_INSET,
            transition: `padding-left ${SIDEBAR_TRANSITION}`,
          }
          : { gridArea: 'content' }}
      >
        <div className={`relative flex min-h-0 min-w-0 flex-1 ${terminalPosition === 'right' ? 'flex-row' : 'flex-col'}`}>
        {/* Mounted for the page's life in a relay Crew window, so its live
            region exists before the drop; the host view joins it on a drop. */}
        {(relayCrewWindow || offlineCoverKind === 'host') && <RelayReconnectingView cover={offlineCoverKind} />}
        {/* `outline-hidden`: main is a programmatic focus target (the skip
            link, and focus mode's hand-off when the chrome hides), not a
            control, so it opts out of the global :focus-visible ring the way
            the tabIndex={-1} page headings do. Inert while the reconnecting
            view covers it, so focus and keystrokes cannot reach a composer
            the user cannot see. */}
        {/* Exactly <main>'s box, so the relay connecting cover takes its size by CSS alone. */}
        <div className="relative flex flex-col min-h-0 min-w-0 flex-1">
        {relayPanesOn && <Suspense fallback={null}><RelayCrewPaneHost /></Suspense>}
        <main id="main-content" tabIndex={-1} {...hiddenChromeProps(contentCovered || relayActive !== null)} style={relayActive !== null ? { visibility: 'hidden' } : undefined} className={`outline-hidden ${mainStackingClass({ isTerminalFullscreen: terminalFullscreen, terminalEnabled, terminalPoppedOut, relayRetrying: contentCovered })} flex flex-col min-h-0 min-w-0 flex-1 overflow-x-hidden ${needsFixedHeight ? 'overflow-hidden p-0' : 'overflow-y-auto'}`}>
          {/* Inert does not reach what main portals out (the guide pill, a
              link preview, a page's Modal): take those off screen with it. */}
          <OffScreenOverlayScope offScreen={contentCovered || relayActive !== null}>
          <ConnectionBanner covered={contentCovered || relayActive !== null} />
          <MigrationCheck />
          {/* Route-independent, unlike MigrationCheck: "you crashed" is true of
              the app, not of the page, and the launch after a crash rarely lands
              on the page the user was on when it happened. */}
          <CrashReportNotice />
          {/* Route-independent: while the data folder cannot save, no chat's
              new messages are kept, whatever page is open. */}
          <DataHomeNotSavingNotice />
          <AfterFirstScreen>
          {/* Route-independent for the same reason: a lapsed Kiro sign-in
              stops every KAS agent, whatever page is open. It hides itself
              off KAS, while the sign-in works, and on the page with the card.
              A notice that fails to load or render says so, with the hand-off. */}
          <ErrorBoundary
            scope="kiro-sign-in-notice"
            fallback={error => <KiroSignInNoticeFallback error={error} />}
          >
            <Suspense fallback={null}>
              <KiroSignInNotice />
            </Suspense>
          </ErrorBoundary>
          {/* Route-independent too: the first KAS chat on a host without a
              working kiro-cli waits on the gateway downloading Kiro Crew's own
              engine, whatever page is open. */}
          <ErrorBoundary
            scope="kas-engine-notice"
            fallback={error => <KiroSignInNoticeFallback error={error} />}
          >
            <Suspense fallback={null}>
              <KasEngineNotice />
            </Suspense>
          </ErrorBoundary>
          {/* Route-independent as well: a sign-in lands from any page, and its own
              screen is gone by then. */}
          <HiddenProfilesNotice />
          {/* One-time, the owner's: the old YOLO became Trust on all chats. */}
          <ErrorBoundary
            scope="yolo-migration-notice"
            fallback={error => <KiroSignInNoticeFallback error={error} />}
          >
            <Suspense fallback={null}>
              <YoloMigrationNotice />
            </Suspense>
          </ErrorBoundary>
          </AfterFirstScreen>
          {/* The rail renderer reaches the chat page through context rather than
              a prop: the route element is shared with the popout/embed frames. */}
          <MobileNavRailContext.Provider value={mobileNavRail}>
          <MobileRosterBarContext.Provider value={setMembersBar}>
          {/* Registered-action guide: offered in the chat it came from, driven
              only after the human presses Start; the pages it walks through
              read their draft and request-header seams from this provider. */}
          <GuideProvider>
          <AfterFirstScreen>
          <Suspense fallback={null}><GuideLayer /></Suspense>
          <Suspense fallback={null}><LinkPreviewLayer /></Suspense>
          <Suspense fallback={null}><StartupModules /></Suspense>
          <Suspense fallback={null}><MessageActionLayer /></Suspense>
          <Suspense fallback={null}><LinkOpenLayer /></Suspense>
          {/* The shell's own nav read owns the shared app list here. */}
          <Suspense fallback={null}><SelectionActionLayer readApps={false} /></Suspense>
          </AfterFirstScreen>
          {/* Routed app pages render through this layer, so an app that is busy
              (useKeepAlive) keeps running, hidden, on every other page. */}
          <KeptAppPagesProvider>
          <MainRoutes />
          <LazyWrappedHost />
          <WrappedBanner held={lookPreviewFrame || !onboarded || firstRun.showAgentImport || firstRun.showOnboarding} />
          </KeptAppPagesProvider>
          </GuideProvider>
          </MobileRosterBarContext.Provider>
          </MobileNavRailContext.Provider>
          </OffScreenOverlayScope>
        </main>
        {/* The owner's waiting decision cards from every Bot (the decision_cards preview). */}
        <div className="contents" {...hiddenChromeProps(contentCovered || relayActive !== null)}>
          <DecisionTrayMount />
        </div>
        </div>
        {/* App-wide docked terminal panel — renders beside <main> (right) or
            below it (bottom). The detached bar (popped-out state) always renders
            below the flex wrapper as a full-width strip regardless of position. */}
        {terminalEnabled && !terminalPoppedOut && (isMobile || terminalPosition !== 'bottom') && (
          // Inert under the reconnecting view like <main>. A maximized panel
          // (z-[51]) paints above that view's z-40, so it is left alone.
          <div className="contents" {...hiddenChromeProps(contentCovered && !terminalFullscreen)}>
            <BottomTerminalPanel />
          </div>
        )}
        </div>{/* /flex-row or flex-col wrapper */}
        {terminalEnabled && terminalPoppedOut && <TerminalDetachedBar />}

      </div>
    </div>{/* /Local dashboard grid */}
      {/* Opened from the local Crew, so they hide with it (components/overlayRoot).
          The image viewer and the import notice render in place, fixed layers
          inside this pane, so the pane's own display:none hides them; the other
          two portal. The popout and embed frames mount their own copies. */}
      <MetricsCard metrics={metrics} />
      {(kiroUsageOpen || kiroAccountMounted) && (
        <LazyModalFrame open={kiroUsageOpen} onClose={() => setKiroUsageOpen(false)}>
          <KiroAccountModal open={kiroUsageOpen} onClose={() => setKiroUsageOpen(false)} usage={kiroUsageState} onHandoff={() => setKiroUsageOpen(false)} />
        </LazyModalFrame>
      )}
      <Lightbox />
      <ImportSessionOutcomeNotice navigateToChat />
      <RunInTerminalShellNotice error={runInTerminal.error} onDismiss={runInTerminal.dismiss} />
      </LocalOverlayRoot>
      </div>{/* /Local pane */}
      {/* Remote instance panes — embedded dashboards kept warm (mounted, hidden)
          so switching is instant; the active instance fills the pane. */}
      <InstancesViewport macInset={macInset} />
      {/* Outside the Local pane: the desktop app reports a refused link to the
          whole window, so it must show while a Remote Crew tab is active too. */}
      <Suspense fallback={null}><ExternalOpenFailedNotice /></Suspense>
      {/* The local pane hides its notices with it while a Remote Crew tab is
          shown, but the fullscreen hint is about the window, so it shows here. */}
      {activeInstanceId !== null && isFullScreenExitHint(agentSwitchNotice) && <AgentSwitchNoticeBanner notice={agentSwitchNotice} />}
      {/* macOS, Windows and frameless Linux: window-drag strips for the LOCAL header's gaps while it is on
          screen (docked, or peeked in focus mode), placed to be structurally
          identical to the pane strips that provably work — the
          .host-drag-strip mechanism, in the same top-level container, OUTSIDE
          the shell's grid/overflow/stacking context, painted after everything
          drag-related. Every in-shell variant failed on the desktop app. Why
          docked needs them as well: useFocusChrome's localHeaderDragGaps. */}
      {activeInstanceId === null && (macInset || isWinElectron || isLinuxFramelessElectron) && (!focusActive || topChromeShown) &&
        localHeaderDragGaps.map((g, i) => (
          <div key={`header-drag-${i}`} aria-hidden data-testid="header-drag-strip" className="host-drag-strip" style={{ left: g.x, width: g.w, zIndex: 63 }} />
        ))}
      </div>{/* /pane stack */}
    </div>
    </TerminalHostContext.Provider>
    )}
    </WsContext.Provider>
    {shortcutsOpen && <ShortcutsModal onClose={() => setShortcutsOpen(false)} />}
    {/* The dialog every `askAppConfirm()` caller raises (session close, ⌘W,
        the sidebar's destructive actions), mounted outside the layout branches
        so pop-out and embedded windows have it too. */}
    <AppConfirmHost />
    <QuickSearchSurface
      owners={slotOwners}
      commandBar={commandBarOn}
      open={commandPalette.open}
      onClose={commandPalette.close}
      opener={commandPalette.opener}
      openShortcuts={toggleShortcutsModal}
    />
    {/* Search all chats (⌘⇧F / Ctrl+Shift+F, the sidebar button). */}
    <GlobalChatSearchHost />
    {/* A registered theme's decorative overlays, and the composer clip on the
        decor slot (shell/RegisteredThemeOverlays.tsx). */}
    <RegisteredThemeOverlays colorTheme={colorTheme} overlays={branding?.overlays} slot={decorSlot} />
    {(isPopout || isEmbed) && <Lightbox />}
    </ZoomProvider>
  )
}
