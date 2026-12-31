"""The Slack session queue around a running turn: queue tags, ``!stop`` holds and the drain.

A message for a busy session key waits in that session's queue, tagged with its channel
and sender (``_queue_tags``, ``_entry_owner``) so that a ``!stop`` drops only its own
sender's entries. While overlapping stops -- ``!stop`` and the Stop buttons, which join
through ``slack_stop_in_flight`` -- are in flight, ``_stops_in_flight`` holds one
``_StopHold`` per key and ``_key_busy`` reads the key as busy; ``_settle_stop_hold`` puts
back what they detached once the last one settles. ``_drain_slack_queue`` then starts the
next entry through ``_dispatch_queued``, which resolves the approval mode
(``_resolve_approval_mode``) and dispatches the turn. ``_spawn_tracked`` keeps a strong
reference to fire-and-forget work, for the slash commands as well.

Split out of ``kiro_crew.slack.events``, which stays the import path and the patch
target: every name here is reached as ``kiro_crew.slack.events.<name>``, and a patch
through that facade reaches this module (``kiro_crew._facade_mirror``). Nothing here
imports the facade. New queue and stop-hold work goes here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import weakref
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Coroutine

from kiro_crew.config.loader import ACTIVATION_REVIEW, KiroCrewConfig
from kiro_crew.messaging.link import canonical_key, legacy_key
from kiro_crew.messaging.queue_drain import entries_queued_by, owner_token, tag_entry
from kiro_crew.sel import sel
from kiro_crew.session import unlink_queued_temp_paths
from kiro_crew.session_lifecycle import hand_queue_to_successor
from kiro_crew.slack.code_channels.binding import no_reactions as code_channel_no_reactions
from kiro_crew.slack.handler import (
    APPROVAL_AUTO,
    APPROVAL_INTERACTIVE,
    handle_message,
    is_shared_listed,
    is_yolo_mode,
    slack_cfg,
)
from kiro_crew.slack.linked_thread_images import set_inbound_files as set_linked_thread_files
from kiro_crew.slack.shared_access import prime_shared_user
from kiro_crew.slack.transport_dispatch import handle_message_transport
from kiro_crew.start_priority import person_priority

if TYPE_CHECKING:
    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger("kiro_crew.slack.events")


#: This channel's name in the shared queue-drain contract (``messaging/queue_drain.py``).
#: ONE constant, used both to tag the entries this module produces and to register its
#: drain, because a tag that does not match the registration cannot be woken for its own
#: entries.
_CHANNEL = "slack"


def _entry_owner(sender_id: str, channel: str) -> str:
    """The neutral token naming the principal a Slack message came from.

    ``!stop`` compares it to drop one person's queued messages and leave everybody
    else's: every member of a thread shares that thread's session key and queue, so a
    whole-queue clear there discards messages other members are still owed an answer to.

    The place is the channel, not the thread. A thread-scoped session IS one thread, and
    a single-session DM merges every thread of that 1:1 conversation into one key on
    purpose (``flat_dm_session_key``), so the thread root would only split the DM user's
    own entries away from a ``!stop`` typed at channel root. The sender id alone is not
    enough either: two channels can share a thread timestamp, and the channel is the
    WHERE the sibling transports' ``sender_key`` carries beside the WHO.
    """
    return owner_token(_CHANNEL, (sender_id, channel))


def _queue_tags(sender_id: str, channel: str, *, shared: bool = False) -> dict[str, Any]:
    """The channel and owner tags every Slack queue entry carries.

    Attached to the session queue's kwargs and to a pre-session ``_pending_queue``
    entry's kwargs alike, so a ``!stop`` scoped by owner can tell the caller's entries
    from the rest on both. *shared* is the admission decision ``_route_message``
    made for the sender (``slack.shared_access``); an entry it marks is re-checked by
    :func:`_dispatch_queued`, which drops it if their access ended before it ran.
    """
    tags: dict[str, Any] = dict(tag_entry({}, _CHANNEL, _entry_owner(sender_id, channel)))
    if shared:
        tags["shared_sender"] = True
    return tags


class _StopHold:
    """The Slack ``!stop``s in flight on one session key, and what they detached."""

    __slots__ = ("count", "held", "dropping", "dropping_in")

    def __init__(self) -> None:
        self.count = 0
        #: One ``(session entries, pending entries)`` pair per stop, in PRESS order. Each
        #: stop detaches everything queued at its press, so press order is arrival order.
        self.held: list[tuple[list[Any], list[Any]]] = []
        #: The owners whose stop went through, each with the index in ``held`` of the
        #: latest snapshot their stop detached. Only entries detached at or before it
        #: are theirs to drop: a message sent after one's own ``!stop`` is newer
        #: intent, even when another member's overlapping stop detached it.
        self.dropping: dict[str, int] = {}
        #: The same, for a Stop aimed at PART of a key that serves several threads (a
        #: single-session DM, whose dashboard-linked threads share its flat key):
        #: ``(owner, addresses, upto)``, *addresses* reading an entry's kwargs.
        self.dropping_in: list[tuple[str, Callable[[Any], bool], int]] = []


#: Per orchestrator, the stops in flight on each session key. Overlapping stops share
#: one hold, so the queue is put back, and drained, only when the LAST one settles.
_stops_in_flight: weakref.WeakKeyDictionary[Any, dict[str, _StopHold]] = weakref.WeakKeyDictionary()

#: The thread each router task was started for. A single-session DM runs every
#: thread's turn under its one flat key, so a Stop aimed at one dashboard-linked
#: thread reads this to tell whether that key's task is the thread's own.
_router_task_threads: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


#: The Slack user whose message each router task was started for. A turn's tool
#: prompts answer to that person (a shared user may approve, and Trust, their own),
#: so the mid-turn steer reads this before it adds another person's words.
_router_task_openers: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()


def _track_router_task(
    orch: GatewayOrchestrator, session_key: str, task: Any, thread_ts: Any, sender_id: str = ""
) -> None:
    """Register *task* as *session_key*'s router task, noting its thread and its sender."""
    orch._session_tasks[session_key] = task
    if thread_ts:
        _router_task_threads[task] = str(thread_ts)
    if sender_id:
        _router_task_openers[task] = sender_id


