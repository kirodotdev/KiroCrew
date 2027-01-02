"""Channel-neutral halves of the chat commands every DM channel ships.

A channel dispatcher's command handler is two things welded together: a decision
(what the grant becomes, whether a turn was actually cancelled, how long a login
link lives, what a cron listing says) and a send (which needs a ``chat_id``, a
``channel_id``, or a ``(conversation_id, serviceUrl)`` pair). The decision half is
identical across channels and this module owns it; only the send stays behind.

Two families landed here from opposite directions and both belong: the
**stateful** commands whose decision is a side effect on shared state
(``/stop``'s cooperative cancel, ``/yolo``'s grant ladder, the dashboard-link TTL
vocabulary), and the **path-independent** keyword commands whose answer is one
string computed from a service (``spawn``, ``cron``, ``task run``). They share the
same contract, so they share the same module rather than splitting on a
distinction no caller observes.

What lives here and what does NOT:

* HERE -- the decision plus the reply TEXT, the same shape
  :func:`~kiro_crew.messaging.link.release_conversation_location` already uses for
  ``/unlink``, so the user-facing strings have exactly one owner. Each
  keyword-command function is ``(text, service) -> reply | None``, where ``None``
  means the text is not that command and normal routing continues.
* NOT here -- anything address-shaped. Nothing below accepts a chat id, a thread
  or a service URL; ``/stop`` reaches its receipt bubble through the
  already-bound :class:`~kiro_crew.messaging.queue_receipt.ReceiptSurface`, which
  is what keeps Telegram's forum routing and Teams' service URLs channel-local.
* NOT here -- the command GRAMMAR. Which token a channel spells a command with,
  and how many words precede an argument, stays in that channel's own
  ``commands.py``; the functions below take an already-extracted argument.

**Services are duck-typed on purpose.** ``kiro_crew.subagent`` and
``kiro_crew.taskrunner`` both reach ``kiro_crew.slack`` transitively, so importing
them at runtime here would reintroduce the ``messaging -> slack`` edge the
abstraction exists to remove. They are typed under ``TYPE_CHECKING`` and consumed
through the handful of attributes named at each call.

Dependency direction is ``<channel> -> messaging`` (never the reverse), and this
module additionally imports nothing from ``kiro_crew.dashboard`` -- see
:func:`parse_dashboard_ttl` for the one place that constrains a signature.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
)
from kiro_crew.config.paths import data_home
from kiro_crew.config.sections import CONTEXT_WARN_MARGIN_PCT
from kiro_crew.cron import (
    CronStoreBusy,
    CronStoreUnreadable,
    compute_next_run_ts,
    format_schedule,
    get_local_tz,
    job_zone_name,
    never_fires,
)
from kiro_crew.cron_inflight import running_note, running_since_by_job
from kiro_crew.cron_service.model import held_for_usage_limit
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.messaging.empty_turn_copy import (
    EMPTY_TURN_NOTICE,
    EMPTY_TURN_NOTICE_AFTER_WORK,
    EMPTY_TURN_NOTICE_ERROR,
    EMPTY_TURN_NOTICE_ERROR_AFTER_WORK,
    EMPTY_TURN_NOTICE_REFUSAL,
    EMPTY_TURN_NOTICE_UNCLOSED,
    EMPTY_TURN_NOTICE_UNCLOSED_AFTER_WORK,
)
from kiro_crew.messaging.queue_drain import entries_queued_by
from kiro_crew.messaging.queue_receipt import ReceiptQueue, ReceiptSurface, short
from kiro_crew.messaging.turn_bracket import arm_cancelled_turn
from kiro_crew.safety_override import (
    ARM_POLICY_DENIED_TEXT,
    ARM_REFUSED_TEXT,
    describe_grant_lifetime,
    safety_override,
    yolo_policy_permits,
)
from kiro_crew.security import redact
from kiro_crew.sel import sel
from kiro_crew.session_compaction_kept_session import (
    COMPACT_CANCEL_ACK_SECS,
    CompactTurnStillRunning,
    keeps_session_on_unhelpful_compaction,
    run_then_end_own_turn,
)
from kiro_crew.session_lifecycle import (
    STOP_DECLINED_COMPACTING_TEXT,
    compaction_in_flight,
    consume_stop_declined,
    decline_stop,
    force_stop_keeping_others,
)
from kiro_crew.subagent_wait_reasons import DEFERRED_QUEUED_REASONS, stopped_before_start
from kiro_crew.taskrunner_switch import task_runner_off

if TYPE_CHECKING:  # pragma: no cover - typing only, no runtime import edge
    from kiro_crew.cron import CronService
    from kiro_crew.subagent import SubagentManager
    from kiro_crew.taskrunner import TaskRunner

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


# ── /stop (hard cancel) ──────────────────────────────────────────────────────

#: Sent when the cooperative cancel reached a live turn.
STOP_REPLY_CANCELLED = "🛑 Stopped."

#: Sent when there was no live turn -- the caller's own queued messages are still
#: cleared, and saying so is what distinguishes "nothing to stop" from "the stop did
#: not work".
STOP_REPLY_IDLE = "🛑 Nothing was running — queue cleared."
#: The Stop was declined: the session's own automatic ``/compact`` turn holds it,
#: and cancelling that turn would fail the compaction and restart the session.
#: Nothing is cancelled and the queue is KEPT -- the caller's messages run after
#: the compaction, which is what they were waiting for anyway.
STOP_REPLY_COMPACTING = STOP_DECLINED_COMPACTING_TEXT


async def note_user_stop(sessions: Any, session_key: str, owner: str) -> None:
    """Record a user Stop for *session_key*, and end the caller's waiting messages.

    Every channel Stop path that cancels the provider directly (rather than
    through ``SessionManager.stop_turn``, which records on its own) calls this
    BEFORE its busy check: a turn whose attempt was abandoned after a transient
    compaction failure is between attempts at that moment (no session, nothing
    running), and the replay reads this record to stay dropped -- it would
    otherwise replay the very prompt this Stop was aimed at. The manager keeps
    the record only for keys that have a session or sit in such a replay gap.

    A message still waiting for Shared Crew fair admission holds no session
    either, so it is ended here at once, ``cancelled_by_user``
    (``turn_gate.cancel_waiting_channel_turns``). **That is the CALLER's, not
    the session's**, like :func:`stop_running_turn`'s queue clear: *owner* is
    the token :func:`kiro_crew.messaging.queue_drain.owner_token` builds for
    the person who typed the Stop, the one their channel's queue clear uses,
    and only waiting messages carrying it end. REQUIRED, with no default; a
    channel that cannot name its principal passes ``""``, which ends none.

    Probed with ``getattr`` like the rest of this seam: ``sessions`` is typed
    ``Any`` and the focused doubles in the channel suites predate the method.
    """
    from kiro_crew.cron_service import run_mode

    # A chat this conversation resumed: a Stop ends what a routine lent it, as any Stop does.
    run_mode.take_back(session_key, words=False)
    note = getattr(sessions, "note_stop", None)
    if callable(note):
        note(session_key)
    # Imported here: the gate module loads the admission service.
    from kiro_crew.shared_crew.turn_gate import cancel_waiting_channel_turns

    await cancel_waiting_channel_turns(session_key, owner)


async def stop_running_turn(
    sessions: Any,
    session_key: str,
    *,
    queue: ReceiptQueue,
    surface: ReceiptSurface,
    owner: str,
    deliver: Callable[[str], Awaitable[Any]],
    on_accept: Callable[[], None] = lambda: None,
) -> str:
    """Abort the in-flight turn, drop the caller's queued messages, finalize the receipt.

    *deliver* sends one reply to the caller's own address, which is the only
    address-shaped part; it is awaited here, and the text is returned as well so
    a channel can log it. The send is REQUIRED, with no default, because the
    compaction decline below arms an escalation that must not outlive an
    undelivered warning: see :func:`~kiro_crew.session_lifecycle.decline_stop`.
    For that reason it must hand back WHAT LANDED -- a message id, a ts, a bool --
    since a falsy result is how a transport that swallows its own send error says
    the caller was never told, and the escalation then stays unarmed.

    *on_accept* is called once no compaction can decline the Stop, before anything is
    awaited: a channel drops there what it holds outside the queue.

    **The queue clear is the CALLER's, not the session's.** ``owner`` is the token
    :func:`kiro_crew.messaging.queue_drain.owner_token` builds for the person who typed
    the command, and only entries carrying it are dropped. Under
    ``messaging.dm_scope = "unified"`` ``build_dm_session_key`` reduces a direct chat's
    bucket to ``unified:{agent}``, dropping the channel and the user, so every
    allow-listed person's DM on every transport resolves to one key and one queue: a
    whole-queue clear here discards messages other people sent and are still owed an
    answer to, and flips their receipt to a cancellation they never asked for. The
    argument is REQUIRED, with no default, so a channel wired up later cannot inherit
    that by leaving it out; a channel that genuinely cannot name its principal passes
    ``""``, which clears nothing rather than everything.

    The RUNNING turn is still cancelled whoever it belongs to, which is what the caller
    asked for and what every transport's Stop has always done. Telling one person's turn
    from another's is not possible from here: a session records the asyncio task holding
    it, not the sender the task is answering.

    **The cancel is cooperative before it is fatal.** ``cancel(wait_ack_timeout=0)``
    writes an ACP ``session/cancel`` notification and returns without waiting, so
    the acknowledgement to the user is immediate and the turn stops at its next
    safe point. On a shared runtime that is the only path that cannot take a
    co-tenant process down with it. ``cancel`` is probed with ``getattr`` because
    a provider that predates the ext-method simply does not offer one, and a
    missing cancel must degrade to "queue cleared" rather than raise at the user.

    ``clear_queue`` and the receipt finalize run under a SINGLE hold of
    :attr:`ReceiptQueue.lock`, which is the same hold the end-of-turn drain takes
    across its dequeue plus flip. Splitting them would let a drain observe a
    queue already emptied while its receipt bubble still said "⏳ Queued",
    orphaning the bubble as the durable record of a burst that was cancelled.

    A cancel that raises is logged and reported as "nothing was running": the
    queue is still cleared, so claiming a stop that did not happen would be the
    worse lie.
    """
    force = False
    if compaction_in_flight(sessions, session_key):
        # Before the Stop record and before the queue clear: a Stop the
        # compaction declines ends nothing, so it must destroy nothing either.
        # A repeat within the window is the user's second press and FORCES,
        # so a live turn sharing the session with a compaction stays stoppable
        # from a channel that has no force button.
        # Keyed by ``owner`` as well as the session: on a shared key another
        # person's declined Stop must not arm THIS person's first press.
        if not consume_stop_declined(session_key, owner):
            # Sent before the marker is armed, never after: an undelivered
            # warning plus an armed escalation is a retry that hard-resets the
            # session with the user never told it would.
            async def _say_declined() -> bool:
                # ``deliver`` hands back what landed -- a message id, a ts, a
                # bool -- so a falsy result is a send that did not reach the
                # caller, and an unreached caller arms nothing.
                return bool(await deliver(STOP_REPLY_COMPACTING))

            await decline_stop(session_key, owner, _say_declined)
            return STOP_REPLY_COMPACTING
        force = True
    on_accept()
    await note_user_stop(sessions, session_key, owner)
    cancelled_turn = False
    if force:
        if getattr(sessions, "stop_turn", None) is not None:
            try:
                # The reset is the caller's, the queue is everyone's: the hard
                # stop pops the session and its queue, so the other people's
                # entries are carried across to the successor and only the
                # caller's are dropped (``force_stop_keeping_others``), which is
                # what the docstring above requires of a shared key.
                cancelled_turn = await force_stop_keeping_others(
                    sessions, session_key, entries_queued_by(owner)
                )
            except Exception:
                logger.warning(
                    "%s: force stop failed for %s", surface.label, session_key, exc_info=True
                )
    elif sessions.is_busy(session_key):
        provider = sessions.get_provider(session_key)
        cancel = getattr(provider, "cancel", None)
        if cancel is not None:
            try:
                outcome = await cancel(wait_ack_timeout=0)
                cancelled_turn = True
                arm_cancelled_turn(sessions, session_key, outcome)
            except Exception:
                logger.warning(
                    "%s: stop could not cancel the running turn for %s",
                    surface.label,
                    session_key,
                    exc_info=True,
                )
    async with queue.lock:
        # On the forced repeat the helper above already dropped exactly the
        # caller's entries that were queued WHEN STOP WAS PRESSED and carried the
        # rest to the successor; a second owner-scoped clear here would take a
        # message the same person sent during the stop's awaits, which is newer
        # intent the Stop was never aimed at. The receipt is still finalized.
        if not force:
            sessions.clear_queue(session_key, entries_queued_by(owner))
        await queue.finish_cancelled_locked(session_key, surface, owner)
    reply = STOP_REPLY_CANCELLED if cancelled_turn else STOP_REPLY_IDLE
    await deliver(reply)
    return reply


# ── /yolo (the process-wide auto-approve grant) ──────────────────────────────

YOLO_ON = "on"
YOLO_OFF = "off"
YOLO_RENEW = "renew"

#: The verbs that MUTATE the grant. Anything else -- including a bare command and
#: a typo -- reports status instead, so an unrecognised word can never arm it.
YOLO_ACTIONS: frozenset[str] = frozenset((YOLO_ON, YOLO_OFF, YOLO_RENEW))


@dataclass(frozen=True)
class YoloPhrasing:
    """How a channel spells the ``/yolo`` command INSIDE its own reply text.

    The two spellings below are the whole per-channel difference in these
    replies, so they are data rather than a per-channel copy of the sentence: a
    channel picks a constant instead of restating the prose, which is how the
    three copies drifted in the first place.
    """

    #: How "turn it on" is written when the reply points the user at it.
    on_command: str
    #: The verb list on the usage line.
    usage: str


#: For a channel that renders no inline code (Telegram sends plain text here).
YOLO_PHRASING_PLAIN = YoloPhrasing(on_command="/yolo on", usage="/yolo on | off | renew")

#: For a channel whose messages render markdown inline code (Teams, Discord).
YOLO_PHRASING_MARKDOWN = YoloPhrasing(on_command="`/yolo on`", usage="`/yolo on` | `off` | `renew`")

#: What arming the grant actually covers, in one sentence. The grant is process-wide, so
#: a control that offers it has to say so BEFORE the press -- "auto-approve" on a button
#: inside one chat reads as scoped to that chat. Shared, so a channel's pre-press
#: affordance and the reply that confirms the grant cannot describe different scopes.
YOLO_SCOPE_NOTE = "Applies to every tool on every surface, this chat and the dashboard alike."


def parse_yolo_action(arg: str) -> str:
    """The first word of a ``/yolo`` argument, lowercased (``""`` when absent)."""
    words = arg.strip().lower().split()
    return words[0] if words else ""


#: The reply to someone other than the owner who tries to change the grant.
YOLO_OWNER_ONLY = "⛔ Only the owner can change YOLO."


def is_channel_owner(
    identities: Iterable[object], *, owner: object, allowed: Iterable[object]
) -> bool:
    """Whether any of *identities* is this channel's owner. Case-insensitive.

    The owner is the identity the channel's own owner setting names
    (``telegram.owner_user_id``, ``teams.owner_id``, ``webex.owner_email``). With
    that unset, it is the one identity on the allow-list, the rule the channels'
    session resume already uses; with several and none named, nobody is.
    """

    def _norm(value: object) -> str:
        return "" if value in (None, 0) else str(value).strip().lower()

    named = _norm(owner)
    if not named:
        roster = {v for v in map(_norm, allowed) if v}
        if len(roster) != 1:
            return False
        named = next(iter(roster))
    return named in {v for v in map(_norm, identities) if v}


def channel_owner(allowed: Iterable[_T], *, owner: object) -> _T | None:
    """The allow-listed identity :func:`is_channel_owner` names, or ``None``.

    For a surface that keeps the owner as one id (session resume): the owner
    setting picks among the admitted identities and never admits anyone, so a
    named owner who is not on *allowed* leaves nobody.
    """
    roster = list(allowed)
    return next((a for a in roster if is_channel_owner((a,), owner=owner, allowed=roster)), None)


async def run_yolo_command(
    arg: str,
    *,
    source: str,
    caller: str,
    caller_is_owner: bool,
    phrasing: YoloPhrasing,
    settings_refusal: Callable[..., str],
) -> str:
    """Report or change the process-wide auto-approve grant; return the reply.

    Reads and writes the SAME :func:`safety_override` grant the dashboard toggle
    and Slack's ``/kirocrew yolo`` drive, so a grant taken in one channel shows up
    -- and expires -- everywhere. *source* names the surface for both the grant's
    own audit and the SEL row; *caller* is the authorized identity that asked.

    Turning it on does NOT weaken the PreToolUse security gate: the
    sensitive-path keystone, the governance ceiling and the deny-list all run
    ahead of the auto-approve ladder in ``TurnDriver``, so a hard DENY still wins.

    The three mutators run off-loop: ``activate`` resolves the ad-hoc duration
    through a live config read and every one of them writes a SEL record
    (activation's is critical), so calling them inline would put filesystem
    latency on the gateway's single event loop and stall every other
    conversation and heartbeat task on a slow disk.

    Only the owner changes the grant: *caller_is_owner* is the channel's answer
    (see :func:`is_channel_owner`), and anyone else is refused and audited. Any
    allow-listed caller may still read the status.

    *settings_refusal* (the dashboard's ``chat_yolo.chat_app_refusal``, passed in because
    this package imports nothing from there) refuses the owner's ``on`` while YOLO is off in
    Settings > Security: called off-loop with *caller* and *source*, it records the refusal
    and returns the reply, or "" when nothing refuses. A ``renew`` that finds no grant asks it
    too, with the resource ``yolo_renew``, so its reply never points at a refused ``on``.

    The SEL row is written HERE so its shape cannot drift per channel. A caller
    that wants the outcome should read the reply rather than re-audit.
    """
    so = safety_override()
    # Before any wait: an ``on`` sent before an off-switch never outlives it.
    off_fence = so.off_epoch
    action = parse_yolo_action(arg)

    if action not in YOLO_ACTIONS:
        status = f"ON 🟢 ({describe_grant_lifetime()})" if so.is_active() else "OFF 🔴"
        return f"YOLO is {status}.\nUsage: {phrasing.usage}"

    if not caller_is_owner:
        sel().log_api_access(
            caller=caller,
            operation=f"{source}.yolo_mode",
            outcome="denied",
            source=source,
            resources=f"yolo_{action}",
            error="not_owner",
        )
        return YOLO_OWNER_ONLY

    outcome = "allowed"
    if action == YOLO_ON:
        if so.is_active():
            reply = f"🟢 YOLO is already ON ({describe_grant_lifetime()})."
        elif refusal := await asyncio.to_thread(settings_refusal, caller, source):
            return refusal
        elif (await asyncio.to_thread(so.activate, source, off_fence=off_fence)).active:
            reply = (
                f"🟢 YOLO ON ({describe_grant_lifetime()}) — every tool auto-approves. "
                f"{YOLO_SCOPE_NOTE} Denied-by-policy tools are still blocked."
            )
        else:
            reply = ARM_REFUSED_TEXT if yolo_policy_permits() else ARM_POLICY_DENIED_TEXT
            outcome = "denied"
    elif action == YOLO_OFF:
        from kiro_crew import kept_grants

        # Unconditional: deactivate() also zeroes the deadline of a grant that
        # already lapsed, which closes the renew grace window so a later
        # "/yolo renew" cannot resurrect it, and records the operator's decision
        # either way.
        await asyncio.to_thread(so.deactivate, source)
        reply = "🔴 YOLO OFF — tools ask for approval again."
        if not await kept_grants.settle():  # the answer waits for the disk
            reply = f"{reply}\n⚠️ {kept_grants.NOT_SAVED}"
    else:
        if (await asyncio.to_thread(so.renew, source)).renewed:
            reply = f"🟢 YOLO renewed ({describe_grant_lifetime()})."
        # Read on the loop first: a lapsed grant expires in this read, and its notices
        # are sent from the loop.
        elif so.is_active() and (lifetime := describe_grant_lifetime()) != "off":
            reply = f"⚠ YOLO was not renewed. It is still ON ({lifetime})."
            outcome = "denied"
        elif refusal := await asyncio.to_thread(settings_refusal, caller, source, "yolo_renew"):
            return refusal
        else:
            reply = f"🔴 YOLO is not active — use {phrasing.on_command} first."
    sel().log_api_access(
        caller=caller,
        operation=f"{source}.yolo_mode",
        outcome=outcome,
        source=source,
        resources=f"yolo_{action}",
    )
    return reply


# ── dashboard login links ────────────────────────────────────────────────────

#: How long a presigned dashboard link lives when the user names no duration.
DEFAULT_DASHBOARD_TTL_SECS = 3600

#: Floor on a requested lifetime, in seconds. ``parse_duration`` accepts ``0h`` /
#: ``0m`` and answers 0 -- a real int, not ``None`` -- so without a floor it passes
#: every "did it parse" check and mints a bearer credential that is ALREADY
#: EXPIRED: a link the user cannot use, with no explanation of why. One minute is
#: the floor because it is the shortest lifetime the ``<N>h`` / ``<N>m`` grammar
#: can express, so clamping rejects exactly one input -- an explicit zero -- and
#: leaves every duration a user can type untouched.
#:
#: Clamping rather than falling back to the default is what keeps the reply
#: honest: the caller renders the GRANTED value with :func:`format_ttl`, which can
#: then never print ``0m``. Enforced HERE, in the shared parser, so it holds for
#: every channel that resolves its TTL through :func:`parse_dashboard_ttl` rather
#: than for whichever one last had it audited.
MIN_DASHBOARD_TTL_SECS = 60

#: ``"<N>h"`` / ``"<N>m"`` -> seconds, or None. Injected, see below.
DurationParser = Callable[[str], "int | None"]


def parse_dashboard_ttl(arg: str, *, parse_duration: DurationParser) -> int:
    """Resolve a dashboard-link TTL from a command's ARGUMENT string.

    *arg* is everything after the channel's own command tokens -- ``"2h"``,
    ``"30m"``, ``""`` when the user named no duration. Taking the argument rather
    than the whole message is what makes this channel-neutral: Telegram's grammar
    is ``/kirocrew dashboard <ttl>`` (the TTL is the third word) and Teams' is
    ``/dashboard <ttl>`` (the second), so a shared parser that indexed into the
    split message would be reading one channel's word count on the other's
    behalf. Only the FIRST word of *arg* is considered; anything after it is
    ignored rather than making the whole argument unparseable.

    *parse_duration* supplies the duration vocabulary and is injected rather than
    imported: it lives in ``dashboard/token_auth_tokens.py``, and ``kiro_crew.messaging``
    imports nothing from ``kiro_crew.dashboard`` -- that one-way direction is what
    keeps the transport layer independent of the surfaces built on top of it.
    Callers already import its facade, ``dashboard/token_auth.py``, for ``generate_token``.

    Returns :data:`DEFAULT_DASHBOARD_TTL_SECS` when *arg* names no duration or the
    duration does not parse: a mistyped TTL should still hand the user a working
    link rather than refuse the command. A duration that parses is clamped up to
    :data:`MIN_DASHBOARD_TTL_SECS` -- see there for why an explicit zero must not
    reach the token minter.
    """
    words = arg.strip().split()
    if words:
        parsed = parse_duration(words[0].lower())
        if parsed is not None:
            return max(parsed, MIN_DASHBOARD_TTL_SECS)
    return DEFAULT_DASHBOARD_TTL_SECS


def format_ttl(ttl_secs: int) -> str:
    """Render a TTL in seconds as a human duration ("2h", 90m -> "1h 30m").

    Never truncates: a non-hour-multiple >= 1h renders both components so the
    reply reports exactly how long the login link stays live.
    """
    hours, rem = divmod(ttl_secs, 3600)
    mins = rem // 60
    if hours and mins:
        return f"{hours}h {mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


COMPACT_FOCUS_LIMIT = 500

#: Seconds a channel waits for ``provider.compact()`` (the ``/compact`` prompt turn)
#: to end while it holds the session semaphore. ``wait_for_compaction`` keeps its
#: own deadline, so it is not nested inside this one.
COMPACT_PROMPT_TIMEOUT_SECS = 120.0


async def start_compaction(
    provider: Any, context: str = "", *, timeout: float | None = None
) -> None:
    """Send ``/compact`` and wait for its prompt turn to end, bounded.

    Without the bound a backend that streams without ending the turn holds the
    conversation's semaphore for the provider's own multi-hour prompt deadline.
    *context* is the focus text a person typed after the command; *timeout*
    defaults to :data:`COMPACT_PROMPT_TIMEOUT_SECS`, read when the call is made.

    A backend that keeps its session (:func:`keeps_session_on_unhelpful_compaction`)
    has the turn ended before the bound's ``TimeoutError`` is raised, so the
    process the caller keeps is free for the next prompt. When the cancel does not
    end the turn, that process is stopped: it would answer nothing, and the
    session's owner starts a new one for the next turn.
    """
    wait = COMPACT_PROMPT_TIMEOUT_SECS if timeout is None else timeout

    def run() -> Awaitable[None]:
        return provider.compact(context) if context else provider.compact()

    if not keeps_session_on_unhelpful_compaction(provider):
        await asyncio.wait_for(run(), timeout=wait)
        return
    try:
        cancelled = await run_then_end_own_turn(run, provider, wait)
    except CompactTurnStillRunning:
        logger.warning(
            "/compact did not end within %.0fs of its cancel — stopping the harness "
            "process instead of keeping it",
            COMPACT_CANCEL_ACK_SECS,
        )
        try:
            await provider.shutdown()
        except Exception:
            logger.debug("Stopping the process after an unended /compact failed", exc_info=True)
        raise asyncio.TimeoutError from None
    if cancelled == "acked":
        # shortcut: a turn that ended ``end_turn`` in the instant the cancel was
        # written is reported as timed out though it compacted; ``provider.compact``
        # hides the stop reason. Upgrade when it returns one.
        raise asyncio.TimeoutError


def clean_compact_focus(text: str, limit: int = COMPACT_FOCUS_LIMIT) -> str:
    """One clean line of what a person typed after ``/compact``, or ``""`` when nothing.

    A channel that takes a focus reads the words after its command token and
    hands them to ``provider.compact(...)`` as the focus the compaction should
    keep; a channel that does not calls ``provider.compact()`` bare. Runs of
    whitespace (newlines and tabs included) collapse to single spaces, other
    control characters are dropped, and the result is cut at *limit* characters
    so a pasted wall of text cannot become the compaction prompt. An empty result
    means a bare ``/compact``: the caller then calls ``provider.compact()`` with
    no argument.
    """
    line = " ".join(text.split())
    return "".join(ch for ch in line if ch.isprintable())[: max(limit, 0)].rstrip()


def compact_unsupported_backend(provider: Any) -> str | None:
    """Backend id when *provider* cannot serve a manual ``/compact``, else ``None``.

    The channel half of the dashboard's manual-``/compact`` capability gate:
    a backend outside ``ACP_BACKENDS_COMPACT`` treats the ``/compact``
    prompt as ordinary text and never emits a compaction status, so dispatching
    it strands ``wait_for_compaction()`` for its whole deadline. The capability
    is read off the LIVE provider — ``manual_compact_unsupported_backend`` is
    declared on the ``LLMProvider`` ABC with a ``None`` (supported) default per
    harness-parity H14 — and only a non-empty ``str`` (the ABC's stated
    contract) reads as a refusal, so a mocked or duck-typed provider's truthy
    attribute never blocks a compaction.
    """
    value = getattr(provider, "manual_compact_unsupported_backend", None)
    if isinstance(value, str) and value:
        return value
    return None


#: The three answers a surface can give a backend it cannot compact. One name per
#: answer, so a surface maps arms to its own wording instead of re-deriving the
#: choice from memberships -- which is how two surfaces came to hold a single
#: sentence that covered all three.
COMPACT_ARM_HARNESS_MANAGED = "harness_managed"
COMPACT_ARM_RECYCLED = "recycled"
COMPACT_ARM_UNCLASSIFIED = "unclassified"


def compact_refusal_arm(backend: str) -> str:
    """Which of the three refusals *backend* is owed.

    The ONE place the choice is made, and the ONLY reader of the two memberships it
    reads. Every surface asks this and maps the answer to its own words; none of
    them touches a membership, because a surface that derives the choice for itself
    is a surface that can disagree with the others -- and can silently miss an arm
    added later.

    - :data:`COMPACT_ARM_HARNESS_MANAGED` -- the harness summarizes unasked and
      reports it, so nothing is lost by declining.
    - :data:`COMPACT_ARM_RECYCLED` -- Crew restarts the session when the context
      fills, which keeps it usable and loses what the agent remembered.
    - :data:`COMPACT_ARM_UNCLASSIFIED` -- neither is established, so the surface
      must promise neither.

    Returns the unclassified arm for an unknown id, which is the arm that claims
    nothing: a backend this build cannot name has certainly not been shown to
    manage its own context, and has certainly not been granted a recycle.
    """
    if backend in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION:
        return COMPACT_ARM_HARNESS_MANAGED
    if backend in ACP_BACKENDS_CONTEXT_RECYCLE:
        return COMPACT_ARM_RECYCLED
    return COMPACT_ARM_UNCLASSIFIED


def compact_refusal_plain_text(backend: str) -> str:
    """The three refusals in plain text, for surfaces that carry no markdown.

    WhatsApp and iMessage differ from each other in exactly one way here -- a
    leading glyph -- and from :func:`compact_unsupported_reply` in exactly one
    other: no backticks and no backend id, because neither surface renders code
    spans and neither user chose the backend by name. That is not enough
    difference to justify three copies of the same three sentences, which is what
    holding them per surface produced.

    A surface whose wording genuinely differs keeps its own strings. What must not
    come back is a second surface writing these sentences out again.
    """
    arm = compact_refusal_arm(backend)
    if arm == COMPACT_ARM_HARNESS_MANAGED:
        return (
            "This backend manages compaction automatically; it summarizes the "
            "conversation on its own as context fills, so manual /compact isn't "
            "needed (and isn't supported) here."
        )
    if arm == COMPACT_ARM_RECYCLED:
        return (
            "This backend has no way to compact a conversation; there is no /compact to "
            "run, and it summarizes nothing on its own. BECAUSE of that, Kiro Crew starts "
            "a fresh session for you when the context fills up: there is nothing else "
            "that can keep it from overflowing. The chat keeps working and the agent "
            "stops remembering the earlier turns. Send /new to start fresh on your own "
            "terms before that happens."
        )
    return (
        "Manual /compact isn't available on this backend, and Kiro Crew can't compact "
        "it for you either. Send /new to start a new chat before the context fills up."
    )


def compact_unsupported_reply(backend: str) -> str:
    """Informational reply for a manual ``/compact`` on an unsupported *backend*.

    THREE sentences, not one, because "Crew cannot hand this backend
    ``/compact``" covers three quite different situations and no single sentence
    is true of all of them.  Each arm is a positive membership, so a backend
    nobody has classified cannot fall into a claim by accident.

    A member of ``ACP_BACKENDS_HARNESS_MANAGED_COMPACTION`` gets the dashboard's
    wording: it summarizes on its own as context fills (the same relationship the
    ``cc_managed`` decline encodes), so the refusal is information and nothing is
    lost.

    A member of ``ACP_BACKENDS_CONTEXT_RECYCLE`` gets the second, which names both
    the outcome AND its cause: there is no compaction anywhere for this harness, and
    Crew restarts the session BECAUSE of that, at the context threshold, keeping the
    session usable and losing the agent's memory of the conversation.  The causal
    link is stated rather than left adjacent, because a user told only "no
    compaction" and "a fresh session starts" has to guess whether the restart is a
    consequence or an unrelated policy -- and the answer changes whether they read
    it as Crew coping or Crew interfering.  Saying "manages compaction
    automatically" here would be the one thing this reply must not do: promise a
    summary that never happens.

    A backend in neither set gets the third, and it promises NOTHING, because
    nothing has been established about it.  That arm is what lets an unclassified
    harness be answered honestly instead of guessed at: it does not claim the
    harness summarizes, and it does not claim Crew will step in, because neither
    is known.
    """
    arm = compact_refusal_arm(backend)
    if arm == COMPACT_ARM_HARNESS_MANAGED:
        return (
            f"Note: The `{backend}` backend manages compaction automatically — it "
            "summarizes the conversation on its own as context fills, so manual "
            "`/compact` isn't needed (and isn't supported) here."
        )
    if arm == COMPACT_ARM_RECYCLED:
        return (
            f"Note: The `{backend}` backend has no way to compact a conversation — "
            "there is no `/compact` to run, and it summarizes nothing on its own. "
            "BECAUSE of that, Kiro Crew starts a fresh session for you when the context "
            "fills up: there is nothing else that can keep it from overflowing. The chat "
            "keeps working and the agent stops remembering the earlier turns. Use `/new` "
            "to start fresh on your own terms before that happens."
        )
    return (
        f"Note: Manual `/compact` isn't available on the `{backend}` backend, and "
        "Kiro Crew can't compact it for you either. Start a new chat with `/new` before "
        "the context fills up."
    )


def recycle_backend(provider: Any) -> str | None:
    """Backend id when Crew will RECYCLE *provider*'s session at the threshold.

    The one population the soft-threshold nudge must not stay silent for: a
    backend in ``ACP_BACKENDS_CONTEXT_RECYCLE`` cannot take ``/compact``, so the
    ordinary nudge is wrong for it -- but its session IS about to be restarted,
    so silence is wrong too. A harness-managed backend answers ``None`` here and
    keeps its suppression: its context shrinks on its own and nothing is lost.
    """
    backend = compact_unsupported_backend(provider)
    if backend is None or compact_refusal_arm(backend) != COMPACT_ARM_RECYCLED:
        return None
    return backend


def recycle_warning_due(sessions: Any, session_key: str, pct: float) -> bool:
    """Is *pct* in the band where a recycle is near but has not fired yet?

    The band is ``[threshold - CONTEXT_WARN_MARGIN_PCT, threshold)``, where the
    threshold is the session's live ``session.autocompact_pct`` -- the reading the
    recycle fires at. NOT the channel's ``soft_threshold_pct``: that defaults to
    80 while the recycle defaults to 70, so a warning keyed to it would arrive
    after the restart it warns about. At or past the threshold the recycle is
    already under way and the post-restart notice speaks instead; promising
    "soon" then would be false.
    """
    try:
        threshold = float(sessions.effective_autocompact_pct(session_key))
    except Exception:  # noqa: BLE001 -- a context notice must never fail a turn
        logger.debug("recycle warning: threshold unreadable for %s", session_key, exc_info=True)
        return False
    return threshold - CONTEXT_WARN_MARGIN_PCT <= pct < threshold


def recycle_warning_should_send(
    sessions: Any, conv: Any, conv_key: Any, session_key: str, pct: float, *, may_speak: bool = True
) -> bool:
    """Decide the recycle warning for one turn, latch included; send iff ``True``.

    The one copy of the band-and-latch rule every surface follows: inside the band
    the warning goes out once per conversation (*conv*'s awaiting flag), and outside
    it the flag is cleared so the next fill after a restart warns again. A surface
    that may not speak this turn (*may_speak* false) keeps its one warning unspent.
    """
    if not recycle_warning_due(sessions, session_key, pct):
        conv.clear_awaiting(conv_key)
        return False
    if not may_speak or conv.is_awaiting(conv_key):
        return False
    conv.set_awaiting(conv_key)
    return True


def context_recycle_warning(new_command: str = "/new") -> str:
    """The advance warning for a recycle backend, in English.

    The same facts the recycle arm of :func:`compact_unsupported_reply` states --
    no compaction, a fresh session when the context fills, the agent forgets --
    said BEFORE it happens, with the one action that helps. *new_command* is the
    surface's own spelling (``!new`` on Discord, a code span where the surface
    renders one).
    """
    return (
        "⚠️ This conversation's context is getting long. This backend can't compact "
        "it, so Kiro Crew will start a fresh session when the context fills up: the "
        "chat keeps working, but the agent stops remembering the earlier turns. "
        f"Send {new_command} to start fresh on your own terms first."
    )


def context_recycle_warning_zh() -> str:
    """:func:`context_recycle_warning` for the three Chinese surfaces, said once."""
    return (
        "⚠️ 对话上下文已较长。当前后端无法压缩上下文，上下文快满时 Kiro Crew 会替你开一个新会话："
        "对话可以继续，但助手不再记得之前的内容。你也可以先发 /new 自己开新会话。"
    )


def compact_unsupported_reply_zh(backend: str) -> str:
    """The same three refusals as :func:`compact_unsupported_reply`, in Chinese.

    Three surfaces speak Chinese to their users -- feishu, WeCom and WeChat --
    and all three said these sentences the same way, character for character.
    Held per surface they are three copies of one wording, which is three places
    to edit and three places to drift; held here they are the wording, once,
    chosen by the same memberships the English reply reads.

    A surface whose wording genuinely differs keeps its own string instead of
    calling this. What must not come back is a second surface copying this text
    verbatim into itself.
    """
    arm = compact_refusal_arm(backend)
    if arm == COMPACT_ARM_HARNESS_MANAGED:
        return "ℹ️ 当前后端会自动压缩上下文，无需手动 /compact。"
    if arm == COMPACT_ARM_RECYCLED:
        return (
            "ℹ️ 当前后端没有压缩上下文的办法：既没有 /compact 可用，"
            "也不会自动摘要。正因为如此，上下文快满时 Kiro Crew 会替你开一个新会话："
            "除此之外，没有别的办法阻止上下文溢出。对话可以继续，"
            "但助手不再记得之前的内容。你也可以在那之前发 /new 自己开新会话。"
        )
    return (
        "ℹ️ 当前后端不支持手动 /compact，Kiro Crew 也无法替它压缩上下文。"
        "上下文快满之前，请发 /new 开始新会话。"
    )


#: The manual ``/compact`` receipt for a compaction that timed out, on the three
#: Chinese-language surfaces. ``wait_for_compaction()`` reports a timeout as a
#: returned ``{"type": "timeout"}`` rather than an exception, so it is a receipt
#: of its own; held here, once, for the same reason as
#: :func:`compact_unsupported_reply_zh`.
COMPACT_TIMED_OUT_REPLY_ZH = "⚠️ 压缩超时。"


#: The manual ``/compact`` refusal for a session the Kiro account check flagged
#: (``SessionManager.is_retiring``). ``try_acquire`` refuses it while it stays
#: registered, so it would otherwise read as busy, yet waiting would not help even
#: when a reply is still finishing on it: the next message's claim retires it and
#: starts a new conversation on the current account. Plain text, so every surface
#: can send it, with or without a glyph.
COMPACT_ACCOUNT_CHANGED_TEXT = (
    "The Kiro account changed, so this conversation restarts with your next message. "
    "There is nothing to compact until then."
)
#: :data:`COMPACT_ACCOUNT_CHANGED_TEXT` for the three Chinese-language surfaces.
COMPACT_ACCOUNT_CHANGED_REPLY_ZH = (
    "ℹ️ Kiro 账号已变更，这段对话会在你发下一条消息时重新开始，在此之前没有可压缩的内容。"
)

_EMPTY_TURN_RESEND_ZH = "请重新发送你的消息以继续。"
_EMPTY_TURN_CONTINUE_ZH = "发一条消息即可从中断处继续，已完成的步骤不会重新运行。"
#: The empty-turn notices the channel driver can post, for the three
#: Chinese-language surfaces, keyed by the English sentence it states.
_EMPTY_TURN_NOTICES_ZH: dict[str, str] = {
    EMPTY_TURN_NOTICE: f"ℹ 模型这一轮没有返回任何内容。{_EMPTY_TURN_RESEND_ZH}",
    EMPTY_TURN_NOTICE_AFTER_WORK: f"ℹ 这一轮没有给出最后的回复就结束了。{_EMPTY_TURN_CONTINUE_ZH}",
    EMPTY_TURN_NOTICE_REFUSAL: "⚠ 模型拒绝了这个请求，没有回复。请换个说法再试。",
    EMPTY_TURN_NOTICE_UNCLOSED: f"⚠ 这一轮没有回复就结束了。{_EMPTY_TURN_RESEND_ZH}",
    EMPTY_TURN_NOTICE_UNCLOSED_AFTER_WORK: (
        f"⚠ 这一轮没有给出最后的回复就结束了。{_EMPTY_TURN_CONTINUE_ZH}"
    ),
}
#: The two ``error:``-family templates, each with its ``{reason}`` slot.
_EMPTY_TURN_ERROR_NOTICES_ZH: dict[str, str] = {
    EMPTY_TURN_NOTICE_ERROR: f"⚠ 这一轮在给出回复前因出错而结束（{{reason}}）。{_EMPTY_TURN_RESEND_ZH}",
    EMPTY_TURN_NOTICE_ERROR_AFTER_WORK: (
        f"⚠ 这一轮在给出最后的回复前因出错而结束（{{reason}}）。{_EMPTY_TURN_CONTINUE_ZH}"
    ),
}
#: The driver's fixed ``{reason}`` labels, keyed by their English words. A label
#: missing here reads as the generic one.
_EMPTY_TURN_ERROR_LABELS_ZH: dict[str, str] = {
    "tool stall": "工具卡住",
    "compaction failed": "压缩失败",
    "backend error": "后端错误",
}


def empty_turn_notice_zh(notice: str) -> str:
    """The driver's empty-turn *notice* for the three Chinese-language surfaces.

    The driver states the verdict once, in English, and the dispatcher records
    that sentence; only the bubble on these surfaces reads it in Chinese. ``""``
    stays ``""``, and a sentence with no Chinese copy is returned unchanged
    rather than dropped.
    """
    if notice in _EMPTY_TURN_NOTICES_ZH:
        return _EMPTY_TURN_NOTICES_ZH[notice]
    for template, template_zh in _EMPTY_TURN_ERROR_NOTICES_ZH.items():
        head, tail = template.split("{reason}")
        if notice.startswith(head) and notice.endswith(tail):
            label = notice[len(head) : len(notice) - len(tail)]
            generic = _EMPTY_TURN_ERROR_LABELS_ZH["backend error"]
            return template_zh.format(reason=_EMPTY_TURN_ERROR_LABELS_ZH.get(label, generic))
    return notice


#: How much of a cron job's message body a list row shows.
_CRON_MESSAGE_PREVIEW_CHARS = 50
#: How much of a subagent's task a list row shows.
_SPAWN_TASK_PREVIEW_CHARS = 60
#: How much of the spawned task the confirmation echoes back.
_SPAWN_ECHO_CHARS = 100
#: The backtick run that opens or closes a code fence.
_FENCE_RUN = re.compile(r"`{3,}")

#: The retryable answer for a store another writer currently holds. One string,
#: because a caller that sees a different wording per verb cannot tell "retry
#: this" from "this failed".
_CRON_BUSY = "⏳ Cron store busy — try again in a moment."


def _cron_unreadable(exc: CronStoreUnreadable) -> str:
    """The NON-retryable answer for a store whose last read failed.

    A helper rather than a sibling constant of :data:`_CRON_BUSY` for one
    reason: busy is one fixed sentence, but this message names the unreadable
    path and the remediation, both of which the exception already carries — so
    a constant could not hold them and restating them here would let the two
    copies drift. The "one wording per store fault, not per verb" rule
    _CRON_BUSY documents still applies, which is why the formatting lives in a
    single place instead of at each call site.

    Distinct from busy on purpose: a client that retries a contended store must
    NOT retry this one, because an unreadable file does not heal on its own.
    """
    return f"⚠️ {exc}"


def _redact(text: str) -> str:
    """Both redaction passes, over text that may be ``None``.

    Cron job names/messages and subagent tasks are free-form text a user OR the
    LLM wrote, and every caller posts the result to an external surface AND
    persists it, so the scan runs before the string leaves this module.
    """
    return redact(text or "")


def _preview(text: str, limit: int) -> str:
    """*text* as the one-line preview a list row or a ``/spawn`` echo quotes.

    The text is redacted whole, then each fence becomes a space: on one line a fence
    has no line of its own to close on, so Telegram pairs it with a fence on a later
    row and draws every row between them as one code block. :func:`short` then puts
    the rest on one line, since a line break would end the row early. It is given
    room for its ``…``, so a cut text keeps its first *limit* characters and a text
    that fits that room shows whole.
    """
    return short(_FENCE_RUN.sub(" ", _redact(text)), limit + 1)


# ── spawn / bg ─────────────────────────────────────────────────────────────


async def spawn_command_reply(
    text: str, manager: "SubagentManager | Any", session_key: str = ""
) -> str | None:
    """Handle ``spawn <task>`` / ``bg <task>`` / ``spawn list`` / ``spawn status``.

    Reads ``manager.running`` (an iterable of records with ``id``/``started``/
    ``task``), ``manager.max_concurrent`` and ``manager.spawn_async(task,
    parent_session_key=)``.

    Async for the same reason :func:`cron_command_reply` is: every caller is a
    channel handler on the gateway loop, and the accept a spawn performs is a
    ``BEGIN IMMEDIATE`` on the task store -- see :func:`_spawn_off_loop`.
    """
    stripped = text.strip()
    low = stripped.lower()
    for prefix in ("spawn ", "bg "):
        if low.startswith(prefix):
            return await spawn_task_reply(stripped[len(prefix) :].strip(), manager, session_key)
    return None


#: Arguments whose reply enumerates HOST state rather than this conversation's.
#: ``spawn list``/``status`` render ``manager.running`` -- every subagent on the box
#: with its task text -- and ``task status`` reports the one global runner. Neither
#: filters on ``session_key``; that parameter only addresses a spawn's notices.
_HOST_WIDE_ARGS = frozenset({"list", "status"})


def normalize_task_arg(arg: str) -> str:
    """Absorb ``/task``'s optional leading ``run``, once, in one place.

    The keyword grammar spells the verb ``task run``, but a channel whose command IS
    ``/task`` receives ``run <spec>`` as its argument, so :func:`task_arg_reply` has
    to strip a leading ``run`` before dispatching. Anything that has to reason about
    which subcommand an argument names must strip it the SAME way or it is reasoning
    about a different string: ``run status`` reaches the ``status`` branch, and a
    scope check that did not normalize read it as a task named "status".
    """
    arg = arg.strip()
    low = arg.lower()
    if low == "run" or low.startswith("run "):
        return arg[len("run") :].strip()
    return arg


def lists_host_state(command: str, arg: str) -> bool:
    """Whether this command+argument makes the reply a HOST-wide listing.

    A channel whose reply can reach an audience wider than the caller asks this
    before answering: the same command is conversation-scoped with one argument and
    host-scoped with another, and that distinction is not visible from the command
    name. It lives here because the functions that BUILD those replies are here, so
    a channel cannot get it wrong by reading one subcommand and generalizing --
    which is exactly how ``/spawn list`` came to be treated as conversation-scoped
    because ``/spawn <task>`` is.

    *command* is taken rather than left to the caller precisely because the
    normalization differs per command: ``task`` absorbs a leading ``run``, so
    ``/task run status`` IS ``status``, and a predicate that only saw the argument
    would answer no for it. Passing the command keeps that where the normalization
    is instead of asking every channel to remember which of its commands needs it.

    Deliberately NOT every host-touching argument: ``task cancel`` acts on the
    global runner but its reply names nothing, and refusing it would stop a forum
    operator from halting a run they can see.
    """
    if command == "task":
        arg = normalize_task_arg(arg)
    return arg.strip().lower() in _HOST_WIDE_ARGS


async def _spawn_off_loop(manager: "SubagentManager | Any", task: str, session_key: str) -> Any:
    """Start *task* without a task-store write on the gateway's event loop.

    ``SubagentManager.spawn_async`` writes the durable row on the store's writer
    thread and only then starts the run (write-before-ack, off-loop); the
    synchronous ``spawn`` takes ``BEGIN IMMEDIATE`` on the calling thread, which
    for a channel handler is the loop every session's turn shares. A manager
    without that entry -- a test double -- is spawned synchronously, which is the
    pre-queue behaviour those doubles model. Same shape as
    ``dashboard.handlers.messaging._spawn_on_loop`` and ``apps.spawn_sdk``.
    """
    import inspect

    from kiro_crew.context import store_of_session
    from kiro_crew.history import ConversationLog

    kwargs: dict[str, Any] = {"parent_session_key": session_key}
    if session_key:
        store = await asyncio.to_thread(lambda: store_of_session(ConversationLog(), session_key))
        if store:
            kwargs["memory_store"] = store
    spawn_async = getattr(manager, "spawn_async", None)
    if inspect.iscoroutinefunction(spawn_async):
        return await spawn_async(task, **kwargs)
    return manager.spawn(task, **kwargs)


async def spawn_task_reply(
    task: str, manager: "SubagentManager | Any", session_key: str = ""
) -> str | None:
    """Handle an ALREADY-PARSED spawn argument (``list``/``status``/a task).

    Public because a channel whose command grammar carries its own prefix (a
    Telegram ``/spawn <task>``, a Discord ``!spawn <task>``) has the argument in
    hand and must not have to re-synthesize ``"spawn " + arg`` just to have it
    stripped off again.

    Async for the reason :func:`_spawn_off_loop` gives.
    """
    if not task:
        return None
    if task.lower() in ("list", "status"):
        running = list(manager.running)
        if not running:
            return "No subagents running."
        now = time.time()
        lines = ["*Running subagents:*"]
        for agent in running:
            elapsed = int(now - agent.started)
            lines.append(
                f"🔹 `{agent.id}` | {elapsed}s | {_preview(agent.task, _SPAWN_TASK_PREVIEW_CHARS)}"
            )
        return "\n".join(lines)
    from kiro_crew.memory_stores import UnknownMemoryStore

    try:
        info = await _spawn_off_loop(manager, task, session_key)
    except UnknownMemoryStore as exc:
        return f"⚠️ {_redact(str(exc))}"
    if not info:
        return f"⚠️ Subagent capacity reached ({manager.max_concurrent}). Try again later."
    # A refusal comes back as a terminal record, not as None: it never ran, and
    # a non-batch refusal is announced nowhere else, so this reply is the only
    # place the user learns why.
    refusal = str(getattr(info, "error", "") or "")
    if getattr(info, "done", False) is True and refusal:
        # A refusal's own leading verdict ("spawn refused: ", "never started: ")
        # would stack a second clause on "was not started: ".
        reason = refusal.removeprefix("spawn refused: ").removeprefix("never started: ")
        return f"⚠️ Subagent `{info.id}` was not started: {_redact(reason)}"
    if stopped_before_start(info):
        return f"⚠️ Subagent `{info.id}` was stopped before it started; nothing ran."
    # A row the gate DEFERRED (memory floor, critical posture, paused cap) is
    # accepted under its id but not running, and may not run for a long time;
    # say so with the gate's own sentence instead of announcing a start. The
    # kinds come from the leaf module, never from ``kiro_crew.subagent`` (see
    # the module docstring: that import would reintroduce the slack edge).
    queued_reason = str(getattr(info, "queued_reason", "") or "")
    if queued_reason in DEFERRED_QUEUED_REASONS:
        detail = _redact(str(getattr(info, "queued_reason_detail", "") or queued_reason))
        return (
            f"⏳ Queued subagent `{info.id}` — not started yet: {detail}\n"
            f"_{_preview(task, _SPAWN_ECHO_CHARS)}_"
        )
    return f"🚀 Spawned subagent `{info.id}`\n_{_preview(task, _SPAWN_ECHO_CHARS)}_"


# ── cron ───────────────────────────────────────────────────────────────────


def _relative(delta: float) -> str:
    """A cron job's next run as a coarse relative duration."""
    if delta >= 86400:
        return f"in {int(delta // 86400)}d {int((delta % 86400) // 3600)}h"
    if delta >= 3600:
        return f"in {int(delta // 3600)}h {int((delta % 3600) // 60)}m"
    if delta > 0:
        minutes = int(delta // 60)
        return f"in {minutes}m" if minutes >= 1 else "in <1m"
    return "now"


def _cron_list(cron_service: "CronService | Any", running: dict[str, float]) -> str:
    jobs = cron_service.list_jobs(include_disabled=True)
    # A corrupt store lists as empty: name it, as cron_remove_all_reply does.
    probe = getattr(cron_service, "raise_if_store_unreadable", None)
    if callable(probe):
        try:
            probe()
        except CronStoreUnreadable as exc:
            return _cron_unreadable(exc)
    if not jobs:
        return "No cron jobs scheduled."
    now = time.time()
    tz_name, _ = get_local_tz()
    lines = ["*Your cron jobs:*"]
    for job in jobs:
        # A cron that matches no calendar date (`0 0 31 2 *`) saves as given and
        # never runs: ⚠ in place of ✅, as `kirocrew cron list` shows it.
        dateless = job.enabled and never_fires(job.schedule)
        if not job.enabled:
            status = "⏸️"
        elif dateless:
            status = "⚠"
        else:
            status = "✅"
        schedule = _redact(format_schedule(job.schedule, tz_name=job_zone_name(job) or tz_name))
        last = ""
        if job.last_status == "ok":
            last = " ✓"
        elif held_for_usage_limit(job.last_status, getattr(job, "last_error_kind", "")):
            last = " ⏳"
        elif job.last_status == "error":
            last = " ❌"
        started = running.get(job.id)
        if started:
            last += f" {running_note(started)}"
        if dateless:
            # Not compute_next_run_ts: it would repeat the failed date search
            # and log the no-next-run line a second time.
            next_part = " | never runs: cron matches no calendar date"
        else:
            nxt = compute_next_run_ts(job, now=now)
            next_part = f" | ⏭ {_relative(nxt - now)}" if nxt is not None else ""
        message = _preview(job.message, _CRON_MESSAGE_PREVIEW_CHARS)
        lines.append(f"{status} `{job.id}` | `{schedule}` | {message}{last}{next_part}")
    return "\n".join(lines)


async def cron_remove_all_reply(
    cron_service: "CronService | Any", *, source: str = "", caller: str = ""
) -> str:
    """Remove every cron job (enabled or not) and summarize what went.

    Public for the same reason as :func:`spawn_task_reply`: a channel that
    parsed ``remove all`` itself should not have to rebuild the sentence.

    *source* is the channel name and *caller* the person who typed it. Both are
    forwarded to the service so the persisted mutation and its audit cannot drift.
    """
    jobs = cron_service.list_jobs(include_disabled=True)
    # Refuse an unreadable store BEFORE the "nothing to do" answer below.
    # `list_jobs` degrades a corrupt store to an EMPTY list without raising, so
    # without this the reply for a corrupt store is byte-identical to the reply
    # for an honestly empty one -- and the `except CronStoreUnreadable` on the
    # removal never runs, because with no jobs no removal is attempted. That is
    # the quiet-versus-broken conflation, reached by omission rather than by a
    # wrong branch. `getattr` because `cron_service` is duck-typed and a fake
    # need not carry the probe. The freshness this inherits is the reply's own:
    # `list_jobs` is cache-only, so the latch is as current as the last sync.
    probe = getattr(cron_service, "raise_if_store_unreadable", None)
    if callable(probe):
        try:
            probe()
        except CronStoreUnreadable as exc:
            return _cron_unreadable(exc)
    if not jobs:
        return "No cron jobs to remove."
    # One batch lock/reload/save, offloaded by the service itself, so a chat
    # gateway's loop is never parked on the store lock.
    try:
        removed, _ = await cron_service.remove_jobs(
            [job.id for job in jobs],
            actor=caller or source or "system",
            source=source or "messaging",
        )
    except CronStoreBusy:
        return _CRON_BUSY
    except CronStoreUnreadable as exc:
        return _cron_unreadable(exc)
    await end_removed_runs(cron_service, removed)
    # The listing above is cache-only; ``removed`` is what the store re-read
    # and actually deleted, so only those jobs are reported.
    gone = set(removed)
    # ``job.name`` is free-form user/LLM text reaching a chat reply and the
    # persisted conversation log; ``job.id`` is a generated UUID and is left as-is.
    lines = [f"- `{job.id}` — {_redact(job.name)}" for job in jobs if job.id in gone]
    if not lines:
        return "No cron jobs to remove."
    return f"✅ Removed {len(lines)} cron job(s):\n" + "\n".join(lines)


async def cron_command_reply(
    text: str, cron_service: "CronService | Any", *, source: str = "", caller: str = ""
) -> str | None:
    """Handle ``cron list`` / ``cron remove <id>|all`` / ``cron pause|resume <id>``.

    Async because the mutators run through the store's event-loop-safe
    ``*_async`` variants; a contended store answers "busy, retry" rather than
    parking the caller's loop on the lock.

    *source* and *caller* name the channel and person for removal attribution;
    both are keyword-only with empty defaults so existing positional calls work.
    """
    parts = text.strip().lower().split()
    if len(parts) < 2 or parts[0] != "cron":
        return None
    action = parts[1]
    if action == "list":
        # The run markers are files on disk: read them off the gateway loop.
        running = await asyncio.to_thread(running_since_by_job, data_home())
        return _cron_list(cron_service, running)
    if len(parts) < 3:
        return None
    job_id = parts[2]
    if action == "remove":
        if job_id == "all":
            return await cron_remove_all_reply(cron_service, source=source, caller=caller)
        try:
            removed = await cron_service.remove_job_async(
                job_id,
                actor=caller or source or "system",
                source=source or "messaging",
            )
        except CronStoreBusy:
            # A contended store means the delete never happened, so there is no
            # mutation to audit -- matching the dashboard's single-delete busy path.
            return _CRON_BUSY
        except CronStoreUnreadable as exc:
            # Same "nothing happened, so nothing to audit" reasoning, minus the
            # retry: the store will not become readable by itself.
            return _cron_unreadable(exc)
        if removed:
            await end_removed_runs(cron_service, [job_id])
        return f"✅ Removed cron job `{job_id}`" if removed else f"❌ Job `{job_id}` not found"
    if action in ("pause", "resume"):
        enabled = action == "resume"
        from kiro_crew.cron import CronTurnOnRefused

        try:
            changed = await cron_service.enable_job_async(job_id, enabled=enabled)
        except CronTurnOnRefused as exc:
            return f"❌ {exc}"
        except CronStoreBusy:
            return _CRON_BUSY
        except CronStoreUnreadable as exc:
            return _cron_unreadable(exc)
        if not changed:
            return f"❌ Job `{job_id}` not found"
        return f"▶️ Resumed cron job `{job_id}`" if enabled else f"⏸️ Paused cron job `{job_id}`"
    return None


# ── task run ───────────────────────────────────────────────────────────────


async def task_command_reply(
    text: str, runner: "TaskRunner | Any", *, session_key: str = ""
) -> str | None:
    """Handle the KEYWORD grammar: ``task run <spec>`` / ``status`` / ``cancel``.

    ``project run <spec>`` is accepted as an alias for ``task run <spec>``.

    ``session_key`` is keyword-only, defaults to empty, and is forwarded
    verbatim to :func:`task_arg_reply` — see there for what the runner does with
    it. It exists on this entry point too because the two grammars reach the same
    runner: without it a ``task run <spec>`` typed as a keyword escalates its
    approval notices only to the owner DM, while the same run started from a
    ``/task`` command reaches the conversation the operator is watching.
    """
    stripped = text.strip()
    low = stripped.lower()
    if low.startswith("project run "):
        stripped = "task run " + stripped[len("project run ") :]
        low = stripped.lower()
    if not low.startswith("task run "):
        return None
    return await task_arg_reply(stripped[len("task run ") :], runner, session_key=session_key)


async def task_arg_reply(
    arg: str, runner: "TaskRunner | Any", *, session_key: str = ""
) -> str | None:
    """Handle an ALREADY-PARSED task argument: a spec path, ``status``, ``cancel``.

    Public for the same reason as :func:`spawn_task_reply`, and load-bearing here
    in a way it is not there: the keyword grammar spells the verb ``task run``,
    but a channel whose command IS ``/task`` receives ``run <spec>`` as its
    argument. Re-composing ``"task run " + arg`` then yields ``task run run
    <spec>`` and the runner is handed a spec file literally named ``run <spec>``,
    which cannot exist — so a leading ``run`` is absorbed HERE, once, rather than
    at each channel's call site.

    ``session_key`` is keyword-only and defaults to empty, so
    ``task_arg_reply(arg, runner)`` is a complete call. It names the conversation
    the command arrived in and is forwarded to the runner, which hands it to its
    notify sink; that is what lets an approval notice go back to the channel the
    operator is watching rather than only to the Slack owner DM. Empty, it is not
    passed to ``start_background`` at all; the comment at that call says why.

    Reads ``runner.running``, ``runner.status()``, ``runner.cancel()`` and
    ``runner.start_background(path, source=, session_key=)``.
    """
    # Through the shared normalizer, so the string this dispatches on is exactly the
    # string `lists_host_state` classified. Two copies of the strip is how
    # `/task run status` came to be dispatched as `status` and scope-checked as a
    # task named "run status".
    arg = normalize_task_arg(arg)
    if not arg:
        return None

    if arg.lower() == "status":
        status = runner.status()
        if not status.get("running"):
            return "No task running."
        # Progress is per-run: ``status()`` puts only ``running``/``agent``/
        # ``runs`` at the top level, so prefer the live run when several are tracked.
        runs = status.get("runs") or []
        run = next((r for r in runs if r.get("running")), runs[0] if runs else {})
        return (
            "*Task Runner*\n"
            f"Status: {run.get('status', 'idle')}\n"
            f"Steps: {run.get('completed', 0)}/{run.get('tasks', 0)}\n"
            f"Current: step {run.get('current_task', 0)}"
        )

    if arg.lower() == "cancel":
        if not runner.running:
            return "No task running."
        runner.cancel()
        return "🛑 Task cancelled."

    # Same switch as POST /api/taskrunner: turned off means no new runs.
    if (refusal := await asyncio.to_thread(task_runner_off)) is not None:
        return f"❌ {refusal}"
    if runner.running:
        return "⚠️ Task runner is already running. Use `task run cancel` first."
    # The spec is READ and its contents reach the model, so an arbitrary path is
    # an exfiltration primitive: `task run ~/.ssh/id_rsa` would hand a private key
    # to a third-party LLM. Gate it on the shared ``validate_file_path``, which
    # applies the Windows UNC trusted-root check BEFORE resolving (realpath on a
    # UNC path is itself the outbound SMB probe), canonicalizes through every
    # symlink, and refuses a resolved target under a sensitive root -- so a
    # workspace symlink into ~/.ssh is refused through the link. Hand-rolling a
    # prefix test here would miss both the symlink and the UNC case.
    #
    # The CANONICAL path is what gets used from here on, not the raw argument:
    # validating one string and then acting on another is how a guard ends up
    # ornamental.
    #
    # Off-loop: realpath and stat on a user-supplied path can block on a stalled
    # network mount, and this runs on the gateway's single event loop.
    from kiro_crew.hooks import validate_file_path

    canonical = await asyncio.to_thread(validate_file_path, arg)
    if canonical is None:
        # Deliberately does not echo the path or say WHY. A refusal that
        # distinguishes "sensitive" from "malformed" is an oracle for probing
        # which roots exist on the host.
        return "❌ That path cannot be used as a task spec."
    spec_path = Path(canonical)
    if not await asyncio.to_thread(spec_path.exists):
        return f"❌ Spec file not found: `{_redact(str(spec_path))}`"
    try:
        # Widen the call only when there IS a conversation to carry. ``runner``
        # is duck-typed (this module must not import ``TaskRunner`` at runtime),
        # so passing ``session_key=`` unconditionally would break every narrower
        # stand-in that accepts only ``(path, source=)`` — and it would do so on
        # the start path, turning a working command into "Failed to start".
        if session_key:
            await runner.start_background(spec_path, source="chat", session_key=session_key)
        else:
            await runner.start_background(spec_path, source="chat")
    except Exception as exc:
        logger.warning("task run: start_background failed", exc_info=True)
        return f"❌ Failed to start: {_redact(str(exc))}"
    return (
        f"🚀 Task started: `{_redact(spec_path.name)}`\n" "Use `task run status` to check progress."
    )
