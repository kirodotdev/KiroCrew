import { ClipboardList, Anchor, Heart, Bot, Lock, GitBranch, Bell, Clock, BookOpen, Terminal, ArrowUpCircle } from 'lucide-react'
import type { ReactNode } from 'react'

import { i18nT } from '../../i18n/t'
import type { Notification } from '../../types'
// Aliased: this module exports its own `fmtTime`/`fmtFull` wrappers that add the
// unknown-date fallback on top of these.
import { fmtTime as fmtClockTime, fmtDateTime, fmtDateFields, fmtRelative as fmtRelativeLocalized } from '../../i18n/format'

/**
 * Shared notification metadata + helpers, so the full page and the topbar bell
 * popover render notifications through the exact same code (one source of truth
 * for kinds, formatting, and date grouping).
 *
 * There is deliberately NO per-kind filter here. The feed used to carry a row of
 * nine toggle chips plus a persisted selection, which cost real complexity for
 * no reach: the list is short, free-text search already narrows it, and the
 * page's stat cards already break down volume by kind. Worse, the selection was
 * stored as an explicit list while the feed treated "every known kind selected"
 * as the special include-unknown-kinds state, so ADDING a kind silently turned a
 * stored full set into a partial one and hid the new kind for every existing
 * install. Removing the filter makes that failure mode impossible by
 * construction rather than managing it with a storage migration.
 */

export function parseTs(ts: string | number): Date {
  // A numeric epoch (number, or an all-digits string) can arrive in any unit —
  // seconds, milliseconds, microseconds, or nanoseconds — depending on the
  // producer. Detect the unit by magnitude and normalize to milliseconds.
  //
  // Detecting the unit up front (rather than `new Date(ts)` with a
  // `new Date(parseFloat(ts) * 1000)` fallback) is required because a
  // millisecond epoch passed as a string is Invalid Date in V8, so the fallback
  // would treat it as seconds and render the year as ~58527. It also handles the
  // microsecond-as-number case.
  const num =
    typeof ts === 'number'
      ? ts
      : /^\s*\d+(\.\d+)?\s*$/.test(ts)
        ? parseFloat(ts)
        : NaN
  let d: Date
  if (!isNaN(num)) {
    let ms: number
    if (num >= 1e17) ms = num / 1e6 // nanoseconds → ms
    else if (num >= 1e14) ms = num / 1e3 // microseconds → ms
    else if (num >= 1e11) ms = num // milliseconds (already)
    else ms = num * 1e3 // seconds → ms
    d = new Date(ms)
  } else {
    d = new Date(ts) // ISO 8601 / RFC date string
  }
  if (isNaN(d.getTime()) || d.getTime() < Date.UTC(2020, 0, 1)) return new Date(NaN)
  return d
}

export function dateGroup(d: Date): string {
  const now = new Date()
  // Civil-day count: a local day is 23h or 25h across a DST change, so subtracting 86400000 ms drifts an hour.
  const dayOf = (x: Date) => Math.floor(Date.UTC(x.getFullYear(), x.getMonth(), x.getDate()) / 86_400_000)
  const daysAgo = dayOf(now) - dayOf(d)
  if (daysAgo <= 0) return i18nT('components.notifications.notifMeta.today')
  if (daysAgo === 1) return i18nT('components.notifications.notifMeta.yesterday')
  if (daysAgo <= 6) return i18nT('components.notifications.notifMeta.this_week')
  return fmtDateFields(d, { year: 'numeric', month: 'short' })
}

/** Per-kind badge treatment. `label` is a getter, not a plain string: resolving
 *  it at module load would freeze every badge to the boot language and leave it
 *  stale after a language switch.
 *
 *  Three keys read fuller than their kind — `kind_cron_job`, `kind_webhook` and
 *  `kind_task_runner` back `cron`/`hook`/`task` — because a badge stands alone
 *  as a noun ('Cron Job', not 'Cron'). Don't rename them to match the kind for
 *  symmetry: these are the only labels these kinds have. */
