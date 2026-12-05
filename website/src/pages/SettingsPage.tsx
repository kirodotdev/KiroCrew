import { lazy, Suspense, useEffect } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { BarChart3, Bell, Brain, Code, Cpu, Fingerprint, Globe, Info, Keyboard, KeyRound, Link2, MessageSquare, Mic, Palette, Plug, Server, Settings2, ShieldCheck, Sparkles, SquareMousePointer, Users, Webhook } from 'lucide-react'
import { KiroGhostMark } from '../components/KiroGhostMark'
import { useAppSelector } from '../store'
import SidePanelLayout from '../components/SidePanelLayout'
import { SUBNAV_PARAM, SUBNAV_LEGACY_PARAMS, deleteSubSelection, toPathSegment, parsePathSegments } from '../components/subNavParams'
import { useSettingHighlight } from '../hooks/useSettingHighlight'
import { useRenderedLocationIsCurrent } from '../hooks/useRenderedLocationIsCurrent'
import { RemoteControlCard } from './settings/RemoteControlCard'
import { RemoteCrewPanel } from './settings/RemoteCrewPanel'
import { useSharedCrewCapabilities } from '../hooks/sharedCrew/useSharedCrew'
import { sharedCrewPreviewOn } from '../api/sharedCrewUi'
import { isEmbeddedPane } from '../lib/embedded'
import { DisplayPanel } from './settings/DisplayPanel'
import { GeneralSettings } from './settings/GeneralSettings'
import { PhoneAccessSection } from './settings/PhoneAccessSection'
import { legacySettingsMove } from './settings/legacySettingsMoves'
import { ChatPanel } from './settings/ChatPanel'
import { SkillsPanel } from './settings/SkillsPanel'
import { VoicePanel } from './settings/VoicePanel'
import { DeveloperPanel } from './settings/DeveloperPanel'
import { SecurityPanel } from './settings/SecurityPanel'
import { ChannelsPanel, CHANNEL_KEYS } from './settings/ChannelsPanel'
import OverviewPage from './OverviewPage'
import { MemoryPanel } from './settings/MemoryPanel'
import { MEMORY_PARAMS, legacyMemoryRedirect } from './settings/memoryRoute'
import { NotificationsPanel } from './settings/NotificationsPanel'
import { ShortcutsPanel } from './settings/ShortcutsPanel'
import { RELEASE_NOTES_LINK, RELEASE_PARAM } from './settings/ReleasesPanel'
import { ImportPanel } from './settings/ImportPanel'
import { ComputerUsePanel } from './settings/ComputerUsePanel'
import { WebhooksPanel } from './settings/WebhooksPanel'
import { PrivacyPanel } from './settings/PrivacyPanel'
import { useConnectionsUiEnabled, useConnectionsUiPending } from '../hooks/useConnectionsUi'
import SettingsSearch from './settings/SettingsSearch'
import { Btn, CardFrameContext, ContentSkeleton } from '../components/ui'
import { DataHomeOwnerStatusNotice } from '../components/DataHomeOwnerNotice'
import ErrorNotice from '../components/ErrorNotice'
import { AGENT_HARNESS_SETTINGS_TAB, isKiroSignInHighlight, KIRO_SIGN_IN_PATH } from './developer/kiroSignInLink'
import { isKasEngineHighlight, KAS_ENGINE_PATH } from './developer/kasEngineLink'
import { useKiroSignInOffered } from './developer/useKiroSignInOffered'
import { useKiroAccountReading } from '../hooks/useKiroAccountReading'

const AgentBackendTab = lazy(() =>
  import('./developer/AgentBackendTab').then(m => ({ default: m.AgentBackendTab })),
)
/** Subagent Settings + Warm Pool, beside the backend picker: both govern how agents run. */
const AgentRunSettings = lazy(() =>
  import('./overview/KiroCrewCfgTab').then(m => ({ default: m.AgentRunSettings })),
)
/** Lazy: the Connections gallery (cards, connect flow, OAuth app parts) is
 *  only needed when that tab opens, so it stays out of the Settings chunk. */
