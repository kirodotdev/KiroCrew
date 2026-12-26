"""A worker's brief and report need the item to name the caller back.

A binding file alone is not enough. A bind cut off between its two writes leaves a
session with a binding to an item that can later name another worker, a peer crew's
session or nobody. Such a caller gets the answer an unbound session gets, and nothing
is written. The worker the item names gets its usual answers, also when its request
races a bind or a release whose record fails and is undone.

Real routes over a real store in a temporary data home; the windows hold a writer's
record append on its executor thread.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest
import work_ledger_projection_helpers
from work_ledger_projection_helpers import (
    _SLOTS,
    ACCEPTANCE,
    CONDUCTOR,
    WORKER,
    _record,
    _report,
    _req,
    _Slot,
)

from kiro_crew import remote_dispatch_mailbox as mailbox
from kiro_crew import work_ledger as wl
from kiro_crew import work_ledger_writes
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    until_parked,
)

_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded

OTHER = "chat-9-other"
NOBODY = "chat-9-nobody"
PROGRESS = {"status": "progress", "summary": "half way"}
STALE = ["names nobody", "names another worker", "names a peer session", "closed"]
#: An acceptance this long leaves room for a short report in one crew-log line, not a wide one.
ENTRY_FILLS_A_LINE = 55_000


async def _brief(sk: str) -> tuple[int, dict[str, Any]]:
    resp = await routes.api_work_brief(_req("GET", "/api/work-ledger/brief", sk=sk))
    return resp.status, json.loads(resp.text)


async def _item(bound_to: str = "") -> str:
    assert (await _record(CONDUCTOR, {"action": "goal", "goal": "g", "round": 1}))[0] == 200
    status, body = await _record(
        CONDUCTOR, {"action": "create", "title": "item one", "acceptance": ACCEPTANCE}
    )
    assert status == 200, body
    for key in (WORKER, OTHER):
        _SLOTS[key] = _Slot(created_by=CONDUCTOR)
    if bound_to:
        await _bind(body["item"]["item_id"], bound_to)
    return body["item"]["item_id"]


async def _bind(item_id: str, worker: str) -> None:
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": worker}
    )
    assert status == 200, body


async def _stale(state: str) -> str:
    """WORKER holds a binding to an item that does not name it back."""
    item_id = await _item()
    work_ledger_writes._write_binding(WORKER, CONDUCTOR, item_id)
    if state == "names a peer session":
        # The peer's slot key equals this chat's key; only the crew id tells them apart.
        wl.apply_remote_bind(
            CONDUCTOR, item_id, worker_session_key=WORKER, worker_instance_id="crew-x"
        )
    elif state != "names nobody":
        await _bind(item_id, OTHER)
    if state == "closed":
        status, body = await _record(
            CONDUCTOR, {"action": "close", "item_id": item_id, "state": "abandoned"}
        )
        assert status == 200, body
    return item_id


def _ledger_files() -> dict[str, bytes]:
    root = wl.bindings_dir().parent
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.name.endswith(".lock")
    }


@pytest.fixture
def audit(monkeypatch) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        routes,
        "_audit",
        lambda caller, op, outcome, resources="", error="": rows.append(
            (caller, op, outcome, resources, error)
        ),
    )
    return rows


async def _answers(call, sk: str, audit, caplog) -> tuple[Any, ...]:
    """One call's status, body, audit rows (caller masked) and the routes' own log lines."""
    audit.clear()
    caplog.clear()
    status, body = await call(sk)
    # Only the work-ledger routes' logger: a line another thread logs meanwhile is not theirs.
    logged = [r.getMessage() for r in caplog.records if r.name == routes.logger.name]
    return status, body, [row[1:] for row in audit], logged


CALLS = {
    "brief": _brief,
    "report": lambda sk: _report(sk, dict(PROGRESS)),
    "report done": lambda sk: _report(
        sk, {"status": "done", "summary": "all", "artifacts": {"t": "ok"}}
    ),
    # Answers the route gives before it reads the item.
    "report done, no evidence": lambda sk: _report(sk, {"status": "done", "summary": "all"}),
    "report bad status": lambda sk: _report(sk, {"status": "nope", "summary": "x"}),
    "report not json": lambda sk: _report(sk, ["not", "an", "object"]),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", STALE)
@pytest.mark.parametrize("call", list(CALLS))
async def test_a_caller_the_item_does_not_name_is_answered_as_an_unbound_session(
    recorded, audit, caplog, monkeypatch, state, call
):
    caplog.set_level("INFO", logger=routes.logger.name)
    # A job-wake turn with a running job: neither the drop nor the job count may
    # answer a caller the item does not name.
    monkeypatch.setattr(routes, "_in_job_wake_turn", lambda state, key: True)
    monkeypatch.setattr(routes, "_running_jobs", lambda key: 1)
    await _stale(state)
    before, appends = _ledger_files(), len(recorded)

    stale = await _answers(CALLS[call], WORKER, audit, caplog)
    unbound = await _answers(CALLS[call], NOBODY, audit, caplog)

    assert stale == unbound
    assert (stale[0], stale[1]["code"]) == (403, "not_bound")
    assert _ledger_files() == before and len(recorded) == appends


@pytest.mark.asyncio
@pytest.mark.parametrize("call", list(CALLS))
async def test_a_dirty_board_answers_every_bound_caller_as_before(recorded, call):
    await _stale("names another worker")
    wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")
    before = _ledger_files()
    for sk in (WORKER, OTHER):
        status, body = await CALLS[call](sk)
        assert (status, body["code"]) == (409, "cache_dirty"), body
    assert _ledger_files() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [OTHER, WORKER], ids=["the named worker", "a stale chat"])
@pytest.mark.parametrize("call", ["brief", "report"])
async def test_a_board_that_goes_dirty_while_a_request_waits_answers_as_a_dirty_board(
    recorded, audit, caplog, caller, call
):
    caplog.set_level("INFO", logger=routes.logger.name)
    await _stale("names another worker")
    request = None
    try:
        async with routes._board_lock(CONDUCTOR):
            audit.clear()
            caplog.clear()
            request = asyncio.ensure_future(CALLS[call](caller))
            lock = routes._BOARD_LOCKS._locks[CONDUCTOR][0]
            # The request is past the dirty check it makes before the lock when it parks.
            await async_wait_until(lambda: request.done() or bool(lock._waiters))
            assert not request.done()
            await until_parked(lock)
            wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")
        status, body = await await_until(request, what="the waiting request")
    finally:
        await _settled(request)
    logged = [r.getMessage() for r in caplog.records if r.name == routes.logger.name]
    waited = (status, body, [row[1:] for row in audit], logged)

    # The same call on the board that is dirty already: the answer before any lock.
    assert waited == await _answers(CALLS[call], caller, audit, caplog)
    assert (status, body["code"]) == (409, "cache_dirty")


#: Answers a report gets before its write, and the report that draws each.
BEFORE_THE_WRITE = {
    "crew_log_off": PROGRESS,
    "crew_log_unit_unknown": PROGRESS,
    "invalid_status": {"status": "nope", "summary": "x"},
    "done_without_evidence": {"status": "done", "summary": "all"},
    "work_item_too_large": PROGRESS,
    "work_entry_too_large": {**PROGRESS, "artifacts": {f"k{n}": "v" * 500 for n in range(16)}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", list(BEFORE_THE_WRITE))
async def test_an_answer_given_before_the_write_stays_when_the_board_goes_dirty_meanwhile(
    recorded, audit, caplog, monkeypatch, answer
):
    caplog.set_level("INFO", logger=routes.logger.name)
    if answer.startswith("work_"):
        # An item the record never held whole: its first report carries all of it.
        size = 70_000 if answer == "work_item_too_large" else ENTRY_FILLS_A_LINE
        wl.ensure_conductor(CONDUCTOR, goal="g")
        made = wl.apply_conductor_action(
            CONDUCTOR, "create", title="old", acceptance={"text": "a" * size}
        )
        _SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
        wl.apply_conductor_action(
            CONDUCTOR, "bind", item_id=made["item"].item_id, worker_session_key=WORKER
        )
    else:
        await _item(bound_to=WORKER)
    if answer == "crew_log_off":
        monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: False)
    if answer == "crew_log_unit_unknown":
        monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: routes.UNKNOWN)

    def call(sk: str):
        return _report(sk, dict(BEFORE_THE_WRITE[answer]))

    alone = await _answers(call, WORKER, audit, caplog)
    assert alone[1]["code"] == answer, alone
    request = None
    try:
        async with routes._board_lock(CONDUCTOR):
            audit.clear()
            caplog.clear()
            request = asyncio.ensure_future(call(WORKER))
            lock = routes._BOARD_LOCKS._locks[CONDUCTOR][0]
            await async_wait_until(lambda: request.done() or bool(lock._waiters))
            wl.mark_cache_dirty(CONDUCTOR, "an unrecorded write could not be undone")
        status, body = await await_until(request, what="the report")
    finally:
        await _settled(request)
    logged = [r.getMessage() for r in caplog.records if r.name == routes.logger.name]
    assert (status, body, [row[1:] for row in audit], logged) == alone


@pytest.mark.asyncio
async def test_the_worker_an_item_names_reads_and_reports_as_before(recorded, audit):
    item_id = await _item(bound_to=WORKER)
    status, body = await _brief(WORKER)
    assert status == 200 and body["brief"]["item_id"] == item_id, body
    assert (await _report(WORKER, dict(PROGRESS)))[0] == 200
    assert (await CALLS["report done, no evidence"](WORKER))[1]["code"] == "done_without_evidence"
    assert (await CALLS["report done"](WORKER))[0] == 200
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and (item.status, item.worker_session_key) == ("done", WORKER)
    assert [row[2] for row in audit if row[0] == WORKER] == ["ok", "ok", "denied", "ok"]


@pytest.mark.asyncio
async def test_a_binding_to_an_item_that_is_gone_keeps_its_answers(recorded):
    item_id = await _item(bound_to=WORKER)
    wl.item_path(CONDUCTOR, item_id).unlink()
    assert (await _brief(WORKER))[1]["code"] == "unknown_item"
    assert (await _report(WORKER, dict(PROGRESS)))[1]["code"] == "unknown_item"


@pytest.mark.asyncio
async def test_a_peer_copys_worker_is_named_and_a_stale_local_chat_is_not(recorded):
    work = {"conductor_key": "chat-1-hub", "item_id": "it_0a0b0c0d", "title": "hub item"}
    request = mailbox.parse_work_item({**work, "acceptance": ACCEPTANCE, "decision": "go"})
    mailbox.open_mailbox(request, WORKER)
    work_ledger_writes._write_binding(OTHER, request.board, request.item_id)
    assert (await _brief(WORKER))[0] == 200
    assert (await _brief(OTHER))[1]["code"] == "not_bound"
    assert (await _report(OTHER, dict(PROGRESS)))[1]["code"] == "not_bound"
    item = wl.read_work_item(request.board, request.item_id)
    assert item is not None and item.status is None


_VOLATILE = re.compile(r"it_[0-9a-f]{8}|\b[0-9a-f]{16}\b|\d{4}-\d\d-\d\dT[0-9:.+-]+")


async def _named_workers_calls(peer: bool, stale_calls: bool, recorded, audit) -> Any:
    """The named worker's answers and what the board holds, ids and stamps masked."""
    if peer:
        work = {"conductor_key": "chat-1-hub", "item_id": "it_0a0b0c0d", "title": "hub item"}
        request = mailbox.parse_work_item({**work, "acceptance": ACCEPTANCE, "decision": "go"})
        mailbox.open_mailbox(request, OTHER)
        board, item_id = request.board, request.item_id
        work_ledger_writes._write_binding(WORKER, board, item_id)
    else:
        board, item_id = CONDUCTOR, await _stale("names another worker")
    audit.clear()
    appends, answers = len(recorded), []
    for call in ("brief", "report", "brief", "report done", "brief"):
        if stale_calls:
            await _report(WORKER, {"status": "question", "summary": "from the stale chat"})
            await _brief(WORKER)
        answers.append(await CALLS[call](OTHER))
    held = [
        answers,
        json.loads(wl.item_path(board, item_id).read_text(encoding="utf-8")),
        [event.to_dict() for event in wl.read_events(board, item_id)],
        recorded[appends:],
        [row for row in audit if row[0] != WORKER],
    ]
    return json.loads(_VOLATILE.sub("-", json.dumps(held, sort_keys=True, default=str)))