export const KIND_META: Record<string, { icon: ReactNode; color: string; label: string; borderColor: string }> = {
  cron:       { icon: <Clock className="lucide-inline" />, color: 'bg-accent/15 text-accent',  get label() { return i18nT('components.notifications.notifMeta.kind_cron_job') },     borderColor: 'border-l-accent' },
  hook:       { icon: <Anchor className="lucide-inline" />, color: 'bg-info/15 text-info-text',      get label() { return i18nT('components.notifications.notifMeta.kind_webhook') },      borderColor: 'border-l-info' },
  heartbeat:  { icon: <Heart className="lucide-inline" />, color: 'bg-ok/15 text-ok-text',          get label() { return i18nT('components.notifications.notifMeta.kind_heartbeat') },    borderColor: 'border-l-ok' },
  agent:      { icon: <Bot className="lucide-inline" />, color: 'bg-info/15 text-info-text',      get label() { return i18nT('components.notifications.notifMeta.kind_agent') },        borderColor: 'border-l-info' },
  approval:   { icon: <Lock className="lucide-inline" />, color: 'bg-warn/15 text-warn-text',      get label() { return i18nT('components.notifications.notifMeta.kind_approval') },     borderColor: 'border-l-warn' },
  subagent:   { icon: <GitBranch className="lucide-inline" />, color: 'bg-accent/15 text-accent',  get label() { return i18nT('components.notifications.notifMeta.kind_subagent') },     borderColor: 'border-l-accent' },
  taskrunner: { icon: <ClipboardList className="lucide-inline" />, color: 'bg-accent/15 text-accent',  get label() { return i18nT('components.notifications.notifMeta.kind_task_runner') }, borderColor: 'border-l-accent' },
  skills:     { icon: <BookOpen className="lucide-inline" />, color: 'bg-warn/15 text-warn-text',      get label() { return i18nT('components.notifications.notifMeta.kind_skills') },       borderColor: 'border-l-warn' },
  terminal:   { icon: <Terminal className="lucide-inline" />, color: 'bg-warn/15 text-warn-text',      get label() { return i18nT('components.notifications.notifMeta.kind_terminal') },     borderColor: 'border-l-warn' },
  // Both the gateway's own "a new Kiro Crew is out" notices and an installed
  // app's "a new version is published" ones carry this kind, so the label is
  // the generic noun rather than either source's wording. Informational tint:
  // nothing is blocked and whatever is running keeps working on the version it
  // has.
  update:     { icon: <ArrowUpCircle className="lucide-inline" />, color: 'bg-info/15 text-info-text',      get label() { return i18nT('components.notifications.notifMeta.kind_update') },       borderColor: 'border-l-info' },
}
export const DEFAULT_META = { icon: <Bell className="lucide-inline" />, color: 'bg-bg-hover text-muted', get label() { return i18nT('components.notifications.notifMeta.kind_notification') }, borderColor: 'border-l-muted' }

/** RFC Phase 3 priority tiers -- visual treatment per level (mockup 3):
 *  critical pops with a danger edge + marker, passive dims, default is
 *  unchanged. Silenced (muted channel) is handled separately as a
 *  dashed-border ghost behind the "Show muted" filter. */
export const PRIORITIES = ['critical', 'default', 'passive'] as const
export type Priority = (typeof PRIORITIES)[number]

export function notePriority(n: { priority?: string }): Priority {
  return n.priority === 'critical' || n.priority === 'passive' ? n.priority : 'default'
}

/** Catalog copy for the notes the gateway writes itself, by the `i18n.id` it
 *  stamps on them, so the bell reads in the dashboard's language. The note keeps
 *  its English `title`/`body` for every reader with no catalog, and an id these
 *  maps do not hold falls back to them. */
