"""The conductor's work board in a code channel.

A conductor-led code channel splits its work and hands each piece to a worker
session. This package shows that work IN the channel, published by the
workspace's own per-channel refresh (no second publisher):

* **The board** (:mod:`.publisher`): one pinned message, edited in place: a
  context line ("Work board · updated HH:MM UTC") and the bold summary
  ("1 needs you · 2 working · 1 of 4 done"), then Slack's plan block with
  one task per worker, most urgent first -- its state word and title, then the
  current call or last report line, its PR and CI. The goal and round are not
  shown. A worker that waits on a person gets one threaded reply mentioning the
  owner.
* **The Code tab** (``workspace.service._build_diff``): the combined change, the
  channel's own diff, then each worker's commits under a header naming it.
* **The wrap-up** (:func:`outcome_lines`): one outcome line per worker.
* **The context bar** (``workspace.context_bar``): one Workers item with the
  board's counts (:func:`.model.bar_label`), linked to the pinned board.
* **A Conductor thread's canvas** (:mod:`.canvas`): the work in progress of every
  Conductor thread of an ordinary channel, in one canvas the app makes there.

Slack's ``agents.sessions.setStatus`` takes no text in a code channel (it has no
``loading_messages``), so the aggregate lives in the board header; the native
status keeps its plain working / ready signal (the conductor's turns, and its
workers' through the workspace's folder watcher).

WHAT IT READS: only the channel conductor's own ledger and its own workers
(:mod:`.source`, behind one scope check). WHAT IT PUBLISHES: only the fields
:mod:`.model` lists.

WHEN IT REFRESHES. The conductor's own turn ends (the core's hooks); a session in
the channel's folder -- a worker -- starts or ends a turn (the workspace's own
folder watcher, ``WorkspaceService.watch_tick``); a tool approval is raised on or
answered for one of ITS workers (:func:`note_session_turn`, called by the
dashboard's approval registry); and its ledger moves (the crew log's ``work`` fold
advancing for its board, :func:`_on_work_fold`, so the ledger routes are
untouched). A turn end -- the conductor's or a folder session's -- refreshes with
no debounce of its own; a turn start, an approval and a ledger move arm the refresh through
:data:`~.workspace.service.BOARD_DEBOUNCE_SECS`, so a burst costs one publish. A
worker is matched to its channel through the board this process last published,
or else through the code-channel store's in-memory record of which conductor
created it (:func:`note_session_turn`); neither reads the disk. A conductor not yet
on a board is matched through the store's in-memory bindings
(:func:`note_ledger_write`), so its first dispatch posts and pins the board.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from typing import Any

from kiro_crew.slack.code_channels.surface_store import room_key

logger = logging.getLogger(__name__)

#: ``worker slot key -> channel id`` for every worker on a board this process
#: published; ``conductor ledger key -> channel id`` likewise.
_worker_channels: dict[str, str] = {}
_conductor_channels: dict[str, str] = {}
_MAX_TRACKED = 4096


def remember(channel_id: str, conductor_key: str, worker_keys: list[str]) -> None:
    """Record which channel a conductor and its workers publish to."""
    from kiro_crew import session_ledger

    if len(_worker_channels) > _MAX_TRACKED:
        _worker_channels.clear()
    if len(_conductor_channels) > _MAX_TRACKED:
        _conductor_channels.clear()
    for key in worker_keys:
        if key:
            _worker_channels[key] = channel_id
    if conductor_key:
        # The fold names a board by the conductor's slot; both spellings are kept.
        _conductor_channels[conductor_key] = channel_id
        _conductor_channels[session_ledger.ledger_key(conductor_key)] = channel_id


def forget_channel(channel_id: str) -> None:
    """Drop everything kept for a board (*channel_id* is its room key)."""
    from kiro_crew.slack.code_channels import tabs
    from kiro_crew.slack.code_channels.board import publisher

    publisher.forget(channel_id)
    _unsent.pop(channel_id, None)
    tabs.forget(channel_id)
    pending = _timers.pop(channel_id, None)
    if pending is not None:
        pending[1].cancel()
    for table in (_worker_channels, _conductor_channels):
        for key in [k for k, v in table.items() if v == channel_id]:
            table.pop(key, None)


def is_thread_room(room: str) -> bool:
    """Whether *room* names a Conductor thread's board (``"<channel_id>:<anchor_ts>"``).

    A Slack channel id has no colon, so the key tells a thread's board from a code
    channel's without a lookup.
    """
    return ":" in room


def _thread_binding_of(room: str) -> Any | None:
    """The live Conductor-thread binding of *room*, from the store's memory (no disk)."""
    from kiro_crew.slack.code_channels.store import thread_key

    for binding in _loaded_threads():
        if not binding.ended_at and thread_key(binding.channel_id, binding.anchor_ts) == room:
            return binding
    return None


