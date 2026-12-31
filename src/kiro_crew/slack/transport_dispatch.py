"""Full new-path dispatch: SlackTransport → TurnDriver → SlackRenderer.

When ``messaging.use_transport`` is True, events.py routes inbound Slack
messages here instead of directly calling ``handle_message``. This exercises
the entire messaging abstraction end-to-end:

  SlackTransport.receive() → authorize → normalize
  → dispatch callback:
      session acquire → context build → TurnDriver.run(provider, renderer)
      → SlackRenderer renders to Slack API
      → conversation log + cleanup

The old ``handle_message`` is completely bypassed. Dashboard link paths are
unaffected (they don't go through events.py Slack dispatch).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import redaction_seams, running_bot_turns, runtime_death
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCELLED, is_user_worded_failure
from kiro_crew.config.sections_slack import SHARED_TRUST_CHAT, SHARED_TRUST_OWNER
from kiro_crew.context import session_store_for_turn
from kiro_crew.dashboard.chat_utils import (
    expire_slack_options,
    mint_options_token,
    remember_slack_options,
)
from kiro_crew.dashboard.host_sandbox_refusal import channel_text
from kiro_crew.executors import (
    TURN_BUILD_ADMISSION_TIMEOUT_SECS,
    EmbedAdmissionTimeout,
    run_in_embed_pool,
)
from kiro_crew.hooks import HOOK_REPLY, TOOL_AUTO_APPROVE, TOOL_DENY, hook_gate_kwargs
from kiro_crew.llm_helpers import record_interaction_event, save_conversation_turn_off_loop
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.messaging import auto_title, turn_ceiling
from kiro_crew.messaging.dashboard_live import DashboardLiveRenderer, TeeRenderer
from kiro_crew.messaging.dispatch import (
    admit_inbound_callback,
    build_directive_consumer,
    charge_turn_failure,
    consume_reinjection,
    driver_reinjection_landed,
    driver_turn_landed,
    rearm_reinjection,
    rollback_skill_bodies,
    session_stop_generation,
)
from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE, TurnDriver
from kiro_crew.messaging.empty_turn_copy import GATEWAY_EXIT_TURN_NOTICE, UNFINISHED_TURN_NOTICE
from kiro_crew.messaging.identity import channel_inbound_permitted, publish_turn_identity
from kiro_crew.messaging.inbound_spool import InboundRoute, spool_refused_turn
from kiro_crew.messaging.link import SLACK_NAMESPACE, canonical_key
from kiro_crew.messaging.renderer import DONE, OutputEvent
from kiro_crew.messaging.script_hooks import ScriptHookTurn
from kiro_crew.messaging.turn_ceiling import TurnCeilingExceeded
from kiro_crew.parent_turns import note_turn_landed
from kiro_crew.platform import current_context
from kiro_crew.security import redact, redact_local_paths
from kiro_crew.sel import sel
from kiro_crew.session import process_shutdown_requested
from kiro_crew.session_allocation import SessionClosingError
from kiro_crew.slack import channel_yolo, roles_notice, thread_trust
from kiro_crew.slack.agent_sessions.fence import fenced_turn
from kiro_crew.slack.channel_crew import (
    chat_runs_bot,
    context_template,
    resolve_channel_crew,
)
from kiro_crew.slack.channel_policy import channel_refusal
from kiro_crew.slack.code_channels import joined as joined_code_channel
from kiro_crew.slack.format import escape_mrkdwn
from kiro_crew.slack.handler import (
    _get_default_agent,
    _hydrate_conv_flags,
    _hydrate_conv_header,
    _hydrate_thread_overrides,
    _is_slack_restricted,
    _maybe_auto_title_slack,
    _route_bang_command,
    _should_auto_approve_spawn,
    _thread_agents,
    get_dashboard_state,
    get_orch_cfg,
    is_shared_listed,
    is_slack_session_trusted,
    is_thread_temporary,
    is_yolo_mode,
    maybe_apply_privacy_modifiers,
    maybe_handle_keyword_command,
    maybe_route_linked_thread,
    shared_trust_of,
    shared_user_refused_for_session,
    track_background_task,
)
from kiro_crew.slack.linked_thread_images import pictures_for_row
from kiro_crew.slack.renderer import PARTIAL_TURN_MARKER
from kiro_crew.slack.renderer import SlackApprovalDecider
from kiro_crew.slack.renderer import SlackApprovalDecider as _APPROVAL_REGISTRY
from kiro_crew.slack.renderer import SlackRenderer, _display_safe
from kiro_crew.slack.retry import post_after_rate_limit
from kiro_crew.slack.script_hooks import runs_script_hooks
from kiro_crew.slack.shared_access import SHARED_OWNER_ONLY_TEXT, shared_command_refused
from kiro_crew.slack.shared_chat_turn import run_shared_chat_turn
from kiro_crew.slack.thread_parent import (
    ThreadParent,
    fetch_thread_parent,
    has_prior_turns,
    is_cron_owned,
    is_slack_born,
    parent_prompt_text,
    record_thread_parent,
)
from kiro_crew.slack.thread_replies import (
    ThreadReplies,
    has_noted_turn,
    note_turn,
    replies_since_last_turn,
    settle_steers,
)
from kiro_crew.slack.transport_voice import speak_finished_turn
from kiro_crew.start_priority import StartPriority
from kiro_crew.stats import Stats
from kiro_crew.wrapper_chain import effective_agent

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.cron import CronService
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog, HistoryConsolidator
    from kiro_crew.providers.base import LLMProvider
    from kiro_crew.session import SessionManager
    from kiro_crew.slack.client import SlackClientOps
    from kiro_crew.subagent import SubagentManager
    from kiro_crew.taskrunner import TaskRunner

logger = logging.getLogger(__name__)

#: Canonical kiro-cli agent name for KiroCrew. Used as the final agent
#: fallback so the transport session loads the same MCP surface (incl. the
#: kirocrew-core server that provides ``spawn_run``) as the dashboard/native
#: path. Without it, an empty ``agent.default_agent`` config makes kiro-cli
#: launch under its bare built-in default (no kirocrew-core -> no spawn_run).
#: Mirrors the native path's fallback (``handler.py``: ``_get_default_agent()
#: or "kirocrew"``) and the many ``agent="kirocrew"`` call sites.
_DEFAULT_KIROCREW_AGENT = "kirocrew"

#: Generic reply for a failed transport turn whose error text is not meant for
#: the user (see ``_transport_error_text``).
_TRANSPORT_ERROR_TEXT = "🔧 Something went wrong (transport path). Please try again."

#: Longest error detail posted to Slack, the cap the native path applies to its
#: ``UnknownMemoryStore`` refusal.
_TRANSPORT_ERROR_DETAIL_MAX_CHARS = 1000


def _redacted_error_detail(exc: BaseException) -> str:
    """``str(exc)`` redacted, truncated and made inert as Slack markup.

    Redaction runs before truncation so a cut can never leave the head of a
    credential or path that the full-string passes would have matched. The
    credential scan reads what Slack DISPLAYS as well as the bytes
    (``_display_safe``): ``AKIA*<rest>*`` matches no pattern as written, yet
    Slack renders the emphasis away and shows an intact key. The text
    comes from outside Kiro Crew (a provider error can echo arbitrary input), so
    Slack's entity characters are escaped last: ``<!channel>`` or ``<@U…>`` in it
    must show as text, not notify anyone. Escaping after the cut means the cut can
    never split an escape sequence.
    """
    detail = _display_safe(redact_local_paths(redact(str(exc)))[0])
    return escape_mrkdwn(detail[:_TRANSPORT_ERROR_DETAIL_MAX_CHARS])


def _transport_error_text(exc: BaseException) -> str:
    """User-facing reply for a failed transport turn.

    A classified backend ``AcpError`` (see ``is_user_worded_failure``) carries a
    user-readable reason, for example a throttle or a spent usage limit, so that
    reason is shown under the same ``❌`` prefix the native path uses. The
    message can still quote a host path or a credential from the backend, so it
    goes through the same redaction and length cap as the ``UnknownMemoryStore``
    refusal. Every other failure, including an unclassified ``AcpError``, keeps
    the generic retry text, because its message is internal detail. A host that
    can start no agent gets its fixed text (``channel_text``).
    """
    host_text = channel_text(exc)
    if host_text is not None:
        return host_text
    if isinstance(exc, (UnknownMemoryStore, EmbedAdmissionTimeout)):
        return _redacted_error_detail(exc)
    if is_user_worded_failure(exc):
        return f"❌ {_redacted_error_detail(exc)}"
    return _TRANSPORT_ERROR_TEXT


async def _refresh_dashboard_tab(session_key: str) -> None:
    """Push freshly-written transcript lines into an open dashboard tab.

    The Slack transport persists a turn but owns no dashboard slot, so without
    this an open tab learned about a Slack turn only when the background
    reconciler next ran -- up to 30 seconds later, and later still while a turn
    was in flight. Called after each transcript write so the tab tracks the
    conversation as it happens.

    Best-effort by design: this is presentation bookkeeping, and a dashboard
    that is absent (Slack-only gateway) or erroring must never fail the turn.
    """
    try:
        # Kept function-local ON PURPOSE, unlike the handler accessors above:
        # the gateway supports running Slack-only with no dashboard at all
        # (``--slack-only``), and the dashboard is already optional at runtime
        # here (see the None check below). A module-level import would pull the
        # whole dashboard module graph into the Slack inbound path's import
        # time and make it a hard dependency of a mode that does not use it.
        from kiro_crew.dashboard.channel_slots import surface_channel_state

        state = get_dashboard_state()
        if state is None:
            return
        await surface_channel_state(state, getattr(get_orch_cfg(), "dashboard", None))
    except Exception:
        logger.debug(
            "transport_dispatch: dashboard refresh failed session=%s",
            session_key,
            exc_info=True,
        )


def _dashboard_live_view(
    session_key: str,
    conversation_log: ConversationLog | None,
    *,
    user_logged: bool,
    provenance: dict[str, Any],
) -> DashboardLiveRenderer | None:
    """The live dashboard view for this turn, or ``None`` when there is none.

    A thread whose conversation has a dashboard tab shows the turn there as it
    runs: the tool steps and streamed text a dashboard turn shows, instead of
    "Thinking..." until the reply lands. ``None`` -- the turn runs exactly as it
    would without a dashboard -- when the gateway has no dashboard
    (``--slack-only``), when nothing is persisted for this conversation (no
    transcript, or an incognito/temporary thread), when the user's row did not
    land at receipt (*user_logged*: the steps would be recorded above the
    question they answer), or when the dashboard half cannot be loaded. Whether
    the conversation has an OPEN tab is asked per event.
    """
    if conversation_log is None or not user_logged or _is_slack_restricted(session_key):
        return None
    try:
        state = get_dashboard_state()
        if state is None:
            return None
        # Function-local for the reason given in ``_refresh_dashboard_tab``.
        from kiro_crew.dashboard.channel_live import ChannelLiveSink

        sink = ChannelLiveSink(
            state,
            session_key,
            conversation_log,
            # Re-asked before every frame and write, like the transport's own
            # writes: an ``!incognito`` landing mid-turn stops the live view.
            allowed=lambda: not _is_slack_restricted(session_key),
            provenance=provenance,
        )
    except Exception:
        logger.debug(
            "transport_dispatch: no dashboard live view session=%s", session_key, exc_info=True
        )
        return None
    return DashboardLiveRenderer(sink)


def flat_dm_session_key(channel: str, thread_ts: str | None, *, enabled: bool) -> str | None:
    """The channel-scoped session key a direct message belongs to.

    Slack gives every top-level message its own timestamp, and the Slack session
    key is derived from it, so each plain reply in a DM starts a session that has
    none of the conversation's transcript. With ``slack.dm_single_session`` on, a
    1:1 DM is instead treated as ONE flat conversation keyed by the channel:
    ``slack:<channel_id>``.

    A threaded reply inside that DM keys the same way, on purpose. In a 1:1 DM a
    thread is a layout habit rather than a new topic, so splitting it off leaves
    the branch with none of the conversation it is replying to. Only the SESSION
    merges: the reply is still posted where it was addressed -- channel root for
    a top-level message, back into the thread for a threaded one -- which is the
    caller's ``post_thread_ts`` decision, not this key's.

    Keeping the ``slack:`` namespace with a single scope segment is deliberate.
    It is the same two-segment shape the thread keys already use, so everything
    that treats a Slack key as opaque -- or that reverse-derives from it -- keeps
    working; a four-segment DM bucket would not (``parse_session_key`` rejects
    two-segment Slack keys by design, and callers rely on that).

    Returns None -- meaning "key it by its own timestamp", the historical
    behavior -- when the feature is off or the channel is not a 1:1 DM. Only
    ``D`` ids qualify: a group channel's threads are a deliberate scope boundary,
    and an ``mpim`` is shared with other people, so neither may collapse into one
    conversation.
    """
    if not enabled or not channel.startswith("D"):
        return None
    return f"{SLACK_NAMESPACE}:{channel}"


@redaction_seams.in_seam(redaction_seams.CHANNELS)
@fenced_turn
async def handle_message_transport(
    slack: SlackClientOps,
    sessions: SessionManager,
    channel: str,
    text: str,
    thread_ts: str | None,
    msg_ts: str,
    user_id: str,
    *,
    context_builder: ContextBuilder | None = None,
    conversation_log: ConversationLog | None = None,
    approval_mode: str = APPROVAL_INTERACTIVE,
    agent_override: str | None = None,
    subagent_manager: SubagentManager | None = None,
    task_runner: TaskRunner | None = None,
    cron_service: CronService | None = None,
    reactions_enabled: bool = True,
    show_thinking: bool = True,
    consolidator: HistoryConsolidator | None = None,
    user_display_name: str | None = None,
    gateway: Any | None = None,
    from_trusted_bot: bool = False,
    dm_single_session: bool = False,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    spool_text: str | None = None,
    spool_attachments: int = 0,
    spool_attachment_names: tuple[str, ...] = (),
    had_voice_input: bool = False,
    team_id: str = "",
) -> None:
    """Drive a Slack message through the new transport path end-to-end.

    ``start_priority``: as for ``handler.handle_message`` (rule:
    ``kiro_crew.start_priority``).

    In a code channel another agent runs (the code-channel gate's verdict for
    this message, ``code_channels.joined.verdict_record``) a top-level message
    is answered top-level, and a fresh session first reads the channel's record
    and earlier messages, as untrusted data.

    ``spool_text`` / ``spool_attachments`` / ``spool_attachment_names``: as for
    ``handler.handle_message`` -- the pre-ingestion message the shutdown spool
    records instead of *text*, and the names of its files.

    ``had_voice_input``: as for ``handler.handle_message`` -- the message carried a
    transcribed voice memo, answered in kind under ``voice_reply.auto_reply_to_voice``.

    This replaces handle_message when the feature flag is on. It uses
    TurnDriver + SlackRenderer instead of the inline stream loop.

    ``gateway`` is the orchestrator that owns this dispatch (when the caller
    has one): its ``dashboard_state`` attribute supplies the live gateway
    state to the session-directive consumer, so a monitor directive on a
    dashboard-owned thread can resolve the slot instead of failing closed on
    the sessions-backed stand-in.
    """
    Stats().inc_message_received()
    _t0 = time.monotonic()
    inbound_text = text if spool_text is None else spool_text
    # Same key discipline as native handle_message: reply_ts is the bare Slack
    # thread timestamp (posting + thread-index key); session_key is the
    # canonical namespaced form (registry, conversation log, thread overrides
    # shared with handler.py module dicts).
    reply_ts = thread_ts or msg_ts
    session_key = canonical_key(reply_ts)

    # Where the CONVERSATION is posted, which a flat DM separates from reply_ts:
    # None means channel root. reply_ts keeps its thread-index meaning either way
    # (it is still a real Slack timestamp, and still what the reverse index and
    # the reaction target are keyed by), so only the posting half moves.
    post_thread_ts: str | None = reply_ts
    _flat_key = flat_dm_session_key(channel, thread_ts, enabled=dm_single_session)
    if _flat_key:
        session_key = _flat_key
        # Only a TOP-LEVEL message moves to channel root. A threaded reply keeps
        # answering inside its thread -- the session merged, the layout did not,
        # and answering at root would strand the reply away from the question.
        if thread_ts is None:
            post_thread_ts = None
    # A code channel reads as one flowing session: a top-level message is answered
    # top-level, a threaded one in its thread (Slack's lifecycle guide, #working).
    # Only the posting moves; the session stays keyed by the message, as before.
    # Read from the gate's verdict, so a message held or queued before its turn keeps it.
    code_channel_info = joined_code_channel.verdict_record(channel, msg_ts)
    _joined = code_channel_info is not None
    if _joined and thread_ts is None:
        post_thread_ts = None

    # ── Resolve the thread to its OWNING session (mirrors native handle_message) ──
    # canonical_key above is purely syntactic: it namespaces the bare thread ts
    # into ``slack:<ts>``. That is only the right session when this thread was
    # BORN in Slack. A thread created by the dashboard's send-to-Slack action
    # belongs to that dashboard session, and the binding lives in the thread
    # index (keyed by the bare thread_ts, not the namespaced key). Without this
    # lookup a reply in such a thread mints a brand-new ``slack:<ts>`` session
    # -- forking one conversation into two, with the reply landing in a session
    # that has none of the dashboard context. reply_ts stays untouched: it is
    # still the Slack timestamp we post and react to.
    linked_session_key: str | None = None

    async def _resolve_thread_owner(stage: str) -> None:
        """Re-read which session owns this thread, and route this turn there.

        Ownership is RE-READ at each decision point rather than cached, because
        this function awaits many times before the turn is acquired: inbound
        governance, the hook path, the privacy modifiers and session acquisition
        all yield. A dashboard send-to-Slack landing in any of those windows
        claims the thread, and every decision taken from a stale reading
        afterwards is wrong -- the reply runs in a session with none of the
        dashboard context, and an unguarded ``set_slack_link`` overwrites the
        newer binding so all later replies misroute too. Cheap to repeat: it is
        an in-memory dict read off the thread index.
        """
        nonlocal session_key, linked_session_key
        while True:
            owner = sessions.get_session_for_thread(reply_ts)
            # A flat DM ignores a SELF-DERIVED owner. ``slack:<reply_ts>`` is the
            # per-thread session this feature exists to stop splitting off, and a
            # thread claimed before the flag was turned on (owner == that key), or
            # never claimed at all (owner None, candidate falls back to it), would
            # otherwise pull the turn back out of the merged conversation. Keep the
            # channel-scoped ``_flat_key`` already in ``session_key`` and register
            # no thread link. Any OTHER owner is a real binding elsewhere (a
            # dashboard send-to-Slack), which still wins through the loop below.
            if _flat_key and (owner is None or owner == canonical_key(reply_ts)):
                # Pin ``session_key`` back to ``_flat_key`` and do not reroute.
                # The reset is not redundant: an EARLIER _resolve_thread_owner
                # call in this turn may have moved session_key to a real
                # dashboard owner, and if that binding is later revoked (owner is
                # now None or the self-derived ``slack:<reply_ts>`` key) this
                # branch must not leave the turn pointing at the stale dashboard
                # session -- otherwise its context would be posted to Slack.
                # ``linked_session_key`` still mirrors the CURRENT thread-owner
                # reading (``owner``), because the pre-acquisition stability loop
                # compares it against a fresh ``get_session_for_thread(reply_ts)``
                # to decide it may proceed -- forcing it to None would never equal
                # that reading and spin forever. The self-link write downstream is
                # separately gated on ``not _flat_key``, so a flat DM still
                # registers no thread link.
                session_key = _flat_key
                linked_session_key = owner
                return
            candidate_key = owner or canonical_key(reply_ts)
            if candidate_key != session_key:
                await _hydrate_thread_overrides(candidate_key, conversation_log)
                await _hydrate_conv_header(sessions, candidate_key)
                # The worker reads may yield to a new thread owner. Resolve that
                # owner before publishing either routing key.
                if sessions.get_session_for_thread(reply_ts) != owner:
                    continue
                _hydrate_conv_flags(sessions, candidate_key)
                logger.info(
                    "🔗 Slack thread %s owned by %s (at %s) — routing there",
                    session_key,
                    candidate_key,
                    stage,
                )
                session_key = candidate_key
            linked_session_key = owner
            return

    await _resolve_thread_owner("inbound")

    # Inbound channels-governance gate (off-loop), same as native handle_message:
    # a ``channels`` policy that denies ``slack`` drops the message before any
    # processing. Default build (no policy) permits — behavior unchanged.
    if not (
        await channel_inbound_permitted("slack") and not channel_refusal(channel, caller=user_id)
    ):
        logger.info("slack inbound (transport) dropped: denied by channels governance policy")
        return

    # ── Re-hydrate durable thread state FIRST (mirrors native ordering) ──
    # The per-thread agent/project overrides AND the durable incognito/temporary
    # privacy flags must be restored before ANY early path consults
    # _is_slack_restricted — the hook auto-reply, the !temporary/!incognito
    # modifiers, and the keyword commands all gate conversation-log writes on it.
    # After a gateway restart the in-memory flag maps (_thread_incognito /
    # _thread_temporary) start empty; hydrating late (at session acquisition)
    # would let a hook/spawn/cron turn on a previously-incognito thread
    # get logged before the durable flag was reloaded. Native hydrates right
    # after session_key, so we match it. Idempotent:
    # _hydrate_thread_overrides guards repeated I/O per session.
    await _hydrate_thread_overrides(session_key, conversation_log)
    await _hydrate_conv_header(sessions, session_key)
    await _resolve_thread_owner("post-hydration")
    _hydrate_conv_flags(sessions, session_key)

    inbound_route = InboundRoute(
        conversation_id=channel,
        text=inbound_text,
        user_id=user_id,
        thread_id=reply_ts,
        message_id=msg_ts,
        attachments_dropped=spool_attachments,
        attachment_names=spool_attachment_names,
    )
    if not await admit_inbound_callback(
        sessions,
        channel_type="slack",
        route=inbound_route,
        restricted=_is_slack_restricted(session_key),
    ):
        return

    # Resolve the agent early so ALL persist paths can forward it — including
    # the hook auto-reply below, whose write CREATES the session file when a
    # hook answers the first message in a thread (the metadata header records
    # the agent only on the creating append, so a missed site pins the session
    # to "default" forever). Mirrors native handle_message, which resolves
    # _agent right after hydration for exactly this reason. Re-resolved again
    # at session acquisition below, after the late ownership re-resolution can
    # move session_key.
    _agent = (
        _thread_agents.get(session_key)
        or agent_override
        or _get_default_agent()
        or _DEFAULT_KIROCREW_AGENT
    )

    # Entry marker: lets operators confirm the NEW transport path handled a
    # message (grep gateway.log for "transport_dispatch: handling"). Fires for
    # every message including the status/ping shortcuts below.
    logger.info("transport_dispatch: handling message session=%s user=%s", session_key, user_id)

    # ── Linked thread intercept: route to a linked dashboard slot if any ──
    # Shared with native handle_message so a thread linked via
    # !link-to-dashboard routes into its dashboard slot (with the same
    # auth recheck + bang fall-through) instead of spawning a fresh session.
    # A shared user (slack.shared_access) sends no harness `/` command and no
    # privacy modifier; refused before the linked-thread hand-off, as on native.
    # Judged on what the user typed, not the ingested text (see handle_message).
    if shared_command_refused(user_id, inbound_text):
        sel().log_api_access(
            caller=user_id,
            operation="slack.owner_command",
            outcome="denied",
            source="slack",
            resources=channel,
            error="shared user command",
        )
        await slack.post_message(channel, SHARED_OWNER_ONLY_TEXT, reply_ts)
        return
    if await maybe_route_linked_thread(
        text,
        session_key,
        user_id,
        channel,
        slack,
        reply_ts,
        had_voice_input=had_voice_input,
        team_id=team_id,
    ):
        return

    # ── A shared user's trust level (slack.shared_access.trust, trust_by_user) ──
    # ``chat`` runs no tools, in a session of the user's own, and none of the
    # owner's machinery below. ``prompt`` (the default) asks for every tool call and
    # the shared user answers it, whatever the approval mode or an owner !yolo
    # says, so the turn is made interactive here and the gate's auto-approve by name
    # is dropped in ``_tool_gate``. ``owner`` leaves the turn exactly as it was.
    _shared_trust = shared_trust_of(user_id)
    if _shared_trust == SHARED_TRUST_CHAT:
        await run_shared_chat_turn(
            slack,
            sessions,
            channel,
            text,
            thread_ts,
            msg_ts,
            user_id,
            context_builder=context_builder,
            reactions_enabled=reactions_enabled,
            show_thinking=show_thinking,
            user_display_name=user_display_name,
            start_priority=start_priority,
            inbound_route=inbound_route,
            flat_dm=_flat_key is not None,
            inbound_restricted=_is_slack_restricted(session_key),
        )
        return
    _shared_asks_every_call = _shared_trust not in (None, SHARED_TRUST_OWNER)
    if _shared_asks_every_call:
        approval_mode = APPROVAL_INTERACTIVE

    # ── Hook: auto-reply before touching the LLM (mirrors native) ──
    # A HOOK_REPLY from the context builder's hooks short-circuits the turn: post
    # the canned reply, log it, and return WITHOUT spawning an LLM session — same
    # as native handle_message. Without this the transport path would start a
    # full (billable, slower) turn for a message a hook already answers.
    if context_builder:
        hook_result = context_builder.hooks.on_message(text)
        if hook_result.action == HOOK_REPLY:
            await slack.post_message(channel, hook_result.text, post_thread_ts)
            if conversation_log and not _is_slack_restricted(session_key):
                await save_conversation_turn_off_loop(
                    conversation_log,
                    session_key,
                    text,
                    hook_result.text,
                    source_thread=session_key,
                    source_user=user_id,
                    agent=_agent,
                    ingested_images=pictures_for_row(session_key),
                )
            return

    # ── Quick shortcuts (no session needed) ──
    _lower = text.strip().lower()
    # Owner-only: the counts are the host's (slack.shared_access).
    if _lower == "status" and not is_shared_listed(user_id):
        # Use the platform identity seam (native migrated to this) rather than
        # importing the OSS SSO stub directly — keeps the CPP boundary intact
        # and returns the real SSO line under the enterprise companion context.
        mw = await current_context().identity.status_line(prefix=" · sso")
        await slack.post_message(channel, Stats().summary() + mw, post_thread_ts)
        return
    if _lower == "ping":
        await slack.post_message(channel, "pong", post_thread_ts)
        return

    # ── !temporary / !incognito privacy modifiers (shared with native) ──
    # Strip + apply the modifier (set the durable flag) BEFORE anything reaches
    # the LLM, so incognito/temporary actually take effect on the default-ON
    # transport path and the modifier token never leaks into the prompt. Mirrors
    # native ordering (modifiers before spawn/run/cron).
    # Re-read ownership BEFORE the modifiers run: they call set_slack_link
    # unconditionally (handler.py), so acting on a key that went stale while
    # governance and the hook path awaited would overwrite a dashboard binding
    # created in that window and misroute every later reply in this thread.
    await _resolve_thread_owner("pre-privacy")
    _cmd_text = re.sub(r"^<@[A-Z0-9]+(?:\|[^>]*)?>\s*", "", text.strip())
    # post_thread_ts, not reply_ts: it is None for a top-level flat DM, so the
    # confirmation lands where the modifier was typed. link_thread is separate --
    # a flat DM's session is keyed by the channel, so it registers no thread even
    # when the modifier arrives inside one.
    text, _cmd_text, _only_modifier = await maybe_apply_privacy_modifiers(
        text,
        _cmd_text,
        session_key,
        user_id,
        channel,
        slack,
        sessions,
        post_thread_ts or "",
        not _flat_key,
    )
    if _only_modifier:
        # Message was nothing but the modifier(s) — no LLM turn.
        return

    # ── !compact, the owner / allowed-user ``!`` commands and /agent <name> ──
    # The SAME router and sender gate the native path runs at this point, on the
    # text with the mention and modifiers already stripped. A message it answers
    # (run, denied, or replied to) never reaches the model. reply_ts, as for the
    # keyword commands below: !title and !dashboard key the thread by it.
    if await _route_bang_command(
        _cmd_text,
        slack,
        sessions,
        channel,
        reply_ts,
        msg_ts,
        session_key,
        user_id,
        conversation_log,
    ):
        return

    # ── Path-independent keyword commands: sessions / spawn / run / cron ──
    # These need no LLM session (they dispatch to the subagent/task/cron
    # services or render the sessions view), so they run here alongside the
    # status/ping shortcuts. This is the SAME helper the native path uses, so
    # both paths share one implementation. handle_sessions defaults to True
    # here (unlike native, which keeps its own earlier sessions block) because
    # the transport path has no !temporary/!incognito modifier machinery that
    # could rewrite text into a bare "sessions" match.
    if await maybe_handle_keyword_command(
        text,
        slack,
        sessions,
        channel,
        reply_ts,
        msg_ts,
        session_key,
        user_id,
        conversation_log,
        subagent_manager=subagent_manager,
        task_runner=task_runner,
        cron_service=cron_service,
        channel_agent=agent_override,
    ):
        return

    # ── "Always use conductor mode": a new thread opens as a Conductor thread ──
    # The same step the native path takes here, below every command above, so only
    # a message about to start a normal chat is asked.
    from kiro_crew.slack import conductor_thread

    if await conductor_thread.start_by_default(
        slack,
        sessions,
        conversation_log,
        channel,
        reply_ts,
        msg_ts,
        user_id,
        _cmd_text,
        session_key,
        had_voice_input=had_voice_input,
    ):
        return

    # A new turn supersedes whatever question the previous one ended on, so any
    # OPTIONS control still live in this thread stops being answerable.
    #
    # Placed HERE, below every short-circuit above, because only a message that
    # actually starts a turn supersedes anything. ``ping``, ``status``, a
    # modifier-only message, a hook's canned reply and the keyword commands all
    # answer and return WITHOUT running the agent, so the conversation has not
    # moved and the pending question is still the one being waited on --
    # expiring for those spends a live control and leaves valid choices
    # unanswerable, the exact inverse of the stale click this lifecycle exists to
    # prevent. Keeping it at one point below the short-circuits, rather than
    # guarding each of them, means a shortcut added later inherits the right
    # behaviour instead of silently reintroducing this.
    #
    # Resolve the OWNING session, not the key derived above: the control is
    # recorded under whichever session owns the thread, and for a
    # dashboard-linked thread that is its ``dashboard:chat-N`` key. Expiring
    # under the wrong key silently no-ops and leaves the control clickable.
    await expire_slack_options(
        cast("DashboardState | None", get_dashboard_state()),
        sessions.get_session_for_thread(reply_ts) or session_key,
    )

    client: LLMProvider | None = None
    _acquired = False
    renderer: SlackRenderer | None = None
    # Hoisted above the try deliberately: the failure path reads both to decide
    # whether partial assistant output still needs rescuing, and the turn can
    # die anywhere inside the try — including before the points inside it that
    # assign them — which would make the except branch raise NameError while
    # handling the original error.
    _logged_user_turn = False
    _stamped_turn = False
    # Whether a re-projection left this turn holding the replay gap.
    _reprojected = False
    # Post-compaction re-injection bookkeeping for the finally: whether this
    # turn consumed the one-shot flag, whether it landed (recorded success), and
    # whether its context is in the conversation (``driver_reinjection_landed``,
    # which also keeps a capped turn); the re-arm reads the last.
    _needs_reinjection = False
    _turn_landed = False
    _reinjection_landed = False
    # The settle call for the tab notices THIS turn's build read, settled in the finally.
    _tab_notices: list[Any] = []
    # The turn's driver, for the finally: it records whether the backend
    # compacted the session, on every exit path.
    driver: TurnDriver | None = None
    # This turn's live dashboard view, for the except and finally: its step writes
    # are settled before any reply write there, and stopped once the turn ends.
    _live: DashboardLiveRenderer | None = None
    # This turn's thread-replies read; its watermark moves in the finally.
    _thread_replies: ThreadReplies | None = None
    bot_turn = object()

    try:
        # ── Fire the ack reaction + working status IMMEDIATELY, before the
        # (potentially slow, cold-start) session acquisition. SlackRenderer
        # needs no client, so we construct it up front and reuse it for the
        # driver. This matches native handle_message ordering (react first,
        # spawn session after) so the user sees feedback without waiting for
        # kiro-cli to warm up. on_turn_start is idempotent (the driver's later
        # call no-ops). ──
        decider = (
            SlackApprovalDecider(session_key=session_key, requester=user_id)
            if approval_mode == APPROVAL_INTERACTIVE
            else None
        )
        renderer = SlackRenderer(
            slack,
            channel,
            post_thread_ts,
            react_ts=msg_ts,
            reactions_enabled=reactions_enabled,
            show_thinking=show_thinking,
            decider=decider,
            user_id=user_id,
            # The restricted-session ceiling on shipping local bytes, the same
            # signal that denies artifact registration: a conversation the user
            # marked temporary or incognito must not upload files into a Slack
            # channel, where they persist for everyone who can read it. Defaulting
            # this True while nothing passed it meant the ceiling did not exist.
            uploads_allowed=not _is_slack_restricted(session_key),
        )
        await renderer.on_turn_start()

        # ── Session acquisition (same as handle_message) ──
        # Durable thread overrides + conv flags were already hydrated at the top
        # of this function (before the hook/privacy/keyword early paths), so we
        # do not re-hydrate here.

        # ── Final ownership check, as late as possible before we commit ──
        # The resolution at the top of this function is the one hydration and the
        # !temporary / !incognito handlers needed, but it is many awaits old by
        # now (inbound governance, the hook path, renderer start). Re-resolve
        # here so the turn is ACQUIRED under the thread's current owner instead
        # of a stale one -- otherwise a Link-to-Dashboard click landing in that
        # window leaves this reply running in a contextless Slack session.
        # Deliberately before the _agent resolution below, which is keyed by
        # session_key. A change that lands DURING get_or_create is not handled
        # here: the turn stays in whoever owned the thread at acquisition, and
        # the self-link guard below keeps the index uncorrupted either way.
        while True:
            await _resolve_thread_owner("pre-acquisition")
            owner_before_memory = linked_session_key
            try:
                _memory_store = await session_store_for_turn(context_builder, session_key)
            except UnknownMemoryStore:
                if sessions.get_session_for_thread(reply_ts) != owner_before_memory:
                    continue
                raise
            if sessions.get_session_for_thread(reply_ts) == owner_before_memory:
                break
        # The owner may have linked this thread to a code channel's session since the
        # linked-thread check ran: a shared user's turn never runs there.
        if await shared_user_refused_for_session(user_id, session_key, reply_ts, channel):
            return
        if decider is not None:
            # The decider was constructed with the pre-reroute key, and that key
            # is what maps a human's Trust click back to a session. Leaving it
            # stale would apply Trust to the wrong session. Same object the
            # renderer and driver hold, so re-pointing it here is sufficient.
            decider.session_key = session_key

        # Re-resolve the kiro-cli agent: the early resolution above serves the
        # pre-acquisition persist paths (hook auto-reply), but the ownership
        # re-resolution just above can move session_key, and a !agent override
        # may have landed since. Thread override (set via !agent), then the
        # per-channel override (slack.channels.<id>.agent), then the configured
        # default win; otherwise fall back to the canonical "kirocrew" agent so
        # the session loads kirocrew-core (spawn_run) rather than kiro-cli's bare
        # built-in default. In the Slack path these values are kiro agent names,
        # passed straight through to get_or_create. Mirrors native handle_message.
        _agent = (
            _thread_agents.get(session_key)
            or agent_override
            or _get_default_agent()
            or _DEFAULT_KIROCREW_AGENT
        )
        # A channel bound to a Crew agent RECORD runs as that record: its
        # kiro_agent as the mode, its name as crew_agent, its workspace as cwd
        # (slack/channel_crew.py). Only when the selected agent IS the channel's
        # binding -- a thread value equal to it is that binding restored from the
        # transcript header by ``_hydrate_thread_overrides`` -- or the thread's own
        # agent (``!bot`` puts a thread on a Crew Bot; a name that is no
        # ``config.agents`` key resolves to nothing and passes through). A
        # dashboard-linked session runs it only when that chat runs that Bot, and
        # is passed no cwd.
        # ``_agent`` stays the record's name for the transcript header; the
        # context builder takes the record's template (``context_template``).
        _channel_crew = (
            await asyncio.to_thread(resolve_channel_crew, _agent)
            if _agent in (_thread_agents.get(session_key), agent_override)
            else None
        )
        if (
            _channel_crew is not None
            and not is_slack_born(session_key)
            and not await asyncio.to_thread(
                chat_runs_bot, session_key, _channel_crew.crew_agent, conversation_log
            )
        ):
            _channel_crew = None
        _context_agent = await asyncio.to_thread(context_template, _agent, _channel_crew)
        _alloc: dict[str, Any] = (
            _channel_crew.allocation_kwargs(with_cwd=is_slack_born(session_key))
            if _channel_crew
            else {"agent": _agent}
        )
        # Before the session starts: a thread bound to a Bot or Crew agent record gets
        # no background jobs (``agent_sdk.background_tasks.note_slack_binding``).
        from kiro_crew.agent_sdk.background_tasks import note_slack_binding

        # A Code channel's top-level turn answers on the channel timeline, where no
        # wake reader posts yet (see the watch below): it starts with jobs off too.
        note_slack_binding(session_key, bound=_channel_crew is not None or post_thread_ts is None)
        # The claim token is minted inside the acquire, the instant get_or_create
        # returns and before any await, so the fenced re-projection reads this
        # turn's session and never a successor; the Stop count it carries cancels
        # the turn before it streams.
        from kiro_crew.agent_sdk.spec_hooks import (
            acquire_with_token,
            reproject_unattended_claim,
            running_agent,
        )

        (client, is_new, resumed), _claim_token = await acquire_with_token(
            sessions, session_key, channel_id=channel, start_priority=start_priority, **_alloc
        )
        _acquired = True
        _stop_gen_at_entry = _claim_token.stop_gen
        hook_turn = (
            ScriptHookTurn.stoppable(sessions, session_key, text)
            if runs_script_hooks(channel, user_id)
            else None
        )
        # A KAS batch that auto-approves what a PreToolUse hook now covers is reset
        # and claimed again under the replay gap, which the ``finally`` closes after
        # the release.

        async def _reclaim() -> tuple[tuple[Any, bool, bool], Any]:
            got, tok = await acquire_with_token(
                sessions, session_key, channel_id=channel, start_priority=start_priority, **_alloc
            )
            return got, tok.entry

        _reprojection = await reproject_unattended_claim(
            sessions,
            session_key,
            running_agent(client, _agent),
            (client, is_new, resumed),
            _reclaim,
            _claim_token,
        )
        client, is_new, resumed = _reprojection.claimed
        assert client is not None
        _reprojected = _reprojection.reprojected
        if _reprojection.superseded or (
            _reprojection.reprojected
            and session_stop_generation(sessions, session_key) != _stop_gen_at_entry
        ):
            # A Stop while the session was re-projected, or a hard Stop that
            # replaced it with a successor another turn owns: nothing ran.
            await renderer.dispatch(OutputEvent(kind=DONE, stop_reason=STOP_REASON_CANCELLED))
            return
        await running_bot_turns.begin_channel(
            bot_turn, sessions, session_key, _alloc.get("agent"), _alloc.get("crew_agent")
        )
        # Authorize the outbound-image root, which only exists once the provider
        # does. Unauthorized, `_upload_root` stays empty and `_uploads_enabled()`
        # is permanently False, so the whole extract-and-upload path is dead while
        # `files_outbound=True` advertises it: an agent that writes
        # `![chart](/tmp/chart.png)` ships the raw path as text. The root is the
        # provider's own resolved cwd, which is what bounds extraction to files
        # the session may read. Mirrors the Discord dispatcher. The runtime's own
        # `$KIROCREW_SCRATCH` goes beside it: that is where the agent is told to
        # stage screenshots, and it is never under the cwd. Read defensively, like
        # the other channels: a client without it must cost the scratch root,
        # never the turn.
        renderer.authorize_upload_root(
            client.cwd, scratch_root=str(getattr(client, "work_scratch_dir", None) or "")
        )
        # Expire AGAIN, now that the turn is serialized. The pass above (just
        # before the turn machinery) runs before `get_or_create` waits its turn,
        # so two messages arriving together both clear the control while it is
        # still the OLD one — then the first turn ends by posting a NEW control,
        # which the second turn never expires because its only pass already
        # happened. The user is left with live buttons from a question the
        # conversation has already moved past, which is the exact defect this
        # path exists to prevent. Same staleness reasoning as the FRESH thread
        # read below.
        await expire_slack_options(
            cast("DashboardState | None", get_dashboard_state()),
            sessions.get_session_for_thread(reply_ts) or session_key,
        )
        if is_new:
            await sessions.set_channel(session_key, channel)
        if (
            not _flat_key
            and not linked_session_key
            and not sessions.get_session_for_thread(reply_ts)
        ):
            # Three conditions, deliberately. The first excludes a flat DM: its
            # session is keyed by the channel, not by a thread, so binding it to
            # a thread would hand the dashboard mirror one thread to post into
            # while the conversation spans the whole DM -- and with several
            # threads the scalar slack_thread_ts would just keep flipping to
            # whichever spoke last. Routing needs no claim here anyway: the flat
            # key is DERIVED from the channel, so it is recomputed rather than
            # looked up. The channel binding it does need is set_channel above.
            #
            # The second is the routing decision made at the top of this
            # function. The third is a FRESH read, because that decision is many
            # awaits old by now -- inbound governance, the hook path and session
            # acquisition all yield -- and a dashboard send-to-Slack landing in
            # that window would claim this thread after we looked. Self-linking
            # on the stale value would overwrite that newer binding and send
            # every later reply to the wrong session. Only claim a thread that is
            # STILL unclaimed; the turn itself continues on the session we
            # already acquired.
            #
            # reply_ts (not session_key) is the true Slack timestamp -- storing
            # the namespaced key as slack_thread_ts would corrupt reply routing.
            sessions.set_slack_link(session_key, reply_ts, channel)
        # Publish this turn's session identity so managed MCP tools resolve
        # X-Session-Key; one shared writer lives in messaging.identity.
        await publish_turn_identity(sessions, session_key)
        # A native thread reads the turn a background job's end starts (``slack.wake_turns``).
        from kiro_crew.agent_sdk.background_tasks import provider_wake_request
        from kiro_crew.slack import wake_turns

        wake_turns.watch(
            client,
            slack=slack,
            sessions=sessions,
            channel=channel,
            thread_ts=thread_ts,
            reply_ts=reply_ts,
            team_id=team_id,
            session_key=session_key,
            agent=_alloc.get("agent"),
            spec_agent=_context_agent,
            approval_mode=approval_mode,
            context_builder=context_builder,
            conversation_log=conversation_log,
            consolidator=consolidator,
            cron_service=cron_service,
            subagent_manager=subagent_manager,
            task_runner=task_runner,
            channel_agent=agent_override,
            # A Code channel answers this message on its timeline, which the wake's
            # thread reply would not follow: no runner here, so the next message
            # there reads the job-end turn (its asks refused) and answers in place.
            # shortcut: carry the posting target to the wake when this is needed.
            skip=post_thread_ts is None,
        )
        # A job-end turn still pending is read first, under its own rules and before
        # this message's opener is noted, so this prompt's drain does not take it over.
        if await wake_turns.read_before_prompt(client, session_key):
            # The wake ended unfinished and the engine may still count it running:
            # reset as an unfinished typed turn does, and ask for the message again.
            await wake_turns.recover_for_typed(
                sessions, session_key, slack, channel, post_thread_ts, client
            )
            await renderer.dispatch(OutputEvent(kind=DONE, stop_reason=STOP_REASON_CANCELLED))
            return
        # A shared user's message marks this session so its Crew tools stay off the
        # owner's data; the owner's own clears it (slack.turn_requester).
        from kiro_crew.slack.turn_requester import note_slack_turn

        note_slack_turn(session_key, user_id)
        # The same opening, for the ``permissions`` tool: it answers a card request
        # only while this task runs a turn the owner's own message opened.
        from kiro_crew.slack.permission_cards import note_slack_opener

        note_slack_opener(
            session_key,
            user_id,
            typed=True,
            channel=channel,
            reply_ts=reply_ts,
            post_thread_ts=post_thread_ts,
            sessions=sessions,
        )

        # ── Thread parent, for a Slack-born session opened inside a thread ──
        # A reply in a thread this conversation did not start -- the owner
        # answering an agent's DM, a reply under a cron post -- otherwise opens a
        # session knowing only the reply. Read once, on a fresh session with no
        # prior turns; recorded BEFORE the receipt row below so the transcript
        # shows it above the reply. A cron-owned thread reads it for the prompt
        # only, on any fresh session. See ``slack/thread_parent.py``.
        _thread_parent: ThreadParent | None = None
        # One transcript read serves the parent and the thread-replies checks.
        _prior: bool | None = None
        _slack_born = is_slack_born(session_key)
        if (
            is_new
            and not resumed
            and thread_ts
            and thread_ts != msg_ts
            and (
                is_cron_owned(session_key)
                or (
                    _slack_born
                    and not (_prior := await has_prior_turns(conversation_log, session_key))
                )
            )
        ):
            _record_parent = bool(
                conversation_log and _slack_born and not _is_slack_restricted(session_key)
            )
            _thread_parent = await fetch_thread_parent(
                slack, channel, thread_ts, with_author=_record_parent
            )
            if _thread_parent is not None and _record_parent:
                assert conversation_log is not None
                await record_thread_parent(
                    conversation_log, session_key, _thread_parent, agent=_agent
                )

        # ── Thread replies since this conversation's last turn in the thread ──
        # Read BEFORE the receipt row below, which would otherwise count as a
        # prior turn. Context only: who gets answered was decided above.
        if context_builder and thread_ts and thread_ts != msg_ts:
            if _prior is None and not has_noted_turn(session_key, thread_ts):
                _prior = await has_prior_turns(conversation_log, session_key)
            _first_turn = not has_noted_turn(session_key, thread_ts) and not _prior
            _thread_replies = await replies_since_last_turn(
                slack,
                channel,
                thread_ts,
                msg_ts,
                session_key=session_key,
                first_turn=_first_turn,
            )

        # ── A code channel another agent runs: its record and earlier messages ──
        # Read once, by a fresh session, BEFORE the receipt row below (which would
        # count as a prior turn). Context only: who gets answered was decided above.
        _code_channel_text: str | None = None
        if _joined and context_builder and is_new and not resumed:
            if _prior is None:
                _prior = await has_prior_turns(conversation_log, session_key)
            if not _prior:
                # Up to this message, not its thread's root: later top-level posts count.
                _code_channel_text = await joined_code_channel.channel_context(
                    slack, code_channel_info, channel, msg_ts, session_key=session_key
                )

        # ── Conversation log: the user's turn, at RECEIPT ──
        # Recorded BEFORE the turn runs rather than alongside the reply
        # afterwards. Writing both rows at the end meant the message did not
        # exist anywhere for the whole duration of the turn, so a dashboard tab
        # had nothing to show until the reply was already finished -- and both
        # rows then carried effectively the same timestamp, losing how long the
        # turn actually took. ``session_key`` is final by this point: the
        # thread-owner re-resolution and session acquisition above are done, so
        # this cannot write under a key the turn later abandons.
        #
        # Slack-restricted (incognito / temporary) sessions are skipped at BOTH
        # write points, so a restricted session still persists nothing. Note
        # this is a skip-at-each-write guarantee, not a single-write one:
        # because Slack events dispatch concurrently, an `!incognito` that
        # lands mid-turn suppresses only the reply -- the question row is
        # already durable by then.
        if conversation_log and not _is_slack_restricted(session_key):
            try:
                # Off the loop deliberately. ``ConversationLog.append`` takes a
                # cross-process flock, and ON the event loop that primitive
                # makes a single NON-BLOCKING acquire and raises on any
                # concurrent holder -- so calling it inline would both write to
                # disk on the loop and silently drop this row whenever another
                # writer happens to hold the lock.
                #
                # Awaited via to_thread rather than routed through
                # ``append_off_loop`` because that helper is fire-and-forget:
                # the tab refresh below must not run until the row is actually
                # on disk (it reads the file), and a failure here has to be
                # visible so the post-turn fallback can cover the whole turn.
                await asyncio.to_thread(
                    conversation_log.append,
                    session_key,
                    "user",
                    text,
                    source_thread=session_key,
                    source_user=user_id,
                    # This is the write that creates the session file, and the
                    # metadata header records the agent only when the creating
                    # append supplies it — omit it and the dashboard forever
                    # shows this session as "default" even though the turn ran
                    # under ``_agent`` (see ConversationLog.append docstring).
                    agent=_agent,
                    # A dashboard chat's row outlives this task's temp files.
                    ingested_images=pictures_for_row(session_key),
                )
                _logged_user_turn = True
            except Exception:
                logger.warning(
                    "transport_dispatch: user-turn log failed session=%s",
                    session_key,
                    exc_info=True,
                )
            if _logged_user_turn:
                await _refresh_dashboard_tab(session_key)
        if _logged_user_turn or not conversation_log or _is_slack_restricted(session_key):
            # The question is on disk, or this turn keeps no transcript: a message
            # steered in from here on is written after it (``slack/midturn.py``).
            from kiro_crew.slack import midturn

            midturn.open_transcript(session_key if _logged_user_turn else "", session_key)

        # The owner is told once that the people they share Slack access with are guests.
        await roles_notice.send_if_due(slack)

        # ── Build message with context ──
        if context_builder:
            # This conversation's own silo, from the session's RECORDED binding and
            # never from ``_agent``: the values above are kiro agent names, a
            # namespace disjoint from ``cfg.agents``, so a store derived from one
            # resolves to ``default`` for exactly the crew that configured
            # otherwise. Its private tier was validated and prepared before
            # provider acquisition; an unavailable member store refuses the turn.
            # A compaction drops session-start context. Read-and-clear the
            # one-shot flag so this turn re-injects that context exactly once;
            # the finally re-arms it if this turn never lands.
            _needs_reinjection = consume_reinjection(sessions, session_key)
            # Passed only when set, so a person's turn builds with the arguments it always did.
            _bot_kwargs: dict[str, Any] = {"from_trusted_bot": True} if from_trusted_bot else {}
            # Off-loop: build_message embeds the episodic query (blocking urllib).
            full_message, _ = await run_in_embed_pool(
                context_builder.build_message,
                text,
                is_new,
                session_key,
                channel_id=channel,
                thread_ts=thread_ts or msg_ts,
                agent=_context_agent,
                memory_store=_memory_store,
                resumed=resumed,
                needs_reinjection=_needs_reinjection,
                user_display_name=user_display_name,
                # Temporary mode reads NO memory, and that is the half the
                # write-side ``_is_slack_restricted`` gates cannot cover:
                # refusing to WRITE still leaves yesterday's memories and
                # lessons in today's prompt, which is exactly what
                # ``NOTICE_TEMPORARY`` tells the user will not happen. The
                # predicate is the temporary-only one on purpose -- incognito
                # deliberately still reads, which is the documented difference
                # between the two modes.
                blocks_reads=is_thread_temporary(session_key),
                runtime_source="slack",
                context_provider=client,
                thread_parent_text=(
                    parent_prompt_text(_thread_parent) if _thread_parent is not None else None
                ),
                thread_replies_text=_thread_replies.text if _thread_replies else None,
                code_channel_text=_code_channel_text,
                # The user's row already landed at receipt above. Without this the
                # history fallback replays it as the thread's history, ahead of
                # the same text as the current request.
                exclude_last_n=1 if _logged_user_turn else 0,
                tab_notices=_tab_notices,
                # A Slack message opened this turn: its sender's role line and block.
                slack_sender=user_id,
                **_bot_kwargs,
                _admission_timeout=TURN_BUILD_ADMISSION_TIMEOUT_SECS,
            )
        else:
            full_message = text

        # ── PreToolUse security gate (channel-neutral predicate) ──
        # Mirrors native handle_message's hooks.on_tool_call: enforces the
        # sensitive-path keystone (~/.aws, ~/.ssh, security_policy.json, ...),
        # the governance ceiling ∩ profile, and the deny-list. Returns "deny"
        # (hard-block, un-overridable by auto/trust/YOLO), "auto_approve" (hook
        # approves, e.g. reads), or "" (passthrough). The closure reads the
        # event's raw_tool_params so the arg-derived scopes (filesystem.write,
        # network.egress) are evaluated, matching native.
        def _wake_ask(event: Any) -> bool:
            return provider_wake_request(client, getattr(event, "request_id", None), session_key)

        def _tool_gate(event: Any) -> str:
            # An ask of a job-end turn this prompt's drain took over: answered as that
            # turn's own reader would (``wake_turns.follows_thread_settings``), and never
            # with a card (``nobody_to_ask`` below).
            if _wake_ask(event) and not wake_turns.follows_thread_settings(client, session_key):
                _tool_gate.last_deny_rule = "wake_turn_unattended"  # type: ignore[attr-defined]
                _tool_gate.last_deny_reason = wake_turns.UNOPENED_REASON  # type: ignore[attr-defined]
                return "deny"
            _tool_gate.last_deny_reason = ""  # type: ignore[attr-defined]
            if context_builder is None:
                return ""
            result = context_builder.hooks.on_tool_call(
                getattr(event, "title", "") or "",
                session_key=session_key,
                agent=_agent or "",
                # The agent that serves the thread, so a bound grant's launch is checked.
                served_agent=effective_agent(client),
                **hook_gate_kwargs(event),
            )
            denied = result.action == TOOL_DENY
            # The gate rule that refused, which the driver's refusal row records.
            rule = str(getattr(result, "tier", "") or "") if denied else ""
            _tool_gate.last_deny_rule = rule  # type: ignore[attr-defined]
            if denied:
                return "deny"
            if result.action == TOOL_AUTO_APPROVE and not _shared_asks_every_call:
                return "auto_approve"
            return ""

        # ── Drive the turn (renderer already started above) ──
        # The Slack renderer gets every event first and exactly as before; an open
        # dashboard tab bound to this thread gets the same turn live behind it.
        _live = _dashboard_live_view(
            session_key,
            conversation_log,
            user_logged=_logged_user_turn,
            provenance={"source_thread": session_key, "source_user": user_id, "agent": _agent},
        )
        if hook_turn is not None:
            # The hooks match the sender's text as the turn sends it.
            hook_turn.prompt = text

        def _yolo_live() -> bool:
            """Slack's own YOLO (a dashboard-only CLI grant does not reach Slack) or this
            channel's own (``channel_yolo``), read per request: an expiry or ``/yolo off``
            stops it mid-turn."""
            return is_yolo_mode() or channel_yolo.live(channel)

        def _stopped() -> bool:
            return session_stop_generation(sessions, session_key) != _stop_gen_at_entry

        driver = TurnDriver(
            client,
            TeeRenderer(renderer, _live) if _live is not None else renderer,
            approval_mode=approval_mode,
            decider=decider,
            # A call a person must approve is held even under the owner's !yolo for
            # a shared user who asks on every call.
            soft_confirm_yolo=(lambda: False) if _shared_asks_every_call else _yolo_live,
            # Preserve native handle_message's auto_approve_subagent_spawn hook:
            # auto-approve spawn_run when the context builder's hook is enabled,
            # regardless of the interactive ladder. The predicate takes the
            # permission EVENT so identity comes from event.tool_name/is_shell,
            # never the model-authored title.
            auto_approve_tool=(
                None
                if _shared_asks_every_call
                else lambda event: _should_auto_approve_spawn(context_builder, event)
            ),
            # Per-session Trust (set via the Trust button) auto-approves all
            # subsequent tools for THIS session, mirroring native. Checked per
            # permission request so a mid-turn Trust click takes effect for the
            # remaining tools in the same turn. The grant is the owner's: a shared
            # user's turn in a trusted thread still asks. A live YOLO answers here
            # too, so the driver records its yes as YOLO's.
            # A shared user who asks on every call is not answered by the owner's YOLO.
            auto_approve_session=lambda: (not _shared_asks_every_call and _yolo_live())
            or (not is_shared_listed(user_id) and is_slack_session_trusted(session_key)),
            # On a shared user's turn a first AWS account and role stays with a person.
            owners_turn=not is_shared_listed(user_id),
            nobody_to_ask=_wake_ask,
            # A shared user's own grant on this session: it takes the event,
            # since it never answers a helper agent's call.
            auto_approve_sender=lambda event: (
                is_shared_listed(user_id)
                and thread_trust.sender_trusted(sessions, session_key, user_id, event)
            ),
            # PreToolUse deny/auto gate (runs before the ladder in TurnDriver;
            # a DENY is un-overridable by auto/trust/YOLO).
            tool_gate=_tool_gate,
            # Session-directive consumer: monitor_start / autonudge_stop / ...
            # return a marker the driver decodes; apply it against THIS turn's
            # session key. ``gateway`` (when the caller passed one) carries the
            # live ``dashboard_state``; without it the consumer falls back to
            # its sessions-backed authorizer stand-in (dashboard-only
            # directives stay refused either way).
            directive_consumer=build_directive_consumer(
                session_key=session_key, sessions=sessions, dispatcher=gateway
            ),
            audit_session_key=session_key,
            audit_agent=_agent or "kirocrew",
            closing_gate=turn_ceiling.gate(session_key, lambda: sessions.begin_turn(session_key)),
            undelivered_watch_key=session_key,
            event_tap=_live.observe if _live is not None else None,
            script_hooks=hook_turn,
            hook_agent=str(_alloc.get("agent") or ""),
            is_new_session=is_new,
            stopped=_stopped,
            gateway_exiting=lambda: process_shutdown_requested(sessions),
            turn_awaited=lambda: sessions.turn_awaited(session_key),
        )
        # The thread's owner as of the moment the turn starts producing output.
        # A dashboard link landing during the run moves the conversation to a
        # different session, which makes any control this turn posts stale the
        # instant it lands — compared after the run below.
        _pre_run_owner = sessions.get_session_for_thread(reply_ts) or session_key

        # Persisting-and-stamping is handed to the renderer because the token has
        # to be inside the footer it is about to post, and the footer is posted
        # from inside the run below. Only the renderer knows the final text; only
        # we know the conversation and its transcript, so we pass in the operation
        # rather than the state.

        async def _persist_and_stamp(final_text: str) -> str | None:
            nonlocal _stamped_turn
            if not conversation_log or _is_slack_restricted(session_key):
                return None
            _log = conversation_log
            if _logged_user_turn:
                # The user's question was made durable before the run, so only
                # the reply is outstanding. Read the row back inside the same hold
                # that wrote it, so the stamp names this reply and not whatever a
                # later writer appends.
                def _append_and_read() -> str | None:
                    with _log.atomic_appends(session_key):
                        _log.append(
                            session_key,
                            "assistant",
                            final_text,
                            source_thread=session_key,
                            source_user=user_id,
                            agent=_agent,
                        )
                        return _log.last_row_ts(session_key)

                row_ts = await asyncio.to_thread(_append_and_read)
            else:
                row_ts = await save_conversation_turn_off_loop(
                    _log,
                    session_key,
                    text,
                    final_text,
                    source_thread=session_key,
                    source_user=user_id,
                    # This branch runs exactly when the user-turn receipt write
                    # failed, so THIS write is the one that creates the session
                    # file — without the agent the metadata header pins the
                    # session to "default" forever (same reasoning as the
                    # receipt write above).
                    agent=_agent,
                    ingested_images=pictures_for_row(session_key),
                )
            _stamped_turn = True
            # The asker is the conversation that RAN this turn. Resolving the
            # thread's owner here would name whoever took it over mid-turn -- a
            # session that never asked the question.
            return mint_options_token(
                cast("DashboardState | None", get_dashboard_state()),
                session_key,
                row_ts,
            )

        renderer.stamp_options = _persist_and_stamp
        renderer.turn_stopped = _stopped
        if _stopped():
            # A Stop while the prompt was being built had no provider turn to
            # cancel, and a sender without script hooks has nothing else that
            # reads the count before the prompt goes out. Nothing ran: the turn
            # ends unprompted and gives back the first turn its claim took.
            # Probed: the session manager's own hand-back (`turn_bracket.rearm_first_turn`).
            _rearm = getattr(sessions, "rearm_first_turn", None)
            if is_new and callable(_rearm):
                _rearm(session_key, client, resumed=resumed)
            await renderer.dispatch(OutputEvent(kind=DONE, stop_reason=STOP_REASON_CANCELLED))
            return
        accumulated = await driver.run(full_message)
        if _live is not None:
            # A stream that ended without a terminal sent no DONE to settle on,
            # and the reply is written below.
            await _live.settle()
        if not driver.completion_observed:
            # No terminal, so no ``on_done``: the reply the renderer holds goes
            # out here, or the thread would show nothing of a reply the
            # transcript records.
            await renderer.release_held_text()

        # ── Post-turn bookkeeping ──
        # The turn ended without raising (we have `accumulated`), so book its
        # verdict first and isolate the non-critical bookkeeping below — a failure in
        # context-usage accounting or conversation logging must NOT fall through
        # to the outer except and double-record the turn as a failure.
        _unfinished = getattr(driver, "unfinished_turn", False) is True
        if _unfinished:
            # The handle ended a turn the backend never finished; the driver
            # already followed the partial text with the timeout notice. The
            # runtime still reads alive, so book a failure and reset the session
            # (keeping the conversation), as the shared channel dispatcher and
            # Telegram's do, or the next message waits on it again. The reset runs
            # while this turn holds its permit, like the breaker reset the except
            # branch below can make; the release in the ``finally`` sees that the
            # permit died with the reset session and leaves a successor's alone.
            logger.warning(
                "transport_dispatch: the turn for %s ended unfinished; resetting the session",
                session_key,
            )
            # At its threshold the breaker resets the session inside
            # record_failure and answers True. A same-key message can claim a
            # successor while that reset is awaited, so a second reset here
            # would end the successor mid-turn: reset only when it did not.
            breaker_reset = await sessions.record_failure(session_key)
            if breaker_reset is not True:
                try:
                    await sessions.reset(session_key)
                except Exception:
                    logger.warning(
                        "transport_dispatch: session reset after an unfinished turn "
                        "failed session=%s",
                        session_key,
                        exc_info=True,
                    )
        else:
            sessions.record_success(session_key)
            # Beside the counter it stands in for: a landed turn clears the
            # shared-death streak exactly as it clears the consecutive-failure
            # count, so the streak stays a consecutive run rather than a lifetime
            # total whose bound is permanently tripped.
            runtime_death.clear_shared_deaths(session_key)
        # The prompt (with any re-injected context) reached the model and the
        # turn completed, so the finally must NOT restore the one-shot flag --
        # unless the user cancelled it, which discards that prompt.
        _turn_landed = driver_turn_landed(driver)
        _reinjection_landed = driver_reinjection_landed(driver)
        if _turn_landed:
            note_turn_landed(sessions, session_key)
            # Per-interaction telemetry, on the landed verdict alone: a Stop
            # or a stream with no completion returns normally but did not land.
            record_interaction_event(
                client, session_key, "slack", usage=getattr(driver, "completion_usage", None)
            )
        if _unfinished:
            Stats().inc_message_failed()
        else:
            Stats().inc_message_success()

        # Remember this turn's OPTIONS control, if it posted one, so the next
        # turn on this thread can strike it through.
        try:
            # The LIVE owner of the thread, not the key this turn started
            # under. A thread linked to a dashboard mid-turn changes owner,
            # and the next turn's expiry looks the control up under the new
            # key — so recording under the old one files it where nothing
            # will ever find it, leaving the control clickable into a
            # question the conversation has already passed.
            _options_owner = sessions.get_session_for_thread(reply_ts) or session_key
            remember_slack_options(
                cast("DashboardState | None", get_dashboard_state()),
                _options_owner,
                renderer.posted_options,
            )
            # An owner change during the run IS supersession: the thread now
            # belongs to a different session, so the control this turn just
            # posted asks a question the conversation has moved past. Spend it
            # ourselves — narrowed to our own ts, so a control the new owner
            # recorded meanwhile survives.
            #
            # Deliberately NOT also checking ``sessions.is_busy`` here, unlike the
            # native footer path. There the permit is released before the footer
            # goes up, so a busy session means somebody ELSE. Here the turn still
            # holds its semaphore at this point (``record_success`` resets the
            # failure counter, it does not release), so ``is_busy`` would report
            # OUR OWN turn and strike every fresh control through the moment it
            # was posted — a worse defect than the one this guards.
            _posted = renderer.posted_options
            if _posted is not None and _options_owner != _pre_run_owner:
                await expire_slack_options(
                    cast("DashboardState | None", get_dashboard_state()),
                    _options_owner,
                    ts=_posted.ts,
                )
        except Exception:
            logger.debug(
                "transport_dispatch: failed to record OPTIONS control session=%s",
                session_key,
                exc_info=True,
            )

        try:
            # Not for an unfinished turn: its runtime was just reset, so the
            # reading is moot, and a compaction it fired would land on whatever
            # holds the key now. The except branch below skips this check too.
            if not _unfinished:
                sessions.check_context_usage(session_key, client)
        except Exception:
            logger.warning(
                "transport_dispatch: check_context_usage failed session=%s",
                session_key,
                exc_info=True,
            )

        # ── History consolidation (mirrors native handle_message) ──
        # Non-critical bookkeeping: a raise here must NOT fall through to the
        # outer except and re-record the already-successful turn as a failure.
        try:
            if consolidator is not None:
                consolidator.maybe_consolidate(session_key)
        except Exception:
            logger.warning(
                "transport_dispatch: maybe_consolidate failed session=%s",
                session_key,
                exc_info=True,
            )

        # ── Conversation log: the reply ──
        # The user's row already landed at receipt, so only the reply is added
        # here. If that receipt write failed we fall back to the combined write
        # so a turn is never persisted reply-only.
        # The driver posted the time-limit sentence after the partial text (or
        # alone) but leaves it out of what it returns, so the reply recorded
        # here adds it, as the thread showed it.
        recorded_reply = accumulated
        if _unfinished:
            partial = (accumulated + "\n\n") if accumulated.strip() else ""
            recorded_reply = partial + UNFINISHED_TURN_NOTICE
        try:
            if conversation_log and not _is_slack_restricted(session_key):
                # Skipped only when the stamp above already wrote this turn (an
                # options turn). Every other completion -- and any turn whose stamp
                # failed -- still persists here, so no path ends up writing the
                # turn twice and none ends up not writing it at all.
                if _stamped_turn:
                    pass
                elif _logged_user_turn:
                    if recorded_reply:
                        # Same off-loop reasoning as the receipt write above.
                        await asyncio.to_thread(
                            conversation_log.append,
                            session_key,
                            "assistant",
                            recorded_reply,
                            source_thread=session_key,
                            source_user=user_id,
                            agent=_agent,
                        )
                else:
                    await save_conversation_turn_off_loop(
                        conversation_log,
                        session_key,
                        text,
                        recorded_reply,
                        source_thread=session_key,
                        source_user=user_id,
                        agent=_agent,
                        ingested_images=pictures_for_row(session_key),
                    )
                await _refresh_dashboard_tab(session_key)
        except Exception:
            logger.warning(
                "transport_dispatch: save_conversation_turn failed session=%s",
                session_key,
                exc_info=True,
            )

        # ── Voice reply (fire-and-forget, as native delivery runs it; never raises) ──
        await speak_finished_turn(
            slack,
            renderer,
            driver,
            channel=channel,
            thread_ts=post_thread_ts or "",
            user_id=user_id,
            session_key=session_key,
            accumulated=accumulated,
            had_voice_input=had_voice_input,
            unfinished=_unfinished,
        )

        # ── Auto-title the conversation (fire-and-forget) ──
        # The native loop has always titled a thread after its first successful
        # turn, and this path never did — while ``messaging.use_transport``
        # defaults True, so on a default install NO Slack session got a generated
        # title and every surface fell back to a deterministic truncation. Same
        # claim tracker as native (``auto_title.try_claim`` is check-and-mark in
        # one step), so a session cannot be titled twice when both paths are live.
        #
        # Requires ``accumulated``: a turn that produced no text has nothing to
        # name, and titling it would spend a background turn to be told SKIP.
        # Skipped for a restricted session, which persists nothing to title.
        # Isolated like every other bookkeeping step here, so a failure to even
        # SPAWN the task never re-records this successful turn as a failure.
        try:
            if (
                accumulated
                and not _is_slack_restricted(session_key)
                # Cheap synchronous peek before the pin's thread hop, because
                # ``try_claim`` below tests this very membership: once a key is
                # claimed or titled the claim cannot be taken again, so the pin
                # would be read and then discarded on every later message of every
                # already-named conversation.
                and not auto_title.is_titled(session_key)
            ):
                # Pin BEFORE claiming, and both before scheduling. The pin read
                # suspends on a thread, so claiming first would hold the claim
                # across that await with nothing scheduled yet to release it, and a
                # cancellation there would strand it -- the claim is process-wide,
                # so this key could not be named again until the gateway restarts.
                # The pin still precedes ``create_task``, which is what closes the
                # scheduling-tick window: read inside the task, one tick is enough
                # for a delete plus a re-message on this thread to pin the
                # replacement.
                _title_pin = await auto_title.pin_record(conversation_log, session_key)
                if auto_title.try_claim(session_key):
                    track_background_task(
                        asyncio.create_task(
                            _maybe_auto_title_slack(
                                slack,
                                sessions,
                                channel,
                                session_key,
                                conversation_log,
                                text,
                                accumulated,
                                pin=_title_pin,
                            )
                        )
                    )
        except Exception:
            logger.warning(
                "transport_dispatch: auto-title dispatch failed session=%s",
                session_key,
                exc_info=True,
            )

        # Success audit is also non-critical bookkeeping: a raise here (disk
        # full, serialization error) must NOT fall through to the outer except
        # and re-record the already-successful turn as a failure.
        try:
            sel().log_api_access(
                caller=user_id,
                operation="transport_dispatch.handle",
                outcome="success",
                source="slack",
                resources=f"session={session_key} elapsed={time.monotonic() - _t0:.1f}s",
            )
        except Exception:
            logger.warning(
                "transport_dispatch: sel log_api_access failed session=%s",
                session_key,
                exc_info=True,
            )

    except TurnCeilingExceeded as exc:
        # At the conversation's turn ceiling, so no turn opened. Unlike the
        # shutdown branch below this is NOT spooled -- the spool replays a message
        # our restart dropped, and this one was refused on purpose -- and it is
        # not charged to the circuit breaker. The notice goes into the thread,
        # because a refusal the user cannot see is the silence this guard exists
        # to remove.
        logger.warning("Slack turn ceiling reached for %s -- conversation paused", session_key)
        await turn_ceiling.render_refusal(renderer, exc)
        with contextlib.suppress(Exception):
            await slack.set_thread_status(channel, reply_ts, "")
    except SessionClosingError:
        # Shutdown began between the claim and the dispatch, so no turn opened.
        # Mirrors the native handler's own gate: clear the thread status and
        # return quietly. Deliberately NOT the generic branch below -- a restart
        # is not a session fault (record_failure counts toward tripping the
        # circuit breaker on a session that never misbehaved), is not a failed
        # message, and does not warrant an error posted into the thread.
        logger.info("Aborting Slack dispatch for %s — gateway is shutting down", session_key)
        if not _is_slack_restricted(session_key):
            await spool_refused_turn(
                channel_type="slack",
                route=InboundRoute(
                    conversation_id=channel,
                    text=inbound_text,
                    user_id=user_id,
                    thread_id=reply_ts,
                    message_id=msg_ts,
                    attachments_dropped=spool_attachments,
                    attachment_names=spool_attachment_names,
                ),
            )
        with contextlib.suppress(Exception):
            await slack.set_thread_status(channel, reply_ts, "")
    except asyncio.CancelledError:
        # A mid-turn cancellation (per-turn deadline, shutdown, or session
        # supersession) can land on an await after the model completed.
        # ``except Exception`` below does NOT catch a ``CancelledError`` (a
        # ``BaseException``), so without this the cancellation would reach the
        # ``finally`` teardown with NO verdict booked. When the renderer did not
        # finalize its delivery, an answer-carrying send was cancelled (most
        # narrowly the OPTIONS footer, whose choices ride only in that footer), so
        # the reader did not get the answer: book a failure rather than leave an
        # unrecorded verdict hole. A finalized turn keeps its normal accounting.
        # Then re-raise: a cancellation must always propagate.
        #
        # The renderer holds the reply until ``on_done``, which a cancelled turn
        # (``!stop``) never reaches: release what the model wrote first, so the
        # thread shows it as it did when replies streamed live. Never raises.
        if renderer is not None:
            # The gateway's exit cut it, no person stopped it: say so after the text.
            by_exit = process_shutdown_requested(sessions)
            await renderer.release_held_text(GATEWAY_EXIT_TURN_NOTICE if by_exit else "")
        if client and _acquired and renderer is not None and not renderer.turn_finalized:
            with contextlib.suppress(Exception):
                await sessions.record_failure(session_key)
                Stats().inc_message_failed()
        raise
    except Exception as exc:
        if _live is not None:
            # The partial rescue below writes the reply; the steps go first.
            await _live.settle()
        logger.exception("transport_dispatch: error handling message")
        Stats().inc_message_failed()
        if client and _acquired and isinstance(exc, EmbedAdmissionTimeout):
            # Probed: the session manager's own hand-back (`turn_bracket.rearm_first_turn`).
            _rearm = getattr(sessions, "rearm_first_turn", None)
            if is_new and callable(_rearm):
                _rearm(session_key, client, resumed=resumed)
        if client and _acquired:
            # A dying runtime reaches this generic handler as one more exception,
            # so without the attribution question every tenant of one process
            # charges its own breaker for a single process event. ``client`` is
            # the provider THIS turn acquired, never a lookup made while handling
            # the failure.
            await charge_turn_failure(
                sessions,
                session_key,
                exc=exc,
                provider=client,
                channel_type="slack",
            )
        # ── Rescue partial progress ──
        # A transient backend fault leaves the user row on disk and the partial
        # reply in memory only, so each retry would redo the same work.
        # Persisting the partial lets the next attempt resume. Guards:
        #   * ``_stamped_turn``: the reply already landed via the OPTIONS stamp.
        #   * ``renderer.turn_finalized``: the turn ended normally and a later
        #     fault (e.g. a footer post) unwound here; ``close()`` sets the flag
        #     only in the ``finally`` below, after this decision.
        #   * ``_logged_user_turn``: the user row must be confirmed on disk. A
        #     failed receipt append may or may not have written it (a rotation
        #     fault raises after the write, a lock timeout before), and either
        #     guess duplicates or orphans a row, so record nothing.
        #   * ``_is_slack_restricted``: incognito/temporary sessions persist
        #     nothing.
        #   * ``to_thread``: ``append`` takes a cross-process flock, and on the
        #     loop it single-shots and drops the row.
        #   * Its own try/except, so a disk failure cannot replace the real
        #     exception in the log.
        # Persist only what Slack CONFIRMED it showed: ``delivered_text`` advances
        # only where Slack acknowledged the append. Slack is the one renderer
        # with a per-append delivery record, which is why this is the only
        # rescue. The held reply is released first, since a dying turn never
        # reaches ``on_done``.
        if renderer is not None:
            await renderer.release_held_text()
        _shown = renderer.delivered_text if renderer is not None else ""
        # ``strip`` decides EMPTINESS only. What gets persisted is ``_shown``
        # verbatim: leading indentation is content in a transcript — a fenced block
        # or a nested list loses its structure if the margin is trimmed — and the
        # success-path write does not trim it either.
        if (
            _shown.strip()
            and _logged_user_turn
            and not _stamped_turn
            and renderer is not None
            and not renderer.turn_finalized
            and conversation_log
            and not _is_slack_restricted(session_key)
        ):
            try:
                await asyncio.to_thread(
                    conversation_log.append,
                    session_key,
                    "assistant",
                    _shown + PARTIAL_TURN_MARKER,
                    source_thread=session_key,
                    source_user=user_id,
                )
                logger.info(
                    "transport_dispatch: rescued %d chars of partial reply session=%s",
                    len(_shown),
                    session_key,
                )
            except Exception:
                logger.warning(
                    "transport_dispatch: partial-reply rescue failed session=%s",
                    session_key,
                    exc_info=True,
                )
        # Post error to Slack so user knows something went wrong. The error
        # MESSAGE is suppressed for trusted-bot messages: in a mutual-mesh
        # setup (A trusts B, B trusts A) an error reply is itself a
        # bot-authored event the peer admits, so replying would open an
        # unbounded error-reply ping-pong. Mirrors the native path's guard in
        # handler_runtime/delivery.py (from_trusted_bot and _had_error). Like the
        # rescue above, a finalized turn is skipped too: the reader already has the
        # answer, so the error would sit over a correct reply. The thread STATUS is
        # cleared unconditionally — skipping it would leave a stale "working"
        # status pinned to the thread forever.
        if from_trusted_bot:
            logger.info(
                "Suppressing transport error reply to trusted bot message (echo-loop guard)"
            )
        elif renderer is not None and renderer.turn_finalized:
            logger.info("Suppressing transport error reply: the answer was already delivered")
        else:
            try:
                # A 429 that cost the turn its answer would refuse this at once too.
                error_text = _transport_error_text(exc)
                await post_after_rate_limit(
                    lambda: slack.post_message(channel, error_text, post_thread_ts)
                )
            except Exception:
                # A failed error reply must not raise out of this handler.
                pass
        try:
            await slack.set_thread_status(channel, reply_ts, "")
        except Exception:
            # Clearing the thread status is cosmetic.
            pass
    finally:
        running_bot_turns.end(bot_turn)  # first, so nothing below can skip it; never raises
        if _live is not None:
            # Nothing the live view still holds may land after this turn.
            _live.abandon()
        # An approval window the driver never awaited -- the blocks went out and
        # the turn then ended before the decider -- has no wait of its own to close
        # it, so a later click would resolve a future nobody reads while the user
        # is told their decision was applied.
        #
        # ``_APPROVAL_REGISTRY`` is ``SlackApprovalDecider`` under a second name.
        # Reservations are class state, so the sweep has to reach the class holding
        # them, and the construction name above is a seam callers and tests
        # substitute to observe the decider a turn builds. Sweeping through that
        # name aims at the substitute: it raises on a plain function, and on a
        # stand-in class it clears an empty registry and leaves the real window
        # armed past the end of its turn.
        _APPROVAL_REGISTRY.discard_session(session_key)
        # A turn that consumed the post-compaction flag but never landed
        # discarded the prompt carrying the re-injected context, and a backend
        # that compacted the session during the turn dropped it; either way the
        # flag is set so the next turn re-injects it.
        rearm_reinjection(
            sessions,
            session_key,
            consumed=_needs_reinjection,
            landed=_reinjection_landed,
            compacted=getattr(driver, "compaction_completed", False) is True,
        )
        # The replies watermark moves only past a turn that landed after a good
        # read; a cancelled or failed turn discarded the prompt that carried them.
        if _turn_landed and _thread_replies is not None and _thread_replies.read_ok:
            note_turn(session_key, thread_ts or msg_ts, msg_ts)
        settle_steers(session_key, thread_ts or msg_ts, landed=_turn_landed)
        rollback_skill_bodies(
            context_builder, session_key, landed=_turn_landed, tab_notices=_tab_notices
        )
        # Tear the renderer down even if TurnDriver.run() raised before on_done,
        # so the 30s tool-elapsed timer cannot keep hitting a dead stream.
        # Teardown must never block the release: the semaphore is keyed by
        # SESSION, so a leak wedges the conversation until restart. The release
        # is in a ``finally`` because ``close()`` awaits, and a ``!stop`` there
        # raises ``CancelledError``, which escapes ``except Exception``.
        try:
            if renderer is not None:
                try:
                    await renderer.close()
                except Exception:
                    logger.warning(
                        "Slack: renderer.close failed session=%s",
                        session_key,
                        exc_info=True,
                    )
        finally:
            if _acquired:
                sessions.release(session_key)
                if _reprojected:
                    # After the release, as the shared pipeline closes its own.
                    from kiro_crew.agent_sdk.spec_hooks import close_reprojection_gap

                    close_reprojection_gap(sessions, session_key)
                # The release is what ends the turn for an open dashboard tab
                # bound to this thread (it reads the lease as the turn running),
                # and a release raises no slots push of its own. Refresh once
                # more AFTER it, or the tab keeps showing the finished turn as
                # running until the next background pass. Best-effort; never
                # raises.
                await _refresh_dashboard_tab(session_key)
