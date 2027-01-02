"""The items of one batch dispatch are one write, and the next start finishes a cut one.

The route, the board's store, the crew log and the start pass are the real ones, on a temp
data home (the harness of ``test_batch_restart_real_writes``). A stop of the gateway is an
exception nothing answers, raised right before one step of the write.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    UNIT,
    _Gateway,
    _GatewayExit,
    _live_crew_log,
    _restart,
)
from test_batch_restart_refusal_notice import _notices, _rows

from kiro_crew import crew_log as lg
from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log.projection import read_slot_projection
from kiro_crew.dashboard import wake_lineage
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard import worker_recovery
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_batch_create_fabric as creates
from kiro_crew.dashboard.handlers import work_ledger as routes

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

BAR = {"kind": "human_approval"}


class _Board(_Gateway):
    """The harness's gateway, which also keeps what each worker was told."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.told: list[tuple[str, str]] = []
        CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=CONDUCTOR)

    async def send(self, state, *, target: str, message: str = "", **kw: Any) -> None:
        self.told.append((target, message))
        await super().send(state, target=target, **kw)

    def call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """The conductor's call of one ledger route; the sessions it queues do not start."""
        app = web.Application()
        app["state"] = self.state
        request = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": CONDUCTOR})
        request["internal_auth"] = True
        request.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
        handler = {
            "/api/work-ledger/record": routes.api_work_ledger_record,
            "/api/work-ledger/dispatch": routes.api_work_dispatch_batch,
        }[path]
        self.live_unit = UNIT
        shutdown_event.set()

        async def run() -> web.Response:
            reply = await handler(request)
            await asyncio.gather(*list(batch._TASKS))
            return reply

        try:
            reply = asyncio.run(run())
        finally:
            crew_log_emit.flush()
        return {"status": reply.status, **json.loads(reply.text or "{}")}

    def goal(self, **fields: Any) -> None:
        body = {"action": "goal", "goal": "fleet", "round": 1, **fields}
        assert self.call("/api/work-ledger/record", body)["status"] == 200

    def dispatch(self, count: int, *, first: int = 0, **fields: Any) -> dict[str, Any]:
        """A batch of *count* items, "w <n>" with the seed "do <n>" from *first* on."""
        body = {
            "title": "w {{n}}",
            "acceptance": BAR,
            "agent": "kirocrew-worker",
            "seed": "do {{n}}",
            "items": [{"n": str(n)} for n in range(first, first + count)],
        }
        return self.call("/api/work-ledger/dispatch", body | fields)


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch, _live_crew_log: None) -> _Board:  # noqa: F811
    made = _Board(monkeypatch)
    made.goal()
    return made


