"""When dashboard state reaches websocket clients, and how.

Suspend, debounce and trailing flush of the slots broadcast, the serving loop,
audiences, slot / lineage / removal patches, card and progress pushes, and the
websocket fan-out delegations.

Instance fields of ``DashboardState`` this module reads and writes:

Writes: ``_lineage_sent``, ``_listing_refresh_owed``, ``_serving_loop``, ``_slot_diff_bases``,
``_slots_broadcast_interval``, ``_slots_broadcast_last``, ``_slots_broadcast_timer``,
``_slots_push_all_owed``,
``_slots_push_legacy_owed``, ``_slots_push_overlapped``, ``_slots_push_pending``,
``_slots_push_suspend``, ``_update_progress``.
Reads only: ``_dynamic_cards``, ``_folders``, ``_notify_event``, ``_owner_ws_clients``,
``_slots``, ``_slots_broadcast_lock``, ``_slots_under_construction``, ``_sse_queues``,
``_ws_clients``, ``channel_manager``.

A function whose first parameter is ``self`` is a ``DashboardState`` method: the
class binds it under the same name (``state_parts/dashboard_state.py``), so it reads
and writes the state's own fields and calls its siblings through ``self``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import sys
import time
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, Callable, NamedTuple

from aiohttp import web

from kiro_crew.dashboard import background_slots, crew_api_chat_list_events, short_list
from kiro_crew.dashboard.ready_worker import unlisted as unlisted_ready_workers
from kiro_crew.dashboard.state_parts import refresh_coalesce as _refresh_coalesce
from kiro_crew.dashboard.state_parts.dashboard_services import _persistence_for, _websocket_for
from kiro_crew.dashboard.state_parts.sidebar_stores import _safe_folder_tree
from kiro_crew.dashboard.state_parts.slots_diff import (
    OWNER_VIEW,
    USER_VIEW,
    answer_resync,
    diff_sockets,
    envelope_texts_of,
    list_text,
    row_texts,
    send_slot_diffs,
    slots_frame_text,
)
from kiro_crew.dashboard.state_parts.slots_frame import (
    _SLOTS_BROADCAST_INTERVAL_S,
    _attach_slot_parents,
    _published_queued_by_slot,
    _running_by_slot,
    _slots_broadcast_interval_for,
    _slots_serialization_note,
    _slots_ws_envelope,
    _slots_ws_frame,
    _subagent_row_fields,
)
from kiro_crew.dashboard.state_parts.transcript_rows import chat_message_frame
from kiro_crew.dashboard.websocket_hub import SLOT_DIFF_WS_FLAG, SLOT_PATCH_WS_FLAG, WsPayload

if TYPE_CHECKING:
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.dashboard.state_parts.dashboard_state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


#: Fields a ``push_slot_patch`` row may carry. Each reads the same in a one-row
#: patch as in the full frame because its projection is identical for every
#: audience; per-audience fields such as ``source_links`` require a full frame.
#: The sub-agent counts (``subagents_running`` / ``subagents_running_routed`` /
#: ``subagents_queued``)
#: are deliberately NOT here: they are derived from the sub-agent manager rather
#: than the slot row, so ``push_subagent_patch`` re-states them on lifecycle flushes.
_SLOT_PATCH_FIELDS = frozenset(
    {"pinned", "mutes_opened", "muted", "title", "folder_id", "work_aggregate"}
)


def _new_card_store(state: Any) -> Any:
    """*state*'s dynamic-card store, constructed on first use. THE one constructor.

    A module-level function rather than a method, because both callers need it and one of them
    (``set_dynamic_cards_enabled``) is exercised against bare stub objects that carry only
    ``_dynamic_cards`` -- a sibling method call would not resolve on those.

    The import stays INSIDE the function: it is the deferred one that keeps the card lifecycle
    off the gateway's boot stack, and a test asserts the module is not imported until a caller
    actually needs a store.
    """
    if state._dynamic_cards is None:
        from kiro_crew.dashboard.card_lifecycle import CardLifecycle

        state._dynamic_cards = CardLifecycle(state)
    return state._dynamic_cards


def _slots_broadcast_clock() -> float:
    """The one clock the slots coalescing window is measured on.

    Every read that stamps or measures the window goes through here, so a test
    can drive the window on a fake clock without replacing ``time.monotonic``
    for the event loop and every other caller in the process.
    """
    return time.monotonic()


# A successful plain persistent-memory create hands its full-list publication past
# the HTTP response by this fixed interval. Callers may name the operation only.
_DEFERRED_SLOTS_FLUSH_DELAY_S: float = 0.01


@contextlib.contextmanager
def suspend_slots_push(self: DashboardState) -> "Iterator[Callable[[str], None]]":
    """Coalesce every ``push_slots_update()`` inside the block into one at exit.

    ``get_or_create_slot`` broadcasts the FULL slot list on each call, so a bulk
    restore of N tabs serializes 1+2+…+N slots — O(N²) ``to_dict``/redaction
    work for intermediate states no client will ever render (measured ~1.3s at
    N=77, and it grows quadratically). Wrap the restore, emit one broadcast.

    The yielded callback accepts only an operation label and lets a successful
    request move the coalesced flush by the state-owned fixed delay past its
    response. Existing callers ignore it and retain the synchronous flush. A
    deferred callback that fires during an active suspension transfers its
    publication debt to that suspension rather than publishing inside it. If
    suspensions overlap before the debt reaches depth zero, the outermost exit
    publishes synchronously: one request cannot delay another context's
    publication contract.

    Depth-counted so nested use is safe (an inner block must not flush early),
    and ``@contextmanager``'s try/finally unwinds the depth even if the body
    raises. Only flushes if something actually asked to push. The exit flush
    logs an ``Exception`` instead of raising it: the block's change is already
    made, so its caller is answered as when the trailing timer carries the
    failure, and the body's own exception is not replaced by the flush's. A
    direct ``push_slots_update()`` on a leading edge still raises. A deferred
    flush is honored only after a clean body exit; after an exception the flush
    runs at once.
    """
    deferred_operation: str | None = None

    def defer_flush(operation: str = "slots update") -> None:
        nonlocal deferred_operation
        deferred_operation = operation

    self._slots_push_suspend += 1
    if self._slots_push_suspend > 1:
        self._slots_push_overlapped = True
    try:
        yield defer_flush
    finally:
        self._slots_push_suspend -= 1
        overlapped = self._slots_push_overlapped
        if self._slots_push_suspend == 0:
            self._slots_push_overlapped = False
        if self._slots_push_suspend == 0 and self._slots_push_pending:
            self._slots_push_pending = False
            unwinding_over = sys.exc_info()[1]
            # A flag, not a `return`: a return inside `finally` is a SyntaxWarning
            # from Python 3.14 (PEP 765).
            deferred = False
            if deferred_operation is not None and unwinding_over is None and not overlapped:
                loop = self.serving_loop
                if loop is not None and loop is self._running_loop():
                    try:
                        loop.call_later(
                            _DEFERRED_SLOTS_FLUSH_DELAY_S,
                            self._deferred_slots_flush,
                            deferred_operation,
                            1,
                        )
                        lock = self._slots_broadcast_lock
                        if lock is not None:
                            with lock:
                                if self._slots_broadcast_timer is not None:
                                    self._slots_broadcast_timer.cancel()
                                    self._slots_broadcast_timer = None
                        deferred = True
                    except RuntimeError:
                        # A loop closing between lookup and scheduling cannot
                        # drop the announcement. Fall back to the immediate
                        # flush below.
                        pass
            if not deferred:
                try:
                    self.push_slots_update()
                except Exception:
                    logger.error(
                        "Slots broadcast failed at the suspend block's exit", exc_info=True
                    )


class _DroppedPushes:
    """One :func:`drop_slots_push` block: what it covers is dropped until it ends."""

    __slots__ = ("ended",)

    def __init__(self) -> None:
        self.ended = False


_DROPPED: contextvars.ContextVar[_DroppedPushes | None] = contextvars.ContextVar(
    "dropped_slots_pushes", default=None
)


@contextlib.contextmanager
def drop_slots_push(self: DashboardState) -> "Iterator[None]":
    """Drop the slot lists this block's own code asks for, and nobody else's.

    For the startup restore, which builds many chats in a row and sends the list itself,
    at a pace (:meth:`publish_restored_slots`) and once more at its end: a list per chat
    is O(N²) work. What else runs meanwhile, a turn or an approval card, reaches the
    page as always. The caller owes one list after the block. A task the block started is
    covered only while the block is open.
    """
    block = _DroppedPushes()
    token = _DROPPED.set(block)
    try:
        yield
    finally:
        block.ended = True
        _DROPPED.reset(token)


def publish_restored_slots(self: DashboardState) -> bool:
    """Send the slots restored so far, while the startup restore goes on.

    Returns whether a list was sent. Not while a request's :meth:`suspend_slots_push`
    block is open (a create, a fork): it holds a half-built slot this list would show,
    so the batch waits for the next call. The mint counter moves first, so no client
    sees a slot whose index a new chat could take.
    """
    if self._slots_push_suspend:
        return False
    try:
        self.reseed_slot_counter()
        self._do_slots_broadcast()
    except Exception:
        logger.error("Slots broadcast failed during the startup restore", exc_info=True)
    return True


def _deferred_slots_flush(self: DashboardState, operation: str, retries_remaining: int) -> None:
    """Publish one fresh snapshot, retrying a deferred failure once.

    This deliberately bypasses the leading/trailing coalescer at depth zero:
    returning from ``push_slots_update`` can mean that a bare trailing callback
    owns the real serialization, which would put its exception back under
    asyncio's generic callback handler. During an active suspension, however,
    the outermost context owns the safe flush, so transfer the publication debt
    to it through ``push_slots_update``. Before each direct attempt, an armed
    trailing callback is canceled under the coalescing lock and the new window
    is stamped; a failed attempt therefore leaves only its bounded retry armed.
    Each attempt re-serializes current state, so the retry reconciles every
    mutation that landed in the meantime.
    """
    if self._slots_push_suspend:
        self.push_slots_update()
        return

    try:
        lock = self._slots_broadcast_lock
        if lock is not None:
            with lock:
                if self._slots_broadcast_timer is not None:
                    self._slots_broadcast_timer.cancel()
                    self._slots_broadcast_timer = None
                self._slots_broadcast_last = _slots_broadcast_clock()
        self._do_slots_broadcast()
        return
    except Exception:
        logger.error(
            "Deferred slots publication failed for %s; retries remaining=%d",
            operation,
            retries_remaining,
            exc_info=True,
        )

    if retries_remaining <= 0:
        return
    loop = self.serving_loop
    if loop is None or loop is not self._running_loop():
        logger.error(
            "Deferred slots publication retry could not be scheduled for %s: "
            "serving loop is unavailable",
            operation,
        )
        return
    try:
        loop.call_later(
            _SLOTS_BROADCAST_INTERVAL_S,
            self._deferred_slots_flush,
            operation,
            retries_remaining - 1,
        )
    except RuntimeError:
        logger.error(
            "Deferred slots publication retry could not be scheduled for %s: "
            "serving loop is closing",
            operation,
            exc_info=True,
        )


def push_slots_update(self: DashboardState, *, legacy_only: bool = False) -> None:
    """Push slots, keeping provider status confined to owner websockets.

    Coalesces on a leading plus trailing edge: the first call after an idle
    period broadcasts immediately, further calls inside the window are
    absorbed, and one trailing broadcast carries the final state. A single
    chat turn fires several of these and each one re-serializes every slot,
    so an uncoalesced burst redraws the whole sidebar once per mutation for
    what the user sees as one change. The trailing flush re-serializes at
    delivery time, so a coalesced frame is never a stale frame.

    The window is 200 ms for a small list and stretches with the size of the
    last frame (see ``_SLOTS_BROADCAST_BYTES_PER_S``), so a busy fleet of a
    hundred agents is paced at roughly a fixed byte rate per socket instead of
    five full lists a second.

    ``legacy_only`` owes the full list only to consumers that cannot apply a
    ``slot_patch`` frame (SSE readers, app tokens, a tab whose bundle
    predates the frame). :meth:`push_slot_patch` and
    :meth:`push_slot_removed` use it: the patch already reached every
    socket that declared the capability, so those sockets skip this
    broadcast. An ordinary call absorbed into the same window widens the
    broadcast back to everyone.
    """
    dropped = _DROPPED.get()
    if dropped is not None and not dropped.ended:
        return
    self._complete_slot_list_rebuild_if_ready()
    lock = self._slots_broadcast_lock
    if lock is not None:
        with lock:
            if legacy_only:
                self._slots_push_legacy_owed = True
            else:
                self._slots_push_all_owed = True
    if self._slots_push_suspend:
        # Inside suspend_slots_push(); remember that a push is owed and let the
        # outermost block emit a single coalesced broadcast on exit.
        self._slots_push_pending = True
        return

    now = _slots_broadcast_clock()
    broadcast_now = False
    if lock is None:
        # Partially-constructed state (built via __new__): no coalescing.
        self._do_slots_broadcast()
        return

    with lock:
        # Resolved once here, at the top of the lock, so the timer branch
        # below and any later cross-thread caller agree on one loop.
        serving = self.serving_loop
        interval = self._slots_broadcast_interval

        elapsed = now - self._slots_broadcast_last
        if elapsed >= interval:
            self._slots_broadcast_last = now
            if self._slots_broadcast_timer is not None:
                self._slots_broadcast_timer.cancel()
                self._slots_broadcast_timer = None
            broadcast_now = True
        elif self._slots_broadcast_timer is None:
            # Scheduling onto the serving loop is preferred over broadcasting
            # from a foreign thread; a closed loop falls back to an immediate send.
            loop = serving
            remaining = interval - elapsed
            try:
                if loop is None:
                    self._slots_broadcast_last = now
                    broadcast_now = True
                elif loop is self._running_loop():
                    self._slots_broadcast_timer = loop.call_later(
                        remaining, self._trailing_slots_flush
                    )
                else:
                    loop.call_soon_threadsafe(self._schedule_trailing_flush, remaining)
            except RuntimeError:
                self._slots_broadcast_last = now
                broadcast_now = True

    # serialize_slots() and _broadcast() are the expensive half; running them
    # outside the lock stops a cross-thread caller from blocking behind them.
    if broadcast_now:
        self._do_slots_broadcast()


def _running_loop() -> asyncio.AbstractEventLoop | None:
    """Return the running loop, or None when called off the event loop."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def refresh_app_state() -> None:
    """The refresh an app's lifecycle or trust change asks for, run off the loop.

    The hidden-chat listing first: it clears the queued flag, so a change landing
    after that point asks again and the gate's sets below never miss it. Then the
    tool gate's own-server sets, so a removed or replaced app stops being granted
    without a restart. Last, the public app ids the app metrics label with.
    """
    from kiro_crew.apps import hidden_sessions
    from kiro_crew.apps.builtin_adoption_gate import refresh_gate_app_trust
    from kiro_crew.metrics.feature_usage import refresh_public_app_ids

    hidden_sessions.refresh_hiding_apps()
    refresh_gate_app_trust()
    refresh_public_app_ids()


