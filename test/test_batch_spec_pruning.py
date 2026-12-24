"""A batch's stored spec file is removed once every item it names is closed.

The start pass after a restart and ``retry_unbound`` read every stored batch of a board,
so a file nothing will start again is removed by that read. Only a closed item counts:
a worker whose chat is deleted leaves its item open, and the next start reads its spec.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_batch_restart_real_writes import (  # noqa: F401 - the autouse fixtures ride along
    CONDUCTOR,
    _dispatch,
    _Gateway,
    _live_crew_log,
    _restart,
)

from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _files() -> list[Path]:
    return sorted((wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).glob("*.json"))


def _items_of(path: Path) -> set[str]:
    return set(json.loads(path.read_text(encoding="utf-8"))["items"])


def _close(item_id: str) -> None:
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")


def _retry_unbound(gateway: _Gateway, status: int = 200) -> dict:
    """``work_dispatch retry_unbound=true`` through the route, as the conductor."""
    app = web.Application()
    app["state"] = gateway.state
    req = make_mocked_request(
        "POST", "/api/work-ledger/dispatch", app=app, headers={"X-Session-Key": CONDUCTOR}
    )
    req["internal_auth"] = True
    req.json = AsyncMock(return_value={"retry_unbound": True})  # type: ignore[method-assign]
    shutdown_event.clear()
    gateway.live_unit = "u-restart-lead"

    async def run() -> web.Response:
        resp = await routes.api_work_dispatch_batch(req)
        await asyncio.gather(*list(batch._TASKS))
        return resp

    resp = asyncio.run(run())
    assert resp.status == status, resp.text
    return json.loads(resp.text)


def _two_batches(monkeypatch) -> tuple[_Gateway, list[str], list[str]]:
    """Two batch calls, none started: the first of two items, the second of one."""
    import test_batch_restart_real_writes as harness

    gateway = _Gateway(monkeypatch)
    first = _dispatch(gateway, 2)
    # The conductor's crew log exists now; the second call opens no other.
    monkeypatch.setattr(harness, "CrewLog", SimpleNamespace(create=lambda *a, **k: None))
    both = _dispatch(gateway, 1)
    return gateway, first, [i for i in both if i not in first]


def test_the_restart_pass_removes_only_a_batch_whose_items_are_all_closed(monkeypatch):
    gateway, first, second = _two_batches(monkeypatch)
    assert len(_files()) == 2
    for item_id in first:
        _close(item_id)
    assert _restart(gateway) == 1  # the open item still starts from its spec
    assert [_items_of(path) for path in _files()] == [set(second)]


def test_retry_unbound_removes_a_finished_batch_too(monkeypatch):
    gateway, first, second = _two_batches(monkeypatch)
    for item_id in first:
        _close(item_id)
    assert _retry_unbound(gateway)["retried"] == 1
    assert [_items_of(path) for path in _files()] == [set(second)]


@pytest.mark.parametrize("how", ["being recorded", "undone in part"])
def test_a_close_that_may_be_undone_removes_no_batch(monkeypatch, how):
    """A close stands once its record landed: one still on its way holds the board's lock,
    and one that could not be put back marks the board dirty."""
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    path = wl.item_path(CONDUCTOR, ids[0])
    before = path.read_bytes()

    async def main() -> tuple[int, int]:
        if how != "being recorded":
            _close(ids[0])
            wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")
            return await fabric.retry_unbound_as(gateway.state, CONDUCTOR, None, "x", dry_run=True)
        waits, board_lock = asyncio.Event(), routes._board_lock

        def lock(slot):
            waits.set()
            return board_lock(slot)

        async with board_lock(CONDUCTOR):
            _close(ids[0])
            monkeypatch.setattr(routes, "_board_lock", lock)
            asked = asyncio.ensure_future(
                fabric.retry_unbound_as(gateway.state, CONDUCTOR, None, "x", dry_run=True)
            )
            waiting = asyncio.ensure_future(waits.wait())
            await asyncio.wait({asked, waiting}, return_when=asyncio.FIRST_COMPLETED)
            waiting.cancel()
            path.write_bytes(before)
        return await finished(asked, "the retry")

    asyncio.run(main())
    assert len(_files()) == 1


def test_a_retry_on_a_dirty_board_is_refused_and_starts_nothing(monkeypatch):
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")
    assert _restart(gateway) == 0
    assert _retry_unbound(gateway, status=409)["code"] == wl.CODE_CACHE_DIRTY
    assert batch.start_counts(wl.conductor_dir(CONDUCTOR)) == {}
    assert batch.queued_item_ids(CONDUCTOR) == frozenset() and ids


def test_a_restart_does_not_redo_what_a_deleted_worker_reported(monkeypatch):
    gateway = _Gateway(monkeypatch)
    (item_id,) = _dispatch(gateway, 1)
    assert _restart(gateway) == 1
    worker = wl.read_work_item(CONDUCTOR, item_id).worker_session_key
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="shipped", pr=1)
    wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=worker)
    assert _restart(gateway) == 0
    assert _retry_unbound(gateway)["retried"] == 1  # the conductor asks for it


def test_a_retry_that_queues_nothing_keeps_no_entry_for_its_conductor(monkeypatch):
    starts = batch._Starts()
    starts.add(CONDUCTOR, [])
    assert starts._queued == {}


def test_a_batch_with_one_open_item_is_kept_queued_or_not(monkeypatch):
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    _close(ids[0])
    batch.STARTS.add(CONDUCTOR, [ids[1]])  # a start already queued for the other
    try:
        assert _restart(gateway) == 0
    finally:
        batch.STARTS.done(CONDUCTOR, ids[1])
    assert [_items_of(path) for path in _files()] == [set(ids)]


def test_a_released_workers_item_keeps_its_spec_and_starts_again(monkeypatch):
    """A bound item whose worker chat is deleted is open and unbound again: its spec is
    read by the next start, so a bound item does not count as finished."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 2)
    assert _restart(gateway) == 2
    _close(ids[0])
    assert _restart(gateway) == 0
    assert len(_files()) == 1  # a bound item is not finished
    worker = wl.read_work_item(CONDUCTOR, ids[1]).worker_session_key
    wl.apply_local_release(CONDUCTOR, ids[1], worker_session_key=worker)
    assert _restart(gateway) == 1
    assert len(_files()) == 1


