/** Server-owned caches the socket keeps fresh by push.
 *
 *  React Query entries (and the member-projection and thread-reply live
 *  stores) hold server reads with no polling; these frames tell a tab which
 *  of them moved. They are one-shot broadcasts, so a reconnect re-reads the
 *  caches a missed frame would leave stale (`refreshServerStateAfterReconnect`). */
import type { QueryClient } from '@tanstack/react-query'
import type { AppDispatch } from '../../store'
import { patchSlotSourceLinks } from '../../store/dashboardSlice'
import { purgeDocumentBodiesForRedactionChange } from '../usePanelTabs'
import { isArtifactEditing } from '../../utils/artifactEditGuard'
import { api, type CredentialRedactionState } from '../../api/client'
// From the leaf module, not `api/client`: the many tests that mock the client
// do not export ApiError, and an `instanceof` against a missing mock export
// throws inside the reconnect heal's own catch.
import { ApiError } from '../../api/apiError'
import { recoverableQueryClients } from '../../api/queryClient'
import { refreshDashboardReads } from '../../api/dashboardRefresh'
import { forgetUnobservedMemberThreads, MEMBERS_ROSTER_QUERY_KEY, MEMBER_GOALS_QUERY_PREFIX, MEMBER_PROJECTIONS_QUERY_PREFIX } from '../../api/membersQuery'
import { memberProjectionStore } from '../../state/memberProjectionStore'
import { threadLiveStore, type ThreadReplyFrame } from '../../state/threadLiveStore'
import { threadQueryKey, threadsQueryKey } from '../../api/threads'
import { applyStatusDelta, applyStatusDeltaToLinks, parseStatusDelta } from '../../utils/pullRequestStatusDelta'
import { GUIDE_PENDING_QUERY_KEY } from '../../api/guide'
import { CHANGE_CARDS_QUERY_PREFIX } from '../../api/cards'
import { TITLE_PROMPT_QUERY_KEY } from '../../api/client/chat'
import { slotChangeUrls } from '../../utils/pullRequestLinks'
import { dashboardSessionKey, SESSION_CONTROL_STATUS_KEY } from '../useSessionControls'
import { memberSlugOfSlot } from '../unreadOnAttention'
import { NOTIFICATION_DND_KEY } from '../useNotificationDnd'
import { NOTIFICATION_BOT_RULES_KEY } from '../../api/noteFeedback'
import { DESKTOP_AGENT_CONFIG_QUERY_KEY, DESKTOP_AGENT_STATE_QUERY_KEY, DUPLEX_VOICE_CHOICE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import type { ChatSlot, PullRequestStatusBatch } from '../../types'
import { emitArtifactDeleted } from './browserEvents'
import type { FrameData } from './frames'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** After a reconnect, re-read the owner's credential-redaction switch and purge
 *  this document's file bodies when that could matter (the
 *  `credential_redaction_changed` push has no replay):
 *   - the document had read the switch and its position CHANGED while the
 *     socket was down; or
 *   - the document had NOT read the switch (never visited Settings) and it is
 *     now ON -- a file opened raw while OFF may be on screen, and nothing else
 *     would ever re-read it.
 *  Unmoved, or unknown-and-still-OFF, costs nothing: a transient drop must not
 *  close every diff tab and empty every clean file body. A non-owner's 403 is
 *  swallowed: the card handles that; the socket has nothing to purge for. */
let redactionSwitchUnreadable = false
/** Test seam: forget a latched refusal. */
export function __resetRedactionHealForTests(): void { redactionSwitchUnreadable = false }
registerModuleStateReset(__resetRedactionHealForTests)

export async function healRedactionSwitchAfterReconnect(qc: QueryClient): Promise<void> {
  // A document the owner gate refused once (a Slack allow-listed non-owner's
  // `!dashboard`) is refused on every reconnect too, and each ask writes an
  // audited refusal for a subject that took no action: ask once, then stop.
  if (redactionSwitchUnreadable) return
  const before = qc.getQueryData<{ enabled: boolean }>(['credential-redaction'])
  let after: { enabled: boolean; changed_at?: string } | undefined
  try {
    after = await qc.fetchQuery({ queryKey: ['credential-redaction'], queryFn: () => api.credentialRedaction(), staleTime: 0 })
  } catch (e) {
    if (e instanceof ApiError && (e.status === 403 || e.status === 401)) redactionSwitchUnreadable = true
    return
  }
  if (!after) return
  const moved = before !== undefined && after.enabled !== before.enabled
  // Unknown position and ON: purge. The shipped default is OFF, so a file opened raw may be
  // on screen even though the setting was never flipped; the gateway only reports ON here
  // when the owner or a policy made it so.
  const unknownAndNowOn = before === undefined && after.enabled
  if (moved || unknownAndNowOn) purgeDocumentBodiesForRedactionChange(qc)
}

/** Read by Settings > Voice and the speed control; re-read one at a time, so a
 *  first read already in flight is followed by a fresh one. */
const VOICE_CONFIG_KEY = ['voiceConfig'] as const

interface RefreshTarget {
  queryKey: readonly unknown[]
  exact?: boolean
}

// Prefix match on purpose: `['crons', 'crew-wake', <crew>]` caches the one global cron
// payload once per crewmate whose schedules pane has been opened (the crew editor's and
// the Crewmates panel's). Invalidating only `['cron-jobs']` refreshed the Schedule page
// and left every one of those entries stale, so a schedule changed anywhere else kept
// its old status under each crewmate until that entry happened to refetch.
const CRON_TARGETS: readonly RefreshTarget[] = [
  { queryKey: ['cron-jobs'] },
  { queryKey: ['crons'] },
  { queryKey: ['cron-history-all'] },
  // An open job's Logs tab (`JobLogsView`), so the row a run's end writes shows there.
  { queryKey: ['cron-history'] },
]

// A default-template write is pushed as an "agents" refresh, so the roster
// re-reads its "Default custom agent" row marker. Each row's `used_by` also
// lists the schedules that reference the template, and a cron edit or delete
// is pushed as `crons`. Exact on the roster: a template's detail carries
// neither and need not refetch on every frame.
const TEMPLATES_TARGET: RefreshTarget = { queryKey: ['agent-templates'], exact: true }


// Prefix match on purpose: the Crew Members roster, its member projections and
// briefings live under this key (api/membersQuery.ts) and refresh with the
// registry.
const CREW_TARGET: RefreshTarget = { queryKey: ['kirocrew-agents'] }