def _track_drained_task(
    orch: GatewayOrchestrator, session_key: str, task: Any, kwargs: dict[str, Any] | None
) -> None:
    """:func:`_track_router_task` for a queued entry, read from the kwargs it was queued with."""
    kwargs = kwargs or {}
    _track_router_task(
        orch, session_key, task, kwargs.get("thread_ts"), str(kwargs.get("sender_id") or "")
    )


def router_task_thread(task: Any) -> str | None:
    """The thread a router task was started for, or None when it named none."""
    try:
        return _router_task_threads.get(task)
    except TypeError:  # a test double that cannot be weakly referenced
        return None


def router_task_opener(task: Any) -> str:
    """The Slack user whose message started a router task, or ``""`` when unknown."""
    try:
        return _router_task_openers.get(task, "")
    except TypeError:  # a test double that cannot be weakly referenced
        return ""


def _key_busy(orch: GatewayOrchestrator, session_key: str) -> bool:
    """Whether a turn holds *session_key*, or a ``!stop`` on it has not settled yet.

    What every Slack drain and the busy check read instead of ``_session_tasks``
    alone: a queued message started while a stop is in flight is one that stop's
    ``stop_turn`` would then cancel, losing the dequeued entry.
    """
    return session_key in orch._session_tasks or session_key in _stops_in_flight.get(orch, {})


async def answer_jobs_now(
    orch: GatewayOrchestrator,
    session_key: str,
    text: str,
    channel: str,
    thread_ts: str | None,
    msg_ts: str,
    sender_id: str,
) -> bool:
    """Answer a ``!jobs`` for a busy *session_key* now; True when it was answered or dropped.

    Queued, ``!jobs stop <id>`` would wait for the turn that holds the session, and
    ``!jobs stop all`` would act on the jobs running when it is dequeued. The router and
    sender gate it would meet at dequeue (``_route_bang_command``) run it here, and the
    turn keeps running. One sent with ``!queue``, one with a privacy modifier and one a
    message hook answers (the reply both dequeue paths post before a ``!`` command) queue
    as before, so the dequeue path still applies each; so does one while no Slack client
    is published. Ahead of the hook probe, it meets the ``channels`` policy check both
    dequeue paths make before any command (``channel_inbound_permitted`` and
    ``channel_refusal``, read again here): a refusal drops it, neither run nor queued.
    Before the command runs, the message passes the routed-message admission both
    dequeue paths run (``admit_inbound_callback``), so it counts as a person's input for
    the restart gate. Refused while an update holds admission, it is not run here and
    queues as before: it declares no spool route here, so the dequeue path's own admission
    (with the thread's restored privacy flags and the user's text) decides whether it is
    spooled. A command that raises is logged and not queued again.
    """
    # Imported here: each name this owner binds at module level is served by the
    # ``kiro_crew.slack.events`` facade (``_facade_mirror``).
    from kiro_crew.hooks import HOOK_REPLY
    from kiro_crew.messaging import privacy_mode
    from kiro_crew.messaging.dispatch import admit_inbound_callback
    from kiro_crew.messaging.identity import channel_inbound_permitted
    from kiro_crew.slack.channel_policy import channel_refusal
    from kiro_crew.slack.handler import _is_jobs_command, _message_command_text, _route_bang_command
    from kiro_crew.slack.midturn import inbound_override

    sessions, slack = orch.sessions, orch.slack
    if sessions is None or slack is None or not _is_jobs_command(text):
        return False
    if inbound_override() == "queue" or privacy_mode.strip_tokens(text)[1]:
        return False
    if not (_key_busy(orch, session_key) or sessions.is_busy(session_key)):
        return False
    # The router's intake read the policy before its awaits; a reload since may refuse.
    if not (
        await channel_inbound_permitted("slack") and not channel_refusal(channel, caller=sender_id)
    ):
        logger.info("slack inbound dropped: denied by channels governance policy")
        return True
    hooks = getattr(getattr(orch, "ctx_builder", None), "hooks", None)
    try:
        if hooks is not None and hooks.on_message(text).action == HOOK_REPLY:
            return False
    except Exception:
        logger.debug("slack: message hook probe failed; queueing the !jobs", exc_info=True)
        return False
    if not await admit_inbound_callback(sessions, channel_type="slack", route=None):
        return False
    try:
        return await _route_bang_command(
            _message_command_text(text),
            slack,
            sessions,
            channel,
            thread_ts or msg_ts,
            msg_ts,
            canonical_key(session_key),
            sender_id,
            orch.conv_log,
        )
    except Exception:
        logger.warning("slack: !jobs for busy session %s failed", session_key, exc_info=True)
        return True