@pytest.fixture
def wake(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The ref of the owner's wake that the conductor's running turn is for."""
    now = {"ref": "wake-a"}

    async def turn_wake(_state: Any, _slot: Any, _board: str) -> str:
        return now["ref"]

    monkeypatch.setattr(wake_lineage, "turn_wake", turn_wake)
    return now


@contextlib.contextmanager
def _stop_before(owner: Any, name: str, call: int = 0) -> Iterator[None]:
    """The gateway stops right before call number *call* of *owner*'s *name*."""
    real, seen = getattr(owner, name), []

    def step(*args: Any, **kw: Any) -> Any:
        seen.append(name)
        if len(seen) > call:
            raise _GatewayExit
        return real(*args, **kw)

    with pytest.MonkeyPatch.context() as patch, pytest.raises(_GatewayExit):
        patch.setattr(owner, name, step)
        patch.setattr(wl, "_restore_text", lambda *_a: None)  # a stopped gateway undoes nothing
        yield


def _folder() -> Path:
    return wl.conductor_dir(CONDUCTOR)


def _items() -> list[Any]:
    return wl.list_work_items(CONDUCTOR)


def _titles() -> list[str]:
    return [item.title for item in _items()]


def _count() -> int:
    return wl.read_conductor(CONDUCTOR).created_total


def _is_logged() -> None:
    """The log holds each item as the board does: a rebuild refuses one that holds less."""
    held = [(i.item_id, i.title, i.acceptance, i.round, i.created_at) for i in _items()]
    assert wl.rebuild_from_projection(CONDUCTOR)["items"] == len(held)
    again = [(i.item_id, i.title, i.acceptance, i.round, i.created_at) for i in _items()]
    assert again == held


def _whole(board: _Board, count: int) -> None:
    """Each item of the batch is on the board once, under the id its seed was stored with,
    was started once with that seed, and is the same again when rebuilt from the crew log."""
    assert _titles() == [f"w {n}" for n in range(count)]
    planned = {i: spec["title"] for i, (_s, spec) in batch.stored_specs(_folder()).items()}
    items = _items()
    assert {item.item_id: item.title for item in items} == planned
    workers = [item.worker_session_key for item in items]
    assert sorted(board.told) == sorted((w, f"do {n}") for n, w in enumerate(workers))
    assert _count() == count
    assert creates._notes(_folder()) == []
    for item in items:
        assert [e.kind for e in wl.read_events(CONDUCTOR, item.item_id)].count("create") == 1
    held = [(i.item_id, i.title, i.acceptance, i.state, i.worker_session_key) for i in items]
    wl.rebuild_from_projection(CONDUCTOR)
    again = [(i.item_id, i.title, i.acceptance, i.state, i.worker_session_key) for i in _items()]
    assert again == held


# -- a stop in the middle --


@pytest.mark.parametrize(
    ("owner", "name", "call", "there"),
    [
        pytest.param(creates, "_write_header", 0, 0, id="the header"),
        pytest.param(wl, "_commit_item_locked", 0, 0, id="the first item"),
        pytest.param(wl, "_commit_item_locked", 2, 2, id="the third item"),
        # The header, the first item, then the second one's: its event line is written.
        pytest.param(wl, "_write_record", 2, 1, id="the second file of an item"),
        pytest.param(batch_fabric, "on_work_recorded_together", 1, 2, id="the second entry"),
        pytest.param(batch_fabric, "on_work_recorded_together", 4, 5, id="the last entry"),
        pytest.param(batch_fabric, "_rows_landed", 0, 5, id="the marks"),
        pytest.param(creates, "_end", 0, 5, id="the end of the note"),
    ],
)
def test_a_batch_a_stop_cut_short_is_whole_after_the_next_start(
    board, monkeypatch, owner, name, call, there
):
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:01+00:00")
    with _stop_before(owner, name, call):
        board.dispatch(5)
    assert len(_items()) == there
    assert len(creates._notes(_folder())) == 1
    # A later second: an event line written again then would be a second event.
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:02+00:00")
    assert _restart(board) == 5
    _whole(board, 5)


@pytest.mark.parametrize(
    ("owner", "name", "call"),
    [
        pytest.param(wl, "_commit_item_locked", 2, id="two of four there"),
        pytest.param(batch_fabric, "_rows_landed", 0, id="all there"),
    ],
)
def test_a_cut_batch_is_whole_before_any_of_it_starts(board, monkeypatch, owner, name, call):
    """On the board, and in the log: what the start found there as well as what it made."""
    with _stop_before(owner, name, call):
        board.dispatch(4)

    async def no_further(_state: Any) -> None:  # the memory, which every worker's start needs
        raise RuntimeError("the start goes no further here")

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_resume_all._memory_preparation_settled", no_further
    )
    asyncio.run(worker_recovery.resume_after_start(board.state))
    crew_log_emit.flush()
    assert _titles() == ["w 0", "w 1", "w 2", "w 3"] and board.told == []
    _is_logged()


def test_an_item_whose_entry_the_stop_kept_back_is_logged_whole_with_its_start(board):
    """It is one item, as after a create sent alone: the log has every one before it."""
    with _stop_before(batch_fabric, "on_work_recorded_together", 2):
        board.dispatch(4)
    assert _titles() == ["w 0", "w 1", "w 2"]
    logged = read_slot_projection(CONDUCTOR, "work").value
    assert [item["title"] for item in logged["items"]] == ["w 0", "w 1"]
    assert _restart(board) == 4
    _whole(board, 4)
    assert all(item.recorded_at for item in _items())


def test_a_cut_batch_waits_for_a_start_that_has_its_chat(board):
    """The start acts for a conductor only where its chat is open, as for its items' starts."""
    with _stop_before(wl, "_commit_item_locked", 2):
        board.dispatch(4)
    lead = board.slots.pop(CONDUCTOR)
    assert _restart(board) == 0
    assert _titles() == ["w 0", "w 1"] and len(creates._notes(_folder())) == 1
    board.slots[CONDUCTOR] = lead
    assert _restart(board) == 4
    _whole(board, 4)


