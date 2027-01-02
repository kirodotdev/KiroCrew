"""The record route's ``action=settle``: many verdicts, one hold of the board's lock.

A settle writes what ``accept_eval settle=true`` found: every passing item gets its
verdict and its close, every other one its verdict, each item's in one append to the crew
log right behind its write. Each row stands alone: it is refused when its item changed since
the check, undone when its own write breaks off, and answered by name, while the others go on.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import (
    _SLOTS,
    CONDUCTOR,
    WORKER,
    _real_units,
    _rebuild,
    _record,
    _report,
    _Slot,
)

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control_replay, wake_lineage, worker_closes_fabric
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_grant_mcp
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.ledger_writes_fabric import report_identity
from kiro_crew.metrics import crew_mode as crew_mode_metrics
from kiro_crew.metrics import work as work_metrics
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished
from kiro_crew.tracing import work as trace_work

# The shared fixtures, bound here by name so pytest registers them for this module.
_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

BAR = {"kind": "file", "path": "/w/report.md"}
DONE = {"status": "done", "summary": "built it", "artifacts": {"report": "/w/report.md"}}


@pytest.fixture
def groups(recorded, monkeypatch) -> list[list[dict[str, Any]]]:
    """The entries of each append, in order."""
    seen: list[list[dict[str, Any]]] = []

    def append(_unit: str, entries: list[dict[str, Any]], **_kw: Any) -> bool:
        seen.append([dict(entry) for entry in entries])
        return True

    monkeypatch.setattr(fabric, "on_work_recorded_together", append)
    return seen


@pytest.fixture
def handed(monkeypatch) -> list[str]:
    """The items whose workers' chats were handed over to be closed."""
    seen: list[str] = []

    async def _hand_over(state: Any, key: str, items: Any) -> tuple[int, list[Any]]:
        seen.extend(item.item_id for item in items)
        return len(seen), []

    monkeypatch.setattr(worker_closes_fabric, "hand_over", _hand_over)
    return seen


@pytest.fixture
def follows(groups, monkeypatch) -> list[tuple[Any, ...]]:
    """What follows each write: grants dropped, counts, traces and audit rows, in order."""
    seen: list[tuple[Any, ...]] = []

    async def _drop_grants(_state: Any, worker: str) -> None:
        seen.append(("grants", worker))

    async def _traced(unit: str, key: str, action: str, **said: Any) -> None:
        before = said.get("before", trace_work.NOT_READ)
        known = (said["actor"], said["item"], said["header"].depth, said["root_kind"]())
        seen.append(("trace", unit, key, action, *known, said["event_id"], before))

    monkeypatch.setattr(work_grant_mcp, "drop_grants", _drop_grants)
    monkeypatch.setattr(trace_work, "recorded", _traced)
    monkeypatch.setattr(routes.trace_binding, "root_kind", lambda state, key: f"root of {key}")
    monkeypatch.setattr(crew_mode_metrics, "board_is_crew_mode", lambda state, key: True)
    for counts in (work_metrics, crew_mode_metrics):
        monkeypatch.setattr(counts, "emit_counter", lambda *said: seen.append(("count", *said)))
    log = SimpleNamespace(log_api_access=lambda **row: seen.append(("audit", row)))
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: log)
    return seen


async def _done_board(count: int) -> list[str]:
    """*count* items of one board, each bound to a worker of its own that reported done."""
    status, body = await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    assert status == 200, body
    ids: list[str] = []
    for index in range(count):
        status, body = await _record(
            CONDUCTOR, {"action": "create", "title": "part", "acceptance": BAR}
        )
        assert status == 200, body
        item_id = body["item"]["item_id"]
        worker = WORKER if not index else f"chat-9-worker-{index}"
        _SLOTS[worker] = _Slot(created_by=CONDUCTOR)
        bind = {"action": "bind", "item_id": item_id, "worker_session_key": worker}
        status, body = await _record(CONDUCTOR, bind)
        assert status == 200, body
        status, body = await _report(worker, dict(DONE))
        assert status == 200, body
        ids.append(item_id)
    return ids


def _item(item_id: str) -> Any:
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    return item


def _row(item_id: str, verdict: str = "pass") -> dict[str, Any]:
    """The row ``accept_eval`` sends for *verdict* on *item_id* as it stands now."""
    item = _item(item_id)
    judged = report_identity(item.to_dict())
    row = {"item_id": item_id, "verdict": verdict, "acceptance": item.acceptance}
    fails = {"fails": item.fails + 1} if verdict == "fail" else {}
    return {**row, "judged_report": judged, **fails}


