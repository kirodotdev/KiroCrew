/**
 * Preview flags — opt-ins for surfaces that ship in the
 * bundle but are NOT ready to be released.
 *
 * The problem this solves: a surface can be code-complete enough to merge and
 * still be too rough to put in front of every user. Deleting it to hold the
 * release loses the work and the review history; shipping it visible releases
 * an unpolished page. A preview flag keeps the code on `main`, keeps the route
 * routable, and simply does not advertise the surface anywhere in the UI until
 * the operator turns it on from Settings > Developer > Feature Previews.
 *
 * Stored in the gateway config (`dashboard.feature_previews.<name>`), with
 * localStorage as a synchronous cache. A switch kept only in the browser is
 * lost to every fresh origin: another browser or device, the desktop app beside
 * a browser tab, a changed dashboard port, or cleared site data. Every reader
 * below still reads the cache, so the nav rail and the registry stay
 * synchronous; `usePreviewFlagServerSync` fills the cache from the server copy
 * and sends each toggle to the server through the writer it registers with
 * {@link setPreviewFlagPersister}.
 * A flag has no server behavior of its own unless its own note says so
 * (for example {@link PREVIEW_CONNECTED_COMPUTERS}).
 *
 * Retiring a flag is the goal, not an afterthought: when the surface is
 * polished, delete its `previewFlag` from the registry entry and its card from
 * Settings > Developer > Feature Previews. The stale localStorage key then reads as an
 * ordinary unused key and no longer gates anything. The card's "See what it
 * looks like" intro goes with it: its builder in `FeaturePreviewsSection.tsx`,
 * its captures under `public/app-assets/feature-previews/`, its
 * `pages.developer.featurePreviewsTab.intro.*` keys in every catalog, and its
 * `shoot` step in `scripts/capture-feature-previews.mjs` — the media is the
 * heaviest thing a flag ships, so it must not outlive the flag.
 */
import { LOCKED_FEATURE_PREVIEWS, controlLocked } from './editionLocks'
import { safeGetItem, safeSetItem } from './safeStorage'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Fired on the window whenever a preview flag changes, so the nav rail updates
 * in the same tick as the toggle instead of waiting for a reload.
 *
 * One event for all flags (the `detail` names which one) rather than one event per flag, so adding a flag stays a data
 * change.
 */
export const PREVIEW_FLAG_EVENT = 'mc-preview-flag-changed'

/**
 * Shared prefix of every preview-flag storage key.
 *
 * Cross-tab `storage` listeners match on this rather than on a list of known
 * flags, so adding a flag stays a one-line data change.
 */
export const PREVIEW_FLAG_PREFIX = 'mc-preview-'

/** Payload of {@link PREVIEW_FLAG_EVENT}. */
export interface PreviewFlagChange {
  key: string
  on: boolean
}

/** Developer-only Session Environments configuration. Reveals settings, not runtime availability. */
export const PREVIEW_SESSION_ENVIRONMENTS = `${PREVIEW_FLAG_PREFIX}session-environments`

/**
 * Connected computers: a chat's files and commands run on the user's own
 * computer while the agent stays on the gateway.
 *
 * Unlike most flags here this one has SERVER behavior: each gateway reads its
 * own copy, and while it is off the backend refuses enrollment, the connector
 * socket, the chat's environment choice and every start on a computer, and
 * turning it off ends the live connections (`kiro_crew.connected_computers`).
 * Hiding the UI is the smaller half. Default OFF.
 */
export const PREVIEW_CONNECTED_COMPUTERS = `${PREVIEW_FLAG_PREFIX}connected-computers`

/** App tools in a Bot's chat (`bot_chat_app_tools`): lets a ticked Bot use an
 *  app's servers in its own chat. Gateway-side toggle; per-app tick on the app page. */
export const PREVIEW_BOT_CHAT_APP_TOOLS = `${PREVIEW_FLAG_PREFIX}bot-chat-app-tools`