// The branding answer carries `dashboard.instance_label`, which names the tab
// title, the switcher's Local chip and the sidebar's Local group. Its query never
// goes stale on its own, and the config watcher announces every label write (the
// CLI, $EDITOR, an agent's shell) with an `instance_label` frame.
// So it is NOT in `ALL_TARGETS`: a turn-end frame does not re-read it, and the
// branding endpoint's desktop-launcher probe stays off every turn's path. Only an
// `instance_label` frame, a `refresh` frame with no kinds and each socket's first
// frame read it.
const BRANDING_KEY = ['branding'] as const

/** Re-read the branding answer, one read at a time (`refreshDashboardReads`).
 *  A plain invalidate is lost while the page's FIRST branding read is still out:
 *  with no data yet, the query joins that read instead of starting another, and
 *  its answer may predate the label the frame announces. The owed read runs
 *  after it. */
export function refreshBranding(qc: QueryClient): void {
  refreshDashboardReads(qc, BRANDING_KEY)
}

// Prefix match on purpose: covers the filtered library list
// (['artifacts', {tag, kind}]) and the tag-options read
// (['artifacts', 'all-tags']) in one shot. The `artifact_update` frame
// heals these on live mutations. The folder list fails alongside it under the
// same trigger (an auth-expired window 403s every endpoint) and renders `?? []`
// the same way, so both are healed together (#10867).
const ARTIFACT_TARGETS: readonly RefreshTarget[] = [
  { queryKey: ['artifacts'] },
  { queryKey: ['artifact-folders'] },
]

// The server list the MCP Servers table and the Connections page show. Exact:
// `['mcp-servers', agent, slot]` is the chat header's per-agent list, another read
// (`/api/mcp/active`) that its menu re-runs each time it opens.
const MCP_SERVERS_TARGET: RefreshTarget = { queryKey: ['mcp-servers'], exact: true }

/** Every cache a `refresh` frame can make stale. */
const ALL_TARGETS: readonly RefreshTarget[] = [
  ...CRON_TARGETS,
  { queryKey: ['agents-installed'] },
  CREW_TARGET,
  { queryKey: ['default-agent'] },
  TEMPLATES_TARGET,
  { queryKey: ['workspaces'] },
  { queryKey: ['kirocrewConfig'] },
  // The panel's page goes by its `preview`, which a config change moves, and Settings by
  // the desktop app's reading of it; the frame comes once the gateway acts on the new value.
  { queryKey: DESKTOP_AGENT_STATE_QUERY_KEY },
  { queryKey: DESKTOP_AGENT_CONFIG_QUERY_KEY },
  { queryKey: ['kas-login-sources'] },
  // The sign-in status lists the portals the company form warns for, which the
  // `crew_client` preview in config.json decides (`useKasLogin` KAS_LOGIN_STATUS_KEY).
  { queryKey: ['kas-login'] },
  // The launch lanes Remote Crew offers follow that preview too (the managed-environment
  // lane), so a toggle in another dashboard shows or withdraws its form here.
  { queryKey: ['cloud', 'provisioners'] },
  // The Security panel's safety switches live in config.json; a save from
  // another tab reaches this one only through the config refresh frame.
  { queryKey: ['safety-switches'] },
  // The Security panel's Process Sandbox row is the posture answer's `sandbox`
  // field, which follows `agent.sandbox`: without this a saved change leaves the
  // row on the previous state until its next poll.
  { queryKey: ['security-posture'] },
  { queryKey: ['mcp-tool-grants'] },
  // Worded in `dashboard.language`, which the gateway announces with a config frame
  // once a new language is in force.
  { queryKey: TITLE_PROMPT_QUERY_KEY },
  // These answers derive from the config AND, for an `auto` default, the
  // installed agent spec rebuilt by the server's config applier. A refresh
  // frame is emitted only after that applier completes, so invalidate the
  // infinite-stale caches here rather than relying solely on a changed config
  // value to mint a new key. This also covers external/CLI config writes.
  { queryKey: ['resolved-model'] },
  { queryKey: ['agent-resolved-model'] },
  // A failed chat Connect card's status row follows the agent backend and the
  // MCP sign-in by Kiro Crew preview; every refresh frame re-reads it (`ConnectionNoSignInNotice`).
  { queryKey: ['connections-status', 'crew-sign-in-row'] },
  // A turn can register a hook through an agent tool, and the Bot editor's webhook
  // pane and count read the payload's contexts with an infinite stale time. Prefix
  // match on purpose: the page, the settings summary and the editor share it.
  { queryKey: ['webhooks'] },
  // A Bot's Channels group (`BotChannelsSection`): its entries live in config.json,
  // and whether its chat trusts all tools follows the Bot's approval mode and the
  // chat's own grant, both changed by config writes and turns.
  { queryKey: ['bot-channels'] },
  ...ARTIFACT_TARGETS,
  MCP_SERVERS_TARGET,
]

/** What Remote Crew reads of the launches and the crews they made. */
const CLOUD_LAUNCH_READS: readonly RefreshTarget[] = [
  { queryKey: ['cloud', 'launches'] },
  { queryKey: ['cloud', 'launch'] },
  { queryKey: ['instances'], exact: true },
]

/** The narrow kinds, each with the only caches its writers change. `crons` and
 *  `cron_history` are pushed on every cron edit and at the start and end of
 *  every run, and re-reading all of `ALL_TARGETS` for them refetched every
 *  observed config and registry read several times a minute on a cron-heavy
 *  install. Every cron writer runs in the gateway and announces itself.
 *  `mcp_servers` is pushed when a background MCP probe has filled in each
 *  server's status, so an open server list shows it without a reload.
 *  `artifact_folders` is pushed when an artifact folder is deleted, so every
 *  open library drops it: no `artifact_update` frame names a folder.
 *
 *  Every other kind invalidates everything, and so do a kind this client does
 *  not know and a frame with no kinds. That includes `turn_end`, pushed at the
 *  end of a turn: a turn can write config, workspaces and crewmate pins
 *  through an agent tool or a shell, and nothing else announces those writes,
 *  so the turn-end frame is what refreshes them. */
