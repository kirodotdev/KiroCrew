"""The work ledger rebuild's guards, the dirty flag and the board generation.

A pruned unit refuses the rebuild instead of erasing its reports, a dirty cache refuses
every route until a rebuild clears it, a cancelled record drains its append, a rebuild
holds a fold-created item's lock through its undo, and every write carries the board's
generation: a write whose header cannot be read is refused, a generationless straggler
is omitted once a stamped board is live, and a new generation starts its own count.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_projection_helpers
from off_loop_helpers import off_loop
from work_ledger_projection_helpers import (
    _SLOTS,
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _board,
    _real_units,
    _rebuild,
    _record,
    _rendered,
    _report,
    _req,
    _Slot,
)

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import eager, projection
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, until_parked

# The shared fixtures, bound here by name so pytest registers them for this module.
_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded


# -- lineage on a baseline; a pruned unit refuses; the dirty flag ----------------


async def _get(handler: Any, path: str, sk: str) -> tuple[int, dict[str, Any]]:
    resp = await handler(_req("GET", path, sk=sk))
    return resp.status, json.loads(resp.text)


@pytest.mark.asyncio
async def test_a_nested_legacy_boards_baseline_carries_its_lineage(monkeypatch):
    """A nested board from before the projection: its only recorded write is a
    worker's report. The baseline carries depth, parent_item and goal, and the
    board rebuilt from it is nested, not top-level."""
    wl.ensure_conductor(CONDUCTOR, goal="sub-goal", depth=1, parent_item="it_0000aaaa")
    old = wl.apply_conductor_action(CONDUCTOR, "create", title="old", acceptance=ACCEPTANCE)["item"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=old.item_id, worker_session_key=WORKER)
    _real_units(monkeypatch)

    status, body = await _report(WORKER, {"status": "progress", "summary": "first recorded"})
    assert status == 200, body

    def _worker_entries() -> list[dict[str, Any]]:
        handle = projection.open_session_log("u-worker")
        return [
            e.data
            for e in handle.iter_from(1, known=projection.KNOWN_TYPES)
            if e.type == "work/recorded"
        ]

    # Off the loop: the eager folder reads the unit on its own thread after the append.
    entries = off_loop(_worker_entries)
    assert (entries[-1]["baseline"], entries[-1]["depth"], entries[-1]["parent_item"]) == (
        True,
        1,
        "it_0000aaaa",
    )
    assert entries[-1]["goal"] == "sub-goal"

    (wl.conductor_dir(CONDUCTOR) / "conductor.json").unlink()
    wl.item_path(CONDUCTOR, old.item_id).unlink()
    wl.rebuild_from_projection(CONDUCTOR)
    header = wl.read_conductor(CONDUCTOR)
    assert (header.depth, header.parent_item, header.goal) == (1, "it_0000aaaa", "sub-goal")
    assert wl.read_work_item(CONDUCTOR, old.item_id).summary == "first recorded"


@pytest.mark.asyncio
async def test_a_rebuild_never_folds_the_slot_index_unconfirmed_map(monkeypatch):
    """The no-wait map can lag the store. The rebuild rewrites the board from what it
    reads, so a map that omits the worker holding the only baseline must not reach it:
    its discovery and fold read inside ``destination_reads``, as a write destination does.
    """
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import projection_work, store, store_units

    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    created = wl.apply_conductor_action(
        CONDUCTOR, "create", title="only in worker", acceptance=ACCEPTANCE
    )["item"]
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=created.item_id, worker_session_key=WORKER)
    _real_units(monkeypatch)
    status, body = await _report(WORKER, {"status": "progress", "summary": "worker-only baseline"})
    assert status == 200, body

    # Leave the worker's baseline as the only record and remove every cached route to it.
    with eager.paused():
        shutil.rmtree(store.crew_log_dir(lg.KIND_SESSION, "u-conductor"))
    wl.binding_path(WORKER).unlink()
    wl.item_path(CONDUCTOR, created.item_id).unlink()
    (wl.conductor_dir(CONDUCTOR) / "conductor.json").unlink()

    true_map = {WORKER: ("u-worker",)}

    def _lagging_slot_map(*, strict: bool = False, omit_disproved: bool = False):
        """A read that may take the unconfirmed map gets one that misses the worker."""
        del omit_disproved
        if strict or store_units._DESTINATION_READS.get():
            return true_map
        return {}

    monkeypatch.setattr(store, "session_units_by_slot", _lagging_slot_map)
    # Worker discovery binds the name at import, so the facade patch does not reach it.
    monkeypatch.setattr(projection_work, "session_units_by_slot", _lagging_slot_map)

    counts = wl.rebuild_from_projection(CONDUCTOR)

    restored = wl.read_work_item(CONDUCTOR, created.item_id)
    assert counts["items"] == 1
    assert restored is not None
    assert (restored.status, restored.summary) == ("progress", "worker-only baseline")


@pytest.mark.asyncio
async def test_a_pruned_worker_unit_leaves_the_rebuilt_report_standing(
    monkeypatch,
):
    """The board's copy of the report is in the conductor's log, so retention taking the
    worker's unit costs the board nothing: the rebuild keeps the report."""
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": "half way"})
    assert status == 200, body
    before = wl.read_work_item(CONDUCTOR, item_id)

    # Retention takes the worker's unit; the conductor's create and bind remain.
    import shutil

    from kiro_crew import crew_log as lg

    with eager.paused():
        shutil.rmtree(store.crew_log_dir(lg.KIND_SESSION, "u-worker"))
    wl.rebuild_from_projection(CONDUCTOR)
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert (after.status, after.summary, after.last_report_at) == (
        before.status,
        before.summary,
        before.last_report_at,
    )


@pytest.mark.asyncio
async def test_a_rebuild_keeps_the_completeness_marker_and_a_later_prune_keeps_the_report(
    monkeypatch,
):
    """Entries never carry ``recorded_at``; a rebuild that copied the fold verbatim
    would clear it, so the stamp must survive the fold. A retention prune of the
    worker's unit and a second rebuild then keep the report, whose board copy is in
    the conductor's log."""
    import shutil

    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import store

    _real_units(monkeypatch)
    item_id = await _board()
    status, body = await _report(WORKER, {"status": "progress", "summary": "half way"})
    assert status == 200, body
    stamped = wl.read_work_item(CONDUCTOR, item_id)
    assert stamped is not None and stamped.recorded_at

    counts = wl.rebuild_from_projection(CONDUCTOR)
    assert counts["items"] == 1
    rebuilt = wl.read_work_item(CONDUCTOR, item_id)
    assert rebuilt is not None
    assert rebuilt.recorded_at == stamped.recorded_at
    assert (rebuilt.status, rebuilt.summary) == ("progress", "half way")

    with eager.paused():
        shutil.rmtree(store.crew_log_dir(lg.KIND_SESSION, "u-worker"))
    wl.rebuild_from_projection(CONDUCTOR)
    after = wl.read_work_item(CONDUCTOR, item_id)
    assert after is not None
    assert (after.status, after.summary, after.last_report_at) == (
        "progress",
        "half way",
        stamped.last_report_at,
    )


