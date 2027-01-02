"""What a stop left in a board's store and out of its crew log is recorded afterwards.

A settle writes its items into the store first and into the log second, all of them in one
append. The route, the store, the log and the start pass are the real ones here, on a temp
data home (the harness of ``test_work_batch_create_fabric``). The measure is the board's own
rebuild, which refuses a log that holds less than the store and would otherwise put the
log's board in its place.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    UNIT,
    _GatewayExit,
    _live_crew_log,
    _restart,
)
from test_work_batch_create_fabric import BAR, _Board, _items, _stop_before

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection_work, slot_prime
from kiro_crew.crew_log.projection import forget_slot_folds, read_slot_projection
from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady
from kiro_crew.dashboard import board_notes_fabric as notes
from kiro_crew.dashboard import worker_closes_fabric as closes
from kiro_crew.dashboard import worker_recovery
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_unrecorded_fabric as unrecorded
from kiro_crew.ledger_writes_fabric import report_identity

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DONE = {"status": "done", "summary": "built", "artifacts": {"report": "/w/report.md"}}
#: What the settle of a test finds for its three items.
VERDICTS = ("pass", "fail", "pass")


class _Settling(_Board):
    """The harness's gateway, whose workers report and whose conductor settles."""

    def done(self, count: int) -> list[str]:
        """*count* items whose workers reported done, all of it recorded."""
        self.dispatch(count)
        _restart(self)
        for item in _items():
            status, body = self.post(
                routes.api_work_report, str(item.worker_session_key), dict(DONE)
            )
            assert status == 200, body
        return [item.item_id for item in _items()]

    def post(self, handler: Any, caller: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        app = web.Application()
        app["state"] = self.state
        request = make_mocked_request("POST", "/", app=app, headers={"X-Session-Key": caller})
        request["internal_auth"] = True
        request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
        try:
            reply = asyncio.run(handler(request))
        finally:
            crew_log_emit.flush()
        return reply.status, json.loads(reply.text or "{}")

    def settle(self, verdicts: dict[str, str]) -> dict[str, Any]:
        rows = []
        for item_id, verdict in verdicts.items():
            item = wl.read_work_item(CONDUCTOR, item_id)
            assert item is not None
            row = {"item_id": item_id, "verdict": verdict, "acceptance": item.acceptance}
            fails = {"fails": item.fails + 1} if verdict == "fail" else {}
            rows.append({**row, **fails, "judged_report": report_identity(item.to_dict())})
        return self.call("/api/work-ledger/record", {"action": "settle", "items": rows})

    def start(self) -> None:
        """The next gateway's start, up to where it waits for the memory."""
        asyncio.run(worker_recovery.resume_after_start(self.state))
        crew_log_emit.flush()


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch, _live_crew_log: None) -> _Settling:  # noqa: F811
    async def _no_further(_state: Any) -> None:
        raise RuntimeError("the start goes no further here")

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_resume_all._memory_preparation_settled", _no_further
    )
    made = _Settling(monkeypatch)
    made.goal()
    return made


@pytest.fixture
def ticking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each look at the store's clock is a second later: two events of one second that say
    the same are one event."""
    base, seconds = datetime(2031, 1, 1, tzinfo=timezone.utc), itertools.count()
    monkeypatch.setattr(
        wl, "_now_iso", lambda: (base + timedelta(seconds=next(seconds))).isoformat()
    )


def _state() -> dict[str, Any]:
    """Every item of the board as its store holds it, events included."""
    return {
        item.item_id: (
            {k: v for k, v in item.to_dict().items() if k != "recorded_at"},
            [event.to_dict() for event in wl.read_events(CONDUCTOR, item.item_id)],
        )
        for item in _items()
    }


def _rebuilt(board: _Settling) -> dict[str, Any]:
    """The board once the log has been put in the place of its store."""
    status, body = board.post(routes.api_work_ledger_rebuild, CONDUCTOR, {})
    assert status == 200, body
    return _state()


def _noted() -> list[str]:
    """The items the board's file says a settle may have left out of the log."""
    return notes.read(CONDUCTOR, notes.SETTLES)