def test_a_board_that_fails_does_not_keep_the_next_ones_batch(board, monkeypatch, caplog):
    with _stop_before(wl, "_commit_item_locked", 1):
        board.dispatch(3)
    other, lead = "chat-other-lead", board.slots.pop(CONDUCTOR)
    wl.ensure_conductor(other, depth=0, parent_item=None)
    (wl.conductor_dir(other) / batch.BATCH_DIR).mkdir()
    (wl.conductor_dir(other) / batch.BATCH_DIR / f"b_x{creates.NOTE_SUFFIX}").write_text("{}")
    for key in ("../no-board", other):
        board.slots[key] = type(lead)(key)
    board.slots[CONDUCTOR] = lead
    real = creates._finish_under_board

    async def faulty(state: Any, key: str, note: Path) -> list[Any]:
        if key == other:
            raise OSError("eio")
        return await real(state, key, note)

    monkeypatch.setattr(creates, "_finish_under_board", faulty)
    with caplog.at_level(logging.WARNING):
        assert _restart(board) == 3
    assert f"{other}'s batch was not finished" in caplog.text
    _whole(board, 3)


def test_a_stop_before_the_note_creates_nothing_later(board, monkeypatch):
    """No item and no note: the call did nothing, and nothing goes on by itself."""
    rows = _rows(monkeypatch)
    with _stop_before(creates, "atomic_write"):
        board.dispatch(3)
    assert _restart(board) == 0
    assert (_items(), _count(), board.told, _notices(rows)) == ([], 0, [], [])


def test_a_finish_that_is_cut_goes_on_at_the_start_after_it(board):
    with _stop_before(wl, "_commit_item_locked", 1):
        board.dispatch(5)
    with _stop_before(wl, "_commit_item_locked", 2):
        _restart(board)
    assert _titles() == ["w 0", "w 1", "w 2"]
    assert _restart(board) == 5
    _whole(board, 5)


@pytest.mark.parametrize("left", [0, 40], ids=["gone", "torn"])
def test_an_item_whose_file_a_power_cut_took_is_written_again(board, left):
    """The store is not synced, the note and the log are: an item can be lost after both."""
    with _stop_before(creates, "_end"):
        board.dispatch(4)
    path = wl.item_path(CONDUCTOR, _items()[1].item_id)
    path.write_bytes(path.read_bytes()[:left])
    if not left:
        path.unlink()
    assert _titles() == ["w 0", "w 2", "w 3"]
    assert _restart(board) == 4
    assert sorted(_titles()) == ["w 0", "w 1", "w 2", "w 3"]
    assert sorted(said for _w, said in board.told) == ["do 0", "do 1", "do 2", "do 3"]
    assert (_count(), creates._notes(_folder())) == (4, [])


def test_an_item_its_conductor_closed_meanwhile_stays_closed(board):
    with _stop_before(wl, "_commit_item_locked", 2):
        board.dispatch(4)
    gone = _items()[0].item_id
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=gone, state="abandoned")
    assert _restart(board) == 3
    assert [(i.title, i.state) for i in _items()] == [
        ("w 0", "abandoned"),
        ("w 1", "open"),
        ("w 2", "open"),
        ("w 3", "open"),
    ]
    assert sorted(said for _w, said in board.told) == ["do 1", "do 2", "do 3"]