def test_an_item_the_cache_never_held_is_stamped_recorded_by_the_rebuild(monkeypatch):
    """A rebuild into an empty cache has no stamp to keep: the fold holding the
    item whole is what the stamp asserts, so the rebuild sets it."""
    item_id = "it_0000abcd"
    monkeypatch.setattr(
        projection,
        "read_slot_projection",
        lambda slot, name, **_kw: SimpleNamespace(
            value=_rendered(slot, item_id) if name == "work" else {}
        ),
    )
    wl.rebuild_from_projection(CONDUCTOR)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.recorded_at


@pytest.mark.asyncio
async def test_a_dirty_cache_refuses_every_route_until_a_rebuild_clears_it(monkeypatch):
    _real_units(monkeypatch)
    item_id = await _board()
    wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")

    status, body = await _report(WORKER, {"status": "progress", "summary": "x"})
    assert (status, body["code"]) == (409, "cache_dirty")
    # The refusal names both exits: a rebuild, or removing the marker to keep the cache.
    assert "work_ledger_rebuild" in body["error"]
    assert f"{wl.DIRTY_FILE!r} marker" in body["error"]
    status, body = await _get(routes.api_work_brief, "/api/work-ledger/brief", WORKER)
    assert (status, body["code"]) == (409, "cache_dirty")
    status, body = await _get(routes.api_work_ledger_get, "/api/work-ledger", CONDUCTOR)
    assert (status, body["code"]) == (409, "cache_dirty")
    status, body = await _record(
        CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "go"}
    )
    assert (status, body["code"]) == (409, "cache_dirty")
    assert wl.read_work_item(CONDUCTOR, item_id).decision == ""

    status, body = await _rebuild(CONDUCTOR)
    assert status == 200, body
    assert wl.cache_dirty(CONDUCTOR) is None
    status, body = await _get(routes.api_work_ledger_get, "/api/work-ledger", CONDUCTOR)
    assert status == 200, body


@pytest.mark.asyncio
async def test_a_write_queued_behind_the_lock_rechecks_the_dirty_flag_under_it(monkeypatch):
    """The early dirty check runs before the board lock. A write ahead of this one
    can mark the cache dirty (its undo failed) after that check passed; the write
    must look again once it holds the lock, or it commits on the damage."""
    import asyncio

    _real_units(monkeypatch)
    item_id = await _board()

    async def _hold_the_board() -> tuple[asyncio.Future[None], asyncio.Event]:
        """Hold CONDUCTOR's board lock in a helper task until the returned event is set."""
        held, release = asyncio.Event(), asyncio.Event()

        async def _holder() -> None:
            async with routes._board_lock(CONDUCTOR):
                held.set()
                await await_until(release)

        holder = asyncio.ensure_future(_holder())
        await await_until(held)
        return holder, release

    holder, release = await _hold_the_board()
    queued = asyncio.ensure_future(
        _record(CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "go"})
    )
    await until_parked(
        routes._BOARD_LOCKS._locks[CONDUCTOR][0],
        describe=lambda: f"queued.done()={queued.done()}",
    )
    assert not queued.done()  # past the early check, waiting on the lock
    wl.mark_cache_dirty(CONDUCTOR, "the write ahead could not be undone")
    release.set()
    await await_until(holder)

    status, body = await await_until(queued, what="the queued write behind the released board lock")
    assert (status, body["code"]) == (409, "cache_dirty"), body
    assert wl.read_work_item(CONDUCTOR, item_id).decision == ""

    # The same race on the worker's route.
    wl.clear_cache_dirty(CONDUCTOR)
    holder, release = await _hold_the_board()
    queued = asyncio.ensure_future(_report(WORKER, {"status": "progress", "summary": "x"}))
    await until_parked(
        routes._BOARD_LOCKS._locks[CONDUCTOR][0],
        describe=lambda: f"queued.done()={queued.done()}",
    )
    assert not queued.done()
    wl.mark_cache_dirty(CONDUCTOR, "the write ahead could not be undone")
    release.set()
    await await_until(holder)
    status, body = await await_until(queued, what="the queued write behind the released board lock")
    assert (status, body["code"]) == (409, "cache_dirty"), body
    assert wl.read_work_item(CONDUCTOR, item_id).status is None


@pytest.mark.asyncio
async def test_a_failed_undo_flags_the_cache_dirty(monkeypatch):
    _real_units(monkeypatch, worker_lands=False)
    item_id = await _board()

    def _broken(*_a: Any, **_k: Any) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(routes.work_ledger, "restore_snapshot", _broken)
    status, body = await _report(WORKER, {"status": "progress", "summary": "lost"})
    assert (status, body["code"]) == (503, "crew_log_unrecorded")
    assert wl.cache_dirty(CONDUCTOR) == "an unrecorded write could not be undone"
    status, body = await _get(routes.api_work_ledger_get, "/api/work-ledger", CONDUCTOR)
    assert (status, body["code"]) == (409, "cache_dirty")
    assert item_id


@pytest.mark.asyncio
async def test_a_reused_slot_is_not_overwritten_when_its_first_goal_never_appended(monkeypatch):
    """A slot's SECOND board must not be replaced by the first one the log still holds.

    The neighbouring guard compares ``goal_version`` only when the cached header
    carries ``recorded_at``, and ``recorded_at`` is stamped only once a goal entry
    has landed. So a board's FIRST goal -- committed to the cache, its append lost
    to the crash window -- leaves the header unstamped and skips the guard, which is
    the very case the guard's own comment says it exists for.

    That matters on a REUSED slot. The crew log is append-only, so the first board's
    entries outlive its ledger directory: the fold can still produce the purged board
    forever after. Adopting it would silently replace the live board with the dead
    one, and nothing afterwards takes that back -- the generation is the only thing
    that distinguishes them, and it is minted once per board.
    """
    from datetime import timedelta

    _real_units(monkeypatch)
    item_id = await _board()
    board_a = wl.read_conductor(CONDUCTOR)
    assert board_a.recorded_at and board_a.generation

    # Board A finishes and the sweep reaps its directory. Its ENTRIES remain.
    assert (await _record(CONDUCTOR, {"action": "verdict", "item_id": item_id, "verdict": "pass"}))[
        0
    ] == 200
    status, body = await _record(
        CONDUCTOR, {"action": "close", "item_id": item_id, "state": "accepted"}
    )
    assert status == 200, body
    assert wl.purge_conductor(CONDUCTOR, allow_unreadable=False, idle_for=timedelta(0))
    assert wl.read_conductor(CONDUCTOR) is None

    # The slot is reused. Board B's first goal commits; its entry never lands.
    #
    # This models the CRASH window, not a refused append: the process dies between
    # the cache commit and the record append, so nothing observes a failure. Hence
    # both stubs. ``on_work_recorded`` answering True is what keeps the handler's
    # rollback from firing, and suppressing the stamp is what leaves ``recorded_at``
    # empty -- a stub that only did the first would still stamp the header, because
    # the handler would believe the entry had landed.
    landed = routes.crew_log_emit.on_work_recorded
    stamp = routes._mark_goal_recorded
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    monkeypatch.setattr(routes, "_mark_goal_recorded", lambda slot: None)
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "second life", "round": 1})
    assert status == 200, body
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", landed)
    monkeypatch.setattr(routes, "_mark_goal_recorded", stamp)

    board_b = wl.read_conductor(CONDUCTOR)
    assert board_b.recorded_at == ""  # the guard's precondition is falsy here
    assert board_b.generation and board_b.generation != board_a.generation

    # The fold can only produce A, so the rebuild must refuse rather than adopt it.
    with pytest.raises(wl.WorkLedgerError) as caught:
        wl.rebuild_from_projection(CONDUCTOR)
    assert caught.value.code == wl.CODE_CREW_LOG_INCOMPLETE

    # B survives. Asserted on the GENERATION, not just the goal text: the goal could
    # match by coincidence, whereas the generation is what identifies the board.
    kept = wl.read_conductor(CONDUCTOR)
    assert kept.generation == board_b.generation
    assert kept.goal == "second life"