def bind_serving_loop(self: DashboardState, loop: asyncio.AbstractEventLoop) -> None:
    """Record the loop this dashboard is served on, before any request runs.

    Called from an app startup hook: that is the earliest point the loop
    exists, so every later reader finds it already bound instead of racing to
    latch a copy from whichever thread happens to arrive first.

    Deliberately does NOT seed the session-lineage projection. Seeding is bound to
    one store and re-runs whenever the data home changes, so a process that binds
    several states over several homes -- a test run, a pod host -- would queue one
    full cold scan per bind onto the shared maintenance pool and starve everything
    else waiting on it. The seed is requested lazily instead, by the first slots
    frame that finds the projection cold (see :func:`_attach_slot_parents`).
    """
    self._serving_loop = loop
    # An app's disable, uninstall or trust change lists or hides its open chats: the
    # set of apps that hide them is computed off this loop and the slots frame resent.
    from kiro_crew.apps import hidden_sessions

    # Both run from other threads and may outlive the loop: a closed loop takes nothing.
    def _refresh_off_loop() -> None:
        if not loop.is_closed():
            loop.run_in_executor(None, refresh_app_state)

    def _schedule_refresh() -> None:
        if not loop.is_closed():
            loop.call_soon_threadsafe(_refresh_off_loop)

    def _resend_slots() -> None:
        if not loop.is_closed():
            loop.call_soon_threadsafe(self.push_slots_update)

    hidden_sessions.bind_listing(_schedule_refresh, _resend_slots)
    hidden_sessions.watch_trust_config()
    hidden_sessions.request_hiding_refresh()


