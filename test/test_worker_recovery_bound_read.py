"""A dead turn's binding is read off the gateway's loop, and its answer decides as before.

``takes_dead_turn`` and ``retries_start`` decide on the loop. The binding file they decide
by is read first, on a worker thread (``worker_recovery.read_bound``), so a stalled ledger
disk holds only the turn that died. A cancellation during that read is held until the turn
has released its session.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from turn_harness import Raise, SlotSpec, TurnContext, TurnScript, run_turn
from work_ledger_helpers import WORKER

from kiro_crew.dashboard import setup_failure_report as sfr
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _wait_for(go: threading.Event) -> None:
    """Hold the read's thread until the test lets it go, and say so if it never does."""
    if not go.wait(FALLBACK_TIMEOUT_SECS):
        raise AssertionError("the stalled read was never let go: it holds the loop")


@pytest.fixture
def read_unbounded(monkeypatch) -> None:
    """The read's own bound never expires: what the case is about ends the wait."""
    monkeypatch.setattr(wr, "BOUND_READ_SECS", 3600.0)  # flake-ok: never waited out


def _dead(**kw: Any) -> SimpleNamespace:
    turn = {
        "state": SimpleNamespace(),
        "session_key": WORKER,
        "slot": SimpleNamespace(key="w", messages=[]),
        "client": object(),
        "died_notice": "chat_stopped_error",
        "worker_bound": None,
        "bound_read_cancel": None,
    }
    return SimpleNamespace(**(turn | kw))


@pytest.fixture
def reads(monkeypatch, read_unbounded) -> list[int]:
    """The thread of each binding read; the session reads as bound."""
    seen: list[int] = []

    def is_bound(_key: str) -> bool:
        seen.append(threading.get_ident())
        return True

    monkeypatch.setattr(wr, "is_bound", is_bound)
    return seen


@pytest.fixture
def handed(monkeypatch) -> list[str]:
    """The reason of each dead turn the recovery was handed."""
    reasons: list[str] = []

    async def on_dead_turn(_self: Any, _turn: Any, reason: str, *_a: Any) -> None:
        reasons.append(reason)

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", on_dead_turn)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)
    monkeypatch.setattr(seams, "_ring_turn_died", lambda *_a: reasons.append("bell"))
    return reasons


@pytest.mark.asyncio
async def test_a_failed_start_and_its_bell_share_one_read_off_the_loop(reads, handed) -> None:
    turn = _dead(client=None)
    await sfr.note_turn_failure(turn, "MCP timeout")
    await wr.read_bound(turn)  # the turn's ``finally``: already answered
    assert wr.takes_dead_turn(turn, turn.died_notice) is True
    await asyncio.sleep(0)
    assert handed == ["start_failed"]
    assert len(reads) == 1 and reads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_the_decisions_never_read_the_disk_themselves(reads, handed) -> None:
    turn = _dead(worker_bound=True)
    assert wr.takes_dead_turn(turn, "chat_stopped_error") is True
    assert wr.retries_start(_dead(client=None, worker_bound=True), "e") is True
    assert reads == []


@pytest.mark.asyncio
async def test_a_cancel_during_the_read_is_held_until_the_answer_is_in(
    monkeypatch, read_unbounded
) -> None:
    started, go = threading.Event(), threading.Event()

    def stalled(_key: str) -> bool:
        started.set()
        _wait_for(go)
        return True

    monkeypatch.setattr(wr, "is_bound", stalled)
    turn = _dead()
    task = asyncio.ensure_future(wr.read_bound(turn))
    try:
        await async_wait_until(started.is_set)  # the loop runs on meanwhile
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and turn.worker_bound is None
    finally:
        go.set()
    await finished(task, "the read")
    assert turn.worker_bound is True
    assert isinstance(turn.bound_read_cancel, asyncio.CancelledError)


