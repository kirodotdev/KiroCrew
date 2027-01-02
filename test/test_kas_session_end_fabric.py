"""With the runtime fabric on, ending a KAS session asks no engine to list its sessions.

``_kiro/session/delete`` makes the engine list the session's folder, and the list it then
keeps on disk is rewritten by every engine at every session start and change. So each
ending closes the session and Crew's own code removes the record. ``_Engine`` is what an
ending meets of the real engine (0.66.202, seen on the wire): a store of records, a lease
that goes a moment AFTER the close is answered, and a delete that leaves the list behind.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _feed, _RunningLoopStreamReader, _start_reader, _stop_reader

from kiro_crew import (
    cpu_lane,
    kas_record_files,
    kas_session_end_fabric,
    released_sessions,
    sandbox_launch_mark,
)
from kiro_crew.acp import kas_engine_subagents
from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp import runtime_session_registry
from kiro_crew.acp.person_background import PersonBackgroundSession
from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeError
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_lifecycle import delete_native_record
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_KAS_SESSION_DELETE,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_TERMINATE,
)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

_SID = "sess_3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f"
_OTHER = "sess_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_BUCKET = "0123456789abcdef"
_NOW = 1_900_000_000.0
_CLOSE, _DELETE = METHOD_SESSION_CLOSE, METHOD_KAS_SESSION_DELETE
_PAUSES = kas_session_end_fabric._PAUSES
_BOUND = runtime_session_registry._TERMINATE_TIMEOUT
_DAY = 86400.0


class _Engine:
    """One KAS engine and its store, as an ending sees them."""

    def __init__(self, home: Path, runtime: AcpRuntime) -> None:
        self.home, self.runtime = home, runtime
        self.folder = home / "sessions" / _BUCKET
        self.list = self.folder / ".index" / "index.json"
        self.sent: list[str] = []
        #: How long each of those was to be waited for.
        self.bounds: list[float] = []
        self.refuses: tuple[str, ...] = ()
        self.closed: set[str] = set()
        #: How many looks still find a closed session's lease: the engine lets go later.
        self.lets_go_after = 1
        #: Whether another program takes the chat at the moment it does.
        self.taken_then = False
        self.answering = asyncio.Event()
        self.answering.set()
        runtime._process = SimpleNamespace(returncode=None)  # type: ignore[assignment]
        runtime._agent_capabilities = {"sessionCapabilities": {"close": {}, "delete": {}}}
        runtime._send_and_await = self._answer  # type: ignore[method-assign]

    def start(self, sid: str = _SID, **record) -> Path:
        """Store *sid*, whose first prompt was its own id, and take its lease."""
        folder = self.folder / sid
        folder.mkdir(parents=True)
        (folder / "session.json").write_text(json.dumps({"id": sid} | record))
        (folder / "messages.jsonl").write_text(json.dumps({"text": f"my name is {sid}"}))
        self.lease(sid)
        return folder

    def lease(self, sid: str = _SID, *, touched: float = _NOW, **fields) -> Path:
        path = self.home / "session-leases" / f"{sid}.lease"
        path.parent.mkdir(exist_ok=True)
        data = {"v": 1, "pid": os.getpid(), "hostId": socket.gethostname(), "token": "1"} | fields
        path.write_text(json.dumps(data))
        os.utime(path, (touched, touched))
        return path

    def list_sessions(self) -> None:
        """What a listing leaves: a row for each session, titled with its first prompt."""
        self.list.parent.mkdir(exist_ok=True)
        rows = [{"id": p.name, "title": f"My name is {p.name}"} for p in self.folder.glob("sess_*")]
        self.list.write_text(json.dumps({"entries": rows}))

    def left_of(self, sid: str = _SID) -> list[str]:
        """The files of the store that hold anything the chat said."""
        files = [p for p in self.home.rglob("*") if p.is_file() and p.suffix != ".lease"]
        return [p.name for p in files if sid in p.read_text()]

    def look(self, sid: str, read):
        if sid in self.closed:
            if self.lets_go_after == 0:
                (self.home / "session-leases" / f"{sid}.lease").unlink(missing_ok=True)
                if self.taken_then:
                    self.lease(sid, token="2")
            self.lets_go_after = max(0, self.lets_go_after - 1)
        return read(sid)

    def on_its_own_wire(self) -> tuple[asyncio.StreamReader, list[dict]]:
        """Give the runtime its real requests back: the pipe of the answers, what it writes."""
        answers, written = _RunningLoopStreamReader(), []
        stdin = SimpleNamespace(write=lambda f: written.append(json.loads(f)), drain=AsyncMock())
        self.runtime._process = SimpleNamespace(returncode=None, stdin=stdin, stdout=answers)
        del self.runtime._send_and_await
        return answers, written

    async def _answer(self, method: str, params: dict, timeout: float = 0.0, **_kw) -> dict:
        self.sent.append(method)
        self.bounds.append(timeout)
        await self.answering.wait()
        if method in self.refuses:
            raise AcpRuntimeError(f"{method} failed")
        sid = params["sessionId"]
        self.closed.add(sid)
        if method == _CLOSE:
            return {}
        assert method == _DELETE, method
        if not (self.folder / sid).exists():
            return {"success": False}
        shutil.rmtree(self.folder / sid)
        self.list_sessions()
        return {"success": True}


@pytest.fixture
def clock(monkeypatch) -> dict[str, float]:
    at = {"now": _NOW}
    frozen = SimpleNamespace(time=lambda: at["now"])
    monkeypatch.setattr(released_sessions, "time", frozen)
    monkeypatch.setattr(kas_session_end_fabric, "time", frozen)
    return at


def _kas(tmp_path) -> AcpRuntime:
    return AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)


@pytest.fixture
def engine(tmp_path, monkeypatch, runtime_fabric_on, clock) -> _Engine:
    home = tmp_path / "kiro"
    (home / "sessions").mkdir(parents=True)
    monkeypatch.delenv(sandbox_launch_mark.SANDBOX_MARKER, raising=False)
    monkeypatch.setattr(kas_record_files, "kiro_home", lambda: home)
    monkeypatch.setattr(kas_session_end_fabric, "_PAUSES", (0.0,) * 4)
    # A caller that leaves at its bound leaves an ending at work beside the test's next
    # step, and a disk can stall for longer than the bound.
    monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", default_timeout())
    asked = AcpRuntime.delete_session_record.__kwdefaults__
    monkeypatch.setitem(asked, "timeout", default_timeout())
    one = _Engine(home, _kas(tmp_path))
    for module, name in ((kas_record_files, "_held"), (kas_session_end_fabric, "_lease")):
        read = getattr(module, name)
        monkeypatch.setattr(module, name, lambda sid, _read=read: one.look(sid, _read))
    return one


@pytest.fixture
def gone_pid() -> int:
    """The pid of a process that has exited: a child started and waited for here."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