def _schedule(channel_id: str, delay: float | None = None) -> bool:
    """Refresh *channel_id*'s board soon: within the debounce, or after *delay*.

    A *delay* (an edit gap, a failure's backoff, the stale-stamp deadline, an
    unsent board) waits on its OWN timer, one per channel (the earliest wins),
    armed in a clean context, and then schedules the ordinary debounced refresh.
    It never becomes the sleep of the channel's refresh loop, so a trigger
    meanwhile -- a worker's turn end, a report -- is published at once, not
    after the backoff.
    """
    from kiro_crew.slack.code_channels.binding import active_binding
    from kiro_crew.slack.code_channels.workspace import core as workspace
    from kiro_crew.slack.code_channels.workspace.service import BOARD_DEBOUNCE_SECS

    if delay is not None:
        return _arm_timer(channel_id, max(delay, BOARD_DEBOUNCE_SECS))
    if is_thread_room(channel_id):
        # A Conductor thread's board has no workspace (no folder, no worktree, no
        # Code tab): its own, smaller refresh.
        from kiro_crew.slack.code_channels.board import thread_board

        found = _thread_binding_of(channel_id)
        return found is not None and thread_board.schedule(found)
    service = workspace.service()
    binding = active_binding(channel_id)
    if service is None or binding is None or binding.archived_at:
        return False
    service.schedule_refresh(binding, delay=BOARD_DEBOUNCE_SECS)
    return True


def retry_later(channel_id: str, delay: float) -> None:
    """Refresh *channel_id* again after *delay*, board or no board (a tab's own
    backoff, :mod:`..tabs`): the same clean-context timer. Never raises."""
    try:
        _schedule(channel_id, delay=delay)
    except Exception:
        logger.debug("code channel board: tab retry not armed", exc_info=True)


#: ``channel id -> (loop time due, handle)`` of each channel's pending delayed re-arm.
_timers: dict[str, tuple[float, asyncio.TimerHandle]] = {}
#: :func:`publish` answers meaning the board reached Slack (or had nothing new),
#: and those meaning it was kept back while the channel may still admit it, so the
#: refresh re-arms it (:func:`settle`). A failure and the edit gap re-arm in the
#: publisher itself; a refusal (out of scope, archived, denied) drops it.
PUBLISHED = frozenset({"", "posted", "updated", "reposted"})
#: A write refused by a passing scope refusal (:func:`source.scope_refusal`): the
#: board, its pin or a page is still owed, so the refresh re-arms it.
SCOPE_PENDING = "scope_pending"
UNSENT = frozenset({"stopped", "no_slack", SCOPE_PENDING})
#: Consecutive refreshes per channel whose board did not reach Slack (backoff).
_unsent: dict[str, int] = {}
#: Longest wait before an unsent board is tried again.
_UNSENT_CAP_SECS = 300.0


