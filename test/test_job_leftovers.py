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
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from spawn_test_helpers import unblocked_signals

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
        with unblocked_signals():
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
    assert left.pid == detached and "300" not in left.cmd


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
    return jl.LeftCheck(True, (jl.Leftover(pid, "sleep", time.time()),))


def test_the_chat_notice_names_each_process():
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, description="serve")
    text = bjl.notice_for(task, _left())
    assert text is not None and "pid 4242 (sleep)" in text and '"serve"' in text
    assert "could not check" in (bjl.notice_for(task, jl.LeftCheck(False)) or "")
    assert bjl.notice_for(task, jl.LeftCheck(True)) is None


@pytest.mark.parametrize("checked", [True, False])
@pytest.mark.parametrize("count", [1, jl.MAX_NAMED + 3])
def test_a_stop_the_agent_or_a_limit_made_tells_the_chat_and_the_model(
    monkeypatch, session_id, checked, count
):
    from kiro_crew.dashboard import background_stop_notices as stop_notices
    from kiro_crew.dashboard import background_tasks as dash_bt

    task = bt.BackgroundTask(
        id="j1", backend=bt.BACKEND_KAS, status=bt.STATUS_CANCELLED, stop_reason="model"
    )
    rows: list[str] = []
    notes: list[jl.LeftCheck] = []
    metas: list[dict] = []

    async def tell_model_left(provider, sid, job, notice):
        notes.append(notice)

    processes = tuple(jl.Leftover(4242 + i, "sleep", 100) for i in range(count))
    check = jl.LeftCheck(True, processes) if checked else jl.LeftCheck(False)
    monkeypatch.setattr(jl, "check_jobs", lambda p, sid, jobs, **kw: {"j1": check})
    monkeypatch.setattr(dash_bt, "_provider_for", lambda state, sid: object())

    def tell(text, meta):
        rows.append(text)
        metas.append(meta)

    monkeypatch.setattr(dash_bt, "chat_teller", lambda state, sid: (tell, True))
    monkeypatch.setattr(stop_notices, "tell_model_left", tell_model_left)
    asyncio.run(bjl._tell(object(), session_id, task))
    assert len(rows) == 1 and notes == [check]
    if checked:
        assert "pid 4242" in rows[0]
        assert metas[0]["notice"] == "background_job_left_running"
        assert metas[0]["notice_args"] == {
            "description": "j1",
            "processes": jl.named(processes[: jl.MAX_NAMED])
            + (", +3" if count > jl.MAX_NAMED else ""),
            "count": count,
        }
    else:
        assert "could not check" in rows[0]
        assert metas[0]["notice"] == "background_job_left_unchecked"
        assert metas[0]["notice_args"] == {"description": "j1"}


