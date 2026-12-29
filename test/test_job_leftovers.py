"""What a stopped KAS background job left running in a session of its own.

KAS stops a job by signalling its command's process group, so a process the command
detached with ``setsid`` outlives the stop while KAS answers ``confirmed: true``. These
tests start real commands the way KAS does (a shell leading a session of its own, with
``KIRO_SESSION_ID`` in its environment), stop them the way KAS does (SIGTERM to the
group, then wait until the group is empty) and read what is left. The test process
stands in for the engine: a process still under it is in the engine's tree.
"""

from __future__ import annotations

import asyncio
import os
import select
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Iterator

import pytest

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import job_leftovers as jl
from kiro_crew.dashboard import background_job_leftovers as bjl
from kiro_crew.dashboard import closed_chat_jobs
from kiro_crew.testing.wait import default_timeout, wait_until

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc (Linux only)")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _alive(pid: int) -> bool:
    stat = platform_compat.read_proc_stat(pid)
    return stat is not None and stat.state not in ("Z", "X", "x")


def _session(pid: int) -> int | None:
    stat = platform_compat.read_proc_stat(pid)
    return None if stat is None else stat.session


def _wait_until(done: Any, what: str) -> None:
    wait_until(done, describe=lambda: what)


class _Commands:
    """Commands started as KAS starts a job's, and every process they printed, reaped."""

    def __init__(self) -> None:
        self.leaders: list[subprocess.Popen[bytes]] = []
        self.printed: list[int] = []

    def start(self, script: str, session_id: str, *, detaches: bool = True) -> list[int]:
        """Run *script* in ``sh`` leading a session of its own; the pid it printed.

        With *detaches*, returns once that pid has left the command's session, so the
        group stop that follows cannot reach it before its ``setsid`` ran.
        """
        prints = 1
        env = {**os.environ, jl.SESSION_ENV: session_id}
        proc = subprocess.Popen(
            ["/bin/sh", "-c", script],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.leaders.append(proc)
        assert proc.stdout is not None
        pids: list[int] = []
        buf = b""
        deadline = time.monotonic() + default_timeout()
        while len(pids) < prints:
            left = deadline - time.monotonic()
            assert left > 0, "the command did not print its pids"
            ready, _, _ = select.select([proc.stdout], [], [], left)
            if ready:
                chunk = os.read(proc.stdout.fileno(), 4096)
                assert chunk, "the command ended before it printed its pids"
                buf += chunk
                *lines, buf = buf.split(b"\n")
                pids.extend(int(line) for line in lines if line.strip())
        self.printed.extend(pids)
        if detaches:
            for pid in pids:
                _wait_until(lambda pid=pid: _session(pid) not in (None, proc.pid), "setsid")
        return pids

    def stop(self, proc: subprocess.Popen[bytes]) -> None:
        """Stop *proc*'s group as KAS does, and wait until the group is empty."""
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=default_timeout())
        _wait_until(lambda: not platform_compat.linux_pgroup_members(proc.pid), "the group")

    def reap(self) -> None:
        for proc in self.leaders:
            if proc.poll() is None:
                self.stop(proc)
            if proc.stdout is not None:
                proc.stdout.close()
        for pid in self.printed:
            for kill in (os.killpg, os.kill):
                try:
                    kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        for pid in self.printed:
            _wait_until(lambda pid=pid: not _alive(pid), f"pid {pid} to end")


@pytest.fixture
def commands() -> Iterator[_Commands]:
    started = _Commands()
    try:
        yield started
    finally:
        started.reap()


@pytest.fixture
def session_id() -> Iterator[str]:
    sid = f"sess-test-{uuid.uuid4().hex}"
    try:
        yield sid
    finally:
        bt.STORE.forget(sid)


def _left_pids(session_id: str, since: float) -> set[int]:
    found = jl.find_left(session_id, since, os.getpid())
    assert found is not None and found.checked
    return {p.pid for p in found.left}


_SETSID = "setsid sleep 300 </dev/null >/dev/null 2>&1 & echo $!; exec sleep 300 >/dev/null"
_NOHUP = "nohup sleep 300 </dev/null >/dev/null 2>&1 & echo $!; exec sleep 300 >/dev/null"
_DOUBLE_FORK = (
    "( setsid sh -c 'sleep 300 </dev/null >/dev/null 2>&1 & echo $!' & ); "
    "exec sleep 300 >/dev/null"
)


