"""The single owner of a gateway's pending worker-report record.

Callers mutate ``mate_thread_wakes._pending(state)`` on the event loop, bump the
shared generation, and wake this writer. The writer alone loads and replaces
``pending.json``. A generation waiter learns whether the snapshot containing
its change landed, without owning or cancelling the write task.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.dashboard import mate_pending_reports as store

logger = logging.getLogger(__name__)

PENDING_WRITE_RETRY_SECS = 60.0
DRAIN_TIMEOUT_SECS = 2.0

Pending = dict[str, dict[str, dict[str, Any]]]

_DURABLE = "_durable"
_DURABLE_COPY = "_durable_copy"
#: The report came from the record: an earlier process held it, not this one.
_FROM_RECORD = "_from_record"
_INTERNAL_FIELDS = {_DURABLE, _DURABLE_COPY, _FROM_RECORD}


def _plain(entry: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in entry.items() if name not in _INTERNAL_FIELDS}


def _disk_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    if entry.get(_DURABLE) is True:
        return _plain(entry)
    durable_copy = entry.get(_DURABLE_COPY)
    return dict(durable_copy) if isinstance(durable_copy, dict) else None


def _copy(pending: Pending) -> Pending:
    return {
        key: {
            worker: disk_entry
            for worker, entry in workers.items()
            if (disk_entry := _disk_entry(entry)) is not None
        }
        for key, workers in pending.items()
        if any(_disk_entry(entry) is not None for entry in workers.values())
    }


def _waking(state: Any, *, leaving: bool = False) -> store.Waking:
    """The batches on their way to a turn whose prompt the model has not been sent, oldest
    first: those whose turn was started, then those in delivery. *leaving* is
    ``mate_limited_reports.unsent``'s."""
    from kiro_crew.dashboard import mate_limited_reports as limited
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    batches = [*limited.unsent(state, leaving=leaving), *wakes._delivering(state).items()]
    return [(key, kept) for key, workers in batches if (kept := _copy({key: workers}).get(key))]


def _with_waking(state: Any, snapshot: Pending) -> Pending:
    for n, (key, workers) in enumerate(_waking(state, leaving=True)):
        for worker, entry in workers.items():
            # A newer report from the same worker can coexist with the report being
            # delivered. Give the reservation its own key so both count at the cap.
            snapshot[f"{key}\0{n}\0{worker}"] = {worker: entry}
    return snapshot


def all_from_record(reports: dict[str, dict[str, Any]]) -> bool:
    """Whether every one of *reports* was held by an earlier process."""
    return bool(reports) and all(entry.get(_FROM_RECORD) is True for entry in reports.values())


def grow(entry: dict[str, Any], *, turns: int = 0, **fields: Any) -> None:
    """Count *turns* more on *entry* and set *fields*. Its admitted disk copy stays: the
    larger entry may not fit if it has to wait again."""
    carry_durable(entry, entry)
    entry.pop(_DURABLE, None)
    entry["turns"] += turns
    entry.update(fields)


def take_over(entry: dict[str, Any], older: dict[str, Any], *, kept: bool) -> None:
    """Count *older*, an earlier report of the same worker, in *entry*. With *kept* the record
    still has it, so the disk form counts it too: in *entry*'s own, or else as it was."""
    on_disk = _disk_entry(older) if kept else None
    grow(entry, turns=older["turns"])
    if on_disk is None:
        return
    if isinstance(entry.get(_DURABLE_COPY), dict):
        entry[_DURABLE_COPY]["turns"] += on_disk["turns"]
    else:
        entry[_DURABLE_COPY] = on_disk


def carry_durable(entry: dict[str, Any], prior: dict[str, Any]) -> bool:
    """Keep *prior*'s disk representation until *entry* itself fits."""
    durable_copy = _disk_entry(prior)
    if durable_copy is None:
        return False
    entry[_DURABLE_COPY] = durable_copy
    return True