@pytest.mark.asyncio
async def test_a_first_goal_the_record_holds_still_rebuilds(monkeypatch):
    """The partner to the refusal above, and the reason it means anything.

    A guard that refused EVERY board whose header is unstamped would satisfy the
    test above just as well as a correct one. This pins the other side: a board
    whose goal did reach the record rebuilds, and keeps its own generation.
    """
    _real_units(monkeypatch)
    await _board()
    before = wl.read_conductor(CONDUCTOR)
    assert before.recorded_at and before.generation

    wl.rebuild_from_projection(CONDUCTOR)

    after = wl.read_conductor(CONDUCTOR)
    assert after.generation == before.generation
    assert after.goal == "ship it"


def test_supplemental_worker_units_use_append_order_not_the_header_clock(monkeypatch):
    """An ``also_slots`` worker's later report wins even when its header clock is older.

    The sibling of ``test_work_fold_uses_append_order_when_header_clocks_go_backward``,
    for the OTHER route units reach this fold by. A worker named through ``also_slots``
    -- one bound before the board was recorded -- does not come from the fold's own unit
    list, so it was still being ordered by the header clock while every other unit in the
    same fold was ordered causally. Both land in one fold and a later entry applies over
    an earlier one, so that inconsistency let a backward clock step across the worker's
    reset fold its OLDER report last, overwriting the latest status and summary.
    """
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, emit, store

    older_unit = "u-worker-clock-older"
    newer_unit = "u-worker-clock-newer"
    monkeypatch.setattr(emit, "enabled", lambda: True)

    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    created = wl.apply_conductor_action(
        CONDUCTOR, "create", title="item one", acceptance=ACCEPTANCE
    )
    item_id = created["item"].item_id
    _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)

    # The board's own entries, in the conductor's unit: the fold builds an item row from
    # the create, and the worker's reports below land on that row.
    board_unit = "u-board-clock"
    monkeypatch.setattr(store, "now_ms", lambda: 3_000)
    opened = CrewLog.create(
        lg.KIND_SESSION, board_unit, owner="raymond", agent="kirocrew", slot=CONDUCTOR
    )
    del opened
    mine = {"slot": CONDUCTOR, "actor": "conductor", "by": CONDUCTOR}
    assert emit.on_work_recorded(
        board_unit, {**mine, "action": "goal", "goal": "ship it", "round": 1, "depth": 0}
    )
    assert emit.on_work_recorded(
        board_unit,
        {
            **mine,
            "action": "create",
            "item_id": item_id,
            "title": "item one",
            "acceptance": ACCEPTANCE,
        },
    )

    # The worker's FIRST unit, appended first, carries the later wall clock.
    monkeypatch.setattr(store, "now_ms", lambda: 2_000)
    first = CrewLog.create(
        lg.KIND_SESSION, older_unit, owner="raymond", agent="kirocrew", slot=WORKER
    )
    del first
    assert emit.on_work_recorded(
        older_unit,
        {
            "slot": CONDUCTOR,
            "actor": "worker",
            "by": WORKER,
            "action": "report",
            "item_id": item_id,
            "status": "blocked",
            "summary": "actually older",
        },
    )

    # The worker resets. Its replacement unit is created and appended LATER, but an NTP
    # correction gives it the earlier header clock, so the raw store order is backwards.
    monkeypatch.setattr(store, "now_ms", lambda: 1_000)
    second = CrewLog.create(
        lg.KIND_SESSION, newer_unit, owner="raymond", agent="kirocrew", slot=WORKER
    )
    del second
    assert emit.on_work_recorded(
        newer_unit,
        {
            "slot": CONDUCTOR,
            "actor": "worker",
            "by": WORKER,
            "action": "report",
            "item_id": item_id,
            "status": "progress",
            "summary": "actually newer",
        },
    )

    folded = projection.read_slot_projection(CONDUCTOR, "work", also_slots=[WORKER])
    items = {row["item_id"]: row for row in folded.value["items"]}
    assert items[item_id]["summary"] == "actually newer"
    assert items[item_id]["status"] == "progress"


@pytest.mark.asyncio
async def test_a_dirty_cache_whose_write_outran_the_record_can_still_rebuild(monkeypatch):
    """The dirty flag's documented cure has to work in the state that SETS the flag.

    ``test_a_dirty_cache_refuses_every_route_until_a_rebuild_clears_it`` already shows a
    rebuild clearing the flag, but on a board whose cache is NOT ahead of the record --
    every write in that fixture was recorded. The flag is set by a different situation:
    an unrecorded write whose undo ALSO failed, which is what leaves the cache holding a
    mutation the fold does not have.

    That is precisely the state :func:`_refuse_fold_behind_cache` exists to refuse, so it
    is the state in which the cure could be blocked by the guard -- the refusal names a
    rebuild as the way out while the rebuild refuses because the cache is ahead. If that
    were so, the board would be locked with its only documented exit closed, which no
    amount of operator patience resolves. This pins the cure to the situation rather than
    to a convenient fixture.
    """
    _real_units(monkeypatch, worker_lands=False)
    item_id = await _board()
    healthy_undo = routes.work_ledger.restore_snapshot

    def _broken(*_a: Any, **_k: Any) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(routes.work_ledger, "restore_snapshot", _broken)
    status, body = await _report(WORKER, {"status": "progress", "summary": "lost"})
    assert (status, body["code"]) == (503, "crew_log_unrecorded")
    assert wl.cache_dirty(CONDUCTOR) == "an unrecorded write could not be undone"

    # The operator's recovery runs in a healthy process: the undo that failed is not
    # broken for all time, and the rebuild does not depend on it anyway.
    monkeypatch.setattr(routes.work_ledger, "restore_snapshot", healthy_undo)

    status, body = await _rebuild(CONDUCTOR)
    assert status == 200, body
    assert wl.cache_dirty(CONDUCTOR) is None
    assert item_id


