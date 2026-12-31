"""Keep the live chat-slot count under ``MAX_LIVE_SLOTS`` without a person's click.

Every create, fork, resume and transfer is refused with ``slot_cap_reached`` once
``live_slot_count()`` reaches ``MAX_LIVE_SLOTS``. Two things here stop the count
from creeping up to that ceiling and staying there:

* the open-tab restore stops building ordinary tabs at :data:`RESTORE_SLOT_BUDGET`
  (newest first), so a restart cannot bring back more tabs than leave room to
  work; a pinned tab, a tab an armed auto-nudge loop drives and a crew worker tab
  bound to an open work item are always built;
* :func:`idle_slot_sweep_loop` archives idle tabs through the tab-close path,
  but only while the count is at or above :data:`SWEEP_HIGH_WATER`. A tab whose
  folder sets a Chat expiry time follows that instead, at any count.

With the Runtime Fabric on, neither mark counts a crew worker tab bound to an open
work item: such a tab is always kept, so counting it would push the person's own tabs
into History. With it off every tab counts.

Either path tells the person through one notification that links to History, so
a tab that left the sidebar is never gone without a word. A folder's Chat expiry
time posts none: the person set it on that folder, as they would close the tab.

The idle selection is :func:`select_idle_slot_keys`, the same one the "Clean up
sessions" button runs, so the button and the sweep cannot disagree on which tab
is idle.
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import sys
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.owed_tabs import RESTORE_SLOT_BUDGET  # noqa: F401 -- served from here
from kiro_crew.dashboard.slot_ownership import app_owns_slot_session
from kiro_crew.dashboard.slot_projection import summary_rows
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS, _normalize_slot_key
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The live-slot count at which the idle sweep starts archiving (90% of the cap).
#: Above :data:`RESTORE_SLOT_BUDGET`, so the first pass after a full restore has
#: headroom and archives nothing until the count has grown past the budget.
SWEEP_HIGH_WATER = MAX_LIVE_SLOTS * 9 // 10

#: Seconds between two idle-sweep passes.
SWEEP_INTERVAL_SECS = 3600.0

#: Where the archive notifications send the person: the chat page with the
#: History pane open.
HISTORY_URL = "/chat?history=1"

#: The History notice's dashboard copy ids (``noteText`` in ``notifMeta.tsx``).
HistoryNote = Literal["moved_to_history_startup", "moved_to_history_idle"]

#: The English the History notice keeps, per copy id, singular then plural: the
#: ``_one`` / ``_other`` bodies of that id in ``en.manual.json``.
_HISTORY_NOTE_BODY: dict[HistoryNote, tuple[str, str]] = {
    "moved_to_history_startup": (
        "{count} older open tab was left in History at startup to keep {limit} sessions"
        " open at most. Open History to resume it.",
        "{count} older open tabs were left in History at startup to keep {limit} sessions"
        " open at most. Open History to resume one.",
    ),
    "moved_to_history_idle": (
        "Archived {count} session idle past the {days}-day mark to History to stay under"
        " the {limit}-session limit. Open History to resume it.",
        "Archived {count} sessions idle past the {days}-day mark to History to stay under"
        " the {limit}-session limit. Open History to resume one.",
    ),
}


def _bound_keys(pairs: Iterable[tuple[Any, Any]]) -> set[str]:
    keys: set[str] = set()
    for active, slot_key in pairs:
        if not active or not isinstance(slot_key, str) or not slot_key:
            continue
        keys.add(slot_key)
        keys.add(_normalize_slot_key(slot_key))
    return keys


def loop_slot_keys(loops: Iterable[Any], *, include_paused: bool = False) -> set[str]:
    """The slot keys an ACTIVE auto-nudge loop is bound to, in both spellings.

    With *include_paused* a paused loop counts too. A channel-born loop is bound
    under its channel session key (``slack:<ts>``) while its tab is named with
    the folded form (``slack_<ts>``), so both are returned or a lookup by tab
    name misses the loop.
    """
    return _bound_keys(
        (include_paused or getattr(lp, "active", False), getattr(lp, "slot_key", ""))
        for lp in loops
    )


def live_loop_slot_keys(*, include_paused: bool = False) -> set[str] | None:
    """Loop keys from the running auto-nudge service; ``None`` if none runs."""
    from kiro_crew.autonudge import get_instance  # circular: autonudge -> dashboard

    svc = get_instance()
    if svc is None:
        return None
    return loop_slot_keys(svc.list_all(), include_paused=include_paused)


#: The holder service's module. Looked up rather than imported, and imported only
#: to read its store with the switch on, so with
#: ``mcp_gateway.resource_subscriptions.enabled`` off the sweep loads nothing and
#: reads nothing for a feature nobody turned on.
_RESOURCE_SUBSCRIPTIONS_MODULE = "kiro_crew.mcp_gateway.resource_subscriptions"


class _Default(enum.Enum):
    """What :func:`select_idle_slot_keys` reads when its caller passes no *subscribed*."""

    #: :func:`live_subscribed_slot_keys` and never the store: a synchronous
    #: caller may be on the event loop.
    MEMORY_ONLY = enum.auto()


def _subscribed_slot_keys(session_keys: Iterable[str]) -> set[str]:
    """The tab showing each of *session_keys*, by the name its frames carry.

    Asked of the published name, never derived by folding the key: a Task Runner
    result chat and a workflow result tab are named apart from their key's fold.
    Where two tabs show one session this keeps one of them, and closing the
    other leaves the subscription with the session that is still open.
    """
    from kiro_crew.dashboard.chat_utils import (  # circular: chat_utils -> state
        subagent_event_slot,
    )

    return {subagent_event_slot(key) for key in session_keys}


def _subscription_service() -> Any:
    module = sys.modules.get(_RESOURCE_SUBSCRIPTIONS_MODULE)
    return module.active_service() if module is not None else None


def live_subscribed_slot_keys() -> set[str] | None:
    """Subscribed slot keys memory can vouch for; ``None`` when only the store can.

    A started service whose store was readable owns the authoritative record
    set. Without one the switch decides: off, no record can be live (an empty
    set); on, the records are the store's, whether no service runs, one is still
    starting, or one started on a store it could not read.
    """
    service = _subscription_service()
    if service is not None and service.started and not service.store_unreadable:
        return _subscribed_slot_keys(r.session_key for r in service.records())
    from kiro_crew.config import live

    config = live.snapshot()
    if config is None or not config.mcp_gateway.resource_subscriptions.enabled:
        return set()
    return None


def stored_subscription_session_keys() -> set[str] | None:
    """Session keys the resource subscription store on disk holds. BLOCKING.

    The store the service starts on (``default_store``), read while no service
    can answer for it. It is never written here, and a missing store holds
    nothing; a store that cannot be read returns ``None``, which callers treat
    as "unknown".
    """
    from kiro_crew.mcp_gateway.resource_subscription_store import StoreUnreadable
    from kiro_crew.mcp_gateway.resource_subscriptions import default_store

    store = default_store()
    try:
        records = store.load()
    except (OSError, StoreUnreadable):
        logger.warning(
            "Could not read the resource subscription store at %s", store.path, exc_info=True
        )
        return None
    return {r.session_key for r in records}


async def resource_subscribed_slot_keys() -> set[str] | None:
    """The slot keys whose session holds an MCP resource subscription, read once per pass.

    What :func:`live_subscribed_slot_keys` answers, else the store, read off the
    event loop. ``None`` only when the store cannot be read, and then every slot
    is kept.
    """
    keys = live_subscribed_slot_keys()
    if keys is not None:
        return keys
    stored = await asyncio.to_thread(stored_subscription_session_keys)
    return None if stored is None else _subscribed_slot_keys(stored)


def service_subscribed_slot_keys() -> set[str]:
    """The slot keys in the active service's records, started or not. Never blocks.

    For the re-check right before a pop. Only a running service adds a record,
    and it can add one after the pass read its set: a service that started
    mid-pass, or one whose subscribe lands before ``started`` is set.
    """
    service = _subscription_service()
    if service is None:
        return set()
    return _subscribed_slot_keys(r.session_key for r in service.records())


def stored_loop_slot_keys() -> set[str] | None:
    """Active loop keys read from the auto-nudge store on disk. BLOCKING.

    For the startup restore, which runs before the auto-nudge service starts.
    Read-only: unlike the service's own loader it never creates the file. A
    missing store means no loops (an empty set); a store that cannot be read or
    parsed returns ``None``, which callers treat as "unknown".
    """
    from kiro_crew.autonudge_service.store import LoopStore
    from kiro_crew.config.paths import data_home

    path = LoopStore(data_home()).path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except Exception:  # noqa: BLE001 - unreadable means unknown, never "no loops"
        logger.warning("Could not read the auto-nudge store at %s", path, exc_info=True)
        return None
    rows = data.get("loops") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    return _bound_keys(
        (row.get("active", True), row.get("slot_key")) for row in rows if isinstance(row, dict)
    )


def crew_bound_on_disk(slot_key: str) -> bool:
    """Whether *slot_key* is a crew worker bound to an OPEN work item. BLOCKING.

    The work-ledger wake gate reads a worker whose slot is gone as closed
    (``ledger_wake.worker_closed``), so a worker tab left unbuilt or archived
    would report a live worker as ended.
    """
    from kiro_crew.work_ledger import worker_holds_open_item  # deferred: the ledger

    return worker_holds_open_item(slot_key)


def _parse_ts(raw: Any) -> float:
    if not isinstance(raw, str) or not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw)
    except (ValueError, TypeError):
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def slot_last_activity(slot: "_ChatSlot") -> float:
    """The epoch of the slot's newest timestamped message, else its creation; 0 if unknown."""
    # The summary rows, so a sweep over every slot reads a pending restored
    # row's tail rather than loading its whole window to find one timestamp.
    for m in reversed(summary_rows(slot) or []):
        ts = m.get("ts", "")
        if not ts:
            continue
        parsed = _parse_ts(ts)
        if parsed:
            return parsed
    return _parse_ts(slot.created_at)