def test_an_item_that_cannot_be_read_now_is_not_written_over(board, monkeypatch, caplog):
    """An I/O fault is no sign that an item is not there: the batch waits for a later start."""
    with _stop_before(wl, "_commit_item_locked", 2):
        board.dispatch(4)
    first = _items()[0].item_id
    real = wl.read_work_item

    def faulty(key: str, item_id: str, *, strict: bool = False) -> Any:
        if item_id == first and strict:
            raise OSError("eio")
        return real(key, item_id, strict=strict)

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(wl, "read_work_item", faulty)
        _restart(board)
    assert _titles() == ["w 0", "w 1"] and len(creates._notes(_folder())) == 1
    assert "could not be read" in caplog.text
    _restart(board)
    assert _titles() == ["w 0", "w 1", "w 2", "w 3"] and creates._notes(_folder()) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"created_before": 0, "guidance": null, "wake_ref": ""}',
        '{"created_before": 0, "guidance": null, "items": {}}',
        '{"created_before": "x", "guidance": null, "wake_ref": "", "items": {}}',
        '{"created_before": 0, "guidance": null, "wake_ref": "", "items": {"it_0000000a": 1}}',
        '{"created_before": 0, "guidance": null, "wake_ref": "", "items": {"../x": {"title": "t"}}}',
    ],
)
def test_a_note_that_says_nothing_creates_nothing_and_stops_nothing(board, text, caplog):
    board.dispatch(1)
    note = _folder() / batch.BATCH_DIR / f"b_damaged{creates.NOTE_SUFFIX}"
    note.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert _restart(board) == 1
    assert _titles() == ["w 0"] and "b_damaged" in caplog.text
    assert board.dispatch(1, first=1)["created"] == 1
    assert sorted(_titles()) == ["w 0", "w 1"] and note.exists()


def test_an_item_another_gateway_made_meanwhile_is_not_written_over(board, monkeypatch):
    """One that is still stopping may hold the board's file lock when the next one starts."""
    with _stop_before(wl, "_commit_item_locked", 2):
        board.dispatch(4)
    real = creates._write
    theirs: list[str] = []

    async def late(state: Any, key: str, rows: list[Any], begin: Any) -> None:
        item = wl.WorkItem(item_id=rows[0].item_id, state="open", round=1, **rows[0].asked[0][1])
        item.created_at, item.decision = "2027-01-01T00:00:00+00:00", "written by the other one"
        with wl.item_lock(key, item.item_id):
            wl._commit_item_locked(key, item, "create", item.title)
        theirs.append(item.item_id)
        await real(state, key, rows, begin)

    monkeypatch.setattr(creates, "_write", late)
    assert _restart(board) == 4
    assert wl.read_work_item(CONDUCTOR, theirs[0]).decision == "written by the other one"
    assert sorted(_titles()) == ["w 0", "w 1", "w 2", "w 3"] and _count() == 4


def test_a_finished_batch_keeps_the_guidance_its_call_was_judged_for(board, monkeypatch):
    record = {"name": "writer", "path": "writer.md", "hash": "0" * 64}

    async def judged(request: Any, key: str, extra: Any, cleaned: dict[str, Any]) -> None:
        cleaned["guidance"] = record

    monkeypatch.setattr(routes, "_dispatch_guidance", judged)
    with _stop_before(wl, "_commit_item_locked", 1):
        board.dispatch(3)
    assert _restart(board) == 3
    assert [item.guidance for item in _items()] == [record] * 3


def test_a_finished_batch_keeps_the_wake_its_call_was_for(board, wake):
    """The next start runs no turn of the conductor's, so only the note can say it."""
    with _stop_before(wl, "_commit_item_locked", 1):
        board.dispatch(3)
    wake["ref"] = ""
    assert _restart(board) == 3
    assert [item.wake_ref for item in _items()] == ["wake-a"] * 3
    assert {wl.read_binding_wake(item.worker_session_key) for item in _items()} == {"wake-a"}


def _critical() -> None:
    raise wl.WorkLedgerError("memory is short", code=wl.CODE_HOST_MEMORY_CRITICAL)


def test_a_later_cut_batch_refused_for_the_same_reason_is_told_as_well(board, monkeypatch):
    """Each has one try, and what it lacks is on no board: only the notice can say so."""
    board.slots[CONDUCTOR]._session_notice_marks = []
    rows = _rows(monkeypatch)
    for first in (0, 5):
        with _stop_before(wl, "_commit_item_locked", 2):
            board.dispatch(5, first=first)
        with monkeypatch.context() as patch:
            patch.setattr(wl, "_refuse_if_host_critical", _critical)
            _restart(board)
    said = [notice["content"] for notice in _notices(rows)]
    assert said == [creates.notice(3, "memory is short")] * 2


