"""A worker's reports while one of its KAS background jobs runs, and after it ends.

``work_report`` refuses ``done`` while a job the worker's session started still runs
(``background_jobs_running``): the job is live work, and closing the item would close
the session and stop it. Once the job ends, the turn its end starts reports ``done``
as any turn does. A report from such a turn is dropped and logged, not refused, when
the item is already accepted or closed. Reuses the two-conductor fixture of ``test_work_ledger_tools``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    _SLOTS,
    CONDUCTOR_A,
    WORKER_A,
    _clean_slots,
    _isolated_home,
    _open_route,
    _record,
    _report,
    two_by_two,
)

from kiro_crew import work_ledger as wl
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers import work_ledger_worker as worker_routes

_DONE = {"status": "done", "summary": "built and tested", "artifacts": {"commit": "abc1234"}}


def _job(status: str = bt.STATUS_RUNNING) -> None:
    """One KAS job of WORKER_A's session, bound as its slot binds it."""
    bt.STORE.upsert("sid-a", bt.BACKEND_KAS, "job-1", status=status)
    bt.STORE.bind("sid-a", f"dashboard:{WORKER_A}", None)


def _item(item_id: str) -> wl.WorkItem:
    item = wl.read_work_item(CONDUCTOR_A, item_id)
    assert item is not None
    return item


@pytest.mark.asyncio
async def test_done_with_a_running_job_is_refused_and_records_nothing():
    assert jobs.chat_gets_jobs(f"dashboard:{WORKER_A}", "kirocrew-worker") is True
    ids = await two_by_two()
    assert (await _report(WORKER_A, {"status": "progress", "summary": "build started"}))[0] == 200
    _job()

    status, body = await _report(WORKER_A, _DONE)

    assert status == 409
    assert body["code"] == "background_jobs_running"
    assert "1 background job(s)" in body["error"] and "'progress'" in body["error"]
    assert _item(ids["item_a"]).status == "progress"
    # A progress report while it runs is the expected park.
    assert (await _report(WORKER_A, {"status": "progress", "summary": "waiting"}))[0] == 200


@pytest.mark.asyncio
async def test_after_the_job_ends_its_turn_reports_done():
    """The job's end started the turn that reports: nothing runs, so ``done`` lands."""
    assert jobs.chat_gets_jobs(f"dashboard:{WORKER_A}", "kirocrew-worker") is True
    ids = await two_by_two()
    _job()
    assert (await _report(WORKER_A, _DONE))[0] == 409
    _job(bt.STATUS_COMPLETED)

    status, body = await _report(WORKER_A, _DONE)

    assert status == 200, body
    assert _item(ids["item_a"]).status == "done"


def _wake_turn_slot() -> None:
    """WORKER_A's slot, running the turn a job's end started."""
    _SLOTS[WORKER_A] = SimpleNamespace(
        key=WORKER_A,
        linked_session_key="",
        running=True,
        turn_running=True,
        _turn_kas_wake_sid="sid-a",
        _created_by=CONDUCTOR_A,
        workspace="default",
    )


async def _accepted(item_id: str) -> None:
    assert (
        await _record(CONDUCTOR_A, {"action": "verdict", "item_id": item_id, "verdict": "pass"})
    )[0] == 200
    assert (
        await _record(CONDUCTOR_A, {"action": "close", "item_id": item_id, "state": "accepted"})
    )[0] == 200