def settle(channel_id: str, *, unsent: bool) -> None:
    """After a refresh: a board it read and did not get to Slack is published again.

    The pass was fenced by a Stop, refused at a send or failed while the channel
    may still admit the board: exactly one re-publish is pending (the channel's
    one re-arm timer, the earliest wins), armed in a clean context so whatever
    fenced this pass cannot fence it, debounced, and backed off while it keeps
    failing. The re-armed pass reads the board under the scope check again, so
    a channel that does not admit it any more drops it there (``unsent=False``).
    """
    if not unsent:
        _unsent.pop(channel_id, None)
        return
    if len(_unsent) > _MAX_TRACKED:
        _unsent.clear()
    spell = _unsent.get(channel_id, 0)
    _unsent[channel_id] = spell + 1
    from kiro_crew.slack.code_channels.workspace.service import BOARD_DEBOUNCE_SECS

    _arm_timer(channel_id, min(BOARD_DEBOUNCE_SECS * 2 ** min(spell, 7), _UNSENT_CAP_SECS))


def keep_pending(channel_id: str) -> None:
    """A re-armed refresh that could not get to its read: its re-publish stays pending."""
    if channel_id in _unsent:
        settle(channel_id, unsent=True)


def _arm_timer(channel_id: str, delay: float) -> bool:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    due = loop.time() + delay
    current = _timers.get(channel_id)
    if current is not None and not current[1].cancelled() and current[0] <= due:
        return True  # an earlier re-arm is already pending
    if current is not None:
        current[1].cancel()

    def _fire() -> None:
        _timers.pop(channel_id, None)
        try:
            _schedule(channel_id)
        except Exception:
            logger.debug("code channel board: delayed refresh failed", exc_info=True)

    if len(_timers) > _MAX_TRACKED:
        for _due, handle in _timers.values():
            handle.cancel()
        _timers.clear()
    # Armed in a clean context: the re-arm is the board's own background pass, not
    # the work that armed it, so a Stop that fenced that work must not fence it.
    handle = loop.call_later(delay, _fire, context=contextvars.Context())
    _timers[channel_id] = (due, handle)
    return True


def note_session_turn(session_key: str) -> None:
    """A tool approval was raised on or answered for a session: refresh its conductor's board.

    Cheap and synchronous for every other session (one dict lookup); never raises.
    Must be called on the event loop.
    """
    try:
        channel = _worker_channels.get(session_key) or _worker_channels.get(
            session_key.removeprefix("dashboard_")
        )
        if not channel:
            # Not on a board this process published yet (just dispatched, or the
            # gateway restarted): the worker record its birth wrote names its
            # conductor, whose binding names the channel. In-memory reads only.
            channel = _lineage_channel_of(session_key.removeprefix("dashboard_"))
        if channel:
            _schedule(channel)
    except Exception:
        logger.debug("code channel board: turn trigger failed", exc_info=True)


def _lineage_channel_of(worker_key: str) -> str:
    """The channel whose conductor created *worker_key* (one level), or ``""``."""
    from kiro_crew.slack.code_channels.store import store

    if not worker_key:
        return ""
    try:
        conductor = store().worker_conductor(worker_key)
    except Exception:
        return ""
    return _bound_channel_of(conductor) if conductor else ""


def note_ledger_write(conductor_key: str) -> None:
    """A conductor's ledger moved (a report, a create, a bind): refresh its board.

    A conductor whose board this process has not published yet -- its first
    ``goal``, ``create`` or ``bind`` -- is looked up among the code channels'
    bindings (the store's in-memory snapshot, no disk read), so the board posts
    and pins as the first worker is dispatched rather than when the conductor's
    turn ends. A key no channel is bound to is remembered as such for
    :data:`_UNBOUND_TTL_SECS`, so a busy ledger elsewhere costs one dict lookup.

    Must be called on the event loop; :func:`_on_work_fold` hops there first.
    """
    try:
        channel = _conductor_channels.get(conductor_key) or _bound_channel_of(conductor_key)
        if channel:
            _schedule(channel)
    except Exception:
        logger.debug("code channel board: ledger trigger failed", exc_info=True)


