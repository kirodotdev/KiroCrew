"""The turn Kiro Agent (KAS) starts in a native Slack thread when a background job ends.

A native Slack thread's KAS session (``slack:<thread ts>``, ``agent_sdk.background_tasks.CHAT_SLACK_THREAD``)
starts with background jobs on. A long call then moves to a job, and when the job
ends KAS starts a turn of its own on the session. A dashboard chat reads that turn
on its slot (``dashboard.chat_turn.agent_started``); a native thread has no slot, so
this module reads it and posts its reply to the thread.

Every typed turn in the thread registers the watch once it holds its session
(:func:`watch`, from both Slack paths: ``slack.transport_dispatch`` and the native
``slack.handler_runtime.turn``). When KAS starts the turn, :func:`_on_wake` starts
one runner task per thread. The runner takes the session's permit the way a typed
turn holds it, so a message sent meanwhile waits behind the wake turn. It then reads
the turn with ``stream_unsolicited`` (no prompt is sent), and posts it through the
native handler's own pieces: the Working status and Stop block, ``_AnswerStream``
(per-chunk redaction and streaming), the permission ladder, and ``_deliver_answer``
(final redaction, one verdict, ``book_success`` or ``book_failure``). The runner keeps
the permit until the reply's row is written, then releases it with the Slack queue
woken, since no channel turn's end would start a message queued behind it. A typed
message that takes the session first reads the turn as its own, and the runner then
starts nothing. In a review-mode channel the runner starts nothing either: the next
message reads the turn, so its reply is a draft like any other there.

A wake turn runs its tools as the owner's own message in the thread does: the hook
verdict, the thread's Trust and a live YOLO answer its asks
(:func:`follows_thread_settings`; the rule table is in
``docs/system-specs/modules/security.md``, "What Trust and YOLO ask").
No person's message opened it, so it never shows a card: an ask none of these answers is
denied, and so is every ask while a job may be left from a turn someone else opened (a
shared user, a trusted bot). The reply says so (:func:`deny_unopened_approval`). Admission is checked once, under the
permit, as a typed turn checks at dispatch: the channel policy and activation, the
thread's owner and a gateway shutdown.
Wake turns count on the dashboard's wake caps (``dashboard.background_tasks``): the
thread's own, and the gateway-wide one shared with every chat. Past either a wake turn
is cancelled unread and the thread is told once.

A wake turn that fails is gone on from in the same reply (``slack.failed_wake``).

Every other channel's sessions start with jobs off, so nothing here runs for them.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: How often a waiting runner asks for the session's permit, and for how long.
#: shortcut: a poll, not a wait on the session's semaphore, which only the allocation
#: service may touch; move to a release callback if many threads wake at once.
_ACQUIRE_POLL_SECS = 0.25
_ACQUIRE_GIVE_UP_SECS = 600.0

#: Threads remembered for a watch or a hand-off; the oldest is forgotten past this.
_THREADS_MAX = 1024

_WAKE_CAP_NOTICE = (
    "⚠ Background jobs in this thread started {cap} turns in the last hour, the most "
    "Kiro Crew allows. For the next {minutes} min a job that ends does not start a "
    "turn here; ask for its result when you need it."
)
_GATEWAY_CAP_NOTICE = (
    "⚠ Background jobs on this computer started {cap} turns in the last hour, the most "
    "Kiro Crew allows across all chats. For the next {minutes} min a job that ends does "
    "not start a turn here; ask for its result when you need it."
)
#: The refusal the transport's gate gives a taken-over job turn's ask (its end or a
#: check-in on it while it runs).
UNOPENED_REASON = "no message started this turn (a background job did)"
_DENIED_NOTICE = (
    "\n🚫 _Tool `{title}` needs an approval, but no message in this thread started this "
    "turn (a background job did), so Kiro Crew denied it. Reply here to ask for "
    "it again._"
)
_FAILED_REPLY = "❌ The turn a background job started could not finish. Ask again here."


@dataclass(frozen=True)
class _Thread:
    """What a wake turn in one native thread needs, taken from the typed turn that watched."""

    slack: Any
    sessions: Any
    channel: str
    thread_ts: str | None
    reply_ts: str
    team_id: str
    session_key: str
    agent: str | None
    spec_agent: str | None
    context_builder: Any
    conversation_log: Any
    consolidator: Any
    cron_service: Any
    subagent_manager: Any
    task_runner: Any
    channel_agent: str | None


#: Session key -> the provider its runner reads and the runner's task.
_RUNNERS: dict[str, tuple[Any, asyncio.Task[None]]] = {}
#: Session key -> the monotonic time its cap pause ends, and whether the gateway's cap set it.
_PAUSED: dict[str, tuple[float, bool]] = {}
#: Session keys whose cap notice a Stop held back: the next capped wake tells it.
_CAP_NOTICE_OWED: set[str] = set()
#: Session key -> the provider and its Stop generation when KAS handed off the oldest
#: wake on it not yet read. Kept until that wake is read; a retired provider's is ignored.
_HANDOFF: dict[str, tuple[Any, int, int]] = {}
#: Session key -> the thread its last watch registered, for :func:`read_before_prompt`.
_WATCHED: OrderedDict[str, _Thread] = OrderedDict()


def _ignore(_session_id: str, _task: Any) -> None:
    """A job record's listener: a native thread shows no job list."""


def watch(
    client: Any,
    *,
    slack: Any,
    sessions: Any,
    channel: str,
    thread_ts: str | None,
    reply_ts: str,
    team_id: str,
    session_key: str,
    agent: str | None,
    spec_agent: str | None,
    approval_mode: str,
    context_builder: Any = None,
    conversation_log: Any = None,
    consolidator: Any = None,
    cron_service: Any = None,
    subagent_manager: Any = None,
    task_runner: Any = None,
    channel_agent: str | None = None,
    skip: bool = False,
) -> bool:
    """Read the turns *client*'s KAS session starts for its jobs in this thread.

    Registers nothing (False) unless *session_key* is a native thread's and the
    session started with background jobs on; nor when *skip* says the typed turn is a pinned answer (it posts for another
    conversation). A review-mode channel is watched too, so its wake is kept for the
    next message there (the runner posts nothing while review applies). Never raises.
    """
    try:
        from kiro_crew.agent_sdk import background_tasks as bt
        from kiro_crew.agent_sdk import watch_agent_turns

        # The session's start read the whole gate (``chat_gets_jobs``); a native thread's
        # kind is all this reads again, without the blocking binding read.
        if bt.chat_kind(session_key, agent or "") != bt.CHAT_SLACK_THREAD:
            return False
        session_id, backend = bt.provider_session(client)
        if backend != bt.BACKEND_KAS or not session_id or not bt.provider_jobs_on(client):
            return False
        # The idle hold keeps a session with a running job (``busy_session_keys``).
        bt.STORE.bind(session_id, session_key, _ignore)
        if skip:
            # The watch an earlier turn registered stays.
            return False
        thread = _Thread(
            slack=slack,
            sessions=sessions,
            channel=channel,
            thread_ts=thread_ts,
            reply_ts=reply_ts,
            team_id=team_id,
            session_key=session_key,
            agent=agent,
            spec_agent=spec_agent,
            context_builder=context_builder,
            conversation_log=conversation_log,
            consolidator=consolidator,
            cron_service=cron_service,
            subagent_manager=subagent_manager,
            task_runner=task_runner,
            channel_agent=channel_agent,
        )
        _WATCHED.pop(session_key, None)
        _WATCHED[session_key] = thread
        while len(_WATCHED) > _THREADS_MAX:
            _WATCHED.popitem(last=False)
        return watch_agent_turns(client, lambda: _on_wake(thread, client))
    except Exception:  # noqa: BLE001 -- the typed turn runs on; a wake waits for the next one
        logger.debug("Slack wake watch not registered", exc_info=True)
        return False