async def _settle_stop_hold(orch: GatewayOrchestrator, session_key: str, hold: _StopHold) -> None:
    """Put back what overlapping stops detached, once the last of them has settled.

    The snapshots are merged in press order, which is arrival order, so a co-tenant's
    messages keep their order however the stops finished. Every stopping member's own
    entries are dropped with their files and their ⏳ reaction, the rest go back ahead
    of anything admitted since: to the session, or to the successor a hard stop respawns.
    """
    sessions = orch.sessions
    if sessions is None:
        return
    owned = [(entries_queued_by(owner), upto) for owner, upto in hold.dropping.items()]
    owned_in = [
        (entries_queued_by(owner), addresses, upto) for owner, addresses, upto in hold.dropping_in
    ]

    def _dropped(index: int, kwargs: Any) -> bool:
        if any(index <= upto and by(kwargs) for by, upto in owned):
            return True
        return any(
            index <= upto and by(kwargs) and addresses(kwargs) for by, addresses, upto in owned_in
        )

    queued = [(i, entry) for i, (entries, _) in enumerate(hold.held) for entry in entries]
    pending = [(i, entry) for i, (_, entries) in enumerate(hold.held) for entry in entries]
    dropped: list[Any] = []
    if hold.dropping or hold.dropping_in:
        # Only once a stop went through: a declined one drops nothing.
        dropped.extend(entry for i, entry in queued if _dropped(i, entry[2]))
        sessions.clear_queue(session_key, only=tuple(dropped))
    kept = tuple(entry for i, entry in queued if not _dropped(i, entry[2]))
    if kept:
        if sessions.has_session(session_key):
            sessions.restore_queue(session_key, kept)
        else:
            await hand_queue_to_successor(sessions, session_key, kept)
    kept_pending = []
    for i, item in pending:
        if _dropped(i, item[2]):
            # Never reaches _dispatch_queued's cleanup, so its temp files go here.
            unlink_queued_temp_paths(item[2])
            dropped.append(item)
        else:
            kept_pending.append(item)
    if kept_pending:
        later = orch._pending_queue.get(session_key) or []
        orch._pending_queue[session_key] = kept_pending + list(later)
    _unmark_dropped(orch, dropped)


def _unmark_dropped(orch: GatewayOrchestrator, dropped: list[Any]) -> None:
    """Take the ⏳ off every entry of *dropped*, which never reaches _dispatch_queued.

    Spawned, not awaited: the caller's drain must follow a settle with no await
    between, or a new message could start ahead of the kept entries. Cosmetic like
    ``_mark_queued``, whose gate this reverses: a refused removal is logged and the
    next one still runs.
    """
    if not dropped:
        return

    async def _remove() -> None:
        for msg_ts, _text, kwargs in dropped:
            channel = str(kwargs.get("channel") or "")
            if orch.slack and channel and not code_channel_no_reactions(channel):
                try:
                    await orch.slack.remove_reaction(
                        channel, msg_ts, "hourglass_flowing_sand", raise_on_error=True
                    )
                except Exception:
                    logger.debug("Failed to remove queue reaction", exc_info=True)

    _spawn_tracked(_remove(), owner=orch)


def _queued_by(
    orch: GatewayOrchestrator, session_key: str, owned_by: Callable[[dict], bool] | None
) -> list[Any]:
    """The entries of *session_key*'s live queue that *owned_by* selects, all for None.

    What ``stop_turn``'s own pre-cancel clear drops for a Stop button that passes it
    the same predicate. Read right before the stop, with no await between, so the
    button can hand them to :func:`_unmark_dropped` once its stop went through. The
    queue is detached and put straight back, as the manager offers no read of it.
    """
    sessions = orch.sessions
    if sessions is None:
        return []
    queued = sessions.detach_queue(session_key)
    sessions.restore_queue(session_key, queued)
    return [entry for entry in queued if owned_by is None or owned_by(entry[2])]


