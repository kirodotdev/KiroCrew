/**
 * Crew agents: installed agents, agent templates and spec
 * detail/patch/fork/publish/reset, Kiro Crew agent CRUD, the catalog and
 * resolved model, the members roster and drawer reads, crew teams, appearance
 * packs and avatar upload.
 */

import type { KiroCrewAgent } from '../../components/AgentSelector'
import type { ProjectionsBlock } from '../../state/memberProjectionTypes'
import type { ChatSlot, PublicPrincipal } from '../../types'
import { activeLocale } from '../../i18n/format'
import { agentPath, needsProxySafePath } from '../agentPath'
import { toApiError } from '../apiError'
import { isOwnerOnlyRefusal } from '../crewApiError'
import { askedOnce, whileSessionLoads } from '../sessionLoading'
import { PREVIEW_CREW_API_DATA, readPreviewFlag } from '../../utils/previewFlags'
import type { ClientTransport } from './transport'

/** The profile card's Export toggles (rfc-crewmate-share.md §5.3). */
export interface CrewmateExportChoices {
  rules: boolean
  goals: boolean
  crons: boolean
  /** Skill folders to carry; every one that passes when absent. */
  skills?: string[]
  /** The lessons editor's text; null while the toggle is off. */
  lessons?: string | null
  /** The fingerprint of the preview the owner confirmed; the server refuses (409) a
   *  file whose content no longer matches it. */
  confirm?: string
}

/** What `POST /api/members/{slug}/export` with `preview: true` answers: every part
 *  the file holds, in full, and every part it leaves out with the reason. */
export interface CrewmateExportPreview {
  name: string
  filename: string
  description: string
  model: string
  reasoning_effort: string
  /** A `builtin:` template id, or '' (left_out says when a custom page stays home). */
  dashboard: string
  avatar: '' | 'image' | 'ghost'
  avatar_digest: string
  rules: string | null
  goals: { longTerm: string; keyResults: { text: string; target: string }[] } | null
  crons: { name: string; cron_expr: string; message?: string; timezone?: string; script?: string; source?: string }[]
  skills: { name: string; lessons: boolean; files: Record<string, string> }[]
  mcp_servers: { server: string; placeholders: string[] }[]
  /** False until the per-mate config lands: MCP servers are listed, not carried. */
  mcp_in_file: boolean
  left_out: { kind: string; name: string; reason: string }[]
  /** Digest of everything above, echoed back as `confirm` on the download. */
  fingerprint: string
}

/** One stored recommendation (`member_recommendations._PUBLIC_FIELDS`). Times are
 *  epoch seconds. */
export interface MemberRecommendation {
  id: string
  created_at: number
  kind: 'task' | 'automate' | 'tidy'
  title: string
  why: string
  evidence: { kind: 'goal' | 'key_result' | 'work_item'; id: string }[]
  prompt: string
  done_when: string
  effort: 'small' | 'medium' | 'large'
  status: 'open' | 'later' | 'dismissed' | 'expired' | 'accepted' | 'helped' | 'not_helped'
  status_at: number
  dismiss_reason: string | null
  later_until: number | null
}

/** `GET /api/members/{slug}/recommendations`: newest first. */
export interface MemberRecommendations {
  records: MemberRecommendation[]
  open: number
  /** Whether the Bot's Heartbeat is on: only then does it make recommendations. */
  heartbeat: boolean
  /** How many were kept today, against the daily cap. */
  kept_today: number
  daily_cap: number
  /** The newest ask a Heartbeat wake opened, or null before the first. */
  last_ask: { ask_id: string; opened_at: number; result: string } | null
}

export type RecommendationDismissReason = 'not_useful' | 'already_done' | 'wrong' | 'not_this_kind'

export interface RecommendationAnswer {
  action: 'accept' | 'later' | 'dismiss' | 'helped' | 'not_helped' | 'reopen'
  reason?: RecommendationDismissReason
  note?: string
}

/** One held limit of a Bot, as `GET /api/members/{slug}/held-limits` answers it.
 *  `text` is stored text; `capability` names what it covers (`*`: every action,
 *  `none`: a hook that does not run on its worker). */
export interface MemberHeldLimit {
  text: string
  capability: string
}

/** One row of GET /api/members — a global crew as a Crew Members roster entry.
 *  Crew-record fields (kiro_agent, workspace, memory_store, model, …) are
 *  spread verbatim from the backend dataclass; only the fields the page reads
 *  are typed here, and extras pass through untyped by design so a new backend
 *  field is not a frontend break. */
/** One of a Bot's channel connections (`GET /api/members/{slug}/channels`). */
export interface BotChannelConnection {
  /** The entry's own configured name, unchanged when its server joins or splits a group. */
  entry: string
  server: string
  channel_type: string
  /** Written by the Bots page; a hand-written entry is shown read-only. */
  managed: boolean
  /** The channel host accepts the entry as written. */
  valid: boolean
  allow_senders: string[]
  /** The conversations the Bot listens in; empty is every conversation. */
  allow_conversations?: string[]
  /** The owner's own member id on the chat app; empty when unset. */
  owner_id?: string
  /** The channels policy denied this entry when the host last read it; a restart does not start it. */
  denied?: boolean
  /** The host does not run this entry as it is now. */
  restart_needed: boolean
  /** Why the host held this entry back: its chat app's preview is off, or the
   *  built-in WeCom or another Bot's entry uses the same WeCom AI bot. '' when not. */
  held?: '' | 'preview_off' | 'builtin_same_bot' | 'same_bot_twice'
  /** WeCom: another connection took the bot over, so this one stopped until a restart. */
  taken_over?: boolean
  /** WeCom: WeCom refused the saved Bot ID or Secret; a save with the right ones fixes it. */
  credentials_rejected?: boolean
  /** WeCom or Slack: the server has failed to reach its chat app for about a minute and keeps trying. */
  unreachable?: boolean
  /** WeCom: started, and WeCom has not answered its first sign-in yet. */
  connecting?: boolean
  /** WeCom: an inbox this connection kept cannot be read; it tries again. */
  inbox_unreadable?: boolean
  /** WeCom: its Bot ID was changed outside the Bots page; it needs a new connection. */
  bot_id_changed?: boolean
  /** WeCom: the last senders (at most 5) its server refused and the list still lacks,
   *  each with when it last wrote (epoch seconds), so an owner finds their own id. */
  refused_senders?: { id: string; at: number }[]
  /** On a `same_bot_twice` hold: the name of the Bot that already uses this Bot ID. */
  held_by?: string
  /** The other Bots on this chat app's one connection; absent when the Bot has its own. */
  shared_with?: string[]
  /** On a shared connection: the Bot that takes direct messages, '' when none does. */
  direct_messages?: string
  /** Why a shared connection was not started: two Bots would take one channel. */
  refused?: '' | 'shared_conversation' | 'shared_no_list'
  /** The other Bot of that pair, and the channel both list ('' when neither lists any). */
  refused_bot?: string
  /** Both participants are named when this entry holds neither of them. */
  refused_second?: string
  refused_conversation?: string
  has_bot_token?: boolean
  has_app_token?: boolean
  has_bot_id?: boolean
  has_secret?: boolean
  /** A Bots-page entry the host does not start on Socket Mode: no tokens and no credentials file. */
  needs_tokens?: boolean
  /** Slack only: each listed sender's owner-given name, the role a Bot turn reads, and why. */
  senders?: BotChannelSender[]
}