def thread_kwargs(turn: Any, session_key: str, agent: Any, spec_agent: Any) -> dict[str, Any]:
    """:func:`watch`'s keyword arguments from a native handler turn (``_SlackTurn``).

    A pinned answer skips the watch only when it runs for another conversation; one
    that answers in its own native thread is that thread's turn.
    """
    from kiro_crew.messaging.link import canonical_key

    return {
        "slack": turn.slack,
        "sessions": turn.sessions,
        "channel": turn.channel,
        "thread_ts": turn.thread_ts,
        "reply_ts": turn.reply_ts,
        "team_id": turn.team_id,
        "session_key": session_key,
        "agent": agent,
        "spec_agent": spec_agent,
        "approval_mode": turn.approval_mode,
        "context_builder": turn.context_builder,
        "conversation_log": turn.conversation_log,
        "consolidator": turn.consolidator,
        "cron_service": turn.cron_service,
        "subagent_manager": turn.subagent_manager,
        "task_runner": turn.task_runner,
        "channel_agent": turn.channel_agent,
        "skip": turn.route_pinned
        and not (
            session_key == canonical_key(turn.reply_ts)
            and owns_thread(turn.sessions, session_key, turn.reply_ts)
        ),
    }


def owns_thread(sessions: Any, session_key: str, reply_ts: str) -> bool:
    """Whether *session_key* still owns the Slack thread *reply_ts* (or nobody does).

    A dashboard chat connected to the thread since takes it over: a wake of the old
    native session then posts nothing there. Unreadable reads as not owned.
    """
    try:
        owner = sessions.get_session_for_thread(reply_ts)
    except Exception:  # noqa: BLE001 -- fail closed
        return False
    return owner is None or owner == session_key


def _on_wake(thread: _Thread, provider: Any) -> None:
    """KAS started a turn on *provider*'s session: start this thread's runner, once.

    Runs synchronously on the event loop. A runner already reading this provider
    reads this turn after its current one; a runner left on a provider the thread's
    session replaced ends on its own (:func:`_pending`), so it does not hold this one.
    """
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.slack import handler as h

    key = thread.session_key
    # A Stop from now on is meant for this wake too, even before a runner claims it.
    # Each call is a new hand-off: the handle marks one only once the wake before it
    # was taken (by a reader or a prompt's drain), so an older count is stale here.
    _HANDOFF.pop(key, None)
    # The number of the wake whose start frame the handle hands off now.
    _HANDOFF[key] = (
        provider,
        h.session_stop_generation(thread.sessions, key),
        bt.provider_job_wake_seq(provider)[0],
    )
    while len(_HANDOFF) > _THREADS_MAX:
        _HANDOFF.pop(next(iter(_HANDOFF)))
    running = _RUNNERS.get(key)
    if running is not None and running[0] is provider and not running[1].done():
        return

    task = asyncio.get_running_loop().create_task(_run_wakes(thread, provider))
    _RUNNERS[key] = (provider, task)

    def _forget(done: asyncio.Task[None]) -> None:
        held = _RUNNERS.get(key)
        if held is not None and held[1] is done:
            _RUNNERS.pop(key, None)

    task.add_done_callback(_forget)
    h.track_background_task(task)


async def _run_wakes(thread: _Thread, provider: Any) -> None:
    """Run each wake turn pending on *provider*'s session, one at a time.

    Nothing runs while the channel is in review mode (or off) now: the turn stays pending,
    and the next message there reads it as its own, so its reply is a draft too.
    """
    key = thread.session_key
    try:
        while not await hold_now(thread.channel) and await _acquire(thread, provider):
            if not await _run_one(thread, provider, _handoff_gen(thread, provider)):
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Slack wake turn failed for %s", key, exc_info=True)


def _handoff_gen(thread: _Thread, provider: Any) -> int:
    """The Stop generation the oldest unread wake on *provider* was handed off at."""
    from kiro_crew.slack import handler as h

    held = _HANDOFF.get(thread.session_key)
    if held is not None and held[0] is provider:
        return held[1]
    return h.session_stop_generation(thread.sessions, thread.session_key)


def _handoff_seq(key: str, provider: Any) -> int:
    """The number of the job wake on *provider* handed off and not yet read; 0 if unknown."""
    held = _HANDOFF.get(key)
    return held[2] if held is not None and held[0] is provider else 0


async def _cancel_running(turn: Any, provider: Any) -> bool:
    """Cancel the engine's turn, unless the wake being dropped already ended there (False).

    ``session/cancel`` names only the session: once this wake's ``turn_end`` was queued
    the engine may run the next job's wake, which a cancel would end.
    """
    from kiro_crew.agent_sdk import background_tasks as bt

    seq = getattr(turn, "_wake_seq", 0)
    if seq and bt.provider_job_wake_seq(provider)[1] >= seq:
        return False
    try:
        await provider.cancel()
    except Exception:  # noqa: BLE001 -- the turn then ends on its own
        logger.debug("cancelling a dropped wake turn failed", exc_info=True)
    return True


def _handoff_read(key: str, provider: Any) -> None:
    """The wake on *provider* is read: a later one starts its own count."""
    held = _HANDOFF.get(key)
    if held is not None and held[0] is provider:
        _HANDOFF.pop(key, None)


def _pending(thread: Any, provider: Any) -> bool:
    """Whether *provider* still serves the thread and holds a turn KAS started, unread."""
    try:
        return (
            thread.sessions.get_provider(thread.session_key) is provider
            and provider.agent_turn_pending() is True
        )
    except Exception:  # noqa: BLE001 -- unknown: nothing to read
        return False


