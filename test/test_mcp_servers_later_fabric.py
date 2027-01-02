"""A gatewayd spawned before the gateway knows its servers: each request waits for the list.

The gateway starts the process beside its rewrite of the agent files and marks it
(``http_listener.SERVERS_LATER_ENV``); the servers come later, in a ``replace-targets``
frame. Until then no server starts, and nobody is told that there is no such server. A
real gatewayd runs in this process over the platform's own transport, with the targets and
the approvals of a real rewrite.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fake_pool_mcp_server import recorded
from mcp_http_front_helpers import front_serving, grant_frame, hold, release
from mcp_launch_approval_helpers import _write_agent
from test_http_per_chat_grant import _LAUNCH_WIRE

from kiro_crew import code_fingerprint as cf
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import (
    gatewayd_fabric,
    http_front,
    http_front_probes,
    http_listener,
    http_rule,
    http_session,
    launch_approval,
)
from kiro_crew.mcp_gateway import manager as manager_mod
from kiro_crew.mcp_gateway import (
    per_chat_copy,
    rewriter,
    transport,
)
from kiro_crew.mcp_gateway.prewarm import HotKeyStore, default_hot_keys_path
from kiro_crew.mcp_gateway.stub import TARGET_UNKNOWN_REASON
from kiro_crew.mcp_gateway.target_replace import plan_swap, replace_targets
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The daemon reads the store the rewrite's pass saved.
ENFORCE_LAUNCH_APPROVAL = True

_FAKE_SERVER = Path(__file__).with_name("fake_pool_mcp_server.py")

#: A gatewayd in a process of its own, and the first grant, which comes on stdin once the
#: daemon has its list: prints which servers it serves, and what of Kiro Crew it still had
#: to import for that.
_FIRST_GRANT = """
import asyncio, importlib, json, os, sys
from pathlib import Path
from kiro_crew import opt2_pycache
from kiro_crew.mcp_gateway import gatewayd, gatewayd_fabric, http_front, http_listener
from kiro_crew.testing.wait import async_wait_until

async def main(socket_path, owner=os.getppid()):
    opt2_pycache.adopt_launch_decision("")
    fd, stop = http_listener.bind_listener().detach(), asyncio.Event()
    daemon = asyncio.create_task(gatewayd.run_gatewayd(
        socket_path, max_backends=1, idle_timeout_secs=300, stop_event=stop,
        owner_pid=owner, owner_port=1, http_listen_fd=fd))
    frame = json.loads(await asyncio.to_thread(sys.stdin.readline))
    early = gatewayd_fabric._FIRST_GRANT_IMPORTS
    await async_wait_until(lambda: sys.modules.keys() >= {*early}, describe=lambda: daemon)
    for name in early:
        importlib.import_module(name)  # waits for the import that runs
    loaded = set(sys.modules)
    prepared = await http_front.prepare_per_chat(frame, owner, owner)
    answer = http_front.apply_grant(frame, owner, owner, prepared)
    more = [name for name in set(sys.modules) - loaded if name.startswith("kiro_crew")]
    print(json.dumps([answer.get("served"), sorted(more)]))
    stop.set()
    await daemon

