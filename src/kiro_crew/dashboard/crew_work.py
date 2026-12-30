"""A conductor's open work, in brief, for its sidebar row: the ``crew_work`` slot field.

A conductor between turns often has nothing running while its work still moves: a
worker reported ``progress`` and parked until the next check, or a check waits on CI.
The row reads only live slot state, so without this it cannot tell that from a
conductor holding for the person, or from a crew that has gone quiet. This is the
ledger half of that answer, kept small: how many items are open, how many wait on a
person (a ``blocked`` / ``question`` whose ``reason`` is ``approval`` or
``needs_human`` and that the conductor has not answered), and for every other open
item its worker and the moment it goes stale if that worker stays idle. It also
carries ``run``, the board's settled verdict (:mod:`kiro_crew.dashboard.conductor_mode_run`),
which is why the closed items' counts are kept beside the open items.

That moment is the ledger's own rule: :func:`kiro_crew.work_ledger.is_stale` with the
worker's closed and looping liveness read the way the side board reads them
(``ledger_wake.worker_closed`` / ``worker_looping``). Only "is its turn running" is
left to the dashboard, which holds the live rows (``website/src/lib/crewWork.ts``).

The same followed boards give a second row field, ``person_asks``: the questions the
conductor recorded for the person (``work_ask_record``) that still stand
(:func:`person_asks_of`), with the words the Smart notification inbox shows. A Bot's
thread keeps a board too, so it carries that field alone.

The items come from the ``work`` slot fold the crew log already publishes on its bus,
and a remote worker's running answer from :func:`remote_moved`, which every write
of its stored record calls, so no read here touches disk. Only live conductors'
boards (Crew Mode roots and the sub-conductors under them) are followed
(:func:`follow`, keyed subscriptions, released by :func:`retain`), so every other
board's fold stays on demand. A board not folded yet has no entry, and its row
carries no field: the row then behaves as it did before the field existed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The slot row field this module fills.
CREW_WORK_FIELD: Final[str] = "crew_work"

#: The slot row field with the conductor's standing questions for the person.
PERSON_ASKS_FIELD: Final[str] = "person_asks"

#: The slot fold the summary is read from.
WORK_FOLD: Final[str] = "work"

#: Open items one summary lists. More are still counted in ``open``.
CREW_WORK_ITEM_LIMIT: Final[int] = 32


#: "Never stale" for :func:`kiro_crew.work_ledger.is_stale`: far past any window.
_FAR: Final[timedelta] = timedelta(days=3650)

_lock = threading.Lock()
#: Open items per board slot key, as the fold rendered them.
_items: dict[str, list[dict[str, Any]]] = {}
#: Closed items per board slot key as ``(accepted, not_done)``, the fold's forgotten
#: closes included: the run's settled verdict (``conductor_mode_run``) needs them.
_closed: dict[str, tuple[int, int]] = {}
#: The standing questions per board slot key (:func:`person_asks_of`).
_asks: dict[str, list[dict[str, Any]]] = {}
#: Followed slots whose row carries only ``person_asks``: a Bot's thread, and a
#: conductor another chat opened.
_asks_only: set[str] = set()
_primed: set[str] = set()
#: The newest fold revision kept per board slot key: an older publish (a prime that
#: read before a newer warm fold landed) never replaces what a newer one kept.
_revisions: dict[str, int] = {}
#: Followed board slot key -> its keyed subscriptions' disposers.
_followed: dict[str, list[Callable[[], None]]] = {}
#: Followed fold key -> the dashboard slot key its board is shown under. A channel
#: conductor's fold names its board by session key (``discord:...``), which no
#: spelling rule turns back into the slot key, so the follow records it.
_slot_of_board: dict[str, str] = {}
_listener: Callable[[str], None] | None = None
_remote_running: dict[tuple[str, str], int] = {}


def _open_items(value: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    raw_items = value.get("items")
    if not isinstance(raw_items, list):
        return None
    from kiro_crew.work_ledger import TERMINAL_ITEM_STATES

    return [
        raw
        for raw in raw_items
        if isinstance(raw, dict) and raw.get("state") not in TERMINAL_ITEM_STATES
    ]


def summarize(
    items: Iterable[Mapping[str, Any]],
    *,
    closed: Callable[[str], bool],
    looping: Callable[[str], bool],
    held: Callable[[str], bool] = lambda _key: False,
    remote_running_until: Callable[[str], int] = lambda _item_id: 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The ``crew_work`` field for a board's open *items*.

    *closed*, *looping* and *held* answer for a worker's session key,
    *remote_running_until* for a remote item's id. Per listed item: ``worker`` (the
    bound session's slot key, ``""`` for a remote or unbound worker), ``stale_at_ms``
    (epoch ms it is stale from while its worker's turn is not running; ``0`` for
    never) and, for a remote item, ``remote_running_until_ms`` (epoch ms its worker
    reads as running until; ``0`` when it does not), with ``asked`` when a standing
    ask waits behind that bound. ``worker`` and ``stale_at_ms``
    come from ``is_stale``, except for a remote worker's item and one not started
    (no worker, no report), which are never stale here. ``person_workers`` names the
    worker each person-waiting item belongs to, the same way.
    """
    from kiro_crew.dashboard.handlers.work_ledger_board import awaits_person
    from kiro_crew.session_ledger_layout import ledger_key
    from kiro_crew.work_ledger import (
        DEFAULT_STALE_WINDOW_SECS,
        REMOTE_PULL_FRESH_SECS,
        WorkItem,
        _worker_owns_next_move,
        is_stale,
        parse_stamp,
        quiet_since,
    )

    moment = now or datetime.now().astimezone()
    open_count = 0
    person = 0
    person_workers: list[str] = []
    listed: list[dict[str, Any]] = []
    now_ms = moment.timestamp() * 1000
    for raw in items:
        item = WorkItem.from_dict(dict(raw))
        open_count += 1
        remote = bool(item.worker_instance_id)
        until = remote_running_until(item.item_id) if remote else 0
        if not now_ms < until < now_ms + 2 * REMOTE_PULL_FRESH_SECS * 1000:
            until = 0
        asked = awaits_person(item, list(raw.get("events") or []))
        if asked and not (until and len(listed) < CREW_WORK_ITEM_LIMIT):
            person += 1
            # Which worker it waits for, so the row counts a worker whose tool
            # approval is also open once ("" for a remote or unbound worker).
            if len(person_workers) < CREW_WORK_ITEM_LIMIT:
                key = item.worker_session_key or ""
                person_workers.append("" if item.worker_instance_id or not key else ledger_key(key))
            continue
        if len(listed) >= CREW_WORK_ITEM_LIMIT:
            continue
        key = item.worker_session_key or ""
        # A remote worker's liveness is a stored record read off the loop; here it
        # reads as neither closed nor looping, so only the window can flag it.
        gone = bool(key) and not remote and closed(key)
        loops = bool(key) and not remote and looping(key)
        stuck = bool(key) and not remote and held(key)

        def stale(
            at: datetime,
            item: WorkItem = item,
            gone: bool = gone,
            loops: bool = loops,
            stuck: bool = stuck,
        ) -> bool:
            return is_stale(
                item,
                worker_running=False,
                worker_closed=gone,
                worker_looping=loops,
                worker_loop_held=stuck,
                now=at,
            )

        if remote:
            # A peer's worker reports its own liveness to the stored record, which
            # this frame does not read: never flag it, rather than call a running
            # peer turn stalled. Its board's own badge still can.
            stale_at = 0
        elif not key and item.status is None:
            # No worker and no report: the Board's "Not started". Nobody owes the
            # next report, so there is no crew member to call stalled. An item that
            # reported and then lost its worker keeps the ledger's rule below.
            stale_at = 0
        elif stale(moment):
            stale_at = int(moment.timestamp() * 1000)
        elif stale(moment + _FAR):
            since = parse_stamp(quiet_since(item, wake=not stuck))
            window = timedelta(seconds=DEFAULT_STALE_WINDOW_SECS)
            stale_at = int((since + window).timestamp() * 1000) if since is not None else 0
        else:
            stale_at = 0
        # `looping`: its worker's own loop will wake it (waiting on CI) and the next
        # move is the worker's, so the row reads it as running, not waiting. A report
        # the conductor still owes an answer stays a wait on the conductor.
        shown_looping = loops and _worker_owns_next_move(item)
        entry: dict[str, Any] = {
            "worker": "" if remote else ledger_key(key),
            "stale_at_ms": stale_at,
            "looping": shown_looping,
        }
        if remote:
            entry["remote_running_until_ms"] = until
        if asked:
            entry["asked"] = True
        listed.append(entry)
    return {"open": open_count, "person": person, "person_workers": person_workers, "items": listed}