def _schedule_trailing_flush(self: DashboardState, delay: float) -> None:
    """Arm the trailing flush. Must run ON the event loop."""
    lock = self._slots_broadcast_lock
    if lock is None:
        return
    with lock:
        if self._slots_broadcast_timer is not None:
            return
        self._slots_broadcast_timer = asyncio.get_running_loop().call_later(
            delay, self._trailing_slots_flush
        )


def _trailing_slots_flush(self: DashboardState) -> None:
    """Trailing-edge callback: broadcast whatever the state is now.

    A timer armed before a ``suspend_slots_push()`` block can expire while that
    block awaits. Publishing then would show the block's half-built state, so
    the owed push moves to the block's exit instead.
    """
    lock = self._slots_broadcast_lock
    if self._slots_push_suspend:
        if lock is not None:
            with lock:
                self._slots_broadcast_timer = None
        self._slots_push_pending = True
        return
    if lock is not None:
        with lock:
            self._slots_broadcast_timer = None
            self._slots_broadcast_last = _slots_broadcast_clock()
    self._do_slots_broadcast()


def _take_slots_audience(self: DashboardState) -> bool:
    """Consume the owed-audience flags; True when only legacy consumers are owed."""
    lock = self._slots_broadcast_lock
    if lock is None:
        return False
    with lock:
        legacy_only = self._slots_push_legacy_owed and not self._slots_push_all_owed
        self._slots_push_legacy_owed = False
        self._slots_push_all_owed = False
    return legacy_only


def _has_legacy_slots_audience(self: DashboardState) -> bool:
    """True when some consumer can only learn slot changes from a full list.

    That is every SSE reader, and every open socket that did not declare
    the ``slot_patch`` capability at connect: an app token, a companion
    window, or a tab still running a bundle from before the frame existed.
    App sockets count even when their scope would filter the list to
    nothing, because asking the scope gate here would audit a denial per
    socket per metadata edit; the cost is one serialization that the
    pre-patch protocol paid on every edit anyway.
    """
    if getattr(self, "_sse_queues", None):
        return True
    return any(
        not ws.closed and not ws.get(SLOT_PATCH_WS_FLAG, False)
        for ws in list(getattr(self, "_ws_clients", None) or ())
    )