const ConnectionsPage = lazy(() => import('./connections/ConnectionsPage'))
/** Lazy for the same reason: the MCP sign-ins switch is drawn only on the Connections tab. */
const McpSignInsSection = lazy(() =>
  import('./settings/McpSignInsSection').then(m => ({ default: m.McpSignInsSection })),
)
/** Lazy: the list-detail Secrets panel draws only behind the Secrets vault
 *  redesign preview. The default panel stays in this chunk, as it is on main. */
const SecretsPanel = lazy(() =>
  import('./settings/SecretsPanel').then(m => ({ default: m.SecretsPanel })),
)
/** Lazy: the Browser tab's status card and live-view settings are only needed when that tab opens. */
const BrowserPanel = lazy(() =>
  import('./settings/BrowserPanel').then(m => ({ default: m.BrowserPanel })),
)
/**
 * Lazy: the Session Environments card (Coder, Sprites, boxd and Kiro Cloud editors)
 * mounts only behind its feature preview, so most Settings visits never need it.
 */
const SessionEnvironmentsCard = lazy(() =>
  import('./settings/SessionEnvironmentsCard').then(m => ({ default: m.SessionEnvironmentsCard })),
)
/** Lazy: the People tab (connection sources, invites, the people list) is only needed when that tab opens. */
const PeoplePanel = lazy(() =>
  import('./settings/PeoplePanel').then(m => ({ default: m.PeoplePanel })),
)
/** Lazy: the About tab (version, update flow, release notes) is only needed when that tab opens. */
const AboutPanel = lazy(() =>
  import('./settings/AboutPanel').then(m => ({ default: m.AboutPanel })),
)
/** Lazy: the Kiro account tab (sign-in header, Credits card and their reads) is only needed when that tab opens. */
const KiroAccountPanel = lazy(() =>
  import('./developer/KiroAccountPanel').then(m => ({ default: m.KiroAccountPanel })),
)
import { SettingsCard } from '../components/settings'

import { i18nT } from '../i18n/t'
import { usePreviewFlag } from '../hooks/usePreviewFlag'
import { useConfigPendingCount } from './settings/configPendingQuery'
import { PREVIEW_SESSION_ENVIRONMENTS, PREVIEW_WEBHOOKS } from '../utils/previewFlags'
import { GuideTrustRootRegion } from '../guide/trustRoot'
import { isOverviewDrillView } from './overviewDrillViews'
// Group headers double as the grouping KEY (SidePanelLayout starts a new header
// whenever this string changes), so they are resolved inside `buildTabs()` —
// which runs per render — rather than at module load. Translating them at module
// scope would freeze the header in the boot language while the tabs switched.

/**
 * Settings tab descriptors.
 *
 * A FUNCTION, not a module-level array: the labels/descriptions are translated,
 * and a module-level constant would freeze them in whichever language was active
 * at import time — leaving the tab rail English after a language switch. Called
 * once per render inside the component instead.
 *
 * The group headers double as the grouping KEY (SidePanelLayout starts a new
 * header whenever this string changes), so they are resolved here too.
 */
