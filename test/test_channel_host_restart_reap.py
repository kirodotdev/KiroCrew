"""Restarting a channel server stops the server's whole tree, not only one pid."""

from __future__ import annotations

import asyncio
import contextlib

from kiro_crew.channel_host import host
from kiro_crew.channel_host.settings import BotSpec, ServerSpec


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
        self.pid = 4242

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