def _slot_folder_id(slot: "_ChatSlot") -> str:
    folder_id = getattr(slot, "folder_id", "")
    return folder_id if isinstance(folder_id, str) else ""


def folder_expiry_cutoffs(
    state: "DashboardState", folders: list[dict[str, Any]], now: float
) -> dict[str, float]:
    """Per live slot whose folder sets a Chat expiry time: the time it must be idle since.

    A folder's own ``chat_expiry_hours`` in *folders*, else the nearest ancestor's (the walk
    ``project_dir`` is inherited by). A stored value that is not a positive whole
    number counts as unset. A slot in no folder, or under no folder that sets
    one, is absent.
    """
    by_id = {str(f.get("id") or ""): f for f in folders if isinstance(f, dict)}

    def _hours(folder_id: str) -> int:
        seen: set[str] = set()
        while folder_id and folder_id not in seen:
            seen.add(folder_id)
            folder = by_id.get(folder_id)
            if folder is None:
                return 0
            hours = folder.get("chat_expiry_hours")
            if isinstance(hours, int) and not isinstance(hours, bool) and hours > 0:
                return hours
            folder_id = str(folder.get("parent_id") or "")
        return 0

    cutoffs: dict[str, float] = {}
    for name, slot in list(state._slots.items()):
        hours = _hours(_slot_folder_id(slot))
        if hours:
            cutoffs[name] = now - hours * 3600
    return cutoffs


