"""Wire tokens for the status rows the chat gateway appends to a transcript.

A gateway status row (a recovery ``error`` card, an empty-turn ``notice``, a
model-fallback ``notice``) keeps its English sentence as ``content``: channel
mirrors, SSE readers, an older frontend and the model itself read that text
verbatim. The dashboard does not. It reads ``meta["notice"]`` and renders
localized copy keyed on the token (``website/src/pages/chat/gatewayNotice.ts``),
and ``meta["notice_args"]`` carries the values that copy interpolates (a model
id, an exit code, a recovery count).

One namespace covers every family. The transient-5xx tokens
(``TRANSIENT_NOTICE_*`` in ``chat_utils``) ride the same ``meta["notice"]`` field
and join the same frontend table. ``test/test_transient_notice_parity.py``
discovers every ``*_NOTICE_*`` token in both modules and pins it against that
table, so a token added on one side only fails there rather than silently
rendering raw English. The compaction cards' own ``meta["notice"]`` markers
(``session_recycled``, ``stuck_turn``, ``leftover_memory``) ride the same field on
assistant rows and are drawn by the compaction card instead, so they are not in
this table.

A row appended with literal English and no token is copy the dashboard cannot
localize. Give it a token here and a row in the frontend table.
"""

from __future__ import annotations

#: The row ``meta`` field the token rides in. Equal to
#: ``chat_utils.TRANSIENT_NOTICE_META_KEY``: one field for every family.
GATEWAY_NOTICE_META_KEY = "notice"
#: The row ``meta`` field holding the values the localized copy interpolates.
GATEWAY_NOTICE_ARGS_KEY = "notice_args"

# Recovery ``error`` rows. A ``*_retrying`` / ``*_recovering`` row is a pending
# link (the gateway already re-queued the turn); every other token is terminal.
GATEWAY_NOTICE_CONNECTION_LOST_RETRYING = "connection_lost_retrying"
GATEWAY_NOTICE_CONNECTION_LOST_GIVE_UP = "connection_lost_give_up"
GATEWAY_NOTICE_SESSION_BUSY_RETRYING = "session_busy_retrying"
GATEWAY_NOTICE_SESSION_BUSY_GIVE_UP = "session_busy_give_up"
GATEWAY_NOTICE_TURN_STALLED_RECOVERING = "turn_stalled_recovering"
GATEWAY_NOTICE_TURN_STALLED_GIVE_UP = "turn_stalled_give_up"
GATEWAY_NOTICE_TOOL_STALLED_RECOVERING = "tool_stalled_recovering"
GATEWAY_NOTICE_TOOL_STALLED_GIVE_UP = "tool_stalled_give_up"
GATEWAY_NOTICE_SESSION_STUCK = "session_stuck"
GATEWAY_NOTICE_SHARED_RUNTIME_RESTARTING = "shared_runtime_restarting"
# Only the runtime fabric writes it (``runtime_recovery_fabric.append_retry_row``).
GATEWAY_NOTICE_SHARED_RUNTIME_RETRYING = "shared_runtime_retrying"

# Empty-response ``notice`` rows. Their English text is
# ``messaging.empty_turn_copy``, shared with the channel driver.
GATEWAY_NOTICE_EMPTY_TURN = "empty_turn_give_up"
GATEWAY_NOTICE_EMPTY_TURN_AFTER_RECOVERY = "empty_turn_after_recovery"
GATEWAY_NOTICE_EMPTY_TURN_AFTER_WORK = "empty_turn_after_work"
GATEWAY_NOTICE_EMPTY_TURN_CONTINUING = "empty_turn_continuing"
GATEWAY_NOTICE_EMPTY_TURN_CONTINUING_AFTER_WORK = "empty_turn_continuing_after_work"
GATEWAY_NOTICE_COMPACTION_CONTINUING = "compaction_continuing"
# A banner-only turn (a leaked provider token-budget status) whose one
# continuation is unavailable or already spent.
GATEWAY_NOTICE_PROVIDER_BUDGET_ARTIFACT_GIVE_UP = "provider_budget_artifact_give_up"