const SYSTEM_NOTE_TITLE_KEY = {
  bot_limits_held: 'components.notifications.systemNote.bot_limits_held_title',
  bot_turn_limit_paused: 'components.notifications.systemNote.bot_turn_limit_paused_title',
  turn_limit: 'components.notifications.systemNote.turn_limit_title',
  default_model_applied: 'components.notifications.systemNote.default_model_applied_title',
  default_model_failed: 'components.notifications.systemNote.default_model_failed_title',
  chat_stopped_signed_out: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_error: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_connection_dropped: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_agent_restarting: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_unrecovered: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_busy: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_refused: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_stalled: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_time_limit: 'components.notifications.systemNote.chat_stopped_title',
  chat_stopped_step_limit: 'components.notifications.systemNote.chat_stopped_title',
  folder_agent_label: 'components.notifications.systemNote.folder_agent_label_title',
  folder_agent_key: 'components.notifications.systemNote.folder_agent_key_title',
  repeated_failures: 'components.notifications.systemNote.repeated_failures_title',
  low_battery: 'components.notifications.systemNote.low_battery_title',
  cron_script_offer_same: 'components.notifications.systemNote.cron_script_offer_title',
  cron_script_offer_same_bot: 'components.notifications.systemNote.cron_script_offer_title',
  cron_script_offer_noop: 'components.notifications.systemNote.cron_script_offer_title',
  cron_script_offer_noop_bot: 'components.notifications.systemNote.cron_script_offer_title',
  mcp_share_paused: 'components.notifications.systemNote.mcp_share_paused_title',
  app_permissions_waiting: 'components.notifications.systemNote.app_permissions_waiting_title',
  moved_to_history_startup: 'components.notifications.systemNote.moved_to_history_title',
  moved_to_history_idle: 'components.notifications.systemNote.moved_to_history_title',
  relay_crew_added: 'components.notifications.systemNote.relay_crew_added_title',
  relay_crews_available: 'components.notifications.systemNote.relay_crews_available_title',
  crew_mode_chats_not_moved: 'components.notifications.systemNote.crew_mode_chats_not_moved_title',
  crew_mode_agent_unusable: 'components.notifications.systemNote.crew_mode_agent_unusable_title',
  heartbeat_result: 'components.notifications.systemNote.heartbeat_result_title',
  knowledge_reset: 'components.notifications.systemNote.knowledge_reset_title',
  skill_set_aside: 'components.notifications.systemNote.skill_set_aside_title',
  kas_telemetry_unconfirmed: 'components.notifications.systemNote.kas_telemetry_unconfirmed_title',
  bots_follow_settings_harness: 'components.notifications.systemNote.bots_follow_settings_harness_title',
  unattended_tasks_on_kas: 'components.notifications.systemNote.unattended_tasks_on_kas_title',
  terminal_exited_code: 'components.notifications.systemNote.terminal_exited_title',
  terminal_exited_signal: 'components.notifications.systemNote.terminal_exited_title',
  terminal_exited_signal_number: 'components.notifications.systemNote.terminal_exited_title',
  trust_kept_after_restart: 'components.notifications.systemNote.trust_kept_after_restart_title',
  reads_kept_after_restart: 'components.notifications.systemNote.reads_kept_after_restart_title',
  trust_turned_off_by_restart: 'components.notifications.systemNote.trust_turned_off_by_restart_title',
  reads_turned_off_by_restart: 'components.notifications.systemNote.reads_turned_off_by_restart_title',
  trust_turned_off_in_chats: 'components.notifications.systemNote.trust_turned_off_by_restart_title',
  reads_turned_off_in_chats: 'components.notifications.systemNote.reads_turned_off_by_restart_title',
  auto_approve_kept_until_stop: 'components.notifications.systemNote.auto_approve_kept_title',
  auto_approve_kept_timed: 'components.notifications.systemNote.auto_approve_kept_title',
  auto_approve_dropped_hours: 'components.notifications.systemNote.auto_approve_dropped_title',
  auto_approve_dropped_minutes: 'components.notifications.systemNote.auto_approve_dropped_title',
  auto_approve_expired_unattended: 'components.notifications.systemNote.auto_approve_expired_unattended_title',
  auto_approve_expired_unattended_policy: 'components.notifications.systemNote.auto_approve_expired_unattended_title',
  resource_wake_budget_paused: 'components.notifications.systemNote.resource_wake_budget_paused_title',
  overnight_update_not_installed: 'components.notifications.systemNote.overnight_update_not_installed_title',
  slack_reply_not_delivered: 'components.notifications.systemNote.slack_reply_not_delivered_title',
  slack_approval_not_posted: 'components.notifications.systemNote.slack_approval_not_posted_title',
  slack_thread_not_tidied: 'components.notifications.systemNote.slack_thread_not_tidied_title',
  slack_undelivered_text_named: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_text_dm: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_text_channel: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_voice_memo_named: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_voice_memo_dm: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_voice_memo_channel: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_attachment_named: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_attachment_dm: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_attachment_channel: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_message_named: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_message_dm: 'components.notifications.systemNote.slack_undelivered_title',
  slack_undelivered_message_channel: 'components.notifications.systemNote.slack_undelivered_title',
  cron_deny_refused_offer: 'components.notifications.systemNote.cron_deny_refused_title',
  cron_deny_refused: 'components.notifications.systemNote.cron_deny_refused_title',
  bots_missing: 'components.notifications.systemNote.bots_missing_title',
  bots_loss_stopped: 'components.notifications.systemNote.bots_loss_stopped_title',
  stores_loss_stopped: 'components.notifications.systemNote.stores_loss_stopped_title',
  sandbox_off: 'components.notifications.systemNote.sandbox_off_title',
  wake_waits: 'components.notifications.systemNote.wake_waits_title',
  wake_waits_named: 'components.notifications.systemNote.wake_waits_named_title',
  wake_waits_event: 'components.notifications.systemNote.wake_waits_title',
  wake_waits_named_event: 'components.notifications.systemNote.wake_waits_named_title',
  wake_chat_deleted: 'components.notifications.systemNote.wake_chat_deleted_title',
  wake_bot_deleted: 'components.notifications.systemNote.wake_bot_deleted_title',
} as const
type SystemNoteId = keyof typeof SYSTEM_NOTE_TITLE_KEY
/** A heartbeat note's body is the user's task and the agent's result, so only
 *  its title is copy and its body shows as stored. */