const NARROW_KINDS: Readonly<Record<string, readonly RefreshTarget[]>> = {
  crons: [...CRON_TARGETS, TEMPLATES_TARGET],
  cron_history: CRON_TARGETS,
  mcp_servers: [MCP_SERVERS_TARGET],
  artifact_folders: ARTIFACT_TARGETS,
  // Pushed when the gateway adopts a `voice_reply` change. Its one cache,
  // `['voiceConfig']`, is invalidated below rather than listed in
  // `ALL_TARGETS`, so a turn-end frame does not re-read it.
  voice: [],
  // Pushed when a `decisions` config key, the Decisions consent or its provider changes,
  // from any window, the CLI or an editor. Its three reads are `DECISIONS_READS`.
  decisions: [],
  // Pushed when the decision model starts or stops failing. Only the consent answer, which
  // holds the points, is re-read: the provider answer asks each edition model anew.
  decisions_failure: [],
  // Pushed when an app's host is asked to go or its removal is recorded, which no
  // poll of a finished launch would see. Its reads are `CLOUD_LAUNCH_READS`.
  cloud_launches: [],
  // Pushed when the gateway adopts a `dashboard.instance_label` change. Its one read is
  // the branding answer (`BRANDING_KEY`): a rename re-reads no settings form, MCP list or
  // crew registry.
  instance_label: [],
}

/** What the Decisions card writes its lines from (`refreshDecisionsReads`). Each read of
 *  the last two records an audit row, so those are re-read for a `decisions` frame alone
 *  and are not in `ALL_TARGETS`: a turn-end frame leaves them. */
const DECISIONS_READS: readonly RefreshTarget[] = [
  { queryKey: ['kirocrewConfig'] },
  { queryKey: ['decisionsConsent'] },
  { queryKey: ['decisionsProvider'] },
]

/** Invalidate one cache a frame made stale. The crew registry (and the roster under
 *  it) is marked stale but not read while the tab is hidden: nobody sees it, and the
 *  focus manager re-reads a stale query the moment the tab is shown again. A shown tab
 *  re-reads it one read at a time (`refreshDashboardReads`): a roster read on a busy
 *  gateway outlasts the end-of-turn window, and a re-read that abandoned it would leave
 *  its request running and stack another beside it. Every other cache re-reads at once,
 *  as before. */
function invalidateTarget(qc: QueryClient, target: RefreshTarget): void {
  if (target === CREW_TARGET && typeof document !== 'undefined' && document.hidden) {
    qc.invalidateQueries({ ...target, refetchType: 'none' })
  } else if (target === CREW_TARGET) {
    refreshDashboardReads(qc, target.queryKey)
  } else {
    qc.invalidateQueries(target)
  }
}

const sameTarget = (a: RefreshTarget, b: RefreshTarget) =>
  a.exact === b.exact && a.queryKey.length === b.queryKey.length && a.queryKey.every((k, i) => k === b.queryKey[i])

/** How long the cron caches wait after a turn-end frame before they re-read.
 *  A `turn_end` frame ends every turn on every session, and on a busy install
 *  that is many a minute; each one re-read the whole job list (twice, with the
 *  Schedule page open), which is a large read when jobs carry long results.
 *  A turn writes a job through the gateway's own cron tools, which announce
 *  `crons` and refetch at once; only a write from an agent's shell (the CLI)
 *  goes unannounced, and the turn-end frame is still what picks that up -- at
 *  most once per this window, however many turns end in it. */
export const TURN_END_CRON_REFRESH_MS = 15_000

let turnEndCronTimer: ReturnType<typeof setTimeout> | null = null
let turnEndCronClient: QueryClient | null = null
let turnEndCronNotify: (() => void) | undefined

/** The other caches a turn-end frame re-reads (config, registry, roster, artifacts)
 *  follow the same window: the first frame after a quiet window re-reads them at
 *  once, and the frames inside the window share one re-read when it ends. A writer
 *  inside the gateway announces its own kind (`agents`, `crons`), which is never
 *  held; only a write from an agent's shell waits, for at most the window. */
let turnEndOthersAt = Number.NEGATIVE_INFINITY
let turnEndOthersPending = false
let turnEndOthersNotify: (() => void) | undefined

/** Test seam: drop a pending turn-end cron refresh. */
export function __resetTurnEndCronRefreshForTests(): void {
  if (turnEndCronTimer !== null) clearTimeout(turnEndCronTimer)
  turnEndCronTimer = null
  turnEndCronClient = null
  turnEndCronNotify = undefined
  turnEndOthersAt = Number.NEGATIVE_INFINITY
  turnEndOthersPending = false
  turnEndOthersNotify = undefined
}
registerModuleStateReset(__resetTurnEndCronRefreshForTests)

/** Re-read the cron caches once the window ends. Later frames inside the
 *  window join the pending refresh rather than restart it, so a steady stream
 *  of turns cannot hold the refresh off. */
function scheduleTurnEndCronRefresh(qc: QueryClient, onCronsStale?: () => void): void {
  turnEndCronClient = qc
  turnEndCronNotify = onCronsStale
  if (turnEndCronTimer !== null) return
  turnEndCronTimer = setTimeout(() => {
    const client = turnEndCronClient
    const notify = turnEndCronNotify
    turnEndCronTimer = null
    turnEndCronClient = null
    turnEndCronNotify = undefined
    if (client) for (const target of CRON_TARGETS) client.invalidateQueries(target)
    notify?.()
    if (!turnEndOthersPending) return
    const others = turnEndOthersNotify
    turnEndOthersPending = false
    turnEndOthersNotify = undefined
    turnEndOthersAt = Date.now()
    if (client) for (const target of ALL_TARGETS) if (!CRON_TARGETS.includes(target)) invalidateTarget(client, target)
    others?.()
  }, TURN_END_CRON_REFRESH_MS)
}

/** Kinds whose writers touch no agent and no crewmate: a cron run, a lesson, a task
 *  runner state, an update notice, an MCP probe. Every one is announced by the gateway
 *  code that wrote it. A frame made only of these leaves the crew registry and the roster
 *  alone, so neither re-reads for it. The crons are the busy ones: a run pushes a
 *  frame when it starts and when it ends. */
const REGISTRY_NEUTRAL_KINDS: readonly string[] = [
  'crons', 'cron_history', 'lessons', 'taskrunner', 'update_available', 'update_failed', 'updating',
  'mcp_servers', 'voice', 'decisions', 'instance_label',
]

/** Whether a `refresh` frame can have changed an agent, a template or a crewmate.
 *  True for a frame with no kinds and for a kind this client does not know: only a
 *  frame made entirely of known neutral kinds is ruled out. */
export function refreshMayChangeRegistry(kinds?: readonly string[]): boolean {
  return !kinds?.length || !kinds.every(kind => REGISTRY_NEUTRAL_KINDS.includes(kind))
}

/** Whether a `refresh` frame can have changed what the agent catalog lists. A frame
 *  made only of `turn_end` cannot: the gateway announces what a turn changes there as
 *  `agents` (a config write through its config watcher, a spec file through its
 *  end-of-turn check of the agents folders), so the end of a turn re-reads the roster
 *  and the other caches but not the catalog. */