def test_a_batch_whose_creates_all_failed_is_removed(monkeypatch):
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    batch.store_specs(wl.conductor_dir(CONDUCTOR), "b_00000000", {}, {})
    nulled = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "b_00000001.json"
    nulled.write_text(json.dumps({"session": {}, "items": None}), encoding="utf-8")
    assert len(_files()) == 3
    _restart(gateway)
    assert [_items_of(path) for path in _files()] == [set(ids)]


def test_a_file_that_cannot_be_removed_is_logged_and_the_pass_goes_on(monkeypatch, caplog):
    gateway, first, second = _two_batches(monkeypatch)
    for item_id in first:
        _close(item_id)
    real = Path.unlink

    def _refused(self, *a, **k):
        if self.parent.name == batch.BATCH_DIR:
            raise PermissionError("read-only board")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", _refused)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.work_dispatch_batch"):
        assert _restart(gateway) == 1
    assert len(_files()) == 2
    assert any("could not remove finished batch" in r.getMessage() for r in caplog.records)


def test_a_retry_for_an_item_whose_file_is_gone_starts_nothing(monkeypatch):
    """The answer an item with no stored spec gets today: it is not started."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    for path in _files():
        path.unlink()
    assert _retry_unbound(gateway)["retried"] == 0
    item = wl.read_work_item(CONDUCTOR, ids[0])
    assert item.state == "open" and not item.worker_session_key


def test_a_removed_batch_gives_no_specs_to_the_read_that_removed_it(monkeypatch):
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    board = wl.conductor_dir(CONDUCTOR)
    assert set(batch.stored_specs(board, frozenset())) == set(ids)
    assert batch.stored_specs(board, frozenset(ids)) == {}
    assert _files() == []


def test_a_batch_stored_ahead_of_its_creates_is_kept(monkeypatch):
    """A second batch call stores its specs before it creates the items: a pass between
    the two reads ids it has no item for, and keeps the file."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    _close(ids[0])
    ahead = {"it_0000abcd": {"title": "t", "acceptance": {}, "seed": "s"}}
    batch.store_specs(wl.conductor_dir(CONDUCTOR), "b_0000abcd", {}, ahead)
    assert _restart(gateway) == 0
    assert [_items_of(path) for path in _files()] == [set(ahead)]


def test_two_reads_of_one_finished_batch_remove_it_once_and_warn_of_nothing(monkeypatch, caplog):
    """Two passes at once: the other removes the file after this one has read it."""
    gateway = _Gateway(monkeypatch)
    ids = _dispatch(gateway, 1)
    _close(ids[0])
    real = Path.read_text

    def _raced(self, *a, **k):
        text = real(self, *a, **k)
        if self.parent.name == batch.BATCH_DIR:
            self.unlink()  # the other pass, between this read and this unlink
        return text

    monkeypatch.setattr(Path, "read_text", _raced)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.work_dispatch_batch"):
        assert batch.stored_specs(wl.conductor_dir(CONDUCTOR), frozenset(ids)) == {}
    assert _files() == []
    assert not [
        r for r in caplog.records if r.name == batch.__name__ and r.levelno >= logging.WARNING
    ]


def test_a_finished_batch_removed_before_this_read_warns_of_nothing(tmp_path, monkeypatch, caplog):
    board = tmp_path / "board"
    (board / batch.BATCH_DIR).mkdir(parents=True)
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter([self / "b_gone.json"]))
    with caplog.at_level(logging.WARNING, logger=batch.__name__):
        assert batch.stored_specs(board) == {}
    assert not [r for r in caplog.records if r.name == batch.__name__]


def test_a_batch_file_that_cannot_be_read_is_still_logged(tmp_path, caplog):
    """A directory where a batch file should be, or a file that is not JSON, is a real
    fault: it is logged, and the read goes on to the batches after it."""
    board = tmp_path / "board"
    directory = board / batch.BATCH_DIR
    (directory / "b_0.json").mkdir(parents=True)
    (directory / "b_1.json").write_text("{not json", encoding="utf-8")
    batch.store_specs(board, "b_2", {}, {"it_0000beef": {"seed": "s"}})
    with caplog.at_level(logging.WARNING, logger=batch.__name__):
        assert set(batch.stored_specs(board)) == {"it_0000beef"}
    # The template, not the formatted text: the path that follows is a drive path
    # on Windows, so no separator would cut it the same way on every host.
    said = [r for r in caplog.records if r.name == batch.__name__]
    said = [r for r in said if Path(str(r.args[0])).parent == directory]
    assert [r.msg for r in said] == ["batch dispatch: unreadable batch file %s"] * 2
    assert {Path(str(r.args[0])).name for r in said} == {"b_0.json", "b_1.json"}