/** Inbound webhooks (`/webhooks`): functional, not yet polished enough to ship. */
export const PREVIEW_WEBHOOKS = `${PREVIEW_FLAG_PREFIX}webhooks`

/**
 * Artifact Deploy (`/deploy`): publishing an artifact to a public HTTPS URL in
 * the operator's own AWS account.
 *
 * Gating the INGRESS only, like every flag here. `/deploy` stays routable, the
 * deploy API is untouched, and an existing deployment keeps working — what the
 * flag controls is whether the product OFFERS the surface to someone who has not
 * asked for it. The doors are the Artifacts page's Artifact Deploy button and its
 * dropdown twin, the webapp card's Deploy hero, and the "Publish to public web
 * (your AWS)" row in the publish panel.
 *
 * Default OFF because every door leads to spending money in a real AWS account
 * and to content served on the open internet. That is not a reasonable default
 * for a surface still settling.
 */
export const PREVIEW_ARTIFACT_DEPLOY = `${PREVIEW_FLAG_PREFIX}artifact-deploy`

/**
 * Send a pending tool approval to the notification bridge: when an approval card
 * opens, the gateway hands the bridge one note naming the request
 * (`notifications/bridge_approval_note.py`), so a connected chat app hears about
 * it. The dashboard bell is not rung for it. Server-only, default OFF.
 */
export const PREVIEW_BRIDGE_APPROVALS = `${PREVIEW_FLAG_PREFIX}bridge-approvals`

/**
 * MCP events: the base every native MCP integration needs. For a Bot whose harness
 * has no MCP events, a server in the Bot's kit that offers them wakes the Bot, for
 * each subscription `channel_servers.auto_event_subscriptions` lists
 * (`kiro_crew/channel_host/auto_boot.py`). It knows no chat app. Server-only and
 * read at gateway start. Default OFF, and OFF runs nothing.
 */
export const PREVIEW_MCP_EVENTS = `${PREVIEW_FLAG_PREFIX}mcp-events`

/**
 * Slack v2: chat apps served as channel MCP servers to the Bots named in
 * `channel_servers.servers` (`kiro_crew/channel_host`), plus Slack v2's control
 * plane here. Requires {@link PREVIEW_MCP_EVENTS} (`PREVIEW_REQUIRES`). Server-only:
 * the gateway reads `dashboard.feature_previews.slack_v2` once at start, so a change
 * needs a gateway restart. Default OFF, and OFF starts no channel server; the
 * built-in channels work as before either way.
 */
export const PREVIEW_SLACK_V2 = `${PREVIEW_FLAG_PREFIX}slack-v2`

/**
 * Bot messaging: channels in the Bot list where the owner and Bots talk
 * (`channel_host/bot_messaging.py`). The gateway reads
 * `dashboard.feature_previews.bot_messaging` to start the chat server and its event
 * delivery (at start; it needs no other preview, {@link PREVIEW_MCP_EVENTS} included),
 * answer its `/v1/crew/bot-messaging` routes and grant its tools; the Bot page reads this
 * key to show the Channels section. Default OFF.
 */
export const PREVIEW_BOT_MESSAGING = `${PREVIEW_FLAG_PREFIX}bot-messaging`

/**
 * Previews that work only while each preview they name is on. The person turns
 * the prerequisite on; nothing turns it on for them, and a dependent whose
 * prerequisite is off keeps its saved value but is off (its switch is disabled
 * and says what it needs). `FEATURE_PREVIEW_REQUIRES` in
 * `config/sections_dashboard.py` is the gateway's copy, pinned equal to this one.
 */
export const PREVIEW_REQUIRES: Readonly<Record<string, readonly string[]>> = {
  [PREVIEW_SLACK_V2]: [PREVIEW_MCP_EVENTS],
}