export function refreshMayChangeCatalog(kinds?: readonly string[]): boolean {
  return refreshMayChangeRegistry(kinds) && !(kinds?.length && kinds.every(kind => kind === 'turn_end'))
}

/** `turn_end` ends a turn; `history` follows a close or a delete. */
const TURN_END_KINDS: readonly string[] = ['turn_end', 'history']
const isTurnEndOnly = (kinds?: readonly string[]) => !!kinds?.length && kinds.every(kind => TURN_END_KINDS.includes(kind))

/**
 * Invalidate the React Query caches a `refresh` frame names in `kinds`
 * (every cache, see `NARROW_KINDS`, when it names none or one outside that
 * table). These keys previously relied on the `refreshTrigger` counter being
 * part of their queryKey. Calling `invalidateQueries` refetches **in-place**
 * (keeping the cached data visible to the UI) instead of minting a brand-new
 * cache entry with `undefined` data — which is what caused the
 * flash-to-empty bug (#4132, #4179).
 *
 * A narrow frame still refetches any listed cache whose last read FAILED:
 * every refresh frame is a sign the gateway answers again, and an errored list
 * (the artifact library after an auth-expired window, #10867) would otherwise
 * stay empty until its own kind is pushed.
 *
 * A frame that names only `turn_end` or `history` refreshes the cron caches once per
 * `TURN_END_CRON_REFRESH_MS` (an errored one at once, as above), and the other
 * caches at once when no such frame re-read them inside that window, otherwise
 * once when the window ends. `onCronsStale` is called whenever the cron caches are
 * re-read, now or when that window ends, for a reader that holds the job list
 * outside React Query (the Schedule page). `onOthersStale` is called whenever the
 * other caches are re-read, for the readers keyed on the store's refresh counter
 * (the agent catalog); a page on screen follows every frame through
 * `liveRefreshTrigger` instead (the Memory view). A frame that names only
 * `mcp_servers` re-reads the server list and calls neither.
 */
export function invalidateRefreshQueries(
  qc: QueryClient, kinds?: readonly string[], onCronsStale?: () => void, onOthersStale?: () => void,
): void {
  // Through the queued re-read: an answer whose first read is still out may be the old one.
  if (kinds?.includes('decisions')) for (const target of DECISIONS_READS) refreshDashboardReads(qc, target.queryKey)
  else if (kinds?.includes('decisions_failure')) refreshDashboardReads(qc, ['decisionsConsent'])
  // The open detail of a run: one that a person allowed later goes on after it was filed.
  if (!kinds?.length || kinds.includes('cron_history')) refreshDashboardReads(qc, ['cron-trace'])
  // The instance label: only a `refresh` frame can carry its change (see `BRANDING_KEY`).
  // `kinds` is undefined for the other callers: `sessions_restarting`, and `refine`, which
  // comes up to 4 times a second while a task is refined.
  if (kinds && (!kinds.length || kinds.includes('instance_label'))) refreshBranding(qc)
  const narrow = !!kinds?.length && kinds.every(kind => Object.prototype.hasOwnProperty.call(NARROW_KINDS, kind))
  if (!narrow) {
    const turnEnd = isTurnEndOnly(kinds)
    const held = turnEnd && Date.now() - turnEndOthersAt < TURN_END_CRON_REFRESH_MS
    const registryUntouched = !refreshMayChangeRegistry(kinds)
    if (held) {
      turnEndOthersPending = true
      turnEndOthersNotify = onOthersStale
    } else {
      // Everything is re-read below, so a re-read owed to an earlier frame is paid,
      // except the registry's when this frame leaves it alone: that stays owed.
      if (!registryUntouched) turnEndOthersPending = false
      if (turnEnd) turnEndOthersAt = Date.now()
      onOthersStale?.()
    }
    for (const target of ALL_TARGETS) {
      if (held || (turnEnd && CRON_TARGETS.includes(target)) || (registryUntouched && target === CREW_TARGET)) {
        qc.invalidateQueries({ ...target, predicate: query => query.state.status === 'error' })
      } else {
        invalidateTarget(qc, target)
      }
    }
    if (turnEnd) scheduleTurnEndCronRefresh(qc, onCronsStale)
    else onCronsStale?.()
    return
  }
  const named = kinds.flatMap(kind => NARROW_KINDS[kind])
  const cronsNamed = CRON_TARGETS.some(target => named.includes(target))
  if (cronsNamed) onOthersStale?.()
  for (const target of ALL_TARGETS) {
    if (named.some(t => sameTarget(t, target))) qc.invalidateQueries(target)
    else qc.invalidateQueries({ ...target, predicate: query => query.state.status === 'error' })
  }
  if (cronsNamed) onCronsStale?.()
  // Settings > Voice and the speed control read the voice config through this.
  if (kinds.includes('voice')) refreshDashboardReads(qc, VOICE_CONFIG_KEY)
  if (kinds.includes('cloud_launches')) for (const target of CLOUD_LAUNCH_READS) qc.invalidateQueries(target)
}

/** Re-read one slot's pins, or every slot's when no slot is named, on this
 *  socket's client and on every app client: an app's embedded `ChatPanel`
 *  reads its pins on that app's own client (`app-sdk/appQueryClient.ts`). */
export function invalidateChatPins(queryClient: QueryClient, slotKey?: string): void {
  const queryKey = slotKey ? ['chat-pins', slotKey] : ['chat-pins']
  for (const client of new Set([queryClient, ...recoverableQueryClients()])) {
    void client.invalidateQueries({ queryKey })
  }
}

/** Reconnect: re-read the caches whose one-shot frames may have been missed
 *  while the socket was down. */