const SYSTEM_NOTE_BODY_KEY: Record<Exclude<SystemNoteId, 'heartbeat_result'>, string> = {
  bot_limits_held: 'components.notifications.systemNote.bot_limits_held_body',
  bot_turn_limit_paused: 'components.notifications.systemNote.bot_turn_limit_paused_body',
  turn_limit: 'components.notifications.systemNote.turn_limit_body',
  default_model_applied: 'components.notifications.systemNote.default_model_applied_body',
  default_model_failed: 'components.notifications.systemNote.default_model_failed_body',
  chat_stopped_signed_out: 'components.notifications.systemNote.chat_stopped_signed_out_body',
  chat_stopped_error: 'components.notifications.systemNote.chat_stopped_error_body',
  chat_stopped_connection_dropped: 'components.notifications.systemNote.chat_stopped_connection_dropped_body',
  chat_stopped_agent_restarting: 'components.notifications.systemNote.chat_stopped_agent_restarting_body',
  chat_stopped_unrecovered: 'components.notifications.systemNote.chat_stopped_unrecovered_body',
  chat_stopped_busy: 'components.notifications.systemNote.chat_stopped_busy_body',
  chat_stopped_refused: 'components.notifications.systemNote.chat_stopped_refused_body',
  chat_stopped_stalled: 'components.notifications.systemNote.chat_stopped_stalled_body',
  chat_stopped_time_limit: 'components.notifications.systemNote.chat_stopped_time_limit_body',
  chat_stopped_step_limit: 'components.notifications.systemNote.chat_stopped_step_limit_body',
  folder_agent_label: 'components.notifications.systemNote.folder_agent_label_body',
  folder_agent_key: 'components.notifications.systemNote.folder_agent_key_body',
  repeated_failures: 'components.notifications.systemNote.repeated_failures_body',
  low_battery: 'components.notifications.systemNote.low_battery_body',
  cron_script_offer_same: 'components.notifications.systemNote.cron_script_offer_same_body',
  cron_script_offer_same_bot: 'components.notifications.systemNote.cron_script_offer_same_bot_body',
  cron_script_offer_noop: 'components.notifications.systemNote.cron_script_offer_noop_body',
  cron_script_offer_noop_bot: 'components.notifications.systemNote.cron_script_offer_noop_bot_body',
  mcp_share_paused: 'components.notifications.systemNote.mcp_share_paused_body',
  app_permissions_waiting: 'components.notifications.systemNote.app_permissions_waiting_body',
  moved_to_history_startup: 'components.notifications.systemNote.moved_to_history_startup_body',
  moved_to_history_idle: 'components.notifications.systemNote.moved_to_history_idle_body',
  relay_crew_added: 'components.notifications.systemNote.relay_crew_added_body',
  relay_crews_available: 'components.notifications.systemNote.relay_crews_available_body',
  crew_mode_chats_not_moved: 'components.notifications.systemNote.crew_mode_chats_not_moved_body',
  crew_mode_agent_unusable: 'components.notifications.systemNote.crew_mode_agent_unusable_body',
  knowledge_reset: 'components.notifications.systemNote.knowledge_reset_body',
  skill_set_aside: 'components.notifications.systemNote.skill_set_aside_body',
  kas_telemetry_unconfirmed: 'components.notifications.systemNote.kas_telemetry_unconfirmed_body',
  bots_follow_settings_harness: 'components.notifications.systemNote.bots_follow_settings_harness_body',
  unattended_tasks_on_kas: 'components.notifications.systemNote.unattended_tasks_on_kas_body',
  terminal_exited_code: 'components.notifications.systemNote.terminal_exited_code_body',
  terminal_exited_signal: 'components.notifications.systemNote.terminal_exited_signal_body',
  terminal_exited_signal_number: 'components.notifications.systemNote.terminal_exited_signal_number_body',
  trust_kept_after_restart: 'components.notifications.systemNote.trust_kept_after_restart_body',
  reads_kept_after_restart: 'components.notifications.systemNote.reads_kept_after_restart_body',
  trust_turned_off_by_restart: 'components.notifications.systemNote.trust_turned_off_by_restart_body',
  reads_turned_off_by_restart: 'components.notifications.systemNote.reads_turned_off_by_restart_body',
  trust_turned_off_in_chats: 'components.notifications.systemNote.trust_turned_off_in_chats_body',
  reads_turned_off_in_chats: 'components.notifications.systemNote.reads_turned_off_in_chats_body',
  auto_approve_kept_until_stop: 'components.notifications.systemNote.auto_approve_kept_until_stop_body',
  auto_approve_kept_timed: 'components.notifications.systemNote.auto_approve_kept_timed_body',
  auto_approve_dropped_hours: 'components.notifications.systemNote.auto_approve_dropped_hours_body',
  auto_approve_dropped_minutes: 'components.notifications.systemNote.auto_approve_dropped_minutes_body',
  auto_approve_expired_unattended: 'components.notifications.systemNote.auto_approve_expired_unattended_body',
  auto_approve_expired_unattended_policy: 'components.notifications.systemNote.auto_approve_expired_unattended_policy_body',
  resource_wake_budget_paused: 'pages.chat.gatewayNotice.resource_wake_budget_paused',
  overnight_update_not_installed: 'components.notifications.systemNote.overnight_update_not_installed_body',
  slack_reply_not_delivered: 'components.notifications.systemNote.slack_reply_not_delivered_body',
  slack_approval_not_posted: 'components.notifications.systemNote.slack_approval_not_posted_body',
  slack_thread_not_tidied: 'components.notifications.systemNote.slack_thread_not_tidied_body',
  slack_undelivered_text_named: 'components.notifications.systemNote.slack_undelivered_text_named_body',
  slack_undelivered_text_dm: 'components.notifications.systemNote.slack_undelivered_text_dm_body',
  slack_undelivered_text_channel: 'components.notifications.systemNote.slack_undelivered_text_channel_body',
  slack_undelivered_voice_memo_named: 'components.notifications.systemNote.slack_undelivered_voice_memo_named_body',
  slack_undelivered_voice_memo_dm: 'components.notifications.systemNote.slack_undelivered_voice_memo_dm_body',
  slack_undelivered_voice_memo_channel: 'components.notifications.systemNote.slack_undelivered_voice_memo_channel_body',
  slack_undelivered_attachment_named: 'components.notifications.systemNote.slack_undelivered_attachment_named_body',
  slack_undelivered_attachment_dm: 'components.notifications.systemNote.slack_undelivered_attachment_dm_body',
  slack_undelivered_attachment_channel: 'components.notifications.systemNote.slack_undelivered_attachment_channel_body',
  slack_undelivered_message_named: 'components.notifications.systemNote.slack_undelivered_message_named_body',
  slack_undelivered_message_dm: 'components.notifications.systemNote.slack_undelivered_message_dm_body',
  slack_undelivered_message_channel: 'components.notifications.systemNote.slack_undelivered_message_channel_body',
  cron_deny_refused_offer: 'components.notifications.systemNote.cron_deny_refused_offer_body',
  cron_deny_refused: 'components.notifications.systemNote.cron_deny_refused_body',
  bots_missing: 'components.notifications.systemNote.bots_missing_body',
  bots_loss_stopped: 'components.notifications.systemNote.loss_stopped_body',
  stores_loss_stopped: 'components.notifications.systemNote.stores_loss_stopped_body',
  sandbox_off: 'components.notifications.systemNote.sandbox_off_body',
  wake_waits: 'components.notifications.systemNote.wake_waits_body',
  wake_waits_named: 'components.notifications.systemNote.wake_waits_body',
  wake_waits_event: 'components.notifications.systemNote.wake_waits_event_body',
  wake_waits_named_event: 'components.notifications.systemNote.wake_waits_event_body',
  wake_chat_deleted: 'components.notifications.systemNote.wake_chat_deleted_body',
  wake_bot_deleted: 'components.notifications.systemNote.wake_bot_deleted_body',
}