async def _settle(rows: list[dict[str, Any]], **fields: Any) -> tuple[int, dict[str, Any]]:
    return await _record(CONDUCTOR, {"action": "settle", "items": rows, **fields})


def _events(item_id: str) -> list[str]:
    return [event.kind for event in wl.read_events(CONDUCTOR, item_id)]


# -- one write --


@pytest.mark.asyncio
async def test_all_rows_are_written_under_one_hold_of_the_lock_with_one_append_each(
    groups, recorded, monkeypatch
):
    ids = await _done_board(5)
    alone = len(recorded)
    holds: list[str] = []
    lock = routes._board_lock
    monkeypatch.setattr(routes, "_board_lock", lambda key: holds.append(key) or lock(key))
    verdicts = ["pass", "fail", "pass", "pending", "refused"]
    status, body = await _settle([_row(i, v) for i, v in zip(ids, verdicts)])
    assert (status, body["ok"], body["refused"]) == (200, True, []), body
    assert holds == [CONDUCTOR]
    assert [[(e["item_id"], e["action"]) for e in group] for group in groups] == [
        [(ids[0], "verdict"), (ids[0], "close")],
        [(ids[1], "verdict")],
        [(ids[2], "verdict"), (ids[2], "close")],
        [(ids[3], "verdict")],
        [(ids[4], "verdict")],
    ]
    assert len(recorded) == alone  # and none of them on its own beside its group
    assert [(_item(i).state, _item(i).verdict, _item(i).fails) for i in ids] == [
        ("accepted", "pass", 0),
        ("open", "fail", 1),
        ("accepted", "pass", 0),
        ("open", "pending", 0),
        ("open", "refused", 0),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True], ids=["recorded", "never recorded"])
@pytest.mark.parametrize("verdict", ["pass", "fail", "pending", "refused", "error"])
async def test_a_settled_row_records_what_its_writes_sent_alone_record(
    groups, recorded, monkeypatch, tmp_path, verdict, legacy
):
    """Field for field, the item's baseline included when the log never held it whole."""
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:00+00:00")
    monkeypatch.setattr(wl, "mint_item_id", lambda: "it_0000000a")

    async def for_a_wake(_state: Any, _slot: Any, _board: str) -> str:
        return "wake-a"

    monkeypatch.setattr(wake_lineage, "turn_wake", for_a_wake)
    if legacy:
        monkeypatch.setattr(routes, "_mark_recorded", lambda key, item_id: None)

    async def _board(name: str) -> dict[str, Any]:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / name))
        (item_id,) = await _done_board(1)
        assert bool(_item(item_id).recorded_at) is not legacy
        return _row(item_id, verdict)

    row = await _board("alone")
    before = len(recorded)
    fields = {k: v for k, v in row.items() if k != "judged_report"}
    status, body = await _record(CONDUCTOR, {"action": "verdict", **fields})
    assert status == 200, body
    if verdict == "pass":
        close = {"action": "close", "item_id": row["item_id"], "state": "accepted"}
        status, body = await _record(CONDUCTOR, {**close, "acceptance": BAR})
        assert status == 200, body
    alone = [entry for _unit, entry in recorded[before:]]

    row = await _board("together")
    status, body = await _settle([row])
    assert (status, body["refused"]) == (200, []), body
    (group,) = groups

    def _but_the_minted(entry: dict[str, Any]) -> dict[str, Any]:
        """*entry* with its two random ids only said to be there."""
        return {k: k in ("event_id", "generation") or v for k, v in entry.items()}

    assert [_but_the_minted(e) for e in group] == [
        # Alone, a close of an item that was never marked recorded brings its baseline too;
        # in one append the verdict's entry beside it has brought it.
        _but_the_minted({k: v for k, v in e.items() if k in g})
        for e, g in zip(alone, group, strict=True)
    ]
    extra = [sorted(set(e) - set(g)) for e, g in zip(alone, group)]
    assert extra[0] == [] and bool(extra[-1]) is (legacy and verdict == "pass"), extra
    if verdict == "pass":
        assert group[-1]["wake_ref"] == "wake-a"