# Model-fallback ``notice`` rows.
GATEWAY_NOTICE_MODEL_ACCESS_FALLBACK = "model_access_fallback"
GATEWAY_NOTICE_MODEL_UNAVAILABLE = "model_unavailable"
GATEWAY_NOTICE_MODEL_THROTTLED_FALLBACK = "model_throttled_fallback"
GATEWAY_NOTICE_MODEL_SERVER_ERROR_FALLBACK = "model_server_error_fallback"
# Refusal-fallback (`agent.refusal_fallback_model`) ``notice`` row: the
# configured fallback equals the model that just refused, so the one retry is
# skipped (`_refusal_fallback_is_same_model`). A separate row from the terminal
# refusal card, so this sentence localizes without tokenizing the whole card.
GATEWAY_NOTICE_REFUSAL_FALLBACK_SAME_MODEL = "refusal_fallback_same_model"

# Session-reconnect, credential-reload and model-session rebuild ``error`` rows.
# Each keeps today's red card; only its copy is localized.
GATEWAY_NOTICE_SESSION_RECONNECTING = "session_reconnecting"
GATEWAY_NOTICE_SESSION_RECONNECT_GIVE_UP = "session_reconnect_give_up"
GATEWAY_NOTICE_CREDENTIALS_RELOADING = "credentials_reloading"
GATEWAY_NOTICE_REASONING_MISMATCH_REBUILDING = "reasoning_mismatch_rebuilding"
GATEWAY_NOTICE_IMAGE_HISTORY_RESTARTING = "image_history_restarting"
GATEWAY_NOTICE_CONTEXT_OVERFLOW_REMOVING_IMAGES = "context_overflow_removing_images"
GATEWAY_NOTICE_CONTEXT_OVERFLOW_COMPACTING = "context_overflow_compacting"
GATEWAY_NOTICE_CONVERSATION_REJECTED_RESTARTING = "conversation_rejected_restarting"
GATEWAY_NOTICE_COMPACTION_RETRYING = "compaction_retrying"
GATEWAY_NOTICE_COMPACTION_FAILED_TURN_ENDED = "compaction_failed_turn_ended"
GATEWAY_NOTICE_SESSION_RESET_CONTINUING = "session_reset_continuing"

# A cancelled recovery replay (``recovery_replays.cancel_notice``): one token per
# wording, so each reads as one sentence in every locale.
GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_SUPERSEDED = "auto_continue_cancelled_superseded"
GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_REBOUND = "auto_continue_cancelled_rebound"
GATEWAY_NOTICE_AUTO_CONTINUE_CANCELLED_STOPPED = "auto_continue_cancelled_stopped"
GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_REBOUND = "fallback_retry_cancelled_rebound"
GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_SUPERSEDED = "fallback_retry_cancelled_superseded"
GATEWAY_NOTICE_FALLBACK_RETRY_CANCELLED_STOPPED = "fallback_retry_cancelled_stopped"
GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_REBOUND = "filter_retry_cancelled_rebound"
GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_SUPERSEDED = "filter_retry_cancelled_superseded"
GATEWAY_NOTICE_FILTER_RETRY_CANCELLED_STOPPED = "filter_retry_cancelled_stopped"
GATEWAY_NOTICE_SESSION_RECONNECT_CANCELLED = "session_reconnect_cancelled"
GATEWAY_NOTICE_IMAGE_RECOVERY_CANCELLED = "image_recovery_cancelled"
GATEWAY_NOTICE_MODEL_SESSION_RECOVERY_CANCELLED = "model_session_recovery_cancelled"

# End-of-turn ``notice`` rows (``chat_turn/turn_ending``).
GATEWAY_NOTICE_TOOL_CALL_AS_TEXT = "tool_call_as_text"
GATEWAY_NOTICE_TOOL_CALL_AS_TEXT_PARTIAL = "tool_call_as_text_partial"
GATEWAY_NOTICE_TOOL_CALL_LEAKED_AT_COMPACTION = "tool_call_leaked_at_compaction"
GATEWAY_NOTICE_CAPACITY_RETRYING = "capacity_retrying"
GATEWAY_NOTICE_CAPACITY_RETRY_CANCELLED_SUPERSEDED = "capacity_retry_cancelled_superseded"
GATEWAY_NOTICE_CAPACITY_RETRY_CANCELLED_STOPPED = "capacity_retry_cancelled_stopped"
GATEWAY_NOTICE_CAPACITY_RETRIES_SPENT = "capacity_retries_spent"
GATEWAY_NOTICE_INTENT_WITHOUT_ACTION_AUTO_APPROVE = "intent_without_action_auto_approve"
GATEWAY_NOTICE_INTENT_WITHOUT_ACTION_CONTINUING = "intent_without_action_continuing"
GATEWAY_NOTICE_INTENT_WITHOUT_ACTION_SPENT = "intent_without_action_spent"
GATEWAY_NOTICE_READ_ONLY_STOP_RETRYING = "read_only_stop_retrying"
GATEWAY_NOTICE_WORK_IN_PROGRESS_ENDED = "work_in_progress_ended"
GATEWAY_NOTICE_DEFERRED_FOLLOWUP = "deferred_followup"