def _instant(written_at: str) -> float:
    """*written_at* as an epoch time, for two stamps may carry different UTC offsets."""
    try:
        return datetime.fromisoformat(written_at).timestamp()
    except ValueError:
        return 0.0


def person_asks_of(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The questions a board's open *items* hold for the person, the longest wait first.

    All of them: a reader leaves some out by what their workers do now, so a cut made here
    could drop the one that waits. The ledger bounds them
    (``work_ledger.MAX_ITEMS_PER_CONDUCTOR`` open items, each text capped).

    The Board's own test (``awaits_person``) picks them, and each string passes the
    Board's egress redactor. ``worker`` is the item's worker slot (``""`` for a remote or
    unbound one): a reader leaves out a question whose worker runs again or has its own
    tool approval open, as the Board does. A redactor that cannot run gives none.
    """
    from kiro_crew.dashboard.handlers.work_ledger_board import _redact_deep, awaits_person
    from kiro_crew.session_ledger_layout import ledger_key
    from kiro_crew.work_ledger import WorkItem

    asks: list[dict[str, Any]] = []
    for raw in items:
        item = WorkItem.from_dict(dict(raw))
        if not item.ask or not awaits_person(item, list(raw.get("events") or [])):
            continue
        key = "" if item.worker_instance_id else item.worker_session_key or ""
        asks.append(
            {
                "item_id": item.item_id,
                "worker": ledger_key(key) if key else "",
                "title": item.title,
                **{
                    name: item.ask.get(name) or ""
                    for name in ("what", "why", "pick", "pick_why", "written_at")
                },
                "options": list(item.ask.get("options") or []),
            }
        )
    asks.sort(key=lambda ask: _instant(ask["written_at"]))
    try:
        return _redact_deep(asks)
    except Exception:
        logger.warning("questions for the person left out: not redacted", exc_info=True)
        return []


def asks_for(slot: str) -> list[dict[str, Any]] | None:
    """*slot*'s standing questions, or ``None`` when its board is not folded yet."""
    with _lock:
        return _asks.get(slot)


def summary_for_state(slot: str, state: Any, now: datetime | None = None) -> dict[str, Any] | None:
    """*slot*'s summary against *state*'s live slots, or ``None`` when not folded yet
    (or when the row carries only its questions, :data:`_asks_only`)."""
    with _lock:
        items = None if slot in _asks_only else _items.get(slot)
        accepted, not_done = _closed.get(slot, (0, 0))
    if items is None:
        return None
    from kiro_crew import ledger_wake

    try:
        from kiro_crew.autonudge import get_instance

        nudge = get_instance()
    except Exception:  # pragma: no cover - no loop service reads as no loop
        nudge = None
    summary = summarize(
        items,
        closed=lambda key: ledger_wake.worker_closed(state, key),
        looping=lambda key: ledger_wake.worker_looping(nudge, key),
        held=lambda key: ledger_wake.worker_loop_held(nudge, key),
        remote_running_until=lambda item_id: _remote_running.get((slot, item_id), 0),
        now=now,
    )
    # The conductor's own live work-ledger patrol is what picks a stalled item up, so
    # the row keeps a stall out of sight while it holds one. Only that kind: a loop
    # watching a pull request never sweeps the ledger. Able to fire, as a worker's is.
    # A channel conductor's loop is bound under its session key, which only the
    # follow's recorded fold keys spell; the slot key itself is tried too.
    from kiro_crew import conductor_wake

    with _lock:
        keys = [slot, *(board for board, shown in _slot_of_board.items() if shown == slot)]
    summary["conductor_looping"] = any(
        conductor_wake.work_ledger_loop_id(nudge, key) and ledger_wake.worker_looping(nudge, key)
        for key in dict.fromkeys(keys)
    )
    from kiro_crew.dashboard import conductor_mode_run

    # A board with no item yet (a root whose ledger was never opened folds empty)
    # has no run to call done, so the row keeps its every-crew-member-done rule.
    if summary["open"] + accepted + not_done:
        summary["run"] = conductor_mode_run.run_facts(
            open_items=summary["open"],
            accepted=accepted,
            not_done=not_done,
            patrol=conductor_mode_run.patrol_of(nudge, keys),
        )
    return summary


def remember(board: str, value: Any, revision: int = 0) -> str | None:
    """Keep *board*'s open items from its folded *value*; its slot key when they moved.

    *board* is the fold's key. The slot key is the one :func:`follow` recorded for it,
    else its ledger spelling (``dashboard:chat-7`` -> ``chat-7``). ``None`` when the
    value is malformed or the items are the ones already kept, so an unchanged board
    pushes nothing. A *revision* below the newest one kept for the slot is dropped.
    """
    if not isinstance(value, Mapping):
        return None
    from kiro_crew.session_ledger_layout import ledger_key

    with _lock:
        slot = _slot_of_board.get(board) or ledger_key(board)
    items = _open_items(value)
    if not slot or items is None:
        return None
    from kiro_crew.dashboard.conductor_mode_run import item_counts

    raw_items = value.get("items") or []
    _open, accepted, not_done = item_counts(
        (raw.get("state") for raw in raw_items if isinstance(raw, dict)), value.get("forgotten")
    )
    asks = person_asks_of(items)
    with _lock:
        if revision and revision < _revisions.get(slot, 0):
            return None
        if revision:
            _revisions[slot] = revision
        if _items.get(slot) == items and _closed.get(slot) == (accepted, not_done):
            return None
        was_open = {str(raw.get("item_id") or "") for raw in _items.get(slot) or []}
        _items[slot] = items
        _closed[slot] = (accepted, not_done)
        _asks[slot] = asks
        gone = was_open - {str(raw.get("item_id") or "") for raw in items}
        for key in [k for k in _remote_running if k[0] == slot and k[1] in gone]:
            del _remote_running[key]
    return slot


def set_listener(listener: Callable[[str], None] | None) -> None:
    """Who hears a followed board's slot key when its open items move.

    The dashboard's crew-log publisher, which sends the row its ``slot_patch``.
    Called on the fold worker's thread, inside the bus publish.
    """
    global _listener
    _listener = listener


def _on_fold(event: Any) -> None:
    """One ``work`` fold advance for a followed board. On the fold worker. Never raises.

    A delta event carries no whole value; the publisher's recorded base for this
    revision is read instead, inside the publish, where it is exactly this one's.
    """
    try:
        key = str(getattr(event, "key", "") or "")
        revision = int(getattr(event, "revision", 0) or 0)
        value = getattr(event, "value", None)
        if not isinstance(value, dict) and key and revision > 0:
            from kiro_crew.crew_log import eager

            value = eager.published_value(key, WORK_FOLD, revision)
        moved = remember(key, value, revision)
        listener = _listener
        if moved is not None and listener is not None:
            listener(moved)
    except Exception:
        logger.debug("crew work summary failed", exc_info=True)


def follow(slot: str, fold_keys: Iterable[str], *, asks_only: bool = False) -> None:
    """Keep *slot*'s board current: listen to its ``work`` fold, prime it once.

    For a live conductor's row. The subscriptions are KEYED to the board's fold
    keys (its slot key and session key, the two spellings a fold may name it by), so
    only these boards' ``work`` folds are kept eager. A root with no items kept yet
    gets one background fold, which publishes on the bus and lands here; so a restart
    does not leave its row on the old reading until its ledger next moves.
    With *asks_only* its row carries its questions and no summary. Idempotent. Every open
    board is followed: one left out would hide its question from the bell. The open slots
    bound them, and :func:`retain` releases a closed one.
    """
    from kiro_crew.crew_log import bus

    keys = list(dict.fromkeys(k for k in fold_keys if k))
    if not keys:
        return
    with _lock:
        (_asks_only.add if asks_only else _asks_only.discard)(slot)
        if slot in _followed:
            return
        for key in keys:
            _slot_of_board[key] = slot
        _followed[slot] = [
            bus.subscribe(
                bus.FOLD_ADVANCED, _on_fold, scope=bus.SCOPE_SLOT, key=key, fold=WORK_FOLD
            )
            for key in keys
        ]
        if slot in _primed or slot in _items:
            return
        _primed.add(slot)
    try:
        from kiro_crew.crew_log import slot_prime

        # The first key is the board's own identity (the caller's session key), the
        # spelling its ledger entries are recorded under.
        slot_prime.schedule(keys[0], WORK_FOLD)
    except Exception:  # pragma: no cover - a prime must never cost the frame
        logger.debug("crew work prime failed for %s", slot, exc_info=True)


def worker_loop_moved(worker_slot: str) -> None:
    """A worker's own loop started, stopped or changed: refresh the boards naming it.

    Its loop is what ``is_stale`` reads as ``worker_looping``, and a loop change moves
    no ledger fold, so the boards holding an open item bound to *worker_slot* are
    handed to the listener as if their items had moved. A conductor's own loop is its
    board's ``conductor_looping``, so its own board is refreshed too. No I/O.
    """
    from kiro_crew.session_ledger_layout import ledger_key

    worker = ledger_key(worker_slot)
    if not worker:
        return
    with _lock:
        # A channel conductor's loop is bound under its session key, which only the
        # follow's record turns back into the slot its board is shown under.
        own = _slot_of_board.get(worker_slot) or worker
        boards = [
            slot
            for slot, items in _items.items()
            if ledger_key(slot) == own
            or any(ledger_key(str(i.get("worker_session_key") or "")) == worker for i in items)
        ]
    listener = _listener
    for slot in boards:
        if listener is not None:
            listener(slot)


def remote_moved(board: str, item_id: str, record: Any) -> None:
    from kiro_crew.session_ledger_layout import ledger_key
    from kiro_crew.work_ledger import REMOTE_PULL_FRESH_SECS, parse_stamp

    until = 0
    up = getattr(record, "crew_state", None) in ("connected", "connecting")
    running = up and getattr(record, "running", False)
    running = running and not getattr(record, "pending_approval", False)
    if running and not getattr(record, "roster_read", False):
        return
    if running:
        stamp = getattr(record, "ingested_at", None)
        at = parse_stamp(stamp) if stamp else None
        if at is not None:
            until = int((at.timestamp() + REMOTE_PULL_FRESH_SECS) * 1000)
    with _lock:
        slot = (
            _slot_of_board.get(board) or _slot_of_board.get(ledger_key(board)) or ledger_key(board)
        )
        if slot not in _followed or _remote_running.get((slot, item_id), 0) == until:
            return
        if until:
            _remote_running[(slot, item_id)] = until
        else:
            _remote_running.pop((slot, item_id), None)
        shown = slot in _items
    listener = _listener
    if shown and listener is not None:
        try:
            listener(slot)
        except Exception:
            logger.debug("crew work remote push failed for %s", slot, exc_info=True)


def retain(live_roots: Iterable[str]) -> None:
    """Release every followed board that is not in *live_roots*, and what it kept."""
    keep = set(live_roots)
    with _lock:
        gone = [slot for slot in _followed if slot not in keep]
        disposers = [d for slot in gone for d in _followed.pop(slot, ())]
        for slot in gone:
            _items.pop(slot, None)
            _closed.pop(slot, None)
            _asks.pop(slot, None)
            _asks_only.discard(slot)
            _revisions.pop(slot, None)
            _primed.discard(slot)
        for key in [k for k in _remote_running if k[0] in gone]:
            del _remote_running[key]
        for board in [b for b, s in _slot_of_board.items() if s in gone]:
            del _slot_of_board[board]
    for dispose in disposers:
        dispose()


def unfollow_all() -> None:
    """Drop every board subscription. Idempotent."""
    retain(())


def forget_for_tests() -> None:
    """Drop every kept item list, subscription and prime mark. A test seam."""
    unfollow_all()
    set_listener(None)
    with _lock:
        _items.clear()
        _closed.clear()
        _asks.clear()
        _asks_only.clear()
        _revisions.clear()
        _primed.clear()
        _slot_of_board.clear()
        _remote_running.clear()
