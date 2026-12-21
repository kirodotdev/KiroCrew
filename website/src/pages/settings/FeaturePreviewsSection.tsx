import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Trans } from 'react-i18next'
import { settingsPath } from '../../components/settingsPath'
import GoLink from '../../guide/GoLink'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowRight, ExternalLink } from 'lucide-react'

import { SettingsSection, SettingsCard, SettingsToggle } from '../../components/settings'
import { FeaturePreviewIntroButton, type FeaturePreviewIntro } from '../../components/FeaturePreviewIntroDialog'
import { usePreviewFlag, useRemoteCrewChat } from '../../hooks/usePreviewFlag'
import { clearPreviewFlagWriteError, usePreviewFlagWriteError, whenPreviewFlagSaved } from '../../hooks/usePreviewFlagServerSync'
import ErrorNotice from '../../components/ErrorNotice'
import { Badge, Btn } from '../../components/ui'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { useSharedCrewPreviewSetting } from './sharedCrewPreviewSetting'
import { useSharedCrewCapabilities } from '../../hooks/sharedCrew/useSharedCrew'
import { guidanceDirs, rulesDirs, WORKER_GUIDANCE_DOC } from '../../lib/workerGuidance'
import { PREVIEW_APP_BROWSER_SDK, PREVIEW_ARTIFACT_DEPLOY, PREVIEW_BACKGROUND_COMPACTION, PREVIEW_BOT_CHAT_APP_TOOLS, PREVIEW_BOT_MESSAGING, PREVIEW_BRIDGE_APPROVALS, PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, previewMissing, SLACK_V2_DOC, PREVIEW_CHAT_RUNTIME_SHARING, PREVIEW_CONDUCTOR_WORKER_GUIDANCE, PREVIEW_CONNECTED_COMPUTERS, PREVIEW_CREW_API_DATA, PREVIEW_CREW_CLIENT, PREVIEW_CREW_OAUTH, PREVIEW_CREW_REPLY_STATUS, PREVIEW_DASHBOARD_STALE_FIELDS, PREVIEW_DASHBOARD_STALE_WAKE, PREVIEW_EXPLORE, PREVIEW_FOLDER_CONDUCTOR, PREVIEW_INSTALLED_APP_CREW_API, PREVIEW_KAS_SUBAGENTS, PREVIEW_POD_HOST_SIGN_IN, PREVIEW_REMOTE_CREW_CHAT, PREVIEW_SESSION_ENVIRONMENTS, PREVIEW_SESSION_HARNESS, PREVIEW_USAGE_LIMIT_PAUSE, PREVIEW_USAGE_LIMIT_WINDOWS, PREVIEW_VISUAL_REFRESH, PREVIEW_WEBHOOKS, PREVIEW_WIDGETS, PREVIEW_WORKER_GRILL, readPreviewFlag, setPreviewFlag, setRemoteCrewChat, PREVIEW_KAS_BACKGROUND_JOBS, PREVIEW_RUNTIME_FABRIC } from '../../utils/previewFlags'
import ErrorBoundary from '../../components/ErrorBoundary'
import { DecisionsCard } from './DecisionsCard'
import { RemoteDispatchCard } from './RemoteDispatchCard'
import { EditionPreviewRows } from './EditionPreviewRows'
import { ReplyThreadsRow } from './ReplyThreadsRow'
import { ChatRuntimeSharingHarnessRows } from './ChatRuntimeSharingHarnessRows'
import { KasAutoBackgroundRow } from './KasAutoBackgroundRow'
import { i18nT } from '../../i18n/t'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'
import { LOCKED_FEATURE_PREVIEWS, useControlLocked } from '../../utils/editionLocks'
import { RestartRequiredBadge } from '../../components/settingRef/RestartRequiredBadge'


/**
 * Settings > Developer > Feature Previews — opt in to surfaces that ship in the
 * bundle but are not released yet (see `utils/previewFlags.ts`).
 *
 * The first page of the Developer tab's SubNav (`DeveloperPanel.tsx`), above
 * the internals pages: a reader looking for "how do I turn the unfinished
 * thing on" finds it first. `DeveloperPage.tsx` redirects the old
 * `/developer?tab=feature-previews` link here.
 *
 * The USER-FACING copy says "features" and "pages", never "surfaces": `Surface`
 * is the registry's internal term and means nothing to the operator reading the
 * toggle. The component and catalog keys keep the code vocabulary on purpose —
 * they name the mechanism, not the copy. The catalog keys also keep their
 * historical `pages.developer.featurePreviewsTab.*` namespace: renaming seven
 * keys across fourteen catalogs buys no user-visible change.
 *
 * ONE ROW PER FEATURE, grouped by what the feature is about: each group is a
 * heading over one group box (`PreviewGroup`), and every direct child of that
 * card is one feature's row. Everything that belongs to a feature lives inside
 * its row: the headline, the sentence explaining what state it is in, its
 * toggle, and any ingress that only appears once it is on. A reader scanning the
 * page can then take a row as the whole story of one preview, rather than
 * pairing a row against an ingress rendered somewhere below it.
 *
 * One explicit row per preview flag rather than a loop over a table: the copy
 * has to be a static `i18nT('literal')` call for `check-i18n-keys.mjs` to
 * resolve it, and a table of key strings indexed per row is exactly the dynamic
 * pattern that gate cannot follow. A preview flag is also meant to be
 * short-lived, so the cost of a row is paid once and then deleted with it.
 *
 * Under `pages/settings/` ON PURPOSE, reversing the old tab's stance:
 * `gen-settings-registry.mjs` scans this directory, so these toggles ARE
 * indexed into Settings search (`PANEL_TAB_MAP` maps this file to `developer`).
 * The old tab kept itself out of the index so that searching "webhooks" would
 * not advertise a hidden page. In Settings the calculus flips: a control the
 * user can see on a Settings pane but cannot find through Settings search is
 * the exact coverage gap the settings-coverage gate exists to close, and what
 * the search hit reaches is the opt-in switch — labelled as a preview — not the
 * page it holds. The PAGE stays un-advertised: `getAdvertisedSurfaces()` and
 * the Search Everywhere Pages provider still filter it until the flag is on.
 *
 * No `configKey` on the `previewFlags.ts` toggles. That prop only feeds
 * `settingsRegistry.gen.ts` and the `<SettingRef>` deep link; it does not pick
 * how a toggle saves (these write through `setPreviewFlag`: the browser cache,
 * then `dashboard.feature_previews.<name>`). Without it the
 * `dashboard.feature_previews.*` paths are not in the registry, so a
 * `<SettingRef>` naming one falls back to its file/CLI hint. Search deep-links
 * still reach every toggle through its registry id + `data-setting-label`,
 * which need no configKey.
 *
 * The Decisions toggle (now in `DecisionsCard.tsx`) carries no `configKey` either,
 * for a different reason: it writes no config path. Its value is the KEYSTONE
 * `decisions_consent.json`, reached through `/api/decisions/consent`, because
 * `config.json` is writable by an auto-approved agent shell and consent to send
 * message text off the machine must not be (see `decisionsPreview.ts`). A
 * `configKey` naming a config path nothing reads would be the drift the
 * `test_settingref_schema_fixture.py` guard exists to catch, so its absence here
 * is asserted by `decisionsPreview.test.ts`.
 *
 * Each row may also carry a "See what it looks like" button (`FeaturePreviewIntroButton`)
 * opening a dialog with a REAL capture of the surface the flag reveals, a
 * sentence on what it does, where it appears once on, and the same switch again.
 * The intro is defined right here next to its row — the row IS the preview's
 * definition — as a render-time builder rather than a table of catalog keys,
 * for the same `check-i18n-keys.mjs` reason the rows are not a loop: the gate
 * resolves a literal `i18nT('…')`, not a key read out of a nested object. A
 * preview whose surface has not been captured yet (below: "Chat on a crew",
 * whose menu entry only exists with a live tunnel to a second machine, which an
 * isolated capture instance cannot honestly stage) simply has no builder and so
 * no button — never a dialog with an empty frame.
 */