/** The prerequisites of *flag* that are off, by the *isOn* reading. */
export function previewMissing(flag: string, isOn: (flag: string) => boolean): string[] {
  return (PREVIEW_REQUIRES[flag] ?? []).filter(req => !isOn(req))
}

/** The config doc's Slack v2 section: how to add a bot, linked from the row. */
export const SLACK_V2_DOC = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#channel-servers'

/**
 * Creating a chat that RUNS ON a connected remote crew — the "New chat on crew"
 * entry in the sidebar's create menu: sessions dispatched to another MACHINE
 * over the instances tunnel.
 *
 * ONE flag for the whole feature: it also merges each connected crew's live
 * sessions into the Sessions list, grouped per crew. It used to share that half
 * with {@link PREVIEW_INSTANCE_SESSIONS}, and a user with one switch on and the
 * other off could open a chat on a crew and then find no crew group to return
 * to it from. Read it through `useRemoteCrewChat` and write it through
 * {@link setRemoteCrewChat}, never as a bare flag, so the retired key keeps
 * counting.
 *
 * Its toggle lives in Settings > Developer > Feature Previews, alongside every other
 * unreleased surface, and NOT on Settings > Remote Crew where it started: a
 * held feature is found by looking at the one page that lists held features, so
 * scattering an opt-in onto the page it happens to act on hides it from the only
 * reader who wants it.
 *
 * Gating the INGRESS only. A session already created on a peer keeps running
 * there and stays reachable through that crew's own dashboard; turning the flag
 * off only stops offering the menu entry.
 */
export const PREVIEW_REMOTE_CREW_CHAT = `${PREVIEW_FLAG_PREFIX}remote-crew-chat`

/**
 * RETIRED: the old "Remote crew sessions" switch, folded into
 * {@link PREVIEW_REMOTE_CREW_CHAT}. `useRemoteCrewChat` reads either key as
 * ON, {@link setRemoteCrewChat} clears it when the feature is turned off, and
 * `usePreviewFlagServerSync` clears it when it mounts. Never
 * gate anything on it directly.
 */
export const PREVIEW_INSTANCE_SESSIONS = `${PREVIEW_FLAG_PREFIX}instance-sessions`

/**
 * A sidebar folder drawn around the session that conducts it: that card pinned
 * first inside the folder, with an accent bar down its left edge and a
 * `conductor` tag beside its agent name.
 *
 * Held because it changes the SHAPE of a list tens of thousands of people read
 * every day, by default, for every folder whose sessions were opened by one of
 * them. The pin is not a new door that a reader can decline to walk through, so
 * the usual ingress-only argument for shipping a preview unflagged does not
 * apply here: there is nothing to decline. First Principles review asked for
 * either a flag or an accepted RFC, and a preview flag is the cheaper of the
 * two to retire.
 *
 * Default OFF, and OFF is byte-for-byte the list on `main`: the folder's rows
 * are handed on as the same array in the same order and the body is the same
 * element, so nothing about an ordinary render is conditional on this key.
 *
 * It does NOT gate the two ways to REACH that session -- the folder row's chat
 * button and the same action in the folder's menus. Those are ingresses a reader
 * can decline, they move nothing on the resting list, and gating them here would
 * leave a conducted folder with no way to the conversation it is drawn around.
 * This key holds the layout and nothing else.
 */
export const PREVIEW_FOLDER_CONDUCTOR = `${PREVIEW_FLAG_PREFIX}folder-conductor`

/**
 * Explore: the top-bar "Explore N/7" pill and its phone twins (the bar ring and
 * the overflow-menu row), the Explore sheet, the milestone notice, the Try today
 * card on a new chat, and the Display > Explore switch.
 *
 * Read it through `useExplorePreview()` (`hooks/usePreviewFlag.ts`).
 *
 * Default OFF, because the sheet is still settling and its intro video carries
 * burned-in Chinese text that every other language would see. OFF draws none of
 * those surfaces and sends no milestones read from the new-chat page. With it
 * ON, `dashboard.milestones_enabled` stays the inner switch. The backend keeps
 * recording milestones either way: this gates the INGRESS only.
 */