def _entries() -> dict[str, float]:
    folder = released_sessions.released_sessions_dir()
    found = [json.loads(p.read_text()) for p in folder.glob("*.json")] if folder.exists() else []
    return {e["session_id"]: e["delete_at"] for e in found}


def _no_entry_can_be_written() -> None:
    folder = released_sessions.released_sessions_dir()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("")


async def _sweep(engine: _Engine) -> None:
    """One tick of a KAS gateway's sweep, its background session on *engine*."""
    background = SimpleNamespace(_runtime=engine.runtime, destroy=AsyncMock())
    manager = SimpleNamespace(get_bg_session=AsyncMock(return_value=background))
    await released_sessions.sweep(manager, ACP_BACKEND_KAS)


def _ending() -> asyncio.Task[bool]:
    """The one ending under way."""
    [(task, _held)] = kas_session_end_fabric._ENDING.values()
    return task


def _asyncio_with(**own) -> SimpleNamespace:
    """``asyncio`` for the module under test alone, some of it the test's own."""
    return SimpleNamespace(**vars(asyncio) | own)


def _said(caplog, module) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == module.__name__]


def _handle(engine: _Engine, **fields) -> AcpSessionHandle:
    handle = AcpSessionHandle(_SID, asyncio.Queue(), engine.runtime)
    engine.runtime._session_queues[_SID] = handle._queue
    for name, value in fields.items():
        setattr(handle, name, value)
    return handle


# -- every way a session ends ------------------------------------------------------


async def _a_start_that_failed(engine, monkeypatch):
    handle = SimpleNamespace(
        session_id=_SID,
        _session_key="dashboard:a",
        wait_mcp_ready=AsyncMock(side_effect=AcpRuntimeError("a managed server did not start")),
        settle_kas_model_select=AsyncMock(),
    )
    registry = "kiro_crew.acp.runtime"
    monkeypatch.setattr(f"{registry}.required_managed_servers", lambda *_a, **_k: {"core"})
    monkeypatch.setattr(f"{registry}.active_custom_agent", lambda *_a, **_k: None)
    with pytest.raises(AcpRuntimeError):
        await engine.runtime._wait_managed_mcp(handle, {}, "worker", 30.0, 0)


async def _a_handle(engine, monkeypatch, **fields):
    await _handle(engine, **fields).destroy()


async def _a_background_question(engine, monkeypatch):
    await PersonBackgroundSession(_handle(engine), engine.runtime, lease=None).destroy()


async def _a_delay_whose_close_failed(engine, monkeypatch):
    """``session.kas_delete_delay_secs``: the release is refused once, so the teardown runs."""
    monkeypatch.setattr(engine.runtime, "release_session", AsyncMock(return_value=False))
    await _handle(engine, delete_delay_secs=1800.0).destroy()


async def _a_provider(engine, monkeypatch, *, swept):
    """An incognito chat on an engine of its own, which is killed with it."""
    monkeypatch.setattr(released_sessions, "_swept_backend", swept)

    async def kill(**_kw) -> None:
        engine.runtime._dead = True
        (engine.home / "session-leases" / f"{_SID}.lease").unlink(missing_ok=True)

    monkeypatch.setattr(engine.runtime, "kill", kill)
    handle = _handle(engine, memory_mode="incognito")
    provider = AcpSessionProvider(handle, engine.runtime, owns_runtime=True)
    provider.memory_mode = "incognito"
    await provider.shutdown()


async def _a_cleanup(engine, monkeypatch, *, swept, sandboxed=False):
    monkeypatch.setattr(released_sessions, "_swept_backend", swept)
    monkeypatch.setattr(sandbox_launch_mark, "_launched_in_sandbox", sandboxed)
    await delete_native_record(engine.runtime, _SID)