/** Public paths of the captures; the files ride `public/`, never a JS chunk. */
const MEDIA_BASE = '/app-assets/feature-previews'

/** Webhooks: the `/webhooks` page itself, the flag's only door. */
function webhooksIntro(): FeaturePreviewIntro {
  return {
    summary: i18nT('pages.developer.featurePreviewsTab.intro.webhooks_summary'),
    whereToFind: i18nT('pages.developer.featurePreviewsTab.intro.webhooks_where'),
    media: [
      {
        kind: 'image',
        light: `${MEDIA_BASE}/webhooks-page-light.png`,
        dark: `${MEDIA_BASE}/webhooks-page-dark.png`,
        caption: i18nT('pages.developer.featurePreviewsTab.intro.webhooks_media_page'),
      },
    ],
  }
}

/**
 * The card label of *flag*, for the notice that names a switch the gateway
 * refused. A `switch` of literal `i18nT` calls rather than a table, for the
 * same `check-i18n-keys.mjs` reason the cards are not a loop.
 */
function previewFlagLabel(flag: string): string {
  switch (flag) {
    case PREVIEW_ARTIFACT_DEPLOY: return i18nT('pages.developer.featurePreviewsTab.artifact_deploy')
    case PREVIEW_BOT_CHAT_APP_TOOLS: return i18nT('pages.developer.featurePreviewsTab.bot_chat_app_tools')
    case PREVIEW_WEBHOOKS: return i18nT('pages.developer.featurePreviewsTab.webhooks')
    case PREVIEW_EXPLORE: return i18nT('pages.developer.featurePreviewsTab.explore')
    case PREVIEW_CREW_OAUTH: return i18nT('pages.developer.featurePreviewsTab.crew_oauth')
    case PREVIEW_BOT_MESSAGING: return i18nT('pages.developer.featurePreviewsTab.bot_messaging')
    case PREVIEW_REMOTE_CREW_CHAT: return i18nT('pages.developer.featurePreviewsTab.chat_on_a_crew')
    case PREVIEW_FOLDER_CONDUCTOR: return i18nT('pages.developer.featurePreviewsTab.folder_conductor')
    case PREVIEW_DASHBOARD_STALE_FIELDS: return i18nT('pages.developer.featurePreviewsTab.dashboard_stale_fields')
    case PREVIEW_DASHBOARD_STALE_WAKE: return i18nT('pages.developer.featurePreviewsTab.dashboard_stale_wake')
    case PREVIEW_BRIDGE_APPROVALS: return i18nT('pages.developer.featurePreviewsTab.bridge_approvals')
    case PREVIEW_SLACK_V2: return i18nT('pages.developer.featurePreviewsTab.slack_v2')
    case PREVIEW_MCP_EVENTS: return i18nT('pages.developer.featurePreviewsTab.mcp_events')
    case PREVIEW_CHAT_RUNTIME_SHARING: return i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing')
    case PREVIEW_RUNTIME_FABRIC: return i18nT('pages.developer.featurePreviewsTab.runtime_fabric')
    case PREVIEW_KAS_SUBAGENTS: return i18nT('pages.developer.featurePreviewsTab.kas_subagents')
    case PREVIEW_KAS_BACKGROUND_JOBS: return i18nT('pages.developer.featurePreviewsTab.kas_background_jobs')
    case PREVIEW_POD_HOST_SIGN_IN: return i18nT('pages.developer.featurePreviewsTab.pod_host_sign_in')
    case PREVIEW_WORKER_GRILL: return i18nT('pages.developer.featurePreviewsTab.worker_grill')
    case PREVIEW_USAGE_LIMIT_WINDOWS: return i18nT('pages.developer.featurePreviewsTab.usage_limit_windows')
    case PREVIEW_USAGE_LIMIT_PAUSE: return i18nT('pages.developer.featurePreviewsTab.usage_limit_pause')
    case PREVIEW_BACKGROUND_COMPACTION: return i18nT('pages.developer.featurePreviewsTab.background_compaction')
    case PREVIEW_CONDUCTOR_WORKER_GUIDANCE: return i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance')
    case PREVIEW_CREW_REPLY_STATUS: return i18nT('pages.developer.featurePreviewsTab.crew_reply_status')
    case PREVIEW_CREW_API_DATA: return i18nT('pages.developer.featurePreviewsTab.crew_api_data')
    case PREVIEW_CREW_CLIENT: return i18nT('pages.developer.featurePreviewsTab.crew_client')
    case PREVIEW_APP_BROWSER_SDK: return i18nT('pages.developer.featurePreviewsTab.app_browser_sdk')
    case PREVIEW_INSTALLED_APP_CREW_API: return i18nT('pages.developer.featurePreviewsTab.installed_app_crew_api')
    case PREVIEW_WIDGETS: return i18nT('pages.developer.featurePreviewsTab.widgets')
    case PREVIEW_SESSION_ENVIRONMENTS: return i18nT('sessionEnvironments.title')
    case PREVIEW_SESSION_HARNESS: return i18nT('pages.developer.featurePreviewsTab.session_harness')
    case PREVIEW_CONNECTED_COMPUTERS: return i18nT('connectedComputers.preview.label')
    case PREVIEW_VISUAL_REFRESH: return i18nT('pages.developer.featurePreviewsTab.visual_refresh')
    default: return i18nT('pages.settings.developerPanel.feature_previews')
  }
}

/**
 * `data-setting-key` anchor on the section wrapper, for
 * `?highlight=key:<this>` — what the old `/developer?tab=feature-previews`
 * link redirects to (`DeveloperPage.tsx`). Not a config path and not a registry entry: it only
 * exists so useSettingHighlight's direct DOM lookup can ring the whole section.
 * Neither the settings extractor (which reads `configKey` props on Settings*
 * primitives) nor the SettingRef call-site guard (which scans `<SettingRef>`)
 * sees a bare `data-setting-key` attribute, so it cannot leak into search or
 * pose as a schema path.
 */
export const FEATURE_PREVIEWS_HIGHLIGHT_ANCHOR = 'feature-previews-section'

/** Millisecond bound matching Tailnet's cold-restart allowance. */
export const SHARED_CREW_RESTART_VERIFY_TIMEOUT_MS = 60_000

/**
 * One group of preview rows: a heading over ONE group box, each direct child of
 * the card a row. The whole group, heading included, is hidden while its box
 * holds no row (`:has` over the box's `:empty`, the group's OWN box only, so a
 * row that is itself a box and renders empty never hides the group): an LTS build withholds the flag
 * rows, and a config-backed card renders nothing until its read answers, so a
 * heading is never left standing over an empty box.
 */
function PreviewGroup({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <div className="mt-6 first:mt-0 has-[>[data-settings-card]>[data-settings-box]:empty]:hidden has-[>div>[data-settings-card]>[data-settings-box]:empty]:hidden">
      {title ? (
        <SettingsSection title={title}>
          <SettingsCard>{children}</SettingsCard>
        </SettingsSection>
      ) : (
        <SettingsCard>{children}</SettingsCard>
      )}
    </div>
  )
}

/** The text-link look shared by the in-app ingress buttons under a row. */
/**
 * The Channel servers switch as the gateway applies it: the value it reports it
 * started with (`/api/status` `slack_v2_at_start`), or the value a restart
 * from this row applied. Until the gateway answers, what this page load first read.
 * Module scope, so a switch to another Settings tab and back (which remounts this
 * section) keeps an unapplied flip showing its restart controls.
 */