@pytest.mark.parametrize("when", ["after-discovery", "as-its-log-opens"])
def test_a_unit_retention_removes_mid_rebuild_stops_the_rebuild_before_any_write(monkeypatch, when):
    """Retention keeps its own listing, so it can remove a worker unit the rebuild's held
    listing still names. The worker's units then cannot be listed whole, and folding that
    worker as empty would rebuild its item without its only report. The rebuild refuses
    instead, before any write, and the next rebuild reads the store as it now stands.

    Retention can land before the unit's header is read or between that read and its log
    opening; both read as "rebuild again"."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, emit, store

    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    item_id = wl.apply_conductor_action(
        CONDUCTOR, "create", title="item one", acceptance=ACCEPTANCE
    )["item"].item_id
    monkeypatch.setattr(emit, "enabled", lambda: True)

    board_unit, reported_unit, idle_unit = "u-board-mid", "u-worker-report", "u-worker-idle"
    for unit, slot in ((board_unit, CONDUCTOR), (reported_unit, WORKER), (idle_unit, WORKER)):
        handle = CrewLog.create(lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=slot)
        del handle
    mine = {"slot": CONDUCTOR, "actor": "conductor", "by": CONDUCTOR}
    assert emit.on_work_recorded(
        board_unit, {**mine, "action": "goal", "goal": "ship it", "round": 1, "depth": 0}
    )
    assert emit.on_work_recorded(
        board_unit,
        {
            **mine,
            "action": "create",
            "item_id": item_id,
            "title": "item one",
            "acceptance": ACCEPTANCE,
        },
    )
    assert emit.on_work_recorded(
        reported_unit,
        {
            "slot": CONDUCTOR,
            "actor": "worker",
            "by": WORKER,
            "action": "report",
            "item_id": item_id,
            "status": "blocked",
            "summary": "only in the worker's log",
        },
    )

    def _recorded_here(unit: str) -> list[str]:
        handle = projection.open_session_log(unit)
        assert handle is not None
        entries = handle.iter_from(1, known=projection.KNOWN_TYPES)
        return [e.data["action"] for e in entries if e.type == "work/recorded"]

    # In this test's own data home: the parametrized runs share unit ids.
    assert _recorded_here(board_unit) == ["goal", "create"]
    assert _recorded_here(reported_unit) == ["report"]
    before = wl.read_work_item(CONDUCTOR, item_id)

    naming_board = projection.work_slots_naming_board

    def _retention_runs_after_discovery(slot: str) -> Any:
        named = naming_board(slot)
        assert store.remove_unit(lg.KIND_SESSION, idle_unit, guard=lambda _d: True) == (
            store.REMOVE_REMOVED
        )
        return named

    open_log = projection.open_session_log

    def _retention_runs_as_the_log_opens(unit_id: str) -> Any:
        if unit_id == idle_unit:
            assert store.remove_unit(lg.KIND_SESSION, idle_unit, guard=lambda _d: True) == (
                store.REMOVE_REMOVED
            )
        return open_log(unit_id)

    if when == "after-discovery":
        monkeypatch.setattr(projection, "work_slots_naming_board", _retention_runs_after_discovery)
    else:
        monkeypatch.setattr(projection, "open_session_log", _retention_runs_as_the_log_opens)
    with pytest.raises(wl.WorkLedgerError) as refused:
        wl.rebuild_from_projection(CONDUCTOR)
    assert refused.value.code == wl.CODE_CREW_LOG_INCOMPLETE
    assert wl.read_work_item(CONDUCTOR, item_id) == before

    monkeypatch.setattr(projection, "work_slots_naming_board", naming_board)
    monkeypatch.setattr(projection, "open_session_log", open_log)
    wl.rebuild_from_projection(CONDUCTOR)
    rebuilt = wl.read_work_item(CONDUCTOR, item_id)
    assert (rebuilt.status, rebuilt.summary) == ("blocked", "only in the worker's log")


def test_a_store_the_rebuild_cannot_read_answers_as_unreadable_crew_log_data(monkeypatch):
    """Only a listed unit that changed under the rebuild reads as "rebuild again". A
    permission or I/O failure inside the held listing is a store no retry clears, so it
    reaches the caller as a ``CrewLogError`` (the handler's unreadable crew log), not as
    an ``OSError`` the handler would answer as a failed write to try again."""
    from kiro_crew.crew_log import store
    from kiro_crew.crew_log.errors import CrewLogError

    wl.ensure_conductor(CONDUCTOR, goal="ship it")

    def _unreadable(_slot: str) -> Any:
        raise PermissionError("crew log root is not readable")

    monkeypatch.setattr(projection, "work_slots_naming_board", _unreadable)
    with pytest.raises(CrewLogError) as raised:
        wl.rebuild_from_projection(CONDUCTOR)
    assert not isinstance(raised.value, store.ListedUnitUnreadable)
    assert isinstance(raised.value.__cause__, PermissionError)


@pytest.mark.parametrize("units_of", ["work_crew_log_units", "panel_crew_log_units"])
def test_a_slot_unit_list_raises_under_a_held_listing_when_a_listed_unit_is_gone(units_of):
    """Under a held listing a listed unit that is gone raises, so the holder
    stands down instead of deciding on a slot that only looks empty. A fresh read
    once the hold ends lists the units that are left."""
    from kiro_crew import crew_log as lg
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import CrewLog, store

    for unit in ("u-units-kept", "u-units-gone"):
        handle = CrewLog.create(
            lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=WORKER
        )
        del handle
    units = getattr(session_ledger, units_of)

    with store.held_listing():
        assert store.remove_unit(lg.KIND_SESSION, "u-units-gone", guard=lambda _d: True) == (
            store.REMOVE_REMOVED
        )
        with pytest.raises(store.ListedUnitUnreadable):
            units(WORKER)
    assert units(WORKER) == ("u-units-kept",)


@pytest.mark.parametrize(
    ("units_of", "order_file"),
    [
        ("work_crew_log_units", "work-unit-order"),
        ("panel_crew_log_units", "panel-unit-order"),
        ("crew_log_units", "unit-order"),
    ],
)
def test_a_unit_order_file_that_does_not_decode_raises_as_unreadable_crew_log_data(
    units_of, order_file
):
    """Under a held listing an order file that is not UTF-8 raises a ``CrewLogError``
    naming it, which the rebuild's handler answers as an unreadable crew log, and not
    as "the store changed" or an unhandled decode error. A plain read still places the
    unit by succession."""
    from kiro_crew import crew_log as lg
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import CrewLog, store
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.session_ledger_layout import _control_file

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-order-bytes", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    _control_file(WORKER, order_file, create=True).write_bytes(b"u-order-bytes\n\xff\xfe\n")
    units = getattr(session_ledger, units_of)

    with store.held_listing():
        with pytest.raises(CrewLogError) as raised:
            units(WORKER)
    assert not isinstance(raised.value, store.ListedUnitUnreadable)
    assert raised.value.field == order_file
    assert units(WORKER) == ("u-order-bytes",)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="a mode-0 directory is readable here"
)
def test_a_listed_unit_still_in_the_root_keeps_its_own_read_failure():
    """A listed unit that is still in the root but cannot be read is not "the store
    changed": its read failure reaches the holder as itself, so a rebuild answers an
    unreadable store, not "rebuild again"."""
    from kiro_crew import crew_log as lg
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import CrewLog, store

    for unit in ("u-read-older", "u-read-locked"):
        handle = CrewLog.create(
            lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=WORKER
        )
        del handle
    locked = store.crew_log_dir(lg.KIND_SESSION, "u-read-locked")
    own_mode = locked.stat().st_mode

    with store.held_listing():
        os.chmod(locked, 0)
        try:
            with pytest.raises(PermissionError):
                session_ledger.work_crew_log_units(WORKER)
        finally:
            os.chmod(locked, own_mode)


@pytest.mark.parametrize("when", ["before-the-read", "before-its-header", "as-the-segment-opens"])
def test_a_listed_units_segment_gone_mid_read_raises_instead_of_reading_no_entries(
    monkeypatch, when
):
    """A fold reads a unit's entries segment by segment. Under a held listing that names
    the unit, a segment retention unlinks after the handle opened is the store changing:
    the read raises rather than yielding no entries, so the holder never decides on a
    unit that only looks empty. Outside a hold the same read still yields nothing."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-seg-gone", owner="raymond", agent="kirocrew", slot=WORKER
    )
    handle.append(
        "session/opened",
        {
            "agent": "kirocrew",
            "slot": WORKER,
            "model": "opus",
            "cwd": "/w",
            "owner": "raymond",
            "resumed": False,
        },
        src="gateway",
    )
    (segment,) = store.segment_paths(lg.KIND_SESSION, "u-seg-gone")

    listed_then_gone = False
    if when == "before-its-header":
        own_segment_paths = store.segment_paths

        def _listed_then_gone(kind: str, unit_id: str) -> Any:
            paths = own_segment_paths(kind, unit_id)
            if listed_then_gone and unit_id == "u-seg-gone":
                for path in paths:
                    path.unlink(missing_ok=True)
            return paths

        monkeypatch.setattr(store, "segment_paths", _listed_then_gone)
    if when == "as-the-segment-opens":
        own_first_seq = store._read_first_entry_seq

        def _then_gone(path: Any) -> Any:
            seq = own_first_seq(path)
            if store.listing_held():
                path.unlink()
            return seq

        monkeypatch.setattr(store, "_read_first_entry_seq", _then_gone)

    with store.held_listing():
        if when == "before-the-read":
            segment.unlink()
        listed_then_gone = True
        with pytest.raises(store.ListedUnitUnreadable):
            list(handle.iter_from(1))
    listed_then_gone = False
    assert list(handle.iter_from(1)) == []


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="a mode-0 file is readable here"
)
def test_a_listed_units_unreadable_segment_keeps_its_own_failure_though_its_directory_lists():
    """A held read of a unit's opening that fails on a segment it cannot read keeps
    that failure. The unit's directory still lists, so a probe of it would call the
    unit "leaving"; the failure the read met decides instead, and the holder answers an
    unreadable store, not "rebuild again"."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store, store_units

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-segment-locked", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    (segment,) = store.segment_paths(lg.KIND_SESSION, "u-segment-locked")
    own_mode = segment.stat().st_mode

    with store.held_listing():
        os.chmod(segment, 0)
        try:
            with pytest.raises(PermissionError):
                store_units._opening_data(lg.KIND_SESSION, "u-segment-locked")
        finally:
            os.chmod(segment, own_mode)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="a mode-0 file is readable here"
)
def test_a_listed_units_header_read_keeps_its_own_failure_though_its_directory_lists():
    """A held read of a unit's header that fails on a segment it cannot read keeps that
    failure, as the opening's read does: the unit's directory still lists, so a probe of
    it alone would call the unit "leaving" and the rebuild would answer "rebuild again"
    for a fault no retry clears."""
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog, store, store_units

    handle = CrewLog.create(
        lg.KIND_SESSION, "u-header-locked", owner="raymond", agent="kirocrew", slot=WORKER
    )
    del handle
    (segment,) = store.segment_paths(lg.KIND_SESSION, "u-header-locked")
    own_mode = segment.stat().st_mode

    with store.held_listing():
        os.chmod(segment, 0)
        try:
            with pytest.raises(PermissionError):
                store_units._unit_header_object(lg.KIND_SESSION, "u-header-locked")
        finally:
            os.chmod(segment, own_mode)


def test_a_listed_unit_retention_is_still_emptying_reads_as_the_store_changing():
    """Retention unlinks a unit's segments before its directory. A held read that meets
    the directory with its segments gone is the store changing, so the holder is told
    to read again rather than that the store cannot be read."""
    from kiro_crew import crew_log as lg
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import CrewLog, store

    for unit in ("u-emptying-older", "u-emptying"):
        handle = CrewLog.create(
            lg.KIND_SESSION, unit, owner="raymond", agent="kirocrew", slot=WORKER
        )
        del handle

    with store.held_listing():
        for segment in store.segment_paths(lg.KIND_SESSION, "u-emptying"):
            segment.unlink()
        assert store.crew_log_dir(lg.KIND_SESSION, "u-emptying").is_dir()
        with pytest.raises(store.ListedUnitUnreadable):
            session_ledger.work_crew_log_units(WORKER)


def test_a_steer_falls_back_to_its_plain_read_when_its_held_read_meets_the_store_changing(
    monkeypatch,
):
    """A steer on a board with no live session takes a held listing first and, when a
    read under it fails, places the board's units with a plain read instead, as it
    does on main, rather than refusing the steer."""
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import store
    from kiro_crew.crew_log.errors import CODE_BAD_HEADER
    from kiro_crew.dashboard.handlers import work_ledger_worker

    def units_of(_board: str) -> tuple[str, ...]:
        if store.listing_held():
            raise store.ListedUnitUnreadable("a listed unit left", code=CODE_BAD_HEADER, field="id")
        return ("u-still-here",)

    monkeypatch.setattr(session_ledger, "work_crew_log_units", units_of)

    assert work_ledger_worker._steer_unit(SimpleNamespace(sessions={}), (), CONDUCTOR) == (
        "u-still-here"
    )


def test_a_worker_baseline_does_not_regress_a_recorded_conductor_goal(monkeypatch):
    """A baseline folded after a conductor goal must not put the older goal back.

    ``goal_version``, the goal TEXT and the round travel together, so one comparison has to
    gate all three: a version that admits only a newer write while the text beside it takes
    any later writer leaves the state naming a version it does not hold. A worker baseline
    is the entry that reaches that seam: it carries the board's header fields for a board
    the record never saw set, it is not version-stamped, and it can fold after the
    conductor's own goal.

    The partner case is in
    ``test_a_baseline_still_supplies_the_header_when_the_record_has_no_goal`` -- without it
    a fold that ignored every baseline header field would satisfy this test too.
    """
    state = projection._work_start()
    projection._work_apply_header(
        state, {"action": "goal", "goal": "ship it, then rest", "round": 2, "goal_version": 2}
    )
    assert (state["goal"], state["round"], state["goal_version"]) == ("ship it, then rest", 2, 2)

    # The stale baseline arrives afterwards, carrying the board's ORIGINAL goal and round.
    projection._work_apply_header(state, {"action": "report", "goal": "ship it", "board_round": 1})
    assert state["goal"] == "ship it, then rest"
    assert state["round"] == 2
    assert state["goal_version"] == 2


def test_a_baseline_still_supplies_the_header_when_the_record_has_no_goal(monkeypatch):
    """The partner: a baseline is the ONLY header source for a pre-projection board.

    This is the job the baseline exists for, so the guard above must not cost it. A board
    whose goal write was never recorded has ``goal_version`` 0, and the baseline's fields
    are then the best the record has.
    """
    state = projection._work_start()
    projection._work_apply_header(state, {"action": "report", "goal": "ship it", "board_round": 1})
    assert state["goal"] == "ship it"
    assert state["round"] == 1


@pytest.mark.asyncio
async def test_cancelled_record_drains_its_append_before_reraising(monkeypatch):
    """The record route's transaction drains, like the report route's beside it.

    Both commit the cache and then append the log. A cancellation landing between
    the two leaves a committed cache write the record never saw, and gives the
    board lock back with that divergence in it.
    """
    _real_units(monkeypatch)
    item_id = await _board()
    entered = threading.Event()
    release = threading.Event()
    append = routes.crew_log_emit.on_work_recorded

    def _blocked_append(unit: str, data: dict[str, Any]) -> bool:
        if data.get("action") == "decide":
            entered.set()
            if not release.wait(2):
                raise AssertionError("the cancellation test did not release the append")
        return append(unit, data)

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _blocked_append)
    pending = asyncio.create_task(
        _record(CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "ship it"})
    )
    try:
        assert await asyncio.to_thread(entered.wait, 2), "the append worker was not entered"
        # The route is parked on the future that shields the transaction, and the cancel
        # kills that future. It has taken the cancel once it is parked on a new one (the
        # drain waiting on the transaction again) or has ended. Only from there can the
        # check below see an escape, so it cannot pass because the cancel is still on its
        # way. (`until_parked` reads asyncio's private waiter list the same way.)
        parked_on = pending._fut_waiter
        pending.cancel()
        await async_wait_until(
            lambda: pending.done() or pending._fut_waiter not in (None, parked_on),
            describe=lambda: (
                f"done={pending.done()}, still parked on the cancelled future: "
                f"{pending._fut_waiter is parked_on}"
            ),
        )
        assert (
            not pending.done()
        ), "cancellation escaped before the append-or-rollback transaction drained"
        # And it stays parked while the append is blocked. Shielded, so the window
        # does not cancel the route a second time.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(pending), timeout=0.05)
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await await_until(pending, what="the cancelled write after its blocked append is released")

    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and item.decision == "ship it"


@pytest.mark.asyncio
async def test_a_deeply_nested_acceptance_is_refused_before_writing(recorded):
    """Redaction walks every nested string, so the caller chooses its depth.

    Unbounded, that walk exhausts the stack and the ``RecursionError`` leaves the
    route as a 500. The refusal belongs with every other unusable field instead: a
    400, before a lock is taken or a byte written. The bound also means a far
    deeper body is refused at the bound rather than by recursing into it.

    The partner case is
    ``test_non_colliding_nested_acceptance_round_trips_through_cache_and_log``,
    whose three-level acceptance must still reach both the cache and the log --
    without it a bound of zero would satisfy this test.
    """
    wl.ensure_conductor(CONDUCTOR, goal="ship it")
    deep: Any = "bottom"
    for _ in range(64):
        deep = {"nested": deep}

    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "deep", "acceptance": deep}
    )

    assert (status, body["code"]) == (400, wl.CODE_INVALID_VALUE), body
    assert "deeper than" in body["error"]
    assert recorded == []


def test_a_rebuild_holds_a_fold_created_items_lock_through_its_undo(monkeypatch):
    """The lock of an item the fold CREATES is held until the rebuild is over.

    A plain contention test would pass either way, because the rebuild takes that
    lock in both shapes. What matters is WHEN it lets go. Released as soon as that
    item's files were written, the lock leaves a window: the write routes take an
    item's lock alone and never the conductor lock, so a second gateway commits a
    report there -- and a not-yet-present item's footprint snapshot is ``None``, so
    the undo unlinks that committed write without a trace.

    So this fails the rebuild AFTER the new item lands, and asks at undo time
    whether another holder could take that item's lock. It must not be able to.
    """
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    new_id = "it_0000abcd"
    stray_id = "it_0000dead"
    conductor = CrewLog.create(
        lg.KIND_SESSION, "u-conductor", owner="raymond", agent="kirocrew", slot=CONDUCTOR
    )
    mine = {"slot": CONDUCTOR, "actor": "conductor", "by": CONDUCTOR}
    conductor.append(
        "work/recorded",
        {**mine, "action": "goal", "goal": "recorded goal", "round": 1},
        src="gateway",
    )
    conductor.append(
        "work/recorded",
        {
            **mine,
            "action": "create",
            "item_id": new_id,
            "title": "recorded",
            "event": "recorded",
            "event_kind": "create",
        },
        src="gateway",
    )
    # The fold names `new_id`, which the cache does NOT hold -- so the rebuild
    # creates it. The stray gives the post-loop pass something to read, which is
    # where the failure below is injected.
    wl.ensure_conductor(CONDUCTOR, goal="cache goal")
    stray = wl.item_path(CONDUCTOR, stray_id)
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text(json.dumps({"item_id": stray_id, "title": "stray"}), encoding="utf-8")

    real_read = wl.read_work_item

    def _fail_once_the_new_item_has_landed(slot: str, item_id: str, *, strict: bool = False):
        if item_id == stray_id and wl.item_path(CONDUCTOR, new_id).exists():
            raise OSError("disk full, after the new item landed")
        return real_read(slot, item_id, strict=strict)

    took_the_lock = threading.Event()
    arrived = threading.Event()
    observed: dict[str, bool] = {}
    real_restore = wl._restore_files
    real_open_lock = wl._open_lock

    class _ArrivalLock:
        """What ``_open_lock`` returns, reporting the probe's arrival before it takes the lock.

        ``item_lock`` reads ``_open_lock`` by name when it is called, so this stands in for
        it once the rebuild holds the new item's lock. The probe is reported at the lock,
        which "the thread started" is not, and then takes the real lock behind it.
        """

        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            arrived.set()
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    def _ask_at_undo_time(snapshot):
        monkeypatch.setattr(
            wl, "_open_lock", lambda path, **kwargs: _ArrivalLock(real_open_lock(path, **kwargs))
        )
        probe = threading.Thread(target=_hold_briefly, daemon=True)
        probe.start()
        # Recorded here and asserted once the rebuild has raised: it swallows whatever its
        # undo raises, so an assertion in this hook would never reach the test.
        observed["arrived"] = arrived.wait(default_timeout())
        observed["held_at_undo"] = not took_the_lock.wait(1.5)
        return real_restore(snapshot)

    def _hold_briefly() -> None:
        with wl.item_lock(CONDUCTOR, new_id, create=False):
            took_the_lock.set()

    monkeypatch.setattr(wl, "read_work_item", _fail_once_the_new_item_has_landed)
    monkeypatch.setattr(wl, "_restore_files", _ask_at_undo_time)

    with pytest.raises(OSError):
        wl.rebuild_from_projection(CONDUCTOR)

    assert observed["arrived"], "the probe never reached the fold-created item's lock"
    assert observed["held_at_undo"], (
        "the fold-created item's lock was free while the undo ran, so a concurrent "
        "write could land in that window and be unlinked by it"
    )


@pytest.mark.asyncio
async def test_a_pruned_middle_unit_is_detected_when_the_cache_holds_its_cap_of_events(
    monkeypatch,
):
    """The pruned unit does not have to be the newest one.

    At the cap a count comparison says nothing, and checking only the NEWEST cached
    event leaves a middle one unguarded: its unit is gone, the count still matches
    and so does the latest id, so a rebuild would put an older event in its place
    and clear the dirty flag on the way out. Every comparable cached event is
    therefore checked by identity, and this pins that the MIDDLE one is what the
    refusal names -- the newest-only check passes this scenario.
    """
    monkeypatch.setattr(wl, "MAX_EVENTS_PER_ITEM", 3)
    _real_units(monkeypatch)
    item_id = await _board()
    real_append = routes.crew_log_emit.on_work_recorded

    for n in range(2):
        status, body = await _record(
            CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": f"round {n}"}
        )
        assert status == 200, body

    # This decision lands in the cache and its entry never reaches the record. One
    # more recorded write follows, so it ends up in the MIDDLE of the cached window
    # rather than at its end.
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    status, body = await _record(
        CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "middle, lost"}
    )
    assert status == 200, body

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", real_append)
    status, body = await _record(
        CONDUCTOR, {"action": "decide", "item_id": item_id, "decision": "newest, recorded"}
    )
    assert status == 200, body

    cached = wl.read_events(CONDUCTOR, item_id)
    assert len(cached) == 3, [event.text for event in cached]

    with pytest.raises(wl.WorkLedgerError) as caught:
        wl.rebuild_from_projection(CONDUCTOR)

    assert caught.value.code == wl.CODE_CREW_LOG_INCOMPLETE
    assert cached[1].id in str(caught.value), caught.value
    assert wl.read_work_item(CONDUCTOR, item_id).decision == "newest, recorded"


def test_a_new_generation_resets_the_boards_own_entry_count_and_epoch():
    """``entries`` and ``first_entry_at`` belong to the board, so they reset with it.

    Both are rendered as that board's metadata, and ``first_entry_at`` is the epoch
    that separates an item created before the board's first recorded entry from one
    created after. Carried across a reset, a reused slot's new board inherits the old
    board's entry count and the old board's epoch, which dates its own items as
    predating it.

    Asserted directly as well as through the fold: the epoch's two values can land in
    the same second, so comparing timestamps end to end would be flaky, while the
    reset itself is exact.
    """
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    state = projection._work_start()
    state["entries"] = 5
    state["first_entry_at"] = "2020-01-01T00:00:00+00:00"
    state["slot"] = CONDUCTOR
    state["generation"] = "gen-old"

    projection._work_reset_board(state)

    fresh = projection._work_start()
    assert state["entries"] == fresh["entries"], state
    assert state["first_entry_at"] == fresh["first_entry_at"], state
    assert state["slot"] == CONDUCTOR, "the slot binding is the fold's, not the board's"
    assert state["generation"] == "gen-old", "the caller assigns the new generation itself"

    # End to end: two entries for one board, then a third opening a new generation.
    unit = CrewLog.create(
        lg.KIND_SESSION, "u-conductor", owner="raymond", agent="kirocrew", slot=CONDUCTOR
    )
    old = {"slot": CONDUCTOR, "actor": "conductor", "by": CONDUCTOR, "generation": "gen-0001"}
    unit.append(
        "work/recorded", {**old, "action": "goal", "goal": "old board", "round": 1}, src="gateway"
    )
    unit.append(
        "work/recorded",
        {
            **old,
            "action": "create",
            "item_id": "it_0000aaaa",
            "title": "old",
            "event": "x",
            "event_kind": "create",
        },
        src="gateway",
    )
    before = projection.read_slot_projection(CONDUCTOR, "work").value["conductor"]
    assert before["entries"] == 2, before

    unit.append(
        "work/recorded",
        {**old, "generation": "gen-0002", "action": "goal", "goal": "new board", "round": 1},
        src="gateway",
    )

    after = projection.read_slot_projection(CONDUCTOR, "work").value["conductor"]
    assert after["goal"] == "new board", after
    assert after["entries"] == 1, after


def test_a_generationless_straggler_is_omitted_once_a_stamped_board_is_live():
    """A stamped board is live, so an entry carrying no generation is not its.

    The stamp is minted with the board and every entry of a stamped board carries it,
    so a generationless entry belongs to an earlier board under this slot -- purged,
    or dropped by the reset. The log is append-only, so it outlives that board
    forever and would resurrect its items on every fold. The mismatch branch cannot
    catch it, being reached only when the entry HAS a generation to disagree with,
    and the rebuild guard cannot either: it compares two generations and needs both
    non-empty.

    The finding's own vector is a worker baseline; a conductor create is used here
    because it materialises an item through the same line with no dependence on the
    baseline payload's shape.
    """
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    unit = CrewLog.create(
        lg.KIND_SESSION, "u-conductor", owner="raymond", agent="kirocrew", slot=CONDUCTOR
    )
    stamped = {
        "slot": CONDUCTOR,
        "actor": "conductor",
        "by": CONDUCTOR,
        "generation": "gen-0002",
    }
    unit.append(
        "work/recorded",
        {**stamped, "action": "goal", "goal": "live board", "round": 1},
        src="gateway",
    )
    unit.append(
        "work/recorded",
        {
            # No generation at all: a straggler from the board this slot held before.
            "slot": CONDUCTOR,
            "actor": "conductor",
            "by": CONDUCTOR,
            "action": "create",
            "item_id": "it_0000dead",
            "title": "the purged board's item",
            "event": "x",
            "event_kind": "create",
        },
        src="gateway",
    )

    board = projection.read_slot_projection(CONDUCTOR, "work").value
    assert board["conductor"]["goal"] == "live board", board["conductor"]
    assert board["items"] == [], board["items"]


def test_a_board_from_before_the_stamp_still_applies_its_own_entries():
    """The partner, in the other direction: over-omitting would erase legacy boards.

    A board recorded before generations existed never adopts one, so its state keeps
    an empty generation and its own generationless entries must still apply. Without
    this, a guard that omitted every generationless entry would satisfy the test
    above while silently emptying every pre-stamp board.
    """
    from kiro_crew import crew_log as lg
    from kiro_crew.crew_log import CrewLog

    legacy_slot = "chat-91-legacy"
    unit = CrewLog.create(
        lg.KIND_SESSION, "u-legacy", owner="raymond", agent="kirocrew", slot=legacy_slot
    )
    old = {"slot": legacy_slot, "actor": "conductor", "by": legacy_slot}  # no generation
    unit.append(
        "work/recorded",
        {**old, "action": "goal", "goal": "legacy board", "round": 1},
        src="gateway",
    )
    unit.append(
        "work/recorded",
        {
            **old,
            "action": "create",
            "item_id": "it_0000cafe",
            "title": "legacy item",
            "event": "x",
            "event_kind": "create",
        },
        src="gateway",
    )

    board = projection.read_slot_projection(legacy_slot, "work").value
    assert board["conductor"]["goal"] == "legacy board", board["conductor"]
    assert [item["item_id"] for item in board["items"]] == ["it_0000cafe"], board["items"]


@pytest.mark.asyncio
async def test_a_header_read_that_answers_none_once_still_carries_the_generation(
    recorded, monkeypatch
):
    """The lock-free header read answers None on a fault as well as on an absent
    ledger, and an entry appended with no generation against a STAMPED board is
    omitted by the fold -- so that answer must not reach the entry. The strict
    re-read establishes the generation and the entry carries it.

    Only the read that FEEDS the entry is faulted. The route reads the record
    earlier too, before it commits, and faulting that one would refuse before the
    entry is ever built -- which would leave this test passing for the wrong reason.
    """
    item_id = await _board()
    stamped = wl.read_conductor(CONDUCTOR)
    assert stamped is not None and stamped.generation

    real_read = wl.read_conductor
    real_report = wl.apply_worker_report
    committed: list[bool] = []
    faulted: list[str] = []

    def _after_commit(*args: Any, **kwargs: Any) -> Any:
        result = real_report(*args, **kwargs)
        committed.append(True)
        return result

    def _none_once_after_commit(slot_key: str, *, strict: bool = False) -> Any:
        if not strict and committed and not faulted:
            faulted.append(slot_key)
            return None
        return real_read(slot_key, strict=strict)

    monkeypatch.setattr(routes.work_ledger, "apply_worker_report", _after_commit)
    monkeypatch.setattr(routes.work_ledger, "read_conductor", _none_once_after_commit)
    recorded.clear()
    status, body = await _report(WORKER, {"status": "progress", "summary": "still stamped"})

    assert status == 200, body
    assert faulted == [CONDUCTOR], "the post-commit read is the one that must fault"
    # The worker's copy and the board's copy carry the same generation.
    assert [data.get("generation") for _unit, data in recorded] == [stamped.generation] * 2
    landed = wl.read_work_item(CONDUCTOR, item_id)
    assert landed is not None and landed.status == "progress"


@pytest.mark.asyncio
async def test_a_header_that_cannot_be_read_is_refused_rather_than_appended(recorded, monkeypatch):
    """When the strict re-read cannot establish the generation either, the write is
    refused and undone: an entry appended generationless here would be dropped by
    the next rebuild, which is an acknowledged report disappearing. Faulted after
    the commit, so the refusal is the generation guard's and not an earlier one's.
    """
    item_id = await _board()
    before = wl.read_work_item(CONDUCTOR, item_id)
    assert before is not None and before.status is None

    real_read = wl.read_conductor
    real_report = wl.apply_worker_report
    committed: list[bool] = []

    def _after_commit(*args: Any, **kwargs: Any) -> Any:
        result = real_report(*args, **kwargs)
        committed.append(True)
        return result

    def _unreadable_after_commit(slot_key: str, *, strict: bool = False) -> Any:
        if not committed:
            return real_read(slot_key, strict=strict)
        if strict:
            raise OSError("header momentarily unreadable")
        return None

    monkeypatch.setattr(routes.work_ledger, "apply_worker_report", _after_commit)
    monkeypatch.setattr(routes.work_ledger, "read_conductor", _unreadable_after_commit)
    recorded.clear()
    status, body = await _report(WORKER, {"status": "progress", "summary": "never appended"})

    assert (status, body["code"]) == (503, "crew_log_unrecorded"), body
    assert recorded == []
    undone = wl.read_work_item(CONDUCTOR, item_id)
    assert undone is not None and undone.status is None and undone.summary == ""


@pytest.mark.asyncio
async def test_a_board_with_no_generation_still_accepts_a_write(recorded):
    """The partner, in the other direction: a board minted before the stamp existed
    carries no generation legitimately, and its writes must still be accepted and
    appended generationless, because the fold applies such a board's own entries. A
    guard that read a MISSING generation as a fault would refuse every write on an
    upgraded deployment, which is the opposite failure from the one above.
    """
    item_id = await _board()
    header = wl.read_conductor(CONDUCTOR)
    assert header is not None
    payload = header.to_dict()
    payload["generation"] = ""
    wl._write_record(wl.conductor_dir(CONDUCTOR) / wl._CONDUCTOR_FILE, payload)
    pre_stamp = wl.read_conductor(CONDUCTOR)
    assert pre_stamp is not None and not (pre_stamp.generation or "")

    recorded.clear()
    status, body = await _report(WORKER, {"status": "progress", "summary": "legacy board"})

    assert status == 200, body
    assert [data.get("generation") for _unit, data in recorded] == [None, None]
    landed = wl.read_work_item(CONDUCTOR, item_id)
    assert landed is not None and landed.status == "progress"