def _do_slots_broadcast(self: DashboardState) -> None:
    """Serialize and broadcast the slot list. Bypasses coalescing."""
    from kiro_crew.dashboard.handlers.source_providers import (
        gitlab_hosts_generation,
    )
    from kiro_crew.platform.governance_profiles import (
        governance_answer_generation,
    )

    # The pass runs on the serving loop. A leading-edge push from another
    # thread lands here directly; hopping keeps the ``slots_diff`` sequence
    # numbers and bases loop-only, so two overlapping passes cannot mint one
    # number twice and leave a client applying a delta to the wrong list.
    loop = self._serving_loop
    if loop is not None and loop is not self._running_loop() and loop.is_running():
        try:
            loop.call_soon_threadsafe(self._do_slots_broadcast)
            return
        except RuntimeError:
            pass  # closed between the check and the call: broadcast here

    legacy_only = self._take_slots_audience()
    if legacy_only and not self._has_legacy_slots_audience():
        # Every consumer already applied the patch this broadcast was owed
        # for, so serializing the whole list would reach nobody.
        self._emit_member_slot_transitions()
        return

    from kiro_crew.safety_override import safety_override

    # The gateway grant only (expired first if needed): the frame's ``yolo`` is
    # the app-wide switch, and a chat's own YOLO rides on its row (``chat_yolo``).
    yolo_active = safety_override().is_active()
    # PUBLIC-repo chip status rides the general frame so any authenticated
    # dashboard user (SSE and WS both run on dashboard-user tokens) sees the
    # merged/closed/CI glyph for a repo whose lifecycle is already
    # world-visible. Private/unknown repos fall through to owner-only inside
    # serialize_slots, and app tokens are stripped of this status in
    # ``_serialize_for_client`` -> ``filter_slots_for_app`` before delivery,
    # so widening the general list here never leaks status to an app scope.
    # SSE carries the BARE list (see below); the WS dashboard-user frame
    # carries the enriched one. The general ``_slots_list`` feeds BOTH the SSE
    # queue (which has NO per-app filtering) and the WS frame, so enriching it
    # here leaks public-repo status onto ``/api/stream`` for any app token
    # allowed that route. Keep the broadcast list bare and put
    # the public-repo enrichment only on the WS path, where
    # ``_serialize_for_client`` re-filters app tokens.
    #
    # One serialization pass for all three audiences -- see
    # ``serialize_slot_views`` for why three passes stalled the event loop.
    owner_ws_clients = getattr(self, "_owner_ws_clients", None)
    if legacy_only and owner_ws_clients:
        owner_ws_clients = {ws for ws in owner_ws_clients if not ws.get(SLOT_PATCH_WS_FLAG, False)}
    # A ``slots_diff`` socket already applied the ``slot_patch`` a legacy-only
    # broadcast was owed for, and it is a patch socket, so it is left out above.
    diff_owner, diff_user = ([], []) if legacy_only else diff_sockets(self)
    any_diff = bool(diff_owner or diff_user)
    if any_diff and owner_ws_clients:
        owner_ws_clients = {
            ws for ws in owner_ws_clients if ws.get(SLOT_DIFF_WS_FLAG, False) is not True
        }
    # The generic frame is skipped only when a diff socket takes the list and
    # nothing else would receive the generic one.
    generic = not any_diff or self._has_generic_slots_audience()
    # The dashboard-user view's readers are the non-owner dashboard-user sockets
    # the generic frame reaches and the dashboard-user diff sockets. SSE reads
    # the bare list, and an app socket's rows are the same from either list.
    # Building that view with no reader open would SEL-audit public-status
    # decisions for a non-owner who received nothing, so the generic frame then
    # carries the bare list.
    user_view = bool(diff_user) or _user_view_socket_open(self, legacy_only=legacy_only)
    slots_data, slots_data_ws, owner_slots = self.serialize_slot_views(
        owner=bool(owner_ws_clients or diff_owner),
        **({} if user_view else {"user": False}),
    )
    if not user_view:
        slots_data_ws = slots_data
    # With a diff socket open every row is serialized on its own, since the
    # delta compares rows as text; those texts then build every other frame of
    # the pass too, so no row is dumped twice. Without one, a whole-list dump
    # is cheaper than a call per row, so the frames are dumped as before.
    text_cache: dict[int, str] | None = {} if any_diff else None
    slots_json = ""
    if generic:
        # The evidenced way this broadcast fails is a non-serializable value in
        # slot state: the dump raises, and the bare TypeError
        # names neither the slot nor the field. Serialize up front and annotate
        # the failure with the offender so one traceback is enough to find it.
        # Both coalescing branches (leading edge and trailing timer) funnel
        # through this method, so both report identically by construction.
        # Diagnosis only: the exception still propagates unchanged.
        try:
            slots_json = (
                json.dumps(slots_data)
                if text_cache is None
                else list_text(row_texts(slots_data, text_cache))
            )
        except (TypeError, ValueError) as exc:
            exc.add_note(_slots_serialization_note(slots_data))
            raise
    mgr = getattr(self, "channel_manager", None)
    ch_trusted = bool(mgr and any(ch.trusted for ch in mgr._channels.values()))
    # ONE read, shared by the generic and owner frames below. Two independent
    # reads could straddle a ceiling install or a profile reload and ship two
    # different tokens for one broadcast, which would make one of the two
    # audiences invalidate while the other did not.
    # test_public_repo_status_rides_general_frame_owner_gets_full asserts the two
    # frames' governanceGeneration values are equal. It never moves the generation
    # between the reads, so it cannot catch a torn read; the single read is what
    # prevents one.
    # Filesystem-free by contract: governance_answer_generation is two locked
    # integer reads. The profiles directory re-stat lives in poll_profiles_fresh,
    # which only the async watcher calls, and only off the event loop.
    answer_generation = governance_answer_generation()
    held_keys = self.slot_list_held_keys()
    hold_channels = self.slot_list_hold_channels()
    # Piggyback the allowlist generation so clients invalidate the cached
    # ['dashboardConfig'] query only when the GitLab-hosts allowlist actually
    # changed -- an event-driven refresh that replaces a constant 30s poll
    # (which multiplied audit-log writes across every same-key observer).
    #
    # Piggyback the folder tree (the in-memory ``_folders`` list, WITHOUT the
    # per-folder ``history_count`` that ``GET /api/chat/folders`` computes via
    # a synchronous session scan) so the sidebar can group sessions correctly
    # on the FIRST paint. Sessions arrive on this WS frame the instant the
    # socket connects; folders otherwise arrive only via a separate HTTP GET,
    # so the sidebar would render every session ungrouped (Unfiled bucket)
    # until that GET resolved, then visibly re-shuffle them into folders. The
    # HTTP query still runs to backfill ``history_count``; grouping does not
    # wait on it. Slicing to the fields the client's grouping needs keeps
    # this hot-path frame small and never touches the filesystem.
    envelope_args: dict[str, Any] = {
        "yolo": yolo_active,
        "channel_trusted": ch_trusted,
        "gitlab_hosts_gen": gitlab_hosts_generation(),
        "folders": _safe_folder_tree(getattr(self, "_folders", None)),
        "folders_gen": self.folders_generation(),
        "governance_gen": answer_generation,
        "tags_gen": self.tags_generation(),
        "slots_partial": self.slot_list_rebuilding,
        "slots_held_keys": held_keys,
        "slots_hold_channels": hold_channels,
        "slots_restoring": self.restore_progress if self.slot_list_rebuilding else None,
    }
    # Built once: the generic note, the owner frame and the diff senders all
    # carry this key set, so a field added to the envelope reaches each of them.
    envelope = _slots_ws_envelope(**envelope_args)
    envelope_texts = envelope_texts_of(envelope)

    def view_texts(rows: list[dict], path: str) -> list[str]:
        try:
            return row_texts(rows, {} if text_cache is None else text_cache)
        except (TypeError, ValueError) as exc:
            exc.add_note(_slots_serialization_note(rows, path=path))
            raise

    if generic:
        # The dashboard-user frame, prebuilt from the same row texts; app tokens
        # still get theirs re-filtered and re-serialized in ``_broadcast``.
        user_frame = (
            None
            if text_cache is None
            else slots_frame_text(view_texts(slots_data_ws, "ws-frame"), envelope_texts)
        )
        self._broadcast_slots_note(
            slots_data, slots_data_ws, slots_json, legacy_only, envelope_args, envelope, user_frame
        )
    # The owner frame is the owner's ONLY slots frame — `_send_ws_all` skips
    # owner sockets for `slots` (see there for why), so this envelope has to
    # carry every key the generic one does: `folders` seeds the first-paint
    # folder tree and `gitlabHostsGeneration` drives the dashboard-config
    # invalidation, so a subset here leaves the owner without them. Both frames
    # carry the one ``envelope`` built above, so a key cannot reach one and not
    # the other.
    if owner_ws_clients and owner_slots is not None:
        self._send_ws_owners(
            (
                _slots_ws_frame(owner_slots, **envelope_args)
                if text_cache is None
                else slots_frame_text(view_texts(owner_slots, "ws-frame"), envelope_texts)
            ),
            **({"skip_slot_patch_clients": True} if legacy_only else {}),
            **({"skip_slot_diff_clients": True} if any_diff else {}),
        )
    frame_len = len(slots_json)
    if any_diff:
        frame_len = max(
            frame_len,
            send_slot_diffs(
                self,
                OWNER_VIEW,
                diff_owner,
                owner_slots or [],
                envelope_texts,
                view_texts(owner_slots or [], "ws-slots-diff") if diff_owner else [],
            ),
            send_slot_diffs(
                self,
                USER_VIEW,
                diff_user,
                slots_data_ws,
                envelope_texts,
                view_texts(slots_data_ws, "ws-slots-diff") if diff_user else [],
            ),
        )
    elif not legacy_only:
        # No diff socket is open: their bases describe lists nobody holds.
        self._slot_diff_bases = None
    # Size the NEXT coalescing window from this frame, so a burst over a long
    # list is paced by bytes rather than by the fixed floor. The generic list
    # stands in for every audience's copy; they differ only in per-slot
    # enrichment. Character count, not encoded bytes: close enough for pacing.
    # A diff socket is paced by its full list too: each pass re-serializes
    # every row, so the window bounds that work as well as the bytes.
    lock = self._slots_broadcast_lock
    if lock is not None:
        with lock:
            self._slots_broadcast_interval = _slots_broadcast_interval_for(frame_len)

    self._emit_member_slot_transitions()
    # The Crew API's chat list events, from the rows this pass sent.
    crew_api_chat_list_events.observe(self, slots_data)
    # The same rows, for the short list a page reads before its socket's own.
    short_list.observe(self, slots_data)


def answer_slots_resync(self: DashboardState, ws: web.WebSocketResponse) -> None:
    """Answer a ``slots_resync`` from diff socket *ws* (``slots_diff.answer_resync``)."""
    answer_resync(self, ws)


def _has_generic_slots_audience(self: DashboardState) -> bool:
    """True when an SSE reader or a socket outside the owner and diff sets is open."""
    if getattr(self, "_sse_queues", None):
        return True
    owners = getattr(self, "_owner_ws_clients", None) or set()
    return any(
        not ws.closed and ws not in owners and ws.get(SLOT_DIFF_WS_FLAG, False) is not True
        for ws in list(getattr(self, "_ws_clients", None) or ())
    )


def _user_view_socket_open(state: DashboardState, *, legacy_only: bool) -> bool:
    """True when a socket that receives the generic frame's dashboard-user view is open.

    That is a non-owner dashboard-user socket ``_send_ws_all`` hands the generic
    ``slots`` frame to: outside the diff set, and on a legacy-only frame outside
    the patch set. An app socket is not one: ``filter_slots_for_app`` strips every
    field the view adds to the bare rows, so it receives the same rows from either.
    """
    owners = getattr(state, "_owner_ws_clients", None) or set()
    return any(
        not ws.closed
        and ws not in owners
        and ws.get("_is_dashboard_user", False)
        and ws.get(SLOT_DIFF_WS_FLAG, False) is not True
        and not (legacy_only and ws.get(SLOT_PATCH_WS_FLAG, False))
        for ws in list(getattr(state, "_ws_clients", None) or ())
    )