def note_tab_removed(channel_id: str) -> None:
    """A tab the board links (a PR tab) was removed from *channel_id*: refresh its board.

    The board message and the Workers tab already sent may link the removed tab;
    the refresh renders both from the record, which has dropped it. Must be
    called on the event loop; never raises.
    """
    try:
        _schedule(channel_id)
    except Exception:
        logger.debug("code channel board: tab-removal trigger failed", exc_info=True)


#: How long a ledger key no code channel is bound to is not looked up again.
_UNBOUND_TTL_SECS = 30.0
#: ``ledger key -> monotonic time`` it was last found bound to no channel.
_unbound: dict[str, float] = {}


def _recently_unbound(key: str) -> bool:
    seen = _unbound.get(key)
    return seen is not None and time.monotonic() - seen < _UNBOUND_TTL_SECS


def _loaded_threads() -> tuple[Any, ...]:
    """The store's in-memory Conductor-thread bindings (none before it loads)."""
    from kiro_crew.slack.code_channels.store import store

    try:
        return tuple(store().loaded_thread_bindings() or ())
    except Exception:
        return ()


def _bound_channel_of(conductor_key: str) -> str:
    """The board room whose live binding names *conductor_key*'s session, or ``""``."""
    from kiro_crew import session_ledger
    from kiro_crew.slack.code_channels.store import store

    key = session_ledger.ledger_key(conductor_key)
    if not key or _recently_unbound(key):
        return ""
    bindings = store().loaded_bindings()
    if bindings is None:
        return ""  # not loaded yet: unknown, so nothing is remembered as unbound
    # Code channels, then live Conductor threads (a thread's room key is its own).
    for binding in (*bindings, *_loaded_threads()):
        if binding.archived_at or binding.ended_at or not binding.session_key:
            continue
        if session_ledger.ledger_key(binding.session_key) == key:
            _unbound.pop(key, None)
            # Read the board through the usual path, which re-judges scope.
            room = room_key(binding)
            remember(room, binding.session_key, [])
            return room
    if len(_unbound) > _MAX_TRACKED:
        _unbound.clear()
    _unbound[key] = time.monotonic()
    return ""


_bus: dict[str, Any] = {"dispose": None, "loop": None}


def _on_work_fold(event: Any) -> None:
    """ON THE BUS'S THREAD: dict lookups, then hop to the gateway loop. Never raises.

    A board this process has not published is hopped too (unless its key was
    just found bound to no channel), so a code channel's FIRST ledger write
    reaches :func:`note_ledger_write`, which looks its channel up.
    """
    try:
        board = str(getattr(event, "key", "") or "")
        loop = _bus["loop"]
        if not board or loop is None:
            return
        if board in _conductor_channels or not _recently_unbound(_fold_key(board)):
            loop.call_soon_threadsafe(note_ledger_write, board)
    except Exception:
        pass


def _fold_key(board: str) -> str:
    from kiro_crew import session_ledger

    return session_ledger.ledger_key(board)


def subscribe() -> None:
    """Subscribe once to every ``work`` fold advance (filtered here by board).

    Called on the event loop when the workspace's watcher starts (a channel's
    first turn or bind) and again by every board read; idempotent.
    """
    if _bus["dispose"] is not None:
        return
    try:
        from kiro_crew.crew_log import bus
        from kiro_crew.work_vocab import WORK_FOLD_NAME

        _bus["loop"] = asyncio.get_running_loop()
        _bus["dispose"] = bus.subscribe(
            bus.FOLD_ADVANCED, _on_work_fold, scope=bus.SCOPE_SLOT, fold=WORK_FOLD_NAME
        )
    except Exception:
        logger.debug("code channel board: no crew-log subscription", exc_info=True)