@pytest.mark.asyncio
async def test_a_settle_asks_which_wake_its_turn_is_for_before_it_closes_an_item(
    groups, monkeypatch
):
    """A patrol's turn is for the wake of the open items, and may create more work later."""
    (item_id,) = await _done_board(1)
    asked: list[tuple[str, str]] = []

    async def turn_wake(_state: Any, _slot: Any, board: str) -> str:
        asked.append((board, _item(item_id).state))
        return ""

    monkeypatch.setattr(wake_lineage, "turn_wake", turn_wake)
    status, body = await _settle([_row(item_id)])
    assert (status, body["refused"]) == (200, []), body
    assert asked == [(CONDUCTOR, "open")] and _item(item_id).state == "accepted"


@pytest.mark.asyncio
async def test_what_follows_a_settled_row_is_what_follows_its_writes_sent_alone(
    follows, monkeypatch, tmp_path
):
    """The worker's grants and its undelivered call, the counts, the traces, the audit."""
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:00+00:00")

    async def _after(name: str, write: Any) -> dict[str, list[tuple[Any, ...]]]:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / name))
        minted = iter(["it_0000000a", "it_0000000b"])
        monkeypatch.setattr(wl, "mint_item_id", lambda: next(minted))
        ids = await _done_board(2)
        assert wl.note_undelivered(WORKER, "work_report") is not None
        rows = [_row(ids[0]), _row(ids[1], "fail")]
        follows.clear()
        await write(rows)
        assert [_item(i).state for i in ids] == ["accepted", "open"]
        assert not wl.undelivered_path(WORKER).exists()
        kinds = ("grants", "count", "trace", "audit")
        return {kind: [what for what in follows if what[0] == kind] for kind in kinds}

    async def _alone(rows: list[dict[str, Any]]) -> None:
        sent = [{k: v for k, v in row.items() if k != "judged_report"} for row in rows]
        close = {"item_id": rows[0]["item_id"], "state": "accepted", "acceptance": BAR}
        for action, fields in [("verdict", sent[0]), ("close", close), ("verdict", sent[1])]:
            status, body = await _record(CONDUCTOR, {"action": action, **fields})
            assert status == 200, body

    async def _together(rows: list[dict[str, Any]]) -> None:
        status, body = await _settle(rows)
        assert (status, body["refused"]) == (200, []), body

    alone = await _after("alone", _alone)
    assert await _after("together", _together) == alone
    # One worker let go; one item closed, its run ended, its steers; three writes.
    assert {kind: len(rows) for kind, rows in alone.items()} == dict(
        grants=1, count=3, trace=3, audit=3
    )


@pytest.mark.asyncio
async def test_an_item_the_log_never_held_whole_is_marked_once_its_verdict_brought_it(
    groups, monkeypatch
):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(routes, "_mark_recorded", lambda key, item_id: None)
        ids = await _done_board(2)
    assert not any(_item(i).recorded_at for i in ids)
    status, body = await _settle([_row(ids[0]), _row(ids[1], "fail")])
    assert (status, body["refused"]) == (200, []), body
    assert all(_item(i).recorded_at for i in ids)


@pytest.mark.asyncio
async def test_a_rebuild_from_the_real_log_reads_every_row_of_the_settle(monkeypatch):
    """The fold of what its appends wrote is the board the settle left."""
    _real_units(monkeypatch)
    monkeypatch.setattr(
        routes,
        "unit_for_session_key",
        lambda sessions, key: "u-conductor" if key == CONDUCTOR else "u-worker",
    )
    ids = await _done_board(3)
    status, body = await _settle([_row(ids[0]), _row(ids[1], "fail"), _row(ids[2])])
    assert (status, body["refused"]) == (200, []), body
    board = {i: _item(i).to_dict() for i in ids}
    status, body = await _rebuild(CONDUCTOR)
    assert status == 200, body
    assert {i: _item(i).to_dict() for i in ids} == board
    assert [board[i]["state"] for i in ids] == ["accepted", "open", "accepted"]
    assert [_events(i)[-2:] for i in ids] == [
        ["verdict", "close"],
        ["report", "verdict"],
        ["verdict", "close"],
    ]


# -- each row stands alone --


def _report_again() -> None:
    wl.apply_worker_report(CONDUCTOR, _ID[0], **{**DONE, "summary": "redone, and tested"})


def _take_back() -> None:
    wl.apply_worker_report(CONDUCTOR, _ID[0], status="progress", summary="one more thing")


def _replace_the_bar() -> None:
    wl.apply_acceptance_update(CONDUCTOR, _ID[0], acceptance={**BAR, "path": "/w/other.md"})


def _abandon() -> None:
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=_ID[0], state="abandoned")