export const PREVIEW_EXPLORE = `${PREVIEW_FLAG_PREFIX}explore`

/**
 * Crew-owned MCP sign-in: the gateway signs in to MCP servers (GitHub, Asana,
 * Google, DCR cards, owner-added servers) itself and serves them to chats on a
 * bridged harness, never kiro-cli (`connections/crew_oauth.py`). Server-only: the gateway reads
 * `dashboard.feature_previews.crew_oauth` per call, so nothing in the dashboard
 * reads this key. Default OFF.
 */
export const PREVIEW_CREW_OAUTH = `${PREVIEW_FLAG_PREFIX}crew-oauth`

/**
 * Out-of-date Bot-written Dashboard fields: the page marks each bound field a
 * Bot wrote and has not rewritten within its limit (24 hours unless the field
 * says otherwise) "may be out of date", and the Bot's turn names those fields
 * so it rewrites them (`dashboard_agentic.stale_line`). Server-only: the
 * gateway reads `dashboard.feature_previews.dashboard_stale_fields` per read,
 * so nothing in the dashboard reads this key. Default OFF, and OFF is every
 * page and every turn as before.
 */
export const PREVIEW_DASHBOARD_STALE_FIELDS = `${PREVIEW_FLAG_PREFIX}dashboard-stale-fields`

/**
 * Agent Harness for worker chats: lets a conductor start a session on a harness it names
 * (`session_create(backend=...)`, `work_dispatch(backend=...)`). Server-only:
 * the gateway reads `dashboard.feature_previews.session_harness` per call
 * (`session_harness_preview.py`), so nothing in the dashboard reads this key.
 * Default OFF: the tools do not offer `backend` and refuse one. A Bot's own
 * harness setting and `spawn_run(backend=...)` work either way.
 */
export const PREVIEW_SESSION_HARNESS = `${PREVIEW_FLAG_PREFIX}session-harness`

/**
 * Wake a Bot for its out-of-date fields: when a field the Bot writes passes its
 * limit, the gateway starts one short turn in the Bot's own chat asking it to
 * write those fields again (`dashboard/stale_wake.py`), even with no check-in
 * on. Needs {@link PREVIEW_DASHBOARD_STALE_FIELDS}; its switch is shown only
 * while that one is on. Server-only, default OFF.
 */
export const PREVIEW_DASHBOARD_STALE_WAKE = `${PREVIEW_FLAG_PREFIX}dashboard-stale-wake`

/**
 * Chat runtime sharing: dashboard chats on kiro-cli or KAS share one agent
 * process (up to `agent.chat_runtime_sharing_max_sessions` each) instead of
 * one process per chat. Server-only: the gateway reads
 * `dashboard.feature_previews.chat_runtime_sharing` at each session start, so
 * nothing in the dashboard reads this key. Default OFF, and OFF is one process
 * per chat as before; a change applies to chats started after it. With
 * {@link PREVIEW_RUNTIME_FABRIC} on, sharing follows that preview instead.
 */
export const PREVIEW_CHAT_RUNTIME_SHARING = `${PREVIEW_FLAG_PREFIX}chat-runtime-sharing`

/**
 * Runtime Fabric: many automated sessions share a few agent engines, with the
 * limits and defaults sized for that, and chats share processes. Server-only:
 * the gateway reads `dashboard.feature_previews.runtime_fabric` once at start
 * (`edition_locks.freeze_runtime_fabric`), so a change takes effect after a
 * restart. Default OFF, and OFF keeps one process per chat as before.
 */
export const PREVIEW_RUNTIME_FABRIC = `${PREVIEW_FLAG_PREFIX}runtime-fabric`