def mark_durable(state: Any, key: str, worker: str, entry: dict[str, Any]) -> bool:
    """Tag *entry* durable only when it and every reserved report fit."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    snapshot = _copy(wakes._pending(state))
    snapshot.setdefault(key, {})[worker] = _plain(entry)
    durable = store.fits(_with_waking(state, snapshot))
    if durable:
        entry[_DURABLE] = True
        entry.pop(_DURABLE_COPY, None)
    else:
        entry.pop(_DURABLE, None)
        logger.warning("pending worker report record is full: new reports kept in memory only")
    return durable


def generation(state: Any) -> int:
    value = getattr(state, "_mate_wakes_generation", 0)
    return value if isinstance(value, int) else 0


def _event(state: Any) -> asyncio.Event:
    event = getattr(state, "_mate_pending_write_event", None)
    if not isinstance(event, asyncio.Event):
        event = asyncio.Event()
        state._mate_pending_write_event = event
    return event


def _waiters(state: Any) -> list[tuple[int, asyncio.Future[bool]]]:
    return vars(state).setdefault("_mate_pending_write_waiters", [])


def _resolve(state: Any, through: int, landed: bool) -> None:
    kept: list[tuple[int, asyncio.Future[bool]]] = []
    for wanted, waiter in _waiters(state):
        if wanted <= through:
            if not waiter.done():
                waiter.set_result(landed)
        else:
            kept.append((wanted, waiter))
    state._mate_pending_write_waiters = kept
    state._mate_pending_write_result = (through, landed)
    if landed:
        from kiro_crew.dashboard import mate_thread_wakes as wakes

        state._mate_pending_written_generation = max(
            through, getattr(state, "_mate_pending_written_generation", 0)
        )
        wakes.forget_written_lifts(state, through)


def _merge_loaded(state: Any, loaded: Pending) -> None:
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    pending = wakes._pending(state)
    delivering = wakes._delivering(state)
    handed_over = wakes._handed_over(state)
    for key, workers in loaded.items():
        if key in handed_over:
            # Written before another Bot took the thread: the record is read once, before
            # this writer's first write, so every entry here is the deleted Bot's.
            continue
        held = pending.setdefault(key, {})
        in_delivery = delivering.get(key, {})
        for worker, entry in workers.items():
            entry[_DURABLE] = True
            current = held.get(worker)
            if current is None:
                current = in_delivery.get(worker)
            if current is None:
                entry[_FROM_RECORD] = True
                held[worker] = entry
            else:
                current["turns"] += entry["turns"]
                if in_delivery.get(worker) is current:
                    current[_DURABLE] = True
                else:
                    carry_durable(current, entry)
                    mark_durable(state, key, worker, current)
        if not held:
            pending.pop(key, None)
    if loaded:
        logger.info("restored pending worker reports for %d thread(s)", len(loaded))
    for key in set(pending) | set(delivering):
        wakes.schedule_flush(state, key)


def _drop_fenced(state: Any, fence: set[str]) -> bool:
    """Drop the reports held from a *fence* session before the record was read back, when
    the fence was not known yet. Whether one was dropped."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    dropped = False
    for key, workers in list(wakes._pending(state).items()):
        for worker, entry in list(workers.items()):
            if entry.get("key") in fence:
                del workers[worker]
                dropped = True
                logger.info("dropped a report from %s, a worker of a deleted Bot", entry["key"])
        if not workers:
            wakes._pending(state).pop(key, None)
    return dropped


def _load_or_set_aside() -> tuple[Pending, bool, set[str]]:
    """The kept reports no removed Bot left, whether a removed Bot's were left out, and
    the fenced worker sessions kept beside them."""
    import time

    from kiro_crew.dashboard.crew_api_approval_records import set_aside

    path = store.record_path()
    try:
        loaded, fenced = store.load_record(path)
    except (ValueError, RecursionError):
        moved = set_aside(path, time.time())
        logger.warning("pending worker report record was not valid; moved to %s", moved)
        return {}, False, set()
    kept = _claimed_threads(loaded)
    return kept, len(kept) < len(loaded), fenced


def _claimed_threads(loaded: Pending) -> Pending:
    """*loaded* without the threads of Bots no crew on disk derives the slug of: a Bot
    deleted while no gateway held its reports. Everything is kept when the roster
    cannot be read whole (``member_roster.roster_slugs``). Blocking IO."""
    from kiro_crew import members as members_mod
    from kiro_crew.member_roster import roster_slugs

    if not loaded:
        return loaded
    roster = roster_slugs()
    if roster is None or not roster[1]:
        return loaded
    claimed = roster[0]
    kept: Pending = {}
    for key, workers in loaded.items():
        slug = members_mod.slug_from_dm_slot_key(key)
        if slug is None or slug in claimed:
            kept[key] = workers
    if len(kept) < len(loaded):
        logger.info(
            "dropped the kept worker reports of %d removed Bot thread(s)", len(loaded) - len(kept)
        )
    return kept