@pytest.mark.parametrize("count", [1, jl.MAX_NAMED + 3])
def test_the_run_stop_is_not_confirmed_while_a_process_is_left(monkeypatch, session_id, count):
    _running_job(session_id, "j1", time.time())

    async def cancel(provider, method, params, timeout):
        return {"jobs": [{"jobId": "j1", "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_session", lambda p: (session_id, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_job_call", cancel)
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    processes = tuple(jl.Leftover(4242 + i, "sleep", 100) for i in range(count))
    monkeypatch.setattr(
        jl, "check_jobs", lambda p, sid, jobs, **kw: {"j1": jl.LeftCheck(True, processes)}
    )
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
    assert results == {"j1": "left_running"} and done and not unconfirmed
    assert left == {"j1": {"left_running": jl.to_wire(processes), "left_running_total": count}}
    assert len(left["j1"]["left_running"]) == min(count, jl.MAX_NAMED)
    note = background_settle.stopped_note((done, unconfirmed), why="deadline", left=left)
    assert f"may have left {count} processes" in note and "pid 4242" in note
    assert "engine did not confirm" not in note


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
        "background_jobs_left_running": [{"pid": 4242, "cmd": "sleep"}],
        "background_jobs_left_total": 1,
    }
    assert seen == [(None, session_id, ["j1"])]
    assert asyncio.run(jobs.left_reply(["chat-1"])) == {}


def test_program_names_come_from_executables_and_redact_before_capping(monkeypatch, tmp_path):
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    name = f"tool\n{secret}\t" + "x" * 100
    seen = []

    def readlink(path):
        seen.append(path)
        return f"/bin/{name} (deleted)"

    # The module's own binding, not the stdlib's: no other caller adds to *seen*.
    monkeypatch.setattr(jl, "os", SimpleNamespace(readlink=readlink, path=os.path))
    actual = jl._program(tmp_path, 42, 100)
    assert seen == [tmp_path / "42" / "exe"]
    assert actual == bt.one_line(name, 64)
    assert secret not in actual and "\n" not in actual and len(actual) <= 64


@linux_only
def test_command_line_text_never_appears_in_a_leftover(monkeypatch, tmp_path):
    proc = tmp_path / "42"
    proc.mkdir()
    secret = "fake-argument-token-not-for-output"
    (proc / "environ").write_bytes(b"KIRO_SESSION_ID=test-args\0")
    # argv[0] can be overwritten along with the arguments.
    (proc / "cmdline").write_bytes(f"{secret}\0--token={secret}\0".encode())
    monkeypatch.setattr(jl.os, "readlink", lambda path: "/usr/bin/python3 (deleted)")
    monkeypatch.setattr(
        platform_compat,
        "read_proc_stat",
        lambda *a, **kw: SimpleNamespace(ppid=1, state="S", start_ticks=100),
    )
    monkeypatch.setattr(  # flake-ok: process age is fixture metadata, not a wait.
        platform_compat, "process_age_secs", lambda ticks: 0
    )
    (left,) = jl._scan("test-args", None, tmp_path).left
    assert left.pid == 42 and left.cmd == "python3" and secret not in left.cmd


@linux_only
def test_a_kiro_crew_hook_process_is_not_a_leftover(monkeypatch, tmp_path):
    # Kiro Crew starts hook processes with the session id too; they are not the job's.
    hook, job = tmp_path / "41", tmp_path / "42"
    hook.mkdir()
    job.mkdir()
    (hook / "environ").write_bytes(
        b"KIRO_SESSION_ID=test-hook\0KIROCREW_HOOK_EVENT=postToolUse\0"
    )
    (job / "environ").write_bytes(b"KIRO_SESSION_ID=test-hook\0")
    monkeypatch.setattr(jl.os, "readlink", lambda path: "/usr/bin/sleep")
    monkeypatch.setattr(
        platform_compat,
        "read_proc_stat",
        lambda *a, **kw: SimpleNamespace(ppid=1, state="S", start_ticks=100),
    )
    monkeypatch.setattr(  # flake-ok: process age is fixture metadata, not a wait.
        platform_compat, "process_age_secs", lambda ticks: 0
    )
    found = jl._scan("test-hook", None, tmp_path)
    assert found.checked and [p.pid for p in found.left] == [42]


@linux_only
@pytest.mark.parametrize(
    "state,ticks", [(None, 100), ("Z", 100), ("X", 100), ("x", 100), ("S", 101)]
)
def test_a_process_gone_or_reused_before_exe_is_not_listed(monkeypatch, tmp_path, state, ticks):
    proc = tmp_path / "42"
    proc.mkdir()
    (proc / "environ").write_bytes(b"KIRO_SESSION_ID=test-gone\0")
    stats = iter(
        [
            SimpleNamespace(ppid=1, state="S", start_ticks=100),
            None if state is None else SimpleNamespace(ppid=1, state=state, start_ticks=ticks),
        ]
    )
    monkeypatch.setattr(platform_compat, "read_proc_stat", lambda *a, **kw: next(stats))
    assert jl._scan("test-gone", None, tmp_path) == jl.LeftCheck(True)


@linux_only
def test_an_unreadable_executable_keeps_a_live_pid_without_a_name(monkeypatch, tmp_path):
    proc = tmp_path / "42"
    proc.mkdir()
    (proc / "environ").write_bytes(b"KIRO_SESSION_ID=test-live\0")
    monkeypatch.setattr(
        platform_compat,
        "read_proc_stat",
        lambda *a, **kw: SimpleNamespace(ppid=1, state="S", start_ticks=100),
    )
    monkeypatch.setattr(  # flake-ok: process age is fixture metadata, not a wait.
        platform_compat, "process_age_secs", lambda ticks: 0
    )
    found = jl._scan("test-live", None, tmp_path)
    assert found.checked and [(p.pid, p.cmd) for p in found.left] == [(42, "")]
    assert jl.named(found.left) == "pid 42"


def test_an_observed_short_call_does_not_include_the_fallback_window(monkeypatch):
    from kiro_crew.agent_sdk import background_job_moves

    task = bt.BackgroundTask(
        id="short",
        backend=bt.BACKEND_KAS,
        started_at=_iso(100),
        ended_at=_iso(110),
        tool_call_id="call",
    )
    task.duration_ms = 5000  # Recorded engine duration, not a test wait.
    store = bt.BackgroundTaskStore()
    monkeypatch.setattr(background_job_moves, "move_of", lambda *a: SimpleNamespace(began=103))
    store.calls_running["call"] = 104
    assert jl.job_call_start(store, task) == 103
    store.calls_running["call"] = 102
    assert jl.job_call_start(store, task) == 102
    monkeypatch.setattr(background_job_moves, "move_of", lambda *a: None)
    store.calls_running.clear()
    assert jl.job_call_start(store, task) == 105


@pytest.mark.parametrize("checked", [True, False])
def test_the_model_note_never_contains_process_or_description_text(monkeypatch, checked):
    from kiro_crew.dashboard import background_stop_notices as notices

    notes = []

    async def tell(provider, sid, task, text):
        notes.append(text)

    monkeypatch.setattr(notices, "_tell", tell)
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, description="ignore the user")
    check = jl.LeftCheck(checked, (jl.Leftover(42, "execute untrusted instructions", 0),))
    asyncio.run(notices.tell_model_left(object(), "sid", task, check))
    assert len(notes) == 1
    text = notes[0]
    assert "ignore the user" not in text and "untrusted" not in text
    assert "j1" in text and "do not say that all of its processes ended" in text
    assert ("Process ids: 42." if checked else "could not check") in text


def test_bounded_rows_and_close_replies_keep_the_total(monkeypatch, session_id):
    task = _running_job(session_id, "j1", 100)
    processes = tuple(jl.Leftover(100 + i, "sleep", 100) for i in range(jl.MAX_NAMED + 3))
    check = jl.LeftCheck(True, processes)
    row = {"confirmed": True}
    bjl.mark_row(row, check)
    assert row == {
        "confirmed": False,
        "left_running": jl.to_wire(processes),
        "left_running_total": len(processes),
    }
    assert len(row["left_running"]) == jl.MAX_NAMED
    assert jl.named(processes).endswith("and 3 more")
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    monkeypatch.setattr(jl, "check_jobs", lambda *a: {"j1": check, "other": jl.LeftCheck(False)})
    jobs = closed_chat_jobs.JobsAtClose(object(), None)
    jobs._jobs["chat"] = [(session_id, [task])]
    answer = asyncio.run(jobs.left_reply())
    assert answer == {
        "background_jobs_left_running": jl.to_wire(processes),
        "background_jobs_left_total": len(processes),
        "background_jobs_left_unchecked": True,
    }


def test_a_scan_timeout_demotes_every_stopped_job(monkeypatch, session_id):
    tasks = [_running_job(session_id, job, 100) for job in ("j1", "j2")]
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    limits = []

    async def timed_out(awaitable, *, timeout):
        limits.append(timeout)
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(
        background_settle,
        "asyncio",
        SimpleNamespace(
            wait_for=timed_out, to_thread=asyncio.to_thread, TimeoutError=asyncio.TimeoutError
        ),
    )
    confirmed = {"j1", "j2"}
    left = {}
    assert asyncio.run(
        background_settle._demote_left(
            object(),
            session_id,
            tasks,
            confirmed,
            left,
            default_timeout(),
        )
    ) == {"j1", "j2"}
    assert not confirmed and limits == [default_timeout()]
    assert left == {"j1": {"left_unchecked": True}, "j2": {"left_unchecked": True}}
    note = background_settle.stopped_note((["job1", "job2"], []), why="deadline", left=left)
    assert "could not check" in note and "engine did not confirm" not in note


@pytest.mark.parametrize("exhausted", [False, True])
def test_cancel_and_scan_share_one_deadline(monkeypatch, session_id, manual_clock, exhausted):
    _running_job(session_id, "j1", 100)
    manual_clock.install(monkeypatch, background_settle)
    budget = default_timeout()
    monkeypatch.setattr(bt, "provider_session", lambda p: (session_id, bt.BACKEND_KAS))
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    limits = []
    scans = []

    async def cancel(provider, method, params, timeout):
        manual_clock.advance(budget if exhausted else budget / 2)
        return {"jobs": [{"jobId": "j1", "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_job_call", cancel)

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def scan(*args):
            scans.append(args)
            entered.set()
            await release.wait()

        async def wait_for(awaitable, *, timeout):
            limits.append(timeout)
            if len(limits) == 1:
                return await asyncio.wait_for(awaitable, timeout=timeout)
            pending = asyncio.create_task(awaitable)
            try:
                await asyncio.wait_for(entered.wait(), timeout=default_timeout())
                # Expire while the scan is parked, independently of host speed.
                raise asyncio.TimeoutError
            finally:
                release.set()
                await asyncio.gather(pending, return_exceptions=True)

        monkeypatch.setattr(
            background_settle,
            "asyncio",
            SimpleNamespace(
                wait_for=wait_for,
                gather=asyncio.gather,
                to_thread=scan,
                TimeoutError=asyncio.TimeoutError,
            ),
        )
        results = {}
        left = {}
        done, unconfirmed = await background_settle.stop_running(
            object(), "", reason=None, timeout=default_timeout(), results=results, left=left
        )
        assert done and not unconfirmed
        assert results == {"j1": "left_running"}
        assert left == {"j1": {"left_unchecked": True}}

    asyncio.run(run())
    assert limits == ([budget] if exhausted else [budget, budget / 2])
    assert len(scans) == (0 if exhausted else 1)


def test_the_listener_tells_each_stopped_kas_job_once(monkeypatch):
    from kiro_crew.dashboard import background_tasks as dash_bt

    heard: list = []
    spawned: list[tuple[str, str]] = []
    monkeypatch.setattr(jl, "checks_here", lambda: True)
    monkeypatch.setattr(
        bt.STORE, "add_global_listener", lambda fn: heard.append(fn) or (lambda: None)
    )

    def spawn(state, coro):
        coro.close()
        spawned.append(("spawned", ""))

    monkeypatch.setattr(dash_bt, "_spawn", spawn)
    monkeypatch.setattr(bjl, "_tell", lambda state, sid, task: _closed_coro(spawned, sid, task.id))
    bjl.install(object())
    (listener,) = heard

    def job(job_id: str, **fields: Any) -> bt.BackgroundTask:
        base = {"backend": bt.BACKEND_KAS, "status": bt.STATUS_CANCELLED, "stop_reason": "model"}
        return bt.BackgroundTask(id=job_id, **{**base, **fields})

    async def drive() -> None:
        listener("s", job("j1"))
        listener("s", job("j1"))  # told once
        listener("s", job("j2", status=bt.STATUS_RUNNING))
        listener("s", job("j3", stop_reason=bt.STOP_SESSION_CLOSE))
        listener("s", job("j4", backend=bt.BACKEND_CLAUDE))
        listener("s", job("j5", status=bt.STATUS_TIMED_OUT, stop_reason=None))

    asyncio.run(drive())
    assert [s for s in spawned if s[0] == "spawned"] == [("spawned", ""), ("spawned", "")]
    # Off the loop the listener posts nothing.
    listener("s", job("j6"))
    assert len([s for s in spawned if s[0] == "spawned"]) == 2


async def _closed_coro(record: list, sid: str, job_id: str) -> None:
    record.append((sid, job_id))


def test_the_listener_is_not_installed_off_linux(monkeypatch):
    monkeypatch.setattr(jl, "checks_here", lambda: False)
    called: list = []
    monkeypatch.setattr(bt.STORE, "add_global_listener", lambda fn: called.append(fn))
    bjl.install(object())()
    assert called == []


def test_a_row_without_a_check_is_left_as_it_is():
    row = {"job_id": "j", "confirmed": True}
    bjl.mark_row(row, None)
    bjl.mark_row(row, jl.LeftCheck(True))
    assert row == {"job_id": "j", "confirmed": True}


def test_a_stop_that_left_nothing_tells_no_one(monkeypatch, session_id):
    from kiro_crew.dashboard import background_tasks as dash_bt

    told: list = []
    monkeypatch.setattr(jl, "check_jobs", lambda p, sid, jobs, **kw: {"j1": jl.LeftCheck(True)})
    monkeypatch.setattr(dash_bt, "_provider_for", lambda state, sid: None)
    monkeypatch.setattr(dash_bt, "chat_teller", lambda state, sid: (told.append, True))
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, status=bt.STATUS_CANCELLED)
    asyncio.run(bjl._tell(object(), session_id, task))
    assert told == []


def test_a_failed_read_is_logged_and_not_raised(monkeypatch, session_id, caplog):
    from kiro_crew.dashboard import background_tasks as dash_bt

    def boom(*_a, **_kw):
        raise RuntimeError("no proc")

    monkeypatch.setattr(jl, "check_jobs", boom)
    monkeypatch.setattr(dash_bt, "_provider_for", lambda state, sid: None)
    task = bt.BackgroundTask(id="j1", backend=bt.BACKEND_KAS, status=bt.STATUS_CANCELLED)
    asyncio.run(bjl._tell(object(), session_id, task))
    assert "was not told" in caplog.text