@contextlib.asynccontextmanager
async def slack_stop_in_flight(
    orch: GatewayOrchestrator | None,
    session_key: str,
    *,
    owner: str | None = None,
    detach: bool = False,
    addresses: Callable[[Any], bool] | None = None,
) -> AsyncIterator[Callable[..., None]]:
    """Read *session_key* as busy while a Stop is in flight.

    Without this, the running turn can end while ``stop_turn`` awaits the cancel,
    its turn-end drain starts a kept entry, and an escalation to a hard reset then
    aborts it after it left the queue. Joining the shared hold keeps every drain
    off the key until the last overlapping Stop -- ``!stop`` included -- settles,
    then drains once.

    The context yields ``went_through(reset=False)``, the call a Stop makes once it
    ended a turn. With *owner* it joins the hold's drop set, so the last release
    drops that owner's entries in every snapshot detached up to this press,
    whichever Stop detached them, and puts everyone else's back; ``!stop`` takes
    the same rule. Never calling it (a declined, failed or forced stop) puts
    everything back.

    *detach* also takes what was queued at the press -- the session queue and the
    pre-session stash (``_pending_queue``) -- into the hold, as ``!stop`` does, so
    the release cannot dispatch the presser's own messages queued behind the
    stopped turn or a cold session start; the caller's ``stop_turn`` then takes
    ``preserve_queue``, since a message admitted after the press is newer intent.
    ``reset=True`` is an escalated stop that reset the session: as ``!stop``'s,
    everything this press detached goes, for everybody, with its files. The Stop
    buttons pass neither *owner* nor *detach*: the live queue is their
    ``stop_turn(owned_by=...)`` to clear, as on main.

    *addresses* narrows a Stop to part of a key that serves several threads -- a
    single-session DM, whose router task and queue also carry its dashboard-linked
    threads: it reads an entry's kwargs and says whether this Stop is about it.
    The presser's entries are dropped, and a reset drops everybody's, only where
    it says yes.

    No orchestrator (a handler double, or a call before the gateway wired one) has
    no drain to hold, so nothing is held.
    """
    if orch is None:
        yield lambda reset=False: None
        return
    # The router keys its tasks, holds and drains by the BARE thread ts, while a
    # button can carry the canonical ``slack:<ts>``: a hold under the canonical
    # form would leave the router's busy check blind to it, and would not share
    # an overlapping ``!stop``'s count.
    session_key = legacy_key(session_key) or session_key
    hold = _stops_in_flight.setdefault(orch, {}).setdefault(session_key, _StopHold())
    # The last snapshot that exists at this press: this Stop's own when it
    # detaches, else whatever an earlier overlapping Stop detached.
    upto = len(hold.held) - 1
    held: tuple[list[Any], list[Any]] | None = None

    def went_through(reset: bool = False) -> None:
        if reset and held is not None:
            # A scoped reset drops only the entries this Stop addresses: the key's
            # other threads belong to a session the reset did not touch.
            def _in_scope(entry: Any) -> bool:
                return addresses is None or addresses(entry[2])

            gone_q = [e for e in held[0] if _in_scope(e)]
            gone_p = [e for e in held[1] if _in_scope(e)]
            held[0][:] = [e for e in held[0] if not _in_scope(e)]
            held[1][:] = [e for e in held[1] if not _in_scope(e)]
            try:
                if orch.sessions is not None:
                    orch.sessions.clear_queue(session_key, only=tuple(gone_q))
            except Exception:
                logger.warning("stop hold: dropping a reset's entries failed", exc_info=True)
            for item in gone_p:
                try:
                    unlink_queued_temp_paths(item[2])
                except Exception:
                    logger.warning("stop hold: a reset entry's files were kept", exc_info=True)
            _unmark_dropped(orch, [*gone_q, *gone_p])
        # A reset drops at least what a soft stop would: the presser's entries an
        # earlier overlapping Stop detached too.
        if owner is not None and upto >= 0:
            if addresses is None:
                hold.dropping[owner] = max(hold.dropping.get(owner, -1), upto)
            else:
                hold.dropping_in.append((owner, addresses, upto))

    hold.count += 1
    try:
        if detach:
            # Both queues, in the shared hold, so an overlapping Stop's snapshot
            # indexes agree on what was queued before which press.
            queued = orch.sessions.detach_queue(session_key) if orch.sessions else ()
            held = (list(queued), list(orch._pending_queue.pop(session_key, None) or ()))
            hold.held.append(held)
            upto += 1
        if addresses is not None:
            # Asked about every entry this press can drop -- its own snapshot and
            # those earlier overlapping Stops hold -- before any await, so a caller
            # that remembers its answers judges them as they stood at the press.
            for queued_entries, pending_entries in hold.held[: upto + 1]:
                for entry in (*queued_entries, *pending_entries):
                    addresses(entry[2])
        yield went_through
    finally:
        hold.count -= 1
        if hold.count <= 0:
            _stops_in_flight.get(orch, {}).pop(session_key, None)
            try:
                await _settle_stop_hold(orch, session_key, hold)
            finally:
                # Whatever the settle put back must still have a dispatcher.
                await _drain_slack_queue(orch, session_key)


