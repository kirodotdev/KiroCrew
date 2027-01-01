"""A person's Stop or close of a conductor's worker is no silence to wait out.

The item reads stale at once, the conductor's watch is pulled forward, and the wake
says that a person ended the work, so the conductor asks before it does it again.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from crew_pause_store import isolate_pause_store

from kiro_crew import (
    conductor_wake,
    crew_pause,
    ledger_attention,
    ledger_wake,
    undelivered_call_watch,
    work_ledger,
    worker_ended,
)
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import gateway_notice as gn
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


def _restart(*, load: bool = True) -> None:
    """What a gateway restart does to the notes: memory is dropped, the file is read back."""
    worker_ended._ended.clear()
    worker_ended._ran.clear()
    worker_ended._loaded_from = None
    if load:
        worker_ended.load()


def _pause_stopped_the_worker(mp: pytest.MonkeyPatch, tmp_path) -> None:
    isolate_pause_store(mp, tmp_path / "crew-pause.json")
    crew_pause.pause(CONDUCTOR, [WORKER], [WORKER])


def _no_chat(_conductor: str) -> None:
    return None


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
    undelivered_call_watch.tell_person_ended(WORKER, ended, chat=_no_chat)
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
    undelivered_call_watch.tell_person_ended(
        WORKER, worker_ended.note(WORKER, "stopped"), chat=_no_chat
    )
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


def test_the_notes_are_bounded(monkeypatch, caplog):
    monkeypatch.setattr(worker_ended, "_MAX_NOTES", 2)
    for n in range(4):
        worker_ended.note(f"chat-{n}", worker_ended.STOPPED)
    assert list(worker_ended._ended) == ["chat-2", "chat-3"]
    dropped = [r.getMessage() for r in caplog.records if "is forgotten" in r.getMessage()]
    assert ["chat-0" in dropped[0], "chat-1" in dropped[1], len(dropped)] == [True, True, 2]
    # The file was never read: each worker that runs is kept for that, up to the same bound.
    for n in range(4):
        worker_ended.forget(f"chat-{n}")
    assert len(worker_ended._ran) == 2


@pytest.mark.parametrize("how", [worker_ended.STOPPED, worker_ended.CLOSED])
@pytest.mark.asyncio
async def test_a_restart_keeps_who_ended_it_and_tells_it_once(pushed, how):
    item = _item()
    ended = worker_ended.note(WORKER, how)
    undelivered_call_watch.tell_person_ended(WORKER, ended, chat=_no_chat)
    await asyncio.gather(*undelivered_call_watch._telling)
    _restart()
    assert _stale(item)
    told = _stalls(WorkLedgerProbe())
    assert len(told) == 1 and f"{how}_by=person {worker_ended.ASK_FIRST}" in told[0]
    _restart()
    assert _stalls(WorkLedgerProbe()) == []  # the same Stop, told before the restart


@pytest.mark.parametrize("ran", ["before the restart", "before the file is read", "after"])
def test_a_worker_that_ran_again_is_not_ended_after_a_restart(ran):
    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    if ran != "before the restart":
        _restart(load=ran == "after")
    worker_ended.forget(WORKER)
    worker_ended.load()
    assert not _stale(item)
    _restart()
    assert not _stale(item)


@pytest.mark.asyncio
async def test_a_stop_and_a_close_answer_once_they_are_stored(monkeypatch, pushed):
    """A restart right after the answer, before the conductor is told, still knows."""
    item = _item()
    turn = asyncio.create_task(asyncio.Event().wait())  # it never ends: nobody is told yet
    answer = await undelivered_call_watch.person_stops(
        _slot(task=turn), AsyncMock(return_value={"ok": True})()
    )
    assert answer == {"ok": True} and pushed == []
    assert json.loads(worker_ended._path().read_text())[WORKER]["how"] == worker_ended.STOPPED
    monkeypatch.setattr(chat_handlers, "_whole_conductor_line", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "close_slot", AsyncMock())
    await chat_handlers.close_as_person(SimpleNamespace(_slots={}), SimpleNamespace(), WORKER)
    assert json.loads(worker_ended._path().read_text())[WORKER] == {
        "how": worker_ended.CLOSED,
        "event_id": worker_ended.current(WORKER).event_id,
        "item_id": item,
    }
    turn.cancel()
    await asyncio.gather(*undelivered_call_watch._telling)


def test_a_restart_keeps_the_order_the_oldest_note_is_dropped_in(monkeypatch):
    monkeypatch.setattr(worker_ended, "_MAX_NOTES", 6)
    for n in range(6):
        worker_ended.note(f"chat-{n}", worker_ended.STOPPED).item_id = "it_00000000"
    worker_ended.save()
    _restart(load=False)
    worker_ended.note("chat-early", worker_ended.STOPPED)
    worker_ended.load()
    worker_ended.note("chat-late", worker_ended.STOPPED)
    assert list(worker_ended._ended) == [
        *(f"chat-{n}" for n in range(2, 6)),
        "chat-early",
        "chat-late",
    ]


def test_a_note_made_before_the_file_is_read_is_the_newer_one():
    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.note("chat-other", worker_ended.STOPPED).item_id = "it_00000000"
    worker_ended.save()
    _restart(load=False)
    newer = worker_ended.note(WORKER, worker_ended.CLOSED)
    worker_ended.load()
    assert worker_ended.current(WORKER) is newer
    assert worker_ended.current("chat-other") is not None


@pytest.mark.parametrize(
    "text", ["{", "[]", '{"chat-worker": 1}', '{"chat-worker": {"how": "stopped", "event_id": 3}}']
)
def test_a_damaged_file_names_nobody_and_is_written_again(text):
    item = _item()
    path = worker_ended._path()
    path.write_text(text, encoding="utf-8")
    _restart()
    assert not _stale(item)
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    _restart()
    assert _stale(item)


def test_a_file_that_cannot_be_read_is_not_replaced(monkeypatch):
    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    with monkeypatch.context() as mp:

        def refused(_path: object) -> bytes:
            raise PermissionError("in use")

        mp.setattr(worker_ended, "read_bytes_with_retry", refused)
        _restart()
        worker_ended.note("chat-other", worker_ended.STOPPED).item_id = "it_00000000"
        worker_ended.save()
    worker_ended.save()
    _restart()
    assert _stale(item) and worker_ended.current("chat-other") is not None


@pytest.mark.parametrize("how", ["stop", "stop after a pause", "close", "close, in a channel"])
@pytest.mark.asyncio
async def test_what_the_disk_refused_is_said_and_stored_by_the_next_turn(
    monkeypatch, tmp_path, pushed, how
):
    if how == "close, in a channel":  # its slot has the filename form of its session key
        monkeypatch.setitem(globals(), "CONDUCTOR", "discord:dm-1:gen2")
    item = _item()
    said: list[tuple[str, dict]] = []
    chat = _slot(
        running=how == "stop",
        append=lambda _role, text, _cls, *, meta: said.append((text, meta)),
    )
    if how == "stop after a pause":
        _pause_stopped_the_worker(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_handlers, "_whole_conductor_line", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "close_slot", AsyncMock())
    with monkeypatch.context() as mp:
        mp.setattr(worker_ended, "atomic_write", Mock(side_effect=OSError("disk full")))
        if how == "stop":
            stop = AsyncMock(return_value={"ok": True})
            assert await undelivered_call_watch.person_stops(chat, stop()) == {"ok": True}
        elif how.startswith("close"):  # said in the conductor's chat: the worker's is gone
            chat.key, chat.linked_session_key = CONDUCTOR.replace(":", "_"), CONDUCTOR
            state = SimpleNamespace(_slots={chat.key: chat})
            await chat_handlers.close_as_person(state, SimpleNamespace(), WORKER)
        else:
            await undelivered_call_watch.person_stops_idle(chat).wait()
    assert said == [(gn.GATEWAY_WORKER_STOP_UNSAVED_TEXT, {"notice": "worker_stop_unsaved"})]
    assert _stale(item) and not worker_ended._path().exists()
    # Another worker's turn starts. In a thread the write is done when this returns.
    await asyncio.to_thread(worker_ended.forget, "chat-any-other")
    _restart()
    assert _stale(item)
    await asyncio.gather(*undelivered_call_watch._telling)


def test_a_delete_the_disk_refused_costs_a_question_until_the_next_write(monkeypatch):
    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    with monkeypatch.context() as mp:
        mp.setattr(worker_ended, "atomic_write", Mock(side_effect=OSError("disk full")))
        worker_ended.forget(WORKER)
    assert not _stale(item)
    assert WORKER in json.loads(worker_ended._path().read_text())
    worker_ended.forget("chat-any-other")
    _restart()
    assert not _stale(item)


def test_a_cleanup_the_disk_refused_as_the_file_was_read_is_done_by_the_next_turn(monkeypatch):
    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    _restart(load=False)
    worker_ended.forget(WORKER)  # it runs again before the file is read
    with monkeypatch.context() as mp:
        mp.setattr(worker_ended, "atomic_write", Mock(side_effect=OSError("disk full")))
        worker_ended.load()
    assert WORKER in json.loads(worker_ended._path().read_text())
    worker_ended.forget("chat-any-other")
    _restart()
    assert not _stale(item)


@pytest.mark.asyncio
async def test_the_next_gateway_reads_the_notes_as_it_starts():
    from aiohttp import web

    from kiro_crew.dashboard import server

    item = _item()
    worker_ended.note(WORKER, worker_ended.STOPPED).item_id = item
    worker_ended.save()
    _restart(load=False)
    app = web.Application()
    server._register_mcp_routes(app)
    assert worker_ended.startup_load in list(app.on_startup)
    await worker_ended.startup_load(app)
    await asyncio.gather(*worker_ended._loading)
    assert _stale(item)


@pytest.mark.asyncio
async def test_a_stop_of_a_worker_that_pause_all_stopped_counts(monkeypatch, tmp_path, pushed):
    item = _item()
    _pause_stopped_the_worker(monkeypatch, tmp_path)
    assert not _stale(item)  # the pause alone is no person's Stop of this worker
    await _press_stop(monkeypatch, {"ok": True, "info": "no active turn"}, running=False)
    assert _stale(item)
    assert pushed == [(CONDUCTOR, item)]
    _restart()
    assert _stale(item)


@pytest.mark.parametrize("paused", [True, False])
@pytest.mark.asyncio
async def test_a_stop_with_no_turn_to_stop_counts_only_after_a_pause(
    monkeypatch, tmp_path, pushed, paused
):
    item = _item()
    if paused:
        _pause_stopped_the_worker(monkeypatch, tmp_path)
    undelivered_call_watch.person_stops_idle(_slot(running=False))
    await asyncio.gather(*undelivered_call_watch._telling)
    assert _stale(item) is paused
    assert pushed == ([(CONDUCTOR, item)] if paused else [])