async def _acquire(thread: _Thread, provider: Any) -> bool:
    """Take the session's permit while a wake turn is pending; False when none is left.

    A typed turn that holds the permit first reads the pending turn as its own (its
    pre-turn drain takes the frames), and then nothing is pending here.
    """
    sessions = thread.sessions
    key = thread.session_key
    give_up = time.monotonic() + _ACQUIRE_GIVE_UP_SECS
    while _pending(thread, provider):
        if await sessions.try_acquire(key):
            if _pending(thread, provider):
                return True
            sessions.release(key, wake_queue=True)
            return False
        if sessions.is_retiring(key) or time.monotonic() > give_up:
            return False
        await asyncio.sleep(_ACQUIRE_POLL_SECS)
    return False


async def hold_now(channel: str) -> bool:
    """Whether *channel* may not take a wake reply now: the Slack channel policy refuses
    it (as it refuses a typed turn there), review mode (the reply must be a draft) or
    off (the bot answers nothing there). Unreadable reads as held.

    Read from the applied Slack config, the one channel dispatch reads
    (``handler.slack_cfg``), off the loop in case it falls back to a load.
    """
    try:
        from kiro_crew.config.loader import ACTIVATION_OFF, ACTIVATION_REVIEW
        from kiro_crew.slack import handler as h
        from kiro_crew.slack.channel_policy import channel_refusal

        def _held() -> bool:
            if channel_refusal(channel, operation="slack.wake_turn"):
                # The channel policy refuses it now (audited by the policy seam).
                return True
            cfg = h.slack_cfg()
            return cfg.channel_config(channel).activation in (ACTIVATION_REVIEW, ACTIVATION_OFF)

        # The channels-governance gate a typed Slack message meets first.
        if not await h.channel_inbound_permitted("slack"):
            return True
        return await asyncio.to_thread(_held)
    except Exception:  # noqa: BLE001 -- fail closed
        logger.debug("channel activation unreadable; wake turn held", exc_info=True)
        return True


async def _live_slack(fallback: Any) -> Any:
    """The Slack client the gateway publishes now (a reconnect replaces it).

    *fallback* only when there is no dashboard state; None when it publishes none.
    """
    from kiro_crew.dashboard.slack_reconnect_wait import wait_for_slack_reconnect
    from kiro_crew.slack import handler as h

    state = h.get_dashboard_state()
    if state is None:
        return fallback
    await wait_for_slack_reconnect(state)
    # None when a reconnect left no connection: the old client may still hold a
    # token the operator removed, so the wake is held instead.
    return getattr(state, "slack_client", None)


def _wake_allowed(key: str) -> tuple[bool, bool]:
    """Whether a wake turn may run on the thread: ``(allowed, pause_just_began)``.

    The dashboard's wake caps check it (``background_tasks.thread_wake_past_cap``); it
    counts nothing, as a held or refused wake spends no slot. Past a cap the thread's
    wakes pause until the wakes counted so far leave that cap's window under it; the
    first refused wake of a pause says so.
    """
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.slack import handler as h

    now = time.monotonic()
    for ended in [k for k, (until, _gateway) in _PAUSED.items() if until <= now]:
        del _PAUSED[ended]
        _CAP_NOTICE_OWED.discard(ended)
    if key in _PAUSED:
        return False, False
    state = h.get_dashboard_state()
    # None only before the gateway publishes its state, when no thread has watched yet.
    past = None if state is None else dash_bt.thread_wake_past_cap(state, key)
    if past is None:
        return True, False
    gateway, ends = past
    _PAUSED[key] = (ends, gateway)
    return False, True


def _count_wake(key: str) -> None:
    """Count the thread's admitted wake turn on the caps :func:`_wake_allowed` checked."""
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.slack import handler as h

    state = h.get_dashboard_state()
    if state is not None:
        dash_bt.count_thread_wake(state, key)


def follows_thread_settings(client: Any, session_key: str) -> bool:
    """Whether a wake turn on *session_key* takes the thread's Trust, YOLO and hook verdicts.

    Only while every job that may still run there comes from the owner's own messages
    (``BackgroundTaskStore.note_opener``), no shared user's text may still be in the
    session, and no dashboard tab on it withholds its grants from a wake
    (``background_tasks.wake_withholds_grants``). Unreadable reads as no.
    """
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard.background_tasks import wake_withholds_grants
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.slack import handler as h
    from kiro_crew.slack.turn_requester import shared_session_marked

    try:
        if not bt.STORE.owner_opened(bt.provider_session(client)[0]):
            return False
        if shared_session_marked(session_key):
            return False
        tabs = getattr(h.get_dashboard_state(), "_slots", None) or {}
        return not any(
            effective_session_key(tab) == session_key and wake_withholds_grants(tab)
            for tab in list(tabs.values())
        )
    except Exception:  # noqa: BLE001 -- fail closed
        logger.warning("wake turn's opener unreadable; refusing its asks", exc_info=True)
        return False


async def deny_unopened_approval(turn: Any, client: Any, event: Any) -> bool:
    """Deny the call a wake turn would ask a person about, and say so in the reply.

    No message opened the turn, so nobody it answers to is there to approve. The
    refusal is audited first, as every other refusal is, and the model is told it was
    not the person's. Returns False: the turn goes on with the call refused, so the
    model can say what it could not do.
    """
    from kiro_crew.deny_notice import DENY_CAUSE_BOT_WAKE_NO_ASKER, host_reject_kwargs
    from kiro_crew.slack import handler as h

    h.sel().log_tool_invocation(
        session_key=turn.session_key,
        source="slack",
        tool_name=event.title,
        tool_kind=event.tool_kind,
        outcome="denied",
        request_id=event.request_id,
        error="wake_turn_unattended",
    )
    reject_kwargs = host_reject_kwargs(event, UNOPENED_REASON, cause=DENY_CAUSE_BOT_WAKE_NO_ASKER)
    await h._steer_host_deny(
        client,
        event,
        UNOPENED_REASON,
        cause=DENY_CAUSE_BOT_WAKE_NO_ASKER,
        audited=True,
        reason_sent=bool(reject_kwargs),
    )
    await client.reject_tool(event.request_id, **reject_kwargs)
    h.Stats().inc_tool_denial()
    # event.title is model-authored: redacted before it reaches Slack.
    title, _ = h.redact_exfiltration_urls(event.title)
    title, _ = h.redact_credentials(title)
    await turn.answer.on_notice(_DENIED_NOTICE.format(title=title))
    return False


async def save_wake_reply(turn: Any) -> str | None:
    """Write the wake turn's reply as one assistant row; the row's ``ts``.

    No person wrote anything, so no user row is written. The row's
    ``meta.origin`` says a job's end started it, as a dashboard chat's does
    (``agent_started.agent_origin_meta``).
    """
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard.chat_runner import agent_origin_meta

    log = turn.conversation_log
    key = turn.session_key
    text = turn.answer.accumulated
    if log is None or not text:
        return None
    session_id = bt.provider_session(turn.client)[0]
    origin = agent_origin_meta(bt.STORE.wake_origin(session_id) if session_id else None)

    def _write() -> str | None:
        with log.atomic_appends(key):
            log.append(
                key,
                "assistant",
                text,
                source_thread=key,
                agent=turn._agent,
                extra_meta={"origin": origin},
            )
            return log.last_row_ts(key)

    return await asyncio.to_thread(_write)


