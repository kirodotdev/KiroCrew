"""With the runtime fabric on, a worker's ``done`` that is sent again is the same report.

A worker whose reply was lost calls ``work_report`` again, under a new request id. The item
holds that ``done`` already, so the call is answered as recorded and nothing is written: the
acceptance that runs for it stands. Any other report is written as ever.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import work_ledger_projection_helpers as helpers
from work_ledger_projection_helpers import CONDUCTOR, WORKER, _record, _report, _req, _Slot

from kiro_crew import mcp_work, mcp_work_eval
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import projection, slot_prime
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_worker, work_report_turns_fabric
from kiro_crew.mcp_shared_calls import drive_deferred
from kiro_crew.probes.work_ledger import person_wait_asked
from kiro_crew.testing.wait import default_timeout

_isolated = helpers._isolated

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DONE: dict[str, Any] = {
    "status": "done",
    "summary": "built and tested",
    "artifacts": {"commit": "abc1234"},
}
PR_ALONE = {"status": "done", "summary": "built and tested", "pr": 12}
DECIDE = {"action": "decide", "decision": "show me the output of the tests"}
ASK = {"action": "ask", "what": "ship this design?"}


@pytest.fixture(autouse=True)
def _real_records(_isolated, _floor_monkeypatch) -> None:
    """The board's crew logs are real, and each stamp of the store is a second later."""
    helpers._real_units(_floor_monkeypatch)
    start, seconds = datetime(2031, 1, 1, tzinfo=timezone.utc), itertools.count()
    _floor_monkeypatch.setattr(
        wl, "_now_iso", lambda: (start + timedelta(seconds=next(seconds))).isoformat()
    )


async def _board(tmp_path: Path) -> str:
    """An open item with a file bar that passes, bound to WORKER, on a board whose record
    has been read."""
    made = tmp_path / "made.txt"
    made.write_text("ok", encoding="utf-8")
    bar = {"kind": "file", "path": str(made)}
    await _record(CONDUCTOR, {"action": "goal", "goal": "ship it", "round": 1})
    _, body = await _record(CONDUCTOR, {"action": "create", "title": "one", "acceptance": bar})
    item_id = str(body["item"]["item_id"])
    helpers._SLOTS[WORKER] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        CONDUCTOR, {"action": "bind", "item_id": item_id, "worker_session_key": WORKER}
    )
    assert status == 200, body
    projection.read_slot_state(CONDUCTOR, "work")
    return item_id


async def _report_ok(report: dict[str, Any]) -> dict[str, Any]:
    status, body = await _report(WORKER, dict(report))
    assert status == 200, body
    return body


async def _record_ok(write: dict[str, Any]) -> None:
    status, body = await _record(CONDUCTOR, write)
    assert status == 200, body


def _item(item_id: str) -> wl.WorkItem:
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    return item


def _stored(item_id: str) -> list[str]:
    """The kinds of the item's events, as the store holds them."""
    return [event.kind for event in wl.read_events(CONDUCTOR, item_id)]


def _logged(item_id: str) -> list[str]:
    """The same, as the board's crew log holds them."""
    state = projection.read_slot_state(CONDUCTOR, "work")[0].state
    return [event["kind"] for event in state["items"][item_id]["events"]]


def _written(tmp_path: Path) -> dict[str, bytes]:
    """Every item file and crew log under the data home."""
    home = tmp_path / "home"
    return {
        str(path.relative_to(home)): path.read_bytes()
        for pattern in ("it_*.json*", "log.jsonl")
        for path in home.rglob(pattern)
    }