/** Why a sender's role does or does not reach the Bot. */
export type BotChannelSenderStatus = 'owner' | 'applied' | 'not_shared' | 'sharing_off' | 'builtin_off'

export interface BotChannelSender {
  id: string
  /** The name the owner gave under Share Slack access; '' when none. */
  name: string
  role: string
  status: BotChannelSenderStatus
}

export interface BotChannelsRead {
  preview: boolean
  /** A channel host runs: a save, a remove and a connection restart apply at once. */
  live?: boolean
  /** The host can ask a channel server to prove a message live. */
  proves_live?: boolean
  channel_types: string[]
  connections: BotChannelConnection[]
  /** `slack.transport`: over `relay` a Slack connection takes no token and needs a channel id. */
  slack_transport?: 'relay' | 'socket'
  /** The built-in Slack's saved owner id, for a new connection's owner field; empty when none. */
  saved_owner_id?: string
  /** The harness this Bot chats on when it cannot mount a connection's tools; empty when it can. */
  no_tools_harness?: string
  /** The harnesses it could switch to that can, when `no_tools_harness` is set. */
  reply_harnesses?: string[]
}

/** `PUT /api/members/{slug}/channels/{kind}`. A token left out keeps the stored one. */
export interface BotChannelSave {
  member: string
  create: boolean
  tokens: Record<string, string>
  /** Left out on an edit, the stored list is kept. */
  allow_senders?: string[]
  /** Ids the gateway appends to the stored list under its config lock. */
  add_senders?: string[]
  /** Ids the gateway takes out of the stored list under its config lock. */
  remove_senders?: string[]
  /** On an edit, the connection the dialog or row was read from: a save made after
   *  another tab replaced it (a new Bot ID) is refused, never applied to the new one. */
  entry?: string
  /** Empty is every conversation; left out keeps the stored list. */
  allow_conversations?: string[]
  /** The owner's own member id on the chat app; empty clears it, left out keeps it. */
  owner_id?: string
}

export interface MemberRosterRow {
  /** Crew name — the display identity and the agent the DM thread pins to. */
  name: string
  /** Stable path-safe slug deriving the member dir and the slot key. */
  slug: string
  /** The pinned DM thread's slot key ('' until first open / unbound). */
  slot_key: string
  /** O(1) liveness: the bound slot is mid-turn right now. */
  running: boolean
  /** Shared Crew: the people who have written in the DM thread, creator first,
   *  read from the live slot (`shared_crew.participants`). Absent on a relay
   *  teammate's roster, which masks the owner's thread. */
  participants?: PublicPrincipal[]
  /** How many people the gateway's capped `participants` list dropped. */
  participants_dropped?: number
  /** Epoch seconds of the DM transcript's last write; 0 = never talked. */
  last_active_ts?: number
  last_message?: string
  /** True when the DM thread's NEWEST event is a Stop press. The server skips
   *  the stop card's raw JSON from `last_message`, so the preview is the last
   *  conversational line — which reads as ongoing work on a thread the user has
   *  stopped. This locale-independent boolean lets the roster render a localized
   *  "Stopped" chip beside that preview; the word itself is never sent from the
   *  server, where the client's locale is unknown. Omitted (not `false`) when
   *  the newest event is not a stop, and absent again once a newer
   *  conversational row lands. */
  last_message_stopped?: boolean
  /** The Bot is paused from its Profile card: its thread is a paused root
   *  (the conductor mode pause record). Omitted (not `false`) otherwise. */
  paused?: boolean
  /** The agent file this bot runs on is gone (its package was uninstalled, or
   *  the file was deleted), so its chats and schedules fail until the file is
   *  back. The row is kept, because the bot still holds its memory and chats;
   *  the page marks it and offers Delete bot. Omitted (not `false`) otherwise. */
  agent_missing?: boolean
  kiro_agent?: string
  workspace?: string
  memory_store?: string
  memory_version?: number
  memory_owner?: string
  model?: string
  /** The crewmate's own effort pin; '' inherits. */
  reasoning_effort?: string
  /** What the sessions this crewmate opens through `session_create` run on
   *  when the call names no model: '' = the crewmate's own model, 'auto' = the
   *  backend default (a real pin here), else a listed model. */
  worker_model?: string
  /** Same for the reasoning effort; '' = the crewmate's own level. */
  worker_reasoning_effort?: string
  /** How many worker sessions this Bot may have open at once: 1-32, or 0 (the
   *  default) for no limit. Only the owner sets it; the session verbs refuse past it. */
  max_workers?: number
  /** The crewmate's "Auto-compact at", in percent; 0 inherits the global
   *  `session.autocompact_pct`. A thread's own override still wins. */
  autocompact_pct?: number
  /** Workers can conduct (default off): each worker this Bot's thread opens may
   *  split its task and open further workers of this Bot. Only the owner sets it,
   *  on the Profile tab or through `PUT /api/agents/{name}`. Absent on an older
   *  gateway: read it as off. */
  worker_conducts?: boolean
  /** Optional presentation label shown in place of `name`. `name` stays the
   *  identity every per-member route and binding is keyed on. */
  display_name?: string
  /** Crew origin, NORMALIZED by the server to exactly 'kirocrew' (created in
   *  the crew manager), 'builtin', or 'package' (agent-sync-installed; the
   *  legacy 'aim' spelling and any unknown value collapse to this). */
  source?: 'kirocrew' | 'builtin' | 'package' | string
  /** User's favourite mark; toggled via PUT /api/agents/{name}. A starred
   *  crewmate is also a row in the left dock. */
  starred?: boolean
  /** The starred crewmate's place in the left dock: 1 is the top, 0 is not
   *  placed yet (sorts last). Written by dragging a dock row. Absent on an
   *  older gateway. */
  star_order?: number
  /** Preview, off by default: whether a Dashboard-tab button may send its reply
   *  in one click. Absent on an older gateway, which has no such switch, or when
   *  the crewmate never opted in: read it as off. */
  dashboard_card_send?: boolean
  /** Whether the sessions this Bot's thread opens also show in the person's
   *  Sessions list while `dashboard.show_bot_sessions_in_list` is off (which lists
   *  every Bot's). Off by default; absent reads as off. */
  show_sessions_in_list?: boolean
  /** Whether the config saves a member id for this row; a legacy built-in binding has none. */
  has_member_id?: boolean
  /** The prompts the Bot's empty chat offers as buttons: up to four lines of at most
   *  120 characters, already checked by the gateway. Absent on an older gateway. */
  starters?: string[]
  /** The person created this crewmate (the Crewmates page's create, or an
   *  approved `crewmate.create` / `crewmate.import` card): `source` is
   *  `kirocrew` AND the record carries a member id. Never true for the reserved
   *  `default` member. Listed on the roster even with an empty chat. Absent on
   *  an older gateway. */
  dashboard_created?: boolean
  /** The reserved `default` row only: its DM thread holds a message the person
   *  sent (not a welcome, a scheduled run, an auto-nudge or a relayed
   *  `session_send`). The roster lists `default` only when this is true.
   *  Absent on every other row and on an older gateway. */
  has_user_dm_message?: boolean
  /** The Crewmates-page DM thread holds at least one message (a live slot's
   *  unflushed rows included). Listed on the roster unasked. Absent on an
   *  older gateway. */
  has_dm_message?: boolean
  /** Mate's row only: its once-only welcome marker is claimed (the welcome was
   *  sent or attempted). Absent on every other row, when the marker cannot be
   *  checked, and on an older gateway; the Crewmates page then treats Mate as
   *  already seen. */
  welcome_claimed?: boolean
  /** Mate's row only: a first welcome is owed (the gateway recorded one when
   *  it created Mate). Absent or false = never owed; the Crewmates page then
   *  treats Mate as already seen. */
  welcome_owed?: boolean
  /** The crewmate holds at least one goal (its goal record, `GET
   *  /api/members/{slug}/goals`). Absent on an older gateway. */
  has_goal?: boolean
  /** The crewmate's heartbeat is on: it wakes on its own schedule to move its
   *  goals forward, so it is on watch. Absent on an older gateway. */
  heartbeat_on?: boolean
  /** Baseline projections (roster/activity/wake/driving) at a known seq, fed
   *  to the per-member projection store so the page renders from pushed
   *  frames. Absent on an older gateway that predates the event log. */
  projections?: ProjectionsBlock
  [extra: string]: unknown
}