/** The note's title and body, in the dashboard's language when the gateway
 *  named its copy, else as stored. */
/** A refusal note that says what its rule guards against reads that line too. */
const DENY_ABOUT_BODY_KEY = {
  cron_deny_refused_offer: 'components.notifications.systemNote.cron_deny_refused_offer_body_about',
  cron_deny_refused: 'components.notifications.systemNote.cron_deny_refused_body_about',
} as const

export function noteText(n: Notification): { title: string; body: string } {
  const id = n.i18n?.id
  if (typeof id !== 'string' || !Object.hasOwn(SYSTEM_NOTE_TITLE_KEY, id)) return { title: n.title, body: n.body }
  const copy = id as SystemNoteId
  // A persisted row is untrusted: only its string and number params fill placeholders.
  const raw = n.i18n?.params
  const params = raw && typeof raw === 'object' && !Array.isArray(raw)
    ? Object.fromEntries(Object.entries(raw).filter(([, v]) => typeof v === 'string' || typeof v === 'number'))
    : undefined
  // An epoch in seconds: the reader's own time zone and language write it.
  if (typeof params?.due === 'number') params.due = fmtDateTime(params.due * 1000)
  const title = i18nT(SYSTEM_NOTE_TITLE_KEY[copy], params)
  if (copy === 'heartbeat_result') return { title, body: n.body }
  // A refusal note that says what its rule guards against reads that line too.
  const aboutKey = Object.hasOwn(DENY_ABOUT_BODY_KEY, copy) ? DENY_ABOUT_BODY_KEY[copy as keyof typeof DENY_ABOUT_BODY_KEY] : undefined
  if (aboutKey && typeof params?.about === 'string' && params.about) return { title, body: i18nT(aboutKey, params) }
  return { title, body: i18nT(SYSTEM_NOTE_BODY_KEY[copy], params) }
}