export function refreshServerStateAfterReconnect(queryClient: QueryClient): void {
  // A summary regenerated while the socket was down pushed a
  // `session_summary` event nobody received, and the panel does not poll,
  // so without this the stale summary persists until the tab remounts.
  // Invalidate every slot's summary (the key is per-slot and we cannot
  // know which ones moved); react-query only refetches the observed ones.
  queryClient.invalidateQueries({ queryKey: ['session-summary'] })
  // The bell's inbox briefs carry the summary's intent.
  queryClient.invalidateQueries({ queryKey: ['notifications', 'inbox'] })
  // Same for a `pins_changed` frame: every slot's pins, on every client.
  invalidateChatPins(queryClient)
  // A missed removal may have reused a slot key. Discard cached content
  // and cancel old reads before refetching observed cards.
  queryClient.resetQueries({ queryKey: ['dashboard-card'] })
  queryClient.invalidateQueries({ queryKey: ['command-center'] })
  // A gateway restart starts the channel host, which ends a Bot channel's
  // "restart needed" state; nothing announces that to an open Channels group.
  queryClient.invalidateQueries({ queryKey: ['bot-channels'] })
  // A `voice` frame missed while the socket was down: Settings > Voice and the
  // speed control read the voice config through this query.
  refreshDashboardReads(queryClient, VOICE_CONFIG_KEY)
  // A run's open detail, as on a `cron_history` frame.
  refreshDashboardReads(queryClient, ['cron-trace'])
  // The command center shares the app shell's approvals cache.
  queryClient.invalidateQueries({ queryKey: ['global-approvals'] })
  // An `artifact_update` frame pushed while the socket was down also missed an
  // open artifact page: its detail, version list, event log and comments are
  // read once and never poll. Content and versions are re-read only for a slug
  // an artifact page has open (its version list is active; only that page
  // reads it), so library cards sharing the ['artifact', slug] key do not all
  // re-download their content at once. A slug with an unsaved edit buffer is
  // skipped, as the frame does (`handleArtifactUpdate`); the page re-reads it
  // when editing ends.
  const openPages = new Set<string>()
  for (const query of queryClient.getQueryCache().findAll({ queryKey: ['artifact-versions'], type: 'active' })) {
    const slug = query.queryKey[1]
    if (typeof slug === 'string' && !isArtifactEditing(slug)) openPages.add(slug)
  }
  const onOpenPage = (q: { queryKey: readonly unknown[] }) =>
    q.queryKey.length === 2 && openPages.has(String(q.queryKey[1]))
  queryClient.invalidateQueries({ queryKey: ['artifact'], predicate: onOpenPage })
  queryClient.invalidateQueries({ queryKey: ['artifact-versions'], predicate: onOpenPage })
  queryClient.invalidateQueries({ queryKey: ['artifact-events'] })
  queryClient.invalidateQueries({ queryKey: ['artifact-comments'] })
  // A Do Not Disturb change made while the socket was down has no frame replay,
  // and neither has a learned rule made or undone meanwhile.
  queryClient.invalidateQueries({ queryKey: NOTIFICATION_DND_KEY })
  refreshDashboardReads(queryClient, NOTIFICATION_BOT_RULES_KEY)
  // Same one-shot problem for the artifact library: `artifact_update`
  // frames pushed while the socket was down were never delivered, and a
  // list query that ERRORED during the gap (gateway restart 403s /
  // connection refused) holds no data at all. Invalidate the whole
  // ['artifacts'] prefix (filtered list + all-tags) so a recovered
  // window heals without a manual hard refresh (#10867). The folder
  // list errors under the same trigger — heal it too, or the library
  // comes back with its folders missing.
  queryClient.invalidateQueries({ queryKey: ['artifacts'] })
  queryClient.invalidateQueries({ queryKey: ['artifact-folders'] })
  // The cron lists the composer's watch popover, the Crew Members drawer and the
  // schedules panes read never go stale on their own: only a `crons` frame
  // refreshes them, and one pushed while the socket was down was never delivered.
  // Re-read what that frame would have, the templates' `used_by` included.
  for (const target of NARROW_KINDS.crons) invalidateTarget(queryClient, target)
  // A config `refresh` frame sent while the socket was down (a save from
  // another tab, which is how the update switches learn of it) was never
  // delivered either. Only observed readers refetch.
  queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] })
  // Not branding: this runs at open, before the gateway registers the socket.
  // Each socket's first frame re-reads it instead (`useWebSocket`).
  queryClient.invalidateQueries({ queryKey: ['kas-login-sources'] })
  queryClient.invalidateQueries({ queryKey: ['cloud', 'provisioners'] })
  queryClient.invalidateQueries({ queryKey: ['safety-switches'] })
  queryClient.invalidateQueries({ queryKey: ['security-posture'] })
  queryClient.invalidateQueries({ queryKey: ['mcp-tool-grants'] })
  queryClient.invalidateQueries({ queryKey: TITLE_PROMPT_QUERY_KEY })
  // A turn that ended while it was down may have registered a hook the webhook panes list.
  queryClient.invalidateQueries({ queryKey: ['webhooks'] })
  // And an `mcp_servers` frame from a probe that finished while the socket was
  // down, such as the one a gateway restart runs.
  queryClient.invalidateQueries(MCP_SERVERS_TARGET)
  // The runtime monitor contract is fetched once with no staleTime, so a
  // gateway restart that registered a contributed monitor kind while the
  // socket was down would otherwise never refresh: its monitors would read as
  // blocked until the page reloads. Re-fetch it so the new vocabulary installs
  // and the existing re-seed re-normalizes the affected records.
  queryClient.invalidateQueries({ queryKey: ['monitor-contract'] })
  // Remote crew management turned on takes effect at the next gateway start,
  // and the crew list's `active` flag is the only sign that it has. No frame
  // announces it and the list is otherwise re-read once a minute, so this
  // re-read clears Remote Crew's "not active yet" banner as soon as a gateway
  // restarted from a terminal is back (a dashboard restart reloads the page
  // instead). Exact: the versions and update-job reads under the same prefix
  // ask every connected crew.
  queryClient.invalidateQueries({ queryKey: ['instances'], exact: true })
  // A `cloud_launches` frame pushed while the socket was down has no replay.
  queryClient.invalidateQueries({ queryKey: ['cloud', 'launches'] })
  queryClient.invalidateQueries({ queryKey: ['cloud', 'launch'] })
  // `credential_redaction_changed` is pushed to CONNECTED owner sockets
  // with no replay, so a flip made from another window while this socket
  // was down never reached this document. Re-read the switch and, ONLY if
  // its position differs from the one this document last held, drop every
  // file body (react-query and open tabs) exactly as the frame would have.
  // Not unconditionally: a transient drop (sleep/wake, Wi-Fi change,
  // gateway restart) must not close every diff tab and empty every clean
  // file body when the switch never moved. A document that never read the
  // switch has nothing to compare and nothing raw to drop.
  void healRedactionSwitchAfterReconnect(queryClient).catch(() => { /* a heal that cannot run leaves the document as it was */ })
  // Same one-shot problem for a reply thread on a crewmate chat message:
  // the terminal `chat.thread_reply` frame of a reply that finished while
  // the socket was down was never delivered, so the live store would show
  // a partial reply forever and the stored row would never be refetched.
  // Drop every live row (streamed text only; the stored replies are the
  // truth) and refetch every observed thread and footer count.
  threadLiveStore.reset()
  queryClient.invalidateQueries({ queryKey: ['chat-thread'] })
  queryClient.invalidateQueries({ queryKey: ['chat-threads'] })
  // A guide frame missed while the socket was down is recovered by re-reading.
  queryClient.invalidateQueries({ queryKey: GUIDE_PENDING_QUERY_KEY })
  // The desktop agent's State is read once and then moved only by
  // `desktop_agent_state` frames, so a run that ended or paused while the
  // socket was down would leave the panel showing it live.
  queryClient.invalidateQueries({ queryKey: DESKTOP_AGENT_STATE_QUERY_KEY })
  queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY })
  // Same for a change-card frame: every slot's cards are re-read.
  queryClient.invalidateQueries({ queryKey: CHANGE_CARDS_QUERY_PREFIX })
  // A Bot's own goal change reaches an open Goals tab only as a `card_update`
  // frame, so one sent while the socket was down is recovered by re-reading.
  queryClient.invalidateQueries({ queryKey: MEMBER_GOALS_QUERY_PREFIX })
  // An open Dashboard tab is moved by `dashboard_fields`, `member_projection` and
  // `dashboard_value_written` frames, and every one sent while the socket was down
  // is lost. Its read sets no staleTime, so without this it waits for the 60 s
  // fallback tick. The re-read is also what re-arms a package page's live feed
  // after a gateway restart: the restart empties the armed pages, so no push can
  // arrive until a GET arms one again. Through `refreshDashboardReads`, so a tab
  // whose read is already out gets one more, not a pile.
  refreshDashboardReads(queryClient, [MEMBER_DASHBOARD_QUERY_PREFIX])
  refreshDashboardReads(queryClient, [SESSION_DASHBOARD_QUERY_PREFIX])
  // A dropped socket is the one client-visible sign the gateway may have
  // restarted — and a restart drops an unmessaged member slot while its
  // binding survives. The Crew Members page mounts a cached thread key
  // straight away on a return visit (api/membersQuery.ts), so a key
  // confirmed BEFORE the drop is no longer known-mountable: forget the
  // ones nobody is looking at, so the next open waits for the thread
  // endpoint's answer again; the mounted one is re-confirmed by the page
  // itself on this same reconnect (and must NOT be cleared here — it
  // holds the pane, and the draft typed into it).
  forgetUnobservedMemberThreads(queryClient)
  // A read that failed while the socket was down (the gateway or the relay's
  // host was gone) and never held a value shows its panel's error: refetch it,
  // on every client, so the panels come back with the connection. Only those:
  // a query that kept its last value may sit under an unsaved draft, which a
  // refetch would overwrite (the same rule as the auth recovery in
  // api/client.ts).
  for (const client of new Set([queryClient, ...recoverableQueryClients()])) {
    void client.invalidateQueries({ predicate: q => q.state.status === 'error' && q.state.data === undefined })
  }
}