@contextlib.contextmanager
def _stop_in_the_append(landed: int = 0) -> Iterator[list[dict[str, Any]]]:
    """The gateway stops inside the append, with the first *landed* entries of it on disk.
    Yields the entries it was asked for."""
    asked: list[dict[str, Any]] = []
    append = fabric.on_work_recorded_together

    def cut(unit: str, entries: list[dict[str, Any]]) -> bool:
        asked.extend(entries)
        assert not landed or append(unit, entries[:landed])
        raise _GatewayExit

    with pytest.MonkeyPatch.context() as patch, pytest.raises(_GatewayExit):
        patch.setattr(fabric, "on_work_recorded_together", cut)
        patch.setattr(wl, "_restore_text", lambda *_a: None)  # a stopped gateway undoes nothing
        yield asked


# -- whenever it stops --


#: A pass is two commits, a fail one, and each commit writes the event line, then the item.
_COMMITS = range(5)


@pytest.mark.parametrize(
    "stop",
    [
        *(
            pytest.param(lambda n=n: _stop_before(wl, "_commit_item_locked", n), id=f"write {n}")
            for n in _COMMITS
        ),
        *(
            pytest.param(lambda n=n: _stop_before(wl, "_write_record", n), id=f"inside write {n}")
            for n in _COMMITS
        ),
        *(
            pytest.param(lambda n=n: _stop_in_the_append(n), id=f"{n} entries landed")
            for n in range(1 + len(_COMMITS))
        ),
        pytest.param(lambda: _stop_before(fabric, "_rows_landed"), id="after the append"),
    ],
)
def test_a_settle_a_stop_cut_short_is_in_the_log_after_the_next_start(board, stop):
    ids = board.done(3)
    assert board.settle({ids[2]: "pending"})["refused"] == []  # its first verdict is logged
    with stop():
        board.settle(dict(zip(ids, VERDICTS)))
    assert _noted() == ids
    board.start()
    assert _noted() == []
    left = _state()
    assert _rebuilt(board) == left


@pytest.mark.usefixtures("ticking")
@pytest.mark.parametrize("ruled, now", [("pending", "fail"), ("fail", "fail"), ("fail", "pass")])
def test_a_verdict_whose_item_was_not_written_is_in_neither(board, ruled, now):
    """Nobody was told of it. The log would name the new verdict in the event and keep the old
    one, or the old count of fails, on the item."""
    ids = board.done(1)
    assert board.settle({ids[0]: ruled})["refused"] == []
    before = _state()
    with _stop_before(wl, "_write_record"):
        board.settle({ids[0]: now})
    assert [event["text"] for event in _state()[ids[0]][1]][-2:] == [ruled, now]
    board.start()
    assert _state() == before and _noted() == []
    assert _rebuilt(board) == before


@pytest.mark.usefixtures("ticking")
def test_a_verdict_left_out_is_recorded_once_its_item_was_judged_again(board, monkeypatch):
    """A settle goes on where an earlier one cannot be recorded yet, for the same item too."""
    ids = board.done(1)
    with _stop_in_the_append():
        board.settle({ids[0]: "fail"})
    status, _body = board.post(
        routes.api_work_report, str(_items()[0].worker_session_key), dict(DONE)
    )
    assert status == 200
    with monkeypatch.context() as patch:
        patch.setattr(unrecorded, "_left_out", lambda *_a: 1 / 0)
        assert board.settle({ids[0]: "pass"})["refused"] == []
    assert _noted() == ids
    board.start()
    record, events = _state()[ids[0]]
    assert [event["text"] for event in events][-4:] == ["fail", "built", "pass", "accepted"]
    assert record["verdict"] == "pass" and record["fails"] == 1 and _noted() == []
    # The log keeps the order its entries came in, and each event its own time.
    rebuilt, late = _rebuilt(board)[ids[0]]
    assert rebuilt == record and sorted(late, key=lambda event: event["ts"]) == events