def reset_for_tests() -> None:
    dispose = _bus["dispose"]
    if callable(dispose):
        dispose()
    _bus["dispose"] = _bus["loop"] = None
    _worker_channels.clear()
    _conductor_channels.clear()
    _unbound.clear()
    _audience_retried.clear()
    for _due, handle in _timers.values():
        handle.cancel()
    _timers.clear()
    from kiro_crew.slack.code_channels import tabs
    from kiro_crew.slack.code_channels.board import canvas, publisher, stops, thread_board

    tabs.reset_for_tests()
    stops.reset_for_tests()
    thread_board.reset_for_tests()
    canvas.reset_for_tests()
    for table in (
        publisher._last_edit,
        publisher._failures,
        publisher._pin_checked,
        publisher._retry_at,
        publisher._plan_refused,
        publisher._refused,
        publisher._move_refused,
        publisher._pin_refused_unscoped,
        publisher._unsaved_ts,
        publisher._unsaved_alerts,
        publisher._tabs_refused,
    ):
        table.clear()


async def read(binding: Any) -> Any:
    """The production board reader the workspace service is built with."""
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.code_channels.board import source

    subscribe()
    state = surface.dashboard_state()
    snapshot = await source.read_board(state, binding)
    if snapshot is None:
        # Refused or gone: the sidebar summary goes too. An admitted board's
        # summary is published by :func:`publish`, from the published snapshot,
        # so its "N PRs open" matches the board header.
        _publish_aggregate(state, binding, None)
    if snapshot is not None:
        _audience_retried.pop(room_key(binding), None)
        remember(
            room_key(binding),
            binding.session_key,
            [row.session_key for row in snapshot.rows if row.session_key],
        )
    else:
        _retry_once_audience_is_read(binding)
    return snapshot


#: How long after an "is this channel shared?" check started the board retries.
_AUDIENCE_RETRY_SECS = 10.0
#: At most one such retry per channel in this window, so a channel whose sharing
#: cannot be read (no Slack client) is not re-read on a loop.
_AUDIENCE_RETRY_WINDOW_SECS = 300.0
#: ``channel id -> monotonic time`` of its last audience retry.
_audience_retried: dict[str, float] = {}


def _retry_once_audience_is_read(binding: Any) -> None:
    """The scope refused only because the channel's sharing was not freshly on record.

    The exemption starts that read itself (``audience.refresh_soon``) but nothing
    re-arms the board, so a first dispatch landing then would post no board until
    the next trigger. One retry per channel per :data:`_AUDIENCE_RETRY_WINDOW_SECS`
    is scheduled; it re-judges everything.
    """
    from kiro_crew.slack.code_channels import audience

    channel = str(getattr(binding, "channel_id", "") or "")
    if not channel or getattr(binding, "archived_at", None):
        return
    room = room_key(binding)
    last = _audience_retried.get(room)
    if last is not None and time.monotonic() - last < _AUDIENCE_RETRY_WINDOW_SECS:
        return
    from kiro_crew.slack.code_channels.store import ROOM_IM

    thread = getattr(binding, "thread", False) is True
    if thread and binding.room == ROOM_IM:
        return  # a DM's room needs no reading
    # A thread's room is judged by its privacy reading, a code channel's by its sharing.
    reading = audience.channel_private if thread else audience.channel_shared
    if reading(channel) is not None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if len(_audience_retried) > _MAX_TRACKED:
        _audience_retried.clear()
    _audience_retried[room] = time.monotonic()
    # A clean context, as the re-arm timer has: no Stop fence of the caller rides along.
    loop.call_later(_AUDIENCE_RETRY_SECS, _schedule, room, context=contextvars.Context())


def _publish_aggregate(state: Any, binding: Any, snapshot: Any) -> None:
    """Keep the conductor slot's ``work_aggregate`` in step with this board read.

    Written on every board read -- so with the board's own triggers and debounce
    -- and pushed to the dashboard through its existing per-field ``slot_patch``
    frame, only when the value changed. ``None`` (cleared) when the channel has
    no workers or no board. Never raises.
    """
    from kiro_crew.slack.code_channels.board import model, source

    try:
        slot = source.find_slot(state, str(getattr(binding, "session_key", "") or ""))
        if slot is None:
            return
        value = model.work_aggregate(snapshot)
        if getattr(slot, "_work_aggregate", None) == value:
            return
        slot._work_aggregate = value
        push = getattr(state, "push_slot_patch", None)
        if callable(push):
            push(slot.key, ["work_aggregate"])
    except Exception:
        logger.debug("code channel board: work aggregate not published", exc_info=True)


