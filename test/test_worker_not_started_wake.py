"""A conductor hears at once of a worker whose turn never reached its agent.

Such a worker (its agent file or its session could not be loaded) can neither read its
item nor report, so its conductor heard only the stall wake, 15 minutes later. These drive
real turns for the turn's end, the real store and the real patrol probe.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from turn_harness import Raise, SlotSpec, TurnScript, run_turn

from kiro_crew import (
    conductor_wake,
    ledger_attention,
    undelivered_call_watch,
    work_ledger,
    worker_ended,
)
from kiro_crew.acp.transport_errors import AcpError, AcpRegistrationRateLimited
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import chat_runner
from kiro_crew.llm_helpers import PromptBusyExhaustedError
from kiro_crew.probes.work_ledger import WorkLedgerProbe
from kiro_crew.session_allocation import SessionClosingError

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"
_REPLY = AcpEvent(kind=EVENT_TEXT_CHUNK, text="on it")
_FAILS = RuntimeError("stale agent file")


@pytest.fixture
def item_id() -> str:
    work_ledger.ensure_conductor(CONDUCTOR, goal="one line in c1.txt")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="the line", acceptance={"kind": "human_approval"}
    )
    item = str(created["item"].item_id)
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    return item


@pytest.fixture
def pushed(monkeypatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        conductor_wake,
        "wake_for_undelivered_report",
        lambda conductor, item: calls.append((conductor, item)),
    )
    return calls


def _patrol(*, running: bool = False, probe: WorkLedgerProbe | None = None):
    """One patrol tick over the store: the probe and the wake lines it raised."""

    class _Ctx:
        message = json.dumps({"conductor": CONDUCTOR})

        class job:  # noqa: N801 - the attribute the kernel reads
            id = "loop-1"

    probe = probe or WorkLedgerProbe(worker_running=lambda _key: running)
    probe._worker_running = lambda _key: running
    probe.identity(_Ctx())
    return probe, [obs.brief for obs in probe.observe(_Ctx()).observations]


def _wake(item: str) -> str:
    return f"[work-ledger wake] item={item} reason=stall last_status=(none yet) worker=not_started"


def test_a_failed_start_wakes_the_conductor_on_the_next_tick_and_only_once(item_id, monkeypatch):
    stamps = iter(("2026-12-29T00:00:01+00:00", "2026-12-29T00:00:02+00:00"))
    monkeypatch.setattr(work_ledger, "_undelivered_stamp", lambda: next(stamps))
    probe, before = _patrol()
    assert before == [], "a worker just bound was called stalled"

    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    _probe, first = _patrol(probe=probe)
    _probe, again = _patrol(probe=probe)
    assert first == [_wake(item_id)]
    assert again == []

    # The conductor sent the worker its task again and that start failed too.
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    _probe, second = _patrol(probe=probe)
    assert second == [_wake(item_id)]


def test_a_persons_stop_after_a_failed_start_is_told_as_the_persons(item_id, monkeypatch):
    monkeypatch.setattr(worker_ended, "_ended", {})
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    probe, first = _patrol()
    assert first == [_wake(item_id)]

    ended = worker_ended.note(WORKER, worker_ended.STOPPED)
    _probe, stopped = _patrol(probe=probe)
    _probe, again = _patrol(probe=probe)
    words = f"worker=idle {ended.field} {worker_ended.ASK_FIRST}"
    assert stopped == [_wake(item_id).replace("worker=not_started", words)]
    assert again == []


def _fail_a_start(then=lambda: None) -> None:
    """Hand a failed turn of the worker on, and call *then* before the notifier runs."""
    turn = SimpleNamespace(
        slot=SimpleNamespace(_handoff_generation=0, _turn_generation=1),
        state=SimpleNamespace(_background_tasks=set()),
        session_key=WORKER,
        died_notice="",
        _gave_up=True,
        _agent_started=False,
    )

    async def _turn():
        chat_runner._tell_conductor_not_started(turn)
        then()

    async def _go():
        await asyncio.create_task(_turn())
        assert turn.state._background_tasks, "the failed start was not handed on"
        await asyncio.gather(*turn.state._background_tasks)

    asyncio.run(_go())


@pytest.fixture
def stopped_before(monkeypatch) -> worker_ended.Ended:
    """A person stopped the worker, and the conductor then sent the work again."""
    monkeypatch.setattr(worker_ended, "_ended", {})
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _turn: False)
    return worker_ended.note(WORKER, worker_ended.STOPPED)


def test_a_failed_start_after_a_persons_stop_is_told_as_the_failed_start(
    item_id, pushed, stopped_before
):
    probe, stopped = _patrol()
    assert len(stopped) == 1 and stopped_before.field in stopped[0]

    _fail_a_start()
    _probe, failed = _patrol(probe=probe)
    _probe, again = _patrol(probe=probe)
    assert failed == [_wake(item_id)]
    assert again == []
    assert pushed == [(CONDUCTOR, item_id)]


@pytest.mark.parametrize("when", ["before-the-notifier-runs", "during-its-write"])
def test_a_stop_pressed_after_the_failed_start_keeps_the_persons_words(
    item_id, pushed, stopped_before, monkeypatch, when
):
    write = work_ledger.note_undelivered

    def _press_stop():
        worker_ended.note(WORKER, worker_ended.STOPPED)

    def _stop_meanwhile(*args):
        _press_stop()
        return write(*args)

    if when == "during-its-write":
        monkeypatch.setattr(work_ledger, "note_undelivered", _stop_meanwhile)
        _fail_a_start()
    else:
        _fail_a_start(then=_press_stop)
    _probe, briefs = _patrol()
    assert len(briefs) == 1 and "stopped_by=person" in briefs[0]


def test_a_worker_that_is_running_again_wakes_nobody(item_id):
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    _probe, briefs = _patrol(running=True)
    assert briefs == []


def test_a_worker_that_reads_its_brief_is_no_longer_a_failed_start(item_id):
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert work_ledger.not_started_at(CONDUCTOR, item)
    assert work_ledger.read_undelivered(CONDUCTOR, item) is None, "it is no undelivered call"

    work_ledger.clear_undelivered(WORKER)  # what the ``work_brief`` route does
    assert work_ledger.not_started_at(CONDUCTOR, item) == ""
    _probe, briefs = _patrol()
    assert briefs == []


def test_a_failed_start_keeps_a_report_that_was_lost_before_it(item_id):
    lost = work_ledger.note_undelivered(WORKER, "work_report")
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    item = work_ledger.read_work_item(CONDUCTOR, item_id)
    assert work_ledger.not_started_at(CONDUCTOR, item)
    assert work_ledger.read_undelivered(CONDUCTOR, item) == {
        "tool": "work_report",
        "at": lost["at"],
    }


def test_the_needs_you_list_names_it_too(item_id):
    def _rows():
        return ledger_attention.rows(
            CONDUCTOR,
            running=lambda _k: False,
            closed=lambda _k: False,
            looping=lambda _k: False,
            held=lambda _k: False,
            now=datetime.now(timezone.utc),
        )

    assert _rows() == []
    work_ledger.note_undelivered(WORKER, work_ledger.NOT_STARTED)
    assert [(row.item_id, row.case) for row in _rows()] == [(item_id, ledger_attention.STALE)]


def _nested(error: Exception) -> TurnScript:
    """An expanded ``/prompts`` turn, which gives up where a plain turn retries."""
    return TurnScript(allocation_error=error, run_kwargs={"_prompt_depth": 1})


def _stop_during_the_start(ctx) -> None:
    """The person presses Stop while the session is acquired, and that start fails."""

    async def _acquire(*_args, **_kwargs):
        ctx.slot._stop_generation += 1
        raise _FAILS

    ctx.state.sessions.get_or_create.side_effect = _acquire


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("script", "told"),
    [
        (lambda: TurnScript(allocation_error=_FAILS), True),
        (lambda: TurnScript(allocation_error=AcpError("could not start", code=-32603)), True),
        (lambda: _nested(AcpRegistrationRateLimited("throttled")), True),
        (lambda: _nested(AcpError("kiro-cli process exited")), True),
        (lambda: _nested(PromptBusyExhaustedError("busy")), True),
        (lambda: TurnScript(allocation_error=SessionClosingError("closing")), False),
        (lambda: TurnScript(allocation_error=AcpRegistrationRateLimited("throttled")), False),
        (lambda: TurnScript(setup=_stop_during_the_start), False),
        (lambda: TurnScript(allocation_error=_FAILS, run_kwargs={"_agent_started": True}), False),
        (lambda: TurnScript(events=[_REPLY, Raise(RuntimeError("lost it"))]), False),
        (lambda: TurnScript(events=[_REPLY]), False),
    ],
    ids=[
        "agent-file",
        "acp-error",
        "nested-process-died",
        "nested-pipe-death",
        "nested-busy",
        "gateway-closing",
        "retried",
        "stopped",
        "agent-started",
        "error-after-the-start",
        "landed",
    ],
)
async def test_only_a_turn_that_never_reached_the_agent_is_told(monkeypatch, script, told):
    seen: list[str] = []

    async def _record(session_key, _task, _earlier):
        seen.append(session_key)

    monkeypatch.setattr(undelivered_call_watch, "worker_turn_not_started", _record, raising=False)
    await run_turn(script(), slot=SlotSpec(key=WORKER))
    assert len(seen) == (1 if told else 0)


def test_the_push_waits_for_the_turn_to_end_and_names_the_item(item_id, pushed, monkeypatch):
    async def _go():
        loop, noted, end = asyncio.get_running_loop(), asyncio.Event(), asyncio.Event()
        note = work_ledger.note_undelivered

        def _note(*args):
            try:
                return note(*args)
            finally:
                loop.call_soon_threadsafe(noted.set)

        monkeypatch.setattr(work_ledger, "note_undelivered", _note)
        turn = asyncio.create_task(end.wait())
        told = asyncio.create_task(
            undelivered_call_watch.worker_turn_not_started(WORKER, turn, None)
        )
        await noted.wait()
        early = list(pushed)
        end.set()
        await told
        return early

    assert asyncio.run(_go()) == [], "the tick would pass over a worker still running"
    assert pushed == [(CONDUCTOR, item_id)]


def test_a_chat_that_is_no_worker_records_and_pushes_nothing(item_id, pushed):
    asyncio.run(undelivered_call_watch.worker_turn_not_started("chat-plain", None, None))
    assert pushed == []
    locks = work_ledger.undelivered_path(WORKER).parent.parent.rglob("*chat-plain*")
    assert list(locks) == [], "a chat that is no worker left a file in the ledger"