# Queue, agent-switch and admission rows.
GATEWAY_NOTICE_MEMORY_PREPARING = "memory_preparing"
GATEWAY_NOTICE_WEBHOOK_MESSAGE_WAITING = "webhook_message_waiting"
GATEWAY_NOTICE_WORKER_STOP_UNSAVED = "worker_stop_unsaved"
GATEWAY_NOTICE_QUEUE_REMOVAL_UNSAVED = "queue_removal_unsaved"
GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_PINNED = "agent_switch_blocked_pinned"
GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_CREW_MODE = "agent_switch_blocked_crew_mode"
GATEWAY_NOTICE_AGENT_SWITCH_BLOCKED_CHANNEL = "agent_switch_blocked_channel"
GATEWAY_NOTICE_CHANNEL_MESSAGE_NOT_RUN = "channel_message_not_run"
GATEWAY_NOTICE_CREW_NAME_UNDISPATCHABLE = "crew_name_undispatchable"
GATEWAY_NOTICE_CODE_CHANNEL_WORKTREE_NOT_READY = "code_channel_worktree_not_ready"
GATEWAY_NOTICE_REMOTE_CREW_READ_ONLY = "remote_crew_read_only"
GATEWAY_NOTICE_CRON_RUN_READ_ONLY = "cron_run_read_only"
GATEWAY_NOTICE_ARCHIVE_FAILED_TURN_CANCELLED = "archive_failed_turn_cancelled"
# A chat that keeps its record's agent after its Bot was set to another one
# (``member_rebind_notice``). ``notice_args``: ``bot``, ``agent`` (what a new
# chat with the Bot runs) and ``recorded`` (what this chat keeps running).
GATEWAY_NOTICE_MEMBER_REBIND_KEPT_AGENT = "member_rebind_kept_agent"
# A chat running a Bot on another harness than the Bot's own chat
# (``member_harness_notice``). ``notice_args``: ``bot``, ``bot_harness`` (where
# the Bot's own chat runs) and ``chat_harness`` (where this chat stays).
GATEWAY_NOTICE_MEMBER_HARNESS_ELSEWHERE = "member_harness_elsewhere"
# A new KAS chat whose agent, the user's own file, lists no tools
# (``agent_no_tools_notice``). ``notice_args``: ``agent``.
GATEWAY_NOTICE_AGENT_NO_TOOLS = "agent_no_tools"
# MCP servers that wait for a client secret or the organization sign-in
# (``chat_turn/mcp_auth_blocked_notice``), one server or several: a refused OAuth
# client that may need a secret, a ``client-credentials`` server that does, and
# the organization sign-in. ``notice_args``:
# ``servers`` (a JSON list of the names shown), ``more`` (how many more) and, on
# the organization rows, ``idp`` (the identity provider's display name, or "").
GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SINGLE = "mcp_client_secret_needed_single"
GATEWAY_NOTICE_MCP_CLIENT_SECRET_NEEDED_SEVERAL = "mcp_client_secret_needed_several"
GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SINGLE = (
    "mcp_client_credentials_secret_needed_single"
)
GATEWAY_NOTICE_MCP_CLIENT_CREDENTIALS_SECRET_NEEDED_SEVERAL = (
    "mcp_client_credentials_secret_needed_several"
)
GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SINGLE = "mcp_organization_sign_in_needed_single"
GATEWAY_NOTICE_MCP_ORGANIZATION_SIGN_IN_NEEDED_SEVERAL = "mcp_organization_sign_in_needed_several"
# An MCP sign-in that waits in another chat of the same engine
# (``mcp_sign_in_elsewhere_fabric``, runtime fabric on). ``notice_args``:
# ``server``, ``chat`` (the title of the chat to go to, or "") and ``other`` (the server
# whose sign-in runs first, or "").
GATEWAY_NOTICE_MCP_SIGN_IN_ELSEWHERE = "mcp_sign_in_elsewhere"
GATEWAY_NOTICE_MCP_SIGN_IN_IN_LINE = "mcp_sign_in_in_line"
GATEWAY_NOTICE_MCP_SIGN_IN_QUEUED = "mcp_sign_in_queued"
# As the first one, where an app that reads this chat may not read the other one.
GATEWAY_NOTICE_MCP_SIGN_IN_UNNAMED = "mcp_sign_in_unnamed"
GATEWAY_NOTICE_MCP_SIGN_IN_WORKER = "mcp_sign_in_worker"