#: Publisher answers meaning the channel was not shown the board.
_NOT_SHOWN = frozenset({"out_of_scope", "archived", "stopped", "denied"})


def _refused_word(state: Any, binding: Any) -> str:
    """Why the scope refused, as the publish's word: ``stopped`` for a Stop of the
    pass's admitted work (unsent: re-armed in a clean context, like the
    publisher's own Stop), ``out_of_scope`` when the refusal is confirmed now,
    else ``SCOPE_PENDING``.

    :func:`source.scope_refusal` classifies it; a scope that admits again by now
    was refused only in passing, so the board stays owed too.
    """
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.code_channels.board import source

    if surface.channel_stopped(room_key(binding)):
        return "stopped"
    if source.scope_refusal(state, binding) == source.SCOPE_CONFIRMED:
        return "out_of_scope"
    return SCOPE_PENDING


def clear_aggregate(state: Any, conductor_key: str) -> None:
    """Clear the conductor slot's ``work_aggregate`` (the watch has stopped following its channel)."""
    from types import SimpleNamespace

    if conductor_key:
        _publish_aggregate(state, SimpleNamespace(session_key=conductor_key), None)


def forget_unbound() -> None:
    """A channel was bound: no ledger key is known to be bound to no channel any more."""
    _unbound.clear()


async def publish(binding: Any, snapshot: Any) -> str:
    """The production board publisher the workspace service is built with.

    The Workers tab first (:func:`..tabs.publish_workers`), so the board posted
    right after can link it; then the board message, deep-linking the channel's
    own tabs (Workers, Code and each PR's) from what is recorded as ours.
    """
    from kiro_crew.slack.code_channels import surface, tabs
    from kiro_crew.slack.code_channels.board import canvas, links, publisher, source
    from kiro_crew.slack.code_channels.surface_store import get_async

    link_for = await asyncio.to_thread(links.link_builder)
    state = surface.dashboard_state()
    if snapshot is not None and not source.scope_admits(state, binding):
        # The scope was judged at the read, seconds of gh and git work ago: a
        # channel that turned shared (or a slot relinked) meanwhile gets nothing.
        # A passing refusal (session map busy, sharing not freshly read) sends
        # nothing either, but keeps the board owed (UNSENT): the re-armed pass
        # judges the scope again.
        _publish_aggregate(state, binding, None)
        return _refused_word(state, binding)
    # The sidebar's summary from the same snapshot the board shows.
    _publish_aggregate(state, binding, snapshot)
    owner = str(getattr(state, "owner_id", "") or "")
    channel = room_key(binding)  # the board's key: the channel's, or the thread's
    thread = getattr(binding, "thread", False) is True
    cancelled = False
    refused: list[bool] = []

    def admits() -> bool:
        # Asked before each write (post or edit, pin, needs-you reply).
        ok = source.scope_admits(surface.dashboard_state(), binding)
        if not ok:
            refused.append(True)
        return ok

    try:
        # A Conductor thread has no Code tab, Workers tab or PR tabs (they are
        # ``agents.conversations.*`` surfaces): only its board message.
        code = False if thread else await _code_tab_shown(binding)
        from kiro_crew.slack.code_channels.board import stops

        # A Stop from the Workers tab shows within seconds: both edit gaps are
        # skipped once for the publish that first carries it.
        # Only a stop still showing (its worker not yet on a newer turn) may
        # spend the mark; a stale overlay is dropped here and again at each render.
        snapshot = stops.reconcile(snapshot, state)
        urgent = stops.take_urgent(
            r.session_key for r in getattr(snapshot, "rows", ()) if r.stopped
        )
        linked = None
        if not thread:
            await tabs.publish_workers(
                binding, snapshot, link_for=link_for, code=code, urgent=urgent
            )
            linked = tabs.tabs_for(await get_async(channel), channel, code=code)
        if snapshot is not None and not source.scope_admits(state, binding):
            # Asked again after the Workers tab's awaits: the scope may have
            # changed since the check above.
            _publish_aggregate(state, binding, None)
            return _refused_word(surface.dashboard_state(), binding)
        if thread and snapshot is not None:
            # The channel's canvas of its Conductor work first, so the board
            # sent right after links it.
            await canvas.sync(binding, snapshot, link_for=link_for, admits=admits)
            linked = canvas.tabs(binding)
        done = await publisher.publish(
            binding,
            snapshot,
            link_for=link_for,
            owner_id=owner,
            tabs=linked,
            urgent=urgent,
            admits=admits,
        )
        if done in _NOT_SHOWN:
            # The board was refused at send time: the sidebar shows no summary
            # of a board the channel is not shown.
            _publish_aggregate(state, binding, None)
        if refused:
            word = _refused_word(surface.dashboard_state(), binding)
            if word != "out_of_scope":
                # A write of this pass (the board, its pin or a page) was refused
                # in passing or by a Stop: what it left out stays owed (UNSENT) and
                # the refresh re-arms.
                return word
        return done
    except asyncio.CancelledError:
        cancelled = True  # shutting down: nothing is re-armed
        raise
    finally:
        # A deferred edit (the per-board gap), a failed one (backoff) or a live
        # board's stamp deadline is never left stale: the channel's refresh is
        # armed again for when it may run. Taken even when the publish raised,
        # and never hiding that error. The Workers tab's own gap or backoff
        # rides the same re-arm (the sooner of the two).
        try:
            delays = [
                d
                for d in (
                    publisher.take_retry(channel),
                    tabs.take_retry(channel),
                    canvas.take_retry(channel),
                )
                if d > 0
            ]
            if delays and not cancelled:
                _schedule(channel, delay=min(delays))
        except Exception:
            logger.debug("code channel %s: board re-arm failed", channel, exc_info=True)