_WAYS = {
    "a start that failed": _a_start_that_failed,
    "a task step or a worker": _a_handle,
    "an incognito chat": lambda e, m: _a_handle(e, m, memory_mode="incognito"),
    "a temporary chat": lambda e, m: _a_handle(e, m, memory_mode="temporary"),
    "a kept-for-a-while session": lambda e, m: _a_handle(e, m, delete_delay_secs=1800.0),
    "one whose first close failed": _a_delay_whose_close_failed,
    "a one-off background question": _a_background_question,
    "its own engine, KAS the main backend": lambda e, m: _a_provider(e, m, swept=ACP_BACKEND_KAS),
    "its own engine, another main backend": lambda e, m: _a_provider(e, m, swept=""),
    "a cleanup left to the sweep": lambda e, m: _a_cleanup(e, m, swept=ACP_BACKEND_KAS),
    "a cleanup on another main backend": lambda e, m: _a_cleanup(e, m, swept=""),
    "a cleanup in a sandboxed process": lambda e, m: _a_cleanup(e, m, swept=None, sandboxed=True),
}
#: The ways that leave the record to the sweep on purpose.
_BY_THE_SWEEP = {
    "a kept-for-a-while session",
    "its own engine, KAS the main backend",
    "a cleanup left to the sweep",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("way", _WAYS, ids=lambda way: way.replace(" ", "-"))
async def test_no_way_of_ending_a_session_asks_the_engine_to_list(engine, clock, monkeypatch, way):
    engine.start()
    sibling = engine.start(_OTHER)

    await _WAYS[way](engine, monkeypatch)
    await async_wait_until(lambda: not kas_session_end_fabric._ENDING)
    assert bool(engine.left_of()) is (way in _BY_THE_SWEEP)
    clock["now"] += _DAY
    await _sweep(engine)

    assert _DELETE not in engine.sent
    assert not engine.list.exists()
    assert engine.left_of(_SID) == []
    assert _entries() == {}
    assert sibling.exists()


@pytest.mark.asyncio
async def test_a_session_that_is_only_closed_keeps_its_record(engine, clock):
    """Parked, or ended inside the keep scope: nothing names it for a delete."""
    parked, left = engine.start(), engine.start(_OTHER)

    await engine.runtime.evict_session(_SID)
    with engine.runtime.keep_record_on_teardown(_OTHER):
        await engine.runtime.terminate_session(_OTHER)
    clock["now"] += _DAY
    await _sweep(engine)

    assert engine.sent == [_CLOSE, _CLOSE]
    assert engine.bounds == [runtime_session_registry._CLOSE_TIMEOUT] * 2
    assert parked.exists() and left.exists()
    assert _entries() == {}


# -- the order: entry, close, lease, record ----------------------------------------


@pytest.mark.asyncio
async def test_the_record_goes_off_the_loop_once_the_engine_has_let_go(engine, monkeypatch):
    record = engine.start()
    engine.lets_go_after = 3
    on: dict[str, list[threading.Thread]] = {"_locate": [], "_lease": [], "rmtree_force": []}
    for name, threads in on.items():
        module = kas_session_end_fabric if name == "_lease" else kas_record_files
        call = getattr(module, name)

        def watched(*args, _call=call, _threads=threads, **kwargs):
            _threads.append(threading.current_thread())
            return _call(*args, **kwargs)

        monkeypatch.setattr(module, name, watched)

    await engine.runtime.terminate_session(_SID)

    assert not record.exists()
    assert engine.sent == [_CLOSE]
    assert len(on["_lease"]) > 3 and len(on["rmtree_force"]) == 1
    assert not any(threading.main_thread() in threads for threads in on.values())
    assert _SID not in engine.runtime._unconfirmed_teardowns


@pytest.mark.asyncio
@pytest.mark.parametrize("cut_off", [False, True], ids=["answered", "an-exit-before-the-answer"])
async def test_the_entry_is_written_before_the_close_and_a_sweep_waits_for_the_engine(
    engine, clock, cut_off
):
    """It is due once an ending whose engine answers in time is over: two removals of one
    record at the same moment would end in the engine's delete."""
    record = engine.start()
    engine.answering.clear()
    caller = asyncio.create_task(engine.runtime.terminate_session(_SID))
    await async_wait_until(lambda: engine.sent == [_CLOSE])

    due = _entries()[_SID]
    assert due > _NOW + _BOUND + sum(_PAUSES)
    clock["now"] = due
    await _sweep(engine)
    assert record.exists()

    if cut_off:
        _ending().cancel()
    else:
        engine.answering.set()
    await finished(caller, "the caller")
    if cut_off:
        assert record.exists()
        (engine.home / "session-leases" / f"{_SID}.lease").unlink()
        await _sweep(engine)
    assert engine.left_of() == []
    assert _entries() == {}
    assert engine.sent == [_CLOSE]


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", ["the look at the record", "the close", "the engine's delete"])
async def test_a_caller_leaves_at_its_bound_and_the_ending_goes_on(
    engine, monkeypatch, caplog, slow
):
    caplog.set_level(logging.INFO, logger=kas_session_end_fabric.__name__)
    record = engine.start()
    looked, claim = threading.Event(), kas_session_end_fabric._claim
    if slow == "the look at the record":  # every thread of the pool is busy, say
        monkeypatch.setattr(
            kas_session_end_fabric,
            "_claim",
            lambda sid: looked.wait(default_timeout()) and claim(sid),
        )
    else:
        engine.answering.clear()
    if slow == "the engine's delete":
        engine.list_sessions()
    monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", 0.0)

    await finished(engine.runtime.terminate_session(_SID), "the caller")
    gone = await finished(
        engine.runtime.delete_session_record(_SID, timeout=0.0), "a second caller"
    )

    assert gone is False
    assert record.exists()
    assert _SID in engine.runtime._unconfirmed_teardowns
    assert _SID not in engine.runtime._session_queues
    left = _said(caplog, kas_session_end_fabric)
    assert len(left) == 2 and all(_SID in line for line in left)
    ending = _ending()
    looked.set()
    engine.answering.set()
    assert await finished(ending, "the ending") is True
    assert engine.left_of() == []
    assert engine.sent == [_DELETE if slow == "the engine's delete" else _CLOSE]
    assert min(engine.bounds) > _DAY  # as long as the engine lives: nobody waits for it
    assert _SID not in engine.runtime._unconfirmed_teardowns
    assert len(_said(caplog, kas_session_end_fabric)) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [_CLOSE, _DELETE])