def handler_interactive() -> str:
    """The interactive approval mode: a wake never takes the gateway's auto mode."""
    from kiro_crew.slack import handler as h

    return h.APPROVAL_INTERACTIVE


def _wake_turn(thread: _Thread, provider: Any, slack: Any, msg_ts: str) -> Any:
    """A ``_SlackTurn`` for the wake turn: no sender, no text.

    The runner holds the session's permit for the whole turn and releases it itself
    (:func:`_run_one`), so the turn's own releases are no-ops (``_acquired`` False):
    the reply's row is written before a queued message can take the session.
    """
    from kiro_crew.slack import handler as h
    from kiro_crew.start_priority import StartPriority

    turn = h._SlackTurn(
        slack=slack,
        sessions=thread.sessions,
        channel=thread.channel,
        text="",
        thread_ts=thread.thread_ts,
        msg_ts=msg_ts,
        user_id="",
        team_id=thread.team_id,
        approval_mode=handler_interactive(),
        context_builder=thread.context_builder,
        cron_service=thread.cron_service,
        conversation_log=thread.conversation_log,
        consolidator=thread.consolidator,
        subagent_manager=thread.subagent_manager,
        task_runner=thread.task_runner,
        channel_agent=thread.channel_agent,
        user_display_name=None,
        action_context=None,
        target_slot_name=None,
        route_pinned=False,
        asker_key=None,
        from_trusted_bot=False,
        channel_activation=None,
        had_voice_input=False,
        spool_text=None,
        spool_attachments=0,
        spool_attachment_names=(),
        _compaction_replay=None,
        start_priority=StartPriority.BACKGROUND,
        interpret_commands=False,
        _t0=time.monotonic(),
        reply_ts=thread.reply_ts,
        session_key=thread.session_key,
    )
    turn._wake = True
    turn._acquired = False
    turn.client = provider
    turn._agent = thread.agent
    turn.spec_agent = thread.spec_agent
    turn._had_error = False
    turn._unsent = False
    turn._replayed = False
    turn.routed_link_key = None
    turn._stop_reason = ""
    turn._turn_completed_ok = False
    turn._verdict_booked = False
    turn.status_ctrl = h.StatusReactionController(slack, thread.channel, msg_ts, enabled=False)
    turn.task = h.Task(id=msg_ts)
    return turn


#: The typed message's reply when the job-end turn read before it left the session busy.
RESEND_NOTICE = (
    "_The background job's turn in this thread did not finish, so Kiro Crew restarted "
    "the session. Send your message again._"
)


async def read_before_prompt(client: Any, session_key: str) -> bool:
    """Read a job-end turn still pending on *client* before a typed prompt opens.

    The typed turn holds the session's permit, so the runner cannot. Read here, the
    wake keeps its own rules (no card) and the typed prompt's drain finds
    nothing to take over. A wake admission holds (review, a disconnect) stays for that
    prompt, whose reply carries it, unless a Stop since cancels it unposted. A
    job-end frame that lands after this read is still taken over by the prompt, and
    both Slack ladders give that turn's asks its own rules (``provider_wake_request``).
    Called before the typed message's opener is noted, so the wake never runs as it.

    True when the wake ended unfinished (a timeout, a failed compaction, a cancel the
    engine never acknowledged): the engine may still count it running, so the caller
    resets the session as a typed turn recovers one (:func:`recover_for_typed`) and
    does not send its prompt.
    """
    thread = _WATCHED.get(session_key)
    if thread is None or not _pending(thread, client):
        return False
    stop_gen = _handoff_gen(thread, client)
    owed: list[str] = []
    try:
        await _run_one(thread, client, stop_gen, typed_turn_holds=True, owed=owed)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Slack wake turn failed for %s", session_key, exc_info=True)
    # The typed turn spent the old control before this wake; spend any the wake posted,
    # on the session the typed prompt runs on (never a new owner of the thread).
    await _expire_options(session_key)
    return bool(owed)


async def recover_for_typed(
    sessions: Any,
    session_key: str,
    slack: Any,
    channel: str,
    thread_ts: str | None,
    client: Any = None,
) -> None:
    """Reset the session an unfinished wake left busy and tell the thread to resend.

    The typed turn holds the permit, as on its own unfinished-turn path, and releases
    it on its way out. Best-effort.
    """
    try:
        replaced = client is not None and sessions.get_provider(session_key) is not client
    except Exception:  # noqa: BLE001 -- unknown: leave the session alone
        replaced = True
    try:
        # Kill Now or a restart may have replaced the session the wake left busy: the
        # new one owes nothing, and a reset by key would end it.
        if not replaced:
            breaker_reset = await sessions.record_failure(session_key)
            if breaker_reset is not True:
                await sessions.reset(session_key)
    except Exception:
        logger.debug("Failed to reset %s after an unfinished wake", session_key, exc_info=True)
    try:
        await _post_notice(slack, channel, RESEND_NOTICE, thread_ts)
    except Exception:
        logger.debug("resend notice not posted", exc_info=True)