async def outcome_lines(binding: Any) -> list[str]:
    """The wrap-up's per-worker outcomes (``• Fix login: PR #12 merged``).

    The board this process last published for THIS binding's conductor, else a
    fresh scope-checked read filled as a refresh fills it. ``[]`` when the
    channel's scope refuses the board; the wrap-up asks the scope again right
    before it posts.
    """
    from kiro_crew.slack.code_channels import surface
    from kiro_crew.slack.code_channels.board import render, source
    from kiro_crew.slack.code_channels.workspace import core as workspace

    service = workspace.service()
    snapshot = (
        service.board(binding.team_id, binding.channel_id, session_key=binding.session_key)
        if service is not None
        else None
    )
    if snapshot is not None and not source.scope_admits(surface.dashboard_state(), binding):
        # The cache may predate the channel turning shared (or archived): the
        # wrap-up shows nothing the board itself may not show there.
        return []
    if snapshot is None:
        # The scope-checked read alone: the channel is being wrapped up, so the
        # board's publishing side effects (the sidebar aggregate, triggers) do
        # not start again for it.
        try:
            snapshot = await source.read_board(surface.dashboard_state(), binding)
            if snapshot is not None and service is not None:
                # Filled as a refresh fills it, so a worker in another
                # repository shows none of that repository's PRs here either.
                snapshot = await service.filled(binding, snapshot)
        except Exception:
            logger.debug("code channel %s: worker outcomes unreadable", binding.channel_id)
            snapshot = None
    if snapshot is None or not snapshot.rows:
        return []
    return [render.outcome_line(row) for row in snapshot.rows]


async def _code_tab_shown(binding: Any) -> bool:
    """Whether the channel's Code tab holds its diff (so a link to it lands on something)."""
    from kiro_crew.slack.code_channels.workspace import core as workspace

    service = workspace.service()
    if service is None:
        return False
    try:
        record = await asyncio.to_thread(
            service.store.get, str(binding.team_id or ""), str(binding.channel_id or "")
        )
    except Exception:
        return False
    return bool(record is not None and record.view_id and record.diff_hash)