/**
 * KAS sub-agents: a KAS dashboard chat on the default agent runs the sub-agents
 * that report back in the same reply inside the KAS engine instead of starting
 * Kiro Crew's own. Server-only: the gateway reads
 * `dashboard.feature_previews.kas_subagents` at each session start
 * (`acp/kas_engine_subagents.kas_subagents_preview_on`), so nothing in the
 * dashboard reads this key. Default OFF, and OFF is Kiro Crew's own sub-agents
 * as before; a change applies to chats started after it.
 */
export const PREVIEW_KAS_SUBAGENTS = `${PREVIEW_FLAG_PREFIX}kas-subagents`

/**
 * KAS background jobs: in a person's own Kiro Agent chat, a long tool call moves to a
 * background job, and when the job ends Kiro Agent starts a turn in the chat to say
 * what happened. Server-only: the gateway reads
 * `dashboard.feature_previews.kas_background_jobs` at each KAS session start
 * (`agent_sdk/background_tasks.preview_on`), so nothing in the dashboard reads this
 * key. Default OFF, and OFF is every chat as before; a change
 * applies to chats started after it.
 */
export const PREVIEW_KAS_BACKGROUND_JOBS = `${PREVIEW_FLAG_PREFIX}kas-background-jobs`

/**
 * Test pods use this computer's sign-in: a test pod's bundled KAS engine gets short-lived
 * access tokens from this host's own Kiro Crew sign-in, so the pod needs no
 * sign-in of its own. Server-only: the host gateway reads
 * `dashboard.feature_previews.pod_host_sign_in` on each request
 * (`kiro_crew/pod_host_sign_in.py`), so nothing in the dashboard reads this key.
 * Default OFF, and OFF is a pod that signs in by itself as before.
 */
export const PREVIEW_POD_HOST_SIGN_IN = `${PREVIEW_FLAG_PREFIX}pod-host-sign-in`

/**
 * Installed Apps on the Crew API: an App the owner turns on gets its own Crew API
 * grant, with the `permissions.crewApi` scopes the owner approved. Server-only: the
 * gateway reads `dashboard.feature_previews.installed_app_crew_api` on each enable,
 * token exchange and request (`kiro_crew/apps/crew_api_grant.py`), so nothing in the
 * dashboard reads this key. Default OFF, and OFF is every App as before: no grant is
 * made, and an existing one's token is refused.
 */
export const PREVIEW_INSTALLED_APP_CREW_API = `${PREVIEW_FLAG_PREFIX}installed-app-crew-api`

/**
 * Worker grill: a conductor may offer to let two or three workers grill a costly
 * choice before it picks a path, answer a pick with a `[GRILL: {...}]` card line,
 * and dispatch one moderator worker that runs the fast talk
 * (`worker_grill_preview.py`, the goal-conductor skill's
 * `references/worker-grill.md`). Server-only: the gateway reads
 * `dashboard.feature_previews.worker_grill` per turn, so nothing in the
 * dashboard reads this key. Default OFF, and OFF is a conductor that offers no
 * discussion unasked.
 */
export const PREVIEW_WORKER_GRILL = `${PREVIEW_FLAG_PREFIX}worker-grill`

/**
 * Usage limit windows: a Kiro usage limit that names its window (5-hour, weekly or
 * monthly) shows which one ran out and when it resets, on the limit's error card
 * and in the usage readout (`kiro_crew/usage_limit_contract.py`). Server-only: the
 * gateway reads `dashboard.feature_previews.usage_limit_windows` through
 * `usage_limit_windows_on`, and the dashboard renders what the gateway sends.
 * Default OFF, and OFF is every limit and usage reading as before.
 */
export const PREVIEW_USAGE_LIMIT_WINDOWS = `${PREVIEW_FLAG_PREFIX}usage-limit-windows`

/**
 * Pause agent work until your usage limit resets: a usage limit that runs out mid-turn and names its
 * reset holds Kiro Crew's own sub-agents, scheduled jobs and background passes until
 * then instead of failing them (`kiro_crew/usage_limit_pause.py`). Server-only: the
 * gateway reads `dashboard.feature_previews.usage_limit_pause` through
 * `usage_limit_pause_on`. Default OFF, and OFF is every limit handled as before.
 */