let slackV2AtLoad: boolean | undefined
/**
 * When this row's restart was accepted: a status read from before then still names
 * the old gateway, so the applied value stands until a later read replaces it.
 */
let slackV2RestartAt = 0
/** The MCP events switch as the gateway applies it (`mcp_events_at_start`), kept the
 *  same way as Slack v2's: it is also read only at gateway start. */
let mcpEventsAtLoad: boolean | undefined
/** Bot messaging as the gateway runs it (`bot_messaging_at_start`), kept the same
 *  way as Slack v2's: the gateway starts its server at start only. */
let botMessagingAtLoad: boolean | undefined

/** Tests only: forget what this page load first read, as a fresh load would. */
export function resetSlackV2AtLoadForTests(): void {
  slackV2AtLoad = undefined
  slackV2RestartAt = 0
  mcpEventsAtLoad = undefined
  botMessagingAtLoad = undefined
}

const INGRESS_BUTTON_CLASS =
  'inline-flex items-center gap-1.5 text-[13px] font-medium text-accent bg-transparent border-none cursor-pointer px-0 py-1 hover:underline'

/** The line under a dependent preview whose prerequisite, MCP events, is off:
 *  what it needs, and a guide link to that row (`<GoLink kind="setting">`, so the
 *  guide's own spotlight scrolls to it, focuses its switch and highlights it).
 *  *saved* says whether the dependent is saved on: then it reads "Saved on, but
 *  off until MCP events is on." */
function NeedsMcpEvents({ saved, testId }: { saved: boolean; testId: string }) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 pb-1 text-[12px] text-muted" data-testid={testId}>
      {/* One string with the link inside, so a translator can move it. */}
      <span>
        <Trans
          i18nKey={saved ? 'pages.developer.featurePreviewsTab.needs_mcp_events_saved' : 'pages.developer.featurePreviewsTab.needs_mcp_events'}
          components={{ go: <GoLink kind="setting" id="developer.mcp-events" className="text-accent hover:underline">{null}</GoLink> }}
        />
      </span>
    </div>
  )
}