@linux_only
def test_a_setsid_child_outlives_the_group_stop_and_is_listed(commands, session_id):
    t0 = time.time()
    (detached,) = commands.start(_SETSID, session_id)
    # While the command runs, its detached child is in the engine's tree: not left.
    assert detached not in _left_pids(session_id, t0)
    commands.stop(commands.leaders[0])
    assert _alive(detached), "a setsid child survives a group stop (the bug)"
    found = jl.find_left(session_id, t0, os.getpid())
    assert found is not None and found.checked
    (left,) = [p for p in found.left if p.pid == detached]
    assert "sleep 300" in left.cmd


@linux_only
def test_a_nohup_child_ends_with_the_group_and_is_not_listed(commands, session_id):
    t0 = time.time()
    (child,) = commands.start(_NOHUP, session_id, detaches=False)
    commands.stop(commands.leaders[0])
    assert not _alive(child)
    assert child not in _left_pids(session_id, t0)


@linux_only
def test_a_double_forked_child_is_listed(commands, session_id):
    t0 = time.time()
    (orphan,) = commands.start(_DOUBLE_FORK, session_id)
    commands.stop(commands.leaders[0])
    assert _alive(orphan)
    assert orphan in _left_pids(session_id, t0)


@linux_only
def test_another_chats_process_is_not_listed(commands, session_id):
    t0 = time.time()
    (theirs,) = commands.start(_SETSID, f"sess-other-{uuid.uuid4().hex}")
    commands.stop(commands.leaders[0])
    assert _alive(theirs)
    assert theirs not in _left_pids(session_id, t0)


@linux_only
def test_an_earlier_jobs_process_is_not_listed(commands, session_id):
    (earlier,) = commands.start(_SETSID, session_id)
    commands.stop(commands.leaders[0])
    assert _alive(earlier)
    # The job being stopped began after that process started.
    assert earlier not in _left_pids(session_id, time.time() + 30)


def test_an_unknown_start_is_not_a_check(session_id):
    found = jl.find_left(session_id, None, os.getpid())
    assert found is None if not jl.checks_here() else found == jl.LeftCheck(False)


def test_off_linux_nothing_is_read(monkeypatch, session_id):
    monkeypatch.setattr(jl, "checks_here", lambda: False)
    assert jl.find_left(session_id, time.time(), None) is None
    rows = [{"job_id": "j1", "was_running": True, "confirmed": True}]
    assert asyncio.run(bjl.mark_cancel_rows(object(), rows)) == [
        {"job_id": "j1", "was_running": True, "confirmed": True}
    ]


def test_the_call_start_is_the_earliest_known(session_id):
    now = time.time()
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, started_at=_iso(now))
    assert jl.job_call_start(bt.STORE, task) == pytest.approx(now - jl.KAS_AUTO_MOVE_SECS)
    task.ended_at, task.duration_ms = _iso(now + 10), 600_000
    assert jl.job_call_start(bt.STORE, task) == pytest.approx(now + 10 - 600)
    assert jl.job_call_start(bt.STORE, bt.BackgroundTask(id="j2", backend="kas")) is None


def _running_job(session_id: str, job_id: str, started: float) -> bt.BackgroundTask:
    task = bt.STORE.upsert(
        session_id,
        bt.BACKEND_KAS,
        job_id,
        status=bt.STATUS_RUNNING,
        description="setsid sleep 3000 & sleep 3000",
        started_at=_iso(started),
    )
    assert task is not None
    return task


def _provider_for(monkeypatch: pytest.MonkeyPatch, session_id: str) -> object:
    provider = object()
    monkeypatch.setattr(bt, "provider_session", lambda p: (session_id, bt.BACKEND_KAS))
    monkeypatch.setattr(jl, "engine_pid", lambda p: os.getpid())
    return provider


@linux_only
def test_the_stop_answer_is_not_confirmed_while_a_setsid_child_runs(
    monkeypatch, commands, session_id
):
    provider = _provider_for(monkeypatch, session_id)
    _running_job(session_id, "j1", time.time())
    (detached,) = commands.start(_SETSID, session_id)
    commands.stop(commands.leaders[0])
    rows = [{"job_id": "j1", "was_running": True, "confirmed": True}]
    (row,) = asyncio.run(bjl.mark_cancel_rows(provider, rows))
    assert row["confirmed"] is False
    assert detached in {p["pid"] for p in row["left_running"]}