async def _settle(
    monkeypatch: pytest.MonkeyPatch,
    *,
    at_check: Callable[[], Coroutine[Any, Any, Any]] | None = None,
    at_write: Callable[[], Coroutine[Any, Any, Any]] | None = None,
) -> dict[str, Any]:
    """``accept_eval settle=true`` as CONDUCTOR, served by the real routes. *at_check* runs
    once the evaluator has measured the item, *at_write* before each write it posts."""
    loop = asyncio.get_running_loop()

    def served(call: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(call, loop).result(timeout=default_timeout())

    def _get(path: str, **_kw: Any) -> Any:
        return json.loads(served(routes.api_work_ledger_get(_req("GET", path, sk=CONDUCTOR))).text)

    def _post(_path: str, body: dict[str, Any], **_kw: Any) -> Any:
        if at_write is not None:
            served(at_write())
        status, reply = served(_record(CONDUCTOR, body))
        return reply if status == 200 else {"error": f"HTTP {status}", **reply}

    real = mcp_work_eval.evaluate_with

    def _with(script: Any) -> Any:
        measure = real(script)

        def _evaluate(entry: Any) -> Any:
            result = measure(entry)
            if at_check is not None:
                served(at_check())
            return result

        return _evaluate

    monkeypatch.setattr(mcp_work_eval, "evaluate_with", _with)
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: (CONDUCTOR, ""))
    monkeypatch.setattr(mcp_work, "_get", _get)
    monkeypatch.setattr(mcp_work, "_post", _post)

    def _call() -> dict[str, Any]:
        doc: dict[str, Any] = json.loads(
            drive_deferred(mcp_work._call_tool_inner("accept_eval", {"settle": True}))
        )
        return doc

    return await asyncio.to_thread(_call)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "again"),
    [
        (DONE, DONE),
        ({**DONE, "pr": 12}, {**DONE, "pr": 12}),
        ({**DONE, "pr": 12}, DONE),
        (PR_ALONE, PR_ALONE),
        ({**DONE, "discussion": {"phase": "talking"}},) * 2,
    ],
    ids=["same", "same-pr", "pr-left-out", "pr-alone", "same-discussion"],
)
async def test_a_done_sent_again_is_answered_as_recorded_and_writes_nothing(
    tmp_path, monkeypatch, first, again
) -> None:
    item_id = await _board(tmp_path)
    audited: list[Any] = []
    monkeypatch.setattr(routes, "_audit", lambda *row, **more: audited.append((row, more)))
    monkeypatch.setattr(wl, "clear_undelivered", lambda worker: audited.append(worker))
    recorded = await _report_ok(first)
    before, rows = _written(tmp_path), list(audited)

    assert await _report_ok(again) == recorded
    assert recorded == {"ok": True, "item_id": item_id, "status": "done", "round": 1}
    after = _written(tmp_path)
    assert [name for name in {**before, **after} if before.get(name) != after.get(name)] == []
    # The call got through, and its audit row says so, as the first one's did.
    row = (WORKER, "work_report", "ok"), {"resources": f"{item_id} status=done"}
    assert rows == [row, WORKER] and audited == rows * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["at_check", "at_write"])
async def test_the_acceptance_of_a_done_lands_when_that_done_is_sent_again(
    tmp_path, monkeypatch, when
) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)

    doc = await _settle(monkeypatch, **{when: lambda: _report_ok(DONE)})

    assert doc["settled"] == {"accepted": 1} and "write_failed" not in doc, doc
    assert _item(item_id).state == "accepted"
    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report", "verdict", "close"]


@pytest.mark.asyncio
async def test_a_done_sent_again_leaves_the_question_to_the_person_standing(
    tmp_path, monkeypatch
) -> None:
    """The conductor's ``ask`` says why the item waits on the person. It tells the worker
    nothing, so the same words after it are no answer."""
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    await _record_ok({**ASK, "item_id": item_id})

    await _report_ok(DONE)

    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report", "ask"]
    assert person_wait_asked(CONDUCTOR), "the patrol goes on holding for the person"
    doc = await _settle(monkeypatch, at_write=lambda: _report_ok(DONE))
    assert doc["settled"] == {"accepted": 1} and "write_failed" not in doc, doc


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "said",
    [
        {"summary": "built, tested and documented"},
        {"artifacts": {"commit": "def5678"}},
        {"pr": 12},
        {"discussion": {"phase": "talking"}},
        {"deliverables": ["https://example.com/report.pdf"]},
    ],
    ids=lambda said: next(iter(said)),
)
async def test_a_done_that_says_something_else_is_a_new_report(tmp_path, said) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    first = _item(item_id)

    await _report_ok({**DONE, **said})

    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report", "report"]
    assert str(_item(item_id).last_report_at) > str(first.last_report_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("progress", "done"), ("done", "progress")], ids="-then-".join)
async def test_the_same_words_with_another_status_are_a_new_report(tmp_path, order) -> None:
    """The second order is a worker that takes its ``done`` back."""
    item_id = await _board(tmp_path)
    for status in order:
        assert (await _report_ok({**DONE, "status": status}))["status"] == status
    assert _stored(item_id)[2:] == ["report", "report"] and _item(item_id).status == order[-1]


@pytest.mark.asyncio
async def test_a_done_that_names_the_same_file_again_is_a_new_report(tmp_path) -> None:
    """A file named again is a version of it the conductor has not seen."""
    item_id = await _board(tmp_path)
    report = {**DONE, "deliverables": ["https://example.com/report.pdf"]}
    await _report_ok(report)
    await _report_ok(report)
    assert _stored(item_id)[2:] == ["report", "report"]
    assert [row["seq"] for row in _item(item_id).deliverables] == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answers", "kinds"),
    [
        ([DECIDE], ["decision"]),
        ([DECIDE, ASK], ["decision", "ask"]),
        ([{"action": "verdict", "verdict": "fail"}], ["verdict"]),
        ([{"action": "verdict", "verdict": "pending"}], ["verdict"]),
    ],
    ids=["decision", "decision-then-ask", "fail", "pending"],
)
async def test_the_same_done_after_the_conductor_answered_it_is_a_new_report(
    tmp_path, answers, kinds
) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    for answer in answers:
        await _record_ok({**answer, "item_id": item_id})

    await _report_ok(DONE)

    assert _stored(item_id)[2:] == ["report", *kinds, "report"]
    # A ``done`` after a ``fail`` asks for its acceptance once more.
    assert _item(item_id).verdict != "fail"