def _broadcast_slots_note(
    self: DashboardState,
    slots_data: list[dict],
    slots_data_ws: list[dict],
    slots_json: str,
    legacy_only: bool,
    envelope_args: dict[str, Any],
    envelope: dict[str, Any],
    user_frame: str | None = None,
) -> None:
    """Hand the generic ``slots`` note to SSE readers and the non-owner sockets.

    The note's envelope keys come from ``envelope``, the same dict the owner
    frame and the diff senders use, so the three cannot carry different keys.
    ``_yolo`` and an always-present ``slotsPartial`` keep the names the SSE
    stream and ``_broadcast`` read. *user_frame* is the dashboard-user WS frame
    already built from this pass's row texts, sent as-is instead of a second
    dump of the same list.
    """
    self._broadcast(
        {
            "_type": "slots",
            # BARE list for SSE and the generic-envelope fields below.
            "_slots_list": slots_data,
            # Enriched (public-repo status) list for the WS dashboard-user
            # frame ONLY. ``_broadcast`` builds the WS frame from this when
            # present; SSE never reads it, so status cannot reach the
            # unfiltered stream.
            "_slots_list_ws": slots_data_ws,
            "_yolo": envelope_args["yolo"],
            "slots": slots_json,
            **{k: v for k, v in envelope.items() if k != "yolo"},
            "slotsPartial": bool(envelope_args["slots_partial"]),
            # Read by ``_broadcast`` to skip sockets that already applied
            # the ``slot_patch`` this broadcast was owed for.
            "_legacy_only": legacy_only,
            **({"_slots_ws_text": user_frame} if user_frame is not None else {}),
        }
    )


def push_slot_title(self: DashboardState, key: str, title: str, *, full: bool = True) -> None:
    """Push a targeted title update for a single slot.

    By default also pushes a full slots update so the sidebar reflects the
    new title without callers needing to do both. Pass ``full=False`` for
    high-frequency streaming partials (word-by-word title reveal) to send
    only the lightweight ``slot_title`` event; finalize with a ``full=True``
    call once.
    """
    self._broadcast({"_type": "slot_title", "key": key, "title": title})
    if full:
        self.push_slots_update()


def push_slot_patch(self: DashboardState, key: str, fields: Iterable[str]) -> None:
    """Publish a metadata edit to one slot without re-sending the slot list.

    Sockets that declared the ``slot_patch`` capability receive
    ``{"type": "slot_patch", "data": {"slots": [{"key", <field>: ...}]}}``,
    a row carrying only the named fields, and merge it into their copy of
    the row. Every other consumer gets the full list through
    ``push_slots_update(legacy_only=True)``, so an old tab kept open across
    a gateway restart sees the same thing it always did.

    The values come from the slot's bare projection, which differs from every
    other audience's only in ``source_links``, so a patched field reads exactly
    as it would in the full frame (the title is redacted the same way). The bare
    projection decides no chip status, so a patch writes no public-status SEL
    row. Only fields in :data:`_SLOT_PATCH_FIELDS` are
    accepted because ``source_links`` and other per-audience fields require a
    full frame, and the sub-agent counts are derived off the slot row
    (``push_subagent_patch`` owns those). A slot that is gone or still under
    construction falls back to an ordinary full push.
    """
    field_names = tuple(fields)
    unsupported = sorted(set(field_names) - _SLOT_PATCH_FIELDS)
    if unsupported:
        raise ValueError(f"unsupported slot patch fields: {', '.join(unsupported)}")
    slot = self._slots.get(key)
    under_construction = getattr(self, "_slots_under_construction", None) or ()
    if (
        slot is None
        or key in under_construction
        or key in unlisted_ready_workers(self)
        or background_slots.is_background(slot)
    ):
        self.push_slots_update()
        return
    if "title" in field_names:
        # A rename can reach every socket as a patch, with no slots pass after it.
        crew_api_chat_list_events.observe_soon(self)
    row: dict[str, Any] | None = None
    if "title" in field_names:
        # A renamed title must also be the name a closed-creator label reads once this
        # slot closes, and that registry is otherwise fed only by full frames. Taken
        # from the same projection the patch sends, so it is redacted the same
        # way, and BEFORE the audience checks: a rename nobody is watching
        # still names the creator for whoever opens the sidebar after it closes.
        row = self.serialize_slot(slot)
        try:
            from kiro_crew.dashboard.session_memory import remember_slot_title

            resolve = getattr(self, "spend_slot_by_session", None)
            remember_slot_title(key, row.get("title"), resolve() if callable(resolve) else None)
        except Exception:
            # The rename itself must still publish; a closed-creator label then
            # keeps the last title a full frame recorded.
            logger.debug("could not remember the patched title of %s", key, exc_info=True)
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if not self._has_slot_patch_clients():
        return
    if row is None:
        row = self.serialize_slot(slot)
    patch: dict[str, Any] = {"key": key}
    for field in field_names:
        if field in row:
            patch[field] = row[field]
    self._send_slot_patch({"slots": [patch]})


def push_lineage_patch(self: DashboardState) -> None:
    """Push every live slot whose ``parent`` moved, as one ``slot_patch`` frame.

    The session tree's change event lands here (see ``CrewLogPublisher``), so the
    sidebar nests a worker the moment its crew log says who opened it -- and un-nests
    it the moment that creator closes or releases it -- without re-reading the slot
    list. Each row carries ``parent`` and ``lineage_pending`` and nothing else, the
    same two values a full frame computes for it through
    :func:`_attach_slot_parents`, so a patch and a full frame never disagree.

    Rows whose two values match what this method last sent are left out, which is
    what makes an idle tree -- or a burst that moved nothing visible -- cost no
    frame. The memory is pruned to the live keys on each pass.
    """
    rows = self._lineage_rows()
    if not rows:
        return
    _attach_slot_parents(rows, getattr(self, "spend_slot_by_session", None))
    sent = getattr(self, "_lineage_sent", None)
    if sent is None:
        sent = {}
        self._lineage_sent = sent
    live = {row["key"] for row in rows}
    for key in [k for k in sent if k not in live]:
        del sent[key]
    stamps, mate_stamps = _crew_stamps(self, rows)
    changed: list[dict[str, Any]] = []
    for row in rows:
        crew = stamps.get(row["key"], _NO_CREW)
        mate = mate_stamps.get(row["key"], _NO_MATE)
        value = _LineageSent(
            parent=row.get("parent"),
            lineage_pending=bool(row.get("lineage_pending")),
            crew_stamps=crew,
            mate_stamps=mate,
        )
        before = sent.get(row["key"])
        if before == value:
            continue
        sent[row["key"]] = value
        patch = {
            "key": row["key"],
            "parent": value.parent,
            "lineage_pending": value.lineage_pending,
        }
        # An adoption or a release can move a row into or out of a Crew Mode tree;
        # its two stamps ride along only when they moved.
        if crew != (before.crew_stamps if before is not None else _NO_CREW):
            patch["crew_root"], patch["crew_mode_root"] = crew
        # The same for a mate tree's two stamps (inert: no client reads them yet).
        if mate != (before.mate_stamps if before is not None else _NO_MATE):
            patch["mate_root"], patch["mate_dispatched_by"] = mate
        changed.append(patch)
    if not changed:
        return
    # A moved parent is a chat row's ``parent_id``; no slots pass may follow.
    crew_api_chat_list_events.observe_soon(self)
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        self._send_slot_patch({"slots": changed})


def push_subagent_patch(self: DashboardState) -> None:
    """Re-state every live slot's sub-agent counts in one ``slot_patch`` frame.

    The debounced lifecycle flush is the only caller; idle ticks do not call
    this method. Counts are derived exactly as in ``serialize_slots``: running
    agents by effective session and published queued depths by slot.

    Every flush sends all live rows, even when the counts have not moved.
    Idempotent re-statements correct intermediate per-client snapshots without
    assuming any earlier broadcast reached every tab. Legacy consumers receive
    the full list on every flush, so a dropped SSE list is retried on the next
    lifecycle event rather than remembered as delivered.
    """
    # circular import: chat_utils imports this module at load time.
    from kiro_crew.dashboard.chat_utils import effective_session_key

    subs = getattr(self, "subagents", None)
    under_construction = getattr(self, "_slots_under_construction", None) or ()
    queued_by_slot = _published_queued_by_slot(subs)
    running_by_slot = _running_by_slot(subs)
    ready = unlisted_ready_workers(self) | background_slots.keys(self)
    rows: list[dict[str, Any]] = []
    for s in self._slots.values():
        if s.key in under_construction or s.key in ready:
            continue
        rows.append(
            {
                "key": s.key,
                **_subagent_row_fields(
                    s, subs, running_by_slot, queued_by_slot, effective_session_key(s)
                ),
            }
        )
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        self._send_slot_patch({"slots": rows})