@linux_only
def test_the_stop_answer_stays_confirmed_when_nothing_is_left(monkeypatch, commands, session_id):
    provider = _provider_for(monkeypatch, session_id)
    _running_job(session_id, "j1", time.time())
    commands.start(_NOHUP, session_id, detaches=False)
    commands.stop(commands.leaders[0])
    rows = [{"job_id": "j1", "was_running": True, "confirmed": True}]
    assert asyncio.run(bjl.mark_cancel_rows(provider, rows)) == [
        {"job_id": "j1", "was_running": True, "confirmed": True}
    ]


@linux_only
def test_a_check_that_cannot_run_claims_no_confirmed_stop(monkeypatch, session_id):
    provider = _provider_for(monkeypatch, session_id)
    # No record of the job: no start to read.
    rows = [{"job_id": "gone", "was_running": True, "confirmed": True}]
    (row,) = asyncio.run(bjl.mark_cancel_rows(provider, rows))
    assert row == {
        "job_id": "gone",
        "was_running": True,
        "confirmed": False,
        "left_unchecked": True,
    }


def _left(pid: int = 4242) -> jl.LeftCheck:
    return jl.LeftCheck(True, (jl.Leftover(pid, "sleep 3000", time.time()),))


def test_the_chat_notice_names_each_process():
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, description="serve")
    text = bjl.notice_for(task, _left())
    assert text is not None and "pid 4242 (sleep 3000)" in text and '"serve"' in text
    assert "could not check" in (bjl.notice_for(task, jl.LeftCheck(False)) or "")
    assert bjl.notice_for(task, jl.LeftCheck(True)) is None


def test_a_stop_the_agent_or_a_limit_made_tells_the_chat_and_the_model(monkeypatch, session_id):
    from kiro_crew.dashboard import background_stop_notices as stop_notices
    from kiro_crew.dashboard import background_tasks as dash_bt

    task = bt.BackgroundTask(
        id="j1", backend=bt.BACKEND_KAS, status=bt.STATUS_CANCELLED, stop_reason="model"
    )
    rows: list[str] = []
    notes: list[str] = []

    async def tell_model_left(provider, sid, job, notice):
        notes.append(notice)

    monkeypatch.setattr(jl, "check_jobs", lambda p, sid, jobs, **kw: {"j1": _left()})
    monkeypatch.setattr(dash_bt, "_provider_for", lambda state, sid: object())
    monkeypatch.setattr(dash_bt, "chat_teller", lambda state, sid: (rows.append, True))
    monkeypatch.setattr(stop_notices, "tell_model_left", tell_model_left)
    asyncio.run(bjl._tell(object(), session_id, task))
    assert len(rows) == 1 and "pid 4242" in rows[0]
    assert notes == rows


def test_the_run_stop_is_not_confirmed_while_a_process_is_left(monkeypatch, session_id):
    _running_job(session_id, "j1", time.time())

    async def cancel(provider, method, params, timeout):
        return {"jobs": [{"jobId": "j1", "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_session", lambda p: (session_id, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_job_call", cancel)
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    monkeypatch.setattr(jl, "check_jobs", lambda p, sid, jobs, **kw: {"j1": _left()})
    results: dict[str, str] = {}
    left: dict[str, dict[str, Any]] = {}
    done, unconfirmed = asyncio.run(
        background_settle.stop_running(
            object(),
            "",
            reason=None,
            timeout=default_timeout(),
            only="j1",
            results=results,
            left=left,
        )
    )
    assert results == {"j1": "left_running"} and done == [] and unconfirmed
    assert left == {"j1": {"left_running": [{"pid": 4242, "cmd": "sleep 3000"}]}}


def test_the_close_answer_lists_what_its_jobs_left(monkeypatch, session_id):
    task = _running_job(session_id, "j1", time.time())
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    seen: list[tuple[Any, str, list[str]]] = []

    def check_jobs(provider, sid, jobs, **kw):
        seen.append((provider, sid, [j.id for j in jobs]))
        return {"j1": _left()}

    monkeypatch.setattr(jl, "check_jobs", check_jobs)
    jobs = closed_chat_jobs.JobsAtClose(object(), None)
    jobs._jobs["chat-1"] = [(session_id, [task])]
    assert asyncio.run(jobs.left_reply()) == {
        "background_jobs_left_running": [{"pid": 4242, "cmd": "sleep 3000"}]
    }
    assert seen == [(None, session_id, ["j1"])]
    assert asyncio.run(jobs.left_reply(["chat-1"])) == {}