@pytest.mark.asyncio
@pytest.mark.parametrize("peer", [False, True], ids=["a local item", "a peer copy"])
async def test_the_named_worker_is_answered_as_if_the_stale_chat_never_called(
    recorded, audit, monkeypatch, tmp_path, peer
):
    alone = await _named_workers_calls(peer, False, recorded, audit)
    # The same calls on a fresh data home, the stale chat calling before each one.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "second-home"))
    beside = await _named_workers_calls(peer, True, recorded, audit)
    assert beside == alone
    assert alone[0][1][0] == 200 and alone[1]["status"] == "done"


async def _settled(*tasks: Any) -> None:
    """Wait for every task a test started, whatever became of the test."""
    mine = [task for task in tasks if task is not None]
    if mine:
        both = asyncio.gather(*mine, return_exceptions=True)
        await await_until(both, what="the tasks the test started")


class _Gate:
    """Holds one action's record append on its thread, after the store commit."""

    def __init__(self, monkeypatch, action: str, lands: bool) -> None:
        self.entered, self.go = threading.Event(), threading.Event()
        real = routes.crew_log_emit.on_work_recorded

        def _append(unit: str, data: dict[str, Any]) -> bool:
            if data.get("action") == action and not self.entered.is_set():
                self.entered.set()
                assert self.go.wait(FALLBACK_TIMEOUT_SECS)
                return lands and real(unit, data)
            return real(unit, data)

        monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _append)