def _save(snapshot: Pending, fenced: list[str], waking: store.Waking) -> None:
    if not store.save(store.record_path(), snapshot, fenced, waking):
        raise OSError("durable pending worker reports exceed the record size limit")


async def _run(state: Any) -> None:
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    loaded = False
    write_failed = False
    retry: asyncio.TimerHandle | None = None
    event = _event(state)

    def arm_retry() -> None:
        nonlocal retry
        if retry is not None and not retry.cancelled():
            return

        def retry_write() -> None:
            nonlocal retry
            retry = None
            event.set()

        retry = asyncio.get_running_loop().call_later(wakes.PENDING_WRITE_RETRY_SECS, retry_write)

    while True:
        task = asyncio.current_task()
        if not loaded:
            try:
                restored, dropped, kept_fence = await asyncio.to_thread(_load_or_set_aside)
                # A fence outlives the restart: the deleted Bot's restored workers still
                # name the adopted thread as their creator. A send that lifted one before
                # the record was read back stays lifted, and that subtraction is itself
                # persisted even when no report changed.
                lifted = kept_fence & wakes._lifted_before_read_back(state)
                kept_fence -= lifted
                wakes._lifted_before_read_back(state).clear()
                wakes._add_fenced_workers(state, sorted(kept_fence))
                _merge_loaded(state, restored)
                state._mate_wakes_taken_back = True
                state._mate_pending_restore_gate = False
                loaded = True
                fenced_dropped = _drop_fenced(state, kept_fence)
                if lifted or fenced_dropped or dropped:
                    # Off the disk too: a removed Bot's threads before a Bot made again
                    # under the slug could claim them at a later start, and what a fenced
                    # worker reported before the fence was read back.
                    changed(state)
            except Exception:
                logger.warning("pending worker reports could not be restored", exc_info=True)
                arm_retry()
        if not event.is_set() and task is not None:
            task.set_name("mate-pending-writer")
        await event.wait()
        if task is not None:
            task.set_name("mate-pending-writer-busy")
        event.clear()
        target = generation(state)
        snapshot = _copy(wakes._pending(state))
        fenced = sorted(wakes._durable_fenced_workers(state))
        waking = _waking(state)
        try:
            if not loaded:
                raise OSError("pending worker report record has not been read")
            await asyncio.to_thread(_save, snapshot, fenced, waking)
        except Exception:
            write_failed = True
            logger.warning("pending worker reports could not be kept on disk", exc_info=True)
            _resolve(state, target, False)
            arm_retry()
            continue
        if retry is not None:
            retry.cancel()
            retry = None
        _resolve(state, target, True)
        if write_failed:
            write_failed = False
            for key in list(wakes._pending(state)):
                wakes.schedule_flush(state, key)


def start(state: Any) -> asyncio.Task[Any]:
    task = getattr(state, "_mate_pending_writer_task", None)
    if not isinstance(task, asyncio.Task) or task.done():
        task = asyncio.get_running_loop().create_task(_run(state), name="mate-pending-writer-busy")
        # The state attribute is the task's strong reference. It stays out of
        # ``_background_tasks``: the writer runs for the gateway's life, and that set
        # holds work its owners await to completion.
        state._mate_pending_writer_task = task
    return task


def changed(state: Any) -> int:
    state._mate_wakes_generation = generation(state) + 1
    start(state)
    _event(state).set()
    return generation(state)


def removals_closed(state: Any) -> bool:
    """Whether shutdown's drain has begun: no report leaves the record any more."""
    return getattr(state, "_mate_pending_removals_closed", False) is True


def take_for_delivery(state: Any, key: str, reports: dict[str, dict[str, Any]]) -> int | None:
    """Move *reports* into delivery and request that write, or refuse after drain starts.

    The record keeps them, as a batch whose turn is starting. Returns the write's
    generation, ``0`` when *reports* changed, and ``None`` when shutdown closed
    removals. This function has no await: drain either closes removals first, or
    observes this batch and its generation.
    """
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    if removals_closed(state):
        return None
    popped = wakes._pending(state).pop(key, None)
    if popped is not reports:
        if popped:
            wakes._pending(state)[key] = popped
        return 0
    wakes._delivering(state)[key] = reports
    return changed(state)