@pytest.mark.parametrize("ledger", ["written", "not writable"])
async def test_an_ending_the_engine_answers_late_still_ends(engine, monkeypatch, asked, ledger):
    """After every bound there is: an engine can be busy for a minute. While a session stays
    marked, Kiro Crew ends no hung command of any chat on that engine."""
    engine.start()
    if asked == _DELETE:
        engine.list_sessions()
    if ledger == "not writable":
        _no_entry_can_be_written()
    monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", 0.0)
    monkeypatch.setattr(runtime_session_registry, "_CLOSE_TIMEOUT", 0.0)
    monkeypatch.setattr(released_sessions, "_DELETE_TIMEOUT_SECS", 0.0)
    answers, written = engine.on_its_own_wire()
    reading = await _start_reader(engine.runtime)
    try:
        await finished(engine.runtime.terminate_session(_SID), "the caller")
        await async_wait_until(lambda: len(written) == 1)
        assert _SID in engine.runtime._unconfirmed_teardowns
        result = await engine._answer(written[0]["method"], written[0]["params"])
        _feed(answers, {"jsonrpc": "2.0", "id": written[0]["id"], "result": result})
        await async_wait_until(lambda: not kas_session_end_fabric._ENDING)
    finally:
        await _stop_reader(reading)

    assert [request["method"] for request in written] == [asked]
    assert engine.left_of() == []
    assert _SID not in engine.runtime._unconfirmed_teardowns


@pytest.mark.asyncio
@pytest.mark.parametrize("refuses", [(_CLOSE,), (_CLOSE, _DELETE)], ids=["close", "both"])
async def test_a_close_the_engine_refuses_is_followed_by_its_own_delete(engine, refuses):
    """It may hold the session still, and its delete ends one as well."""
    record = engine.start()
    engine.refuses = refuses

    await engine.runtime.terminate_session(_SID)

    assert engine.sent == [_CLOSE, _DELETE]
    assert record.exists() is (_SID in engine.runtime._unconfirmed_teardowns) is (len(refuses) == 2)
    assert list(_entries()) == [_SID]  # the sweep asks again, or finds nothing and drops it