#: The longest slot key a foreground report may name (the ``slot_read`` bound).
_MAX_FOREGROUND_KEY = 512


def note_foreground(state: "DashboardState", conn: int, slot_key: object) -> None:
    """Record the slot connection *conn* shows in the foreground; a blur clears it.

    Fed from an owner socket's ``slot_focused`` frame, which the client sends
    with ``null`` when its tab is hidden, and cleared when the socket closes.
    """
    slots = getattr(state, "_foreground_slots", None)
    if not isinstance(slots, dict):
        return
    if isinstance(slot_key, str) and slot_key and len(slot_key) <= _MAX_FOREGROUND_KEY:
        slots[conn] = slot_key
        state.last_focused_slot = slot_key
        # A tab the restore still owes is built next, whether or not it has started.
        owed_tabs.ask(state, slot_key)
        if runtime_fabric_on():  # a person opened it: its worker is not quiet
            # Function-local: quiet_workers reaches chat_summary, which this module's
            # importers load later.
            from kiro_crew.dashboard.quiet_workers import note_person_opened

            note_person_opened(state, slot_key)
    else:
        slots.pop(conn, None)
    # Emptied by a blur or a closed socket, the last answer stays: it is what the
    # shutdown flush records.
    if slots:
        state.last_visible_slots = tuple(
            dict.fromkeys(v for v in slots.values() if v != state.last_focused_slot)
        )