def return_from_delivery(state: Any, key: str, reports: dict[str, dict[str, Any]]) -> int:
    """Merge a declined batch back into pending and request its repair write.

    One synchronous step: the batch leaves delivery before any size check, so no
    check counts it twice. Every returned report is back in pending before the
    first size check, so each check counts the whole batch. A newer report keeps
    its own admitted disk form until the merged entry fits, with the returned turns counted
    in it when those fit, and so does a report whose count grew while it was in delivery.
    """
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    if wakes._delivering(state).get(key) is reports:
        wakes._delivering(state).pop(key)
    held = wakes._pending(state).setdefault(key, {})
    merged: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []
    fenced = wakes._fenced_workers(state)
    for worker, entry in reports.items():
        if entry.get("key") in fenced:
            # Its thread was handed to another Bot while it was out for delivery.
            continue
        current = held.get(worker)
        if current is None:
            held[worker] = entry
            if entry.get(_DURABLE_COPY) is not None:
                merged.append((worker, entry, None))  # its count grew in delivery (``_owe_again``)
            continue
        admitted = _disk_entry(current)
        take_over(current, entry, kept=True)
        merged.append((worker, current, admitted))
    for worker, current, admitted in merged:
        if mark_durable(state, key, worker, current) or admitted is None:
            continue
        if not store.fits(_with_waking(state, _copy(wakes._pending(state)))):
            current[_DURABLE_COPY] = admitted
    return changed(state)


def put_back(
    state: Any, key: str, reports: dict[str, dict[str, Any]], *, still_kept: bool = False
) -> int:
    """Hold *reports* again after the turn that carried them was refused, and request the write.

    Unlike a declined batch, their room in the record may be given up by now, so each is
    admitted like a new report. This process gave them a turn, so none counts as held by
    an earlier one (:func:`all_from_record`). With *still_kept* the record has them yet, so
    each keeps the disk form it was admitted with, as in a declined batch.
    """
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    for entry in reports.values():
        for name in {_FROM_RECORD} if still_kept else _INTERNAL_FIELDS:
            entry.pop(name, None)
    wanted = return_from_delivery(state, key, reports)
    if still_kept:
        return wanted
    held = wakes._pending(state).get(key, {})
    for worker, entry in reports.items():
        if held.get(worker) is entry:  # a fenced worker's report is not held again
            mark_durable(state, key, worker, entry)
    return wanted


async def all_written(state: Any) -> bool:
    """Whether the record on disk has every change, after one more try when it has not."""
    wanted = generation(state)
    landed = getattr(state, "_mate_pending_written_generation", 0) >= wanted
    return landed or await _retry_written(state, wanted)


async def written(state: Any, wanted: int) -> bool:
    result = getattr(state, "_mate_pending_write_result", (-1, False))
    if result[0] >= wanted:
        return bool(result[1])
    waiter = asyncio.get_running_loop().create_future()
    _waiters(state).append((wanted, waiter))
    start(state)
    return await waiter


async def _retry_written(state: Any, wanted: int) -> bool:
    """Request one immediate attempt after *wanted*'s cached failure."""
    waiter = asyncio.get_running_loop().create_future()
    _waiters(state).append((wanted, waiter))
    start(state)
    _event(state).set()
    return await waiter


async def drain(state: Any) -> bool:
    """Bound shutdown on every requested write and report in delivery. Never raises."""
    state._mate_pending_removals_closed = True
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    loop = asyncio.get_running_loop()
    deadline = loop.time() + DRAIN_TIMEOUT_SECS
    try:
        while True:
            wanted = generation(state)
            if wanted > 0:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return False
                landed = await asyncio.wait_for(
                    asyncio.shield(written(state, wanted)), timeout=remaining
                )
                if not landed:
                    remaining = deadline - loop.time()
                    if remaining <= 0 or not await asyncio.wait_for(
                        asyncio.shield(_retry_written(state, wanted)), timeout=remaining
                    ):
                        return False
            # A declined delivery requests its repair write only after the removal
            # waiter resolves. Let that flush run, then include its new generation.
            await asyncio.sleep(0)
            if generation(state) == wanted and not wakes._delivering(state):
                return True
            if loop.time() >= deadline:
                raise asyncio.TimeoutError
    except Exception:
        logger.warning("pending worker reports did not drain before shutdown", exc_info=True)
        return False
