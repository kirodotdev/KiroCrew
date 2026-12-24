"""A shared engine that answers nothing any more is ended, and its chats go on elsewhere.

An engine frozen with SIGSTOP never exits: a chat whose ``session/close`` it left
unanswered went back to it for good, and it outlived every Stop. The engine here is a real
child process behind a real ``AcpRuntime`` and the fabric's real lease table; only the
module's waits are made short. The other half is what must NOT end an engine: work, one
chat's unanswered request, and a pause of the gateway itself.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from typing import Any, AsyncIterator

import pytest
import pytest_asyncio

from kiro_crew import platform_compat, runtime_ownership, runtime_recovery_fabric
from kiro_crew.acp import engine_stuck_fabric as stuck
from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeDead
from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close
from kiro_crew.acp.types import METHOD_CANCEL, METHOD_PROMPT, METHOD_SESSION_CLOSE
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.dashboard.chat_utils import _CONN_RECOVER_MSG
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="stops with SIGSTOP")

#: Answers every request but a prompt and ``mute``; ``spin`` and ``block`` hold its one
#: thread, using CPU and using none.
_ENGINE = """
import json, sys, time
for line in sys.stdin:
    m = json.loads(line)
    if m["method"] == "spin":
        while True: pass
    if m["method"] == "block":
        time.sleep(600)
    if m["method"] == "half":
        sys.stdout.write('{"jsonrpc": "2.0", '); sys.stdout.flush()
        continue
    if "id" in m and m["method"] not in ("session/prompt", "mute"):
        r = {"jsonrpc": "2.0", "id": m["id"]}
        r["error" if m["method"].startswith("_") else "result"] = (
            {"code": -32603, "message": "no such method"} if m["method"].startswith("_") else {})
        print(json.dumps(r), flush=True)