@pytest.fixture
def sleeps(monkeypatch, clock) -> SimpleNamespace:
    """An ending's waits: written down, and each after the third over once ``go`` is set. A
    caller's own bound is past the end of the test."""
    waits = SimpleNamespace(slept=[], go=asyncio.Event())

    async def sleep(secs: float) -> None:
        waits.slept.append(secs)
        clock["now"] += secs
        if len(waits.slept) > 3:
            await waits.go.wait()

    monkeypatch.setattr(kas_session_end_fabric, "asyncio", _asyncio_with(sleep=sleep))
    monkeypatch.setattr(kas_session_end_fabric, "_PAUSES", _PAUSES)
    late = 9 * default_timeout()
    monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", late)
    monkeypatch.setitem(AcpRuntime.delete_session_record.__kwdefaults__, "timeout", late)
    return waits


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why",
    ["another program takes it then", "another program has it already", "a file of it is open"],
)
async def test_a_caller_does_not_wait_for_another_program(engine, monkeypatch, sleeps, why):
    """That may be for good. The ending tries for 5 s and leaves the record to the sweep."""
    record = engine.start()
    call = engine.runtime.terminate_session
    if why == "another program takes it then":
        engine.taken_then = True
    elif why == "another program has it already":
        engine.lets_go_after = 10**6
        call = engine.runtime.delete_session_record  # a cleanup's, of a session it need not hold
    else:
        monkeypatch.setattr(kas_record_files, "rmtree_force", lambda *_a, **_k: False)

    await finished(call(_SID), "the caller")
    await finished(call(_SID), "one that joins it now")

    ending = _ending()  # still trying: its fourth wait lasts until ``go``
    assert not ending.done()
    assert list(_entries()) == [_SID]  # an exit at this moment leaves it to the sweep
    sleeps.go.set()
    assert await finished(ending, "the ending") is False
    assert 5.0 < sum(sleeps.slept) < 10.0
    assert record.exists() and list(_entries()) == [_SID]
    assert _SID not in engine.runtime._unconfirmed_teardowns
    assert engine.sent == [_CLOSE]


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["lets go", "dies"])
@pytest.mark.parametrize("by", ["its chat", "a cleanup"])
async def test_a_caller_waits_until_its_own_engine_has_let_go(engine, sleeps, gone_pid, by, then):
    """One of many that end at once is let go long after its answer, and whoever ended them
    may exit next, as a stop of Kiro Crew does: nothing of the chat stays behind."""
    record = engine.start()
    engine.lets_go_after = 6 if then == "lets go" else 10**6
    if then == "dies":  # its lease stays as it is
        engine.lease(pid=gone_pid)
    call = engine.runtime.terminate_session
    if by == "a cleanup":  # before the engine's own kill, of a session still registered there
        _handle(engine)
        call = engine.runtime.delete_session_record
    caller = asyncio.create_task(call(_SID))
    await async_wait_until(lambda: len(sleeps.slept) == 4)
    assert not caller.done()

    if then == "dies":
        engine.runtime._process.returncode = -9
    sleeps.go.set()
    gone = await finished(caller, "the caller")

    assert not record.exists()
    assert _entries() == {}
    assert gone is (None if by == "its chat" else True)
    assert _SID not in engine.runtime._unconfirmed_teardowns


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger", ["written", "not writable"])
@pytest.mark.parametrize("then, looks", [("a minute later", 30), ("never", 10**6)])
async def test_an_engine_that_lets_go_late_is_waited_for_without_the_caller(
    engine, monkeypatch, sleeps, then, looks, ledger
):
    """Its other chats can keep it from that for long, and a sweep that serves another
    engine or finds no entry never has the record. An engine that could not delete its
    lease has not touched it for an hour."""
    engine.start()
    engine.lets_go_after = looks
    if ledger == "not writable":
        _no_entry_can_be_written()
    monkeypatch.setattr(runtime_facade, "_TERMINATE_TIMEOUT", 0.0)

    await finished(engine.runtime.terminate_session(_SID), "the caller")
    assert engine.left_of() != []
    ending = _ending()
    sleeps.go.set()
    assert await finished(ending, "the ending") is True

    low, high = (50.0, 70.0) if then == "a minute later" else (3600.0, 3610.0)
    assert low < sum(sleeps.slept) < high
    assert max(sleeps.slept) == _PAUSES[-1]
    assert engine.left_of() == []
    assert ledger == "not writable" or _entries() == {}
    assert engine.sent == [_CLOSE]
    assert _SID not in engine.runtime._unconfirmed_teardowns


@pytest.mark.asyncio
async def test_a_look_at_a_lease_shares_it_with_the_engine_that_deletes_it(engine, monkeypatch):
    """The engine tries that once, and Windows refuses it while an ordinary reader is there."""
    engine.start()
    engine.lets_go_after = 3
    opened: list[str] = []
    shared = kas_session_end_fabric.open_file_for_shared_read
    monkeypatch.setattr(
        kas_session_end_fabric,
        "open_file_for_shared_read",
        lambda path: opened.append(path.suffix) or shared(path),
    )
    held = kas_record_files._held
    plain: list[bool] = []
    monkeypatch.setattr(
        kas_record_files,
        "_held",
        lambda sid: plain.append((engine.home / "session-leases" / f"{sid}.lease").exists())
        or held(sid),
    )

    await engine.runtime.terminate_session(_SID)

    assert opened.count(".lease") == 5
    assert plain == [False]
    assert engine.left_of() == []


@pytest.mark.asyncio
async def test_a_wave_of_endings_takes_one_step_at_their_files_at_a_time(engine, monkeypatch):
    """The steps hold the interpreter lock: 64 in as many threads keep the loop from it."""
    wave = [f"{_SID[:-1]}{n}" for n in range(6)]
    for sid in wave:
        engine.start(sid)
    at_once, most, go = 0, 0, asyncio.Event()

    async def to_thread(step, *args):
        nonlocal at_once, most
        at_once += 1
        most = max(most, at_once)
        await go.wait()
        try:
            return step(*args)
        finally:
            at_once -= 1

    monkeypatch.setattr(kas_session_end_fabric, "asyncio", _asyncio_with(to_thread=to_thread))
    endings = asyncio.gather(*(engine.runtime.terminate_session(sid) for sid in wave))
    for _turn in range(9):  # each ending is at its first step now, or waits for it
        await asyncio.sleep(0)

    assert at_once == 1
    go.set()
    await finished(endings, "the wave")
    assert most == 1
    assert engine.sent == [_CLOSE] * 6
    assert list(engine.folder.iterdir()) == []


@pytest.mark.asyncio
async def test_a_cancelled_caller_does_not_stop_the_ending(engine):
    record = engine.start()
    engine.answering.clear()
    caller = asyncio.create_task(engine.runtime.terminate_session(_SID))
    await async_wait_until(lambda: engine.sent == [_CLOSE])

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(caller, "the cancelled caller")
    ending = _ending()
    engine.answering.set()
    await finished(ending, "the ending")

    assert not record.exists()
    assert _entries() == {}
    assert engine.sent == [_CLOSE]