def foreground_slot_keys(state: "DashboardState") -> set[str]:
    """The slots some connected dashboard shows in the foreground."""
    slots = getattr(state, "_foreground_slots", None)
    return set(slots.values()) if isinstance(slots, dict) else set()


def has_pending_approval(
    state: "DashboardState", slot: "_ChatSlot", *, count_deferred: bool = False
) -> bool:
    """Whether *slot* waits on an approval, its own or a coordinator one routed to it.

    A card whose turn went on without the answer does not count: no work waits on it, and
    it has no deadline. *count_deferred* counts it, for a caller about to close the slot
    and the card with it.

    A coordinator approval (a child's gateway approval routed to its parent)
    writes no transcript row and does not make the parent ``running``, so only
    ``pending_coordinator_approvals`` shows it. Closing the slot would reject it.
    A registry that cannot answer counts as pending.
    """
    from kiro_crew.dashboard.deferred_approvals import is_deferred  # circular: state

    futures = getattr(slot, "_approval_futures", None) or {}
    if any(
        not fut.done() and (count_deferred or not is_deferred(slot, rid, fut))
        for rid, fut in futures.items()
    ):
        return True
    pending_for = getattr(state, "pending_coordinator_approvals", None)
    if not callable(pending_for):
        return False
    try:
        return bool(pending_for(slot.key))
    except Exception:  # noqa: BLE001 - unknown approvals keep the slot
        logger.debug("pending-approval probe failed for %s", slot.key, exc_info=True)
        return True


def subagents_attached_now(state: "DashboardState", slot: "_ChatSlot") -> bool:
    """The in-memory half of the shared attached-sub-agent probe, fail closed.

    Running children and results still being delivered, a person's Stop's held
    reports included, read without the task store so it can run inside a
    synchronous re-check. The queued half reads the
    store and is asked by :func:`sweep_idle_slots` through
    ``subagents_attached_async`` before that re-check. A probe that raises or
    answers ``None`` counts as attached.
    """
    from kiro_crew.dashboard import stop_report_hold  # circular: it loads the queue drain
    from kiro_crew.dashboard.chat_utils import (  # circular: chat_utils -> state
        _attached_verdict,
        effective_session_key,
    )

    # Reports a person's Stop set aside wait for the tab's next turn, as queued ones do.
    if stop_report_hold.kept(slot):
        return True
    subs = getattr(state, "subagents", None)
    if subs is None:
        return False
    try:
        running = subs.running_agents_for(effective_session_key(slot))
    except Exception:  # noqa: BLE001 - an unanswerable probe keeps the slot
        logger.debug("sub-agent probe failed for %s", slot.key, exc_info=True)
        return True
    return _attached_verdict(running, 0, slot)