async def _release() -> Any:
    state = MagicMock()
    state.sessions = None
    return await routes.release_deleted_worker(state, f"dashboard_{WORKER}")


WINDOWS = {
    # writer, its record lands, the request's binding read precedes the commit -> answer
    "a release that is undone, read before it": ("release", False, True, 200),
    "a release that is recorded, read before it": ("release", True, True, 403),
    "its own bind, recorded": ("bind", True, False, 200),
    "a bind that is undone": ("bind", False, False, 403),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", ["brief", "report"])
@pytest.mark.parametrize("window", list(WINDOWS))
async def test_a_request_inside_a_writers_window_is_answered_once_the_board_settles(
    recorded, monkeypatch, window, call
):
    writer, lands, read_first, expected = WINDOWS[window]
    item_id = await _item(bound_to=WORKER if writer == "release" else "")
    gate = _Gate(monkeypatch, writer, lands)
    read, resume = asyncio.Event(), asyncio.Event()
    real_binding = routes._worker_binding

    async def _binding(key: str, operation: str):
        result = await real_binding(key, operation)
        if key == WORKER and read_first:
            read.set()
            await await_until(resume, what="the binding read to resume")
        return result

    monkeypatch.setattr(routes, "_worker_binding", _binding)
    request = write = None
    try:
        if read_first:
            request = asyncio.ensure_future(CALLS[call](WORKER))
            await await_until(read, what="the request's binding read")
        write = asyncio.ensure_future(_release() if writer == "release" else _bind(item_id, WORKER))
        await async_wait_until(gate.entered.is_set)
        if request is None:
            request = asyncio.ensure_future(CALLS[call](WORKER))
        resume.set()
        # The request waits for the writer's record and undo, never answers from the middle.
        await until_parked(routes._BOARD_LOCKS._locks[CONDUCTOR][0])
        assert not request.done()
        gate.go.set()
        await asyncio.gather(write, return_exceptions=True)
        status, body = await await_until(request, what="the worker's request")
    finally:
        # Also when a step above failed: open both gates and let the tasks end.
        resume.set()
        gate.go.set()
        await _settled(request, write)

    assert status == expected, body
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    if expected == 403:
        assert body["code"] == "not_bound" and item.status is None
        assert not any(data.get("action") == "report" for _unit, data in recorded)
    elif call == "report":
        assert (item.status, item.worker_session_key) == ("progress", WORKER)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["after its first check", "at the store write"])