"""
_A, _B = "dashboard:chat-a", "dashboard:chat-b"


@pytest.fixture(autouse=True)
def quick(_floor_monkeypatch, runtime_fabric_on):
    for name, secs in {
        "_POLL_SECS": 0.05,
        "QUIET_SECS": 0.1,
        "PROMPT_QUIET_SECS": 0.3,
        "FLAT_SECS": 0.6,
        "SILENT_SECS": 1.5,
    }.items():
        _floor_monkeypatch.setattr(stuck, name, secs)


@pytest.fixture
def lease_table(monkeypatch):
    fresh = FabricRuntimeOwnership()
    monkeypatch.setattr(stuck, "table", lambda: fresh)
    monkeypatch.setattr(runtime_ownership, "table", lambda: fresh)
    monkeypatch.setattr("kiro_crew.acp.session_provider_shared.table", lambda: fresh)
    return fresh


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[Any]:
    made: list[tuple[AcpRuntime, Any]] = []

    async def start(backend: str = ACP_BACKEND_KAS, prelude: str = "") -> AcpRuntime:
        options: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            prelude + _ENGINE,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            **options,
        )
        rt = AcpRuntime(work_dir=".", acp_backend=backend)
        rt._process, rt._pid, rt._initialized = child, child.pid, True
        rt._start_time = platform_compat.get_process_start_id(child.pid)
        rt._KILL_TERM_TIMEOUT = 0.2  # type: ignore[misc]
        rt._reader_task = asyncio.ensure_future(rt._reader_loop())
        for sid in ("sid-a", "sid-b"):
            rt._session_queues[sid] = asyncio.Queue()
        made.append((rt, child))
        await finished(rt._send_and_await("hello", {}), "the engine starts")
        return rt

    yield start
    for rt, child in made:
        if child.returncode is None:
            child.kill()  # lands on a stopped process too
            await finished(child.wait(), "the engine ends")
        rt._reader_task.cancel()
        watch = stuck._watches.get(rt)
        for task in (watch.task, watch.probe) if watch else ():
            if task is not None:
                task.cancel()


async def _both_chats(table: FabricRuntimeOwnership, rt: AcpRuntime) -> dict[str, Any]:
    async def spawn() -> AcpRuntime:
        return rt

    return {k: await table.acquire("k", k, spawn, cap=4) for k in (_A, _B)}


async def _prompt(rt: AcpRuntime, sid: str) -> None:
    await rt.send_request(METHOD_PROMPT, {"sessionId": sid})


async def _dead(rt: AcpRuntime) -> None:
    await async_wait_until(lambda: not rt.is_alive(), describe=lambda: "declared dead")


async def _outlives_the_verdicts(rt: AcpRuntime) -> None:
    """As many looks as every verdict together would take, all of them survived."""
    loop = asyncio.get_running_loop()
    end = loop.time() + 2 * stuck.SILENT_SECS
    await async_wait_until(lambda: loop.time() > end or not rt.is_alive())
    assert rt.is_alive()


@posix_only
@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO], ids=["kas", "kiro"])
async def test_a_stop_a_frozen_engine_leaves_unanswered_moves_every_chat(
    engine, lease_table, backend
):
    rt = await engine(backend)
    child = rt._process
    leases = await _both_chats(lease_table, rt)
    os.kill(child.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-a")
    await _prompt(rt, "sid-b")
    await rt.send_notification(METHOD_CANCEL, {"sessionId": "sid-a"})
    closing = asyncio.ensure_future(
        rt._send_and_await(
            METHOD_SESSION_CLOSE, {"sessionId": "sid-a"}, timeout=FALLBACK_TIMEOUT_SECS
        )
    )
    # The rule under test: an unconfirmed close sends the chat back to this engine.
    rt._unconfirmed_teardowns.add("sid-a")
    close_after_unconfirmed_close(rt, _A, "sid-a")
    await lease_table.release(leases[_A].lease)
    assert lease_table.goes_back("k", _A, 4)

    with pytest.raises(AcpRuntimeDead):
        await finished(closing, "the pending close is failed, not waited out")
    for sid in ("sid-a", "sid-b"):  # what a killed engine puts there too
        assert await finished(rt._session_queues[sid].get(), "the chat hears of it") is None

    exited_first: list[bool] = []

    async def spawn_new() -> Any:
        exited_first.append(child.returncode is not None)
        return await engine(backend)

    placed = [
        await finished(lease_table.acquire("k", key, spawn_new, cap=4), "the chat's next start")
        for key in (_A, _B)
    ]
    assert exited_first == [True], "a second engine ran beside one that may hold the session"
    assert placed[0].runtime is placed[1].runtime is not rt


@posix_only
@pytest.mark.asyncio
async def test_a_frozen_engine_is_found_with_nobody_pressing_stop(engine, lease_table):
    rt = await engine()
    child = rt._process
    await _both_chats(lease_table, rt)
    os.kill(child.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-b")
    await _dead(rt)
    await finished(child.wait(), "ended with no next start asking for it")


@posix_only
@pytest.mark.asyncio
async def test_an_engine_frozen_in_the_middle_of_a_frame_is_found(engine, lease_table):
    """The start of the frame stays unread for good: it is no sign of life twice."""
    rt = await engine()
    await _both_chats(lease_table, rt)
    await rt.send_notification("half", {})
    await async_wait_until(rt._reader_has_buffered_input)
    os.kill(rt.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-b")
    await _dead(rt)


@posix_only
@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", [True, False], ids=["persistent", "incognito"])
async def test_the_retried_turn_of_every_chat_can_be_told(engine, lease_table, recorded):
    """A death keeps none of a session's words for a chat that records nothing; why this
    engine was ended is Crew's own word, and that chat's commands were cut too."""
    rt = await engine()
    rt.recording_allowed = recorded
    os.kill(rt.pid, signal.SIGSTOP)
    await _prompt(rt, "sid-a")
    await _dead(rt)
    assert "stopped partway" in runtime_recovery_fabric.recovery_text(rt, _CONN_RECOVER_MSG)


@pytest.mark.asyncio
@pytest.mark.parametrize("held,why", [("block", "no CPU used"), ("spin", "no answer for")])
async def test_an_engine_whose_thread_is_held_is_ended_later(
    engine, lease_table, held, why, monkeypatch
):
    if held == "block" and sys.platform == "darwin":
        pytest.skip("no reading of a tree's CPU: the longer wait alone")
    if held == "block":
        monkeypatch.setattr(stuck, "SILENT_SECS", FALLBACK_TIMEOUT_SECS)
    rt = await engine()
    await _both_chats(lease_table, rt)
    await rt.send_notification(held, {})
    asyncio.ensure_future(
        rt._send_and_await("mute", {}, timeout=FALLBACK_TIMEOUT_SECS)
    ).add_done_callback(lambda f: f.cancelled() or f.exception())
    await _dead(rt)
    assert why in (rt.death_summary() or "")


@pytest.mark.asyncio
async def test_a_busy_engine_is_not_ended_while_it_works(engine, lease_table, monkeypatch):
    """Silent and at full CPU, past every wait but the longest."""
    monkeypatch.setattr(stuck, "SILENT_SECS", FALLBACK_TIMEOUT_SECS)
    rt = await engine()
    await _both_chats(lease_table, rt)
    await rt.send_notification("spin", {})
    await _prompt(rt, "sid-a")
    await rt.send_notification(METHOD_CANCEL, {"sessionId": "sid-a"})
    watch = stuck._watches[rt]
    await async_wait_until(lambda: watch.unanswered > 4 * stuck.FLAT_SECS or not rt.is_alive())
    assert rt.is_alive() and lease_table.keys_of_pid(rt.pid) == {_A, _B}


@pytest.mark.asyncio
async def test_one_chats_unanswered_cancel_and_request_never_end_the_engine(engine, lease_table):
    rt = await engine()
    await _both_chats(lease_table, rt)
    await _prompt(rt, "sid-a")
    await rt.send_notification(METHOD_CANCEL, {"sessionId": "sid-a"})
    asyncio.ensure_future(
        rt._send_and_await("mute", {}, timeout=FALLBACK_TIMEOUT_SECS)
    ).add_done_callback(lambda f: f.cancelled() or f.exception())
    await _outlives_the_verdicts(rt)
    assert stuck._watches[rt].answers_probes


@pytest.mark.asyncio
async def test_a_host_never_measured_to_answer_probes_is_judged_by_its_process_alone(
    engine, lease_table
):
    rt = await engine(ACP_BACKEND_KIRO)
    await rt.send_notification("block", {})
    await _prompt(rt, "sid-a")
    await rt.send_notification(METHOD_CANCEL, {"sessionId": "sid-a"})
    await _outlives_the_verdicts(rt)
    assert stuck._watches[rt].probe is None


@pytest.mark.asyncio
async def test_a_thinking_model_on_an_engine_that_never_answered_a_probe_is_left_alone(
    engine, lease_table
):
    rt = await engine()
    await rt.send_notification("block", {})
    await _prompt(rt, "sid-a")
    await _outlives_the_verdicts(rt)


@pytest.mark.asyncio
async def test_a_pause_of_the_gateway_counts_as_two_looks(engine, lease_table, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(stuck.platform_compat, "awake_now", lambda: clock[0])
    rt = await engine()
    await rt.send_notification("block", {})
    await _prompt(rt, "sid-a")
    watch = stuck._watches[rt]
    await async_wait_until(lambda: watch.last_read > 0)
    clock[0] += 3600.0
    await async_wait_until(lambda: watch.quiet > 0)
    assert watch.quiet <= 2 * stuck._POLL_SECS


@pytest.mark.asyncio
async def test_the_watch_ends_with_the_last_answer(engine, lease_table):
    rt = await engine()
    await finished(rt._send_and_await("hello", {}), "an answer")
    await finished(stuck._watches[rt].task, "nothing owed, nothing watched")


@pytest.mark.asyncio
async def test_switched_off_nothing_is_watched(engine, lease_table, monkeypatch):
    rt = await engine()
    await finished(stuck._watches[rt].task, "the start's own watch")
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    monkeypatch.setattr(stuck, "_watches", {})
    await _prompt(rt, "sid-a")
    await rt.send_notification(METHOD_CANCEL, {"sessionId": "sid-a"})
    assert stuck._watches == {}
