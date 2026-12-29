"""A person's Stop or close of a conductor's worker is no silence to wait out.

The item reads stale at once, the conductor's watch is pulled forward, and the wake
says that a person ended the work, so the conductor asks before it does it again.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import (
    conductor_wake,
    ledger_attention,
    ledger_wake,
    undelivered_call_watch,
    work_ledger,
    worker_ended,
)
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.probes.work_ledger import WorkLedgerProbe

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


@pytest.fixture
def pushed(monkeypatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        conductor_wake, "wake_for_undelivered_report", lambda *found: calls.append(found)
    )
    return calls


def _item(worker: str = WORKER) -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="g")
    made = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="port the gate", acceptance={"kind": "human_approval"}
    )
    item = str(made["item"].item_id)
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=worker)
    return item


def _stale(item: str, **live: bool) -> bool:
    read = work_ledger.read_work_item(CONDUCTOR, item)
    assert read is not None
    return work_ledger.is_stale(read, worker_running=live.pop("running", False), **live)


def _stalls(probe: WorkLedgerProbe) -> list[str]:
    ctx = SimpleNamespace(
        message=json.dumps({"conductor": CONDUCTOR}), job=SimpleNamespace(id="loop-1")
    )
    probe.identity(ctx)
    return [o.brief for o in probe.observe(ctx).observations if "reason=stall" in o.brief]


def _slot(**more: object) -> SimpleNamespace:
    fields = dict(
        key=WORKER,
        running=True,
        task=None,
        linked_session_key="",
        _stop_generation=0,
        _stop_state="",
        _queue=[],
    )
    return SimpleNamespace(**{**fields, **more})


async def _press_stop(
    monkeypatch, answer: object, *, person: bool = True, by_agent: bool = False, **slot: object
) -> None:
    from kiro_crew.dashboard import mate_thread_wakes, stop_report_hold, terminal_run_wake

    monkeypatch.setattr(mate_thread_wakes, "hold_after_stop", lambda *_a: None)
    monkeypatch.setattr(stop_report_hold, "hold", lambda *_a: None)
    monkeypatch.setattr(terminal_run_wake, "hold", lambda *_a: [])
    stop = AsyncMock(side_effect=answer) if isinstance(answer, Exception) else AsyncMock()
    if not isinstance(answer, Exception):
        stop.return_value = answer
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop)
    state = SimpleNamespace(push_slots_update=lambda: None)
    await turn_stop.stop_slot_turn_for_person(
        state, _slot(**slot), person=person, by_agent=by_agent
    )
    await asyncio.gather(*undelivered_call_watch._telling)


@pytest.mark.asyncio
async def test_a_persons_stop_is_stale_and_pushed_at_once(monkeypatch, pushed):
    item = _item()
    assert not _stale(item)
    await _press_stop(monkeypatch, {"ok": True})
    assert _stale(item)
    assert pushed == [(CONDUCTOR, item)]


@pytest.mark.asyncio
async def test_the_push_waits_for_the_stopped_turn_to_end(monkeypatch, pushed):
    _item()
    end = asyncio.Event()

    async def turn() -> None:
        await end.wait()
        assert pushed == []

    running = asyncio.create_task(turn())
    telling = asyncio.create_task(_press_stop(monkeypatch, {"ok": True}, task=running))
    await asyncio.sleep(0)
    end.set()
    await telling
    assert len(pushed) == 1


@pytest.mark.parametrize(
    "case",
    [
        {"answer": {"ok": True}, "person": False},
        {"answer": {"ok": True}, "by_agent": True},
        {"answer": {"ok": True}, "running": False},
        {"answer": {"ok": True, "info": "no active turn"}},
        {"answer": {"ok": True, "compacting": True}},
        {"answer": {"ok": False}},
    ],
    ids=["an app", "an agent", "no turn", "the turn had ended", "a compaction goes on", "refused"],
)
@pytest.mark.asyncio
async def test_what_a_person_did_not_stop_waits_the_window(monkeypatch, pushed, case):
    item = _item()
    await _press_stop(monkeypatch, **case)
    assert not _stale(item)
    assert pushed == []


@pytest.mark.asyncio
async def test_a_stop_that_raises_leaves_no_note(monkeypatch, pushed):
    item = _item()
    with pytest.raises(RuntimeError):
        await _press_stop(monkeypatch, RuntimeError("no provider"))
    assert not _stale(item) and pushed == []


@pytest.mark.asyncio
async def test_a_stop_of_a_session_that_is_no_worker_keeps_nothing(monkeypatch, pushed):
    await _press_stop(monkeypatch, {"ok": True})
    assert pushed == [] and not worker_ended._ended


@pytest.mark.asyncio
async def test_a_worker_that_runs_again_before_the_push_is_not_told(pushed):
    item = _item()
    ended = worker_ended.note(WORKER, worker_ended.STOPPED)
    worker_ended.forget(WORKER)
    undelivered_call_watch.tell_person_ended(WORKER, ended)
    await asyncio.gather(*undelivered_call_watch._telling)
    assert pushed == [] and not _stale(item)


@pytest.mark.asyncio
async def test_a_persons_close_is_stale_and_pushed_at_once(monkeypatch, pushed):
    item = _item()
    monkeypatch.setattr(chat_handlers, "_whole_conductor_line", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "close_slot", AsyncMock())
    state = SimpleNamespace(_slots={})
    await chat_handlers.close_as_person(state, SimpleNamespace(), WORKER, by_agent=True)
    state._slots[WORKER] = SimpleNamespace()  # a new session took the key meanwhile
    await chat_handlers.close_as_person(state, SimpleNamespace(), WORKER)
    await asyncio.gather(*undelivered_call_watch._telling)
    assert not _stale(item, worker_closed=True) and pushed == []
    state._slots.clear()
    await chat_handlers.close_as_person(state, SimpleNamespace(), WORKER)
    await asyncio.gather(*undelivered_call_watch._telling)
    assert _stale(item, worker_closed=True)
    assert pushed == [(CONDUCTOR, item)]


@pytest.mark.asyncio
@pytest.mark.parametrize("alone", [True, False])
async def test_a_stop_in_slack_tells_the_conductor_only_of_one_worker(monkeypatch, pushed, alone):
    """A Stop of the whole channel stops the conductor too: it gets no new turn."""
    from kiro_crew.slack.code_channels import stop_helpers

    item = _item()
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", AsyncMock(return_value={"ok": True}))
    state = SimpleNamespace(subagents=None)
    if alone:
        await stop_helpers.stop_one_helper(state, _slot())
    else:
        await stop_helpers._stop_one(state, _slot(), stop_helpers.Tally())
    await asyncio.gather(*undelivered_call_watch._telling)
    assert _stale(item) is alone
    assert pushed == ([(CONDUCTOR, item)] if alone else [])


@pytest.mark.asyncio
async def test_the_next_item_of_a_stopped_worker_is_new_work(pushed):
    first = _item()
    undelivered_call_watch.tell_person_ended(WORKER, worker_ended.note(WORKER, "stopped"))
    await asyncio.gather(*undelivered_call_watch._telling)
    work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
    assert not _stale(_item())


def test_running_looping_reported_and_remote_items_keep_their_rules():
    item = _item()
    worker_ended.note("dashboard_" + WORKER, worker_ended.STOPPED)
    assert _stale(item)
    assert not _stale(item, running=True)
    assert not _stale(item, worker_looping=True)
    read = work_ledger.read_work_item(CONDUCTOR, item)
    read.worker_instance_id = "peer"
    assert worker_ended.by_person(read) is None
    work_ledger.apply_worker_report(CONDUCTOR, item, status="question", summary="which one?")
    assert not _stale(item)


@pytest.mark.parametrize(
    ("how", "words"),
    [
        (worker_ended.STOPPED, "worker=idle stopped_by=person"),
        (worker_ended.CLOSED, "worker=closed closed_by=person"),
    ],
)
def test_the_wake_says_a_person_ended_it_once_per_time(how, words):
    item = _item()
    probe = WorkLedgerProbe(worker_closed=lambda _key: how == worker_ended.CLOSED)
    assert _stalls(probe) == []
    worker_ended.note(WORKER, how)
    text = f"[work-ledger wake] item={item} reason=stall last_status=(none yet) {words}"
    assert _stalls(probe) == [f"{text} {worker_ended.ASK_FIRST}"]
    assert _stalls(probe) == []
    worker_ended.forget(WORKER)
    assert _stalls(probe) == []
    worker_ended.note(WORKER, how)
    assert len(_stalls(probe)) == 1


def test_the_wake_keeps_the_age_of_work_that_runs_on():
    text = ledger_wake.stall_brief(
        item_id="it_1", status=None, background_launch_secs=180, ended_by_person="stopped_by=person"
    )
    assert text.endswith(
        f"worker=idle background_launched=3m_ago stopped_by=person {worker_ended.ASK_FIRST}"
    )


def test_the_conductors_read_names_it():
    from kiro_crew.dashboard.handlers import work_ledger_read

    read = work_ledger.read_work_item(CONDUCTOR, _item())

    def row() -> dict:
        return work_ledger_read._row_with_flags(None, read, conductor_alive=True, patrolled=True)

    assert row()["ended_by_person"] is None
    worker_ended.note(WORKER, worker_ended.STOPPED)
    assert row()["ended_by_person"] == "stopped" and row()["stale"]


def test_the_needs_you_list_says_to_ask_that_person():
    _item()
    other = _item("chat-other")
    worker_ended.note(WORKER, worker_ended.STOPPED)

    def listed() -> str:
        found = ledger_attention.rows(CONDUCTOR, running=lambda _k: False, closed=lambda _k: False)
        return ledger_attention.render(found, titles=False)

    assert "worker=idle stopped_by=person" in listed()
    assert "ask that person before you send its work again" in listed()
    assert other not in listed()
    worker_ended.forget(WORKER)
    assert listed() == ""


def test_the_notes_are_bounded(monkeypatch):
    monkeypatch.setattr(worker_ended, "_MAX_NOTES", 2)
    for n in range(4):
        worker_ended.note(f"chat-{n}", worker_ended.STOPPED)
    assert list(worker_ended._ended) == ["chat-2", "chat-3"]