# Rows whose text is COMPOSED outside the dashboard: the token localizes only
# the fixed frame, and the variable part the gateway interpolated (a reason, a
# containment-change phrase, a message excerpt, a start error, a command name)
# rides verbatim in ``notice_args``, so the card still shows its exact detail.
GATEWAY_NOTICE_QUEUED_MESSAGE_DROPPED = "queued_message_dropped"
GATEWAY_NOTICE_SEND_DROPPED = "send_dropped"
GATEWAY_NOTICE_SEND_DISCARDED = "send_discarded"
GATEWAY_NOTICE_EAGER_SPAWN_STOPPED = "eager_spawn_stopped"
GATEWAY_NOTICE_TURN_FAILED_BEFORE_START = "turn_failed_before_start"
GATEWAY_NOTICE_LOCAL_COMMAND_FAILED_BEFORE_START = "local_command_failed_before_start"
# The ACP handle's auto-rejected sub-agent permission notice (``native_cards``).
GATEWAY_NOTICE_PERMISSION_AUTO_REJECTED_STRANDED = "permission_auto_rejected_stranded"
GATEWAY_NOTICE_PERMISSION_AUTO_REJECTED_NO_SECURITY_CONTEXT = (
    "permission_auto_rejected_no_security_context"
)

# A turn the backend ended at its per-turn request cap (``chat_turn/turn_ending``).
# Fixed text; no args.
GATEWAY_NOTICE_TURN_STEP_LIMIT = "turn_step_limit"

# Terminal turn-limit and never-started cards (``turn_dispatch``). Their numbers
# (the limit, the wait) ride in ``notice_args``.
GATEWAY_NOTICE_TURN_TIMEOUT = "turn_timeout"
GATEWAY_NOTICE_TURN_TIMEOUT_NATIVE_PENDING = "turn_timeout_native_pending"
GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED = "background_turn_abandoned"
GATEWAY_NOTICE_CREW_TURN_NO_PERMIT = "crew_turn_no_permit"

# Interruption rows a restart or a chat-close reconcile lands
# (``slot_persistence/turn_marker``). Fixed text. The restart row carries ``partial: 0``
# when no part of the reply is in the chat to look at; else no args.
GATEWAY_NOTICE_TURN_INTERRUPTED_RESTART = "turn_interrupted_restart"
GATEWAY_NOTICE_TURN_INTERRUPTED_CLOSE = "turn_interrupted_close"

# A capability a member's saved config needs but its backend cannot honour
# (``turn_failures``). ``notice_args``: ``setting`` (the harness it runs on),
# ``picked`` (1 when the chat does not follow a bot's setting) and ``harnesses``
# (a JSON list of the stored ids of the harnesses that can; absent on older rows).
GATEWAY_NOTICE_CAPABILITY_TOOL_LIMITS_UNSUPPORTED = "capability_tool_limits_unsupported"

# The KAS signed-out ``error`` row (``kind = auth_required``). Its English is
# ``host_auth.signed_out_message``; only the sentences ``host_auth.kas_signed_out_route``
# recognises get it, with the route they name in ``notice_args["route"]``.
GATEWAY_NOTICE_KAS_SIGNED_OUT = "kas_signed_out"

# Kiro refused a prompt while the sign-in is valid (``AcpError.signed_in_refused``):
# the one retry after Crew renewed the sign-in, and the row that ends the turn.
# Fixed text; no args.
GATEWAY_NOTICE_SIGN_IN_RENEWED_RETRYING = "sign_in_renewed_retrying"
GATEWAY_NOTICE_SIGNED_IN_REFUSED = "signed_in_refused"
# The same end when the chosen Kiro profile was deleted: the dashboard opens the profile
# chooser of Settings > Kiro account over the row. Fixed text; no args.
GATEWAY_NOTICE_KIRO_PROFILE_GONE = "kiro_profile_gone"

