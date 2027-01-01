import type { ChatMessage } from '../../types'

import { fmtList, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { isRetryNotice } from '../../lib/retryNotice'
import { isGatewaySubagentCard } from '../../lib/subagentCompletion'
import { isResumePress, opensTurn } from './RecoveryCard'
import type { NoticeTone } from './NoticeCard'

/**
 * Localized copy for the status rows the chat gateway appends: the recovery
 * `error` cards (transient 5xx, connection lost, session busy, stalled turn or
 * tool, session stuck, session reconnect, model-session rebuild), the admission
 * `error` cards, and the `notice` rows (empty response, model fallback, a
 * cancelled recovery replay, the end-of-turn checks, the queue and agent-switch
 * notices, a Bot chat that keeps its agent after the Bot was set to another, the
 * permission mode a harness's session moved to, a harness's background task that
 * ended, Claude Code retrying a failed request, a restart that left a chat's batch
 * work items unstarted, and where a harness can write on Windows).
 *
 * Each such row carries a structured wire token in `meta.notice`
 * (`TRANSIENT_NOTICE_*` in `src/kiro_crew/dashboard/chat_utils.py` and
 * `GATEWAY_NOTICE_*` in `src/kiro_crew/dashboard/gateway_notice.py`) and the
 * values its copy interpolates in `meta.notice_args`. The row's English content
 * is the fallback for channel mirrors, SSE readers and the model, and is never
 * shown here. The tokens below are WIRE VALUES, not copy: never translate them,
 * and keep them byte-identical to the Python constants
 * (`test/test_transient_notice_parity.py` pins both sides).
 */

/** How a family draws. */
type Card =
  /** A link the gateway already re-queued: a soft notice that settles once answered. */
  | 'pending'
  /** A red ErrorCard with localized text (and the host's Resume affordance). */
  | 'error'
  /** A soft NoticeCard in the family's tone. */
  | 'notice'

interface Family {
  /** The only row role the token means something on. */
  role: 'error' | 'notice'
  card: Card
  /** NoticeCard tone for `card: 'notice'`. */
  tone?: NoticeTone
}

/** `meta.notice` wire tokens → family. Mirrors the Python token constants. */
const NOTICE_FAMILIES = {
  transient_retrying: { role: 'error', card: 'pending' },
  transient_throttle_retrying: { role: 'error', card: 'pending' },
  transient_resuming: { role: 'error', card: 'pending' },
  transient_throttle_resuming: { role: 'error', card: 'pending' },
  transient_give_up: { role: 'error', card: 'error' },
  transient_throttle_give_up: { role: 'error', card: 'error' },
  connection_lost_retrying: { role: 'error', card: 'error' },
  connection_lost_give_up: { role: 'error', card: 'error' },
  session_busy_retrying: { role: 'error', card: 'error' },
  session_busy_give_up: { role: 'error', card: 'error' },
  turn_stalled_recovering: { role: 'error', card: 'error' },
  turn_stalled_give_up: { role: 'error', card: 'error' },
  tool_stalled_recovering: { role: 'error', card: 'error' },
  tool_stalled_give_up: { role: 'error', card: 'error' },
  session_stuck: { role: 'error', card: 'error' },
  shared_runtime_restarting: { role: 'error', card: 'error' },
  shared_runtime_retrying: { role: 'error', card: 'error' },
  empty_turn_give_up: { role: 'notice', card: 'notice', tone: 'info' },
  empty_turn_after_recovery: { role: 'notice', card: 'notice', tone: 'info' },
  empty_turn_after_work: { role: 'notice', card: 'notice', tone: 'info' },
  empty_turn_continuing: { role: 'notice', card: 'notice', tone: 'info' },
  empty_turn_continuing_after_work: { role: 'notice', card: 'notice', tone: 'info' },
  compaction_continuing: { role: 'notice', card: 'notice', tone: 'info' },
  provider_budget_artifact_give_up: { role: 'notice', card: 'notice', tone: 'info' },
  model_access_fallback: { role: 'notice', card: 'notice', tone: 'warn' },
  model_unavailable: { role: 'notice', card: 'notice', tone: 'info' },
  model_throttled_fallback: { role: 'notice', card: 'notice', tone: 'warn' },
  model_server_error_fallback: { role: 'notice', card: 'notice', tone: 'warn' },
  refusal_fallback_same_model: { role: 'notice', card: 'notice', tone: 'info' },
  session_reconnecting: { role: 'error', card: 'error' },
  session_reconnect_give_up: { role: 'error', card: 'error' },
  credentials_reloading: { role: 'error', card: 'error' },
  reasoning_mismatch_rebuilding: { role: 'error', card: 'error' },
  image_history_restarting: { role: 'error', card: 'error' },
  context_overflow_removing_images: { role: 'notice', card: 'notice', tone: 'info' },
  context_overflow_compacting: { role: 'notice', card: 'notice', tone: 'info' },
  conversation_rejected_restarting: { role: 'error', card: 'error' },
  compaction_retrying: { role: 'error', card: 'error' },
  compaction_failed_turn_ended: { role: 'error', card: 'error' },
  session_reset_continuing: { role: 'error', card: 'error' },
  auto_continue_cancelled_superseded: { role: 'notice', card: 'notice', tone: 'info' },
  auto_continue_cancelled_rebound: { role: 'notice', card: 'notice', tone: 'info' },
  auto_continue_cancelled_stopped: { role: 'notice', card: 'notice', tone: 'info' },
  fallback_retry_cancelled_rebound: { role: 'notice', card: 'notice', tone: 'info' },
  fallback_retry_cancelled_superseded: { role: 'notice', card: 'notice', tone: 'info' },
  fallback_retry_cancelled_stopped: { role: 'notice', card: 'notice', tone: 'info' },
  filter_retry_cancelled_rebound: { role: 'notice', card: 'notice', tone: 'info' },
  filter_retry_cancelled_superseded: { role: 'notice', card: 'notice', tone: 'info' },
  filter_retry_cancelled_stopped: { role: 'notice', card: 'notice', tone: 'info' },
  session_reconnect_cancelled: { role: 'notice', card: 'notice', tone: 'info' },
  image_recovery_cancelled: { role: 'notice', card: 'notice', tone: 'info' },
  model_session_recovery_cancelled: { role: 'notice', card: 'notice', tone: 'info' },
  tool_call_as_text: { role: 'notice', card: 'notice', tone: 'info' },
  tool_call_as_text_partial: { role: 'notice', card: 'notice', tone: 'info' },
  tool_call_leaked_at_compaction: { role: 'notice', card: 'notice', tone: 'info' },
  capacity_retrying: { role: 'notice', card: 'notice', tone: 'info' },
  capacity_retry_cancelled_superseded: { role: 'notice', card: 'notice', tone: 'info' },
  capacity_retry_cancelled_stopped: { role: 'notice', card: 'notice', tone: 'info' },
  capacity_retries_spent: { role: 'notice', card: 'notice', tone: 'info' },
  intent_without_action_auto_approve: { role: 'notice', card: 'notice', tone: 'info' },
  intent_without_action_continuing: { role: 'notice', card: 'notice', tone: 'info' },
  intent_without_action_spent: { role: 'notice', card: 'notice', tone: 'info' },
  read_only_stop_retrying: { role: 'notice', card: 'notice', tone: 'info' },
  work_in_progress_ended: { role: 'notice', card: 'notice', tone: 'info' },
  deferred_followup: { role: 'notice', card: 'notice', tone: 'info' },
  memory_preparing: { role: 'notice', card: 'notice', tone: 'info' },
  agent_switch_blocked_pinned: { role: 'notice', card: 'notice', tone: 'info' },
  agent_switch_blocked_crew_mode: { role: 'notice', card: 'notice', tone: 'info' },
  agent_switch_blocked_channel: { role: 'notice', card: 'notice', tone: 'info' },
  channel_message_not_run: { role: 'notice', card: 'notice', tone: 'info' },
  member_rebind_kept_agent: { role: 'notice', card: 'notice', tone: 'info' },
  member_harness_elsewhere: { role: 'notice', card: 'notice', tone: 'info' },
  agent_no_tools: { role: 'notice', card: 'notice', tone: 'info' },
  mcp_client_secret_needed_single: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_client_secret_needed_several: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_client_credentials_secret_needed_single: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_client_credentials_secret_needed_several: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_organization_sign_in_needed_single: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_organization_sign_in_needed_several: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_sign_in_elsewhere: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_sign_in_in_line: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_sign_in_queued: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_sign_in_unnamed: { role: 'notice', card: 'notice', tone: 'warn' },
  mcp_sign_in_worker: { role: 'notice', card: 'notice', tone: 'warn' },
  harness_mode_changed: { role: 'notice', card: 'notice', tone: 'info' },
  harness_task_completed: { role: 'notice', card: 'notice', tone: 'info' },
  harness_task_failed: { role: 'notice', card: 'notice', tone: 'warn' },
  harness_task_stopped: { role: 'notice', card: 'notice', tone: 'info' },
  harness_api_retry: { role: 'notice', card: 'notice', tone: 'warn' },
  harness_write_limit: { role: 'notice', card: 'notice', tone: 'warn' },
  first_event_wait: { role: 'notice', card: 'notice', tone: 'info' },
  engine_wait_user_limit: { role: 'notice', card: 'notice', tone: 'warn' },
  engine_wait_model_load: { role: 'notice', card: 'notice', tone: 'warn' },
  engine_wait_model_load_unnamed: { role: 'notice', card: 'notice', tone: 'warn' },
  engine_wait_gateway: { role: 'notice', card: 'notice', tone: 'warn' },
  session_held_elsewhere: { role: 'notice', card: 'notice', tone: 'warn' },
  workflow_no_reply: { role: 'notice', card: 'notice', tone: 'info' },
  crew_name_undispatchable: { role: 'error', card: 'error' },
  code_channel_worktree_not_ready: { role: 'error', card: 'error' },
  remote_crew_read_only: { role: 'error', card: 'error' },
  cron_run_read_only: { role: 'error', card: 'error' },
  archive_failed_turn_cancelled: { role: 'error', card: 'error' },
  queued_message_dropped: { role: 'notice', card: 'notice', tone: 'warn' },
  send_dropped: { role: 'notice', card: 'notice', tone: 'warn' },
  send_discarded: { role: 'notice', card: 'notice', tone: 'warn' },
  eager_spawn_stopped: { role: 'error', card: 'error' },
  turn_failed_before_start: { role: 'error', card: 'error' },
  local_command_failed_before_start: { role: 'error', card: 'error' },
  permission_auto_rejected_stranded: { role: 'notice', card: 'notice', tone: 'blocked' },
  permission_auto_rejected_no_security_context: { role: 'notice', card: 'notice', tone: 'blocked' },
  turn_step_limit: { role: 'error', card: 'error' },
  turn_timeout: { role: 'error', card: 'error' },
  turn_timeout_native_pending: { role: 'error', card: 'error' },
  background_turn_abandoned: { role: 'error', card: 'error' },
  crew_turn_no_permit: { role: 'error', card: 'error' },
  turn_interrupted_restart: { role: 'error', card: 'error' },
  turn_interrupted_close: { role: 'error', card: 'error' },
  capability_tool_limits_unsupported: { role: 'error', card: 'error' },
  kas_signed_out: { role: 'error', card: 'error' },
  sign_in_renewed_retrying: { role: 'error', card: 'error' },
  signed_in_refused: { role: 'error', card: 'error' },
  sign_in_not_renewed: { role: 'error', card: 'error' },
  kiro_profile_gone: { role: 'error', card: 'error' },
  kiro_no_answer: { role: 'error', card: 'error' },
  mcp_settings_unread: { role: 'error', card: 'error' },
  windows_spawn_blocked: { role: 'error', card: 'error' },
  install_removed: { role: 'error', card: 'error' },
  tools_not_ready: { role: 'error', card: 'error' },
  credentials_refused: { role: 'error', card: 'error' },
  credentials_reload_failed: { role: 'error', card: 'error' },
  organization_blocked: { role: 'error', card: 'error' },
  resource_wake_budget_paused: { role: 'notice', card: 'notice', tone: 'info' },
  batch_restart_unstarted: { role: 'notice', card: 'notice', tone: 'warn' },
  terminal_output_not_queued_full: { role: 'notice', card: 'notice', tone: 'warn' },
  terminal_output_not_queued_secret: { role: 'notice', card: 'notice', tone: 'warn' },
  terminal_output_not_read: { role: 'notice', card: 'notice', tone: 'warn' },
  terminal_output_waiting: { role: 'notice', card: 'notice', tone: 'info' },
  webhook_message_waiting: { role: 'notice', card: 'notice', tone: 'warn' },
  worker_stop_unsaved: { role: 'notice', card: 'notice', tone: 'warn' },
  queue_removal_unsaved: { role: 'notice', card: 'notice', tone: 'warn' },
  program_wake_failed: { role: 'error', card: 'error' },
  decision_card_save_failed: { role: 'error', card: 'error' },
  background_job_memory_stopped: { role: 'notice', card: 'notice', tone: 'warn' },
  chat_not_saved: { role: 'notice', card: 'notice', tone: 'warn' },
  bot_chat_not_saved: { role: 'notice', card: 'notice', tone: 'warn' },
} as const satisfies Record<string, Family>

export type GatewayNoticeToken = keyof typeof NOTICE_FAMILIES

/** Copy per token. Literal keys so `check-i18n-keys.mjs` resolves every lookup. */
const COPY_KEY = {
  transient_retrying: 'pages.chat.transientNotice.retrying',
  transient_throttle_retrying: 'pages.chat.transientNotice.throttle_retrying',
  transient_resuming: 'pages.chat.transientNotice.resuming',
  transient_throttle_resuming: 'pages.chat.transientNotice.throttle_resuming',
  transient_give_up: 'pages.chat.transientNotice.give_up',
  transient_throttle_give_up: 'pages.chat.transientNotice.throttle_give_up',
  connection_lost_retrying: 'pages.chat.gatewayNotice.connection_lost_retrying',
  connection_lost_give_up: 'pages.chat.gatewayNotice.connection_lost_give_up',
  session_busy_retrying: 'pages.chat.gatewayNotice.session_busy_retrying',
  session_busy_give_up: 'pages.chat.gatewayNotice.session_busy_give_up',
  turn_stalled_recovering: 'pages.chat.gatewayNotice.turn_stalled_recovering',
  turn_stalled_give_up: 'pages.chat.gatewayNotice.turn_stalled_give_up',
  tool_stalled_recovering: 'pages.chat.gatewayNotice.tool_stalled_recovering',
  tool_stalled_give_up: 'pages.chat.gatewayNotice.tool_stalled_give_up',
  session_stuck: 'pages.chat.gatewayNotice.session_stuck',
  shared_runtime_restarting: 'pages.chat.gatewayNotice.shared_runtime_restarting',
  shared_runtime_retrying: 'pages.chat.gatewayNotice.shared_runtime_retrying',
  empty_turn_give_up: 'pages.chat.gatewayNotice.empty_turn_give_up',
  empty_turn_after_recovery: 'pages.chat.gatewayNotice.empty_turn_after_recovery',
  empty_turn_after_work: 'pages.chat.gatewayNotice.empty_turn_after_work',
  empty_turn_continuing: 'pages.chat.gatewayNotice.empty_turn_continuing',
  empty_turn_continuing_after_work: 'pages.chat.gatewayNotice.empty_turn_continuing_after_work',
  compaction_continuing: 'pages.chat.gatewayNotice.compaction_continuing',
  provider_budget_artifact_give_up: 'pages.chat.gatewayNotice.provider_budget_artifact_give_up',
  model_access_fallback: 'pages.chat.gatewayNotice.model_access_fallback',
  model_unavailable: 'pages.chat.gatewayNotice.model_unavailable',
  model_throttled_fallback: 'pages.chat.gatewayNotice.model_throttled_fallback',
  model_server_error_fallback: 'pages.chat.gatewayNotice.model_server_error_fallback',
  refusal_fallback_same_model: 'pages.chat.gatewayNotice.refusal_fallback_same_model',
  session_reconnecting: 'pages.chat.gatewayNotice.session_reconnecting',
  session_reconnect_give_up: 'pages.chat.gatewayNotice.session_reconnect_give_up',
  credentials_reloading: 'pages.chat.gatewayNotice.credentials_reloading',
  reasoning_mismatch_rebuilding: 'pages.chat.gatewayNotice.reasoning_mismatch_rebuilding',
  image_history_restarting: 'pages.chat.gatewayNotice.image_history_restarting',
  context_overflow_removing_images: 'pages.chat.gatewayNotice.context_overflow_removing_images',
  context_overflow_compacting: 'pages.chat.gatewayNotice.context_overflow_compacting',
  conversation_rejected_restarting: 'pages.chat.gatewayNotice.conversation_rejected_restarting',
  compaction_retrying: 'pages.chat.gatewayNotice.compaction_retrying',
  compaction_failed_turn_ended: 'pages.chat.gatewayNotice.compaction_failed_turn_ended',
  session_reset_continuing: 'pages.chat.gatewayNotice.session_reset_continuing',
  auto_continue_cancelled_superseded: 'pages.chat.gatewayNotice.auto_continue_cancelled_superseded',
  auto_continue_cancelled_rebound: 'pages.chat.gatewayNotice.auto_continue_cancelled_rebound',
  auto_continue_cancelled_stopped: 'pages.chat.gatewayNotice.auto_continue_cancelled_stopped',
  fallback_retry_cancelled_rebound: 'pages.chat.gatewayNotice.fallback_retry_cancelled_rebound',
  fallback_retry_cancelled_superseded: 'pages.chat.gatewayNotice.fallback_retry_cancelled_superseded',
  fallback_retry_cancelled_stopped: 'pages.chat.gatewayNotice.fallback_retry_cancelled_stopped',
  filter_retry_cancelled_rebound: 'pages.chat.gatewayNotice.filter_retry_cancelled_rebound',
  filter_retry_cancelled_superseded: 'pages.chat.gatewayNotice.filter_retry_cancelled_superseded',
  filter_retry_cancelled_stopped: 'pages.chat.gatewayNotice.filter_retry_cancelled_stopped',
  session_reconnect_cancelled: 'pages.chat.gatewayNotice.session_reconnect_cancelled',
  image_recovery_cancelled: 'pages.chat.gatewayNotice.image_recovery_cancelled',
  model_session_recovery_cancelled: 'pages.chat.gatewayNotice.model_session_recovery_cancelled',
  tool_call_as_text: 'pages.chat.gatewayNotice.tool_call_as_text',
  tool_call_as_text_partial: 'pages.chat.gatewayNotice.tool_call_as_text_partial',
  tool_call_leaked_at_compaction: 'pages.chat.gatewayNotice.tool_call_leaked_at_compaction',
  capacity_retrying: 'pages.chat.gatewayNotice.capacity_retrying',
  capacity_retry_cancelled_superseded: 'pages.chat.gatewayNotice.capacity_retry_cancelled_superseded',
  capacity_retry_cancelled_stopped: 'pages.chat.gatewayNotice.capacity_retry_cancelled_stopped',
  capacity_retries_spent: 'pages.chat.gatewayNotice.capacity_retries_spent',
  intent_without_action_auto_approve: 'pages.chat.gatewayNotice.intent_without_action_auto_approve',
  intent_without_action_continuing: 'pages.chat.gatewayNotice.intent_without_action_continuing',
  intent_without_action_spent: 'pages.chat.gatewayNotice.intent_without_action_spent',
  read_only_stop_retrying: 'pages.chat.gatewayNotice.read_only_stop_retrying',
  work_in_progress_ended: 'pages.chat.gatewayNotice.work_in_progress_ended',
  deferred_followup: 'pages.chat.gatewayNotice.deferred_followup',
  memory_preparing: 'pages.chat.gatewayNotice.memory_preparing',
  agent_switch_blocked_pinned: 'pages.chat.gatewayNotice.agent_switch_blocked_pinned',
  agent_switch_blocked_crew_mode: 'pages.chat.gatewayNotice.agent_switch_blocked_crew_mode',
  agent_switch_blocked_channel: 'pages.chat.gatewayNotice.agent_switch_blocked_channel',
  channel_message_not_run: 'pages.chat.gatewayNotice.channel_message_not_run',
  member_rebind_kept_agent: 'pages.chat.gatewayNotice.member_rebind_kept_agent',
  member_harness_elsewhere: 'pages.chat.gatewayNotice.member_harness_elsewhere',
  agent_no_tools: 'pages.chat.gatewayNotice.agent_no_tools',
  mcp_client_secret_needed_single: 'pages.chat.gatewayNotice.mcp_client_secret_needed_single',
  mcp_client_secret_needed_several: 'pages.chat.gatewayNotice.mcp_client_secret_needed_several',
  mcp_client_credentials_secret_needed_single: 'pages.chat.gatewayNotice.mcp_client_credentials_secret_needed_single',
  mcp_client_credentials_secret_needed_several: 'pages.chat.gatewayNotice.mcp_client_credentials_secret_needed_several',
  mcp_organization_sign_in_needed_single: 'pages.chat.gatewayNotice.mcp_organization_sign_in_needed_single',
  mcp_organization_sign_in_needed_several: 'pages.chat.gatewayNotice.mcp_organization_sign_in_needed_several',
  mcp_sign_in_elsewhere: 'pages.chat.gatewayNotice.mcp_sign_in_elsewhere',
  mcp_sign_in_in_line: 'pages.chat.gatewayNotice.mcp_sign_in_in_line',
  mcp_sign_in_queued: 'pages.chat.gatewayNotice.mcp_sign_in_queued',
  mcp_sign_in_unnamed: 'pages.chat.gatewayNotice.mcp_sign_in_unnamed',
  mcp_sign_in_worker: 'pages.chat.gatewayNotice.mcp_sign_in_worker',
  harness_mode_changed: 'pages.chat.gatewayNotice.harness_mode_changed',
  harness_task_completed: 'pages.chat.gatewayNotice.harness_task_completed',
  harness_task_failed: 'pages.chat.gatewayNotice.harness_task_failed',
  harness_task_stopped: 'pages.chat.gatewayNotice.harness_task_stopped',
  harness_api_retry: 'pages.chat.gatewayNotice.harness_api_retry',
  harness_write_limit: 'pages.chat.gatewayNotice.harness_write_limit',
  first_event_wait: 'pages.chat.gatewayNotice.first_event_wait',
  engine_wait_user_limit: 'pages.chat.gatewayNotice.engine_wait_user_limit',
  engine_wait_model_load: 'pages.chat.gatewayNotice.engine_wait_model_load',
  engine_wait_model_load_unnamed: 'pages.chat.gatewayNotice.engine_wait_model_load_unnamed',
  engine_wait_gateway: 'pages.chat.gatewayNotice.engine_wait_gateway',
  session_held_elsewhere: 'pages.chat.gatewayNotice.session_held_elsewhere',
  workflow_no_reply: 'pages.chat.gatewayNotice.workflow_no_reply',
  crew_name_undispatchable: 'pages.chat.gatewayNotice.crew_name_undispatchable',
  code_channel_worktree_not_ready: 'pages.chat.gatewayNotice.code_channel_worktree_not_ready',
  remote_crew_read_only: 'pages.chat.gatewayNotice.remote_crew_read_only',
  cron_run_read_only: 'pages.chat.gatewayNotice.cron_run_read_only',
  archive_failed_turn_cancelled: 'pages.chat.gatewayNotice.archive_failed_turn_cancelled',
  queued_message_dropped: 'pages.chat.gatewayNotice.queued_message_dropped',
  send_dropped: 'pages.chat.gatewayNotice.send_dropped',
  send_discarded: 'pages.chat.gatewayNotice.send_discarded',
  eager_spawn_stopped: 'pages.chat.gatewayNotice.eager_spawn_stopped',
  turn_failed_before_start: 'pages.chat.gatewayNotice.turn_failed_before_start',
  local_command_failed_before_start: 'pages.chat.gatewayNotice.local_command_failed_before_start',
  permission_auto_rejected_stranded: 'pages.chat.gatewayNotice.permission_auto_rejected_stranded',
  permission_auto_rejected_no_security_context: 'pages.chat.gatewayNotice.permission_auto_rejected_no_security_context',
  turn_step_limit: 'pages.chat.gatewayNotice.turn_step_limit',
  turn_timeout: 'pages.chat.gatewayNotice.turn_timeout',
  turn_timeout_native_pending: 'pages.chat.gatewayNotice.turn_timeout_native_pending',
  background_turn_abandoned: 'pages.chat.gatewayNotice.background_turn_abandoned',
  crew_turn_no_permit: 'pages.chat.gatewayNotice.crew_turn_no_permit',
  turn_interrupted_restart: 'pages.chat.gatewayNotice.turn_interrupted_restart',
  turn_interrupted_close: 'pages.chat.gatewayNotice.turn_interrupted_close',
  capability_tool_limits_unsupported: 'pages.chat.gatewayNotice.capability_tool_limits_unsupported',
  kas_signed_out: 'pages.chat.gatewayNotice.kas_signed_out',
  sign_in_renewed_retrying: 'pages.chat.gatewayNotice.sign_in_renewed_retrying',
  signed_in_refused: 'pages.chat.gatewayNotice.signed_in_refused',
  sign_in_not_renewed: 'pages.chat.gatewayNotice.sign_in_not_renewed',
  kiro_profile_gone: 'pages.chat.gatewayNotice.kiro_profile_gone',
  kiro_no_answer: 'pages.chat.gatewayNotice.kiro_no_answer',
  mcp_settings_unread: 'pages.chat.gatewayNotice.mcp_settings_unread',
  windows_spawn_blocked: 'pages.chat.gatewayNotice.windows_spawn_blocked',
  install_removed: 'pages.chat.gatewayNotice.install_removed',
  tools_not_ready: 'pages.chat.gatewayNotice.tools_not_ready',
  credentials_refused: 'pages.chat.gatewayNotice.credentials_refused',
  credentials_reload_failed: 'pages.chat.gatewayNotice.credentials_reload_failed',
  organization_blocked: 'pages.chat.gatewayNotice.organization_blocked',
  resource_wake_budget_paused: 'pages.chat.gatewayNotice.resource_wake_budget_paused',
  batch_restart_unstarted: 'pages.chat.gatewayNotice.batch_restart_unstarted',
  terminal_output_not_queued_full: 'pages.chat.gatewayNotice.terminal_output_not_queued_full',
  terminal_output_not_queued_secret: 'pages.chat.gatewayNotice.terminal_output_not_queued_secret',
  terminal_output_not_read: 'pages.chat.gatewayNotice.terminal_output_not_read',
  terminal_output_waiting: 'pages.chat.gatewayNotice.terminal_output_waiting',
  webhook_message_waiting: 'pages.chat.gatewayNotice.webhook_message_waiting',
  worker_stop_unsaved: 'pages.chat.gatewayNotice.worker_stop_unsaved',
  queue_removal_unsaved: 'pages.chat.gatewayNotice.queue_removal_unsaved',
  program_wake_failed: 'pages.chat.gatewayNotice.program_wake_failed',
  decision_card_save_failed: 'pages.chat.gatewayNotice.decision_card_save_failed',
  background_job_memory_stopped: 'pages.chat.gatewayNotice.background_job_memory_stopped',
  chat_not_saved: 'pages.chat.gatewayNotice.chat_not_saved',
  bot_chat_not_saved: 'pages.chat.gatewayNotice.bot_chat_not_saved',
} as const satisfies Record<GatewayNoticeToken, string>

/** Copy for a row whose args carry a recovery ordinal (`n` of `max`). */
const COUNTED_KEY = {
  empty_turn_continuing: 'pages.chat.gatewayNotice.empty_turn_continuing_counted',
  empty_turn_continuing_after_work: 'pages.chat.gatewayNotice.empty_turn_continuing_after_work_counted',
} as const satisfies Partial<Record<GatewayNoticeToken, string>>

/**
 * Resume-worded copy for a terminal row that renders the Resume button, so the
 * banner speaks the same verb as the control (see `ErrorCard`).
 */
const RESUME_KEY = {
  connection_lost_give_up: 'pages.chat.errorCard.retry_connection_lost',
  session_busy_give_up: 'pages.chat.errorCard.retry_session_busy',
  signed_in_refused: 'pages.chat.errorCard.retry_signed_in_refused',
  turn_stalled_give_up: 'pages.chat.errorCard.retry_turn_stalled',
  tool_stalled_give_up: 'pages.chat.errorCard.retry_tool_stalled',
  tools_not_ready: 'pages.chat.errorCard.retry_tools_not_ready',
  kiro_profile_gone: 'pages.chat.errorCard.retry_kiro_profile_gone',
  kiro_no_answer: 'pages.chat.errorCard.retry_kiro_no_answer',
  mcp_settings_unread: 'pages.chat.errorCard.retry_mcp_settings_unread',
} as const satisfies Partial<Record<GatewayNoticeToken, string>>

const RESTORED_KEY = 'pages.chat.transientNotice.restored'
const INTERRUPTED_KEY = 'pages.chat.transientNotice.interrupted'

/**
 * Settled copy for a pending token whose cause is not the connection: a
 * throttle is an answer, not a dropped connection, so its card never reads
 * "Connection restored" or "Connection interrupted".
 */
const SETTLED_KEY = {
  transient_throttle_retrying: {
    answered: 'pages.chat.transientNotice.throttle_restored',
    failed: 'pages.chat.transientNotice.throttle_interrupted',
  },
  transient_throttle_resuming: {
    answered: 'pages.chat.transientNotice.throttle_restored',
    failed: 'pages.chat.transientNotice.throttle_interrupted',
  },
} as const satisfies Partial<Record<GatewayNoticeToken, { answered: string; failed: string }>>
const BACKEND_HICCUP_RESUME_KEY = 'pages.chat.errorCard.retry_backend_hiccup'

/**
 * Past-tense copy for a red row that asks the person to resume or retry a cut
 * turn, once the next turn is a Continue that has answered (`resumedAfter`): the
 * turn resumed, so the ask is done and the row only records what happened.
 */
const RECOVERED_KEY = {
  connection_lost_give_up: INTERRUPTED_KEY,
  transient_give_up: INTERRUPTED_KEY,
  transient_throttle_give_up: 'pages.chat.transientNotice.throttle_restored',
  turn_interrupted_restart: 'pages.chat.gatewayNotice.turn_interrupted_restart_recovered',
  turn_interrupted_close: 'pages.chat.gatewayNotice.turn_interrupted_close_recovered',
  session_busy_give_up: 'pages.chat.gatewayNotice.session_busy_recovered',
  turn_stalled_give_up: 'pages.chat.gatewayNotice.turn_stalled_recovered',
  tool_stalled_give_up: 'pages.chat.gatewayNotice.tool_stalled_recovered',
  tools_not_ready: 'pages.chat.gatewayNotice.tools_not_ready_recovered',
  kiro_no_answer: 'pages.chat.gatewayNotice.kiro_no_answer_recovered',
  mcp_settings_unread: 'pages.chat.gatewayNotice.mcp_settings_unread_recovered',
  sign_in_not_renewed: 'pages.chat.gatewayNotice.sign_in_not_renewed_recovered',
  organization_blocked: 'pages.chat.gatewayNotice.organization_blocked_recovered',
} as const satisfies Partial<Record<GatewayNoticeToken, string>>

/**
 * The turn-limit and never-started cards are COMPOSED by the gateway
 * (`turn_dispatch.py`): their English `content` is the channel/SSE/model
 * fallback, and the dashboard words the variable parts itself from STRUCTURED
 * args so no English fragment leaks into a localized card.
 *
 * - the limit phrase ("30-minute" / "1.5-hour") is a count + unit, worded with
 *   the plural keys below (`Intl.PluralRules` picks the form INSIDE the call —
 *   see `website/docs/i18n-catalog.md`, "Counts: never concatenate a plural
 *   suffix"), never handed over pre-worded;
 * - the remedy hint is one of two localized sentences chosen by `limit_scope`
 *   (the session's own limit vs the global setting), so the card's remedy is
 *   not the one English fragment in an otherwise-translated card;
 * - the never-started wait is a count of minutes, worded the same way;
 * - a dropped/discarded message's excerpt is quoted under a localized label;
 * - a harness's background task names what the harness's summary adds after the
 *   task (its exit code), and a retry the error category or HTTP status, each only
 *   when the row carries one; a category this build knows is a localized phrase, and
 *   another is shown as its own token, the English fallback.
 *
 * A pre-token row persisted on disk carries only its English capture groups
 * (`limit`, `hint`, `waited`, the ` Text: "…"` suffix) and no structured field,
 * so it keeps rendering those verbatim — the localization is for new rows.
 */
const TURN_LIMIT_PHRASE_KEY = {
  minute: 'pages.chat.gatewayNotice.turn_limit_minutes',
  hour: 'pages.chat.gatewayNotice.turn_limit_hours',
} as const
const TURN_LIMIT_HINT_KEY = {
  session: 'pages.chat.gatewayNotice.turn_timeout_hint_session',
  global: 'pages.chat.gatewayNotice.turn_timeout_hint_global',
} as const
const BACKGROUND_TURN_WAITED_KEY = 'pages.chat.gatewayNotice.background_turn_waited'
const SEND_EXCERPT_KEY = 'pages.chat.gatewayNotice.send_excerpt'
/** The retry categories Claude Code retries a request on (`SDKAssistantMessageError`). */
const RETRY_REASON_KEY: Readonly<Record<string, string>> = {
  rate_limit: 'pages.chat.gatewayNotice.harness_api_retry_rate_limit',
  overloaded: 'pages.chat.gatewayNotice.harness_api_retry_overloaded',
  server_error: 'pages.chat.gatewayNotice.harness_api_retry_server_error',
  cloud_credential_error: 'pages.chat.gatewayNotice.harness_api_retry_cloud_credential_error',
}
const RETRY_STATUS_KEY = 'pages.chat.gatewayNotice.harness_api_retry_status'
/**
 * Why a restart left a chat's batch items unstarted: the closed set the gateway sends
 * (`gateway_notice.BATCH_RESTART_UNSTARTED_REASONS`), each worded here. A reason this
 * build does not know reads as `other`.
 */
const BATCH_RESTART_REASON_KEY = {
  needs_person: 'pages.chat.gatewayNotice.batch_restart_reason_needs_person',
  hook: 'pages.chat.gatewayNotice.batch_restart_reason_hook',
  denied: 'pages.chat.gatewayNotice.batch_restart_reason_denied',
  held: 'pages.chat.gatewayNotice.batch_restart_reason_held',
  gate_error: 'pages.chat.gatewayNotice.batch_restart_reason_gate_error',
  close_only: 'pages.chat.gatewayNotice.batch_restart_reason_close_only',
  other: 'pages.chat.gatewayNotice.batch_restart_reason_other',
} as const
/** The reasons the chat's own new start meets too, so the card names closing alone
 *  (`gateway_notice.BATCH_RESTART_CLOSE_ONLY_REASONS`). */
const BATCH_RESTART_CLOSE_ONLY: ReadonlySet<string> = new Set(['denied', 'close_only'])
const BATCH_RESTART_CLOSE_ONLY_KEY = 'pages.chat.gatewayNotice.batch_restart_close_only'

/** The restart notice's reason, worded; `other` for a reason this build does not know. */
function batchRestartReason(args: Args): string {
  const reason = typeof args.reason === 'string' && Object.hasOwn(BATCH_RESTART_REASON_KEY, args.reason) ? args.reason : 'other'
  return i18nT(BATCH_RESTART_REASON_KEY[reason as keyof typeof BATCH_RESTART_REASON_KEY])
}

/** The restart notice: its count picks the plural form, and a close-only reason has no start remedy. */
function batchRestartCopy(args: Args, vars: Record<string, string>): string {
  const n = typeof args.count === 'number' ? args.count : Number(vars.count)
  const closeOnly = typeof args.reason === 'string' && BATCH_RESTART_CLOSE_ONLY.has(args.reason)
  return i18nT(closeOnly ? BATCH_RESTART_CLOSE_ONLY_KEY : COPY_KEY.batch_restart_unstarted, {
    ...vars,
    count: Number.isFinite(n) ? n : 0,
  })
}

/** A retry's reason: its category localized, an unknown one as its token, else its HTTP status. */
function retryReason(args: Args): string {
  const reason = typeof args.reason === 'string' ? args.reason : ''
  if (reason && Object.hasOwn(RETRY_REASON_KEY, reason)) return i18nT(RETRY_REASON_KEY[reason])
  if (reason) return reason.replace(/_/g, ' ')
  return typeof args.status === 'number' ? i18nT(RETRY_STATUS_KEY, { status: args.status }) : ''
}

/**
 * Word the variable parts a COMPOSED card carries, from its structured args,
 * and return them as interpolation vars for the frame copy. Returns the vars
 * unchanged for every other token, and for a legacy row that carries the old
 * English captures instead of the structured fields (keyed on their presence),
 * so the frame still interpolates those verbatim.
 */
function composedCardVars(token: GatewayNoticeToken, args: Args, vars: Record<string, string>): Record<string, string> {
  if (token === 'turn_timeout' || token === 'turn_timeout_native_pending') {
    const out = { ...vars }
    if (typeof args.limit_value === 'number' && (args.limit_unit === 'minute' || args.limit_unit === 'hour')) {
      out.limit = i18nT(TURN_LIMIT_PHRASE_KEY[args.limit_unit], { count: args.limit_value })
    }
    const scope = args.limit_scope === 'session' ? 'session' : 'global'
    // The frame abuts `{{hint}}` directly ("…stopped.{{hint}}"), so the leading
    // space lives here, not in the catalog value — a value with edge whitespace
    // is a fragment the source-string gate rejects.
    if (typeof args.limit_scope === 'string') out.hint = ` ${i18nT(TURN_LIMIT_HINT_KEY[scope])}`
    return out
  }
  if (token === 'background_job_memory_stopped' && typeof args.mb === 'number') {
    return { ...vars, mb: fmtNumber(args.mb) }
  }
  if (token === 'background_turn_abandoned' && typeof args.waited_minutes === 'number') {
    return { ...vars, waited: i18nT(BACKGROUND_TURN_WAITED_KEY, { count: args.waited_minutes }) }
  }
  if (token === 'harness_task_completed' || token === 'harness_task_failed' || token === 'harness_task_stopped') {
    // The frame abuts `{{detail}}` ("…: {{task}}{{detail}}"); the summary is the
    // harness's own text, so only its separator is added here.
    const detail = typeof args.detail === 'string' ? args.detail : ''
    return { ...vars, detail: detail ? ` — ${detail}` : '' }
  }
  if (token === 'batch_restart_unstarted') return { ...vars, reason: batchRestartReason(args) }
  if (token === 'harness_api_retry') {
    // The frame abuts `{{reason}}` ("…request{{reason}}, attempt…").
    const reason = retryReason(args)
    return { ...vars, reason: reason ? ` (${reason})` : '' }
  }
  if (token === 'send_dropped' || token === 'send_discarded') {
    // The structured arg is the BARE excerpt; a legacy row's `excerpt` is the
    // whole ` Text: "…"` suffix, told apart because it opens with that label.
    // The frame abuts `{{excerpt}}` ("…will not run.{{excerpt}}"), so the leading
    // space is added here rather than carried in the (edge-whitespace-free) key.
    const raw = typeof args.excerpt === 'string' ? args.excerpt : ''
    if (raw && !/^ Text: "/u.test(raw)) {
      return { ...vars, excerpt: ` ${i18nT(SEND_EXCERPT_KEY, { excerpt: raw })}` }
    }
  }
  return vars
}

type Args = Readonly<Record<string, unknown>>

interface Legacy {
  re: RegExp
  token: GatewayNoticeToken
  /** Terminal unless the row carries `kind = transient_retry`; then this pending token. */
  pendingWithRetryKind?: GatewayNoticeToken
  /**
   * True when this wording has Resume copy of its own (the closed "Backend
   * hiccup" give-up). Read by `resumeProseFor` only: the transcript resolver
   * words a token, not a wording.
   */
  hiccupResume?: true
}

/**
 * Rows persisted before their token existed carry only their English content and
 * are re-read from disk on every reload with no migration. ONE table recognises
 * every family's wording, pattern → token, and captures the values its copy
 * interpolates as named groups. A row WITH a token never consults it.
 *
 * The "Backend hiccup" wording is closed (nothing emits it), and classifies the
 * way its gateway did: a "retrying…" row has a recovery queued; a "recovering…"
 * row covers both outcomes and marks the re-queued one with
 * `meta.kind = transient_retry`; a "please retry." row is terminal.
 */
const LEGACY: readonly Legacy[] = [
  { re: /^⟳ Backend hiccup — retrying…$/u, token: 'transient_retrying' },
  { re: /^⟳ Backend hiccup — recovering…$/u, token: 'transient_give_up', pendingWithRetryKind: 'transient_resuming' },
  { re: /^⟳ Backend hiccup — please retry\.$/u, token: 'transient_give_up', hiccupResume: true },
  { re: /^⟳ Connection lost(?<detail> \(exit -?\d+\))? — retrying(?:…|\.\.\.)$/u, token: 'connection_lost_retrying' },
  { re: /^⟳ Connection lost(?<detail> \(exit -?\d+\))? — please retry\.$/u, token: 'connection_lost_give_up' },
  { re: /^⟳ Session busy — retrying…$/u, token: 'session_busy_retrying' },
  { re: /^⟳ Session busy — please retry\.$/u, token: 'session_busy_give_up' },
  { re: /^⟳ Recovering a stalled turn…$/u, token: 'turn_stalled_recovering' },
  { re: /^⟳ Turn stalled — please retry\.$/u, token: 'turn_stalled_give_up' },
  { re: /^⟳ Tool appeared stalled — recovering…$/u, token: 'tool_stalled_recovering' },
  { re: /^⟳ Tool appeared stalled — please retry\.$/u, token: 'tool_stalled_give_up' },
  // The gateway's fixed sentence for a send it refused before the turn: that row has no token.
  { re: /^Your organization's security settings are blocking Kiro\. If you're not on your organization's network or VPN, connect and try again\. If that doesn't help, ask your admin to allow Kiro\.$/u, token: 'organization_blocked' },
  { re: /^Session stuck(?<detail> \(exit -?\d+\))? — please start a new chat\.$/u, token: 'session_stuck' },
  {
    re: /^The agent process this chat shares kept restarting(?<detail> \(exit -?\d+\))? — please retry\.$/u,
    token: 'shared_runtime_restarting',
  },
  { re: /^⟳ The agent process this chat shares restarted — retrying…$/u, token: 'shared_runtime_retrying' },
  { re: /^This chat is open in another program(?<holder>.*)\. Your message waits up to 5 minutes for it to close there\.$/u, token: 'session_held_elsewhere' },
  { re: /^ℹ\uFE0F? The model returned nothing this turn\. Just send your message again to continue\.$/u, token: 'empty_turn_give_up' },
  {
    re: /^ℹ\uFE0F? The model returned nothing this turn \(automatic recovery was attempted\)\. Just send your message again to continue\.$/u,
    token: 'empty_turn_after_recovery',
  },
  {
    re: /^ℹ\uFE0F? The turn ended without a closing reply\. Send a message to continue from where it stopped — completed steps will not re-run\.$/u,
    token: 'empty_turn_after_work',
  },
  { re: /^ℹ\uFE0F? The model returned nothing twice — auto-continuing once\.$/u, token: 'empty_turn_continuing' },
  {
    re: /^ℹ\uFE0F? The model returned nothing — auto-continuing \(recovery (?<n>\d+) of (?<max>\d+)\)\.$/u,
    token: 'empty_turn_continuing',
  },
  { re: /^ℹ\uFE0F? The turn ended without a closing reply — continuing once from what already ran\.$/u, token: 'empty_turn_continuing_after_work' },
  {
    re: /^ℹ\uFE0F? The turn ended without a closing reply — continuing from what already ran \(recovery (?<n>\d+) of (?<max>\d+)\)\.$/u,
    token: 'empty_turn_continuing_after_work',
  },
  {
    re: /^ℹ\uFE0F? The context was compacted mid-turn and the response stopped there — continuing automatically\.$/u,
    token: 'compaction_continuing',
  },
  { re: /^ℹ\uFE0F? Kiro Agent did not reply to the workflow in this chat\.$/u, token: 'workflow_no_reply' }, // emoji-ok: the gateway's workflow no-reply notice
  {
    re: /^\u2139\uFE0F? The model returned an internal status instead of an answer, and the automatic continuation is unavailable or already spent\. Send your request again to get the answer\.$/u,
    token: 'provider_budget_artifact_give_up',
  },
  {
    re: /^⚠\uFE0F? Your account cannot use model '(?<rejected>[^']*)' — running on '(?<model>[^']*)' instead\.$/u,
    token: 'model_access_fallback',
  },
  {
    re: /^(?<model>\S+) isn't offered right now — this session is running on auto instead\. Pick another model from the composer, or leave it: your model choice is kept and will be used automatically once it's offered again\.$/u,
    token: 'model_unavailable',
  },
  { re: /^⚠\uFE0F? (?<primary>.+?) is throttled — running on (?<fallback>.+?) until .+? recovers\.$/u, token: 'model_throttled_fallback' },
  {
    re: /^⚠\uFE0F? (?<primary>.+?) keeps returning server errors — running on (?<fallback>.+?) until .+? recovers\.$/u,
    token: 'model_server_error_fallback',
  },
  { re: /^⟳ The agent lost this chat's session — reconnecting…$/u, token: 'session_reconnecting' },
  {
    re: /^❌ Could not reconnect this chat's session\. Send your message again, or start a new chat if this keeps happening\.$/u,
    token: 'session_reconnect_give_up',
  },
  { re: /^⟳ The agent could not load its cloud credentials — restarting it to load them again…$/u, token: 'credentials_reloading' },
  {
    re: /^The agent still could not load its cloud credentials after a restart\. Fix them first\. The provider said: (?<detail>.+) Then send your message again\.$/u,
    token: 'credentials_reload_failed',
  },
  {
    re: /^⟳ Preserved model reasoning no longer matches this conversation — rebuilding the model session from this chat and retrying once…$/u,
    token: 'reasoning_mismatch_rebuilding',
  },
  {
    re: /^⟳ The backend retained an image it can no longer process — restarting the model session without binary image history and continuing…$/u,
    token: 'image_history_restarting',
  },
  { re: /^ℹ\uFE0F? This chat got too big to send\. Images are removed to continue\.$/u, token: 'context_overflow_removing_images' }, // emoji-ok: the gateway's oversized-chat notice
  { re: /^ℹ\uFE0F? This chat got too big to send\. It is compacted to continue\.$/u, token: 'context_overflow_compacting' }, // emoji-ok: the gateway's oversized-chat notice
  {
    re: /^⟳ The backend keeps rejecting this conversation — restarting the model session and retrying \(this chat's messages are kept; the model rebuilds its working context from them\)…$/u,
    token: 'conversation_rejected_restarting',
  },
  { re: /^⟳ Compaction failed — retrying…$/u, token: 'compaction_retrying' },
  {
    re: /^Send a message to continue\. Compaction failed and ended this turn\.$/u,
    token: 'compaction_failed_turn_ended',
  },
  { re: /^⟳ Session reset — processing next message with conversation history$/u, token: 'session_reset_continuing' },
  { re: /^ℹ\uFE0F? Auto-continue cancelled — your message takes over\.$/u, token: 'auto_continue_cancelled_superseded' },
  {
    re: /^ℹ\uFE0F? Auto-continue cancelled — this chat moved to another session, nothing was run\.$/u,
    token: 'auto_continue_cancelled_rebound',
  },
  { re: /^ℹ\uFE0F? Auto-continue cancelled — the turn was stopped, nothing was run\.$/u, token: 'auto_continue_cancelled_stopped' },
  { re: /^ℹ\uFE0F? Model-fallback retry cancelled — this chat moved to another session\.$/u, token: 'fallback_retry_cancelled_rebound' },
  { re: /^ℹ\uFE0F? Model-fallback retry cancelled — your newer message runs instead\.$/u, token: 'fallback_retry_cancelled_superseded' },
  { re: /^ℹ\uFE0F? Model-fallback retry cancelled — the turn was stopped\.$/u, token: 'fallback_retry_cancelled_stopped' },
  { re: /^ℹ\uFE0F? Content-filter retry cancelled — this chat moved to another session\.$/u, token: 'filter_retry_cancelled_rebound' },
  { re: /^ℹ\uFE0F? Content-filter retry cancelled — your newer message runs instead\.$/u, token: 'filter_retry_cancelled_superseded' },
  { re: /^ℹ\uFE0F? Content-filter retry cancelled — the turn was stopped\.$/u, token: 'filter_retry_cancelled_stopped' },
  { re: /^ℹ\uFE0F? Session reconnect cancelled — nothing was run\.$/u, token: 'session_reconnect_cancelled' },
  { re: /^ℹ\uFE0F? Image-history recovery cancelled — nothing was run\.$/u, token: 'image_recovery_cancelled' },
  { re: /^ℹ\uFE0F? Model-session recovery cancelled — nothing was run\.$/u, token: 'model_session_recovery_cancelled' },
  {
    re: /^ℹ\uFE0F? The model wrote a tool call as plain text instead of making it, so nothing was run\. If this happens again in this chat, start a new chat \(or compact this one\): the text stays in this chat's context, so a plain re-send often repeats it\.$/u,
    token: 'tool_call_as_text',
  },
  {
    re: /^ℹ\uFE0F? The model wrote its last tool call as plain text instead of making it, so that call did not run — the (?<tool_calls>\d+) call\(s\) before it were attempted and may already have taken effect, so part of this turn may have landed and part did not\. Check what landed before re-sending\. If this happens again in this chat, start a new chat \(or compact this one\)\.$/u,
    token: 'tool_call_as_text_partial',
  },
  {
    re: /^ℹ\uFE0F? A tool call leaked into the reply text instead of executing, just before the context was compacted — that call did not run\. Any raw `<invoke>` text above is that leak, not a reply\.$/u,
    token: 'tool_call_leaked_at_compaction',
  },
  {
    re: /^⟳ The last tool call was refused for lack of gateway capacity — retrying it in (?<delay_secs>\d+)s \(attempt (?<attempt>\d+)\)\.$/u,
    token: 'capacity_retrying',
  },
  { re: /^ℹ\uFE0F? The capacity retry was cancelled — your message takes over\.$/u, token: 'capacity_retry_cancelled_superseded' },
  {
    re: /^ℹ\uFE0F? The capacity retry was cancelled — the turn was stopped, the call was not retried\.$/u,
    token: 'capacity_retry_cancelled_stopped',
  },
  {
    re: /^ℹ\uFE0F? The last tool call was refused for lack of gateway capacity and the automatic retries are spent \((?<attempt>\d+)\)\. Re-send the request once the gateway has capacity\.$/u,
    token: 'capacity_retries_spent',
  },
  {
    re: /^ℹ\uFE0F? The model ended after saying it would act but didn't\. Auto-continue is skipped under auto-approve mode — re-send your request to carry it out\.$/u,
    token: 'intent_without_action_auto_approve',
  },
  {
    re: /^ℹ\uFE0F? The model ended after saying it would act but didn't — auto-continuing once\.$/u,
    token: 'intent_without_action_continuing',
  },
  {
    re: /^ℹ\uFE0F? The model again ended after saying it would act but didn't\. The one automatic retry is already spent — send the request again to perform the action\.$/u,
    token: 'intent_without_action_spent',
  },
  {
    re: /^ℹ\uFE0F? The model incorrectly stopped after read-only preparation — retrying your request once\.$/u,
    token: 'read_only_stop_retrying',
  },
  {
    re: /^ℹ\uFE0F? This turn ended after the model said work was still in progress\. No further main-agent steps run from this completed turn unless a Stop hook explicitly requests a bounded continuation\. Separately shown subagents or monitor loops, if any, continue on their own; otherwise send a message to resume\.$/u,
    token: 'work_in_progress_ended',
  },
  {
    re: /^ℹ\uFE0F? The reply says the agent will follow up later, but this turn set up no monitor, scheduled job or background run, and no monitor is running on this session — so nothing will wake it to send that update\. Send a message when you want it, or ask the agent to set up a monitor\.$/u,
    token: 'deferred_followup',
  },
  {
    re: /^ℹ\uFE0F? Memory is still being prepared after the gateway restart\. Queued messages will run when it is ready\.$/u,
    token: 'memory_preparing',
  },
  {
    re: /^📌 Agent switch to (?<agent>.+?) was blocked — this thread is pinned to (?<member>.+?)\. The next turn restarts on the pinned crew\.$/u,
    token: 'agent_switch_blocked_pinned',
  },
  {
    // The first wording is what older transcripts stored; keep matching it.
    re: /^📌 Agent switch to (?<agent>.+?) was blocked — this chat is in (?:Crew Mode, which stays on its conductor\. The next turn restarts on the conductor|conductor mode, which stays on its own agent\. The next turn restarts on that agent)\.$/u,
    token: 'agent_switch_blocked_crew_mode',
  },
  {
    re: /^📌 Agent switch to (?<agent>.+?) was blocked — this chat is linked to a Slack channel served by (?<channel_agent>.+?)\. The next turn restarts on that agent\.$/u,
    token: 'agent_switch_blocked_channel',
  },
  {
    re: /^⚠ A message from a Slack channel was not run: this session's agent is not the agent that channel uses\.$/u,
    token: 'channel_message_not_run',
  },
  { re: /^This thread's crew name cannot be dispatched\. Rename or recreate the Crew Member\.$/u, token: 'crew_name_undispatchable' },
  { re: /^This thread's crew name cannot be dispatched\. Rename or recreate the Bot\.$/u, token: 'crew_name_undispatchable' },
  {
    re: /^This code channel's worktree is not ready, so the message was not run\. Send it again in a moment\.$/u,
    token: 'code_channel_worktree_not_ready',
  },
  {
    re: /^This chat ran on a remote crew and is read-only now\. Open the crew's own session to keep going\.$/u,
    token: 'remote_crew_read_only',
  },
  {
    re: /^This cron run's transcript can be read here but not replied to\. Start a new chat to follow up on it\.$/u,
    token: 'cron_run_read_only',
  },
  {
    re: /^⚠\uFE0F? Archiving this tab failed after its running turn was cancelled\. The tab was kept, but that turn did not finish -- re-send to continue\.$/u,
    token: 'archive_failed_turn_cancelled',
  },
  {
    re: /^ℹ\uFE0F? Automatic retry was skipped because the fallback model \(`agent\.refusal_fallback_model`\) is the same as your current model — retrying the same model hits the same filter\. Pick a different model for the fallback to retry automatically\.$/u,
    token: 'refusal_fallback_same_model',
  },
  {
    re: /^⚠\uFE0F? Queued message dropped: (?<change>.+?) after it was queued, so the authorization that admitted it no longer holds\.$/u,
    token: 'queued_message_dropped',
  },
  {
    re: /^⚠\uFE0F? Message you sent to (?<target>.+?) was dropped before it ran: (?<change>.+?) after it was queued, so the authorization that admitted it no longer holds\. It was not delivered and will not run\.(?<excerpt>.*)$/u,
    token: 'send_dropped',
  },
  {
    re: /^⚠\uFE0F? Message you sent to (?<target>.+?) was discarded before it ran: (?<reason>.+?)\. It was not delivered and will not run\.(?<excerpt>.*)$/u,
    token: 'send_discarded',
  },
  {
    re: /^This chat's agent failed to start (?<failures>\d+) times in a row, so it will not be started again in the background\. Send a message to try again\. Last error: (?<detail>.+)$/u,
    token: 'eager_spawn_stopped',
  },
  {
    re: /^⚠\uFE0F? This message failed before it started\. The gateway log has the details\.$/u,
    token: 'turn_failed_before_start',
  },
  {
    re: /^⚠\uFE0F? `(?<command>.+?)` failed\. The gateway log has the details\.$/u,
    token: 'local_command_failed_before_start',
  },
  {
    re: /^permission auto-rejected \(stranded between turns\): (?<tool>[\s\S]*)$/u,
    token: 'permission_auto_rejected_stranded',
  },
  {
    re: /^permission auto-rejected \(missing security context\): (?<tool>[\s\S]*)$/u,
    token: 'permission_auto_rejected_no_security_context',
  },
  {
    re: /^\u26A0\uFE0F? This turn hit the agent's step limit \(the most model requests one turn can make\), so it stopped before it finished\. Send a message to continue from where it stopped — completed steps will not re-run\.$/u,
    token: 'turn_step_limit',
  },
  {
    re: /^⏱\uFE0F? This turn hit the (?<limit>.+?) limit and was stopped\. Work already written to disk is still there — nothing was rolled back\. Send a message to continue from where it stopped\.(?<hint>.*)$/u,
    token: 'turn_timeout',
  },
  {
    re: /^⏱\uFE0F? This turn hit the (?<limit>.+?) limit\. The native agent did not acknowledge the stop request, so its previous tool may still be finishing\. Do not resume this session until it becomes idle\. Work already written to disk is still there — nothing was rolled back\.(?<hint>.*)$/u,
    token: 'turn_timeout_native_pending',
  },
  {
    re: /^⏱\uFE0F? This turn never started: it waited (?<waited>.+?) for a free background-turn slot and gave up\. Nothing ran and nothing was rolled back; the next message or loop cycle starts a new turn\. If turns keep queueing at the cap, raise `dashboard\.max_background_turns`\.$/u,
    token: 'background_turn_abandoned',
  },
  {
    re: /^This crew's turn never started: it waited for a free background-turn slot and gave up\. Nothing ran and nothing was rolled back\. The crew gets another turn on its next signal or idle cycle; raise `dashboard\.max_background_turns` if the fleet is queueing at the cap\.$/u,
    token: 'crew_turn_no_permit',
  },
  {
    re: /^This turn was interrupted when the app restarted\. (?:Review the partial output above, then resume|Resume) to continue\.$/u,
    token: 'turn_interrupted_restart',
  },
  {
    re: /^This turn was interrupted when its chat was closed\. Review the partial output above, then resume to continue\.$/u,
    token: 'turn_interrupted_close',
  },
  {
    re: /^capability_tool_limits_unsupported: This (?:crew member's|Bot's) saved capabilities turn off single tools on an MCP server\. The backend its chats run on \((?<setting>[^)]*)\) cannot turn off single tools, so they would be on\. On the member's Capabilities page, turn the whole server off or turn those tools back on, then start a new chat\.$/u,
    token: 'capability_tool_limits_unsupported',
  },
  {
    re: /^Resource subscription (?<subscription>\S+) on (?<server>.+?) reached its (?<limit>\d+) wakes for (?<day>\S+) \(UTC\) and is paused until the next UTC day\. Updates meanwhile are folded into one wake after the pause\.$/u,
    token: 'resource_wake_budget_paused',
  },
  {
    re: /^Paste the command's output into your message if the agent needs it\.$/u,
    token: 'terminal_output_not_queued_full',
  },
  {
    re: /^Paste the output yourself if the agent needs it\. It looked like a password or key\.$/u,
    token: 'terminal_output_not_queued_secret',
  },
  {
    re: /^The agent can't see this command's output\. Paste it into your message if the agent needs it\.$/u,
    token: 'terminal_output_not_read',
  },
  {
    re: /^The agent gets this command's output with your next message\.$/u,
    token: 'terminal_output_waiting',
  },
  {
    re: /^A webhook message is waiting because the webhook settings can't be read\. It runs when they can be read again\.$/u,
    token: 'webhook_message_waiting',
  },
  {
    re: /^A worker was stopped, but this is not saved yet\. If its work starts again after a restart, stop it\.$/u,
    token: 'worker_stop_unsaved',
  },
  {
    re: /^A queued message was removed, but this is not saved yet\. If it runs after a restart, stop it\.$/u,
    token: 'queue_removal_unsaved',
  },
  {
    re: /^New messages in this chat are not saved\. Start a new chat to write messages that are saved\.$/u,
    token: 'chat_not_saved',
  },
  {
    re: /^New messages in this chat are not saved\. Copy what you want to keep\.$/u,
    token: 'bot_chat_not_saved',
  },
  {
    re: /^This bot failed your program's request \(ref: (?<ref>[^)]*)\) and won't retry\. Check what it already did, then have your program send it again\.$/u,
    token: 'program_wake_failed',
  },
  {
    re: /^Your answer to “(?<title>.+)” did not reach this bot, and this chat could not be saved\. Check free disk space in Settings > Developer > System, then answer again when the card is back\.$/u,
    token: 'decision_card_save_failed',
  },
]

/**
 * The lead a notice may open with. Older gateways baked a status glyph into the
 * text (U+2139 info, U+26A0 warning, U+26D4 no-entry, U+274C cross, U+27F3
 * retry, U+1F4CC pin, U+23F1 stopwatch); current ones write a word (`Note:`,
 * `Warning:`, `Blocked:`, `Error:`, `Stopped:`) or nothing. The table above is
 * written in the glyph form, so the table and the content are both matched with
 * the lead removed, and one row reads every spelling: saved history keeps the
 * glyph forever.
 */
const NOTICE_LEAD_RE =
  /^(?:(?:\u2139|\u26A0|\u26D4|\u274C|\u27F3|\u{1F4CC}|\u23F1)\uFE0F*\s*|(?:Note|Warning|Blocked|Error|Stopped):\s*)/u
const SOURCE_LEAD_RE = /^\^(?:\u2139|\u26A0|\u26D4|\u274C|\u27F3|\u{1F4CC}|\u23F1)(?:\\uFE0F\?)? /u
const LEGACY_LEADLESS: readonly Legacy[] = LEGACY.map(entry => ({
  ...entry,
  re: new RegExp(entry.re.source.replace(SOURCE_LEAD_RE, '^'), entry.re.flags),
}))

/** `content` without its lead glyph or lead word, if it has one. */
export function stripNoticeLead(content: string): string {
  return content.replace(NOTICE_LEAD_RE, '')
}

/**
 * The KAS signed-out sentences a row carries without their token: rows stored
 * before the token existed, and side-panel rows. Fixed text, so they are matched
 * as text: the bare sentence, the relay-led one, and the one led by "KAS runs on
 * Kiro Crew's own engine" with or without its reason, each in the older "start a
 * new chat" ending and the current "send your message again" one.
 */
/** The route a token-less KAS signed-out row names (`''` for none), or null when it is not one. */
function legacyKasSignedOutRoute(content: string): '' | 'relay' | 'bundle' | null {
  // Stored English matched in place, not held in constants: it is wire text the
  // row carries, never shown here (the token's catalog copy is).
  if (!content.endsWith(', then start a new chat.') && !content.endsWith(', then send your message again.')) return null
  const head = content.slice(0, content.lastIndexOf(', then '))
  // The path names where the card was when the row was stored: its own Kiro
  // account tab now, the Kiro Agent row before that, the harness tab before that.
  const lead = /^(?<lead>.*?)Not signed in to Kiro\. Sign in from Settings → (?:Kiro account|Agent Harness → (?:Kiro Agent → )?Kiro sign-in)$/u
    .exec(head)?.groups?.lead
  if (lead === undefined) return null
  if (lead === '') return ''
  if (lead === "KAS runs through kiro-cli's relay. ") return 'relay'
  return lead.startsWith("KAS runs on Kiro Crew's own engine") && lead.endsWith('. ') ? 'bundle' : null
}

interface Shape {
  token: GatewayNoticeToken
  args: Args
  hiccupResume?: true
}

function isToken(value: unknown): value is GatewayNoticeToken {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(NOTICE_FAMILIES, value)
}

function legacyShape(raw: string, m?: ChatMessage): Shape | null {
  const content = stripNoticeLead(raw)
  for (const entry of LEGACY_LEADLESS) {
    const match = entry.re.exec(content)
    if (!match) continue
    const token = entry.pendingWithRetryKind && m && isRetryNotice(m) ? entry.pendingWithRetryKind : entry.token
    // A tool-limits row from before the token names no bot, so it reads as
    // `picked` the way `toolLimitsArgs` reads a token row with no `member`. In a
    // bot's own chat the renderer fills `member` in, and the row is the bot's.
    const member = (m?.meta as { member?: unknown } | undefined)?.member
    const picked = token === 'capability_tool_limits_unsupported' && !member ? { picked: 1 } : {}
    return { token, args: { ...(match.groups ?? {}), ...picked }, hiccupResume: entry.hiccupResume }
  }
  const route = legacyKasSignedOutRoute(content)
  if (route === null) return null
  return { token: 'kas_signed_out', args: route ? { route } : {} }
}

function shapeOf(m: ChatMessage): Shape | null {
  const meta = m.meta as { notice?: unknown; notice_args?: unknown } | undefined
  const token = meta?.notice
  const shape: Shape | null = isToken(token)
    ? {
        token,
        args: token === 'capability_tool_limits_unsupported'
          ? toolLimitsArgs(m.meta) ?? {}
          : meta?.notice_args && typeof meta.notice_args === 'object' ? (meta.notice_args as Args) : {},
      }
    : legacyShape((m.content ?? '').trim(), m)
  if (!shape || NOTICE_FAMILIES[shape.token].role !== m.role) return null
  return shape
}

/** Interpolation values for a family's copy, normalized from the row's args. */
function copyVars(args: Args): Record<string, string> {
  const vars: Record<string, string> = {}
  for (const [k, v] of Object.entries(args)) {
    if (typeof v === 'string' || typeof v === 'number') vars[k] = String(v)
  }
  // `detail` is the process exit code, ` (exit N)`, or nothing.
  if (vars.detail === undefined) vars.detail = vars.exit_code !== undefined ? ` (exit ${vars.exit_code})` : ''
  return vars
}

/** Resume-worded copy for a shape whose row offers Resume, or undefined when it has none. */
function resumeTextOf({ token, args, hiccupResume }: Shape): string | undefined {
  if (hiccupResume) return i18nT(BACKEND_HICCUP_RESUME_KEY, copyVars(args))
  if (!(token in RESUME_KEY)) return undefined
  return i18nT(RESUME_KEY[token as keyof typeof RESUME_KEY], copyVars(args))
}

/** `install_removed` when no restart can run from this gateway. */
const INSTALL_REMOVED_QUIT_KEY = 'pages.chat.gatewayNotice.install_removed_quit'

/** True when *m* is an `install_removed` start refusal whose gateway said a
 *  restart from it can run (`notice_args.restart === 1`): only then does the
 *  card offer its restart button. */
export function installRemovedCanRestart(m: ChatMessage): boolean {
  const shape = shapeOf(m)
  return shape?.token === 'install_removed' && shape.args.restart === 1
}

/** True when *m* is a tool-limits refusal for a chat whose next new chat starts on
 *  the Settings harness (`picked`, or a row that names no bot: `toolLimitsArgs`),
 *  so its card opens Settings → Agent Harness. */
export function toolLimitsOpensHarnessSetting(m: ChatMessage): boolean {
  const shape = shapeOf(m)
  return shape?.token === 'capability_tool_limits_unsupported' && shape.args.picked === 1
}

function copyOf({ token, args }: Shape): string {
  const vars = composedCardVars(token, args, copyVars(args))
  if (token in COUNTED_KEY && vars.n !== undefined && vars.max !== undefined) {
    return i18nT(COUNTED_KEY[token as keyof typeof COUNTED_KEY], vars)
  }
  if (token === 'eager_spawn_stopped' || token === 'tool_call_as_text_partial') {
    // The count sits mid-sentence ("failed to start N times", "N earlier calls"),
    // and its noun agrees with it grammatically (ru: раз / раза / раз). Pass a
    // numeric `count` so the catalog's plural keys pick the form — a bare
    // number in one fixed form reads "3 раз" in Russian. `count` must be a
    // number: a legacy row carries it as a captured string, so coerce.
    const arg = token === 'eager_spawn_stopped' ? 'failures' : 'tool_calls'
    const n = typeof args[arg] === 'number' ? args[arg] : Number(vars[arg])
    if (Number.isFinite(n)) return i18nT(COPY_KEY[token], { ...vars, count: n })
  }
  if (token === 'kas_signed_out') return withKasRoute(args, i18nT(COPY_KEY[token], vars))
  if (token === 'batch_restart_unstarted') return batchRestartCopy(args, vars)
  // Another session's message: its sender is told on its own transcript, so
  // this chat's notice names no resend step.
  if (token === 'queued_message_dropped' && args.from_session === 1) {
    return i18nT('pages.chat.gatewayNotice.queued_message_dropped_other_session', vars)
  }
  if (token === 'capability_tool_limits_unsupported') return toolLimitsCopy(args, vars)
  // No restart can run from this gateway (`restart: 0`): the one step left is
  // to quit and open the app again. A row from before the flag has none and
  // keeps the restart sentence.
  if (token === 'install_removed' && args.restart === 0) return i18nT(INSTALL_REMOVED_QUIT_KEY, vars)
  // No part of the reply is in the chat (`partial: 0`), so there is none to review.
  if (token === 'turn_interrupted_restart' && args.partial === 0) return i18nT(RECOVERED_KEY[token], vars)
  if (token in MCP_AUTH_BLOCKED_IDP_KEY) return mcpAuthBlockedCopy(token as keyof typeof MCP_AUTH_BLOCKED_IDP_KEY, args)
  return i18nT(COPY_KEY[token], vars)
}

/**
 * The `capability_tool_limits_unsupported` row's copy, naming no harness. A chat
 * that picked its own harness keeps it, so the bot's setting is no fix there
 * (`picked`). The card names the harnesses that can (`toolLimitsNamedText`).
 */
function toolLimitsCopy(args: Args, vars: Record<string, string>): string {
  return args.picked === 1
    ? i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported_picked', vars)
    : i18nT(COPY_KEY.capability_tool_limits_unsupported, vars)
}

/** The `notice_args` of a tool-limits row's *meta*, or undefined on any other row.
 *  A row that names no bot (`meta.member`) is read as `picked`: only a bot's chat
 *  follows a bot's setting, and a row from before `picked` and `member` names
 *  neither, so it gets the Agent Harness step and button. */
function toolLimitsArgs(meta: ChatMessage['meta']): Args | undefined {
  const m = meta as { notice?: unknown; notice_args?: unknown; member?: unknown } | undefined
  if (m?.notice !== 'capability_tool_limits_unsupported') return undefined
  const args = m.notice_args && typeof m.notice_args === 'object' ? (m.notice_args as Args) : {}
  return m.member ? args : { ...args, picked: 1 }
}

/** The stored ids of the harnesses that can apply a tool-limits row's limits
 *  (`notice_args.harnesses`, a JSON list); empty on any other row and on a row
 *  from before the list. */
export function toolLimitsHarnessIds(meta: ChatMessage['meta']): string[] {
  const raw = toolLimitsArgs(meta)?.harnesses
  if (typeof raw !== 'string') return []
  try {
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter((s): s is string => typeof s === 'string' && s !== '') : []
  } catch {
    return []
  }
}

/** A tool-limits row's copy naming *names* (joined "A, B, or C" in the reader's
 *  language), or undefined when *names* is empty or *meta* is no such row's. */
export function toolLimitsNamedText(meta: ChatMessage['meta'], names: readonly string[]): string | undefined {
  const args = toolLimitsArgs(meta)
  if (!args || !names.length) return undefined
  const vars = { ...copyVars(args), harnesses: fmtList(names, { type: 'disjunction' }) }
  return args.picked === 1
    ? i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported_picked_named', vars)
    : i18nT('pages.chat.gatewayNotice.capability_tool_limits_unsupported_named', vars)
}

/** The organization rows' copy when the row names its identity provider. The
 *  client-secret rows have no identity provider, so they map to their own key. */
const MCP_AUTH_BLOCKED_IDP_KEY = {
  mcp_client_secret_needed_single: null,
  mcp_client_secret_needed_several: null,
  mcp_client_credentials_secret_needed_single: null,
  mcp_client_credentials_secret_needed_several: null,
  mcp_organization_sign_in_needed_single: 'pages.chat.gatewayNotice.mcp_organization_sign_in_needed_single_idp',
  mcp_organization_sign_in_needed_several: 'pages.chat.gatewayNotice.mcp_organization_sign_in_needed_several_idp',
} as const satisfies Partial<Record<GatewayNoticeToken, string | null>>

/**
 * The copy of an MCP server row that waits for a client secret or the
 * organization sign-in (`chat_turn/mcp_auth_blocked_notice.py`). `servers` is a
 * JSON list of the names shown, joined in the reader's language with the count
 * `more` leaves out; `idp` picks the wording that names the identity provider.
 */
function mcpAuthBlockedCopy(token: keyof typeof MCP_AUTH_BLOCKED_IDP_KEY, args: Args): string {
  let servers: string[] = []
  try {
    const parsed: unknown = typeof args.servers === 'string' ? JSON.parse(args.servers) : []
    if (Array.isArray(parsed)) servers = parsed.filter((s): s is string => typeof s === 'string' && s !== '')
  } catch {
    servers = []
  }
  const more = typeof args.more === 'number' && args.more > 0 ? args.more : 0
  const names = fmtList([...servers, more ? i18nT('pages.chatPage.mcp_sign_in_needed_more', { count: more }) : ''])
  const idp = typeof args.idp === 'string' ? args.idp : ''
  const withIdp = MCP_AUTH_BLOCKED_IDP_KEY[token]
  return i18nT(idp && withIdp ? withIdp : COPY_KEY[token], { names, idp })
}

/**
 * *message* led by the route the KAS engine took, in plain words, when the row
 * names one, where the row is shown as text. The sign-in prompts with a button
 * name no route (the recorded decision on signed-out sign-in prompts).
 */
function withKasRoute(args: Args, message: string): string {
  const route =
    args.route === 'relay'
      ? i18nT('pages.chat.gatewayNotice.kas_route_relay')
      : args.route === 'bundle'
        ? i18nT('pages.chat.gatewayNotice.kas_route_bundle')
        : ''
  return route ? i18nT('pages.chat.gatewayNotice.kas_route_lead', { route, message }) : message
}

/**
 * True for a PENDING link of the transient-5xx ladder — the gateway has already
 * re-queued the turn and nothing is asked of the person. A crewmate's chat
 * drops these rows (`components/chat/crewmateBubbles`): routine recovery is the
 * runtime's own machinery, and a patrolling crewmate otherwise stacks one
 * "Connection restored" card per retried wake with no message of its own
 * between them. The terminal give-up is NOT pending: it is the one shape where
 * the person must act, and it keeps drawing everywhere.
 */
export function isPendingTransientNotice(m: ChatMessage): boolean {
  if (m.role !== 'error') return false
  const shape = shapeOf(m)
  return shape !== null && NOTICE_FAMILIES[shape.token].card === 'pending'
}

/** True for the row that says an owner's program wake failed and is not run again. */
export function isProgramWakeFailed(m: ChatMessage): boolean {
  return m.role === 'error' && shapeOf(m)?.token === 'program_wake_failed'
}

export type GatewayNotice =
  | {
      /**
       * Drawn as a soft NoticeCard in the given tone: a pending retry the
       * gateway already queued (warn while pending; info once the recovery
       * window has closed, reading "restored" or "interrupted"), or a routine
       * notice row.
       */
      card: 'notice'
      text: string
      tone: NoticeTone
    }
  | {
      /**
       * The person has to act (or the family keeps its red card): the row keeps
       * the ErrorCard, and with it the Continue affordance the host may attach.
       * `resumeText` is the same notice worded for a row that offers Resume.
       */
      card: 'error'
      text: string
      resumeText?: string
    }

/** How THIS recovery ended, as far as the transcript below the notice shows. */
type Outcome = 'answered' | 'failed' | 'pending'

/**
 * Scan the rows after this notice, within THIS recovery only.
 *
 * - `answered`: an assistant (or live streaming) row proves the model answered
 *   again.
 * - `failed`: the window closed without an answer: an `error` row that is
 *   neither a pending link of the same ladder nor another re-queued recovery
 *   row (`kind: transient_retry`), such as the terminal give-up or any other ❌.
 * - `pending`: no row has decided the outcome yet. A `user` row stops the scan
 *   without settling: a message typed during the backoff is written at send
 *   time while the re-queued replay still runs, so it proves neither outcome.
 *
 * Other roles (tool, notice…) are transparent, and so is a sub-agent card the
 * gateway wrote (`isGatewaySubagentCard`), which is no reply.
 */
function outcomeAfter(messages: readonly ChatMessage[], index: number): Outcome {
  for (let j = index + 1; j < messages.length; j++) {
    const row = messages[j]
    if (isGatewaySubagentCard(row)) continue
    const r = row.role
    if (r === 'assistant' || r === 'streaming') return 'answered'
    if (r === 'user') return 'pending'
    if (r === 'error') {
      const later = shapeOf(row)
      if (later && NOTICE_FAMILIES[later.token].card === 'pending') continue
      if (isRetryNotice(row)) continue
      return 'failed'
    }
  }
  return 'pending'
}

/**
 * The newest attempt of the run this row leads: a Resume press and the same
 * notice again fold into one card drawn on the first row (`errorRuns.ts`), so
 * the card is judged by what followed its last attempt.
 */
function newestAttempt(m: ChatMessage, messages: readonly ChatMessage[], index: number): number {
  const key = errorNoticeRunKey(m)
  if (key === null) return index
  let newest = index
  for (let j = index + 1; j < messages.length; j++) {
    if (isResumePress(messages[j])) continue
    if (errorNoticeRunKey(messages[j]) !== key) break
    newest = j
  }
  return newest
}

/**
 * Whether the next turn after this row (after its run's newest attempt) is a
 * Continue (`[Continue — requested by the user]`, or `[Continue — automatic]`
 * from the resume after a restart) and the model has answered it. Any other turn
 * first, an answer with no Continue above it included (a job's end, a
 * check-in), or another failure, decides no.
 */
function resumedAfter(m: ChatMessage, messages: readonly ChatMessage[], index: number): boolean {
  for (let j = newestAttempt(m, messages, index) + 1; j < messages.length; j++) {
    const row = messages[j]
    if (isResumePress(row)) return outcomeAfter(messages, j) === 'answered'
    if (isGatewaySubagentCard(row)) continue
    if (row.role === 'assistant' || row.role === 'streaming' || row.role === 'error' || opensTurn(row)) return false
  }
  return false
}

/**
 * Whether a model turn after this row wrote an answer. `turn_stats` marks one: a
 * local command's reply, a job's end and a system notice carry none, and a turn
 * still streaming has none yet.
 */
function modelAnsweredAfter(messages: readonly ChatMessage[], index: number): boolean {
  return messages.slice(index + 1).some(m => m.role === 'assistant' && !!m.meta?.turn_stats && !!m.content?.trim())
}

/**
 * True for a KAS signed-out row: the one whose fix is Kiro Crew's own sign-in.
 * Not the launcher form, whose fix is kiro-cli's login (no token is stamped).
 */
export function isKasSignedOut(m: ChatMessage): boolean {
  return shapeOf(m)?.token === 'kas_signed_out'
}

/** True for the row of a chat whose chosen Kiro profile was deleted. */
export function isKiroProfileGone(m: ChatMessage): boolean {
  return shapeOf(m)?.token === 'kiro_profile_gone'
}

/**
 * What makes two red notice rows the SAME failure, so a run of them draws as
 * one card (`errorRuns.ts`): the token and the values its copy reads. `null`
 * for any other row, and for one whose `kind` or `code` gives it a card of its
 * own (a sign-in, a usage limit, a turn limit), whose actions belong to it.
 */
export function errorNoticeRunKey(m: ChatMessage): string | null {
  const meta = m.meta as { kind?: unknown; code?: unknown } | undefined
  if (m.role !== 'error' || m.kind || meta?.kind || meta?.code) return null
  const shape = shapeOf(m)
  if (!shape || NOTICE_FAMILIES[shape.token].card !== 'error') return null
  return `${shape.token} ${JSON.stringify(shape.args)}`
}

/**
 * Resolve a gateway status row into localized copy, or null when the row is not
 * one (any other row keeps its verbatim prose).
 *
 * A pending row is tense-aware. The gateway appends nothing when the re-queued
 * turn succeeds, so on its own the row would read "retrying…" in a transcript
 * whose answer already sits below it; when a later assistant row exists WITHIN
 * the same recovery the same card reads "Connection restored" instead. A later
 * ERROR row never settles it to "restored" — the ladder may have given up — and
 * it CLOSES the window: the card settles to a muted, past-tense "Connection
 * interrupted", and an answer to a later, unrelated turn never flips it to
 * "restored". A new user turn stops the scan without settling either way (see
 * `outcomeAfter`). A red row that asks for a resume or a retry
 * (`RECOVERED_KEY`) settles to its muted past-tense line, with no ask, once a
 * Continue below it has answered (`resumedAfter`), and a signed-out or
 * deleted-profile row once a later turn has (`modelAnsweredAfter`). Every other family never settles.
 */
export function resolveGatewayNotice(
  m: ChatMessage,
  messages: readonly ChatMessage[],
  index: number,
): GatewayNotice | null {
  if (m.role !== 'error' && m.role !== 'notice') return null
  const shape = shapeOf(m)
  if (!shape) return null
  const family: Family = NOTICE_FAMILIES[shape.token]
  if (family.card === 'notice') return { card: 'notice', text: copyOf(shape), tone: family.tone ?? 'info' }
  if (family.card === 'error') {
    // Kiro answered since, so the sign-in this row asks for is done.
    if (shape.token === 'kas_signed_out' && modelAnsweredAfter(messages, index)) {
      return { card: 'notice', text: i18nT('pages.chat.errorCard.signed_out_settled'), tone: 'info' }
    }
    if (shape.token === 'kiro_profile_gone' && modelAnsweredAfter(messages, index)) {
      return { card: 'notice', text: i18nT('pages.chat.gatewayNotice.kiro_profile_gone_settled'), tone: 'info' }
    }
    const recovered = shape.token in RECOVERED_KEY ? RECOVERED_KEY[shape.token as keyof typeof RECOVERED_KEY] : undefined
    // Its text says to connect and try again: a new message is a try as well as a Resume.
    const tried = shape.token === 'organization_blocked' && modelAnsweredAfter(messages, index)
    if (recovered && (tried || resumedAfter(m, messages, index))) {
      return { card: 'notice', text: i18nT(recovered), tone: 'info' }
    }
    // Worded by token alone: a wording's own Resume copy is for `resumeProseFor`.
    const resumeText = resumeTextOf({ token: shape.token, args: shape.args })
    return { card: 'error', text: copyOf(shape), ...(resumeText ? { resumeText } : {}) }
  }
  const outcome = outcomeAfter(messages, index)
  const settled = shape.token in SETTLED_KEY ? SETTLED_KEY[shape.token as keyof typeof SETTLED_KEY] : undefined
  if (outcome === 'answered') return { card: 'notice', text: i18nT(settled?.answered ?? RESTORED_KEY), tone: 'info' }
  if (outcome === 'failed') return { card: 'notice', text: i18nT(settled?.failed ?? INTERRUPTED_KEY), tone: 'info' }
  return { card: 'notice', text: copyOf(shape), tone: 'warn' }
}

/**
 * Resume-worded copy for gateway retry prose, or `null` for anything else. Reads
 * the same legacy table, so a row the resolver did not see (a host passing raw
 * content straight to `ErrorCard`) still speaks the Resume verb.
 */
export function resumeProseFor(content: string): string | null {
  const shape = legacyShape(content)
  return shape ? (resumeTextOf(shape) ?? null) : null
}

/**
 * The agent a no-tools notice row names, or `null` for any other row. The row is
 * the `agent_no_tools` family (`dashboard/agent_no_tools_notice.py`): its own
 * renderer adds the link to that agent's page, so it is matched on the token and
 * never on its words.
 */
export function agentNoToolsAgent(m: ChatMessage): string | null {
  const shape = m.role === 'notice' ? shapeOf(m) : null
  if (shape?.token !== 'agent_no_tools') return null
  return typeof shape.args.agent === 'string' && shape.args.agent ? shape.args.agent : null
}