def kas_run_held(state: "DashboardState", slot: "_ChatSlot") -> bool:
    """Whether a Kiro Workflows run is working or waiting on a person in *slot*'s chat.

    The run lives in the chat's Kiro Agent process, which closing the slot stops,
    and nothing reconnects a run a teardown the gateway chose ended. The chats
    are the session manager's idle hold's (``idle_held_sessions``). Run rows
    that cannot be read keep the slot. A running background job holds the chat the
    same way (``agent_sdk.background_tasks``, the ``background_jobs`` idle hold).
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key  # circular

    return session_run_held(state, effective_session_key(slot))


def session_run_held(state: "DashboardState", key: str, closed_slot_key: str = "") -> bool:
    """:func:`kas_run_held` by session *key*, for a chat that may not be open.

    ``idle_held_sessions`` finds a run's session through its open chat, so a chat that
    is not open names itself in *closed_slot_key* and is looked for in the rows.
    """
    from kiro_crew.agent_sdk.background_tasks import STORE as background_tasks
    from kiro_crew.dashboard.kas_workflow_triggers import held_slot_keys, idle_held_sessions
    from kiro_crew.kas_workflows import router as router_mod

    router = getattr(router_mod, "_ROUTER", None)
    try:
        rows = router.rows() if router is not None else ()
        if closed_slot_key and closed_slot_key in held_slot_keys(rows):
            return True
    except Exception:  # noqa: BLE001 - an unanswerable probe keeps the slot
        logger.debug("KAS run rows unreadable for %s", key, exc_info=True)
        return True
    return key in idle_held_sessions(state) or key in background_tasks.busy_session_keys()


def work_holds_slot(state: "DashboardState", slot: "_ChatSlot") -> bool:
    """Whether work or a wait for a person holds *slot* with no turn of its own running.

    The one list of such work: the idle sweep keeps the chat on it, and the Crew API's
    Bot health (``crew_api_owner_bot_health``) does not call the Bot ``idle`` on it, so a
    new kind of work is added here once. Queued sub-agents need the task store, so
    both ask :func:`_queued_or_attached` first. Pins, loops, subscriptions, the
    foreground and the clock keep a chat open but are not work.
    """
    return (
        has_pending_approval(state, slot, count_deferred=True)
        or subagents_attached_now(state, slot)
        or kas_run_held(state, slot)
    )


def select_idle_slot_keys(
    state: "DashboardState",
    *,
    looped: set[str],
    cutoff: float,
    subscribed: set[str] | None | _Default = _Default.MEMORY_ONLY,
    request_app: str = "",
    active_slot: str = "",
    skip_running: bool = False,
    skip_app_owned: bool = False,
    skip_busy: bool = False,
) -> tuple[list[str], bool]:
    """Pick the live slots idle since before *cutoff*.

    Skips pinned slots, slots in *looped* (an armed auto-nudge loop is idle by
    nature between cycles, and archiving its tab ends the loop for good), slots
    in *subscribed*, whose session holds an MCP resource subscription (the same
    reason; every slot while it is ``None``, unknown), when *request_app* is set
    every slot that app does not own on its own session and transcript (the
    per-slot checkpoint's rule), slots whose activity is unknown, with
    *skip_running* slots with a turn in flight, with *skip_app_owned* every
    app-owned slot, and with *skip_busy* slots a connected dashboard shows in
    the foreground, waiting on an approval, with sub-agent work attached or
    with a Kiro Workflows run working or waiting on a person
    (:func:`foreground_slot_keys`, :func:`work_holds_slot`). *active_slot* is
    never picked; the second return value says whether it would have been.

    An async caller passes *subscribed* from :func:`resource_subscribed_slot_keys`.
    Without it only memory answers (:func:`live_subscribed_slot_keys`), so where
    only the store knows, every slot is kept.
    """
    if subscribed is _Default.MEMORY_ONLY:
        subscribed = live_subscribed_slot_keys()
    stale: list[str] = []
    active_is_stale = False
    for name in list(state._slots):
        slot = state._slots.get(name)
        if (
            slot is None
            or slot.pinned
            or name in looped
            or subscribed is None
            or name in subscribed
        ):
            continue
        if request_app and not app_owns_slot_session(request_app, slot):
            continue
        if skip_running and slot.running:
            continue
        if skip_app_owned and slot._app:
            continue
        last_activity = slot_last_activity(slot)
        if not last_activity or last_activity >= cutoff:
            continue
        if skip_busy and (name in foreground_slot_keys(state) or work_holds_slot(state, slot)):
            continue
        if name == active_slot:
            active_is_stale = True
            continue
        stale.append(name)
    return stale, active_is_stale


def _still_idle_check(
    state: "DashboardState",
    slot: "_ChatSlot",
    name: str,
    cutoff: float | None,
    *,
    subscribed: set[str] | None,
    folder_id: str | None = None,
    now: float | None = None,
) -> Callable[[], None]:
    """The synchronous re-check ``close_slot`` runs right before it pops *slot*.

    It first asks that *name* still holds *slot*: the sweep awaits its probes
    after reading the slot, and a tab closed and reopened under the same key in
    that window is a different session the re-check never judged.

    *subscribed* is the set the pass selected with, since reading the store
    blocks. The active service's records are read again here: a service can add
    one after the pass read its set (:func:`service_subscribed_slot_keys`).

    *cutoff* is the time *slot* must be idle since; ``None`` keeps it. With the
    pass's *now*, a slot whose folder sets a Chat expiry time as saved at this
    check (:func:`folder_expiry_cutoffs`) is held to that instead, and every slot
    is kept while a folder save holds the store lock. *folder_id* is the folder
    the slot was judged in; a slot filed elsewhere since is kept.
    """

    def _check() -> None:
        from kiro_crew.dashboard.chat_handlers import SlotCloseError  # circular

        if now is None:
            held_to = cutoff
        elif state._folders_lock.locked():
            held_to = None  # a save in flight may yet roll the live list back
        else:
            held_to = folder_expiry_cutoffs(state, state._folders, now).get(name, cutoff)
        looped = live_loop_slot_keys(include_paused=True)
        if (
            state._slots.get(name) is not slot
            or slot.running
            or slot.pinned
            or slot._app
            or looped is None
            or name in looped
            or subscribed is None
            or name in subscribed
            or name in service_subscribed_slot_keys()
            or held_to is None
            or slot_last_activity(slot) >= held_to
            or (folder_id is not None and _slot_folder_id(slot) != folder_id)
            or name in foreground_slot_keys(state)
            or work_holds_slot(state, slot)
        ):
            raise SlotCloseError(
                "the session became active during the idle sweep", code="slot_not_idle"
            )

    return _check


async def _queued_or_attached(state: "DashboardState", slot: "_ChatSlot") -> bool:
    """The full shared sub-agent probe, queued children included; fail closed."""
    from kiro_crew.dashboard.chat_utils import (  # circular: chat_utils -> state
        effective_session_key,
        subagents_attached_async,
    )

    try:
        return await subagents_attached_async(
            state, slot, effective_session_key(slot), "idle_slot_sweep"
        )
    except Exception:  # noqa: BLE001 - an unanswerable probe keeps the slot
        logger.debug("sub-agent probe failed for %s", slot.key, exc_info=True)
        return True


def notify_left_in_history(
    state: "DashboardState", copy_id: HistoryNote, count: int, **params: int
) -> None:
    """Tell the person *count* tabs left the sidebar for History. Never raises.

    *copy_id* names the note's dashboard copy, which *count* and *params* fill.
    """
    if count <= 0:
        return
    params = {"count": count, **params}
    one, other = _HISTORY_NOTE_BODY[copy_id]
    try:
        state.notify(
            "agent",
            "Sessions moved to History",
            (one if count == 1 else other).format(**params),
            meta={"count": count},
            url=HISTORY_URL,
            i18n={"id": copy_id, "params": params},
        )
    except Exception:  # noqa: BLE001 - the log line below is the fallback report
        logger.warning("Could not publish the History notice for %d tab(s)", count, exc_info=True)


async def sweep_idle_slots(
    state: "DashboardState", idle_days: int, *, now: float | None = None
) -> list[str]:
    """Archive idle slots: those past their folder's Chat expiry time, and the rest past
    *idle_days* while the live count is at or above :data:`SWEEP_HIGH_WATER`.

    A folder's Chat expiry time (:func:`folder_expiry_cutoffs`, read as committed)
    applies at any live count and replaces *idle_days* for that folder's slots,
    shorter or longer; *idle_days* ``0`` turns off only the high-water rule.

    With the Runtime Fabric on, crew worker tabs bound to an open work item are not
    counted: they are never archived, so counting them would archive the person's own
    tabs under a fleet.

    Each slot closes through ``close_slot``, the tab-✕ path, so it is saved to
    history as closed and can be resumed later. App-owned slots are never swept:
    that path tells the owning app the person dismissed the tab, which an idle
    tab is not. Neither is a slot with any loop, active or paused, a slot a
    connected dashboard shows in the foreground, a slot waiting on an approval, a slot with sub-agent work attached (running, queued or still
    delivering; a probe that cannot answer keeps the slot), a slot whose Kiro
    Workflows run is working or waiting on a person (or whose run rows cannot
    be read), or a crew worker tab
    bound to an open work item. The same re-check runs right before
    ``close_slot`` (whose first step retires the slot's loop) and again right
    before the pop, so a slot that started a turn, got pinned, gained a loop, an
    approval, a child or a viewer, moved to another folder, or saw new activity is kept,
    and each is held to the Chat expiry time saved by then. One notification
    reports what the high-water rule archived; the folder rule posts none, since
    the person set that expiry. Returns the archived keys.
    """
    now = time.time() if now is None else now
    high_water = idle_days > 0 and state.live_slot_count() >= SWEEP_HIGH_WATER
    expiry = await state.read_folders(lambda folders: folder_expiry_cutoffs(state, folders, now))
    if not high_water and not expiry:
        return []
    if high_water and runtime_fabric_on():  # tabs bound to open work are not counted
        from kiro_crew.dashboard.slot_retention_fabric import high_water_held

        high_water = await high_water_held(state)
        if not high_water and not expiry:
            return []
    # Each slot is judged by the folder it is filed in now; the re-check keeps one
    # filed elsewhere by the time it would close.
    filed_in = {name: _slot_folder_id(slot) for name, slot in state._slots.items()}
    # Before the loop read: this read can await the store, and the selection then
    # sees the loops as they are now.
    subscribed = await resource_subscribed_slot_keys()
    # A PAUSED loop exempts its tab too: ``close_slot`` removes whatever loop the
    # slot holds, and a resume can land while that removal waits for the lock.
    looped = live_loop_slot_keys(include_paused=True)
    if looped is None:
        # Which tabs a loop drives is unknown, so archive nothing this pass rather
        # than end a loop by closing its tab.
        logger.info("Idle slot sweep skipped: the auto-nudge service is not running")
        return []
    cutoffs = list(expiry.values())
    global_cutoff = None
    if high_water:
        global_cutoff = now - idle_days * 86400
        cutoffs.append(global_cutoff)
    # The latest cutoff of either rule, so the selection holds every slot one of
    # them may take; each is then held to its own below.
    candidates, _ = select_idle_slot_keys(
        state,
        looped=looped,
        cutoff=max(cutoffs),
        subscribed=subscribed,
        skip_running=True,
        skip_app_owned=True,
        skip_busy=True,
    )
    from kiro_crew.dashboard import chat_handlers  # circular: chat_handlers -> state

    archived: list[str] = []
    for name in candidates:
        cutoff = expiry.get(name, global_cutoff)
        slot = state._slots.get(name)
        if cutoff is None or slot is None or slot.is_closing:
            continue
        if slot_last_activity(slot) >= cutoff:
            continue
        if await asyncio.to_thread(crew_bound_on_disk, name):
            continue
        if await _queued_or_attached(state, slot):
            continue
        still_idle = _still_idle_check(
            state,
            slot,
            name,
            global_cutoff,
            subscribed=subscribed,
            folder_id=filed_in.get(name, ""),
            now=now,
        )
        try:
            # Synchronous and immediately before the call: no await may separate
            # this check from close_slot retiring the slot's loop.
            still_idle()
            # hand_back=False: an idle archive leaves the sessions it managed naming it,
            # so reviving it brings it back to them (docs/session-control.md).
            await chat_handlers.close_slot(
                state,
                slot,
                name,
                pre_pop_check=still_idle,
                hand_back=False,
                release_worktrees=False,
            )
        except chat_handlers.SlotCloseError as exc:
            logger.info("Idle slot sweep kept %s: %s", name, exc.code)
            continue
        archived.append(name)
    by_folder = sum(1 for name in archived if name in expiry)
    by_count = len(archived) - by_folder
    if by_count:
        logger.info(
            "Idle slot sweep archived %d session(s) idle over %d day(s)", by_count, idle_days
        )
        notify_left_in_history(
            state, "moved_to_history_idle", by_count, days=idle_days, limit=MAX_LIVE_SLOTS
        )
    if by_folder:
        logger.info(
            "Idle slot sweep archived %d session(s) idle past their folder's expiry", by_folder
        )
    return archived


def _live_idle_days(boot_days: int) -> int:
    """``dashboard.idle_slot_sweep_days`` in force now, else *boot_days*: before priming,
    and while the live ``dashboard`` section is discarded."""
    from kiro_crew.config import live

    dashboard = live.section_in_force("dashboard", None)
    if dashboard is None:
        return boot_days
    try:
        return int(dashboard.idle_slot_sweep_days)
    except (AttributeError, TypeError, ValueError):
        return boot_days


async def idle_slot_sweep_loop(state: "DashboardState", idle_days: int) -> None:
    """Background task: run :func:`sweep_idle_slots` every :data:`SWEEP_INTERVAL_SECS`.

    Each pass reads ``dashboard.idle_slot_sweep_days`` from the live config, so a
    change applies at the next pass; *idle_days* is the boot value it starts from.
    """
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECS)
        try:
            await sweep_idle_slots(state, _live_idle_days(idle_days))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass must not end the loop
            logger.warning("Idle slot sweep pass failed", exc_info=True)