# A session start that got no answer from Kiro (``KasStartHung``), beside
# ``kind = session_start_failed``. ``notice_args["seconds"]``: how long it waited.
GATEWAY_NOTICE_KIRO_NO_ANSWER = "kiro_no_answer"

# A session start Kiro turned the tools off for, because it could not read the
# organization's MCP settings (``KasGovernanceOffError``). Fixed text; no args.
GATEWAY_NOTICE_MCP_SETTINGS_UNREAD = "mcp_settings_unread"

# A Kiro sign-in that could not be renewed now and was not refused. Its English is
# ``host_auth.KAS_SIGN_IN_NOT_RENEWED``. Fixed text; no args.
GATEWAY_NOTICE_SIGN_IN_NOT_RENEWED = "sign_in_not_renewed"

# The Windows spawn a host policy refused (``AcpSpawnBlocked``). Its English is
# ``spawn_blocked.spawn_blocked_message``; the file it names rides in
# ``notice_args["binary"]``.
GATEWAY_NOTICE_WINDOWS_SPAWN_BLOCKED = "windows_spawn_blocked"

# An agent start refused because an update removed the folder this gateway runs
# from (``AcpInstallRemoved``). Its English is
# ``install_removed.install_removed_message``; ``notice_args["restart"]`` is 1
# when a restart from this process can run (the card then offers its restart
# button), 0 when only quitting and opening Kiro Crew again is left.
GATEWAY_NOTICE_INSTALL_REMOVED = "install_removed"

# The organization's own network or key rule blocks Kiro (``AcpError.organization_blocked``).
# Its English is ``auth.organization_block.ORGANIZATION_BLOCKED_TEXT``. Fixed text; no args.
GATEWAY_NOTICE_ORGANIZATION_BLOCKED = "organization_blocked"

# A session start whose managed MCP servers missed the KAS readiness deadline
# (``mcp_readiness_timeout``). Fixed text; no args. The row's English stays the
# timeout's own message, for the log and the channel mirrors.
GATEWAY_NOTICE_TOOLS_NOT_READY = "tools_not_ready"

# A harness's credentials refused by the model provider, and cloud credentials
# still unloadable after the agent was restarted to reload them. Composed cards:
# the copy is localized, and the provider's own text (Claude Code's sentence,
# ``AcpError.harness_failure_text``) rides verbatim in ``notice_args["detail"]``.
# The row's English stays the gateway's, for the log and the channel mirrors.
GATEWAY_NOTICE_CREDENTIALS_REFUSED = "credentials_refused"
GATEWAY_NOTICE_CREDENTIALS_RELOAD_FAILED = "credentials_reload_failed"

# The permission mode a harness's session moved to mid-session
# (``harness_notice_rows``). ``notice_args["mode"]`` is the name the session
# advertised for the mode, carried verbatim.
GATEWAY_NOTICE_HARNESS_MODE_CHANGED = "harness_mode_changed"

# A harness's background shell or Monitor task ended (``harness_notice_rows``), one
# token per outcome. ``notice_args["task"]`` is the task's description and
# ``notice_args["detail"]`` what the harness's summary adds to it (its exit code), or
# the whole summary when it does not name the task and is short, both carried verbatim.
GATEWAY_NOTICE_HARNESS_TASK_COMPLETED = "harness_task_completed"
GATEWAY_NOTICE_HARNESS_TASK_FAILED = "harness_task_failed"
GATEWAY_NOTICE_HARNESS_TASK_STOPPED = "harness_task_stopped"

# Claude Code retrying a failed model request, once per turn (``harness_notice_rows``).
# ``notice_args`` holds ``attempt`` and ``max`` (ints), ``reason``, the bare error
# category Claude Code named (``rate_limit``), empty when it named none, and
# ``status``, the HTTP status (int), absent for a request that got no response.
GATEWAY_NOTICE_HARNESS_API_RETRY = "harness_api_retry"

