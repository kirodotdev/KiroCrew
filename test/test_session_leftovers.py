"""Leftover processes: a runtime's session members its process tree does not reach.

A job a timed-out shell command left running is reparented to init and keeps the
runtime's session id. These tests pin how the session members are read (Linux
``/proc`` fixture, macOS ``getsid`` filter), how leftovers are told apart from the
live tree, and what the RSS tick does with them: end them after a recycle once the
runtime is gone, and during a turn report them once, ending them only when
``session.watchdog_end_leftovers_mid_turn`` is on.
"""

from __future__ import annotations

import asyncio
import os
import select
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import spawn_test_helpers

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew import platform_compat_proctable as proctable
from kiro_crew import session_cleanup_leftovers as leftovers_mod
from kiro_crew import session_pid
from kiro_crew.session_pid_rss import Leftover, SessionLeftovers
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


def _write_stat(root, pid: int, ppid: int, pgrp: int, sid: int, state: str = "S") -> None:
    (root / str(pid)).mkdir()
    (root / str(pid) / "stat").write_text(f"{pid} (p) {state} {ppid} {pgrp} {sid} 0\n")


class TestSessionMembers:
    def test_linux_lists_running_members_of_one_session(self, tmp_path) -> None:
        _write_stat(tmp_path, 100, 1, 100, 100)
        _write_stat(tmp_path, 300, 1, 100, 100)  # leftover, same group
        _write_stat(tmp_path, 301, 1, 301, 100)  # leftover under set -m
        _write_stat(tmp_path, 302, 1, 302, 100, state="Z")  # finished
        _write_stat(tmp_path, 400, 1, 400, 400)  # another session
        members = proctable.linux_session_members(100, proc_root=tmp_path)
        assert members is not None
        assert sorted(members) == [100, 300, 301]

    def test_one_pass_reads_the_members_and_the_parent_map(self, tmp_path) -> None:
        _write_stat(tmp_path, 100, 1, 100, 100)
        _write_stat(tmp_path, 200, 100, 100, 100)  # in the tree
        _write_stat(tmp_path, 210, 200, 210, 210)  # in the tree, its own session
        _write_stat(tmp_path, 300, 1, 100, 100)  # leftover
        _write_stat(tmp_path, 302, 100, 100, 100, state="Z")  # finished
        _write_stat(tmp_path, 400, 1, 400, 400)  # another session
        snapshot = proctable.linux_session_snapshot(100, proc_root=tmp_path)
        assert snapshot is not None
        members, children = snapshot
        assert members == proctable.linux_session_members(100, proc_root=tmp_path)
        assert {k: sorted(v) for k, v in children.items()} == {
            k: sorted(v) for k, v in (proctable.proc_child_map(proc_root=tmp_path) or {}).items()
        }
        assert sorted(children[100]) == [200, 302] and children[200] == [210]

    def test_an_unlistable_table_is_unknown_not_empty(self, tmp_path) -> None:
        assert proctable.linux_session_snapshot(100, proc_root=tmp_path / "missing") is None

    def test_a_file_longer_than_one_read_comes_back_whole(self, tmp_path) -> None:
        body = b"x" * (3 * proctable._PROC_READ_CHUNK + 17)
        (tmp_path / "stat").write_bytes(body)
        assert proctable._read_proc_file(str(tmp_path / "stat")) == body
        (tmp_path / "exact").write_bytes(body[: proctable._PROC_READ_CHUNK])
        assert (
            proctable._read_proc_file(str(tmp_path / "exact")) == body[: proctable._PROC_READ_CHUNK]
        )

    def test_macos_filters_every_process_by_getsid(self, monkeypatch) -> None:
        rows = [
            proctable.DarwinKinfoProc(pid=100, zombie=False, start_id="1.0"),
            proctable.DarwinKinfoProc(pid=300, zombie=False, start_id="2.0"),
            proctable.DarwinKinfoProc(pid=302, zombie=True, start_id="3.0"),
            proctable.DarwinKinfoProc(pid=400, zombie=False, start_id="4.0"),
        ]
        sids = {100: 100, 300: 100, 302: 100, 400: 400}
        monkeypatch.setattr(platform_compat, "IS_MACOS", True)
        monkeypatch.setattr(proctable, "_darwin_kinfo_members", lambda selector, arg: rows)
        monkeypatch.setattr(proctable.os, "getsid", lambda pid: sids[pid], raising=False)
        assert proctable.darwin_session_pids(100) == [100, 300]

    def test_macos_footprint_counts_session_members_off_the_child_lists(self, monkeypatch) -> None:
        mib = 1024 * 1024
        footprint = {100: 10 * mib, 200: 20 * mib, 300: 300 * mib, 310: 5 * mib}
        children = {100: [200], 300: [310]}
        monkeypatch.setattr(platform_compat, "IS_MACOS", True)
        # Through the facade: platform_compat_metrics binds this name too.
        monkeypatch.setattr(platform_compat, "_darwin_process_phys_footprint_bytes", footprint.get)
        monkeypatch.setattr(platform_compat, "darwin_child_pids", lambda p: children.get(p, []))
        monkeypatch.setattr(proctable, "darwin_session_pids", lambda sid: [100, 200, 300])
        assert proctable.darwin_footprint_tree_mb(100) == 335.0