export const PREVIEW_USAGE_LIMIT_PAUSE = `${PREVIEW_FLAG_PREFIX}usage-limit-pause`

/**
 * Background compaction (KAS): on KAS dashboard chats (not cron chats) the
 * conversation summary is written in the background before the context fills up,
 * and the chat moves to a fresh session between two turns; Crew's own threshold
 * compaction does not run on those chats. Server-only: the gateway reads
 * `dashboard.feature_previews.background_compaction` through
 * `edition_locks.preview_on("background_compaction")`. Default OFF, and OFF is
 * compaction as before.
 */
export const PREVIEW_BACKGROUND_COMPACTION = `${PREVIEW_FLAG_PREFIX}background-compaction`

/**
 * Worker guidance for conductor chats (rfc-conductor-worker-profiles.md v0): named
 * text files under `~/.kiro/crew/workers/` and `<workspace>/.kiro/crew/workers/`
 * that a conductor hands one kind of worker, and `conductor.md` rules after the
 * conductor's prompt. Has SERVER behavior: off, the gateway reads no guidance or
 * rules file and refuses `work_dispatch(guidance=)` with `guidance_preview_off`
 * (`kiro_crew/worker_guidance.py`). The dashboard reads it for the conductor
 * composer's guidance chip and the Board's guidance chip. Default OFF, and OFF is
 * `main`.
 */
export const PREVIEW_CONDUCTOR_WORKER_GUIDANCE = `${PREVIEW_FLAG_PREFIX}conductor-worker-guidance`

/**
 * App browser SDK (rfc-app-sdk-browser.md): the `permissions.browser` verbs an app may use on
 * the browser tabs of its own slots, and the backend's `ctx.browser`. Has SERVER
 * behavior: off, the gateway builds no `ctx.browser` and an approved verb has no
 * effect (`apps/browser_sdk.py`). The app page reads it only to say so. Default OFF.
 */
export const PREVIEW_APP_BROWSER_SDK = `${PREVIEW_FLAG_PREFIX}app-browser-sdk`

/**
 * Phone widgets: Bots may write home-screen widgets for the Kiro Mobile app.
 * Has SERVER behavior: off, agents are not told about widgets and
 * `dashboard_save` refuses them with `widgets_preview_off`
 * (`kiro_crew/widgets_preview.py`). Nothing in the dashboard reads this key.
 * Default OFF.
 */
export const PREVIEW_WIDGETS = `${PREVIEW_FLAG_PREFIX}widgets`

/**
 * Visual refresh: a restyle of the dashboard that lands on `main` in pieces.
 * Default OFF, and OFF is the dashboard as it is on `main`. Nothing reads it
 * yet; shipping the refresh to everyone (retiring the flag) is its own decision.
 */
export const PREVIEW_VISUAL_REFRESH = `${PREVIEW_FLAG_PREFIX}visual-refresh`

/**
 * Company sign-in: an edition may give an IAM Identity Center start URL its own
 * sign-in profile. Has SERVER behavior: off, the gateway asks the edition for no
 * profile (`kiro_crew/auth/login/endpoints.py`), and the sign-in form shows no
 * company warning. Default OFF, and OFF is `main`.
 */
export const PREVIEW_CREW_CLIENT = `${PREVIEW_FLAG_PREFIX}crew-client`

/**
 * Worker status under the reply: one line under a conductor's latest finished
 * reply saying how many of its workers need the person, have stalled, run or
 * wait; a click opens the side panel on Workers (`CrewReplyStatus`). For a
 * reader who cannot see the sidebar's conductor row: sidebar closed, a phone,
 * split view. Dashboard-only: it reads the worker list the sidebar row already
 * reads, so it adds no route and no poll. Default OFF, and OFF is the
 * transcript as it is on `main`.
 */