#: The item the change of a case below is made to.
_ID = [""]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, code, says, left",
    [
        (_replace_the_bar, "invalid_value", "acceptance is not the one", "open"),
        (_report_again, "invalid_value", "reported again", "open"),
        (_take_back, "invalid_value", "reported again", "open"),
        (_abandon, "item_closed", "is abandoned", "abandoned"),
    ],
)
async def test_a_row_whose_item_changed_since_its_check_is_refused_and_the_others_settle(
    groups, handed, change, code, says, left
):
    ids = await _done_board(3)
    rows = [_row(i) for i in ids]
    _ID[0] = ids[1]
    change()
    before = _item(ids[1]).to_dict()
    status, body = await _settle(rows, close_workers=True)
    assert status == 200, body
    (no,) = body["refused"]
    assert (no["item_id"], no["action"], no["code"]) == (ids[1], "verdict", code)
    assert says in no["error"]
    assert [_item(i).state for i in ids] == ["accepted", left, "accepted"]
    assert _item(ids[1]).to_dict() == before
    assert [group[0]["item_id"] for group in groups] == [ids[0], ids[2]]
    assert handed == [ids[0], ids[2]]  # and its worker's chat is not closed


@pytest.mark.asyncio
async def test_a_row_the_route_would_refuse_alone_is_refused_alone(groups):
    ids = await _done_board(2)
    rows = [
        {**_row(ids[0]), "bogus": 1},
        {"item_id": "it_ffffffff", "verdict": "pass"},
        _row(ids[1]),
    ]
    status, body = await _settle(rows)
    assert status == 200, body
    assert [(no["item_id"], no["action"], no["code"]) for no in body["refused"]] == [
        (ids[0], "verdict", "invalid_value"),
        ("it_ffffffff", "verdict", "unknown_item"),
    ]
    assert [_item(i).state for i in ids] == ["open", "accepted"]


@pytest.mark.asyncio
async def test_a_settle_that_names_an_item_twice_is_refused_whole(groups):
    """Taking back what the log refused would put the first of its verdicts on the board."""
    ids = await _done_board(2)
    before = [(_item(i).to_dict(), _events(i)) for i in ids]
    status, body = await _settle([_row(ids[0], "pending"), _row(ids[1]), _row(ids[0], "fail")])
    assert (status, body["code"], body["field"]) == (400, "invalid_value", "item_id")
    assert [(_item(i).to_dict(), _events(i)) for i in ids] == before and groups == []