async def test_a_report_whose_item_moved_on_after_its_first_check_is_not_written(
    recorded, audit, monkeypatch, where
):
    item_id = await _item(bound_to=WORKER)
    seam = "_acting_unit" if where == "after its first check" else "_report"
    real = getattr(routes, seam)

    def _moved_on(*args: Any, **kwargs: Any) -> Any:
        wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=WORKER)
        work_ledger_writes._write_binding(WORKER, CONDUCTOR, item_id)
        return real(*args, **kwargs)

    monkeypatch.setattr(routes, seam, _moved_on)
    status, body = await _report(WORKER, dict(PROGRESS))

    assert (status, body["code"]) == (403, "not_bound"), body
    assert audit[-1] == (WORKER, "work_report", "denied", "", "not_bound")
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None and (item.status, item.worker_session_key) == (None, None)


@pytest.mark.asyncio
async def test_a_resent_request_id_replays_its_first_reply_and_a_new_one_is_judged(recorded):
    item_id = await _item(bound_to=WORKER)
    first = {**PROGRESS, "request_id": "a" * 32}
    status, body = await _report(WORKER, dict(first))
    assert (status, body["replay"]) == (200, "first"), body
    wl.apply_local_release(CONDUCTOR, item_id, worker_session_key=WORKER)
    work_ledger_writes._write_binding(WORKER, CONDUCTOR, item_id)

    status, replayed = await _report(WORKER, dict(first))
    assert (status, replayed["replay"], replayed["status"]) == (200, "replayed", "progress")
    status, body = await _report(WORKER, {**PROGRESS, "request_id": "b" * 32})
    assert (status, body["code"]) == (403, "not_bound"), body