export function FeaturePreviewsSection() {
  const navigate = useNavigate()
  const artifactDeploy = usePreviewFlag(PREVIEW_ARTIFACT_DEPLOY)
  const webhooks = usePreviewFlag(PREVIEW_WEBHOOKS)
  const remoteCrewChat = useRemoteCrewChat()
  const folderConductor = usePreviewFlag(PREVIEW_FOLDER_CONDUCTOR)
  const dashboardStaleFields = usePreviewFlag(PREVIEW_DASHBOARD_STALE_FIELDS)
  const dashboardStaleWake = usePreviewFlag(PREVIEW_DASHBOARD_STALE_WAKE)
  const bridgeApprovals = usePreviewFlag(PREVIEW_BRIDGE_APPROVALS)
  const mcpEvents = usePreviewFlag(PREVIEW_MCP_EVENTS)
  // Slack v2 as saved, and whether it is in force: it needs MCP events, which the
  // person turns on. With MCP events off the saved value is kept but is off.
  const slackV2Saved = usePreviewFlag(PREVIEW_SLACK_V2)
  const slackV2Missing = previewMissing(PREVIEW_SLACK_V2, f => (f === PREVIEW_MCP_EVENTS ? mcpEvents : readPreviewFlag(f)))
  const slackV2 = slackV2Saved && slackV2Missing.length === 0
  // The gateway reads this switch only at start, so a saved flip it has not applied
  // still needs a restart after a reload; the baseline is what it started with.
  const slackV2StatusQuery = useQuery({
    queryKey: ['slack-v2-at-start'],
    queryFn: async () => (await api.status()) as { slack_v2_at_start?: unknown; slack_v2_configured?: unknown; mcp_events_at_start?: unknown; bot_messaging_at_start?: unknown },
    // Re-read on a timer too: a restart from outside this row keeps the page, and
    // the new gateway's start value replaces the baseline.
    staleTime: 30_000,
    refetchInterval: 30_000,
  })
  const slackV2Status = slackV2StatusQuery.data
  const slackV2AtStart = slackV2Status?.slack_v2_at_start
  // Until config names a server a restart starts none, so turning on offers no
  // restart; turning off still does, since servers may be running. Unknown (the
  // status read failed or is pending) is not "none": the restart stays offered.
  const slackV2Configured = slackV2Status?.slack_v2_configured !== false
  if (typeof slackV2AtStart === 'boolean' && slackV2StatusQuery.dataUpdatedAt > slackV2RestartAt) {
    slackV2AtLoad = slackV2AtStart
  }
  if (slackV2AtLoad === undefined) slackV2AtLoad = slackV2
  const mcpEventsAtStart = slackV2Status?.mcp_events_at_start
  if (typeof mcpEventsAtStart === 'boolean' && slackV2StatusQuery.dataUpdatedAt > slackV2RestartAt) {
    mcpEventsAtLoad = mcpEventsAtStart
  }
  if (mcpEventsAtLoad === undefined) mcpEventsAtLoad = mcpEvents
  // MCP events is read at start like Slack v2: a flip waits for a restart.
  const mcpEventsNeedsRestart = mcpEvents !== mcpEventsAtLoad
  const slackV2NeedsRestart = slackV2 !== slackV2AtLoad
    && (slackV2Configured || !slackV2)
  const restartBadge = <RestartRequiredBadge />
  const chatRuntimeSharing = usePreviewFlag(PREVIEW_CHAT_RUNTIME_SHARING)
  const runtimeFabric = usePreviewFlag(PREVIEW_RUNTIME_FABRIC)
  const kasSubagents = usePreviewFlag(PREVIEW_KAS_SUBAGENTS)
  const kasBackgroundJobs = usePreviewFlag(PREVIEW_KAS_BACKGROUND_JOBS)
  const podHostSignIn = usePreviewFlag(PREVIEW_POD_HOST_SIGN_IN)
  const workerGrill = usePreviewFlag(PREVIEW_WORKER_GRILL)
  const usageLimitWindows = usePreviewFlag(PREVIEW_USAGE_LIMIT_WINDOWS)
  const usageLimitPause = usePreviewFlag(PREVIEW_USAGE_LIMIT_PAUSE)
  const backgroundCompaction = usePreviewFlag(PREVIEW_BACKGROUND_COMPACTION)
  const workerGuidance = usePreviewFlag(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
  const crewReplyStatus = usePreviewFlag(PREVIEW_CREW_REPLY_STATUS)
  const crewApiData = usePreviewFlag(PREVIEW_CREW_API_DATA)
  const crewClient = usePreviewFlag(PREVIEW_CREW_CLIENT)
  // Kiro Managed Environments needs sign-in values a plain install does not hold, so
  // its row shows where the gateway says they are set (`managed_env_available`) OR
  // the stored switch is already on: the gateway still offers the lane then, and
  // this row is the only way to turn it off. Never under the LTS lock.
  const managedEnvAvailable = useQuery<{ managed_env_available?: boolean }>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  }).data?.managed_env_available === true
  const appBrowserSdk = usePreviewFlag(PREVIEW_APP_BROWSER_SDK)
  const installedAppCrewApi = usePreviewFlag(PREVIEW_INSTALLED_APP_CREW_API)
  const widgets = usePreviewFlag(PREVIEW_WIDGETS)
  const sessionEnvironments = usePreviewFlag(PREVIEW_SESSION_ENVIRONMENTS)
  const sessionHarness = usePreviewFlag(PREVIEW_SESSION_HARNESS)
  const connectedComputers = usePreviewFlag(PREVIEW_CONNECTED_COMPUTERS)
  const botChatAppTools = usePreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS)
  const explore = usePreviewFlag(PREVIEW_EXPLORE)
  const crewOauth = usePreviewFlag(PREVIEW_CREW_OAUTH)
  // Bot messaging: its one switch, the events it needs included.
  const botMessaging = usePreviewFlag(PREVIEW_BOT_MESSAGING)
  // The gateway's own answer, not this page's first read: a reload after an
  // unapplied flip must still offer the restart.
  const botMessagingAtStart = slackV2Status?.bot_messaging_at_start
  if (typeof botMessagingAtStart === 'boolean' && slackV2StatusQuery.dataUpdatedAt > slackV2RestartAt) {
    botMessagingAtLoad = botMessagingAtStart
  }
  if (botMessagingAtLoad === undefined) botMessagingAtLoad = botMessaging
  const botMessagingNeedsRestart = botMessaging !== botMessagingAtLoad
  const visualRefresh = usePreviewFlag(PREVIEW_VISUAL_REFRESH)
  const writeError = usePreviewFlagWriteError()
  // An LTS build ships no Feature Preview (RFC D12): the flag rows, their "See what
  // it looks like" intros and the edition rows go; every other row here stays.
  const previewsOff = useControlLocked(LOCKED_FEATURE_PREVIEWS)
  const [gatewayRestarting, setGatewayRestarting] = useState(false)
  const [restartFailed, setRestartFailed] = useState(false)
  const sharedCrewPreview = useSharedCrewPreviewSetting({ poll: gatewayRestarting })
  const sharedCrewSetting = sharedCrewPreview.setting
  const { capabilities } = useSharedCrewCapabilities()
  const connectedComputersUnavailable = (sharedCrewSetting?.active ?? capabilities.shared_crew_preview) === true
  // The stored choice and what this gateway started with disagree: a restart applies it.
  const sharedCrewNeedsRestart = !!sharedCrewSetting && (sharedCrewSetting.restart_required
    || (!sharedCrewSetting.env_override && sharedCrewSetting.enabled !== sharedCrewSetting.active))
  // A dropped restart response is ambiguous until the setting can be read back.
  const restartRefusal = useRestartRefusal(() => {
    setGatewayRestarting(false)
    setRestartFailed(true)
  })
  // The Channel servers row's own restart: the Shared Crew restart above settles by
  // reading the Shared Crew setting back, which says nothing about this switch.
  const [slackV2RestartFailed, setChannelRestartFailed] = useState(false)
  // No answer at all (a dropped connection): the restart may or may not have run.
  const [slackV2RestartUnanswered, setChannelRestartUnanswered] = useState(false)
  const [, setSlackV2Applied] = useState(0)
  // A restart this row started and the gateway accepted: confirmed until the next flip.
  const [slackV2Restarted, setChannelRestarted] = useState(false)
  // Which row's restart button was pressed: its notices show under that row.
  const [restartRow, setRestartRow] = useState<'slack' | 'mcp'>('slack')
  const applySlackV2 = ({ slack: saved, mcp }: { slack: boolean; mcp: boolean }) => {
    // shortcut: an accepted restart counts as applied, since the gateway reads the
    // switch at start; upgrade when the gateway reports the value it started with.
    slackV2AtLoad = saved
    mcpEventsAtLoad = mcp
    slackV2RestartAt = Date.now()
    setChannelRestarted(true)
    setSlackV2Applied(n => n + 1)
  }
  // What the gateway started with before this restart, put back if the restart's
  // worker refuses it after the request was answered.
  const slackV2BeforeRestart = useRef<boolean | undefined>(undefined)
  const mcpEventsBeforeRestart = useRef<boolean | undefined>(undefined)
  const slackV2RestartRefusal = useRestartRefusal(() => {
    slackV2AtLoad = slackV2BeforeRestart.current
    mcpEventsAtLoad = mcpEventsBeforeRestart.current
    slackV2RestartAt = 0
    setChannelRestarted(false)
    setChannelRestartFailed(true)
    setSlackV2Applied(n => n + 1)
  })
  const restartForSlackV2 = useMutation({
    // The switch's queued saves land first, so the gateway starts with the value
    // the page shows; a refused save has already put the switch back, so the
    // value read after them is the one the restart applies.
    mutationFn: async () => {
      await whenPreviewFlagSaved(PREVIEW_SLACK_V2)
      await whenPreviewFlagSaved(PREVIEW_MCP_EVENTS)
      const mcp = readPreviewFlag(PREVIEW_MCP_EVENTS)
      const saved = readPreviewFlag(PREVIEW_SLACK_V2) && mcp
      await api.restartGateway()
      return { slack: saved, mcp }
    },
    onMutate: () => {
      setChannelRestartFailed(false)
      setChannelRestarted(false)
      setChannelRestartUnanswered(false)
      slackV2BeforeRestart.current = slackV2AtLoad
      mcpEventsBeforeRestart.current = mcpEventsAtLoad
      slackV2RestartRefusal.begin()
    },
    onSuccess: applySlackV2,
    onError: (e: unknown) => {
      slackV2RestartRefusal.end()
      // Declined at the "work is running" confirmation: nothing failed or restarted.
      if (e instanceof WorkConfirmDeclined) return
      // A refusal says so. A request that never got an answer proves nothing, so
      // the flip stays waiting, the button stays, and the notice says it is unsure.
      if (e instanceof ApiError) setChannelRestartFailed(true)
      else setChannelRestartUnanswered(true)
    },
  })
  const restartGateway = useMutation({
    mutationFn: () => api.restartGateway(),
    onMutate: () => { setRestartFailed(false); restartRefusal.begin() },
    onSuccess: () => setGatewayRestarting(true),
    onError: (e: unknown) => {
      // The person declined the "work is running" confirmation: nothing failed.
      if (e instanceof WorkConfirmDeclined) {
        restartRefusal.end()
        setGatewayRestarting(false)
      } else if (e instanceof ApiError) {
        restartRefusal.end()
        setGatewayRestarting(false)
        setRestartFailed(true)
      } else {
        setGatewayRestarting(true)
      }
    },
  })

  useEffect(() => {
    if (!gatewayRestarting) return

    const timeoutId = window.setTimeout(() => {
      setGatewayRestarting(false)
      setRestartFailed(true)
    }, SHARED_CREW_RESTART_VERIFY_TIMEOUT_MS)

    return () => window.clearTimeout(timeoutId)
  }, [gatewayRestarting])

  useEffect(() => {
    if (sharedCrewNeedsRestart) return
    setGatewayRestarting(false)
    setRestartFailed(false)
  }, [sharedCrewNeedsRestart])
  return (
    // The wrapper exists for the legacy redirect: `?highlight=key:<anchor>`
    // rings whatever element carries that `data-setting-key`, so this rings
    // the WHOLE preview list — intro and every group — rather than one row. A
    // reader arriving from an old Feature Previews bookmark asked a
    // section-sized question ("where did the tab go?"), and a single ringed
    // row answers a different one ("is this row selected?").
    <div data-setting-key={FEATURE_PREVIEWS_HIGHLIGHT_ANCHOR}>
      {/* The gateway refused a toggle and the switch went back to its stored
          value. Said once for the page, at its top, and naming the
          switch, so a refused click on a row further down still says which
          switch moved back and why. */}
      {writeError && (
        <ErrorNotice
          testId="feature-previews-save-error"
          message={writeError.denied
            ? i18nT('pages.settings.developerPanel.feature_previews_save_denied', { name: previewFlagLabel(writeError.flag) })
            : i18nT('pages.settings.developerPanel.feature_previews_save_failed', { name: previewFlagLabel(writeError.flag) })}
          onDismiss={clearPreviewFlagWriteError}
          // The hand-off is safe here: this section holds no draft input, and the
          // refused switch already shows its stored value, so leaving loses nothing.
          askAgent
          className="mb-2"
        />
      )}

      <PreviewGroup title={i18nT('pages.settings.developerPanel.group_crew_and_bots')}>
        {/* Shared Crew (People, invites, shared sessions). Unlike the flags here, the
            switch is not a browser setting: it is the owner's stored choice behind
            `/api/shared-crew/preview` (a keystone file), which the gateway reads at
            start, so a change waits for a restart -- the row's tip says so before
            the switch is touched, and the warn-coloured notice below appears only
            while a restart is actually pending. No
            `configKey` and no `previewFlags.ts`
            entry for that reason. The row shows whether or not the People tab
            does; a gateway without the route, or a caller who is not the owner,
            gets no row. */}
        {sharedCrewPreview.visible && (
          <div>
            <SettingsToggle
              label={i18nT('sharedCrew.preview_title')}
              hint={i18nT('sharedCrew.preview_hint')}
              checked={!!sharedCrewSetting && (sharedCrewSetting.env_override || sharedCrewSetting.enabled)}
              disabled={!sharedCrewSetting || sharedCrewSetting.env_override || sharedCrewPreview.saving}
              onChange={sharedCrewPreview.set}
            />
            {sharedCrewSetting?.env_override && (
              <p className="text-[12px] text-muted pt-1" data-testid="shared-crew-preview-env">{i18nT('sharedCrew.preview_env_on')}</p>
            )}
            {sharedCrewNeedsRestart && (
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1" data-testid="shared-crew-preview-restart">
                <span className="text-[12px] text-warn">{i18nT('sharedCrew.preview_restart_notice')}</span>
                <Btn onClick={() => restartGateway.mutate()} disabled={restartGateway.isPending || gatewayRestarting} data-testid="shared-crew-preview-restart-button">
                  {restartGateway.isPending || gatewayRestarting ? i18nT('sharedCrew.preview_restarting') : i18nT('sharedCrew.preview_restart')}
                </Btn>
              </div>
            )}
            {/* The hand-off is safe here: the section holds no draft input. */}
            {sharedCrewPreview.loadError && <ErrorNotice variant="inline" askAgent message={i18nT('sharedCrew.preview_load_failed')} testId="shared-crew-preview-load-error" />}
            {sharedCrewPreview.saveFailed && <ErrorNotice variant="inline" askAgent message={i18nT('sharedCrew.preview_save_failed')} testId="shared-crew-preview-save-error" />}
            {restartFailed && <ErrorNotice variant="inline" askAgent message={i18nT('sharedCrew.preview_restart_failed')} testId="shared-crew-preview-restart-error" />}
          </div>
        )}
        {/* A chat dispatched to another MACHINE over the instances tunnel.

            ONE row for both halves of that feature: starting a chat on a crew and
            listing that crew's sessions in the sidebar. They were two switches, and
            one on with the other off let a user open a chat on a crew and then find
            no crew group to return to it from.

            NO ingress button: turning it on puts the create-menu entry back in the
            same tick, and that menu is already in front of the user.

            NO "See what it looks like" yet either, and that is the missing-capture rule, not
            an omission: the entry it adds only renders while a tunnel to a second
            machine is live (`warmCrews.length > 0` in ChatSidebar), and the
            isolated instance the captures come from has no honest way to stage
            one. A dialog with a staged or drawn frame would break the promise the
            other dialogs make — that what you see is what will appear. Add a
            builder here the day a real two-machine capture exists. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.chat_on_a_crew')}
            hint={i18nT('pages.developer.featurePreviewsTab.chat_on_a_crew_desc')}
            checked={remoteCrewChat}
            onChange={v => setRemoteCrewChat(v)}
          />
        )}
        {/* A folder drawn around the session that conducts it: that card pinned
            first inside the folder, with an accent bar and a `conductor` tag.

            Flagged for the reason the others here are not: it is not a DOOR. The
            rows here hold a page or a menu entry a reader can decline to open,
            so shipping them visible costs nobody anything; this one re-orders a
            list people read every day and there is nothing to decline. Held until
            it has been lived with.

            NO ingress button: turning it on redraws the Sessions list in the same
            tick, and a link here would point at a list already on screen. NO "See
            what it looks like" either -- the layout is still settling and a
            capture would be stale by the next change. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.folder_conductor')}
            hint={i18nT('pages.developer.featurePreviewsTab.folder_conductor_desc')}
            checked={folderConductor}
            onChange={v => setPreviewFlag(PREVIEW_FOLDER_CONDUCTOR, v)}
          />
        )}
        {/* Worker grill (`worker_grill`): a gateway switch read per conductor turn
            (`worker_grill_preview.py`). NO ingress button: the offer appears in a
            conductor's reply, with no page to open. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.worker_grill')}
            hint={i18nT('pages.developer.featurePreviewsTab.worker_grill_desc')}
            checked={workerGrill}
            onChange={v => setPreviewFlag(PREVIEW_WORKER_GRILL, v)}
          />
        )}
        {/* Worker guidance for conductor chats (`conductor_worker_guidance`): a
            gateway switch read at each conductor turn and dispatch
            (`worker_guidance.py`). NO ingress button: the chip appears on the
            conductor mode Board's Status view, with no page to open. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a preview flag, synced to the gateway by previewFlags.ts */
            label={i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance')}
            hint={i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance_desc', { ...guidanceDirs, ...rulesDirs })}
            description={
              <a href={WORKER_GUIDANCE_DOC} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
                {i18nT('pages.developer.featurePreviewsTab.conductor_worker_guidance_doc')} <ExternalLink size={12} aria-hidden="true" />
              </a>
            }
            checked={workerGuidance}
            onChange={v => setPreviewFlag(PREVIEW_CONDUCTOR_WORKER_GUIDANCE, v)}
          />
        )}
        {/* Worker status under the reply (`crew_reply_status`): dashboard-only.
            NO ingress button: the line appears under a conductor's latest reply. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.crew_reply_status')}
            hint={i18nT('pages.developer.featurePreviewsTab.crew_reply_status_desc')}
            checked={crewReplyStatus}
            onChange={v => setPreviewFlag(PREVIEW_CREW_REPLY_STATUS, v)}
          />
        )}
        {/* Artifacts via Crew API (`crew_api_data`): dashboard-only.
            NO ingress button: a covered page reads its Owner route, the rest is unchanged. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
            label={i18nT('pages.developer.featurePreviewsTab.crew_api_data')}
            hint={i18nT('pages.developer.featurePreviewsTab.crew_api_data_desc')}
            checked={crewApiData}
            onChange={v => setPreviewFlag(PREVIEW_CREW_API_DATA, v)}
          />
        )}
        {/* Kiro Managed Environments (`crew_client`): a gateway switch read by the
            launch lane and at each sign-in (`managed_env/`, `auth/login/endpoints.py`).
            NO ingress button: the lane appears in the existing launch form. */}
        {!previewsOff && (managedEnvAvailable || crewClient) && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.crew_client')}
            hint={i18nT('pages.developer.featurePreviewsTab.crew_client_desc')}
            checked={crewClient}
            onChange={v => setPreviewFlag(PREVIEW_CREW_CLIENT, v)}
          />
        )}
        {/* Reply threads on Bot chat messages (`dashboard.crewmate_threads`): a
            server setting, not a preview flag, so the LTS lock leaves it. Its own
            file because it owns its config read, write and their notices. */}
        <ReplyThreadsRow />
      </PreviewGroup>

      <PreviewGroup title={i18nT('pages.settings.developerPanel.group_channels_and_integrations')}>
        {/* Slack v2 (`slack_v2`): a gateway switch read once at start
            (`channel_host/boot.py`), in force only while MCP events is on. Without
            it the switch is disabled and the line under it links to that row; a
            saved "on" is kept and shown as off. Once flipped, the row shows the
            restart pill and, under it, the restart button with what a restart stops.
            NO ingress button: what to run is `channel_servers.servers` in config. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
            label={i18nT('pages.developer.featurePreviewsTab.slack_v2')}
            descriptionBadge={slackV2NeedsRestart ? restartBadge : undefined}
            hint={i18nT('pages.developer.featurePreviewsTab.slack_v2_desc')}
            description={
              <>
                {/* One string with both links inside, so a translator can move them
                    (two keys side by side would lock English clause order). */}
                <Trans
                  i18nKey="pages.developer.featurePreviewsTab.slack_v2_setup"
                  components={{
                    config: <Link to={settingsPath({ tab: 'developer', sub: 'config' })} className="text-accent hover:underline" data-testid="slack-v2-setup-link" />,
                    // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label
                    docs: <a href={SLACK_V2_DOC} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline" />,
                  }}
                />
                {slackV2StatusQuery.isError && (
                  <ErrorNotice variant="inline" askAgent message={i18nT('pages.developer.featurePreviewsTab.slack_v2_status_failed')} testId="slack-v2-status-error" />
                )}
                {restartRow === 'slack' && !slackV2NeedsRestart && slackV2Restarted && (
                  <span className="block text-muted" role="status" data-testid="slack-v2-restarted">
                    {i18nT('pages.developer.featurePreviewsTab.slack_v2_restarted')}
                  </span>
                )}
              </>
            }
            checked={slackV2}
            disabled={slackV2Missing.length > 0}
            onChange={v => setPreviewFlag(PREVIEW_SLACK_V2, v)}
          />
        )}
        {!previewsOff && slackV2Missing.length > 0 && (
          <NeedsMcpEvents saved={slackV2Saved} testId="slack-v2-needs-mcp-events" />
        )}
        {!previewsOff && slackV2NeedsRestart && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1" data-testid="slack-v2-restart">
            <span className="text-[12px] text-warn">{slackV2 ? i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_notice') : i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_notice_off')}</span>
            <Btn onClick={() => { setRestartRow('slack'); restartForSlackV2.mutate() }} disabled={restartForSlackV2.isPending} data-testid="slack-v2-restart-button">
              {restartForSlackV2.isPending ? i18nT('sharedCrew.preview_restarting') : i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_button')}
            </Btn>
            {restartRow === 'slack' && slackV2RestartFailed && <ErrorNotice variant="inline" askAgent message={i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_failed')} testId="slack-v2-restart-error" />}
            {restartRow === 'slack' && slackV2RestartUnanswered && <ErrorNotice variant="inline" askAgent message={i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_unanswered')} testId="slack-v2-restart-unanswered" />}
          </div>
        )}
        {/* Bot messaging (`bot_messaging`): a gateway switch read once at start
            (`channel_host/bot_messaging_boot.py`). It needs no other preview: its own
            host delivers its server's events, so MCP events may stay off. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
            label={i18nT('pages.developer.featurePreviewsTab.bot_messaging')}
            hint={i18nT('pages.developer.featurePreviewsTab.bot_messaging_desc')}
            descriptionBadge={botMessagingNeedsRestart ? restartBadge : undefined}
            checked={botMessaging}
            onChange={v => setPreviewFlag(PREVIEW_BOT_MESSAGING, v)}
          />
        )}
      </PreviewGroup>

      <PreviewGroup title={i18nT('pages.settings.developerPanel.group_chats_and_dashboards')}>
        {/* Explore (flag key `mc-preview-explore`): the top-bar pill, its sheet,
            the milestone notice, the Try today card and Display > Explore. A
            plain switch with no preview dialog; on, Display > Explore is the inner
            switch. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.explore')}
            hint={i18nT('pages.developer.featurePreviewsTab.explore_desc')}
            checked={explore}
            onChange={v => setPreviewFlag(PREVIEW_EXPLORE, v)}
          />
        )}
        {/* Out-of-date Bot-written Dashboard fields (`dashboard_stale_fields`): a
            gateway switch read per page read and per Bot turn
            (`dashboard_agentic.stale_fields_enabled`). NO ingress button: the mark
            lands on pages the reader already opens. */}
        {!previewsOff && (
          <div>
            <SettingsToggle
              label={i18nT('pages.developer.featurePreviewsTab.dashboard_stale_fields')}
              hint={i18nT('pages.developer.featurePreviewsTab.dashboard_stale_fields_desc')}
              checked={dashboardStaleFields}
              onChange={v => setPreviewFlag(PREVIEW_DASHBOARD_STALE_FIELDS, v)}
            />
            {/* Waking the Bot for those fields (`dashboard_stale_wake`) needs the mark
                above, so its switch shows only while that one is on, inside the same
                row; the gateway checks both (`dashboard/stale_wake.py:enabled`). */}
            {dashboardStaleFields && (
              <SettingsToggle
                label={i18nT('pages.developer.featurePreviewsTab.dashboard_stale_wake')}
                description={i18nT('pages.settings.developerPanel.uses_model_credits')}
                hint={i18nT('pages.developer.featurePreviewsTab.dashboard_stale_wake_desc')}
                checked={dashboardStaleWake}
                onChange={v => setPreviewFlag(PREVIEW_DASHBOARD_STALE_WAKE, v)}
              />
            )}
          </div>
        )}
        {/* Pending tool approvals to the notification bridge (`bridge_approvals`):
            a gateway switch read per approval (`notifications/bridge_approval_note.py`). */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.bridge_approvals')}
            hint={i18nT('pages.developer.featurePreviewsTab.bridge_approvals_desc')}
            checked={bridgeApprovals}
            onChange={v => setPreviewFlag(PREVIEW_BRIDGE_APPROVALS, v)}
          />
        )}
        {/* App browser SDK (`app_browser_sdk`): a gateway switch read per call
            (`apps/browser_sdk.py`). Off, no app gets `ctx.browser` and an approved
            `permissions.browser` verb does nothing. NO ingress button: the verbs are
            approved on each app's own page. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.app_browser_sdk')}
            hint={i18nT('pages.developer.featurePreviewsTab.app_browser_sdk_desc')}
            checked={appBrowserSdk}
            onChange={v => setPreviewFlag(PREVIEW_APP_BROWSER_SDK, v)}
          />
        )}
        {/* Installed Apps on the Crew API (`installed_app_crew_api`): a gateway switch
            read per call (`apps/crew_api_grant.py`). Off, no App gets a Crew API grant
            and an existing one's token is refused. NO ingress button: the scopes are
            approved on each App's own page. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
            label={i18nT('pages.developer.featurePreviewsTab.installed_app_crew_api')}
            hint={i18nT('pages.developer.featurePreviewsTab.installed_app_crew_api_desc')}
            checked={installedAppCrewApi}
            onChange={v => setPreviewFlag(PREVIEW_INSTALLED_APP_CREW_API, v)}
          />
        )}
        {/* Phone widgets (`widgets`): a gateway switch (`kiro_crew/widgets_preview.py`).
            Off, agents are not told about widgets and `dashboard_save` refuses them.
            NO ingress button: the widgets are placed on the phone. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.widgets')}
            hint={i18nT('pages.developer.featurePreviewsTab.widgets_desc')}
            checked={widgets}
            onChange={v => setPreviewFlag(PREVIEW_WIDGETS, v)}
          />
        )}
        {/* The visual refresh. NO ingress button and NO capture: it restyles pages
            already on screen, and nothing is restyled yet. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.visual_refresh')}
            hint={i18nT('pages.developer.featurePreviewsTab.visual_refresh_desc')}
            checked={visualRefresh}
            onChange={v => setPreviewFlag(PREVIEW_VISUAL_REFRESH, v)}
          />
        )}
      </PreviewGroup>

      <PreviewGroup title={i18nT('pages.settings.developerPanel.group_engines_and_workspaces')}>
        {/* MCP events (`mcp_events`): an engine capability: the base the native MCP integrations need
            (`PREVIEW_REQUIRES`), a gateway switch read once at start
            (`channel_host/auto_boot.py`). A plain on/off: the dependents say what
            they need on their own rows. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
            label={i18nT('pages.developer.featurePreviewsTab.mcp_events')}
            hint={i18nT('pages.developer.featurePreviewsTab.mcp_events_desc')}
            settingId="developer.mcp-events"
            descriptionBadge={mcpEventsNeedsRestart ? restartBadge : undefined}
            checked={mcpEvents}
            onChange={v => setPreviewFlag(PREVIEW_MCP_EVENTS, v)}
          />
        )}
        {!previewsOff && mcpEventsNeedsRestart && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1" data-testid="mcp-events-restart">
            <span className="text-[12px] text-warn">{mcpEvents ? i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_notice') : i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_notice_off')}</span>
            <Btn onClick={() => { setRestartRow('mcp'); restartForSlackV2.mutate() }} disabled={restartForSlackV2.isPending} data-testid="mcp-events-restart-button">
              {restartForSlackV2.isPending ? i18nT('sharedCrew.preview_restarting') : i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_button')}
            </Btn>
            {restartRow === 'mcp' && slackV2RestartFailed && <ErrorNotice variant="inline" askAgent message={i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_failed')} testId="mcp-events-restart-error" />}
            {restartRow === 'mcp' && slackV2RestartUnanswered && <ErrorNotice variant="inline" askAgent message={i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_unanswered')} testId="mcp-events-restart-unanswered" />}
          </div>
        )}
        {/* The confirmation goes under the row whose button was pressed. */}
        {!previewsOff && restartRow === 'mcp' && !mcpEventsNeedsRestart && slackV2Restarted && (
          <span className="block pt-1 text-[12px] text-muted" role="status" data-testid="mcp-events-restarted">
            {i18nT('pages.developer.featurePreviewsTab.slack_v2_restarted')}
          </span>
        )}
        {/* Agent Harness for worker chats (`session_harness`): a gateway switch read per call
            (`session_harness_preview.py`). Off, session_create and work_dispatch do
            not offer `backend` and refuse one. NO ingress button: the choice is a
            tool argument, with no page to open. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.session_harness')}
            hint={i18nT('pages.developer.featurePreviewsTab.session_harness_desc')}
            checked={sessionHarness}
            onChange={v => setPreviewFlag(PREVIEW_SESSION_HARNESS, v)}
          />
        )}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('sessionEnvironments.title')}
            hint={i18nT('sessionEnvironments.description')}
            checked={sessionEnvironments}
            onChange={value => setPreviewFlag(PREVIEW_SESSION_ENVIRONMENTS, value)}
          />
        )}
        {/* Chat runtime sharing (`chat_runtime_sharing`): a gateway switch read at
            each session start (`acp.chat_runtime_sharing.chat_runtime_sharing_enabled`).
            NO ingress button: there is no new page, only fewer processes. Its
            per-harness switches show only while it is on, inside the same row;
            the gateway checks both. With Runtime Fabric on the gateway shares
            whatever this stores, so the row shows on and is locked.
            shortcut: reads the SAVED Fabric flag, not the value the gateway froze
            at start, so between saving Fabric and the restart it shows what holds
            after the restart; serve the frozen value if that gap matters. */}
        {!previewsOff && (
          <div>
            <SettingsToggle
              label={i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing')}
              hint={i18nT('pages.developer.featurePreviewsTab.chat_runtime_sharing_desc')}
              checked={chatRuntimeSharing || runtimeFabric}
              disabled={runtimeFabric}
              onChange={v => setPreviewFlag(PREVIEW_CHAT_RUNTIME_SHARING, v)}
            />
            {chatRuntimeSharing && <ChatRuntimeSharingHarnessRows />}
          </div>
        )}
        {/* Runtime Fabric (`runtime_fabric`): a gateway switch read once at start
            (`edition_locks.freeze_runtime_fabric`), so it applies after a restart.
            Chat sharing follows it, and the gateway reads the per-harness switches
            then too (`chat_share_fabric.resolve_chat_share`): they show here while
            it is on, unless the sharing row above already shows them. */}
        {!previewsOff && (
          <div>
            <SettingsToggle
              /* no-config-key: a previewFlags.ts toggle, written through setPreviewFlag */
              label={i18nT('pages.developer.featurePreviewsTab.runtime_fabric')}
              description={i18nT('pages.developer.featurePreviewsTab.runtime_fabric_desc_summary')}
              hint={i18nT('pages.developer.featurePreviewsTab.runtime_fabric_desc')}
              checked={runtimeFabric}
              onChange={v => setPreviewFlag(PREVIEW_RUNTIME_FABRIC, v)}
            />
            {runtimeFabric && !chatRuntimeSharing && <ChatRuntimeSharingHarnessRows />}
          </div>
        )}
        {/* KAS sub-agents (`kas_subagents`): a gateway switch read at each KAS
            session start (`acp/kas_engine_subagents.kas_subagents_preview_on`). A
            title, one line and the switch, with the row's info tip: NO ingress
            button and NO intro, since the change shows only inside a chat's replies. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.kas_subagents')}
            description={i18nT('pages.developer.featurePreviewsTab.kas_subagents_permissions')}
            hint={i18nT('pages.developer.featurePreviewsTab.kas_subagents_desc')}
            checked={kasSubagents}
            onChange={v => setPreviewFlag(PREVIEW_KAS_SUBAGENTS, v)}
          />
        )}
        {/* KAS background jobs (`kas_background_jobs`): a gateway switch read at each
            KAS session start (`agent_sdk/background_tasks.preview_on`). The cost line
            stays visible: each job that ends starts a turn. Its Auto background
            switch shows only while it is on, inside the same row. */}
        {!previewsOff && (
          <div>
            <SettingsToggle
              /* no-config-key: a preview flag, synced to the gateway by previewFlags.ts */
              label={i18nT('pages.developer.featurePreviewsTab.kas_background_jobs')}
              description={i18nT('pages.developer.featurePreviewsTab.kas_background_jobs_cost')}
              hint={i18nT('pages.developer.featurePreviewsTab.kas_background_jobs_desc')}
              checked={kasBackgroundJobs}
              onChange={v => setPreviewFlag(PREVIEW_KAS_BACKGROUND_JOBS, v)}
            />
            {kasBackgroundJobs && <KasAutoBackgroundRow />}
          </div>
        )}
        {/* Usage limit windows (`usage_limit_windows`): a gateway switch
            (`usage_limit_contract.usage_limit_windows_on`). NO ingress button: the
            windows show on a limit's error card and in the usage readout. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a preview flag, synced to the gateway by previewFlags.ts */
            label={i18nT('pages.developer.featurePreviewsTab.usage_limit_windows')}
            hint={i18nT('pages.developer.featurePreviewsTab.usage_limit_windows_desc')}
            checked={usageLimitWindows}
            onChange={v => setPreviewFlag(PREVIEW_USAGE_LIMIT_WINDOWS, v)}
          />
        )}
        {/* Pause agent work until your usage limit resets (`usage_limit_pause`): a gateway switch
            (`usage_limit_pause.usage_limit_pause_on`). NO ingress button: the wait shows
            on the sub-agent's row, the job's tab and one notice. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a preview flag, synced to the gateway by previewFlags.ts */
            label={i18nT('pages.developer.featurePreviewsTab.usage_limit_pause')}
            hint={i18nT('pages.developer.featurePreviewsTab.usage_limit_pause_desc')}
            checked={usageLimitPause}
            onChange={v => setPreviewFlag(PREVIEW_USAGE_LIMIT_PAUSE, v)}
          />
        )}
        {/* Background compaction (`background_compaction`): a gateway switch
            (`edition_locks.preview_on("background_compaction")`). NO ingress button: the
            switch to a fresh session happens between two turns of a KAS chat. */}
        {!previewsOff && (
          <SettingsToggle
            /* no-config-key: a preview flag, synced to the gateway by previewFlags.ts */
            label={i18nT('pages.developer.featurePreviewsTab.background_compaction')}
            description={i18nT('pages.developer.featurePreviewsTab.background_compaction_cost')}
            hint={i18nT('pages.developer.featurePreviewsTab.background_compaction_desc')}
            checked={backgroundCompaction}
            onChange={v => setPreviewFlag(PREVIEW_BACKGROUND_COMPACTION, v)}
          />
        )}
        {/* App tools in a Bot's chat (`bot_chat_app_tools`): a gateway switch read at
            each Bot chat's session start (`kiro_crew.bot_chat_app_tools.preview_on`).
            NO ingress button: the per-app part lives on the app's own page. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.bot_chat_app_tools')}
            hint={i18nT('pages.developer.featurePreviewsTab.bot_chat_app_tools_desc')}
            checked={botChatAppTools}
            onChange={v => setPreviewFlag(PREVIEW_BOT_CHAT_APP_TOOLS, v)}
          />
        )}
        {/* Connected computers (`connected_computers`): read by this gateway's
            backend too (`kiro_crew.connected_computers.flag`): off refuses sharing,
            connects and starts, and ends live connections. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('connectedComputers.preview.label')}
            descriptionBadge={connectedComputersUnavailable && (
              <Badge variant="muted">{i18nT('connectedComputers.preview.shared_crew_off')}</Badge>
            )}
            hint={i18nT('connectedComputers.preview.hint')}
            checked={!connectedComputersUnavailable && connectedComputers}
            disabled={connectedComputersUnavailable}
            onChange={value => setPreviewFlag(PREVIEW_CONNECTED_COMPUTERS, value)}
          />
        )}
        {/* Conductor remote dispatch (`work_ledger.remote_dispatch`). Like the KAS card
            above, its switch is the gateway's own config value, not a preview flag:
            every remote-dispatch path reads it per call, so it gates the server and
            not only the UI. Renders nothing until the config read answers. */}
        <ErrorBoundary scope="feature-preview-remote-dispatch" fallback={null}>
          <RemoteDispatchCard />
        </ErrorBoundary>
      </PreviewGroup>

      <PreviewGroup title={i18nT('pages.settings.developerPanel.group_publishing_and_sign_in')}>
        {/* Artifact Deploy ships without a "See what it looks like" intro: the
            capture pipeline shoots a running pod, and the deploy surface's own
            screens need a registered AWS profile to show anything real. A row with
            a toggle and an ingress link is honest; a capture of an empty console
            would not be worth the media it costs. */}
        {!previewsOff && (
          <div>
            <SettingsToggle
              label={i18nT('pages.developer.featurePreviewsTab.artifact_deploy')}
              description={i18nT('pages.developer.featurePreviewsTab.artifact_deploy_desc_summary')} hint={i18nT('pages.developer.featurePreviewsTab.artifact_deploy_desc')}
              checked={artifactDeploy}
              onChange={v => setPreviewFlag(PREVIEW_ARTIFACT_DEPLOY, v)}
            />
            {artifactDeploy && (
              <div className="flex flex-wrap items-center gap-x-4 pt-1">
                <button
                  type="button"
                  onClick={() => navigate('/deploy')}
                  className={INGRESS_BUTTON_CLASS}
                >
                  {i18nT('pages.developer.featurePreviewsTab.open_artifact_deploy')}
                  <ArrowRight size={13} aria-hidden="true" />
                </button>
              </div>
            )}
          </div>
        )}
        {!previewsOff && (
          <div>
            <SettingsToggle
              label={i18nT('pages.developer.featurePreviewsTab.webhooks')}
              hint={i18nT('pages.developer.featurePreviewsTab.inbound_webhook_tokens_registered_contexts_and_r')}
              checked={webhooks}
              onChange={v => setPreviewFlag(PREVIEW_WEBHOOKS, v)}
            />
            {/* One action row under the toggle: "See what it looks like" always, the ingress
                link only once the flag is on. Same row so the preview keeps one
                footer whichever state it is in, rather than a link appearing on a
                new line and pushing the next row down. */}
            <div className="flex flex-wrap items-center gap-x-4 pt-1">
              <FeaturePreviewIntroButton
                title={i18nT('pages.developer.featurePreviewsTab.webhooks')}
                intro={webhooksIntro()}
                checked={webhooks}
                onChange={v => setPreviewFlag(PREVIEW_WEBHOOKS, v)}
              />
              {webhooks && (
                <button
                  type="button"
                  onClick={() => navigate('/webhooks')}
                  className={INGRESS_BUTTON_CLASS}
                >
                  {i18nT('pages.developer.featurePreviewsTab.open_webhooks')}
                  {/* An in-app arrow, NOT `ExternalLink`: this navigates in the same
                      tab. Elsewhere in the dashboard the external-link glyph is
                      reserved for pop-outs and off-site URLs, so using it here would
                      promise a new window that never opens. */}
                  <ArrowRight size={13} className="lucide-inline" />
                </button>
              )}
            </div>
          </div>
        )}
        {/* Crew-owned MCP sign-in (`dashboard.feature_previews.crew_oauth`): a
            gateway switch, read per call by `connections/crew_oauth.py`, and the
            only one (the old `connections.crew_oauth` is ignored). */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.crew_oauth')}
            hint={i18nT('pages.developer.featurePreviewsTab.crew_oauth_desc')}
            checked={crewOauth}
            onChange={v => setPreviewFlag(PREVIEW_CREW_OAUTH, v)}
          />
        )}
        {/* Let Dev Fleet test machines use this computer's sign-in (`pod_host_sign_in`): a gateway
            switch read on each request from a pod (`kiro_crew/pod_host_sign_in.py`).
            Here beside the other sign-in preview, not under Engines, because what
            the reader decides is whose sign-in a pod uses. A title, one line and
            the switch: NO ingress button, since core links to no specific app. */}
        {!previewsOff && (
          <SettingsToggle
            label={i18nT('pages.developer.featurePreviewsTab.pod_host_sign_in')}
            description={i18nT('pages.developer.featurePreviewsTab.pod_host_sign_in_desc_summary')}
            hint={i18nT('pages.developer.featurePreviewsTab.pod_host_sign_in_desc')}
            checked={podHostSignIn}
            onChange={v => setPreviewFlag(PREVIEW_POD_HOST_SIGN_IN, v)}
          />
        )}
      </PreviewGroup>

      {/* After the groups, in one box with no heading of its own: the rows an
          edition contributes (none on the public build), then Decisions. */}
      <PreviewGroup>
        {!previewsOff && <EditionPreviewRows />}
        {/* LAST, and the only row here whose switch is not in gateway config: it
            writes the KEYSTONE `decisions_consent.json`, not a config path. It lives in
            `DecisionsCard.tsx` because it is a list and a detail rather than one row,
            and that file's own doc comment carries why. */}
        {/* Mounted SYNCHRONOUSLY, so a settings search deep link finds its rows as soon
            as the tab opens rather than once a chunk arrives. The card's own per-point
            detail panel is the part that is lazy -- see `DecisionsCard.tsx`. */}
        <DecisionsCard />
      </PreviewGroup>
    </div>
  )
}