export const PREVIEW_CREW_REPLY_STATUS = `${PREVIEW_FLAG_PREFIX}crew-reply-status`

/**
 * Dashboard pages read through the Crew API: a page this switch covers reads its
 * data from the Crew API's Owner route instead of its `/api/*` route, and falls
 * back to the `/api/*` route when the Owner route refuses the caller
 * (`owner_only`, a Shared Crew teammate). Today it covers the artifact library
 * list (`api.artifacts`), an artifact's version list (`api.artifactVersions`), its
 * comments (`api.artifactComments`) and a Bot's Goals tab, its record and its goal
 * and key-result writes (`api.memberGoals`, all but `setSchedules` and `usage`).
 * Each Owner route serves the same handler, so the page shows and saves the same
 * thing. Default OFF, and OFF is every page calling `/api/*` as it does on `main`.
 */
export const PREVIEW_CREW_API_DATA = `${PREVIEW_FLAG_PREFIX}crew-api-data`

/**
 * Every live preview-flag key, the ones the gateway keeps. Each one's name (see
 * {@link previewFlagName}) is a writable `dashboard.feature_previews.<name>` path
 * in the gateway config; `test_feature_previews_config.py` pins this list equal
 * to the gateway's `FEATURE_PREVIEW_FLAGS`, and `previewFlagServerSync.test.tsx`
 * pins it to every flag constant declared here. The retired
 * {@link PREVIEW_INSTANCE_SESSIONS} is left out: the gateway never keeps it.
 */
export const PREVIEW_FLAGS: readonly string[] = [
  PREVIEW_BOT_CHAT_APP_TOOLS,
  PREVIEW_CONNECTED_COMPUTERS,
  PREVIEW_WEBHOOKS,
  PREVIEW_ARTIFACT_DEPLOY,
  PREVIEW_REMOTE_CREW_CHAT,
  PREVIEW_FOLDER_CONDUCTOR,
  PREVIEW_SESSION_ENVIRONMENTS,
  PREVIEW_EXPLORE,
  PREVIEW_CREW_OAUTH,
  PREVIEW_BOT_MESSAGING,
  PREVIEW_DASHBOARD_STALE_FIELDS,
  PREVIEW_SESSION_HARNESS,
  PREVIEW_DASHBOARD_STALE_WAKE,
  PREVIEW_BRIDGE_APPROVALS,
  PREVIEW_MCP_EVENTS,
  PREVIEW_SLACK_V2,
  PREVIEW_CHAT_RUNTIME_SHARING,
  PREVIEW_RUNTIME_FABRIC,
  PREVIEW_KAS_SUBAGENTS,
  PREVIEW_KAS_BACKGROUND_JOBS,
  PREVIEW_POD_HOST_SIGN_IN,
  PREVIEW_INSTALLED_APP_CREW_API,
  PREVIEW_WORKER_GRILL,
  PREVIEW_CONDUCTOR_WORKER_GUIDANCE,
  PREVIEW_APP_BROWSER_SDK,
  PREVIEW_VISUAL_REFRESH,
  PREVIEW_WIDGETS,
  PREVIEW_CREW_CLIENT,
  PREVIEW_CREW_REPLY_STATUS,
  PREVIEW_USAGE_LIMIT_WINDOWS,
  PREVIEW_CREW_API_DATA,
  PREVIEW_USAGE_LIMIT_PAUSE,
  PREVIEW_BACKGROUND_COMPACTION,
]

/**
 * *flag*'s name in the gateway config: the key without
 * {@link PREVIEW_FLAG_PREFIX}, hyphens as underscores (config paths are
 * snake_case). `mc-preview-artifact-deploy` -> `artifact_deploy`.
 */
export function previewFlagName(flag: string): string {
  return flag.slice(PREVIEW_FLAG_PREFIX.length).replace(/-/g, '_')
}