@pytest.mark.asyncio
async def test_two_endings_of_one_session_are_one(engine, monkeypatch):
    engine.start()
    removed: list[str] = []
    delete = kas_record_files.delete_unheld
    monkeypatch.setattr(
        kas_record_files, "delete_unheld", lambda ids: removed.extend(ids) or delete(ids)
    )

    _one, _two, gone = await asyncio.gather(
        engine.runtime.terminate_session(_SID),
        engine.runtime.terminate_session(_SID),
        engine.runtime.delete_session_record(_SID),
    )

    assert engine.sent == [_CLOSE]
    assert removed == [_SID]
    assert gone is True
    assert kas_session_end_fabric._ENDING == {}


@pytest.mark.asyncio
async def test_each_engine_asked_to_end_a_session_ends_its_own(engine, tmp_path):
    """The chat's engine, and the one a cleanup asks for the same record."""
    engine.start()
    second = _Engine(engine.home, _kas(tmp_path))
    engine.answering = second.answering = asyncio.Event()

    both = asyncio.gather(
        engine.runtime.terminate_session(_SID), second.runtime.delete_session_record(_SID)
    )
    await async_wait_until(lambda: engine.sent == second.sent == [_CLOSE])
    engine.answering.set()
    await finished(both, "both callers")
    await async_wait_until(lambda: not kas_session_end_fabric._ENDING)

    assert engine.sent == second.sent == [_CLOSE]
    assert engine.left_of() == []


@pytest.mark.asyncio
async def test_only_the_endings_own_close_outlasts_the_close_bound(engine):
    """A chat parked at that moment has a caller that waits for its close."""
    engine.start()
    engine.answering.clear()
    ending = asyncio.create_task(engine.runtime.terminate_session(_SID))
    await async_wait_until(lambda: engine.sent == [_CLOSE])
    parking = asyncio.create_task(engine.runtime.evict_session(_SID))
    await async_wait_until(lambda: engine.sent == [_CLOSE] * 2)
    engine.answering.set()
    await finished(asyncio.gather(ending, parking), "both closes")

    assert engine.bounds[0] > _DAY
    assert engine.bounds[1] == runtime_session_registry._CLOSE_TIMEOUT


@pytest.mark.asyncio
async def test_an_ending_joined_after_its_close_leaves_the_session_confirmed(engine, monkeypatch):
    """Each caller marks the session unconfirmed first, and only the first one's close
    would take the mark away."""
    engine.start()
    marked = engine.runtime._unconfirmed_teardowns
    go, remove = threading.Event(), kas_session_end_fabric._remove
    monkeypatch.setattr(
        kas_session_end_fabric, "_remove", lambda *a: go.wait(default_timeout()) and remove(*a)
    )
    first = asyncio.create_task(engine.runtime.terminate_session(_SID))
    await async_wait_until(lambda: _SID in engine.closed and _SID not in marked)

    second = asyncio.create_task(engine.runtime.terminate_session(_SID))
    await async_wait_until(lambda: _SID in marked)
    go.set()
    await finished(asyncio.gather(first, second), "both callers")

    assert _SID not in marked
    assert engine.sent == [_CLOSE]


@pytest.mark.asyncio
async def test_an_ending_begun_by_background_work_is_not_held_for_a_persons_turn(
    engine, monkeypatch
):
    """Such a thread call waits up to 2 s, and an ending makes several."""
    engine.start()
    classes: list[bool] = []
    look = kas_record_files._held
    monkeypatch.setattr(
        kas_record_files,
        "_held",
        lambda sid: classes.append(cpu_lane.THREAD_GATE.background_now()) or look(sid),
    )

    async def worker() -> None:
        cpu_lane.set_priority(cpu_lane.StartPriority.BACKGROUND)
        assert cpu_lane.THREAD_GATE.background_now()
        await engine.runtime.terminate_session(_SID)

    await asyncio.create_task(worker(), context=contextvars.copy_context())

    assert classes and not any(classes)


class _Killed(BaseException):
    """Nothing after this line runs, as in a process that is killed there."""


def _raise_killed(*_args) -> str:
    raise _Killed


@pytest.mark.asyncio
@pytest.mark.parametrize("dies", ["the gateway", "the engine", "both"])
async def test_a_death_between_the_close_and_the_removal_leaves_the_record_to_the_next_sweep(
    engine, clock, monkeypatch, gone_pid, dies
):
    record = engine.start()
    engine.lets_go_after = 0  # long before the next tick
    if dies == "the engine":
        # Dead before it answered: its lease stays, and names a process that has exited.
        dead = AsyncMock(side_effect=AcpRuntimeDead("the engine exited"))
        monkeypatch.setattr(engine.runtime, "_send_and_await", dead)
        await engine.runtime.terminate_session(_SID)
    else:
        with monkeypatch.context() as killed:
            killed.setattr(kas_session_end_fabric, "_remove", _raise_killed)
            with pytest.raises(_Killed):
                await engine.runtime.terminate_session(_SID)
    if dies != "the gateway":
        engine.lease(pid=gone_pid)
    assert record.exists()
    assert list(_entries()) == [_SID]

    clock["now"] += 300.0
    await _sweep(engine)

    assert engine.left_of() == []
    assert not engine.list.exists()
    assert _entries() == {}