# Strong references to fire-and-forget asyncio.Tasks scheduled from
# synchronous paths. Python's event loop keeps only *weak* references to
# tasks, so without a strong reference a task can be garbage-collected
# mid-execution. Tasks remove themselves on completion via add_done_callback.
_bg_tasks: set[asyncio.Task[object]] = set()


def _spawn_tracked(
    coro: Coroutine[object, object, object],
    *,
    owner: "GatewayOrchestrator | None" = None,
) -> asyncio.Task[object]:
    """Schedule slash work under both retention and restart ownership."""
    task = asyncio.ensure_future(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_on_tracked_done)
    if owner is not None:
        owner._handler_tasks.add(task)
        task.add_done_callback(owner._handler_tasks.discard)
    return task


def _on_tracked_done(task: asyncio.Task[object]) -> None:
    """Discard a finished tracked task and surface any failure.

    A bare ``discard`` swallows exceptions from the spawned coroutine — a failed
    ``_respond`` POST (expired ``response_url``, network timeout) or a raising slash
    handler would store the exception in the task, which nobody reads and which is
    GC'd with the task, leaving operators blind to dropped slash replies. Log at
    DEBUG (these failures are routine and peer-driven) while still discarding.
    """
    _bg_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.debug("Tracked slash task failed: %s", exc)


#: Session keys whose queue drain was held because Slack had no published
#: client (a reconnect between closing the old socket and publishing the new
#: one). Keyed weakly by orchestrator, like ``_stops_in_flight``.
_held_while_slack_down: weakref.WeakKeyDictionary[Any, set[str]] = weakref.WeakKeyDictionary()


def hold_if_slack_down(orch: GatewayOrchestrator, session_key: str) -> bool:
    """Hold *session_key*'s queue while a reconnect has no client published.

    A drain dequeues before it dispatches, so dispatching into the client a
    reconnect cleared would lose the entry: the turn fails at its first post
    and nothing retries it. Returns True (the entry stays queued) while
    ``orch.slack`` is cleared and either a reconnect runs or a failed one
    retired a published client (``reconnect.client_lost_to_reconnect``).
    :func:`resume_held_slack_drains` starts the held keys again on the next
    published client; :func:`give_up_held_slack_work` ends the hold with a
    notice per held message when none comes. A gateway no reconnect took a
    client from returns False, so a send with no client goes on as before.
    """
    # Lazy: reconnect imports this module's helpers inside its own functions.
    from kiro_crew.slack.reconnect import client_lost_to_reconnect, reconnect_in_progress

    if orch.slack is not None:
        return False
    if not (reconnect_in_progress(orch) or client_lost_to_reconnect(orch)):
        return False
    _held_while_slack_down.setdefault(orch, set()).add(session_key)
    return True


def held_while_slack_down(session_key: str) -> bool:
    """Whether *session_key*'s queue waits for Slack to come back."""
    held = [key for keys in _held_while_slack_down.values() for key in keys]
    return canonical_key(session_key) in map(canonical_key, held)


def resume_held_slack_drains(orch: GatewayOrchestrator) -> None:
    """Start every queue drain held while Slack was down. Call with a client published."""
    for session_key in sorted(_held_while_slack_down.pop(orch, set())):
        _spawn_tracked(_drain_slack_queue(orch, session_key), owner=orch)


async def _mark_queued(orch: GatewayOrchestrator, channel: str, msg_ts: str) -> None:
    """Put the ⏳ reaction on a message that waits behind a running turn.

    Cosmetic: the message is queued either way. ``_dispatch_queued`` takes the
    reaction off when the message's own turn starts, ``_unmark_dropped`` when a
    stop drops it.
    """
    if orch.slack and not code_channel_no_reactions(channel):
        try:
            await orch.slack.add_reaction(channel, msg_ts, "hourglass_flowing_sand")
        except Exception:
            logger.debug("Failed to add queue reaction", exc_info=True)


def _take_queued(orch: GatewayOrchestrator, session_key: str) -> list[tuple[str, str, dict]]:
    """Remove and return every entry queued for *session_key* (session queue, then stash)."""
    taken: list[tuple[str, str, dict]] = []
    if orch.sessions:
        while True:
            entry = orch.sessions.dequeue(session_key)
            if not entry:
                break
            taken.append(entry)
    taken.extend(orch._pending_queue.pop(session_key, []))
    return taken


