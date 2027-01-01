"""Restarting a channel server stops the server's whole tree, not only one pid."""

from __future__ import annotations

import asyncio
import contextlib
import threading

import pytest

from kiro_crew.channel_host import host
from kiro_crew.channel_host.settings import BotSpec, ServerSpec
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _spec() -> ServerSpec:
    return ServerSpec(
        "demo",
        ("python", "-c", "pass"),
        {},
        "acct",
        (BotSpec("momo", "dashboard:chat-1-a", ()),),
    )


class _Child:
    def __init__(self) -> None:
        self.returncode = None
        self.pid = UNALLOCATABLE_PID

    def terminate(self) -> None:
        raise AssertionError("a restart must reap the server tree, not terminate one pid")


def test_add_bot_schedules_a_tree_reap_for_the_running_server(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        calls: list[object] = []

        async def reap(proc):
            calls.append(proc)
            proc.returncode = -15

        monkeypatch.setattr(server, "_reap", reap)
        server.add_bot(BotSpec("scout", "dashboard:chat-9-a", ()))
        for _ in range(10):
            if calls:
                break
            await asyncio.sleep(0)
        assert calls == [child]

    asyncio.run(scenario())


def test_remove_bot_awaits_the_running_server_tree_reap(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        calls: list[object] = []

        async def reap(proc):
            await asyncio.sleep(0)
            calls.append(proc)
            proc.returncode = -15

        monkeypatch.setattr(server, "_reap", reap)
        await asyncio.wait_for(server.remove_bot("momo"), FALLBACK_TIMEOUT_SECS)
        assert calls == [child]

    asyncio.run(scenario())


def test_remove_bot_joins_a_reap_after_the_launcher_returned(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        child.returncode = 0
        server.proc = child
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[object] = []

        async def reap(proc):
            started.set()
            await release.wait()
            calls.append(proc)

        monkeypatch.setattr(server, "_reap", reap)
        server._restart_reap = asyncio.create_task(server._reap(child))
        server._restart_reap_proc = child
        await asyncio.wait_for(started.wait(), FALLBACK_TIMEOUT_SECS)
        removal = asyncio.create_task(server.remove_bot("momo"))
        await asyncio.sleep(0)
        assert not removal.done()
        release.set()
        await asyncio.wait_for(removal, FALLBACK_TIMEOUT_SECS)
        assert calls == [child]

    asyncio.run(scenario())


def test_cancelling_remove_bot_does_not_cancel_the_shared_reap(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[object] = []

        async def reap(proc):
            started.set()
            await release.wait()
            proc.returncode = -15
            calls.append(proc)

        monkeypatch.setattr(server, "_reap", reap)
        server.add_bot(BotSpec("scout", "dashboard:chat-9-a", ()))
        await asyncio.wait_for(started.wait(), FALLBACK_TIMEOUT_SECS)
        removal = asyncio.create_task(server.remove_bot("momo"))
        await asyncio.sleep(0)
        removal.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(removal, FALLBACK_TIMEOUT_SECS)
        assert server._restart_reap is not None
        assert not server._restart_reap.cancelled()
        assert not server._restart_reap.done()
        release.set()
        await asyncio.wait_for(asyncio.shield(server._restart_reap), FALLBACK_TIMEOUT_SECS)
        assert calls == [child]

    asyncio.run(scenario())


def test_run_waits_for_the_restart_reap_before_the_next_start(tmp_path, monkeypatch):
    async def scenario() -> None:
        order: list[str] = []
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})

        async def pending_reap() -> None:
            await asyncio.sleep(0)
            order.append("reap")

        async def start(self):
            order.append("start")
            raise asyncio.CancelledError

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(server, "_drop_key_files", lambda: None)
        server._restart_reap = asyncio.create_task(pending_reap())
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(server.run(), FALLBACK_TIMEOUT_SECS)
        assert order == ["reap", "start"]

    asyncio.run(scenario())


def test_restart_reap_rejects_an_unconfirmed_tree_stop(tmp_path, monkeypatch):
    from kiro_crew import platform_compat_kill as pck

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()

        async def reap(proc, grace):
            return None

        monkeypatch.setattr(pck, "IS_WINDOWS", True)
        monkeypatch.setattr(pck, "_end_tree_job", lambda pid: False)
        monkeypatch.setattr(pck, "terminate_and_reap", reap)
        assert await asyncio.wait_for(server._reap(child), FALLBACK_TIMEOUT_SECS) is False
        with pytest.raises(OSError, match="not confirmed"):
            await asyncio.wait_for(server._reap_for_restart(child), FALLBACK_TIMEOUT_SECS)

    asyncio.run(scenario())


def test_exited_launcher_windows_ends_its_retained_tree_job(tmp_path, monkeypatch):
    from kiro_crew import platform_compat_kill as pck

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        child.returncode = 0
        monkeypatch.setattr(pck, "IS_WINDOWS", True)
        monkeypatch.setattr(pck, "_TREE_JOBS", {child.pid: (11, 12)})
        ended: list[int] = []

        def end(pid: int) -> bool:
            ended.append(pid)
            pck._TREE_JOBS.pop(pid, None)
            return True

        monkeypatch.setattr(pck, "_end_tree_job", end)
        assert await asyncio.wait_for(server._reap(child), FALLBACK_TIMEOUT_SECS) is True
        assert ended == [child.pid]

    asyncio.run(scenario())


def test_exited_launcher_windows_without_a_tree_job_is_unconfirmed(tmp_path, monkeypatch):
    from kiro_crew import platform_compat_kill as pck

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        child.returncode = 0
        monkeypatch.setattr(pck, "IS_WINDOWS", True)
        monkeypatch.setattr(pck, "_TREE_JOBS", {})
        assert await asyncio.wait_for(server._reap(child), FALLBACK_TIMEOUT_SECS) is False
        with pytest.raises(OSError, match="not confirmed"):
            await asyncio.wait_for(server._reap_for_restart(child), FALLBACK_TIMEOUT_SECS)

    asyncio.run(scenario())


def test_live_windows_child_uses_its_retained_job_when_the_tree_kill_fails(tmp_path, monkeypatch):
    from kiro_crew import platform_compat_kill as pck

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        monkeypatch.setattr(pck, "IS_WINDOWS", True)
        monkeypatch.setattr(pck, "_TREE_JOBS", {child.pid: (11, 12)})

        async def reap(proc, grace):
            return None

        ended: list[int] = []

        def end(pid: int) -> bool:
            ended.append(pid)
            return True

        monkeypatch.setattr(pck, "terminate_and_reap", reap)
        monkeypatch.setattr(pck, "_end_tree_job", end)
        assert await asyncio.wait_for(server._reap(child), FALLBACK_TIMEOUT_SECS) is True
        assert ended == [child.pid]

    asyncio.run(scenario())


def test_remove_bot_raises_and_keeps_retirement_pending_when_tree_stop_unconfirmed(
    tmp_path, monkeypatch
):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        attempts = 0

        async def reap(proc):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("tree stop unconfirmed")
            proc.returncode = -15

        monkeypatch.setattr(server, "_reap", reap)
        with pytest.raises(OSError, match="retirement is pending"):
            await asyncio.wait_for(server.remove_bot("momo"), FALLBACK_TIMEOUT_SECS)
        assert "momo" in server._pending_retirements
        assert "momo" not in server.event_keys
        await asyncio.wait_for(server.remove_bot("momo"), FALLBACK_TIMEOUT_SECS)
        assert "momo" not in server._pending_retirements
        assert attempts == 2

    asyncio.run(scenario())


def test_remove_bot_completes_when_revocation_succeeds_despite_unconfirmed_stop(
    tmp_path, monkeypatch
):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        server.ready.set()

        async def revoked(name, event_key, posting):
            return True

        async def reap(proc):
            proc.returncode = -15
            raise OSError("tree stop unconfirmed")

        monkeypatch.setattr(server, "_revoke_posting", revoked)
        monkeypatch.setattr(server, "_reap", reap)
        await asyncio.wait_for(server.remove_bot("momo"), FALLBACK_TIMEOUT_SECS)
        assert "momo" not in server._pending_retirements
        assert "tree stop failed" in (server.last_error or "")

    asyncio.run(scenario())


def test_replace_joins_a_pending_restart_reap_and_keeps_its_error(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[object] = []

        async def reap(proc):
            started.set()
            await release.wait()
            calls.append(proc)
            raise OSError("tree stop unconfirmed")

        monkeypatch.setattr(server, "_reap", reap)
        monkeypatch.setattr(server, "_drop_key_files", lambda: None)
        task = server._schedule_restart_reap(child)
        await asyncio.wait_for(started.wait(), FALLBACK_TIMEOUT_SECS)
        replacing = asyncio.create_task(
            server.replace(_spec())  # rename-ok: server config swap, not a file rename
        )
        await asyncio.sleep(0)
        assert not replacing.done() and len(calls) == 0
        release.set()
        await asyncio.wait_for(replacing, FALLBACK_TIMEOUT_SECS)
        await asyncio.sleep(0)
        assert calls == [child] and task.done()
        assert "tree stop failed" in (server.last_error or "")

    asyncio.run(scenario())


def test_replace_routes_an_exited_launcher_through_the_recorded_reap(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        child.returncode = 0
        server.proc = child
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[object] = []

        async def reap(proc):
            started.set()
            await release.wait()
            calls.append(proc)

        monkeypatch.setattr(server, "_reap", reap)
        monkeypatch.setattr(server, "_drop_key_files", lambda: None)
        replacing = asyncio.create_task(
            server.replace(_spec())  # rename-ok: server config swap, not a file rename
        )
        await asyncio.wait_for(started.wait(), FALLBACK_TIMEOUT_SECS)
        assert server._restart_reap is not None
        release.set()
        await asyncio.wait_for(replacing, FALLBACK_TIMEOUT_SECS)
        assert calls == [child]

    asyncio.run(scenario())


def test_run_does_not_start_after_an_unconfirmed_tree_stop(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        starts: list[int] = []
        waits: list[float] = []

        async def failed_reap() -> None:
            raise OSError("tree stop not confirmed")

        async def start(self):
            starts.append(1)
            raise asyncio.CancelledError

        async def pause(self, delay: float) -> None:
            waits.append(delay)
            raise asyncio.CancelledError

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_pause", pause)
        monkeypatch.setattr(server, "_drop_key_files", lambda: None)
        server._restart_reap = asyncio.create_task(failed_reap())
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(server.run(), FALLBACK_TIMEOUT_SECS)
        assert starts == [] and waits == [host.RESPAWN_CAP_SECS]
        assert server.last_error is not None and "tree stop failed" in server.last_error

    asyncio.run(scenario())


def test_run_retries_the_start_after_an_unconfirmed_tree_stop_backoff(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        starts: list[int] = []
        waits: list[float] = []

        async def failed_reap() -> None:
            raise OSError("tree stop not confirmed")

        async def start(self):
            starts.append(1)
            raise asyncio.CancelledError

        async def pause(self, delay: float) -> None:
            waits.append(delay)

        monkeypatch.setattr(host.ServerProcess, "_start", start)
        monkeypatch.setattr(host.ServerProcess, "_pause", pause)
        monkeypatch.setattr(server, "_drop_key_files", lambda: None)
        server._restart_reap = asyncio.create_task(failed_reap())
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(server.run(), FALLBACK_TIMEOUT_SECS)
        assert starts == [1] and waits == [host.RESPAWN_CAP_SECS]
        assert server.last_error is not None and "tree stop failed" in server.last_error

    asyncio.run(scenario())


def test_assign_tree_job_runs_off_the_event_loop(tmp_path, monkeypatch):

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        loop_thread = threading.get_ident()
        seen: list[int] = []

        def start_job(proc: object) -> None:
            seen.append(threading.get_ident())

        from kiro_crew import platform_compat_kill as pck

        monkeypatch.setattr(pck, "start_in_tree_job", start_job)
        await asyncio.wait_for(server._assign_tree_job(object()), FALLBACK_TIMEOUT_SECS)
        assert seen and seen[0] != loop_thread

    asyncio.run(scenario())


def test_assign_tree_job_finishes_before_cancellation_returns(tmp_path, monkeypatch):

    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = threading.Event()
        finished: list[bool] = []

        def start_job(proc: object) -> None:
            loop.call_soon_threadsafe(entered.set)
            release.wait(FALLBACK_TIMEOUT_SECS)
            finished.append(True)

        from kiro_crew import platform_compat_kill as pck

        monkeypatch.setattr(pck, "start_in_tree_job", start_job)
        task = asyncio.create_task(server._assign_tree_job(object()))
        await asyncio.wait_for(entered.wait(), FALLBACK_TIMEOUT_SECS)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)
        assert finished == [True]

    asyncio.run(scenario())


def test_kill_and_reap_falls_back_and_returns_none(monkeypatch):
    from kiro_crew import platform_compat_kill as pck

    class Proc:
        returncode = None
        pid = UNALLOCATABLE_PID

        def __init__(self) -> None:
            self.killed = False

        def kill(self) -> None:
            self.killed = True

        async def communicate(self) -> None:
            self.returncode = -9

    async def refuse(pid, sig):
        raise OSError("taskkill unavailable")

    proc = Proc()
    monkeypatch.setattr(pck, "kill_process_tree_async", refuse)
    assert asyncio.run(pck.kill_and_reap(proc)) is None
    assert proc.killed
