"""Restarting a channel server stops the server's whole tree, not only one pid."""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from kiro_crew.channel_host import host
from kiro_crew.channel_host.settings import BotSpec, ServerSpec
from kiro_crew.testing.ids import UNALLOCATABLE_PID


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
        await server.remove_bot("momo")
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
        await started.wait()
        removal = asyncio.create_task(server.remove_bot("momo"))
        await asyncio.sleep(0)
        assert not removal.done()
        release.set()
        await removal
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
        await started.wait()
        removal = asyncio.create_task(server.remove_bot("momo"))
        await asyncio.sleep(0)
        removal.cancel()
        with pytest.raises(asyncio.CancelledError):
            await removal
        assert server._restart_reap is not None
        assert not server._restart_reap.cancelled()
        assert not server._restart_reap.done()
        release.set()
        await asyncio.shield(server._restart_reap)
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
            await server.run()
        assert order == ["reap", "start"]

    asyncio.run(scenario())


def test_restart_reap_rejects_an_unconfirmed_tree_stop(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()

        async def unconfirmed(proc, grace):
            return False

        monkeypatch.setattr("kiro_crew.platform_compat.terminate_and_reap", unconfirmed)
        assert await server._reap(child) is False
        with pytest.raises(OSError, match="not confirmed"):
            await server._reap_for_restart(child)

    asyncio.run(scenario())


def test_remove_bot_logs_an_unconfirmed_tree_stop_without_raising(tmp_path, monkeypatch):
    async def scenario() -> None:
        server = host.ServerProcess(_spec(), tmp_path, lambda env: {})
        child = _Child()
        server.proc = child
        calls: list[object] = []

        async def reap(proc):
            calls.append(proc)
            raise OSError("tree stop unconfirmed")

        monkeypatch.setattr(server, "_reap", reap)
        server.add_bot(BotSpec("scout", "dashboard:chat-9-a", ()))
        await asyncio.sleep(0)
        await server.remove_bot("momo")
        assert calls == [child]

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
        await started.wait()
        replacing = asyncio.create_task(
            server.replace(_spec())  # rename-ok: server config swap, not a file rename
        )
        await asyncio.sleep(0)
        assert not replacing.done() and len(calls) == 0
        release.set()
        await replacing
        await asyncio.sleep(0)
        assert calls == [child] and task.done()
        assert "tree stop failed" in (server.last_error or "")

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
            await server.run()
        assert starts == [] and waits == [host.RESPAWN_CAP_SECS]
        assert server.last_error is not None and "tree stop failed" in server.last_error

    asyncio.run(scenario())


def test_kill_and_reap_reports_an_unconfirmed_tree_stop(monkeypatch):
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
    assert asyncio.run(pck.kill_and_reap(proc)) is False
    assert proc.killed
