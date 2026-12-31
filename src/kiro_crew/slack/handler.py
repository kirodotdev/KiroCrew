"""Message handler — streams LLM responses to Slack with tool approval UI.

Routes incoming Slack messages through hooks, cron command interception,
and the LLM provider.  Supports interactive tool approval via Block Kit
buttons.

Session privacy modes
---------------------
Temporary (blank-slate): no memory reads, no memory writes, no persistence.
    The session starts with zero context and discards everything on close.
Incognito: memory reads allowed but writes blocked; persists an ephemeral
    conversation log that is discarded on close.

Both modes live in :mod:`kiro_crew.messaging.privacy_mode`, keyed by session key,
so a second channel inherits the same machinery; the names in this module are
thin Slack-facing wrappers over it.  Use :func:`_is_slack_restricted` to check
whether a Slack session should skip memory writes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json  # noqa: F401 - read by the owners
import logging
import os  # noqa: F401 - read by the owners
import re
import time
import uuid  # noqa: F401 - read by the owners
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

from kiro_crew import name_grant, redaction_seams, runtime_death
from kiro_crew._facade_compose import compose as _facade_compose
from kiro_crew.acp.client import AcpError, AcpProcessDied, AcpPromptBusy, AcpTimeoutError
from kiro_crew.acp.types import (
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
)
from kiro_crew.agent_discovery import (
    SensitiveAgentSpecPathError,
    agent_spec_stems,
    project_agent_files,
    project_agent_name,
    read_agent_spec_strict,
)
from kiro_crew.agent_sdk import CONTEXT_EVENT_COMPACTION, capabilities_of
from kiro_crew.agent_sdk.drivers.acp_vocab import (  # noqa: F401 - read by the owners
    continue_timed_out_calls,
)
from kiro_crew.agent_spec_format import is_markdown_spec, iter_agent_spec_files
from kiro_crew.agent_switch_command import (  # noqa: F401 - read by the owners
    agent_switch_target,
)
from kiro_crew.channel_spec_hooks import (  # noqa: F401 - read by the owners
    pre_tool_refusal as spec_pre_tool_refusal,
)
from kiro_crew.channel_spec_hooks import turn_spec as spec_turn  # noqa: F401 - read by the owners
from kiro_crew.config.live import ConfigChange, ConfigDeferred  # noqa: F401 - read by the owners
from kiro_crew.config.loader import (  # noqa: F401 - read by the owners
    ACTIVATION_REVIEW,
    KIRO_CLI_BUILTIN_AGENTS,
    ConfigReadError,
    ConfigWriteRefused,
    KiroCrewConfig,
    config_local_path,
    config_path,
    overlay_pins,
    read_config_text,
    read_merged_config_files,
    update_config_locked,
)
from kiro_crew.config.paths import kiro_agents_dir, peek_data_home
from kiro_crew.config.resolution import _deep_merge  # noqa: F401 - read by the owners
from kiro_crew.constants import (  # noqa: F401 - read by the owners
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_POLICY,
    MARKER_WRAPPERS,
    OPTIONS_RE_LINE,
    STEER_NOTICE_BOUND_SECS,
    _FenceWalk,
    is_control_tag_tail,
    relocate_glued_tail_marker,
    strip_control_comments,
)
from kiro_crew.context import (
    ContextBuilder,
    build_cancelled_turn_preamble,
    build_session_replay,
    session_store_for_turn,
    window_for_provider_client,
)
from kiro_crew.cron import CronService
from kiro_crew.dashboard.chat_utils import (  # noqa: F401 - read by the owners
    effective_session_key,
    expire_slack_options,
    mint_options_token,
    options_control_is_stale,
    remember_slack_options,
    run_config_write,
)
from kiro_crew.dashboard.state import (  # noqa: F401 - read by the owners
    append_and_surface,
    load_window_off_loop,
)
from kiro_crew.dashboard.turn_dispatch import tool_approval_timeout_secs
from kiro_crew.deny_notice import host_reject_kwargs, steer_refusal_notice
from kiro_crew.executors import (
    TURN_BUILD_ADMISSION_TIMEOUT_SECS,
    EmbedAdmissionTimeout,
    run_in_embed_pool,
    run_in_tool_gate_pool,
)
from kiro_crew.history import (  # noqa: F401 - read by the owners
    HUMAN_TURN_META_KEY,
    ConversationLog,
    HistoryConsolidator,
)
from kiro_crew.hooks import (
    HOOK_REPLY,
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    ToolHookResult,
    event_is_spawn_run,
    hook_gate_kwargs,
    safe_read_file_bytes,
)
from kiro_crew.llm_helpers import (
    SESSION_NOT_FOUND_GIVE_UP_TEXT,
    SESSION_NOT_FOUND_NOT_REPLAYED_TEXT,
    SESSION_NOT_FOUND_RETRY_NOTICE,
    acp_error_is_session_not_found,
    acp_error_needs_fresh_credentials,
    annotate_model_fallback,
    credential_give_up_text,
    credential_retry_notice,
    record_interaction_event,
    retry_refused_model,
    save_conversation_turn_off_loop,
)
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.messaging import auto_title, privacy_mode, turn_ceiling
from kiro_crew.messaging.alternation_echo import (  # noqa: F401 - read by the owners
    could_be_echo,
    drop_echo,
    echo_prefix_len,
    is_echo,
)
from kiro_crew.messaging.commands import (  # noqa: F401 - read by the owners
    COMPACT_ACCOUNT_CHANGED_TEXT,
    compact_unsupported_backend,
    compact_unsupported_reply,
    cron_command_reply,
    note_user_stop,
    spawn_command_reply,
    task_command_reply,
)
from kiro_crew.messaging.dispatch import (
    admit_inbound_callback,
    await_replay_gap,
    consume_reinjection,
    rearm_reinjection,
    reinjection_landed,
    rollback_skill_bodies,
    session_stop_generation,
    stop_reason_landed,
)
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.driver import _SteeringMarkerFilter  # noqa: F401 - read by the owners
from kiro_crew.messaging.driver_quoted_markers import (  # noqa: F401 - read by the owners
    QuotedDirectiveFilter,
)
from kiro_crew.messaging.identity import channel_inbound_permitted, publish_turn_identity
from kiro_crew.messaging.inbound_spool import InboundRoute
from kiro_crew.messaging.link import canonical_key
from kiro_crew.messaging.markup import (  # noqa: F401 - read by the owners
    strip_thinking_after,
    strip_thinking_tags,
)
from kiro_crew.messaging.renderer import (  # noqa: F401 - read by the owners
    count_redaction_tags,
    mcp_identity_line,
    redaction_notice,
    trusted_mcp_identity,
)
from kiro_crew.messaging.session_trust import _trusted_sessions as _shared_trusted_sessions
from kiro_crew.messaging.session_trust import (  # noqa: F401 - read by the owners
    add_trusted_session as _add_trusted_session,
)
from kiro_crew.messaging.session_trust import (  # noqa: F401 - read by the owners
    clear_trusted_sessions,
    is_session_trusted,
    trust_permitted,
)
from kiro_crew.messaging.switch_notice import SwitchNotice  # noqa: F401 - read by the owners
from kiro_crew.messaging.turn_ceiling import TurnCeilingExceeded
from kiro_crew.mrkdwn_title import slack_title_text  # noqa: F401 - read by the owners
from kiro_crew.option_marker_scan import (  # noqa: F401 - read by the owners
    LINE_BREAKS,
    FencePairing,
)
from kiro_crew.parent_turns import note_turn_landed, settle_turn
from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR
from kiro_crew.platform import current_context
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    LLMEvent,
    LLMProvider,
)
from kiro_crew.safety_override import (  # noqa: F401 - read by the owners
    SafetyOverride,
    apply_config_duration,
    describe_grant_lifetime,
    describe_new_grant,
    grant_declared_yolo,
    safety_override,
    yolo_policy_permits,
)
from kiro_crew.security import (  # noqa: F401 - read by the owners
    StreamRedactor,
    is_sensitive_path,
    redact,
    redact_credentials,
    redact_exfiltration_urls,
    redact_local_paths,
)
from kiro_crew.security.text_redaction import ends_plain_sentence  # noqa: F401 - read by the owners
from kiro_crew.sel import sel
from kiro_crew.session import (
    _CIRCUIT_BREAKER_THRESHOLD,
    SessionClosingError,
    SessionManager,
)
from kiro_crew.session_lifecycle import (  # noqa: F401 - read by the owners
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
)
from kiro_crew.slack import channel_handler  # noqa: F401 - read by the owners
from kiro_crew.slack import script_hooks as slack_script_hooks  # noqa: F401 - read by the owners
from kiro_crew.slack.agent_sessions.fence import (  # noqa: F401 - read by the owners
    _Reset as _TurnScopeReset,
)
from kiro_crew.slack.agent_sessions.fence import (
    enter_turn,
    exit_turn,
)
from kiro_crew.slack.blocks import (  # noqa: F401 - read by the owners
    build_working_blocks,
    deprecation_warning_block,
)
from kiro_crew.slack.channel_crew import (  # noqa: F401 - read by the owners
    bind_bot_memory,
    bot_label,
    bots_text,
    chat_runs_bot,
    context_template,
    crew_bots,
    memory_binding_refusal,
    resolve_bot_name,
    resolve_channel_crew,
)
from kiro_crew.slack.channel_policy import channel_refusal
from kiro_crew.slack.client import SlackClientOps
from kiro_crew.slack.conductor_thread import THREAD_SWITCH_COMMANDS
from kiro_crew.slack.format import (  # noqa: F401 - read by the owners
    SLACK_MSG_LIMIT,
    TRUNCATION_NOTICE,
    _convert_tables,
    escape_mrkdwn,
    extract_options,
    is_wait_identity,
    markdown_table_parts,
    render_one_for_slack,
    split_message,
)
from kiro_crew.slack.handler_runtime import access as _owner_access
from kiro_crew.slack.handler_runtime import agent_names as _owner_agent_names
from kiro_crew.slack.handler_runtime import approvals as _owner_approvals
from kiro_crew.slack.handler_runtime import commands as _owner_commands
from kiro_crew.slack.handler_runtime import commands_yolo as _owner_commands_yolo
from kiro_crew.slack.handler_runtime import delivery as _owner_delivery
from kiro_crew.slack.handler_runtime import dispatch as _owner_dispatch
from kiro_crew.slack.handler_runtime import finalize as _owner_finalize
from kiro_crew.slack.handler_runtime import inbound as _owner_inbound
from kiro_crew.slack.handler_runtime import permission_ladder as _owner_permission_ladder
from kiro_crew.slack.handler_runtime import reactions as _owner_reactions
from kiro_crew.slack.handler_runtime import stream as _owner_stream
from kiro_crew.slack.handler_runtime import stream_holds as _owner_stream_holds
from kiro_crew.slack.handler_runtime import turn as _owner_turn
from kiro_crew.slack.handler_runtime import turn_context as _owner_turn_context
from kiro_crew.slack.handler_runtime import voice as _owner_voice
from kiro_crew.slack.handler_runtime.access import (  # noqa: F401
    _reload_orch_cfg,
    add_trusted_session,
    adopt_slack_config,
    cancel_background_tasks,
    copy_slack_fields,
    disable_yolo,
    enable_yolo_with_ttl,
    get_dashboard_state,
    get_orch_cfg,
    is_allowed_user,
    is_open_channel,
    is_owner,
    is_shared_listed,
    is_shared_user,
    is_slack_session_trusted,
    is_tracked_channel,
    is_yolo_mode,
    set_allowed_users,
    set_dashboard_state,
    set_open_channels,
    set_orch_cfg,
    set_owner_id,
    set_tracking_channels,
    set_yolo_mode,
    shared_trust_of,
    slack_cfg,
    track_background_task,
)
from kiro_crew.slack.handler_runtime.agent_names import (  # noqa: F401
    _discover_project_agents,
    _list_all_agent_names,
    _resolve_agent_name,
    _resolve_cc_agent_name,
)
from kiro_crew.slack.handler_runtime.approvals import (  # noqa: F401
    _build_approval_blocks,
    _grant_late_trust,
    _grant_linked_trust,
    _linked_slots_for,
    _linked_trust_grantable,
    _LinkedApproval,
    _LinkedApprovalEvent,
    _PendingApproval,
    _resolve_linked_click,
    grant_own_trust,
    mcp_identity_text,
    post_linked_approval,
    resolve_linked_approval,
)
from kiro_crew.slack.handler_runtime.commands import (  # noqa: F401
    _bang_agent,
    _bang_bot,
    _bang_channel,
    _bang_conductor,
    _bang_dashboard,
    _bang_jobs,
    _bang_link_to_dashboard,
    _bang_project,
    _bang_stop,
    _bang_thread_agent,
    _bang_title,
    _bang_trust,
    _bang_voice,
    _handle_compact_command,
    _handle_cron_command,
    _handle_run_command,
    _handle_slash_command,
    _handle_spawn_command,
    _is_jobs_command,
    _is_sessions_keyword,
    _route_bang_command,
)
from kiro_crew.slack.handler_runtime.commands_yolo import _bang_yolo  # noqa: F401
from kiro_crew.slack.handler_runtime.delivery import (  # noqa: F401
    _deliver_answer,
)
from kiro_crew.slack.handler_runtime.dispatch import (  # noqa: F401
    _dispatch_before_turn,
    _handle_sessions_command,
    _is_bang_command,
    _is_control_message,
    _message_command_text,
    maybe_handle_keyword_command,
    refuse_shared_command,
)
from kiro_crew.slack.handler_runtime.finalize import (  # noqa: F401
    _append_footer_actions,
    _backfill_late_link,
    _block_texts,
    _footer_landed,
    _maybe_auto_title_slack,
    _mirror_to_dashboard,
    _post_review_draft,
    _review_drafts_get,
    _review_drafts_pop,
    _review_drafts_set,
    build_timing_footer,
    seal_stream,
)
from kiro_crew.slack.handler_runtime.inbound import (  # noqa: F401
    LinkedRoute,
    _apply_privacy_mode,
    _get_agent_for_session,
    _get_default_agent,
    _hydrate_conv_flags,
    _hydrate_conv_header,
    _hydrate_thread_overrides,
    _is_slack_restricted,
    _persist_channel_config,
    _read_thread_overrides,
    _recorded_selection,
    _route_linked_thread,
    _set_default_agent,
    adopt_dashboard_thread_agent,
    adopt_default_agent,
    channel_agent_mismatch,
    channel_pinned_agent,
    closed_dashboard_owner_refused,
    link_agent_mismatch,
    linked_slot_channel_mismatch,
    maybe_apply_privacy_modifiers,
    maybe_route_linked_thread,
    read_link_record,
    route_linked_thread,
    shared_user_refused_for_session,
)
from kiro_crew.slack.handler_runtime.permission_ladder import (  # noqa: F401
    _answer_permission_request,
    _batch_refusal_outcome,
    _reject_orphaned_tool,
    _request_approval,
    _screen_tool_call,
    _should_auto_approve_spawn,
    _steer_host_deny,
    _yolo_for,
    handle_interaction,
)
from kiro_crew.slack.handler_runtime.reactions import (  # noqa: F401
    StatusReactionController,
    phase_emojis,
    refresh_phase_emojis,
)
from kiro_crew.slack.handler_runtime.stream import (  # noqa: F401
    _add_to_rich_text,
    _AnswerStream,
    _blocks_with_run,
    _final_update_landed,
    _safe_final_update,
    _safe_update,
    _shown_tool_name,
    _tool_line,
    _ts_before,
)
from kiro_crew.slack.handler_runtime.stream_holds import (  # noqa: F401
    _at_tag_line_start,
    _comment_hold_is_protocol,
    _could_open_marker_line,
    _end_fenced,
    _filter_options_brackets,
    _filter_streamed,
    _resolve_comment_hold,
    _resolve_options_hold,
    _settle_fenced,
    _settle_marker_line,
)
from kiro_crew.slack.handler_runtime.turn import (  # noqa: F401
    _run_turn,
    _SlackTurn,
)
from kiro_crew.slack.handler_runtime.turn_context import (  # noqa: F401
    _thread_context,
    _thread_meta_fallback,
)
from kiro_crew.slack.handler_runtime.voice import (  # noqa: F401
    _adopt_voice_reply,
    _reply_by_voice,
    _safe_voice_reply,
    _str_or_default,
    apply_voice_reply_change,
    load_voice_reply_config,
)
from kiro_crew.slack.linked_thread_images import (  # noqa: F401 - read by the owners
    pictures_for_row as linked_thread_row_pictures,
)
from kiro_crew.slack.linked_thread_images import (  # noqa: F401 - read by the owners
    store_for_slot as store_linked_thread_images,
)
from kiro_crew.slack.no_stream_reply import edit_into_markdown  # noqa: F401 - read by the owners
from kiro_crew.slack.outbound import PostedOptions
from kiro_crew.slack.reply_pieces import _append_pieces  # noqa: F401 - read by the owners
from kiro_crew.slack.sessions_view import (  # noqa: F401 - read by the owners
    SESSIONS_INCLUDE_ENDED_ARGS,
    _build_sessions_blocks,
    _collect_recent_sessions_off_loop,
    _message_surface_limit,
    sessions_include_ended,
)
from kiro_crew.slack.shared_access import (  # noqa: F401 - read by the owners
    SHARED_OWNER_ONLY_TEXT,
    shared_command_refused,
)
from kiro_crew.slack.stream_window import (  # noqa: F401 - read by the owners
    CONTINUES_BELOW,
    message_landed_since,
    messages_noted,
    stream_clock,
    stream_due_for_renewal,
)
from kiro_crew.slack.thread_parent import (  # noqa: F401 - read by the owners
    fetch_thread_parent,
    has_prior_turns,
    is_slack_born,
    parent_prompt_text,
    record_thread_parent,
)
from kiro_crew.slack.thread_replies import (  # noqa: F401 - read by the owners
    ThreadReplies,
    has_noted_turn,
    note_turn,
    replies_since_last_turn,
)
from kiro_crew.start_priority import StartPriority
from kiro_crew.stats import Stats
from kiro_crew.subagent import SubagentManager
from kiro_crew.task import Task
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.tool_call_title import format_raw_command  # noqa: F401 - read by the owners
from kiro_crew.tool_gate_busy import hook_gate_busy
from kiro_crew.voice_reply import (  # noqa: F401 - read by the owners
    DEFAULT_PROVIDER,
    PROVIDER_POLLY,
    PROVIDER_SYSTEM,
)
from kiro_crew.voice_reply import is_available as _tts_available  # noqa: F401 - read by the owners
from kiro_crew.voice_reply import (  # noqa: F401 - read by the owners
    resolve_configured_provider,
    validated_config_string,
    validated_language_code,
)
from kiro_crew.voice_reply import voice_reply as _voice_reply_fn  # noqa: F401 - read by the owners

logger = logging.getLogger(__name__)


def _display_redactor(text: str) -> str:
    """Both outbound redactors as one callable, in the canonical order.

    The twin of the renderer's ``_redact_all``: exfiltration URLs then
    credentials. Passed to ``redact_for_display`` so a fallback egress on this
    path is scanned against what Slack renders, matching the answer path rather
    than a weaker literal-only scrub.
    """
    text, _ = redact_exfiltration_urls(text)
    return redact_credentials(text)[0]


# Bang commands with no slash equivalent that the native router still answers in a thread
# linked to a dashboard chat, so they are never delivered to it as a chat message: the
# words that change what a thread is (``!bot``, ``!conductor``) and ``!trust``, which
# changes its session's approval mode.
_NATIVE_BANG_COMMANDS: frozenset[str] = THREAD_SWITCH_COMMANDS | {"!trust"}

# The bang commands, each mapped to the /kirocrew slash command a deprecation
# notice names as its replacement. A value is a sub-command of
# ``events_slash.SLASH_REGISTRY``. None: the bang acts on the thread it is typed
# in (`!voice on`, `!stop`), and a slash command arrives with no thread, so there
# is no replacement and the bang is not deprecated. ``!ta`` sets this thread's
# agent, while ``/kirocrew agent`` sets the default agent for every conversation.
# ``!channel`` also sets a channel's Bot or Conductor and shows its status, which
# the ``/kirocrew channels`` modal cannot, so it is not deprecated either.
_BANG_TO_SLASH: dict[str, str | None] = {
    "!yolo": "/kirocrew yolo",
    "!stop": None,
    "!voice": None,
    "!agent": "/kirocrew agent",
    "!dashboard": "/kirocrew dashboard",
    "!ta": None,
    # "!allowlist" removed — multi-user access disabled for security
    "!channel": None,
    "!link-to-dashboard": None,
    "!restart": "/kirocrew restart",
}

# Approval modes (UX-level, not provider-specific)
APPROVAL_AUTO = "auto"
APPROVAL_INTERACTIVE = "interactive"


# Min interval between Slack message edits (avoid rate limits)
_EDIT_INTERVAL = 1.0

# Approve/reject window: agent.tool_approval_timeout_secs via the shared
# resolver, unless a test pins _APPROVAL_TIMEOUT.
_APPROVAL_TIMEOUT: float | None = None
# Upper bound on the best-effort in-band deny notice steered into the running
# turn before an expired approval prompt is rejected. The shared constant, so
# this arm, the dashboard chat runner and the messaging TurnDriver cannot drift:
# an unbounded await on a backpressured ACP stdin could stall the reject that
# unblocks the turn. Module-level so a test can shorten it.
_STEER_NOTICE_BOUND_SECS = STEER_NOTICE_BOUND_SECS

# Slack Block Kit section text limit (3000 chars max); leave room for
# markdown fences (``` ... ```) that wrap the tool input.
_SLACK_SECTION_TEXT_LIMIT = 2900

# Truncation marker appended when tool_input exceeds the limit
_TRUNCATION_MARKER = "\n… [truncated]"

# Slack UX strings
_THINKING = "_Thinking…_"
_THINKING_PLACEHOLDER = "💭 _Thinking…_"
_WORKING = "Working…"
#: Row meta key naming the Slack message a thread import read the row from.
_SLACK_TS_META = "slack_ts"
_CURSOR = " ▍"
_NO_RESPONSE = "_No response._"
_STATUS_WORKING = "is working on your request"
#: First chunk of a REPLACEMENT stream opened by ``_AnswerStream.rotate``
#: (``handler_runtime/stream.py``). A rotation abandons the message the reader is
#: already watching and continues the same answer in a new one, so without this the
#: thread reads as a stalled reply followed by an unexplained second reply. Slack
#: appends stream chunks and never replaces them, so the text already shown stays in the
#: abandoned message — this line is what tells the reader the two belong together.
_STREAM_CONTINUED = "_(continued)_\n\n"

#: Appended to a stream that lost real answer text Slack would not accept. A
#: refused append always attempts a rotation, so a for-good loss reaches finalize
#: with the turn's text spread over more than one message: overwriting the message
#: the reader is looking at would duplicate what the abandoned one already shows,
#: and characters lost before a wait boundary are in nothing the turn still holds.
#: The loss is disclosed rather than restated, because a reader who is told can
#: ask again, while a reader who is told nothing reads a complete-looking answer
#: with a hole in it.
#:
#: Shared by both stream paths so the two disclose a loss in the same words. It
#: lives here because ``renderer`` imports from this module, not the reverse.
DELIVERY_DEBT_NOTICE = (
    "\n\n_[Part of this reply did not reach Slack and could not be restored here. "
    "Ask for it again to see the missing text.]_"
)

# Max chars of reasoning to surface inline in Slack before truncating. Keeps
# the 💭 Thinking block from becoming a wall of text; the full
# reasoning remains available in the dashboard Activity panel.
_THINKING_PREVIEW_LIMIT = 600


def _condense_thinking(mrkdwn: str, *, limit: int = _THINKING_PREVIEW_LIMIT) -> str:
    """Render reasoning as a subdued, truncated Slack blockquote.

    Keeps the reasoning visible but prevents a wall of text: truncates to
    ``limit`` chars on a whitespace boundary and renders each line as a
    blockquote so it appears indented/muted relative to the answer.

    Args:
        mrkdwn: Reasoning text, already converted to Slack mrkdwn and redacted.
        limit: Soft character cap before truncation.

    Returns:
        A Slack-mrkdwn string headed by ``💭 *Thinking*``.
    """
    text = mrkdwn.strip()
    truncated = False
    if len(text) > limit:
        # Break on the last whitespace (space, newline, tab) in the window so
        # reasoning whose only break is a newline still cuts cleanly instead of
        # falling through to the hard cut.
        boundaries = list(re.finditer(r"\s", text[:limit]))
        cut = (
            boundaries[-1].start() if boundaries and boundaries[-1].start() >= limit // 2 else limit
        )
        text = text[:cut].rstrip()
        truncated = True
    quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in text.splitlines())
    suffix = "\n> _…full reasoning in dashboard Activity_" if truncated else ""
    return f"💭 *Thinking*\n{quoted}{suffix}"


# Pending approvals: keyed by f"{channel}:{approval_msg_ts}"
# Module-level dict — safe because gateway runs in a single asyncio event loop.
_pending_approvals: dict[str, _PendingApproval] = {}
# Strong references to teardown-time orphan-reject tasks (the CancelledError
# arm of _request_approval): asyncio holds tasks weakly, and these are created
# exactly while the loop is unwinding.
_orphan_rejects: "set[asyncio.Task[bool]]" = set()

# ── Status reaction constants ───────────────────────────────────────────

# A Slack turn wears at most ONE reaction on the message it answers: the
# ``queued`` ack while it works, and only where Slack shows no native thread
# status, then nothing once the reply lands (the reply is the done signal) --
# or the ``error`` reaction when the turn failed.
_DEFAULT_PHASE_EMOJIS: dict[str, str] = {
    "queued": "eyes",
    "error": "scream",
}

# ``slack.reactions`` keys of the retired per-phase trail (thinking, coding,
# browsing, tool) and its ``done`` reaction. A config written for that trail
# still loads: these are accepted and ignored rather than reported as unknown.
_RETIRED_PHASES: frozenset[str] = frozenset({"thinking", "coding", "browsing", "tool", "done"})


def _build_phase_emojis(
    overrides: dict[str, str | None] | None = None,
) -> tuple[dict[str, str | None], list[str]]:
    """Return ``(phase_emoji_dict, unknown_keys)`` with optional overrides applied.

    A phase value may be ``None`` to suppress that reaction entirely.

    Unknown keys are collected and returned so callers can surface them
    to the user (e.g. startup warning) rather than silently dropping them.
    Keys of the retired trail (``_RETIRED_PHASES``) are neither applied nor
    reported.
    """
    result: dict[str, str | None] = dict(_DEFAULT_PHASE_EMOJIS)
    unknown: list[str] = []
    for key, value in (overrides or {}).items():
        if key in _DEFAULT_PHASE_EMOJIS:
            result[key] = value
        elif key not in _RETIRED_PHASES:
            unknown.append(key)
    return result, unknown


# Import-time, so it must not CREATE anything: ``KiroCrewConfig.load()`` resolves
# ``config_dir()``, which mkdirs the data home, and this module is imported by
# every test collector and by read-only tools. With no ``config.json`` on disk
# there are no overrides to read, so peek first and load only when the file --
# and therefore the directory -- already exists.
try:
    if (peek_data_home() / "config.json").is_file():
        _overrides = KiroCrewConfig.load().slack.reactions
    else:
        _overrides = {}
except Exception:
    logger.warning("Failed to load reaction overrides from config; using defaults", exc_info=True)
    _overrides = {}
_PHASE_EMOJIS, _unknown_phases = _build_phase_emojis(_overrides)
del _overrides
if _unknown_phases:
    logger.warning(
        "Ignoring unknown slack.reactions keys: %s (valid: %s)",
        ", ".join(repr(k) for k in _unknown_phases),
        ", ".join(sorted(_DEFAULT_PHASE_EMOJIS)),
    )
del _unknown_phases


# Trust/YOLO state
# trust: auto-approve tools for a specific session (via Trust button)
# yolo: auto-approve all tools globally for all sessions (via !yolo on command, owner-only)
#: Re-exported from the shared per-session trust set so Slack and every channel
#: read ONE grant. Kept under this name because interactions.py, the dashboard's
#: approval-mode reset and the Slack suites all reach it here.
_trusted_sessions = _shared_trusted_sessions
# Deprecated alias kept for import compatibility. `!yolo on` is an AD-HOC
# grant, so it now uses the SAME duration as the dashboard picker and the API
# (agent.yolo_duration, default 6h) — a per-surface TTL made the behavior
# unpredictable without buying security. Read the live value, never this.
_YOLO_TTL_SECS = SafetyOverride._ADHOC_TTL_DEFAULT


# Allowed user IDs for Slack access (set by gateway at startup).
# Falls back to single KIROCREW_OWNER_ID for backward compatibility.
_allowed_users: set[str] = set()


# ── Voice reply state ──
@dataclass
class _VoiceConfig:
    """Per-session and global voice reply settings."""

    sessions: set[str] = None  # type: ignore[assignment]  # threads with voice on
    global_enabled: bool = False
    auto_speak: bool = False
    # Dashboard auto-speak reads aloud only the reply to a dictated message.
    auto_speak_after_dictation: bool = False
    voices: dict[str, str] = None  # type: ignore[assignment]
    engines: dict[str, str] = None  # type: ignore[assignment]
    rates: dict[str, str] = None  # type: ignore[assignment]
    pitches: dict[str, str] = None  # type: ignore[assignment]
    default_voice: str = "Ruth"
    default_engine: str = "generative"
    default_rate: str = "100%"
    default_pitch: str = "+0%"
    aws_profile: str = ""
    region: str = ""
    # TTS provider. Defaults to the LOCAL provider, matching
    # ``voice_reply.DEFAULT_PROVIDER``. Defaulting to "polly" here would mean
    # enabling voice reply without naming a provider silently sends text to a
    # paid AWS service under whatever the ambient credential chain resolves to.
    # Sourced from the single constant so the two cannot drift.
    provider: str = DEFAULT_PROVIDER
    # Built-in-engine voice. Empty means the OS default voice, which is the
    # right answer whenever the host language matches the reply language.
    system_voice: str = ""
    # BCP-47 language for spoken replies, handed to edition TTS providers. Empty
    # means each provider's own default language.
    language_code: str = ""
    # If True, a message carrying voice input (a transcribed voice memo)
    # automatically receives a voice reply, even without `!voice on`. The
    # config-load default follows ``enabled`` (see ``set_orch_cfg``); the
    # in-memory default below is False so an unconfigured ``_VoiceConfig``
    # behaves the same as a default-config user (``enabled=false``).
    auto_reply_to_voice: bool = False

    def __post_init__(self) -> None:
        self.sessions = self.sessions or set()
        self.voices = self.voices or {}
        self.engines = self.engines or {}
        self.rates = self.rates or {}
        self.pitches = self.pitches or {}


_vc = _VoiceConfig()

# Primary owner ID — for owner-only commands like !agent.
_owner_id: str = ""

# Tracked channel IDs for member_joined_channel monitoring.
_tracking_channels: set[str] = set()
# Ids with an owner's remove still saving, and how many: ``is_tracked_channel``
# refuses them and an add that saved first leaves them out (interactions_settings).
_removes_in_flight: dict[str, int] = {}
_open_channels: set[str] = set()

# Live reference to the orchestrator's config — set by events.py, reloaded
# after !channel writes so activation changes take effect immediately.
_orch_cfg: KiroCrewConfig | None = None

# Dashboard state reference for pushing refresh events (set by gateway).
_dashboard_state: object | None = None


_cached_default_agent: str | None = None  # None = not yet loaded from disk

# Per-thread agent overrides: session_key → agent name.
# Set via !ta command (thread-agent).
_thread_agents: dict[str, str] = {}

# Per-thread project directory overrides: session_key → absolute path.
# Set via !project command.
_thread_projects: dict[str, str] = {}

# Guard set for _hydrate_thread_overrides to avoid repeated I/O per session.
_hydrated_sessions: set[str] = set()

# Retries granted to a Slack turn abandoned after a TRANSIENT compaction failure
# (a throttled or 5xx'd summarization call). Per message: the replay is a nested
# ``handle_message`` call carrying the attempt number, so the budget travels
# with the message and needs no per-thread state. Same count as the dashboard's
# _COMPACTION_FAILED_RETRIES and for the same reason: a throttle still firing
# after two session resets is not clearing, and every attempt costs the
# summarization call again.
_COMPACTION_FAILED_RETRIES = 2

# Posted to the thread when the abandoned message is about to be replayed. Sent
# directly, never through the turn's own reply path: the abandoned attempt
# persists nothing and mirrors nothing, so the conversation log records the
# message once, with the reply the replay produces.
_COMPACTION_RETRY_NOTICE = "⟳ Compaction failed — retrying…"

# Terminals the session handle synthesizes for a turn the backend never
# finished: its own turn ceiling ("timeout") and a stale turn its probe
# confirmed wedged. The runtime still reads alive after either one, so the turn
# is failed, the thread is told, and the session is reset so the next message
# starts a fresh runtime.
_UNFINISHED_STOP_REASONS = frozenset({"timeout", STOP_REASON_STALE_RECOVER})
_TIMEOUT_REPLY = "⏱️ Request timed out. Please try again."


@dataclass(frozen=True)
class _CompactionReplay:
    """Why a ``handle_message`` call is running: it is replay ``attempt`` of a
    message whose previous attempt was abandoned after a transient compaction
    failure, or after a live backend lost the session (``session_reloaded``).

    ``stop_gen_at_entry`` is the session manager's user-Stop count when the
    FIRST attempt acquired its session, carried unchanged across attempts. The
    replay compares against it right before it opens a prompt: any Stop issued
    since -- on any surface, including one that landed while the key had no
    live session between the reset and this attempt's acquire, which the caller
    keeps recordable with ``open_replay_gap`` -- means the user does not want
    this message run, and the replay ends without a turn.
    """

    attempt: int
    stop_gen_at_entry: int
    # Set on the one replay that follows a lost backend session; a second loss
    # inside it ends on a clear error instead of replaying again.
    session_reloaded: bool = False
    # The first attempt's Hooks-page turn, so a replay neither fires
    # UserPromptSubmit again nor drops the context it added.
    hook_turn: Any = None


# The privacy-mode machinery lives in ``messaging.privacy_mode`` so a second
# channel gets the same trackers, the same durable flag and the same audit rather
# than a second copy of them. The names below are the Slack-facing spellings the
# ~45 enforcement sites in this package (and the dashboard) already import; each
# is a thin wrapper. The two LRU dicts are ALIASES of the shared objects, not
# copies — a caller (or a test fixture) that mutates one is mutating the tracker
# the shared module reads.
_thread_temporary = privacy_mode._temporary
_thread_incognito = privacy_mode._incognito

_mark_temporary = privacy_mode.mark_temporary
_mark_incognito = privacy_mode.mark_incognito
is_thread_temporary = privacy_mode.is_temporary
is_thread_incognito = privacy_mode.is_incognito

_RESTRICTED_WRITE_MSG = "Memory writes are not allowed in this session mode."

_INCOGNITO_TOKEN_RE = privacy_mode.INCOGNITO_TOKEN_RE
_TEMPORARY_TOKEN_RE = privacy_mode.TEMPORARY_TOKEN_RE


# Auto-titling lives in ``messaging.auto_title`` so both Slack paths and a second
# channel share ONE claim tracker: two turns that resolved to the same session key
# cannot then title it twice. The names below are the Slack-facing spellings this
# package's call sites already use; ``_titled_threads`` is an ALIAS of the shared
# tracker, not a copy.
_titled_threads = auto_title._titled
_mark_titled = auto_title.mark_titled


# Background tasks kept alive to prevent GC mid-execution.
_background_tasks: set[asyncio.Task] = set()  # type: ignore[type-arg]


# Review mode: stores draft text keyed by "channel|thread_ts|uuid" for button/modal
# handlers. Each entry includes the *requester* user_id so handlers can authorize the
# requester (in addition to bot owner) to act on their own drafts.
# Bounded with TTL to prevent memory leaks from abandoned drafts.
_REVIEW_PLACEHOLDER_TS = "review_placeholder"
_REVIEW_DRAFT_TTL = 60 * 60
_REVIEW_DRAFT_MAX = 1024
# key → (draft, requester_user_id, timestamp)
_review_drafts: dict[str, tuple[str, str, float]] = {}


# Frontmatter ``name:`` matcher for cc-plugins agent specs. Pre-compiled at
# module level rather than per-iteration inside the agent-file walk below.
_CC_AGENT_NAME_RE = re.compile(r'^name:\s*["\']?([^"\'\n]+)', re.MULTILINE)


def _iter_cc_agent_names(cc_plugins_dir: Path | None = None) -> Iterator[str]:
    """Yield the ``name:`` from each ``~/.aim/cc-plugins/*/agents/*.md`` agent.

    Single source of truth for walking the cc-plugins agent set: reads each
    Markdown file, parses its YAML ``---`` frontmatter, and yields the declared
    agent name (quotes/whitespace stripped). Files that are unreadable, lack
    frontmatter, or omit ``name:`` are skipped. Iterated in sorted path order
    for deterministic output.
    """
    cc_dir = cc_plugins_dir or (Path.home() / ".aim" / "cc-plugins")
    if not cc_dir.is_dir():
        return
    for md_file in sorted(cc_dir.glob("*/agents/*.md")):
        try:
            raw = safe_read_file_bytes(str(md_file))
            if raw is None:
                continue
            # utf-8-sig: an editor that saves "UTF-8 with BOM" puts U+FEFF before the fence.
            content = raw.decode("utf-8-sig")
            if not content.startswith("---"):
                continue
            frontmatter = content[3 : content.index("---", 3)]
            name_match = _CC_AGENT_NAME_RE.search(frontmatter)
            if not name_match:
                continue
            agent_name = name_match.group(1).strip().strip("\"'")
            if agent_name:
                yield agent_name
        except Exception:
            # One unreadable or malformed agent file must not hide the rest.
            continue


# Linked-slot approvals: keyed by f"{channel}:{approval_msg_ts}", parallel to
# _pending_approvals. Kept separate so the click handler can tell a Slack-native
# approval (answer the backend) from a dashboard-linked one (resolve the slot
# future only).
_linked_approvals: dict[str, _LinkedApproval] = {}


_OUTCOME_APPROVED = "approved"
_OUTCOME_REJECTED = "rejected"

# Block Kit action IDs
_ACTION_APPROVE = "approve_tool"
_ACTION_TRUST = "trust_tool"
_ACTION_REJECT = "reject_tool"
#: What ``handle_interaction`` answers when a shared user's Trust press granted
#: Trust for that person's own turns only. Never a button's action id.
_ACTION_TRUST_OWN = "trust_own_turns"


#: The Slack-owned attributes of :class:`KiroCrewConfig` that a reload copies
#: onto the shared config object. Sections are replaced whole (the dataclass
#: instance from the new load), so a read of ``slack_cfg().slack.<field>`` sees
#: the loader's own coercion of the new value, never a raw copy.
#: ``slack_enterprise_ids`` is absent because it is a derived property over
#: ``slack.allowed_enterprise_ids`` and follows the section automatically.
_SLACK_OWNED_FIELDS: tuple[str, ...] = (
    "slack",
    "messaging",
    "slack_channels",
    "slack_dm_activation",
    "observe_max_messages",
    "observe_ttl_hours",
)


@dataclass
class MessageContext:
    """Service references needed to process a Slack message.

    Groups the 8 service/config parameters that ``handle_message`` needs.
    """

    sessions: SessionManager
    approval_mode: str = APPROVAL_AUTO
    context_builder: ContextBuilder | None = None
    cron_service: CronService | None = None
    conversation_log: ConversationLog | None = None
    consolidator: HistoryConsolidator | None = None
    subagent_manager: SubagentManager | None = None
    task_runner: TaskRunner | None = None


#: Longest span the comment hold keeps before giving up on it. Sized for the
#: three tag families stacked once each at the grammar's own bounds (each
#: line: opener, 16 whitespace, 256 body, closer, 16 trailing whitespace and
#: its newline -- under 300 bytes), so every tail the grammar admits fits; a
#: hold past it is not one and is released as prose rather than withheld to
#: end of turn. Also the bound on the per-byte re-judgement: each byte costs
#: one anchored pass over the hold, so this cap is what keeps a stream of
#: nothing but tags linear.
_COMMENT_HOLD_MAX = 1024


async def handle_message(
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    text: str,
    thread_ts: str | None,
    msg_ts: str,
    user_id: str,
    team_id: str = "",
    approval_mode: str = APPROVAL_AUTO,
    context_builder: ContextBuilder | None = None,
    cron_service: CronService | None = None,
    conversation_log: ConversationLog | None = None,
    consolidator: HistoryConsolidator | None = None,
    subagent_manager: SubagentManager | None = None,
    task_runner: TaskRunner | None = None,
    channel_agent: str | None = None,
    user_display_name: str | None = None,
    action_context: str | None = None,
    target_slot_name: str | None = None,
    route_pinned: bool = False,
    asker_key: str | None = None,
    from_trusted_bot: bool = False,
    channel_activation: str | None = None,
    had_voice_input: bool = False,
    spool_text: str | None = None,
    spool_attachments: int = 0,
    spool_attachment_names: tuple[str, ...] = (),
    _compaction_replay: _CompactionReplay | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    user_meta: dict[str, Any] | None = None,
    interpret_commands: bool = True,
) -> None:
    """Route a Slack message through ACP with streaming and tool approval.

    ``start_priority`` orders a cold start: the Slack event and interaction paths
    pass FOREGROUND for a person's message (rule: ``kiro_crew.start_priority``).

    NOTE: ``from_trusted_bot`` is consumed in the error path (echo-loop suppression)
    and by ``build_message``, which keeps no request of it. Early-reply paths (hook
    auto-reply, !status, !sessions) still post to Slack unconditionally — safe today
    because trusted bots send structured commands (``[TASK:id]``, ``[ACK:id]``) that
    don't match those patterns. Extend if that assumption changes.

    This function accepts individual parameters for backward compatibility.
    New callers can use ``MessageContext`` to group the service parameters.

    *channel_agent* overrides the default agent for this channel (set via
    per-channel config in ``slack.channels``).

    *interpret_commands* says whether *text* may run as a command: a ``!`` command,
    a privacy modifier or a keyword command. An OPTIONS answer passes ``False``: the
    label is model-authored, so it reaches the agent as the answer and never runs.

    *spool_text* / *spool_attachments* are what the user sent before voice-memo
    transcription and file ingestion rewrote *text*. The shutdown spool records
    these, never the ingested *text*, which inlines turn-owned temp paths (dead
    after a restart) and extracted file contents. ``None`` means *text* was not
    ingested (button and interaction re-dispatches), so it is spooled as is.
    *spool_attachment_names* is Slack's name for each of those files, which the
    restart notice lists.

    *_compaction_replay* is set only by this function's own turn, when it re-runs a
    message whose previous attempt was abandoned after a transient compaction
    failure (see the ``STOP_REASON_COMPACTION_FAILED`` branch). Every other
    argument is passed through unchanged, so the replay resolves the same
    session, keeps the same activation and pinning, and can still read the
    attachment files the original text refers to -- their cleanup runs when the
    OUTER call's task ends, after this nested call has returned.
    """
    # Shared Crew fair admission: with it on, a model message re-enters this
    # handler inside its admitted run. Control commands keep their sender gates.
    _sc_args = dict(locals())
    from kiro_crew.shared_crew import turn_gate as _sc_turn_gate

    if (
        _compaction_replay is None
        and not (interpret_commands and _is_control_message(text))
        and not _sc_turn_gate.in_channel_turn()
        and await _sc_turn_gate.admission_on()
    ):
        await _sc_turn_gate.run_slack_message(handle_message, _sc_args)
        return
    Stats().inc_message_received()
    _t0 = time.monotonic()
    # reply_ts is the true Slack thread timestamp (used for posting replies and
    # as the key of thread-indexed maps like SessionMap._thread_to_session and
    # dashboard _slack_to_slot). session_key is the namespaced form used for
    # everything session-scoped (registry, conversation log, thread overrides).
    # Deriving the canonical form HERE keeps the key stable across messages:
    # otherwise the first message would run under the bare thread_ts while the
    # second is rewritten to ``slack:<ts>`` by the linked-thread routing below
    # (the self-link canonicalizes), splitting the live session, the
    # conversation log, and the per-thread override maps across two keys.
    reply_ts = thread_ts or msg_ts
    session_key = canonical_key(reply_ts)

    # Inbound channels-governance gate (off-loop). Slack is a governed transport
    # like the others: a ``channels`` policy that denies ``slack`` stops inbound
    # dispatch on the very next message without a restart (the ProfileStore
    # hot-reloads by mtime). Default OSS build (no policy) permits, so behavior is
    # unchanged. Silently drop on deny — matching how an unauthorized user is
    # ignored — before any hook/command/turn processing.
    if not (
        await channel_inbound_permitted("slack") and not channel_refusal(channel, caller=user_id)
    ):
        logger.info("slack inbound dropped: denied by channels governance policy")
        return

    await _hydrate_thread_overrides(session_key, conversation_log)
    await _hydrate_conv_header(sessions, session_key)
    _hydrate_conv_flags(sessions, session_key)

    _inbound_route = InboundRoute(
        conversation_id=channel,
        text=text if spool_text is None else spool_text,
        user_id=user_id,
        thread_id=reply_ts,
        message_id=msg_ts,
        attachments_dropped=spool_attachments,
        attachment_names=spool_attachment_names,
    )
    if not await admit_inbound_callback(
        sessions,
        channel_type="slack",
        route=_inbound_route,
        restricted=_is_slack_restricted(session_key),
    ):
        return

    # A shared user at the ``chat`` trust level runs no tools: every entry here (a
    # queued message, an OPTIONS or modal answer) takes their own tool-less turn
    # instead, after the channel-governance gate and callback admission above.
    from kiro_crew.config.sections_slack import SHARED_TRUST_CHAT
    from kiro_crew.slack.shared_chat_turn import served_as_chat_user

    # A queued message passes no activation; read the channel's own, so a review
    # channel's hold is never skipped.
    _activation = (
        channel_activation
        if channel_activation is not None
        else slack_cfg().channel_config(channel).activation
    )
    # A ``chat`` user's `/` command or privacy modifier is refused here as on the
    # transport path: the hand-off below runs before the native pre-turn dispatch.
    if shared_trust_of(user_id) == SHARED_TRUST_CHAT and await refuse_shared_command(
        slack,
        channel,
        thread_ts or msg_ts,
        user_id,
        text if spool_text is None else spool_text,
        modifiers=interpret_commands,
    ):
        return
    if await served_as_chat_user(
        slack,
        sessions,
        channel,
        text,
        thread_ts,
        msg_ts,
        user_id,
        review=_activation == ACTIVATION_REVIEW,
        context_builder=context_builder,
        user_display_name=user_display_name,
        start_priority=start_priority,
        inbound_route=_inbound_route,
        inbound_restricted=_is_slack_restricted(session_key),
        asker_key=asker_key,
    ):
        return

    # One turn's inputs and the values its phases hand on (``handler_runtime/turn.py``).
    # The phases run in order, each saying whether the next one runs: the pre-turn
    # dispatch answers a message that needs no model, ``_run_turn`` holds the session
    # and streams the answer, and ``_deliver_answer`` posts it and books the verdict.
    turn = _SlackTurn(
        slack=slack,
        sessions=sessions,
        channel=channel,
        text=text,
        thread_ts=thread_ts,
        msg_ts=msg_ts,
        user_id=user_id,
        team_id=team_id,
        approval_mode=approval_mode,
        context_builder=context_builder,
        cron_service=cron_service,
        conversation_log=conversation_log,
        consolidator=consolidator,
        subagent_manager=subagent_manager,
        task_runner=task_runner,
        channel_agent=channel_agent,
        user_display_name=user_display_name,
        action_context=action_context,
        target_slot_name=target_slot_name,
        route_pinned=route_pinned,
        asker_key=asker_key,
        from_trusted_bot=from_trusted_bot,
        channel_activation=channel_activation,
        had_voice_input=had_voice_input,
        spool_text=spool_text,
        spool_attachments=spool_attachments,
        spool_attachment_names=spool_attachment_names,
        _compaction_replay=_compaction_replay,
        start_priority=start_priority,
        user_meta=user_meta,
        interpret_commands=interpret_commands,
        _t0=_t0,
        reply_ts=reply_ts,
        session_key=session_key,
    )
    try:
        # Everything the turn posts is channel egress, which the owner switch governs.
        with redaction_seams.output_seam(redaction_seams.CHANNELS):
            if await _dispatch_before_turn(turn) and await _run_turn(turn):
                await _deliver_answer(turn)
                await turn.fire_stop_hooks()
    except asyncio.CancelledError:
        # A cancel (``!stop``, warm-pool reclaim, shutdown) can land at any await
        # in any phase, and ``CancelledError`` passes every ``except Exception``
        # arm, so the hand-listed clears in the turn and delivery phases never
        # run. This is the one exit every phase shares. The clear is a tracked
        # task, not an await, so the cancel re-raises at once; at gateway
        # shutdown ``cancel_background_tasks`` may stop it, best-effort.
        track_background_task(asyncio.create_task(turn.clear_working_indicators()))
        raise
    finally:
        # Native Stop's write fence, opened by _run_turn, closes after the answer.
        turn.close_turn_scope()


# ── Slack thread auto-title ─────────────────────────────────────────────
#
# The turn, the claim tracker, the tool-free stream, the prompt and the
# title-cleaning rules all live in ``messaging.auto_title``. Slack supplies the
# one thing that is genuinely per-channel — renaming the Slack thread itself.

_get_auto_title_lock = auto_title.get_lock
_build_title_prompt = auto_title.build_title_prompt


# Every function the owners define runs on this module's globals, so a patch of
# ``kiro_crew.slack.handler.<name>`` reaches it wherever it lives; see
# :mod:`kiro_crew.slack.handler_runtime`. Run once, after this body has bound every name.
_facade_compose(
    globals(),
    (
        _owner_access,
        _owner_agent_names,
        _owner_approvals,
        _owner_commands,
        _owner_commands_yolo,
        _owner_delivery,
        _owner_dispatch,
        _owner_finalize,
        _owner_inbound,
        _owner_permission_ladder,
        _owner_reactions,
        _owner_stream,
        _owner_stream_holds,
        _owner_turn,
        _owner_turn_context,
        _owner_voice,
    ),
)