/** One entry of GET /api/members/{slug}/activity — a recorded engagement.
 *  `via` distinguishes a session the user opened with the member ('chat'),
 *  an orchestrator routing decision ('select_crew', intent, not a run), a
 *  delegated `spawn_run(crew=...)` run ('spawn') and a run an app's own runner
 *  made (that app's id). */
/** `GET /api/agents/resolved-model`: what a new session on a crew runs. The
 *  harness fields come only for the owner and only for a configured crew: the
 *  crewmate's pin is read here and nowhere else (`GET /api/agents` leaves it out). */
export interface AgentResolvedModel {
  model: string
  agent: string
  kiro_agent: string
  pinned: boolean
  /** `model` is the agent's own: its crew pin, its template setting or its template file's `model`. */
  agent_model?: boolean
  reasoning_effort: string
  effort_pinned: boolean
  /** The stored pin in the config spelling (`kiro`, `kas`, ...); `''` inherits. */
  acp_backend?: string
  /** What clearing the pin would run on (the install's member harness), same spelling. */
  inherited_harness?: string
  /** Where `inherited_harness` comes from: `legacy` (`agent.member_acp_backend`), `settings` (`agent.acp_backend`), `fallback` (KAS, because Crew bots cannot run on `settings_harness`), or `worker_spec` (KAS, because `settings_harness` cannot carry this Crew bot's worker tool limits, hooks, permissions or toolsSettings). */
  inherited_source?: 'legacy' | 'settings' | 'fallback' | 'worker_spec'
  /** Harnesses a pin to which runs the Bot on KAS (config spelling); its models are KAS's. */
  kas_pin_harnesses?: string[]
  /** Where a pin in `kas_pin_harnesses` runs (config spelling): `kas`, or the floor when policy denies KAS. */
  kas_pin_landing?: string
  /** `agent.acp_backend` in the config spelling, which a fallback names. */
  settings_harness?: string
  /** What the crewmate's chat runs on, same spelling; `''` when the pin cannot start. */
  harness?: string
  /** The model a crew with a `member_id` starts its DM on (`''` when the harness picks); absent otherwise. */
  harness_model?: string
  /** Why the pinned harness cannot start, when it cannot. */
  harness_error?: string
  /** The harnesses a crewmate may be pinned to here: selectable on this gateway
   *  and crewmate-capable (`crewmate_harness.crewmate_harnesses`). A save takes
   *  only these, so the picker offers exactly this list and never its own. */
  harnesses?: string[]
  /** The harnesses a crewmate's worker sessions can run on. */
  worker_harnesses?: string[]
  /** The harness whose own model list the editor offers, when it is not the configured one. */
  models_backend?: string
  /** The id that harness serves the pin as (`''` for none); absent until a session advertises. */
  pin_served_as?: string
  /** Whether a pair-id harness's build takes an effort pin; `null` until a live session answers. */
  effort_supported?: boolean | null
  /** The levels that build takes, when it answered. */
  effort_levels?: string[]
}

export interface MemberActivityEntry {
  /** Epoch seconds (UTC) the engagement was recorded. */
  ts: number
  via: 'chat' | 'select_crew' | 'spawn' | string
  project?: string
}

/** One team of crewmates (GET /api/teams). `members` are exact crew NAMES in
 *  the user's order; a crewmate is on at most one team, which the store
 *  enforces on every write. */
/** One key result: how the crewmate will know its goal is reached. */
export interface GoalKeyResult {
  id: string
  text: string
  /** A number ("27", "80%") or a word ("yes"). */
  target: string
  /** The crewmate's latest reading, free text (a number or a short note); '' until it first reads it. */
  current: string
  /** Epoch seconds of the latest reading; 0 when never read. */
  updated_at: number
  /** Every reading of the last 90 days, oldest first. */
  readings?: { value: string; at: number }[]
  /** The ids of the goals this milestone serves (none, one or several). */
  goal_ids: string[]
}

/** One of the crewmate's goals. `number` is its 1-based place in the list. */
export interface MemberGoal {
  id: string
  number: number
  text: string
  created_at: number | null
  updated_at: number | null
  updated_by: 'user' | 'crewmate' | null
}

/** The check-in switches and their shared timing. weekday: 0 = Sunday.
 *  The heartbeat runs every `interval` minutes (10, 30, 60, 120 or 240; 60 by default), not at `time`,
 *  and only in its active hours: whole hours from `active_from` (0-23) up to, not including,
 *  `active_to` (1-24); 0 and 24, the default, are the whole day. */
export interface GoalSchedules {
  time: string
  timezone: string
  daily: boolean
  weekly: boolean
  weekday: number
  monthly: boolean
  month_day: number
  heartbeat: boolean
  interval: number
  active_from: number
  active_to: number
}

/** A saved weekly report or monthly review (an artifact). */
export interface GoalReport {
  kind: 'weekly' | 'monthly'
  slug: string
  title: string
  at: number
}

/** What the Bot's work used, summed once per worker session from the metered
 *  charges. `partial` means the total is a lower bound. */