/** The label of the button that follows a note's `url`, for a gateway note
 *  whose link opens one named place. Any other note's button reads "Open". */
const SYSTEM_NOTE_LINK_KEY: Partial<Record<SystemNoteId, string>> = {
  mcp_share_paused: 'components.notifications.systemNote.mcp_share_paused_link',
  app_permissions_waiting: 'components.notifications.systemNote.app_permissions_waiting_link',
  bots_missing: 'components.notifications.systemNote.bots_missing_link',
  sandbox_off: 'components.notifications.systemNote.sandbox_off_link',
}

export function noteLinkLabel(n: Notification): string {
  const id = n.i18n?.id
  const key = typeof id === 'string' && Object.hasOwn(SYSTEM_NOTE_LINK_KEY, id) ? SYSTEM_NOTE_LINK_KEY[id as SystemNoteId] : undefined
  return i18nT(key ?? 'components.notifications.notificationDetailPanel.open')
}

/** The catalog labels of a gateway note's own actions, by action id. */
const SYSTEM_NOTE_ACTION_KEY: Record<string, string> = {
  open: 'components.notifications.notificationDetailPanel.open',
  deny_review: 'components.notifications.systemNote.cron_deny_review_action',
  // Names the rule it allows for good, from the note's own params.
}

/** An action button's label: a gateway note's own actions (`open`, and a refused
 *  cron run's two allow actions) read in the dashboard's language, like
 *  `noteLinkLabel`; every other action keeps the label its producer sent. */
export function noteActionLabel(n: Notification, a: { id: string; label: string }): string {
  const id = n.i18n?.id
  if (Object.hasOwn(SYSTEM_NOTE_ACTION_KEY, a.id) && typeof id === 'string' && Object.hasOwn(SYSTEM_NOTE_TITLE_KEY, id)) {
    // A persisted row is untrusted: only a string rule fills the placeholder.
    const rule = n.i18n?.params && typeof n.i18n.params === 'object' ? (n.i18n.params as Record<string, unknown>).rule : undefined
    return i18nT(SYSTEM_NOTE_ACTION_KEY[a.id], typeof rule === 'string' ? { rule } : undefined)
  }
  return a.label
}

/** RFC Phase 4 security: deep-links must be dashboard-internal routes only.
 *  Mirrors the backend validator in notifications/bus.py -- path-only, no
 *  protocol-relative ("//host"), no backslashes (WHATWG normalizes "\" to
 *  "/"), no tab/newline/CR tricks. Returns the url when safe, else null. */
export function safeInternalUrl(url: string | undefined): string | null {
  if (!url || !url.startsWith('/')) return null
  if (url.startsWith('//') || url.includes('\\') || /[\t\n\r]/.test(url)) return null
  return url
}