/** The owner flipped the credential-redaction switch, possibly in ANOTHER
 *  browser tab: this document must drop every file body it holds too (a file
 *  read while the switch was off is raw in the react-query caches and in open
 *  side-panel tabs) and re-read the switch, so no dashboard document keeps
 *  showing raw credentials after redaction is back on. Owner sockets only
 *  receive this frame. */
export function handleCredentialRedactionChanged(queryClient: QueryClient, d: { enabled?: unknown; changed_at?: unknown; locked_by_policy?: unknown } | undefined): void {
  // Seed the switch entry from the frame's own payload FIRST, so a
  // document that never mounted the Settings card still knows the
  // position it now runs under (the reconnect heal compares against
  // it); the invalidate then re-reads the authoritative record. A frame
  // that does not say whether a policy locks the switch keeps the lock
  // this document already read, so an open Settings card never shows a
  // locked switch as movable while the re-read is in flight.
  if (d && typeof d.enabled === 'boolean') {
    const enabled = d.enabled
    queryClient.setQueryData<CredentialRedactionState>(['credential-redaction'], prev => ({
      enabled,
      changed_at: typeof d.changed_at === 'string' ? d.changed_at : '',
      locked_by_policy: typeof d.locked_by_policy === 'boolean' ? d.locked_by_policy : prev?.locked_by_policy === true,
      locked_by_edition: prev?.locked_by_edition,
    }))
  }
  queryClient.invalidateQueries({ queryKey: ['credential-redaction'] })
  purgeDocumentBodiesForRedactionChange(queryClient)
}

/** Live artifact refresh: the backend broadcasts from the artifact mutation
 *  funnel (create / content PATCH / revert / relocate / pull / delete).
 *  Invalidate the per-slug queries so any open view — detail page, popout,
 *  the companion panel's left pane — re-renders the new version immediately.
 *  Every window has its own WS, so no BroadcastChannel is needed. The library
 *  list is invalidated too (create/delete change it; content updates bump its
 *  updated_at ordering). */
export function handleArtifactUpdate(queryClient: QueryClient, data: FrameData): void {
  const slug = (data as { slug?: string }).slug
  if (slug) {
    if ((data as { deleted?: boolean }).deleted) {
      // Notify, but deliberately do NOT evict ['artifact', slug].
      // Evicting drops the detail page's query data, which re-renders it
      // into a loading/404 state and unmounts the editor — taking an
      // unsaved edit buffer with it. That would defeat the deletion
      // listener's dirty-page guard, which exists precisely so the user
      // can still copy their work out. A clean page navigates away, and a
      // dirty one keeps its cached content; neither needs the eviction,
      // and a genuine refetch 404s on its own because the artifact is
      // gone server-side.
      emitArtifactDeleted(slug)
      // The folder cards' counts come from the folder list.
      queryClient.invalidateQueries({ queryKey: ['artifact-folders'] })
      // An open file panel reads its "In Artifacts" state under this key, by
      // file path. The frame names only the slug, so re-read every path.
      queryClient.invalidateQueries({ queryKey: ['artifact-by-source-path'] })
    } else if (isArtifactEditing(slug)) {
      // A human has an unsaved buffer open on this artifact. Refetching
      // would move the editor's baseline while the buffer keeps the older
      // text, so the next Save would overwrite whatever just arrived.
      // Leave the content cache alone; the page reloads it on save or
      // cancel. Comments/events carry no edit buffer, so they still
      // refresh — only content is withheld.
      queryClient.invalidateQueries({ queryKey: ['artifact-events', slug] })
      queryClient.invalidateQueries({ queryKey: ['artifact-comments', slug] })
    } else {
      queryClient.invalidateQueries({ queryKey: ['artifact', slug] })
      queryClient.invalidateQueries({ queryKey: ['artifact-versions', slug] })
      queryClient.invalidateQueries({ queryKey: ['artifact-events', slug] })
      queryClient.invalidateQueries({ queryKey: ['artifact-comments', slug] })
    }
    queryClient.invalidateQueries({ queryKey: ['artifacts'] })
    // The idle dock does not poll, so a newly published task
    // dashboard reaches it through this frame.
    queryClient.invalidateQueries({ queryKey: ['command-center', 'artifacts'] })
  }
}