def test_what_is_recorded_afterwards_is_what_the_settle_would_have_recorded(board, monkeypatch):
    """Field for field, and with what follows each write. An item the log never held goes
    there whole, as it stands. The first gateway's append changes nothing when it lands after
    all."""
    ids = board.done(2)
    old = wl.apply_conductor_action(CONDUCTOR, "create", title="from before", acceptance=BAR)
    ids.append(old["item"].item_id)
    wl.apply_worker_report(CONDUCTOR, ids[2], **DONE)
    audits: list[tuple[str, ...]] = []
    redone: list[dict[str, Any]] = []
    follows: list[tuple[str, str, str]] = []
    append = fabric.on_work_recorded_together
    with _stop_in_the_append() as asked:
        board.settle(dict(zip(ids, VERDICTS)))

    async def grants(_state: Any, action: str, item: Any) -> None:
        follows.append(("grants", action, item.item_id))

    async def traced(_unit: str, _key: str, action: str, *, item: Any, **_said: Any) -> None:
        follows.append(("trace", action, item.item_id))

    async def run_ended(_state: Any, _key: str, item: Any) -> None:
        follows.append(("run", "close", item.item_id))

    monkeypatch.setattr(fabric, "drop_item_grants", grants)
    monkeypatch.setattr(
        routes,
        "_count_recorded",
        lambda action, item, _header: follows.append(("count", action, item.item_id)),
    )
    monkeypatch.setattr(routes.trace_work, "recorded", traced)
    monkeypatch.setattr(routes, "_count_crew_mode_run", run_ended)
    monkeypatch.setattr(
        fabric,
        "on_work_recorded_together",
        lambda unit, entries: redone.extend(entries) or append(unit, entries),
    )
    monkeypatch.setattr(
        routes,
        "_audit",
        lambda key, op, outcome, *, resources="", error="": audits.append(
            (op, outcome, resources, error)
        ),
    )
    board.start()
    stands = {"state": "accepted", "closed_at": asked[4]["closed_at"]}
    assert redone == [*asked[:3], {**asked[3], **stands}, asked[4]]
    assert redone[3]["title"] == "from before"
    assert audits == [
        ("work_ledger_record", "ok", f"{entry['action']} {entry['item_id']}", "") for entry in asked
    ]
    steps = {"verdict": ("grants", "count", "trace"), "close": ("grants", "count", "trace", "run")}
    assert follows == [
        (step, entry["action"], entry["item_id"])
        for entry in asked
        for step in steps[entry["action"]]
    ]
    assert all(item.recorded_at for item in _items())
    assert append(UNIT, asked)
    crew_log_emit.flush()
    left = _state()
    record, (_create, _report, *settled) = left[ids[2]]
    left[ids[2]] = (record, settled)  # what it did before the log held it is in no log
    assert _rebuilt(board) == left


def test_a_line_that_names_no_item_or_one_again_adds_nothing(board, monkeypatch):
    """A later settle names an item again, and a power cut can tear the last line."""
    ids = board.done(2)
    with _stop_in_the_append() as asked:
        board.settle(dict.fromkeys(ids, "pass"))
    notes.add(CONDUCTOR, notes.SETTLES, [ids[0], "it_ffffffff", "it_12"])
    redone: list[dict[str, Any]] = []
    append = fabric.on_work_recorded_together
    monkeypatch.setattr(
        fabric,
        "on_work_recorded_together",
        lambda unit, entries: redone.extend(entries) or append(unit, entries),
    )
    board.start()
    assert redone == asked and _noted() == []


@pytest.mark.parametrize("marked", [True, False], ids=["marked", "not marked yet"])
def test_a_close_the_log_holds_and_let_go_is_not_recorded_again(board, monkeypatch, marked):
    """The log's board keeps only the newest closed items; an older one is no item it lacks."""
    monkeypatch.setattr(projection_work, "WORK_CLOSED_WINDOW", 1)
    ids = board.done(2)
    if not marked:  # the settle's own entry was the first to hold it whole
        for item in _items():
            item.recorded_at = ""
            wl._write_record(wl.item_path(CONDUCTOR, item.item_id), item.to_dict())
    with _stop_before(fabric, "_rows_landed"):
        board.settle(dict.fromkeys(ids, "pass"))
    before = read_slot_projection(CONDUCTOR, "work").value
    assert [item["item_id"] for item in before["items"]] == ids[1:]
    board.start()
    after = read_slot_projection(CONDUCTOR, "work").value
    assert after["conductor"]["entries"] == before["conductor"]["entries"] and _noted() == []


def test_a_settle_is_noted_before_its_first_write_and_no_longer_after_its_append(
    board, monkeypatch
):
    """On disk by then: the store is not synced, so a power cut may keep any part of it."""
    ids = board.done(2)
    seen: list[list[str]] = []
    synced: list[bool] = []
    commit, append = wl._commit_item_locked, fabric.on_work_recorded_together
    line = notes.append_line

    def looked(step: Any) -> Any:
        return lambda *args: seen.append(_noted()) or step(*args)

    monkeypatch.setattr(wl, "_commit_item_locked", looked(commit))
    monkeypatch.setattr(fabric, "on_work_recorded_together", looked(append))
    monkeypatch.setattr(
        notes, "append_line", lambda *a, **kw: synced.append(kw["fsync"]) or line(*a, **kw)
    )
    assert board.settle(dict.fromkeys(ids, "pass"))["refused"] == []
    assert seen == [ids] * 5 and synced == [True] and _noted() == []