@pytest.mark.asyncio
async def test_an_entry_the_session_already_has_keeps_its_due_time(engine, monkeypatch):
    """A caller that wrote one owns it: the sweep and ``leave_record_to_sweep`` read it back."""
    engine.start()
    released_sessions.schedule(_SID, backend=ACP_BACKEND_KAS, delay_secs=5.0)
    monkeypatch.setattr(kas_session_end_fabric, "_PAUSES", ())

    assert await engine.runtime.delete_session_record(_SID) is False

    assert _entries() == {_SID: _NOW + 5.0}


# -- who may not be deleted --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_session_another_program_has_open_waits_until_it_is_let_go(engine, clock, caplog):
    """The engine's own delete would remove it under its holder."""
    caplog.set_level(logging.INFO, logger=released_sessions.__name__)
    record = engine.start()
    engine.taken_then = True

    await engine.runtime.terminate_session(_SID)
    await async_wait_until(lambda: not kas_session_end_fabric._ENDING)
    engine.lets_go_after = 10**6  # the other program's lease stays
    clock["now"] += 300.0
    engine.lease(touched=clock["now"], token="2")
    await _sweep(engine)

    assert record.exists()
    assert engine.sent == [_CLOSE]
    assert list(_entries()) == [_SID]
    assert _said(caplog, released_sessions) == []  # every tick of a held record would say it
    engine.taken_then, engine.lets_go_after = False, 0
    await _sweep(engine)
    assert not record.exists()
    assert _entries() == {}
    assert len(_said(caplog, released_sessions)) == 1


@pytest.mark.asyncio
async def test_a_record_that_waits_lets_the_next_tick_try_the_rest(engine, clock, monkeypatch):
    """A sweep takes the longest due first, and a record can stay held for good."""
    monkeypatch.setattr(released_sessions, "_SWEEP_BATCH", 1)
    held, other = engine.start(), engine.start(_OTHER)
    (engine.home / "session-leases" / f"{_OTHER}.lease").unlink()
    for sid in (_SID, _OTHER):
        released_sessions.schedule(sid, backend=ACP_BACKEND_KAS, delay_secs=0.0)
        clock["now"] += 1.0

    await _sweep(engine)
    assert held.exists() and other.exists()
    await _sweep(engine)
    assert held.exists() and not other.exists()

    (engine.home / "session-leases" / f"{_SID}.lease").unlink()
    await _sweep(engine)
    assert not held.exists() and _entries() == {}
    assert engine.sent == []


@pytest.mark.parametrize(
    "left",
    [{"hostId": "this-host-before-it-was-renamed"}, {"pid": os.getpid()}, None],
    ids=["another-host-name", "a-pid-in-use-again", "unreadable"],
)
def test_a_lease_nobody_has_touched_for_an_hour_holds_nothing(
    tmp_path, monkeypatch, runtime_fabric_on, clock, left
):
    """An engine killed with its gateway leaves its leases; each live one is touched
    every half minute."""
    monkeypatch.setattr(kas_record_files, "kiro_home", lambda: tmp_path)
    path = tmp_path / "session-leases" / f"{_SID}.lease"
    path.parent.mkdir()
    data = {"pid": os.getpid(), "hostId": socket.gethostname()} | (left or {})
    path.write_text("{" if left is None else json.dumps(data))
    os.utime(path, (_NOW, _NOW))

    clock["now"] = _NOW + 3599.0
    assert kas_record_files._held(_SID) is True
    clock["now"] = _NOW + 3601.0
    assert kas_record_files._held(_SID) is False


@pytest.mark.asyncio
async def test_a_file_still_open_is_tried_again_and_never_sent_to_the_engine(
    engine, clock, monkeypatch
):
    """Windows refuses to delete an open file. The engine could not delete it either, and
    asking it would leave the list behind."""
    record = engine.start()
    other = engine.start(_OTHER)
    (engine.home / "session-leases" / f"{_OTHER}.lease").unlink()
    remove, refusals = kas_record_files.rmtree_force, [False, False]
    monkeypatch.setattr(
        kas_record_files,
        "rmtree_force",
        lambda *a, **k: refusals.pop() if refusals else remove(*a, **k),
    )

    await engine.runtime.terminate_session(_SID)
    await async_wait_until(lambda: not kas_session_end_fabric._ENDING)
    assert not record.exists()

    refusals.append(False)
    released_sessions.schedule(_OTHER, backend=ACP_BACKEND_KAS, delay_secs=0.0)
    await _sweep(engine)
    assert other.exists() and list(_entries()) == [_OTHER]
    await _sweep(engine)
    assert not other.exists() and _entries() == {}
    assert engine.sent == [_CLOSE]


# -- what stays the engine's to delete ---------------------------------------------


def _with_sub_agents(engine: _Engine, monkeypatch) -> None:
    """The chat began with the preview on; whether a sub-agent ever ran is not asked."""
    agents = [{"id": "kirocrew"}, {"id": kas_engine_subagents.KAS_HELPER_AGENT}]
    record = {"id": _SID, "_meta": {"kiro": {"customAgents": agents}}}
    (engine.folder / _SID / "session.json").write_text(json.dumps(record))