class TestFindSessionLeftovers:
    @pytest.fixture
    def linux(self, monkeypatch):
        pc = session_pid.platform_compat
        monkeypatch.setattr(pc, "IS_LINUX", True)
        monkeypatch.setattr(pc, "IS_MACOS", False)
        monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"s{pid}")
        monkeypatch.setattr(
            pc,
            "linux_session_snapshot",
            lambda sid: ({100: 1, 200: 1, 300: 1, 301: 1}, {100: [200]}),
        )
        monkeypatch.setattr(
            pc, "linux_process_name", lambda pid: "py\x1b[31m](x)" if pid == 300 else "sleep"
        )
        monkeypatch.setattr(session_pid, "_read_rss_pages", lambda pid, proc_root=None: 0)
        return pc

    def test_members_outside_the_live_tree_are_the_leftovers(self, linux) -> None:
        found = session_pid.find_session_leftovers(100)
        assert found is not None
        assert found.root_start == "s100"
        assert [item.pid for item in found.items] == [300, 301]
        # A name the process chose for itself reaches a log and a chat notice only
        # as plain letters, digits and ._+-.
        assert found.items[0].name == "py31mx"

    def test_a_root_that_changed_identity_reads_nothing(self, linux, monkeypatch) -> None:
        starts = iter(["s100", "other"])
        monkeypatch.setattr(
            linux, "get_process_start_id", lambda pid: next(starts) if pid == 100 else f"s{pid}"
        )
        assert session_pid.find_session_leftovers(100) is None

    def test_the_gateway_itself_is_never_a_root(self, linux) -> None:
        import os

        assert session_pid.find_session_leftovers(os.getpid()) is None

    def test_leftovers_are_confirmed_by_a_second_pass(self, linux, monkeypatch) -> None:
        reads: list[int] = []
        # 301 left the session before the second reading, so it is not ended.
        answers = iter(
            [
                ({100: 1, 200: 1, 300: 1, 301: 1}, {100: [200]}),
                ({100: 1, 200: 1, 300: 1}, {100: [200]}),
            ]
        )
        monkeypatch.setattr(
            linux, "linux_session_snapshot", lambda sid: reads.append(sid) or next(answers)
        )
        found = session_pid.find_session_leftovers(100)
        assert found is not None and [item.pid for item in found.items] == [300]
        assert reads == [100, 100]

    def test_a_session_with_nothing_outside_its_tree_is_read_once(self, linux, monkeypatch) -> None:
        reads: list[int] = []
        monkeypatch.setattr(
            linux,
            "linux_session_snapshot",
            lambda sid: reads.append(sid) or ({100: 1, 200: 1}, {100: [200]}),
        )
        assert session_pid.find_session_leftovers(100) == SessionLeftovers("s100", [])
        assert reads == [100]

    def test_nothing_outside_and_a_changed_root_reads_nothing(self, linux, monkeypatch) -> None:
        starts = iter(["s100", "other"])
        monkeypatch.setattr(
            linux, "get_process_start_id", lambda pid: next(starts) if pid == 100 else f"s{pid}"
        )
        monkeypatch.setattr(linux, "linux_session_snapshot", lambda sid: ({100: 1}, {}))
        assert session_pid.find_session_leftovers(100) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads the Linux process table")