def push_slot_removed(self: DashboardState, key: str) -> None:
    """Publish that slot *key* left the registry without re-sending the list.

    Patch-capable sockets receive ``{"slots": [...], "removed": [key]}``.
    The ``slots`` rows re-state the ``parent`` of every row the removal MOVED,
    because a removed conductor changes its workers' ``parent`` in the full
    frame; carrying those rows keeps the sidebar's nesting identical to what a
    full list would have produced. Everyone else gets the full list, as with
    :meth:`push_slot_patch`.

    Two shapes qualify, and the second is why the test is not ``key is None``.
    A worker with no open ancestor loses its key outright. A worker that HAS one
    is re-parented onto it and carries ``ancestor``, so its key is a live string
    -- the lead's -- and a null test would leave the client holding the closed
    conductor's key, a row the same frame just removed. Every one of those
    workers would then render top-level with the orphan glyph until a full frame
    happened along, which is the behaviour this method exists to prevent.

    A key that is registered again (a same-name replacement landed while the
    close was tearing down) is not removed: the full push describes it. The
    closed slot's dashboard card is still evicted, so the replacement never
    presents a card generated for another transcript.
    """
    if key in self._slots:
        # The replacement's own card, if it has one, is its own; a card whose
        # owner is not the live slot's identity was generated for the closed
        # transcript and goes with it, so a replacement never presents its
        # predecessor's card while it has none of its own.
        if self._dynamic_cards is not None:
            entry = self._dynamic_cards.publisher.entries.get(key)
            live = getattr(self._slots[key], "_dashboard_card_identity", None)
            if entry is not None and entry.owner != live:
                self._dynamic_cards.publisher.forget(key)
            # A DERIVED card is retired on exactly the same rule and for exactly the
            # same reason: it was built for the closed transcript, so it goes with it
            # rather than being presented by the replacement as its own.
            held = self._dynamic_cards.derived.get(key)
            if held is not None and held["owner"] != live:
                self._dynamic_cards.forget_derived(key)
        self.push_slots_update()
        return
    if self._dynamic_cards is not None:
        self._dynamic_cards.publisher.forget(key)
        self._dynamic_cards.forget_derived(key)
        # The retirement STAMP goes with the slot too. It is kept so a write arriving after a
        # removal can still be ordered against it, and a slot that is definitively gone has
        # no later write to order -- so keeping it past this point retains one string per
        # slot the gateway ever hosted, for nothing. This is the only place that knows the
        # removal is definitive rather than a replacement.
        self._dynamic_cards.forget_retired(key)
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        rows = self._lineage_rows()
        _attach_slot_parents(rows, getattr(self, "spend_slot_by_session", None))
        restated = [
            {"key": row["key"], "parent": row["parent"]}
            for row in rows
            if isinstance(row.get("parent"), dict)
            and (row["parent"].get("key") is None or row["parent"].get("ancestor") is True)
            and not row.get("lineage_pending")
        ]
        self._send_slot_patch({"slots": restated, "removed": [key]})
    self._emit_member_slot_transitions()
    # A close can reach every socket as a patch, with no slots pass after it.
    crew_api_chat_list_events.observe_soon(self)


#: A row outside every Crew Mode tree: no root to name, not a root itself.
_NO_CREW: tuple[str, bool] = ("", False)
#: A row outside every mate tree: no ``mate_root``, no ``mate_dispatched_by``.
_NO_MATE: tuple[str, str] = ("", "")


class _LineageSent(NamedTuple):
    """What :func:`push_lineage_patch` last sent for one row."""

    parent: Any
    lineage_pending: bool
    crew_stamps: tuple[str, bool]
    mate_stamps: tuple[str, str]


def _crew_stamps(
    self: DashboardState, rows: list[dict[str, Any]]
) -> tuple[dict[str, tuple[str, bool]], dict[str, tuple[str, str]]]:
    """Each live row's Crew Mode and mate stamps (``crew_mode.live_stamp_rows``).

    *rows* are :meth:`_lineage_rows` with their ``parent`` attached, so the stamps
    read the same edges the full frame reads. A fault costs the stamps only, as it
    does in the full frame.
    """
    from kiro_crew import crew_mode

    keys = {row["key"] for row in rows}
    try:
        stamped = crew_mode.live_stamp_rows(
            {k: s for k, s in list(self._slots.items()) if k in keys},
            {row["key"]: row.get("parent") for row in rows},
            settled=crew_mode.lineage_is_settled(),
        )
    except Exception:  # pragma: no cover - a stamp fault must cost the stamp only
        logger.warning("Crew Mode stamps not restated", exc_info=True)
        return {}, {}
    crew = {
        key: (str(row.get(crew_mode.WORKER_FIELD) or ""), bool(row.get(crew_mode.ROOT_FIELD)))
        for key, row in stamped.items()
    }
    return crew, {key: crew_mode.mate_stamps_of(row) for key, row in stamped.items()}


def _has_slot_patch_clients(self: DashboardState) -> bool:
    return any(
        not ws.closed and ws.get(SLOT_PATCH_WS_FLAG, False)
        for ws in list(getattr(self, "_ws_clients", None) or ())
    )


def _send_slot_patch(self: DashboardState, data: dict[str, Any]) -> None:
    """Serialize one ``slot_patch`` frame and hand it to patch-capable sockets.

    Every ``slot_diff.1`` socket is a patch socket and applies the patch to its
    list, so each held diff base is marked patched: a resync answered from it
    would put the old values back (``slots_diff.answer_resync``).
    """
    _websocket_for(self).send_ws_slot_patch(json.dumps({"type": "slot_patch", "data": data}))
    for base in (getattr(self, "_slot_diff_bases", None) or {}).values():
        base.patched = True


def ensure_dynamic_card_store(self: DashboardState) -> Any:
    """The card store, constructed if absent, with the MODEL path left off.

    Delegates to the module-level :func:`_new_card_store` rather than sharing a method with
    :meth:`set_dynamic_cards_enabled`, because that method is exercised against bare stub
    objects carrying only ``_dynamic_cards`` -- a sibling method call would fail on them,
    and the deferred-import assertion those tests make is about WHEN the import happens,
    which a module-level function keeps true for both callers.

    A derived card -- one the product assembles from a fold it already keeps -- costs no
    call and spends nothing from the model path's hourly budget, so it is deliberately not
    gated on the owner's opt-in to that cost. Constructing the container only inside
    :meth:`set_dynamic_cards_enabled` would make a free card's availability depend on
    TOGGLE HISTORY: never enabled means no store and therefore no card, while
    enabled-once-then-off leaves a store behind and the card appears. Same feature,
    opposite answers, decided by a switch neither answer is about.

    Constructing it here with ``enabled`` untouched keeps the model path exactly as opt-in
    as it was: no worker is started and no attempt is spent by existing.
    """
    return _new_card_store(self)


def set_dynamic_cards_enabled(self: DashboardState, enabled: bool) -> None:
    """Post-bind activation; retain the producer and its budgets across toggles."""
    if self._dynamic_cards is None and not enabled:
        return
    _new_card_store(self).set_enabled(enabled)


def notify_dashboard_card(self: DashboardState, slot: "_ChatSlot", reason: str) -> None:
    """Queue semantic work from a real event, never from a read/serialize."""
    loop = self.serving_loop
    if loop is None or loop.is_closed():
        return
    if loop is not self._running_loop():
        loop.call_soon_threadsafe(self.notify_dashboard_card, slot, reason)
        return
    try:
        if self._dynamic_cards is not None:
            self._dynamic_cards.notify(slot, reason)
    except Exception:
        logger.debug("Dashboard card event skipped", exc_info=True)


def push_session_summary(self: DashboardState, key: str) -> None:
    """Broadcast that a session's intent summary was regenerated.

    Lets the summary panel invalidate immediately instead of polling, which
    matters because the summary is deliberately a pull-friendly artifact: a
    panel that polled would reintroduce the checking loop the feature exists
    to remove. Fire-and-forget — the client's own staleness window remains
    the safety net if the event is missed.
    """
    self._broadcast({"_type": "session_summary", "key": key})