def test_what_the_next_start_is_refused_is_told_once_and_not_tried_again(board, monkeypatch):
    with _stop_before(wl, "_commit_item_locked", 2):
        board.dispatch(5)
    board.slots[CONDUCTOR]._session_notice_marks = []  # kept on the chat's metadata line
    rows = _rows(monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(wl, "_refuse_if_host_critical", _critical)
        assert _restart(board) == 2  # the two that are there start all the same
    (notice,) = _notices(rows)
    assert notice["content"] == creates.notice(3, "memory is short")
    assert "3 work items" in notice["content"] and "dispatch them again" in notice["content"]
    # No token: the dashboard would say that these items are there and can be started.
    assert notice["meta"] == {"kind": batch.RESTART_NOTICE_KIND}
    assert (_count(), creates._notes(_folder())) == (2, [])
    assert _restart(board) == 0 and _titles() == ["w 0", "w 1"] and len(_notices(rows)) == 1


@pytest.mark.parametrize(
    ("owner", "cut"),
    [
        (creates, "_write_header"),
        (batch_fabric, "on_work_recorded_together"),
        (creates, "_end"),
    ],
)
@pytest.mark.parametrize("lost", [0, 1], ids=["all there", "one lost"])
def test_a_batch_the_conductor_dispatches_first_ends_the_cut_one(board, owner, cut, lost):
    """It was sent from the board as it is, so nothing of the cut one is created later. What
    is there of it is started as every unstarted item is, and logged by then."""
    with _stop_before(owner, cut):
        board.dispatch(2)
    for item in _items()[:lost]:
        wl.item_path(CONDUCTOR, item.item_id).unlink()
    there = _titles()
    assert board.dispatch(3, first=2)["created"] == 3
    assert creates._notes(_folder()) == []
    assert sorted(_titles()) == sorted([*there, "w 2", "w 3", "w 4"])
    assert _count() == len(there) + 3
    assert _restart(board) == len(there) + 3
    assert all(item.recorded_at for item in _items())
    assert sorted(_titles()) == sorted([*there, "w 2", "w 3", "w 4"])


def test_the_notice_names_how_many_and_why() -> None:
    assert creates.notice(1, "x") == (
        "Kiro Crew restarted while this chat was dispatching work and did not create 1 work "
        "item of it: x. Ask this chat to dispatch them again."
    )
    assert "create 2 work items of it: y." in creates.notice(2, "y")


# -- one write --


def _counted(monkeypatch: pytest.MonkeyPatch, seen: Counter[str]) -> None:
    """Count every lock, look and write of a batch in *seen*."""

    def count(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def step(*args: Any, **kw: Any) -> Any:
            seen[name] += 1
            return real(*args, **kw)

        monkeypatch.setattr(owner, name, step)

    count(routes, "_board_lock")
    count(creates, "_write_header")
    count(batch_fabric, "on_work_recorded_together")
    for name in ("_existing_conductor_lock", "_refuse_if_host_critical", "list_work_items"):
        count(wl, name)


@pytest.mark.parametrize("cap", [None, 500], ids=["no cap set", "a cap set"])
def test_a_batch_of_any_size_is_one_write(board, monkeypatch, cap):
    """One hold, one look at the machine, one count of the board, one write of its header: not
    one each. Only the item's own files and its entry in the log are."""
    if cap:
        board.goal(concurrency_cap=cap)
    seen: Counter[str] = Counter()
    _counted(monkeypatch, seen)
    sizes: list[Counter[str]] = []
    for count in (2, 9):
        seen.clear()
        assert board.dispatch(count)["created"] == count
        assert seen.pop("on_work_recorded_together") == count
        sizes.append(Counter(seen))
    assert sizes[0] == sizes[1]
    once = ("_board_lock", "_existing_conductor_lock", "_write_header", "_refuse_if_host_critical")
    assert [sizes[0][name] for name in once] == [1, 1, 1, 1]


@pytest.mark.parametrize("ref", ["", "wake-a"], ids=["no wake", "a wake"])
def test_a_batchs_items_record_what_creates_sent_alone_record(board, monkeypatch, wake, ref):
    """Field for field, and the items on the board are the same."""
    wake["ref"] = ref
    board.goal(round=3)
    monkeypatch.setattr(wl, "_now_iso", lambda: "2027-01-01T00:00:00+00:00")
    alone: list[dict[str, Any]] = []
    group: list[dict[str, Any]] = []
    real = crew_log_emit.on_work_recorded

    def recorded(unit: str, data: dict[str, Any]) -> bool:
        alone.append(dict(data))
        return real(unit, data)

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", recorded)
    monkeypatch.setattr(
        batch_fabric,
        "on_work_recorded_together",
        lambda unit, rows, **_: group.extend(rows) or True,
    )
    ids = iter(["b_0000000b", "it_0000000a", "it_0000000a"])
    monkeypatch.setattr(wl, "mint_item_id", lambda: next(ids))
    assert board.dispatch(1)["created"] == 1
    (made,) = _items()
    generation = wl.read_conductor(CONDUCTOR).generation
    wl.item_path(CONDUCTOR, made.item_id).unlink()
    wl.item_events_path(CONDUCTOR, made.item_id).unlink()
    body = {"action": "create", "title": "w 0", "acceptance": BAR}
    assert board.call("/api/work-ledger/record", body)["status"] == 200
    assert group == alone and group[0]["generation"] == generation
    assert [item.to_dict() for item in _items()] == [made.to_dict()]
    assert (group[0].get("wake_ref"), made.wake_ref) == (ref or None, ref or None)


def test_a_batch_of_a_worker_is_for_the_wake_of_the_workers_own_item(board, wake):
    """Its turn is for no wake of its own: the store reads the binding, as for one create."""
    wake["ref"] = ""
    wl._write_binding(CONDUCTOR, "chat-9-above", "it_0000000f", "wake-b")
    assert board.dispatch(2)["created"] == 2
    assert [item.wake_ref for item in _items()] == ["wake-b"] * 2


def test_a_create_is_held_to_the_same_width_in_a_batch_as_alone(board, monkeypatch):
    """The widest entry it can have is asked about, so none is refused after its write."""
    asked: list[dict[str, Any]] = []
    fits = crew_log_emit.work_entry_fits
    monkeypatch.setattr(
        crew_log_emit, "work_entry_fits", lambda entry: asked.append(dict(entry)) or fits(entry)
    )
    body = {"action": "create", "title": "w 0", "acceptance": BAR}
    assert board.call("/api/work-ledger/record", body)["status"] == 200
    (alone,) = asked
    asked.clear()
    assert board.dispatch(1)["created"] == 1
    assert asked == [alone] and len(alone["wake_ref"]) == wl.WORK_MAX_WAKE_REF_CHARS


def test_an_id_in_use_is_not_given_again(board, monkeypatch):
    """Neither a stored batch's nor an item's, nor one twice in the batch."""
    board.dispatch(1)
    (there,) = _items()
    (plan,) = (_folder() / batch.BATCH_DIR).glob("*.json")
    used = plan.stem.replace("b_", "it_")
    fresh = ["it_0000000a", "it_0000000a", "it_0000000c"]
    ids = iter([used, "it_0000000b", there.item_id, *fresh])
    monkeypatch.setattr(wl, "mint_item_id", lambda: next(ids))
    reply = board.dispatch(2, first=1)
    assert (reply["batch_id"], reply["created"]) == ("b_0000000b", 2)
    assert [reply["first_item_id"], reply["last_item_id"]] == ["it_0000000a", "it_0000000c"]
    assert wl.read_work_item(CONDUCTOR, there.item_id).to_dict() == there.to_dict()
    assert sorted(_titles()) == ["w 0", "w 1", "w 2"]


@pytest.mark.parametrize("why", ["a dirty cache", "the crew log off", "its depth"])
def test_a_board_that_takes_no_create_refuses_a_batch_as_it_refuses_one(board, monkeypatch, why):
    if why == "a dirty cache":
        wl.mark_cache_dirty(CONDUCTOR, "test")
    elif why == "the crew log off":
        monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: False)
    else:
        live = wl.read_conductor(CONDUCTOR)
        live.depth = 99
        creates._write_header(CONDUCTOR, live)
    alone = board.call(
        "/api/work-ledger/record", {"action": "create", "title": "w", "acceptance": BAR}
    )
    reply = board.dispatch(3)
    said = [(row["code"], row["error"]) for row in reply["not_created"]]
    assert alone["status"] >= 400 and said == [(alone["code"], alone["error"])] * 3
    assert (_items(), _count(), creates._notes(_folder())) == ([], 0, [])


def test_a_cap_the_batch_reaches_refuses_the_items_after_it(board, monkeypatch):
    board.goal(concurrency_cap=3)
    audits: list[tuple[str, str]] = []
    monkeypatch.setattr(
        routes,
        "_audit",
        lambda key, op, outcome, *, resources="", error="": audits.append(
            (outcome, error or resources)
        ),
    )
    reply = board.dispatch(5)
    assert (reply["created"], reply["not_created_total"]) == (3, 2)
    assert [(row["index"], row["code"]) for row in reply["not_created"]] == [
        (3, wl.CODE_GOAL_CONCURRENCY_CAP_REACHED),
        (4, wl.CODE_GOAL_CONCURRENCY_CAP_REACHED),
    ]
    assert all("this goal holds 3 open items" in row["error"] for row in reply["not_created"])
    assert audits.count(("denied", wl.CODE_GOAL_CONCURRENCY_CAP_REACHED)) == 2
    made = [f"create {item.item_id}" for item in _items()]
    assert [what for outcome, what in audits if outcome == "ok"] == [*made, "3 created, 2 not"]
    assert _titles() == ["w 0", "w 1", "w 2"] and _count() == 3
    assert set(batch.stored_specs(_folder())) == {item.item_id for item in _items()}
    assert board.dispatch(1)["not_created"][0]["code"] == wl.CODE_GOAL_CONCURRENCY_CAP_REACHED
    assert creates._notes(_folder()) == []


@pytest.mark.parametrize("shared", [True, False])
def test_a_batch_meets_the_caps_a_create_sent_alone_meets(board, monkeypatch, shared):
    """Lifted where chats share processes, the unshared cap where they do not."""
    monkeypatch.setattr("kiro_crew.limits_off.lifted", lambda row: shared)
    monkeypatch.setattr("kiro_crew.limits_off._shares", lambda: shared)
    monkeypatch.setattr("kiro_crew.limits_off._refused_by_structure", lambda: False)
    most = wl.UNSHARED_MAX_ITEMS_PER_CONDUCTOR
    reply = board.dispatch(most + 2)
    body = {"action": "create", "title": "one more", "acceptance": BAR}
    alone = board.call("/api/work-ledger/record", body)
    if shared:
        assert (reply["created"], alone["status"]) == (most + 2, 200)
    else:
        assert (reply["created"], reply["not_created_total"]) == (most, 2)
        (said,) = {(row["code"], row["error"]) for row in reply["not_created"]}
        assert said == (alone["code"], alone["error"])


def test_critical_memory_is_looked_at_once_and_nothing_is_written(board, monkeypatch):
    looks: list[int] = []
    audits: list[str] = []
    header = (_folder() / wl._CONDUCTOR_FILE).read_bytes()

    def critical() -> None:
        looks.append(1)
        _critical()

    monkeypatch.setattr(wl, "_refuse_if_host_critical", critical)
    monkeypatch.setattr(
        routes, "_audit", lambda key, op, outcome, **kw: audits.append(f"{op} {kw.get('error')}")
    )
    reply = board.dispatch(3)
    assert (reply["created"], reply["first_item_id"], len(looks)) == (0, None, 1)
    assert [(row["index"], row["code"]) for row in reply["not_created"]] == [
        (n, wl.CODE_HOST_MEMORY_CRITICAL) for n in range(3)
    ]
    assert audits.count(f"work_dispatch_batch {wl.CODE_HOST_MEMORY_CRITICAL}") == 3
    assert (_folder() / wl._CONDUCTOR_FILE).read_bytes() == header
    assert _items() == [] and not list(_folder().glob(f"{batch.BATCH_DIR}/*"))


def test_an_item_refused_for_its_own_fault_costs_no_other_one(board, monkeypatch):
    """It is answered by its place in the batch, and the items around it are created."""
    fits = crew_log_emit.work_entry_fits
    monkeypatch.setattr(
        crew_log_emit,
        "work_entry_fits",
        lambda entry: entry.get("title") != "w big" and fits(entry),
    )
    long = "x" * (wl.MAX_TITLE_CHARS + 1)
    items = [{"n": "0"}, {"other": "1"}, {"n": long}, {"n": "big"}, {"n": "4"}]
    reply = board.dispatch(0, items=items)
    assert _titles() == ["w 0", "w 4"] and reply["created"] == 2 and _count() == 2
    assert [row["index"] for row in reply["not_created"]] == [1, 2, 3]
    invalid = wl.CODE_INVALID_VALUE
    codes = [row["code"] for row in reply["not_created"]]
    assert codes == [invalid, invalid, "work_entry_too_large"]
    assert set(batch.stored_specs(_folder())) == {item.item_id for item in _items()}
    assert creates._notes(_folder()) == []


@pytest.mark.parametrize("step", [batch, creates], ids=["the plan", "the note"])
def test_a_full_disk_before_the_first_item_creates_none(board, monkeypatch, step):
    def full(*_a: Any, **_k: Any) -> None:
        raise OSError("no space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(step, "atomic_write", full)
        reply = board.dispatch(3)
    assert (reply["status"], reply["created"]) == (200, 0)
    assert {row["code"] for row in reply["not_created"]} == {"ledger_write_failed"}
    assert (_items(), _count(), creates._notes(_folder())) == ([], 0, [])
    assert board.dispatch(3)["created"] == 3 and _restart(board) == 3
    _whole(board, 3)


def test_a_write_that_breaks_off_as_a_whole_is_named_on_each_item(board, monkeypatch):
    """Not a 500: the conductor still reads that none of them is there, and why."""

    async def breaks(*_a: Any) -> None:
        raise RuntimeError("no thread is left")

    with monkeypatch.context() as patch:
        patch.setattr(routes, "_refuse_if_dirty", breaks)
        reply = board.dispatch(2)
    assert (reply["status"], reply["created"]) == (200, 0)
    told = [(row["code"], row["error"]) for row in reply["not_created"]]
    assert told == [("ledger_write_failed", "RuntimeError: no thread is left")] * 2
    assert (_items(), _count(), creates._notes(_folder())) == ([], 0, [])


def test_a_batch_its_header_did_not_count_is_not_taken_off_the_count(board, monkeypatch):
    assert board.dispatch(1)["created"] == 1
    real, tried = creates._write_header, []

    def once_full(key: str, live: Any) -> None:
        tried.append(live.created_total)
        if len(tried) == 1:
            raise OSError("no space left on device")
        real(key, live)

    with monkeypatch.context() as patch:
        patch.setattr(creates, "_write_header", once_full)
        reply = board.dispatch(3, first=1)
    assert {row["code"] for row in reply["not_created"]} == {"ledger_write_failed"}
    assert (tried, _titles(), _count()) == ([4], ["w 0"], 1)
    assert creates._notes(_folder()) == []


def test_a_batch_the_log_does_not_take_leaves_nothing(board, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(batch_fabric, "on_work_recorded_together", lambda *_a, **_kw: False)
        reply = board.dispatch(3)
    assert {row["code"] for row in reply["not_created"]} == {"crew_log_unrecorded"}
    assert (reply["created"], _items(), _count()) == (0, [], 0)
    assert creates._notes(_folder()) == [] and batch.stored_specs(_folder()) == {}
    assert _restart(board) == 0


@pytest.mark.parametrize("cap", [None, 2], ids=["no cap set", "a cap of two"])
def test_one_item_the_log_does_not_take_costs_no_other_one(board, monkeypatch, cap):
    """It takes no place under the cap either."""
    if cap:
        board.goal(concurrency_cap=cap)
    append, sent = batch_fabric.on_work_recorded_together, []

    def refuses_the_second(unit: str, rows: list[dict[str, Any]], **kw: Any) -> bool:
        sent.append(rows)
        return len(sent) != 2 and append(unit, rows, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(batch_fabric, "on_work_recorded_together", refuses_the_second)
        reply = board.dispatch(3)
    said = [(row["index"], row["code"]) for row in reply["not_created"]]
    assert said == [(1, "crew_log_unrecorded")]
    assert (_titles(), _count(), creates._notes(_folder())) == (["w 0", "w 2"], 2, [])
    _is_logged()
    assert _restart(board) == 2


def test_a_count_that_cannot_be_corrected_stays_high(board, monkeypatch, caplog):
    """The safe side, and the reply and the note's removal do not depend on it."""
    board.goal(concurrency_cap=2)
    real = creates._write_header
    written: list[int] = []

    def once(key: str, live: Any) -> None:
        written.append(live.created_total)
        if len(written) > 1:
            raise OSError("eio")
        real(key, live)

    monkeypatch.setattr(creates, "_write_header", once)
    with caplog.at_level(logging.WARNING):
        assert board.dispatch(3)["created"] == 2
    assert (written, _count(), creates._notes(_folder())) == ([3, 2], 3, [])
    assert "create count stays high" in caplog.text