#: How much of a message the undelivered notice quotes.
_NOTICE_PREVIEW_CHARS = 80
#: Slack markup (``<@U1>``, ``<#C1|general>``, ``<https://x|label>``).
_SLACK_MARKUP = re.compile(r"<([^<>]*)>")


def _notice_channel(orch: GatewayOrchestrator, channel: str) -> tuple[str, str, str]:
    """Where the message was sent, as (words, copy kind, saved name).

    The words name a tracked channel by its saved name, else stay generic.
    """
    if channel.startswith("D"):
        return "a direct message", "dm", ""
    cfg = getattr(orch, "_cfg", None)
    tracked = getattr(getattr(cfg, "slack", None), "tracking_channels", None) or []
    for entry in tracked:
        if isinstance(entry, dict) and entry.get("channel_id") == channel:
            name = str(entry.get("name") or "").strip().lstrip("#")
            if name:
                return f"#{name}", "named", name
    return "a Slack channel", "channel", ""


def _unmark(match: re.Match[str]) -> str:
    target, _, label = match.group(1).partition("|")
    if target.startswith("#"):
        return f"#{label}" if label else "#channel"
    if target.startswith("@"):
        return f"@{label}" if label else "@someone"
    if target.startswith("!"):
        return f"@{label or target[1:]}"
    return label or target


def _notice_subject(kwargs: dict) -> tuple[str, str, str]:
    """What was sent, as (words, copy kind, quoted text).

    The words quote the start of its text, else name the kind of attachment.
    """
    text = " ".join(_SLACK_MARKUP.sub(_unmark, str(kwargs.get("spool_text") or "")).split())
    if text:
        if len(text) > _NOTICE_PREVIEW_CHARS:
            text = text[:_NOTICE_PREVIEW_CHARS].rstrip() + "..."
        return f'your message "{text}"', "text", text
    if int(kwargs.get("spool_voice_memos") or 0) > 0:
        return "a voice memo", "voice_memo", ""
    if int(kwargs.get("spool_attachments") or 0) > 0:
        return "an attachment", "attachment", ""
    return "a message", "message", ""


def give_up_held_slack_work(orch: GatewayOrchestrator) -> int:
    """End the hold after Slack did not come back: notify for each held message.

    Called when a failed reconnect's give-up window ends with no client
    published. Every message still queued for a held key, a stashed key or a
    running session is taken out of its queue, its deferred temp files are
    unlinked, and the owner gets one dashboard notification
    (``dashboard_state.notify``) so none is dropped silently. The notice names
    the channel in words (:func:`_notice_channel`) and quotes the start of the
    message, or says it was a voice memo or an attachment
    (:func:`_notice_subject`); Slack ids stay in ``meta``. Returns the number
    of messages noticed.
    """
    keys = set(_held_while_slack_down.pop(orch, set()))
    keys.update(orch._pending_queue)
    keys.update(orch._session_tasks)
    count = 0
    for session_key in sorted(keys):
        for msg_ts, _text, kwargs in _take_queued(orch, session_key):
            count += 1
            unlink_queued_temp_paths(kwargs)
            notify_slack_undelivered(orch, session_key, msg_ts, kwargs)
    return count


def notify_slack_undelivered(
    orch: GatewayOrchestrator, session_key: str, msg_ts: str, kwargs: dict
) -> None:
    """Tell the owner one Slack message was not delivered because Slack did not reconnect.

    One dashboard notification (``dashboard_state.notify``) naming the channel
    in words and what was sent (:func:`_notice_subject`), with the dashboard
    copy for that kind of message and of place, so the bell reads it in the
    dashboard's language. Used by :func:`give_up_held_slack_work` for held
    messages, and by the router for an attachment message a failed reconnect
    left with no client to fetch its files with.
    """
    channel = str(kwargs.get("channel", "") or "")
    logger.warning("Slack did not reconnect: message %s in %s was not delivered", msg_ts, channel)
    state = orch.dashboard_state
    if state is None:
        return
    try:
        subject, subject_kind, text = _notice_subject(kwargs)
        place, place_kind, name = _notice_channel(orch, channel)
        params = {key: value for key, value in (("text", text), ("channel", name)) if value}
        state.notify(
            "agent",
            "Slack: message not delivered",
            (
                f"Reconnect Slack in Settings, then send it again: {subject} in {place} "
                "was not delivered to the agent."
            ),
            meta={"channel": channel, "msg_ts": msg_ts, "session_key": session_key},
            i18n={"id": f"slack_undelivered_{subject_kind}_{place_kind}", "params": params},
            waits_on_person=True,
        )
    except Exception:
        logger.warning("Could not post the Slack undelivered notice", exc_info=True)