/** One member's projected value moved. The server wraps every broadcast as
 *  { type, data }, so the fields ride under `data`. Apply only a well-formed
 *  frame: the store's higher-seq-wins drops a stale or replayed seq, but a
 *  missing slug/key/seq is a malformed frame that must not touch the store at
 *  all. */
export function handleMemberProjection(data: FrameData): void {
  const pf = (data ?? {}) as { slug?: unknown; key?: unknown; seq?: unknown; value?: unknown }
  if (typeof pf.slug === 'string' && pf.slug && typeof pf.key === 'string' && pf.key && typeof pf.seq === 'number') {
    memberProjectionStore.apply(pf.slug, pf.key, pf.value, pf.seq)
  }
}

/** The query key prefix every open Dashboard tab reads under. Slug-only, so a
 *  frame carrying no crew name still reaches `['member-dashboard', slug, member]`
 *  -- the refetch re-asks the server, which re-checks ownership. */
export const MEMBER_DASHBOARD_QUERY_PREFIX = 'member-dashboard'

/** The query key prefix a root session's Dashboard Overview reads under. */
export const SESSION_DASHBOARD_QUERY_PREFIX = 'session-dashboard'

/** A crewmate's dashboard moved, so an open tab must re-read it.
 *
 *  Two frames reach here and both mean the same thing to this tab. A
 *  `dashboard_value_written` is the crewmate filling one of its own agentic
 *  fields. A `member_projection` is a FOLD advancing, which is where every other
 *  number on the page comes from. The tab's read sets no finite staleTime (the
 *  client's default is freshness-by-push), so without this a dashboard opened at
 *  the start of a long turn still shows the numbers it had then -- which is the
 *  one thing a live project report must not do.
 *
 *  Invalidate rather than write a value in: the page is composed server-side with
 *  its data island, its agentic marks and its missing cells already decided, so there
 *  is no client-side shape to patch. */
export function handleDashboardMoved(queryClient: QueryClient, data: FrameData): void {
  const frame = (data ?? {}) as { slug?: unknown; slot?: unknown }
  const slug = String(frame.slug || '')
  // A busy crewmate sends these faster than one read takes, so the re-read goes
  // through `refreshDashboardReads`, which keeps one read per open dashboard out at
  // a time. A read per frame would pile up on the gateway, each one computed in full
  // whether or not anyone still waits for it.
  if (slug) {
    refreshDashboardReads(queryClient, [MEMBER_DASHBOARD_QUERY_PREFIX, slug])
  }
  // A ROOT session's own page is named by its slot: its store key is a digest no
  // client can match, so the gateway's frame carries the slot instead.
  const slot = String(frame.slot || '')
  if (slot) {
    refreshDashboardReads(queryClient, [SESSION_DASHBOARD_QUERY_PREFIX, slot])
  }
}

/** A slot's crew log grew (`slot_projection` or `slot_fold`), so the root session
 *  pages over it, and the Bot page over a Bot's thread, must re-read. *roots* is
 *  the frame's slot and every slot it was
 *  created under, as for the work board: a worker's report moves its conductor's
 *  items. The gateway sends no `dashboard_instance_changed` for a ledger write --
 *  that frame is only for an adopted or moved page -- so without this an open
 *  Overview keeps its old board until the fallback poll. */
export function handleSlotFoldMoved(queryClient: QueryClient, roots: readonly string[]): void {
  const cache = queryClient.getQueryCache()
  for (const root of roots) {
    if (!root) continue
    // A Bot's thread (`member-<slug>`, or `member-<slug>.memory-<store>`) also
    // moves that Bot's page, which is read by slug.
    const slug = memberSlugOfSlot(root)
    const keys = [[SESSION_DASHBOARD_QUERY_PREFIX, root], ...(slug ? [[MEMBER_DASHBOARD_QUERY_PREFIX, slug]] : [])]
    // Most slots have no Overview cached: skip them rather than send a no-op
    // invalidate per ancestor on every crew-log write.
    for (const key of keys) {
      if (cache.findAll({ queryKey: key }).length > 0) refreshDashboardReads(queryClient, key)
    }
  }
}

/** Sent once per connection before any member_projection frame: the server's
 *  authoritative lastSeq per slug. Truncate held rows that ran ahead of it (a
 *  torn tail rolled back after a restart). */
export function handleMembersSubscribed(queryClient: QueryClient, data: FrameData): void {
  const seqs = ((data ?? {}) as { lastSeqs?: unknown }).lastSeqs
  if (seqs && typeof seqs === 'object') {
    const dropped = memberProjectionStore.truncateAll(
      seqs as { [slug: string]: number },
    )
    if (dropped) {
      // A drop is correct but incomplete: the row above the server's seq
      // recorded something that did not happen, and removing it leaves the
      // card with no value where the truth is whatever the server holds at
      // its own seq. The store is a cache and cannot produce that, so the
      // reads that own those values are refetched -- seeding is
      // higher-seq-wins, so this restores the authoritative value without
      // overwriting anything newer that arrives meanwhile.
      //
      // BOTH reads, because the truncation drops every key a slug holds
      // while each read owns only some of them: a roster row carries the
      // `roster` view, and the open member's activity, wake and driving
      // views come from its own per-member projections read. Invalidating
      // the roster alone would leave the drawer blank until something else
      // happened to refetch it.
      //
      // RESET, not invalidate, for BOTH reads. Invalidating a query with
      // no enabled observer only marks it stale: its pre-rollback block
      // stays in cache, and the next mount runs `select` over that block
      // before any refetch lands, seeding the store at the sequence the
      // server just rolled back. Higher-seq-wins then REJECTS the
      // authoritative lower-seq baseline the refetch returns, so the
      // rolled-back values repaint as live with no self-correcting path.
      // Resetting drops the cached block, so there is nothing stale to
      // seed from, and an active query still refetches.
      //
      // Neither read is exempt. The per-member one is disabled while no
      // member is open. The roster's own observer outside the members page
      // is the crewmates gate, which holds it `enabled: eligible`, so the
      // roster query has no enabled observer either once that page
      // unmounts. The cost is a fetch where a fresh cache would have
      // served, and only on a torn tail -- a gateway restart -- against a
      // wrong value that would otherwise win permanently.
      queryClient.resetQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
      queryClient.resetQueries({ queryKey: MEMBER_PROJECTIONS_QUERY_PREFIX })
    }
  }
}