# Kiro's engine waiting to send a limited request again, once per turn and token
# (``harness_notice_rows``). The per-user limit's ``notice_args`` holds ``seconds`` (int),
# the wait the engine announced. A busy model's holds ``model``, its name as the engine
# words it; the row that names none is its own token. The gateway's has no args.
GATEWAY_NOTICE_ENGINE_WAIT_USER_LIMIT = "engine_wait_user_limit"
GATEWAY_NOTICE_ENGINE_WAIT_MODEL_LOAD = "engine_wait_model_load"
GATEWAY_NOTICE_ENGINE_WAIT_MODEL_LOAD_UNNAMED = "engine_wait_model_load_unnamed"
GATEWAY_NOTICE_ENGINE_WAIT_GATEWAY = "engine_wait_gateway"

# A chat whose session another program runs, while its message waits
# (``chat_recovery_fabric``, runtime fabric on). ``notice_args["holder"]`` is that program's
# name and pid in brackets with a space before them, or empty.
GATEWAY_NOTICE_SESSION_HELD_ELSEWHERE = "session_held_elsewhere"

# A harness behind the Windows harness mask asks to run something that can write, once
# per chat (``harness_notice_rows.note_write_limit``). ``notice_args["harness"]`` is
# the harness's name.
GATEWAY_NOTICE_HARNESS_WRITE_LIMIT = "harness_write_limit"

# A turn whose stream sent no event for the first minute after the prompt went
# out (``chat_turn/first_event_wait``). ``notice_args`` holds ``seconds`` (int).
GATEWAY_NOTICE_FIRST_EVENT_WAIT = "first_event_wait"

# A Kiro Workflows run's chat whose turn showing Kiro Agent's end-of-run reply
# read nothing (``chat_turn/segment_flush``, the observe turn). Fixed text; no args.
GATEWAY_NOTICE_WORKFLOW_NO_REPLY = "workflow_no_reply"

# The resource-subscription wake budget row (``dashboard/resource_wakes``).
GATEWAY_NOTICE_RESOURCE_WAKE_BUDGET_PAUSED = "resource_wake_budget_paused"

# A restart pass that left a conductor chat's batch items unstarted
# (``work_dispatch_batch._tell_unstarted``; only the runtime fabric writes it).
# ``notice_args``: ``count`` (int) and ``reason``, one of the closed set below; a
# reason in the close-only set has no start remedy, so its card names closing alone.
GATEWAY_NOTICE_BATCH_RESTART_UNSTARTED = "batch_restart_unstarted"
BATCH_RESTART_UNSTARTED_REASONS = (
    "needs_person",
    "hook",
    "denied",
    "held",
    "gate_error",
    "close_only",
    "other",
)
BATCH_RESTART_CLOSE_ONLY_REASONS = frozenset({"denied", "close_only"})

# A Run in terminal's output the chat's next-turn queue refused
# (``dashboard/terminal_run_output``): full, or still credential-shaped. No args.
GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_FULL = "terminal_output_not_queued_full"
GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_QUEUED_SECRET = "terminal_output_not_queued_secret"
# The command was copied, did not run, or ran in a tab the gateway cannot read.
GATEWAY_NOTICE_TERMINAL_OUTPUT_NOT_READ = "terminal_output_not_read"
# The output is queued and no turn starts for it (``dashboard/terminal_run_wake``).
GATEWAY_NOTICE_TERMINAL_OUTPUT_WAITING = "terminal_output_waiting"

# A wake from the owner's own program (``dashboard/crew_api_owner_bot_wake``) whose retry or
# continuation was dropped because its turn failed. Args: ``ref``, the program's own refs, shortened.
GATEWAY_NOTICE_PROGRAM_WAKE_FAILED = "program_wake_failed"

# A decision card that is not back yet, because its old answer is still in the chat's
# saved file (``dashboard/decision_cards_busy``). Args: ``title``, the card's question.
GATEWAY_NOTICE_DECISION_CARD_SAVE_FAILED = "decision_card_save_failed"

# The background job the memory guard stopped at critical memory on a host where it
# reads no tool tree (``dashboard/background_job_relief``). Args: ``description``, the
# job's own text, and ``mb``, what it held (int).
GATEWAY_NOTICE_BACKGROUND_JOB_MEMORY_STOPPED = "background_job_memory_stopped"