@pytest.mark.asyncio
async def test_a_wake_turns_report_on_a_closed_item_is_dropped_and_logged(caplog):
    ids = await two_by_two()
    await _accepted(ids["item_a"])
    _wake_turn_slot()
    events_before = len(wl.read_events(CONDUCTOR_A, ids["item_a"]))

    with caplog.at_level("INFO", logger="kiro_crew.dashboard.handlers.work_ledger"):
        status, body = await _report(WORKER_A, _DONE)

    assert status == 200
    assert body["dropped"] is True and body["ok"] is True
    assert "already accepted" in body["message"]
    assert len(wl.read_events(CONDUCTOR_A, ids["item_a"])) == events_before
    assert any("dropped" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_wake_turns_done_on_a_closed_item_is_dropped_while_another_job_runs():
    """The closed item answers first: telling it to report ``progress`` would be wrong."""
    ids = await two_by_two()
    await _accepted(ids["item_a"])
    _wake_turn_slot()
    _job()

    status, body = await _report(WORKER_A, _DONE)

    assert status == 200 and body["dropped"] is True


@pytest.mark.asyncio
async def test_a_wake_turns_report_on_an_item_closed_while_it_waited_is_dropped(monkeypatch):
    """The conductor closed the item between the report's check and its commit."""
    ids = await two_by_two()
    _wake_turn_slot()
    real = worker_routes._report

    def _closed_first(conductor_key, item_id, *args, **kwargs):
        wl.apply_conductor_action(conductor_key, "verdict", item_id=item_id, verdict="pass")
        wl.apply_conductor_action(conductor_key, "close", item_id=item_id, state="accepted")
        return real(conductor_key, item_id, *args, **kwargs)

    monkeypatch.setattr(worker_routes, "_report", _closed_first)

    status, body = await _report(WORKER_A, _DONE)

    assert status == 200 and body["dropped"] is True
    assert _item(ids["item_a"]).state == "accepted"


@pytest.mark.asyncio
async def test_a_job_that_ends_while_the_done_report_reads_its_item_does_not_hold_it(
    monkeypatch,
):
    ids = await two_by_two()
    _job()
    real = worker_routes._closed_state

    def _job_ends_meanwhile(*args, **kwargs):
        _job(bt.STATUS_COMPLETED)
        return real(*args, **kwargs)

    monkeypatch.setattr(worker_routes, "_closed_state", _job_ends_meanwhile)
    status, body = await _report(WORKER_A, _DONE)

    assert status == 200, body
    assert _item(ids["item_a"]).status == "done"


@pytest.mark.asyncio
async def test_a_job_that_starts_while_the_done_report_reads_is_seen(monkeypatch):
    """A tool moved to the background during the last read before the write holds ``done``."""
    ids = await two_by_two()
    real = wl.snapshot_for_write

    def _job_starts_meanwhile(*args, **kwargs):
        _job()
        return real(*args, **kwargs)

    monkeypatch.setattr(wl, "snapshot_for_write", _job_starts_meanwhile)
    status, body = await _report(WORKER_A, _DONE)

    assert status == 409 and body["code"] == "background_jobs_running"
    assert _item(ids["item_a"]).status is None


@pytest.mark.asyncio
async def test_a_done_on_a_closed_item_while_a_job_runs_is_refused_as_closed():
    """Outside a job's turn the item's close wins over the running job's refusal."""
    ids = await two_by_two()
    await _accepted(ids["item_a"])
    _job()

    status, body = await _report(WORKER_A, _DONE)

    assert status != 200
    assert body["code"] == wl.CODE_ITEM_CLOSED


@pytest.mark.asyncio
async def test_a_closed_items_report_outside_a_wake_turn_is_still_refused():
    ids = await two_by_two()
    await _accepted(ids["item_a"])
    status, body = await _report(WORKER_A, _DONE)
    assert status == 409 and body["code"] == wl.CODE_ITEM_CLOSED


def test_the_work_report_tool_says_a_dropped_report_was_not_recorded(monkeypatch):
    from kiro_crew import mcp_work, mcp_work_once

    reply = {"ok": True, "dropped": True, "message": "Item it_1 is already accepted; ..."}
    monkeypatch.setattr(
        mcp_work_once,
        "post_once",
        lambda *_a, **_k: SimpleNamespace(resp=reply, tries=1, resent=False),
    )
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: ("chat-a-worker", ""))
    text = mcp_work._call_tool_inner("work_report", {"status": "done", "summary": "late", "pr": 1})
    assert text == reply["message"]