async def _drain_slack_queue(orch: GatewayOrchestrator, session_key: str) -> None:
    """Start the next queued message when no turn's own tail will drain it.

    One message per call; each dispatched turn calls this again when it ends.

    The session layer's wake (``register_drain``) can name the canonical
    ``slack:<ts>``, while the router registers tasks, stop holds and the
    pre-session stash under the bare ts. Normalized first, so the busy check
    sees them and a queued entry cannot start under a running turn or a Stop.
    """
    session_key = legacy_key(session_key) or session_key
    if _key_busy(orch, session_key) or not orch.sessions:
        return
    if hold_if_slack_down(orch, session_key):
        return
    _next = orch.sessions.dequeue(session_key)
    if not _next:
        # The pre-session stash, as the turn-end drains read it.
        _pq = orch._pending_queue.get(session_key)
        if not _pq:
            return
        _next = _pq.pop(0)
        if not _pq:
            del orch._pending_queue[session_key]
    # The client is read in the same step as the dequeue, so a reconnect that
    # clears ``orch.slack`` later cannot leave the entry with no client.
    task = asyncio.ensure_future(_dispatch_queued(orch, session_key, *_next, slack=orch.slack))
    _track_drained_task(orch, session_key, task, _next[2])
    orch._handler_tasks.add(task)

    def _after(done: asyncio.Task) -> None:  # type: ignore[type-arg]
        orch._handler_tasks.discard(done)
        if orch._session_tasks.get(session_key) is done:
            del orch._session_tasks[session_key]
        _spawn_tracked(_drain_slack_queue(orch, session_key))

    task.add_done_callback(_after)


def _resolve_approval_mode(orch: "GatewayOrchestrator", sender_id: str = "") -> str:
    """Slack dispatch approval mode: CLI --approval flag wins, else config.

    Normalized to handle_message's auto/interactive contract; reads/yolo are
    gated separately (gateway approval-event path, global YOLO/trust).
    A native turn started by a click or modal uses ``_configured_approval_mode``
    instead, which leaves the YOLO fold below out. YOLO is the owner's grant, so it
    is not folded in for a listed shared user (*sender_id*); the configured mode is.
    """
    # Runtime YOLO (owner-toggled via the `yolo` slash command, TTL-capped safety_override)
    # auto-approves all tools. The native loop checks is_yolo_mode() inline; the
    # transport TurnDriver only sees this resolved mode, so fold YOLO in here at
    # the single per-message chokepoint (evaluated fresh each message) — both
    # paths then honor the runtime toggle consistently.
    if is_yolo_mode() and not is_shared_listed(sender_id):
        return APPROVAL_AUTO
    return _configured_approval_mode(orch)


def _configured_approval_mode(orch: "GatewayOrchestrator") -> str:
    """The CLI --approval flag, else config, normalized; runtime YOLO is not folded in.

    For a turn started on the native path by a click or modal: the permission
    ladder checks live YOLO per request, so a timed YOLO that ends mid-turn
    stops auto-approving there instead of riding a mode captured at turn start.
    """
    mode = orch._approval_mode or orch._cfg.agent.approval_mode
    return APPROVAL_AUTO if mode == APPROVAL_AUTO else APPROVAL_INTERACTIVE