@pytest.mark.asyncio
async def test_the_same_done_after_a_persons_steer_is_a_new_report(tmp_path) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    wl.apply_person_steer(CONDUCTOR, item_id, "the tests too, please")
    await _report_ok(DONE)
    assert _stored(item_id)[2:] == ["report", "steer", "report"]


@pytest.mark.asyncio
async def test_a_progress_that_repeats_still_says_the_worker_is_at_work(tmp_path) -> None:
    item_id = await _board(tmp_path)
    await _report_ok({"status": "progress", "summary": "half way"})
    first = _item(item_id).last_report_at
    await _report_ok({"status": "progress", "summary": "half way"})
    assert str(_item(item_id).last_report_at) > str(first)


@pytest.mark.asyncio
@pytest.mark.parametrize("log", ["lacks it", "cannot be read"])
async def test_a_done_the_boards_log_does_not_show_is_recorded_again(
    tmp_path, monkeypatch, log
) -> None:
    item_id = await _board(tmp_path)
    if log == "lacks it":
        # As a gateway leaves it that stopped between the store's write and the log's.
        await _report_ok({**DONE, "status": "progress"})
        wl.apply_worker_report(CONDUCTOR, item_id, worker_session_key=WORKER, **DONE)
        assert _logged(item_id) == ["create", "bind", "report"]
    else:
        await _report_ok(DONE)

        def _unreadable(_board: str) -> dict[str, Any]:
            raise OSError("the log is away")

        monkeypatch.setattr(work_report_turns_fabric, "_read_work_state", _unreadable)
    before = len(_logged(item_id))

    await _report_ok(DONE)

    assert len(_logged(item_id)) == before + 1 and _logged(item_id)[-1] == "report"


@pytest.mark.asyncio
async def test_a_report_never_waits_for_the_boards_log_to_be_read_in(tmp_path, monkeypatch) -> None:
    """After a restart the board's fold is not in memory. A ``done`` that comes again then is
    recorded again and asks for the fold in the background; the next one is judged by it."""
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    asked: list[Any] = []
    monkeypatch.setattr(slot_prime, "schedule", lambda *fold, **_more: asked.append(fold))
    projection.forget_slot_folds()

    await _report_ok(DONE)
    assert _stored(item_id) == ["create", "bind", "report", "report"]
    assert asked == [(CONDUCTOR, "work")]

    projection.read_slot_state(CONDUCTOR, "work")
    await _report_ok(DONE)
    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report", "report"]


@pytest.mark.asyncio
async def test_a_savepoint_shows_a_done_while_the_fold_is_not_in_memory(tmp_path) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    projection.seal_slot_fold(CONDUCTOR, "work")
    projection.forget_slot_folds()

    await _report_ok(DONE)

    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report"]


@pytest.mark.asyncio
async def test_the_store_write_follows_the_count_of_the_running_jobs_at_once(
    tmp_path, monkeypatch
) -> None:
    """A job that starts while anything else is awaited between the two is not seen, and the
    ``done`` is recorded over live work."""
    await _board(tmp_path)
    steps: list[Any] = []
    real = asyncio.to_thread

    async def _noted(func: Callable[..., Any], /, *args: Any, **more: Any) -> Any:
        steps.append(func)
        return await real(func, *args, **more)

    monkeypatch.setattr(asyncio, "to_thread", _noted)
    monkeypatch.setattr(work_ledger_worker, "_running_jobs", lambda _key: steps.append("jobs"))
    for _ in ("first", "sent again"):
        await _report_ok(DONE)
        assert steps[steps.index("jobs") + 1] is work_ledger_worker._report
        steps.clear()


@pytest.mark.asyncio
async def test_a_done_that_is_refused_stays_refused_when_it_is_sent_again(
    tmp_path, monkeypatch
) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)

    async def refused(report: dict[str, Any], status: int, code: str) -> None:
        answered, body = await _report(WORKER, dict(report))
        assert (answered, body["code"]) == (status, code), body

    await refused({**DONE, "wake_at": ""}, 400, "wake_at_requires_progress")
    await refused({**DONE, "reason": "approval"}, 400, "invalid_value")
    with monkeypatch.context() as m:
        m.setattr(work_ledger_worker, "_running_jobs", lambda _key: 1)
        await refused(DONE, 409, "background_jobs_running")
    for write in (
        {"action": "verdict", "verdict": "pass"},
        {"action": "close", "state": "accepted"},
    ):
        await _record_ok({**write, "item_id": item_id})
    await refused(DONE, 409, "item_closed")
    assert _stored(item_id) == ["create", "bind", "report", "verdict", "close"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_off")
async def test_with_the_fabric_off_every_done_is_a_report_of_its_own(tmp_path) -> None:
    item_id = await _board(tmp_path)
    await _report_ok(DONE)
    first = _item(item_id)
    await _report_ok(DONE)
    assert _stored(item_id) == _logged(item_id) == ["create", "bind", "report", "report"]
    assert str(_item(item_id).last_report_at) > str(first.last_report_at)