/** A reply landing in a thread on a crewmate chat message. Streamed deltas go
 *  to the live store the thread panel reads; a stored row (the user's reply,
 *  or the crewmate's terminal frame) refreshes the thread and the per-slot
 *  footer counts through React Query. */
export function handleThreadReply(queryClient: QueryClient, data: FrameData): void {
  const frame = data as ThreadReplyFrame
  if (typeof frame.slot !== 'string' || typeof frame.mid !== 'string') return
  threadLiveStore.apply(frame)
  if (frame.role === 'user' || frame.final) {
    queryClient.invalidateQueries({ queryKey: threadQueryKey(frame.slot, frame.mid) })
    queryClient.invalidateQueries({ queryKey: threadsQueryKey(frame.slot) })
  }
}

/** A pull request's lifecycle/CI status changed on the gateway. Patch the
 *  strip's cached batch straight away (no poll wait) and refetch the detail
 *  payload so both surfaces — on every owner window — track the same state
 *  instead of disagreeing until the next poll. */
export function handleSourceStatus(dispatch: AppDispatch, queryClient: QueryClient, data: FrameData): void {
  const delta = parseStatusDelta(data)
  if (!delta) return
  // Cancel any in-flight batched-status fetch first. Without this, a
  // status poll that started before this delta can resolve AFTER the
  // setQueriesData below and overwrite the authoritative pushed value
  // with its stale snapshot for a full TTL. cancelQueries aborts the
  // pending fetch so it cannot clobber the patch; the retained poll
  // (and the detail invalidation below) reconcile from here.
  queryClient.cancelQueries({ queryKey: ['pull-request-statuses'] })
  queryClient.setQueriesData<PullRequestStatusBatch>(
    { queryKey: ['pull-request-statuses'] },
    batch => applyStatusDelta(batch, delta),
  )
  // Patch the sidebar chips too: those render from the Redux `slots`
  // payload (`source_links[].state/ci`), NOT react-query, so a delta
  // that only touched the query caches would leave the sidebar glyph
  // stale until an unrelated slots broadcast — the same chip↔panel
  // divergence this feature removes, recreated on the sidebar.
  dispatch(patchSlotSourceLinks({ url: delta.url, state: delta.state, ci: delta.ci, ciPending: delta.ciPending }))
  // The expanded "+N" list is a react-query read, not part of the slots payload,
  // so the patch above never reaches those chips either. The gateway reads their
  // status when the list is fetched, and this delta is how the result lands.
  queryClient.setQueriesData<NonNullable<ChatSlot['source_links']>>(
    { queryKey: ['session-source-links'] },
    links => applyStatusDeltaToLinks(links, delta),
  )
  // Invalidate the detail payload for EVERY changed delta, regardless
  // of origin. A 'detail'-origin delta is produced by one window's full
  // fetch; only that window received the fresh HTTP payload, so other
  // owner windows must refetch too or their staleTime:Infinity detail
  // query keeps rendering the pre-change lifecycle — the exact chip↔
  // panel divergence this feature fixes, just across windows. The
  // initiating window's refetch is harmless: it hits the gateway's
  // still-warm full-payload cache (same value, no re-projection, no new
  // delta), so there is no feedback loop.
  queryClient.invalidateQueries({ queryKey: ['pull-request-source', delta.url] })
  queryClient.invalidateQueries({ queryKey: ['pull-request-checks', delta.url] })
}

/** A finished turn re-asks the session's app-contributed control statuses.
 *  The agent most often changes what a chip reports during a turn, and the
 *  probes otherwise re-ask only when a control's popover closes (#10909).
 *  Only probes of THIS session match. A slot on screen (the active chat, or
 *  a Bot thread the Bots page shows) refetches its mounted probes now; a
 *  background slot's are just marked stale, to be re-asked when the user
 *  switches to it (the same split `refreshPullRequestsAfterTurn` below makes). */
export function refreshSessionControlStatusesAfterTurn(queryClient: QueryClient, slot: string, isActive: boolean): void {
  const sessionKey = dashboardSessionKey(slot)
  if (!sessionKey) return
  void queryClient.invalidateQueries({
    queryKey: [SESSION_CONTROL_STATUS_KEY, sessionKey],
    refetchType: isActive ? 'active' : 'none',
  })
}

/** Turn boundary: the finished turn is the likeliest moment for this
 *  session's PRs to have moved (comments, mergeability, a pushed revision) —
 *  changes the lightweight status delta does NOT carry. Invalidate the detail
 *  queries of THIS slot's own pull requests so they refetch. For the ACTIVE
 *  slot, refetch now (the panel is on screen). For a BACKGROUND slot, only
 *  MARK stale (refetchType: 'none'): its detail query is staleTime:Infinity,
 *  so without this it would stay "fresh" forever and render pre-turn data
 *  when the user later switches to it — but refetching an off-screen PR every
 *  background turn would be wasteful, so defer the fetch to its next mount.
 *
 *  Scoped to the slot's own links, never the whole key family: an unscoped
 *  invalidation marked EVERY session's PR stale on EVERY turn anywhere, so a
 *  panel reopened while any chat was running always refetched (five provider
 *  subprocesses per open) even though nothing about that PR had changed.
 *
 *  The ACTIVE slot additionally refetches whatever detail query is MOUNTED —
 *  the PR on screen: the slots payload names only the first few chips, so a
 *  session with more PRs than chips could otherwise have the very PR the user
 *  is looking at fall outside the scoped set. `refetchQueries` with
 *  `type: 'active'` is the primitive for that: it refetches the mounted
 *  queries only and marks nothing else stale. (`invalidateQueries` with
 *  `refetchType: 'active'` would NOT do — refetchType limits only the
 *  refetch, the stale marking still hits every cached PR.) A background
 *  slot's overflow PRs are left to the status-delta path (lifecycle / CI /
 *  merge pair); their comments may lag until the next event or remount. */
export function refreshPullRequestsAfterTurn(queryClient: QueryClient, slots: ChatSlot[], slot: string, isActive: boolean): void {
  const refetchType = isActive ? 'active' : 'none'
  if (isActive) {
    void queryClient.refetchQueries({ queryKey: ['pull-request-source'], type: 'active' })
  }
  for (const url of slotChangeUrls(slots, slot)) {
    queryClient.invalidateQueries({ queryKey: ['pull-request-source', url], refetchType: 'none' })
  }
  queryClient.invalidateQueries({ queryKey: ['pull-request-statuses'], refetchType })
}