# A chat whose saves are refused because it is stored under an old file name
# (``dashboard/unsaved_notice``). A Bot has one chat, so its row names no new chat.
GATEWAY_NOTICE_CHAT_NOT_SAVED = "chat_not_saved"
GATEWAY_NOTICE_BOT_CHAT_NOT_SAVED = "bot_chat_not_saved"

#: English fallback ``content`` for the recovery rows above. Plain language: no
#: "backend", no "hiccup" (the parity test lints every ``GATEWAY_*_TEXT``).
GATEWAY_CONNECTION_LOST_RETRYING_TEXT = "⟳ Connection lost — retrying…"
GATEWAY_CONNECTION_LOST_GIVE_UP_TEXT = "⟳ Connection lost — please retry."
GATEWAY_SESSION_BUSY_RETRYING_TEXT = "⟳ Session busy — retrying…"
GATEWAY_SESSION_BUSY_GIVE_UP_TEXT = "⟳ Session busy — please retry."
GATEWAY_TURN_STALLED_RECOVERING_TEXT = "⟳ Recovering a stalled turn…"
GATEWAY_TURN_STALLED_GIVE_UP_TEXT = "⟳ Turn stalled — please retry."
GATEWAY_TOOL_STALLED_RECOVERING_TEXT = "⟳ Tool appeared stalled — recovering…"
GATEWAY_TOOL_STALLED_GIVE_UP_TEXT = "⟳ Tool appeared stalled — please retry."
GATEWAY_SESSION_STUCK_TEXT = "Session stuck — please start a new chat."
GATEWAY_COMPACTION_FAILED_TURN_ENDED_TEXT = (
    "Send a message to continue. Compaction failed and ended this turn."
)
GATEWAY_SHARED_RUNTIME_RESTARTING_TEXT = (
    "The agent process this chat shares kept restarting — please retry."
)
GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_FULL_TEXT = (
    "Paste the command's output into your message if the agent needs it."
)
GATEWAY_TERMINAL_OUTPUT_NOT_QUEUED_SECRET_TEXT = (
    "Paste the output yourself if the agent needs it. It looked like a password or key."
)
GATEWAY_SHARED_RUNTIME_RETRYING_TEXT = "⟳ The agent process this chat shares restarted — retrying…"
GATEWAY_TERMINAL_OUTPUT_NOT_READ_TEXT = (
    "The agent can't see this command's output. Paste it into your message if the agent needs it."
)
GATEWAY_TERMINAL_OUTPUT_WAITING_TEXT = (
    "The agent gets this command's output with your next message."
)
GATEWAY_WEBHOOK_MESSAGE_WAITING_TEXT = "A webhook message is waiting because the webhook settings can't be read. It runs when they can be read again."
GATEWAY_WORKER_STOP_UNSAVED_TEXT = "A worker was stopped, but this is not saved yet. If its work starts again after a restart, stop it."
GATEWAY_QUEUE_REMOVAL_UNSAVED_TEXT = (
    "A queued message was removed, but this is not saved yet. If it runs after a restart, stop it."
)
GATEWAY_CHAT_NOT_SAVED_TEXT = (
    "New messages in this chat are not saved. Start a new chat to write messages that are saved."
)
GATEWAY_BOT_CHAT_NOT_SAVED_TEXT = (
    "New messages in this chat are not saved. Copy what you want to keep."
)
GATEWAY_PROGRAM_WAKE_FAILED_TEXT = "This bot failed your program's request (ref: {ref}) and won't retry. Check what it already did, then have your program send it again."
GATEWAY_DECISION_CARD_SAVE_FAILED_TEXT = "Your answer to “{title}” did not reach this bot, and this chat could not be saved. Check free disk space in Settings > Developer > System, then answer again when the card is back."


def gateway_notice_meta(token: str, **args: str | int | float) -> dict[str, object]:
    """The row ``meta`` that names *token*, plus its interpolation values.

    Merge it into a row's other meta (``{"kind": ..., **gateway_notice_meta(...)}``).
    Values are plain strings, ints or floats (a fractional count such as a
    ``1.5``-hour turn limit); the frontend interpolates them as text and lets the
    catalog's plural keys pick the grammatical form.
    """
    meta: dict[str, object] = {GATEWAY_NOTICE_META_KEY: token}
    if args:
        meta[GATEWAY_NOTICE_ARGS_KEY] = dict(args)
    return meta