async def _run_one(
    thread: _Thread,
    provider: Any,
    stop_gen: int,
    *,
    typed_turn_holds: bool = False,
    owed: list[str] | None = None,
) -> bool:
    """Read one wake turn under the permit :func:`_acquire` took; False stops the runner.

    *stop_gen* is the session's Stop generation when KAS handed this wake off: a Stop
    since then drains it unposted. *typed_turn_holds*: a typed turn holds the permit
    and goes on after this (:func:`read_before_prompt`), so it is neither released
    nor reset here.
    """
    from kiro_crew import redaction_seams
    from kiro_crew.slack import handler as h

    key = thread.session_key
    seq = _handoff_seq(thread.session_key, provider)
    again = True
    turn = None
    try:
        slack = await _live_slack(thread.slack)
        # The wake's one admission check, under the permit, as a typed turn's at
        # dispatch: the channel policy and activation, the thread's owner, and a
        # gateway shutdown. Held, the wake stays pending for the next message.
        if slack is None or await hold_now(thread.channel) or not thread_open(thread):
            if _taken_over(thread.sessions, key, thread.reply_ts):
                # A dashboard chat took the thread over: no message routes to this
                # session again, so nothing reads its wake and its idle hold ends.
                _release_hold(provider)
            if (
                typed_turn_holds
                and slack is not None
                and not _closing(thread.sessions, key)
                and h.session_stop_generation(thread.sessions, key) != stop_gen
            ):
                # Stopped since KAS handed it off, and the typed prompt opening next
                # would take it over: cancel it now, its asks refused, nothing posted.
                # Not stopped, it stays for that prompt, whose reply carries its result
                # (a draft in review); its asks keep its own rules there one by one
                # (``background_tasks.provider_wake_request``).
                held = _wake_turn(thread, provider, slack, f"wake-{time.time():.6f}")
                held._wake_inline = True
                held._wake_seq = seq
                held._wake_owed = owed
                # The drain reads the oldest wake queued: its origin goes with it.
                _take_origin(key, provider)
                with redaction_seams.output_seam(redaction_seams.CHANNELS):
                    await _drain(held, provider, "wake_turn_held")
                if getattr(held, "_wake_compacted", False):
                    # As below: the typed prompt re-injects the session-start context.
                    h.rearm_reinjection(
                        thread.sessions, key, consumed=False, landed=True, compacted=True
                    )
                from kiro_crew.parent_turns import settle_turn

                settle_turn(thread.sessions, key)  # as below: the typed prompt's own attempt
            return False
        # Admitted: this turn reads the wake once its stream opens (its count is
        # *stop_gen*). Until then the wake keeps that count, so a Stop while Slack is
        # set up, which cancels this turn, still drops it in the runner after.
        turn = _wake_turn(thread, provider, slack, f"wake-{time.time():.6f}")
        turn._wake_inline = typed_turn_holds
        turn._wake_owed = owed
        # Delivery books a failed send itself: here it is only marked, and booked by
        # ``_settle_failure`` once the reply's row is written (a breaker reset retires
        # the permit), or not at all under a typed turn's permit.
        turn.book_failure = functools.partial(
            _fail_and_recover, turn, "a failed reply send", reset=False
        )
        if typed_turn_holds:
            # The thread's Working status is the typed turn's: this turn neither sets
            # nor clears it, and takes down only its own Stop block.
            turn.clear_working_indicators = functools.partial(_clear_own_block, turn)
        turn._wake_stop_gen = stop_gen  # read again by delivery (``stop_pressed``)
        turn._wake_seq = seq
        with redaction_seams.output_seam(redaction_seams.CHANNELS):
            allowed, pause_began = _wake_allowed(thread.session_key)
            if not allowed:
                # Read before any await: another thread's check drops a pause that ended.
                pause = _PAUSED[thread.session_key]
                if _closing(thread.sessions, key):
                    return False
                _take_origin(key, provider)
                cut = await _drain(
                    turn,
                    provider,
                    "wake_turn_capped",
                    cap_pause=pause if pause_began or key in _CAP_NOTICE_OWED else None,
                )
                await _tell_model_capped(provider, pause[0], cut)
            else:
                deliver, again = await _stream(turn, provider, stop_gen)
                if deliver:
                    # Indicators first, so delivery makes no Slack await between this
                    # Stop check and the answer post (its own clear is then a no-op).
                    await turn.clear_working_indicators()
                    if h.session_stop_generation(thread.sessions, key) != stop_gen:
                        # `!stop` or Stop after the engine's turn ended: no router task
                        # holds this reply for it to cancel, so the reply, its stream
                        # and its row are dropped.
                        await seal_stopped(turn)
                        deliver = False
                if deliver:
                    await h._deliver_answer(turn)
    except asyncio.CancelledError:
        if turn is not None:
            h.track_background_task(asyncio.create_task(_cleanup_cancelled(turn)))
        raise
    finally:
        if turn is not None:
            # After the failure reply and its row, before the permit goes: a reset
            # lets a queued message run, which must land below this reply.
            # shortcut: under a typed turn's permit neither the breaker nor a reset
            # runs (either would retire the provider the typed prompt sends on); that
            # turn meets the engine's state instead. Hand the recovery to the typed
            # turn if an unfinished wake shows up there.
            await _settle_failure(turn, may_reset=not typed_turn_holds)
        if turn is not None and getattr(turn, "_wake_compacted", False):
            # The engine compacted the session during this turn, so the session-start
            # context left its window: the next typed turn re-injects it.
            h.rearm_reinjection(thread.sessions, key, consumed=False, landed=True, compacted=True)
        if not typed_turn_holds:
            # Woken: a message queued behind this turn runs now, which no channel's
            # own turn end would start (the runner is not one).
            thread.sessions.release(key, wake_queue=True)
        elif turn is not None:
            # The typed prompt is the next attempt under this same permit: the wake's
            # inline marks are settled now, by its own landing or lack of one.
            from kiro_crew.parent_turns import settle_turn

            settle_turn(thread.sessions, key)
        if turn is not None:
            turn.close_turn_scope()
    return again


def _take_origin(key: str, provider: Any) -> None:
    """Mark the oldest wake queued on *provider*'s session read: the turn reads it now.

    Its handed-off Stop count goes too (:func:`_handoff_read`): a later wake starts its own.
    """
    from kiro_crew.agent_sdk import background_tasks as bt

    _handoff_read(key, provider)
    session_id = bt.provider_session(provider)[0]
    if session_id:
        bt.STORE.take_wake(session_id)


def _taken_over(sessions: Any, session_key: str, reply_ts: str) -> bool:
    """Whether another session now owns the thread, as read (unreadable is not proof)."""
    try:
        owner = sessions.get_session_for_thread(reply_ts)
    except Exception:  # noqa: BLE001 -- unknown: the wake keeps its hold
        return False
    return owner is not None and owner != session_key


def _release_hold(provider: Any) -> None:
    """Nothing reads *provider*'s queued wakes now: they stop holding its session idle."""
    from kiro_crew.agent_sdk import background_tasks as bt

    session_id = bt.provider_session(provider)[0]
    if session_id:
        bt.STORE.release_wake_hold(session_id)


def disconnected(sessions: Any, key: str) -> bool:
    """Whether the dashboard disconnected the session from its Slack thread (a mute).

    The thread still routes a new message here, which reconnects it; until then no
    wake output goes there. Unreadable reads as disconnected.
    """
    try:
        return sessions.is_slack_paused(key) is True
    except Exception:  # noqa: BLE001 -- fail closed
        return True


def _closing(sessions: Any, key: str) -> bool:
    """Whether the session manager refuses new turns now (a gateway shutdown)."""
    from kiro_crew.slack import handler as h

    try:
        sessions.begin_turn(key)  # a yield-free check that only raises
    except h.SessionClosingError:
        return True
    return False


def thread_open(at: Any) -> bool:
    """Whether the thread of *at* (a :class:`_Thread` or a wake's turn) takes a wake reply
    now: its session owns it, no one disconnected it and the gateway is not shutting down.
    """
    return (
        owns_thread(at.sessions, at.session_key, at.reply_ts)
        and not disconnected(at.sessions, at.session_key)
        and not _closing(at.sessions, at.session_key)
    )


def stop_pressed(turn: Any) -> bool:
    """Whether a Stop landed since the runner took the wake's session.

    The wake has no router task for ``!stop`` or the Stop button to cancel, so the
    delivery step reads this before its first answer send.
    """
    from kiro_crew.slack import handler as h

    since = getattr(turn, "_wake_stop_gen", None)
    return since is not None and h.session_stop_generation(turn.sessions, turn.session_key) != since