export function fmtTime(ts: string | number): string {
  const d = parseTs(ts)
  return isNaN(d.getTime()) ? i18nT('components.notifications.notifMeta.unknown_date') : fmtClockTime(d)
}

export function fmtFull(ts: string | number): string {
  const d = parseTs(ts)
  return isNaN(d.getTime()) ? i18nT('components.notifications.notifMeta.unknown_date') : fmtDateTime(d)
}

/** Markdown → plain-text excerpt: images keep their alt text, links
 *  their label. Paired formatting delimiters are unwrapped; code contents and
 *  unpaired markers remain literal. Prose paragraphs are joined with a visible
 *  separator. Shared by notification previews, the transcript turn minimap,
 *  and the desktop agent's caption under its mark. */
export function stripMd(text: string): string {
  // A body arrives from persisted rows and the API, so the type is a hope,
  // not a guarantee: a legacy or corrupted row can carry a truthy non-string.
  // Four consumers call this (OS banner, feed excerpt, minimap, the desktop
  // agent's caption); guarding here keeps a bad row from throwing past any of
  // them.
  if (typeof text !== 'string') return ''
  // The separator idiom the detail panel already uses between a label and a
  // session title. Punctuation, not copy.
  const PARAGRAPH_SEPARATOR = ' · '
  // Alternate prose and literal code. The cursor only advances: an unmatched
  // fence owns the rest of the input instead of retrying at every backtick.
  const parts: string[] = []
  let start = 0
  let lineStart = 0
  let fenceLength = 0
  let inlineStart = -1
  let inlineLength = 0
  let cursor = 0
  // The final line ending belongs to the fence wrapper, not its code value.
  const fenceContent = (end: number) => text.slice(start,
    end > start && text[end - 1] === '\n' ? end - (text[end - 2] === '\r' ? 2 : 1) : end)
  while (cursor < text.length) {
    if (text[cursor] === '\n') {
      // A DELIBERATE deviation from CommonMark, which lets an inline span span
      // lines: here a newline ends an unclosed one. In a preview that matters,
      // because one stray backtick would otherwise pair with another paragraphs
      // away and hold everything between it as literal code, suppressing the
      // flattening for that whole region. Bounding an unmatched delimiter to its
      // own line costs only multi-line inline spans, which no producer writes.
      lineStart = ++cursor
      inlineStart = -1
      continue
    }
    if (text[cursor] !== '`') {
      cursor++
      continue
    }
    const runStart = cursor
    while (text[cursor] === '`') cursor++
    const runLength = cursor - runStart
    const atLinePrefix = runStart - lineStart <= 3
      && /^[ \t]*$/.test(text.slice(lineStart, runStart))
    if (fenceLength) {
      if (atLinePrefix && runLength >= fenceLength) {
        while (text[cursor] === ' ' || text[cursor] === '\t' || text[cursor] === '\r') cursor++
        if (cursor === text.length || text[cursor] === '\n') {
          parts.push(fenceContent(lineStart))
          start = cursor
          fenceLength = 0
        }
      }
    } else if (atLinePrefix && runLength >= 3) {
      parts.push(text.slice(start, lineStart))
      fenceLength = runLength
      // The whole info string is metadata, including spaces and punctuation.
      const newline = text.indexOf('\n', cursor)
      cursor = newline < 0 ? text.length : newline + 1
      start = lineStart = cursor
      inlineStart = -1
    } else if (inlineStart < 0) {
      inlineStart = runStart
      inlineLength = runLength
    } else if (runLength === inlineLength) {
      parts.push(text.slice(start, inlineStart), text.slice(inlineStart + inlineLength, runStart))
      start = cursor
      inlineStart = -1
    }
  }
  parts.push(fenceLength ? fenceContent(text.length) : text.slice(start))
  // Prose owns its whitespace and paragraph boundaries. Defer a prose space
  // until more content follows so trimming never reaches into literal code.
  const paragraphs: string[] = ['']
  let pendingSpace = false
  parts.forEach((part, index) => {
    if (index % 2) {
      if (part) {
        if (pendingSpace && paragraphs[paragraphs.length - 1]) paragraphs[paragraphs.length - 1] += ' '
        paragraphs[paragraphs.length - 1] += part
        pendingSpace = false
      }
      return
    }
    part
      // A code boundary inside a line is not a heading or list boundary.
      .replace(/^[ \t]{0,3}(?:[-+*]|\d+\.|#{1,6}|>)[ \t]+/gm,
        (marker, offset: number) => offset === 0 && index > 0 ? marker : '')
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/\*\*(?!\s)([^*\n]*?)(?<!\s)\*\*/g, '$1')
      .replace(/(?<!\w)__(?!\s)([^_\n]*?)(?<!\s)__(?!\w)/g, '$1')
      .replace(/(?<!\*)\*(?![\s*])([^*\n]*?)(?<!\s)\*(?!\*)/g, '$1')
      .replace(/(?<![\w_])_(?!\s)([^_\n]*?)(?<!\s)_(?![\w_])/g, '$1')
      .replace(/~~(?!\s)([^~\n]*?)(?<!\s)~~/g, '$1')
      .split(/\r?\n(?:[ \t]*\r?\n)+/)
      .forEach((paragraph, paragraphIndex) => {
        if (paragraphIndex) {
          paragraphs.push('')
          pendingSpace = false
        }
        const prose = paragraph.replace(/\s+/g, ' ')
        const content = prose.trim()
        if (content) {
          if (paragraphs[paragraphs.length - 1] && (pendingSpace || prose.startsWith(' '))) {
            paragraphs[paragraphs.length - 1] += ' '
          }
          paragraphs[paragraphs.length - 1] += content
          pendingSpace = prose.endsWith(' ')
        } else if (prose) {
          pendingSpace = true
        }
      })
  })
  // Empty paragraphs drop out, so the separator never leads, trails or doubles.
  return paragraphs
    .filter(Boolean)
    .join(PARAGRAPH_SEPARATOR)
}