def test_a_settle_strikes_its_own_names_alone(board, monkeypatch):
    """A second gateway on this store may be in the middle of its own."""
    ids = board.done(2)
    append = fabric.on_work_recorded_together

    def meanwhile(unit: str, entries: list[dict[str, Any]]) -> bool:
        notes.add(CONDUCTOR, notes.SETTLES, ids[1:])
        return append(unit, entries)

    monkeypatch.setattr(fabric, "on_work_recorded_together", meanwhile)
    assert board.settle({ids[0]: "pass"})["refused"] == []
    assert _noted() == ids[1:]


# -- where it cannot be recorded yet --


def _chat_is_closed(board: _Settling, patch: pytest.MonkeyPatch) -> None:
    patch.delitem(board.slots, CONDUCTOR)


def _log_is_off(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(routes.crew_log_emit, "enabled", lambda: False)


def _log_is_unreadable(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    def unreadable(*_a: Any, **_kw: Any) -> None:
        raise OSError("eio")

    patch.setattr("kiro_crew.crew_log.projection.read_slot_projection", unreadable)


def _log_is_not_folded_in_time(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    """Nothing has folded it since the start, and the background prime does not get to it."""
    forget_slot_folds()
    with pytest.raises(SlotFoldNotReady):
        read_slot_projection(CONDUCTOR, "work", cold=False)
    patch.setattr(slot_prime, "schedule", lambda *_a, **_kw: False)


def _append_is_refused(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(fabric, "on_work_recorded_together", lambda unit, entries: False)


def _events_are_unreadable(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    read = wl._read_events_unlocked

    def unreadable(path: Any, *, strict: bool = False, **kw: Any) -> Any:
        if strict:
            raise OSError("eio")
        return read(path, **kw)

    patch.setattr(wl, "_read_events_unlocked", unreadable)


def _file_is_unreadable(_board: _Settling, patch: pytest.MonkeyPatch) -> None:
    def unreadable(*_a: Any) -> None:
        raise OSError("eio")

    patch.setattr(notes, "read", unreadable)


@pytest.mark.parametrize(
    "why",
    [
        _chat_is_closed,
        _log_is_off,
        _log_is_unreadable,
        _log_is_not_folded_in_time,
        _append_is_refused,
        _events_are_unreadable,
        _file_is_unreadable,
    ],
)
@pytest.mark.parametrize("then", ["the next start", "the next settle"])
def test_what_a_start_cannot_record_stays_named_and_is_recorded_later(
    board, monkeypatch, why, then
):
    """The store is left as it is meanwhile: it is what the conductor reads."""
    ids = board.done(3)
    with _stop_in_the_append():
        board.settle({ids[0]: "pass", ids[1]: "fail"})
    left = _state()
    with monkeypatch.context() as patch:
        why(board, patch)
        board.start()
    assert _noted() == ids[:2] and _state() == left
    if then == "the next start":
        board.start()
    else:
        assert board.settle({ids[2]: "pass"})["refused"] == []
    assert _noted() == []
    left = _state()
    assert _rebuilt(board) == left


def test_a_log_too_big_to_keep_is_not_folded_again_at_every_settle(board, monkeypatch):
    """Nothing reads such a log, so its writes stay named, and the settles go on."""
    ids = board.done(3)
    with _stop_in_the_append():
        board.settle({ids[0]: "pass"})
    forget_slot_folds()
    monkeypatch.setenv("KIROCREW_SLOT_FOLD_CACHE_BYTES", "1")
    assert slot_prime.schedule(CONDUCTOR, "work") and slot_prime.drain()  # found too big
    folded = slot_prime.primes_run(CONDUCTOR, "work")
    for item_id in ids[1:]:
        assert board.settle({item_id: "pass"})["refused"] == []
    assert _noted() == ids and slot_prime.primes_run(CONDUCTOR, "work") == folded


@pytest.mark.parametrize(
    "owner, name, says",
    [
        (unrecorded, "_left_out", "still lacks a cut write"),
        (notes, "read", "cut settle could not be read"),
    ],
)
def test_a_settle_goes_on_where_an_earlier_one_cannot_be_recorded(
    board, monkeypatch, caplog, owner, name, says
):
    """And both stay named for a later try."""
    ids = board.done(2)
    with _stop_in_the_append():
        board.settle({ids[0]: "pass"})

    def unreadable(*_a: Any) -> None:
        raise OSError("eio")

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(owner, name, unreadable)
        assert board.settle({ids[1]: "pass"})["refused"] == []
    assert says in caplog.text and _noted() == ids
    board.start()
    left = _state()
    assert {item["state"] for item, _events in left.values()} == {"accepted"}
    assert _rebuilt(board) == left


def test_a_boards_unreadable_file_does_not_hide_the_other_boards(monkeypatch):
    def read(key: str, name: str) -> list[str]:
        if key == "chat-1":
            raise OSError("eio")
        return [f"{name} of {key}"]

    monkeypatch.setattr(notes, "read", read)
    found = notes.of_boards(["chat-1", "chat-2"], notes.SETTLES)
    assert found == {"chat-2": ["settles.log of chat-2"]}


@pytest.mark.parametrize("fails", [0, 1, 2])
def test_a_step_of_the_start_that_fails_keeps_nothing_else_back(board, monkeypatch, caplog, fails):
    steps = [unrecorded, closes, creates]
    ran: list[Any] = []

    def resume_of(step: Any) -> Any:
        async def resume(_state: Any) -> None:
            ran.append(step)
            if step is steps[fails]:
                raise RuntimeError("its own fault")

        return resume

    for step in steps:
        monkeypatch.setattr(step, "resume", resume_of(step))
    with caplog.at_level(logging.WARNING):
        board.start()
    assert ran == steps and f"{steps[fails].__name__}.resume failed" in caplog.text
    assert "memory preparation failed" in caplog.text  # the step after them was reached


@pytest.mark.parametrize("ended_by", ["the start", "a batch dispatched after it"])
def test_a_batchs_items_the_log_refuses_stay_named_and_are_recorded_later(
    board, monkeypatch, ended_by
):
    """The note of the batch goes all the same: what it lacked is not created a second time."""
    with _stop_before(fabric, "on_work_recorded_together"):
        board.dispatch(3)
    ids = [item.item_id for item in _items()]
    with monkeypatch.context() as patch:
        if ended_by == "the start":
            _append_is_refused(board, patch)
            board.start()
        else:
            patch.setattr(unrecorded, "_left_out", lambda *_a: 1 / 0)
            assert board.dispatch(1, first=3)["not_created"] == []
    assert _noted() == ids and not creates._notes(wl.conductor_dir(CONDUCTOR))
    board.start()
    left = _state()
    assert _noted() == [] and set(ids) <= set(left)
    assert _rebuilt(board) == left


def test_a_batchs_item_that_was_written_again_goes_into_the_log_whole_with_that(board, monkeypatch):
    """Its start comes before the log could take its create, which is then not owed."""
    with _stop_before(fabric, "on_work_recorded_together"):
        board.dispatch(3)
    with monkeypatch.context() as patch:
        _append_is_refused(board, patch)
        board.start()
    assert _restart(board) == 3 and len(_noted()) == 3
    board.start()
    left = _state()
    assert _noted() == [] and all(item["worker_session_key"] for item, _events in left.values())
    assert read_slot_projection(CONDUCTOR, "work").value["omitted"] == 0
    assert {key: item for key, (item, _events) in _rebuilt(board).items()} == {
        key: item for key, (item, _events) in left.items()
    }


def test_a_board_that_goes_back_to_its_log_settles_again(board):
    """A rebuild of a board marked dirty undoes the cut settle: then nothing is left out."""
    ids = board.done(2)
    with _stop_in_the_append():
        board.settle(dict.fromkeys(ids, "pass"))
    wl.mark_cache_dirty(CONDUCTOR, "test")
    board.start()
    assert _noted() == ids
    assert [item["state"] for item, _events in _rebuilt(board).values()] == ["open", "open"]
    assert board.settle(dict.fromkeys(ids, "pass"))["refused"] == []
    left = _state()
    assert {item["state"] for item, _events in left.values()} == {"accepted"}
    assert _noted() == [] and _rebuilt(board) == left