async def _drain(
    turn: Any, provider: Any, why: str, *, cap_pause: tuple[float, bool] | None = None
) -> bool:
    """Read a wake turn nothing may post: cancel it at its first event, refuse its asks.
    Whether that cancel, and no Stop, cut it.

    *why* is the audit reason of each refused ask. *cap_pause*, the pause's
    ``(ends, gateway)``, tells the thread once that a wake cap paused its wakes.
    """
    from kiro_crew.agent_sdk import TURN_STOP_REASON_CANCELLED
    from kiro_crew.slack import handler as h

    first = True
    cut = False
    from kiro_crew.slack.thread_trust import end_grants_on_turn_event

    async for event in provider.stream_unsolicited():
        # An in-place agent switch ends a shared user's grant, as in a typed turn.
        end_grants_on_turn_event(turn.session_key, event)
        if first:
            first = False
            cut = await _cancel_running(turn, provider)
            if cap_pause is not None and not await hold_now(turn.channel) and thread_open(turn):
                # Read last, after the one await above, with no await before the post.
                stopped = stop_pressed(turn)
            else:
                stopped = None
            if stopped and turn.session_key in _PAUSED:
                # Held back for a Stop: the next capped wake of the pause tells it.
                _CAP_NOTICE_OWED.add(turn.session_key)
            elif stopped is False:
                from kiro_crew.dashboard import background_tasks as dash_bt

                _CAP_NOTICE_OWED.discard(turn.session_key)
                ends, gateway = cap_pause or (0.0, False)  # set: stopped is only read with it
                notice, cap = (
                    (_GATEWAY_CAP_NOTICE, dash_bt.GATEWAY_WAKE_CAP)
                    if gateway
                    else (_WAKE_CAP_NOTICE, dash_bt.WAKE_CAP)
                )
                from kiro_crew.dashboard.background_stop_notices import minutes_left

                try:
                    await _post_notice(
                        turn.slack,
                        turn.channel,
                        notice.format(cap=cap, minutes=minutes_left(ends)),
                        turn.reply_ts,
                    )
                except Exception:  # noqa: BLE001 -- the pause holds either way
                    logger.debug("wake cap notice not posted", exc_info=True)
        if event.kind == h.EVENT_PERMISSION_REQUEST:
            await _refuse(turn, provider, event, why)
        elif event.kind == h.EVENT_TOOL_CALL:
            # A call the engine runs before the cancel lands: audited, never shown.
            await _audit_tool_call(turn, event)
        elif event.kind == h.CONTEXT_EVENT_COMPACTION and event.text == "completed":
            turn._wake_compacted = True
        elif event.kind == h.EVENT_COMPLETE:
            await _recover_unacked_cancel(turn, event)
            # The turn may end or fail by itself while the cancel is on its way.
            cut = cut and event.stop_reason == TURN_STOP_REASON_CANCELLED
            break
    return cut and not stop_pressed(turn)


async def _tell_model_capped(provider: Any, ends: float, cut: bool) -> None:
    """Tell the thread's model that the limit, until *ends*, *cut* its turn: once a pause."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_stop_notices as notices
    from kiro_crew.slack import handler as h

    session_id, _backend = bt.provider_session(provider)
    state = h.get_dashboard_state()
    if state is not None and session_id:
        await notices.tell_model_turns_paused(state, provider, session_id, ends, lambda: cut)


async def _recover_unacked_cancel(turn: Any, event: Any) -> None:
    """Reset the session when the drained wake ended unfinished.

    An unacknowledged cancel, a failed compaction or a timeout: the turn may still
    count as running there, so the next message would collide with it; a shown wake
    and the typed Stop path reset the same way. Best-effort.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
    from kiro_crew.slack import handler as h

    stop = getattr(event, "stop_reason", None)
    if not (
        stop in (STOP_REASON_CANCEL_UNACKED, h.STOP_REASON_COMPACTION_FAILED)
        or stop in h._UNFINISHED_STOP_REASONS
    ):
        return
    try:
        replaced = turn.sessions.get_provider(turn.session_key) is not turn.client
    except Exception:  # noqa: BLE001 -- unknown: leave the session alone
        replaced = True
    if replaced:
        # As ``_settle_failure``: a reset by key would end the session that replaced it.
        return
    if getattr(turn, "_wake_inline", False):
        # A typed prompt opens on this session next: its caller recovers it instead.
        _owe_recovery(turn, f"an unfinished drained wake ({stop})")
        return
    try:
        await turn.sessions.reset(turn.session_key)
    except Exception:  # noqa: BLE001 -- the next message meets the breaker instead
        logger.debug("Failed to reset %s after an unacked cancel", turn.session_key, exc_info=True)


async def _post_notice(slack: Any, channel: str, text: str, thread_ts: str | None) -> None:
    """Post one of this module's fixed notices (never model text) into the thread."""
    await slack.post_message(channel, text, thread_ts)


class _SilentAnswer:
    """An answer stream that shows nothing: the screen's audit runs, its render does not."""

    tool_gap = False
    accumulated = ""

    async def on_tool_call(self, _event: Any) -> None:
        return None

    async def on_notice(self, _text: str) -> None:
        return None


async def _audit_tool_call(turn: Any, event: Any) -> None:
    """Audit a tool call of a wake turn that shows nothing, as a shown one is.

    The native handler's own screen (``_screen_tool_call``: the hooks' warning and the
    invocation row), with the turn's answer swapped for one that posts nothing.
    """
    from kiro_crew.slack import handler as h

    try:
        shown = turn.answer
    except (AttributeError, UnboundLocalError):  # a capped wake opened no answer
        shown = None
    turn.answer = _SilentAnswer()
    try:
        await h._screen_tool_call(turn, event)
    except Exception:  # noqa: BLE001 -- the turn is being cancelled either way
        logger.warning("wake tool call not audited", exc_info=True)
    finally:
        turn.answer = shown


async def _refuse(turn: Any, provider: Any, event: Any, why: str) -> None:
    """Refuse an ask of a wake turn nothing may post, audited first with reason *why*."""
    from kiro_crew.deny_notice import DENY_CAUSE_TURN_ENDED, host_reject_kwargs
    from kiro_crew.slack import handler as h

    h.sel().log_tool_invocation(
        session_key=turn.session_key,
        source="slack",
        tool_name=event.title,
        tool_kind=event.tool_kind,
        outcome="denied",
        request_id=event.request_id,
        error=why,
    )
    reject_kwargs = host_reject_kwargs(
        event, f"the turn was ending: {why.replace('_', ' ')}", cause=DENY_CAUSE_TURN_ENDED
    )
    await provider.reject_tool(event.request_id, **reject_kwargs)