asyncio.run(main(Path(sys.argv[1])))
"""


def _targets_now() -> list[str]:
    return [k for k in os.environ if launch_approval.target_env_stem(k)]


class _Boot:
    """A start of the gateway whose daemon is up while the agent files are rewritten."""

    def __init__(self, tmp_path: Path, sock: Path) -> None:
        self.tmp, self.sock = tmp_path, sock
        (tmp_path / "ws").mkdir()
        self.manager = manager_mod.GatewayManager(manager_mod.GatewaySpec(socket_path=sock))
        self.stop = asyncio.Event()
        self.daemon: asyncio.Task[None] | None = None
        #: How many requests have asked for the list so far, and what each was told.
        self.asked = 0
        self.told: list[bool] = []
        #: Every server the daemon began to start, and every process that came of it.
        self.started: list[str] = []
        self.processes: list[asyncio.subprocess.Process] = []
        #: The chat's stubs, by server, and the daemon's targets: what the rewrite answers.
        self.stubs: dict[str, dict[str, Any]] = {}
        self.targets: dict[str, str] = {}

    @contextlib.asynccontextmanager
    async def up(
        self, monkeypatch: pytest.MonkeyPatch, *, later: bool = True, **more: Any
    ) -> AsyncIterator[None]:
        """The daemon answers; spawned without its servers unless *later* is off."""
        known, spawn = gatewayd_fabric.servers_known, gw.spawn_backend

        async def servers_known(**who: Any) -> bool:
            self.asked += 1
            self.told.append(await known(**who))
            return self.told[-1]

        async def spawn_backend(**launch: Any) -> Any:
            self.started.append(launch["pool_key"].server_name)
            backend = await spawn(**launch)
            self.processes.append(backend.process)
            return backend

        monkeypatch.setattr(gatewayd_fabric, "servers_known", servers_known)
        monkeypatch.setattr(gw, "spawn_backend", spawn_backend)
        if later:
            monkeypatch.setenv(http_listener.SERVERS_LATER_ENV, "1")
        monkeypatch.setenv(manager_mod.BACKEND_WORK_DIR_ENV, str(self.tmp / "ws"))
        self.daemon = asyncio.create_task(
            gw.run_gatewayd(
                socket_path=self.sock,
                max_backends=8,
                idle_timeout_secs=300,  # flake-ok: no backend idles out in this test
                stop_event=self.stop,
                owner_pid=os.getpid(),
                **more,
            )
        )
        try:
            await async_wait_until(self.manager._ping_once, describe=lambda: self.daemon)
            yield
        finally:
            self.stop.set()
            await finished(self.daemon, "the daemon's stop")
            for process in self.processes:  # its pipes close on this loop, while there is one
                await async_wait_until(process._transport.is_closing)  # type: ignore[attr-defined]

    @contextlib.asynccontextmanager
    async def front_up(self, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
        """The daemon with its HTTP front, on the listener the gateway holds."""
        monkeypatch.setattr(
            gw, "_spawns_own_control_plane", lambda name, *_a, **_k: name in http_rule.CREW_NAMES
        )
        # No engine runs the stub a chat is given here, so nothing starts its server.
        monkeypatch.setattr(http_front_probes, "START_WAIT_SECS", 0, raising=False)
        monkeypatch.setattr(per_chat_copy, "reproducible", lambda _launch: True)
        held = hold(str(self.sock), os.getpid())
        front = {"http_listen_fd": held.dup().detach(), "owner_port": held.getsockname()[1]}
        async with self.up(monkeypatch, **front):
            await front_serving(held)
            yield

    async def start_of_chat(self, chat: str) -> dict[str, str]:
        """How each server of a new session of *chat* is reached: ``http``, or its stub."""
        entries = await http_session.serve_over_http(
            str(self.sock),
            os.getpid(),
            f"dashboard:{chat}",
            f"stub-{chat}",
            list(self.stubs.values()),
            _LAUNCH_WIRE,
        )
        return {entry["name"]: entry.get("type", "stub") for entry in entries}

    def rewrite(self, *servers: str) -> None:
        """The boot's rewrite of one agent that declares *servers*, and its saved approvals."""
        agents, overlay = self.tmp / "agents", self.tmp / "overlay"
        launch = {"command": sys.executable}
        declared = {s: {**launch, "args": [str(_FAKE_SERVER), str(self.tmp / s)]} for s in servers}
        _write_agent(agents, declared)
        approvals = launch_approval.load_approvals()
        approvals.auto = True
        _results, self.targets = rewriter.rewrite_agents(
            source_dir=agents,
            overlay_dir=overlay,
            socket_path=self.sock,
            work_dir=self.tmp / "ws",
            stub_servers=frozenset(servers),
            approvals=approvals,
        )
        assert launch_approval.save_pass(approvals)
        written = json.loads((overlay / "a.json").read_text(encoding="utf-8"))["mcpServers"]
        self.stubs = {name: {"name": name, **written[name]} for name in servers}

    async def send_list(self, targets: dict[str, str] | None = None) -> dict[str, Any] | None:
        """The daemon's answer to the list, ``None`` where it did not take it."""
        targets = self.targets if targets is None else targets
        swap = plan_swap({}, targets, set(self.stubs))
        assert swap is not None
        return await replace_targets(self.manager, swap, targets, keep_alive=())

    def register(self, server: str) -> dict[str, Any]:
        """What a chat's stub for *server* introduces itself with."""
        argv = self.stubs[server]["args"]
        argv = argv[argv.index(http_session.STUB_MODULE) + 1 :]
        return http_front._register_for(server, argv, os.getpid(), f"tok-{server}")

    async def ask(self, server: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """A chat's stub for *server*: it is registered, and asks for its backend."""
        reader, writer = await transport.connect(self.sock, limit=1 << 20)
        writer.write(json.dumps(self.register(server)).encode() + b"\n")
        registered = json.loads(await finished(reader.readline(), "the registration"))
        assert registered["type"] == "registered"
        writer.write(b'{"type": "ensure_backend"}\n')
        await writer.drain()
        return reader, writer

    def keep_warm(self, server: str) -> None:
        """An earlier run used *server* most, so a daemon that warms servers begins with it."""
        hot = HotKeyStore(default_hot_keys_path(self.sock))
        hot.record(self.register(server))
        hot.flush()

    async def waits(self, count: int) -> None:
        """Until *count* requests have asked for the list."""
        await async_wait_until(lambda: self.asked >= count, describe=lambda: self.asked)

    async def runs(self, *servers: str) -> None:
        """Until each process of *servers* has said that it runs, from its own launch."""
        await async_wait_until(lambda: all(recorded(self.tmp / server) for server in servers))


async def _answer(link: tuple[asyncio.StreamReader, asyncio.StreamWriter]) -> dict[str, Any]:
    reader, writer = link
    try:
        return json.loads(await finished(reader.readline(), "the daemon's answer"))
    finally:
        writer.close()


def _runs_it_itself(answer: dict[str, Any]) -> bool:
    """Whether the stub starts the server in its chat on this *answer*, which does not say
    that there is no such server."""
    refused = answer["type"] == "rejected" and TARGET_UNKNOWN_REASON not in answer["reason"]
    return refused and answer["fallback"] is True


@pytest.fixture
def boot(tmp_path, monkeypatch, short_sock_dir):
    monkeypatch.setattr(cf, "trusted_git_bin", lambda: None)
    cf.code_fingerprint.cache_clear()
    monkeypatch.setattr(manager_mod, "_PING_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(gatewayd_fabric, "_SERVERS_TO_COME", [])
    monkeypatch.setattr(gatewayd_fabric, "_SERVERS_WAIT_SECS", None)
    for key in _targets_now():
        monkeypatch.delenv(key)
    yield _Boot(tmp_path, short_sock_dir / "gw.sock")
    release()
    cf.code_fingerprint.cache_clear()
    for key in _targets_now():
        os.environ.pop(key)


@pytest.mark.asyncio
async def test_chats_that_ask_before_the_list_get_their_servers_from_it(boot, monkeypatch):
    async with boot.up(monkeypatch):
        assert http_listener.SERVERS_LATER_ENV not in os.environ  # no server inherits it
        boot.rewrite("alpha", "beta")
        chats = [await boot.ask(server) for server in ("alpha", "alpha", "beta")]
        await boot.waits(3)
        assert boot.started == []
        assert (await boot.send_list())["type"] == "targets-replaced"
        assert [(await _answer(chat))["type"] for chat in chats] == ["ready"] * 3
        await boot.runs("alpha", "beta")
        assert sorted(boot.started) == ["alpha", "beta"]  # the two chats share the one


@pytest.mark.asyncio
async def test_a_chat_that_asks_while_the_front_still_starts_waits_for_the_list(boot, monkeypatch):
    """Connections are taken meanwhile, so the daemon has noted by then that its list comes
    later."""
    go = threading.Event()
    monkeypatch.setattr(
        http_listener, "adopt_handed", lambda _fd: go.wait(FALLBACK_TIMEOUT_SECS) and None
    )
    boot.rewrite("alpha")
    try:
        async with boot.up(monkeypatch):
            chat = await boot.ask("alpha")
            await boot.waits(1)
            go.set()
            assert await boot.send_list()
            assert (await _answer(chat))["type"] == "ready"
    finally:
        go.set()


@pytest.mark.asyncio
async def test_a_chats_start_that_asks_before_the_list_is_served_by_this_daemon(boot, monkeypatch):
    """Kiro Crew's own server is known by its launch, which only the list can name: a start
    answered ahead of it would keep its stub for the whole session."""
    async with boot.front_up(monkeypatch):
        boot.rewrite("kirocrew-core")
        start = asyncio.create_task(boot.start_of_chat("a"))
        await boot.waits(1)
        assert boot.started == [] and not start.done()
        assert await boot.send_list()
        assert await finished(start, "the chat's start") == {"kirocrew-core": "http"}


@pytest.mark.asyncio
@pytest.mark.parametrize("servers", [("kirocrew-core", "alpha"), ("alpha",)], ids="+".join)
async def test_a_chats_start_gets_the_same_answer_before_the_list_as_after_it(
    boot, monkeypatch, servers
):
    """The list decides how each server is served, not the moment a chat asks."""
    async with boot.front_up(monkeypatch):
        boot.rewrite(*servers)
        ahead = asyncio.create_task(boot.start_of_chat("a"))
        await async_wait_until(lambda: ahead.done() or boot.asked)
        assert await boot.send_list()
        first = await finished(ahead, "the start ahead of the list")
        assert first == await finished(boot.start_of_chat("b"), "a start after it")
        assert set(first) == set(servers)


@pytest.mark.asyncio
async def test_a_warm_up_starts_no_server_before_the_list(boot, monkeypatch):
    boot.rewrite("alpha")
    boot.keep_warm("alpha")
    async with boot.up(monkeypatch, prewarm_count=1):
        await boot.waits(1)
        assert boot.started == []
        assert await boot.send_list()
        await async_wait_until(lambda: boot.started == ["alpha"], describe=lambda: boot.started)


@pytest.mark.asyncio
async def test_a_warm_up_that_gives_up_leaves_its_wait_to_the_first_chat(boot, monkeypatch):
    """It begins with the daemon, so its time is over before a chat's has begun."""
    boot.rewrite("alpha")
    boot.keep_warm("alpha")
    monkeypatch.setattr(gatewayd_fabric, "_SERVERS_WAIT_SECS", 0)
    async with boot.up(monkeypatch, prewarm_count=1):
        await async_wait_until(lambda: boot.told == [False], describe=lambda: boot.told)
        monkeypatch.setattr(gatewayd_fabric, "_SERVERS_WAIT_SECS", None)
        chat = await boot.ask("alpha")
        await boot.waits(2)
        assert await boot.send_list()
        assert (await _answer(chat))["type"] == "ready"


@pytest.mark.asyncio
async def test_a_list_the_daemon_refuses_is_no_list(boot, monkeypatch):
    async with boot.up(monkeypatch):
        boot.rewrite("alpha")
        chat = await boot.ask("alpha")
        await boot.waits(1)
        unapproved = {key: f"{spec} --other" for key, spec in boot.targets.items()}
        assert await boot.send_list(unapproved) is None
        assert [coming.done() for coming in gatewayd_fabric._SERVERS_TO_COME] == [False]
        assert await boot.send_list()
        assert (await _answer(chat))["type"] == "ready"


@pytest.mark.asyncio
async def test_a_list_that_does_not_come_is_waited_for_once(boot, monkeypatch):
    """The chats then run their servers themselves, as they do with no daemon at all, and
    the next one is served once the list has come after all."""
    async with boot.up(monkeypatch):
        boot.rewrite("alpha")
        monkeypatch.setattr(gatewayd_fabric, "_SERVERS_WAIT_SECS", 0)
        assert _runs_it_itself(await _answer(await boot.ask("alpha")))
        monkeypatch.setattr(gatewayd_fabric, "_SERVERS_WAIT_SECS", None)
        assert _runs_it_itself(await _answer(await boot.ask("alpha")))
        assert boot.started == []
        assert await boot.send_list()
        assert (await _answer(await boot.ask("alpha")))["type"] == "ready"


@pytest.mark.asyncio
async def test_a_stop_leaves_the_chats_that_wait_to_the_next_daemon(boot, monkeypatch):
    """Their stubs get no verdict, so they register again (``stub_connect_fabric``)."""
    async with boot.up(monkeypatch):
        boot.rewrite("alpha")
        reader, writer = await boot.ask("alpha")
        await boot.waits(1)
        boot.stop.set()
        assert await finished(reader.read(), "the daemon's close") == b""
        writer.close()
    assert boot.started == []


@pytest.mark.asyncio
async def test_a_daemon_spawned_with_its_servers_waits_for_nothing(boot, monkeypatch):
    boot.rewrite("alpha")
    for key, spec in boot.targets.items():
        monkeypatch.setenv(key, spec)
    async with boot.up(monkeypatch, later=False):
        assert (await _answer(await boot.ask("alpha")))["type"] == "ready"
        assert gatewayd_fabric._SERVERS_TO_COME == []


@pytest.mark.asyncio
async def test_what_the_first_grant_imports_is_loaded_with_the_daemon_and_its_list(boot):
    boot.rewrite("kirocrew-core", "alpha")
    servers = {name: http_session._stub_argv(stub) for name, stub in boot.stubs.items()}
    frame = grant_frame("t" * 64, "stub-a", "dashboard:a", servers=servers, launch=_LAUNCH_WIRE)
    daemon = await asyncio.create_subprocess_exec(
        *(sys.executable, "-c", _FIRST_GRANT, str(boot.sock)),
        env={**os.environ, http_listener.SERVERS_LATER_ENV: "1"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        await async_wait_until(boot.manager._ping_once, describe=lambda: daemon.returncode)
        assert await boot.send_list()
        out, err = await finished(daemon.communicate(json.dumps(frame).encode()), "its grant")
    finally:
        if daemon.returncode is None:
            daemon.kill()
            await daemon.wait()
    assert daemon.returncode == 0, err.decode()
    served, imported = json.loads(out)
    assert "kirocrew-core" in served and imported == []


@pytest.mark.asyncio
async def test_what_the_first_grant_imports_takes_no_time_of_the_loop(boot, monkeypatch):
    threads: list[threading.Thread] = []
    monkeypatch.setattr(
        gatewayd_fabric,
        "_import_for_first_grant",
        lambda: threads.append(threading.current_thread()),
    )
    async with boot.front_up(monkeypatch):
        await async_wait_until(lambda: threads)
    assert threads[0] is not threading.main_thread()


def test_the_list_is_waited_for_as_long_as_a_daemon():
    assert gatewayd_fabric._SERVERS_WAIT_SECS == http_session._DAEMON_WAIT_SECS