@pytest.mark.xdist_group(name="session_leftovers_real_children")
def test_a_real_session_with_nothing_outside_its_tree_lists_proc_once(monkeypatch) -> None:
    """A runtime kill reads its root's session before its SIGTERM.

    Every file of a pass over ``/proc`` waits to retake the GIL on a gateway whose
    other threads keep it busy, so a pass takes seconds there. The usual root has
    nothing outside its tree, and its session and tree come from one pass.

    Only this thread's listings are counted, through the compatibility layer's ``os``
    name and never the stdlib module: another thread of the worker may list ``/proc``
    at the same time.
    """
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        listings: list[str] = []
        reader = threading.get_ident()
        real_os = os

        class _CountingOs:
            def listdir(self, path: str | os.PathLike[str] = ".") -> list[str]:
                if threading.get_ident() == reader and os.fspath(path) == "/proc":
                    listings.append("/proc")
                return real_os.listdir(path)

            def __getattr__(self, name: str) -> object:
                return getattr(real_os, name)

        monkeypatch.setattr(platform_compat, "os", _CountingOs())
        found = session_pid.find_session_leftovers(child.pid)
        passes = len(listings)
        assert found is not None and found.items == []
        assert passes == 1, f"{passes} passes over /proc for one session read"
    finally:
        assert child.stdin is not None
        child.stdin.close()
        child.wait(timeout=FALLBACK_TIMEOUT_SECS)


class TestEndSessionLeftovers:
    _FOUND = SessionLeftovers("s100", [Leftover(300, "s300", 900, "python3")])

    def test_nothing_is_signalled_while_the_root_still_runs(self, monkeypatch) -> None:
        pc = session_pid.platform_compat
        terminate = MagicMock(return_value=1)
        monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "s100")
        monkeypatch.setattr(pc, "terminate_pids_pinned", terminate)
        ended = session_pid.end_session_leftovers(100, self._FOUND, only_if_root_gone=True)
        assert ended == 0
        terminate.assert_not_called()

    def test_a_gone_root_ends_the_members_still_in_its_session(self, monkeypatch) -> None:
        pc = session_pid.platform_compat
        terminate = MagicMock(return_value=1)
        monkeypatch.setattr(pc, "IS_LINUX", True)
        monkeypatch.setattr(pc, "get_process_start_id", lambda pid: None)
        monkeypatch.setattr(pc, "linux_session_members", lambda sid: {300: 1})
        monkeypatch.setattr(pc, "terminate_pids_pinned", terminate)
        ended = session_pid.end_session_leftovers(100, self._FOUND, only_if_root_gone=True)
        assert ended == 1
        terminate.assert_called_once_with([(300, "s300")], protected_pids=(100,))


def _manager(*, end_mid_turn: object = False):
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    cfg.session.watchdog_rss_max_mb = 1000
    cfg.session.watchdog_end_leftovers_mid_turn = end_mid_turn
    manager = SessionManager(cfg=cfg, provider_factory=None)
    manager.get_pid = MagicMock(return_value=4242)
    return manager


def _stub(*, busy: bool):
    sess = MagicMock()
    sess.semaphore.locked.return_value = busy
    # Its turn ended long before the RSS tick reads it (``RSS_SETTLE_SECS``).
    sess.last_used = float("-inf")
    sess.provider.client._start_time = _FOUND.root_start
    return sess


_FOUND = SessionLeftovers("s4242", [Leftover(5000, "s5000", 1800, "python3")])