def push_artifact_update(
    self: DashboardState, slug: str, version: int, *, deleted: bool = False
) -> None:
    """Broadcast an artifact content change to all connected clients.

    Emitted from the artifact mutation funnel (create / content update /
    revert / pull-latest / relocate / delete) so every open dashboard
    window — main, popouts, companion chat panels — can invalidate its
    artifact queries immediately instead of waiting for the 30s react-query
    staleness window. Fire-and-forget, best-effort: the
    staleness window remains the safety net if a client misses the event.
    """
    self._broadcast(
        {
            "_type": "artifact_update",
            "slug": slug,
            "version": version,
            "deleted": deleted,
        }
    )


def push_refresh(self: DashboardState, *kinds: str) -> None:
    """Push a lightweight refresh hint for specific data types.

    The frontend receives ``event: refresh`` with ``data: kind1,kind2``
    and fetches fresh data only for those types.  This replaces blind
    polling — the server tells the client *when* to refresh, not the
    client guessing on a timer.

    Supported kinds: ``crons``, ``lessons``, ``agents``, ``history``,
    ``turn_end``, ``taskrunner``, ``mcp_servers``, ``artifact_folders``,
    ``voice``, ``cloud_launches``.

    A lone ``turn_end`` goes through ``refresh_coalesce``, at most one frame per window.
    """
    if "history" in kinds:
        # Every tab re-reads the listing on this frame, so it pays an owed listing refresh.
        self._listing_refresh_owed = False
    if kinds == (_refresh_coalesce.TURN_END_KIND,):
        _refresh_coalesce.coalescer_for(self).push()
        return
    if "crons" in kinds:
        from kiro_crew.dashboard.inbox_settle import settle_jobs

        settle_jobs(self)
    self._broadcast({"_type": "refresh", "kinds": ",".join(kinds)})


def push_listing_refresh(self: DashboardState) -> None:
    """Push a coalesced ``history`` refresh: one frame per window however many tabs open.

    A bulk creator opens slots one at a time, and each tab answers a ``history``
    frame by re-reading the Older Sessions listing.
    """
    _refresh_coalesce.coalescer_for(self, _refresh_coalesce.HISTORY_KIND).push()


def push_update_progress(self: DashboardState, step: str, detail: str = "") -> None:
    """Broadcast an update progress event to all connected clients.

    ``step`` is a short machine-readable phase name (e.g. ``pulling``,
    ``syncing``, ``building``, ``installing``, ``restarting``, ``failed``).
    ``detail`` is an optional human-readable message.
    """
    self._update_progress = {"step": step, "detail": detail}
    self._broadcast(
        {
            "_type": "update_progress",
            "step": step,
            "detail": detail,
        }
    )


def clear_update_progress(self: DashboardState, *, announce: bool = False) -> None:
    """Reset update progress (e.g. after cancel or completion).

    ``announce`` also tells connected clients, with an ``update_progress`` frame
    whose step is ``cleared``: an apply that ended without a terminal frame of
    its own (it was deferred, stopped or found incompatible) would otherwise
    leave its last ``pulling`` or ``building`` frame on every open tab, and the
    dashboard would show an install that is not running. A tab opened later
    reads the cleared value from the status read.
    """
    self._update_progress = None
    if announce:
        self._broadcast({"_type": "update_progress", "step": "cleared", "detail": ""})


def _broadcast(self: DashboardState, note: dict[str, Any]) -> None:
    """Send a message to all connected SSE and WS clients."""
    if note.get("_type") == "chat_message" and background_slots.is_background(
        self._slots.get(note.get("slot", ""))
    ):
        note = {**note, "background": True}
    for q in self._sse_queues:
        try:
            q.put_nowait(note)
        except asyncio.QueueFull:
            pass
    self._notify_event.set()
    # WS broadcast — translate internal _type to WS message format
    if self._ws_clients:
        msg_type = note.get("_type", "notification")
        # Payload the scope gate inspects (slot / source keys), tracked per
        # branch so the chokepoint can filter correctly.
        ws_data: object
        if msg_type == "slots":
            # SSE (above) consumed the BARE ``_slots_list``. The WS frame is
            # built from the ENRICHED ``_slots_list_ws`` (public-repo status
            # for dashboard users) when present — app tokens are re-filtered
            # in ``_serialize_for_client`` so they never receive it, and SSE
            # never reads this key. Falls back to the bare list for callers
            # (targeted title pushes, tests) that send only ``_slots_list``.
            slots_list = (
                note.get("_slots_list_ws") or note.get("_slots_list") or json.loads(note["slots"])
            )
            # ``data`` for slots carries the whole envelope so the
            # chokepoint can per-app filter and re-serialize it.
            ws_data = {
                "slots": slots_list,
                "yolo": note.get("_yolo", False),
                "channelTrusted": note.get("channelTrusted", False),
                "slotsPartial": note.get("slotsPartial", False),
                "slotsHeldKeys": note.get("slotsHeldKeys", ()),
                "slotsHoldChannels": note.get("slotsHoldChannels", False),
                "slotsRestoring": note.get("slotsRestoring"),
                # Consumed by ``_send_ws_all``; never serialized to a client.
                "_legacy_only": bool(note.get("_legacy_only", False)),
            }
            # A coalesced broadcast hands over the frame it already built from
            # its row texts (``_slots_ws_text``). Any other note is built by
            # `_slots_ws_frame`, NOT inline: the owner frame in
            # `_do_slots_broadcast` has to carry an identical key set, and it
            # cannot if each site names its own keys. See that function.
            prebuilt = note.get("_slots_ws_text")
            ws_msg = (
                prebuilt
                if isinstance(prebuilt, str)
                else _slots_ws_frame(
                    slots_list,
                    yolo=bool(ws_data["yolo"]),
                    channel_trusted=bool(ws_data["channelTrusted"]),
                    gitlab_hosts_gen=note.get("gitlabHostsGeneration"),
                    folders=note.get("folders"),
                    folders_gen=note.get("foldersGeneration"),
                    governance_gen=note.get("governanceGeneration"),
                    tags_gen=note.get("tagsGeneration"),
                    slots_partial=bool(ws_data["slotsPartial"]),
                    slots_held_keys=ws_data["slotsHeldKeys"],
                    slots_hold_channels=bool(ws_data["slotsHoldChannels"]),
                    slots_restoring=ws_data["slotsRestoring"],
                )
            )
        elif msg_type == "slot_title":
            ws_data = {"key": note["key"], "title": note["title"]}
            ws_msg = json.dumps({"type": "slot_title", "data": ws_data})
        elif msg_type == "refresh":
            ws_data = {"kinds": note["kinds"].split(",")}
            ws_msg = json.dumps({"type": "refresh", "data": ws_data})
        elif msg_type == "update_progress":
            ws_data = {"step": note["step"], "detail": note.get("detail", "")}
            ws_msg = json.dumps({"type": "update_progress", "data": ws_data})
        elif msg_type == "artifact_update":
            # Typed envelope (not the generic `notification` fallback) so
            # useWebSocket and future consumers get a self-documenting
            # event: {slug, version, deleted}.
            ws_data = {
                "slug": note["slug"],
                "version": note.get("version", 0),
                "deleted": note.get("deleted", False),
            }
            ws_msg = json.dumps({"type": "artifact_update", "data": ws_data})
        elif msg_type == "session_summary":
            # Typed envelope, for the same reason as artifact_update above.
            # Without it this event falls into the generic `notification`
            # fallback, where two things go wrong: the client's
            # `case 'session_summary'` never matches (so the panel is never
            # invalidated and only a reload shows a new summary — defeating
            # the push-on-change design that lets the panel skip polling),
            # and the payload is dispatched as a Notification, putting one
            # entry with no `ts` in the bell feed.
            ws_data = {"key": note["key"]}
            ws_msg = json.dumps({"type": "session_summary", "data": ws_data})
        elif msg_type == "chat_message":
            # One serialiser, both doors — see chat_message_frame().
            # include_metadata=True because THIS door filters downstream:
            # _send_ws_all -> _ws_client_allowed (deny-by-default event
            # scope) decides per socket whether an app token may see this
            # slot at all. The SSE door has no such gate and decides for
            # itself; do not copy this True over there.
            chat_data = chat_message_frame(note, include_metadata=True)
            ws_data = chat_data
            ws_msg = json.dumps({"type": "chat_message", "data": chat_data})
        else:
            ws_data = note
            ws_msg = json.dumps({"type": "notification", "data": note})
        self._send_ws_all(msg_type, ws_data, ws_msg)