def _resumed_with_sub_agents(engine: _Engine, monkeypatch) -> None:
    """The preview was turned on since: the engine keeps only the agents of the start."""
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {kas_engine_subagents.KAS_SUBAGENTS_PREVIEW: True}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls, *_a, **_k: cfg))


def _refuse(path, *_args):
    raise PermissionError(13, "Permission denied", str(path))


def _with_an_unreadable_record(engine: _Engine, monkeypatch) -> None:
    monkeypatch.setattr(kas_session_end_fabric, "open_file_for_shared_read", _refuse)


def _in_an_unreadable_store(engine: _Engine, monkeypatch) -> None:
    monkeypatch.setattr(kas_record_files, "_locate", _refuse)


_THE_ENGINES = {
    "a list in the folder": lambda engine, _mp: engine.list_sessions(),
    "workflow runs in the folder": lambda engine, _mp: (engine.folder / "workflows").mkdir(),
    "sub-agents of the engine": _with_sub_agents,
    "sub-agents since it was resumed": _resumed_with_sub_agents,
    "an unreadable record": _with_an_unreadable_record,
    "an unreadable store": _in_an_unreadable_store,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", _THE_ENGINES, ids=lambda why: why.replace(" ", "-"))
async def test_a_record_crew_must_leave_alone_is_deleted_by_the_engine(engine, monkeypatch, why):
    """In one request, as main does, and with nothing of the chat left in the list."""
    engine.start()
    _THE_ENGINES[why](engine, monkeypatch)

    await engine.runtime.terminate_session(_SID)

    assert engine.sent == [_DELETE]
    assert engine.left_of() == []
    assert _entries() == {}
    assert _SID not in engine.runtime._unconfirmed_teardowns


@pytest.mark.asyncio
async def test_the_sweep_has_the_engine_delete_what_crew_must_leave_alone(engine, clock):
    """Of an engine that is gone, so the sweep's own runtime is asked."""
    engine.start()
    (engine.folder / "workflows").mkdir()
    (engine.home / "session-leases" / f"{_SID}.lease").unlink()
    released_sessions.schedule(_SID, backend=ACP_BACKEND_KAS, delay_secs=0.0)
    clock["now"] += 1.0

    await _sweep(engine)

    assert engine.sent == [_DELETE]
    assert engine.left_of() == []
    assert _entries() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("sid", [_SID, "a-local-id"])
async def test_a_session_whose_record_is_not_known_is_ended_by_the_engine(engine, sid):
    """Not in this store, or there under a name no engine gives one: only it can tell."""
    engine.start(_OTHER if sid == _SID else sid)

    await engine.runtime.terminate_session(sid)

    assert engine.sent == [_DELETE]
    assert _entries() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_deletes", [True, False])
async def test_a_record_refused_after_the_close_goes_to_the_engine(
    engine, clock, monkeypatch, engine_deletes
):
    """The look before the close could not see it: a bucket behind a link, say."""
    record = engine.start()
    monkeypatch.setattr(
        kas_record_files, "delete_unheld", lambda ids: dict.fromkeys(ids, kas_record_files.ENGINE)
    )
    if not engine_deletes:
        monkeypatch.setattr(engine.runtime, "delete_session_record", AsyncMock(return_value=False))

    await engine.runtime.terminate_session(_SID)

    assert engine.sent == [_CLOSE, _DELETE][: 1 + engine_deletes]
    assert record.exists() is not engine_deletes
    assert list(_entries()) == [_SID]  # the sweep asks again, or finds nothing and drops it


# -- where main's request still goes -----------------------------------------------


@pytest.mark.asyncio
async def test_an_engine_that_cannot_close_is_sent_the_delete(engine):
    engine.start()
    engine.runtime._agent_capabilities = {"sessionCapabilities": {"delete": {}}}

    await engine.runtime.terminate_session(_SID)

    assert engine.sent == [_DELETE]
    assert engine.left_of() == []
    assert _entries() == {}


@pytest.mark.asyncio
async def test_another_host_is_ended_with_its_own_verb(engine, tmp_path, monkeypatch):
    """Also one that could free a session and keep its record."""
    record = engine.start()
    runtime = AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend="")
    runtime._process = SimpleNamespace(returncode=None)  # type: ignore[assignment]
    monkeypatch.setattr(runtime, "can_release", lambda: True)
    send = AsyncMock(return_value={})
    monkeypatch.setattr(runtime, "_send_and_await", send)

    await runtime.terminate_session(_SID)
    await runtime.delete_session_record(_SID)

    assert [c.args[0] for c in send.await_args_list] == [METHOD_SESSION_TERMINATE] * 2
    assert record.exists()


@pytest.mark.asyncio
async def test_with_the_fabric_off_the_delete_is_sent_and_no_fabric_module_loaded(
    engine, monkeypatch
):
    engine.start()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.delitem(sys.modules, kas_session_end_fabric.__name__)
    monkeypatch.delattr("kiro_crew.kas_session_end_fabric")

    await engine.runtime.terminate_session(_SID)
    released_sessions.schedule(_OTHER, backend=ACP_BACKEND_KAS, delay_secs=0.0)
    await _sweep(engine)

    assert engine.sent == [_DELETE]
    assert engine.list.exists()
    assert kas_session_end_fabric.__name__ not in sys.modules