async def _stream(turn: Any, provider: Any, stop_gen: int) -> tuple[bool, bool]:
    """The wake turn's stream, as a typed turn's: ``(deliver, run_the_next_wake)``.

    ``deliver`` says ``_deliver_answer`` runs next. Admission was checked once, after
    the permit (:func:`_run_one`), as a typed turn checks at dispatch. A turn the
    conversation's turn ceiling or a gateway shutdown refuses stops the runner: the
    wake stays pending for the next message, which meets the same gate.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.held_job_notices import STOP_FAILED
    from kiro_crew.messaging.turn_ceiling import TurnCeilingExceeded
    from kiro_crew.slack import failed_wake
    from kiro_crew.slack import handler as h
    from kiro_crew.slack.thread_trust import end_grants_on_turn_event

    slack = turn.slack
    sessions = turn.sessions
    channel = turn.channel
    reply_ts = turn.reply_ts
    key = turn.session_key
    turn._turn_scope = h.enter_turn(channel, reply_ts)  # native Stop's write fence
    if not getattr(turn, "_wake_inline", False):
        await slack.set_thread_status(channel, reply_ts, h._STATUS_WORKING)
    try:
        turn._working_ts = await slack.post_blocks(
            channel,
            h.build_working_blocks(key, include_dashboard_link=False),
            h._WORKING,
            reply_ts,
        )
    except Exception:
        logger.warning("Failed to post the wake turn's Stop button", exc_info=True)
    cfg = await asyncio.to_thread(h.slack_cfg)
    answer = h._AnswerStream(
        slack,
        channel,
        reply_ts,
        team_id=turn.team_id,
        user_id="",
        channel_activation=None,
        show_thinking=cfg.slack_show_thinking(channel),
    )
    turn.answer = answer
    await h.publish_turn_identity(sessions, key)
    try:
        h.turn_ceiling.gate(key, lambda: sessions.begin_turn(key), person=False)()
    except TurnCeilingExceeded as exc:
        if exc.announce:
            try:
                await _post_notice(slack, channel, str(exc), reply_ts)
            except Exception:
                logger.debug("turn-ceiling notice post failed", exc_info=True)
        await turn.clear_working_indicators()
        return False, False
    except h.SessionClosingError:
        await turn.clear_working_indicators()
        return False, False
    # Past the gate this turn reads the wake: until here a refusal leaves it unread,
    # so the idle hold stays for the next message (``busy_session_keys``).
    _take_origin(key, provider)
    if h.session_stop_generation(sessions, key) != stop_gen:
        # A Stop since the runner took the session found no turn to cancel.
        await _drain(turn, provider, "wake_turn_stopped")
        await turn.clear_working_indicators()
        return False, True
    # Admitted past the cap and the Stop check: the wake moves the conversation past
    # the last question's buttons.
    await _expire_options(key)
    turn.task.start()
    refines = capabilities_of(provider).refines_tool_call_titles
    seen = False
    completed = False
    stopped = False
    try:
        async for event in failed_wake.events(
            turn, provider, lambda: h.session_stop_generation(sessions, key) != stop_gen
        ):
            # An in-place agent switch ends a shared user's grant, as in a typed turn.
            end_grants_on_turn_event(key, event)
            if not stopped and h.session_stop_generation(sessions, key) != stop_gen:
                # A Stop finds no router task to cancel for a wake, so every event
                # checks: cancel now and show nothing more. Text already shown stays.
                stopped = True
                if seen:
                    await seal_stopped(turn)
                await _cancel_running(turn, provider)
            seen = True
            if event.kind == h.CONTEXT_EVENT_COMPACTION and event.text == "completed":
                # Recorded whether or not the turn is shown, for the next turn's context.
                turn._wake_compacted = True
            if stopped:
                if event.kind == h.EVENT_PERMISSION_REQUEST:
                    await _refuse(turn, provider, event, "wake_turn_stopped")
                elif event.kind == h.EVENT_TOOL_CALL:
                    await _audit_tool_call(turn, event)  # audited, never shown
                elif event.kind == h.EVENT_COMPLETE:
                    await _recover_unacked_cancel(turn, event)
                    break
                continue
            if event.kind == h.EVENT_TEXT_CHUNK:
                await answer.on_text(event)
            elif event.kind == h.EVENT_THINKING_CHUNK:
                await answer.on_thinking(event)
            elif event.kind == h.EVENT_TOOL_CALL:
                await answer.release_quoted_hold()
                await h._screen_tool_call(turn, event)
            elif event.kind == h.EVENT_TOOL_CALL_UPDATE:
                if refines:
                    await answer.on_tool_title(event)
            elif event.kind == h.EVENT_PERMISSION_REQUEST:
                await answer.release_quoted_hold()
                if await h._answer_permission_request(turn, provider, event):
                    break
            elif event.kind == h.EVENT_MODEL_FALLBACK:
                await answer.on_model_fallback(event)
            elif event.kind == h.CONTEXT_EVENT_COMPACTION:
                if event.text == "completed":
                    turn._wake_compacted = True
            elif event.kind == h.EVENT_COMPLETE:
                answer.take_carried()
                turn._stop_reason = event.stop_reason or ""
                turn.completion_usage = getattr(event, "usage", None)
                completed = True
                break
        if not stopped:
            # A stopped reply was sealed where it stood: nothing held is sent after it.
            await answer.release_quoted_hold()
    except failed_wake.NotSent:
        # Nothing goes on from the failed turn, so nothing more shows under its reply.
        await seal_stopped(turn)
        await turn.clear_working_indicators()
        return False, True
    except Exception:
        logger.warning("Slack wake turn stream failed for %s", key, exc_info=True)
        if stopped:
            # Stopped before anything was shown: the failure says nothing there.
            await turn.clear_working_indicators()
            return False, True
        await _say(answer, _FAILED_REPLY)
        turn.task.fail("wake_turn_failed")
        await _fail_and_recover(turn, "a failed stream", reset=False)
        return True, True
    if not seen or stopped:
        # A typed message took the turn between the claim and the read, or a Stop
        # ended it before anything was shown.
        await turn.clear_working_indicators()
        return False, True
    stop = turn._stop_reason
    if stop == h.STOP_REASON_CANCELLED:
        turn.task.complete()
    elif not completed or stop in h._UNFINISHED_STOP_REASONS:
        await _say(answer, h._TIMEOUT_REPLY)
        turn.task.fail("timeout")
        h.Stats().inc_timeout()
        await _fail_and_recover(turn, "timeout")
    elif stop == h.STOP_REASON_COMPACTION_FAILED:
        # The engine abandoned the turn after a failed compaction and still counts it
        # in progress. There is no prompt to replay.
        await _say(answer, _FAILED_REPLY)
        turn.task.fail("compaction_failed")
        await _fail_and_recover(turn, "a failed compaction")
    elif stop == STOP_FAILED:
        turn.task.fail("wake_turn_failed")
        if getattr(turn, "_wake_inline", False):
            # The typed prompt opens next and carries the news this turn lost.
            if not answer.accumulated:
                await seal_stopped(turn)
                await turn.clear_working_indicators()
                return False, True
        else:
            await _say(answer, _FAILED_REPLY)
        await _fail_and_recover(turn, "a failed turn", reset=False)
    else:
        turn.task.complete()
        turn._turn_completed_ok = True
        if h.stop_reason_landed(stop):
            # Confirms what the turn collected inline (sub-agent results), so the
            # parent-turn ledger does not route it back as a second turn.
            h.note_turn_landed(sessions, key)
        # No in-place compaction check here: the next typed turn makes it before its
        # prompt, consuming and forwarding the re-injection flag as its loop must.
    return True, True


async def _say(answer: Any, line: str) -> None:
    """End the reply with *line*, also below text or tool cards the thread already shows."""
    await answer.release_quoted_hold()
    if answer.accumulated:
        await answer._project_text(f"\n\n{line}", joined=True)
    elif answer.stream_ts:
        await answer._project_text(line, joined=True)
    else:
        answer.accumulated = line


async def _fail_and_recover(turn: Any, what: str, *, reset: bool = True) -> None:
    """Mark the wake's one failure; :func:`_settle_failure` books it after delivery.

    A reset (the breaker's or this one) retires the permit and lets a queued message
    run, so it waits until the failure reply and its row are written. Delivery books
    nothing more (``_verdict_booked``).
    """
    if turn._verdict_booked:
        return
    turn._verdict_booked = True
    turn._had_error = True
    turn.status_ctrl.finalize(error=True)
    turn._wake_failure = (what, reset)


async def _expire_options(session_key: str) -> None:
    """Spend *session_key*'s last OPTIONS control, as a typed turn does as it begins.

    The wake's own claimed session: a thread a dashboard chat took over since keeps
    its new owner's buttons.
    """
    from kiro_crew.dashboard.chat_utils_slack_options import expire_slack_options
    from kiro_crew.slack import handler as h

    try:
        state = cast("DashboardState | None", h.get_dashboard_state())
        await expire_slack_options(state, session_key)
    except Exception:  # noqa: BLE001 -- a stale control is refused at its click
        logger.debug("wake option expiry failed", exc_info=True)


async def _cleanup_cancelled(turn: Any) -> None:
    """A cancelled wake's cleanup: close its reply's stream, then its indicators."""
    try:
        opened = turn.answer is not None
    except (AttributeError, UnboundLocalError):  # cancelled before its stream opened
        opened = False
    if opened:
        try:
            await seal_stopped(turn)
        except Exception:  # noqa: BLE001 -- Slack ends the stream on its own timeout
            logger.debug("cancelled wake stream not closed", exc_info=True)
    await turn.clear_working_indicators()


async def seal_stopped(turn: Any) -> None:
    """End a stopped wake's reply where it stands: no unsent text, no final reply.

    Stops the answer's background writes and closes a Slack stream it opened, so the
    partial reply and its tool cards stop streaming. A reply posted without a stream
    (Slack refused the stream) keeps the text the thread shows, without its cursor, or
    goes when it shows only its placeholder; one whose last edit raised is left as it
    stands. Its reasoning placeholder goes too. What the thread saw stays.
    """
    from kiro_crew.slack import handler as h

    answer = turn.answer
    await answer.abandon()
    if answer.thinking_ts:
        await _outside_fence(turn.slack.delete_message(turn.channel, answer.thinking_ts))
        answer.thinking_ts = None
    ts = answer.stream_ts
    if ts == h._REVIEW_PLACEHOLDER_TS:
        return
    if answer.use_slack_stream:
        if ts:
            await _outside_fence(turn.slack.stop_stream(turn.channel, ts))
        return
    if ts and answer.shown:
        await _outside_fence(h._safe_update(turn.slack, turn.channel, ts, answer.shown))
    elif ts and answer.shown == "":
        await _outside_fence(turn.slack.delete_message(turn.channel, ts))
        answer.stream_ts = answer.shown = None


async def _outside_fence(write: Any) -> None:
    """Run a stopped wake's write that shows nothing new, best-effort.

    Outside the turn's Stop fence: a native Stop that muted this turn without knowing
    its messages would drop it otherwise.
    """
    from kiro_crew.slack.agent_sessions.fence import outside_turn

    try:
        await asyncio.create_task(write, context=outside_turn())
    except Exception:  # noqa: BLE001 -- the message stays as it stands
        logger.debug("stopped wake reply not sealed", exc_info=True)


def _owe_recovery(turn: Any, what: str) -> None:
    """Tell :func:`read_before_prompt`'s caller the session needs a reset (*what*)."""
    owed = getattr(turn, "_wake_owed", None)
    if isinstance(owed, list):
        owed.append(what)


async def _clear_own_block(turn: Any, *, keep_status: bool = False) -> None:
    """``_SlackTurn.clear_working_indicators`` that leaves the thread status alone."""
    await type(turn).clear_working_indicators(turn, keep_status=True)


async def _settle_failure(turn: Any, *, may_reset: bool = True) -> None:
    """Book a failure :func:`_fail_and_recover` marked, then reset unless the breaker did.

    As a typed turn recovers an unfinished turn: the engine may still count it in
    progress, so the next message would collide with it. At its threshold the breaker
    resets the session inside ``record_failure`` (and answers True), and a message can
    claim the successor meanwhile, so a second reset here would end that successor.
    """
    from kiro_crew.slack import handler as h

    failure = getattr(turn, "_wake_failure", None)
    if failure is None:
        return
    turn._wake_failure = None
    what, reset = failure
    try:
        current = turn.sessions.get_provider(turn.session_key)
    except Exception:  # noqa: BLE001 -- unknown: leave the session alone
        current = None
    if current is not turn.client:
        # The session was replaced (Kill Now, a restart) since this wake read it: the
        # failure is the old session's, and a reset by key would end the new one.
        h.Stats().inc_message_failed()
        return
    if not may_reset:
        # A typed prompt opens on it next: its caller books and recovers instead
        # (:func:`recover_for_typed`), so nothing retires the provider under it here.
        if reset:
            _owe_recovery(turn, what)
        h.Stats().inc_message_failed()
        return
    try:
        breaker_reset = await turn.sessions.record_failure(turn.session_key)
    except Exception:
        logger.debug("Failed to book %s for %s", what, turn.session_key, exc_info=True)
        breaker_reset = False
    h.Stats().inc_message_failed()
    if reset and breaker_reset is not True:
        try:
            await turn.sessions.reset(turn.session_key)
        except Exception:
            logger.debug("Failed to reset %s after %s", turn.session_key, what, exc_info=True)


__all__ = [
    "deny_unopened_approval",
    "follows_thread_settings",
    "save_wake_reply",
    "thread_kwargs",
    "watch",
]