@pytest.mark.parametrize("named", [OTHER, None, (WORKER, "crew-x")])
def test_the_store_refuses_a_key_the_item_does_not_name(recorded, named):
    asyncio.run(_item(bound_to=named if isinstance(named, str) else ""))
    item_id = wl.list_work_items(CONDUCTOR)[0].item_id
    if isinstance(named, tuple):
        wl.apply_remote_bind(
            CONDUCTOR, item_id, worker_session_key=named[0], worker_instance_id=named[1]
        )
    before = _ledger_files()
    for call in (
        lambda: wl.read_work_brief(CONDUCTOR, item_id, worker_session_key=WORKER),
        lambda: wl.apply_worker_report(
            CONDUCTOR, item_id, status="progress", summary="x", worker_session_key=WORKER
        ),
    ):
        with pytest.raises(wl.WorkLedgerError) as refused:
            call()
        assert (refused.value.code, refused.value.field) == (
            wl.CODE_INVALID_VALUE,
            "worker_session_key",
        )
    assert _ledger_files() == before


def test_the_store_answers_the_named_key_as_it_answers_no_key(recorded):
    asyncio.run(_item(bound_to=WORKER))
    item_id = wl.list_work_items(CONDUCTOR)[0].item_id
    assert wl.read_work_brief(CONDUCTOR, item_id, worker_session_key=WORKER) == wl.read_work_brief(
        CONDUCTOR, item_id
    )
    result = wl.apply_worker_report(
        CONDUCTOR, item_id, status="progress", summary="x", worker_session_key=WORKER
    )
    assert result["item"].summary == "x" and result["item"].worker_session_key == WORKER