async def _dispatch_queued(
    orch: GatewayOrchestrator,
    session_key: str,
    msg_ts: str,
    text: str,
    kwargs: dict,
    *,
    slack: Any = None,
) -> None:
    """Dispatch a queued message — remove ⏳ reaction and call handle_message.

    *slack* is the client the drain read when it dequeued the entry; the turn
    uses it throughout, so a reconnect clearing ``orch.slack`` mid-dispatch
    cannot hand the turn a ``None`` client. Omitted, ``orch.slack`` is read once.
    """
    client = slack if slack is not None else orch.slack
    channel = kwargs.get("channel", "")
    thread_ts = kwargs.get("thread_ts")
    from_trusted_bot = bool(kwargs.get("from_trusted_bot", False))
    # The pre-ingestion message the enqueue site captured (see _route_message):
    # the queued ``text`` is the ingested form, which the spool must not record.
    _q_spool_text = kwargs.get("spool_text")
    if not isinstance(_q_spool_text, str):
        _q_spool_text = None
    _q_spool_attachments = int(kwargs.get("spool_attachments") or 0)
    _q_spool_attachment_names = tuple(kwargs.get("spool_attachment_names") or ())
    # Whether the queued message was a voice memo, so it is still answered in kind.
    _q_had_voice_input = bool(kwargs.get("had_voice_input", False))
    if client:
        try:
            await client.remove_reaction(channel, msg_ts, "hourglass_flowing_sand")
        except Exception:
            # The ⏳ reaction is cosmetic; the message is dispatched either way.
            pass
    # A removal or switch-off applies to the next event, queued ones included.
    _q_sender = str(kwargs.get("sender_id", "") or "")
    if kwargs.get("shared_sender"):
        # A confirmation that aged out while the message waited is asked again,
        # so only a real removal drops it.
        await prime_shared_user(_q_sender, orch)
    # Read through the handler at call time: interactions imports this module early,
    # and a module-level binding would split the events facade's copy of the name.
    from kiro_crew.slack import handler as slack_handler

    if kwargs.get("shared_sender") and not (
        slack_handler.is_allowed_user(_q_sender) or slack_handler.is_shared_user(_q_sender)
    ):
        sel().log_api_access(
            caller=_q_sender,
            operation="slack.message",
            outcome="denied",
            source="slack",
            resources=f"channel={channel} queued",
            error="shared access ended while queued",
        )
        unlink_queued_temp_paths(kwargs)
        return
    # Route the queued follow-up through the SAME gate as the initial message so
    # behavior is consistent mid-conversation: a thread that took the transport
    # path must keep taking it for its queued follow-ups (not silently fall back
    # to native). Review-mode channels stay on native (privacy gate), matching
    # the _route_message gate.
    _activation = slack_cfg(orch).channel_config(channel).activation
    _use_transport = (
        getattr(getattr(slack_cfg(orch), "messaging", None), "use_transport", False) is True
        and _activation != ACTIVATION_REVIEW
    )
    # This entry's own files, sender name and addressing, never those of the message whose
    # task queued it, and no steer: it was queued, and that message's ts is not this entry's.
    set_linked_thread_files(kwargs.get("image_temp_paths") or [])
    from kiro_crew.slack import midturn  # deferred: no name served through the facade

    _q_name = kwargs.get("user_display_name")
    _q_name = _q_name if isinstance(_q_name, str) else ""
    midturn.set_inbound(
        midturn.Inbound(
            msg_ts,
            None,
            False,
            thread_ts or "",
            _q_sender,
            _q_name,
            kwargs.get("unaddressed") is True,
        )
    )
    try:
        if _use_transport:
            await handle_message_transport(
                client,  # type: ignore[arg-type]
                orch.sessions,  # type: ignore[arg-type]
                channel,
                text,
                thread_ts,
                msg_ts,
                kwargs.get("sender_id", ""),
                team_id=str(kwargs.get("team_id") or ""),
                context_builder=orch.ctx_builder,
                conversation_log=orch.conv_log,
                approval_mode=_resolve_approval_mode(orch, kwargs.get("sender_id", "")),
                agent_override=kwargs.get("agent_override"),
                subagent_manager=orch.subagent_mgr,
                task_runner=orch.task_runner,
                cron_service=orch.cron_svc,
                # Live-read per message (parity with native handle_message, which
                # loads config in handler_runtime/turn.py): orch._cfg is captured at
                # startup, so reading it here would make settings-UI toggle saves
                # silently inert until restart.
                reactions_enabled=KiroCrewConfig.load().slack.reactions_enabled,
                show_thinking=KiroCrewConfig.load().slack_show_thinking(channel),
                consolidator=orch.consolidator,
                user_display_name=kwargs.get("user_display_name"),
                # Live gateway state for the session-directive consumer (a
                # monitor directive on a dashboard-owned thread resolves its
                # slot through orch.dashboard_state).
                gateway=orch,
                # Echo-loop guard travels with the queued turn (parity with the
                # immediate dispatch above).
                from_trusted_bot=from_trusted_bot,
                dm_single_session=KiroCrewConfig.load().slack.dm_single_session,
                start_priority=person_priority(not from_trusted_bot),
                spool_text=_q_spool_text,
                spool_attachments=_q_spool_attachments,
                spool_attachment_names=_q_spool_attachment_names,
                had_voice_input=_q_had_voice_input,
            )
            return
        await handle_message(
            client,  # type: ignore[arg-type]
            orch.sessions,  # type: ignore[arg-type]
            channel,
            text,
            thread_ts,
            msg_ts,
            kwargs.get("sender_id", ""),
            team_id=kwargs.get("team_id", ""),
            approval_mode=_resolve_approval_mode(orch, kwargs.get("sender_id", "")),
            context_builder=orch.ctx_builder,
            cron_service=orch.cron_svc,
            conversation_log=orch.conv_log,
            consolidator=orch.consolidator,
            subagent_manager=orch.subagent_mgr,
            task_runner=orch.task_runner,
            channel_agent=kwargs.get("agent_override"),
            user_display_name=kwargs.get("user_display_name"),
            from_trusted_bot=from_trusted_bot,
            had_voice_input=_q_had_voice_input,
            spool_text=_q_spool_text,
            spool_attachments=_q_spool_attachments,
            spool_attachment_names=_q_spool_attachment_names,
            start_priority=person_priority(not from_trusted_bot),
        )
    finally:
        # The enqueue path deferred temp-image cleanup to here so the queued
        # turn's text could still resolve its image paths (see _route_message).
        # Unlink them now that the turn has consumed them — in finally so a
        # raising turn can't leak the temp files.
        unlink_queued_temp_paths(kwargs)