@pytest.mark.asyncio
async def test_a_failed_read_is_not_read_as_no_binding(monkeypatch) -> None:
    """The turn ends on its bell: no resume of a worker whose item nobody read."""
    from kiro_crew import work_ledger
    from kiro_crew.dashboard import transient_resume

    monkeypatch.setattr(transient_resume, "takes_dead_turn", lambda *_a: True)
    fails: list[type[Exception]] = [PermissionError, FileNotFoundError]
    path = work_ledger.binding_path(WORKER)

    def stat(_path: object) -> None:
        raise fails[0]("no")

    monkeypatch.setattr(work_ledger, "binding_path", lambda _key: path)
    monkeypatch.setattr("kiro_crew.turn_class.os", SimpleNamespace(stat=stat))
    turn = _dead()
    await wr.read_bound(turn)
    assert wr.takes_dead_turn(turn, "chat_stopped_error") is False
    fails.pop(0)
    turn = _dead()
    await wr.read_bound(turn)  # no file: a chat with no item
    assert wr.takes_dead_turn(turn, "chat_stopped_error") is True


@pytest.mark.asyncio
async def test_a_stop_before_a_failed_start_does_not_hold_its_retry_back(reads, handed) -> None:
    turn = _dead(client=None)
    wr.notes(turn.slot).stop_turns = 0  # a Stop on the idle chat, one message earlier
    await wr.read_bound(turn)
    assert wr.retries_start(turn, "MCP timeout") is True
    assert wr.notes(turn.slot).stop_turns is None


@pytest.mark.asyncio
async def test_a_turn_cancelled_during_the_read_still_releases_and_hands_off(
    monkeypatch, read_unbounded
) -> None:
    """The real turn: its error, the stalled read, a cancel there, then every exit duty."""
    go = threading.Event()
    threads: list[int] = []
    # Set through the loop: its time stands still while a thread works for it, so a poll
    # of a thread's flag would never come round again.
    started: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def stalled(_key: str) -> bool:
        threads.append(threading.get_ident())
        loop, reading = started[0]
        loop.call_soon_threadsafe(reading.set)
        _wait_for(go)
        return False

    monkeypatch.setattr(wr, "is_bound", stalled)

    async def cancel_mid_read(ctx: TurnContext) -> None:
        await started[0][1].wait()  # the turn's harness bounds it
        ctx.slot.task.cancel()
        go.set()

    held: list[asyncio.Task[None]] = []

    loops: list[int] = []

    def setup(ctx: TurnContext) -> None:
        loops.append(threading.get_ident())
        started.append((asyncio.get_running_loop(), asyncio.Event()))
        ctx.slot.queue_insert(0, "next please")
        held.append(asyncio.get_running_loop().create_task(cancel_mid_read(ctx)))

    rows = [("user", "earlier"), ("assistant", "earlier answer")]
    try:
        record = await run_turn(
            TurnScript(events=[Raise(RuntimeError("boom"))], setup=setup), slot=SlotSpec(rows=rows)
        )
    finally:
        go.set()
    assert len(threads) == 1 and threads != loops
    assert [call for call in record.session_calls if call.name == "release"]
    [successor] = record.successors
    assert successor.args[0] == "next please"


@pytest.mark.asyncio
async def test_a_read_that_never_answers_does_not_hold_the_turn(monkeypatch) -> None:
    """A home that does not answer: the turn ends on its bell, as on main. No resume: the
    worker's item, which nobody read, may hold a question."""
    from kiro_crew.dashboard import transient_resume

    monkeypatch.setattr(transient_resume, "takes_dead_turn", lambda *_a: True)
    go = threading.Event()
    answered: list[str] = []

    def stalled(key: str) -> bool:
        _wait_for(go)
        answered.append(key)
        return True

    monkeypatch.setattr(wr, "is_bound", stalled)
    monkeypatch.setattr(wr, "BOUND_READ_SECS", 0.0)
    turn = _dead()
    try:
        await finished(wr.read_bound(turn), "the bounded read")
        assert turn.worker_bound is False and answered == []
        assert wr.takes_dead_turn(turn, "chat_stopped_error") is False
    finally:
        go.set()