def _spawn_ws_send(self: DashboardState, ws: web.WebSocketResponse, msg: str) -> None:
    _websocket_for(self)._spawn_ws_send(ws, msg)


def _drop_if_stalled(self: DashboardState, ws: web.WebSocketResponse) -> bool:
    return _websocket_for(self)._drop_if_stalled(ws)


def _on_ws_send_done(self: DashboardState, task: asyncio.Task) -> None:
    _websocket_for(self)._on_ws_send_done(task)


def _ws_client_allowed(
    self: DashboardState,
    ws: web.WebSocketResponse,
    msg_type: str,
    data: object,
    audit_type: str | None = None,
) -> bool:
    return _websocket_for(self)._ws_client_allowed(ws, msg_type, data, audit_type)


def _serialize_for_client(
    self: DashboardState, ws: web.WebSocketResponse, msg_type: str, data: object, default_msg: str
) -> str:
    return _websocket_for(self)._serialize_for_client(ws, msg_type, data, default_msg)


def _serialize_subagent_batch(
    self: DashboardState,
    ws: web.WebSocketResponse,
    msg_type: str,
    data: object,
    default_msg: str,
) -> str:
    return _websocket_for(self)._serialize_subagent_batch(ws, msg_type, data, default_msg)


def _send_ws_all(self: DashboardState, msg_type: str, data: object, msg: str) -> None:
    _websocket_for(self)._send_ws_all(msg_type, data, msg)


def _send_ws_owners(
    self: DashboardState,
    msg: str,
    *,
    skip_slot_patch_clients: bool = False,
    skip_slot_diff_clients: bool = False,
) -> None:
    skips = {
        **({"skip_slot_patch_clients": True} if skip_slot_patch_clients else {}),
        **({"skip_slot_diff_clients": True} if skip_slot_diff_clients else {}),
    }
    _websocket_for(self)._send_ws_owners(msg, **skips)


def broadcast_ws(self: DashboardState, msg_type: str, data: WsPayload) -> None:
    if msg_type == "chat_message" and background_slots.is_background(
        self._slots.get(str(data.get("slot", "")))
    ):
        data = {**data, "background": True}
    _websocket_for(self).broadcast_ws(msg_type, data)
    # A chat's own Crew API stream reads its tool and plan frames here, after the
    # frame is sent: a type check first, no await and nothing raised.
    from kiro_crew.dashboard import crew_api_chat_events

    crew_api_chat_events.on_frame(self, msg_type, data)


def broadcast_context_usage(self: DashboardState, slot_key: str, payload: dict) -> None:
    _persistence_for(self).broadcast_context_usage(self, slot_key, payload)


async def deliver_ws_owners(self: DashboardState, msg_type: str, data: WsPayload) -> int:
    return await _websocket_for(self).deliver_ws_owners(msg_type, data)


async def deliver_ws_owners_bytes(self: DashboardState, payload: bytes) -> int:
    return await _websocket_for(self).deliver_ws_owners_bytes(payload)


async def deliver_ws_host_owners(self: DashboardState, msg_type: str, data: WsPayload) -> int:
    return await _websocket_for(self).deliver_ws_host_owners(msg_type, data)


async def deliver_ws_host_owners_bytes(self: DashboardState, payload: bytes) -> int:
    return await _websocket_for(self).deliver_ws_host_owners_bytes(payload)


def broadcast_ws_owners(self: DashboardState, msg_type: str, data: WsPayload) -> None:
    _websocket_for(self).broadcast_ws_owners(msg_type, data)


def hold_turn_heartbeat(self: DashboardState, holder: object, slot_key: str) -> None:
    _websocket_for(self).turn_heartbeat.hold(holder, slot_key)


def release_turn_heartbeat(self: DashboardState, holder: object) -> None:
    _websocket_for(self).turn_heartbeat.release(holder)


def ws_client_count(self: DashboardState) -> int:
    return _websocket_for(self).ws_client_count()


def dashboard_user_ws_count(self: DashboardState) -> int:
    return _websocket_for(self).dashboard_user_ws_count()


def set_fold_delta_capable(self: DashboardState, ws: web.WebSocketResponse, capable: bool) -> bool:
    return _websocket_for(self).set_fold_delta_capable(ws, capable)


def set_fold_apply_capable(self: DashboardState, ws: web.WebSocketResponse, capable: bool) -> bool:
    return _websocket_for(self).set_fold_apply_capable(ws, capable)


def broadcast_slot_fold(
    self: DashboardState, slot: str, legacy: WsPayload, delta: WsPayload | None
) -> None:
    _websocket_for(self).broadcast_slot_fold(slot, legacy, delta)


def set_fold_watch(
    self: DashboardState, ws: web.WebSocketResponse, slots: object
) -> frozenset[str]:
    return _websocket_for(self).set_fold_watch(ws, slots)


def set_chunk_scope_capable(self: DashboardState, ws: web.WebSocketResponse, capable: bool) -> bool:
    return _websocket_for(self).set_chunk_scope_capable(ws, capable)


def set_chunk_watch(self: DashboardState, ws: web.WebSocketResponse, slots: object) -> dict | None:
    def running(key: str) -> bool:
        # A linked channel turn streams with ``running`` false, so it counts too
        # (the same effective-running rule as the slot-detail endpoint).
        slot = self.get_slot(key)
        if slot is None:
            return False
        return bool(getattr(slot, "running", False) or getattr(slot, "linked_turn_running", False))

    return _websocket_for(self).set_chunk_watch(ws, slots, running)


def fold_watch_routing(self: DashboardState) -> tuple[bool, bool, frozenset[str]]:
    return _websocket_for(self).fold_watch_routing()


def fold_apply_watch(self: DashboardState) -> frozenset[str]:
    return _websocket_for(self).fold_apply_watch()


def add_fold_watch_listener(
    self: DashboardState, listener: Callable[[], None]
) -> Callable[[], None]:
    return _websocket_for(self).add_fold_watch_listener(listener)


def register_ws(self: DashboardState, ws: web.WebSocketResponse, *, owner: bool = False) -> None:
    _websocket_for(self).register_ws(ws, owner=owner)


async def send_members_subscribed(self: DashboardState, ws: web.WebSocketResponse) -> None:
    await _websocket_for(self).send_members_subscribed(ws)


def unregister_ws(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self).unregister_ws(ws)


def _remove_ws(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self)._remove_ws(ws)


def subscribe_logs(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self).subscribe_logs(ws)


def unsubscribe_logs(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self).unsubscribe_logs(ws)


def subscribe_subagents(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self).subscribe_subagents(ws)


def unsubscribe_subagents(self: DashboardState, ws: web.WebSocketResponse) -> None:
    _websocket_for(self).unsubscribe_subagents(ws)


def broadcast_ws_subagent_subscribers(self: DashboardState, msg_type: str, data: WsPayload) -> None:
    _websocket_for(self).broadcast_ws_subagent_subscribers(msg_type, data)


async def close_all_ws(self: DashboardState) -> None:
    _send_pending_refreshes(self)
    await _websocket_for(self).close_all_ws()


async def close_ws_for_shutdown(self: DashboardState) -> None:
    """Close the sockets at the start of a stop; ``close_all_ws`` still runs later."""
    _send_pending_refreshes(self)
    await _websocket_for(self).close_ws_for_shutdown()


def _send_pending_refreshes(self: DashboardState) -> None:
    # Send any pending coalesced refresh frame before the sockets close.
    for coalescer in (self._refresh_coalescer, self._history_coalescer):
        if coalescer is not None:
            coalescer.shutdown()