@pytest.mark.asyncio
async def test_a_close_refused_after_its_verdict_leaves_the_verdict(groups, monkeypatch):
    """What came between the two writes of one row is the worker's word, so the item stays
    open, and the log holds the one write that landed."""
    ids = await _done_board(2)
    rows = [_row(i) for i in ids]
    _ID[0] = ids[0]
    write = routes._write

    def _write(key: str, action: str, cleaned: dict[str, Any]) -> dict[str, Any]:
        if action == "close" and cleaned["item_id"] == ids[0]:
            _take_back()
        return write(key, action, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    status, body = await _settle(rows)
    assert [(no["item_id"], no["action"]) for no in body["refused"]] == [(ids[0], "close")]
    assert (_item(ids[0]).state, _item(ids[0]).verdict) == ("open", "pass")
    assert [[(e["item_id"], e["action"]) for e in group] for group in groups] == [
        [(ids[0], "verdict")],
        [(ids[1], "verdict"), (ids[1], "close")],
    ]


@pytest.mark.asyncio
async def test_a_row_that_breaks_off_is_taken_back_and_the_others_are_recorded(groups, monkeypatch):
    ids = await _done_board(3)
    before = _item(ids[1]).to_dict()
    write = routes._write

    def _write(key: str, action: str, cleaned: dict[str, Any]) -> dict[str, Any]:
        if action == "close" and cleaned["item_id"] == ids[1]:
            raise RuntimeError("a fault of the store's own")
        return write(key, action, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    status, body = await _settle([_row(i) for i in ids])
    assert status == 200, body
    assert [(no["item_id"], no["code"]) for no in body["refused"]] == [
        (ids[1], "crew_log_unrecorded")
    ]
    assert _item(ids[1]).to_dict() == before and _events(ids[1])[-1] == "report"
    assert [_item(i).state for i in ids] == ["accepted", "open", "accepted"]
    assert [group[0]["item_id"] for group in groups] == [ids[0], ids[2]]


@pytest.mark.asyncio
@pytest.mark.parametrize("says", ["no", "fails"])
async def test_a_row_the_log_does_not_take_is_taken_back_alone(groups, handed, monkeypatch, says):
    ids = await _done_board(3)
    before, events = _item(ids[1]).to_dict(), _events(ids[1])
    append = fabric.on_work_recorded_together

    def refuses_one(unit: str, entries: list[dict[str, Any]], **kw: Any) -> bool:
        if entries[0]["item_id"] != ids[1]:
            return append(unit, entries, **kw)
        if says == "fails":
            raise OSError("a full disk")
        return False

    monkeypatch.setattr(fabric, "on_work_recorded_together", refuses_one)
    status, body = await _settle([_row(i) for i in ids], close_workers=True)
    assert status == 200, body
    assert [(no["item_id"], no["code"]) for no in body["refused"]] == [
        (ids[1], "crew_log_unrecorded")
    ]
    assert (_item(ids[1]).to_dict(), _events(ids[1])) == (before, events)
    assert [_item(i).state for i in ids] == ["accepted", "open", "accepted"]
    assert handed == [ids[0], ids[2]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "takes, waits",
    [
        # Each row would wait its own five seconds, with the board's lock held.
        ([False] * 4, [5.0, 0.0, 0.0, 0.0]),
        # One that appends, however slowly, loses no row for the rows before it.
        ([True] * 4, [5.0] * 4),
    ],
    ids=["a log that takes nothing", "a slow log"],
)
async def test_a_log_is_waited_for_once_since_it_last_took_a_row(
    recorded, monkeypatch, takes, waits
):
    ids = await _done_board(4)
    now, asked, answers = [100.0], [], iter(takes)

    def waited(_unit: str, _entries: Any, *, timeout: float) -> bool:
        asked.append(timeout)
        now[0] += timeout
        return next(answers)

    monkeypatch.setattr(fabric, "on_work_recorded_together", waited)
    monkeypatch.setattr(fabric, "time", SimpleNamespace(monotonic=lambda: now[0]))
    status, body = await _settle([_row(i) for i in ids])
    assert status == 200, body
    assert asked == waits
    assert [no["item_id"] for no in body["refused"]] == [i for i, t in zip(ids, takes) if not t]


@pytest.mark.asyncio
async def test_an_append_that_does_not_land_takes_every_row_back(recorded, handed, monkeypatch):
    ids = await _done_board(3)
    before = [_item(i).to_dict() for i in ids]
    events = [_events(i) for i in ids]
    monkeypatch.setattr(fabric, "on_work_recorded_together", lambda *_a, **_kw: False)
    status, body = await _settle([_row(i) for i in ids], close_workers=True)
    assert status == 200, body
    assert [(no["item_id"], no["code"]) for no in body["refused"]] == [
        (i, "crew_log_unrecorded") for i in ids
    ]
    assert [_item(i).to_dict() for i in ids] == before
    assert [_events(i) for i in ids] == events
    assert handed == []  # no chat closes for an item the board still holds open


@pytest.mark.asyncio
async def test_an_item_too_large_for_the_log_is_refused_before_it_costs_the_others(
    groups, monkeypatch
):
    """Only an item the log never held whole is asked: its first entry carries all of it."""
    monkeypatch.setattr(routes, "_mark_recorded", lambda key, item_id: None)
    ids = await _done_board(2)
    fits = routes.crew_log_emit.work_entry_fits
    monkeypatch.setattr(
        routes.crew_log_emit,
        "work_entry_fits",
        lambda entry: entry.get("item_id") != ids[0] and fits(entry),
    )
    status, body = await _settle([_row(i) for i in ids])
    assert status == 200, body
    assert [(no["item_id"], no["action"]) for no in body["refused"]] == [(ids[0], "verdict")]
    assert [_item(i).state for i in ids] == ["open", "accepted"]


def _at_another_crew(item_id: str) -> None:
    """Bind *item_id*'s worker to a Crew on another machine, as the store records it."""
    record = {**_item(item_id).to_dict(), "worker_instance_id": "crew-2"}
    wl._write_record(wl.item_path(CONDUCTOR, item_id), record)


@pytest.mark.asyncio
async def test_the_workers_at_other_crews_are_closed_side_by_side(groups, handed, monkeypatch):
    """One that does not answer costs the settle one deadline, whatever else it closes."""
    ids = await _done_board(5)
    for item_id in ids[:4]:
        _at_another_crew(item_id)
    asked: list[str] = []
    all_asked = asyncio.Event()

    async def _close(_state: Any, key: str, item_id: str, _request: Any) -> None:
        async with routes._board_lock(key):  # the settle has let go of it
            asked.append(item_id)
        if len(asked) == 3:
            all_asked.set()
        await await_until(all_asked, what="the closes at the other Crews")

    monkeypatch.setattr(routes, "_close_remote_item", _close)
    rows = [_row(i, v) for i, v in zip(ids, ["pass", "pass", "fail", "pass", "pass"])]
    status, body = await _settle(rows, close_workers=True)
    assert (status, body["refused"]) == (200, []), body
    assert sorted(asked) == sorted([ids[0], ids[1], ids[3]])


# -- twice, and refused whole --


@pytest.mark.asyncio
async def test_the_same_settle_sent_twice_settles_once(groups):
    session_control_replay.reset_for_tests()
    ids = await _done_board(2)
    rows = [_row(ids[0]), _row(ids[1], "fail")]
    sent = {"request_id": "ab" * 16}
    first = await _settle(rows, **sent, request_attempt=0)
    again = await _settle(rows, **sent, request_attempt=1)
    session_control_replay.reset_for_tests()
    assert (first[1]["replay"], again[1]["replay"]) == ("first", "replayed")
    assert again[1]["refused"] == [] and len(groups) == 2
    assert _events(ids[0])[-2:] == ["verdict", "close"] and _events(ids[1])[-1] == "verdict"
    assert _item(ids[1]).fails == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [None, [], {}, "it_0000000a", [_ID], [{}, "x"]])
async def test_a_settle_with_no_list_of_rows_is_refused(groups, rows):
    await _done_board(1)
    status, body = await _settle(rows)
    assert (status, body["code"], body["field"]) == (400, "invalid_value", "items")
    assert groups == []


@pytest.mark.asyncio
async def test_a_code_channels_settle_is_refused_by_the_route(groups, monkeypatch):
    ids = await _done_board(1)
    monkeypatch.setattr(routes, "_code_channel_caller", lambda request: True)
    status, body = await _settle([_row(ids[0])])
    assert (status, body["code"]) == (403, "code_channel")
    assert groups == [] and _item(ids[0]).state == "open"


@pytest.mark.asyncio
async def test_a_chat_with_no_ledger_is_refused_as_its_verdict_sent_alone_is(groups, follows):
    row = {"item_id": "it_0000000a", "verdict": "pass", "acceptance": BAR}
    alone = await _record(CONDUCTOR, {"action": "verdict", **row})
    (audited,) = follows
    assert (alone[0], alone[1]["code"]) == (404, "no_ledger")
    assert await _settle([row], close_workers=True) == alone
    assert follows == [audited] * 2 and groups == []


@pytest.mark.asyncio
async def test_a_settle_is_refused_whole_while_the_board_or_the_log_cannot_take_it(
    groups, monkeypatch
):
    """The record route's own gates: a dirty cache and a crew log that is off."""
    ids = await _done_board(1)
    rows = [_row(ids[0])]
    wl.mark_cache_dirty(CONDUCTOR, "test")
    status, body = await _settle(rows)
    assert (status, body["code"]) == (409, "cache_dirty")
    wl.clear_cache_dirty(CONDUCTOR)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: False)
    status, body = await _settle(rows)
    assert (status, body["code"]) == (409, "crew_log_off")
    assert groups == [] and _item(ids[0]).state == "open"


@pytest.mark.asyncio
async def test_a_caller_that_goes_away_during_the_write_does_not_tear_it(groups, monkeypatch):
    """The write is drained before the cancel: every row lands in the store and the log."""
    ids = await _done_board(3)
    writing, go = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    write = routes._write

    def _write(key: str, action: str, cleaned: dict[str, Any]) -> dict[str, Any]:
        loop.call_soon_threadsafe(writing.set)
        asyncio.run_coroutine_threadsafe(go.wait(), loop).result(timeout=default_timeout())
        return write(key, action, cleaned)

    monkeypatch.setattr(routes, "_write", _write)
    call = asyncio.ensure_future(_settle([_row(i) for i in ids]))
    await async_wait_until(writing.is_set)
    call.cancel()
    await asyncio.sleep(0)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(call, "the cancelled settle")
    assert [_item(i).state for i in ids] == ["accepted"] * 3
    assert [len(group) for group in groups] == [2, 2, 2]