async def _tick(manager, end=None, *, linux: bool = True, pidfd: bool = True) -> MagicMock:
    end = end or MagicMock(return_value=1)
    with (
        patch("kiro_crew.session._build_child_map", return_value={}),
        patch("kiro_crew.session._rss_mb_from_tree", return_value=2048),
        patch.object(session_pid.platform_compat, "IS_WINDOWS", False),
        patch.object(session_pid.platform_compat, "IS_LINUX", linux),
        patch.object(
            session_pid.platform_compat, "get_process_start_id", return_value=_FOUND.root_start
        ),
        patch.object(_process_group_supervisor, "can_reap", return_value=pidfd),
        patch("kiro_crew.session_pid.find_session_leftovers", return_value=_FOUND),
        patch("kiro_crew.session_pid.end_session_leftovers", end),
    ):
        await manager._rss_threshold_check()
    return end


@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
class TestRssTickLeftovers:
    @pytest.mark.asyncio
    async def test_a_recycle_ends_the_leftovers_once_the_runtime_is_gone(self) -> None:
        manager = _manager()
        manager._sessions["dashboard:x"] = _stub(busy=False)
        manager.reset = AsyncMock(return_value=True)
        end = await _tick(manager)
        end.assert_called_once_with(4242, _FOUND, only_if_root_gone=True)

    @pytest.mark.asyncio
    async def test_a_turn_is_reported_once_and_nothing_is_ended_by_default(self) -> None:
        manager = _manager()
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        notices: list[tuple[str, str]] = []
        manager.on_leftover_memory = lambda key, text: notices.append((key, text))
        end = await _tick(manager)
        end = await _tick(manager, end)
        manager.reset.assert_not_awaited()
        end.assert_not_called()
        assert [key for key, _ in notices] == ["dashboard:x"]
        assert "pid 5000 python3 (1800 MB)" in notices[0][1]
        assert "session.watchdog_end_leftovers_mid_turn" in notices[0][1]

    @pytest.mark.asyncio
    async def test_the_next_turn_gets_its_own_notice(self) -> None:
        """A turn's release rearms the notice, even when the next turn starts before
        any tick sees the session idle."""
        manager = _manager()
        sess = _stub(busy=True)
        sess.semaphore = asyncio.Semaphore(0)
        manager._sessions["dashboard:x"] = sess
        manager.reset = AsyncMock(return_value=True)
        notices: list[str] = []
        manager.on_leftover_memory = lambda key, text: notices.append(key)
        await _tick(manager)
        manager.release("dashboard:x")
        await sess.semaphore.acquire()  # the next turn
        await _tick(manager)
        assert notices == ["dashboard:x", "dashboard:x"]

    @pytest.mark.asyncio
    async def test_the_opt_in_ends_them_mid_turn(self) -> None:
        manager = _manager(end_mid_turn=True)
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        end = await _tick(manager)
        manager.reset.assert_not_awaited()
        end.assert_called_once_with(4242, _FOUND, only_if_root_gone=False)

    @pytest.mark.asyncio
    async def test_turning_the_opt_in_on_mid_turn_ends_already_reported_ones(self) -> None:
        manager = _manager()
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        end = await _tick(manager)
        end.assert_not_called()
        manager._cfg.session.watchdog_end_leftovers_mid_turn = True
        end = await _tick(manager, end)
        end.assert_called_once_with(4242, _FOUND, only_if_root_gone=False)

    @pytest.mark.asyncio
    async def test_a_host_that_cannot_end_them_promises_nothing(self) -> None:
        manager = _manager(end_mid_turn=True)
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        notices: list[str] = []
        manager.on_leftover_memory = lambda key, text: notices.append(text)
        end = await _tick(manager, linux=False)
        end.assert_not_called()
        assert "cannot end them safely on this host" in notices[0]
        assert "watchdog_end_leftovers_mid_turn" not in notices[0]

    @pytest.mark.asyncio
    async def test_a_linux_host_refusing_pidfd_open_promises_nothing(self) -> None:
        """A kernel before 5.3 or a seccomp filter leaves the pinned terminator nothing
        to signal with, so the notice must not promise a recycle or the opt-in ends them."""
        manager = _manager(end_mid_turn=True)
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        notices: list[str] = []
        manager.on_leftover_memory = lambda key, text: notices.append(text)
        end = await _tick(manager, linux=True, pidfd=False)
        end.assert_not_called()
        assert "cannot end them safely on this host" in notices[0]
        assert "watchdog_end_leftovers_mid_turn" not in notices[0]

    @pytest.mark.asyncio
    async def test_windows_reports_the_job_members_and_promises_only_the_recycle(self) -> None:
        """On Windows the session is the runtime's Job object: the tick reads its
        leftovers, logs them once and posts one notice, which promises only the recycle
        after the turn, because ending the runtime ends its job and nothing ends one
        mid-turn there, opt-in or not."""
        manager = _manager(end_mid_turn=True)
        manager._sessions["dashboard:x"] = _stub(busy=True)
        manager.reset = AsyncMock(return_value=True)
        notices: list[str] = []
        manager.on_leftover_memory = lambda key, text: notices.append(text)
        end = MagicMock(return_value=1)
        for _ in range(2):
            with (
                patch.object(session_pid.platform_compat, "IS_WINDOWS", True),
                patch.object(session_pid.platform_compat, "IS_LINUX", False),
                patch.object(
                    session_pid.platform_compat,
                    "get_process_start_id",
                    return_value=_FOUND.root_start,
                ),
                patch("kiro_crew.session.get_session_rss_mb", return_value=2048),
                patch("kiro_crew.session_pid.find_session_leftovers", return_value=_FOUND),
                patch("kiro_crew.session_pid.end_session_leftovers", end),
            ):
                await manager._rss_threshold_check()
        manager.reset.assert_not_awaited()
        end.assert_not_called()
        assert notices == [
            "Processes that this session's commands left running hold 1800 MB, and the "
            "session is over its memory limit of 1000 MB: pid 5000 python3 (1800 MB). They "
            "are outside the agent's process tree, so they keep running after the command "
            "that started them ended. The watchdog does not recycle a session during a "
            "turn; it ends them with the session when it recycles it after this turn."
        ]

    @pytest.mark.asyncio
    async def test_a_windows_host_reads_the_leftovers(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            cleanup = SimpleNamespace(
                _deps=SimpleNamespace(
                    is_windows=lambda: True,
                    get_maintenance_executor=lambda: pool,
                    logger=MagicMock(),
                )
            )
            with patch("kiro_crew.session_pid.find_session_leftovers", return_value=_FOUND):
                found = await leftovers_mod.snapshot(
                    cleanup, 4242, _stub(busy=True), asyncio.get_running_loop()
                )
        assert found is _FOUND

    def test_only_a_real_true_turns_the_opt_in_on(self) -> None:
        on = SimpleNamespace(session=SimpleNamespace(watchdog_end_leftovers_mid_turn=True))
        stray = SimpleNamespace(session=SimpleNamespace(watchdog_end_leftovers_mid_turn="yes"))
        assert leftovers_mod.end_mid_turn_enabled(on) is True
        assert leftovers_mod.end_mid_turn_enabled(stray) is False
        assert leftovers_mod.end_mid_turn_enabled(SimpleNamespace()) is False


#: A job a shell left behind: a process group of its own, still in the root's session.
_LEFT_JOB = (
    "import os, sys, time\n"
    "os.setpgid(0, 0)\n"
    "sys.stdout.write('ready\\n')\n"
    "sys.stdout.flush()\n"
    "time.sleep(300)\n"
)

#: The shell: starts the job, reports its pid once it is in its own group, and exits,
#: so the job is reparented away from the root's tree.
_JOB_LAUNCHER = (
    "import subprocess, sys\n"
    "job = subprocess.Popen([sys.executable, '-c', {job!r}], stdout=subprocess.PIPE)\n"
    "if job.stdout.readline():\n"
    "    print(job.pid, flush=True)\n"
)

#: The runtime root: runs the shell to its end, reports the job's pid, then waits;
#: with *ignore_term* it ignores SIGTERM, so only the SIGKILL round ends it.
_RUNTIME_ROOT = (
    "import signal, subprocess, sys, time\n"
    "out = subprocess.run([sys.executable, '-c', {launcher!r}], stdout=subprocess.PIPE).stdout\n"
    "if {ignore_term!r}:\n"
    "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print(out.decode().strip(), flush=True)\n"
    "time.sleep(300)\n"
)


def _still_running(pid: int, start: str | None) -> bool:
    """Whether *pid* is still the process *start* names and is not a zombie."""
    if start is None or platform_compat.get_process_start_id(pid) != start:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            state = stat.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _killed_whole_session(sid: int) -> bool:
    """SIGKILL every running member of the test's own session *sid*; True once none is left.

    Every process the test started, reported or not, is in that session, and a member
    forked after one pass is killed by the next. Each signal is pinned to the start time
    read with the listing, so a member that exits meanwhile never lends its pid to one.
    """
    members = platform_compat.linux_session_members(sid) or {}
    for pid, started in members.items():
        platform_compat.signal_pid_pinned(pid, str(started or ""), signal.SIGKILL)
    return not members


def _can_signal_pinned() -> bool:
    """Whether a pidfd can be opened AND signalled through here: a seccomp filter can
    allow the first and refuse the second, and the teardown below needs both."""
    if not sys.platform.startswith("linux") or not _process_group_supervisor.can_reap():
        return False
    fd = _process_group_supervisor._pidfd_open(os.getpid())
    try:
        _process_group_supervisor._pidfd_send_signal(fd, 0)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


_needs_pinned_signals = pytest.mark.skipif(
    not _can_signal_pinned(),
    reason="the pinned terminator needs Linux and a kernel that signals through a pidfd",
)


def _end_test_runtime(root, job: int, job_start: str | None) -> None:
    """Scan only our unreaped root; after reaping, end only the captured job."""
    if root.returncode is None:
        # Not reaped yet, so its number still names this test's own session.
        try:
            wait_until(
                lambda: _killed_whole_session(root.pid),
                describe=lambda: f"processes of the test's session {root.pid} kept running",
            )
        finally:
            root.kill()
            root.wait(timeout=FALLBACK_TIMEOUT_SECS)
    elif job_start is not None:
        platform_compat.terminate_pids_pinned([(job, job_start)], grace_secs=0.0)


@_needs_pinned_signals
@pytest.mark.xdist_group(name="session_leftovers_real_children")
@pytest.mark.parametrize("ignore_term", [False, True])
def test_the_sync_provider_kill_ends_a_job_left_in_the_runtimes_session(
    monkeypatch, tmp_path, ignore_term
) -> None:
    """The forced teardown ends what the root's shell left in its session, as the async ones do.

    The job left the root's group and was reparented, so neither the group signal nor
    the descendant sweep reaches it; only the session leftovers read before the kill do.
    A root that ignores SIGTERM is ended by the SIGKILL round, and its leftovers too.
    """
    monkeypatch.setattr("kiro_crew.session_pid._PROVIDER_TERM_GRACE_SECONDS", 0.5)
    source = _RUNTIME_ROOT.format(
        launcher=_JOB_LAUNCHER.format(job=_LEFT_JOB), ignore_term=ignore_term
    )
    root = subprocess.Popen(
        [sys.executable, "-c", source],
        start_new_session=True,
        stdout=subprocess.PIPE,
        cwd=tmp_path,
    )
    job, job_start = 0, None
    try:
        assert root.stdout is not None
        readable, _, _ = select.select([root.stdout], [], [], 30)
        assert readable, "the runtime root did not report its job within 30 s"
        reported = root.stdout.readline().strip()
        assert reported, "the runtime root never reported its job"
        job = int(reported)
        job_start = platform_compat.get_process_start_id(job)
        assert os.getsid(job) == root.pid and os.getpgid(job) == job
        client = SimpleNamespace(
            _pid=root.pid,
            _child_pids={},
            _start_time=platform_compat.get_process_start_id(root.pid),
        )
        session_pid._sync_kill_provider(SimpleNamespace(_client=client))

        root.wait(timeout=10)
        wait_until(
            lambda: not _still_running(job, job_start),
            describe=lambda: f"the job {job} left in the runtime's session kept running",
        )
    finally:
        _end_test_runtime(root, job, job_start)


@_needs_pinned_signals
@pytest.mark.usefixtures("rss_runtimes_read_under_ceiling")
@pytest.mark.xdist_group(name="session_leftovers_real_children")
def test_a_recycle_ends_a_real_runtime_only_when_the_session_spawned_it(
    monkeypatch, tmp_path
) -> None:
    """The tick, ``reset`` and the leftover end run for real against a real session.

    With the recorded start identity, the runtime and the job its shell left both end.
    With another one, as after the host reused the number, both keep running.
    """
    source = _RUNTIME_ROOT.format(launcher=_JOB_LAUNCHER.format(job=_LEFT_JOB), ignore_term=False)
    root = subprocess.Popen(
        [sys.executable, "-c", source],
        start_new_session=True,
        stdout=subprocess.PIPE,
        cwd=tmp_path,
    )
    job, job_start = 0, None
    try:
        assert root.stdout is not None
        readable, _, _ = select.select([root.stdout], [], [], FALLBACK_TIMEOUT_SECS)
        assert readable, "the runtime root did not report its job"
        job = int(root.stdout.readline())
        root_start = platform_compat.get_process_start_id(root.pid)
        job_start = platform_compat.get_process_start_id(job)
        assert root_start and job_start

        async def shutdown() -> None:
            root.kill()
            root.wait(timeout=FALLBACK_TIMEOUT_SECS)

        for own in (False, True):
            sess = _stub(busy=False)
            sess.provider.client._pid = root.pid
            sess.provider.client._start_time = root_start if own else f"{root_start}0"
            sess.provider.client._child_pids = {}
            sess.provider._client = sess.provider.client
            # A stranger's process is no child of the client, so its shutdown reaches nothing.
            sess.provider.shutdown = shutdown if own else AsyncMock()
            sess.provider.background_launch = lambda: None
            manager = _manager()
            manager.get_pid = MagicMock(return_value=root.pid)
            manager._sessions["dashboard:x"] = sess
            monkeypatch.setattr("kiro_crew.session._rss_mb_from_tree", lambda pid, children: 2048)
            asyncio.run(manager._rss_threshold_check())

            assert ("dashboard:x" in manager._sessions) is not own
            if own:
                assert root.returncode is not None
                assert not _still_running(root.pid, root_start)
                wait_until(
                    lambda: not _still_running(job, job_start),
                    describe=lambda: f"the job {job} left in the runtime's session kept running",
                )
            else:
                assert _still_running(root.pid, root_start)
                assert _still_running(job, job_start)
    finally:
        _end_test_runtime(root, job, job_start)


def test_the_sync_provider_kill_reads_no_leftovers_off_a_root_of_another_identity(
    monkeypatch,
) -> None:
    """A reading that names another process than the recorded root is not acted on."""
    from kiro_crew import session_pid_provider_kill as provider_kill

    pc = session_pid.platform_compat
    monkeypatch.setattr(pc, "IS_LINUX", True)
    monkeypatch.setattr(session_pid, "find_session_leftovers", lambda pid: _FOUND)
    assert provider_kill._read_provider_leftovers(4242, "other") is None
    assert provider_kill._read_provider_leftovers(4242, "s4242") is _FOUND
    assert provider_kill._read_provider_leftovers(4242, None) is _FOUND
    monkeypatch.setattr(pc, "IS_LINUX", False)
    assert provider_kill._read_provider_leftovers(4242, "s4242") is None


@pytest.mark.parametrize(
    "root_start, exited, signalled",
    [("s4242", False, False), ("s4242", True, True), (None, True, True)],
)
def test_the_sync_provider_kill_ends_leftovers_only_once_the_root_is_gone(
    monkeypatch, root_start, exited, signalled
) -> None:
    """A running root keeps its leftovers; an exited one, zombie or reaped, does not."""
    from kiro_crew import session_pid_provider_kill as provider_kill

    pc = session_pid.platform_compat
    terminate = MagicMock(return_value=1)
    monkeypatch.setattr(session_pid, "_PROVIDER_TERM_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(session_pid, "_pid_exited_but_unreaped", lambda pid: exited)
    monkeypatch.setattr(pc, "IS_LINUX", True)
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: root_start)
    monkeypatch.setattr(pc, "linux_session_members", lambda sid: {5000: 1})
    monkeypatch.setattr(pc, "terminate_pids_pinned", terminate)
    provider_kill._end_provider_leftovers(4242, _FOUND)
    if signalled:
        terminate.assert_called_once_with([(5000, "s5000")], protected_pids=(4242,))
    else:
        terminate.assert_not_called()


def test_a_failed_leftover_read_or_end_never_fails_the_teardown(monkeypatch) -> None:
    from kiro_crew import session_pid_provider_kill as provider_kill

    def _boom(*args, **kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(session_pid.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(session_pid, "_pid_exited_but_unreaped", lambda pid: True)
    monkeypatch.setattr(session_pid, "find_session_leftovers", _boom)
    monkeypatch.setattr(session_pid, "end_session_leftovers", _boom)
    assert provider_kill._read_provider_leftovers(4242, "s4242") is None
    provider_kill._end_provider_leftovers(4242, _FOUND)
    provider_kill._end_provider_leftovers(4242, None)


@pytest.mark.parametrize(
    ("there", "zombie", "threads", "start", "runs"),
    [
        pytest.param(True, False, 1, "s1", True, id="still-there"),
        pytest.param(True, None, None, None, True, id="identity-unreadable"),
        pytest.param(True, False, 1, "other", False, id="number-reused"),
        pytest.param(True, True, 1, "s1", False, id="waiting-to-be-reaped"),
        pytest.param(True, True, 2, "s1", True, id="only-its-main-thread-ended"),
        pytest.param(True, True, None, "s1", True, id="thread-count-unreadable"),
        pytest.param(False, None, None, None, False, id="gone"),
    ],
)
def test_a_leftover_is_checked_again_by_identity(
    monkeypatch, there, zombie, threads, start, runs
) -> None:
    compat = session_pid.platform_compat
    liveness = compat.PID_ALIVE if there else compat.PID_DEAD
    monkeypatch.setattr(compat, "pid_liveness", lambda pid: liveness)
    monkeypatch.setattr(compat, "pid_is_zombie", lambda pid: zombie)
    monkeypatch.setattr(compat, "process_thread_count", lambda pid: threads)
    monkeypatch.setattr(compat, "get_process_start_id", lambda pid: start)
    found = SessionLeftovers("s100", [Leftover(300, "s1", 1, "job")])
    assert session_pid.running_leftovers(found, signalled=False) == ((300,) if runs else ())


def test_the_setting_ships_off() -> None:
    from kiro_crew.config.sections import SessionConfig

    assert SessionConfig().watchdog_end_leftovers_mid_turn is False


def _refuse_pidfd_open(pid: int) -> int:
    raise OSError(38, "pidfd_open refused")  # ENOSYS, as a pre-5.3 kernel answers


# One plain `sleep` child serves both cases; where `sleep` is a script the helper falls
# back to an interpreter, and the group keeps those starts on one worker.
@pytest.mark.xdist_group(name="session_leftovers_real_children")
def test_the_leftover_gate_says_yes_only_where_the_pinned_terminator_ends_a_process(
    tmp_path,
) -> None:
    """``can_end_leftovers`` decides what the notice promises, and
    ``terminate_pids_pinned`` is what keeps the promise: on every host, a real process
    handed to the terminator ends exactly when the gate says leftovers can be ended,
    with ``pidfd_open`` refused first (the child must survive) and then as the host has it."""
    proc = subprocess.Popen(spawn_test_helpers.plain_sleeper_argv(60), cwd=tmp_path)
    try:
        start = platform_compat.get_process_start_id(proc.pid)
        assert start
        with pytest.MonkeyPatch.context() as refused:
            refused.setattr(_process_group_supervisor, "_pidfd_open", _refuse_pidfd_open)
            ended = platform_compat.terminate_pids_pinned([(proc.pid, start)], grace_secs=0.0)
            assert leftovers_mod.can_end_leftovers() is (ended == 1)
        ended = platform_compat.terminate_pids_pinned([(proc.pid, start)], grace_secs=0.0)
        assert leftovers_mod.can_end_leftovers() is (ended == 1)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