function buildTabs() {
  const GROUP_PREFERENCES = i18nT('settings.groups.preferences')
  const GROUP_SYSTEM = i18nT('settings.groups.system')
  return [
    // OverviewPage's drill-in (`?view=usage`, `?view=wakatime`).
    // Its own entry: inside Overview it was too hard to find. `?store=` picks a bot.
    // Kiro sign-in, on its own tab: the agent harness is one of several things
    // that run as this account (Team Crews and Shared Crews do too), so it is
    // reachable whichever harness is selected.
    // The account is a Kiro account, so its mark is the Kiro ghost on Kiro purple.
    { key: 'kiro-account', tile: 'var(--tile-purple)', label: i18nT('settings.tabs.kiroAccount.label'), icon: <KiroGhostMark size={16} />, description: i18nT('settings.tabs.kiroAccount.description'), ownHeader: true },
    { key: 'general', tile: 'var(--tile-gray)', label: i18nT('settings.tabs.general.label'), icon: <Settings2 size={16} />, description: i18nT('settings.tabs.general.description') },
    { key: 'usage', tile: 'var(--tile-green)', label: i18nT('settings.tabs.usage.label'), icon: <BarChart3 size={16} />, description: i18nT('settings.tabs.usage.description'), drillInParams: ['view'] },
    // The coding-agent switch used to be a
    // Developer-page tab, which the sidebar only shows in Developer Mode. First-run
    // setup now lets a user pick Claude Code, Codex and the rest, so switching
    // agents is an ordinary preference and has to be reachable without that mode.
    // Old `/developer?tab=agent-backend` links are forwarded here by DeveloperPage.
    { key: 'agent', tile: 'var(--tile-teal)', label: i18nT('settings.tabs.agent.label'), icon: <Cpu size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.agent.description') },
    { key: 'chat', tile: 'var(--tile-green)', label: i18nT('settings.tabs.chat.label'), icon: <MessageSquare size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.chat.description'), hostsSubNav: true },
    { key: 'display', tile: 'var(--tile-indigo)', label: i18nT('settings.tabs.display.label'), icon: <Palette size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.display.description'), hostsSubNav: true },
    { key: 'voice', tile: 'var(--tile-pink)', label: i18nT('settings.tabs.voice.label'), icon: <Mic size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.voice.description') },
    { key: 'notifications', tile: 'var(--tile-red)', label: i18nT('settings.tabs.notifications.label'), icon: <Bell size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.notifications.description'), hostsSubNav: true },
    { key: 'shortcuts', tile: 'var(--tile-purple)', label: i18nT('settings.tabs.shortcuts.label'), icon: <Keyboard size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.shortcuts.description') },
    { key: 'skills', tile: 'var(--tile-orange)', label: i18nT('settings.tabs.skills.label'), icon: <Sparkles size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.skills.description') },
    { key: 'memory', tile: 'var(--tile-purple)', label: i18nT('settings.tabs.memory.label'), icon: <Brain size={16} />, group: GROUP_PREFERENCES, description: i18nT('settings.tabs.memory.description'), drillInParams: MEMORY_PARAMS },
    { key: 'channels', tile: 'var(--tile-teal)', label: i18nT('settings.tabs.channels.label'), icon: <Link2 size={16} />, description: i18nT('settings.tabs.channels.description'), hostsSubNav: true },
    { key: 'browser', tile: 'var(--tile-blue)', label: i18nT('settings.tabs.browser.label'), icon: <Globe size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.browser.description') },
    { key: 'computer-use', tile: 'var(--tile-indigo)', label: i18nT('settings.tabs.computerUse.label'), icon: <SquareMousePointer className="lucide-inline" />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.computerUse.description') },
    { key: 'webhooks', tile: 'var(--tile-orange)', label: i18nT('settings.tabs.webhooks.label'), icon: <Webhook size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.webhooks.description') },
    { key: 'instances', tile: 'var(--tile-gray)', label: i18nT('settings.tabs.instances.label'), icon: <Server size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.instances.description') },
    { key: 'people', tile: 'var(--tile-teal)', label: i18nT('sharedCrew.settings_tab_label'), icon: <Users size={16} />, group: GROUP_SYSTEM, description: i18nT('sharedCrew.settings_tab_description') },
    { key: 'privacy', tile: 'var(--tile-blue)', label: i18nT('privacyDisclosure.settingsLabel'), icon: <Fingerprint className="lucide-inline" />, group: GROUP_SYSTEM, description: i18nT('privacyDisclosure.settingsDescription') },
    { key: 'security', tile: 'var(--tile-red)', label: i18nT('settings.tabs.security.label'), icon: <ShieldCheck size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.security.description'), hostsSubNav: true },
    { key: 'connections', tile: 'var(--tile-green)', label: i18nT('settings.tabs.connections.label'), icon: <Plug size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.connections.description') },
    { key: 'secrets', tile: 'var(--tile-gray)', label: i18nT('settings.tabs.secrets.label'), icon: <KeyRound size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.secrets.description'), hostsSubNav: true },
    { key: 'session-environments', tile: 'var(--tile-blue)', label: i18nT('sessionEnvironments.title'), icon: <Server size={16} />, group: GROUP_SYSTEM, description: i18nT('sessionEnvironments.settingsDescription') },
    { key: 'developer', tile: 'var(--tile-gray)', label: i18nT('settings.tabs.developer.label'), icon: <Code size={16} />, group: GROUP_SYSTEM, description: i18nT('settings.tabs.developer.description'), hostsSubNav: true },
    // No 'advanced' tab: Settings -> Advanced (AdvancedPanel, the All settings list)
    // is not routed or searchable, and /settings/advanced opens the first tab.
    // The trailing divider fences off About, the one entry that is not a
    // setting at all. About stays last, where every platform puts it.
    { key: 'about', tile: 'var(--tile-gray)', label: i18nT('settings.tabs.about.label'), icon: <Info size={16} />, dividerBefore: true, description: i18nT('settings.tabs.about.description'), drillInParams: [RELEASE_PARAM] },
  ]
}

/** Base of the Settings path tree. The route is a `/settings/*` splat and the
 *  trailing segments are the navigation state: segment[0] = tab,
 *  segment[1] = a SubNav's second-level selection, deeper segments reserved
 *  (rendered as if absent). Parsing lives in the basePath seam
 *  (SidePanelLayout reads segment[0], SettingsSubNav segment[1]); this
 *  constant is the single spelling handed to both so they cannot drift.
 *  The mobile root list is the bare base with no segments. */
const SETTINGS_BASE_PATH = '/settings'

export default function SettingsPage() {
  // Folded for display on the stable channel (`version_display`), raw
  // `version` fallback for a gateway that predates the field. Display-only:
  // nothing here compares or arms on it.
  const version = useAppSelector(s => s.dashboard.status?.version_display || s.dashboard.status?.version) || '—'
  useSettingHighlight()
  const navigate = useNavigate()
  const location = useLocation()
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()

  // Legacy query-param translation: Settings navigation used to live in query
  // params (?tab=X&sub=Y, with the per-host `channel`/`section` aliases, and
  // before the nav regroup five per-channel tabs — ?tab=slack). All of those
  // URLs survive in bookmarks, command-palette history and docs, so any legacy
  // navigation param in the CURRENT location — at mount and on every later
  // in-place navigation (palette history, in-app legacy links) — is translated
  // into the canonical path form
  // (/settings/<tab>/<sub>) with a REPLACE navigation — back must never land on
  // the pre-translation URL. Deliberately NOT a one-shot: a mount-only
  // translation would leave permanent hybrid URLs for legacy links followed
  // while Settings is already open. Non-navigation params (`highlight`,
  // anything else) ride along untouched. Plain useEffect on purpose: react-router 7 drops
  // navigations fired from useLayoutEffect during the initial mount (its ready
  // flag is set in a passive effect), so the translation must run as a passive
  // effect too. Until it fires, SidePanelLayout treats the segment-less path as
  // the default tab for one frame.
  const search = location.search
  const pathname = location.pathname
  useEffect(() => {
    const qs = new URLSearchParams(search)
    // Fire on legacy-param PRESENCE, not value: even a degenerate `?tab=`
    // must be consumed (stripped with a replace) or it lingers as a permanent
    // hybrid URL. Value handling below decides what it translates TO.
    if (!['tab', SUBNAV_PARAM, ...SUBNAV_LEGACY_PARAMS].some(p => qs.has(p))) return
    // An empty value (`?tab=`) or a dot-only value (`?tab=..` — which URL
    // normalization would resolve outside /settings, and no encoding makes
    // safe) is junk, not navigation intent: treat it as ABSENT so the
    // segment backfill below preserves the path state the link arrived on,
    // while the navigate still strips the param itself.
    let tab = qs.get('tab') || null
    // Canonical `sub` wins BY PRESENCE over the historical per-host aliases —
    // the same precedence SettingsSubNav applies on its read path. A present
    // `?sub=` (even empty) therefore silences the aliases; its empty value
    // then normalizes to "absent" like every other degenerate value, letting
    // the segment backfill below preserve the path selection.
    let sub = qs.has(SUBNAV_PARAM)
      ? qs.get(SUBNAV_PARAM) || null
      : SUBNAV_LEGACY_PARAMS.map(p => qs.get(p)).find(v => v != null) || null
    if (tab === '.' || tab === '..') tab = null
    if (sub === '.' || sub === '..') sub = null
    // Oldest form: the five per-channel tabs collapsed into one Channels tab,
    // so ?tab=slack means the slack pane INSIDE channels. This remap
    // deliberately OVERWRITES any explicit ?sub= (byte-for-byte the historical
    // behavior) — no real writer ever minted the pair, since the per-channel
    // tabs predate the sub level entirely.
    if (tab && CHANNEL_KEYS.includes(tab)) {
      sub = tab
      tab = 'channels'
    }
    // A hand-crafted hybrid can carry path segments AND legacy params. The
    // query expresses the link author's intent, so it wins where it speaks;
    // existing segments fill the gaps — but a segment sub only attaches to
    // its own tab (inheriting it across a query-supplied tab change would
    // strand a selection in a pane that doesn't host it).
    const segs = parsePathSegments(SETTINGS_BASE_PATH, pathname)
    if (tab == null) tab = segs[0] || null
    if (sub == null && tab != null && tab === segs[0]) sub = segs[1] || null
    qs.delete('tab')
    deleteSubSelection(qs)
    const rest = qs.toString()
    // A second-level selection is scoped to the tab that hosts it — an alias
    // arriving without any tab has nothing to attach to and is dropped,
    // exactly what the query model did (aliases were only read by a mounted
    // panel). toPathSegment encodes each value as exactly one segment and
    // rejects dot-only values (`?tab=..` must not resolve outside /settings),
    // so a crafted param can neither mint fake depth nor escape the tree.
    const tabSeg = tab != null ? toPathSegment(tab) : null
    const subSeg = sub != null ? toPathSegment(sub) : null
    const target = tabSeg
      ? subSeg
        ? `${SETTINGS_BASE_PATH}/${tabSeg}/${subSeg}`
        : `${SETTINGS_BASE_PATH}/${tabSeg}`
      : SETTINGS_BASE_PATH
    // A newer navigation still pending means this location is no longer the
    // one to translate; the effect runs again when the router renders it.
    if (!renderedLocationIsCurrent()) return
    navigate({ pathname: target, search: rest ? `?${rest}` : '' }, { replace: true })
  }, [search, pathname, navigate, renderedLocationIsCurrent])

  // Remote Crew is reachable inside an embedded pane: a pane may connect a
  // further crew, and the gateway showing this dashboard adds it as a top-level
  // tab of its own (the chain is flat in the tab bar, a tree in the switcher).
  // A connect that would go too deep, or close a loop, is refused SERVER-SIDE
  // with a reason the panel shows — which is why the tab stays visible rather
  // than disappearing and reading as a missing feature or a stale build.
  const embedded = isEmbeddedPane()
  // Update nudge: dot on the About entry while an update is available. Two
  // independent sources, because they cover different installs: the Electron
  // updater's mirrored flag (desktop only) and the gateway's own verdict (every
  // other shape). Keying on the desktop flag alone left the dot permanently dark
  // on a wheel install, which is the majority of installs.
  //
  // `=== true` is required, not cosmetic: the gateway sends null for a check that
  // never ran or failed, and a truthiness test would keep that dark while a
  // `!== false` test would light it on no evidence.
  // Every `kirocrew://remote-crew/add` link remounts Remote Crew, so a panel
  // already on screen comes back on its first tab with the newest link's values
  // in its add form.
  const crewAddLinkSeq = useAppSelector(s => s.instances.crewForms?.addLinkSeq ?? 0)
  const gatewayUpdateAvailable = useAppSelector(s => s.dashboard.status?.update_available)
  const desktopUpdateAvailable = useAppSelector(s => s.dashboard.desktopUpdateAvailable)
  const updateAvailable = gatewayUpdateAvailable === true || desktopUpdateAvailable
  // Inbound webhooks is preview-gated. The rail and the palette apply that gate
  // through `getAdvertisedSurfaces()`, but this tab is the surface's only
  // advertised home (it is `hiddenFromNav`), so the gate has to be applied here
  // or an unreleased page would be listed for everyone. The hook, rather than a
  // bare `readPreviewFlag`, so toggling it in Settings > Developer > Feature Previews updates this
  // rail without a reload.
  const webhooksPreview = usePreviewFlag(PREVIEW_WEBHOOKS)
  // The `connections_ui` escape hatch: false empties the Connections tab's gallery.
  const connectionsUiEnabled = useConnectionsUiEnabled()
  // Until that config is read, the tab cannot know which layout it has: the
  // OAuth-apps-only forms (off) or the gallery (on). Showing the off forms first
  // would drop a draft typed into them when the read flips the page to on.
  const connectionsUiPending = useConnectionsUiPending()
  const sessionEnvironmentsPreview = usePreviewFlag(PREVIEW_SESSION_ENVIRONMENTS)
  // People exists only while the gateway reports the Shared Crew preview
  // (`KIROCREW_SHARED_CREW_PREVIEW=1`); a browser setting cannot turn it on.
  const sharedCrew = useSharedCrewCapabilities()
  const sharedCrewPreview = sharedCrewPreviewOn(sharedCrew.capabilities)
  // The Kiro account tab exists while the build offers Kiro sign-in or there is
  // a credit reading to show (the phone's only place for it); an unanswered
  // schema hides nothing, so a deep link never lands on a missing tab.
  const kiroSignInOffered = useKiroSignInOffered() !== false
  const { kiroUsageState, kiroAccountEntry } = useKiroAccountReading()
  const allTabs = buildTabs().filter(t =>
    (t.key !== 'webhooks' || webhooksPreview)
    && (t.key !== 'kiro-account' || kiroSignInOffered || kiroAccountEntry)
    && (t.key !== 'session-environments' || sessionEnvironmentsPreview)
    && (t.key !== 'people' || sharedCrewPreview),
  )
  // Review nudge: dot on the Security entry while a settings file edited outside
  // the dashboard waits for Apply or Discard there.
  const configPending = useConfigPendingCount() > 0
  const tabs = allTabs.map(t => (
    t.key === 'about' && updateAvailable ? { ...t, dot: true }
      : t.key === 'security' && configPending
        ? { ...t, dot: true, dotLabel: i18nT('pages.settings.securityPanel.configPending.nav_dot') }
        : t
  ))

  // An Overview drill-in (Usage, WakaTime) draws its own back row and
  // title, so the tab's "Overview" title and the mobile back bar step aside.
  const memorySelection = new URLSearchParams(search)
  const overviewDrillIn = /^\/settings\/usage$/.test(pathname.replace(/\/$/, ''))
    && isOverviewDrillView(memorySelection.get('view'))

  // The release notes used to be a Releases tab of their own and now sit at the
  // foot of About, so its old addresses (`/settings/releases`,
  // `/settings/releases/<version>` and the legacy `?tab=releases`) land there,
  // with the release notes section, or a named version in it, scrolled into
  // view. Rendered in place of
  // the layout so no other tab paints for a frame on the way.
  // Memory used to be an Overview drill-in; its old links (a chat's "Review
  // lessons", bookmarks) land on Settings > Memory with the same store and focus.
  const memoryRedirect = legacyMemoryRedirect(pathname, search)
  if (memoryRedirect) return <Navigate replace to={memoryRedirect} />

  // Addresses of pages that moved. Overview was split up (status to About,
  // usage and WakaTime to Usage), Imports joined General, and Display's
  // Theme, Zoom & Font, View and Sidebar colors pages were regrouped. Any
  // other query (`highlight`) rides along. A legacy query-form address
  // (`?tab=display&highlight=...`) waits for the translate effect above to
  // turn it into the path form, so the forward reads the real tab and page.
  if (!['tab', SUBNAV_PARAM, ...SUBNAV_LEGACY_PARAMS].some(p => memorySelection.has(p))) {
    const [seg0, seg1] = parsePathSegments(SETTINGS_BASE_PATH, pathname)
    const moved = legacySettingsMove(seg0, seg1, memorySelection.get('view'), memorySelection.get('highlight'))
    if (moved) {
      const qs = new URLSearchParams(search)
      if (seg0 === 'overview') qs.delete('view')
      if (moved.view) qs.set('view', moved.view)
      if (moved.highlight) qs.set('highlight', moved.highlight)
      const rest = qs.toString()
      return <Navigate replace to={rest ? `${moved.path}?${rest}` : moved.path} />
    }
  }

  const releasesSegments = parsePathSegments(SETTINGS_BASE_PATH, pathname)
  const legacyReleasesTab = !releasesSegments[0] && memorySelection.get('tab') === 'releases'
  if (releasesSegments[0] === 'releases' || legacyReleasesTab) {
    const qs = new URLSearchParams(search)
    qs.delete('tab')
    // A named version opens that release; the bare address opens the section.
    qs.set(RELEASE_PARAM, releasesSegments[1] || RELEASE_NOTES_LINK)
    const rest = qs.toString()
    return <Navigate replace to={{ pathname: `${SETTINGS_BASE_PATH}/about`, search: rest ? `?${rest}` : '' }} />
  }

  // The sign-in card used to sit on the Agent Harness tab; links to it there
  // (`?highlight=key:kiro-sign-in` or the old search id, in path or legacy
  // `?tab=` form) land on the card's own tab instead.
  const legacySignInTab = releasesSegments[0] || memorySelection.get('tab')
  if (legacySignInTab === AGENT_HARNESS_SETTINGS_TAB && isKiroSignInHighlight(memorySelection.get('highlight'))) {
    return <Navigate replace to={KIRO_SIGN_IN_PATH} />
  }
  // The engine switch used to sit in Developer > Feature previews; links to it
  // there land on the KAS row's engine choice instead.
  if (legacySignInTab === 'developer' && isKasEngineHighlight(memorySelection.get('highlight'))) {
    return <Navigate replace to={KAS_ENGINE_PATH} />
  }

  return (
    <SidePanelLayout
      title={i18nT('nav.account_and_settings')}
      tabs={tabs}
      paneOwnsHeader={overviewDrillIn}
      basePath={SETTINGS_BASE_PATH}
      headerRightDock="bottom-float"
      // Keyed apart from the main window: a pane and the window that holds it
      // are two places the user navigates independently, so opening Remote Crew
      // inside a pane must not move the window's own Settings tab under them.
      rememberKey={embedded ? 'settings-embedded' : 'settings'}
      // Desktop: search lives at the top of the sidebar rail (navTop), pinned
      // while the tab list scrolls. Mobile: the same field is the floating
      // bottom capsule (headerRight + bottom-float). Only one mounts per
      // viewport, so passing both is not a double render.
      navTop={<SettingsSearch />}
      headerRight={<SettingsSearch />}
      footer={<span className="text-[12px] text-muted">{i18nT('pages.settingsPage.kirocrew_v')}{version}</span>}
    >
      {tab => <CardFrameContext.Provider value="grouped">
        <DataHomeOwnerStatusNotice />
        {sharedCrew.isError && !(tab === 'people' && sharedCrewPreview) && (
          <div>
            {/* No hand-off: the active Settings panel may hold an unsaved configuration draft. */}
            <ErrorNotice
              message={sharedCrew.error instanceof Error ? sharedCrew.error.message : i18nT('sharedCrew.people_failed')}
              testId="settings-capabilities-error"
            />
            <Btn onClick={() => { void sharedCrew.refetch() }}>{i18nT('components.mobileConnect.try_again')}</Btn>
          </div>
        )}
        {tab === 'usage' && <div className="flex flex-col gap-6"><OverviewPage only="usage" /><OverviewPage only="wakatime" /></div>}
        {tab === 'general' && <><GeneralSettings /><ImportPanel /></>}
        {tab === 'memory' && <MemoryPanel />}
        {tab === 'kiro-account' && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            <KiroAccountPanel signInOffered={kiroSignInOffered} usage={kiroUsageState} showCredits={kiroAccountEntry} />
          </Suspense>
        )}
        {tab === 'agent' && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            <AgentBackendTab />
          </Suspense>
        )}
        {tab === 'agent' && (
          <Suspense fallback={<ContentSkeleton rows={4} />}>
            <div className="mt-4"><AgentRunSettings /></div>
          </Suspense>
        )}
        {tab === 'chat' && <ChatPanel basePath={SETTINGS_BASE_PATH} />}
        {tab === 'display' && <DisplayPanel basePath={SETTINGS_BASE_PATH} />}
        {tab === 'voice' && <VoicePanel />}
        {tab === 'notifications' && <NotificationsPanel basePath={SETTINGS_BASE_PATH} />}
        {tab === 'shortcuts' && <ShortcutsPanel />}
        {tab === 'skills' && <SkillsPanel />}
        {tab === 'channels' && <ChannelsPanel basePath={SETTINGS_BASE_PATH} />}
        {tab === 'browser' && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            <BrowserPanel />
          </Suspense>
        )}
        {tab === 'computer-use' && <GuideTrustRootRegion><ComputerUsePanel /></GuideTrustRootRegion>}
        {tab === 'webhooks' && <WebhooksPanel />}
        {tab === 'instances' && (
          <>
            <RemoteCrewPanel key={crewAddLinkSeq} />
            {/* Below the panel's Settings section: Settings -> Advanced is not routed. */}
            <RemoteControlCard />
            <PhoneAccessSection />
          </>
        )}
        {tab === 'people' && sharedCrewPreview && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            <PeoplePanel />
          </Suspense>
        )}
        {tab === 'privacy' && <PrivacyPanel />}
        {tab === 'security' && <GuideTrustRootRegion><SecurityPanel basePath={SETTINGS_BASE_PATH} /></GuideTrustRootRegion>}
        {tab === 'connections' && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            {connectionsUiPending
              ? <ContentSkeleton rows={6} />
              : <ConnectionsPage servicesEnabled={connectionsUiEnabled} />}
            <McpSignInsSection />
          </Suspense>
        )}
        {tab === 'secrets' && (
          <GuideTrustRootRegion>
            <Suspense fallback={<ContentSkeleton rows={6} />}>
              <SecretsPanel basePath={SETTINGS_BASE_PATH} />
            </Suspense>
          </GuideTrustRootRegion>
        )}
        {tab === 'session-environments' && sessionEnvironmentsPreview && (
          <SettingsCard>
            <Suspense fallback={<ContentSkeleton rows={6} />}>
              <SessionEnvironmentsCard />
            </Suspense>
          </SettingsCard>
        )}
        {tab === 'developer' && <DeveloperPanel basePath={SETTINGS_BASE_PATH} />}
        {tab === 'about' && (
          <Suspense fallback={<ContentSkeleton rows={6} />}>
            <OverviewPage only="status" />
            <AboutPanel />
          </Suspense>
        )}
      </CardFrameContext.Provider>}
    </SidePanelLayout>
  )
}