export type GoalSpend =
  | { status: 'reported'; credits: number; partial: boolean }
  | { status: 'not_reported'; partial: boolean }
  | { status: 'pending' }

/** GET /api/members/{slug}/goals: the crewmate's goal record. */
export interface MemberGoals {
  slug: string
  member: string
  /** The crewmate's goals, in list order (no cap on how many). */
  goals: MemberGoal[]
  key_results: GoalKeyResult[]
  schedules: GoalSchedules
  reports: GoalReport[]
  /** The key result the user removed last, restorable (with its readings) until the set changes again. */
  removed_key_result: { id: string; text: string; at: number } | null
  /** The goal the user removed last, restorable (with its milestone links). */
  removed_goal: { id: string; text: string; at: number } | null
  /** The goal a write added or changed (write answers only). */
  goal_id?: string
  /** Each control character, joiner or bidi control a goal or milestone save took out
   *  of the text as typed, by code point (`U+200D`; write answers only, absent when none). */
  dropped_characters?: string[]
  /** The credits the Bot's work used (GET only; a write answer omits it). `null`
   *  when the gateway could not read it, `pending` while it is read the first time. */
  spend?: GoalSpend | null
  limits: {
    goal_text_max_chars: number
    key_result_text_max_chars: number
    key_result_value_max_chars: number
    key_result_reading_max_chars: number
  }
}

/** The periods the Usage card offers, in days (1 is today). */
export type UsagePeriod = 1 | 7 | 30

/** What the Bot's chat and the sessions doing its tasks used over a period. A
 *  `null` figure was not reported by any harness that ran; `partial` means some
 *  worker sessions may be missing, so each figure is a lower bound. `last_used`
 *  is the newest counted row's time (UTC ISO), `null` when none counts. */
export type MemberUsage =
  | {
    status: 'reported'
    partial: boolean
    credits: number | null
    cost: number | null
    model_calls: number | null
    input_tokens: number | null
    output_tokens: number | null
    last_used: string | null
    /** What each model the counted rows name used, credit models first; `''` is a
     *  blank model, and a `null` figure is Not reported, as in the totals. */
    models: { model: string; credits: number | null; cost: number | null }[]
  }
  | { status: 'pending' }

/** GET /api/members/{slug}/usage: `usage` is `null` when there is nothing to show. */
export interface MemberUsageAnswer {
  slug: string
  member: string
  days: UsagePeriod
  usage: MemberUsage | null
}

export interface CrewTeam {
  id: string
  name: string
  members: string[]
}

/** Metadata half of GET /api/members/{slug}/panel. The document itself travels
 *  beside it as `html`, already composed server-side from the template. */
/** One field of a dashboard template manifest, as the gateway serves it.
 *
 * `source` is the whole point of the manifest reaching the browser: a `fold`
 * field is a number the gateway read out of the crew log, and an `agentic` one is
 * a value the crewmate asserted. The frame marks the second kind, because a
 * reader deciding whether to act on a number is entitled to know which it is.
 *
 * Mirrors `FieldSpec` in `src/kiro_crew/dashboard_templates/manifest.py`. */
export interface DashboardFieldSpec {
  type: 'number' | 'string' | 'boolean' | 'array' | 'object'
  source: { agentic: true } | { fold: string; path: string }
}

/** One refresh script of a Bot page, as the Dashboard tab's Refresh button shows it. */
export interface DashboardRefreshSource {
  type: string
  /** The label of the page field that shows this source, else its type. */
  label?: string
  /** Its job is off: a new or changed script waits for the owner to turn it on. */
  off?: boolean
  /** The id of its refresh job, for a link to that job in Schedule. */
  job?: string | null
  /** Its script file was edited after it was written, so every run is refused. */
  changed?: boolean
  /** It has no job in Schedule (deleted there): nothing runs it until the page is
   *  applied again. */
  missing?: boolean
  every_min: number
  /** False while the gateway has not built the page's records yet: no age is known,
   *  so none is shown (and never "no data yet"). Absent from an older gateway. */
  aged?: boolean
  /** When its data last landed (ISO), or null when it never has. */
  at: string | null
  stale_after: string | null
  failed_at: string | null
  last_error: string | null
}

export interface DashboardRefreshState {
  sources: DashboardRefreshSource[]
  /** Seconds until a press is accepted again; 0 when it is now. */
  wait_s: number
  /** False while a refresh has nowhere to record (the Crew Dashboard or the crew log
   *  is off): every run is skipped, never counted as a failure. */
  recording?: boolean
  /** True while the Bot is paused: its own schedule skips every run. */
  paused?: boolean
  /** The page's summaries, each with whether the owner turned it on, whether today's
   *  policy refuses it (then it does not run, whatever `on` says), and the sources and
   *  prompt the yes is to (scrubbed). Absent from an older gateway. */
  summaries?: { name: string; label: string; digest: string; on: boolean; refused?: boolean; from: string[]; prompt: string }[]
  /** The most model calls an hour the page's summaries make together once on. */
  summary_calls_an_hour?: number
  /** True when the list of turned-on summaries cannot be read: neither on nor off, so
   *  the bar shows its read error where the summaries go. */
  summaries_unreadable?: boolean
}

/** One dynamic-dashboard read, as both dashboard routes answer it.
 *
 *  Declared once because the two routes serve the SAME body out of the same handler
 *  module -- a crewmate's by slug, a root session's by slot -- so two spellings of it
 *  would be two things to keep in step, and a reader comparing them would have to work
 *  out whether a field missing from one is absent or merely unwritten. */
export interface DashboardRead {
  instance_version: number
  template: { id: string; version: number }
  html: string
  /** The live page with its values already filled in by the gateway (data island +
   *  bootstrap + page), absent when the fill failed or the state is not live. The frame
   *  prefers it; the raw `html` is the fallback. */
  rendered_html?: string
  manifest: DashboardManifest
  state: 'empty' | 'live' | 'stale' | 'error'
  /** Every field this page can ever be sent, off the package's own model. */
  fields?: string[]
  /** The `kind="dashboard"` package this response rendered, when the binding resolved
   *  to one. The tab carries it back on a refetch and drops any pushed frame belonging
   *  to a different package. Absent where no package is bound, which is every root
   *  session today: only a crewmate carries a binding. */
  dashboard?: string
  /** Set on a `preview` read: this body is the staged page, not the record. */
  preview?: boolean
  /** Set on a `preview` read: which staged page this is. Keep sends it back. */
  staged_ms?: number
  /** The crewmate's tab shows the SUGGESTIONS page instead of this read's page: the
   *  gateway's one decision (`dashboard_agentic.shows_suggestions`), which the
   *  crewmate's turn block is told too. Absent on every other read. */
  suggestions?: boolean
}

/** A dashboard template's manifest. Mirrors `TemplateManifest`. */
export interface DashboardManifest {
  id: string
  version: number
  title: string
  description: string
  source: 'builtin' | 'user' | 'shared'
  fields: Record<string, DashboardFieldSpec>
}