/** macOS Notification Center-style relative timestamp ("now", "35m ago", "2h ago").
 *
 * Delegated to the locale-aware seam so relative times render in the app
 * language for every locale, with the "yesterday" literal from CLDR.
 *
 * Minute granularity is preserved deliberately — a notification feed that
 * counted seconds would rewrite every row on every tick. Anything under a
 * minute is collapsed to the locale's "now" rather than "45s ago". Shared by
 * the bell popover's mac cards and the in-app banner so the same note never
 * shows two different ages. */
export function fmtRelativeMinute(ts: string): string {
  const at = parseTs(ts)
  const now = Date.now()
  if (now - at.getTime() < 60_000) return fmtRelativeLocalized(now, { now })
  return fmtRelativeLocalized(at, { now })
}

/* The card material itself is `Glass` (components/Glass.tsx, the `panel`
 * recipe): NotificationCard, the banner's deck shells and the feed's controls
 * card are all that one pane. Every consumer still carries `notif-material`,
 * the index.css hook that solidifies these surfaces to the card color where
 * backdrop-filter is unsupported. */

/** macOS NC action buttons: quiet translucent capsules, text-only, with any
 *  semantic tint on the LABEL (never a solid coloured fill). The `bg-[…]`
 *  token leads because the i18n lint recognises an arbitrary-value class
 *  cluster by its FIRST bracketed token carrying a comma or underscore. */
export const MAC_ACTION_BTN_CLASS = 'bg-[color-mix(in_srgb,var(--bg-hover)_80%,transparent)] px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer font-body whitespace-nowrap transition-colors backdrop-blur border border-[color-mix(in_srgb,var(--border)_45%,transparent)] hover:bg-bg-hover'

/** The sentence a failed Approve/Reject press shows, on a feed row and in the
 *  detail panel alike. A quoted reason is the decide route's own sentence.
 *  Anything else (a 5xx, or no response) may have landed. Every decide names
 *  its request (slot and instance; a row that names none is refused with
 *  nothing sent), and is refused once that request is settled, so it says
 *  pressing again is safe. After a frame ended the request (`ended`, shown
 *  beside "no longer pending") there is nothing to retry, so an unquoted
 *  failure adds nothing beside that line. */
export function decisionFailedCopy(reason: string, opts: { ended?: boolean } = {}): string | null {
  if (reason) return i18nT('components.approvalCard.decision_not_recorded_error', { error: reason })
  if (opts.ended) return null
  return i18nT('components.notifications.notificationFeed.decision_failed_retry')
}

/** The sentence a stored note whose DELETE failed after a landed decision
 *  shows, in the feed row and the detail panel alike. The retry is the
 *  row's close control in the list, so the sentence names it both by the ✕
 *  a sighted reader sees and by its accessible name, which a screen reader
 *  announces for it. */
export function decidedClearFailedCopy(): string {
  return i18nT('components.notifications.notificationFeed.decided_clear_failed', {
    button: i18nT('components.notifications.notificationFeed.dismiss_notification'),
  })
}