/** The gateway config path holding *flag*: `dashboard.feature_previews.<name>`. */
export function previewFlagConfigPath(flag: string): string {
  return ['dashboard', 'feature_previews', previewFlagName(flag)].join('.')
}

/** Sends a toggled flag to the gateway; see {@link setPreviewFlagPersister}. */
export type PreviewFlagPersister = (flag: string, on: boolean) => void

let persister: PreviewFlagPersister | null = null

/**
 * Install (or, with `null`, remove) the writer {@link setPreviewFlag} hands each
 * toggle to after the cache write lands. Registered by the app shell's
 * `usePreviewFlagServerSync`; with none installed a toggle changes only the
 * cache, which is what a test that never mounts the shell gets.
 */
export function setPreviewFlagPersister(next: PreviewFlagPersister | null): void {
  persister = next
}
registerModuleStateReset(() => setPreviewFlagPersister(null))

/**
 * Read a preview flag. Absent, unparseable, or storage-denied all mean OFF —
 * the whole point of the gate is that a surface stays hidden unless someone
 * deliberately turned it on, so it fails closed.
 *
 * An LTS build reads every flag as OFF whatever the browser holds (RFC D12), so
 * a key flipped through Developer > Storage or devtools turns nothing on.
 */
export function readPreviewFlag(flag: string): boolean {
  if (previewFlagsLocked()) return false
  return safeGetItem(flag) === '1'
}

/** Whether this build turns every Feature Preview off (the LTS edition). */
export function previewFlagsLocked(): boolean {
  return controlLocked(LOCKED_FEATURE_PREVIEWS)
}

/**
 * Turn "Chat on a crew" on or off. Off also clears the retired key, or that key
 * would keep the feature on behind a switch that reads off.
 */
export function setRemoteCrewChat(on: boolean): boolean {
  if (!setPreviewFlag(PREVIEW_REMOTE_CREW_CHAT, on)) return false
  if (!on && readPreviewFlag(PREVIEW_INSTANCE_SESSIONS)) return setPreviewFlag(PREVIEW_INSTANCE_SESSIONS, false)
  return true
}

/**
 * Write a preview flag to the browser cache, announce it, and hand it to the
 * installed persister so the gateway keeps it too.
 *
 * Returns whether the cache write actually landed. The announcement is gated on that
 * result, and the gating is load-bearing rather than tidiness: every READER of a
 * flag (`readPreviewFlag`, and so `surfacePreviewEnabled` and the nav rail) goes
 * to storage, while `usePreviewFlag` tracks the event. So dispatching after a
 * dropped write would leave the toggle rendering ON while the rail and Search
 * Everywhere stayed empty — the card contradicting the thing it controls — and
 * the "preference" would vanish on the next reload. Storage writes really can be
 * refused: a locked-down embedding context denies access outright, and an
 * exhausted quota survives `safeSetItem`'s reclaim attempts.
 *
 * On failure the toggle simply stays where it was, which is the truthful
 * outcome: nothing was saved, and nothing is sent to the gateway. An LTS build
 * refuses every write the same way.
 */
export function setPreviewFlag(flag: string, on: boolean): boolean {
  if (!cachePreviewFlag(flag, on)) return false
  persister?.(flag, on)
  return true
}

/**
 * Write a preview flag to the browser cache only, and announce it, without
 * sending it to the gateway. For applying a value the gateway already holds;
 * a user's toggle goes through {@link setPreviewFlag}. Returns whether the
 * write landed, for the reason given there.
 */
export function cachePreviewFlag(flag: string, on: boolean): boolean {
  if (previewFlagsLocked()) return false
  if (!safeSetItem(flag, on ? '1' : '0')) return false
  const detail: PreviewFlagChange = { key: flag, on }
  window.dispatchEvent(new CustomEvent<PreviewFlagChange>(PREVIEW_FLAG_EVENT, { detail }))
  return true
}