export function createAgentsEndpoints({ post, put, del, j, jfetch: fetch, jMembers, sessionKeyHeader: _sk }: ClientTransport) {
  const crew = {
    // Agents
    agentsInstalled: () => fetch('/api/agents/installed').then(j),
    // The Agent templates tab: roster with editability + references, create, delete.
    // Editing goes through `agentPatch` (description, prompt, tools, allowedTools,
    // model, skills); the server refuses the definition keys on a read-only spec
    // (409 template_read_only) and a delete on a referenced one (409
    // template_referenced, body.references lists what).
    agentTemplates: () => fetch('/api/agents/templates').then(j),
    agentTemplateCreate: (body: { name: string; description?: string; from?: string }) => post('/api/agents/templates', body).then(j),
    agentTemplateDelete: (name: string) => fetch('/api/agents/detail/' + encodeURIComponent(name), { method: 'DELETE' }).then(j),
    agentDetail: (name: string) => fetch('/api/agents/detail/' + encodeURIComponent(name)).then(j),
    agentPatch: (name: string, body: object) => fetch('/api/agents/detail/' + encodeURIComponent(name), { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(j),
    agentFork: (name: string, crew: string) => fetch('/api/agents/detail/' + encodeURIComponent(name) + '/fork', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ crew }) }).then(j),
    agentPublish: (name: string, crew: string, newName: string) => fetch('/api/agents/detail/' + encodeURIComponent(name) + '/publish', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ crew, name: newName }) }).then(j),
    // Rebind the crew to `name`'s origin AND delete the private copy in one atomic
    // server call, so a reset can no longer end half-done (rebound but copy kept, or
    // vice versa). May reject with origin_missing / stale_binding / not_a_private_copy
    // / ambiguous_template_name / rebind_failed.
    agentReset: (name: string, crew: string) => fetch('/api/agents/detail/' + encodeURIComponent(name) + '/reset', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ crew }) }).then(j),
    // Settings > Developer: mount one opt-in managed set (`kirocrew-dashboard`,
    // `kirocrew-debug`) on the default agent through the mount-only record. The body
    // names no entry and the request carries no card: the gateway builds the managed
    // launch line and records it under its own Settings card id
    // (`handlers/template_server_request.py`). Rejects 409 `already_added` when the
    // record already holds the server.
    defaultMcpSetAdd: (server: string) => fetch('/api/agents/detail/kirocrew/mcp-additions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ server, mount_only: true }) }).then(j) as Promise<{ sessions_reset?: number }>,
    // Its counterpart: delete the server's mount-only record on the default agent,
    // whichever card recorded it. Rejects 409 `not_found` when there is none.
    defaultMcpSetRemove: (server: string) => fetch('/api/agents/detail/kirocrew/mcp-additions/' + encodeURIComponent(server), { method: 'DELETE' }).then(j) as Promise<{ sessions_reset?: number }>,
    // Kiro Crew agents
    // sessionKey identifies the CHAT SLOT whose project scope applies. The
    // server resolves project-local agents through
    // active_project_dir(state, session_key); with no key it falls back to
    // "the single project shared by every slot" and fails closed when two
    // slots sit on different projects, so project-scoped agents silently
    // vanish from the picker. Surfaces with no slot context (Channels,
    // Schedule) pass nothing and keep the global-only view.
    kirocrewAgents: (sessionKey?: string) =>
      fetch('/api/agents', {
        headers: sessionKey ? { 'X-Session-Key': sessionKey } : { ..._sk },
      }).then(j),
    /** The model a new session on this Kiro Crew agent would run on. Empty
     *  `agent` resolves the configured default agent; `app` adds the owning
     *  app's own model setting. `kind` is the namespace a chat was stamped in
     *  (its `agent_kind`), so a template chat named like a Bot is answered for
     *  the template; omitted, a Bot's name resolves to the Bot. */
    agentResolvedModel: (agent: string, app?: string, kind?: ChatSlot['agent_kind']) =>
      fetch('/api/agents/resolved-model?agent=' + encodeURIComponent(agent)
        + (app ? '&app=' + encodeURIComponent(app) : '')
        + (kind ? '&kind=' + encodeURIComponent(kind) : '')).then(j) as Promise<AgentResolvedModel>,
    /** Execution choices for a chat: configured members AND installed shared
     *  templates, each row tagged with its `selection_kind`. Read-only -- unlike
     *  the sync route it enrols nothing and allocates no member memory, so
     *  every picker can call it without side effects. Same `X-Session-Key`
     *  scoping as `kirocrewAgents`: project templates come from THIS chat's
     *  project, never from another open pane's. With no chat to name,
     *  `projectPath` names the directory instead (the folder settings modal);
     *  the server honours it for the owner only. */
    agentCatalog: (sessionKey?: string, projectPath?: string) =>
      fetch('/api/agents/catalog' + (projectPath ? '?project_path=' + encodeURIComponent(projectPath) : ''), {
        headers: sessionKey ? { 'X-Session-Key': sessionKey } : { ..._sk },
      }).then(j) as Promise<{
        agents: KiroCrewAgent[]
        default_agent: string
        /** The harness this chat (no key: a new session) runs, config spelling. */
        session_backend?: string
        /** The harnesses that refuse a markdown-only agent. */
        markdown_refused_backends?: string[]
        /** The harnesses that load a markdown agent spec. */
        markdown_spec_backends?: string[]
        /** The conductor Crew Mode runs (`agent.crew_mode_agent`). */
        crew_mode_agent?: string
        /** Every conductor template; a normal chat's picker leaves these out. */
        conductor_agents?: string[]
        /** The owner's or a teammate's read of a chat only: that chat's agent, its kind and its
         *  project as its slot held them when these rows were listed ('' none). */
        session_source?: { agent?: string; agent_kind?: string; project?: string }
      }>,
    /** `extra` carries per-request headers (a guided create's `X-Guide-*`);
     *  it rides THIS request only, never the shared transport. */
    createKirocrewAgent: (body: object, extra?: Record<string, string>) =>
      (extra ? post('/api/agents', body, undefined, extra) : post('/api/agents', body)).then(j),
    // Crew Members page — roster of GLOBAL crews with DM-thread binding and the
    // cheap live-status fields the backend can answer without IO (richer live
    // detail rides the already-subscribed WS `slots` frames). A non-owner's 403
    // `owner_only` still throws but is not journaled (see `jMembers` in client.ts).
    // Read through the Crew API Owner route; `GET /api/members` serves the same body.
    // A relay teammate is not the owner, so the Owner route refuses them `owner_only`;
    // `/api/members` still serves them the narrowed roster, so that refusal falls back
    // to it. A non-owner dashboard user gets `owner_only` from both, as before.
    members: () =>
      fetch('/v1/crew/owner/bots')
        .then(async (r) => ((await isOwnerOnlyRefusal(r)) ? fetch('/api/members') : r))
        .then(jMembers) as Promise<{ members: MemberRosterRow[] }>,
    // Idempotent get-or-create of a member's pinned DM thread. Member slots are
    // born ONLY through this route (the generic slot-create endpoint refuses
    // mode="member"), so this is also the only place a member slot key comes from.
    memberThread: (slug: string) =>
      whileSessionLoads(() => post('/api/members/' + encodeURIComponent(slug) + '/thread').then(j)) as Promise<{ slot_key: string; slug: string; member: string }>,
    // A crewmate's once-only first greeting. The server decides: it starts one
    // turn only on the empty pinned thread of Mate or of a crewmate whose
    // create asked for it (`first_greeting`), at most once
    // ever, and answers every other case with the outcome that declined it.
    // `X-UI-Lang` is the language this tab renders: the greeting has no user
    // text to follow, so on a "follow the browser" install it is the only
    // language the server can write the welcome in.
    memberGreet: (slug: string) =>
      whileSessionLoads(() => post('/api/members/' + encodeURIComponent(slug) + '/greet', undefined, undefined, { 'X-UI-Lang': activeLocale() }).then(j)) as Promise<{ outcome: string }>,
    // Fresh start on a crewmate's pinned thread: stop any turn, then drop the
    // conversation so the next turn starts clean. Same slot key; the
    // transcript stays. `reset_at` is the server's time of the reset; `outcome`
    // is `queued` when the session was still busy and the clear waits for it.
    // `reset_persisted` is false when the clear landed but the fold boundary
    // failed to append to the member log -- the clear itself is never retried
    // for that fault, so the page's own in-session fold (set from `reset_at`
    // regardless) is what the user sees; only a reload loses it.
    memberFreshStart: (slug: string) =>
      whileSessionLoads(() => post('/api/members/' + encodeURIComponent(slug) + '/fresh-start').then(j)) as Promise<{ slot: string; reset_at: string; outcome: 'cleared' | 'queued'; reset_persisted: boolean }>,
    // Export one crewmate as a .crewmate file (owner-only). The preview and the
    // file come from one server-side plan, so the view lists what the file holds.
    memberExportPreview: (slug: string, member: string, choices?: CrewmateExportChoices) =>
      post('/api/members/' + encodeURIComponent(slug) + '/export', { member, ...choices, preview: true }).then(j) as Promise<CrewmateExportPreview>,
    // One tool-less turn that drafts the lessons skill from the crewmate's own
    // memory. The draft is only answered, never stored on the server.
    memberExportLessonsDraft: (slug: string, member: string) =>
      post('/api/members/' + encodeURIComponent(slug) + '/export/lessons-draft', { member }).then(j) as Promise<{ text: string }>,
    memberExportFile: async (slug: string, member: string, choices: CrewmateExportChoices) => {
      const r = await post('/api/members/' + encodeURIComponent(slug) + '/export', { member, ...choices })
      if (!r.ok) throw await toApiError(r)
      return r.blob()
    },
    // A Bot's held limits (owner or Shared Crew teammate): the limits its upgrade
    // move could not apply as written, which make it ask a person first.
    memberHeldLimits: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/held-limits?member=' + encodeURIComponent(member),
      ).then(j) as Promise<{ limits: MemberHeldLimit[]; kiro_cli: boolean }>,
    // Ends every one of them, only while they are still `limits` (else 409).
    memberHeldLimitsRelease: (slug: string, member: string, limits: MemberHeldLimit[]) =>
      post('/api/members/' + encodeURIComponent(slug) + '/held-limits/release', { member, limits }).then(j) as Promise<{ released: MemberHeldLimit[] }>,
    // A member's recent activity pointers (real recorded signal only: session
    // participations and routing decisions). `member` is the exact crew name —
    // slugs are lossy, so the backend filters the shared log by exact name.
    // Fetched on drawer open, never polled.
    memberActivity: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/activity?member=' + encodeURIComponent(member),
      ).then(j) as Promise<{
        slug: string
        member: string
        /** True when the display window is saturated — derived counters are floors. */
        capped: boolean
        entries: MemberActivityEntry[]
      }>,
    // The open member's folded projection views. The roster list carries only the
    // `roster` view each list row paints; the drawer paints activity, wake and
    // driving, and it is open for one member at a time, so it reads the whole block
    // here rather than making every row in the list carry three views nothing on it
    // reads. `member` is the exact crew name because the server checks it against
    // the log's own header (slugs are lossy, so two crews can share one).
    memberProjections: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/projections?member=' + encodeURIComponent(member),
      ).then(j) as Promise<ProjectionsBlock>,
    // The crewmate's dynamic dashboard INSTANCE: which template it copied, its own
    // edited page, the manifest that says where each field's value comes from, and
    // the instance's state. Served by the registry (contract v3 part 4/7) and read
    // here because the frame beside the chat is what renders it.
    //
    // `html` and `manifest` travel TOGETHER on purpose: the page binds fields by
    // name and the manifest is what says which of those names are the crewmate's
    // own writes rather than folded numbers. Two reads could pair a page with a
    // manifest from a different instance version, and the frame would then mark the
    // wrong cells as agentic -- which is the one thing this surface must not get
    // wrong, because it is the reader's only signal of how much to trust a number.
    // `member` is the exact crew name, as every member route takes it (slugs are lossy).
    // `locale` is the UI language the page should render its own words in; the
    // gateway checks it against the shipped catalogs and falls back to English.
    // `preview` reads the STAGED page instead of the live record -- the page an agent
    // offered and nobody has applied. Same route, same owner gate; nothing staged
    // answers 404 `no_preview`.
    memberDashboard: (slug: string, member: string, locale = '', preview = false) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/dashboard?member=' + encodeURIComponent(member)
          + (locale ? '&locale=' + encodeURIComponent(locale) : '')
          + (preview ? '&preview=1' : ''),
      ).then(j) as Promise<DashboardRead | null>,
    // The person's Keep: install exactly the staged page the preview read named by
    // `staged_ms`. Owner-only, refused to an agent's internal-secret caller, 409
    // `preview_changed` when another page was staged since.
    memberDashboardPreviewApply: (slug: string, member: string, stagedMs: number) =>
      post('/api/members/' + encodeURIComponent(slug) + '/dashboard/preview/apply?member=' + encodeURIComponent(member), { staged_ms: stagedMs })
        .then(j) as Promise<{ ok: boolean; instance_version: number; template_id: string; refresh?: { error?: string } }>,
    // The person's Discard: drop the staged page the preview read named. Same gates
    // as Keep; 409 `preview_changed` when another page was staged since, ok when
    // nothing is staged any more.
    memberDashboardPreviewDiscard: (slug: string, member: string, stagedMs: number) =>
      post('/api/members/' + encodeURIComponent(slug) + '/dashboard/preview/discard?member=' + encodeURIComponent(member), { staged_ms: stagedMs })
        .then(j) as Promise<{ ok: boolean }>,
    // A ROOT session's own dynamic dashboard, the same body as `memberDashboard`.
    // Keyed by the slot: the gateway reads every field from that session's own work
    // ledger and crew log, and answers 404 `not_root_session` for a dispatched or
    // adopted one.
    sessionDashboard: (slot: string, locale = '', preview = false, signal?: AbortSignal) => {
      const p = new URLSearchParams()
      if (locale) p.set('locale', locale)
      if (preview) p.set('preview', '1')
      const query = p.toString()
      return fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/dashboard' + (query ? '?' + query : ''), signal ? { signal } : undefined).then(j) as Promise<DashboardRead | null>
    },
    /** The whole read, after the page refused a patch it could not place in order.
     *
     *  The host's half of the frame's gap rule. A page applies patches in sequence
     *  and asks for this when one skips a version -- applying it anyway would show
     *  one field from after a change and the rest from before it, with nothing on the
     *  page saying so. 409 `no_live_page` when nothing is armed; the remedy is to
     *  re-read the dashboard, which arms one. */
    memberDashboardRefetch: (slug: string, member: string, dashboard: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/dashboard/refetch?member='
          + encodeURIComponent(member) + '&dashboard=' + encodeURIComponent(dashboard),
        { method: 'POST' },
      ).then(j) as Promise<{ dashboard?: string; read: { [key: string]: unknown } } | null>,
    /** The Refresh button's state: each refresh script of the page in force, with
     *  when its data last landed, and `wait_s` until a press is accepted again.
     *  `null` from an older gateway, which has no such route (its 404 carries no JSON
     *  body); a coded 404 such as `member_not_found` is still an error. */
    memberDashboardRefreshState: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/dashboard/refresh?member=' + encodeURIComponent(member),
      ).then(r => (r.status === 404 && !(r.headers.get('content-type') ?? '').includes('application/json') ? null : j(r))) as Promise<DashboardRefreshState | null>,
    /** The person's Refresh press: run the page's refresh scripts now, no model turn.
     *  429 `refresh_too_soon` inside 30 s of the last press. */
    memberDashboardRefresh: (slug: string, member: string) =>
      post('/api/members/' + encodeURIComponent(slug) + '/dashboard/refresh?member=' + encodeURIComponent(member), {})
        .then(j) as Promise<DashboardRefreshState & { started: number }>,
    /** The owner's yes to one of the page's summaries (or, with `on` false, its withdrawal), as the page in force defines it. */
    // The digest alone names the summary: its name is shown scrubbed.
    memberDashboardSummaryOn: (slug: string, member: string, digest: string, on = true) =>
      post('/api/members/' + encodeURIComponent(slug) + '/dashboard/summaries/on?member=' + encodeURIComponent(member), { digest, on })
        .then(j) as Promise<{ ok: boolean }>,
    // The crewmate's self-maintained briefing markdown. Read-only from the UI
    // (no editor: the file is agent-written and edited where the crewmate keeps
    // it). `member` is the exact crew name (slugs are lossy).
    memberBriefing: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/briefing?member=' + encodeURIComponent(member),
      ).then(j) as Promise<{
        slug: string
        member: string
        /** Whether the platform can read the file safely (false on Windows). */
        supported: boolean
        /** Markdown content, or empty string when the crewmate has not written notes yet. */
        text: string
        /** Last-modified timestamp, or null when no notes file exists yet. */
        updated_ts: number | null
        /** The text above was redacted on the way out (a secret-like string
         *  replaced by its placeholder); the panel says so above the notes. */
        redacted: boolean
        /** The file ran past the briefing cap, so the text above ends in the
         *  truncation marker instead of the tail; the panel says so above the
         *  notes. */
        /** SYSTEM-owned, beside the agent's notes: what the crewmate is told about
         *  its Dashboard page -- the pointer line its prompt carries, each field it
         *  writes with what it means / when / how (and a helper script path where the
         *  data lives outside the crew log), and the helper names -- or null when it
         *  has no page. Absent from an older gateway. */
        upkeep?: {
          pointer: string
          fields: { field: string; means: string; when: string; how: string; helper?: string }[]
          scripts: string[]
        } | null
        truncated: boolean
      }>,
    // A Bot's own Soul (the editor's Soul section). Owner-only read and write;
    // `member` is the exact Bot name (slugs are lossy). An empty `soul` clears it.
    memberSoul: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/soul?member=' + encodeURIComponent(member),
      ).then(j) as Promise<{ soul: string; voice: boolean; max_chars: number }>,
    saveMemberSoul: (slug: string, member: string, soul: string, voice: boolean) =>
      put('/api/members/' + encodeURIComponent(slug) + '/soul', { member, soul, voice }).then(j) as Promise<{ ok: boolean }>,
    // A Bot's channel connections (Profile card > Channels, behind the
    // slack_v2 preview, which needs mcp_events). Owner only; writes from the gateway's own machine
    // only. A read never carries a token, only whether one is stored.
    botChannels: (slug: string, member: string) =>
      fetch(
        '/api/members/' + encodeURIComponent(slug) + '/channels?member=' + encodeURIComponent(member),
      ).then(j) as Promise<BotChannelsRead>,
    saveBotChannel: (slug: string, kind: string, body: BotChannelSave) =>
      put('/api/members/' + encodeURIComponent(slug) + '/channels/' + encodeURIComponent(kind), body).then(j) as Promise<BotChannelsRead>,
    // *entry* is the connection the dialog was opened on: a remove made after another
    // tab replaced it is refused instead of removing the new one.
    removeBotChannel: (slug: string, kind: string, member: string, entry = '') =>
      del('/api/members/' + encodeURIComponent(slug) + '/channels/' + encodeURIComponent(kind) + '?member=' + encodeURIComponent(member) + (entry ? '&entry=' + encodeURIComponent(entry) : '')).then(j) as Promise<BotChannelsRead>,
    // Restarts one connection's server from its saved entry; no other server restarts.
    restartBotChannel: (slug: string, member: string, server: string) =>
      post('/api/members/' + encodeURIComponent(slug) + '/channels/restart', { member, server }).then(j) as Promise<BotChannelsRead>,
    // A crewmate's goals (the Goals tab). Every write is an owner action and
    // answers the whole record; `member` is the exact crew name (slugs are lossy).
    // With the Crew API data preview on, the record and its goal and key-result writes
    // go to the Crew API Owner routes, which serve the same handlers under
    // `/v1/crew/owner/bots/{slug}/goals`, so the bodies are the same. A Shared Crew
    // teammate is not the owner, so an Owner route refuses them `owner_only` (before
    // anything is written) and the call goes to the `/api` route. Off: `/api` only.
    memberGoals: (() => {
      const base = (slug: string) => '/api/members/' + encodeURIComponent(slug) + '/goals'
      const owner = (slug: string) => '/v1/crew/owner/bots/' + encodeURIComponent(slug) + '/goals'
      const q = (member: string) => '?member=' + encodeURIComponent(member)
      /** `call` on the Owner route while the preview is on, else (or on `owner_only`) on `/api`. */
      const via = (slug: string, call: (root: string) => Promise<Response>) => {
        if (!readPreviewFlag(PREVIEW_CREW_API_DATA)) return call(base(slug)).then(j) as Promise<MemberGoals>
        return call(owner(slug))
          .then(async (r) => ((await isOwnerOnlyRefusal(r)) ? call(base(slug)) : r))
          .then(j) as Promise<MemberGoals>
      }
      return {
        get: (slug: string, member: string) => via(slug, (root) => fetch(root + q(member))),
        /** Add a goal (no goal_id) or replace goal `goalId`'s text, `expected` being the text it replaces. */
        setGoal: (slug: string, member: string, text: string, goalId?: string, expected?: string) =>
          via(slug, (root) => put(root + '/long-term', goalId ? { member, long_term: text, goal_id: goalId, expected } : { member, long_term: text })),
        removeGoal: (slug: string, member: string, id: string) =>
          via(slug, (root) => del(root + '/items/' + encodeURIComponent(id) + q(member))),
        restoreGoal: (slug: string, member: string, id: string) =>
          via(slug, (root) => post(root + '/items/' + encodeURIComponent(id) + '/restore', { member })),
        setKeyResults: (slug: string, member: string, items: { id?: string; text: string; target: string; current?: string; goal_ids?: string[] }[], expected?: { text: string; target: string }[]) =>
          via(slug, (root) => put(root + '/key-results', { member, items, expected })),
        removeKeyResult: (slug: string, member: string, id: string) =>
          via(slug, (root) => del(root + '/key-results/' + encodeURIComponent(id) + q(member))),
        restoreKeyResult: (slug: string, member: string, id: string) =>
          via(slug, (root) => post(root + '/key-results/' + encodeURIComponent(id) + '/restore', { member })),
        setSchedules: (slug: string, member: string, changes: Partial<GoalSchedules>) =>
          put(base(slug) + '/schedules', { member, ...changes }).then(j) as Promise<MemberGoals>,
        /** The Usage section's period sums (a read beside the goals GET, not under it). */
        usage: (slug: string, member: string, days: UsagePeriod) =>
          fetch('/api/members/' + encodeURIComponent(slug) + '/usage' + q(member) + '&days=' + days).then(j) as Promise<MemberUsageAnswer>,
      }
    })(),
    // A Bot's recommendations (the profile's Recommendations tab), behind the
    // bot_recommendations preview. `answer` is the owner's: Accept only records it,
    // and the tab then sends the prompt through the Bot chat's ordinary send path.
    memberRecommendations: {
      get: (slug: string, member: string) =>
        fetch('/api/members/' + encodeURIComponent(slug) + '/recommendations?member=' + encodeURIComponent(member)).then(j) as Promise<MemberRecommendations>,
      answer: (slug: string, member: string, id: string, body: RecommendationAnswer) =>
        post('/api/members/' + encodeURIComponent(slug) + '/recommendations/' + encodeURIComponent(id), { member, ...body }).then(j) as Promise<{ ok: boolean; record: MemberRecommendation }>,
    },
    // Crewmate teams: a name plus an ordered member list, stored by the gateway
    // in the data home's crew-teams directory. Dashboard-only like the members routes; the three
    // writes are owner actions. `remove` rather than `delete`: a reserved word
    // reads badly as a method name at every call site.
    teams: {
      list: () => fetch('/api/teams').then(j) as Promise<{ teams: CrewTeam[] }>,
      create: (body: { name: string; members: string[] }) =>
        post('/api/teams', body).then(j) as Promise<{ team: CrewTeam }>,
      update: (id: string, body: { name?: string; add?: string[]; remove?: string[] }) =>
        put('/api/teams/' + encodeURIComponent(id), body).then(j) as Promise<{ team: CrewTeam }>,
      remove: (id: string) => del('/api/teams/' + encodeURIComponent(id)).then(j) as Promise<{ ok: boolean }>,
    },
    updateKirocrewAgent: (name: string, body: object) => {
      // Names with characters that need URL encoding (e.g. spaces → %20) are
      // sent via the body-form route PUT /api/agents so a path-normalising
      // proxy cannot decode the path segment to an HTTP delimiter and return 502.
      // Same predicate as the server's `agent_record_write`.
      const send = () => needsProxySafePath(name)
        ? put('/api/agents', { ...body, name })
        : put('/api/agents/' + encodeURIComponent(name), body)
      const { approval_mode: mode } = body as { approval_mode?: unknown }
      return (mode === undefined ? send() : askedOnce(send)).then(j)
    },
    deleteKirocrewAgent: (name: string) => del(agentPath(name)).then(j),
    /** Stage a crew's picture on the server (a `.pending` file only — the
     *  config PUT with `avatar: {kind:'image'}` is what promotes it live,
     *  keeping the editor's Apply→Save two-step a real commit point). */
    /**
     * The crew appearance library — the packs a crew can wear.
     *
     * Owner-gated, same-origin cookie auth.
     */
    appearances: {
      list: () => fetch('/api/appearances').then(j) as Promise<{ packs?: unknown }>,
      /**
       * One pack. Read it through `hooks/usePackDetail` (a React Query entry,
       * `staleTime: Infinity`) rather than directly, so a grid or roster shares one
       * read per pack per session however many avatars wear it.
       *
       * A renderer needs it because the FORMAT lives per slot — the player has to
       * be chosen before any bytes are requested, which the per-slot route
       * (`packSlotUrl`) cannot answer. `meta: true` (`?meta=1`) answers exactly
       * that, without any file's bytes: each slot's format, the sprite geometry
       * and the cue presence. Without it the route inlines every file in the pack,
       * which only a Lottie slot reads — its document is parsed in the page.
       */
      detail: (id: string, opts?: { meta?: boolean }) =>
        fetch('/api/appearances/' + encodeURIComponent(id) + (opts?.meta ? '?meta=1' : ''))
          .then(j) as Promise<unknown>,
      /** Install an exported pack. The JSON envelope, not multipart: the bundle is
       *  already parsed client-side to reject an obviously wrong pick, so posting
       *  it back as a file would only re-serialize what we hold. */
      importBundle: (bundle: unknown) =>
        post('/api/appearances/import', { bundle }).then(j) as Promise<{
          ok?: boolean
          id?: string
          error?: string
        }>,
      /** Delete a custom pack. Rejects 409 while a crew wears it, and the rejection
       *  body names those crews — `force` is deliberately NOT exposed. */
      remove: (id: string) =>
        del('/api/appearances/' + encodeURIComponent(id)).then(j) as Promise<{
          ok?: boolean
          id?: string
        }>,
    },
    uploadCrewAvatar: (name: string, file: Blob) => {
      const form = new FormData()
      form.append('file', file, 'avatar.png')
      return fetch(agentPath(name, '/avatar'), {
        method: 'POST',
        body: form,
      }).then(j) as Promise<{ ok?: boolean; staged?: boolean; token?: string; error?: string }>
    },
  }

  return { crew }
}
